"""Системный HTTP-роутер: главная, статус, сервисы, логи, версия, пароль."""
from __future__ import annotations

import json
import re
import secrets
import threading
import time

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.auth import AuthSettings, PasswordValidationError, save_persisted_password
from app.context import proxy as m
from app.control import ALLOWED_ACTIONS, ControlError
from app.db_dns import dns_touch_last_check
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


def _sync_dns_check_dates(data: dict) -> None:
    """Обновить даты «проверен» на плитках по времени мониторинга DNS."""
    try:
        dns_touch_last_check(data.get("checked_at"))
    except Exception as exc:  # noqa: BLE001 - мониторинг важнее даты
        m.logger.warning("DNS: не удалось обновить даты проверки: %s", exc)


def _dns_monitor(force: bool = False) -> dict:
    with _dns_lock:
        age = time.time() - float(_dns_cache.get("at") or 0.0)
        if not force and _dns_cache.get("data") is not None and age < DNS_CACHE_TTL:
            cached = _dns_cache["data"]
            _sync_dns_check_dates(cached)
            return {**cached, "cached": True, "cache_age_sec": int(age)}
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
        _sync_dns_check_dates(data)
        return {**data, "cached": False, "cache_age_sec": 0}


class PasswordChangePayload(BaseModel):
    current_password: str
    new_password: str

@router.get("/", include_in_schema=False)
def index() -> Response:
    try:
        html = m.index_file.read_text(encoding="utf-8")
    except OSError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    html = html.replace("{{APP_VERSION}}", m.app_version)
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
    protocol: str = ""
    servers: list[str] = Field(default_factory=list)
    host_ip: str = ""
    pins: list[str] = Field(default_factory=list)
    dnssec: bool = False
    test_host: str = ""


class DnsFetchList(BaseModel):
    urls: list[str] = Field(default_factory=list)


class DnsServerAction(BaseModel):
    id: str
    action: str


_DNS_MAX_SERVERS = 4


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


def _parse_dns_server_create(
    payload: DnsServerCreate,
) -> tuple[str, str, list[str], str, list[str], bool]:
    raw = (payload.address or "").strip()
    name = (payload.name or "").strip()
    servers = [str(x).strip() for x in (payload.servers or []) if str(x).strip()]
    if raw:
        if ";" in raw and not servers:
            left, right = raw.split(";", 1)
            if left.strip() and not name:
                name = left.strip()
            raw = right.strip()
        if not servers and raw:
            servers = [part for part in re.split(r"[\s,]+", raw) if part]
    if not servers:
        raise ValueError("укажите DNS-сервер (IP или URL) через запятую/по одному в строке")
    if len(servers) > _DNS_MAX_SERVERS:
        raise ValueError(f"слишком много DNS-серверов (максимум {_DNS_MAX_SERVERS})")
    protocol = (payload.protocol or "dot").strip().lower()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,16}", protocol):
        raise ValueError(f"некорректный протокол DNS: {protocol!r}")
    host_ip = (payload.host_ip or "").strip()
    if len(host_ip) > 256 or any(ch.isspace() for ch in host_ip):
        raise ValueError("некорректный IP-адрес сервера")
    pins = [str(p).strip() for p in (payload.pins or []) if str(p).strip()]
    if len(pins) > 8:
        raise ValueError("слишком много хешей SPKI (максимум 8)")
    for pin in pins:
        if len(pin) > 256 or any(ch.isspace() for ch in pin):
            raise ValueError("некорректный хеш SPKI")
    name = " ".join(name.split())[:64].lstrip("- ").strip()
    return name, protocol, servers, host_ip, pins, bool(payload.dnssec)


def _dns_draft_args(
    name: str,
    protocol: str,
    servers: list[str],
    host_ip: str,
    pins: list[str],
    dnssec: bool,
) -> list[str]:
    args = ["add", name, protocol, *servers]
    if host_ip:
        args += ["--host-ip", host_ip]
    for pin in pins:
        args += ["--pin", pin]
    if dnssec:
        args.append("--dnssec")
    return args


def _dns_probe_args(
    protocol: str,
    servers: list[str],
    host_ip: str,
    pins: list[str],
    test_host: str = "",
) -> list[str]:
    args = ["probe"]
    if host_ip:
        args += ["--host-ip", host_ip]
    for pin in pins:
        args += ["--pin", pin]
    if test_host:
        args += ["--test-domain", test_host]
    args += [protocol, *servers]
    return args


@router.get("/api/dns/servers")
def dns_servers_list() -> dict:
    return _dns_config_call(["list"], timeout=20.0)


@router.post("/api/dns/servers")
def dns_servers_add(payload: DnsServerCreate) -> dict:
    try:
        name, protocol, servers, host_ip, pins, dnssec = _parse_dns_server_create(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    data = _dns_config_call(
        _dns_draft_args(name, protocol, servers, host_ip, pins, dnssec),
        timeout=20.0,
    )
    m.logger.info(
        "DNS-сервер добавлен через UI: %s (%s)", ", ".join(servers), protocol
    )
    return data


@router.post("/api/dns/servers/test")
def dns_servers_test(payload: DnsServerCreate) -> dict:
    try:
        _name, protocol, servers, host_ip, pins, _dnssec = _parse_dns_server_create(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    test_host = (payload.test_host or "").strip()
    if test_host and not re.fullmatch(r"[A-Za-z0-9._-]{1,253}", test_host):
        raise HTTPException(status_code=400, detail="некорректный тестовый домен")
    return _dns_config_call(
        _dns_probe_args(protocol, servers, host_ip, pins, test_host), timeout=60.0
    )


@router.post("/api/dns/servers/fetch-list")
def dns_fetch_list(payload: DnsFetchList) -> dict:
    urls = [str(u).strip() for u in (payload.urls or []) if str(u).strip()]
    if not urls:
        raise HTTPException(status_code=400, detail="укажите хотя бы один URL списка DNS")
    if len(urls) > 10:
        raise HTTPException(status_code=400, detail="слишком много URL (максимум 10)")
    for url in urls:
        if len(url) > 2048 or not re.match(r"^https?://", url, re.IGNORECASE):
            raise HTTPException(status_code=400, detail=f"некорректный URL списка DNS: {url[:80]}")
    return _dns_config_call(["fetch-list", *urls], timeout=120.0)


@router.post("/api/dns/servers/check-unchecked")
def dns_servers_check_unchecked() -> dict:
    return _dns_config_call(["check-unchecked"], timeout=240.0)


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


@router.get("/api/smartdns/versions")
def smartdns_versions() -> dict:
    """Версия установленного SmartDNS и статус smart-dns (для шапки панели)."""
    version = ""
    error: str | None = None
    try:
        proc = m.control.run_host("cat", ["/opt/smartdns/VERSION"], timeout=10)
        if proc.returncode == 0:
            lines = (proc.stdout or "").strip().splitlines()
            if lines:
                version = lines[0].strip()
    except Exception as exc:  # noqa: BLE001 - версия не должна ломать панель
        error = str(exc)
    if not version and not error:
        try:
            proc = m.control.run_host("/opt/smartdns/smartdns", ["-v"], timeout=10)
            if proc.returncode == 0:
                out = (proc.stdout or proc.stderr or "").strip()
                match = re.search(r"\((Release[^)]+)\)", out)
                if match:
                    version = match.group(1)
                elif out:
                    version = out.splitlines()[0].strip()
            else:
                error = ((proc.stderr or proc.stdout or "").strip() or
                         "SmartDNS не установлен")
        except Exception as exc:  # noqa: BLE001
            error = str(exc)
    active = False
    try:
        proc = m.control.run_host("systemctl", ["is-active", "smart-dns"], timeout=10)
        active = proc.returncode == 0 and (proc.stdout or "").strip() == "active"
    except Exception:  # noqa: BLE001
        active = False
    return {
        "installed": bool(version),
        "version": version,
        "active": active,
        "error": error,
    }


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
        "user": m.auth.user,
        "auth_enabled": m.auth.enabled,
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
    with m.auth_lock:
        if not m.auth.enabled:
            raise HTTPException(status_code=400, detail="Авторизация отключена")
        if not secrets.compare_digest(
            payload.current_password.encode("utf-8"),
            m.auth.password.encode("utf-8"),
        ):
            raise HTTPException(status_code=400, detail="Неверный текущий пароль")
        try:
            save_persisted_password(
                DATA_ROOT,
                m.auth.user,
                payload.new_password,
                host_env_path=m.host_root / "opt" / "smart-dpi-vpn" / ".env",
            )
        except PasswordValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(
                status_code=500, detail=f"Не удалось сохранить пароль: {exc}"
            ) from exc
        m.auth = AuthSettings(user=m.auth.user, password=payload.new_password)
        user = m.auth.user
    m.logger.info("Пароль пользователя %s изменён через веб-интерфейс", user)
    return {"ok": True, "user": user}
