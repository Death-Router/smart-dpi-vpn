"""Дополнительное покрытие VPN-storage и scheduler: ветки ошибок и метаданных."""
from __future__ import annotations

import sqlite3
import time

import pytest

from app import vpn_registry as vr
from app.vpn import scheduler as sched
from app.vpn import storage as vs


def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    return tmp_path


def test_storage_helper_edges(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    assert vs._as_int("bad", 7) == 7
    assert vs._as_float("bad", 1.5) == 1.5
    vs._unlink_quiet(None)
    assert vs._vless_off_flag() is False

    vless = tmp_path / "var/lib/smart-dpi-vpn/vless"
    vless.mkdir(parents=True)
    (vless / "active").write_text("off\n", encoding="utf-8")
    assert vs._vless_off_flag() is True

    import app.vpn_settings as vpn_settings

    monkeypatch.setattr(vpn_settings, "load_settings", lambda: {"t_none": None,
                                                               "t_float": "2.5"})
    assert vs._tunable("t_none", 5) == 5
    assert vs._tunable("t_float", 1.0) == 2.5
    monkeypatch.setattr(
        vpn_settings, "load_settings",
        lambda: (_ for _ in ()).throw(RuntimeError("settings broken")),
    )
    assert vs._tunable("t_none", 5) == 5

    refs = vs._norm_refs({"refs": {"s1": {"index": "bad", "name": "n"},
                                   "s2": {"index": 3}}})
    assert refs["s1"] == {"name": "n"} and refs["s2"] == {"index": 3}
    vals = vs._server_values({"id": "x", "port": "bad"}, 0)
    assert vals[2] == 0


def test_storage_db_edges(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    conn = vs._db_connect()
    try:
        # не-dict записи тихо пропускаются
        vs._write_db(conn, {"bad": 123, "ok": {"id": "ok", "host": "h"}},
                     {"bad": 456, "ok": {"id": "ok", "kind": "subscription"}})
        # невалидный JSON в nightly state -> {}
        vs._write_nightly_state({"a": 1})
        conn.execute(
            "UPDATE app_state SET value = ? WHERE key = ?",
            ("{bad json", vs._NIGHTLY_STATE_KEY),
        )
        conn.commit()
        assert vs._read_nightly_state() == {}

        # невалидный JSON app_state -> None
        from app import storage
        storage.set_state(conn, "bad_state", "{not json")
        conn.commit()
        assert vs._read_app_state_json("bad_state") is None
    finally:
        conn.close()

    monkeypatch.setattr(
        vs.storage, "get_state",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("db broken")),
    )
    assert vs._read_app_state_json("bad_state") is None

    class FakeConn:
        def execute(self, *_a, **_kw):
            raise sqlite3.OperationalError("fake fail")

    with pytest.raises(RuntimeError, match="VPN"):
        vs._write_db(FakeConn(), {}, {})
    with pytest.raises(RuntimeError, match="tombstone"):
        vs._write_deleted_db(FakeConn(), {})

    conn = vs._db_connect()
    try:
        with monkeypatch.context() as m:
            m.setattr(vs, "_read_db",
                      lambda _c: (_ for _ in ()).throw(RuntimeError("boom")))
            with pytest.raises(RuntimeError, match="boom"):
                vs._write_db(conn, {}, {})
        with pytest.raises(ValueError):
            vs._write_deleted_db(conn, {"r1": {"deleted_at": "bad"}})
        # не-dict значение tombstone пропускается
        vs._write_deleted_db(conn, {"r1": 123,
                                    "r2": {"sources": ["s", 5], "deleted_at": 1}})
        deleted = vs._read_deleted_db(conn)
        assert "r1" not in deleted and deleted["r2"]["sources"] == ["s"]
    finally:
        conn.close()


def test_storage_legacy_files_and_content_paths(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    vpn = tmp_path / "var/lib/smart-dpi-vpn/vpn"
    vpn.mkdir(parents=True)
    assert vs._read_legacy_registry_files() == ({}, {}, None)

    # fallback на servers.json/sources.json и разбор deleted.json
    (vpn / "servers.json").write_text(
        '{"servers": {"srv-1": {"id": "srv-1", "host": "h"}}}', encoding="utf-8",
    )
    (vpn / "sources.json").write_text(
        '{"sources": {"src-1": {"id": "src-1", "kind": "subscription"}}}',
        encoding="utf-8",
    )
    (vpn / "deleted.json").write_text(
        '{"deleted": {"bad": 5, "d1": {"sources": ["s1", 7], "deleted_at": "x"}}}',
        encoding="utf-8",
    )
    servers, sources, deleted = vs._read_legacy_registry_files()
    assert set(servers) == {"srv-1"} and set(sources) == {"src-1"}
    assert deleted == {"d1": {"sources": ["s1"], "deleted_at": 0}}

    assert vs._is_xray_placeholder_registry({}, {}) is False
    assert vs._is_xray_placeholder_registry(
        {"a": {}}, {"s": {"label": "XRAY подписка"}},
    ) is True
    assert vs._is_xray_placeholder_registry(
        {"a": {}}, {"s": {"label": "Geodema"}},
    ) is False

    # _archive_legacy_registry_files глотает OSError
    (vpn / "registry.json").write_text("{}", encoding="utf-8")
    with monkeypatch.context() as m:
        m.setattr(vs.Path, "replace",
                  lambda *_a, **_kw: (_ for _ in ()).throw(OSError("ro")))
        vs._archive_legacy_registry_files()
    assert (vpn / "registry.json").is_file()

    # _source_content_path: битые/недопустимые URL и конфиги
    with monkeypatch.context() as m:
        m.setattr(vs, "urlparse",
                  lambda _u: (_ for _ in ()).throw(ValueError("bad url")))
        assert vs._source_content_path({
            "kind": "subscription",
            "url": "file:///var/lib/smart-dpi-vpn/vpn/subscriptions/a.yaml",
        }) is None
    for url in (
        "file://remote/var/lib/smart-dpi-vpn/vpn/subscriptions/a.yaml",
        "file:///tmp/a.yaml",
        "file:///var/lib/smart-dpi-vpn/vpn/subscriptions/",
        "file:///var/lib/smart-dpi-vpn/vpn/subscriptions/a.txt",
        "https://example.com/a.yaml",
    ):
        assert vs._source_content_path({"kind": "subscription", "url": url}) is None
    assert vs._source_content_path(
        {"kind": "awg_config", "config_file": "../x.conf"},
    ) is None
    assert vs._source_content_path(
        {"kind": "awg_config", "config_file": "/abs.conf"},
    ) is None
    assert vs._source_content_path({"kind": "manual_link"}) is None
    vs._materialize_source_content({"kind": "manual_link"}, "x")  # path None

    # materialize_source_contents: запись без источника пропускается
    conn = vs._db_connect()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO vpn_source_contents"
            "(source_id, content, content_hash, updated_at) VALUES (?, ?, ?, ?)",
            ("ghost", "x", "h", "now"),
        )
        conn.commit()
    finally:
        conn.close()
    assert vs.materialize_source_contents() == {"source_contents": 0}


def test_storage_import_legacy_source_contents_edges(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    sub_dir = tmp_path / "var/lib/smart-dpi-vpn/vpn/subscriptions"
    sub_dir.mkdir(parents=True)
    (sub_dir / "empty.yaml").write_text("   \n", encoding="utf-8")
    (sub_dir / "bad.yaml").write_bytes(b"\xff\xfe\x00")
    (sub_dir / "ok.yaml").write_text("proxies:\n  - name: x\n", encoding="utf-8")
    base = "file:///var/lib/smart-dpi-vpn/vpn/subscriptions/"
    sources = {
        "bad-type": "not-a-dict",
        "sub-empty": {"kind": "subscription", "url": base + "empty.yaml"},
        "sub-bad": {"kind": "subscription", "url": base + "bad.yaml"},
        "awg-missing": {"kind": "awg_config", "config_file": "awg/missing.conf"},
        "manual": {"kind": "manual_link"},
        "sub-ok": {"kind": "subscription", "url": base + "ok.yaml"},
    }
    assert vs._import_legacy_source_contents(sources) == 1
    # повторный вызов ничего не импортирует
    assert vs._import_legacy_source_contents(sources) == 0
    assert "proxies:" in (sub_dir / "ok.yaml").read_text(encoding="utf-8")


def test_scheduler_edges(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    # due_sources: битое auto_refresh_hours -> 0
    assert sched.due_sources(now=1_800_000_000) == []
    vs._save({}, {"s": {"id": "s", "kind": "subscription", "url": "https://x",
                        "auto_refresh_hours": "bad", "last_refresh": 0}})
    assert sched.due_sources(now=1_800_000_000) == []

    # _init_nightly_state до nightly_hour -> вчерашняя дата
    ts = time.mktime((2026, 12, 30, 1, 30, 0, 0, 0, -1))
    monkeypatch.setattr(sched, "_now", lambda _now=None: int(ts))
    monkeypatch.setattr(sched, "_tunable",
                        lambda key, default=None: 4 if key == "nightly_hour" else default)
    sched._init_nightly_state()
    state = vs._read_nightly_state()
    assert state["date"] == time.strftime("%Y-%m-%d", time.localtime(ts - 86400))

    # nightly_due: дата вчера, но last_run < 6ч назад
    vs._write_nightly_state({
        "date": time.strftime("%Y-%m-%d", time.localtime(ts - 86400)),
        "last_run": int(ts) - 3600,
    })
    assert sched.nightly_due(ts) is False

    # run_nightly_maintenance: ошибки refresh/prune/ping/extra
    monkeypatch.setattr(vr, "refresh_subscription",
                        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("r")))
    monkeypatch.setattr(vr, "prune",
                        lambda **_kw: (_ for _ in ()).throw(RuntimeError("p")))
    monkeypatch.setattr(vr, "ping_servers",
                        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("ping")))
    st = sched.run_nightly_maintenance(
        object(), now=ts + 100,
        extra=lambda: (_ for _ in ()).throw(RuntimeError("extra-fail")),
    )
    assert st["refresh_errors"]["s"] == "r"
    assert st["pruned"] == 0
    assert st["ping"] == {"error": "ping"}
    assert st["upgrades"] == {"error": "extra-fail"}

    # auto_refresh_loop с nightly_extra и ошибкой nightly_if_due/due_sources
    class FakeStop:
        def __init__(self) -> None:
            self.waits = 0

        def is_set(self) -> bool:
            return self.waits >= 3

        def wait(self, _timeout) -> bool:
            self.waits += 1
            return False

    monkeypatch.setattr(vr, "nightly_if_due",
                        lambda run_host, now=None, extra=None: {"ok": 1})
    sched.auto_refresh_loop(object(), FakeStop(), 0.0, 1.0,
                            nightly_extra=lambda: {"x": 1})

    monkeypatch.setattr(vr, "nightly_if_due",
                        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("n")))
    monkeypatch.setattr(vr, "due_sources",
                        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("d")))
    sched.auto_refresh_loop(object(), FakeStop(), 0.0, 1.0)

    # start_auto_refresh: отключён и уже запущен
    monkeypatch.setenv("VPN_REGISTRY_AUTOREFRESH", "0")
    sched.start_auto_refresh(object())

    class Alive:
        def is_alive(self) -> bool:
            return True

    monkeypatch.setenv("VPN_REGISTRY_AUTOREFRESH", "1")
    monkeypatch.setattr(sched, "_AUTO_THREAD", Alive())
    sched.start_auto_refresh(object())
