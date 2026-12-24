"""Системный HTTP-роутер: главная, статус, сервисы, логи, версия, пароль."""
from __future__ import annotations

import json
import secrets
import threading
import time

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from app import main as m
from app.auth import AuthSettings, PasswordValidationError, save_persisted_password
from app.control import ALLOWED_ACTIONS, ControlError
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


@router.get("/api/dns/status")
def dns_status() -> dict:
    return _dns_monitor(force=False)


@router.post("/api/dns/check")
def dns_check() -> dict:
    return _dns_monitor(force=True)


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
