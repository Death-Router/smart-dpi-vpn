"""Тесты единого реестра VPN-серверов (app/vpn_registry.py)."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import vpn_registry as vr  # noqa: E402

NOW = 1_800_000_000


def completed(stdout="", returncode=0, stderr=""):
    import subprocess
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def make_env(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    vdir = tmp_path / "var/lib/smart-dpi-vpn/vless"
    vdir.mkdir(parents=True)
    entries = [
        {"index": 0, "name": "DE#1", "supported": True, "server": "203.0.113.10", "port": 443,
         "transport": "grpc", "security": "reality", "exit_country": "Германия",
         "exit_country_code": "de", "exit_ip": "198.51.100.10"},
        {"index": 1, "name": "NL#2", "supported": True, "server": "203.0.113.11", "port": 443,
         "transport": "tcp", "security": "reality", "exit_country": "Нидерланды",
         "exit_country_code": "nl"},
        {"index": 2, "name": "xhttp", "supported": False},
    ]
    (vdir / "subscription.json").write_text(json.dumps({"url": "https://sub.example/x", "entries": entries}), encoding="utf-8")
    (vdir / "subscription.url").write_text("https://sub.example/x\n", encoding="utf-8")
    (vdir / "active").write_text("sub/DE#1\n", encoding="utf-8")
    (vdir / "active-meta.json").write_text(json.dumps({"name": "DE#1", "server": "203.0.113.10", "port": 443}), encoding="utf-8")
    return vdir, entries


def make_env_with_link(tmp_path, monkeypatch):
    vdir, entries = make_env(tmp_path, monkeypatch)
    (vdir / "link.url").write_text("vless://uuid@203.0.113.50:8443?security=tls#Manual\n", encoding="utf-8")
    (vdir / "link-meta.json").write_text(json.dumps({"name": "Manual", "server": "203.0.113.50", "port": 8443, "transport": "tcp", "security": "tls"}), encoding="utf-8")
    return vdir, entries


def test_migration_imports_subscription_and_link(tmp_path, monkeypatch):
    make_env_with_link(tmp_path, monkeypatch)
    res = vr.migrate_from_xray(now=NOW)
    assert res["migrated"] is True and res["servers"] == 3
    data = vr.payload(now=NOW)
    ids = {s["id"]: s for s in data["servers"]}
    assert ids["vless:203.0.113.10:443"]["state"] == "active"
    assert ids["vless:203.0.113.10:443"]["country"] == "Германия"
    assert ids["vless:203.0.113.11:443"]["state"] == "reserve"
    assert ids["vless:203.0.113.50:8443"]["state"] == "reserve"
    kinds = {s["kind"] for s in data["sources"]}
    assert kinds == {"subscription", "manual_link"}
    # повторная миграция идемпотентна
    assert vr.migrate_from_xray(now=NOW + 1)["migrated"] is False


def _legacy_registry_fixture():
    hwid = "77c129b8-1234-5678-9abc-def012345678"
    return {
        "version": 2,
        "sources": {
            "sub-geodema": {
                "id": "sub-geodema", "kind": "subscription",
                "label": "Geodema Network",
                "url": "https://geodema.example/sub/token", "hwid": hwid,
                "created_at": NOW - 100, "last_refresh": NOW - 10,
                "last_error": None, "auto_refresh_hours": 12,
            },
            "awg-fury": {
                "id": "awg-fury", "kind": "awg_config",
                "label": "FuryNet AWG · Германия",
                "config_file": "awg/awg-fury.conf",
                "created_at": NOW - 100, "last_refresh": NOW - 10,
                "last_error": None, "auto_refresh_hours": 0,
            },
        },
        "servers": {
            "hysteria2:eu125.example:8445#abc": {
                "id": "hysteria2:eu125.example:8445#abc",
                "protocol": "hysteria2", "host": "eu125.example", "port": 8445,
                "name": "Hy2-RU", "transport": "quic", "security": "tls",
                "country": "Germany", "country_code": "de", "exit_ip": "",
                "favorite": False, "enabled": True, "state": "reserve",
                "first_seen": NOW - 100, "last_seen": NOW - 10,
                "refs": {"sub-geodema": {"index": 109, "name": "Hy2-RU"}},
            },
            "vless:203.0.113.88:443": {
                "id": "vless:203.0.113.88:443",
                "protocol": "vless", "host": "203.0.113.88", "port": 443,
                "name": "🇩🇪 ⚡ Германия", "transport": "tcp",
                "security": "reality", "country": "", "country_code": "",
                "exit_ip": "", "favorite": True, "enabled": True,
                "state": "active", "first_seen": NOW - 100,
                "last_seen": NOW - 10,
                "refs": {"sub-geodema": {"index": 2, "name": "🇩🇪 ⚡ Германия"}},
            },
        },
    }, hwid


def test_migration_prefers_legacy_registry_json_with_sources_and_active(
    tmp_path, monkeypatch
):
    """При переходе на SQLite импортируем registry.json, а не старый subscription."""
    make_env_with_link(tmp_path, monkeypatch)
    vpn = tmp_path / "var/lib/smart-dpi-vpn/vpn"
    vpn.mkdir(parents=True, exist_ok=True)
    legacy, hwid = _legacy_registry_fixture()
    (vpn / "registry.json").write_text(json.dumps(legacy), encoding="utf-8")

    res = vr.migrate_from_xray(now=NOW + 10)
    assert res["migrated"] is True
    assert res["servers"] == 2 and res["sources"] == 2
    data = vr.payload(now=NOW + 10)
    ids = {s["id"]: s for s in data["servers"]}
    assert set(ids) == {"hysteria2:eu125.example:8445#abc", "vless:203.0.113.88:443"}
    assert ids["vless:203.0.113.88:443"]["state"] == "active"
    assert ids["vless:203.0.113.88:443"]["favorite"] is True
    _, sources = vr._load()
    assert sources["sub-geodema"]["url"] == "https://geodema.example/sub/token"
    assert sources["sub-geodema"]["hwid"] == hwid
    assert sources["awg-fury"]["config_file"] == "awg/awg-fury.conf"
    # повторная миграция уже ничего не меняет
    assert vr.migrate_from_xray(now=NOW + 20)["migrated"] is False


def _clear_migration_marker(tmp_path):
    db = tmp_path / "var/lib/zapret2/zapret2.sqlite3"
    conn = sqlite3.connect(db)
    try:
        conn.execute(
            "DELETE FROM app_state WHERE key='vpn_legacy_registry_migration'"
        )
        conn.commit()
    finally:
        conn.close()


def test_migration_repairs_placeholder_from_legacy_registry(tmp_path, monkeypatch):
    """Ошибочная миграция только из subscription.json заменяется registry.json."""
    make_env(tmp_path, monkeypatch)
    first = vr.migrate_from_xray(now=NOW)
    assert first["servers"] == 2
    _, sources = vr._load()
    assert [s["label"] for s in sources.values()] == ["XRAY подписка"]
    # 9.6.6 не оставляла маркер миграции
    _clear_migration_marker(tmp_path)

    vpn = tmp_path / "var/lib/smart-dpi-vpn/vpn"
    vpn.mkdir(parents=True, exist_ok=True)
    legacy, _ = _legacy_registry_fixture()
    (vpn / "registry.json").write_text(json.dumps(legacy), encoding="utf-8")

    repaired = vr.migrate_from_xray(now=NOW + 5)
    assert repaired["migrated"] is True
    assert repaired["servers"] == 2 and repaired["sources"] == 2
    ids = {s["id"]: s["state"] for s in vr.payload(now=NOW + 5)["servers"]}
    assert ids == {
        "hysteria2:eu125.example:8445#abc": "reserve",
        "vless:203.0.113.88:443": "active",
    }
    assert vr.migrate_from_xray(now=NOW + 6)["migrated"] is False
    assert list(vpn.glob("registry.json.imported-*")), "старый JSON убран в архив"


def test_migration_repair_keeps_sources_added_after_bad_migration(
    tmp_path, monkeypatch
):
    make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    _clear_migration_marker(tmp_path)
    user_sid = vr.add_subscription("https://user.example/sub", "My VPN", 6)
    vr.merge_subscription(user_sid, [{
        "index": 0, "name": "USER#1", "supported": True,
        "server": "203.0.113.99", "port": 443,
    }], now=NOW)

    vpn = tmp_path / "var/lib/smart-dpi-vpn/vpn"
    vpn.mkdir(parents=True, exist_ok=True)
    legacy, _ = _legacy_registry_fixture()
    (vpn / "registry.json").write_text(json.dumps(legacy), encoding="utf-8")

    repaired = vr.migrate_from_xray(now=NOW + 5)
    assert repaired["migrated"] is True
    data = vr.payload(now=NOW + 5)
    labels = {s["label"] for s in data["sources"]}
    assert {"Geodema Network", "My VPN", "FuryNet AWG · Германия"} <= labels
    assert "XRAY подписка" not in labels
    ids = {s["id"] for s in data["servers"]}
    assert "vless:203.0.113.99:443" in ids
    assert "vless:203.0.113.10:443" not in ids
    assert "vless:203.0.113.88:443" in ids


def test_migration_reads_split_legacy_mirrors(tmp_path, monkeypatch):
    """Если registry.json нет, берём пару servers.json + sources.json."""
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    vpn = tmp_path / "var/lib/smart-dpi-vpn/vpn"
    vpn.mkdir(parents=True)
    legacy, hwid = _legacy_registry_fixture()
    (vpn / "servers.json").write_text(
        json.dumps({"version": 1, "servers": legacy["servers"]}), encoding="utf-8"
    )
    (vpn / "sources.json").write_text(
        json.dumps({"version": 1, "sources": legacy["sources"]}), encoding="utf-8"
    )
    res = vr.migrate_from_xray(now=NOW)
    assert res == {"migrated": True, "servers": 2, "sources": 2}
    _, sources = vr._load()
    assert sources["sub-geodema"]["hwid"] == hwid


def test_migration_does_not_reread_legacy_json_after_marker(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)

    def boom():
        raise AssertionError("legacy JSON не должен читаться после миграции")

    monkeypatch.setattr("app.vpn.registry._read_legacy_registry_files", boom)
    assert vr.migrate_from_xray(now=NOW + 1)["migrated"] is False


def test_migration_stores_awg_and_yaml_source_contents(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    vdir = tmp_path / "var/lib/smart-dpi-vpn/vless"
    vdir.mkdir(parents=True)
    vpn = tmp_path / "var/lib/smart-dpi-vpn/vpn"
    (vpn / "awg").mkdir(parents=True)
    (vpn / "subscriptions").mkdir(parents=True)
    awg_text = AWG_SAMPLE
    yaml_text = "proxies:\n  - name: test\n"
    (vpn / "awg" / "fury.conf").write_text(awg_text, encoding="utf-8")
    (vpn / "subscriptions" / "abc.yaml").write_text(yaml_text, encoding="utf-8")
    legacy = {
        "version": 2,
        "sources": {
            "awg-fury": {
                "id": "awg-fury", "kind": "awg_config", "label": "AWG",
                "config_file": "awg/fury.conf", "created_at": NOW,
                "last_refresh": NOW, "last_error": None, "auto_refresh_hours": 0,
            },
            "sub-yaml": {
                "id": "sub-yaml", "kind": "subscription", "label": "YAML",
                "url": "file:///var/lib/smart-dpi-vpn/vpn/subscriptions/abc.yaml",
                "created_at": NOW, "last_refresh": NOW,
                "last_error": None, "auto_refresh_hours": 0,
            },
        },
        "servers": {
            "awg:198.51.100.5:51820": {
                "id": "awg:198.51.100.5:51820", "protocol": "awg",
                "host": "198.51.100.5", "port": 51820, "name": "AWG",
                "transport": "amneziawg", "security": "awg",
                "favorite": False, "enabled": True, "state": "reserve",
                "refs": {"awg-fury": {}},
            },
        },
    }
    (vpn / "registry.json").write_text(json.dumps(legacy), encoding="utf-8")

    res = vr.migrate_from_xray(now=NOW)
    assert res["migrated"] is True
    assert vr._read_source_content("awg-fury") == awg_text
    assert vr._read_source_content("sub-yaml") == yaml_text
    (vpn / "awg" / "fury.conf").unlink()
    (vpn / "subscriptions" / "abc.yaml").unlink()
    vr.materialize_source_contents()
    assert (vpn / "awg" / "fury.conf").read_text(encoding="utf-8") == awg_text
    assert (vpn / "subscriptions" / "abc.yaml").read_text(encoding="utf-8") == yaml_text


def test_migration_backfills_contents_for_existing_db(tmp_path, monkeypatch):
    """БД уже восстановлена 9.6.7 без содержимого — 9.6.8 добирает из файлов."""
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    vdir = tmp_path / "var/lib/smart-dpi-vpn/vless"
    vdir.mkdir(parents=True)
    vpn = tmp_path / "var/lib/smart-dpi-vpn/vpn"
    (vpn / "awg").mkdir(parents=True)
    awg_text = AWG_SAMPLE
    (vpn / "awg" / "fury.conf").write_text(awg_text, encoding="utf-8")
    servers = {
        "awg:198.51.100.5:51820": {
            "id": "awg:198.51.100.5:51820", "protocol": "awg",
            "host": "198.51.100.5", "port": 51820, "name": "AWG",
            "state": "reserve", "refs": {"awg-fury": {}},
        },
    }
    sources = {
        "awg-fury": {
            "id": "awg-fury", "kind": "awg_config", "label": "AWG",
            "config_file": "awg/fury.conf", "auto_refresh_hours": 0,
        },
    }
    vr._save(servers, sources)
    assert vr._read_source_content("awg-fury") is None

    res = vr.migrate_from_xray(now=NOW)
    assert res["migrated"] is False
    assert vr._read_source_content("awg-fury") == awg_text


def test_sync_active_prefers_meta_host_port_over_duplicate_name(
    tmp_path, monkeypatch
):
    make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    servers, sources = vr._load()
    first = next(iter(servers.values()))
    second = dict(first)
    second.update({
        "id": "vless:203.0.113.20:443", "host": "203.0.113.20", "port": 443,
        "name": "Same name", "state": "reserve", "refs": {"sub-dup": {"index": 1, "name": "Same name"}},
    })
    first.update({
        "id": first["id"], "host": "203.0.113.10", "port": 443,
        "name": "Same name", "state": "reserve",
        "refs": {"sub-dup": {"index": 0, "name": "Same name"}},
    })
    servers["vless:203.0.113.20:443"] = second
    sources["sub-dup"] = {
        "id": "sub-dup", "kind": "subscription", "label": "Dup",
        "url": "https://dup.example/sub", "auto_refresh_hours": 0,
    }
    vr._save(servers, sources)
    vdir = tmp_path / "var/lib/smart-dpi-vpn/vless"
    (vdir / "active").write_text("sub/Same name\n", encoding="utf-8")
    (vdir / "active-meta.json").write_text(json.dumps({
        "name": "Same name", "server": "203.0.113.20", "port": 443,
    }), encoding="utf-8")
    act = vr.sync_active_from_xray(now=NOW + 1)
    assert act["active"] == "vless:203.0.113.20:443"
    states = {s["id"]: s["state"] for s in vr.payload(now=NOW + 1)["servers"]}
    assert states["vless:203.0.113.20:443"] == "active"
    assert states[first["id"]] == "reserve"


def test_sync_active_meta_distinguishes_same_host_port_names(tmp_path, monkeypatch):
    """Один host:port под разными именами (Balancer-*): выбор по имени из meta."""
    make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    servers, sources = vr._load()
    first = next(iter(servers.values()))
    first.update({
        "id": first["id"], "host": "136.234.179.84", "port": 443,
        "name": "Balancer-FI-tw", "state": "reserve",
        "refs": {"sub-bal": {"index": 0, "name": "Balancer-FI-tw"}},
    })
    second = dict(first)
    second.update({
        "id": "vless:136.234.179.84:443#pl",
        "name": "Balancer-PL-tw", "state": "reserve",
        "refs": {"sub-bal": {"index": 1, "name": "Balancer-PL-tw"}},
    })
    servers["vless:136.234.179.84:443#pl"] = second
    sources["sub-bal"] = {
        "id": "sub-bal", "kind": "subscription", "label": "Bal",
        "url": "https://bal.example/sub", "auto_refresh_hours": 0,
    }
    vr._save(servers, sources)
    vdir = tmp_path / "var/lib/smart-dpi-vpn/vless"
    (vdir / "active").write_text("sub/Balancer-PL-tw\n", encoding="utf-8")
    (vdir / "active-meta.json").write_text(json.dumps({
        "name": "Balancer-PL-tw", "server": "136.234.179.84", "port": 443,
    }), encoding="utf-8")
    act = vr.sync_active_from_xray(now=NOW + 1)
    assert act["active"] == "vless:136.234.179.84:443#pl"
    states = {s["id"]: s["state"] for s in vr.payload(now=NOW + 1)["servers"]}
    assert states["vless:136.234.179.84:443#pl"] == "active"
    assert states[first["id"]] == "reserve"


def test_new_subscription_preserves_old_as_missing_and_keeps_country(tmp_path, monkeypatch):
    vdir, entries = make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    sid = vr.payload()["sources"][0]["id"]
    # в новой подписке DE#1 остался (без стран), NL#2 пропал, добавился FR#3
    new_entries = [
        {"index": 0, "name": "DE#1", "supported": True, "server": "203.0.113.10", "port": 443,
         "transport": "grpc", "security": "reality"},
        {"index": 1, "name": "FR#3", "supported": True, "server": "203.0.113.12", "port": 443,
         "transport": "tcp", "security": "reality", "exit_country": "Франция", "exit_country_code": "fr"},
    ]
    stats = vr.merge_subscription(sid, new_entries, now=NOW + 100)
    assert stats["added"] == 1 and stats["seen"] == 2
    servers = {s["id"]: s for s in vr.payload(now=NOW + 100)["servers"]}
    de = servers["vless:203.0.113.10:443"]
    assert de["state"] == "active"
    assert de["country"] == "Германия"  # страна сохранилась, хотя новый ответ её не содержит
    assert servers["vless:203.0.113.11:443"]["state"] == "missing"
    assert servers["vless:203.0.113.11:443"]["missing_since"] == NOW + 100
    assert servers["vless:203.0.113.12:443"]["state"] == "reserve"
    # вернулся в подписку → missing снимается
    vr.merge_subscription(sid, new_entries + [
        {"index": 2, "name": "NL#2", "supported": True, "server": "203.0.113.11", "port": 443,
         "transport": "tcp", "security": "reality"}
    ], now=NOW + 200)
    nl = {s["id"]: s for s in vr.payload(now=NOW + 200)["servers"]}["vless:203.0.113.11:443"]
    assert nl["state"] == "reserve" and nl["missing_since"] is None


def test_missing_retention_favorite_forever(tmp_path, monkeypatch):
    vdir, entries = make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    sid = vr.payload()["sources"][0]["id"]
    vr.favorite_server("vless:203.0.113.11:443", True)
    # оба пропали
    vr.merge_subscription(sid, [], now=NOW + 100)
    servers = {s["id"]: s for s in vr.payload(now=NOW + 100)["servers"]}
    assert servers["vless:203.0.113.10:443"]["state"] == "missing"
    assert servers["vless:203.0.113.11:443"]["state"] == "missing"
    assert servers["vless:203.0.113.11:443"]["favorite"] is True
    # через 15 дней не-избранный удаляется, избранный остаётся
    dropped = vr.prune(now=NOW + 100 + 15 * 86400)
    assert dropped == 1
    ids = {s["id"] for s in vr.payload(now=NOW + 100 + 15 * 86400)["servers"]}
    assert ids == {"vless:203.0.113.11:443"}


def test_manual_links_accumulate_and_do_not_overwrite(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    l1 = "vless://u1@203.0.113.60:443?security=reality#One"
    l2 = "vless://u2@203.0.113.61:8443?security=tls#Two"
    vr.add_manual_link(l1, "One")
    vr.add_manual_link(l2, "Two")
    servers = {s["id"]: s for s in vr.payload()["servers"]}
    assert servers["vless:203.0.113.60:443"]["state"] == "reserve"
    assert servers["vless:203.0.113.61:8443"]["state"] == "reserve"
    kinds = [s["kind"] for s in vr.payload()["sources"]]
    assert kinds.count("manual_link") == 2
    # удаление источника ручной ссылки удаляет её сервер, остальные целы
    link_sid = next(s["id"] for s in vr.payload()["sources"] if s["kind"] == "manual_link" and "60" in s["label"] or s["label"] == "One")
    vr.remove_source(link_sid)
    ids = {s["id"] for s in vr.payload()["servers"]}
    assert "vless:203.0.113.60:443" not in ids
    assert "vless:203.0.113.61:8443" in ids


def test_refresh_subscription_uses_host_tool_and_autoactivates(tmp_path, monkeypatch):
    vdir, _ = make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    sid = vr.payload()["sources"][0]["id"]
    new_entries = json.dumps([
        {"index": 0, "name": "NEW#1", "supported": True, "server": "203.0.113.70", "port": 443,
         "transport": "tcp", "security": "reality"},
    ])
    calls = []

    def run_host(tool, args, timeout=None):
        calls.append((tool, list(args)))
        if tool == "python3":
            return completed(stdout=new_entries)
        # vless-switch после автопереключения пишет фактический active
        (vdir / "active").write_text("sub/NEW#1\n", encoding="utf-8")
        (vdir / "active-meta.json").write_text(json.dumps(
            {"name": "NEW#1", "server": "203.0.113.70", "port": 443}), encoding="utf-8")
        return completed(stdout="переключено")

    stats = vr.refresh_subscription(sid, run_host, now=NOW + 10)
    assert calls[0][0] == "python3" and "/usr/local/sbin/vless-tool.py" in calls[0][1]
    # URL подписки (с токеном) передаётся файлом, а не аргументом (виден в ps)
    assert calls[0][1][2].startswith("/var/lib/smart-dpi-vpn/vpn/")
    assert not any("https://" in arg for arg in calls[0][1])
    assert not (vdir.parent / "vpn" / "refresh-sub.url.tmp").exists()
    assert stats["seen"] == 1
    data = vr.payload(now=NOW + 10)
    servers = {s["id"]: s for s in data["servers"]}
    # старые стали missing, новый стал active (авто-переключение)
    assert servers["vless:203.0.113.10:443"]["state"] == "missing"
    assert servers["vless:203.0.113.70:443"]["state"] == "active"
    assert any(c[0] == "bash" and "vless-switch.sh" in c[1][0] for c in calls)


def test_activate_manual_link_marks_active(tmp_path, monkeypatch):
    vdir, _ = make_env_with_link(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    calls = []

    def run_host(tool, args, timeout=None):
        calls.append((tool, list(args)))
        # vless-switch переключает транспорт на ручную ссылку → active=link
        (vdir / "active").write_text("link\n", encoding="utf-8")
        return completed(stdout="ok")

    res = vr.activate_server("vless:203.0.113.50:8443", run_host)
    assert res["ok"] is True
    sw = [a for t, a in calls if t == "bash" and a and a[0].endswith("vless-switch.sh")]
    assert sw and sw[0][1] == "link"
    # ссылка передаётся файлом (путь в argv), UUID не светится в ps
    assert sw[0][2].startswith("/var/lib/smart-dpi-vpn/vpn/")
    assert not any("vless://" in arg for arg in sw[0])
    servers = {s["id"]: s for s in vr.payload()["servers"]}
    assert servers["vless:203.0.113.50:8443"]["state"] == "active"
    assert servers["vless:203.0.113.10:443"]["state"] == "reserve"


def test_remove_subscription_marks_missing_not_delete(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    sid = vr.payload()["sources"][0]["id"]
    vr.remove_source(sid, now=NOW + 5)
    servers = {s["id"]: s for s in vr.payload(now=NOW + 5)["servers"]}
    assert len(servers) == 2
    assert all(s["state"] == "missing" for s in servers.values())


def test_add_subscription_validates_url(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    with pytest.raises(ValueError):
        vr.add_subscription("ftp://bad")
    with pytest.raises(ValueError):
        vr.add_manual_link("http://not-vless")
    sid = vr.add_subscription("https://sub.example/abc")
    assert sid.startswith("sub-")


def test_sync_current_subscription_keeps_old_source(tmp_path, monkeypatch):
    vdir, entries = make_env(tmp_path, monkeypatch)
    vr.sync_current_subscription(now=NOW)
    # новая подписка в старом XRAY-хранилище (URL сменился)
    new_entries = [{"index": 0, "name": "NEW#1", "supported": True, "server": "203.0.113.80", "port": 443}]
    (vdir / "subscription.json").write_text(json.dumps({"url": "https://sub2.example/y", "entries": new_entries}), encoding="utf-8")
    (vdir / "subscription.url").write_text("https://sub2.example/y\n", encoding="utf-8")
    vr.sync_current_subscription(now=NOW + 10)
    data = vr.payload(now=NOW + 10)
    ids = {x["id"]: x for x in data["servers"]}
    assert "vless:203.0.113.10:443" in ids and "vless:203.0.113.80:443" in ids
    assert len([s for s in data["sources"] if s["kind"] == "subscription"]) == 2
    # старый сервер не missing — его источник ещё существует
    assert ids["vless:203.0.113.10:443"]["state"] in ("active", "reserve")


def test_sync_current_link_marks_active(tmp_path, monkeypatch):
    vdir, entries = make_env(tmp_path, monkeypatch)
    (vdir / "active").write_text("link\n", encoding="utf-8")
    vr.sync_current_subscription(now=NOW)
    link = "vless://u@203.0.113.90:443?security=reality#L"
    (vdir / "link.url").write_text(link + "\n", encoding="utf-8")
    (vdir / "link-meta.json").write_text(json.dumps({"name": "L", "server": "203.0.113.90", "port": 443}), encoding="utf-8")
    res = vr.sync_current_link(link, "L", now=NOW + 5)
    assert res["ok"] is True
    servers = {x["id"]: x for x in vr.payload(now=NOW + 5)["servers"]}
    assert servers["vless:203.0.113.90:443"]["state"] == "active"


def test_due_sources_schedule(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    assert len(vr.due_sources(now=NOW + 3600)) == 0
    assert len(vr.due_sources(now=NOW + 12 * 3600 + 1)) == 1
    sid = vr.payload()["sources"][0]["id"]
    # выключаем автообновление
    servers, sources = vr._load()
    sources[sid]["auto_refresh_hours"] = 0
    vr._save(servers, sources)
    assert vr.due_sources(now=NOW + 99 * 3600) == []


def test_detect_source_by_address():
    assert vr.detect_source("https://sub.example/list") == "subscription"
    assert vr.detect_source("http://sub.example/list") == "subscription"
    assert vr.detect_source("vless://uuid@203.0.113.1:443?security=reality#X") == "manual_link"
    with pytest.raises(ValueError):
        vr.detect_source("203.0.113.1:443")
    with pytest.raises(ValueError):
        vr.detect_source("ftp://bad")


def test_activate_reflects_vless_switch_autofallback(tmp_path, monkeypatch):
    """vless-switch автоподбором ушёл на другой сервер — реестр должен
    показывать фактически активный, а не запрошенный id."""
    vdir, _ = make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)

    def run_host(tool, args, timeout=None):
        (vdir / "active").write_text("sub/NL#2\n", encoding="utf-8")
        (vdir / "active-meta.json").write_text(json.dumps(
            {"name": "NL#2", "server": "203.0.113.11", "port": 443}), encoding="utf-8")
        return completed(stdout="транспорт переключён на VLESS (sub/NL#2), проверка: HTTP 204\n")

    res = vr.activate_server("vless:203.0.113.10:443", run_host)
    assert res["ok"] is True
    assert res["requested"] == "vless:203.0.113.10:443"
    assert res["active"] == "vless:203.0.113.11:443"
    assert res["fallback"] is True
    servers = {x["id"]: x for x in vr.payload()["servers"]}
    assert servers["vless:203.0.113.11:443"]["state"] == "active"
    assert servers["vless:203.0.113.10:443"]["state"] == "reserve"


def test_activate_vless_subscription_passes_hwid(tmp_path, monkeypatch):
    """Hysteria2/VLESS из HWID-подписки: vless-switch получает --hwid."""
    vdir, _ = make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    hwid = "77c129b8-1234-5678-9abc-def012345678"
    sid = vr.add_subscription("https://geodema.example/sub/hwid", "Geodema", 6, hwid=hwid)
    entry = {"index": 109, "name": "Hy2-RU", "supported": True, "protocol": "hysteria2",
             "server": "203.0.113.77", "port": 8445, "transport": "quic"}
    vr.merge_subscription(sid, [entry], now=NOW)
    calls = []

    def run_host(tool, args, timeout=None):
        calls.append((tool, list(args)))
        (vdir / "active").write_text("sub/Hy2-RU\n", encoding="utf-8")
        (vdir / "active-meta.json").write_text(json.dumps(
            {"name": "Hy2-RU", "server": "203.0.113.77", "port": 8445}), encoding="utf-8")
        return completed(stdout="ok")

    res = vr.activate_server("hysteria2:203.0.113.77:8445", run_host)
    assert res["ok"] is True
    sw = [a for t, a in calls if t == "bash" and a and a[0].endswith("vless-switch.sh")]
    assert sw and sw[0][1] == "sub"
    assert sw[0][2].startswith("/var/lib/smart-dpi-vpn/vpn/")
    assert not any("https://" in arg for arg in sw[0])
    assert "--hwid" in sw[0] and hwid in sw[0]


def test_failover_uses_registry_hwid_and_next_candidate(tmp_path, monkeypatch):
    """Watchdog: мёртвый активный сервер → пробуем резервы реестра, HWID передаём."""
    vdir, _ = make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    hwid = "77c129b8-1234-5678-9abc-def012345678"
    sid = vr.add_subscription("https://geodema.example/sub/hwid", "Geodema", 6, hwid=hwid)
    vr.merge_subscription(sid, [
        {"index": 109, "name": "Hy2-DEAD", "supported": True, "protocol": "hysteria2",
         "server": "203.0.113.77", "port": 8445, "transport": "quic"},
        {"index": 2, "name": "FR-GOOD", "supported": True, "protocol": "vless",
         "server": "203.0.113.88", "port": 443, "transport": "tcp",
         "security": "reality"},
    ], now=NOW)
    (vdir / "active").write_text("sub/Hy2-DEAD\n", encoding="utf-8")
    (vdir / "active-meta.json").write_text(json.dumps(
        {"name": "Hy2-DEAD", "server": "203.0.113.77", "port": 8445}), encoding="utf-8")
    vr.sync_active_from_xray(now=NOW)
    servers, sources = vr._load()
    servers["vless:203.0.113.10:443"].update({"ping": 1, "ping_at": NOW})
    servers["vless:203.0.113.88:443"].update({"ping": 10, "ping_at": NOW})
    vr._save(servers, sources)

    calls = []

    def run_host(tool, args, timeout=None):
        calls.append((tool, list(args)))
        if tool == "bash" and args and args[0].endswith("vless-switch.sh"):
            idx = args[args.index("--index") + 1]
            if idx == "0":
                return completed(returncode=1, stderr="ошибка: VLESS не прошёл проверку")
            if idx == "2":
                (vdir / "active").write_text("sub/FR-GOOD\n", encoding="utf-8")
                (vdir / "active-meta.json").write_text(json.dumps(
                    {"name": "FR-GOOD", "server": "203.0.113.88", "port": 443}),
                    encoding="utf-8")
                return completed(stdout="транспорт переключён на VLESS (sub/FR-GOOD)\n")
        return completed(stdout="up\n")

    res = vr.failover(run_host, failed_code="000", now=NOW + 10)
    assert res["ok"] is True
    assert res["to"] == "vless:203.0.113.88:443"
    assert res["to_name"] == "FR-GOOD"
    assert any("DE#1" in item for item in res["tried"])
    switch_calls = [a for t, a in calls if t == "bash" and a and a[0].endswith("vless-switch.sh")]
    assert len(switch_calls) == 2
    assert "--hwid" in switch_calls[1] and hwid in switch_calls[1]
    payload = {s["id"]: s for s in vr.payload(now=NOW + 10)["servers"]}
    assert payload["vless:203.0.113.88:443"]["state"] == "active"
    assert payload["hysteria2:203.0.113.77:8445"]["state"] == "reserve"


def test_failover_noop_when_vpn_deactivated(tmp_path, monkeypatch):
    vdir, _ = make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    (vdir / "active").write_text("off\n", encoding="utf-8")
    calls = []
    res = vr.failover(lambda *a, **k: calls.append((a, k)) or completed(), now=NOW)
    assert res["ok"] is False
    assert "выключен" in res["error"]
    assert calls == []


AWG_SAMPLE = """[Interface]
PrivateKey = cHJpdmF0ZWtleXByaXZhdGVrZXlwcml2YXRla2V5MDA=
Address = 10.9.0.33/32
DNS = 1.1.1.1
MTU = 1240
Jc = 4
Jmin = 40
Jmax = 70
S1 = 15
S2 = 61
H1 = 1234567
H2 = 2345678
H3 = 3456789
H4 = 4567890

[Peer]
PublicKey = cHVibGlja2V5cHVibGlja2V5cHVibGlja2V5MDA=
Endpoint = 78.137.110.215:21014
AllowedIPs = 0.0.0.0/0
PersistentKeepalive = 25
"""


def test_add_awg_config_and_activate(tmp_path, monkeypatch):
    vdir, _ = make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    premium = tmp_path / "var/lib/smart-dpi-vpn/vpn"
    premium.mkdir(parents=True, exist_ok=True)
    (premium / "transport").write_text("vless\n", encoding="utf-8")
    sid = vr.add_awg_config(AWG_SAMPLE, "FuryNet AWG · Германия")
    assert sid.startswith("awg-")
    data = vr.payload(now=NOW)
    awg = [x for x in data["servers"] if x["protocol"] == "awg"]
    assert len(awg) == 1
    assert awg[0]["id"] == "awg:78.137.110.215:21014"
    assert awg[0]["state"] == "reserve"
    assert any(x["kind"] == "awg_config" for x in data["sources"])
    calls = []

    def run_host(tool, args, timeout=None):
        calls.append((tool, list(args)))
        if args and args[0].endswith("vless-off.sh"):
            (premium / "transport").write_text("awg\n", encoding="utf-8")
            return completed(stdout="транспорт переключён обратно на AmneziaWG\n")
        if args and args[0] == "-c" and "awg show" in args[1]:
            return completed(stdout="1797757000\n")
        return completed(stdout="ok")

    res = vr.activate_server("awg:78.137.110.215:21014", run_host)
    assert res["ok"] is True and res["active"] == "awg:78.137.110.215:21014"
    assert "handshake" in res["message"]
    runtime = tmp_path / "etc/smart-dpi-vpn/awg/awg0.conf"
    text = runtime.read_text(encoding="utf-8")
    assert "PostUp = /usr/local/sbin/awg-hook.sh up" in text
    assert "PostDown = /usr/local/sbin/awg-hook.sh down" in text
    assert "DNS =" not in text and "Jc = 4" in text and "Endpoint = 78.137.110.215:21014" in text
    assert "Table = off" in text
    assert any(a and a[0].endswith("vless-off.sh") for _, a in calls)
    data = vr.payload(now=NOW + 5)
    assert data["active"] == "awg:78.137.110.215:21014"
    # sync_active_from_xray не должен перебивать AWG старым VLESS active
    synced = vr.sync_active_from_xray(now=NOW + 6)
    assert synced["transport"] == "awg" and synced["active"] == "awg:78.137.110.215:21014"
    assert vr.payload(now=NOW + 6)["active"] == "awg:78.137.110.215:21014"


def test_awg_config_validation_and_runtime():
    with pytest.raises(ValueError):
        vr.add_awg_config("not a config")
    with pytest.raises(ValueError):
        vr.add_awg_config("[Interface]\nAddress = 10.0.0.2/32\n[Peer]\nEndpoint = 1.2.3.4:1234\n")
    rt = vr._awg_runtime_text(AWG_SAMPLE)
    assert "DNS" not in rt and "Table = off" in rt
    assert "PostUp" in rt and "PostDown" in rt
    assert vr._awg_endpoint(AWG_SAMPLE) == ("78.137.110.215", 21014)


def test_awg_runtime_strips_all_hooks_and_case_variants():
    hostile = (
        "[Interface]\n"
        "PrivateKey = secret\n"
        "Address = 10.0.0.2/32\n"
        "DNS = 1.1.1.1\n"
        "Table = auto\n"
        "PreUp = touch /tmp/preup-pwned\n"
        "PostUp = touch /tmp/postup-pwned\n"
        "PreDown = touch /tmp/predown-pwned\n"
        "PostDown = touch /tmp/postdown-pwned\n"
        "preup = touch /tmp/preup2\n"
        " postdown=touch /tmp/postdown2\n"
        "SaveConfig = true\n"
        "\n[Peer]\n"
        "PublicKey = pub\n"
        "AllowedIPs = 0.0.0.0/0\n"
        "Endpoint = 198.51.100.5:51820\n"
    )
    rt = vr._awg_runtime_text(hostile)
    assert "pwned" not in rt and "/tmp/" not in rt
    assert "DNS" not in rt and "SaveConfig" not in rt
    assert "Table = off" in rt and "Table = auto" not in rt
    assert rt.count("PostUp") == 1 and rt.count("PostDown") == 1
    assert "PostUp = /usr/local/sbin/awg-hook.sh up" in rt
    assert "PostDown = /usr/local/sbin/awg-hook.sh down" in rt
    assert "Jc = 4" not in rt and "PrivateKey = secret" in rt
    assert "Endpoint = 198.51.100.5:51820" in rt


def test_activate_quiesces_relay_and_core_then_resumes(tmp_path, monkeypatch):
    vdir, _ = make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    calls = []

    def run_host(tool, args, timeout=None):
        calls.append((tool, list(args)))
        return completed(stdout="ok")

    res = vr.activate_server("vless:203.0.113.10:443", run_host)
    assert res["ok"] is True
    assert "resume" in res
    cmds = [(t, a) for t, a in calls if t == "bash" and a and a[0] == "-c"]
    q = next(a[1] for t, a in cmds if "systemctl stop retry-relay.service" in a[1])
    assert "systemctl stop vpn-core.timer" in q
    assert "nft delete table inet retry_relay" in q
    assert "nft delete table inet vpn_hold" in q
    sw_idx = next(i for i, (t, a) in enumerate(calls)
                  if t == "bash" and a and a[0].endswith("vless-switch.sh"))
    resume_idx = next(i for i, (t, a) in enumerate(calls)
                      if t == "bash" and a and a[0] == "-c"
                      and "systemctl restart retry-relay.service" in a[1])
    assert sw_idx < resume_idx, "relay/ядро должны подниматься только после туннеля"
    resume_cmds = [a[1] for t, a in calls[resume_idx:] if t == "bash" and a and a[0] == "-c"]
    assert any("retry-relay-nft.sh apply" in c for c in resume_cmds)


def test_relay_wrapper_selects_awg_bind_or_socks():
    root = Path(__file__).resolve().parents[1]
    sh = (root / "packaging/scripts/retry-relay-run.sh").read_text(encoding="utf-8")
    unit = (root / "packaging/files/retry-relay.service").read_text(encoding="utf-8")
    assert "--bind-iface awg0" in sh
    assert "--socks 127.0.0.1:10809" in sh
    assert 'TRANSPORT=$(cat /var/lib/smart-dpi-vpn/vpn/transport' in sh
    assert "ExecStart=/usr/local/sbin/retry-relay-run.sh" in unit
    assert "retry-relay-run.sh" in (root / "packaging/install.sh").read_text(encoding="utf-8")


def test_registry_reads_tunables_from_settings(tmp_path, monkeypatch):
    from app import vpn_settings as vset
    vdir, _ = make_env(tmp_path, monkeypatch)
    monkeypatch.setenv("VPN_SETTINGS_PREFIX", str(tmp_path))
    vset.save_settings({"missing_retention_days": 2, "default_auto_refresh_hours": 6,
                        "ping_timeout": 3.5, "ping_interval_min": 10})
    vr.migrate_from_xray(now=NOW)
    sid = vr.payload()["sources"][0]["id"]
    vr.merge_subscription(sid, [], now=NOW)  # оба сервера пропали
    data = vr.payload(now=NOW)
    assert data["missing_retention_days"] == 2
    assert data["counts"]["missing"] == 2
    assert vr.prune(now=NOW + 3 * 86400) == 2
    sid2 = vr.add_subscription("https://new.example/sub")
    src = next(x for x in vr.payload()["sources"] if x["id"] == sid2)
    assert src["auto_refresh_hours"] == 6


def test_public_server_country_ru_and_flag_from_code_and_name(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    servers = {s["id"]: s for s in vr.payload(now=NOW)["servers"]}
    de = servers["vless:203.0.113.10:443"]
    assert de["country_ru"] == "Германия"
    assert de["flag"] == "🇩🇪"
    # сервер без country_code, но с флагом в имени (подписка FuryNet)
    sid = next(s["id"] for s in vr.payload()["sources"] if s["kind"] == "subscription")
    vr.merge_subscription(sid, [{
        "index": 9, "name": "🇦🇹 Австрия · FuryNet", "supported": True,
        "server": "178.208.70.83", "port": 2096, "transport": "tcp",
        "security": "reality",
    }], now=NOW + 10)
    servers = {s["id"]: s for s in vr.payload(now=NOW + 10)["servers"]}
    at = servers["vless:178.208.70.83:2096"]
    assert at["country_ru"] == "Австрия" and at["flag"] == "🇦🇹"


def test_deactivate_vpn_runs_restore_and_clears_active(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    assert vr.payload()["counts"]["active"] == 1
    calls = []

    def run_host(tool, args, timeout=None):
        calls.append((tool, list(args)))
        return completed(stdout="Штатный интернет восстановлен\n")

    res = vr.deactivate_vpn(run_host)
    assert res["ok"] is True
    assert calls == [("bash", ["/usr/local/sbin/vpn-restore-internet.sh"])]
    data = vr.payload()
    assert data["counts"]["active"] == 0 and data["active"] is None
    vdir = tmp_path / "var/lib/smart-dpi-vpn/vless"
    assert (vdir / "active").read_text(encoding="utf-8").strip() == "off"
    # sync по active-файлу не должен «воскрешать» активный сервер
    vr.sync_active_from_xray(now=NOW + 1)
    assert vr.payload(now=NOW + 1)["counts"]["active"] == 0


def test_refresh_does_not_reactivate_after_deactivate(tmp_path, monkeypatch):
    """После «Отключить» (active=off) автообновление подписки не поднимает VPN."""
    vdir, _ = make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)

    def run_host(tool, args, timeout=None):
        return completed(stdout="Штатный интернет восстановлен\n")

    vr.deactivate_vpn(run_host)
    assert vr.payload()["counts"]["active"] == 0
    sid = next(s["id"] for s in vr.payload()["sources"] if s["kind"] == "subscription")
    entries = json.dumps([
        {"index": 0, "name": "NEW#1", "supported": True, "server": "203.0.113.70",
         "port": 443, "transport": "tcp", "security": "reality"},
    ])
    calls = []

    def refresh_host(tool, args, timeout=None):
        calls.append((tool, list(args)))
        if tool == "python3":
            return completed(stdout=entries)
        return completed(stdout="")

    stats = vr.refresh_subscription(sid, refresh_host, now=NOW + 10)
    assert stats["seen"] == 1
    assert "auto_activated" not in stats
    assert vr.payload(now=NOW + 10)["counts"]["active"] == 0
    assert not any(a and a[0].endswith("vless-switch.sh") for _, a in calls)
    assert (vdir / "active").read_text(encoding="utf-8").strip() == "off"


def test_public_source_hint_hides_userinfo(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    sid = vr.add_subscription(
        "https://secret-token:s3cret@sub.example.com:8443/sub/path?token=abc"
    )
    data = vr.payload()
    src = next(s for s in data["sources"] if s["id"] == sid)
    assert src["url_hint"] == "https://sub.example.com:8443/…"
    assert "secret-token" not in json.dumps(data) and "s3cret" not in json.dumps(data)


def test_merge_subscription_uid_unique_and_hysteria2(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    assert vr.payload()["active"] == "vless:203.0.113.10:443"
    sid = vr.add_subscription("https://geodema.example/sub.yaml", "Geodema Network")
    entries = [
        {"index": 0, "name": " 🇩🇪 ⚡ Германия", "supported": True, "protocol": "vless",
         "uid": "aaaa111111", "server": "203.0.113.10", "port": 443,
         "transport": "tcp", "security": "reality"},
        {"index": 1, "name": "🇩🇪 ⚡ Германия WS", "supported": True, "protocol": "vless",
         "uid": "bbbb222222", "server": "203.0.113.10", "port": 443,
         "transport": "ws", "security": "tls"},
        {"index": 2, "name": "🇦🇹 Hysteria 2 | Австрия", "supported": True,
         "protocol": "hysteria2", "uid": "cccc333333", "server": "203.0.113.11",
         "port": 8444, "transport": "quic", "security": "tls"},
        {"index": 3, "name": "Hy2-RU", "supported": True, "protocol": "hysteria2",
         "uid": "dddd444444", "server": "203.0.113.11", "port": 8444,
         "transport": "quic", "security": "tls"},
    ]
    stats = vr.merge_subscription(sid, entries, now=NOW + 10)
    assert stats["added"] == 4 and stats["seen"] == 4
    data = vr.payload(now=NOW + 10)
    fresh = [s for s in data["servers"] if sid in s["source_ids"]]
    assert len(fresh) == 4 and len({s["id"] for s in fresh}) == 4
    assert all("#" in s["id"] for s in fresh)
    hy = [s for s in fresh if s["protocol"] == "hysteria2"]
    assert len(hy) == 2 and len({s["id"] for s in hy}) == 2
    # старый id без uid не изменился, активный сервер не потерян
    assert data["active"] == "vless:203.0.113.10:443"
    assert any(s["country_ru"] == "Германия" for s in fresh)  # пробел перед флагом не мешает


def test_file_url_subscription_accepted(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    assert vr.detect_source("file:///var/lib/smart-dpi-vpn/vpn/subscriptions/geodema.yaml") == "subscription"
    sid = vr.add_subscription("file:///var/lib/smart-dpi-vpn/vpn/subscriptions/geodema.yaml", "Geodema Network")
    src = next(s for s in vr.payload()["sources"] if s["id"] == sid)
    assert src["url_hint"].startswith("локальный файл:")


@pytest.mark.parametrize("url", [
    "file:///etc/passwd",
    "file:///var/lib/smart-dpi-vpn/vpn/subscriptions/../../secret.yaml",
    "file:///var/lib/smart-dpi-vpn/vpn/sources.json",
    "file:///var/lib/smart-dpi-vpn/vpn/subscriptions/note.txt",
    "file://evil.example/var/lib/smart-dpi-vpn/vpn/subscriptions/x.yaml",
    "ftp://example.com/sub",
])
def test_add_subscription_rejects_untrusted_file_urls(tmp_path, monkeypatch, url):
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    with pytest.raises(ValueError):
        vr.add_subscription(url, "bad")


def test_add_uploaded_subscription_saves_yaml_and_file_url(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    content = (
        "proxies:\n  - name: test\n    type: hysteria2\n    server: 203.0.113.9\n"
        "    port: 8444\n    password: pw\n    sni: example.com\n    alpn: [h3]\n"
    )
    sid = vr.add_uploaded_subscription("Мой список.yaml", content, "Моя подписка")
    _, sources = vr._load()
    src = sources[sid]
    digest = hashlib.sha1(content.encode("utf-8")).hexdigest()[:12]
    assert src["kind"] == "subscription" and src["label"] == "Моя подписка"
    assert src["url"] == f"file:///var/lib/smart-dpi-vpn/vpn/subscriptions/{digest}.yaml"
    up_dir = tmp_path / "var/lib/smart-dpi-vpn/vpn/subscriptions"
    files = list(up_dir.glob("*.yaml"))
    assert len(files) == 1 and files[0].read_text(encoding="utf-8") == content
    hint = next(s for s in vr.payload()["sources"] if s["id"] == sid)["url_hint"]
    assert hint.startswith("локальный файл: ")
    # повторная загрузка того же содержимого — тот же источник
    assert vr.add_uploaded_subscription("other.yaml", content, "Другое имя") == sid
    with pytest.raises(ValueError):
        vr.add_uploaded_subscription("x.yaml", "[Interface]\nAddress = 1.2.3.4/32\n")


def test_yaml_upload_endpoint_creates_subscription(tmp_path, monkeypatch):
    from app import main
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    monkeypatch.setattr(main.vpn_registry_store, "refresh_subscription",
                        lambda sid, run_host: {"added": 1, "updated": 0, "seen": 1, "active": None})
    content = ("proxies:\n  - name: HY2 test\n    type: hysteria2\n"
               "    server: 203.0.113.9\n    port: 8444\n    password: pw\n")
    payload = main.VpnSourceCreate(kind="yaml_config", config=content,
                                   filename="upload.yaml", label="Upload test")
    res = main.vpn_sources_add(payload)
    assert res["ok"] is True and res["source_kind"] == "subscription"
    assert res["refresh"]["added"] == 1
    src = next(s for s in res["sources"] if s["id"] == res["source_id"])
    assert src["label"] == "Upload test" and src["url_hint"].startswith("локальный файл:")


def _unknown_country_servers(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    sid = vr.payload()["sources"][0]["id"]
    vr.merge_subscription(sid, [
        {"index": 3, "name": "Unknown 1", "supported": True,
         "server": "203.0.113.99", "port": 443},
        {"index": 4, "name": "Unknown 2", "supported": True,
         "server": "203.0.113.98", "port": 443},
    ], now=NOW + 100)
    return "vless:203.0.113.99:443", "vless:203.0.113.98:443"


def test_detect_server_country_updates_only_selected_record(tmp_path, monkeypatch):
    target, other = _unknown_country_servers(tmp_path, monkeypatch)
    calls = []

    def run_host(tool, args, timeout=None):
        calls.append((tool, list(args), timeout))
        assert args == ["/usr/local/sbin/vless-tool.py", "geo-ip", "203.0.113.99"]
        return completed(stdout=json.dumps(
            {"ip": "203.0.113.99", "country_code": "RO", "country": "Romania"}))

    res = vr.detect_server_country(target, run_host)
    assert res == {
        "id": target,
        "country_code": "ro",
        "country": "Romania",
        "country_ru": "Румыния",
        "flag": "🇷🇴",
    }
    assert len(calls) == 1 and calls[0][0] == "python3" and calls[0][2] == 30
    servers = {s["id"]: s for s in vr.payload()["servers"]}
    assert servers[target]["country_code"] == "ro"
    assert servers[target]["country_ru"] == "Румыния"
    assert servers[target]["flag"] == "🇷🇴"
    # соседний сервер не тронут
    assert servers[other]["country_code"] == ""
    assert servers[other]["country_ru"] == ""


def test_detect_server_country_failure_keeps_record(tmp_path, monkeypatch):
    target, _ = _unknown_country_servers(tmp_path, monkeypatch)
    before = {s["id"]: s for s in vr.payload()["servers"]}[target]

    def run_host(tool, args, timeout=None):
        return completed(returncode=1, stderr="не удалось определить страну\\n")

    with pytest.raises(RuntimeError, match="не удалось определить страну"):
        vr.detect_server_country(target, run_host)
    after = {s["id"]: s for s in vr.payload()["servers"]}[target]
    assert after["country_code"] == before["country_code"] == ""
    assert after["country"] == before["country"] == ""
    with pytest.raises(ValueError, match="сервер не найден"):
        vr.detect_server_country("vless:192.0.2.1:1", run_host)


def test_ping_does_not_overwrite_concurrent_country_detection(tmp_path, monkeypatch):
    """Долгий ping не должен сохранять устаревший снимок реестра поверх
    определения страны, сделанного во время пинга."""
    target, other = _unknown_country_servers(tmp_path, monkeypatch)
    detected = []

    def ping_run_host(tool, args, timeout=None):
        def geo_run_host(tool2, args2, timeout=None):
            return completed(stdout=json.dumps(
                {"ip": "203.0.113.99", "country_code": "ru",
                 "country": "Russian Federation"}))
        detected.append(vr.detect_server_country(target, geo_run_host))
        list_path = tmp_path / "var/lib/smart-dpi-vpn/vpn/ping_list.json"
        entries = json.loads(list_path.read_text(encoding="utf-8"))["entries"]
        results = {str(i): {"ok": True, "ms": 11 + i} for i in range(len(entries))}
        return completed(stdout=json.dumps({"results": results, "at": NOW + 60}))

    stats = vr.ping_servers(ping_run_host, now=NOW + 60)
    assert detected and detected[0]["country_code"] == "ru"
    assert stats["pinged"] == 2 and stats["at"] == NOW + 60
    servers = {s["id"]: s for s in vr.payload()["servers"]}
    assert servers[target]["country_code"] == "ru"
    assert servers[target]["country_ru"] == "Россия"
    assert servers[target]["country"] == "Russian Federation"
    assert servers[target]["ping"] in (11, 12)
    assert servers[other]["country_code"] == ""
    assert servers[other]["ping"] is not None


def test_vpn_servers_geo_route_supports_single_id_and_no_body(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app import main

    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    seen = []

    def fake_detect(sid, run_host):
        seen.append(sid)
        return {"id": sid, "country_code": "ru", "country": "Russian Federation",
                "country_ru": "Россия", "flag": "🇷🇺"}

    monkeypatch.setattr(main.vpn_registry_store, "detect_server_country", fake_detect)
    monkeypatch.setattr(main.xray, "detect_countries", lambda: {"ok": True, "servers": []})
    monkeypatch.setattr(main.vpn_registry_store, "sync_current_subscription",
                        lambda: {"ok": True})
    token = base64.b64encode(b"admin:test-password-123").decode()
    headers = {"Authorization": f"Basic {token}"}

    with TestClient(main.app) as client:
        response = client.post("/api/vpn/servers/geo", json={"id": "awg:203.0.113.99:21014"},
                               headers=headers)
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True
        assert body["detected"]["country_ru"] == "Россия"
        assert seen == ["awg:203.0.113.99:21014"]

        # Старый вызов без тела (общая кнопка «Определить страны») продолжает работать.
        plain = client.post("/api/vpn/servers/geo", headers=headers)
        assert plain.status_code == 200
        assert plain.json()["detected"] == {"ok": True, "servers": []}


def test_add_subscription_hwid_persisted_and_passed_to_tool(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    hwid = "77c129b8-1234-5678-9abc-def012345678"
    sid = vr.add_subscription("https://geodema.example/sub/token", "Geodema", 6, hwid=hwid)
    _, sources = vr._load()
    assert sources[sid]["hwid"] == hwid
    calls = []

    def run_host(tool, args, timeout=None):
        calls.append((tool, list(args)))
        if tool == "python3":
            return completed(stdout="[]")
        return completed(stdout="")

    vr.refresh_subscription(sid, run_host, now=NOW + 10)
    assert calls[0][0] == "python3"
    assert "--hwid" in calls[0][1] and hwid in calls[0][1]
    with pytest.raises(ValueError):
        vr.add_subscription("https://geodema.example/sub/2", hwid="short")


def test_refresh_generates_hwid_for_hwid_gated_subscription(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    sid = vr.add_subscription("https://geodema.example/sub/auto", "Geodema Auto", 6)
    calls = []
    entry = {"index": 0, "name": "DE#1", "supported": True, "server": "203.0.113.10",
             "port": 443, "transport": "grpc", "security": "reality"}

    def run_host(tool, args, timeout=None):
        calls.append((tool, list(args)))
        if tool == "python3":
            if "--hwid" in args:
                return completed(stdout=json.dumps([entry]))
            return completed(returncode=2, stderr="ошибка: подписка вернула заглушку «App not supported» — возможно, нужен HWID клиента")
        return completed(stdout="")

    stats = vr.refresh_subscription(sid, run_host, now=NOW + 10)
    assert stats.get("hwid_generated") is True and stats["seen"] == 1
    assert "--hwid" not in calls[0][1] and "--hwid" in calls[1][1]
    _, sources = vr._load()
    hwid = sources[sid]["hwid"]
    assert len(hwid) == 36 and hwid in calls[1][1]
    assert sources[sid].get("last_error") is None


def test_refresh_autodetects_profile_title(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    vr.migrate_from_xray(now=NOW)
    sid = vr.add_subscription("https://geodema.example/sub/title", "", 6)
    calls = []

    def run_host(tool, args, timeout=None):
        calls.append((tool, list(args)))
        if tool == "python3":
            return completed(stdout="[]")
        if tool == "curl":
            return completed(stdout="HTTP/1.1 200 OK\r\nProfile-Title: base64:R2VvZGVtYSBOZXR3b3Jr\r\n\r\n")
        return completed(stdout="")

    vr.refresh_subscription(sid, run_host, now=NOW + 10)
    data = vr.payload(now=NOW + 10)
    src = next(x for x in data["sources"] if x["id"] == sid)
    assert src["label"] == "Geodema Network"
    curl_args = next(a for t, a in calls if t == "curl")
    assert any(arg.endswith("curl-title.conf.tmp") for arg in curl_args)
    assert not any("geodema.example" in arg for arg in curl_args)


def _sub_entries(extra=()):
    entries = [
        {"index": 0, "name": "DE#1", "supported": True, "server": "203.0.113.10",
         "port": 443, "transport": "grpc", "security": "reality",
         "exit_country": "Германия", "exit_country_code": "de"},
        {"index": 1, "name": "NL#2", "supported": True, "server": "203.0.113.11",
         "port": 443, "transport": "tcp", "security": "reality"},
    ]
    return entries + list(extra)


def test_deleted_subscription_server_not_resurrected_by_refresh(tmp_path, monkeypatch):
    """Удалённый из плиток сервер подписки не возвращается при refresh,
    пока он есть в ответе подписки; пропал из подписки — tombstone снят."""
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    sid = vr.add_subscription("https://sub.example/extra", "Extra", 6)
    vr.merge_subscription(sid, _sub_entries(), now=NOW + 1)
    servers = {s["id"] for s in vr.payload(now=NOW + 1)["servers"]}
    assert {"vless:203.0.113.10:443", "vless:203.0.113.11:443"} <= servers

    vr.delete_server("vless:203.0.113.11:443")
    assert "vless:203.0.113.11:443" not in {s["id"] for s in vr.payload(now=NOW + 2)["servers"]}
    # refresh с тем же ответом подписки — сервер не воскресает
    vr.merge_subscription(sid, _sub_entries(), now=NOW + 10)
    ids = {s["id"] for s in vr.payload(now=NOW + 10)["servers"]}
    assert "vless:203.0.113.11:443" not in ids
    assert "vless:203.0.113.10:443" in ids
    # сервер пропал из подписки — tombstone очищается
    only_de = [e for e in _sub_entries() if e["server"] == "203.0.113.10"]
    vr.merge_subscription(sid, only_de, now=NOW + 20)
    assert vr._load_deleted() == {}
    # появился в подписке снова — приходит как новый
    stats = vr.merge_subscription(sid, _sub_entries(), now=NOW + 30)
    assert stats["added"] == 1
    assert "vless:203.0.113.11:443" in {s["id"] for s in vr.payload(now=NOW + 30)["servers"]}


def test_deleted_server_tombstone_cleared_with_source_removal(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    sid = vr.add_subscription("https://sub.example/extra", "Extra", 6)
    vr.merge_subscription(sid, _sub_entries(), now=NOW + 1)
    vr.delete_server("vless:203.0.113.11:443")
    assert "vless:203.0.113.11:443" in vr._load_deleted()
    vr.remove_source(sid, now=NOW + 5)
    assert vr._load_deleted() == {}


def test_registry_stored_in_sqlite_without_json_mirrors(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    vdir = tmp_path / "var/lib/smart-dpi-vpn/vpn"
    sid = vr.add_subscription("https://sub.example/second")
    _, sources = vr._load()
    assert sid in sources
    db_path = tmp_path / "var/lib/zapret2/zapret2.sqlite3"
    assert db_path.is_file()
    assert not (vdir / "server.json").exists()
    assert not (vdir / "servers.json").exists()
    assert not (vdir / "sources.json").exists()
    assert not (vdir / "registry.json").exists()
    assert not (vdir / "deleted.json").exists()


def test_uploaded_subscription_content_stored_and_rematerialized(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    content = (
        "proxies:\n  - name: test\n    type: hysteria2\n    server: 203.0.113.9\n"
        "    port: 8444\n    password: pw\n"
    )
    sid = vr.add_uploaded_subscription("upload.yaml", content, "Upload")
    path = (
        tmp_path / "var/lib/smart-dpi-vpn/vpn/subscriptions"
        / f"{hashlib.sha1(content.encode('utf-8')).hexdigest()[:12]}.yaml"
    )
    assert path.read_text(encoding="utf-8") == content
    db = tmp_path / "var/lib/zapret2/zapret2.sqlite3"
    conn = sqlite3.connect(db)
    try:
        row = conn.execute(
            "SELECT content, content_hash FROM vpn_source_contents WHERE source_id=?",
            (sid,),
        ).fetchone()
        assert row is not None and row[0] == content
        assert row[1] == hashlib.sha256(content.encode("utf-8")).hexdigest()
    finally:
        conn.close()
    path.unlink()
    assert vr.materialize_source_contents() == {"source_contents": 1}
    assert path.read_text(encoding="utf-8") == content
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    vr.remove_source(sid)
    assert not path.exists()
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM vpn_source_contents").fetchone()[0] == 0
    finally:
        conn.close()


def test_awg_content_stored_and_survives_file_loss(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    sid = vr.add_awg_config(AWG_SAMPLE, "FuryNet AWG")
    path = tmp_path / "var/lib/smart-dpi-vpn/vpn/awg" / f"{sid}.conf"
    assert path.is_file()
    db = tmp_path / "var/lib/zapret2/zapret2.sqlite3"
    conn = sqlite3.connect(db)
    try:
        row = conn.execute(
            "SELECT content FROM vpn_source_contents WHERE source_id=?", (sid,)
        ).fetchone()
        assert row is not None and row[0].strip() == AWG_SAMPLE.strip()
    finally:
        conn.close()
    path.unlink()
    assert vr.materialize_source_contents() == {"source_contents": 1}
    assert path.is_file()
    path.unlink()
    assert vr._read_source_content(sid) is not None


def test_save_writes_only_changed_registry_rows(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    sid = vr.add_subscription("https://sub.example/inc", "Inc", 6)
    vr.merge_subscription(sid, _sub_entries(), now=NOW + 1)
    db = tmp_path / "var/lib/zapret2/zapret2.sqlite3"
    conn = sqlite3.connect(db)
    try:
        conn.execute("UPDATE vpn_servers SET updated_at = 'old-s'")
        conn.execute("UPDATE vpn_sources SET updated_at = 'old-s'")
        conn.commit()
    finally:
        conn.close()
    servers, sources = vr._load()
    vr._save(servers, sources)
    conn = sqlite3.connect(db)
    try:
        assert {r[0] for r in conn.execute("SELECT updated_at FROM vpn_servers")} == {"old-s"}
        assert {r[0] for r in conn.execute("SELECT updated_at FROM vpn_sources")} == {"old-s"}
    finally:
        conn.close()
    target = "vless:203.0.113.10:443"
    servers[target]["ping"] = 42
    servers[target]["ping_at"] = NOW + 2
    vr._save(servers, sources)
    conn = sqlite3.connect(db)
    try:
        rows = dict(conn.execute("SELECT id, updated_at FROM vpn_servers"))
        assert rows[target] != "old-s"
        assert rows["vless:203.0.113.11:443"] == "old-s"
    finally:
        conn.close()


def test_nightly_state_stored_in_sqlite(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    vdir = tmp_path / "var/lib/smart-dpi-vpn/vpn"
    assert vr._read_nightly_state() == {}
    vr._write_nightly_state({"date": "2026-12-31", "last_run": 456})
    assert vr._read_nightly_state() == {"date": "2026-12-31", "last_run": 456}
    assert not (vdir / "nightly.json").exists()


def test_ping_servers_includes_hysteria2_and_hides_source_url(tmp_path, monkeypatch):
    vdir, _ = make_env(tmp_path, monkeypatch)
    monkeypatch.setenv("VPN_SETTINGS_PREFIX", str(tmp_path))
    vr.migrate_from_xray(now=NOW)
    sid = next(s["id"] for s in vr.payload()["sources"] if s["kind"] == "subscription")
    vr.merge_subscription(sid, [
        {"index": 0, "name": "DE#1", "supported": True, "server": "203.0.113.10",
         "port": 443, "transport": "grpc", "security": "reality"},
        {"index": 1, "name": "NL#2", "supported": True, "server": "203.0.113.11",
         "port": 443, "transport": "tcp", "security": "reality"},
        {"index": 2, "name": "HY2", "supported": True, "server": "hy.example",
         "port": 8443, "protocol": "hysteria2"},
    ], now=NOW + 10)
    seen = {}

    def run_host(tool, args, timeout=None):
        vpn_dir = tmp_path / "var/lib/smart-dpi-vpn/vpn"
        data = json.loads((vpn_dir / "ping_list.json").read_text(encoding="utf-8"))
        seen["entries"] = data["entries"]
        seen["args"] = list(args)
        seen["raw_list"] = (vpn_dir / "ping_list.json").read_text(encoding="utf-8")
        seen["temp_exists"] = (vpn_dir / "ping-sub-0.url.tmp").is_file()
        results = {str(e["index"]): {"ok": True, "ms": 100 + int(e["index"])}
                   for e in data["entries"]}
        return completed(stdout=json.dumps({"at": NOW + 20, "results": results}))

    res = vr.ping_servers(run_host, now=NOW + 20, timeout=1.5)
    assert res == {"pinged": 3, "at": NOW + 20}
    hy = [e for e in seen["entries"] if e.get("protocol") == "hysteria2"]
    assert len(hy) == 1
    assert hy[0]["entry_index"] == 2 and hy[0]["hwid"] == ""
    assert hy[0]["source"] == "/var/lib/smart-dpi-vpn/vpn/ping-sub-0.url.tmp"
    assert seen["temp_exists"] is True
    assert not (tmp_path / "var/lib/smart-dpi-vpn/vpn/ping-sub-0.url.tmp").exists()
    assert "sub.example" not in seen["raw_list"]
    assert "--hy2-timeout" in seen["args"]
    servers = {s["id"]: s for s in vr.payload(now=NOW + 20)["servers"]}
    hy2 = servers["hysteria2:hy.example:8443"]
    assert hy2["ping"] == 102 and hy2["ping_at"] == NOW + 20
    # include_hysteria2=False оставляет только TCP-серверы
    res2 = vr.ping_servers(run_host, now=NOW + 30, timeout=1.5, include_hysteria2=False)
    assert res2["pinged"] == 2
    assert all(e.get("protocol") != "hysteria2" for e in seen["entries"])


def test_nightly_maintenance_refreshes_all_and_runs_once_a_day(tmp_path, monkeypatch):
    from app import vpn_settings as vset

    make_env_with_link(tmp_path, monkeypatch)
    monkeypatch.setenv("VPN_SETTINGS_PREFIX", str(tmp_path))
    vr.migrate_from_xray(now=NOW)
    servers, sources = vr._load()
    sub_sid = next(sid for sid, src in sources.items() if src.get("kind") == "subscription")
    sources[sub_sid]["auto_refresh_hours"] = 0  # даже выключенная авто-подписка обновляется ночью
    vr._save(servers, sources)
    calls: list[tuple] = []
    monkeypatch.setattr(vr, "refresh_subscription",
                        lambda sid, run_host, now=None: calls.append(("refresh", sid, now)) or {"ok": True})
    monkeypatch.setattr(vr, "ping_servers",
                        lambda run_host, now=None, timeout=None, include_hysteria2=True:
                        calls.append(("ping", include_hysteria2, now)) or {"pinged": 3, "at": now})
    monkeypatch.setattr(vr, "prune", lambda now=None: calls.append(("prune", now)) or 1)
    vset.save_settings({"nightly_maintenance": True, "nightly_hour": 4})
    ts = time.mktime((2026, 12, 29, 4, 5, 0, 0, 0, -1))
    assert vr.nightly_due(ts - 3600) is False  # 03:05 — ещё рано
    assert vr.nightly_due(ts) is True
    extra_calls = []
    result = vr.nightly_if_due(
        object(), now=ts,
        extra=lambda: extra_calls.append(1) or {
            "items": [{"id": "project", "update_available": True}],
            "checked_at": "2026-12-29T01:05:00+00:00",
        },
    )
    assert result is not None
    assert ("refresh", sub_sid, ts) in calls
    assert ("ping", True, ts) in calls
    assert ("prune", ts) in calls
    assert all(c[0] != "refresh" or c[1] == sub_sid for c in calls)
    assert result["refreshed"] == [sub_sid]
    assert extra_calls == [1]
    assert result["upgrades"]["items"][0]["update_available"] is True
    assert vr.nightly_due(ts + 3600) is False  # в этот день уже было
    assert vr.nightly_if_due(object(), now=ts + 3600) is None
    assert vr._read_nightly_state()["last_run"] == ts
    assert not (tmp_path / "var/lib/smart-dpi-vpn/vpn/nightly.json").exists()
    next_day = ts + 86400
    assert vr.nightly_due(next_day) is True
    vset.save_settings({"nightly_maintenance": False})
    assert vr.nightly_due(next_day) is False
