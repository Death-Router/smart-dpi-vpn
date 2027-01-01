"""Покрытие HTTP-роутеров: success/error ветки эндпоинтов с mock-зависимостями."""
from __future__ import annotations

import base64
import json
import subprocess

import pytest
from fastapi.testclient import TestClient

from app import main
from app.awg_update import AwgUpdateError
from app.backups import BackupError
from app.config_store import ConfigError, ConfigNotFound
from app.control import ControlError
from app.lists import ListError, ListNotFound, ListValidationError
from app.routers import awg as awg_router
from app.routers import backups as backups_router
from app.routers import lists as lists_router
from app.routers import system as system_router
from app.routers import updates as updates_router
from app.services import ServicesError
from app.split import SplitError
from app.update import UpdateError
from app.upgrades import UpgradeError
from app.xray import XrayError


def auth_header(user: str = "admin", password: str = "test-password-123") -> dict:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def cp(returncode: int = 0, stdout: str = "", stderr: str = ""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def raiser(exc):
    def _fn(*args, **kwargs):
        raise exc
    return _fn


@pytest.fixture()
def client():
    with TestClient(main.app) as test_client:
        yield test_client


# --- split -----------------------------------------------------------------

def test_split_router_success_and_errors(client, monkeypatch):
    monkeypatch.setattr(main.split, "status", lambda: {"tunnel": {"up": True}})
    monkeypatch.setattr(main.split, "check", lambda: {"passed": 20, "failed": 0})
    monkeypatch.setattr(main.split, "logs", lambda tag, lines: {"tag": tag, "lines": []})
    monkeypatch.setattr(main.split, "health", lambda: {"code": 204})
    monkeypatch.setattr(main.split, "restart_tunnel", lambda: {"ok": True})
    monkeypatch.setattr(main.split, "service_action", lambda action: {"ok": True, "action": action})
    monkeypatch.setattr(main.vpn_lists_store, "load_manual_hopeless", lambda: {"text": "x"})
    monkeypatch.setattr(
        main.vpn_lists_store, "save_manual_hopeless",
        lambda text: {"ok": True, "message": "saved"},
    )
    monkeypatch.setattr(main.vpn_lists_store, "apply_core", lambda run_host: {"ok": True})
    h = auth_header()
    assert client.get("/api/split/status", headers=h).json() == {"tunnel": {"up": True}}
    assert client.get("/api/split/check", headers=h).json()["passed"] == 20
    assert client.get("/api/split/logs?tag=smart&lines=10", headers=h).json()["tag"] == "smart"
    assert client.get("/api/split/health", headers=h).json() == {"code": 204}
    assert client.post("/api/split/tunnel/restart", headers=h).json()["ok"] is True
    assert client.post("/api/split/service/start", headers=h).json()["action"] == "start"
    assert client.get("/api/split/hopeless", headers=h).json() == {"text": "x"}
    res = client.put("/api/split/hopeless", json={"text": "a\n"}, headers=h)
    assert res.status_code == 200 and res.json()["core_applied"] == {"ok": True}

    boom = raiser(SplitError("split fail"))
    for name in ("status", "check", "logs", "health", "restart_tunnel",
                 "service_action"):
        monkeypatch.setattr(main.split, name, boom)
    monkeypatch.setattr(main.vpn_lists_store, "load_manual_hopeless", raiser(RuntimeError("db fail")))
    monkeypatch.setattr(main.vpn_lists_store, "save_manual_hopeless", raiser(ValueError("bad list")))
    assert client.get("/api/split/status", headers=h).status_code == 500
    assert client.get("/api/split/check", headers=h).status_code == 500
    assert client.get("/api/split/logs?tag=smart&lines=10", headers=h).status_code == 400
    assert client.get("/api/split/health", headers=h).status_code == 500
    assert client.post("/api/split/tunnel/restart", headers=h).status_code == 500
    assert client.post("/api/split/service/stop", headers=h).status_code == 400
    assert client.get("/api/split/hopeless", headers=h).status_code == 500
    assert client.put("/api/split/hopeless", json={"text": "x"}, headers=h).status_code == 400
    monkeypatch.setattr(main.vpn_lists_store, "save_manual_hopeless", raiser(RuntimeError("db fail")))
    assert client.put("/api/split/hopeless", json={"text": "x"}, headers=h).status_code == 500


# --- vpn_lists -------------------------------------------------------------

def test_vpn_lists_router(client, monkeypatch):
    store = main.vpn_lists_store
    monkeypatch.setattr(store, "load_lists", lambda: {"learned": []})
    monkeypatch.setattr(store, "remove_entry", lambda lst, val: {"removed": True})
    monkeypatch.setattr(store, "clear_list", lambda lst: {"cleared": 2})
    monkeypatch.setattr(store, "save_manual", lambda d, i: {"manual_domains": ["a.com"], "manual_ips": []})
    monkeypatch.setattr(store, "apply_core", lambda run_host: {"ok": True})
    h = auth_header()
    assert client.get("/api/vpn/lists", headers=h).status_code == 200
    r = client.post("/api/vpn/lists/remove", json={"list": "learned", "value": "a.com"}, headers=h)
    assert r.status_code == 200 and r.json()["ok"] is True
    r = client.post("/api/vpn/lists/clear", json={"list": "hopeless"}, headers=h)
    assert r.status_code == 200 and r.json()["cleared"] == 2
    r = client.put("/api/vpn/lists/manual", json={"domains": "a.com", "ips": ""}, headers=h)
    assert r.status_code == 200 and r.json()["ok"] is True

    bad = raiser(ValueError("bad list"))
    monkeypatch.setattr(store, "remove_entry", bad)
    monkeypatch.setattr(store, "clear_list", bad)
    monkeypatch.setattr(store, "save_manual", bad)
    assert client.post("/api/vpn/lists/remove", json={"list": "x", "value": "y"}, headers=h).status_code == 400
    assert client.post("/api/vpn/lists/clear", json={"list": "x"}, headers=h).status_code == 400
    assert client.put("/api/vpn/lists/manual", json={"domains": "", "ips": ""}, headers=h).status_code == 400


# --- vpn_settings ----------------------------------------------------------

def test_vpn_settings_router(client, monkeypatch):
    store = main.vpn_settings_store
    monkeypatch.setattr(store, "load_settings", lambda: {"fail_policy": "closed"})
    monkeypatch.setattr(store, "save_settings",
                        lambda updates: {"fail_policy": updates.get("fail_policy", "closed")})
    monkeypatch.setattr(store, "apply_settings", lambda run_host: {"policy": {"ok": True}})
    monkeypatch.setattr(store, "load_geo_status", lambda: {"enabled": False})
    monkeypatch.setattr(main.control, "run_host", lambda tool, args, timeout=None: cp(0, "geo ok\n", ""))
    h = auth_header()
    assert client.get("/api/vpn/settings", headers=h).json() == {"fail_policy": "closed"}
    res = client.put("/api/vpn/settings", json={"fail_policy": "open"}, headers=h)
    assert res.status_code == 200 and res.json()["settings"]["fail_policy"] == "open"
    assert client.get("/api/vpn/geo/status", headers=h).json() == {"enabled": False}
    geo = client.post("/api/vpn/geo/refresh", headers=h)
    assert geo.status_code == 200 and geo.json()["ok"] is True

    monkeypatch.setattr(store, "save_settings", raiser(ValueError("bad")))
    assert client.put("/api/vpn/settings", json={"fail_policy": "open"}, headers=h).status_code == 400

    def bad_run(tool, args, timeout=None):
        raise RuntimeError("no host")
    monkeypatch.setattr(main.control, "run_host", bad_run)
    assert client.post("/api/vpn/geo/refresh", headers=h).status_code == 500


# --- system ----------------------------------------------------------------

def test_system_router_dns_and_errors(client, monkeypatch):
    system_router._dns_cache.update(at=0.0, data=None)
    monkeypatch.setattr(main.control, "run_host",
                        lambda tool, args, timeout=None: cp(0, '{"servers": 8}', ""))
    h = auth_header()
    d = client.get("/api/dns/status", headers=h)
    assert d.status_code == 200 and d.json()["servers"] == 8
    c = client.post("/api/dns/check", headers=h)
    assert c.status_code == 200 and c.json()["cached"] is False
    again = client.get("/api/dns/status", headers=h)
    assert again.json()["cached"] is True

    monkeypatch.setattr(main.control, "run_host",
                        lambda tool, args, timeout=None: cp(1, "", "boom"))
    system_router._dns_cache.update(at=0.0, data=None)
    assert client.post("/api/dns/check", headers=h).status_code == 502
    monkeypatch.setattr(main.control, "run_host",
                        lambda tool, args, timeout=None: cp(0, "not json", ""))
    assert client.post("/api/dns/check", headers=h).status_code == 502
    system_router._dns_cache.update(at=0.0, data=None)

    assert client.post("/api/service/bad", headers=h).status_code == 400
    monkeypatch.setattr(main.control, "action", lambda action: {"ok": True, "action": action})
    assert client.post("/api/service/restart", headers=h).json()["ok"] is True
    monkeypatch.setattr(main.control, "action", raiser(ControlError("fail")))
    assert client.post("/api/service/restart", headers=h).status_code == 500

    monkeypatch.setattr(main.control, "status", raiser(ControlError("st fail")))
    assert client.get("/api/status", headers=h).status_code == 500


def test_dns_monitor_updates_server_check_dates(client, monkeypatch):
    calls: list[object] = []
    monkeypatch.setattr(
        system_router, "dns_touch_last_check",
        lambda value: calls.append(value) or 2,
    )
    checked = "2027-01-01T10:00:00+00:00"
    system_router._dns_cache.update(at=0.0, data=None)
    monkeypatch.setattr(
        main.control, "run_host",
        lambda tool, args, timeout=None: cp(
            0, json.dumps({"checked_at": checked, "resolvers": []}), ""
        ),
    )
    h = auth_header()
    fresh = client.get("/api/dns/status", headers=h)
    assert fresh.status_code == 200
    assert calls == [checked]

    calls.clear()
    monkeypatch.setattr(
        main.control, "run_host",
        raiser(AssertionError("must use cached monitor result")),
    )
    cached = client.get("/api/dns/status", headers=h)
    assert cached.status_code == 200 and cached.json()["cached"] is True
    assert calls == [checked]
    system_router._dns_cache.update(at=0.0, data=None)

    monkeypatch.setattr(main.control, "logs", raiser(ControlError("logs fail")))
    assert client.get("/api/logs?lines=5", headers=h).status_code == 500

    monkeypatch.setattr(main.control, "version", raiser(ControlError("ver fail")))
    v = client.get("/api/version", headers=h)
    assert v.status_code == 200 and v.json()["error"] == "ver fail"

    monkeypatch.setattr(main.services, "action",
                        lambda unit, action: {"ok": True, "unit": unit, "action": action})
    assert client.post("/api/services/retry-relay/restart", headers=h).json()["ok"] is True
    monkeypatch.setattr(main.services, "action", raiser(ServicesError("no unit")))
    assert client.post("/api/services/retry-relay/restart", headers=h).status_code == 400

    from app.auth import AuthSettings
    orig = main.AUTH
    try:
        main.AUTH = AuthSettings(user="admin", password="")
        r = client.post("/api/auth/password",
                        json={"current_password": "x", "new_password": "y" * 12}, headers=h)
        assert r.status_code == 400
    finally:
        main.AUTH = orig


# --- lists -----------------------------------------------------------------

def test_lists_router(client, monkeypatch):
    h = auth_header()
    monkeypatch.setattr(lists_router, "list_files", lambda: [{"name": "hosts"}])
    monkeypatch.setattr(lists_router, "read_list", lambda name: {"name": name, "content": "x"})
    monkeypatch.setattr(lists_router, "save_list",
                        lambda name, content, force=False: {"ok": True, "name": name})
    monkeypatch.setattr(lists_router, "validate_content", lambda content: {"ok": True})
    monkeypatch.setattr(lists_router, "create_list",
                        lambda name, content="": {"ok": True, "name": name})
    monkeypatch.setattr(lists_router, "copy_list",
                        lambda name, new_name: {"ok": True, "name": new_name})
    monkeypatch.setattr(lists_router, "delete_list", lambda name: None)
    assert client.get("/api/lists", headers=h).status_code == 200
    assert client.get("/api/lists/hosts", headers=h).json()["name"] == "hosts"
    assert client.put("/api/lists/hosts", json={"content": "a", "force": True}, headers=h).status_code == 200
    assert client.post("/api/lists/validate", json={"content": "a"}, headers=h).json()["ok"] is True
    assert client.post("/api/lists", json={"name": "n", "content": "a"}, headers=h).status_code == 200
    assert client.post("/api/lists/copy", json={"name": "a", "new_name": "b"}, headers=h).status_code == 200
    assert client.delete("/api/lists/hosts", headers=h).json() == {"ok": True, "deleted": "hosts"}

    not_found = raiser(ListNotFound("нет"))
    val_err = raiser(ListValidationError({"errors": [{"line": 1, "reason": "bad"}]}))
    list_err = raiser(ListError("ошибка"))
    monkeypatch.setattr(lists_router, "read_list", not_found)
    assert client.get("/api/lists/x", headers=h).status_code == 404
    monkeypatch.setattr(lists_router, "read_list", list_err)
    assert client.get("/api/lists/x", headers=h).status_code == 400
    monkeypatch.setattr(lists_router, "save_list", not_found)
    assert client.put("/api/lists/x", json={"content": ""}, headers=h).status_code == 404
    monkeypatch.setattr(lists_router, "save_list", val_err)
    assert client.put("/api/lists/x", json={"content": ""}, headers=h).status_code == 400
    monkeypatch.setattr(lists_router, "save_list", list_err)
    assert client.put("/api/lists/x", json={"content": ""}, headers=h).status_code == 400
    monkeypatch.setattr(lists_router, "create_list", val_err)
    assert client.post("/api/lists", json={"name": "n", "content": ""}, headers=h).status_code == 400
    monkeypatch.setattr(lists_router, "create_list", list_err)
    assert client.post("/api/lists", json={"name": "n", "content": ""}, headers=h).status_code == 400
    monkeypatch.setattr(lists_router, "copy_list", not_found)
    assert client.post("/api/lists/copy", json={"name": "a", "new_name": "b"}, headers=h).status_code == 404
    monkeypatch.setattr(lists_router, "copy_list", list_err)
    assert client.post("/api/lists/copy", json={"name": "a", "new_name": "b"}, headers=h).status_code == 400
    monkeypatch.setattr(lists_router, "delete_list", not_found)
    assert client.delete("/api/lists/x", headers=h).status_code == 404
    monkeypatch.setattr(lists_router, "delete_list", list_err)
    assert client.delete("/api/lists/x", headers=h).status_code == 400


# --- awg -------------------------------------------------------------------

def test_awg_router(client, monkeypatch):
    h = auth_header()
    monkeypatch.setattr(awg_router, "awg_check", lambda control: {"tools": {}, "go": {}})
    monkeypatch.setattr(awg_router, "installed_versions",
                        lambda control: {"tools": "v1", "go": "v2"})
    monkeypatch.setattr(main.awg_updater, "status", lambda: {"running": False})
    monkeypatch.setattr(main.awg_updater, "start",
                        lambda tools_tag, go_tag, tools_sha: {"started": True})
    assert client.get("/api/awg/update/check", headers=h).json() == {"tools": {}, "go": {}}
    assert client.get("/api/awg/versions", headers=h).json()["tools"] == "v1"
    assert client.get("/api/awg/update/status", headers=h).json() == {"running": False}
    assert client.post("/api/awg/update", json={"confirm": "no"}, headers=h).status_code == 400
    assert client.post("/api/awg/update",
                       json={"confirm": "UPDATE", "tools_tag": "v1"}, headers=h).status_code == 202

    monkeypatch.setattr(awg_router, "awg_check", raiser(AwgUpdateError("awg fail")))
    assert client.get("/api/awg/update/check", headers=h).status_code == 502
    monkeypatch.setattr(main.awg_updater, "start", raiser(AwgUpdateError("busy")))
    assert client.post("/api/awg/update", json={"confirm": "UPDATE"}, headers=h).status_code == 409


# --- updates ---------------------------------------------------------------

def test_updates_router(client, monkeypatch):
    h = auth_header()
    monkeypatch.setattr(main.control, "version", lambda: {"version": "v1.0.9"})
    monkeypatch.setattr(updates_router, "check_updates",
                        lambda current: {"current": current, "latest": "v1.0.10", "update_available": True})
    assert client.get("/api/update/check", headers=h).json()["latest"] == "v1.0.10"
    monkeypatch.setattr(updates_router, "check_updates", raiser(UpdateError("gh fail")))
    assert client.get("/api/update/check", headers=h).status_code == 502
    monkeypatch.setattr(main.control, "version", raiser(ControlError("ver fail")))
    assert client.get("/api/update/check", headers=h).status_code == 500
    monkeypatch.setattr(main.control, "version", lambda: {"version": "v1.0.9"})

    calls: list[int] = []
    data = {"items": [{"id": "zapret2", "label": "zapret2", "current": "1",
                       "latest": "2", "update_available": True}]}

    def fake_check_all(control, xray):
        calls.append(1)
        return data

    monkeypatch.setattr(updates_router, "check_all", fake_check_all)
    monkeypatch.setattr(main.upgrades, "check_log_start", lambda: "t0")
    monkeypatch.setattr(main.upgrades, "check_log_result", lambda result: None)
    monkeypatch.setattr(main.upgrades, "status", lambda: {"finished_at": None, "running": False})
    monkeypatch.setattr(updates_router, "CHECK_CACHE_TTL", 600.0)
    monkeypatch.setattr(updates_router, "CHECK_CACHE_MIN_INTERVAL", 30.0)
    monkeypatch.setitem(updates_router._check_cache, "at", 0.0)
    monkeypatch.setitem(updates_router._check_cache, "data", None)

    r1 = client.get("/api/upgrades/check", headers=h)
    assert r1.status_code == 200 and len(calls) == 1 and "cached" not in r1.json()
    r2 = client.get("/api/upgrades/check", headers=h)
    assert r2.json()["cached"] is True and len(calls) == 1
    r3 = client.get("/api/upgrades/check?refresh=true", headers=h)
    assert r3.json().get("throttled") is True and len(calls) == 1
    monkeypatch.setitem(updates_router._check_cache, "at", 0.0)
    r4 = client.get("/api/upgrades/check", headers=h)
    assert len(calls) == 2 and "cached" not in r4.json()
    monkeypatch.setitem(updates_router._check_cache, "at", 0.0)
    monkeypatch.setitem(updates_router._check_cache, "data", None)

    assert client.get("/api/upgrades/status", headers=h).json()["running"] is False
    assert client.post("/api/upgrades/apply", json={"components": ["project"]}, headers=h).status_code == 400
    monkeypatch.setattr(main.upgrades, "start",
                        lambda components, force=False: {"started": True, "components": components})
    r = client.post("/api/upgrades/apply", json={"components": ["project"], "confirm": "UPDATE"}, headers=h)
    assert r.status_code == 202 and r.json()["started"] is True
    monkeypatch.setattr(main.upgrades, "start", raiser(UpgradeError("busy")))
    r = client.post("/api/upgrades/apply", json={"components": ["project"], "confirm": "UPDATE"}, headers=h)
    assert r.status_code == 409


# --- xray ------------------------------------------------------------------

def test_xray_router(client, monkeypatch):
    h = auth_header()
    monkeypatch.setattr(main.xray, "versions",
                        lambda: {"engine": "sing-box", "version": "1.14.10", "installed": True})
    monkeypatch.setattr(main.xray, "health", lambda: {"enabled": True, "fails": 0})
    monkeypatch.setattr(main.xray, "set_failover_enabled", lambda enabled: {"enabled": enabled})
    assert client.get("/api/xray/versions", headers=h).json()["version"] == "1.14.10"
    assert client.get("/api/xray/health", headers=h).json()["enabled"] is True
    assert client.post("/api/xray/health", json={"enabled": False}, headers=h).json()["enabled"] is False
    monkeypatch.setattr(main.xray, "set_failover_enabled", raiser(XrayError("no")))
    assert client.post("/api/xray/health", json={"enabled": True}, headers=h).status_code == 400


# --- vpn_servers -----------------------------------------------------------

def test_vpn_servers_router_sources_and_actions(client, monkeypatch):
    h = auth_header()
    store = main.vpn_registry_store
    payload_stub = {"servers": [], "sources": [], "active": None,
                    "counts": {"active": 0}, "missing_retention_days": 14}
    monkeypatch.setattr(store, "sync_active_from_xray", lambda now=None: {"active": None})
    monkeypatch.setattr(store, "payload", lambda now=None, run_prune=False: payload_stub)
    monkeypatch.setattr(store, "refresh_subscription", lambda sid, run_host, now=None: {"seen": 1})
    assert client.get("/api/vpn/servers", headers=h).status_code == 200

    # auto-detect: manual_link
    monkeypatch.setattr(store, "detect_source", lambda address: "manual_link")
    monkeypatch.setattr(store, "add_manual_link", lambda link, label: "link-1")
    r = client.post("/api/vpn/sources", json={"url": "vless://u@h:443"}, headers=h)
    assert r.status_code == 200 and r.json()["source_kind"] == "manual_link"

    # auto-detect: subscription + refresh error не ломает ответ
    monkeypatch.setattr(store, "detect_source", lambda address: "subscription")
    monkeypatch.setattr(store, "add_subscription", lambda url, label, hours=None, hwid="": "sub-1")
    monkeypatch.setattr(store, "refresh_subscription", raiser(RuntimeError("sub down")))
    r = client.post("/api/vpn/sources", json={"url": "https://sub.example/x"}, headers=h)
    assert r.status_code == 200 and r.json()["ok"] is False and r.json()["refresh"]["error"] == "sub down"
    monkeypatch.setattr(store, "refresh_subscription", lambda sid, run_host, now=None: {"seen": 1})

    # awg_config (ветка detected kind)
    monkeypatch.setattr(store, "add_awg_config", lambda config, label: "awg-1")
    r = client.post("/api/vpn/sources", json={"url": "[Interface]\n", "kind": "auto"}, headers=h)
    assert r.status_code == 200 and r.json()["source_kind"] == "awg_config"
    # awg_config через kind=awg
    r = client.post("/api/vpn/sources", json={"kind": "awg", "address": "[Interface]\n"}, headers=h)
    assert r.status_code == 200 and r.json()["source_id"] == "awg-1"

    # yaml_config
    monkeypatch.setattr(store, "add_uploaded_subscription", lambda filename, content, label: "sub-y")
    r = client.post("/api/vpn/sources",
                    json={"kind": "yaml", "filename": "sub.yaml", "config": "proxies:\n  - x"},
                    headers=h)
    assert r.status_code == 200 and r.json()["source_kind"] == "subscription"

    # неизвестный/битый kind
    monkeypatch.setattr(store, "detect_source", raiser(ValueError("плохой адрес")))
    assert client.post("/api/vpn/sources", json={"url": "ftp://x"}, headers=h).status_code == 400

    # refresh endpoint
    assert client.post("/api/vpn/sources/refresh", json={"id": "sub-1"}, headers=h).json()["refresh"] == {"seen": 1}
    monkeypatch.setattr(store, "refresh_subscription", raiser(ValueError("нет источника")))
    assert client.post("/api/vpn/sources/refresh", json={"id": "x"}, headers=h).status_code == 400
    monkeypatch.setattr(store, "refresh_subscription", raiser(RuntimeError("boom")))
    assert client.post("/api/vpn/sources/refresh", json={"id": "x"}, headers=h).status_code == 502

    # remove endpoint
    monkeypatch.setattr(store, "remove_source", lambda sid: {"removed_source": sid, "removed_servers": 0})
    assert client.post("/api/vpn/sources/remove", json={"id": "sub-1"}, headers=h).json()["ok"] is True
    monkeypatch.setattr(store, "remove_source", raiser(ValueError("нет")))
    assert client.post("/api/vpn/sources/remove", json={"id": "x"}, headers=h).status_code == 400

    # actions: favorite / activate / delete / deactivate / неизвестное / ошибки
    monkeypatch.setattr(store, "favorite_server", lambda sid, fav: {"id": sid, "favorite": fav})
    monkeypatch.setattr(store, "activate_server", lambda sid, run_host: {"ok": True, "id": sid})
    monkeypatch.setattr(store, "delete_server", lambda sid: {"deleted": sid})
    monkeypatch.setattr(store, "deactivate_vpn", lambda run_host: {"ok": True, "deactivated": True})
    for action in ("favorite", "activate", "delete", "deactivate"):
        r = client.post("/api/vpn/servers/action",
                        json={"id": "s1", "action": action, "favorite": True}, headers=h)
        assert r.status_code == 200, (action, r.text)
    assert client.post("/api/vpn/servers/action",
                       json={"id": "s1", "action": "bogus"}, headers=h).status_code == 400
    monkeypatch.setattr(store, "favorite_server", raiser(ValueError("нет сервера")))
    assert client.post("/api/vpn/servers/action",
                       json={"id": "x", "action": "favorite"}, headers=h).status_code == 400
    monkeypatch.setattr(store, "activate_server", raiser(RuntimeError("switch fail")))
    assert client.post("/api/vpn/servers/action",
                       json={"id": "x", "action": "activate"}, headers=h).status_code == 502

    # ping / speed / geo(payload)
    monkeypatch.setattr(store, "ping_servers", lambda run_host: {"pinged": 3})
    assert client.post("/api/vpn/servers/ping", headers=h).json()["pinged"] == 3
    monkeypatch.setattr(store, "ping_servers", raiser(RuntimeError("ping fail")))
    assert client.post("/api/vpn/servers/ping", headers=h).status_code == 502

    monkeypatch.setattr(main.xray, "bench", lambda: {"name": "DE#1", "mbit": 42.0})
    monkeypatch.setattr(store, "set_active_speed", lambda result: None)
    assert client.post("/api/vpn/servers/speed", headers=h).json()["bench"]["mbit"] == 42.0
    monkeypatch.setattr(main.xray, "bench", raiser(XrayError("no active")))
    assert client.post("/api/vpn/servers/speed", headers=h).status_code == 400

    monkeypatch.setattr(store, "detect_server_country",
                        lambda sid, run_host: {"id": sid, "country_ru": "Германия"})
    r = client.post("/api/vpn/servers/geo", json={"id": "s1"}, headers=h)
    assert r.status_code == 200 and r.json()["detected"]["country_ru"] == "Германия"
    monkeypatch.setattr(store, "detect_server_country", raiser(ValueError("нет")))
    assert client.post("/api/vpn/servers/geo", json={"id": "x"}, headers=h).status_code == 400
    monkeypatch.setattr(store, "detect_server_country", raiser(RuntimeError("geo fail")))
    assert client.post("/api/vpn/servers/geo", json={"id": "x"}, headers=h).status_code == 502


# --- backups ---------------------------------------------------------------

def test_backups_router(client, monkeypatch):
    h = auth_header()
    monkeypatch.setattr(backups_router, "list_backups", lambda: {"config": [], "presets": []})
    monkeypatch.setattr(backups_router, "create_config_backup",
                        lambda store: {"backup": "config.bak.1"})
    assert client.get("/api/backups", headers=h).status_code == 200
    r = client.post("/api/backups/config", headers=h)
    assert r.status_code == 200 and r.json()["ok"] is True

    cfg_content = 'NFQWS2_OPT="--filter-tcp=443"\n'
    monkeypatch.setattr(backups_router, "read_config_backup",
                        lambda name: cfg_content if name == "ok" else (_ for _ in ()).throw(BackupError("нет бэкапа")))
    written = {}
    monkeypatch.setattr(main.config_store, "write",
                        lambda content: written.update(content=content) or {"path": "/config", "content": content,
                                                                             "size": len(content), "mtime": "t"})
    monkeypatch.setattr(main.control, "action", lambda action: {"ok": True, "action": action, "state": "active"})
    r = client.post("/api/backups/config/restore",
                    json={"name": "ok", "restart": True}, headers=h)
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["status"]["action"] == "restart"
    assert "NFQWS2_OPT" in written["content"]
    r = client.post("/api/backups/config/restore",
                    json={"name": "ok", "restart": False}, headers=h)
    assert r.status_code == 200 and "status" not in r.json()
    assert client.post("/api/backups/config/restore", json={"name": "bad"}, headers=h).status_code == 400

    # ошибки записи конфига
    monkeypatch.setattr(main.config_store, "write", raiser(ConfigNotFound("нет файла")))
    assert client.post("/api/backups/config/restore", json={"name": "ok"}, headers=h).status_code == 404
    monkeypatch.setattr(main.config_store, "write", raiser(ConfigError("битый")))
    assert client.post("/api/backups/config/restore", json={"name": "ok"}, headers=h).status_code == 400

    monkeypatch.setattr(backups_router, "read_config_archive", lambda name: cfg_content)
    monkeypatch.setattr(main.config_store, "write",
                        lambda content: {"path": "/config", "content": content, "size": 1, "mtime": "t"})
    r = client.post("/api/backups/config-archive/restore", json={"name": "arch", "restart": False}, headers=h)
    assert r.status_code == 200 and r.json()["restored"] == "arch"
    monkeypatch.setattr(backups_router, "read_config_archive", raiser(BackupError("нет архива")))
    assert client.post("/api/backups/config-archive/restore", json={"name": "x"}, headers=h).status_code == 400

    # ошибка restart не валит восстановление
    monkeypatch.setattr(main.control, "action", raiser(ControlError("restart fail")))
    r = client.post("/api/backups/config/restore", json={"name": "ok", "restart": True}, headers=h)
    assert r.status_code == 200 and r.json()["restart_error"] == "restart fail"

    # пресеты/списки
    monkeypatch.setattr(backups_router, "restore_preset", lambda filename: {"restored": "local/x"})
    assert client.post("/api/backups/preset/restore", json={"filename": "f"}, headers=h).status_code == 200
    monkeypatch.setattr(backups_router, "restore_preset", raiser(BackupError("bad preset")))
    assert client.post("/api/backups/preset/restore", json={"filename": "f"}, headers=h).status_code == 400
    monkeypatch.setattr(backups_router, "restore_list", lambda kind, filename: {"restored": "hosts"})
    assert client.post("/api/backups/list/restore",
                       json={"kind": "backup", "filename": "f"}, headers=h).status_code == 200
    monkeypatch.setattr(backups_router, "restore_list", raiser(BackupError("bad list")))
    assert client.post("/api/backups/list/restore",
                       json={"kind": "backup", "filename": "f"}, headers=h).status_code == 400

    # данные: создание
    monkeypatch.setattr(backups_router, "create_data_archive",
                        lambda: {"data": "data.tar.gz", "config": "config-1", "size": 10})
    assert client.post("/api/backups/data", headers=h).status_code == 200
    monkeypatch.setattr(backups_router, "create_data_archive", raiser(BackupError("no space")))
    assert client.post("/api/backups/data", headers=h).status_code == 500


def test_backups_router_data_restore(client, monkeypatch, tmp_path):
    h = auth_header()
    extracted = tmp_path / "extracted"
    extracted.mkdir()

    def fake_extract(filename):
        return extracted

    monkeypatch.setattr(backups_router, "extract_data_archive", fake_extract)
    monkeypatch.setattr(backups_router, "create_data_archive",
                        lambda: {"data": "safety-data.tar.gz", "config": "c", "size": 1})
    replaced: list = []
    monkeypatch.setattr(backups_router, "replace_data_root", lambda path: replaced.append(path))
    monkeypatch.setattr(main.control, "action",
                        lambda action: {"ok": True, "action": action, "state": "active"})
    assert client.post("/api/backups/data/restore", json={"filename": "data.tar.gz"}, headers=h).status_code == 400
    r = client.post("/api/backups/data/restore",
                    json={"filename": "data.tar.gz", "confirm": "RESTORE"}, headers=h)
    assert r.status_code == 200 and r.json()["ok"] is True and replaced == [extracted]

    # ошибка извлечения
    monkeypatch.setattr(backups_router, "extract_data_archive", raiser(BackupError("битый архив")))
    assert client.post("/api/backups/data/restore",
                       json={"filename": "x", "confirm": "RESTORE"}, headers=h).status_code == 400

    # ошибка создания safety-архива
    extracted2 = tmp_path / "extracted2"
    extracted2.mkdir()
    monkeypatch.setattr(backups_router, "extract_data_archive", lambda filename: extracted2)
    monkeypatch.setattr(backups_router, "create_data_archive", raiser(BackupError("нет места")))
    assert client.post("/api/backups/data/restore",
                       json={"filename": "x", "confirm": "RESTORE"}, headers=h).status_code == 500
    assert not extracted2.exists()

    # ошибка применения -> откат через safety-архив
    extracted3 = tmp_path / "extracted3"
    extracted3.mkdir()
    rollback_dir = tmp_path / "rollback"
    rollback_dir.mkdir()
    calls = {"extract": 0}

    def extract_seq(filename):
        calls["extract"] += 1
        return extracted3 if calls["extract"] == 1 else rollback_dir

    monkeypatch.setattr(backups_router, "extract_data_archive", extract_seq)
    monkeypatch.setattr(backups_router, "create_data_archive",
                        lambda: {"data": "safety-data.tar.gz", "config": "c", "size": 1})
    actions = []

    def action(name):
        actions.append(name)
        if name == "start" and actions.count("start") == 1:
            return {"ok": True, "state": "inactive"}  # сервис не поднялся -> ошибка
        return {"ok": True, "state": "active"}

    monkeypatch.setattr(main.control, "action", action)
    replaced.clear()
    r = client.post("/api/backups/data/restore",
                    json={"filename": "x", "confirm": "RESTORE"}, headers=h)
    assert r.status_code == 500 and "не запустился" in r.json()["detail"]
    assert len(replaced) >= 2
    assert actions[-1] == "start"
    assert not extracted3.exists()
