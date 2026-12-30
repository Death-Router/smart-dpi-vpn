"""HTTP-роутер AmneziaWG: версии инструментов и обновление."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.awg_update import AwgUpdateError, installed_versions
from app.awg_update import check as awg_check
from app.context import proxy as m

router = APIRouter()


class AwgUpdatePayload(BaseModel):
    tools_tag: str | None = None
    go_tag: str | None = None
    tools_sha: str | None = None
    confirm: str = ""

@router.get("/api/awg/update/check")
def awg_update_check() -> dict:
    try:
        return awg_check(m.control)
    except AwgUpdateError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

@router.get("/api/awg/versions")
def awg_versions() -> dict:
    return installed_versions(m.control)


@router.get("/api/awg/update/status")
def awg_update_status() -> dict:
    return m.awg_updater.status()


@router.post("/api/awg/update", status_code=202)
def awg_update_run(payload: AwgUpdatePayload) -> dict:
    if payload.confirm != "UPDATE":
        raise HTTPException(status_code=400, detail="Для обновления введите UPDATE")
    try:
        return m.awg_updater.start(payload.tools_tag, payload.go_tag, payload.tools_sha)
    except AwgUpdateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
