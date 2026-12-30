"""HTTP-роутер VPN-серверов: реестр, источники, действия, восстановление интернета."""
from __future__ import annotations

import re
from collections.abc import Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.context import proxy as m
from app.xray import XrayError

router = APIRouter()


def _registry_sync(label: str, fn: Callable[[], object]) -> None:
    """Синхронизация реестра после geo-детекта XRAY: ошибки не должны ломать API."""
    try:
        fn()
    except Exception as exc:  # noqa: BLE001 - реестр не должен ломать XRAY API
        m.logger.warning("VPN registry sync (%s): %s", label, exc)


class VpnSourceCreate(BaseModel):
    kind: str = "auto"
    url: str = ""
    link: str = ""
    address: str = ""
    config: str = ""
    filename: str = ""
    label: str = ""
    auto_refresh_hours: int | None = None
    hwid: str = ""


class VpnSourceRef(BaseModel):
    id: str


class VpnServerAction(BaseModel):
    id: str
    action: str
    favorite: bool | None = None


class VpnServerGeo(BaseModel):
    id: str


@router.get("/api/vpn/servers")
def vpn_servers_get() -> dict:
    # сверяем active с фактическим active/active-meta (автоподбор vless-switch,
    # failover watchdog'а и т.п.), затем отдаём реестр
    m.vpn_registry_store.sync_active_from_xray()
    return m.vpn_registry_store.payload(run_prune=True)


@router.post("/api/vpn/sources")
def vpn_sources_add(payload: VpnSourceCreate) -> dict:
    address = (payload.address or payload.url or payload.link or "").strip()
    kind = (payload.kind or "auto").strip().lower()
    raw_config = payload.config or ""
    if not raw_config and (kind in ("awg", "awg_config") or address.lstrip().lower().startswith("[interface]")):
        raw_config = address
        kind = "awg_config"
    try:
        if kind in ("", "auto", "detect"):
            if raw_config or address.lstrip().lower().startswith("[interface]"):
                raw_config = raw_config or address
                kind = ("yaml_config" if re.search(r"(?m)^\s*proxies\s*:", raw_config)
                        else "awg_config")
            else:
                kind = m.vpn_registry_store.detect_source(address)
        if kind in ("awg", "awg_config"):
            sid = m.vpn_registry_store.add_awg_config(raw_config, payload.label)
            return {"ok": True, "source_id": sid, "source_kind": "awg_config",
                    **m.vpn_registry_store.payload(run_prune=True)}
        if kind in ("yaml", "yaml_config", "clash", "clash_yaml"):
            sid = m.vpn_registry_store.add_uploaded_subscription(
                payload.filename or "", raw_config, payload.label)
        elif kind == "manual_link":
            sid = m.vpn_registry_store.add_manual_link(payload.link or address, payload.label)
            return {"ok": True, "source_id": sid, "source_kind": "manual_link",
                    **m.vpn_registry_store.payload(run_prune=True)}
        elif kind == "subscription":
            sid = m.vpn_registry_store.add_subscription(
                payload.url or address, payload.label, payload.auto_refresh_hours,
                hwid=payload.hwid)
        else:
            raise ValueError(f"неизвестный тип источника: {kind!r}")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    stats: dict = {}
    try:
        stats = m.vpn_registry_store.refresh_subscription(sid, m.control.run_host)
    except Exception as exc:  # noqa: BLE001 - источник сохранён, покажем ошибку
        stats = {"error": str(exc)}
    return {"ok": "error" not in stats, "source_id": sid, "source_kind": "subscription",
            "refresh": stats, **m.vpn_registry_store.payload(run_prune=True)}


@router.post("/api/vpn/sources/refresh")
def vpn_sources_refresh(payload: VpnSourceRef) -> dict:
    try:
        stats = m.vpn_registry_store.refresh_subscription(payload.id, m.control.run_host)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"ok": True, "refresh": stats, **m.vpn_registry_store.payload(run_prune=True)}


@router.post("/api/vpn/sources/remove")
def vpn_sources_remove(payload: VpnSourceRef) -> dict:
    try:
        result = m.vpn_registry_store.remove_source(payload.id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, **result, **m.vpn_registry_store.payload(run_prune=True)}


@router.post("/api/vpn/servers/action")
def vpn_servers_action(payload: VpnServerAction) -> dict:
    try:
        if payload.action == "favorite":
            m.vpn_registry_store.favorite_server(payload.id, bool(payload.favorite))
            result: dict = {"ok": True}
        elif payload.action == "activate":
            result = m.vpn_registry_store.activate_server(payload.id, m.control.run_host)
        elif payload.action == "delete":
            result = m.vpn_registry_store.delete_server(payload.id)
        elif payload.action == "deactivate":
            result = m.vpn_registry_store.deactivate_vpn(m.control.run_host)
        else:
            raise ValueError(f"неизвестное действие: {payload.action!r}")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - ошибка переключения
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {**result, **m.vpn_registry_store.payload(run_prune=True)}


@router.post("/api/vpn/servers/ping")
def vpn_servers_ping() -> dict:
    try:
        result = m.vpn_registry_store.ping_servers(m.control.run_host)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"ok": True, **result, **m.vpn_registry_store.payload()}


@router.post("/api/vpn/servers/speed")
def vpn_servers_speed() -> dict:
    try:
        result = m.xray.bench()
    except XrayError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    m.vpn_registry_store.set_active_speed(result)
    return {"ok": True, "bench": result, **m.vpn_registry_store.payload()}


@router.post("/api/vpn/servers/geo")
def vpn_servers_geo(payload: VpnServerGeo | None = None) -> dict:
    if payload is not None:
        try:
            result = m.vpn_registry_store.detect_server_country(payload.id, m.control.run_host)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - ошибка GeoIP/хоста
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"ok": True, "detected": result, **m.vpn_registry_store.payload()}
    try:
        result = m.xray.detect_countries()
    except XrayError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _registry_sync("geo", m.vpn_registry_store.sync_current_subscription)
    return {"ok": True, "detected": result, **m.vpn_registry_store.payload()}


@router.post("/api/vpn/restore-internet")
def vpn_restore_internet() -> dict:
    """Аварийно вернуть штатный прямой интернет: стоп VPN/relay/ядра, снять hold.

    Тот же путь, что «Отключить» у сервера (deactivate_vpn): скрипт
    vpn-restore-internet.sh + active→reserve в реестре + vless/active=off.
    Иначе UI по старому active-файлу снова показал бы сервер активным, а
    watchdog/автообновление подписки подняли бы туннель обратно.
    """
    try:
        result = m.vpn_registry_store.deactivate_vpn(m.control.run_host)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail=f"не удалось восстановить штатный интернет: {exc}",
        ) from exc
    return {
        **result,
        "message": "Штатный интернет восстановлен",
        **m.vpn_registry_store.payload(run_prune=True),
    }
