"""HTTP-роутер бэкапов: /api/backups*."""
from __future__ import annotations

import shutil
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import db_store
from app.backups import (
    BackupError,
    create_config_backup,
    create_data_archive,
    extract_data_archive,
    list_backups,
    read_config_archive,
    read_config_backup,
    replace_data_root,
    restore_list,
    restore_preset,
)
from app.config_model import ConfigModel
from app.config_store import ConfigError, ConfigNotFound
from app.context import proxy as m
from app.control import ControlError
from app.presets import clear_active as _file_clear_active


def clear_active_preset() -> None:
    if db_store.enabled():
        db_store.clear_active()
    else:
        _file_clear_active()
from app.routers.config import _ensure_not_updating
from app.strategies import (
    StrategyError,
    StrategySet,
    parse_strategy_options,
    serialize_strategy_set,
)
from app.validator import DryRunError

router = APIRouter()


class BackupConfigRestorePayload(BaseModel):
    name: str
    restart: bool = True


class BackupPresetRestorePayload(BaseModel):
    filename: str


class BackupListRestorePayload(BaseModel):
    kind: str
    filename: str


class BackupDataRestorePayload(BaseModel):
    filename: str
    confirm: str = ""

def _validate_config_content(content: str) -> dict:
    model = ConfigModel(content)
    entry = model.by_name.get("NFQWS2_OPT")
    if entry is None:
        return {}
    strategy_set = parse_strategy_options(entry.value)
    try:
        strategy_text = serialize_strategy_set(
            StrategySet(global_lines=[], strategies=strategy_set.strategies)
        )
        dry = m.dry_run.validate(
            strategy_set.global_lines, strategy_text.splitlines()
        )
        lua = m.dry_run.validate_lua(strategy_set.global_lines)
    except (StrategyError, DryRunError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"dry_run": dry, "lua": lua}


@router.get("/api/backups")
def backups_index() -> dict:
    return list_backups()


@router.post("/api/backups/config")
def backups_config_create() -> dict:
    try:
        return {"ok": True, **create_config_backup(m.config_store)}
    except BackupError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/api/backups/config/restore")
def backups_config_restore(payload: BackupConfigRestorePayload) -> dict:
    try:
        content = read_config_backup(payload.name)
    except BackupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _restore_config_content(content, payload.restart, payload.name)


@router.post("/api/backups/config-archive/restore")
def backups_config_archive_restore(
    payload: BackupConfigRestorePayload,
) -> dict:
    try:
        content = read_config_archive(payload.name)
    except BackupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _restore_config_content(content, payload.restart, payload.name)


def _restore_config_content(
    content: str, restart: bool, name: str
) -> dict:
    _ensure_not_updating()
    validation = _validate_config_content(content)
    try:
        result = m.config_store.write(content)
    except ConfigNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    clear_active_preset()
    if db_store.enabled():
        try:
            db_store.sync_working_from_config(result["content"])
            db_store.refresh_materialized_working()
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    response: dict = {
        "ok": True,
        "restored": name,
        "validation": validation,
        **result,
    }
    if restart:
        try:
            response["status"] = m.control.action("restart")
        except ControlError as exc:
            response["restart_error"] = str(exc)
    return response


@router.post("/api/backups/preset/restore")
def backups_preset_restore(payload: BackupPresetRestorePayload) -> dict:
    try:
        return {"ok": True, **restore_preset(payload.filename)}
    except BackupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/backups/list/restore")
def backups_list_restore(payload: BackupListRestorePayload) -> dict:
    try:
        return {
            "ok": True,
            **restore_list(payload.kind, payload.filename),
        }
    except BackupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/backups/data")
def backups_data_create() -> dict:
    try:
        return {"ok": True, **create_data_archive()}
    except BackupError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/api/backups/data/restore")
def backups_data_restore(payload: BackupDataRestorePayload) -> dict:
    if payload.confirm != "RESTORE":
        raise HTTPException(
            status_code=400,
            detail="Для восстановления данных введите RESTORE",
        )
    _ensure_not_updating()
    try:
        extracted = extract_data_archive(payload.filename)
    except BackupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        safety = create_data_archive()
    except BackupError as exc:
        shutil.rmtree(extracted, ignore_errors=True)
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    status = None
    try:
        m.control.action("stop")
        replace_data_root(extracted)
        status = m.control.action("start")
        if status.get("state") != "active":
            raise ControlError("сервис не запустился после восстановления данных")
    except (BackupError, ControlError, OSError) as exc:
        rollback_error = None
        safety_extract: Path | None = None
        try:
            safety_extract = extract_data_archive(safety["data"])
            replace_data_root(safety_extract)
            m.control.action("start")
        except Exception as rollback_exc:  # noqa: BLE001
            rollback_error = str(rollback_exc)
        finally:
            if safety_extract is not None:
                shutil.rmtree(safety_extract, ignore_errors=True)
        detail = f"Восстановление не удалось: {exc}"
        if rollback_error:
            detail += f"; откат тоже не удался: {rollback_error}"
        raise HTTPException(status_code=500, detail=detail) from exc
    finally:
        shutil.rmtree(extracted, ignore_errors=True)

    return {
        "ok": True,
        "restored": payload.filename,
        "safety": safety,
        "status": status,
    }
