"""Тесты DNS-серверов: dns-config.py (SmartDNS/протоколы/реестр) и HTTP API."""
from __future__ import annotations

import base64
import importlib.util
import json
import sqlite3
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


# --- host-скрипт: валидация и конфиг SmartDNS --------------------------------

def test_validate_servers_and_protocol_endpoints():
    dc = load_module()
    assert dc.validate_servers(["77.88.8.8", "77.88.8.1", "77.88.8.8"]) == [
        "77.88.8.8", "77.88.8.1",
    ]
    assert dc.validate_servers([" 2001:4860:4860::8888 "]) == ["2001:4860:4860::8888"]
    for bad in ([], ["not-ip"], ["127.0.0.1"], ["0.0.0.0"], ["fe80::1"], ["224.0.0.1"],
                ["1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4", "9.9.9.9"]):
        with pytest.raises(dc.DnsConfigError):
            dc.validate_servers(bad)

    assert dc.validate_endpoints("tcp", ["8.8.8.8:53"]) == ["8.8.8.8"]
    assert dc.validate_endpoints("tcp", ["8.8.8.8:5353"]) == ["8.8.8.8:5353"]
    assert dc.validate_endpoints("dot", ["tls://dns.google:853"]) == ["dns.google"]
    assert dc.validate_endpoints("dot", ["1.1.1.1:853"]) == ["1.1.1.1"]
    assert dc.validate_endpoints("doq", ["quic://dns.adguard-dns.com"]) == ["dns.adguard-dns.com"]
    assert dc.validate_endpoints("doh", ["dns.google"]) == ["https://dns.google/dns-query"]
    assert dc.validate_endpoints("doh", ["https://dns.google"]) == ["https://dns.google/dns-query"]
    assert dc.validate_endpoints(
        "doh", ["https://doh.example:8443/custom?x=1"]
    ) == ["https://doh.example:8443/custom?x=1"]
    assert dc.validate_endpoints("doh3", ["h3://dns.google/dns-query"]) == [
        "https://dns.google/dns-query"
    ]
    assert dc.normalize_protocol("tls") == "dot"
    assert dc.normalize_protocol("HTTPS") == "doh"
    assert dc.normalize_protocol("h3") == "doh3"
    assert dc.normalize_protocol("quic") == "doq"
    with pytest.raises(dc.DnsConfigError):
        dc.normalize_protocol("dnscrypt")

    for protocol, values in (
        ("udp", ["dns.google"]),
        ("doh", ["http://dns.google/dns-query"]),
        ("doh", ["https://localhost/dns-query"]),
        ("doh", ["https://user:pass@dns.google/dns-query"]),
        ("doh", ["https://dns.google/dns-query#frag"]),
        ("dot", ["https://dns.google"]),
        ("udp", ["tcp://1.1.1.1"]),
        ("doq", ["quic://127.0.0.1"]),
    ):
        with pytest.raises(dc.DnsConfigError):
            dc.validate_endpoints(protocol, values)

    assert dc.normalize_host_ip("83.220.169.155", "doh") == "83.220.169.155"
    assert dc.normalize_host_ip("83.220.169.155:8443", "doq") == "83.220.169.155:8443"
    assert dc.normalize_host_ip("2001:db8::1", "doq") == "2001:db8::1"
    for proto, bad in (("udp", "1.1.1.1"), ("doh", "localhost"), ("doh", "1.1.1.1:0"),
                       ("doh", "https://1.1.1.1"), ("dot", "127.0.0.1")):
        with pytest.raises(dc.DnsConfigError):
            dc.normalize_host_ip(bad, proto)

    pin_b64 = "0yqjdswiDyQQf2IxjbDiPbB9t60QakfbJQye6KSipt0="
    pin_hex = dc.normalize_pin(
        __import__("base64").b64decode(pin_b64).hex()
    )
    assert pin_b64 == pin_hex == dc.normalize_pin(pin_b64)
    assert dc.normalize_pins([pin_b64, pin_b64], "doh") == [pin_b64]
    with pytest.raises(dc.DnsConfigError):
        dc.normalize_pins([pin_b64], "udp")
    for bad in ("abc", "0" * 63, "z" * 44):
        with pytest.raises(dc.DnsConfigError):
            dc.normalize_pin(bad)


def test_smartdns_config_lines_for_all_protocols():
    dc = load_module()
    cases = {
        "udp": (["1.1.1.1"], "server 1.1.1.1"),
        "tcp": (["8.8.8.8"], "server-tcp 8.8.8.8"),
        "dot": (["dns.google"], "server-tls dns.google"),
        "doh": (["https://cloudflare-dns.com/dns-query"],
                "server-https https://cloudflare-dns.com/dns-query"),
        "doq": (["dns.adguard-dns.com"], "server-quic dns.adguard-dns.com"),
        "doh3": (["https://dns.google/dns-query"],
                 "server-http3 https://dns.google/dns-query"),
    }
    for protocol, (servers, expected) in cases.items():
        text = dc.render_smartdns_config(protocol, servers)
        assert "bind 127.0.0.1:5300" in text
        assert "bind-tcp 127.0.0.1:5300" in text
        assert "speed-check-mode none" in text
        assert "cache-size 0" in text
        assert "server 1.1.1.1 -bootstrap-dns -exclude-default-group" in text
        assert "server 8.8.8.8 -bootstrap-dns -exclude-default-group" in text
        assert expected in text, (protocol, text)
    v6 = dc.render_smartdns_config("udp", dc.validate_endpoints("udp", ["2001:4860:4860::8888"]))
    assert "server [2001:4860:4860::8888]:53" in v6
    pin = "0yqjdswiDyQQf2IxjbDiPbB9t60QakfbJQye6KSipt0="
    adv = dc.render_smartdns_config(
        "doh", ["https://dns.adguard-dns.com/dns-query"],
        host_ip="94.140.14.14:8443", pins=[pin],
    )
    assert (
        "server-https https://dns.adguard-dns.com:8443/dns-query "
        "-host-ip 94.140.14.14 -spki-pin " + pin
    ) in adv
    dot = dc.render_smartdns_config(
        "dot", ["dns.google"], host_ip="8.8.8.8:8853", pins=[pin],
    )
    assert "server-tls dns.google:8853 -host-ip 8.8.8.8 -spki-pin " + pin in dot
    quic = dc.render_smartdns_config("doq", ["dns.adguard-dns.com"], host_ip="94.140.14.14")
    assert "server-quic dns.adguard-dns.com -host-ip 94.140.14.14" in quic


def test_parse_dns_stamps_and_lists():
    dc = load_module()
    text = (
        "## Google Plain\n"
        "sdns://AAEAAAAAAAAABzguOC44Ljg\n\n"
        "## Google DoH\n"
        "sdns://AgEAAAAAAAAABzguOC44LjgACmRucy5nb29nbGUKL2Rucy1xdWVyeQ\n\n"
        "## Google DoT\n"
        "sdns://AwAAAAAAAAAABzguOC44LjgAAA\n\n"
        "## a-and-a\n"
        "sdns://AgcAAAAAAAAADTIxNy4xNjkuMjAuMjKgjFAzlz_-T_HvCqkphPyTKBunqSeO-L9kEia4mNENTnSgNp0c-FjjCcAqooJMN2PhLAWXXgMpG_8rtGJWe8vpPyEgMu27Ecwlj74zws0koUknDwvm9Eb1cmSzvRwluYUzJy4NZG5zLmFhLm5ldC51awovZG5zLXF1ZXJ5\n"
    )
    items = dc.parse_resolvers_md(text, "test")
    by_name = {item["name"]: item for item in items}
    assert len(items) == 4
    assert by_name["Google Plain"]["protocol"] == "udp"
    assert by_name["Google Plain"]["servers"] == ["8.8.8.8"]
    assert by_name["Google Plain"]["supported"] is True
    assert by_name["Google DoH"]["protocol"] == "doh"
    assert by_name["Google DoH"]["servers"] == ["https://dns.google/dns-query"]
    assert by_name["Google DoH"]["host_ip"] == "8.8.8.8"
    assert by_name["Google DoH"]["dnssec"] is True
    assert by_name["Google DoT"]["protocol"] == "dot"
    assert by_name["Google DoT"]["servers"] == ["8.8.8.8"]
    assert by_name["Google DoT"]["dnssec"] is False
    assert by_name["a-and-a"]["servers"] == ["https://dns.aa.net.uk/dns-query"]
    assert by_name["a-and-a"]["host_ip"] == "217.169.20.22"
    assert by_name["a-and-a"]["pins"] == []

    # Неподдерживаемые SmartDNS протоколы DNSCrypt/relay/ODoH попадают в список,
    # но помечаются supported=False с причиной.
    def stamp(proto: int, props: int, *parts: str) -> str:
        import base64 as _b64
        data = bytes([proto]) + props.to_bytes(8, "little")
        for part in parts:
            raw = part.encode("utf-8")
            data += bytes([len(raw)]) + raw
        return "sdns://" + _b64.urlsafe_b64encode(data).decode().rstrip("=")

    md = (
        "## AdGuard DNSCrypt\n" + stamp(0x01, 1, "94.140.14.14:5443", "k" * 32,
                                        "2.dnscrypt-cert.example") + "\n\n"
        "## Relay\n" + stamp(0x81, 0, "1.2.3.4:443") + "\n\n"
        "## ODoH\n" + stamp(0x05, 0, "odoh.example.com", "/dns-query") + "\n\n"
        "## Bad stamp\nsdns://AAAA\n"
    )
    bad_items = dc.parse_resolvers_md(md, "test2")
    assert all(not item["supported"] for item in bad_items)
    reasons = {item["name"]: item["reason"] for item in bad_items}
    assert "DNSCrypt" in reasons["AdGuard DNSCrypt"]
    assert "relay" in reasons["Relay"]
    assert "ODoH" in reasons["ODoH"]
    assert "Bad stamp" in reasons
    assert bad_items[0]["dnssec"] is True
    assert bad_items[0]["protocol_label"] == "DNSCrypt"

    with pytest.raises(dc.DnsConfigError):
        dc.parse_dns_stamp("https://not-a-stamp")
    assert dc.normalize_test_domain("") == "example.com"
    assert dc.normalize_test_domain("iana.org") == "iana.org"
    with pytest.raises(dc.DnsConfigError):
        dc.normalize_test_domain("127.0.0.1")


def test_fetch_dns_lists_sources_dedupe_and_errors(monkeypatch):
    dc = load_module()
    md = (
        "## Google DoH\n"
        "sdns://AgEAAAAAAAAABzguOC44LjgACmRucy5nb29nbGUKL2Rucy1xdWVyeQ\n"
    )

    def fake_fetch(url, timeout=30.0):
        if url.endswith("ok.md"):
            return md
        if url.endswith("empty.md"):
            return "no stamps here\n"
        raise dc.DnsConfigError("сеть недоступна")

    monkeypatch.setattr(dc, "_fetch_text", fake_fetch)
    out = dc.fetch_dns_lists([
        "https://example.test/ok.md",
        "https://example.test/ok.md",
        "https://example.test/empty.md",
        "https://example.test/down.md",
    ])
    assert out["ok"] is True
    assert out["totals"] == {"total": 1, "supported": 1, "unsupported": 0}
    assert len(out["items"]) == 1
    assert out["items"][0]["name"] == "Google DoH"
    assert out["items"][0]["source"] == "https://example.test/ok.md"
    sources = {s["url"]: s for s in out["sources"]}
    assert sources["https://example.test/ok.md"]["ok"] is True
    assert sources["https://example.test/empty.md"]["ok"] is False
    assert "sdns" in sources["https://example.test/empty.md"]["error"]
    assert sources["https://example.test/down.md"]["error"] == "сеть недоступна"
    with pytest.raises(dc.DnsConfigError):
        dc.fetch_dns_lists(["ftp://bad/list.md"])
    with pytest.raises(dc.DnsConfigError):
        dc.fetch_dns_lists([])


# --- host-скрипт: fake-окружение --------------------------------------------

def _fake_policy_env(
    dc,
    tmp_path,
    monkeypatch,
    *,
    rule: bool = True,
    route: bool = True,
    vless_up: bool = True,
    ready: bool = True,
    smartdns: bool = True,
    old_conf: str | None = None,
    old_configured: list[str] | None = None,
    old_dropin: str | None = None,
):
    split = tmp_path / "split.env"
    split.write_text("WAN_IF=wan0\nLAN_IF=lan0\n", encoding="utf-8")
    transport = tmp_path / "transport"
    transport.write_text("vless\n", encoding="utf-8")
    resolv = tmp_path / "resolv.conf"
    resolv.write_text("nameserver 1.1.1.1\n", encoding="utf-8")
    netplan_dir = tmp_path / "netplan"
    netplan_dir.mkdir()
    (netplan_dir / "50-cloud-init.yaml").write_text("network: {}\n", encoding="utf-8")
    bin_path = tmp_path / "smartdns"
    if smartdns:
        bin_path.write_text("fake smartdns\n", encoding="utf-8")
    conf_path = tmp_path / "smartdns.conf"
    if old_conf is not None:
        conf_path.write_text(old_conf, encoding="utf-8")
    dropin = tmp_path / "resolved.conf.d" / "90-smart-dns.conf"
    if old_dropin is not None:
        dropin.parent.mkdir(parents=True, exist_ok=True)
        dropin.write_text(old_dropin, encoding="utf-8")
    for attr, value in (
        ("SPLIT_ENV", split), ("TRANSPORT_FILE", transport), ("RESOLV_RUN", resolv),
        ("NETPLAN_DIR", netplan_dir), ("BACKUP_DIR", tmp_path / "backups"),
        ("SERVERS_FILE", tmp_path / "dns-servers.json"),
        ("DB_PATH", tmp_path / "zapret2.sqlite3"),
        ("VLESS_ROUTE_UP", str(tmp_path / "vless-route-up.sh") if vless_up
         else str(tmp_path / "nope")),
        ("SMARTDNS_BIN", bin_path), ("SMARTDNS_CONF", conf_path),
        ("SMARTDNS_DROPIN", dropin), ("SMARTDNS_SERVICE", "smart-dns"),
        ("SMARTDNS_READY_TIMEOUT", 0.1),
    ):
        monkeypatch.setattr(dc, attr, value)
    if vless_up:
        Path(dc.VLESS_ROUTE_UP).write_text("#!/bin/bash\n", encoding="utf-8")
    monkeypatch.setattr(dc, "_is_root", lambda: True)
    monkeypatch.setattr(dc, "_resolved_dot", lambda: "yes")
    monkeypatch.setattr(dc, "_wait_smartdns_ready", lambda timeout=None: ready)

    state: dict[str, Any] = {
        "netplan": list(old_configured if old_configured is not None
                        else ["1.1.1.1", "1.0.0.1"]),
        "runtime": list(old_configured if old_configured is not None
                        else ["1.1.1.1", "1.0.0.1"]),
        "lan_netplan": ["8.8.8.8", "1.1.1.1"],
        "lan_runtime": ["8.8.8.8", "1.1.1.1"],
        "dot_runtime": "yes",
        "rule": rule,
        "route": route,
        "smartdns_active": smartdns,
        "calls": [],
        "fail_rule_add": False,
    }

    def fake_run(cmd, timeout=20.0):
        cmd = [str(c) for c in cmd]
        state["calls"].append(cmd)
        if cmd[:2] == [dc.NETPLAN_BIN, "get"]:
            key = cmd[2] if len(cmd) > 2 else ""
            ips = state["lan_netplan"] if key.startswith("ethernets.lan0.") else state["netplan"]
            return cp(0, "".join(f"- {ip}\n" for ip in ips))
        if cmd[:2] == [dc.NETPLAN_BIN, "set"]:
            arg = cmd[2]
            lan_prefix = "ethernets.lan0.nameservers.addresses="
            wan_prefix = "ethernets.wan0.nameservers.addresses="
            if arg.startswith(lan_prefix):
                if arg == lan_prefix + "NULL":
                    state["lan_netplan"] = []
                else:
                    raw = arg[len(lan_prefix):].strip("[]")
                    state["lan_netplan"] = [
                        part.strip().strip('"') for part in raw.split(",") if part.strip()
                    ]
                return cp(0)
            if arg == wan_prefix + "NULL":
                state["netplan"] = []
                return cp(0)
            raw = arg[len(wan_prefix):].strip("[]")
            state["netplan"] = [part.strip().strip('"') for part in raw.split(",") if part.strip()]
            return cp(0)
        if cmd[:2] == [dc.RESOLVECTL_BIN, "dns"]:
            if len(cmd) > 2 and cmd[2] == "lan0":
                state["lan_runtime"] = [arg for arg in cmd[3:] if arg]
            else:
                state["runtime"] = list(cmd[3:])
            return cp(0)
        if cmd[:2] == [dc.RESOLVECTL_BIN, "dnsovertls"]:
            if len(cmd) > 3:
                state["dot_runtime"] = cmd[3]
            return cp(0)
        if cmd[:2] == [dc.RESOLVECTL_BIN, "flush-caches"]:
            return cp(0)
        if cmd[:2] == [dc.RESOLVECTL_BIN, "revert"]:
            state["runtime"] = []
            return cp(0)
        if cmd[:2] == [dc.SYSTEMCTL_BIN, "is-active"]:
            return cp(0, "active\n" if state["smartdns_active"] else "inactive\n")
        if cmd[:2] == [dc.SYSTEMCTL_BIN, "restart"] and cmd[2] == dc.SMARTDNS_SERVICE:
            state["smartdns_active"] = True
            return cp(0)
        if cmd[:2] == [dc.SYSTEMCTL_BIN, "stop"] and cmd[2] == dc.SMARTDNS_SERVICE:
            state["smartdns_active"] = False
            return cp(0)
        if cmd[:2] == [dc.SYSTEMCTL_BIN, "restart"]:
            return cp(0)
        if cmd == [str(dc.SMARTDNS_BIN), "-v"]:
            return cp(0, "smartdns 1.2026.11.20-0147 (Release48.5)\n")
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


def test_status_reports_policy_engine_and_legacy_fields(tmp_path, monkeypatch):
    dc = load_module()
    dc, state = _fake_policy_env(dc, tmp_path, monkeypatch)
    out = dc.get_status()
    assert out["ok"] is True
    assert out["wan_if"] == "wan0" and out["transport"] == "vless"
    assert out["upstream"] == ["1.1.1.1"]
    assert out["configured"] == ["1.1.1.1", "1.0.0.1"]
    assert out["dns_over_tls"] == "yes"
    assert out["policy"]["ok"] is True
    assert out["engine"]["name"] == "smartdns"
    assert out["engine"]["installed"] is True
    assert out["engine"]["active"] is True
    assert out["engine"]["listen"] == "127.0.0.1:5300"


def test_registry_seeds_migrates_adds_deletes_with_active_guard(tmp_path, monkeypatch):
    dc = load_module()
    dc, state = _fake_policy_env(dc, tmp_path, monkeypatch,
                                 old_configured=["77.88.8.8", "77.88.8.1"])
    state["netplan"] = ["77.88.8.8", "77.88.8.1"]
    out = dc.list_profiles()
    assert [s["name"] for s in out["servers"][:4]] == [
        "Яндекс DNS", "Cloudflare DNS", "Google DNS", "Quad9",
    ]
    assert all(s["protocol"] == "dot" for s in out["servers"])
    active = [s for s in out["servers"] if s["active"]]
    assert len(active) == 1 and active[0]["name"] == "Яндекс DNS"
    assert out["counts"] == {"total": 4, "active": 1, "reserve": 3}
    assert out["engine"]["installed"] is True
    yandex_id = active[0]["id"]

    added = dc.add_profile("Мой DoH", "doh", ["https://dns.google/dns-query"])
    mine = next(s for s in added["servers"] if s["name"] == "Мой DoH")
    assert mine["protocol"] == "doh" and mine["protocol_label"] == "DoH"
    assert mine["servers"] == ["https://dns.google/dns-query"]
    assert mine["ips"] == []
    assert mine["active"] is False
    assert added["counts"]["total"] == 5
    with pytest.raises(dc.DnsConfigError, match="уже добавлен"):
        dc.add_profile("Дубль", "doh", ["https://dns.google/dns-query"])
    with pytest.raises(dc.DnsConfigError, match="нельзя удалить активный"):
        dc.action_profile("delete", yandex_id)

    after = dc.action_profile("delete", mine["id"])
    assert all(s["id"] != mine["id"] for s in after["servers"])
    assert after["counts"]["total"] == 4

    # Старый JSON (ips без protocol) мигрирует в SQLite при пустой БД,
    # сохраняя id и активный профиль; после миграции JSON не читается.
    for suffix in ("", "-wal", "-shm"):
        Path(str(dc.DB_PATH) + suffix).unlink(missing_ok=True)
    old = {
        "version": 1,
        "servers": [
            {"id": "dns-old1", "name": "Старый", "ips": ["208.67.222.222", "208.67.220.220"],
             "created_at": 1, "last_check": None},
        ],
        "active_id": "dns-old1",
    }
    Path(dc.SERVERS_FILE).write_text(json.dumps(old), encoding="utf-8")
    migrated = dc.list_profiles()
    entry = migrated["servers"][0]
    assert entry["id"] == "dns-old1"
    assert entry["protocol"] == "dot"
    assert entry["servers"] == ["208.67.222.222", "208.67.220.220"]
    assert entry["ips"] == ["208.67.222.222", "208.67.220.220"]
    assert migrated["active_id"] == "dns-old1"
    assert Path(dc.DB_PATH).is_file()
    saved = dc._load_servers()
    assert any(s["id"] == "dns-old1" for s in saved["servers"])
    assert saved["active_id"] == "dns-old1"
    old["servers"][0]["name"] = "JSON-не-источник"
    Path(dc.SERVERS_FILE).write_text(json.dumps(old), encoding="utf-8")
    again = dc._load_servers()
    old_entry = next(s for s in again["servers"] if s["id"] == "dns-old1")
    assert old_entry["name"] == "Старый"


def test_init_and_activate_apply_smartdns_and_resolved(tmp_path, monkeypatch):
    dc = load_module()
    dc, state = _fake_policy_env(dc, tmp_path, monkeypatch, old_configured=["1.1.1.1", "1.0.0.1"])
    state["netplan"] = ["1.1.1.1", "1.0.0.1"]
    state["runtime"] = ["1.1.1.1", "1.0.0.1"]
    out = dc.init_engine()
    assert out["active_id"]
    active = next(s for s in out["servers"] if s["active"])
    assert active["name"] == "Cloudflare DNS"
    assert active["protocol"] == "dot"
    assert active["servers"] == ["1.1.1.1", "1.0.0.1"]
    conf = Path(dc.SMARTDNS_CONF).read_text(encoding="utf-8")
    assert "bind 127.0.0.1:5300" in conf
    assert "server-tls 1.1.1.1" in conf
    assert "server-tls 1.0.0.1" in conf
    dropin = Path(dc.SMARTDNS_DROPIN).read_text(encoding="utf-8")
    assert "DNS=127.0.0.1:5300" in dropin and "DNSOverTLS=no" in dropin
    assert state["netplan"] == []
    assert state["runtime"] == ["127.0.0.1:5300"]
    assert state["lan_netplan"] == []
    assert state["lan_runtime"] == []
    assert state["dot_runtime"] == "no"
    assert any(c[:3] == [dc.SYSTEMCTL_BIN, "restart", "dnsmasq"] for c in state["calls"])
    assert out["policy"]["ok"] is True and out["policy_restored"] is False
    saved = dc._load_servers()
    assert saved["active_id"] == active["id"]
    assert not Path(dc.SERVERS_FILE).exists()
    conn = sqlite3.connect(dc.DB_PATH)
    try:
        assert conn.execute("SELECT COUNT(*) FROM dns_servers").fetchone()[0] >= 4
        row = conn.execute(
            "SELECT value FROM app_state WHERE key = 'dns_active_id'"
        ).fetchone()
        assert row and row[0] == active["id"]
    finally:
        conn.close()

    added = dc.add_profile("DoH Cloudflare", "doh",
                           ["https://cloudflare-dns.com/dns-query"])
    doh = next(s for s in added["servers"] if s["name"] == "DoH Cloudflare")
    res = dc.action_profile("activate", doh["id"])
    assert res["active_id"] == doh["id"]
    conf = Path(dc.SMARTDNS_CONF).read_text(encoding="utf-8")
    assert "server-https https://cloudflare-dns.com/dns-query" in conf
    assert "server-tls 1.1.1.1" not in conf
    assert any(c[:3] == [dc.SYSTEMCTL_BIN, "restart", "smart-dns"] for c in state["calls"])
    assert res["policy"]["ok"] is True


def test_profile_host_ip_pins_dnssec_are_stored_and_applied(tmp_path, monkeypatch):
    dc = load_module()
    dc, state = _fake_policy_env(dc, tmp_path, monkeypatch,
                                 old_configured=["1.1.1.1", "1.0.0.1"])
    pin = "0yqjdswiDyQQf2IxjbDiPbB9t60QakfbJQye6KSipt0="
    added = dc.add_profile(
        "AdGuard DoH", "doh", ["https://dns.adguard-dns.com/dns-query"],
        host_ip="94.140.14.14:8443", pins=[pin], dnssec=True,
    )
    tile = next(s for s in added["servers"] if s["name"] == "AdGuard DoH")
    assert tile["host_ip"] == "94.140.14.14:8443"
    assert tile["pins"] == [pin]
    assert tile["dnssec"] is True
    assert tile["ips"] == []
    with pytest.raises(dc.DnsConfigError, match="уже добавлен"):
        dc.add_profile("Дубль", "doh", ["https://dns.adguard-dns.com/dns-query"],
                       host_ip="94.140.14.14:8443", pins=[pin])
    res = dc.action_profile("activate", tile["id"])
    assert res["active_id"] == tile["id"]
    assert res["host_ip"] == "94.140.14.14:8443" and res["pins"] == [pin]
    conf = Path(dc.SMARTDNS_CONF).read_text(encoding="utf-8")
    assert (
        "server-https https://dns.adguard-dns.com:8443/dns-query "
        "-host-ip 94.140.14.14 -spki-pin " + pin
    ) in conf
    saved = dc._load_servers()
    entry = next(s for s in saved["servers"] if s["id"] == tile["id"])
    assert entry["host_ip"] == "94.140.14.14:8443"
    assert entry["pins"] == [pin] and entry["dnssec"] is True

    seen = {}

    def fake_probe(protocol, servers, timeout=None, **kwargs):
        seen.update({"protocol": protocol, "servers": servers, **kwargs})
        return {"at": 1, "protocol": protocol, "ok": True, "partial": False,
                "ms": 10, "results": []}

    monkeypatch.setattr(dc, "probe_profile", fake_probe)
    draft = dc.probe_draft(
        "doh", ["https://dns.adguard-dns.com/dns-query"],
        host_ip="94.140.14.14:8443", pins=[pin],
    )
    assert draft["ok"] is True and draft["check"]["ok"] is True
    assert seen["protocol"] == "doh"
    assert seen["host_ip"] == "94.140.14.14:8443"
    assert seen["pins"] == [pin]


def test_activate_rolls_back_when_smartdns_not_ready(tmp_path, monkeypatch):
    dc = load_module()
    old_conf = "old config\n"
    dc, state = _fake_policy_env(
        dc, tmp_path, monkeypatch, ready=False, old_conf=old_conf,
        old_configured=["1.1.1.1", "1.0.0.1"],
    )
    state["netplan"] = ["1.1.1.1", "1.0.0.1"]
    state["runtime"] = ["1.1.1.1", "1.0.0.1"]
    added = dc.add_profile("Мой DoH", "doh", ["https://dns.google/dns-query"])
    mine = next(s for s in added["servers"] if s["name"] == "Мой DoH")
    with pytest.raises(dc.DnsConfigError, match="не отвечает"):
        dc.action_profile("activate", mine["id"])
    assert Path(dc.SMARTDNS_CONF).read_text(encoding="utf-8") == old_conf
    assert not Path(dc.SMARTDNS_DROPIN).exists()
    assert state["netplan"] == ["1.1.1.1", "1.0.0.1"]
    assert state["runtime"] == ["1.1.1.1", "1.0.0.1"]
    assert state["lan_netplan"] == ["8.8.8.8", "1.1.1.1"]
    assert state["lan_runtime"] == ["8.8.8.8", "1.1.1.1"]
    saved = dc._load_servers()
    assert saved.get("active_id") != mine["id"]


def test_apply_rolls_back_when_policy_cannot_be_restored(tmp_path, monkeypatch):
    dc = load_module()
    dc, state = _fake_policy_env(dc, tmp_path, monkeypatch,
                                 old_configured=["1.1.1.1", "1.0.0.1"])
    monkeypatch.setattr(dc, "ensure_policy", lambda transport: {
        "policy": {"rule_ok": False, "route_ok": False, "iface": "vless0",
                   "iface_ok": True, "ok": False},
        "actions": [], "restored": False,
    })
    entry = {
        "id": "dns-x", "name": "Test", "protocol": "dot",
        "servers": ["8.8.8.8", "8.8.4.4"],
    }
    with pytest.raises(dc.DnsConfigError, match="policy routing"):
        dc.apply_profile(entry)
    assert not Path(dc.SMARTDNS_CONF).exists()
    assert state["smartdns_active"] is False
    assert not Path(dc.SMARTDNS_DROPIN).exists()
    assert state["netplan"] == ["1.1.1.1", "1.0.0.1"]
    assert state["runtime"] == ["1.1.1.1", "1.0.0.1"]
    assert state["dot_runtime"] == "yes"


def test_apply_errors_without_smartdns(tmp_path, monkeypatch):
    dc = load_module()
    dc, _state = _fake_policy_env(dc, tmp_path, monkeypatch, smartdns=False)
    with pytest.raises(dc.DnsConfigError, match="SmartDNS не установлен|нужен root"):
        dc.apply_profile({"protocol": "udp", "servers": ["1.1.1.1"]})


def test_check_unchecked_profiles_only_missing(tmp_path, monkeypatch):
    dc = load_module()
    dc, _state = _fake_policy_env(dc, tmp_path, monkeypatch)
    data = dc._load_servers()
    data["servers"][0]["last_check"] = {"at": 1, "ok": True, "partial": False, "ms": 5}
    dc._save_servers(data)
    calls: list[tuple[str, list[str]]] = []

    def fake_probe(protocol, servers, timeout=None, **kwargs):
        calls.append((protocol, list(servers)))
        return {"at": 42, "protocol": protocol, "protocol_label": "DoT",
                "ok": True, "partial": False, "ms": 7, "results": []}

    monkeypatch.setattr(dc, "probe_profile", fake_probe)
    out = dc.check_unchecked_profiles()
    assert out["checked"] == 3
    assert len(calls) == 3
    assert all("Yandex" not in servers for _, servers in calls)
    tiles = {s["name"]: s for s in out["servers"]}
    assert tiles["Яндекс DNS"]["last_check"]["at"] == 1
    assert tiles["Cloudflare DNS"]["last_check"]["at"] == 42
    saved = dc._load_servers()
    assert all(s["last_check"] for s in saved["servers"])
    calls.clear()
    again = dc.check_unchecked_profiles()
    assert again["checked"] == 0 and calls == []


def test_probe_profile_aggregates_and_check_stores_result(tmp_path, monkeypatch):
    dc = load_module()
    dc, _state = _fake_policy_env(dc, tmp_path, monkeypatch)
    seen: list[tuple[str, str]] = []

    def fake_probe(protocol, server, timeout=None, **_kwargs):
        seen.append((protocol, server))
        ok = server != "https://dns.example/second"
        return {
            "ip": server, "server": server, "protocol": protocol,
            "protocol_label": dc.PROTOCOL_LABELS[protocol],
            "ok": ok, "status": "ok" if ok else "timeout",
            "ms": 20 if ok else None,
        }

    monkeypatch.setattr(dc, "probe_server", fake_probe)
    out = dc.probe_profile("doh", [
        "https://dns.example/first", "https://dns.example/second",
    ])
    assert out["ok"] is False and out["partial"] is True
    assert out["protocol"] == "doh" and out["protocol_label"] == "DoH"
    assert out["ms"] == 20 and len(out["results"]) == 2
    assert seen == [("doh", "https://dns.example/first"),
                    ("doh", "https://dns.example/second")]
    full = dc.probe_profile("udp", ["1.1.1.1"])
    assert full["ok"] is True and full["partial"] is False

    added = dc.add_profile("OpenDNS test", "dot", ["208.67.222.222"])
    google = next(s for s in added["servers"] if s["name"] == "OpenDNS test")
    monkeypatch.setattr(dc, "probe_profile", lambda protocol, servers, timeout=None, **_kw: {
        "at": 123, "protocol": protocol, "protocol_label": "DoT",
        "ok": True, "partial": False, "ms": 20,
        "results": [{"server": s, "protocol": protocol, "ok": True,
                     "status": "ok", "ms": 20} for s in servers],
    })
    checked = dc.action_profile("check", google["id"])
    tile = next(s for s in checked["servers"] if s["id"] == google["id"])
    assert tile["last_check"]["at"] == 123 and tile["last_check"]["ok"] is True
    assert checked["message"] == "Проверка DNS (DoT): OK"
    saved = dc._load_servers()
    saved_tile = next(s for s in saved["servers"] if s["id"] == google["id"])
    assert saved_tile["last_check"]["ms"] == 20


def test_probe_server_uses_smartdns_driver(tmp_path, monkeypatch):
    dc = load_module()
    dc, _state = _fake_policy_env(dc, tmp_path, monkeypatch)
    seen: list[tuple[str, str, float]] = []

    def fake_via(protocol, server, timeout, **_kwargs):
        seen.append((protocol, server, timeout))
        return {"status": "ok", "ms": 33}

    monkeypatch.setattr(dc, "_probe_via_smartdns", fake_via)
    res = dc.probe_server("doh3", "https://dns.google/dns-query", 4.0)
    assert res["ok"] is True and res["ms"] == 33
    assert res["protocol_label"] == "DoH3"
    assert seen == [("doh3", "https://dns.google/dns-query", 4.0)]
    dc.probe_server(
        "doh", "https://dns.adguard-dns.com/dns-query", 5.0,
        host_ip="94.140.14.14", pins=["pin"],
    )
    assert seen[-1] == ("doh", "https://dns.adguard-dns.com/dns-query", 5.0)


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
            "counts": {"total": 0, "active": 0, "reserve": 0},
            "policy": {"ok": True}, "engine": {"installed": True, "active": True},
        }))

    monkeypatch.setattr(main.control, "run_host", fake_run_host)
    h = _auth_header()
    res = client.get("/api/dns/servers", headers=h)
    assert res.status_code == 200 and seen[-1][1] == ["/usr/local/sbin/dns-config.py", "list"]

    added = client.post("/api/dns/servers", headers=h, json={
        "name": "Мой DoH", "protocol": "doh",
        "servers": ["https://dns.google/dns-query"],
    })
    assert added.status_code == 200
    assert seen[-1][1] == [
        "/usr/local/sbin/dns-config.py", "add", "Мой DoH", "doh",
        "https://dns.google/dns-query",
    ]
    assert seen[-1][2] == 20.0

    legacy = client.post("/api/dns/servers",
                         json={"address": "Мой DNS; 77.88.8.8, 77.88.8.1"}, headers=h)
    assert legacy.status_code == 200
    assert seen[-1][1] == ["/usr/local/sbin/dns-config.py", "add", "Мой DNS",
                           "dot", "77.88.8.8", "77.88.8.1"]

    unnamed = client.post("/api/dns/servers",
                          json={"address": "1.1.1.1 1.0.0.1", "protocol": "udp"},
                          headers=h)
    assert unnamed.status_code == 200
    assert seen[-1][1] == ["/usr/local/sbin/dns-config.py", "add", "",
                           "udp", "1.1.1.1", "1.0.0.1"]

    for bad in ({}, {"servers": []}, {"servers": ["1.1.1.1"] * 5},
                {"servers": ["1.1.1.1"], "protocol": "bad protocol"},
                {"servers": ["1.1.1.1"], "host_ip": "1.1.1.1 2"},
                {"servers": ["1.1.1.1"], "pins": ["x"] * 9}):
        r = client.post("/api/dns/servers", json=bad, headers=h)
        assert r.status_code == 400, bad

    pin = "0yqjdswiDyQQf2IxjbDiPbB9t60QakfbJQye6KSipt0="
    adv = client.post("/api/dns/servers", headers=h, json={
        "name": "Comss.one DNS", "protocol": "doh",
        "servers": ["https://dns.comss.one/dns-query"],
        "host_ip": "83.220.169.155", "pins": [pin], "dnssec": True,
    })
    assert adv.status_code == 200
    assert seen[-1][1] == [
        "/usr/local/sbin/dns-config.py", "add", "Comss.one DNS", "doh",
        "https://dns.comss.one/dns-query", "--host-ip", "83.220.169.155",
        "--pin", pin, "--dnssec",
    ]

    tested = client.post("/api/dns/servers/test", headers=h, json={
        "protocol": "doh", "servers": ["https://dns.comss.one/dns-query"],
        "host_ip": "83.220.169.155", "pins": [pin], "test_host": "iana.org",
    })
    assert tested.status_code == 200
    assert seen[-1][1] == [
        "/usr/local/sbin/dns-config.py", "probe", "--host-ip", "83.220.169.155",
        "--pin", pin, "--test-domain", "iana.org", "doh",
        "https://dns.comss.one/dns-query",
    ]

    unchecked = client.post("/api/dns/servers/check-unchecked", headers=h)
    assert unchecked.status_code == 200
    assert seen[-1][1] == ["/usr/local/sbin/dns-config.py", "check-unchecked"]
    assert seen[-1][2] == 240.0

    fetched = client.post("/api/dns/servers/fetch-list", headers=h, json={
        "urls": ["https://yogadns.com/resolvers/resolvers.md"],
    })
    assert fetched.status_code == 200
    assert seen[-1][1] == [
        "/usr/local/sbin/dns-config.py", "fetch-list",
        "https://yogadns.com/resolvers/resolvers.md",
    ]
    for bad_fetch in ({"urls": []}, {"urls": ["ftp://x/y"]},
                      {"urls": ["https://x/y"] * 11}):
        assert client.post("/api/dns/servers/fetch-list", json=bad_fetch,
                           headers=h).status_code == 400
    assert client.post("/api/dns/servers/test", headers=h, json={
        "protocol": "udp", "servers": ["1.1.1.1"], "test_host": "bad host",
    }).status_code == 400


def test_dns_servers_api_host_validation_error_is_400(client, monkeypatch):
    from app import main

    def bad_add(tool, args, timeout=None):
        return cp(1, json.dumps({
            "ok": False, "error": "недопустимый DNS-адрес: 127.0.0.1", "kind": "bad",
        }))

    monkeypatch.setattr(main.control, "run_host", bad_add)
    r = client.post("/api/dns/servers",
                    json={"protocol": "udp", "servers": ["127.0.0.1"]},
                    headers=_auth_header())
    assert r.status_code == 400 and "127.0.0.1" in r.json()["detail"]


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


def test_smartdns_versions_api(client, monkeypatch):
    from app import main

    h = _auth_header()
    calls: list[tuple[str, list[str]]] = []

    def fake(tool, args, timeout=None):
        calls.append((tool, list(args)))
        if tool == "cat":
            return cp(0, "Release48.5\n")
        if tool == "systemctl":
            return cp(0, "active\n")
        return cp(1, "", "")

    monkeypatch.setattr(main.control, "run_host", fake)
    r = client.get("/api/smartdns/versions", headers=h)
    assert r.status_code == 200
    assert r.json() == {
        "installed": True, "version": "Release48.5",
        "active": True, "error": None,
    }
    assert ("cat", ["/opt/smartdns/VERSION"]) in calls
    assert ("systemctl", ["is-active", "smart-dns"]) in calls

    def fake_fallback(tool, args, timeout=None):
        if tool == "/opt/smartdns/smartdns":
            return cp(0, "smartdns 1.2026.11.20-0147 (Release48.5)\n")
        if tool == "systemctl":
            return cp(3, "inactive\n")
        return cp(1, "", "no file")

    monkeypatch.setattr(main.control, "run_host", fake_fallback)
    r = client.get("/api/smartdns/versions", headers=h)
    assert r.json() == {
        "installed": True, "version": "Release48.5",
        "active": False, "error": None,
    }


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
                       json={"protocol": "udp", "servers": ["77.88.8.8"]},
                       headers=h).status_code == 502
