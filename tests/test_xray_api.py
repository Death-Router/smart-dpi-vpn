"""API панели: XRAY-подписка (отдельная от Amnezia)."""

from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient

from app import main


@pytest.fixture()
def client():
    with TestClient(main.app) as test_client:
        yield test_client


def auth_header() -> dict:
    token = base64.b64encode(b"admin:test-password-123").decode()
    return {"Authorization": f"Basic {token}"}


def test_status_requires_auth(client):
    assert client.get("/api/xray/status").status_code == 401


def test_status_empty_by_default(client):
    response = client.get("/api/xray/status", headers=auth_header())
    assert response.status_code == 200
    body = response.json()
    assert body["configured"] is False
    assert body["servers"] == []
    assert body["pings"] == {}
    assert body["pings_at"] == 0


def test_status_page_has_xray_indicator(client):
    response = client.get("/api/services", headers=auth_header())
    assert response.status_code == 200
    indicators = {item["key"]: item for item in response.json()["indicators"]}
    assert "xray" in indicators
    assert indicators["tunnel"]["detail"] == "нет соединения"


def test_subscription_rejects_bad_url(client):
    response = client.post(
        "/api/xray/subscription",
        json={"url": "file:///etc/passwd"},
        headers=auth_header(),
    )
    assert response.status_code == 400


def test_switch_rejects_bad_index(client):
    response = client.post(
        "/api/xray/switch", json={"index": -5}, headers=auth_header()
    )
    assert response.status_code == 400


def test_refresh_requires_saved_url(client):
    response = client.post("/api/xray/refresh", headers=auth_header())
    assert response.status_code == 400


def test_import_rejects_bad_link(client):
    response = client.post(
        "/api/xray/import",
        json={"link": "https://example.com"},
        headers=auth_header(),
    )
    assert response.status_code == 400


def test_geo_requires_subscription(client):
    response = client.post("/api/xray/geo", headers=auth_header())
    assert response.status_code == 400
    assert "подписк" in response.json()["detail"]


def test_versions_requires_auth(client):
    assert client.get("/api/xray/versions").status_code == 401


def test_versions_without_engine(client):
    response = client.get("/api/xray/versions", headers=auth_header())
    assert response.status_code == 200
    assert response.json()["installed"] is False


def test_health_requires_auth(client):
    assert client.get("/api/xray/health").status_code == 401


def test_health_get_and_toggle(client, monkeypatch):
    class FakeXray:
        def health(self):
            return {"enabled": True, "fails": 0}

        def set_failover_enabled(self, enabled):
            return {"enabled": bool(enabled), "fails": 0}

    monkeypatch.setattr(main, "xray", FakeXray())
    response = client.get("/api/xray/health", headers=auth_header())
    assert response.status_code == 200
    assert response.json()["enabled"] is True

    response = client.post(
        "/api/xray/health",
        json={"enabled": False},
        headers=auth_header(),
    )
    assert response.status_code == 200
    assert response.json()["enabled"] is False


def test_endpoints_delegate_to_manager(client, monkeypatch):
    class FakeManager:
        def save_subscription(self, url):
            return {"configured": True, "url": url}

        def refresh(self):
            return {"configured": True, "servers": [{"index": 0, "name": "DE"}]}

        def switch(self, index):
            return {"ok": True, "index": index, "message": "переключено"}

        def bench(self):
            return {"name": "DE", "mbit": 10.0, "at": 0, "ok": True}

        def import_link(self, link):
            return {"ok": True, "message": "по ссылке"}

        def off(self):
            return {"ok": True, "message": "awg"}

        def detect_countries(self):
            return {"ok": True, "message": "страны определены", "servers": []}

    monkeypatch.setattr(main, "xray", FakeManager())
    response = client.post(
        "/api/xray/subscription",
        json={"url": "https://example.com/list.json"},
        headers=auth_header(),
    )
    assert response.status_code == 200
    assert response.json()["configured"] is True

    response = client.post("/api/xray/refresh", headers=auth_header())
    assert response.status_code == 200
    assert response.json()["servers"][0]["name"] == "DE"

    response = client.post(
        "/api/xray/switch", json={"index": 3}, headers=auth_header()
    )
    assert response.status_code == 200
    assert response.json()["index"] == 3

    response = client.post(
        "/api/xray/import",
        json={"link": "vless://uuid@1.2.3.4:443?security=tls"},
        headers=auth_header(),
    )
    assert response.status_code == 200

    response = client.post("/api/xray/off", headers=auth_header())
    assert response.status_code == 200

    response = client.post("/api/xray/geo", headers=auth_header())
    assert response.status_code == 200
    assert response.json()["ok"] is True


def test_servers_connect_switches_back_to_awg(client, monkeypatch):
    calls: list[str] = []

    class FakeVless:
        def transport(self):
            return "vless"

        def off(self):
            calls.append("off")
            return {"ok": True, "message": "awg"}

    class FakeServers:
        def connect(self, cc):
            calls.append("connect:" + cc)
            return {"ok": True, "cc": cc, "message": "amnezia"}

    monkeypatch.setattr(main, "vless", FakeVless())
    monkeypatch.setattr(main, "servers", FakeServers())
    response = client.post(
        "/api/servers/connect", json={"cc": "kz"}, headers=auth_header()
    )
    assert response.status_code == 200
    # сначала успешное переключение AWG, только потом гасим VLESS
    assert calls == ["connect:kz", "off"]


def test_servers_connect_awg_transport_does_not_off(client, monkeypatch):
    calls: list[str] = []

    class FakeVless:
        def transport(self):
            return "awg"

        def off(self):
            calls.append("off")

    class FakeServers:
        def connect(self, cc):
            calls.append("connect:" + cc)
            return {"ok": True, "cc": cc, "message": "amnezia"}

    monkeypatch.setattr(main, "vless", FakeVless())
    monkeypatch.setattr(main, "servers", FakeServers())
    response = client.post(
        "/api/servers/connect", json={"cc": "de"}, headers=auth_header()
    )
    assert response.status_code == 200
    assert calls == ["connect:de"]


def test_failed_awg_switch_keeps_xray(client, monkeypatch):
    calls: list[str] = []

    class FakeVless:
        def transport(self):
            return "vless"

        def off(self):
            calls.append("off")

    class FakeServers:
        def connect(self, cc):
            calls.append("connect:" + cc)
            raise main.ServersError("gateway не выдал конфиг")

    monkeypatch.setattr(main, "vless", FakeVless())
    monkeypatch.setattr(main, "servers", FakeServers())
    response = client.post(
        "/api/servers/connect", json={"cc": "kz"}, headers=auth_header()
    )
    assert response.status_code == 400
    assert calls == ["connect:kz"], "при неудаче XRAY не должен выключаться"


def test_speed_requires_auth(client):
    assert client.post("/api/xray/speed").status_code == 401


def test_speed_without_active_server(client):
    response = client.post("/api/xray/speed", headers=auth_header())
    assert response.status_code == 400


def test_split_status_uses_xray_country_for_vless(client, monkeypatch):
    monkeypatch.setattr(
        main.split, "status",
        lambda: {
            "tunnel": {"active": "no", "active_name": "Норвегия",
                       "endpoint": "37.235.244.17"},
            "tspu": {"routed": []},
        },
    )
    monkeypatch.setattr(
        main.xray, "indicator",
        lambda: {
            "transport": "vless",
            "active_name": "LTE#9",
            "active_endpoint": "185.86.147.182:10055",
            "active_country": {"name": "Нидерланды", "flag": "🇳🇱"},
        },
    )
    response = client.get("/api/split/status", headers=auth_header())
    assert response.status_code == 200
    tunnel = response.json()["tunnel"]
    assert tunnel["active"] == "LTE#9"
    assert "Нидерланды" in tunnel["active_name"]
    assert tunnel["endpoint"] == "185.86.147.182:10055"
    assert tunnel["transport"] == "vless"