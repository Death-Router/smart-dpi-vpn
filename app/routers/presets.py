"""HTTP-роутер пресетов zapret2: /api/presets*."""
from __future__ import annotations

import json
import logging
import queue
import threading
from collections.abc import Callable, Iterator

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app import db_store
from app import main as m
from app.presets import (
    DATA_ROOT,
    MAX_PRESET_BYTES,
    MAX_ZIP_BYTES,
    PresetError,
    PresetNotFound,
    check_remote_presets,
    convert_preset,
    copy_preset,
    delete_preset,
    import_zip,
    list_presets,
    list_remote_sources,
    list_sets,
    normalize_set,
    read_preset,
    save_preset,
    sync_remote_presets,
)
from app.presets import get_active as get_active_preset
from app.routers.config import _apply_strategy_set
from app.strategies import Strategy, StrategyError, StrategySet, serialize_strategy_set
from app.validator import DryRunError

router = APIRouter()
logger = logging.getLogger("zapret2.web.presets")


class PresetNamePayload(BaseModel):
    name: str
    set: str = "local"


class PresetCopyPayload(BaseModel):
    name: str
    new_name: str
    set: str = "local"


class PresetContentPayload(BaseModel):
    content: str


class PresetApplyPayload(BaseModel):
    name: str
    set: str = "local"
    restart: bool = False


class PresetSyncPayload(BaseModel):
    source: str
    overwrite: bool = False


class PresetCheckPayload(BaseModel):
    source: str

async def read_upload(upload: UploadFile, limit: int) -> bytes:
    """Читать загрузку частями и прервать, как только она превысит limit."""
    chunks: list[bytes] = []
    total = 0
    while chunk := await upload.read(m._READ_CHUNK):
        total += len(chunk)
        if total > limit:
            raise HTTPException(
                status_code=413,
                detail=f"Файл слишком большой (лимит {limit} байт)",
            )
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/api/presets/convert")
async def preset_convert(file: UploadFile = File(...)) -> dict:
    try:
        payload = await read_upload(file, MAX_PRESET_BYTES)
    except OSError as exc:
        raise HTTPException(
            status_code=400, detail=f"Не удалось прочитать файл: {exc}"
        ) from exc
    try:
        return await run_in_threadpool(
            convert_preset, payload, file.filename or "preset.txt"
        )
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _preview_preset_db(name: str, set_id: str = "local") -> dict:
    try:
        info = db_store.preview_data(name, set_id)
    except PresetNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if info["missing"]:
        raise HTTPException(
            status_code=400,
            detail="Не хватает файлов: " + ", ".join(info["missing"][:20]),
        )
    candidate = StrategySet(
        global_lines=info["global_lines"],
        strategies=[
            Strategy(item["name"], item["lines"])
            for item in info["strategies"]
        ],
    )
    try:
        strategy_text = serialize_strategy_set(
            StrategySet(global_lines=[], strategies=candidate.strategies)
        )
    except StrategyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        dry = m.dry_run.validate(
            candidate.global_lines, strategy_text.splitlines()
        )
    except DryRunError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    lua = {
        "ok": True,
        "skipped": True,
        "label": "lua-init",
        "output": "в предпросмотре Lua не исполняется (проверка — при применении)",
    }
    return {
        **info,
        "validation": dry,
        "validation_lua": lua,
    }


def _preview_preset(name: str, set_id: str = "local") -> dict:
    if db_store.enabled():
        return _preview_preset_db(name, set_id)
    try:
        info = read_preset(name, set_id)
    except PresetNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if info["missing"]:
        raise HTTPException(
            status_code=400,
            detail="Не хватает файлов: "
            + ", ".join(info["missing"][:20]),
        )

    try:
        converted = convert_preset(info["content"].encode("utf-8"), name)
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    candidate = StrategySet(
        global_lines=converted["global_lines"],
        strategies=[
            Strategy(item["name"], item["lines"])
            for item in converted["strategies"]
        ],
    )
    try:
        strategy_text = serialize_strategy_set(
            StrategySet(global_lines=[], strategies=candidate.strategies)
        )
    except StrategyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        dry = m.dry_run.validate(
            candidate.global_lines, strategy_text.splitlines()
        )
        # Предпросмотр не исполняет Lua из пресета: `--lua-init=@…` — это
        # выполнение кода от root на роутере, а предпросмотр должен быть
        # без побочных эффектов. Lua проверяется при применении/импорте.
        lua = {
            "ok": True,
            "skipped": True,
            "label": "lua-init",
            "output": "в предпросмотре Lua не исполняется (проверка — при применении)",
        }
    except DryRunError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        **converted,
        "missing": info["missing"],
        "validation": dry,
        "validation_lua": lua,
    }


@router.get("/api/presets")
def presets_list(set_id: str = Query("", alias="set")) -> dict:
    if db_store.enabled():
        return db_store.presets_index(
            normalize_set(set_id) if set_id else None
        )
    return {
        "presets": list_presets(normalize_set(set_id) if set_id else None),
        "sets": list_sets(),
        "active": get_active_preset(),
        "data_root": str(DATA_ROOT),
        "sources": list_remote_sources(),
    }


@router.get("/api/presets/sources")
def presets_sources() -> dict:
    return {"sources": list_remote_sources()}


@router.post("/api/presets/check")
async def preset_check(payload: PresetCheckPayload) -> dict:
    try:
        return await run_in_threadpool(check_remote_presets, payload.source)
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _stream_preset_task(
    worker: Callable[[Callable[[dict], None]], dict],
) -> StreamingResponse:
    """Запустить задачу в фоне и отдавать её подзадачи потоком NDJSON."""

    def events() -> Iterator[str]:
        channel: queue.Queue[dict | None] = queue.Queue()
        outcome: dict[str, object] = {}

        def run() -> None:
            try:
                outcome["result"] = worker(channel.put)
            except Exception as exc:  # noqa: BLE001
                outcome["error"] = str(exc) or exc.__class__.__name__
            finally:
                channel.put(None)

        worker_thread = threading.Thread(
            target=run, name="preset-task", daemon=True
        )
        worker_thread.start()
        while True:
            event = channel.get()
            if event is None:
                break
            yield json.dumps({"type": "progress", **event}, ensure_ascii=False) + "\n"
        worker_thread.join(timeout=5)
        if "error" in outcome:
            yield (
                json.dumps(
                    {"type": "error", "message": outcome["error"]},
                    ensure_ascii=False,
                )
                + "\n"
            )
        else:
            yield (
                json.dumps(
                    {"type": "result", "data": outcome.get("result")},
                    ensure_ascii=False,
                )
                + "\n"
            )

    return StreamingResponse(events(), media_type="application/x-ndjson")


@router.post("/api/presets/check/stream")
def preset_check_stream(payload: PresetCheckPayload) -> StreamingResponse:
    """Проверка источника с потоковой отдачей подзадач (NDJSON)."""
    return _stream_preset_task(
        lambda emit: check_remote_presets(payload.source, progress=emit)
    )


def _db_sync_import(result: dict, default_set: str | None = None) -> dict:
    if db_store.enabled():
        target_set = result.get("set") or result.get("source") or default_set
        db_store.sync_from_files(preset_set=target_set if isinstance(target_set, str) else None)
    return result


def _import_zip_and_db(
    data: bytes,
    overwrite: bool,
    set_id: str,
    progress: Callable[[dict], None] | None = None,
) -> dict:
    result = import_zip(
        data,
        overwrite,
        _validate_import_preset,
        progress=progress,
        set_id=set_id,
    )
    return _db_sync_import(result, set_id)


def _sync_remote_and_db(
    source: str,
    overwrite: bool,
    progress: Callable[[dict], None] | None = None,
) -> dict:
    result = sync_remote_presets(
        source,
        overwrite,
        _validate_import_preset,
        progress=progress,
    )
    return _db_sync_import(result, source)


@router.post("/api/presets/import/stream")
async def preset_import_stream(
    file: UploadFile = File(...),
    overwrite: bool = Form(False),
    set_id: str = Form("local", alias="set"),
) -> StreamingResponse:
    """Импорт ZIP с потоковой отдачей подзадач (NDJSON)."""
    try:
        data = await read_upload(file, MAX_ZIP_BYTES)
    except OSError as exc:
        raise HTTPException(
            status_code=400, detail=f"Не удалось прочитать ZIP: {exc}"
        ) from exc
    return _stream_preset_task(
        lambda emit: _import_zip_and_db(data, overwrite, set_id, emit)
    )


@router.post("/api/presets/sync/stream")
def preset_sync_stream(payload: PresetSyncPayload) -> StreamingResponse:
    """Импорт источника с потоковой отдачей подзадач (NDJSON)."""
    return _stream_preset_task(
        lambda emit: _sync_remote_and_db(
            payload.source, payload.overwrite, emit
        )
    )


@router.post("/api/presets/sync")
async def preset_sync(payload: PresetSyncPayload) -> dict:
    try:
        return await run_in_threadpool(
            _sync_remote_and_db, payload.source, payload.overwrite
        )
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/presets/{name}")
def preset_read(name: str, set_id: str = Query("local", alias="set")) -> dict:
    try:
        if db_store.enabled():
            return db_store.read_preset(name, set_id)
        return read_preset(name, set_id)
    except PresetNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/api/presets/{name}")
def preset_save(
    name: str,
    payload: PresetContentPayload,
    set_id: str = Query("local", alias="set"),
) -> dict:
    try:
        if db_store.enabled():
            return db_store.save_preset(name, payload.content, set_id)
        return save_preset(name, payload.content, set_id)
    except PresetNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/api/presets/{name}")
def preset_delete(
    name: str, set_id: str = Query("local", alias="set")
) -> dict:
    try:
        if db_store.enabled():
            db_store.delete_preset(name, set_id)
        else:
            delete_preset(name, set_id)
        return {"ok": True, "deleted": name, "set": set_id}
    except PresetNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/presets/copy")
def preset_copy(payload: PresetCopyPayload) -> dict:
    try:
        if db_store.enabled():
            return db_store.copy_preset(
                payload.name, payload.new_name, payload.set
            )
        return copy_preset(payload.name, payload.new_name, payload.set)
    except PresetNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _validate_import_preset(name: str, content: str) -> None:
    """Проверяет импортированный пресет запуском nfqws2 --dry-run."""
    def short(message: object) -> str:
        text = str(message)
        return text[:400] + "…" if len(text) > 400 else text

    try:
        converted = convert_preset(content.encode("utf-8"), name)
    except PresetError as exc:
        raise PresetError(f"конвертация: {short(exc)}") from exc

    candidate = StrategySet(
        global_lines=converted["global_lines"],
        strategies=[
            Strategy(item["name"], item["lines"])
            for item in converted["strategies"]
        ],
    )
    try:
        strategy_text = serialize_strategy_set(
            StrategySet(global_lines=[], strategies=candidate.strategies)
        )
    except StrategyError as exc:
        raise PresetError(f"стратегии: {short(exc)}") from exc

    try:
        result = m.dry_run.validate(
            candidate.global_lines, strategy_text.splitlines()
        )
    except DryRunError as exc:
        raise PresetError(f"nfqws2 dry-run: {short(exc)}") from exc
    if not result.get("ok"):
        raise PresetError(
            "nfqws2 dry-run: "
            + short(result.get("output") or "ошибка")
        )


@router.post("/api/presets/import")
async def preset_import(
    file: UploadFile = File(...),
    overwrite: bool = Form(False),
    set_id: str = Form("local", alias="set"),
) -> dict:
    try:
        data = await read_upload(file, MAX_ZIP_BYTES)
    except OSError as exc:
        raise HTTPException(
            status_code=400, detail=f"Не удалось прочитать ZIP: {exc}"
        ) from exc
    try:
        return await run_in_threadpool(
            _import_zip_and_db,
            data,
            overwrite,
            set_id,
        )
    except PresetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/presets/preview")
def preset_preview(payload: PresetNamePayload) -> dict:
    return _preview_preset(payload.name, payload.set)


@router.post("/api/presets/apply")
def preset_apply(payload: PresetApplyPayload) -> dict:
    preview = _preview_preset(payload.name, payload.set)
    preset_id = f"{normalize_set(payload.set)}/{payload.name}"
    strategies = [
        Strategy(item["name"], item["lines"])
        for item in preview["strategies"]
    ]
    result = _apply_strategy_set(
        preview["global_lines"],
        strategies,
        preview["ports"],
        True,
        payload.restart,
        True,
        validate_lua=True,
        active_preset=preset_id,
    )
    return {
        "preset": preset_id,
        "filename": preview.get("filename"),
        "report": preview.get("report"),
        **result,
    }
