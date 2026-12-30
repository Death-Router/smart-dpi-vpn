"""HTTP-роутер списков VPN-ядра: /api/vpn/lists*."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.context import proxy as m

router = APIRouter()


class VpnListRemovePayload(BaseModel):
    list: str
    value: str


class VpnListClearPayload(BaseModel):
    list: str


class VpnManualPayload(BaseModel):
    domains: str = ""
    ips: str = ""


@router.get("/api/vpn/lists")
def vpn_lists_get() -> dict:
    return m.vpn_lists_store.load_lists()


@router.post("/api/vpn/lists/remove")
def vpn_lists_remove(payload: VpnListRemovePayload) -> dict:
    try:
        result = m.vpn_lists_store.remove_entry(payload.list, payload.value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    applied = m.vpn_lists_store.apply_core(m.control.run_host)
    return {"ok": True, **result, "applied": applied,
            "lists": m.vpn_lists_store.load_lists()}


@router.post("/api/vpn/lists/clear")
def vpn_lists_clear(payload: VpnListClearPayload) -> dict:
    try:
        result = m.vpn_lists_store.clear_list(payload.list)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    applied = m.vpn_lists_store.apply_core(m.control.run_host)
    return {"ok": True, **result, "applied": applied,
            "lists": m.vpn_lists_store.load_lists()}


@router.put("/api/vpn/lists/manual")
def vpn_lists_manual(payload: VpnManualPayload) -> dict:
    try:
        result = m.vpn_lists_store.save_manual(payload.domains, payload.ips)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    applied = m.vpn_lists_store.apply_core(m.control.run_host)
    return {"ok": True, **result, "applied": applied,
            "lists": m.vpn_lists_store.load_lists()}
