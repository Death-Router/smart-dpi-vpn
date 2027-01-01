"""HTTP-роутер /api/split/*: состояние и управление split-монитором."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.context import proxy as m
from app.split import SplitError

router = APIRouter()


class SplitTextPayload(BaseModel):
    text: str

@router.get("/api/split/status")
def split_status() -> dict:
    # Только состояние AmneziaWG/детектора: страна, endpoint и трафик в шапке
    # относятся к AWG-туннелю, даже когда активен VLESS-транспорт.
    try:
        return m.split.status()
    except SplitError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/api/split/check")
def split_check() -> dict:
    try:
        return m.split.check()
    except SplitError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/api/split/logs")
def split_logs(tag: str = "smart", lines: int = 200) -> dict:
    try:
        return m.split.logs(tag, lines)
    except SplitError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/split/health")
def split_health() -> dict:
    try:
        return m.split.health()
    except SplitError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/api/split/tunnel/restart")
def split_tunnel_restart() -> dict:
    try:
        return m.split.restart_tunnel()
    except SplitError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/api/split/service/{action}")
def split_service(action: str) -> dict:
    try:
        return m.split.service_action(action)
    except SplitError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/split/hopeless")
def split_get_hopeless() -> dict:
    try:
        return m.vpn_lists_store.load_manual_hopeless()
    except Exception as exc:  # noqa: BLE001 - ошибка БД/хранилища
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.put("/api/split/hopeless")
def split_put_hopeless(payload: SplitTextPayload) -> dict:
    try:
        result = m.vpn_lists_store.save_manual_hopeless(payload.text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - ошибка БД/хранилища
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    # ручной список «не проверять» общий: relay/VPN-ядро тоже должны его видеть
    result["core_applied"] = m.vpn_lists_store.apply_core(m.control.run_host)
    return result
