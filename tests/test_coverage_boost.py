"""Дополнительные тесты ветвей для поднятия покрытия до 92%+."""
from __future__ import annotations

import io
import json
import subprocess
import types
import zipfile
from datetime import datetime as real_datetime
from pathlib import Path

import pytest


def test_auth_persisted_and_sync_error_branches(tmp_path, monkeypatch):
    from app import auth

    data_root = tmp_path / "data"
    managed = data_root / "managed"
    managed.mkdir(parents=True)
    auth_file = managed / "auth.json"

    auth_file.write_text("{bad json", encoding="utf-8")
    with pytest.raises(auth.AuthConfigError):
        auth.read_persisted_password(data_root)

    auth_file.write_text("[]", encoding="utf-8")
    assert auth.read_persisted_password(data_root) is None
    auth_file.write_text('{"user": "admin"}', encoding="utf-8")
    assert auth.read_persisted_password(data_root, "admin") is None

    install = tmp_path / "install"
    (install / "secrets").mkdir(parents=True)
    env = install / ".env"
    env.write_text("WEB_PASSWORD='old'\n", encoding="utf-8")
    real_atomic = auth.atomic_write_bytes

    def fail_secret(path, data, mode=0o600):
        if path.name == "web_password":
            raise OSError("secret ro")
        return real_atomic(path, data, mode=mode)

    monkeypatch.setattr(auth, "atomic_write_bytes", fail_secret)
    auth._sync_host_env(env, "newpass1")
    assert "WEB_PASSWORD=''" in env.read_text(encoding="utf-8")

    env.write_text("WEB_PASSWORD='old'\n", encoding="utf-8")
    monkeypatch.setattr(
        auth, "_write_env_file",
        lambda *a, **k: (_ for _ in ()).throw(OSError("env ro")),
    )
    auth._sync_host_env(env, "newpass2")


def test_vpn_common_materialize_storage_and_hostfs(tmp_path, monkeypatch):
    from app import (
        hostfs,
        materialize,
        storage,
        vpn_lists,
        vpn_registry,
        vpn_settings,
    )
    from app.vpn import common

    monkeypatch.setattr(
        common.posixpath, "normpath",
        lambda path: "/var/lib/amnezia/vpn/subscriptions/../a.yaml",
    )
    with pytest.raises(ValueError, match="недопустимый путь"):
        common._validate_subscription_url(
            "file:///var/lib/amnezia/vpn/subscriptions/../a.yaml"
        )
    monkeypatch.setattr(common.posixpath, "normpath", __import__("posixpath").normpath)
    assert common._as_int("bad", 7) == 7
    assert common._as_int("3") == 3
    assert common._as_float("bad", 1.5) == 1.5
    assert common._as_float("2.5") == 2.5

    monkeypatch.setattr(
        vpn_settings, "materialize",
        lambda: (_ for _ in ()).throw(RuntimeError("settings fail")),
    )
    monkeypatch.setattr(vpn_lists, "materialize", lambda: {"ok": 1})
    monkeypatch.setattr(
        vpn_registry, "materialize_source_contents", lambda: {"ok": 2}
    )
    result = materialize.materialize_vpn_host_files()
    assert result["errors"] == {"vpn_settings": "settings fail"}
    assert result["vpn_lists"] == {"ok": 1}
    with pytest.raises(RuntimeError, match="vpn_settings"):
        materialize.materialize_vpn_host_files(strict=True)

    monkeypatch.setenv("TEST_EXPLICIT", "/tmp/explicit.sqlite3")
    assert storage.db_path(explicit_env="TEST_EXPLICIT") == Path(
        "/tmp/explicit.sqlite3"
    )
    monkeypatch.setenv("TEST_PREFIX", "/host")
    assert storage.db_path("TEST_PREFIX") == Path(
        "/host/var/lib/zapret2/zapret2.sqlite3"
    )
    monkeypatch.delenv("TEST_PREFIX")
    monkeypatch.setenv("VPN_HOST_PREFIX", "/prefix/")
    assert storage.host_prefix("NO_SUCH_PREFIX") == Path("/prefix")

    class FakeConn:
        closed = False

        def close(self):
            self.closed = True

    fake_conn = FakeConn()
    monkeypatch.setattr(storage.db, "connect", lambda path: fake_conn)
    monkeypatch.setattr(
        storage.db, "ensure_tables",
        lambda conn, tables: (_ for _ in ()).throw(RuntimeError("schema")),
    )
    with pytest.raises(RuntimeError, match="schema"):
        storage.connect("x.sqlite3", tables=("t",))
    assert fake_conn.closed

    import app.context as context_mod

    monkeypatch.setattr(
        context_mod, "get_context",
        lambda: (_ for _ in ()).throw(RuntimeError("no context")),
    )
    target = tmp_path / "hostfs" / "file.txt"
    hostfs.write_file(target, b"data\n")
    assert target.read_text(encoding="utf-8") == "data\n"
    directory = tmp_path / "hostfs" / "dir"
    directory.mkdir()
    hostfs.delete_file(directory)
    assert directory.exists()


def test_presets_assets_validation_and_errors(tmp_path, monkeypatch):
    from app import presets as p
    from app import presets_assets as pa
    from app.strategies import StrategyError

    root = tmp_path / "data"
    (root / "lists").mkdir(parents=True)
    monkeypatch.setattr(p, "DATA_ROOT", root)

    for kind, rel in (
        ("bad", "x"),
        ("lists", ""),
        ("lists", "a\\b"),
        ("lists", "/abs"),
        ("lists", "../x"),
        ("lists", "C:/x"),
    ):
        with pytest.raises(p.PresetError):
            pa._safe_asset_target(kind, rel)

    assert pa._split_ref("$VAR", "lists") is None
    assert pa._split_ref(".", "lists") is None
    assert pa._split_ref("lists/", "lists") is None
    assert pa._split_ref("files/", "lists") is None
    assert pa._split_ref("/abs.txt", "lists") is None
    assert pa._split_ref("noext", "lists") is None
    assert pa._split_ref("whatever", "unknown") is None
    assert pa._split_ref("dir/windivert.filter/x", "lists") == (
        "windivert", "x"
    )

    existing = tmp_path / "lists" / "raw.txt"
    existing.parent.mkdir()
    existing.write_text("x\n", encoding="utf-8")
    assert pa.check_assets(f"--hostlist={existing}") == []
    optional = pa.check_assets(
        "--hostlist-auto=lists/auto.txt --wf-raw-part=@my.filter"
    )
    assert optional == []
    details = pa.asset_details("--wf-raw-part=@my.filter")
    assert any(d["kind"] == "windivert" for d in details)
    bad_details = pa.asset_details("--hostlist=lists/../evil.txt")
    assert bad_details and bad_details[0]["exists"] is False

    with monkeypatch.context() as mp:
        mp.setattr(
            pa, "parse_strategy_options",
            lambda text: (_ for _ in ()).throw(StrategyError("bad")),
        )
        assert pa._count_strategies("a --new b --new") == 3

    with pytest.raises(p.PresetError, match="слишком"):
        pa.convert_preset(b"x" * (p.MAX_PRESET_BYTES + 1), "x")
    with pytest.raises(p.PresetError, match="нулевые"):
        pa.convert_preset(b"a\x00b", "x")
    with pytest.raises(p.PresetError, match="UTF-8"):
        pa.convert_preset(b"\xff", "x")
    with pytest.raises(p.PresetError, match="пуст"):
        pa.convert_preset(b"\xef\xbb\xbf", "x")

    converter = tmp_path / "converter.sh"
    converter.write_text("#!/bin/sh\n", encoding="utf-8")
    with monkeypatch.context() as mp:
        mp.setattr(p, "CONVERTER", tmp_path / "missing.sh")
        with pytest.raises(p.PresetError, match="Конвертер"):
            pa.convert_preset(b"valid", "x")
    with monkeypatch.context() as mp:
        mp.setattr(p, "CONVERTER", converter)
        mp.setattr(
            pa.subprocess, "run",
            lambda *a, **k: (_ for _ in ()).throw(
                subprocess.TimeoutExpired("x", 60)
            ),
        )
        with pytest.raises(p.PresetError, match="."):
            pa.convert_preset(b"valid", "x")
    with monkeypatch.context() as mp:
        mp.setattr(p, "CONVERTER", converter)
        mp.setattr(
            pa.subprocess, "run",
            lambda *a, **k: (_ for _ in ()).throw(OSError("no exec")),
        )
        with pytest.raises(p.PresetError, match="."):
            pa.convert_preset(b"valid", "x")
    with monkeypatch.context() as mp:
        mp.setattr(p, "CONVERTER", converter)
        mp.setattr(
            pa.subprocess, "run",
            lambda *a, **k: types.SimpleNamespace(
                returncode=2, stdout="", stderr="err"
            ),
        )
        with pytest.raises(p.PresetError, match="."):
            pa.convert_preset(b"valid", "x")
    with monkeypatch.context() as mp:
        mp.setattr(p, "CONVERTER", converter)
        mp.setattr(
            pa.subprocess, "run",
            lambda *a, **k: types.SimpleNamespace(
                returncode=0, stdout="bad", stderr=""
            ),
        )
        mp.setattr(
            pa, "parse_strategy_options",
            lambda text: (_ for _ in ()).throw(StrategyError("bad")),
        )
        with pytest.raises(p.PresetError, match="."):
            pa.convert_preset(b"valid", "x")
    with monkeypatch.context() as mp:
        mp.setattr(p, "CONVERTER", converter)
        mp.setattr(
            pa.subprocess, "run",
            lambda *a, **k: types.SimpleNamespace(
                returncode=0, stdout="x", stderr=""
            ),
        )
        mp.setattr(
            pa, "parse_strategy_options",
            lambda text: types.SimpleNamespace(
                global_lines=[], strategies=[]
            ),
        )
        with pytest.raises(p.PresetError, match="."):
            pa.convert_preset(b"valid", "x")

    assert pa._zip_parts("a/b.txt") == ["a", "b.txt"]
    with pytest.raises(p.PresetError):
        pa._zip_parts("../evil")
    with pytest.raises(p.PresetError, match="Windows"):
        pa._zip_parts("C:/evil")

    def make_zip(entries):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for name, data, attr in entries:
                info = zipfile.ZipInfo(name)
                info.external_attr = attr
                zf.writestr(info, data)
        return buf.getvalue()

    content_dir = make_zip([("dir/", b"", 0o040755 << 16)])
    assert pa._read_zip_files(content_dir) == {}
    with monkeypatch.context() as mp:
        mp.setattr(p, "MAX_ZIP_FILES", 1)
        two = make_zip([("a.txt", b"a", 0), ("b.txt", b"b", 0)])
        with pytest.raises(p.PresetError, match="ZIP"):
            pa._read_zip_files(two)
    symlink_zip = make_zip([("link", b"target", 0o120000 << 16)])
    with pytest.raises(p.PresetError, match="Симлинки"):
        pa._read_zip_files(symlink_zip)
    assert pa._read_zip(make_zip([("presets/A.txt", b"--name=a\n", 0)]))[0] == {
        "A.txt": "--name=a\n"
    }
    assert pa._unique_name("a", {"a", "a-2"}) == "a-3"
    assert pa._parse_version_date("not-a-date") is None
    assert pa._parse_version_numbers("no digits") is None
    assert pa._version_newer({"builtin": "1"}, {}) is None

    dup = "--hostlist=lists/a.txt --hostlist=lists/a.txt\n"
    assert len(pa.asset_refs(dup)) == 1
    target = p.DATA_ROOT / "lists" / "a.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.mkdir()
    rewritten = pa._rewrite_against_existing(
        "--hostlist=lists/a.txt\n", {("lists", "a.txt"): b"new"}
    )
    assert rewritten is not None and "_presets/" in rewritten
    missing_asset = pa._rewrite_against_existing(
        "--hostlist=lists/new.txt\n", {("lists", "new.txt"): b"new"}
    )
    assert missing_asset is not None
    wind = "--wf-raw-part=@my.filter\n"
    assert pa._rewrite_against_existing(wind, {}) == wind


def test_presets_misc_error_and_cache_branches(tmp_path, monkeypatch):
    from app import presets

    data = tmp_path / "data"
    for sub in ("presets", "managed", "managed/trash"):
        (data / sub).mkdir(parents=True)
    monkeypatch.setattr(presets, "DATA_ROOT", data)
    monkeypatch.setattr(presets, "PRESETS_DIR", data / "presets")
    monkeypatch.setattr(presets, "MANAGED_DIR", data / "managed")
    monkeypatch.setattr(presets, "TRASH_DIR", data / "managed" / "trash")
    monkeypatch.setattr(presets, "STATE_FILE", data / "managed" / "state.json")
    presets._LAYOUT_READY.clear()
    presets._PRESET_LIST_CACHE.clear()

    assert presets.normalize_set("") == presets.LOCAL_SET
    with pytest.raises(presets.PresetError):
        presets.normalize_set("bad set")

    with monkeypatch.context() as mp:
        mp.setattr(
            presets, "atomic_write_bytes",
            lambda *a, **k: (_ for _ in ()).throw(OSError("disk")),
        )
        with pytest.raises(presets.PresetError, match="записать"):
            presets._atomic_write_bytes(data / "x", b"x")

    with monkeypatch.context() as mp:
        mp.setattr(
            presets, "_atomic_write_json",
            lambda *a, **k: (_ for _ in ()).throw(presets.PresetError("meta")),
        )
        presets._write_meta("x", {"a": 1})

    # ensure_layout: scandir error and flat migration edge cases
    with monkeypatch.context() as mp:
        mp.setattr(
            presets.os, "scandir",
            lambda *a, **k: (_ for _ in ()).throw(OSError("scan")),
        )
        presets.ensure_layout()

    presets_dir = data / "presets"
    (presets_dir / "bad name!.txt").write_text("x\n", encoding="utf-8")
    (presets_dir / "Good.txt").write_text("--name=g\n", encoding="utf-8")
    local = presets_dir / "local"
    local.mkdir(parents=True, exist_ok=True)
    (local / "Good.txt").write_text("--name=existing\n", encoding="utf-8")
    (presets_dir / "Other.txt").write_text("--name=o\n", encoding="utf-8")
    (presets_dir / "bad name!.json").write_text("{}", encoding="utf-8")
    (presets_dir / "Other.json").write_text(
        json.dumps({"origin": "local"}), encoding="utf-8"
    )
    presets.STATE_FILE.write_text(json.dumps({"active": "Other"}), encoding="utf-8")
    presets._LAYOUT_READY.clear()
    presets.ensure_layout()
    assert (local / "Other.txt").is_file()
    assert not (presets_dir / "Good.txt").exists()
    assert presets.get_active() == "local/Other"

    # list_sets skip file entries
    (presets_dir / "not-a-dir").write_text("x", encoding="utf-8")
    sets = {s["id"]: s["count"] for s in presets.list_sets()}
    assert sets["local"] >= 1

    # get_active fallback for unknown name
    presets.set_active("NoSuch")
    assert presets.get_active() == "local/NoSuch"

    # list_presets filtered and read-error branch
    presets.save_preset("P1", "--name=p1\n")
    items = presets.list_presets("local")
    assert any(i["name"] == "P1" for i in items)
    (local / "Broken.txt").write_bytes(b"\xff\xfe")
    (local / "subdir").mkdir(exist_ok=True)
    items2 = presets.list_presets("local")
    assert not any(i["name"] == "Broken" for i in items2)

    # invalid asset target in list_presets
    (local / "BadAsset.txt").write_text(
        "--hostlist=lists/../evil.txt\n", encoding="utf-8"
    )
    items3 = presets.list_presets("local")
    bad = next(i for i in items3 if i["name"] == "BadAsset")
    assert bad["missing"] == ["lists/../evil.txt"]

    # delete collision suffix and meta unlink error
    class FixedDateTime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return real_datetime(2026, 1, 1, 0, 0, 0)

    monkeypatch.setattr(presets, "datetime", FixedDateTime)
    presets.save_preset("Dup", "--name=d\n")
    presets._write_meta("Dup", {"x": 1})
    (presets.TRASH_DIR / "20260101-000000-local@Dup.txt").write_text(
        "old\n", encoding="utf-8"
    )
    original_unlink = Path.unlink

    def fail_meta_unlink(self, *args, **kwargs):
        if self.name == "Dup.json" and self.parent == local:
            raise OSError("meta busy")
        return original_unlink(self, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "unlink", fail_meta_unlink)
        presets.delete_preset("Dup")
    assert any(p.name.startswith("20260101-000000-1-local@Dup") for p in presets.TRASH_DIR.iterdir())


def test_split_settings_helpers_and_backup_errors(tmp_path, monkeypatch):
    from app import split as split_mod

    with pytest.raises(ValueError, match="SPLIT_CHECK_TIMEOUT"):
        monkeypatch.setenv("SPLIT_CHECK_TIMEOUT", "bad")
        split_mod.Settings.from_env()
    monkeypatch.setenv("SPLIT_CHECK_TIMEOUT", "0")
    with pytest.raises(ValueError, match="> 0"):
        split_mod.Settings.from_env()
    monkeypatch.delenv("SPLIT_CHECK_TIMEOUT")

    with pytest.raises(split_mod.SplitError):
        split_mod._require_text(123, 10, "x")
    with pytest.raises(split_mod.SplitError, match="Слишком"):
        split_mod._require_text("123456", 3, "x")

    smart = tmp_path / "smart"
    (smart / "routed").mkdir(parents=True)
    (smart / "routed" / "subdir").mkdir()
    (smart / "routed" / "a.ips").write_text("x", encoding="utf-8")
    (smart / "routed" / "a.bare").write_text("x", encoding="utf-8")
    settings = split_mod.Settings(
        hopeless_path=tmp_path / "hopeless.txt",
        state_dir=tmp_path,
        sysfs_dir=tmp_path,
        smart_dir=smart,
        install_sh="/bin/true",
        iface="awg0",
        check_timeout=5.0,
    )
    monitor = split_mod.SplitMonitor(lambda *a, **k: None, settings)
    tspu = monitor._tspu()
    assert any(item["name"] == "a" and item["bare"] for item in tspu["routed"])

    path = tmp_path / "hopeless.txt"
    path.write_text("old.example\n", encoding="utf-8")

    class FixedDateTime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return real_datetime(2026, 1, 1, 0, 0, 0)

    monkeypatch.setattr(split_mod, "datetime", FixedDateTime)
    (tmp_path / "hopeless.txt.bak.20260101-000000").write_text("a\n", encoding="utf-8")
    split_mod._backup_and_write(path, "new.example\n")
    assert (tmp_path / "hopeless.txt.bak.20260101-000000-1").exists()

    with monkeypatch.context() as mp:
        mp.setattr(
            split_mod.shutil, "copy2",
            lambda *a, **k: (_ for _ in ()).throw(OSError("copy")),
        )
        with pytest.raises(split_mod.SplitError, match="бэкап"):
            split_mod._backup_and_write(path, "new2.example\n")

    import app.fsutil as fsutil

    with monkeypatch.context() as mp:
        mp.setattr(
            fsutil, "atomic_write_bytes",
            lambda *a, **k: (_ for _ in ()).throw(OSError("write")),
        )
        monkeypatch.setattr(split_mod, "_prune_backups", lambda *a, **k: None)
        with pytest.raises(split_mod.SplitError, match="записать"):
            split_mod._backup_and_write(path, "new3.example\n")

    with monkeypatch.context() as mp:
        mp.setattr(
            Path, "glob",
            lambda self, pattern: (_ for _ in ()).throw(OSError("glob")),
        )
        split_mod._prune_backups(path, keep=0)
    with monkeypatch.context() as mp:
        mp.setattr(
            Path, "unlink",
            lambda self, *a, **k: (_ for _ in ()).throw(OSError("unlink")),
        )
        split_mod._prune_backups(path, keep=0)


def test_vpn_lists_error_branches(tmp_path, monkeypatch):
    import sqlite3

    from app import storage as storage_mod
    from app import vpn_lists as vl

    vpn = tmp_path / "var/lib/amnezia/vpn"
    vpn.mkdir(parents=True)
    monkeypatch.setenv("VPN_LISTS_PREFIX", str(tmp_path))
    monkeypatch.setenv("VPN_LISTS_DB_PATH", str(tmp_path / "zapret2.sqlite3"))
    storage_mod.connect(Path(tmp_path / "zapret2.sqlite3"), tables=("app_state", "vpn_manual_lists")).close()

    with monkeypatch.context() as mp:
        mp.setattr(
            storage_mod, "connect",
            lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("db")),
        )
        with pytest.raises(RuntimeError, match="ручных списков VPN"):
            vl._db_connect()

    assert vl._read_lines(tmp_path / "missing.txt") == []
    (vpn / "state.json").write_text("{bad", encoding="utf-8")
    assert vl._read_state()["learned"] == {}
    (vpn / "state.json").write_text("[]", encoding="utf-8")
    assert vl._read_state()["learned"] == {}
    (vpn / "state.json").write_text(
        json.dumps({"learned": 1, "hopeless": {"x": "bad"}}), encoding="utf-8"
    )
    state = vl._read_state()
    assert state["learned"] == {}
    data = vl.load_lists(now=100)
    assert data["hopeless"][0]["expires_in"] == 0

    vl.save_manual(".\nexample.com\n", "")
    assert "example.com" in (vpn / "manual-domains.txt").read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="200"):
        vl.save_manual("\n".join(f"d{i}.example" for i in range(201)), "")

    class FakeConn:
        def __init__(self, exc):
            self.exc = exc
            self.closed = False

        def execute(self, sql, params=()):
            if sql.startswith("INSERT") or sql.startswith("SELECT"):
                if self.exc == sqlite3.OperationalError and sql.startswith("INSERT"):
                    raise sqlite3.OperationalError("db")
                if isinstance(self.exc, RuntimeError):
                    raise self.exc
            return types.SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])

        def close(self):
            self.closed = True

    with monkeypatch.context() as mp:
        fake = FakeConn(RuntimeError("boom"))
        mp.setattr(vl, "_db_connect", lambda: fake)
        with pytest.raises(RuntimeError, match="boom"):
            vl.save_manual("example.com\n", "")
    with monkeypatch.context() as mp:
        fake = FakeConn(sqlite3.OperationalError)
        mp.setattr(vl, "_db_connect", lambda: fake)
        with pytest.raises(RuntimeError, match="сохранить ручные списки VPN"):
            vl.save_manual("example.com\n", "")

    try:
        import fcntl
    except ImportError:
        fcntl = None
    if fcntl is not None:
        lock_path = vpn / "state.json.lock"
        with open(lock_path, "a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                with pytest.raises(TimeoutError, match="state.json"):
                    with vl._state_flock(timeout=0.05):
                        pass
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def test_vpn_settings_error_branches(tmp_path, monkeypatch):
    import sqlite3

    from app import vpn_settings as vs

    monkeypatch.setenv("VPN_SETTINGS_PREFIX", str(tmp_path))
    monkeypatch.setenv("VPN_SETTINGS_DB_PATH", str(tmp_path / "zapret2.sqlite3"))
    vs.invalidate_cache()
    with monkeypatch.context() as mp:
        mp.setattr(
            vs.storage, "connect",
            lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("db")),
        )
        with pytest.raises(RuntimeError, match="настроек VPN"):
            vs._db_connect()

    with pytest.raises(ValueError, match="слишком длинное"):
        vs._validate_value("health_url", "https://" + "a" * 600)
    assert vs._validate_value("skip_suffixes", ["."]) == []

    db = vs._db_connect()
    try:
        db.execute(
            "INSERT INTO vpn_settings(key, value_json, updated_at) VALUES (?, ?, ?)",
            ("unknown_key", "null", "2026-01-01"),
        )
        db.execute(
            "INSERT INTO vpn_settings(key, value_json, updated_at) VALUES (?, ?, ?)",
            ("domain_ttl", "{bad", "2026-01-01"),
        )
        db.execute(
            "INSERT INTO vpn_settings(key, value_json, updated_at) VALUES (?, ?, ?)",
            ("fail_policy", '"bad"', "2026-01-01"),
        )
        db.commit()
        overrides = vs._read_db_overrides(db)
        assert "fail_policy" not in overrides
    finally:
        db.close()

    with monkeypatch.context() as mp:
        mp.setattr(
            vs, "_merged_from_db",
            lambda: (_ for _ in ()).throw(RuntimeError("broken")),
        )
        vs.invalidate_cache()
        assert vs.load_settings()["fail_policy"] == "closed"
    vs.invalidate_cache()

    class FakeConn:
        def __init__(self, exc):
            self.exc = exc
            self.closed = False

        def execute(self, sql, params=()):
            if sql.startswith("SELECT"):
                return []
            if sql.startswith("INSERT"):
                raise self.exc
            return types.SimpleNamespace()

        def close(self):
            self.closed = True

    with monkeypatch.context() as mp:
        fake = FakeConn(RuntimeError("boom"))
        mp.setattr(vs, "_db_connect", lambda: fake)
        with pytest.raises(RuntimeError, match="boom"):
            vs.save_settings({"fail_policy": "open"})
    with monkeypatch.context() as mp:
        fake = FakeConn(sqlite3.OperationalError("db"))
        mp.setattr(vs, "_db_connect", lambda: fake)
        with pytest.raises(RuntimeError, match="сохранить настройки VPN"):
            vs.save_settings({"fail_policy": "open"})


def test_activation_helpers_and_error_paths(tmp_path, monkeypatch):
    from app.vpn import activation as act

    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))

    # quiesce/resume exception and retry/sleep branches
    act._switch_quiesce(lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    monkeypatch.setattr(act.time, "sleep", lambda _s: None)
    probes = {"n": 0}

    def run_resume(tool, args, timeout=None):
        script = args[-1] if args else ""
        if "is-active" in script:
            probes["n"] += 1
            return types.SimpleNamespace(
                returncode=0,
                stdout="down\n" if probes["n"] == 1 else "up\n",
                stderr="",
            )
        if "retry-relay-nft.sh" in script:
            return types.SimpleNamespace(returncode=0, stdout="on\n", stderr="")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    result = act._switch_resume(run_resume)
    assert result == {"relay": True, "intercept": True}
    act._switch_resume(lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))

    assert act._fresh_ping({"ping": 10, "ping_at": True}, 100, 60) is None
    assert act._fresh_ping({"ping": 10, "ping_at": 1}, 100, 60) is None
    assert act._fresh_ping({"ping": 10, "ping_at": 90}, 100, 60) == 10

    monkeypatch.setattr(act, "_vless_off_flag", lambda: False)
    assert act._FAILOVER_LOCK.acquire(blocking=False)
    try:
        assert act.failover(lambda *a, **k: None)["ok"] is False
    finally:
        act._FAILOVER_LOCK.release()

    with monkeypatch.context() as mp:
        mp.setattr(act, "sync_active_from_xray", lambda **k: {"active": None})
        mp.setattr(act, "_load", lambda: ({}, {}))
        mp.setattr(act, "_switch_quiesce", lambda run_host: None)
        mp.setattr(act, "_switch_resume", lambda run_host: {})
        res = act.failover(lambda *a, **k: None)
        assert res["ok"] is False and "резервных серверов" in res["error"]

    with monkeypatch.context() as mp:
        servers = {
            "s1": {
                "id": "s1", "state": "reserve", "enabled": True,
                "missing_since": "2026", "refs": {}, "protocol": "vless",
            },
            "s2": {
                "id": "s2", "state": "reserve", "enabled": True,
                "missing_since": None, "refs": {"a": {}}, "protocol": "awg",
            },
        }
        mp.setattr(act, "sync_active_from_xray", lambda **k: {"active": None})
        mp.setattr(act, "_load", lambda: (servers, {}))
        mp.setattr(act, "_switch_quiesce", lambda run_host: None)
        mp.setattr(act, "_switch_resume", lambda run_host: {})
        res = act.failover(lambda *a, **k: None)
        assert res["ok"] is False

    with monkeypatch.context() as mp:
        server = {
            "id": "s3", "state": "reserve", "enabled": True,
            "missing_since": None, "refs": {"a": {}}, "protocol": "vless",
            "name": "S3",
        }
        mp.setattr(act, "sync_active_from_xray", lambda **k: {"active": None})
        mp.setattr(act, "_load", lambda: ({"s3": server}, {}))
        mp.setattr(act, "_switch_quiesce", lambda run_host: None)
        mp.setattr(act, "_switch_resume", lambda run_host: {})
        mp.setattr(
            act, "_activate_vless_raw",
            lambda sid, run_host: (_ for _ in ()).throw(RuntimeError("fail")),
        )
        res = act.failover(lambda *a, **k: None)
        assert res["ok"] is False and "fail" in res["error"]

    assert act._awg_endpoint("no endpoint") is None
    with pytest.raises(ValueError, match="Endpoint"):
        act.add_awg_config(
            "[Interface]\nPrivateKey=x\nAddress=1.1.1.1/32\n"
            "[Peer]\nPublicKey=y\nEndpoint=bad\n"
        )

    valid_conf = (
        "[Interface]\nPrivateKey=x\nAddress=1.1.1.1/32\n"
        "[Peer]\nPublicKey=y\nEndpoint=1.2.3.4:5555\n"
    )
    with monkeypatch.context() as mp:
        servers = {
            "awg:1.2.3.4:5555": {
                "id": "awg:1.2.3.4:5555", "protocol": "awg",
                "host": "1.2.3.4", "port": 5555, "state": "missing",
            }
        }
        saved = {}
        mp.setattr(act, "_load", lambda: (servers, {}))
        mp.setattr(act, "_save", lambda s, src: saved.update(servers=s))
        mp.setattr(act, "_store_source_content", lambda sid, text: None)
        sid = act.add_awg_config(valid_conf)
        assert sid.startswith("awg-")
        assert saved["servers"]["awg:1.2.3.4:5555"]["state"] == "reserve"

    # _activate_awg error branches
    with pytest.raises(ValueError, match="сервер не найден"):
        act._activate_awg("missing", lambda *a, **k: None)
    with monkeypatch.context() as mp:
        servers = {"s": {"id": "s", "refs": {}}}
        mp.setattr(act, "_load", lambda: (servers, {}))
        with pytest.raises(ValueError, match="AWG-источника"):
            act._activate_awg("s", lambda *a, **k: None)
    with monkeypatch.context() as mp:
        servers = {"s": {"id": "s", "refs": {"awg": {}}}}
        sources = {"awg": {"kind": "awg_config"}}
        mp.setattr(act, "_load", lambda: (servers, sources))
        mp.setattr(act, "_read_source_content", lambda sid: None)
        with pytest.raises(RuntimeError, match="не читается AWG"):
            act._activate_awg("s", lambda *a, **k: None)

    with monkeypatch.context() as mp:
        servers = {"s": {"id": "s", "refs": {"awg": {}}}}
        sources = {"awg": {"kind": "awg_config"}}
        mp.setattr(act, "_load", lambda: (servers, sources))
        mp.setattr(act, "_read_source_content", lambda sid: valid_conf)
        mp.setattr(act, "_prefix", lambda: tmp_path)
        mp.setattr(act, "_awg_runtime_text", lambda text: "runtime\n")
        mp.setattr(act, "_write_awg_runtime", lambda run_host, path, text: None)
        mp.setattr(act.hostfs, "write_file", lambda *a, **k: None)
        seen = {"n": 0}

        def run_awg(tool, args, timeout=None):
            seen["n"] += 1
            if seen["n"] == 1:
                return types.SimpleNamespace(returncode=1, stdout="", stderr="stop fail")
            if seen["n"] == 2:
                return types.SimpleNamespace(returncode=0, stdout="bad\n", stderr="")
            return types.SimpleNamespace(returncode=0, stdout="0\n", stderr="")

        with pytest.raises(RuntimeError, match="stop fail"):
            act._activate_awg("s", run_awg)
        # transport=awg success path then parse error and no handshake
        seen["n"] = 1

        def run_zero(tool, args, timeout=None):
            return types.SimpleNamespace(returncode=0, stdout="bad\n", stderr="")

        with monkeypatch.context() as mp2:
            mp2.setattr(act.time, "sleep", lambda _s: None)
            with pytest.raises(RuntimeError, match="handshake"):
                act._activate_awg("s", run_zero)

    # sync_active_from_xray: missing files and matching branches
    (tmp_path / "var/lib/amnezia/vpn").mkdir(parents=True)
    (tmp_path / "var/lib/amnezia/vless").mkdir(parents=True)
    with monkeypatch.context() as mp:
        mp.setattr(act, "migrate_from_xray", lambda now: {"migrated": False})
        mp.setattr(act, "_prefix", lambda: tmp_path)
        mp.setattr(act, "_load", lambda: ({}, {}))
        res = act.sync_active_from_xray(now=100)
        assert res["active"] is None
    (tmp_path / "var/lib/amnezia/vpn" / "transport").write_text(
        "vless\n", encoding="utf-8"
    )
    (tmp_path / "var/lib/amnezia/vless" / "active").write_text(
        "sub/Name\n", encoding="utf-8"
    )
    (tmp_path / "var/lib/amnezia/vless" / "active-meta.json").write_text(
        json.dumps({"server": "1.2.3.4", "port": 443}), encoding="utf-8"
    )
    with monkeypatch.context() as mp:
        mp.setattr(act, "migrate_from_xray", lambda now: {"migrated": False})
        mp.setattr(act, "_prefix", lambda: tmp_path)
        servers = {
            "bad_host": {
                "id": "bad_host", "name": "Name", "host": "5.6.7.8",
                "port": 443, "state": "reserve",
            },
            "bad_port": {
                "id": "bad_port", "name": "Other", "host": "1.2.3.4",
                "port": "bad", "state": "reserve",
            },
            "fallback": {
                "id": "fallback", "name": "Other", "host": "1.2.3.4",
                "port": 443, "state": "missing",
            },
        }
        mp.setattr(act, "_load", lambda: (servers, {}))
        mp.setattr(act, "mark_active", lambda sid: servers[sid].update(state="active"))
        res = act.sync_active_from_xray(now=100)
        assert res["active"] is None
    # fallback by host:port for existing non-missing record
    with monkeypatch.context() as mp:
        mp.setattr(act, "migrate_from_xray", lambda now: {"migrated": False})
        mp.setattr(act, "_prefix", lambda: tmp_path)
        servers = {
            "target": {
                "id": "target", "name": "Different", "host": "1.2.3.4",
                "port": 443, "state": "reserve",
            }
        }
        mp.setattr(act, "_load", lambda: (servers, {}))
        mp.setattr(act, "mark_active", lambda sid: servers[sid].update(state="active"))
        res = act.sync_active_from_xray(now=100)
        assert res["active"] == "target"
