"""HTTP-роутер настроек VPN-блока: /api/vpn/settings и GeoIP."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.context import proxy as m

router = APIRouter()


class VpnSettingsUpdate(BaseModel):
    fail_policy: str | None = None
    dns_mode: str | None = None
    relay_learn_n: int | None = None
    relay_hopeless_n: int | None = None
    relay_ok_n: int | None = None
    relay_direct_retry_interval: float | None = None
    relay_connect_timeout: float | None = None
    relay_first_byte_timeout: float | None = None
    relay_socks_timeout: float | None = None
    relay_initial_read_timeout: float | None = None
    domain_ttl: int | None = None
    ip_ttl: int | None = None
    hopeless_ttl: int | None = None
    max_targets: int | None = None
    l4_enabled: bool | None = None
    l4_cycle_sec: int | None = None
    l4_fail_n: int | None = None
    l4_bare_fail_n: int | None = None
    l4_ok_n: int | None = None
    l4_hopeless_n: int | None = None
    l4_probe_timeout: int | None = None
    skip_suffixes: list[str] | None = None
    missing_retention_days: int | None = None
    default_auto_refresh_hours: int | None = None
    ping_timeout: float | None = None
    ping_interval_min: int | None = None
    hy2_ping_timeout: float | None = None
    nightly_maintenance: bool | None = None
    nightly_hour: int | None = None
    failover_after: int | None = None
    failover_interval: float | None = None
    failover_tries: int | None = None
    failover_cooldown: float | None = None
    min_speed_mbps: float | None = None
    xray_ping_interval: float | None = None
    xray_ping_timeout: float | None = None
    speed_ttl: int | None = None
    buffer_bytes: int | None = None
    log_max_bytes: int | None = None
    probe_batch: int | None = None
    probe_timeout: int | None = None
    probe_returns: bool | None = None
    health_url: str | None = None
    skip_countries: list[str] | None = None
    geoip_update_days: int | None = None


@router.get("/api/vpn/settings")
def vpn_settings_get() -> dict:
    return m.vpn_settings_store.load_settings()


@router.put("/api/vpn/settings")
def vpn_settings_put(payload: VpnSettingsUpdate) -> dict:
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    try:
        saved = m.vpn_settings_store.save_settings(updates)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    applied = m.vpn_settings_store.apply_settings(m.control.run_host)
    return {"settings": saved, "applied": applied}


@router.get("/api/vpn/geo/status")
def vpn_geo_status() -> dict:
    return m.vpn_settings_store.load_geo_status()


@router.post("/api/vpn/geo/refresh")
def vpn_geo_refresh() -> dict:
    try:
        proc = m.control.run_host(
            "/usr/bin/python3", ["/usr/local/sbin/vpn-core.py", "--geo-refresh"], timeout=90
        )
    except Exception as exc:  # noqa: BLE001 - отдаём причину в UI
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    detail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-400:]
    return {"ok": proc.returncode == 0, "detail": detail,
            "status": m.vpn_settings_store.load_geo_status()}
