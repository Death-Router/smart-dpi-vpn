"""HTTP-роутер старого XRAY-API (/api/xray/*): статус, подписка, переключение."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import main as m
from app.xray import XrayError

router = APIRouter()


def _registry_sync(label: str, fn) -> None:
    """Синхронизация реестра серверов после действий старой XRAY-вкладки."""
    try:
        fn()
    except Exception as exc:  # noqa: BLE001 - реестр не должен ломать XRAY API
        m.logger.warning("VPN registry sync (%s): %s", label, exc)


class VlessLinkPayload(BaseModel):
    link: str


class XraySubPayload(BaseModel):
    url: str


class XraySwitchPayload(BaseModel):
    index: int


class XrayHealthPayload(BaseModel):
    enabled: bool

@router.get("/api/xray/status")
def xray_status(probe: bool = False) -> dict:
    return m.xray.status(probe=probe)

@router.post("/api/xray/subscription")
def xray_subscription(payload: XraySubPayload) -> dict:
    try:
        result = m.xray.save_subscription(payload.url)
    except XrayError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _registry_sync("subscription", m.vpn_registry_store.sync_current_subscription)
    return result


@router.post("/api/xray/refresh")
def xray_refresh() -> dict:
    try:
        result = m.xray.refresh()
    except XrayError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _registry_sync("refresh", m.vpn_registry_store.sync_current_subscription)
    return result


@router.post("/api/xray/switch")
def xray_switch(payload: XraySwitchPayload) -> dict:
    try:
        result = m.xray.switch(payload.index)
    except XrayError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # после ручного переключения сразу показываем скорость нового сервера
    try:
        result = {**result, "speed": m.xray.bench()}
    except XrayError as exc:
        m.logger.warning("XRAY: скорость после переключения не замерена: %s", exc)
    except Exception:  # noqa: BLE001 - замер не должен ломать переключение
        m.logger.exception("XRAY: замер скорости после переключения не удался")
    _registry_sync("switch", m.vpn_registry_store.sync_active_from_xray)
    return result


@router.post("/api/xray/import")
def xray_import(payload: VlessLinkPayload) -> dict:
    try:
        result = m.xray.import_link(payload.link)
    except XrayError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _registry_sync("import", lambda: m.vpn_registry_store.sync_current_link(payload.link))
    return result


@router.post("/api/xray/off")
def xray_off() -> dict:
    try:
        return m.xray.off()
    except XrayError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/xray/speed")
def xray_speed() -> dict:
    """Замерить скорость активного сервера (Мбит/с через socks)."""
    try:
        return m.xray.bench()
    except XrayError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/xray/geo")
def xray_geo() -> dict:
    try:
        result = m.xray.detect_countries()
    except XrayError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _registry_sync("geo", m.vpn_registry_store.sync_current_subscription)
    return result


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
