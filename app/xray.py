"""XRAY-подписка (формат xray-list): отдельный список серверов.

Не связана с Amnezia Premium: панель хранит URL подписки (600) и список
серверов без секретов, а переключение выполняет vless-switch.sh sub.
Транспорт общий (sing-box TUN vless0), поэтому active — это метка
`sub/<имя>` в /var/lib/amnezia/vless/active.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

from app.countries import flag, ru_name

TOOL = "/usr/local/sbin/vless-tool.py"
SWITCH = "/usr/local/sbin/vless-switch.sh"
OFF = "/usr/local/sbin/vless-off.sh"
EXIT_GEO = "/usr/local/sbin/vless-exit-geo.sh"
SINGBOX = "/opt/sing-box/sing-box"
HOST_TMP_URL = "/var/lib/zapret2/xray-sub.url.tmp"
# пути С ХОСТА (для аргументов host-скриптов); self.*_path — через /host
HOST_LIST = "/var/lib/amnezia/vless/subscription.json"
HOST_URL = "/var/lib/amnezia/vless/subscription.url"
PROBE_URL = "https://www.google.com/generate_204"
PING_INTERVAL = float(os.getenv("XRAY_PING_INTERVAL", "300"))
PING_TIMEOUT = float(os.getenv("XRAY_PING_TIMEOUT", "2"))

_SUB_RE = re.compile(r"^https?://[^\s\x00-\x1f]{8,4096}$")
_MAX_URL = 4096
_MAX_INDEX = 4096


class XrayError(RuntimeError):
    """Подписка недоступна или переключение не удалось."""


class XrayManager:
    def __init__(self, control, host_root: Path) -> None:
        self.control = control
        self.host_root = Path(host_root)
        self.state = self.host_root / "var/lib/amnezia/vless"
        self.premium_state = self.host_root / "var/lib/amnezia/premium"
        self.list_path = self.state / "subscription.json"
        self.url_path = self.state / "subscription.url"
        self.tmp_url = self.host_root / "var/lib/zapret2/xray-sub.url.tmp"
        self._lock = threading.Lock()
        self._probe_cache: dict | None = None
        self._probe_at = 0.0
        self._pings: dict[str, dict] = {}
        self._pings_at = 0
        self._ping_running = False
        self._ping_lock = threading.Lock()
        self._bg_started = False
        self._bg_stop = threading.Event()

    # --- состояние --------------------------------------------------------

    def _text(self, path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def transport(self) -> str:
        value = self._text(self.premium_state / "transport")
        return value if value in ("awg", "vless") else "awg"

    def active(self) -> str | None:
        return self._text(self.state / "active") or None

    def active_name(self) -> str | None:
        active = self.active() or ""
        if active.startswith("sub/"):
            return active.split("/", 1)[1] or None
        return None

    def active_country(self) -> dict | None:
        """Страна выхода активного сервера (если уже определена)."""
        active = self.active_name()
        if not active:
            return None
        for entry in self.servers():
            if entry.get("name") == active and entry.get("country_name"):
                return {
                    "name": entry["country_name"],
                    "flag": entry.get("flag") or "",
                }
        return None

    def servers(self) -> list[dict]:
        try:
            data = json.loads(self.list_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            return []
        result: list[dict] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            item = dict(entry)
            code = str(item.get("exit_country_code") or "").lower()
            if code:
                item["country_name"] = ru_name(
                    code, str(item.get("exit_country") or "")
                )
                item["flag"] = flag(code)
            result.append(item)
        # по стране (русское название), затем по имени; без страны — в конце
        result.sort(
            key=lambda item: (
                0 if item.get("country_name") else 1,
                (item.get("country_name") or "").casefold(),
                (item.get("name") or "").casefold(),
            )
        )
        return result

    def configured(self) -> bool:
        return self.list_path.is_file() and self.url_path.is_file()

    def _unit_state(self) -> str:
        try:
            proc = self.control.run_host(
                "systemctl", ["is-active", "vless-client"], timeout=10
            )
        except Exception:  # noqa: BLE001 - mock/без nsenter
            return "unknown"
        return (proc.stdout or "").strip() or "unknown"

    def probe(self, force: bool = False) -> dict:
        now = time.monotonic()
        with self._lock:
            if not force and self._probe_cache is not None and now - self._probe_at < 20:
                return self._probe_cache
        try:
            proc = self.control.run_host(
                "curl",
                [
                    "-s", "-o", "/dev/null", "-m", "10", "-w", "%{http_code}",
                    "--socks5-hostname", "127.0.0.1:10809", PROBE_URL,
                ],
                timeout=20,
            )
            code = (proc.stdout or "").strip() or "000"
            result = {"ok": code in ("200", "204"), "code": code, "at": int(time.time())}
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "code": "000", "error": str(exc), "at": int(time.time())}
        with self._lock:
            self._probe_cache = result
            self._probe_at = time.monotonic()
        return result

    def status(self, probe: bool = False) -> dict:
        transport = self.transport()
        unit = self._unit_state() if transport == "vless" or probe else "unknown"
        self._kick_pings()
        pings = self.pings()
        payload = {
            "configured": self.configured(),
            "transport": transport,
            "unit": unit,
            "active": self.active(),
            "active_name": self.active_name(),
            "servers": self.servers(),
            "pings": pings["results"],
            "pings_at": pings["at"],
            "probe": None,
        }
        if probe or (transport == "vless" and self.active_name()):
            payload["probe"] = self.probe(force=probe)
        return payload

    def cached_probe(self) -> dict | None:
        """Последний известный результат проверки трафика (без новых запросов)."""
        with self._lock:
            return dict(self._probe_cache) if self._probe_cache else None

    def indicator(self) -> dict:
        """Короткая сводка для строки индикаторов статуса служб."""
        return {
            "transport": self.transport(),
            "active_name": self.active_name(),
            "active_country": self.active_country(),
            "probe": self.cached_probe(),
        }

    def versions(self) -> dict:
        """Версия движка VLESS (sing-box) + активный сервер для заголовка."""
        payload = {
            "engine": "sing-box",
            "version": None,
            "installed": False,
            "transport": self.transport(),
            "active": self.active_name(),
        }
        try:
            proc = self.control.run_host(SINGBOX, ["version"], timeout=10)
        except Exception:  # noqa: BLE001 - нет движка/нет nsenter
            return payload
        out = ((proc.stdout or "") + (proc.stderr or "")).strip()
        match = re.search(r"version\s+(\d+\.\d+\.\d+)", out)
        if proc.returncode == 0 and match:
            payload["installed"] = True
            payload["version"] = match.group(1)
        return payload

    # --- действия ---------------------------------------------------------

    def _run(self, args: list[str], timeout: float) -> dict:
        try:
            proc = self.control.run_host("bash", args, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            raise XrayError(f"не удалось запустить {args[0]}: {exc}") from exc
        out = ((proc.stdout or "") + (proc.stderr or "")).strip()
        if proc.returncode != 0:
            detail = ""
            for line in reversed(out.splitlines()):
                if line.strip():
                    detail = line.strip()
                    break
            raise XrayError(detail or f"скрипт завершился с кодом {proc.returncode}")
        last = out.splitlines()[-1] if out else "готово"
        return {"ok": True, "active": self.active(), "message": last}

    def _refresh_list(self, source: str) -> None:
        """Скачать подписку и сохранить список серверов + URL (600)."""
        self.state.mkdir(parents=True, exist_ok=True)
        try:
            proc = self.control.run_host(
                "python3",
                [
                    TOOL, "sub", source,
                    "--save-list", HOST_LIST,
                    "--save-url", HOST_URL,
                ],
                timeout=120,
            )
        except Exception as exc:  # noqa: BLE001
            raise XrayError(f"не удалось прочитать подписку: {exc}") from exc
        out = ((proc.stdout or "") + (proc.stderr or "")).strip()
        if proc.returncode != 0:
            detail = out.splitlines()[-1] if out else ""
            raise XrayError(detail or "подписка не прочитана")

    def save_subscription(self, url: str) -> dict:
        raw = (url or "").strip()
        if not raw:
            raise XrayError("URL подписки не задан")
        if len(raw) > _MAX_URL:
            raise XrayError("URL подписки слишком длинный")
        if not _SUB_RE.match(raw):
            raise XrayError("ожидается http(s):// ссылка на подписку")
        self.tmp_url.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(self.tmp_url, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(raw + "\n")
            os.chmod(self.tmp_url, 0o600)
            self._refresh_list(HOST_TMP_URL)
        finally:
            try:
                self.tmp_url.unlink(missing_ok=True)
            except OSError:
                pass
        return self.status()

    def refresh(self) -> dict:
        if not self.url_path.is_file():
            raise XrayError("URL подписки не сохранён")
        self._refresh_list(HOST_URL)
        return self.status()

    def switch(self, index: int) -> dict:
        if not isinstance(index, int) or index < 0 or index > _MAX_INDEX:
            raise XrayError("некорректный номер сервера")
        if not self.url_path.is_file():
            raise XrayError("сначала сохраните URL подписки")
        result = self._run(
            [SWITCH, "sub", HOST_URL, "--index", str(index)], timeout=300
        )
        return {**result, "index": index}

    # --- пинги серверов ---------------------------------------------------

    def pings(self) -> dict:
        with self._lock:
            return {"at": self._pings_at, "results": dict(self._pings)}

    def _kick_pings(self) -> None:
        """Разовый фоновый пинг, если кэш устарел (не блокирует API)."""
        if not self.list_path.is_file():
            return
        with self._ping_lock:
            if self._ping_running:
                return
            if self._pings_at and time.time() - self._pings_at < PING_INTERVAL:
                return
            self._ping_running = True

        def run() -> None:
            try:
                self.refresh_pings()
            except Exception:  # noqa: BLE001
                pass
            finally:
                with self._ping_lock:
                    self._ping_running = False

        threading.Thread(target=run, name="xray-ping-now", daemon=True).start()

    def refresh_pings(self) -> dict:
        """TCP-пинг серверов подписки силами хоста (сеть роутера)."""
        if not self.list_path.is_file():
            raise XrayError("подписка не сохранена")
        try:
            proc = self.control.run_host(
                "python3",
                [
                    TOOL, "ping", HOST_LIST, "--json",
                    "--timeout", str(PING_TIMEOUT),
                ],
                timeout=120,
            )
        except Exception as exc:  # noqa: BLE001
            raise XrayError(f"не удалось выполнить пинг: {exc}") from exc
        out = (proc.stdout or "").strip()
        if proc.returncode != 0:
            detail = (proc.stderr or out or "").strip().splitlines()
            raise XrayError(detail[-1] if detail else "пинг не удался")
        try:
            data = json.loads(out)
        except ValueError as exc:
            raise XrayError("пинг вернул неожиданный ответ") from exc
        with self._lock:
            self._pings = data.get("results") or {}
            self._pings_at = int(data.get("at") or 0)
            return {"at": self._pings_at, "results": dict(self._pings)}

    def start_background_refresh(self, interval: float | None = None) -> None:
        """Фоновые пинги: раз в interval секунд, без спешки (2 соединения)."""
        if self._bg_started:
            return
        self._bg_started = True
        period = PING_INTERVAL if interval is None else interval

        def loop() -> None:
            # пауза после старта панели, чтобы не мешать первым запросам
            if self._bg_stop.wait(15):
                return
            while not self._bg_stop.is_set():
                try:
                    if self.list_path.is_file():
                        self.refresh_pings()
                except Exception:  # noqa: BLE001 - фоновые пинги не критичны
                    pass
                if self._bg_stop.wait(period):
                    return

        threading.Thread(target=loop, name="xray-ping", daemon=True).start()

    def stop_background_refresh(self) -> None:
        self._bg_stop.set()

    def import_link(self, link: str) -> dict:
        raw = (link or "").strip()
        if not raw.startswith("vless://") or len(raw) > 8192:
            raise XrayError("ожидается ссылка вида vless://uuid@host:port?...")
        return self._run([SWITCH, "link", raw], timeout=300)

    def off(self) -> dict:
        return self._run([OFF], timeout=180)

    def detect_countries(self) -> dict:
        """Определить страны выхода переключением по всем серверам (вручную)."""
        if not self.url_path.is_file() or not self.list_path.is_file():
            raise XrayError("сначала сохраните подписку")
        result = self._run([EXIT_GEO], timeout=900)
        return {**result, "servers": self.servers()}
