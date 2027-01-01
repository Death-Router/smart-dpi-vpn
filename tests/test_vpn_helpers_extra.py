"""Мелкие ветки VPN-хелперов: валидация URL, модели и scheduler."""
from __future__ import annotations

import pytest

from app.vpn import common, models


def test_validate_subscription_url_edge_cases():
    assert common._validate_subscription_url("https://example.com/sub") == "https://example.com/sub"
    for bad in (
        "ftp://example.com/sub",
        "file://evil.example/var/lib/smart-dpi-vpn/vpn/subscriptions/a.yaml",
        "file:///var/lib/smart-dpi-vpn/vpn/subscriptions/a.txt",
        "file:///var/lib/smart-dpi-vpn/vpn/subscriptions/../a.yaml",
        "file:///var/lib/smart-dpi-vpn/vpn/subscriptions/",
    ):
        with pytest.raises(ValueError):
            common._validate_subscription_url(bad)


def test_model_helpers_and_public_source_hints():
    assert models._entry_server_id({"protocol": "other"}, "h", 1) == "vless:h:1"
    assert models._entry_server_id({"protocol": "vless", "uid": "AB-cd!"}, "h", 1) == "vless:h:1#abcd"
    assert models._vless_host_port("vless://uuid@example.com") == ("example.com", 443)
    assert models._vless_host_port("not-a-link") is None
    assert models._vless_host_port("vless://uuid@[::1]:8443") == ("::1", 8443)

    assert models._public_source(
        {"id": "awg-1", "kind": "awg_config"}, {}
    )["url_hint"] == "AmneziaWG .conf"
    local = models._public_source(
        {"id": "sub-1", "kind": "subscription", "url": "file:///var/lib/smart-dpi-vpn/vpn/subscriptions/a.yaml"},
        {},
    )
    assert local["url_hint"].startswith("локальный файл:")
    bad = models._public_source(
        {"id": "sub-2", "kind": "subscription", "url": "https://[bad"}, {}
    )
    assert bad["url_hint"] == "—"
    assert models._public_source({"id": "m", "kind": "manual_link"}, {})["url_hint"] == "vless://…"
    assert models._country_ru({"name": "🇩🇪 DE"}) == ("Германия", "🇩🇪")
