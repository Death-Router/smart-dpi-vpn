"""Дополнительное покрытие VPN-registry: миграции, ошибки, refresh-ветки."""
from __future__ import annotations

import json
import subprocess

import pytest

from app import vpn_registry as vr
from app.vpn import registry as reg

NOW = 1_800_000_000


def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    return tmp_path


def completed(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr,
    )


def _server(sid, refs=None, state="reserve"):
    return {
        "id": sid, "protocol": "vless", "host": "h", "port": 443,
        "name": sid, "refs": refs or {}, "state": state,
        "favorite": False, "enabled": True,
    }


def _sub_source(sid, label="Real", url="https://real.example/sub"):
    return {"id": sid, "kind": "subscription", "label": label, "url": url}


def test_registry_merge_legacy_deleted(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    vr._save_deleted({"r1": {"sources": ["a"], "deleted_at": 5}})
    reg._merge_legacy_deleted(None)
    reg._merge_legacy_deleted({
        "bad": 5,
        "r1": {"sources": ["a", "b"], "deleted_at": 3},
        "r2": {"sources": ["c"], "deleted_at": 9},
    })
    deleted = vr._load_deleted()
    assert deleted["r1"] == {"sources": ["a", "b"], "deleted_at": 5}
    assert deleted["r2"]["sources"] == ["c"]


def test_migrate_placeholder_cleanup_and_duplicate_active(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    vpn = tmp_path / "var/lib/smart-dpi-vpn/vpn"
    vpn.mkdir(parents=True)
    servers = {
        "srv-drop": _server("srv-drop", {"ph-1": {}}),
        "srv-keep": _server("srv-keep", {"ph-1": {}, "sub-real": {}}),
    }
    sources = {"ph-1": _sub_source("ph-1", label="XRAY подписка",
                                   url="https://ph.example/sub")}
    vr._save(servers, sources)
    legacy = {
        "servers": {
            "l1": _server("l1", {"sub-real": {}}, state="active"),
            "l2": _server("l2", {"sub-real": {}}, state="active"),
            "bad": 5,
        },
        "sources": {"bad-src": 7, "sub-real": _sub_source("sub-real")},
    }
    (vpn / "registry.json").write_text(json.dumps(legacy), encoding="utf-8")
    res = vr.migrate_from_xray(now=NOW)
    assert res["migrated"] is True
    data = vr.payload(now=NOW)
    ids = {s["id"]: s for s in data["servers"]}
    assert "srv-drop" not in ids
    assert ids["srv-keep"]["state"] == "reserve"
    assert ids["l1"]["state"] == "active"
    assert ids["l2"]["state"] == "reserve"
    assert [s["id"] for s in data["sources"]] == ["sub-real"]


def test_migrate_keeps_existing_active_and_without_legacy_files(
    tmp_path, monkeypatch,
):
    _env(tmp_path, monkeypatch)
    vpn = tmp_path / "var/lib/smart-dpi-vpn/vpn"
    vpn.mkdir(parents=True)
    servers = {
        "srv-keep": _server("srv-keep", {"ph-1": {}, "sub-real": {}},
                            state="active"),
    }
    sources = {
        "ph-1": _sub_source("ph-1", label="XRAY подписка"),
        "sub-real": _sub_source("sub-real"),
    }
    vr._save(servers, sources)
    legacy = {
        "servers": {"l1": _server("l1", {"sub-real": {}}, state="active")},
        "sources": {"sub-real": _sub_source("sub-real")},
    }
    (vpn / "registry.json").write_text(json.dumps(legacy), encoding="utf-8")
    res = vr.migrate_from_xray(now=NOW)
    assert res["migrated"] is True
    data = vr.payload(now=NOW)
    ids = {s["id"]: s for s in data["servers"]}
    assert ids["srv-keep"]["state"] == "active"
    assert ids["l1"]["state"] == "reserve"

    # Только placeholder-серверы и никакого legacy registry.json.
    tmp2 = tmp_path / "second"
    _env(tmp2, monkeypatch)
    vr._save(
        {"srv-only": _server("srv-only", {"ph-2": {}})},
        {"ph-2": _sub_source("ph-2", label="XRAY подписка")},
    )
    res2 = vr.migrate_from_xray(now=NOW)
    assert res2 == {"migrated": False, "servers": 1}


def test_migrate_subscription_entries_edge_cases(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    vless = tmp_path / "var/lib/smart-dpi-vpn/vless"
    vless.mkdir(parents=True)
    entries = [
        {"index": 0, "name": "DE#1", "supported": True,
         "server": "203.0.113.10", "port": 443},
        {"index": 1, "name": "DE#1", "supported": True,
         "server": "203.0.113.11", "port": 443},
        "junk",
        {"index": 2, "name": "BadPort", "supported": True,
         "server": "203.0.113.12", "port": "bad"},
    ]
    (vless / "subscription.json").write_text(
        json.dumps({"url": "https://sub.example/x", "entries": entries}),
        encoding="utf-8",
    )
    (vless / "subscription.url").write_text(
        "https://sub.example/x\n", encoding="utf-8",
    )
    (vless / "active").write_text("sub/DE#1\n", encoding="utf-8")
    res = vr.migrate_from_xray(now=NOW)
    assert res["migrated"] is True
    data = vr.payload(now=NOW)
    states = {s["id"]: s["state"] for s in data["servers"]}
    assert states["vless:203.0.113.10:443"] == "active"
    assert states["vless:203.0.113.11:443"] == "reserve"
    assert len(states) == 2


def test_registry_add_merge_and_errors(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="неизвестный источник"):
        vr.merge_subscription("nope", [], now=NOW)

    sid = vr.add_subscription("https://sub.example/m", "M")
    res = vr.merge_subscription(sid, [
        {"supported": True, "server": "h1", "port": "bad"},
        {"supported": True, "server": "", "port": 443},
        {"supported": True, "server": "203.0.113.20", "port": 443,
         "protocol": "weird", "name": "W"},
    ], now=NOW)
    assert res["added"] == 1 and res["seen"] == 1
    servers, _ = vr._load()
    rec = servers["vless:203.0.113.20:443"]
    assert rec["protocol"] == "vless" and rec["name"] == "W"

    # update_source_error
    vr.update_source_error(sid, "e" * 600, now=1234)
    servers, sources = vr._load()
    assert len(sources[sid]["last_error"]) == 500
    assert sources[sid]["last_refresh"] == 1234
    vr.update_source_error("unknown", "x")

    # add_subscription: обновление hwid у существующего источника
    sid_hwid = vr.add_subscription("https://sub.example/hwid", "H")
    assert vr.add_subscription("https://sub.example/hwid", "H", hwid="A" * 12) == sid_hwid
    _, sources = vr._load()
    assert sources[sid_hwid]["hwid"] == "A" * 12
    with pytest.raises(ValueError, match="HWID"):
        vr.add_subscription("https://sub.example/hwid2", "H2", hwid="short")

    # add_manual_link: битый порт и восстановление missing -> reserve
    with pytest.raises(ValueError, match="host:port"):
        vr.add_manual_link("vless://uuid@203.0.113.30:99999?x=1")
    servers, sources = vr._load()
    servers["vless:203.0.113.31:443"] = _server(
        "vless:203.0.113.31:443", state="missing",
    )
    vr._save(servers, sources)
    link_sid = vr.add_manual_link(
        "vless://uuid@203.0.113.31:443?x=1", name="MyLink",
    )
    servers, _ = vr._load()
    rec = servers["vless:203.0.113.31:443"]
    assert rec["state"] == "reserve" and rec["name"] == "MyLink"
    assert link_sid in rec["refs"]

    # remove_source: неизвестный, awg_config с файлом, manual_link
    with pytest.raises(ValueError, match="неизвестный источник"):
        vr.remove_source("nope")
    cfg = tmp_path / "var/lib/smart-dpi-vpn/vpn/awg/x.conf"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("conf", encoding="utf-8")
    servers, sources = vr._load()
    sources["awg-1"] = {"id": "awg-1", "kind": "awg_config",
                        "label": "AWG", "config_file": "awg/x.conf"}
    servers["vless:203.0.113.40:443"] = _server(
        "vless:203.0.113.40:443", {"awg-1": {}},
    )
    vr._save(servers, sources)
    removed = vr.remove_source("awg-1")
    assert removed["removed_servers"] == 1
    assert not cfg.exists()

    servers, _ = vr._load()
    servers["vless:203.0.113.32:443"] = _server(
        "vless:203.0.113.32:443", {link_sid: {}},
    )
    vr._save(servers, _load_sources(vr))
    # удаляем manual-link сервер: источник без других ссылок удаляется
    vr.delete_server("vless:203.0.113.32:443")
    _, sources = vr._load()
    assert link_sid in sources  # у MyLink ещё есть ссылка на .31

    sid_m = vr.add_manual_link("vless://uuid@203.0.113.33:443?x=1")
    vr.delete_server("vless:203.0.113.33:443")
    _, sources = vr._load()
    assert sid_m not in sources

    # favorite/delete/mark_active unknown
    with pytest.raises(ValueError, match="сервер не найден"):
        vr.favorite_server("missing", True)
    with pytest.raises(ValueError, match="сервер не найден"):
        vr.delete_server("missing")
    with pytest.raises(ValueError, match="сервер не найден"):
        vr.mark_active("missing")
    assert vr._best_reserve({}) is None


def _load_sources(vr_mod):
    _, sources = vr_mod._load()
    return sources


def test_registry_refresh_subscription_branches(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    link_sid = vr.add_manual_link("vless://uuid@203.0.113.50:443?x=1")
    with pytest.raises(ValueError, match="подписка не найдена"):
        vr.refresh_subscription(link_sid, lambda *_a, **_kw: completed())

    sid = vr.add_subscription("https://sub.example/r", "R")

    # Ответ vless-tool не список
    with pytest.raises(RuntimeError, match="неожиданный ответ подписки"):
        vr.refresh_subscription(
            sid, lambda *_a, **_kw: completed(stdout='"not-list"'),
        )

    # Ошибка без HWID-маркера -> source.last_error
    with pytest.raises(RuntimeError, match="network down"):
        vr.refresh_subscription(
            sid,
            lambda *_a, **_kw: completed(returncode=1, stderr="network down"),
        )
    _, sources = vr._load()
    assert "network down" in sources[sid]["last_error"]

    # HWID-ошибка: генерируем HWID, повторяем, фиксируем последнюю ошибку
    calls: list[list[str]] = []

    def run_hwid(tool, args, timeout=None):
        calls.append(list(args))
        if "--hwid" in args:
            return completed(returncode=1, stderr="still-bad-hwid")
        return completed(returncode=1, stderr="ошибка: HWID required")

    with pytest.raises(RuntimeError, match="still-bad-hwid"):
        vr.refresh_subscription(sid, run_hwid)
    assert len(calls) == 2 and "--hwid" in calls[1]
    _, sources = vr._load()
    assert sources[sid]["hwid"] and "still-bad-hwid" in sources[sid]["last_error"]

    # Успешный refresh + ошибка автоактивации
    sid2 = vr.add_subscription("https://sub.example/ok", "OK")
    entry = [{
        "index": 0, "name": "DE#1", "supported": True,
        "server": "203.0.113.60", "port": 443,
    }]

    def run_ok(_tool, _args, timeout=None):
        return completed(stdout=json.dumps(entry))

    import app.vpn.activation as activation

    monkeypatch.setattr(
        activation, "activate_server",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("act fail")),
    )
    stats = vr.refresh_subscription(sid2, run_ok)
    assert stats["auto_activate_error"] == "act fail"
    assert stats["active"] is None

    # Ошибка автоактивации не мешает при наличии active
    servers, sources = vr._load()
    servers["vless:203.0.113.60:443"]["state"] = "active"
    vr._save(servers, sources)
    stats2 = vr.refresh_subscription(sid2, run_ok)
    assert stats2["active"] == "vless:203.0.113.60:443"


def test_subscription_title_edges(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    assert vr._subscription_title("file:///x", lambda *_a, **_kw: completed()) == ""

    def boom(*_a, **_kw):
        raise RuntimeError("exec fail")

    assert vr._subscription_title("https://sub.example/t", boom) == ""
    assert vr._subscription_title(
        "https://sub.example/t",
        lambda *_a, **_kw: completed(returncode=1),
    ) == ""
    assert vr._subscription_title(
        "https://sub.example/t",
        lambda *_a, **_kw: completed(stdout="Profile-Title: base64:a\n"),
    ) == ""
    assert vr._subscription_title(
        "https://sub.example/t",
        lambda *_a, **_kw: completed(
            stdout="Profile-Title: base64:R2VvZGVtYU5ldHdvcms=\r\n",
        ),
    ) == "GeodemaNetwork"
    assert vr._subscription_title(
        "https://sub.example/t",
        lambda *_a, **_kw: completed(stdout="X-Test: 1\n"),
    ) == ""
    assert vr._subscription_title(
        "https://sub.example/t",
        lambda *_a, **_kw: completed(stdout="Profile-Title: subscription\n"),
    ) == ""
