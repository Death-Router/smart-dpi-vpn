"""HTTP-роутер XRAY-совместимого состояния: версии sing-box, health и флажок failover.

Legacy-маршруты /api/xray/{status,subscription,refresh,switch,import,off,speed,geo}
удалены: управление серверами/подписками — через /api/vpn/* (vpn_registry).
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.context import proxy as m
from app.xray import XrayError

router = APIRouter()


class XrayHealthPayload(BaseModel):
    enabled: bool


@router.get("/api/xray/versions")
def xray_versions() -> dict:
    return m.xray.versions()


@router.get("/api/xray/health")
def xray_health() -> dict:
    return m.xray.health()


@router.post("/api/xray/health")
def xray_health_set(payload: XrayHealthPayload) -> dict:
    try:
        return m.xray.set_failover_enabled(payload.enabled)
    except XrayError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
