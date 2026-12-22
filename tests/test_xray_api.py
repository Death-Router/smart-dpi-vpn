"""API панели: XRAY-совместимое состояние (health/versions); legacy-маршруты удалены."""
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


def test_status_page_has_xray_indicator(client):
    response = client.get("/api/services", headers=auth_header())
    assert response.status_code == 200
    indicators = {item["key"]: item for item in response.json()["indicators"]}
    assert "xray" in indicators
    assert indicators["tunnel"]["detail"] == "нет соединения"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/xray/status"),
        ("post", "/api/xray/subscription"),
        ("post", "/api/xray/refresh"),
        ("post", "/api/xray/switch"),
        ("post", "/api/xray/import"),
        ("post", "/api/xray/off"),
        ("post", "/api/xray/speed"),
        ("post", "/api/xray/geo"),
    ],
)
def test_legacy_xray_routes_removed(client, method, path):
    """Управление серверами/подписками переехало в /api/vpn/*; старые маршруты — 404."""
    response = getattr(client, method)(path, headers=auth_header())
    assert response.status_code == 404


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
