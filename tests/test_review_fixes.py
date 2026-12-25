"""Регрессионные тесты по ревью 7.8.0 (отключение VPN, docker-proxy лимит, argv-секреты)."""
from __future__ import annotations

import base64
import json
import os
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main, vpn_lists, vpn_registry, vpn_settings
from app import split as split_mod

ROOT = Path(__file__).resolve().parents[1]


def auth_header(user: str = "admin", password: str = "test-password-123") -> dict:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


@pytest.fixture()
def client():
    with TestClient(main.app) as test_client:
        yield test_client


def test_rate_limit_does_not_block_valid_credentials(client):
    """docker-proxy скрывает IP: чужие ошибки не должны запирать админа."""
    main._auth_failures.clear()
    try:
        for _ in range(main._AUTH_MAX_FAILS):
            resp = client.get("/api/status", headers=auth_header(password="wrong"))
            assert resp.status_code == 401
        blocked = client.get("/api/status", headers=auth_header(password="wrong"))
        assert blocked.status_code == 429
        # верные креды проходят даже при исчерпанном лимите и сбрасывают счётчик
        ok = client.get("/api/status", headers=auth_header())
        assert ok.status_code == 200
        assert client.get("/api/status", headers=auth_header(password="wrong")).status_code == 401
    finally:
        main._auth_failures.clear()


def test_auth_failure_tracking_evicts_oldest_not_all(monkeypatch):
    monkeypatch.setattr(main, "_AUTH_MAX_TRACKED_IPS", 2)
    main._auth_failures.clear()
    try:
        main._record_auth_failure("a", 100.0)
        main._record_auth_failure("b", 101.0)
        main._record_auth_failure("c", 102.0)
        assert set(main._auth_failures) == {"b", "c"}
        # окно истекло — клиент больше не ограничен
        assert main._is_auth_rate_limited("c", 102.0 + main._AUTH_FAIL_WINDOW + 1) is False
    finally:
        main._auth_failures.clear()


def test_restore_internet_uses_deactivate_vpn(client, monkeypatch):
    calls: list = []

    def fake_deactivate(run_host):
        calls.append(run_host)
        return {"ok": True, "deactivated": True}

    monkeypatch.setattr(main.vpn_registry_store, "deactivate_vpn", fake_deactivate)
    resp = client.post("/api/vpn/restore-internet", headers=auth_header())
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True and body["deactivated"] is True
    assert "message" in body
    assert calls == [main.control.run_host]


def test_restore_internet_error_returns_502(client, monkeypatch):
    def boom(run_host):
        raise RuntimeError("скрипт упал")

    monkeypatch.setattr(main.vpn_registry_store, "deactivate_vpn", boom)
    resp = client.post("/api/vpn/restore-internet", headers=auth_header())
    assert resp.status_code == 502
    assert "скрипт упал" in resp.json()["detail"]


def test_detect_bind_ip_prefers_lan_over_wan():
    text = (ROOT / "scripts" / "install-router.sh").read_text(encoding="utf-8")
    body = text.split("detect_bind_ip() {", 1)[1].split("\n}\n", 1)[0]
    assert "/etc/amnezia/split.env" in body and "LAN_IF" in body
    assert "wan" in body and "192\\.168\\." in body


def test_vless_switch_reads_link_from_file():
    text = (ROOT / "packaging" / "scripts" / "vless-switch.sh").read_text(encoding="utf-8")
    assert "resolve_link_source()" in text
    assert 'python3 "$TOOL" link "$LINK_SRC"' in text
    assert 'printf \'%s\\n\' "$LINK_SRC" > "$STATE/link.url.tmp"' in text


def test_hopeless_backups_pruned_and_private(tmp_path):
    path = tmp_path / "hopeless.txt"
    path.write_text("example.com\n", encoding="utf-8")
    # старые бэкапы не должны накапливаться без предела
    for i in range(15):
        (tmp_path / f"hopeless.txt.bak.20260101-0000{i:02d}").write_text("x\n")
    split_mod._backup_and_write(path, "example.org\n")
    backups = sorted(p.name for p in tmp_path.glob("hopeless.txt.bak.*"))
    assert len(backups) <= 10
    assert path.read_text(encoding="utf-8") == "example.org\n"
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_vpn_settings_saved_private(tmp_path):
    p = tmp_path / "var/lib/amnezia/vpn/settings.json"
    saved = vpn_settings.save_settings({"fail_policy": "open"}, p)
    assert saved["fail_policy"] == "open"
    assert vpn_settings.load_settings(p)["fail_policy"] == "open"
    if os.name == "posix":
        assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_vpn_lists_saved_private(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_LISTS_PREFIX", str(tmp_path))
    vpn_lists.save_manual("example.com\n", "203.0.113.5\n")
    vdir = tmp_path / "var/lib/amnezia/vpn"
    if os.name == "posix":
        assert stat.S_IMODE((vdir / "manual-domains.txt").stat().st_mode) == 0o600
        assert stat.S_IMODE((vdir / "manual-ips.txt").stat().st_mode) == 0o600


def test_registry_save_load_thread_safe_shape(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    sid = vpn_registry.add_subscription("https://sub.example/x")
    data = vpn_registry.payload()
    assert data["sources"] and data["sources"][0]["id"] == sid
    raw = json.loads((tmp_path / "var/lib/amnezia/vpn/sources.json").read_text(encoding="utf-8"))
    assert raw["sources"][sid]["url"] == "https://sub.example/x"
