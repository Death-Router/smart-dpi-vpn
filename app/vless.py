"""VLESS-транспорт: переключение AmneziaWG <-> VLESS (sing-box) для панели.

Переключение выполняют host-скрипты vless-switch.sh / vless-off.sh:
они собирают sing-box конфиг, поднимают TUN vless0 и проверяют реальный
трафик до переключения маршрута. Панель только читает состояние и запускает
скрипты через control.run_host (nsenter), как PremiumManager.

Состояние на хосте:
  /var/lib/amnezia/premium/transport   — awg | vless
  /var/lib/amnezia/vless/active        — источник VLESS: premium/<cc> или link
  /var/lib/amnezia/vless/config.json   — sing-box конфиг (600)
"""

from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

SWITCH = "/usr/local/sbin/vless-switch.sh"
OFF = "/usr/local/sbin/vless-off.sh"
HOST_TMP_LINK = "/var/lib/zapret2/vless-link.tmp"
PROBE_URL = "https://www.google.com/generate_204"

_CC_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_LINK_RE = re.compile(r"^vless://[^\s\x00-\x1f]{8,8192}$")
_SUB_RE = re.compile(r"^https?://[^\s\x00-\x1f]{8,4096}$")
_MAX_LINK = 8192


class VlessError(RuntimeError):
    """Не удалось переключить транспорт или получить состояние."""


class VlessManager:
    def __init__(self, control, host_root: Path) -> None:
        self.control = control
        self.host_root = Path(host_root)
        self.premium_state = self.host_root / "var/lib/amnezia/premium"
        self.state = self.host_root / "var/lib/amnezia/vless"
        self.tmp_link = self.host_root / "var/lib/zapret2/vless-link.tmp"
        self._lock = threading.Lock()
        self._probe_cache: dict | None = None
        self._probe_at = 0.0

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

    def active_country(self) -> str | None:
        """Страна активного VLESS-конфига (только для источника premium)."""
        active = self.active() or ""
        if active.startswith("premium/"):
            return active.split("/", 1)[1] or None
        return None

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
        result: dict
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
            result = {
                "ok": code in ("200", "204"),
                "code": code,
                "at": int(time.time()),
            }
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "code": "000", "error": str(exc), "at": int(time.time())}
        with self._lock:
            self._probe_cache = result
            self._probe_at = time.monotonic()
        return result

    def status(self, probe: bool = False) -> dict:
        transport = self.transport()
        unit = self._unit_state() if transport == "vless" or probe else "unknown"
        payload = {
            "transport": transport,
            "unit": unit,
            "active": self.active(),
            "active_country": self.active_country(),
            "awg_country": self._text(self.premium_state / "active_country") or None,
            "config_present": (self.state / "config.json").is_file(),
            "probe": None,
        }
        if probe or (transport == "vless" and unit == "active"):
            payload["probe"] = self.probe(force=probe)
        return payload

    # --- действия ---------------------------------------------------------

    def _run_script(self, args: list[str], timeout: float) -> dict:
        try:
            proc = self.control.run_host("bash", args, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            raise VlessError(f"не удалось запустить {args[0]}: {exc}") from exc
        out = ((proc.stdout or "") + (proc.stderr or "")).strip()
        if proc.returncode != 0:
            detail = ""
            for line in reversed(out.splitlines()):
                if line.strip():
                    detail = line.strip()
                    break
            raise VlessError(
                detail or f"скрипт завершился с кодом {proc.returncode}"
            )
        last = out.splitlines()[-1] if out else "готово"
        return {
            "ok": True,
            "transport": self.transport(),
            "active": self.active(),
            "message": last,
        }

    def connect_premium(self, cc: str) -> dict:
        cc = (cc or "").strip().lower()
        if not _CC_RE.match(cc):
            raise VlessError("Некорректный код страны")
        if not (self.premium_state / "router-slots").is_file():
            raise VlessError("нет слотов Premium — сначала задайте ключ Amnezia Premium")
        return self._run_script([SWITCH, "premium", cc], timeout=300)

    def import_link(self, link: str) -> dict:
        raw = (link or "").strip()
        if not raw:
            raise VlessError("ссылка не задана")
        if len(raw) > _MAX_LINK:
            raise VlessError("ссылка слишком длинная")
        if not _LINK_RE.match(raw):
            raise VlessError("ожидается ссылка вида vless://uuid@host:port?...")
        self.tmp_link.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(self.tmp_link, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(raw + "\n")
            os.chmod(self.tmp_link, 0o600)
            return self._run_script([SWITCH, "file", HOST_TMP_LINK], timeout=300)
        finally:
            try:
                self.tmp_link.unlink(missing_ok=True)
            except OSError:
                pass

    def off(self) -> dict:
        return self._run_script([OFF], timeout=180)

    def import_subscription(self, url: str) -> dict:
        """Подписка xray-list: скачать и подключить первый рабочий сервер."""
        raw = (url or "").strip()
        if not raw:
            raise VlessError("URL подписки не задан")
        if len(raw) > 4096:
            raise VlessError("URL подписки слишком длинный")
        if not _SUB_RE.match(raw):
            raise VlessError("ожидается http(s):// ссылка на подписку")
        return self._run_script([SWITCH, "sub", raw], timeout=600)
