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
    migrate_presets,
    parse_directive_line,
    render_working_nfqws2,
    split_lua_call,
)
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
            "nfqws2_options", "winws2_source_options", "lua_desync_functions",
            "lua_desync_params", "asset_blobs", "asset_files", "target_lists",
            "target_list_items", "target_list_files", "global_sets",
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
        assert conn.execute("SELECT version FROM schema_meta").fetchone()[0] == 8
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

    def forbidden_migrate(**kwargs):
        raise AssertionError("legacy-файлы не должны импортироваться в рабочую v5-БД")

    monkeypatch.setattr(db_store.db_migrate, "migrate_presets", forbidden_migrate)
    assert db_store.ensure_ready() is True
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT version FROM schema_meta").fetchone()[0] == 8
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


@pytest.mark.parametrize("old_version", [5, 6, 7])
def test_migrate_schema_chain_to_v8(tmp_path, old_version):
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
        ).fetchone()[0] == 8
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
        host_items = conn.execute(
            """
            SELECT i.entry_type, i.item_type, i.value, i.raw_text
            FROM target_list_items i
            JOIN target_list_files f ON f.list_id = i.list_id
            WHERE f.rel = 'test-hosts.txt' ORDER BY i.position
            """
        ).fetchall()
        assert [tuple(r) for r in host_items] == [
            ("comment", None, "# test hostlist", "# test hostlist"),
            ("blank", None, None, ""),
            ("item", "domain", "example.com", "example.com"),
            ("item", "wildcard", "*.discord.com", "*.discord.com"),
        ]
        # Переключение на новую generation не трогает файлы активной до чистки.
        mat2 = materialize_working(conn, materialize_dir, generation="gen-2", keep=1)
        assert mat2["generation"] == "gen-2"
        assert Path(mat2["manifest_path"]).exists()
        assert (materialize_dir / "lists" / "test-hosts.txt").read_bytes() == hosts_bytes
        state = dict(conn.execute("SELECT key, value FROM app_state").fetchall())
        assert state["materialized_generation"] == "gen-2"
    finally:
        conn.close()
