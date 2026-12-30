"""Тесты AppContext/DI и изолированного create_app(fake_ctx)."""
from __future__ import annotations

import base64
import logging
import threading
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app import main
from app.auth import AuthSettings
from app.context import AppContext, context_scope, get_context, proxy


def _auth_header(user: str = "admin", password: str = "test-password-123") -> dict:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _fake_context() -> AppContext:
    class Control:
        mode = "mock"
        run_host = staticmethod(lambda *a, **k: None)

        @staticmethod
        def version() -> dict:
            return {"version": "fake-1.0", "raw": "fake"}

    xray = SimpleNamespace(
        start_background_refresh=lambda: None,
        stop_background_refresh=lambda: None,
        start_health_watchdog=lambda: None,
        stop_health_watchdog=lambda: None,
        indicator=lambda: {},
        versions=lambda: {"installed": "fake"},
        health=lambda: {"enabled": True, "fails": 0},
    )
    services = SimpleNamespace(
        status=lambda: {"groups": [], "checked_at": 1},
        action=lambda unit, action: {"ok": True},
    )
    registry = SimpleNamespace(
        start_auto_refresh=lambda *a, **k: None,
        stop_auto_refresh=lambda: None,
    )
    return AppContext(
        settings=SimpleNamespace(service="fake-zapret2"),
        control=Control(),
        split=SimpleNamespace(),
        xray=xray,
        services=services,
        config_store=SimpleNamespace(display_path="/fake/config",
                                     ensure_initialized=lambda: True),
        dry_run=SimpleNamespace(),
        updater=SimpleNamespace(install_dir="/fake/zapret2",
                                wait_for_shutdown=lambda: None),
        awg_updater=SimpleNamespace(status=lambda: {"running": False}),
        upgrades=SimpleNamespace(clear_project_update=lambda: None,
                                 status=lambda: {"items": []},
                                 nightly_check=lambda: {"items": []}),
        auth=AuthSettings(user="fake-user", password="test-password-123"),
        auth_lock=threading.Lock(),
        host_root=Path("/fake"),
        index_file=main.INDEX_FILE,
        read_chunk=main._READ_CHUNK,
        logger=logging.getLogger("test.context"),
        vpn_registry_store=registry,
        vpn_lists_store=SimpleNamespace(),
        vpn_settings_store=SimpleNamespace(),
        app_version="fake-9.9.9",
    )


def test_create_app_uses_injected_context(monkeypatch):
    monkeypatch.setattr(main.db_store, "ensure_ready", lambda: False)
    monkeypatch.setattr(main.db_store, "enabled", lambda: False)
    ctx = _fake_context()
    app = main.create_app(ctx)
    assert app.state.ctx is ctx
    with TestClient(app) as client:
        ver = client.get("/api/version", headers=_auth_header("fake-user"))
        assert ver.status_code == 200
        body = ver.json()
        assert body["user"] == "fake-user"
        assert body["version"] == "fake-1.0"
        assert body["web_version"] == main.WEB_VERSION
        services = client.get("/api/services", headers=_auth_header("fake-user"))
        assert services.status_code == 200
        assert services.json() == {"groups": [], "checked_at": 1}
        assert client.get("/api/health").status_code == 200


def test_context_proxy_and_scope():
    ctx = _fake_context()
    with context_scope(ctx):
        assert get_context() is ctx
        assert proxy.control is ctx.control
        assert proxy.auth.user == "fake-user"
    # вне scope снова возвращается default-контекст main
    assert get_context() is main.context


def test_main_monkeypatch_propagates_to_default_context(monkeypatch):
    old = main.dry_run
    fake = SimpleNamespace(available=True)
    monkeypatch.setattr(main, "dry_run", fake)
    try:
        assert main.context.dry_run is fake
        assert get_context().dry_run is fake
    finally:
        main.dry_run = old
    assert main.context.dry_run is old
