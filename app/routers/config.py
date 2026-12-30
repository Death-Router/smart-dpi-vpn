"""HTTP-роутер конфигурации zapret2 и стратегий: /api/config*, /api/strategies*."""
from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app import db_store
from app.config_model import ConfigModel
from app.config_schema import GROUPS, SchemaError, param_meta, validate_value
from app.config_store import ConfigError, ConfigNotFound
from app.context import proxy as m
from app.control import ControlError
from app.presets import clear_active as _file_clear_active
from app.presets import set_active as _file_set_active


def clear_active_preset() -> None:
    if db_store.enabled():
        db_store.clear_active()
    else:
        _file_clear_active()


def set_active_preset(ref: str | None) -> None:
    if db_store.enabled():
        db_store.set_active(ref)
    elif ref:
        _file_set_active(ref)
    else:
        _file_clear_active()
from app.strategies import (
    Strategy,
    StrategyError,
    StrategySet,
    merge_ports,
    parse_strategy_options,
    serialize_strategy_set,
    summarize,
    validate_global_lines,
    validate_port_spec,
)
from app.validator import DryRunError

router = APIRouter()
logger = logging.getLogger("zapret2.web.config")


class ConfigPayload(BaseModel):
    content: str

class ConfigValuesPayload(BaseModel):
    updates: dict[str, dict]

class StrategyItem(BaseModel):
    name: str = ""
    lines: list[str]

class StrategiesPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    global_lines: list[str] | None = None
    strategies: list[StrategyItem]
    ports: dict[str, str] | None = None
    merge_ports: bool = True
    restart: bool = False
    validate_options: bool = Field(default=True, alias="validate")

class StrategiesValidatePayload(BaseModel):
    global_lines: list[str] | None = None
    strategies: list[StrategyItem]

@router.get("/api/config")
def config_read() -> dict:
    try:
        return m.config_store.read()
    except ConfigNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConfigError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


def _ensure_not_updating() -> None:
    if m.updater.status().get("running"):
        raise HTTPException(
            status_code=409,
            detail="Идёт обновление zapret2; изменение конфига временно заблокировано",
        )


@router.put("/api/config")
def config_write(payload: ConfigPayload) -> dict:
    _ensure_not_updating()
    try:
        result = m.config_store.write(payload.content)
    except ConfigNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    clear_active_preset()
    if db_store.enabled():
        try:
            db_store.clear_active()
            db_store.sync_working_from_config(result["content"])
        except Exception:  # noqa: BLE001
            logger.exception("не удалось синхронизировать рабочую БД из конфига")
    return result


def _read_config_or_raise() -> dict:
    try:
        return m.config_store.read()
    except ConfigNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConfigError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/api/config/schema")
def config_schema() -> dict:
    data = _read_config_or_raise()
    model = ConfigModel(data["content"])
    params = []
    for entry in model.unique_entries():
        meta = param_meta(entry.name, entry)
        params.append(
            {
                "name": entry.name,
                "group": meta["group"],
                "label": meta["label"],
                "type": meta["type"],
                "options": meta.get("options"),
                "min": meta.get("min"),
                "max": meta.get("max"),
                "hint": meta.get("hint", ""),
                "doc": entry.comments,
                "value": entry.value,
                "active": entry.active,
                "multiline": entry.multiline,
                "can_disable": meta.get("can_disable", True),
                "required": meta.get("required", False),
            }
        )
    return {
        "groups": GROUPS,
        "params": params,
        "path": data["path"],
        "source": "https://github.com/bol-van/zapret2/blob/master/config.default",
    }


@router.put("/api/config/values")
def config_values(payload: ConfigValuesPayload) -> dict:
    if len(payload.updates) > 200:
        raise HTTPException(status_code=400, detail="Слишком много изменений")
    _ensure_not_updating()

    with m.config_store._lock:
        data = _read_config_or_raise()
        model = ConfigModel(data["content"])
        normalized: dict[str, dict] = {}

        for name, change in payload.updates.items():
            entry = model.by_name.get(name)
            if entry is None:
                raise HTTPException(
                    status_code=400, detail=f"Неизвестный параметр: {name}"
                )
            meta = param_meta(name, entry)
            enabled = bool(change.get("enabled", entry.active))
            raw_value = change.get("value", entry.value)
            if raw_value is None:
                raise HTTPException(
                    status_code=400, detail=f"{name}: значение не задано"
                )
            value = str(raw_value)
            try:
                validate_value(name, value, meta)
            except SchemaError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if not enabled and not meta.get("can_disable", True):
                raise HTTPException(
                    status_code=400,
                    detail=f"Параметр {name} нельзя отключить",
                )
            normalized[name] = {"value": value, "enabled": enabled}

        new_text = model.apply(normalized)
        if new_text == data["content"]:
            return {
                "ok": True,
                "changed": False,
                "applied": [],
                **data,
            }

        try:
            result = m.config_store.write(new_text)
        except ConfigNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    if "NFQWS2_OPT" in normalized:
        clear_active_preset()
    if db_store.enabled() and any(
        key in normalized
        for key in ("NFQWS2_OPT", "NFQWS2_PORTS_TCP", "NFQWS2_PORTS_UDP")
    ):
        try:
            if "NFQWS2_OPT" in normalized:
                db_store.clear_active()
            db_store.sync_working_from_config(result["content"])
        except Exception:  # noqa: BLE001
            logger.exception("не удалось синхронизировать рабочую БД из параметров")

    return {
        "ok": True,
        "changed": True,
        "applied": sorted(normalized),
        **result,
    }


def _current_strategy_set() -> tuple[dict, ConfigModel, StrategySet]:
    data = _read_config_or_raise()
    model = ConfigModel(data["content"])
    entry = model.by_name.get("NFQWS2_OPT")
    if entry is None:
        raise HTTPException(
            status_code=404, detail="Параметр NFQWS2_OPT не найден"
        )
    return data, model, parse_strategy_options(entry.value)


def _strategy_items(strategy_set: StrategySet) -> list[dict]:
    return [
        {
            "index": index,
            "name": strategy.name,
            "lines": strategy.lines,
            "summary": summarize(strategy),
        }
        for index, strategy in enumerate(strategy_set.strategies)
    ]


def _ports_from_model(model: ConfigModel) -> dict:
    def get(name: str) -> str:
        entry = model.by_name.get(name)
        return entry.value if entry else ""

    return {"tcp": get("NFQWS2_PORTS_TCP"), "udp": get("NFQWS2_PORTS_UDP")}


def _build_strategy_set(
    payload_global_lines: list[str] | None,
    items: list[StrategyItem],
    current: StrategySet,
) -> StrategySet:
    global_lines = (
        current.global_lines
        if payload_global_lines is None
        else list(payload_global_lines)
    )
    return StrategySet(
        global_lines=global_lines,
        strategies=[Strategy(item.name, list(item.lines)) for item in items],
    )


@router.get("/api/strategies")
def strategies_read() -> dict:
    data, model, strategy_set = _current_strategy_set()
    return {
        "path": data["path"],
        "global_lines": strategy_set.global_lines,
        "strategies": _strategy_items(strategy_set),
        "ports": _ports_from_model(model),
        "validation_available": m.dry_run.available,
        "backend": "sqlite" if db_store.enabled() else "files",
    }


@router.post("/api/strategies/validate")
def strategies_validate(payload: StrategiesValidatePayload) -> dict:
    if not payload.strategies:
        raise HTTPException(
            status_code=400, detail="Нужна хотя бы одна стратегия"
        )
    _, _, current = _current_strategy_set()
    candidate = _build_strategy_set(
        payload.global_lines, payload.strategies, current
    )
    try:
        validate_global_lines(candidate.global_lines)
        strategy_text = serialize_strategy_set(
            StrategySet(global_lines=[], strategies=candidate.strategies)
        )
    except StrategyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        return m.dry_run.validate(
            candidate.global_lines, strategy_text.splitlines()
        )
    except DryRunError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _apply_strategy_set(
    global_lines: list[str] | None,
    strategies: list[Strategy],
    ports: dict[str, str] | None,
    merge_ports_enabled: bool,
    restart: bool,
    validate: bool,
    validate_lua: bool = False,
    active_preset: str | None = None,
) -> dict:
    if not strategies:
        raise HTTPException(
            status_code=400, detail="Нужна хотя бы одна стратегия"
        )
    _ensure_not_updating()

    data, model, current_set = _current_strategy_set()
    resolved_globals = (
        current_set.global_lines
        if global_lines is None
        else list(global_lines)
    )
    candidate = StrategySet(
        global_lines=resolved_globals, strategies=list(strategies)
    )

    db_mode = db_store.enabled()
    if db_mode:
        # В конфиге пути уже ведут в current_strategy; для проверки и
        # сохранения в БД возвращаем канонические пути data_root.
        mat_root = str(db_store.MATERIALIZE_DIR).rstrip("/\\")
        src_root = str(db_store.DATA_ROOT).rstrip("/\\")
        def canonical_line(line: str) -> str:
            if not mat_root or mat_root == src_root:
                return line
            out = line
            for sep in ("/", "\\"):
                out = out.replace(mat_root + sep, src_root + sep)
            return out
        candidate = StrategySet(
            global_lines=[canonical_line(line) for line in candidate.global_lines],
            strategies=[
                Strategy(item.name, [canonical_line(line) for line in item.lines])
                for item in candidate.strategies
            ],
        )

    try:
        validate_global_lines(candidate.global_lines)
        option_text = serialize_strategy_set(candidate)
        strategy_text = serialize_strategy_set(
            StrategySet(global_lines=[], strategies=candidate.strategies)
        )
    except StrategyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    validation = {"ok": True, "skipped": True, "output": ""}
    if validate:
        try:
            validation = m.dry_run.validate(
                candidate.global_lines, strategy_text.splitlines()
            )
        except DryRunError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    validation_lua = {"ok": True, "skipped": True, "output": ""}
    if validate_lua:
        try:
            validation_lua = m.dry_run.validate_lua(candidate.global_lines)
        except DryRunError as exc:
            raise HTTPException(
                status_code=400, detail=f"Lua init: {exc}"
            ) from exc

    updates: dict[str, dict] = {
        "NFQWS2_OPT": {"value": option_text, "enabled": True}
    }
    ports_input = ports or {}
    for key, param in (
        ("tcp", "NFQWS2_PORTS_TCP"),
        ("udp", "NFQWS2_PORTS_UDP"),
    ):
        if key not in ports_input:
            continue
        entry = model.by_name.get(param)
        if entry is None:
            continue
        try:
            if merge_ports_enabled:
                value = merge_ports(
                    entry.value, str(ports_input.get(key) or "")
                )
            else:
                value = validate_port_spec(str(ports_input.get(key) or ""))
        except StrategyError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        updates[param] = {"value": value, "enabled": True}

    with m.config_store._lock:
        _ensure_not_updating()
        latest = _read_config_or_raise()
        if latest["content"] != data["content"]:
            raise HTTPException(
                status_code=409,
                detail="Конфиг изменился во время проверки; повторите сохранение",
            )
        snapshot = None
        if db_mode:
            snapshot = db_store.snapshot_working_state()
            try:
                db_store.store_working_strategy_set(
                    list(candidate.global_lines),
                    list(candidate.strategies),
                )
                db_store.materialize_current()
                db_text = db_store.render_working_option_text()
                updates["NFQWS2_OPT"] = {"value": db_text, "enabled": True}
            except Exception as exc:  # noqa: BLE001
                try:
                    if snapshot is not None:
                        db_store.restore_working_state(snapshot)
                except Exception:  # noqa: BLE001
                    logger.exception("не удалось откатить рабочую БД")
                raise HTTPException(
                    status_code=400,
                    detail=f"Материализация ассетов: {exc}",
                ) from exc
        new_config = model.apply(updates)
        changed = new_config != data["content"]
        if changed:
            try:
                result = m.config_store.write(new_config)
            except ConfigNotFound as exc:
                if db_mode and snapshot is not None:
                    try:
                        db_store.restore_working_state(snapshot)
                        db_store.materialize_current()
                    except Exception:  # noqa: BLE001
                        logger.exception("не удалось откатить рабочую БД")
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except ConfigError as exc:
                if db_mode and snapshot is not None:
                    try:
                        db_store.restore_working_state(snapshot)
                        db_store.materialize_current()
                    except Exception:  # noqa: BLE001
                        logger.exception("не удалось откатить рабочую БД")
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        else:
            result = latest
        if db_mode:
            try:
                db_store.set_working_ports(
                    _ports_from_model(ConfigModel(result["content"]))
                )
            except Exception:  # noqa: BLE001
                logger.exception("не удалось сохранить порты рабочего набора")

    if active_preset is not None:
        set_active_preset(active_preset)
        if db_mode:
            try:
                db_store.set_active(active_preset)
            except Exception:  # noqa: BLE001
                logger.exception("не удалось сохранить активный пресет в БД")
    elif changed:
        clear_active_preset()
        if db_mode:
            try:
                db_store.clear_active()
            except Exception:  # noqa: BLE001
                logger.exception("не удалось сбросить активный пресет в БД")

    model_after = ConfigModel(result["content"])
    entry_after = model_after.by_name.get("NFQWS2_OPT")
    strategy_set_after = (
        parse_strategy_options(entry_after.value)
        if entry_after
        else StrategySet()
    )
    response: dict = {
        "ok": True,
        "changed": changed,
        "path": result["path"],
        "global_lines": strategy_set_after.global_lines,
        "strategies": _strategy_items(strategy_set_after),
        "ports": _ports_from_model(model_after),
        "validation": validation,
        "validation_lua": validation_lua,
    }
    if changed:
        response["size"] = result.get("size")
        response["mtime"] = result.get("mtime")
    if db_mode:
        response["backend"] = "sqlite"
    if restart and changed:
        try:
            response["status"] = m.control.action("restart")
        except ControlError as exc:
            response["restart_error"] = str(exc)
    return response


@router.put("/api/strategies")
def strategies_write(payload: StrategiesPayload) -> dict:
    return _apply_strategy_set(
        None if payload.global_lines is None else list(payload.global_lines),
        [
            Strategy(item.name, list(item.lines))
            for item in payload.strategies
        ],
        payload.ports,
        payload.merge_ports,
        payload.restart,
        payload.validate_options,
        validate_lua=False,
        active_preset=None,
    )
