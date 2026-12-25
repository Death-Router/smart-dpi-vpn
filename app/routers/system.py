"""Системный HTTP-роутер: главная, статус, сервисы, логи, версия, пароль."""
from __future__ import annotations

import ipaddress
import json
import re
import secrets
import threading
import time

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app import main as m
from app.auth import AuthSettings, PasswordValidationError, save_persisted_password
from app.control import ALLOWED_ACTIONS, ControlError
from app.operations import get_operation
from app.presets import DATA_ROOT
from app.services import ServicesError
from app.version import WEB_VERSION, revision

router = APIRouter()

# DNS-мониторинг: пробы выполняет host-скрипт /usr/local/sbin/dns-monitor.py
# (из Docker наружу UDP/53 и TCP/853 недоступны). Результат кэшируется.
DNS_CACHE_TTL = 300.0
_dns_cache: dict = {"at": 0.0, "data": None}
_dns_lock = threading.Lock()


def _dns_monitor(force: bool = False) -> dict:
    with _dns_lock:
        age = time.time() - float(_dns_cache.get("at") or 0.0)
        if not force and _dns_cache.get("data") is not None and age < DNS_CACHE_TTL:
            return {**_dns_cache["data"], "cached": True, "cache_age_sec": int(age)}
        try:
            proc = m.control.run_host(
                "/usr/bin/python3", ["/usr/local/sbin/dns-monitor.py", "--json"], timeout=45
            )
        except Exception as exc:  # noqa: BLE001 - показываем причину в UI
            raise HTTPException(status_code=502, detail=f"dns-monitor: {exc}") from exc
        if proc.returncode != 0:
            detail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-300:]
            raise HTTPException(status_code=502, detail=detail or "dns-monitor вернул ошибку")
        try:
            data = json.loads(proc.stdout or "{}")
        except ValueError as exc:
            raise HTTPException(status_code=502, detail="dns-monitor: неожиданный ответ") from exc
        _dns_cache["data"] = data
        _dns_cache["at"] = time.time()
        return {**data, "cached": False, "cache_age_sec": 0}


class PasswordChangePayload(BaseModel):
    current_password: str
    new_password: str

@router.get("/", include_in_schema=False)
def index() -> Response:
    try:
        html = m.INDEX_FILE.read_text(encoding="utf-8")
    except OSError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    html = html.replace("{{APP_VERSION}}", m.app.version)
    return Response(
        html,
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/api/health")
def health() -> dict:
    return {"status": "ok", "service": m.settings.service, "mode": m.control.mode}


@router.get("/api/operations/{op_id}")
def operation_status(op_id: str) -> dict:
    data = get_operation(op_id)
    if data is None:
        raise HTTPException(status_code=404, detail="операция не найдена")
    return data


@router.get("/api/dns/status")
def dns_status() -> dict:
    return _dns_monitor(force=False)


@router.post("/api/dns/check")
def dns_check() -> dict:
    return _dns_monitor(force=True)


class DnsServerCreate(BaseModel):
    address: str = ""
    name: str = ""
    servers: list[str] = Field(default_factory=list)


class DnsServerAction(BaseModel):
    id: str
    action: str


_DNS_MAX_SERVERS = 4


def _normalize_dns_servers(values: list[str]) -> list[str]:
    if not values:
        raise ValueError("укажите хотя бы один DNS-сервер")
    if len(values) > _DNS_MAX_SERVERS:
        raise ValueError(f"слишком много DNS-серверов (максимум {_DNS_MAX_SERVERS})")
    result: list[str] = []
    for raw in values:
        text = (raw or "").strip()
        if not text or "%" in text:
            raise ValueError(f"некорректный IP-адрес DNS: {raw!r}")
        try:
            addr = ipaddress.ip_address(text)
        except ValueError as exc:
            raise ValueError(f"некорректный IP-адрес DNS: {text}") from exc
        if addr.is_loopback or addr.is_unspecified or addr.is_multicast or addr.is_link_local:
            raise ValueError(
                f"недопустимый DNS-адрес (loopback/0.0.0.0/multicast/link-local): {addr}"
            )
        norm = str(addr)
        if norm not in result:
            result.append(norm)
    return result


def _dns_config_call(args: list[str], timeout: float) -> dict:
    try:
        proc = m.control.run_host(
            "/usr/bin/python3",
            ["/usr/local/sbin/dns-config.py", *args],
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001 - показываем причину в UI
        raise HTTPException(status_code=502, detail=f"dns-config: {exc}") from exc
    raw = (proc.stdout or "").strip()
    data: dict = {}
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                data = parsed
        except ValueError:
            data = {}
    if proc.returncode != 0 or data.get("ok") is False:
        detail = str(data.get("error") or "").strip()
        if not detail:
            detail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-300:]
        code = 400 if data.get("kind") == "bad" else 502
        raise HTTPException(status_code=code, detail=detail or "dns-config вернул ошибку")
    if not data:
        raise HTTPException(status_code=502, detail="dns-config: неожиданный ответ")
    return data


def _parse_dns_server_create(payload: DnsServerCreate) -> tuple[str, list[str]]:
    raw = (payload.address or "").strip()
    name = (payload.name or "").strip()
    servers = list(payload.servers or [])
    if raw:
        if ";" in raw:
            left, right = raw.split(";", 1)
            if left.strip() and not name:
                name = left.strip()
            raw = right.strip()
        if not servers and raw:
            servers = [part for part in re.split(r"[\s,]+", raw) if part]
    if not servers:
        raise ValueError("укажите IP DNS-серверов через запятую")
    if len(servers) > _DNS_MAX_SERVERS:
        raise ValueError(f"слишком много DNS-серверов (максимум {_DNS_MAX_SERVERS})")
    normalized: list[str] = []
    for value in servers:
        part = (value or "").strip()
        if not part or "%" in part:
            raise ValueError(f"некорректный IP-адрес DNS: {value!r}")
        try:
            addr = ipaddress.ip_address(part)
        except ValueError as exc:
            raise ValueError(f"некорректный IP-адрес DNS: {part}") from exc
        if addr.is_loopback or addr.is_unspecified or addr.is_multicast or addr.is_link_local:
            raise ValueError(
                f"недопустимый DNS-адрес (loopback/0.0.0.0/multicast/link-local): {addr}"
            )
        norm = str(addr)
        if norm not in normalized:
            normalized.append(norm)
    name = " ".join(name.split())[:64].lstrip("- ").strip()
    return name, normalized


@router.get("/api/dns/servers")
def dns_servers_list() -> dict:
    return _dns_config_call(["list"], timeout=20.0)


@router.post("/api/dns/servers")
def dns_servers_add(payload: DnsServerCreate) -> dict:
    try:
        name, servers = _parse_dns_server_create(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    data = _dns_config_call(["add", name, *servers], timeout=20.0)
    m.logger.info("DNS-сервер добавлен через UI: %s", ", ".join(servers))
    return data


@router.post("/api/dns/servers/action")
def dns_servers_action(payload: DnsServerAction) -> dict:
    action = (payload.action or "").strip().lower()
    if action not in ("activate", "delete", "check"):
        raise HTTPException(status_code=400, detail=f"неизвестное действие: {action!r}")
    profile_id = (payload.id or "").strip()
    if not profile_id or len(profile_id) > 128:
        raise HTTPException(status_code=400, detail="некорректный id DNS-сервера")
    data = _dns_config_call([action, profile_id], timeout=60.0)
    if action == "activate":
        with _dns_lock:
            _dns_cache.update(at=0.0, data=None)
        m.logger.info("DNS-сервер активирован через UI: %s", profile_id)
    return data


@router.get("/api/status")
def status() -> dict:
    try:
        return m.control.status()
    except ControlError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/api/service/{action}")
def service_action(action: str) -> dict:
    if action not in ALLOWED_ACTIONS:
        raise HTTPException(
            status_code=400, detail=f"Недопустимое действие: {action}"
        )
    try:
        return m.control.action(action)
    except ControlError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/api/logs")
def logs(lines: int = 200) -> dict:
    try:
        return m.control.logs(lines)
    except ControlError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/api/version")
def version_info() -> dict:
    payload: dict = {
        "updater_available": True,
        "web_version": WEB_VERSION,
        "web_revision": revision(),
        "user": m.AUTH.user,
        "auth_enabled": m.AUTH.enabled,
    }
    try:
        payload.update(m.control.version())
    except ControlError as exc:
        payload.update({"version": None, "raw": None, "error": str(exc)})
    return payload


@router.get("/api/services")
def services_status() -> dict:
    return m.services.status()


@router.post("/api/services/{unit}/{action}")
def services_action(unit: str, action: str) -> dict:
    try:
        return m.services.action(unit, action)
    except ServicesError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

@router.post("/api/auth/password")
def auth_change_password(payload: PasswordChangePayload) -> dict:
    with m._auth_lock:
        if not m.AUTH.enabled:
            raise HTTPException(status_code=400, detail="Авторизация отключена")
        if not secrets.compare_digest(
            payload.current_password.encode("utf-8"),
            m.AUTH.password.encode("utf-8"),
        ):
            raise HTTPException(status_code=400, detail="Неверный текущий пароль")
        try:
            save_persisted_password(
                DATA_ROOT,
                m.AUTH.user,
                payload.new_password,
                host_env_path=m.HOST_ROOT / "opt" / "smart-dpi-vpn" / ".env",
            )
        except PasswordValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(
                status_code=500, detail=f"Не удалось сохранить пароль: {exc}"
            ) from exc
        m.AUTH = AuthSettings(user=m.AUTH.user, password=payload.new_password)
        user = m.AUTH.user
    m.logger.info("Пароль пользователя %s изменён через веб-интерфейс", user)
    return {"ok": True, "user": user}
