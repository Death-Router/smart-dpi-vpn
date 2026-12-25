"""Тесты смены DNS: host-скрипт dns-config.py и HTTP API панели."""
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
        key = f"{cmd[0]} {' '.join(cmd[1:])}"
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
        _ = key
        return cp(0)

    monkeypatch.setattr(dc, "_run", fake_run)
    return dc, state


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
    # netplan apply не вызывается — иначе снова сбросится ip rule
    assert not any(call[:2] == [dc.NETPLAN_BIN, "apply"] for call in state["calls"])
    backup = Path(out["backup"])
    assert backup.is_dir() and (backup / "50-cloud-init.yaml").is_file()


def test_set_servers_falls_back_to_ip_rule_and_route(tmp_path, monkeypatch):
    dc = load_module()
    dc, state = _fake_policy_env(dc, tmp_path, monkeypatch, rule=False, route=False,
                                 vless_up=False)
    # в приложении есть route replace только если iface есть; проверим оба действия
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


# --- HTTP API ---------------------------------------------------------------

@pytest.fixture()
def client():
    from app import main

    with TestClient(main.app) as test_client:
        yield test_client


def test_dns_config_api_get_and_validation(client, monkeypatch):
    from app import main
    from app.routers import system as system_router

    seen: list[tuple[str, list[str], float]] = []

    def fake_run_host(tool, args, timeout=None):
        seen.append((tool, list(args), float(timeout or 0)))
        if args[1] == "status":
            return cp(0, json.dumps({
                "ok": True, "wan_if": "enp2s0", "upstream": ["77.88.8.8"],
                "configured": ["77.88.8.8"], "policy": {"ok": True},
            }))
        return cp(0, json.dumps({
            "ok": True, "servers": args[2:], "upstream": args[2:],
            "policy": {"ok": True}, "policy_restored": False, "message": "ok",
        }))

    monkeypatch.setattr(main.control, "run_host", fake_run_host)
    h = _auth_header()
    res = client.get("/api/dns/config", headers=h)
    assert res.status_code == 200 and res.json()["wan_if"] == "enp2s0"
    assert seen[-1][0] == "/usr/bin/python3"
    assert seen[-1][1] == ["/usr/local/sbin/dns-config.py", "status"]

    for bad in ([], ["127.0.0.1"], ["not-an-ip"], ["1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4", "9.9.9.9"]):
        r = client.post("/api/dns/config", json={"servers": bad}, headers=h)
        assert r.status_code == 400, bad

    system_router._dns_cache.update(at=123.0, data={"servers": 1})
    ok = client.post("/api/dns/config", json={"servers": ["77.88.8.8", "77.88.8.1"]}, headers=h)
    assert ok.status_code == 200
    assert seen[-1][1] == ["/usr/local/sbin/dns-config.py", "set", "77.88.8.8", "77.88.8.1"]
    assert system_router._dns_cache["data"] is None


def test_dns_config_api_host_errors(client, monkeypatch):
    from app import main

    h = _auth_header()
    monkeypatch.setattr(main.control, "run_host",
                        lambda tool, args, timeout=None: cp(1, json.dumps({"ok": False, "error": "нет root"})))
    r = client.get("/api/dns/config", headers=h)
    assert r.status_code == 502 and "нет root" in r.json()["detail"]

    monkeypatch.setattr(main.control, "run_host",
                        lambda tool, args, timeout=None: cp(0, "not json"))
    assert client.get("/api/dns/config", headers=h).status_code == 502

    def boom(tool, args, timeout=None):
        raise RuntimeError("host недоступен")

    monkeypatch.setattr(main.control, "run_host", boom)
    assert client.post("/api/dns/config", json={"servers": ["77.88.8.8"]},
                       headers=h).status_code == 502
