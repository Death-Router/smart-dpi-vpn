"""XRAY-подписка (формат xray-list): отдельный список серверов.

Не связана с Amnezia Premium: панель хранит URL подписки (600) и список
серверов без секретов, а переключение выполняет vless-switch.sh sub.
Транспорт общий (sing-box TUN vless0), поэтому active — это метка
`sub/<имя>` в /var/lib/amnezia/vless/active.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path

from app.countries import flag, ru_name

logger = logging.getLogger(__name__)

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
# Замер реальной скорости через туннель (socks). 3 МБ — компромисс между
# точностью и трафиком; результат живёт SPEED_TTL и участвует в выборе сервера.
SPEED_URL = os.getenv(
    "XRAY_SPEED_URL", "https://speed.cloudflare.com/__down?bytes=3000000"
)
SPEED_TIMEOUT = float(os.getenv("XRAY_SPEED_TIMEOUT", "15"))
MIN_SPEED_MBPS = float(os.getenv("XRAY_MIN_SPEED_MBPS", "1.5"))
SPEED_TTL = int(os.getenv("XRAY_SPEED_TTL", "86400"))
PING_INTERVAL = float(os.getenv("XRAY_PING_INTERVAL", "300"))
PING_TIMEOUT = float(os.getenv("XRAY_PING_TIMEOUT", "2"))
# Watchdog доступности: проверка трафика и авто-переключение на сервер
# с наименьшим пингом при сбое активного.
FAILOVER_ENABLED = os.getenv("XRAY_FAILOVER", "1").strip().lower() not in (
    "0", "false", "no", "off",
)
FAILOVER_INTERVAL = float(os.getenv("XRAY_FAILOVER_INTERVAL", "60"))
FAILOVER_AFTER = int(os.getenv("XRAY_FAILOVER_AFTER", "2"))
FAILOVER_TRIES = int(os.getenv("XRAY_FAILOVER_TRIES", "3"))
FAILOVER_COOLDOWN = float(os.getenv("XRAY_FAILOVER_COOLDOWN", "120"))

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
        self.premium_state = self.host_root / "var/lib/amnezia/vpn"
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
        self.health_path = self.state / "health.json"
        self._health_lock = threading.Lock()
        self._health = self._load_health()
        self._failover_guard = threading.Lock()
        self._bg_started = False
        self._bg_stop = threading.Event()
        self._watchdog_started = False
        self._watchdog_stop = threading.Event()

    def _tune(self, key: str, default):
        """Параметр из settings.json (панель настроек), иначе default."""
        try:
            data = json.loads(
                (self.host_root / "var/lib/amnezia/vpn/settings.json").read_text(encoding="utf-8"))
            if not isinstance(data, dict) or key not in data:
                return default
            val = data[key]
            if isinstance(default, bool):
                return bool(val)
            if isinstance(default, int):
                return int(round(float(val)))
            if isinstance(default, float):
                return float(val)
            return val
        except (OSError, ValueError, TypeError):
            return default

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
        if active == "link":
            info = self._link_info()
            return info["name"] if info else "VLESS по ссылке"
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
        link = self._link_info()
        if link:
            result.append(link)
        return result

    def _link_info(self) -> dict | None:
        """Плитка вручную добавленного vless:// сервера (без секретов)."""
        meta: dict = {}
        try:
            data = json.loads(
                (self.state / "link-meta.json").read_text(encoding="utf-8")
            )
            if isinstance(data, dict):
                meta = data
        except (OSError, ValueError):
            meta = {}
        if not meta.get("server") and self.active() == "link":
            # импорт до появления link-meta.json: адрес берём из outbound.json
            try:
                ob = json.loads(
                    (self.state / "outbound.json").read_text(encoding="utf-8")
                )
            except (OSError, ValueError):
                ob = {}
            if isinstance(ob, dict) and ob.get("type") == "vless":
                tls = ob.get("tls") if isinstance(ob.get("tls"), dict) else {}
                reality = (
                    tls.get("reality") if isinstance(tls.get("reality"), dict) else {}
                )
                if reality.get("enabled"):
                    security = "reality"
                elif tls.get("enabled"):
                    security = "tls"
                else:
                    security = "none"
                tr = ob.get("transport")
                meta = {
                    "name": "VLESS по ссылке",
                    "server": ob.get("server"),
                    "port": ob.get("server_port"),
                    "transport": (tr.get("type") if isinstance(tr, dict) else None)
                    or "tcp",
                    "security": security,
                }
        server = str(meta.get("server") or "").strip()
        if not server:
            return None
        try:
            port = int(meta.get("port") or 0)
        except (TypeError, ValueError):
            port = 0
        return {
            "index": -1,
            "name": str(meta.get("name") or f"{server}:{port}"),
            "server": server,
            "port": port,
            "transport": str(meta.get("transport") or "tcp"),
            "security": str(meta.get("security") or ""),
            "supported": True,
            "link": True,
        }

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
        speeds = self.speeds()
        servers = []
        for server in self.servers():
            item = dict(server)
            speed = self._fresh_speed(item.get("name"), speeds)
            item["speed_mbit"] = speed
            servers.append(item)
        payload = {
            "configured": self.configured(),
            "transport": transport,
            "unit": unit,
            "active": self.active(),
            "active_name": self.active_name(),
            "servers": servers,
            "pings": pings["results"],
            "pings_at": pings["at"],
            "speeds": speeds,
            "min_speed_mbit": self._tune("min_speed_mbps", MIN_SPEED_MBPS),
            "probe": None,
            "health": self.health(),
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
        name = self.active_name()
        speed = (self.speeds().get(name or "") or {}).get("mbit")
        meta = self._active_meta()
        endpoint = (
            f"{meta.get('server')}:{meta.get('port')}"
            if meta.get("server") and meta.get("port")
            else None
        )
        return {
            "transport": self.transport(),
            "active_name": name,
            "active_endpoint": endpoint,
            "active_country": self.active_country(),
            "active_ping": self.active_ping(),
            "active_speed": speed,
            "probe": self.cached_probe(),
            "health": self.health(),
        }

    def _active_meta(self) -> dict:
        """Метаданные активного VLESS-сервера (без секретов)."""
        try:
            data = json.loads((self.state / "active-meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def active_ping(self) -> int | None:
        """Пинг активного сервера (TCP, мс) из последнего замера."""
        name = self.active_name()
        if not name:
            return None
        results = self.pings().get("results") or {}
        for server in self.servers():
            if server.get("name") != name:
                continue
            ping = results.get(str(server.get("index"))) or {}
            if ping.get("ok") is True and isinstance(ping.get("ms"), (int, float)):
                return int(ping["ms"])
        return None

    # --- здоровье транспорта и авто-переключение --------------------------

    def _load_health(self) -> dict:
        data: dict = {}
        try:
            data = json.loads(self.health_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        data.setdefault("enabled", FAILOVER_ENABLED)
        data.setdefault("fails", 0)
        data.setdefault("last_failover", None)
        data.setdefault("last_check_at", None)
        data.setdefault("last_error", None)
        # {"<имя сервера>": {"mbit": 37.2, "at": 1765000000}}
        if not isinstance(data.get("speeds"), dict):
            data["speeds"] = {}
        return data

    def _save_health_locked(self) -> None:
        self.state.mkdir(parents=True, exist_ok=True)
        tmp = self.health_path.with_name(self.health_path.name + ".tmp")
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(self._health, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.health_path)
        except OSError:
            pass

    def health(self) -> dict:
        """Состояние watchdog-а: включено, сбои, последнее переключение."""
        with self._health_lock:
            data = dict(self._health)
        data["enabled"] = bool(data.get("enabled"))
        data["interval"] = self._tune("failover_interval", FAILOVER_INTERVAL)
        data["after"] = self._tune("failover_after", FAILOVER_AFTER)
        return data

    def set_failover_enabled(self, enabled: bool) -> dict:
        with self._health_lock:
            self._health["enabled"] = bool(enabled)
            self._health["fails"] = 0
            self._health["last_error"] = None
            self._save_health_locked()
        return self.health()

    def _set_health(self, **changes) -> None:
        with self._health_lock:
            self._health.update(changes)
            self._save_health_locked()

    # --- скорость сервера --------------------------------------------------

    def speeds(self) -> dict:
        """Последние замеры скорости: {имя сервера: {mbit, at, ok}}."""
        with self._health_lock:
            return dict(self._health.get("speeds") or {})

    def _save_speed(self, name: str | None, speed: dict) -> None:
        if not name:
            return
        with self._health_lock:
            speeds = dict(self._health.get("speeds") or {})
            speeds[name] = speed
            self._health["speeds"] = speeds
            self._save_health_locked()

    def measure_speed(self) -> dict:
        """Замерить реальную скорость выхода через туннель (socks), Мбит/с."""
        started = int(time.time())
        try:
            proc = self.control.run_host(
                "curl",
                [
                    "-s", "-o", "/dev/null",
                    "-m", str(int(SPEED_TIMEOUT)),
                    "-w", "%{speed_download}",
                    "--socks5-hostname", "127.0.0.1:10809",
                    SPEED_URL,
                ],
                timeout=SPEED_TIMEOUT + 10,
            )
        except Exception as exc:  # noqa: BLE001 - mock/без nsenter
            return {"mbit": None, "at": started, "ok": False, "error": str(exc)}
        raw = (proc.stdout or "").strip()
        try:
            bps = float(raw)
        except ValueError:
            return {
                "mbit": None,
                "at": started,
                "ok": False,
                "error": raw[:80] or "нет ответа",
            }
        mbit = round(bps * 8 / 1_000_000, 1)
        return {"mbit": mbit, "at": started, "ok": mbit >= self._tune("min_speed_mbps", MIN_SPEED_MBPS)}

    def bench(self) -> dict:
        """Замерить скорость активного сервера и запомнить результат."""
        name = self.active_name()
        if not name:
            raise XrayError("активный сервер не выбран")
        speed = self.measure_speed()
        self._save_speed(name, speed)
        logger.info("XRAY: скорость %s — %s Мбит/с", name, speed.get("mbit"))
        return {"name": name, **speed}

    def _fresh_speed(self, name: str | None, speeds: dict) -> float | None:
        """Скорость сервера, если замер не старше SPEED_TTL."""
        item = speeds.get(name or "")
        if not isinstance(item, dict):
            return None
        mbit = item.get("mbit")
        at = item.get("at")
        if not isinstance(mbit, (int, float)) or not isinstance(at, int):
            return None
        if time.time() - at > self._tune("speed_ttl", SPEED_TTL):
            return None
        return float(mbit)

    def health_check(self) -> dict:
        """Проверить соединение активного сервера и при сбое — переключиться."""
        state = self.health()
        if not state["enabled"]:
            return state
        if self.transport() != "vless" or not self.configured():
            self._set_health(fails=0, last_check_at=int(time.time()), last_error=None)
            return self.health()
        probe = self.probe(force=True)
        with self._health_lock:
            fails = 0 if probe.get("ok") else int(self._health.get("fails") or 0) + 1
            self._health["fails"] = fails
            self._health["last_check_at"] = probe.get("at") or int(time.time())
            self._save_health_locked()
        logger.info(
            "XRAY health: %s (код %s), подряд сбоев: %d",
            "ок" if probe.get("ok") else "нет трафика",
            probe.get("code"),
            fails,
        )
        if probe.get("ok") or fails < self._tune("failover_after", FAILOVER_AFTER):
            return self.health()
        last = self.health().get("last_failover") or {}
        if last.get("at") and time.time() - int(last["at"]) < self._tune("failover_cooldown", FAILOVER_COOLDOWN):
            return self.health()
        self.failover(probe)
        return self.health()

    def failover(self, failed_probe: dict | None = None) -> dict:
        """Переключиться на лучший сервер: сначала по замеренной скорости, потом по пингу."""
        if not self._failover_guard.acquire(blocking=False):
            return {"ok": False, "error": "переключение уже выполняется"}
        try:
            active = self.active_name()
            pings = self.pings()
            if not pings.get("results") or not pings.get("at") or \
                    time.time() - int(pings["at"]) > self._tune("xray_ping_interval", PING_INTERVAL):
                try:
                    pings = self.refresh_pings()
                except XrayError:
                    pings = self.pings()
            results = pings.get("results") or {}
            speeds = self.speeds()
            # Приоритет: известная свежая скорость (быстрее — раньше), затем
            # пинг, затем серверы без данных. Раньше выбирали только по пингу,
            # и автопереключение могло уйти на 30-мс сервер с 3 Мбит/с.
            candidates: list[tuple[tuple[int, float], dict]] = []
            for server in self.servers():
                if not server.get("supported") or server.get("name") == active:
                    continue
                index = str(server.get("index"))
                ping = results.get(index) or {}
                speed = self._fresh_speed(server.get("name"), speeds)
                if speed is not None:
                    candidates.append(((0, -speed), server))
                elif ping.get("ok") is True and isinstance(ping.get("ms"), (int, float)):
                    candidates.append(((1, float(ping["ms"])), server))
                elif not ping:
                    candidates.append(((2, 1e9), server))
                # ping.ok is False — сервер явно недоступен, пропускаем
            candidates.sort(key=lambda item: (item[0], item[1].get("name") or ""))
            tried: list[str] = []
            for _, server in candidates[:self._tune("failover_tries", FAILOVER_TRIES)]:
                index = int(server.get("index"))
                try:
                    self.switch(index)
                except XrayError as exc:
                    tried.append(f"{server.get('name')}: {exc}")
                    continue
                probe = self.probe(force=True)
                if not probe.get("ok"):
                    tried.append(f"{server.get('name')}: нет трафика")
                    continue
                speed = self.measure_speed()
                self._save_speed(server.get("name"), speed)
                if speed.get("mbit") is not None and not speed.get("ok"):
                    tried.append(
                        f"{server.get('name')}: медленно "
                        f"({speed['mbit']} Мбит/с < {self._tune('min_speed_mbps', MIN_SPEED_MBPS):g})"
                    )
                    logger.warning("XRAY: %s слишком медленный — пробую следующий",
                                   server.get("name"))
                    continue
                now = int(time.time())
                self._set_health(
                    fails=0,
                    last_error=None,
                    last_failover={
                        "from": active,
                        "to": server.get("name"),
                        "index": index,
                        "at": now,
                        "failed_code": (failed_probe or {}).get("code"),
                        "mbit": speed.get("mbit"),
                    },
                )
                logger.warning(
                    "XRAY: авто-переключение %s → %s (%s, %s Мбит/с)",
                    active, server.get("name"), probe.get("code"),
                    speed.get("mbit"),
                )
                return {
                    "ok": True,
                    "from": active,
                    "to": server.get("name"),
                    "index": index,
                    "tried": tried,
                    "mbit": speed.get("mbit"),
                }
            error = "нет рабочего сервера" if not candidates else "; ".join(tried)
            self._set_health(last_error=error)
            logger.error("XRAY: авто-переключение не удалось: %s", error)
            return {"ok": False, "from": active, "tried": tried, "error": error}
        finally:
            self._failover_guard.release()

    def start_health_watchdog(self, interval: float | None = None) -> None:
        """Фоновый watchdog: проверка соединения и авто-переключение."""
        if self._watchdog_started:
            return
        self._watchdog_started = True
        period = self._tune("failover_interval", FAILOVER_INTERVAL) if interval is None else interval

        def loop() -> None:
            if self._watchdog_stop.wait(20):
                return
            while not self._watchdog_stop.is_set():
                try:
                    self.health_check()
                except Exception:  # noqa: BLE001 - watchdog не должен падать
                    logger.exception("XRAY: ошибка watchdog")
                if self._watchdog_stop.wait(period):
                    return

        threading.Thread(
            target=loop, name="xray-health", daemon=True
        ).start()

    def stop_health_watchdog(self) -> None:
        self._watchdog_stop.set()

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
        if not isinstance(index, int) or index < -1 or index > _MAX_INDEX:
            raise XrayError("некорректный номер сервера")
        if index == -1:
            link = self._text(self.state / "link.url")
            if not link.startswith("vless://"):
                raise XrayError(
                    "ручная ссылка не сохранена — вставьте vless:// заново"
                )
            result = self._run([SWITCH, "link", link], timeout=300)
            return {**result, "index": -1}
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
            if self._pings_at and time.time() - self._pings_at < self._tune("xray_ping_interval", PING_INTERVAL):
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
                    "--timeout", str(self._tune("xray_ping_timeout", PING_TIMEOUT)),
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
        period = self._tune("xray_ping_interval", PING_INTERVAL) if interval is None else interval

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
