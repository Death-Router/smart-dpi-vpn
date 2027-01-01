"""Тесты SQLite-БД v4: справочники, компоненты стратегий, пресеты, списки."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from app import db, db_migrate, db_reference, db_store
from app.config_model import encode_assignment
from app.db_migrate import (
    _replace_asset_root,
    format_lua_call,
    materialize_working,
    parse_directive_line,
    render_working_nfqws2,
    split_lua_call,
)
from app.legacy_presets import migrate_presets
from app.strategies import Strategy, StrategySet, serialize_strategy_set


def test_reference_seed_complete():
    assert len(db_reference.NFQWS2_OPTIONS) == 64
    names = {opt["name"] for opt in db_reference.NFQWS2_OPTIONS}
    for required in (
        "filter-tcp", "filter-l7", "hostlist-auto", "lua-init",
        "lua-desync", "out-range", "in-range", "payload", "new", "name",
    ):
        assert required in names
    scopes = {opt["scope"] for opt in db_reference.NFQWS2_OPTIONS}
    assert scopes == {"global", "profile", "in_profile", "action", "structural", "config-file"}
    assert {w["name"] for w in db_reference.WINWS2_SOURCE_OPTIONS} == {
        "wf-tcp-out", "wf-udp-out", "wf-raw-part",
        "wf-tcp-in", "wf-udp-in", "wf-tcp-empty",
    }


def test_lua_call_escaped_colons_roundtrip():
    source = r"luaexec:code=a\:b:c:d=1:flag"
    func, params = split_lua_call(source)
    assert func == "luaexec"
    assert params == [("code", r"a\:b"), ("c", None), ("d", "1"), ("flag", None)]
    assert format_lua_call(func, params) == source


def test_replace_asset_root_is_idempotent():
    src = "/var/lib/zapret2"
    dst = "/var/lib/zapret2/current_strategy"
    value = "--hostlist=/var/lib/zapret2/lists/a.txt"
    once = _replace_asset_root(value, src, dst)
    assert once == "--hostlist=/var/lib/zapret2/current_strategy/lists/a.txt"
    assert _replace_asset_root(once, src, dst) == once
    assert _replace_asset_root(once, src, None) == once


def test_parse_directive_line():
    assert parse_directive_line("--filter-tcp=443,80") == ("filter-tcp", "443,80")
    assert parse_directive_line("  --skip  ") == ("skip", None)
    assert parse_directive_line("--name=hello world") == ("name", "hello world")
    assert parse_directive_line("--lua-init=foo=bar") == ("lua-init", "foo=bar")


def test_schema_tables_and_foreign_keys(tmp_path):
    conn = db.connect(tmp_path / "test.sqlite3")
    try:
        db.init_schema(conn)
        names = {
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        for table in (
            "schema_meta", "app_state", "value_domains", "value_domain_items",
            "dns_servers",
            "vpn_servers", "vpn_server_refs", "vpn_sources",
            "vpn_deleted_servers", "vpn_deleted_sources",
            "vpn_source_contents", "vpn_settings", "vpn_manual_lists",
            "vpn_core_targets", "vpn_core_runtime",
            "nfqws2_options", "winws2_source_options", "lua_desync_functions",
            "lua_desync_params", "asset_blobs", "asset_files", "target_lists",
            "target_list_files", "global_sets",
            "global_directives", "filters", "filter_directives", "targets",
            "target_directives", "skeletons", "skeleton_directives",
            "skeleton_lua_params", "strategies", "preset_sets", "presets",
            "preset_strategies", "working_strategies",
        ):
            assert table in names
        with db.transaction(conn):
            stats = db_reference.seed_reference(conn)
        assert stats["nfqws2_options"] == 64
        assert stats["winws2_source_options"] == 6
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT version FROM schema_meta").fetchone()[0] == 10
    finally:
        conn.close()


def test_helper_error_branches(tmp_path, monkeypatch):
    assert parse_directive_line("") is None
    assert parse_directive_line("# comment") is None
    with pytest.raises(db_migrate.MigrationError):
        parse_directive_line("filter-tcp=443")
    with pytest.raises(db_migrate.MigrationError):
        split_lua_call("")
    assert split_lua_call("fake::repeats=2") == (
        "fake", [("", None), ("repeats", "2")],
    )

    class NoRowId:
        lastrowid = None

    with pytest.raises(db_migrate.MigrationError, match="lastrowid"):
        db_migrate._lastrowid(NoRowId())  # type: ignore[arg-type]

    def bad_chmod(*args, **kwargs):
        raise OSError("chmod denied")

    monkeypatch.setattr(db_migrate.os, "chmod", bad_chmod)
    db_migrate._secure_db_files(tmp_path / "db.sqlite3")


def test_migrate_parallel_and_fast_mode(tmp_path):
    data_root = tmp_path / "data"
    for sub in ("lua", "bin", "lists", "presets/local", "managed"):
        (data_root / sub).mkdir(parents=True)
    for name in ("Alpha", "Beta", "Gamma", "Bad"):
        (data_root / "presets" / "local" / f"{name}.txt").write_text(
            f"raw {name}", encoding="utf-8"
        )

    def fake_convert(data: bytes, _name: str) -> dict:
        label = data.decode("utf-8").split()[-1]
        if label == "Bad":
            raise ValueError("битый пресет")
        return {
            "global_lines": [],
            "strategies": [{"name": label, "lines": ["--filter-tcp=443"]}],
            "ports": {"tcp": "443", "udp": ""},
            "report": "ok",
        }

    db_path = tmp_path / "fast.sqlite3"
    materialize_dir = tmp_path / "current_strategy"
    report = migrate_presets(
        data_root=data_root,
        config_path=tmp_path / "missing.config",
        db_path=db_path,
        replace=True,
        convert_fn=fake_convert,
        materialize_dir=materialize_dir,
        verify=False,
        workers=3,
    )
    assert len(report["errors"]) == 1
    assert report["errors"][0]["preset"] == "local/Bad"
    assert "ValueError: битый пресет" in report["errors"][0]["error"]
    assert report["presets"] == 3
    assert report["preset_strategies_occurrences"] == 3
    assert report["verification"] == {"skipped": True}
    assert report["asset_verification"] == {"skipped": True}
    assert report["list_verification"] == {"skipped": True}
    assert report["missing_assets"] == []
    assert (materialize_dir / "manifest.json").exists()
    assert not (tmp_path / "fast.sqlite3.config.generated").exists()
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM presets").fetchone()[0] == 3
    finally:
        conn.close()


def test_ensure_ready_creates_empty_db_without_legacy_files(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    (data_root / "presets" / "local").mkdir(parents=True)
    (data_root / "presets" / "local" / "Legacy.txt").write_text("legacy", encoding="utf-8")
    db_path = tmp_path / "db.sqlite3"
    monkeypatch.setattr(db_store, "DATA_ROOT", data_root)
    monkeypatch.setattr(db_store, "DB_PATH", db_path)
    monkeypatch.setattr(db_store, "MATERIALIZE_DIR", data_root / "current_strategy")
    monkeypatch.setenv("CONTROL_MODE", "nsenter")

    assert db_store.ensure_ready() is True
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT version FROM schema_meta").fetchone()[0] == 10
        assert conn.execute("SELECT COUNT(*) FROM presets").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM nfqws2_options").fetchone()[0] > 0
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='dns_servers'"
        ).fetchone()
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='vpn_servers'"
        ).fetchone()
    finally:
        conn.close()


@pytest.mark.parametrize("old_version", [5, 6, 7, 8, 9])
def test_migrate_schema_chain_to_v9(tmp_path, old_version):
    conn = db.connect(tmp_path / "old.sqlite3")
    try:
        conn.executescript(f"""
            CREATE TABLE schema_meta (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL,
                note TEXT
            );
            CREATE TABLE app_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            INSERT INTO schema_meta(version, applied_at, note)
            VALUES ({old_version}, '2026-12-29T00:00:00+00:00', 'v{old_version}');
            INSERT INTO app_state(key, value, updated_at)
            VALUES ('keep_me', '1', '2026-12-29T00:00:00+00:00');
        """)
        if old_version == 6:
            conn.executescript("""
                CREATE TABLE dns_servers (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    protocol TEXT NOT NULL,
                    servers_json TEXT NOT NULL,
                    host_ip TEXT NOT NULL DEFAULT '',
                    pins_json TEXT NOT NULL DEFAULT '[]',
                    dnssec INTEGER NOT NULL DEFAULT 0,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL DEFAULT 0,
                    last_check_json TEXT,
                    updated_at TEXT NOT NULL
                );
            """)
        db.init_schema(conn)
        assert conn.execute(
            "SELECT version FROM schema_meta ORDER BY version DESC LIMIT 1"
        ).fetchone()[0] == 10
        assert conn.execute("SELECT value FROM app_state WHERE key='keep_me'").fetchone()[0] == "1"
        for table in ("dns_servers", "vpn_servers", "vpn_server_refs", "vpn_sources",
                      "vpn_deleted_servers", "vpn_deleted_sources",
                      "vpn_source_contents", "vpn_settings", "vpn_manual_lists"):
            assert conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
    finally:
        conn.close()


def test_migration_components_reuse_and_materialize(tmp_path):
    data_root = tmp_path / "data"
    (data_root / "presets" / "local").mkdir(parents=True)
    (data_root / "presets" / "zui").mkdir(parents=True)
    (data_root / "managed").mkdir(parents=True)
    (data_root / "lua").mkdir(parents=True)
    lua_file = data_root / "lua" / "common.lua"
    lua_bytes = b"-- same lua\n"
    lua_file.write_bytes(lua_bytes)
    lists_dir = data_root / "lists"
    lists_dir.mkdir(parents=True)
    hosts_file = lists_dir / "test-hosts.txt"
    hosts_bytes = b"# test hostlist\r\n\r\nexample.com\r\n*.discord.com\r\n"
    hosts_file.write_bytes(hosts_bytes)
    ipset_file = lists_dir / "ipset-test.txt"
    ipset_bytes = b"1.1.1.1\n10.0.0.0/8\n2001:db8::/32\n"
    ipset_file.write_bytes(ipset_bytes)
    # Тот же контент под другим rel: target_lists переиспользует строки справочника.
    (lists_dir / "ipset-test-copy.txt").write_bytes(ipset_bytes)

    shared_lines = [
        "--filter-tcp=443",
        "--filter-l7=tls",
        f"--hostlist={hosts_file}",
        "--lua-desync=fake:blob=fake_default_tls:tcp_md5:repeats=6",
    ]
    second_lines = [
        "--filter-tcp=80",
        "--lua-desync=send:repeats=2",
    ]
    alpha = {
        "global_lines": [f"--lua-init=@{lua_file}", "--ctrack-disable=0"],
        "strategies": [
            {"name": "Shared", "lines": ["--name=Shared", *shared_lines]},
            {"name": "HTTP", "lines": ["--name=HTTP", *second_lines]},
        ],
        "ports": {"tcp": "80,443", "udp": ""},
    }
    beta = {
        "global_lines": [f"--lua-init=@{lua_file}", "--ctrack-disable=0"],
        "strategies": [
            {"name": "Shared", "lines": ["--name=Shared", *shared_lines]},
            {"name": "OtherName", "lines": ["--name=OtherName", *shared_lines]},
        ],
        "ports": {"tcp": "443", "udp": ""},
    }
    (data_root / "presets" / "local" / "Alpha.txt").write_text("alpha", encoding="utf-8")
    (data_root / "presets" / "local" / "Alpha.json").write_text(
        json.dumps({
            "set": "local", "name": "Alpha", "origin": None,
            "imported_at": "2026-12-27T00:00:00+00:00",
        }),
        encoding="utf-8",
    )
    (data_root / "presets" / "zui" / "Beta.txt").write_text("beta", encoding="utf-8")
    (data_root / "presets" / "zui" / "Beta.json").write_text(
        json.dumps({
            "set": "zui", "name": "Beta", "origin": "zui",
            "source_hashes": {"zui": "abc"}, "source_versions": {"zui": {"builtin": "2.0"}},
            "imported_at": "2026-12-27T00:00:00+00:00",
        }),
        encoding="utf-8",
    )

    def fake_convert(data: bytes, _name: str) -> dict:
        return alpha if data == b"alpha" else beta

    working_set = StrategySet(
        global_lines=alpha["global_lines"],
        strategies=[
            Strategy("Shared", list(shared_lines)),
            Strategy("HTTP", list(second_lines)),
        ],
    )
    generated = serialize_strategy_set(working_set)
    config_lines = [
        encode_assignment("NFQWS2_OPT", generated),
        encode_assignment("NFQWS2_PORTS_TCP", "80,443"),
        encode_assignment("NFQWS2_PORTS_UDP", ""),
        encode_assignment("MODE_FILTER", "autohostlist"),
    ]
    config_path = data_root / "zapret2.config"
    config_path.write_text("\n".join(config_lines) + "\n", encoding="utf-8")
    (data_root / "managed" / "state.json").write_text(
        json.dumps({"active": "local/Alpha"}), encoding="utf-8"
    )

    db_path = data_root / "draft.sqlite3"
    materialize_dir = data_root / "current_strategy"
    report = migrate_presets(
        data_root=data_root,
        config_path=config_path,
        db_path=db_path,
        replace=True,
        convert_fn=fake_convert,
        materialize_dir=materialize_dir,
    )
    assert report["errors"] == []
    assert report["presets"] == 2
    assert report["preset_strategies_occurrences"] == 4
    # Альфа: Shared + HTTP; Бета: Shared + OtherName, но Name не входит в identity:
    # уникальных стратегий 2, несмотря на 3 разных profile_name.
    assert report["strategies"] == 2
    assert report["filters"] == 2
    assert report["targets"] == 2
    assert report["skeletons"] == 2
    assert report["global_sets"] == 1
    assert report["asset_files"] == 1
    assert report["asset_blobs"] == 1
    assert report["target_lists"] == 2
    assert report["target_list_files"] == 3
    assert report["target_list_items"] == 7
    assert report["assets"]["target_list_items"] == 7
    assert report["assets"]["target_list_host_items"] == 2
    assert report["assets"]["target_list_ip_items"] == 3
    assert report["list_verification"]["mismatch_count"] == 0
    assert report["active_preset"] == "local/Alpha"
    assert report["compare"]["nfqws2_opt_exact"] is True
    assert report["compare"]["config_exact"] is True
    assert report["compare"]["nfqws2_opt_canonical_match"] is True
    assert report["compare"]["nfqws2_opt_same_lines"] is True
    assert report["verification"]["content_hash_mismatch_count"] == 0
    assert report["verification"]["foreign_key_errors"] == 0
    assert report["verification"]["integrity_check"] == "ok"
    assert report["asset_verification"]["missing"] == []
    assert report["materialization"]["count"] == 2
    assert report["materialization"]["blob_count"] == 1
    assert report["materialization"]["list_count"] == 1
    assert report["materialization"]["bytes"] == len(lua_bytes) + len(hosts_bytes)
    assert Path(report["materialization"]["manifest_path"]).exists()
    current_cfg = Path(report["materialization"]["config_path"]).read_text(encoding="utf-8")
    expected_path = str(materialize_dir / "lua" / "common.lua")
    expected_list_path = str(materialize_dir / "lists" / "test-hosts.txt")
    # ConfigStore.encode_assignment экранирует обратные слэши (актуально для Windows-теста).
    assert expected_path.replace("\\", "\\\\") in current_cfg
    assert expected_list_path.replace("\\", "\\\\") in current_cfg
    assert str(lua_file).replace("\\", "\\\\") not in current_cfg
    materialized = materialize_dir / "lua" / "common.lua"
    assert materialized.read_bytes() == lua_bytes
    materialized_list = materialize_dir / "lists" / "test-hosts.txt"
    assert materialized_list.read_bytes() == hosts_bytes
    assert not (materialize_dir / "lists" / "ipset-test.txt").exists()

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT COUNT(*) FROM working_strategies").fetchone()[0] == 2
        beta_rows = conn.execute(
            """
            SELECT ps.profile_name, ps.strategy_id
            FROM preset_strategies ps JOIN presets p ON p.id = ps.preset_id
            WHERE p.set_id = 'zui' AND p.name = 'Beta' ORDER BY ps.position
            """
        ).fetchall()
        assert [(r["profile_name"], r["strategy_id"]) for r in beta_rows] == [
            ("Shared", beta_rows[0]["strategy_id"]),
            ("OtherName", beta_rows[0]["strategy_id"]),
        ]
        assert conn.execute("SELECT COUNT(*) FROM skeleton_lua_params").fetchone()[0] == 4
        assert conn.execute(
            "SELECT MAX(observed_count) FROM lua_desync_functions"
        ).fetchone()[0] == 1
        assert render_working_nfqws2(conn) == generated
        meta = conn.execute(
            "SELECT source_hash, origin_builtin, source_content FROM presets WHERE name='Beta'"
        ).fetchone()
        assert meta["source_hash"] == "abc"
        assert meta["origin_builtin"] == "2.0"
        assert meta["source_content"]
        blob = conn.execute("SELECT content FROM asset_blobs").fetchone()[0]
        assert blob == lua_bytes
        assert conn.execute(
            "SELECT COUNT(*) FROM asset_files WHERE kind = 'lists'"
        ).fetchone()[0] == 0
        list_rows = conn.execute(
            """
            SELECT f.rel, l.format, l.item_count, l.comment_count, f.eol
            FROM target_list_files f JOIN target_lists l ON l.id = f.list_id
            ORDER BY f.rel
            """
        ).fetchall()
        assert [tuple(r) for r in list_rows] == [
            ("ipset-test-copy.txt", "ipset", 3, 0, "lf"),
            ("ipset-test.txt", "ipset", 3, 0, "lf"),
            ("test-hosts.txt", "hostlist", 2, 1, "crlf"),
        ]
        host_content = conn.execute(
            """
            SELECT l.content
            FROM target_list_files f JOIN target_lists l ON l.id = f.list_id
            WHERE f.rel = 'test-hosts.txt'
            """
        ).fetchone()["content"]
        assert host_content == hosts_bytes.decode("utf-8")
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='target_list_items'"
        ).fetchone() is None
        # Переключение на новую generation не трогает файлы активной до чистки.
        mat2 = materialize_working(conn, materialize_dir, generation="gen-2", keep=1)
        assert mat2["generation"] == "gen-2"
        assert Path(mat2["manifest_path"]).exists()
        assert (materialize_dir / "lists" / "test-hosts.txt").read_bytes() == hosts_bytes
        state = dict(conn.execute("SELECT key, value FROM app_state").fetchall())
        assert state["materialized_generation"] == "gen-2"
    finally:
        conn.close()


def test_migrate_v4_to_v5_legacy_tables(tmp_path):
    conn = db.connect(tmp_path / "v4.sqlite3")
    try:
        conn.executescript("""
            CREATE TABLE schema_meta (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL,
                note TEXT
            );
            INSERT INTO schema_meta(version, applied_at, note)
            VALUES (4, 'old', 'v4');
            CREATE TABLE preset_sets (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('local', 'remote')),
                repo TEXT,
                url TEXT,
                html_url TEXT,
                description TEXT,
                presets_prefix TEXT,
                subdir TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE asset_files (
                id INTEGER PRIMARY KEY,
                kind TEXT NOT NULL CHECK (kind IN ('lua', 'bin')),
                rel TEXT NOT NULL,
                blob_hash TEXT NOT NULL,
                fs_path TEXT,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE target_list_files (
                id INTEGER PRIMARY KEY,
                rel TEXT NOT NULL UNIQUE,
                list_id INTEGER NOT NULL,
                source_sha256 TEXT NOT NULL,
                source_path TEXT,
                size INTEGER NOT NULL,
                line_count INTEGER NOT NULL,
                item_count INTEGER NOT NULL,
                comment_count INTEGER NOT NULL,
                eol TEXT NOT NULL DEFAULT 'lf',
                final_newline INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE presets (
                id INTEGER PRIMARY KEY,
                set_id TEXT NOT NULL,
                name TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                source_path TEXT,
                source_hash TEXT,
                origin_modified TEXT,
                origin_builtin TEXT,
                imported_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX idx_presets_content_hash ON presets(content_hash);
            INSERT INTO preset_sets(id, title, kind, created_at, updated_at)
            VALUES ('zui', 'ZUI', 'remote', 't', 't');
            INSERT INTO presets(id, set_id, name, content_hash, source_path,
                                source_hash, origin_modified, origin_builtin,
                                imported_at, updated_at)
            VALUES (1, 'zui', 'P', 'h', 'presets/P.txt', 'abc', 'mod', '1.0',
                    '2026-01-01T00:00:00+00:00', '2026-01-02T00:00:00+00:00');
            INSERT INTO presets(id, set_id, name, content_hash, imported_at, updated_at)
            VALUES (2, 'zui', 'NoMeta', 'h', '2026-01-01T00:00:00+00:00',
                    '2026-01-02T00:00:00+00:00');
        """)
        db.init_schema(conn)
        assert conn.execute(
            "SELECT version FROM schema_meta ORDER BY version DESC LIMIT 1"
        ).fetchone()[0] == 10
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(asset_files)")}
        assert "fs_path" not in cols
        lcols = {r["name"] for r in conn.execute("PRAGMA table_info(target_list_files)")}
        assert "source_path" not in lcols
        rows = conn.execute(
            "SELECT preset_id, source_id, source_path, source_hash, version_json "
            "FROM preset_sources"
        ).fetchall()
        assert len(rows) == 1
        row = rows[0]
        assert row["preset_id"] == 1
        assert row["source_id"] == "zui"
        assert row["source_path"] == "presets/P.txt"
        assert row["source_hash"] == "abc"
        assert '"modified": "mod"' in row["version_json"]
        assert '"builtin": "1.0"' in row["version_json"]
        assert conn.execute(
            "SELECT 1 FROM schema_meta WHERE version = 5 AND note LIKE 'v5:%'"
        ).fetchone() is not None
    finally:
        conn.close()


def test_db_maintenance_guard_and_connect_failure(tmp_path, monkeypatch):
    path = tmp_path / "guard.sqlite3"
    conn = db.connect(path)
    with pytest.raises(TimeoutError):
        with db.maintenance(timeout=0.05):
            pass
    conn.close()
    conn.close()  # повторный close не должен дважды отпускать read-lock
    with db.maintenance(timeout=0.5):
        pass

    real_connect = db.sqlite3.connect
    monkeypatch.setattr(
        db.sqlite3, "connect",
        lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("fail")),
    )
    with pytest.raises(sqlite3.OperationalError):
        db.connect(tmp_path / "no.sqlite3")
    monkeypatch.setattr(db.sqlite3, "connect", real_connect)
    with db.maintenance(timeout=0.1):
        pass


def test_migration_rolls_back_on_error(tmp_path, monkeypatch):
    conn = db.connect(tmp_path / "mig.sqlite3")
    try:
        conn.executescript("""
            CREATE TABLE schema_meta (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL,
                note TEXT
            );
            INSERT INTO schema_meta(version, applied_at, note) VALUES (8, 'old', 'v8');
        """)
        monkeypatch.setattr(
            db, "_migrate_v8_to_v9",
            lambda _c: (_ for _ in ()).throw(RuntimeError("migration fail")),
        )
        with pytest.raises(RuntimeError, match="migration fail"):
            db.init_schema(conn)
        assert conn.execute(
            "SELECT version FROM schema_meta ORDER BY version DESC LIMIT 1"
        ).fetchone()[0] == 8
    finally:
        conn.close()


def test_migrate_v8_to_v9_list_content_blob(tmp_path):
    conn = db.connect(tmp_path / "v8.sqlite3")
    try:
        conn.executescript("""
            CREATE TABLE schema_meta (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL,
                note TEXT
            );
            INSERT INTO schema_meta(version, applied_at, note) VALUES (8, 'old', 'v8');
            CREATE TABLE target_lists (
                id INTEGER PRIMARY KEY,
                content_hash TEXT NOT NULL UNIQUE,
                format TEXT NOT NULL,
                line_count INTEGER NOT NULL,
                item_count INTEGER NOT NULL,
                comment_count INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE target_list_items (
                list_id INTEGER NOT NULL,
                position INTEGER NOT NULL,
                entry_type TEXT NOT NULL,
                item_type TEXT,
                value TEXT,
                raw_text TEXT NOT NULL,
                PRIMARY KEY (list_id, position)
            );
            CREATE TABLE target_list_files (
                id INTEGER PRIMARY KEY,
                rel TEXT NOT NULL UNIQUE,
                list_id INTEGER NOT NULL,
                source_sha256 TEXT NOT NULL,
                size INTEGER NOT NULL,
                line_count INTEGER NOT NULL,
                item_count INTEGER NOT NULL,
                comment_count INTEGER NOT NULL,
                eol TEXT NOT NULL DEFAULT 'lf',
                final_newline INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            );
            INSERT INTO target_lists VALUES
                (1, 'h1', 'hostlist', 2, 1, 1, 't'),
                (2, 'h2', 'ipset', 2, 2, 0, 't');
            INSERT INTO target_list_items VALUES
                (1, 0, 'comment', NULL, '# c', '# c'),
                (1, 1, 'item', 'domain', 'a.com', 'a.com'),
                (2, 0, 'item', 'ipv4', '1.1.1.1', '1.1.1.1'),
                (2, 1, 'item', 'ipv4', '2.2.2.2', '2.2.2.2');
            INSERT INTO target_list_files VALUES
                (1, 'a.txt', 1, 's1', 11, 2, 1, 1, 'crlf', 1, 't'),
                (2, 'b.txt', 2, 's2', 16, 2, 2, 0, 'lf', 0, 't');
        """)
        db.init_schema(conn)
        assert conn.execute(
            "SELECT version FROM schema_meta ORDER BY version DESC LIMIT 1"
        ).fetchone()[0] == 10
        rows = conn.execute(
            "SELECT id, content FROM target_lists ORDER BY id"
        ).fetchall()
        assert rows[0]["content"] == "# c\r\na.com\r\n"
        assert rows[1]["content"] == "1.1.1.1\n2.2.2.2"
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='target_list_items'"
        ).fetchone() is None
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' "
            "AND name IN ('idx_target_list_items_value', 'idx_target_list_items_type')"
        ).fetchone() is None
    finally:
        conn.close()


def test_init_schema_rejects_incompatible_version_and_transaction_rollback(tmp_path):
    conn = db.connect(tmp_path / "future.sqlite3")
    try:
        conn.executescript("""
            CREATE TABLE schema_meta (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL,
                note TEXT
            );
            INSERT INTO schema_meta(version, applied_at, note) VALUES (99, 'x', 'v99');
        """)
        with pytest.raises(RuntimeError, match="Несовместимая версия схемы: 99"):
            db.init_schema(conn)
    finally:
        conn.close()

    conn = db.connect(tmp_path / "tx.sqlite3")
    try:
        conn.execute("CREATE TABLE t(x INTEGER)")
        conn.commit()
        with pytest.raises(RuntimeError, match="boom"):
            with db.transaction(conn):
                conn.execute("INSERT INTO t VALUES (1)")
                raise RuntimeError("boom")
        assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0
        with db.transaction(conn):
            conn.execute("INSERT INTO t VALUES (2)")
        assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 1
    finally:
        conn.close()


def _mem_materialize_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE app_state(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
        CREATE TABLE target_lists(
            id INTEGER PRIMARY KEY, content_hash TEXT, format TEXT,
            line_count INTEGER, item_count INTEGER, comment_count INTEGER,
            created_at TEXT, content TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE target_list_files(
            id INTEGER PRIMARY KEY, rel TEXT, list_id INTEGER,
            source_sha256 TEXT, size INTEGER, line_count INTEGER,
            item_count INTEGER, comment_count INTEGER, eol TEXT,
            final_newline INTEGER, updated_at TEXT
        );
        CREATE TABLE asset_blobs(
            hash TEXT PRIMARY KEY, size INTEGER, content BLOB, created_at TEXT
        );
        CREATE TABLE asset_files(
            id INTEGER PRIMARY KEY, kind TEXT, rel TEXT, blob_hash TEXT,
            updated_at TEXT
        );
        CREATE TABLE presets(
            id INTEGER PRIMARY KEY, set_id TEXT, name TEXT,
            content_hash TEXT, deleted_at TEXT
        );
        CREATE TABLE nfqws2_options(id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE global_directives(
            global_set_id INTEGER, position INTEGER, option_id INTEGER,
            value_text TEXT
        );
        CREATE TABLE filter_directives(
            filter_id INTEGER, position INTEGER, option_id INTEGER, value_text TEXT
        );
        CREATE TABLE target_directives(
            target_id INTEGER, position INTEGER, option_id INTEGER,
            value_text TEXT
        );
        CREATE TABLE skeleton_directives(
            skeleton_id INTEGER, position INTEGER, option_id INTEGER,
            value_text TEXT, lua_function_id INTEGER, lua_function_name TEXT
        );
    """)
    return conn


def test_materialize_generation_helpers_branches(tmp_path, monkeypatch):
    import importlib
    import os

    mat = importlib.import_module("app.db_migrate_materialize")
    target = tmp_path / "current_strategy"
    target.mkdir()
    gen = tmp_path / "current_strategy.gen1"
    gen.mkdir()
    tmp_link = tmp_path / f".{target.name}.link-{os.getpid()}"
    tmp_link.write_text("stale", encoding="utf-8")
    backup = tmp_path / f".{target.name}.old-{os.getpid()}"
    backup.mkdir()
    (backup / "old.txt").write_text("old", encoding="utf-8")
    assert mat._activate_generation(target, gen) == gen
    assert target.is_symlink() and not backup.exists()

    # Windows-подобная ветка (rename вместо symlink)
    with monkeypatch.context() as m:
        m.setattr(mat.os, "name", "nt")
        gen2 = tmp_path / "current_strategy.gen2"
        gen2.mkdir()
        target2 = tmp_path / "cur2"
        os.symlink(gen2.name, target2)
        assert mat._activate_generation(target2, gen2) == target2
        assert target2.is_dir() and not target2.is_symlink()

        gen3 = tmp_path / "cur3.gen"
        gen3.mkdir()
        target3 = tmp_path / "cur3"
        target3.mkdir()
        backup3 = tmp_path / f".cur3.old-{os.getpid()}"
        backup3.mkdir()
        (backup3 / "stale").write_text("x", encoding="utf-8")
        assert mat._activate_generation(target3, gen3) == target3
        assert not backup3.exists() and target3.is_dir()

        # ошибка rename(gen->target) откатывает target из backup
        gen4 = tmp_path / "cur4.gen"
        gen4.mkdir()
        target4 = tmp_path / "cur4"
        target4.mkdir()
        real_rename = os.rename
        calls = {"n": 0}

        def flaky_rename(src, dst):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("rename fail")
            return real_rename(src, dst)

        m.setattr(mat.os, "rename", flaky_rename)
        with pytest.raises(OSError, match="rename fail"):
            mat._activate_generation(target4, gen4)
        assert target4.is_dir() and gen4.is_dir()

    # _cleanup_generations: OSError на iterdir и resolve
    with monkeypatch.context() as m:
        m.setattr(
            mat.Path, "iterdir",
            lambda *_a, **_kw: (_ for _ in ()).throw(OSError("no dir")),
        )
        mat._cleanup_generations(tmp_path / "cur", tmp_path, 2)

    cleanup_root = tmp_path / "cleanup"
    cleanup_root.mkdir()
    (cleanup_root / "cur.old").mkdir()
    active = tmp_path / "active"
    active.mkdir()
    orig_resolve = mat.Path.resolve

    def flaky_resolve(self, *args, **kwargs):
        if self.name == "cur.old":
            raise OSError("resolve fail")
        return orig_resolve(self, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(mat.Path, "resolve", flaky_resolve)
        mat._cleanup_generations(cleanup_root / "cur", active, 2)
    assert (cleanup_root / "cur.old").is_dir()

    with pytest.raises(db_migrate.MigrationError):
        mat._next_generation_id(tmp_path / "cur", "seed", "bad/name")
    existing = tmp_path / "cur.exists"
    existing.mkdir()
    with pytest.raises(db_migrate.MigrationError):
        mat._next_generation_id(tmp_path / "cur", "seed", "exists")


def test_materialize_working_and_verify_error_branches(tmp_path, monkeypatch):
    import importlib

    mat = importlib.import_module("app.db_migrate_materialize")

    def run_refs(conn, refs, target_name="cur"):
        with monkeypatch.context() as m:
            m.setattr(mat, "_collect_working_asset_refs", lambda _c, _t: refs)
            return mat.materialize_working(conn, tmp_path / target_name)

    conn = _mem_materialize_conn()
    conn.execute(
        "INSERT INTO target_lists VALUES (1, 'h', 'hostlist', 2, 1, 0, 't', 'a\n')"
    )
    conn.execute(
        "INSERT INTO target_list_files VALUES (1, 'bad.txt', 1, 's', 1, 5, 1, 0,"
        " 'lf', 1, 't')"
    )
    with pytest.raises(db_migrate.MigrationError, match="число строк"):
        run_refs(conn, {("lists", "bad.txt"): "/x"})

    conn.execute("UPDATE target_list_files SET line_count = 1, list_id = 1")
    with pytest.raises(db_migrate.MigrationError, match="sha256"):
        run_refs(conn, {("lists", "bad.txt"): "/x"}, "cur2")

    with pytest.raises(db_migrate.MigrationError, match="Ассет не найден в БД"):
        run_refs(conn, {("lua", "missing.lua"): "/x"}, "cur3")

    conn.execute(
        "INSERT INTO asset_blobs VALUES ('dead', 4, ?, 't')", (sqlite3.Binary(b"data"),)
    )
    conn.execute(
        "INSERT INTO asset_files VALUES (1, 'lua', 'bad.lua', 'dead', 't')"
    )
    with pytest.raises(db_migrate.MigrationError, match="Повреждён blob"):
        run_refs(conn, {("lua", "bad.lua"): "/x"}, "cur4")

    # verify_asset_refs: windivert пропускается, отсутствующий список в missing
    conn = _mem_materialize_conn()
    conn.executemany(
        "INSERT INTO nfqws2_options VALUES (?, ?)",
        [(1, "wf-raw-part"), (2, "hostlist")],
    )
    conn.execute(
        "INSERT INTO skeleton_directives VALUES (1, 0, 1, '@my.filter', NULL, NULL)"
    )
    conn.execute(
        "INSERT INTO global_directives VALUES (1, 0, 2,"
        " '/var/lib/zapret2/lists/missing.txt')"
    )
    refs = mat.verify_asset_refs(conn)
    assert refs == {"refs_checked": 1, "missing": ["lists/missing.txt"]}

    # verify_list_content: несовпадение хеша
    conn.execute(
        "INSERT INTO target_lists VALUES (2, 'wrong', 'hostlist', 1, 1, 0, 't', 'a\n')"
    )
    conn.execute(
        "INSERT INTO target_list_files VALUES (2, 'wrong.txt', 2, 's', 1, 1, 1, 0,"
        " 'lf', 1, 't')"
    )
    conn.execute("DELETE FROM target_list_files WHERE rel = 'bad.txt'")
    lv = mat.verify_list_content(conn)
    assert lv["mismatch_count"] == 1 and lv["mismatches"] == ["wrong.txt"]

    # verify_database: несовпадение content_hash
    conn = _mem_materialize_conn()
    conn.execute(
        "INSERT INTO presets VALUES (1, 'zui', 'P', 'other', NULL)"
    )
    with monkeypatch.context() as m:
        m.setattr(mat, "render_preset", lambda _c, _pid, data_root=None: "rendered")
        dbv = mat.verify_database(conn)
    assert dbv["content_hash_mismatch_count"] == 1
    assert dbv["content_hash_mismatches"] == ["zui/P"]


def test_migrate_v9_to_v10_vpn_core_targets_and_manual_hopeless(tmp_path, monkeypatch):
    prefix = tmp_path / "host"
    vpn = prefix / "var/lib/smart-dpi-vpn/vpn"
    vpn.mkdir(parents=True)
    (prefix / "etc/smart-dpi-vpn").mkdir(parents=True)
    (vpn / "state.json").write_text(json.dumps({
        "version": 1,
        "events_offset": 123,
        "learned": {
            "learn.example": {"ts": 100, "oks": 2, "last_probe": 90,
                              "source": "l4", "vf": 1, "ips": ["203.0.113.1"]},
        },
        "learned_ips": {"203.0.113.1": {"ts": 99, "source": "l4"}},
        "hopeless": {"dead.example": 9999999999},
        "pending_learn": {"p.example": {"n": 1, "ts": 80}},
        "pending_hopeless": {},
        "l4": {"cand": {"203.0.113.1": 2}, "last_cycle": 70},
        "endpoints_added": ["198.51.100.1"],
        "endpoint_dns": {"eu.example": {"ips": ["198.51.100.2"], "expires": 200}},
        "last_run": 60,
    }), encoding="utf-8")
    (prefix / "etc/smart-dpi-vpn/hopeless.txt").write_text(
        "# ручной\nmanual-dead.example\n", encoding="utf-8"
    )
    monkeypatch.setenv("VPN_LISTS_PREFIX", str(prefix))
    db_path = tmp_path / "old_v9.sqlite3"
    conn = db.connect(db_path)
    try:
        conn.executescript("""
            CREATE TABLE schema_meta (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL,
                note TEXT
            );
            INSERT INTO schema_meta(version, applied_at, note) VALUES (9, 'old', 'v9');
            CREATE TABLE app_state (
                key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            INSERT INTO app_state VALUES ('keep', '1', 'old');
        """)
        db.init_schema(conn)
        assert conn.execute(
            "SELECT version FROM schema_meta ORDER BY version DESC LIMIT 1"
        ).fetchone()[0] == 10
        assert conn.execute("SELECT value FROM app_state WHERE key='keep'").fetchone()[0] == "1"
        targets = {
            (r["kind"], r["value"]): r for r in conn.execute(
                "SELECT * FROM vpn_core_targets"
            )
        }
        assert set(targets) == {
            ("learned_domain", "learn.example"),
            ("learned_ip", "203.0.113.1"),
            ("hopeless", "dead.example"),
        }
        learned = targets[("learned_domain", "learn.example")]
        assert learned["ts"] == 100 and learned["oks"] == 2
        assert learned["last_probe"] == 90 and learned["source"] == "l4"
        assert learned["vf"] == 1 and json.loads(learned["ips_json"]) == ["203.0.113.1"]
        assert targets[("hopeless", "dead.example")]["expires_at"] == 9999999999
        runtime = {
            r["key"]: json.loads(r["value_json"])
            for r in conn.execute("SELECT key, value_json FROM vpn_core_runtime")
        }
        assert runtime["storage"] == "sqlite"
        assert runtime["events_offset"] == 123
        assert runtime["pending_learn"] == {"p.example": {"n": 1, "ts": 80}}
        assert runtime["l4"] == {"cand": {"203.0.113.1": 2}, "last_cycle": 70}
        assert runtime["endpoint_dns"]["eu.example"]["ips"] == ["198.51.100.2"]
        row = conn.execute(
            "SELECT content FROM vpn_manual_lists WHERE name = 'hopeless'"
        ).fetchone()
        assert "manual-dead.example" in row["content"]
        # повторный init_schema идемпотентен и не дублирует цели
        db.init_schema(conn)
        assert conn.execute("SELECT COUNT(*) FROM vpn_core_targets").fetchone()[0] == 3
    finally:
        conn.close()


def test_migrate_v9_to_v10_reads_legacy_amnezia_paths(tmp_path, monkeypatch):
    prefix = tmp_path / "host"
    vpn = prefix / "var/lib/amnezia/vpn"
    vpn.mkdir(parents=True)
    (prefix / "etc/amnezia").mkdir(parents=True)
    (vpn / "state.json").write_text(json.dumps({
        "learned": {"legacy.example": {"ts": 10, "oks": 0}},
    }), encoding="utf-8")
    (prefix / "etc/amnezia/hopeless.txt").write_text("legacy-dead.example\n", encoding="utf-8")
    monkeypatch.setenv("VPN_LISTS_PREFIX", str(prefix))
    conn = db.connect(tmp_path / "legacy_v9.sqlite3")
    try:
        conn.executescript("""
            CREATE TABLE schema_meta (
                version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL, note TEXT
            );
            INSERT INTO schema_meta(version, applied_at, note) VALUES (9, 'old', 'v9');
            CREATE TABLE app_state (
                key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL
            );
        """)
        db.init_schema(conn)
        assert conn.execute(
            "SELECT value FROM vpn_core_targets WHERE kind='learned_domain' AND value='legacy.example'"
        ).fetchone()["value"] == "legacy.example"
        row = conn.execute(
            "SELECT content FROM vpn_manual_lists WHERE name='hopeless'"
        ).fetchone()
        assert "legacy-dead.example" in row["content"]
    finally:
        conn.close()


@pytest.mark.parametrize("bad_state", ["{broken", "[]"])
def test_migrate_v9_to_v10_corrupt_state_aborts_migration(tmp_path, monkeypatch, bad_state):
    prefix = tmp_path / "host"
    vpn = prefix / "var/lib/smart-dpi-vpn/vpn"
    vpn.mkdir(parents=True)
    (vpn / "state.json").write_text(bad_state, encoding="utf-8")
    monkeypatch.setenv("VPN_LISTS_PREFIX", str(prefix))
    conn = db.connect(tmp_path / "corrupt_v9.sqlite3")
    try:
        conn.executescript("""
            CREATE TABLE schema_meta (
                version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL, note TEXT
            );
            INSERT INTO schema_meta(version, applied_at, note) VALUES (9, 'old', 'v9');
            CREATE TABLE app_state (
                key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL
            );
        """)
        with pytest.raises(ValueError, match="v10:"):
            db.init_schema(conn)
        assert conn.execute(
            "SELECT version FROM schema_meta ORDER BY version DESC LIMIT 1"
        ).fetchone()[0] == 9
        assert conn.execute(
            "SELECT COUNT(*) FROM vpn_core_runtime WHERE key = 'storage'"
        ).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM vpn_core_targets").fetchone()[0] == 0
    finally:
        conn.close()


def test_migrate_v9_to_v10_unreadable_manual_hopeless_aborts(tmp_path, monkeypatch):
    prefix = tmp_path / "host"
    vpn = prefix / "var/lib/smart-dpi-vpn/vpn"
    vpn.mkdir(parents=True)
    (prefix / "etc/smart-dpi-vpn").mkdir(parents=True)
    (vpn / "state.json").write_text(json.dumps({"learned": {"a.example": {}}}), encoding="utf-8")
    manual = prefix / "etc/smart-dpi-vpn/hopeless.txt"
    manual.write_text("dead.example\n", encoding="utf-8")
    monkeypatch.setenv("VPN_LISTS_PREFIX", str(prefix))
    original_read_text = Path.read_text

    def broken_read_text(self, *args, **kwargs):
        if self.name == "hopeless.txt":
            raise OSError("permission denied")
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", broken_read_text)
    conn = db.connect(tmp_path / "manual_v9.sqlite3")
    try:
        conn.executescript("""
            CREATE TABLE schema_meta (
                version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL, note TEXT
            );
            INSERT INTO schema_meta(version, applied_at, note) VALUES (9, 'old', 'v9');
            CREATE TABLE app_state (
                key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL
            );
        """)
        with pytest.raises(ValueError, match="hopeless.txt"):
            db.init_schema(conn)
        assert conn.execute(
            "SELECT version FROM schema_meta ORDER BY version DESC LIMIT 1"
        ).fetchone()[0] == 9
    finally:
        conn.close()


def test_migrate_v10_new_db_sets_storage_marker(tmp_path):
    conn = db.connect(tmp_path / "new.sqlite3")
    try:
        db.init_schema(conn)
        assert conn.execute("SELECT version FROM schema_meta").fetchone()[0] == 10
        row = conn.execute(
            "SELECT value_json FROM vpn_core_runtime WHERE key='storage'"
        ).fetchone()
        assert json.loads(row[0]) == "sqlite"
    finally:
        conn.close()
