"""API панели для единого центра обновлений."""

from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient

from app import main
from app.routers import updates as updates_router


@pytest.fixture()
def client():
    with TestClient(main.app) as test_client:
        yield test_client


def auth_header() -> dict:
    token = base64.b64encode(b"admin:test-password-123").decode()
    return {"Authorization": f"Basic {token}"}


@pytest.fixture(autouse=True)
def _reset_check_cache(tmp_path, monkeypatch):
    from app import upgrades as up

    monkeypatch.setattr(up, "CHECK_CACHE_PATH", tmp_path / "upgrades_check.json")
    main._check_cache.update({"at": 0.0, "data": None})
    yield
    main._check_cache.update({"at": 0.0, "data": None})


def test_status_requires_auth(client):
    assert client.get("/api/upgrades/status").status_code == 401


def test_check_requires_auth(client):
    assert client.get("/api/upgrades/check").status_code == 401


def test_check_delegates(client, monkeypatch):
    monkeypatch.setattr(
        updates_router,
        "check_all",
        lambda control, xray: {"items": [{"id": "project"}], "checked_at": "2026-01-01"},
    )
    response = client.get("/api/upgrades/check", headers=auth_header())
    assert response.status_code == 200
    assert response.json()["items"] == [{"id": "project"}]


def test_status_delegates(client, monkeypatch):
    class FakeRunner:
        def status(self):
            return {"running": False, "components": [], "log": []}

    monkeypatch.setattr(main, "upgrades", FakeRunner())
    response = client.get("/api/upgrades/status", headers=auth_header())
    assert response.status_code == 200
    assert response.json()["running"] is False
    assert response.json()["upgrades"]["available"] is False


def test_status_reports_cached_updates_for_button(client, tmp_path, monkeypatch):
    from app import upgrades as up

    class FakeRunner:
        def status(self):
            return {"running": False, "components": [], "log": []}

    monkeypatch.setattr(main, "upgrades", FakeRunner())
    up.save_check_cache({
        "items": [{"id": "project", "update_available": True}],
        "checked_at": "2026-12-30T04:00:00+00:00",
    }, 1000.0)
    data = client.get("/api/upgrades/status", headers=auth_header()).json()
    assert data["upgrades"]["available"] is True and data["upgrades"]["count"] == 1
    assert data["upgrades"]["checked_at"] == "2026-12-30T04:00:00+00:00"


def test_check_persists_cache_for_update_button(client, monkeypatch):
    from app import upgrades as up

    monkeypatch.setattr(
        updates_router,
        "check_all",
        lambda control, xray: {
            "items": [{"id": "vless", "update_available": True}],
            "checked_at": "2026-12-30T04:00:00+00:00",
        },
    )
    response = client.get("/api/upgrades/check", headers=auth_header())
    assert response.status_code == 200
    summary = up.check_cache_summary()
    assert summary["available"] is True and summary["count"] == 1


def test_apply_requires_confirmation(client):
    response = client.post(
        "/api/upgrades/apply",
        json={"components": ["zapret2"], "confirm": ""},
        headers=auth_header(),
    )
    assert response.status_code == 400


def test_apply_rejects_empty_components(client):
    response = client.post(
        "/api/upgrades/apply",
        json={"components": [], "confirm": "UPDATE"},
        headers=auth_header(),
    )
    assert response.status_code == 409


def test_apply_starts_job(client, monkeypatch):
    started = []

    class FakeRunner:
        def start(self, components, force=False):
            started.append((components, force))
            return {"started": True, "components": components, "force": force}

    monkeypatch.setattr(main, "upgrades", FakeRunner())
    response = client.post(
        "/api/upgrades/apply",
        json={"components": ["zapret2", "vless"], "confirm": "UPDATE"},
        headers=auth_header(),
    )
    assert response.status_code == 202
    assert started == [(["zapret2", "vless"], False)]


def test_apply_force_flag_passed(client, monkeypatch):
    started = []

    class FakeRunner:
        def start(self, components, force=False):
            started.append((components, force))
            return {"started": True}

    monkeypatch.setattr(main, "upgrades", FakeRunner())
    response = client.post(
        "/api/upgrades/apply",
        json={"components": ["zapret2"], "confirm": "UPDATE", "force": True},
        headers=auth_header(),
    )
    assert response.status_code == 202
    assert started == [(["zapret2"], True)]


def test_lifespan_clears_stale_project_update(tmp_path, monkeypatch):
    import json

    from app import upgrades as up

    state_path = tmp_path / "upgrades.json"
    state_path.write_text(
        json.dumps({"running": False, "project_update": True,
                    "components": [], "log": []}),
        encoding="utf-8",
    )
    monkeypatch.setattr(up, "STATE_PATH", state_path)
    with TestClient(main.app):
        pass
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert saved["project_update"] is False


def test_check_is_cached_and_refresh_forces(client, monkeypatch):
    calls = []

    def fake(control, xray):
        calls.append(1)
        return {"items": [{"id": "project", "error": None}],
                "checked_at": f"t{len(calls)}"}

    monkeypatch.setattr(updates_router, "check_all", fake)
    monkeypatch.setattr(updates_router, "CHECK_CACHE_TTL", 600.0)
    monkeypatch.setattr(updates_router, "CHECK_CACHE_MIN_INTERVAL", 0.0)
    r1 = client.get("/api/upgrades/check", headers=auth_header())
    assert r1.json()["checked_at"] == "t1"
    r2 = client.get("/api/upgrades/check", headers=auth_header())
    assert r2.json()["checked_at"] == "t1"
    assert r2.json()["cached"] is True
    assert len(calls) == 1
    r3 = client.get("/api/upgrades/check?refresh=1", headers=auth_header())
    assert r3.json()["checked_at"] == "t2"
    assert len(calls) == 2


def test_check_errors_are_not_cached(client, monkeypatch):
    calls = []

    def fake(control, xray):
        calls.append(1)
        return {"items": [{"id": "project", "error": "лимит"}]}

    monkeypatch.setattr(updates_router, "check_all", fake)
    monkeypatch.setattr(updates_router, "CHECK_CACHE_TTL", 600.0)
    client.get("/api/upgrades/check", headers=auth_header())
    client.get("/api/upgrades/check", headers=auth_header())
    assert len(calls) == 2


def test_check_cache_reports_age_and_throttle(client, monkeypatch):
    calls = []

    def fake_check(control, xray):
        calls.append(1)
        return {"items": [{"id": "project", "update_available": False}],
                "checked_at": "2026-01-01T12:00:00+00:00"}

    monkeypatch.setattr(updates_router, "check_all", fake_check)
    first = client.get("/api/upgrades/check?refresh=1", headers=auth_header())
    assert first.status_code == 200
    assert not first.json().get("cached")
    assert calls == [1]
    # повторный refresh в пределах 30 с — кэш + throttled + retry_after_sec
    second = client.get("/api/upgrades/check?refresh=1", headers=auth_header())
    assert second.status_code == 200
    data = second.json()
    assert data["cached"] is True and data["throttled"] is True
    assert data["retry_after_sec"] >= 1
    assert "cache_age_sec" in data and data["cache_ttl_sec"] >= 0
    assert calls == [1]
    # обычный запрос в пределах TTL — кэш без throttled, с возрастом
    third = client.get("/api/upgrades/check", headers=auth_header())
    data3 = third.json()
    assert data3["cached"] is True and not data3.get("throttled")
    assert "cache_age_sec" in data3
    assert calls == [1]


def test_fresh_check_logs_start_and_result(client, monkeypatch, tmp_path):
    import app.upgrades as up

    monkeypatch.setattr(up, "STATE_PATH", tmp_path / "upgrades.json")
    monkeypatch.setattr(
        updates_router,
        "check_all",
        lambda control, xray: {
            "items": [
                {"id": "project", "label": "Проект (панель + роутер)",
                 "current": "1.0", "latest": "1.0", "update_available": False},
                {"id": "zapret2", "label": "zapret2",
                 "current": "1.0", "latest": "1.1", "update_available": True},
                {"id": "vless", "label": "VLESS (sing-box)",
                 "current": "1.4", "latest": "1.4", "update_available": False},
            ],
            "checked_at": "2026-12-19T12:00:00+00:00",
        },
    )
    first = client.get("/api/upgrades/check?refresh=1", headers=auth_header())
    assert first.status_code == 200
    status = client.get("/api/upgrades/status", headers=auth_header()).json()
    logs = status.get("log") or []
    assert any("проверка обновлений: начало (GitHub)" in line for line in logs)
    results = [line for line in logs
               if "проверка обновлений:" in line and "начало" not in line]
    assert results
    assert "доступны обновления: zapret2: 1.0 → 1.1" in results[-1]
    assert "актуально: Проект (панель + роутер), VLESS (sing-box)" in results[-1]
    # повторная проверка в пределах 30 с (кэш) новых строк в лог не добавляет
    before = len(logs)
    second = client.get("/api/upgrades/check?refresh=1", headers=auth_header())
    assert second.status_code == 200 and second.json().get("cached") is True
    status2 = client.get("/api/upgrades/status", headers=auth_header()).json()
    assert len(status2.get("log") or []) == before


def test_refresh_after_finished_update_bypasses_stale_cache(client, monkeypatch):
    """После завершённого обновления старый cached-ответ не показываем."""
    from datetime import datetime, timezone

    calls = []

    def fake_check(control, xray):
        calls.append(1)
        return {"items": [{"id": "awg", "update_available": True}],
                "checked_at": "2026-12-21T14:03:00+00:00"}

    monkeypatch.setattr(updates_router, "check_all", fake_check)
    first = client.get("/api/upgrades/check?refresh=1", headers=auth_header())
    assert first.status_code == 200 and not first.json().get("cached")
    cache_at = main._check_cache["at"]
    # обновление завершилось ПОЗЖЕ снятия кэша → кэш устарел, refresh идёт в GitHub
    finished_after = datetime.fromtimestamp(cache_at + 10, tz=timezone.utc).isoformat()
    monkeypatch.setattr(main.upgrades, "status", lambda: {"finished_at": finished_after})
    second = client.get("/api/upgrades/check?refresh=1", headers=auth_header())
    data = second.json()
    assert not data.get("cached") and not data.get("throttled")
    assert len(calls) == 2
    cache_at = main._check_cache["at"]
    # если finished_at старше кэша — обычный throttle в пределах 30 с сохраняется
    finished_before = datetime.fromtimestamp(cache_at - 10, tz=timezone.utc).isoformat()
    monkeypatch.setattr(main.upgrades, "status", lambda: {"finished_at": finished_before})
    third = client.get("/api/upgrades/check?refresh=1", headers=auth_header())
    data3 = third.json()
    assert data3.get("cached") is True and data3.get("throttled") is True
    assert len(calls) == 2
