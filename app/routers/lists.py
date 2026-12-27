"""HTTP-роутер списков zapret2: /api/lists*."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import db_store
from app.lists import (
    ListError,
    ListNotFound,
    ListValidationError,
    validate_content,
)
from app.presets import DATA_ROOT

router = APIRouter()

# Публичные точки входа слоя хранения (только SQLite; без файлового fallback).
list_files = db_store.list_files
read_list = db_store.read_list
save_list = db_store.save_list
create_list = db_store.create_list
copy_list = db_store.copy_list
delete_list = db_store.delete_list


class ListContentPayload(BaseModel):
    content: str
    force: bool = False


class ListCreatePayload(BaseModel):
    name: str
    content: str = ""


class ListCopyPayload(BaseModel):
    name: str
    new_name: str


class ListValidatePayload(BaseModel):
    content: str

@router.get("/api/lists")
def lists_index() -> dict:
    return {
        "lists": list_files(),
        "data_root": str(DATA_ROOT),
        "backend": "sqlite",
        "db_path": str(db_store.DB_PATH),
    }


@router.get("/api/lists/{name}")
def list_read(name: str) -> dict:
    try:
        return read_list(name)
    except ListNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ListError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/api/lists/{name}")
def list_save(name: str, payload: ListContentPayload) -> dict:
    try:
        return save_list(name, payload.content, force=payload.force)
    except ListNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ListValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ListError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/lists/validate")
def list_validate(payload: ListValidatePayload) -> dict:
    return validate_content(payload.content)


@router.post("/api/lists")
def list_create(payload: ListCreatePayload) -> dict:
    try:
        return create_list(payload.name, payload.content)
    except ListValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ListError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/lists/copy")
def list_copy(payload: ListCopyPayload) -> dict:
    try:
        return copy_list(payload.name, payload.new_name)
    except ListNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ListError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/api/lists/{name}")
def list_delete(name: str) -> dict:
    try:
        delete_list(name)
        return {"ok": True, "deleted": name}
    except ListNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ListError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
