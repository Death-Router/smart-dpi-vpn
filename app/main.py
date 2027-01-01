"""FastAPI-приложение для управления роутером zapret2.

Bootstrap: настройки, зависимости (AppContext), middleware и подключение
HTTP-роутеров из app/routers/*. Роутеры получают зависимости через
app.context.proxy, не импортируя app.main.
"""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
import types
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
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
from app import vpn_lists as vpn_lists_store
from app import vpn_registry as vpn_registry_store
from app import vpn_settings as vpn_settings_store
from app.auth import (
    AuthConfigError,
    is_authorized,
    load_auth_settings,
)
from app.awg_update import AwgUpdater
from app.config_store import DBConfigStore
from app.context import (
    AppContext,
    reset_current_context,
    set_current_context,
    set_default_context,
)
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
# Ограничение ZIP-архивов (MAX_ZIP_BYTES=100 МБ в presets.py) + multipart-загрузка.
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
        # Зачищаем окно и храним только свежие записи, чтобы таблица
        # неудачных попыток не разрасталась при потоке запросов.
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


async def request_guard(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    if request.method in _MUTATING_METHODS:
        sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
        # Внешний сайт (cross-site) и same-site чужого происхождения - CSRF.
        if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
            return Response("Forbidden (cross-site request)", status_code=403)
        host = (request.headers.get("host") or "").strip().lower()
        origin = (request.headers.get("origin") or "").strip()
        if origin:
            if not _same_origin(origin, host):
                return Response("Forbidden (invalid origin)", status_code=403)
        else:
            # Старые браузеры могут не слать Origin - проверяем Referer.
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

    # chunked/переменный Transfer-Encoding не имеет Content-Length;
    # для изменяющих запросов требуем Content-Length.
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


async def operation_trace(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Журнал длительных операций, если передан X-Operation-Id.

    Middleware стоит после basic_auth, поэтому авторизованные операции
    видны в журнале; control._run читает id через ContextVar.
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
            log_operation(f"Ошибка: {exc}", "err")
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


async def basic_auth(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    # /api/health нужен для HEALTHCHECK контейнера.
    ctx: AppContext = request.app.state.ctx
    current_auth = ctx.auth
    if current_auth.enabled and request.url.path != "/api/health":
        client = _client_key(request)
        now = time.monotonic()
        header = request.headers.get("authorization")
        if is_authorized(header, current_auth):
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


async def security_headers(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if request.url.path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "no-cache")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
    )
    return response


async def bind_context(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    ctx: AppContext = request.app.state.ctx
    token = set_current_context(ctx)
    try:
        return await call_next(request)
    finally:
        reset_current_context(token)


def make_lifespan(ctx: AppContext) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "Сервис: %s, режим управления: %s", ctx.settings.service, ctx.control.mode
        )
        logger.info("Конфиг: %s", ctx.config_store.display_path)
        logger.info("Обновление zapret2: %s", ctx.updater.install_dir)
        if not ctx.auth.enabled:
            logger.warning("WEB_AUTH_DISABLED=1 - авторизация отключена")
        # После перезапуска проекта флаг «проект обновляется» снимаем в
        # памяти; иначе экран обновления мог бы зависнуть до следующей ошибки.
        try:
            ctx.upgrades.clear_project_update()
        except Exception:  # noqa: BLE001 - не ломаем старт из-за флага
            logger.exception("Не удалось снять флаг обновления проекта")
        try:
            await run_in_threadpool(db_store.ensure_ready)
        except Exception:  # noqa: BLE001 - не ломаем старт из-за БД
            logger.exception("Не удалось подготовить SQLite-БД zapret2")
        if db_store.enabled():
            try:
                if hasattr(ctx.config_store, "ensure_initialized"):
                    await run_in_threadpool(ctx.config_store.ensure_initialized)
            except Exception:  # noqa: BLE001
                logger.exception("Не удалось инициализировать конфиг из БД")
            try:
                await run_in_threadpool(db_store.ensure_materialized_runtime)
            except Exception:  # noqa: BLE001
                logger.exception("Не удалось материализовать current_strategy из БД")
            await run_in_threadpool(db_store.presets_index)
            try:
                await run_in_threadpool(ctx.vpn_registry_store.migrate_from_xray)
            except Exception:  # noqa: BLE001 - не ломаем старт панели
                logger.exception("Не удалось мигрировать VPN-реестр из legacy-файлов")
            try:
                materialized = await run_in_threadpool(
                    materialize_store.materialize_vpn_host_files
                )
                for name, error in (materialized.get("errors") or {}).items():
                    logger.error("Не удалось материализовать %s из БД: %s", name, error)
            except Exception:  # noqa: BLE001
                logger.exception("Не удалось материализовать VPN-файлы из БД")
        ctx.xray.start_background_refresh()
        ctx.xray.start_health_watchdog()
        ctx.vpn_registry_store.start_auto_refresh(
            ctx.control.run_host, nightly_extra=ctx.upgrades.nightly_check
        )
        yield
        ctx.vpn_registry_store.stop_auto_refresh()
        ctx.xray.stop_background_refresh()
        ctx.xray.stop_health_watchdog()
        await run_in_threadpool(ctx.updater.wait_for_shutdown)

    return lifespan


# --- HTTP-роуты по доменам --------------------------------------------------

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

_ROUTER_MODULES = (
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
)

_STATIC_DIR = BASE_DIR / "static"


def build_default_context() -> AppContext:
    settings_obj = Settings.from_env()
    control_obj = ServiceControl(settings_obj)
    split_obj = SplitMonitor(
        control_obj.run_host,
        SplitSettings.from_env(),
        write_host_file=(
            control_obj.write_host_file if control_obj.mode == "agent" else None
        ),
    )
    xray_obj = XrayManager(
        control_obj,
        HOST_ROOT,
        failover_backend=lambda probe: vpn_registry_store.failover(
            control_obj.run_host, failed_code=(probe or {}).get("code")
        ),
        settings_loader=vpn_settings_store.load_settings,
    )
    services_obj = ServicesMonitor(
        control_obj.run_host,
        xray_status=lambda: xray_obj.indicator(),
        settings_loader=vpn_settings_store.load_settings,
        lists_loader=vpn_lists_store.load_lists,
    )
    config_store_obj = DBConfigStore(
        CONFIG_PATH,
        runtime_writer=(
            control_obj.write_zapret2_config
            if control_obj.mode == "agent" else None
        ),
    )
    dry_run_obj = DryRunValidator(control_obj)
    updater_obj = Updater(control_obj, dry_run_obj)
    awg_updater_obj = AwgUpdater(control_obj)
    upgrades_obj = UpgradeRunner(control_obj, updater_obj, awg_updater_obj, xray_obj)
    return AppContext(
        settings=settings_obj,
        control=control_obj,
        split=split_obj,
        xray=xray_obj,
        services=services_obj,
        config_store=config_store_obj,
        dry_run=dry_run_obj,
        updater=updater_obj,
        awg_updater=awg_updater_obj,
        upgrades=upgrades_obj,
        auth=AUTH,
        auth_lock=_auth_lock,
        host_root=HOST_ROOT,
        index_file=INDEX_FILE,
        read_chunk=_READ_CHUNK,
        logger=logger,
        vpn_registry_store=vpn_registry_store,
        vpn_lists_store=vpn_lists_store,
        vpn_settings_store=vpn_settings_store,
        app_version=WEB_VERSION,
    )


def create_app(ctx: AppContext | None = None) -> FastAPI:
    ctx = ctx or build_default_context()
    if ctx.logger is None:
        ctx.logger = logger
    app_obj = FastAPI(
        title="smart-dpi-vpn",
        version=ctx.app_version or WEB_VERSION,
        lifespan=make_lifespan(ctx),
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app_obj.state.ctx = ctx
    ctx.app = app_obj
    static_files = StaticFiles(directory=str(_STATIC_DIR))

    @app_obj.get("/static/v/{version}/{path:path}", include_in_schema=False)
    async def versioned_static(
        version: str, path: str, request: Request
    ) -> Response:
        """Статика с версии в URL: ES-модули кэшируются на год, смена версии даёт новый URL."""
        if version != WEB_VERSION:
            return Response(status_code=404)
        return await static_files.get_response(path, request.scope)

    app_obj.mount("/static", static_files, name="static")

    app_obj.middleware("http")(bind_context)
    app_obj.middleware("http")(request_guard)
    app_obj.middleware("http")(operation_trace)
    app_obj.middleware("http")(basic_auth)
    app_obj.middleware("http")(security_headers)
    for module in _ROUTER_MODULES:
        app_obj.include_router(module.router)
    return app_obj


context = build_default_context()
set_default_context(context)
app = create_app(context)

# Алиасы для обратной совместимости тестов и внешних импортов; при
# monkeypatch.setattr(main, ...) модульный __setattr__ ниже синхронизирует
# соответствующее поле AppContext.
settings = context.settings
control = context.control
split = context.split
xray = context.xray
services = context.services
config_store = context.config_store
dry_run = context.dry_run
updater = context.updater
awg_updater = context.awg_updater
upgrades = context.upgrades
AUTH = context.auth
HOST_ROOT = context.host_root
INDEX_FILE = context.index_file
_READ_CHUNK = context.read_chunk


class _MainModule(types.ModuleType):
    """Синхронизирует monkeypatch main.<attr> с default AppContext."""

    _ALIASES = {
        "AUTH": "auth",
        "_auth_lock": "auth_lock",
        "HOST_ROOT": "host_root",
        "INDEX_FILE": "index_file",
        "_READ_CHUNK": "read_chunk",
    }

    def __setattr__(self, name: str, value: object) -> None:
        ctx = self.__dict__.get("context")
        if ctx is not None:
            target = self._ALIASES.get(name, name)
            if hasattr(ctx, target):
                try:
                    setattr(ctx, target, value)
                except Exception:  # noqa: BLE001
                    pass
        super().__setattr__(name, value)


sys.modules[__name__].__class__ = _MainModule

# Совместимость: функции и классы, которые тесты/внешние вызовы берут из app.main.
from app.routers.presets import _preview_preset, preset_apply  # noqa: E402,F401
from app.routers.system import index  # noqa: E402,F401
from app.routers.updates import _check_cache  # noqa: E402,F401
from app.routers.vpn_servers import VpnSourceCreate, vpn_sources_add  # noqa: E402,F401
