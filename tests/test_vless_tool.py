"""Тесты vless-tool.py: разбор vless:// ссылок и сборка sing-box конфига."""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "packaging" / "scripts" / "vless-tool.py"


def load_tool():
    spec = importlib.util.spec_from_file_location("vless_tool", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tool = load_tool()

UUID = "11111111-2222-3333-4444-555555555555"


def test_parse_reality_link_keeps_base64_chars():
    # '+' и '/' в base64-ключе не должны превращаться в пробелы
    link = (
        f"vless://{UUID}@1.2.3.4:443?type=tcp&security=reality"
        "&sni=www.icloud.com&fp=chrome&pbk=Ab+Cd/Ef=gh&sid=12ab"
        "&flow=xtls-rprx-vision#test"
    )
    outbound = tool.parse_vless_link(link)
    assert outbound["type"] == "vless"
    assert outbound["server"] == "1.2.3.4"
    assert outbound["server_port"] == 443
    assert outbound["uuid"] == UUID
    assert outbound["flow"] == "xtls-rprx-vision"
    tls = outbound["tls"]
    assert tls["server_name"] == "www.icloud.com"
    assert tls["reality"] == {
        "enabled": True,
        "public_key": "Ab+Cd/Ef=gh",
        "short_id": "12ab",
    }
    assert tls["utls"]["fingerprint"] == "chrome"


def test_parse_tls_link_with_alpn_and_insecure():
    link = (
        f"vless://{UUID}@example.com:8443?security=tls&sni=example.org"
        "&alpn=h2,http/1.1&allowInsecure=1&fp=firefox"
    )
    outbound = tool.parse_vless_link(link)
    assert outbound["server_port"] == 8443
    tls = outbound["tls"]
    assert tls["alpn"] == ["h2", "http/1.1"]
    assert tls["insecure"] is True
    assert "reality" not in tls
    assert "flow" not in outbound


def test_parse_link_without_security_has_no_tls():
    outbound = tool.parse_vless_link(f"vless://{UUID}@10.0.0.1:80?type=tcp")
    assert "tls" not in outbound
    assert outbound["server_port"] == 80


@pytest.mark.parametrize(
    "link",
    [
        "",
        "https://example.com",
        f"vless://{UUID}@1.2.3.4:443?security=reality",  # нет pbk
        f"vless://{UUID}@1.2.3.4:443?type=ws&security=reality&pbk=x",
        "vless://@1.2.3.4:443",
    ],
)
def test_parse_rejects_bad_links(link):
    with pytest.raises(tool.ToolError):
        tool.parse_vless_link(link)


def test_build_config_has_tun_and_socks():
    outbound = tool.parse_vless_link(
        f"vless://{UUID}@1.2.3.4:443?security=reality&pbk=key&sni=www.icloud.com"
    )
    config = tool.build_config(outbound)
    assert config["route"] == {
        "final": "proxy",
        "default_domain_resolver": "local",
    }
    assert config["dns"] == {
        "servers": [
            {
                "tag": "local",
                "type": "udp",
                "server": "127.0.0.1",
                "server_port": 5300,
            },
        ],
        "final": "local",
    }
    tun, socks = config["inbounds"]
    assert tun["type"] == "tun"
    assert tun["interface_name"] == tool.TUN_IF == "vless0"
    assert tun["auto_route"] is False
    assert socks["type"] == "socks"
    assert socks["listen_port"] == 10809
    assert config["outbounds"] == [outbound]


def test_cmd_link_writes_meta_from_remark(tmp_path):
    class Args:
        source = (
            f"vless://{UUID}@1.2.3.4:443?security=reality&pbk=key&sni=www.icloud.com"
            "&sid=12ab&flow=xtls-rprx-vision"
            "#%D0%9C%D0%BE%D0%B9%20%D1%81%D0%B5%D1%80%D0%B2%D0%B5%D1%80"
        )
        outbound = str(tmp_path / "outbound.json")
        config = str(tmp_path / "config.json")
        meta = str(tmp_path / "meta.json")

    assert tool.cmd_link(Args()) == 0
    meta = json.loads((tmp_path / "meta.json").read_text(encoding="utf-8"))
    assert meta["name"] == "Мой сервер"
    assert meta["index"] == -1
    assert meta["server"] == "1.2.3.4"
    assert meta["port"] == 443
    assert meta["transport"] == "tcp"
    assert meta["security"] == "reality"
    assert meta["link"] is True


def test_link_meta_without_remark_uses_endpoint():
    link = f"vless://{UUID}@10.0.0.1:8443?security=tls"
    outbound = tool.parse_vless_link(link)
    meta = tool.link_meta(link, outbound)
    assert meta["name"] == "10.0.0.1:8443"
    assert meta["security"] == "tls"


def test_cmd_link_reads_link_from_file(tmp_path):
    """Панель передаёт ссылку файлом: UUID не попадает в argv python."""
    link = f"vless://{UUID}@5.6.7.8:443?security=tls#%D0%A4%D0%B0%D0%B9%D0%BB"
    src = tmp_path / "link.tmp"
    src.write_text(link + "\n", encoding="utf-8")

    class Args:
        source = str(src)
        outbound = str(tmp_path / "outbound.json")
        config = str(tmp_path / "config.json")
        meta = str(tmp_path / "meta.json")

    assert tool.cmd_link(Args()) == 0
    meta = json.loads((tmp_path / "meta.json").read_text(encoding="utf-8"))
    assert meta["name"] == "Файл" and meta["server"] == "5.6.7.8" and meta["link"] is True
    outbound = json.loads((tmp_path / "outbound.json").read_text(encoding="utf-8"))
    assert outbound["server"] == "5.6.7.8"

    bad = tmp_path / "bad.tmp"
    bad.write_text("https://example.com/sub\n", encoding="utf-8")
    Args.source = str(bad)
    with pytest.raises(tool.ToolError):
        tool.cmd_link(Args())


def test_load_outbound_from_json_file(tmp_path):
    path = tmp_path / "outbound.json"
    path.write_text(json.dumps({"type": "vless", "tag": "proxy"}), encoding="utf-8")
    assert tool.load_outbound(str(path)) == {"type": "vless", "tag": "proxy"}


def test_load_outbound_from_vless_file(tmp_path):
    path = tmp_path / "link.txt"
    path.write_text(f"vless://{UUID}@1.2.3.4:443?security=tls\n", encoding="utf-8")
    outbound = tool.load_outbound(str(path))
    assert outbound["tls"]["enabled"] is True


def test_load_outbound_accepts_hysteria2_json(tmp_path):
    path = tmp_path / "outbound.json"
    path.write_text(
        json.dumps({"type": "hysteria2", "tag": "proxy", "server": "1.2.3.4"}),
        encoding="utf-8",
    )
    outbound = tool.load_outbound(str(path))
    assert outbound["type"] == "hysteria2"
    cfg = tool.build_config(outbound)
    assert cfg["outbounds"] == [outbound]
    assert cfg["route"]["default_domain_resolver"] == "local"


def test_load_outbound_rejects_other_json(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"type": "shadowsocks"}', encoding="utf-8")
    with pytest.raises(tool.ToolError):
        tool.load_outbound(str(path))


def xray_config(network="tcp", security="reality", extra=None, settings=None):
    stream = {"network": network, "security": security}
    if security == "reality":
        stream["realitySettings"] = {
            "serverName": "coveo.com",
            "fingerprint": "firefox",
            "publicKey": "pk",
            "shortId": "sid",
        }
    stream.update(extra or {})
    return {
        "remarks": "test",
        "outbounds": [
            {
                "tag": "proxy",
                "protocol": "vless",
                "settings": {
                    "vnext": [
                        {
                            "address": "1.2.3.4",
                            "port": 443,
                            "users": [{"id": UUID, "encryption": "none"}],
                        }
                    ]
                },
                "streamSettings": stream,
            }
        ],
    }


def test_xray_tcp_reality_to_singbox():
    outbound = tool.xray_outbound_to_singbox(xray_config())
    assert outbound["type"] == "vless"
    assert outbound["server"] == "1.2.3.4"
    assert "transport" not in outbound
    assert outbound["tls"]["reality"] == {
        "enabled": True,
        "public_key": "pk",
        "short_id": "sid",
    }


def test_xray_grpc_to_singbox():
    cfg = xray_config("grpc", extra={"grpcSettings": {"serviceName": "grpc"}})
    outbound = tool.xray_outbound_to_singbox(cfg)
    assert outbound["transport"] == {"type": "grpc", "service_name": "grpc"}


def test_xray_ws_tls_to_singbox():
    cfg = {
        "outbounds": [
            {
                "protocol": "vless",
                "settings": {
                    "vnext": [
                        {
                            "address": "edge.example.com",
                            "port": 443,
                            "users": [{"id": UUID}],
                        }
                    ]
                },
                "streamSettings": {
                    "network": "ws",
                    "security": "tls",
                    "tlsSettings": {"serverName": "edge.example.com"},
                    "wsSettings": {"path": "/store/orders"},
                },
            }
        ]
    }
    outbound = tool.xray_outbound_to_singbox(cfg)
    assert outbound["transport"] == {"type": "ws", "path": "/store/orders"}
    assert outbound["tls"]["server_name"] == "edge.example.com"
    assert "reality" not in outbound["tls"]


def test_xray_xhttp_is_unsupported():
    cfg = xray_config("xhttp", security="reality")
    with pytest.raises(tool.UnsupportedTransport):
        tool.xray_outbound_to_singbox(cfg)


def test_load_subscription_mixed_entries(tmp_path):
    data = [
        xray_config("tcp"),
        xray_config("xhttp"),
        xray_config("grpc", extra={"grpcSettings": {"serviceName": "grpc"}}),
    ]
    path = tmp_path / "list.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    entries = tool.load_subscription(str(path))
    assert [item["supported"] for item in entries] == [True, False, True]
    assert entries[0]["transport"] == "tcp"
    assert entries[0]["security"] == "reality"
    assert "xhttp" in entries[1]["error"]
    assert entries[2]["transport"] == "grpc"


def test_load_subscription_rejects_empty(tmp_path):
    path = tmp_path / "list.json"
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(tool.ToolError):
        tool.load_subscription(str(path))


def test_source_url_detects_url_and_file(tmp_path):
    assert tool.source_url("https://example.com/list.json") == "https://example.com/list.json"
    path = tmp_path / "sub.url"
    path.write_text("https://example.com/list.json\n", encoding="utf-8")
    assert tool.source_url(str(path)) == "https://example.com/list.json"
    path.write_text("not a url\n", encoding="utf-8")
    assert tool.source_url(str(path)) is None


def test_sub_save_list_writes_sanitized_entries(tmp_path, capsys):
    data = [xray_config("tcp"), xray_config("xhttp")]
    src = tmp_path / "list.json"
    src.write_text(json.dumps(data), encoding="utf-8")
    list_path = tmp_path / "saved" / "subscription.json"

    class Args:
        source = str(src)
        save_list = str(list_path)
        save_url = None
        list = False
        candidates = False
        index = None
        name = None
        outbound = str(tmp_path / "outbound.json")
        config = str(tmp_path / "config.json")
        meta = None

    assert tool.cmd_sub(Args()) == 0
    saved = json.loads(list_path.read_text(encoding="utf-8"))
    assert saved["entries"][0]["name"] == "test"
    assert saved["entries"][0]["supported"] is True
    assert saved["entries"][1]["supported"] is False
    assert "outbound" not in saved["entries"][0], "секреты не должны попадать в список"
    assert "серверов 2, поддерживаемых 1" in capsys.readouterr().out


class _FakeSock:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_tcp_ping_ok(monkeypatch):
    monkeypatch.setattr(
        tool.socket, "create_connection", lambda addr, timeout: _FakeSock()
    )
    result = tool.tcp_ping("1.2.3.4", 443, 2.0)
    assert result["ok"] is True
    assert isinstance(result["ms"], int)


def test_tcp_ping_reports_failure(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(tool.socket, "create_connection", refuse)
    result = tool.tcp_ping("1.2.3.4", 443, 2.0)
    assert result["ok"] is False
    assert result["ms"] is None
    assert result["error"] == "OSError"


def test_cmd_ping_json(tmp_path, capsys, monkeypatch):
    entries = [
        {"index": 0, "name": "A", "supported": True, "server": "1.1.1.1", "port": 443},
        {"index": 1, "name": "B", "supported": False, "error": "xhttp"},
        {"index": 2, "name": "C", "supported": True, "server": "2.2.2.2", "port": 8443},
    ]
    src = tmp_path / "subscription.json"
    src.write_text(json.dumps({"entries": entries}), encoding="utf-8")
    monkeypatch.setattr(
        tool.socket, "create_connection", lambda addr, timeout: _FakeSock()
    )

    class Args:
        source = str(src)
        json = True
        timeout = 2.0
        concurrency = 2
        gap = 0.0
        limit = 0

    assert tool.cmd_ping(Args()) == 0
    payload = json.loads(capsys.readouterr().out)
    assert set(payload["results"]) == {"0", "2"}
    assert payload["results"]["0"]["ok"] is True
    assert isinstance(payload["at"], int)


def test_cmd_ping_hysteria2_resolves_outbound_from_source(tmp_path, capsys, monkeypatch):
    entries = [
        {"index": 0, "name": "TCP", "supported": True, "server": "1.1.1.1", "port": 443},
        {"index": 1, "name": "HY2", "supported": True, "server": "hy.example", "port": 8443,
         "protocol": "hysteria2", "source": "/tmp/sub.url", "entry_index": 7,
         "hwid": "test-hwid"},
        {"index": 2, "name": "HY2-missing-source", "supported": True,
         "server": "hy2.example", "port": 8443, "protocol": "hysteria2"},
    ]
    src = tmp_path / "ping_list.json"
    src.write_text(json.dumps({"entries": entries}), encoding="utf-8")
    sub_entries = [
        {"index": 7, "name": "HY2", "supported": True, "protocol": "hysteria2",
         "outbound": {"type": "hysteria2", "tag": "proxy", "server": "hy.example",
                      "server_port": 8443}},
    ]
    loaded = []
    probed = []
    monkeypatch.setattr(tool, "tcp_ping", lambda host, port, timeout: {"ok": True, "ms": 5})
    monkeypatch.setattr(tool, "load_subscription",
                        lambda source, hwid=None: loaded.append((source, hwid)) or sub_entries)
    monkeypatch.setattr(tool, "hysteria2_ping",
                        lambda outbound, timeout: probed.append((outbound["server"], timeout))
                        or {"ok": True, "ms": 777})

    class Args:
        source = str(src)
        json = True
        timeout = 2.0
        hy2_timeout = 5.0
        concurrency = 1
        gap = 0.0
        limit = 0

    assert tool.cmd_ping(Args()) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["results"]["0"] == {"ok": True, "ms": 5}
    assert payload["results"]["1"] == {"ok": True, "ms": 777}
    assert payload["results"]["2"]["ok"] is False
    assert loaded == [("/tmp/sub.url", "test-hwid")]
    assert probed == [("hy.example", 5.0)]


def test_hysteria2_ping_uses_singbox_tools_fetch(tmp_path, monkeypatch):
    binary = tmp_path / "sing-box"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(tool, "SINGBOX_BIN", str(binary))
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = list(cmd)
        cfg = json.loads(Path(cmd[cmd.index("-c") + 1]).read_text(encoding="utf-8"))
        seen["cfg"] = cfg
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(tool.subprocess, "run", fake_run)
    outbound = {"type": "hysteria2", "tag": "proxy", "server": "hy.example",
                "server_port": 8443}
    result = tool.hysteria2_ping(outbound, 2.5)
    assert result["ok"] is True and isinstance(result["ms"], int)
    assert seen["cfg"]["outbounds"] == [outbound]
    assert "inbounds" not in seen["cfg"]
    assert seen["cfg"]["route"]["default_domain_resolver"] == "local"
    assert seen["cmd"][:4] == [str(binary), "tools", "fetch", "-c"]
    assert "-o" in seen["cmd"] and "proxy" in seen["cmd"]
    assert seen["cmd"][-1] == tool.HY2_PROBE_URL

    def timeout_run(*args, **kwargs):
        raise subprocess.TimeoutExpired("sing-box", 2.5)

    monkeypatch.setattr(tool.subprocess, "run", timeout_run)
    assert tool.hysteria2_ping(outbound, 2.5) == {
        "ok": False, "ms": None, "error": "Timeout",
    }
    monkeypatch.setattr(tool, "SINGBOX_BIN", str(tmp_path / "missing-sing-box"))
    assert tool.hysteria2_ping(outbound, 2.5)["error"] == "sing-box not found"


def test_resolve_ip_passthrough_and_domain(monkeypatch):
    assert tool.resolve_ip("1.2.3.4") == "1.2.3.4"

    class Info:
        def __init__(self, ip):
            self._ip = ip

        def __getitem__(self, _index):
            return (self._ip, 0, 0, "", "")

    monkeypatch.setattr(
        tool.socket, "getaddrinfo", lambda host, port, family: [Info("5.6.7.8")]
    )
    assert tool.resolve_ip("edge.example.com") == "5.6.7.8"


def test_geo_lookup_and_cache(monkeypatch):
    calls: list[str] = []

    def fake_json(url):
        calls.append(url)
        return {"country_code": "FR", "country": "France"}

    monkeypatch.setattr(tool, "_get_json", fake_json)
    cache: dict = {}
    info = tool.geo_lookup("1.2.3.4", cache)
    assert info == {"ip": "1.2.3.4", "country_code": "fr", "country": "France"}
    tool.geo_lookup("1.2.3.4", cache)  # берётся из кэша
    assert len(calls) == 1


def test_geo_lookup_fallback_and_failure(monkeypatch):
    def fail(url):
        raise tool.urllib.error.URLError("blocked")

    monkeypatch.setattr(tool, "_get_json", fail)
    assert tool.geo_lookup("1.2.3.4", {}) is None


def test_exit_update_merges_countries(tmp_path):
    data = {
        "entries": [
            {"index": 3, "name": "LTE#4", "supported": True},
            {"index": 4, "name": "bad", "supported": False},
        ]
    }
    list_path = tmp_path / "subscription.json"
    list_path.write_text(json.dumps(data), encoding="utf-8")
    results_path = tmp_path / "results.tsv"
    results_path.write_text(
        "3\t194.187.166.7\tDE\tGermany\n4\t\t\t\n", encoding="utf-8"
    )

    class Args:
        list = str(list_path)
        results = str(results_path)

    assert tool.cmd_exit_update(Args()) == 0
    saved = json.loads(list_path.read_text(encoding="utf-8"))
    entry = saved["entries"][0]
    assert entry["exit_ip"] == "194.187.166.7"
    assert entry["exit_country_code"] == "de"
    assert entry["exit_country"] == "Germany"
    assert "exit_country_code" not in saved["entries"][1]


def test_geo_ip_command(monkeypatch, capsys):
    monkeypatch.setattr(
        tool, "geo_lookup",
        lambda ip, cache: {"ip": ip, "country_code": "fi", "country": "Finland"},
    )

    class Args:
        ip = "45.66.162.201"

    assert tool.cmd_geo_ip(Args()) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["country_code"] == "fi"


# --- валидация адреса сервера (защита от подстановки в shell) ---------------


@pytest.mark.parametrize(
    "host",
    [
        "1.2.3.4; id",
        "1.2.3.4;rm -rf /",
        "$(id)",
        "`id`",
        "a b",
        "..",
        "",
        "1.2.3.4/24",
        "host:1234",
    ],
)
def test_check_server_rejects_unsafe(host):
    with pytest.raises(tool.ToolError):
        tool.check_server(host, 443)


@pytest.mark.parametrize("host", ["1.2.3.4", "vpn.example.com", "node-1.eu.example.org", "2a01:4f8::1"])
def test_check_server_accepts_hosts(host):
    tool.check_server(host, 443)


@pytest.mark.parametrize("port", [0, 65536, "443; id", -1])
def test_check_server_rejects_bad_port(port):
    with pytest.raises(tool.ToolError):
        tool.check_server("1.2.3.4", port)


def test_parse_link_rejects_injected_host():
    with pytest.raises(tool.ToolError):
        tool.parse_vless_link(f"vless://{UUID}@1.2.3.4;id>/tmp/x:443?security=none")


def test_vless_switch_does_not_interpolate_server_into_shell():
    """server/port из подписки не должны попадать в текст bash -c."""
    text = (ROOT / "packaging" / "scripts" / "vless-switch.sh").read_text(encoding="utf-8")
    assert 'bash -c "echo > /dev/tcp/$server' not in text
    assert 'bash -c \'exec 3<>/dev/tcp/"$1"/"$2"\'' in text


def test_vless_switch_syncs_vpn_core_before_starting_new_config():
    """Новый hostname-endpoint должен попасть в nozapret до первого QUIC-пакета."""
    text = (ROOT / "packaging" / "scripts" / "vless-switch.sh").read_text(encoding="utf-8")
    block = text[text.index("start_and_probe() {"):text.index("# --- бэкап")]
    sync_at = block.index("systemctl start vpn-core.service")
    start_at = block.index('systemctl start "$UNIT"')
    assert sync_at < start_at


def test_load_subscription_plain_and_base64_uri_list(tmp_path):
    link = (f"vless://{UUID}@1.2.3.4:443?type=tcp&security=reality"
            "&sni=www.microsoft.com&fp=firefox&pbk=Ab+Cd/Ef=gh&sid=12ab"
            "&flow=xtls-rprx-vision#%F0%9F%87%A9%F0%9F%87%AA%20FuryNet")
    other = "hysteria2://pw@5.6.7.8:443?sni=example.com#HY2"
    path = tmp_path / "sub.txt"
    path.write_text(link + "\n" + other + "\n", encoding="utf-8")
    entries = tool.load_subscription(str(path))
    assert len(entries) == 2
    first = entries[0]
    assert first["supported"] is True
    assert first["name"] == "🇩🇪 FuryNet"
    assert first["server"] == "1.2.3.4" and first["port"] == 443
    assert first["transport"] == "tcp" and first["security"] == "reality"
    assert first["outbound"]["flow"] == "xtls-rprx-vision"
    assert first["outbound"]["tls"]["reality"]["short_id"] == "12ab"
    assert entries[1]["supported"] is False
    assert "hysteria2" in entries[1]["error"]
    # base64-вариант той же подписки
    b64 = tmp_path / "sub.b64"
    b64.write_text(base64.b64encode((link + "\n").encode()).decode(), encoding="utf-8")
    entries = tool.load_subscription(str(b64))
    assert len(entries) == 1 and entries[0]["supported"] is True
    assert entries[0]["server"] == "1.2.3.4"


def test_read_text_falls_back_to_socks(monkeypatch):
    """Подписка, недоступная напрямую (TLS-блокировка), качается через socks5 VLESS."""
    seen = {}

    def fail_urlopen(*args, **kwargs):
        raise tool.urllib.error.URLError("handshake timed out")

    def fake_run(cmd, **kwargs):
        seen["cmd"] = list(cmd)
        cfg_path = cmd[cmd.index("-K") + 1]
        seen["cfg_path"] = cfg_path
        with open(cfg_path, encoding="utf-8") as fh:
            seen["cfg"] = fh.read()
        return subprocess.CompletedProcess(cmd, 0, b"dmxlc3M6Ly8=", b"")

    monkeypatch.setattr(tool.urllib.request, "urlopen", fail_urlopen)
    monkeypatch.setattr(tool.shutil, "which", lambda name: "curl")
    monkeypatch.setattr(tool.subprocess, "run", fake_run)
    assert tool._read_text("https://furynet.example/api/sub/x") == "dmxlc3M6Ly8="
    assert "--socks5-hostname" in seen["cmd"]
    assert tool.VLESS_SOCKS in seen["cmd"]
    # URL подписки с токеном — в конфиг-файле curl (-K 0600), не в argv (ps)
    assert not any("furynet.example" in str(arg) for arg in seen["cmd"])
    assert 'url = "https://furynet.example/api/sub/x"' in seen["cfg"]
    assert not os.path.exists(seen["cfg_path"])


def test_read_text_raises_when_direct_and_socks_fail(monkeypatch):
    def fail_urlopen(*args, **kwargs):
        raise tool.urllib.error.URLError("handshake timed out")

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 7, b"", b"curl: (7) Failed to connect")

    monkeypatch.setattr(tool.urllib.request, "urlopen", fail_urlopen)
    monkeypatch.setattr(tool.shutil, "which", lambda name: "curl")
    monkeypatch.setattr(tool.subprocess, "run", fake_run)
    with pytest.raises(tool.ToolError, match="не удалось скачать подписку"):
        tool._read_text("https://furynet.example/api/sub/x")


CLASH_YAML = """
proxies:
  - name: " 🇩🇪 ⚡ Германия"
    type: vless
    server: 203.0.113.10
    port: 443
    network: tcp
    tls: true
    servername: www.microsoft.com
    uuid: 11111111-2222-3333-4444-555555555555
    flow: xtls-rprx-vision
    client-fingerprint: firefox
    reality-opts:
      public-key: Ab+Cd/Ef=gh
      short-id: 12ab
  - name: "🇩🇪 ⚡ Германия WS"
    type: vless
    server: 203.0.113.10
    port: 443
    network: ws
    tls: true
    servername: ws-de.example.com
    uuid: 11111111-2222-3333-4444-555555555555
    client-fingerprint: chrome
    alpn: [http/1.1]
    ws-opts:
      path: /api/v3/realtime/subscribe
      headers:
        Host: ws-de.example.com
  - name: "🇦🇹 Hysteria 2 | Австрия"
    type: hysteria2
    server: 203.0.113.11
    port: 8444
    udp: true
    password: secret-password
    sni: www.amd.com
    skip-cert-verify: true
    client-fingerprint: firefox
    alpn: [h3]
  - name: "Hy2-RU"
    type: hysteria2
    server: 203.0.113.11
    port: 8444
    password: secret-password-2
    sni: eu64.example.com
    alpn: [h3]
  - name: "ss"
    type: ss
    server: 203.0.113.12
    port: 8388
    cipher: aes-128-gcm
    password: x
"""


def test_load_clash_yaml_vless_and_hysteria2(tmp_path):
    path = tmp_path / "clash.yaml"
    path.write_text(CLASH_YAML, encoding="utf-8")
    entries = tool.load_subscription(str(path))
    assert len(entries) == 5
    assert [e["supported"] for e in entries] == [True, True, True, True, False]
    first = entries[0]
    assert first["name"] == "🇩🇪 ⚡ Германия"  # пробел по краям убран
    assert first["protocol"] == "vless" and first["transport"] == "tcp"
    assert first["security"] == "reality"
    out = first["outbound"]
    assert out["type"] == "vless"
    assert out["flow"] == "xtls-rprx-vision"
    assert out["tls"]["reality"]["public_key"] == "Ab+Cd/Ef=gh"
    assert out["tls"]["utls"]["fingerprint"] == "firefox"
    ws = entries[1]["outbound"]
    assert ws["transport"]["type"] == "ws"
    assert ws["transport"]["path"] == "/api/v3/realtime/subscribe"
    assert ws["transport"]["headers"] == {"Host": "ws-de.example.com"}
    assert ws["tls"]["alpn"] == ["http/1.1"]
    hy = entries[2]
    assert hy["protocol"] == "hysteria2" and hy["transport"] == "quic" and hy["security"] == "tls"
    hy_out = hy["outbound"]
    assert hy_out["type"] == "hysteria2" and hy_out["server_port"] == 8444
    assert hy_out["password"] == "secret-password"
    assert hy_out["tls"]["server_name"] == "www.amd.com"
    assert hy_out["tls"]["insecure"] is True
    assert hy_out["tls"]["alpn"] == ["h3"]
    assert "utls" not in hy_out["tls"]
    # два разных Hysteria2 на одном host:port получают разные uid
    assert entries[2]["server"] == entries[3]["server"] == "203.0.113.11"
    assert entries[2]["port"] == entries[3]["port"] == 8444
    assert entries[2]["uid"] != entries[3]["uid"]
    assert len({e["uid"] for e in entries[:4]}) == 4
    assert "не поддерживается" in entries[4]["error"]
    # build_config принимает не только vless
    cfg = tool.build_config(hy_out)
    assert cfg["outbounds"] == [hy_out]
    assert [i["type"] for i in cfg["inbounds"]] == ["tun", "socks"]


def test_load_subscription_from_file_url(tmp_path, monkeypatch):
    path = tmp_path / "clash.yaml"
    path.write_text(CLASH_YAML, encoding="utf-8")
    monkeypatch.setattr(tool, "SUBSCRIPTIONS_DIR", str(tmp_path))
    entries = tool.load_subscription(path.as_uri())
    assert len(entries) == 5 and entries[2]["protocol"] == "hysteria2"


def test_read_text_rejects_file_url_outside_subscriptions(tmp_path, monkeypatch):
    allowed = tmp_path / "subscriptions"
    allowed.mkdir()
    secret = tmp_path / "secret.yaml"
    secret.write_text(CLASH_YAML, encoding="utf-8")
    monkeypatch.setattr(tool, "SUBSCRIPTIONS_DIR", str(allowed))
    with pytest.raises(tool.ToolError):
        tool._read_text(secret.as_uri())
    outside_txt = allowed / "note.txt"
    outside_txt.write_text("hello", encoding="utf-8")
    with pytest.raises(tool.ToolError):
        tool._read_text(outside_txt.as_uri())


def _stub_uri_b64() -> bytes:
    uri = ("vless://00000000-0000-0000-0000-000000000000@0.0.0.0:1"
           "?encryption=none&type=tcp&security=none#App%20not%20supported")
    return base64.b64encode(uri.encode())


def test_read_text_falls_back_to_clash_ua_on_app_not_supported(monkeypatch):
    seen = []

    class Resp:
        def __init__(self, data):
            self.data = data
        def read(self, n=None):
            return self.data[:n] if n else self.data
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=None):
        ua = req.get_header("User-agent") or ""
        seen.append(ua)
        data = CLASH_YAML.encode() if ua == "clash-verge/v1.7.0" else _stub_uri_b64()
        return Resp(data)

    monkeypatch.setattr(tool.urllib.request, "urlopen", fake_urlopen)
    entries = tool.load_subscription("https://geodema.example/sub/token")
    assert seen[0] == "vless-tool/1" and "clash-verge/v1.7.0" in seen
    assert any(e["name"] != "App not supported" for e in entries)
    assert any(e["server"] != "0.0.0.0" for e in entries)


def test_read_text_sends_hwid_headers_with_fallback_ua(monkeypatch):
    hwid = "77c129b8-1234-5678-9abc-def012345678"
    seen = []

    class Resp:
        def __init__(self, data):
            self.data = data
        def read(self, n=None):
            return self.data[:n] if n else self.data
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=None):
        ua = req.get_header("User-agent") or ""
        seen.append((ua, req.get_header("X-hwid"), req.get_header("X-device-os")))
        ok = ua == "clash-verge/v1.7.0" and req.get_header("X-hwid") == hwid
        return Resp(CLASH_YAML.encode() if ok else _stub_uri_b64())

    monkeypatch.setattr(tool.urllib.request, "urlopen", fake_urlopen)
    entries = tool.load_subscription("https://geodema.example/sub/token", hwid=hwid)
    assert any(e["server"] != "0.0.0.0" for e in entries)
    assert any(ua == "clash-verge/v1.7.0" and h == hwid and os_ == "Linux" for ua, h, os_ in seen)


def test_read_text_keeps_hwid_when_url_is_in_file(tmp_path, monkeypatch):
    """vpn_registry передаёт URL файлом (не в argv); HWID не должен теряться."""
    hwid = "77c129b8-1234-5678-9abc-def012345678"
    seen = []

    class Resp:
        def __init__(self, data):
            self.data = data
        def read(self, n=None):
            return self.data[:n] if n else self.data
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=None):
        ua = req.get_header("User-agent") or ""
        got_hwid = req.get_header("X-hwid")
        seen.append((ua, got_hwid))
        ok = ua == "clash-verge/v1.7.0" and got_hwid == hwid
        return Resp(CLASH_YAML.encode() if ok else _stub_uri_b64())

    monkeypatch.setattr(tool.urllib.request, "urlopen", fake_urlopen)
    url_file = tmp_path / "refresh-sub.url.tmp"
    url_file.write_text("https://geodema.example/sub/token\n", encoding="utf-8")
    entries = tool.load_subscription(str(url_file), hwid=hwid)
    assert any(e["server"] != "0.0.0.0" for e in entries)
    assert any(ua == "clash-verge/v1.7.0" and h == hwid for ua, h in seen)


def test_read_text_skips_empty_remnawave_and_reports_hwid_needed(monkeypatch):
    class Resp:
        def __init__(self, data):
            self.data = data
        def read(self, n=None):
            return self.data[:n] if n else self.data
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=None):
        ua = req.get_header("User-agent") or ""
        if ua == "Clash/1.18.0":
            return Resp(b"remnawave:\n  includeHiddenHosts: true\nproxies: []\n")
        if ua == "clash-verge/v1.7.0":
            return Resp(b"proxies:\n  - name: App not supported\n    type: vless\n    server: 0.0.0.0\n    port: 1\n")
        return Resp(_stub_uri_b64())

    monkeypatch.setattr(tool.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(tool.ToolError, match="HWID"):
        tool.load_subscription("https://geodema.example/sub/token")
