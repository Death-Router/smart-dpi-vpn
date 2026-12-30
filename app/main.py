"""FastAPI-приложение для управления сервисом zapret2.

Bootstrap: настройки, зависимости (control/xray/updates/...), middleware и
включение HTTP-роутеров из app/routers/*. Сами эндпоинты — в роутерах по доменам.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import (
    FastAPI,
    Request,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from app import db_store
from app import materialize as materialize_store
from app import vpn_lists as vpn_lists_store  # noqa: F401 - контекст для app.routers
from app import vpn_registry as vpn_registry_store
from app import vpn_settings as vpn_settings_store  # noqa: F401 - контекст для app.routers
from app.auth import (
    AuthConfigError,
    is_authorized,
    load_auth_settings,
)
from app.awg_update import AwgUpdater
from app.config_store import DBConfigStore
from app.control import ServiceControl, Settings
from app.operations import (
    finish_operation,
    is_valid_operation_id,
    log_operation,
    reset_current_operation,
    set_current_operation,
    start_operation,
)
from app.presets import DATA_ROOT
from app.services import ServicesMonitor
from app.split import Settings as SplitSettings
from app.split import SplitMonitor
from app.update import Updater
from app.upgrades import UpgradeRunner
from app.validator import DryRunValidator
from app.version import WEB_VERSION
from app.xray import XrayManager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("zapret2.web")

_READ_CHUNK = 1024 * 1024
_MAX_JSON_BODY_BYTES = 10 * 1024 * 1024
# Загрузка ZIP-пресетов (MAX_ZIP_BYTES=100 МиБ в presets.py) + multipart-обвязка.
_MAX_UPLOAD_BODY_BYTES = 101 * 1024 * 1024
_UPLOAD_PATHS = {
    "/api/presets/convert",
    "/api/presets/import",
    "/api/presets/import/stream",
}
_AUTH_FAIL_WINDOW = 60.0
_AUTH_MAX_FAILS = 15
_AUTH_MAX_TRACKED_IPS = 1024
_MUTATING_METHODS = {"POST", "PUT", "DELETE", "PATCH"}

BASE_DIR = Path(__file__).resolve().parent
INDEX_FILE = BASE_DIR / "static" / "index.html"
HOST_ROOT = Path(os.getenv("HOST_ROOT", "/host"))

_auth_lock = threading.Lock()
_auth_failures: dict[str, list[float]] = {}



try:
    AUTH = load_auth_settings(os.environ, default_data_root=DATA_ROOT)
except AuthConfigError as exc:
    raise SystemExit(f"zapret2-web: {exc}") from None
CONFIG_PATH = os.getenv("ZAPRET_CONFIG_PATH", "/host/opt/zapret2/config")

settings = Settings.from_env()
control = ServiceControl(settings)
split = SplitMonitor(control.run_host, SplitSettings.from_env())
xray = XrayManager(
    control,
    HOST_ROOT,
    failover_backend=lambda probe: vpn_registry_store.failover(
        control.run_host, failed_code=(probe or {}).get("code")
    ),
    settings_loader=vpn_settings_store.load_settings,
)
services = ServicesMonitor(
    control.run_host,
    xray_status=lambda: xray.indicator(),
    settings_loader=vpn_settings_store.load_settings,
)
config_store = DBConfigStore(CONFIG_PATH)
dry_run = DryRunValidator(control)
updater = Updater(control, dry_run)
awg_updater = AwgUpdater(control)
upgrades = UpgradeRunner(control, updater, awg_updater, xray)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    logger.info(
        "Сервис: %s, режим управления: %s", settings.service, control.mode
    )
    logger.info("Конфиг: %s", config_store.display_path)
    logger.info("Обновление zapret2: %s", updater.install_dir)
    if not AUTH.enabled:
        logger.warning("WEB_AUTH_DISABLED=1 — авторизация отключена")
    # после обновления проекта флаг «панель перезапускается» остаётся в
    # состоянии; новая панель должна его сбросить, иначе окно обновлений
    # открывается на каждой загрузке страницы
    try:
        upgrades.clear_project_update()
    except Exception:  # noqa: BLE001 - не должен мешать старту панели
        logger.exception("не удалось сбросить флаг обновления проекта")
    try:
        await run_in_threadpool(db_store.ensure_ready)
    except Exception:  # noqa: BLE001 - не должен мешать старту панели
        logger.exception("не удалось подготовить SQLite-БД zapret2")
    if db_store.enabled():
        try:
            if hasattr(config_store, "ensure_initialized"):
                await run_in_threadpool(config_store.ensure_initialized)
        except Exception:  # noqa: BLE001
            logger.exception("не удалось инициализировать конфиг из БД")
        try:
            await run_in_threadpool(db_store.ensure_materialized_runtime)
        except Exception:  # noqa: BLE001
            logger.exception("не удалось восстановить current_strategy из БД")
        await run_in_threadpool(db_store.presets_index)
        try:
            materialized = await run_in_threadpool(materialize_store.materialize_vpn_host_files)
            for name, error in (materialized.get("errors") or {}).items():
                logger.error("не удалось материализовать %s из БД: %s", name, error)
        except Exception:  # noqa: BLE001
            logger.exception("не удалось материализовать VPN-файлы из БД")
    xray.start_background_refresh()
    xray.start_health_watchdog()
    vpn_registry_store.start_auto_refresh(control.run_host, nightly_extra=upgrades.nightly_check)
    yield
    vpn_registry_store.stop_auto_refresh()
    xray.stop_background_refresh()
    xray.stop_health_watchdog()
    await run_in_threadpool(updater.wait_for_shutdown)


app = FastAPI(title="smart-dpi-vpn", version=WEB_VERSION, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
_STATIC_DIR = BASE_DIR / "static"
static_files = StaticFiles(directory=str(_STATIC_DIR))


@app.get("/static/v/{version}/{path:path}", include_in_schema=False)
async def versioned_static(version: str, path: str, request: Request) -> Response:
    """Статика с версией в пути: ES-модули импортируют друг друга по
    относительным URL и получают новый URL при каждом обновлении панели."""
    if version != WEB_VERSION:
        return Response(status_code=404)
    return await static_files.get_response(path, request.scope)


app.mount("/static", static_files, name="static")


def _client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _recent_auth_failures(client: str, now: float) -> list[float]:
    """Окно неудачных попыток клиента; вызывать под _auth_lock."""
    recent = [
        ts for ts in _auth_failures.get(client, ()) if now - ts < _AUTH_FAIL_WINDOW
    ]
    if recent:
        _auth_failures[client] = recent
    else:
        _auth_failures.pop(client, None)
    return recent


def _is_auth_rate_limited(client: str, now: float) -> bool:
    with _auth_lock:
        return len(_recent_auth_failures(client, now)) >= _AUTH_MAX_FAILS


def _record_auth_failure(client: str, now: float) -> None:
    with _auth_lock:
        # Чистим протухшие записи и вытесняем только самый старый ключ, а не
        # всю таблицу: иначе счётчики всех клиентов сбрасываются разом.
        for key in list(_auth_failures):
            _recent_auth_failures(key, now)
        if client not in _auth_failures and len(_auth_failures) >= _AUTH_MAX_TRACKED_IPS:
            oldest = min(
                _auth_failures,
                key=lambda key: max(_auth_failures[key] or [0.0]),
            )
            _auth_failures.pop(oldest, None)
        recent = _auth_failures.setdefault(client, [])
        recent.append(now)
        if len(recent) > _AUTH_MAX_FAILS * 2:
            del recent[: -_AUTH_MAX_FAILS * 2]


def _clear_auth_failures(client: str) -> None:
    with _auth_lock:
        _auth_failures.pop(client, None)


def _same_origin(url: str, host: str) -> bool:
    if not url or not host:
        return False
    if url.strip().lower() == "null":
        return False
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return False
    return parsed.netloc.lower() == host


@app.middleware("http")
async def request_guard(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    if request.method in _MUTATING_METHODS:
        sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
        # Разрешаем только same-origin (свой UI) и none (прямой переход);
        # cross-site и same-site (чужой поддомен/порт) — CSRF.
        if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
            return Response("Forbidden (cross-site request)", status_code=403)
        host = (request.headers.get("host") or "").strip().lower()
        origin = (request.headers.get("origin") or "").strip()
        if origin:
            if not _same_origin(origin, host):
                return Response("Forbidden (invalid origin)", status_code=403)
        else:
            # Старые браузеры могут не прислать Origin — проверяем Referer.
            referer = (request.headers.get("referer") or "").strip()
            if referer and not _same_origin(referer, host):
                return Response("Forbidden (invalid referer)", status_code=403)

    media_type = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    is_multipart = media_type == "multipart/form-data"
    if is_multipart:
        if request.url.path not in _UPLOAD_PATHS:
            return Response("Unsupported Media Type", status_code=415)
        body_limit = _MAX_UPLOAD_BODY_BYTES
    else:
        body_limit = _MAX_JSON_BODY_BYTES

    # chunked/неизвестная Transfer-Encoding обходит лимит по Content-Length;
    # для изменяющих запросов требуем обычный Content-Length.
    transfer_encoding = (request.headers.get("transfer-encoding") or "").strip().lower()
    if (transfer_encoding and transfer_encoding != "identity"
            and request.method in _MUTATING_METHODS):
        return Response(
            "Length Required",
            status_code=411,
            headers={"Connection": "close"},
        )
    raw_len = request.headers.get("content-length")
    if raw_len is not None:
        try:
            content_length = int(raw_len)
        except ValueError:
            return Response("Bad Content-Length", status_code=400)
        if content_length < 0:
            return Response("Bad Content-Length", status_code=400)
        if content_length > body_limit:
            return Response("Payload Too Large", status_code=413)

    return await call_next(request)


@app.middleware("http")
async def operation_trace(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Журнал длительной операции, если клиент передал X-Operation-Id.

    Middleware стоит внутри basic_auth, поэтому неавторизованные запросы
    операции не создают; команды пишет control._run через ContextVar.
    """
    op_id = request.headers.get("x-operation-id")
    if (
        not is_valid_operation_id(op_id)
        or request.url.path.startswith("/api/operations/")
    ):
        return await call_next(request)
    assert op_id is not None
    start_operation(op_id, f"{request.method} {request.url.path}")
    token = set_current_operation(op_id)
    try:
        try:
            response = await call_next(request)
        except Exception as exc:
            log_operation(f"ошибка: {exc}", "err")
            finish_operation(op_id, "error", str(exc))
            raise
        if response.status_code >= 400:
            log_operation(f"HTTP {response.status_code}", "err")
            finish_operation(op_id, "error", f"HTTP {response.status_code}")
        else:
            finish_operation(op_id, "done")
        return response
    finally:
        reset_current_operation(token)


@app.middleware("http")
async def basic_auth(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    # /api/health открыт для HEALTHCHECK контейнера.
    with _auth_lock:
        current_auth = AUTH
    if current_auth.enabled and request.url.path != "/api/health":
        client = _client_key(request)
        now = time.monotonic()
        header = request.headers.get("authorization")
        if is_authorized(header, current_auth):
            # Верные креды принимаем всегда, даже если лимит для этого адреса
            # исчерпан чужими/старыми ошибками (за docker-proxy все клиенты
            # видят один IP — иначе 15 ошибок кого угодно блокировали бы вход).
            _clear_auth_failures(client)
        else:
            limited = bool(header) and _is_auth_rate_limited(client, now)
            if header:
                _record_auth_failure(client, now)
            if limited:
                return Response(
                    "Too Many Requests",
                    status_code=429,
                    headers={"Retry-After": str(int(_AUTH_FAIL_WINDOW))},
                )
            return Response(
                "Unauthorized",
                status_code=401,
                headers={
                    "WWW-Authenticate": 'Basic realm="zapret2", charset="UTF-8"'
                },
            )
    return await call_next(request)


@app.middleware("http")
async def security_headers(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if request.url.path.startswith("/static/"):
        # Без версии в URL браузер мог держать старый JS/CSS после обновления
        # панели (эвристический кэш). Перевалидируем статику по ETag каждый раз.
        response.headers.setdefault("Cache-Control", "no-cache")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
    )
    return response

# --- HTTP-роутеры по доменам ------------------------------------------------

from app.routers import awg as awg_router
from app.routers import backups as backups_router
from app.routers import config as config_router
from app.routers import lists as lists_router
from app.routers import presets as presets_router
from app.routers import split as split_router
from app.routers import system as system_router
from app.routers import updates as updates_router
from app.routers import vpn_lists as vpn_lists_router
from app.routers import vpn_servers as vpn_servers_router
from app.routers import vpn_settings as vpn_settings_router
from app.routers import xray as xray_router

for _router_module in (
    system_router,
    split_router,
    updates_router,
    awg_router,
    vpn_settings_router,
    vpn_lists_router,
    vpn_servers_router,
    xray_router,
    config_router,
    presets_router,
    lists_router,
    backups_router,
):
    app.include_router(_router_module.router)

# Совместимость: тесты и внешние импорты по-прежнему могут брать эти имена из app.main.
from app.routers.presets import _preview_preset, preset_apply  # noqa: F401
from app.routers.system import index  # noqa: F401
from app.routers.updates import _check_cache  # noqa: F401
from app.routers.vpn_servers import VpnSourceCreate, vpn_sources_add  # noqa: F401
