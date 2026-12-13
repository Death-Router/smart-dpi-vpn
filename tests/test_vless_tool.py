"""Тесты vless-tool.py: разбор vless:// ссылок и сборка sing-box конфига."""

from __future__ import annotations

import importlib.util
import json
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
    assert config["route"] == {"final": "proxy"}
    tun, socks = config["inbounds"]
    assert tun["type"] == "tun"
    assert tun["interface_name"] == tool.TUN_IF == "vless0"
    assert tun["auto_route"] is False
    assert socks["type"] == "socks"
    assert socks["listen_port"] == 10809
    assert config["outbounds"] == [outbound]


def test_load_outbound_from_json_file(tmp_path):
    path = tmp_path / "outbound.json"
    path.write_text(json.dumps({"type": "vless", "tag": "proxy"}), encoding="utf-8")
    assert tool.load_outbound(str(path)) == {"type": "vless", "tag": "proxy"}


def test_load_outbound_from_vless_file(tmp_path):
    path = tmp_path / "link.txt"
    path.write_text(f"vless://{UUID}@1.2.3.4:443?security=tls\n", encoding="utf-8")
    outbound = tool.load_outbound(str(path))
    assert outbound["tls"]["enabled"] is True


def test_load_outbound_rejects_other_json(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"type": "hysteria2"}', encoding="utf-8")
    with pytest.raises(tool.ToolError):
        tool.load_outbound(str(path))
