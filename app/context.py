"""Контекст приложения и доступ к зависимостям без импорта app.main.

Роутеры используют proxy из этого модуля; FastAPI-приложение хранит свой
AppContext в app.state.ctx, а middleware bind_context выставляет текущий
контекст в ContextVar на время запроса. Прямые вызовы функций (CLI/тесты)
получают default-контекст, созданный app.main.
"""
from __future__ import annotations

import contextvars
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator


@dataclass
class AppContext:
    settings: Any = None
    control: Any = None
    split: Any = None
    xray: Any = None
    services: Any = None
    config_store: Any = None
    dry_run: Any = None
    updater: Any = None
    awg_updater: Any = None
    upgrades: Any = None
    auth: Any = None
    auth_lock: Any = None
    host_root: Any = None
    index_file: Any = None
    read_chunk: int = 1024 * 1024
    logger: Any = None
    vpn_registry_store: Any = None
    vpn_lists_store: Any = None
    vpn_settings_store: Any = None
    app_version: str = ""
    app: Any = None


_DEFAULT_CONTEXT: AppContext | None = None
_CURRENT_CONTEXT: contextvars.ContextVar[AppContext | None] = contextvars.ContextVar(
    "app_context", default=None
)


def set_default_context(ctx: AppContext) -> None:
    global _DEFAULT_CONTEXT
    _DEFAULT_CONTEXT = ctx


def default_context() -> AppContext:
    if _DEFAULT_CONTEXT is None:
        raise RuntimeError("AppContext ещё не инициализирован")
    return _DEFAULT_CONTEXT


def get_context() -> AppContext:
    ctx = _CURRENT_CONTEXT.get()
    return ctx if ctx is not None else default_context()


def set_current_context(ctx: AppContext) -> contextvars.Token[AppContext | None]:
    return _CURRENT_CONTEXT.set(ctx)


def reset_current_context(token: contextvars.Token[AppContext | None]) -> None:
    _CURRENT_CONTEXT.reset(token)


@contextmanager
def context_scope(ctx: AppContext) -> Iterator[AppContext]:
    token = set_current_context(ctx)
    try:
        yield ctx
    finally:
        reset_current_context(token)


class _ContextProxy:
    """Объект-замена `app.main` в роутерах: m.<attr> → get_context().<attr>."""

    def __getattr__(self, name: str) -> Any:
        return getattr(get_context(), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(get_context(), name, value)


proxy = _ContextProxy()
