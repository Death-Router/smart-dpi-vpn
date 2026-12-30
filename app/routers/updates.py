"""HTTP-роутер обновлений: /api/update* (zapret2) и /api/upgrades/*."""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.context import proxy as m
from app.control import ControlError
from app.update import UpdateError, check_updates
from app.upgrades import (
    UpgradeError,
    check_all,
    check_cache_summary,
    save_check_cache,
)

router = APIRouter()


# Кэш проверки обновлений: анонимный GitHub API — 60 запросов/час, один
# «Проверить» расходует до пяти, поэтому успешный результат живёт
# UPGRADES_CHECK_TTL секунд, а refresh не чаще UPGRADES_CHECK_MIN_INTERVAL.
CHECK_CACHE_TTL = max(0.0, float(os.getenv("UPGRADES_CHECK_TTL", "600")))
CHECK_CACHE_MIN_INTERVAL = max(0.0, float(os.getenv("UPGRADES_CHECK_MIN_INTERVAL", "30")))
_check_cache_lock = threading.Lock()
_check_cache: dict = {"at": 0.0, "data": None}


def _upgrades_cache_is_stale() -> bool:
    """Кэш проверки снят до последнего завершённого обновления → он устарел.

    После AWG/zapret2/VLESS/project обновления версии изменились, поэтому
    старый cached-ответ (в пределах 30-секундного throttle) показывать нельзя:
    иначе окно обновлений остаётся со старыми версиями до ручной «Проверить».
    """
    try:
        state = m.upgrades.status()
        finished = state.get("finished_at")
        if not finished:
            return False
        finished_epoch = datetime.fromisoformat(str(finished)).timestamp()
        return float(_check_cache.get("at") or 0.0) < finished_epoch
    except Exception:  # noqa: BLE001 - сбой разбора не должен ломать проверку
        return False

class UpdatePayload(BaseModel):
    tag: str | None = None
    force: bool = False
    confirm: str = ""

class UpgradeApplyPayload(BaseModel):
    components: list[str]
    confirm: str = ""
    force: bool = False

@router.get("/api/update/check")
def update_check() -> dict:
    try:
        current = m.control.version().get("version") or ""
    except ControlError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    try:
        return check_updates(current)
    except UpdateError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/api/update/status")
def update_status() -> dict:
    return m.updater.status()


@router.post("/api/update", status_code=202)
def update_run(payload: UpdatePayload) -> dict:
    if payload.confirm != "UPDATE":
        raise HTTPException(
            status_code=400,
            detail="Для обновления введите UPDATE",
        )
    try:
        m.updater.start(payload.tag, force=payload.force)
    except UpdateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"started": True, "tag": payload.tag, "force": payload.force}

@router.get("/api/upgrades/check")
def upgrades_check(refresh: bool = False) -> dict:
    """Проверка обновлений с кэшем результата (лимит GitHub API)."""
    with _check_cache_lock:
        cached = _check_cache.get("data")
        age = time.time() - float(_check_cache.get("at") or 0.0)
        if cached is not None and _upgrades_cache_is_stale():
            cached = None
        if cached is not None:
            if not refresh and age < CHECK_CACHE_TTL:
                return {
                    **cached,
                    "cached": True,
                    "cache_age_sec": int(max(0.0, age)),
                    "cache_ttl_sec": int(CHECK_CACHE_TTL),
                }
            if refresh and age < CHECK_CACHE_MIN_INTERVAL:
                retry_after = max(1, int(CHECK_CACHE_MIN_INTERVAL - age) + 1)
                return {
                    **cached,
                    "cached": True,
                    "throttled": True,
                    "cache_age_sec": int(max(0.0, age)),
                    "retry_after_sec": retry_after,
                    "cache_ttl_sec": int(CHECK_CACHE_TTL),
                }
    log_start = getattr(m.upgrades, "check_log_start", None)
    log_result = getattr(m.upgrades, "check_log_result", None)
    started = None
    if callable(log_start):
        try:
            started = log_start()
        except Exception:  # noqa: BLE001 - журнал не должен ломать проверку
            started = None
    try:
        data = check_all(m.control, m.xray)
    except Exception:
        if started and callable(log_result):
            try:
                log_result({"items": [{
                    "id": "check", "label": "проверка обновлений",
                    "error": "исключение при обращении к GitHub",
                }]})
            except Exception:  # noqa: BLE001
                pass
        raise
    if started and callable(log_result):
        try:
            log_result(data)
        except Exception:  # noqa: BLE001 - журнал не должен ломать проверку
            pass
    # ошибки (в т.ч. лимит GitHub) не кэшируем — пусть можно повторить
    if not any(item.get("error") for item in data.get("items") or []):
        stamp = time.time()
        with _check_cache_lock:
            _check_cache["data"] = data
            _check_cache["at"] = stamp
        save_check_cache(data, stamp)
    return data


@router.get("/api/upgrades/status")
def upgrades_status() -> dict:
    data = m.upgrades.status()
    data["upgrades"] = check_cache_summary()
    return data


@router.post("/api/upgrades/apply", status_code=202)
def upgrades_apply(payload: UpgradeApplyPayload) -> dict:
    if payload.confirm != "UPDATE":
        raise HTTPException(status_code=400, detail="Для обновления введите UPDATE")
    try:
        return m.upgrades.start(payload.components, force=payload.force)
    except UpgradeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
