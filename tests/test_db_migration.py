"""Тесты черновой SQLite-БД: схема, справочники и миграция пресетов."""
from __future__ import annotations

import json
import sqlite3

from app import db, db_reference
from app.config_model import encode_assignment
from app.db_migrate import (
    format_lua_call,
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
            "nfqws2_options", "winws2_source_options", "lua_desync_functions",
            "lua_desync_params", "asset_files", "strategies",
            "strategy_directives", "strategy_lua_params", "preset_sets",
            "presets", "preset_globals", "preset_strategies", "preset_assets",
            "working_globals", "working_strategies",
        ):
            assert table in names
        with db.transaction(conn):
            stats = db_reference.seed_reference(conn)
        assert stats["nfqws2_options"] == 64
        assert stats["winws2_source_options"] == 6
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


def test_migration_reuses_strategies_and_renders_exact_config(tmp_path):
    data_root = tmp_path / "data"
    (data_root / "presets" / "local").mkdir(parents=True)
    (data_root / "presets" / "zui").mkdir(parents=True)
    (data_root / "managed").mkdir(parents=True)
    (data_root / "lua").mkdir(parents=True)
    lua_file = data_root / "lua" / "common.lua"
    lua_file.write_text("-- same lua\n", encoding="utf-8")

    shared_lines = [
        "--filter-tcp=443",
        "--filter-l7=tls",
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
            {"name": "Shared", "lines": ["--name=Shared", *shared_lines]},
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
    report = migrate_presets(
        data_root=data_root,
        config_path=config_path,
        db_path=db_path,
        replace=True,
        convert_fn=fake_convert,
    )
    assert report["errors"] == []
    assert report["missing_assets"] == []
    assert report["presets"] == 2
    assert report["preset_strategies_occurrences"] == 4
    # Shared + HTTP = 2 уникальные стратегии, хотя вхождений 4.
    assert report["strategies"] == 2
    assert report["preset_assets"] == 2  # оба пресета ссылаются на common.lua
    assert report["active_preset"] == "local/Alpha"
    assert report["compare"]["nfqws2_opt_exact"] is True
    assert report["compare"]["config_exact"] is True
    assert report["verification"]["content_hash_mismatch_count"] == 0
    assert report["verification"]["foreign_key_errors"] == 0
    assert report["verification"]["integrity_check"] == "ok"

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        # Одна стратегия дважды в Beta переиспользует одну строку strategies.
        beta_count = conn.execute(
            """
            SELECT COUNT(*) FROM preset_strategies ps
            JOIN presets p ON p.id = ps.preset_id
            WHERE p.set_id = 'zui' AND p.name = 'Beta'
            """
        ).fetchone()[0]
        assert beta_count == 2
        assert conn.execute("SELECT COUNT(*) FROM strategy_lua_params").fetchone()[0] == 4
        assert conn.execute(
            "SELECT MAX(observed_count) FROM lua_desync_functions"
        ).fetchone()[0] == 1
        assert render_working_nfqws2(conn) == generated
        meta = conn.execute(
            "SELECT source_hash, origin_builtin FROM presets WHERE name='Beta'"
        ).fetchone()
        assert meta["source_hash"] == "abc"
        assert meta["origin_builtin"] == "2.0"
    finally:
        conn.close()
