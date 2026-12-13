"""API панели для VLESS-транспорта."""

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
    assert client.get("/api/vless/status").status_code == 401


def test_status_reports_awg_by_default(client):
    response = client.get("/api/vless/status", headers=auth_header())
    assert response.status_code == 200
    body = response.json()
    assert body["transport"] == "awg"
    assert body["probe"] is None
    assert body["config_present"] is False


def test_import_rejects_non_vless_link(client):
    response = client.post(
        "/api/vless/import",
        json={"link": "https://example.com/sub"},
        headers=auth_header(),
    )
    assert response.status_code == 400
    assert "vless://" in response.json()["detail"]


def test_connect_rejects_bad_country(client):
    response = client.post(
        "/api/vless/connect",
        json={"cc": "../../etc"},
        headers=auth_header(),
    )
    assert response.status_code == 400


def test_off_in_mock_mode_reports_error(client):
    response = client.post("/api/vless/off", headers=auth_header())
    assert response.status_code == 400
    assert "mock" in response.json()["detail"].lower()


def test_subscribe_rejects_bad_url(client):
    response = client.post(
        "/api/vless/subscribe",
        json={"url": "file:///etc/passwd"},
        headers=auth_header(),
    )
    assert response.status_code == 400
    assert "http" in response.json()["detail"]


def test_connect_delegates_to_manager(client, monkeypatch):
    class FakeManager:
        def connect_premium(self, cc):
            return {"ok": True, "cc": cc, "message": "переключено"}

        def import_link(self, link):
            return {"ok": True, "link": link, "message": "по ссылке"}

        def import_subscription(self, url):
            return {"ok": True, "url": url, "message": "из подписки"}

        def off(self):
            return {"ok": True, "message": "awg"}

    monkeypatch.setattr(main, "vless", FakeManager())
    response = client.post(
        "/api/vless/connect", json={"cc": "kz"}, headers=auth_header()
    )
    assert response.status_code == 200
    assert response.json()["cc"] == "kz"

    response = client.post(
        "/api/vless/import",
        json={"link": "vless://uuid@1.2.3.4:443?security=tls"},
        headers=auth_header(),
    )
    assert response.status_code == 200
    assert response.json()["ok"] is True

    response = client.post("/api/vless/off", headers=auth_header())
    assert response.status_code == 200
    assert response.json()["message"] == "awg"

    response = client.post(
        "/api/vless/subscribe",
        json={"url": "https://example.com/list.json"},
        headers=auth_header(),
    )
    assert response.status_code == 200
    assert response.json()["ok"] is True
