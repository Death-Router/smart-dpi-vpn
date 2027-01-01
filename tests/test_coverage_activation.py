"""Дополнительные ветки VPN-активации (app/vpn/activation.py)."""
from __future__ import annotations

import json
import subprocess

import pytest

from app.vpn import activation as act


def completed(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def test_activate_server_errors_and_rollback(monkeypatch):
    monkeypatch.setattr(
        act, "sync_active_from_xray",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("sync fail")),
    )
    monkeypatch.setattr(act, "_load", lambda: ({}, {}))
    with pytest.raises(ValueError, match="сервер не найден"):
        act.activate_server("nope", lambda *a, **k: completed())

    servers = {
        "old": {"id": "old", "protocol": "awg", "state": "active"},
        "new": {"id": "new", "protocol": "vless", "state": "reserve"},
    }
    calls: list = []
    monkeypatch.setattr(act, "sync_active_from_xray", lambda *a, **k: {})
    monkeypatch.setattr(act, "_load", lambda: (servers, {}))
    monkeypatch.setattr(act, "_switch_quiesce", lambda run_host: None)
    monkeypatch.setattr(
        act, "_switch_resume",
        lambda run_host: calls.append("resume") or {"relay": True},
    )
    monkeypatch.setattr(
        act, "_activate_vless_raw",
        lambda sid, run_host: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    monkeypatch.setattr(
        act, "_activate_awg",
        lambda sid, run_host: calls.append(("awg", sid)) or {},
    )
    with pytest.raises(RuntimeError, match="boom"):
        act.activate_server("new", lambda *a, **k: None)
    assert ("awg", "old") in calls and "resume" in calls

    # предыдущий активный — vless
    servers["old"] = {"id": "old", "protocol": "vless", "state": "active"}
    restored: list = []

    def vless_side(sid, run_host):
        if sid == "new":
            raise RuntimeError("boom2")
        restored.append(sid)
        return {}

    calls.clear()
    monkeypatch.setattr(act, "_activate_vless_raw", vless_side)
    with pytest.raises(RuntimeError, match="boom2"):
        act.activate_server("new", lambda *a, **k: None)
    assert restored == ["old"] and "resume" in calls

    # ошибка восстановления предыдущего проглатывается
    monkeypatch.setattr(
        act, "_activate_vless_raw",
        lambda sid, run_host: (_ for _ in ()).throw(RuntimeError("all fail")),
    )
    with pytest.raises(RuntimeError, match="all fail"):
        act.activate_server("new", lambda *a, **k: None)


def test_deactivate_vpn_errors_and_active_write(monkeypatch):
    monkeypatch.setattr(act, "_load", lambda: ({}, {}))
    monkeypatch.setattr(act, "_save", lambda servers, sources: None)
    with pytest.raises(RuntimeError, match="restore fail"):
        act.deactivate_vpn(
            lambda *a, **k: completed(returncode=1, stderr="line\nrestore fail\n"),
        )
    with pytest.raises(RuntimeError, match="не удалось выключить"):
        act.deactivate_vpn(
            lambda *a, **k: completed(returncode=1),
        )

    monkeypatch.setattr(
        act, "_write_vless_active",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("write fail")),
    )
    assert act.deactivate_vpn(lambda *a, **k: completed()) == {
        "ok": True, "deactivated": True,
    }


def test_activate_vless_raw_branches(monkeypatch, tmp_path):
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    monkeypatch.setattr(act, "_load", lambda: ({}, {}))
    with pytest.raises(ValueError, match="сервер не найден"):
        act._activate_vless_raw("nope", lambda *a, **k: completed())

    rec = {"id": "srv", "refs": {}}
    monkeypatch.setattr(act, "_load", lambda: ({"srv": rec}, {}))
    with pytest.raises(ValueError, match="нет активного источника"):
        act._activate_vless_raw("srv", lambda *a, **k: completed())

    rec = {"id": "srv", "refs": {"sub": {}}}
    sources = {"sub": {"kind": "subscription", "url": "file:///x"}}
    monkeypatch.setattr(act, "_load", lambda: ({"srv": rec}, sources))
    with pytest.raises(ValueError, match="нет индекса"):
        act._activate_vless_raw("srv", lambda *a, **k: completed())

    rec = {"id": "srv", "refs": {"sub": {"index": 1}}}
    monkeypatch.setattr(
        act, "sync_active_from_xray",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("sync fail")),
    )
    marked: list = []
    monkeypatch.setattr(act, "mark_active", lambda sid: marked.append(sid))
    res = act._activate_vless_raw("srv", lambda *a, **k: completed("switched\n"))
    assert res["ok"] is True and res["active"] == "srv"
    assert res["message"] == "switched" and marked == ["srv"]

    # активным стал другой сервер -> fallback-сообщение
    monkeypatch.setattr(
        act, "sync_active_from_xray",
        lambda *a, **k: {"active": "other"},
    )
    res2 = act._activate_vless_raw("srv", lambda *a, **k: completed())
    assert res2["fallback"] is True and res2["active"] == "other"
    assert res2["requested"] == "srv" and "other" in res2["message"]


def test_failover_sync_error_and_sync_active_meta(monkeypatch, tmp_path):
    real_sync = act.sync_active_from_xray
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    monkeypatch.setattr(act, "_vless_off_flag", lambda: False)
    monkeypatch.setattr(
        act, "sync_active_from_xray",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("sync fail")),
    )
    monkeypatch.setattr(act, "_load", lambda: ({}, {}))
    res = act.failover(lambda *a, **k: None)
    assert res["ok"] is False

    vless = tmp_path / "var/lib/smart-dpi-vpn/vless"
    vless.mkdir(parents=True)
    (vless / "active").write_text("sub/NAME\n", encoding="utf-8")
    (vless / "active-meta.json").write_text(
        json.dumps({"server": "h", "port": 443}), encoding="utf-8",
    )
    servers = {
        "srv": {"id": "srv", "host": "h", "port": 80, "name": "NAME",
                "refs": {}, "state": "reserve"},
    }
    with monkeypatch.context() as m:
        m.setattr(act, "sync_active_from_xray", real_sync)
        m.setattr(act, "migrate_from_xray", lambda now=None: {"migrated": False})
        m.setattr(act, "_load", lambda: (servers, {}))
        synced = act.sync_active_from_xray(now=100)
    assert synced["active"] is None
