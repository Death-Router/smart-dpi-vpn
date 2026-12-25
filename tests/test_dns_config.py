"""Тесты DNS-серверов: host-скрипт dns-config.py (реестр/проверка/policy) и HTTP API."""
from __future__ import annotations

import base64
import importlib.util
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "packaging" / "scripts" / "dns-config.py"


def load_module():
    spec = importlib.util.spec_from_file_location("dns_config", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def cp(rc: int, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=rc, stdout=out, stderr=err)


def _auth_header() -> dict[str, str]:
    token = base64.b64encode(b"admin:test-password-123").decode()
    return {"Authorization": f"Basic {token}"}


# --- host-скрипт ------------------------------------------------------------

def test_validate_servers_normalizes_and_rejects_bad():
    dc = load_module()
    assert dc.validate_servers(["77.88.8.8", "77.88.8.1", "77.88.8.8"]) == [
        "77.88.8.8", "77.88.8.1"
    ]
    assert dc.validate_servers([" 2001:4860:4860::8888 "]) == ["2001:4860:4860::8888"]
    for bad in ([], ["not-ip"], ["127.0.0.1"], ["0.0.0.0"], ["fe80::1"], ["224.0.0.1"],
                ["1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4", "9.9.9.9"]):
        with pytest.raises(dc.DnsConfigError):
            dc.validate_servers(bad)


def _fake_policy_env(dc, tmp_path, monkeypatch, *, rule: bool, route: bool,
                     vless_up: bool = True):
    split = tmp_path / "split.env"
    split.write_text("WAN_IF=wan0\n", encoding="utf-8")
    transport = tmp_path / "transport"
    transport.write_text("vless\n", encoding="utf-8")
    resolv = tmp_path / "resolv.conf"
    resolv.write_text("nameserver 1.1.1.1\n", encoding="utf-8")
    netplan_dir = tmp_path / "netplan"
    netplan_dir.mkdir()
    (netplan_dir / "50-cloud-init.yaml").write_text("network: {}\n", encoding="utf-8")
    for attr, value in (
        ("SPLIT_ENV", split), ("TRANSPORT_FILE", transport), ("RESOLV_RUN", resolv),
        ("NETPLAN_DIR", netplan_dir), ("BACKUP_DIR", tmp_path / "backups"),
        ("SERVERS_FILE", tmp_path / "dns-servers.json"),
        ("VLESS_ROUTE_UP", str(tmp_path / "vless-route-up.sh") if vless_up else str(tmp_path / "nope")),
    ):
        monkeypatch.setattr(dc, attr, value)
    if vless_up:
        Path(dc.VLESS_ROUTE_UP).write_text("#!/bin/bash\n", encoding="utf-8")
    monkeypatch.setattr(dc, "_is_root", lambda: True)
    monkeypatch.setattr(dc, "_resolved_dot", lambda: "yes")

    state: dict[str, Any] = {
        "netplan": ["1.1.1.1", "1.0.0.1"],
        "runtime": ["1.1.1.1", "1.0.0.1"],
        "rule": rule,
        "route": route,
        "calls": [],
        "fail_rule_add": False,
    }

    def fake_run(cmd, timeout=20.0):
        state["calls"].append(list(cmd))
        if cmd[:2] == [dc.NETPLAN_BIN, "get"]:
            return cp(0, "".join(f"- {ip}\n" for ip in state["netplan"]))
        if cmd[:2] == [dc.NETPLAN_BIN, "set"]:
            arg = cmd[2]
            prefix = "ethernets.wan0.nameservers.addresses="
            if arg == prefix + "NULL":
                state["netplan"] = []
                return cp(0)
            raw = arg[len(prefix):].strip("[]")
            state["netplan"] = [part.strip().strip('"') for part in raw.split(",") if part.strip()]
            return cp(0)
        if cmd[:2] == [dc.RESOLVECTL_BIN, "dns"]:
            state["runtime"] = list(cmd[3:])
            return cp(0)
        if cmd == [dc.IP_BIN, "rule", "show"]:
            return cp(0, "100:\tfrom all fwmark 0x100/0x100 lookup 100\n"
                      if state["rule"] else "")
        if cmd == [dc.IP_BIN, "link", "show", "vless0"]:
            return cp(0, "vless0\n")
        if cmd == [dc.IP_BIN, "route", "show", "table", "100"]:
            return cp(0, "default dev vless0 scope link\n" if state["route"] else "")
        if cmd == [dc.VLESS_ROUTE_UP]:
            if vless_up:
                state["rule"] = True
                state["route"] = True
                return cp(0)
            return cp(1, "", "missing")
        if cmd[:3] == [dc.IP_BIN, "rule", "add"]:
            if state["fail_rule_add"]:
                return cp(1, "", "fail")
            state["rule"] = True
            return cp(0)
        if cmd[:3] == [dc.IP_BIN, "route", "replace"]:
            state["route"] = True
            return cp(0)
        return cp(0)

    monkeypatch.setattr(dc, "_run", fake_run)
    return dc, state


def test_status_reports_upstream_netplan_and_policy(tmp_path, monkeypatch):
    dc = load_module()
    split = tmp_path / "split.env"
    split.write_text("WAN_IF=wan0\nLAN_IF=lan0\n", encoding="utf-8")
    transport = tmp_path / "transport"
    transport.write_text("vless\n", encoding="utf-8")
    resolv = tmp_path / "resolv.conf"
    resolv.write_text("nameserver 77.88.8.8\nnameserver 77.88.8.1\n", encoding="utf-8")
    for attr, value in (("SPLIT_ENV", split), ("TRANSPORT_FILE", transport),
                        ("RESOLV_RUN", resolv)):
        monkeypatch.setattr(dc, attr, value)

    def fake_run(cmd, timeout=20.0):
        if cmd[:2] == [dc.NETPLAN_BIN, "get"]:
            return cp(0, "- 77.88.8.8\n- 77.88.8.1\n")
        if cmd == [dc.IP_BIN, "rule", "show"]:
            return cp(0, "100:\tfrom all fwmark 0x100/0x100 lookup 100\n")
        if cmd == [dc.IP_BIN, "link", "show", "vless0"]:
            return cp(0, "vless0\n")
        if cmd == [dc.IP_BIN, "route", "show", "table", "100"]:
            return cp(0, "default dev vless0 scope link\n")
        return cp(0, "")

    monkeypatch.setattr(dc, "_run", fake_run)
    monkeypatch.setattr(dc, "_resolved_dot", lambda: "yes")
    out = dc.get_status()
    assert out["ok"] is True
    assert out["wan_if"] == "wan0" and out["transport"] == "vless"
    assert out["upstream"] == ["77.88.8.8", "77.88.8.1"]
    assert out["configured"] == ["77.88.8.8", "77.88.8.1"]
    assert out["dns_over_tls"] == "yes"
    assert out["policy"] == {
        "rule_ok": True, "route_ok": True, "iface": "vless0",
        "iface_ok": True, "ok": True,
    }


def test_set_servers_restores_policy_side_effect(tmp_path, monkeypatch):
    dc = load_module()
    dc, state = _fake_policy_env(dc, tmp_path, monkeypatch, rule=False, route=False)
    out = dc.set_servers(["77.88.8.8", "77.88.8.1"])
    assert out["ok"] is True
    assert out["servers"] == ["77.88.8.8", "77.88.8.1"]
    assert out["configured"] == ["77.88.8.8", "77.88.8.1"]
    assert out["policy"]["ok"] is True
    assert out["policy_restored"] is True
    assert "vless-route-up" in out["policy_actions"]
    assert state["runtime"] == ["77.88.8.8", "77.88.8.1"]
    assert [dc.RESOLVECTL_BIN, "dns", "wan0", "77.88.8.8", "77.88.8.1"] in state["calls"]
    assert any(call[:2] == [dc.SYSTEMCTL_BIN, "restart"] for call in state["calls"])
    assert not any(call[:2] == [dc.NETPLAN_BIN, "apply"] for call in state["calls"])
    backup = Path(out["backup"])
    assert backup.is_dir() and (backup / "50-cloud-init.yaml").is_file()


def test_set_servers_falls_back_to_ip_rule_and_route(tmp_path, monkeypatch):
    dc = load_module()
    dc, state = _fake_policy_env(dc, tmp_path, monkeypatch, rule=False, route=False,
                                 vless_up=False)
    out = dc.set_servers(["77.88.8.8", "77.88.8.1"])
    assert out["policy"]["ok"] is True
    assert out["policy_actions"] == ["rule-add", "route-replace"]
    assert any(call[:3] == [dc.IP_BIN, "rule", "add"] for call in state["calls"])


def test_set_servers_rolls_back_when_policy_cannot_be_restored(tmp_path, monkeypatch):
    dc = load_module()
    dc, state = _fake_policy_env(dc, tmp_path, monkeypatch, rule=False, route=False,
                                 vless_up=False)
    state["fail_rule_add"] = True
    monkeypatch.setattr(dc, "ensure_policy", lambda transport: {
        "policy": {"rule_ok": False, "route_ok": False, "iface": "vless0",
                   "iface_ok": True, "ok": False},
        "actions": [], "restored": False,
    })
    with pytest.raises(dc.DnsConfigError, match="policy routing"):
        dc.set_servers(["77.88.8.8", "77.88.8.1"])
    assert state["netplan"] == ["1.1.1.1", "1.0.0.1"]
    assert state["runtime"] == ["1.1.1.1", "1.0.0.1"]
    assert any(call[:2] == [dc.SYSTEMCTL_BIN, "restart"] for call in state["calls"])


def test_registry_lists_seeds_adds_deletes_with_active_guard(tmp_path, monkeypatch):
    dc = load_module()
    dc, state = _fake_policy_env(dc, tmp_path, monkeypatch, rule=True, route=True)
    state["netplan"] = ["77.88.8.8", "77.88.8.1"]
    state["runtime"] = ["77.88.8.8", "77.88.8.1"]
    out = dc.list_profiles()
    names = [s["name"] for s in out["servers"]]
    assert names[:4] == ["Яндекс DNS", "Cloudflare DNS", "Google DNS", "Quad9"]
    active = [s for s in out["servers"] if s["active"]]
    assert len(active) == 1 and active[0]["name"] == "Яндекс DNS"
    assert out["counts"] == {"total": 4, "active": 1, "reserve": 3}
    yandex_id = active[0]["id"]

    added = dc.add_profile("Мой DNS", ["208.67.222.222", "208.67.220.220"])
    mine = next(s for s in added["servers"] if s["name"] == "Мой DNS")
    assert mine["active"] is False and mine["ips"] == ["208.67.222.222", "208.67.220.220"]
    assert added["counts"]["total"] == 5
    with pytest.raises(dc.DnsConfigError, match="уже добавлен"):
        dc.add_profile("Дубль", ["8.8.8.8", "8.8.4.4"])
    with pytest.raises(dc.DnsConfigError, match="нельзя удалить активный"):
        dc.action_profile("delete", yandex_id)

    after = dc.action_profile("delete", mine["id"])
    assert all(s["id"] != mine["id"] for s in after["servers"])
    assert after["counts"]["total"] == 4


def test_registry_activate_applies_dns_and_check_stores_result(tmp_path, monkeypatch):
    dc = load_module()
    dc, state = _fake_policy_env(dc, tmp_path, monkeypatch, rule=True, route=True)
    state["netplan"] = ["77.88.8.8", "77.88.8.1"]
    state["runtime"] = ["77.88.8.8", "77.88.8.1"]
    before = dc.list_profiles()
    google = next(s for s in before["servers"] if s["name"] == "Google DNS")
    out = dc.action_profile("activate", google["id"])
    assert out["active_id"] == google["id"]
    assert next(s for s in out["servers"] if s["id"] == google["id"])["active"] is True
    assert state["netplan"] == ["8.8.8.8", "8.8.4.4"]
    assert state["runtime"] == ["8.8.8.8", "8.8.4.4"]
    assert out["policy"]["ok"] is True

    seen: list[list[str]] = []

    def fake_probe(ips):
        seen.append(list(ips))
        return {"at": 123, "ok": True, "partial": False, "dot_ok": True,
                "ms": 20, "dot_ms": 30,
                "results": [{"ip": ips[0], "ok": True, "ms": 20, "dot_ok": True}]}

    monkeypatch.setattr(dc, "probe_profile", fake_probe)
    checked = dc.action_profile("check", google["id"])
    assert seen == [["8.8.8.8", "8.8.4.4"]]
    tile = next(s for s in checked["servers"] if s["id"] == google["id"])
    assert tile["last_check"]["at"] == 123 and tile["last_check"]["ok"] is True
    assert checked["message"] == "Проверка DNS: OK"
    saved = json.loads(Path(dc.SERVERS_FILE).read_text(encoding="utf-8"))
    saved_tile = next(s for s in saved["servers"] if s["id"] == google["id"])
    assert saved_tile["last_check"]["ms"] == 20


def test_probe_profile_aggregates_servers(monkeypatch):
    dc = load_module()
    monkeypatch.setattr(dc, "probe_server", lambda ip: {
        "ip": ip, "ok": ip != "1.0.0.1", "status": "ok" if ip != "1.0.0.1" else "timeout",
        "ms": 20 if ip != "1.0.0.1" else None,
        "dot_ok": ip != "1.0.0.1", "dot_ms": 30 if ip != "1.0.0.1" else None,
    })
    out = dc.probe_profile(["1.1.1.1", "1.0.0.1"])
    assert out["ok"] is True and out["partial"] is True
    assert out["dot_ok"] is True and out["ms"] == 20 and len(out["results"]) == 2
    bad = dc.probe_profile(["1.0.0.1"])
    assert bad["ok"] is False and bad["partial"] is False


# --- HTTP API ---------------------------------------------------------------

@pytest.fixture()
def client():
    from app import main

    with TestClient(main.app) as test_client:
        yield test_client


def test_dns_servers_api_list_add_and_validation(client, monkeypatch):
    from app import main

    seen: list[tuple[str, list[str], float]] = []

    def fake_run_host(tool, args, timeout=None):
        seen.append((tool, list(args), float(timeout or 0)))
        return cp(0, json.dumps({
            "ok": True, "servers": [], "active_id": None,
            "counts": {"total": 0, "active": 0, "reserve": 0}, "policy": {"ok": True},
        }))

    monkeypatch.setattr(main.control, "run_host", fake_run_host)
    h = _auth_header()
    res = client.get("/api/dns/servers", headers=h)
    assert res.status_code == 200 and seen[-1][1] == ["/usr/local/sbin/dns-config.py", "list"]

    added = client.post("/api/dns/servers",
                        json={"address": "Мой DNS; 77.88.8.8, 77.88.8.1"}, headers=h)
    assert added.status_code == 200
    assert seen[-1][1] == ["/usr/local/sbin/dns-config.py", "add", "Мой DNS",
                           "77.88.8.8", "77.88.8.1"]
    assert seen[-1][2] == 20.0

    unnamed = client.post("/api/dns/servers",
                          json={"address": "1.1.1.1 1.0.0.1"}, headers=h)
    assert unnamed.status_code == 200
    assert seen[-1][1][2] == "" and seen[-1][1][3:] == ["1.1.1.1", "1.0.0.1"]

    for bad in ({}, {"address": "not-an-ip"}, {"address": "127.0.0.1"},
                {"address": "1.1.1.1, 1.0.0.1, 8.8.8.8, 8.8.4.4, 9.9.9.9"},
                {"address": "77.88.8.8; ;"}, {"servers": []}):
        r = client.post("/api/dns/servers", json=bad, headers=h)
        assert r.status_code == 400, bad


def test_dns_servers_api_action_calls_and_cache(client, monkeypatch):
    from app import main
    from app.routers import system as system_router

    seen: list[list[str]] = []

    def fake_run_host(tool, args, timeout=None):
        seen.append(list(args))
        return cp(0, json.dumps({"ok": True, "servers": [], "policy": {"ok": True}}))

    monkeypatch.setattr(main.control, "run_host", fake_run_host)
    h = _auth_header()
    for action in ("activate", "delete", "check"):
        system_router._dns_cache.update(at=123.0, data={"servers": 1})
        r = client.post("/api/dns/servers/action",
                        json={"id": "dns-abc", "action": action}, headers=h)
        assert r.status_code == 200, action
        assert seen[-1] == ["/usr/local/sbin/dns-config.py", action, "dns-abc"]
        if action == "activate":
            assert system_router._dns_cache["data"] is None
        else:
            assert system_router._dns_cache["data"] == {"servers": 1}

    assert client.post("/api/dns/servers/action",
                       json={"id": "dns-abc", "action": "boom"}, headers=h).status_code == 400
    assert client.post("/api/dns/servers/action",
                       json={"id": "", "action": "delete"}, headers=h).status_code == 400


def test_dns_servers_api_host_errors(client, monkeypatch):
    from app import main

    h = _auth_header()

    def bad_run(args, kind="bad", error="ошибка"):
        return lambda tool, args_, timeout=None: cp(
            1, json.dumps({"ok": False, "error": error, "kind": kind})
        )

    monkeypatch.setattr(main.control, "run_host", bad_run("list", "bad", "DNS не найден"))
    r = client.get("/api/dns/servers", headers=h)
    assert r.status_code == 400 and "DNS не найден" in r.json()["detail"]

    monkeypatch.setattr(main.control, "run_host", bad_run("delete", "error", "сбой хоста"))
    assert client.post("/api/dns/servers/action",
                       json={"id": "dns-x", "action": "delete"}, headers=h).status_code == 502

    monkeypatch.setattr(main.control, "run_host",
                        lambda tool, args, timeout=None: cp(0, "not json"))
    assert client.get("/api/dns/servers", headers=h).status_code == 502

    def boom(tool, args, timeout=None):
        raise RuntimeError("host недоступен")

    monkeypatch.setattr(main.control, "run_host", boom)
    assert client.post("/api/dns/servers",
                       json={"address": "77.88.8.8"}, headers=h).status_code == 502
