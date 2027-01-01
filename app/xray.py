"""XRAY-подписка (формат xray-list): отдельный список серверов.

Не связана с Amnezia Premium: панель хранит URL подписки (600) и список
серверов без секретов, а переключение выполняет vless-switch.sh sub.
Транспорт общий (sing-box TUN vless0), поэтому active — это метка
`sub/<имя>` в /var/lib/smart-dpi-vpn/vless/active.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.countries import flag, ru_name

logger = logging.getLogger(__name__)

TOOL = "/usr/local/sbin/vless-tool.py"
SWITCH = "/usr/local/sbin/vless-switch.sh"
OFF = "/usr/local/sbin/vless-off.sh"
EXIT_GEO = "/usr/local/sbin/vless-exit-geo.sh"
SINGBOX = "/opt/sing-box/sing-box"
# пути С ХОСТА (для аргументов host-скриптов); self.*_path — через /host
HOST_LIST = "/var/lib/smart-dpi-vpn/vless/subscription.json"
HOST_URL = "/var/lib/smart-dpi-vpn/vless/subscription.url"
HOST_LINK_URL = "/var/lib/smart-dpi-vpn/vless/link.url"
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
    def __init__(self, control: Any, host_root: Path,
                 failover_backend: Any = None,
                 settings_loader: Callable[[], dict] | None = None) -> None:
        self.control = control
        self.host_root = Path(host_root)
        # Необязательный делегат автопереключения (реестр VPN-серверов):
        # умеет HWID-подписки и свежие списки серверов.
        self.failover_backend = failover_backend
        self.settings_loader = settings_loader
        self.state = self.host_root / "var/lib/smart-dpi-vpn/vless"
        self.premium_state = self.host_root / "var/lib/smart-dpi-vpn/vpn"
        self.list_path = self.state / "subscription.json"
        self.url_path = self.state / "subscription.url"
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

    def _tune(self, key: str, default: Any) -> Any:
        """Параметр настроек VPN из SQLite (или переданного settings_loader)."""
        try:
            if self.settings_loader is not None:
                data = self.settings_loader()
            else:
                from app import vpn_settings

                data = vpn_settings.load_settings()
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
        except (ValueError, TypeError, RuntimeError):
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

    def vpn_off(self) -> bool:
        """VPN выключен пользователем («Отключить»/restore-internet: active=off).

        Пока флаг стоит, watchdog и авто-обновление подписок не должны
        поднимать туннель обратно — иначе выключение держится ~2 минуты.
        """
        return (self.active() or "").strip().lower() == "off"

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
                tls_raw = ob.get("tls")
                tls: dict = tls_raw if isinstance(tls_raw, dict) else {}
                reality_raw = tls.get("reality")
                reality: dict = reality_raw if isinstance(reality_raw, dict) else {}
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
        text = json.dumps(self._health, ensure_ascii=False, indent=2) + "\n"
        writer = getattr(self.control, "write_host_file", None)
        if getattr(self.control, "mode", "") == "agent" and callable(writer):
            try:
                writer(str(self.health_path), text)
            except Exception:  # noqa: BLE001 - health best-effort
                pass
            return
        self.state.mkdir(parents=True, exist_ok=True)
        tmp = self.health_path.with_name(self.health_path.name + ".tmp")
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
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

    def _set_health(self, **changes: Any) -> None:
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
        if self.transport() != "vless" or not self.configured() or self.vpn_off():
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
            if self.vpn_off():
                # пользователь нажал «Отключить» — не воскрешаем туннель
                return {"ok": False, "error": "VPN выключен пользователем"}
            active = self.active_name()
            if self.failover_backend is not None:
                try:
                    delegated = self.failover_backend(failed_probe)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("XRAY: failover через реестр упал: %s", exc)
                    delegated = None
                if isinstance(delegated, dict):
                    if delegated.get("ok"):
                        now_ts = int(time.time())
                        to_name = str(
                            delegated.get("to_name")
                            or delegated.get("name")
                            or delegated.get("to")
                            or "—"
                        )
                        to_id = delegated.get("to")
                        self._set_health(
                            fails=0,
                            last_error=None,
                            last_failover={
                                "from": active,
                                "to": to_name,
                                "index": to_id,
                                "at": now_ts,
                                "failed_code": (failed_probe or {}).get("code"),
                                "mbit": None,
                            },
                        )
                        logger.warning(
                            "XRAY: авто-переключение %s → %s (реестр)",
                            active, to_name,
                        )
                        return {
                            "ok": True,
                            "from": active,
                            "to": to_name,
                            "index": to_id,
                            "tried": delegated.get("tried") or [],
                            "mbit": None,
                        }
                    error = str(delegated.get("error") or "нет рабочего сервера")
                    self._set_health(last_error=error)
                    logger.error(
                        "XRAY: авто-переключение не удалось (реестр): %s", error
                    )
                    return {
                        "ok": False,
                        "from": active,
                        "tried": delegated.get("tried") or [],
                        "error": error,
                    }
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
                index_key = str(server.get("index"))
                ping = results.get(index_key) or {}
                speed_mbit = self._fresh_speed(server.get("name"), speeds)
                if speed_mbit is not None:
                    candidates.append(((0, -speed_mbit), server))
                elif ping.get("ok") is True and isinstance(ping.get("ms"), (int, float)):
                    candidates.append(((1, float(ping["ms"])), server))
                elif not ping:
                    candidates.append(((2, 1e9), server))
                # ping.ok is False — сервер явно недоступен, пропускаем
            candidates.sort(key=lambda item: (item[0], item[1].get("name") or ""))
            tried: list[str] = []
            for _, server in candidates[:self._tune("failover_tries", FAILOVER_TRIES)]:
                raw_index = server.get("index")
                if raw_index is None or isinstance(raw_index, bool):
                    tried.append(f"{server.get('name')}: нет индекса")
                    continue
                try:
                    srv_index = int(raw_index)
                except (TypeError, ValueError):
                    tried.append(f"{server.get('name')}: некорректный индекс")
                    continue
                try:
                    self.switch(srv_index)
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
                        "index": srv_index,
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
                    "index": srv_index,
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

    def switch(self, index: int) -> dict:
        if not isinstance(index, int) or index < -1 or index > _MAX_INDEX:
            raise XrayError("некорректный номер сервера")
        if index == -1:
            link = self._text(self.state / "link.url")
            if not link.startswith("vless://"):
                raise XrayError(
                    "ручная ссылка не сохранена — вставьте vless:// заново"
                )
            # путь к файлу, а не сама ссылка: UUID/параметры не видны в argv (ps)
            result = self._run([SWITCH, "link", HOST_LINK_URL], timeout=300)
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

    def detect_countries(self) -> dict:
        """Определить страны выхода переключением по всем серверам (вручную)."""
        if not self.url_path.is_file() or not self.list_path.is_file():
            raise XrayError("сначала сохраните подписку")
        result = self._run([EXIT_GEO], timeout=900)
        return {**result, "servers": self.servers()}
