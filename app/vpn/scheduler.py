"""Ночное обслуживание VPN и фоновое автообновление подписок."""
from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from typing import Any

from app.vpn.common import _now
from app.vpn.storage import (
    _load,
    _read_nightly_state,
    _tunable,
    _write_nightly_state,
)

_AUTO_STOP: threading.Event | None = None
_AUTO_THREAD: threading.Thread | None = None

# --- автообновление подписок (6–12 ч, настраивается auto_refresh_hours) -----

def due_sources(now: float | None = None) -> list[dict]:
    now = _now(now)
    _, sources = _load()
    due = []
    for src in sources.values():
        if src.get("kind") != "subscription" or not src.get("url"):
            continue
        try:
            hours = float(src.get("auto_refresh_hours") or 0)
        except (TypeError, ValueError):
            hours = 0
        if hours <= 0:
            continue
        last = int(src.get("last_refresh") or 0)
        if now - last >= hours * 3600:
            due.append(src)
    return due


def nightly_due(now: float | None = None) -> bool:
    """Пора ли запускать ночное обслуживание (раз в сутки после nightly_hour)."""
    if not bool(_tunable("nightly_maintenance", True)):
        return False
    now_i = _now(now)
    lt = time.localtime(now_i)
    if lt.tm_hour < int(_tunable("nightly_hour", 4)):
        return False
    state = _read_nightly_state()
    today = time.strftime("%Y-%m-%d", lt)
    if state.get("date") == today:
        return False
    last = int(state.get("last_run") or 0)
    if last and now_i - last < 6 * 3600:
        return False
    return True


def run_nightly_maintenance(run_host: Any, now: float | None = None,
                            extra: Callable[[], dict] | None = None) -> dict:
    """Ночное обслуживание: обновить все подписки, почистить missing,
    проверить серверы (включая Hysteria2) и обновления компонентов.
    Не чаще раза в сутки."""
    from app import vpn_registry as vr

    now_i = _now(now)
    state: dict[str, Any] = {
        "last_run": now_i,
        "date": time.strftime("%Y-%m-%d", time.localtime(now_i)),
        "started_at": int(time.time()),
    }
    _write_nightly_state(state)
    _, sources = _load()
    refreshed: list[str] = []
    errors: dict[str, str] = {}
    for sid, src in sorted(sources.items()):
        if src.get("kind") != "subscription" or not src.get("url"):
            continue
        try:
            vr.refresh_subscription(sid, run_host, now=now_i)
            refreshed.append(sid)
        except Exception as exc:  # noqa: BLE001 - сбой одной подписки не срывает ночь
            errors[sid] = str(exc)[:300]
    removed = 0
    try:
        removed = vr.prune(now=now_i)
    except Exception:  # noqa: BLE001
        pass
    try:
        ping = vr.ping_servers(run_host, now=now_i, include_hysteria2=True)
    except Exception as exc:  # noqa: BLE001
        ping = {"error": str(exc)[:300]}
    upgrades: dict | None = None
    if extra is not None:
        try:
            upgrades = extra()
        except Exception as exc:  # noqa: BLE001 - проверка обновлений не срывает ночь
            upgrades = {"error": str(exc)[:300]}
    state.update({
        "refreshed": refreshed,
        "refresh_errors": errors,
        "pruned": removed,
        "ping": ping,
        "finished_at": int(time.time()),
    })
    if upgrades is not None:
        state["upgrades"] = upgrades
    _write_nightly_state(state)
    return state


def nightly_if_due(run_host: Any, now: float | None = None,
                   extra: Callable[[], dict] | None = None) -> dict | None:
    if not nightly_due(now):
        return None
    return run_nightly_maintenance(run_host, now=now, extra=extra)


def _init_nightly_state() -> None:
    """Не запускать ночное обслуживание сразу после старта днём.

    Если файла состояния ещё нет, считаем сегодняшнюю ночь уже «закрытой»
    при старте после nightly_hour; до наступления часа — ждём ближайший час.
    """
    if _read_nightly_state():
        return
    now_i = _now()
    lt = time.localtime(now_i)
    hour = int(_tunable("nightly_hour", 4))
    if lt.tm_hour >= hour:
        date = time.strftime("%Y-%m-%d", lt)
    else:
        date = time.strftime("%Y-%m-%d", time.localtime(now_i - 86400))
    _write_nightly_state({"date": date, "last_run": 0, "initialized_at": now_i})


def auto_refresh_loop(run_host: Any, stop_event: threading.Event,
                      start_delay: float = 60.0, tick: float = 300.0,
                      nightly_extra: Callable[[], dict] | None = None) -> None:
    from app import vpn_registry as vr

    if stop_event.is_set():
        return
    _init_nightly_state()
    if stop_event.wait(start_delay):
        return
    last_ping = 0.0
    while not stop_event.is_set():
        ping_iv = max(60, int(_tunable("ping_interval_min", 5)) * 60)
        try:
            if nightly_extra is not None:
                nightly = vr.nightly_if_due(run_host, extra=nightly_extra)
            else:
                nightly = vr.nightly_if_due(run_host)
        except Exception:  # noqa: BLE001
            nightly = None
        if nightly is not None:
            last_ping = time.time()
        else:
            try:
                for src in vr.due_sources():
                    try:
                        vr.refresh_subscription(src["id"], run_host)
                    except Exception:  # noqa: BLE001 - ошибка сохраняется в last_error
                        pass
                now_t = time.time()
                if now_t - last_ping >= ping_iv:
                    try:
                        vr.ping_servers(
                            run_host,
                            timeout=float(_tunable("ping_timeout", 2.0)),
                            include_hysteria2=False,
                        )
                    except Exception:  # noqa: BLE001 - пинги не критичны
                        pass
                    last_ping = now_t
            except Exception:  # noqa: BLE001
                pass
        if stop_event.wait(max(15.0, min(tick, ping_iv))):
            return

def start_auto_refresh(run_host: Any, nightly_extra: Callable[[], dict] | None = None) -> None:
    global _AUTO_STOP, _AUTO_THREAD
    if os.getenv("VPN_REGISTRY_AUTOREFRESH", "1") == "0":
        return
    if _AUTO_THREAD is not None and _AUTO_THREAD.is_alive():
        return
    _AUTO_STOP = threading.Event()
    _AUTO_THREAD = threading.Thread(
        target=auto_refresh_loop, args=(run_host, _AUTO_STOP, 60.0, 300.0, nightly_extra),
        name="vpn-registry-autorefresh", daemon=True,
    )
    _AUTO_THREAD.start()


def stop_auto_refresh() -> None:
    global _AUTO_STOP
    if _AUTO_STOP is not None:
        _AUTO_STOP.set()
        _AUTO_STOP = None
