import base64
import importlib.util
import json
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "tools" / "premium-fetch" / "premium_fetch.py"

pytest.importorskip("cryptography")
pytest.importorskip("requests")

spec = importlib.util.spec_from_file_location("premium_fetch", MODULE_PATH)
premium = importlib.util.module_from_spec(spec)
spec.loader.exec_module(premium)


def make_key_file(tmp_path, doc):
    payload = b"\x00\x00\x00\xff" + zlib.compress(json.dumps(doc).encode())
    encoded = base64.urlsafe_b64encode(payload).decode().rstrip("=")
    path = tmp_path / "activation.key"
    path.write_text("vpn://" + encoded)
    return path


def test_load_activation_key_from_vpn_url(tmp_path):
    doc = {
        "name": "Amnezia Premium",
        "config_version": 2,
        "api_config": {"service_type": "amnezia-premium", "service_protocol": "awg", "user_country_code": "ru"},
        "auth_data": {"api_key": "test-key"},
    }
    loaded = premium.load_activation(str(make_key_file(tmp_path, doc)))
    assert loaded["api"]["service_type"] == "amnezia-premium"
    assert loaded["auth"] == {"api_key": "test-key"}


def test_load_activation_from_backup(tmp_path):
    backup = {
        "Servers/serversList": json.dumps([
            {"api_config": {"service_type": "amnezia-premium", "user_country_code": "ru"},
             "auth_data": {"api_key": "k"}}
        ])
    }
    path = tmp_path / "x.backup"
    path.write_text(json.dumps(backup))
    loaded = premium.load_activation(str(path))
    assert loaded["api"]["user_country_code"] == "ru"
    assert loaded["auth"]["api_key"] == "k"


def test_render_config_substitutes_key_and_strips_dns():
    text = (
        "[Interface]\n"
        "Address = 100.64.0.2/32\n"
        "DNS = 1.1.1.1\n"
        "PrivateKey = $WIREGUARD_CLIENT_PRIVATE_KEY\n"
        "Jc = 5\n"
        "[Peer]\n"
        "PublicKey = abc\n"
        "AllowedIPs = 0.0.0.0/0\n"
        "Endpoint = 198.51.100.1:5000\n"
    )
    out = premium.render(text, "PRIVKEY")
    assert "PrivateKey = PRIVKEY" in out
    assert "$WIREGUARD_CLIENT_PRIVATE_KEY" not in out
    assert "DNS" not in out
    assert "Table = off" in out
    assert "PostUp = /usr/local/sbin/awg-hook.sh up" in out
    assert out.index("[Interface]") < out.index("[Peer]")
    assert "Endpoint = 198.51.100.1:5000" in out


def test_render_is_idempotent_about_extra_wg_quick_lines():
    text = "[Interface]\nTable = off\nMTU = 1000\nPostUp = evil\nAddress = 1.2.3.4/32\n[Peer]\nEndpoint = 1.1.1.1:1\n"
    out = premium.render(text, "K")
    assert out.count("Table = off") == 1
    assert out.count("PostUp") == 1
    assert "evil" not in out
    assert "MTU = 1280" in out


def test_b64u_has_no_padding():
    assert "=" not in premium.b64u(b"hello world!!")
