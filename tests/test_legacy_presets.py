"""Тесты legacy-конвертера файловых пресетов/ассетов (app/legacy_presets.py)."""
from __future__ import annotations

from pathlib import Path

import pytest

from app import db, db_migrate, db_reference, legacy_presets


def _conn(tmp_path: Path):
    conn = db.connect(tmp_path / "db.sqlite3")
    db.init_schema(conn)
    conn.executescript("")
    with db.transaction(conn):
        db_reference.seed_reference(conn)
    return conn


def _fake_convert(data: bytes, _name: str) -> dict:
    label = data.decode("utf-8").split()[-1]
    if label == "Bad":
        raise ValueError("плохой пресет")
    return {
        "global_lines": [],
        "strategies": [{"name": label, "lines": ["--filter-tcp=443"]}],
        "ports": {"tcp": "443", "udp": ""},
        "report": "ok",
    }


def test_sync_assets_and_lists_create_update_remove(tmp_path):
    conn = _conn(tmp_path)
    root = tmp_path / "data"
    (root / "lua").mkdir(parents=True)
    (root / "bin").mkdir()
    (root / "lists").mkdir()
    (root / "lua" / "a.lua").write_text("-- a\n", encoding="utf-8")
    (root / "bin" / "tool.bin").write_bytes(b"binary")
    (root / "lists" / "hosts.txt").write_text("example.com\n# comment\n1.2.3.4\n", encoding="utf-8")
    try:
        first = legacy_presets.sync_assets_and_lists(conn, root)
        assert first["asset_files_updated"] == 2
        assert first["target_lists_created"] == 1
        assert first["target_list_files_updated"] == 1

        second = legacy_presets.sync_assets_and_lists(conn, root)
        assert second["asset_files_updated"] == 0
        assert second["target_list_files_updated"] == 0
        assert second["asset_files_removed"] == 0

        (root / "lua" / "a.lua").write_text("-- a2\n", encoding="utf-8")
        (root / "lua" / "b.lua").write_text("-- b\n", encoding="utf-8")
        (root / "lua" / "b.lua").unlink()
        (root / "lists" / "hosts.txt").write_text("example.org\n", encoding="utf-8")
        third = legacy_presets.sync_assets_and_lists(conn, root)
        assert third["asset_files_updated"] == 1
        assert third["target_list_files_updated"] == 1

        (root / "lua" / "a.lua").unlink()
        (root / "bin" / "tool.bin").unlink()
        (root / "lists" / "hosts.txt").unlink()
        fourth = legacy_presets.sync_assets_and_lists(conn, root)
        assert fourth["asset_files_removed"] == 2
        assert fourth["target_list_files_removed"] == 1
        assert conn.execute("SELECT COUNT(*) FROM target_lists").fetchone()[0] == 0
    finally:
        conn.close()


def test_sync_presets_from_disk_new_update_delete_and_errors(tmp_path):
    conn = _conn(tmp_path)
    root = tmp_path / "data"
    local = root / "presets" / "local"
    local.mkdir(parents=True)
    (local / "Alpha.txt").write_text("raw Alpha\n", encoding="utf-8")
    (local / "Alpha.json").write_text('{"origin": "local", "imported_at": "x"}', encoding="utf-8")
    (local / "Bad.txt").write_text("raw Bad\n", encoding="utf-8")
    try:
        stats = legacy_presets.sync_presets_from_disk(
            conn, root, set_id="local", convert_fn=_fake_convert
        )
        assert stats["new"] == 1 and stats["errors"][0]["preset"] == "local/Bad"
        assert stats["updated"] == 0

        again = legacy_presets.sync_presets_from_disk(
            conn, root, set_id="local", convert_fn=_fake_convert
        )
        assert again["unchanged"] == 1

        row = conn.execute(
            "SELECT id FROM presets WHERE set_id='local' AND name='Alpha'"
        ).fetchone()
        assert row is not None
        conn.execute(
            "INSERT OR REPLACE INTO app_state(key, value, updated_at) "
            "VALUES ('active_preset_id', ?, 'now')",
            (str(row["id"]),),
        )
        (local / "Alpha.json").write_text("not json", encoding="utf-8")
        (local / "Alpha.txt").write_text("raw Alpha2\n", encoding="utf-8")
        updated = legacy_presets.sync_presets_from_disk(
            conn, root, set_id="local", convert_fn=_fake_convert
        )
        assert updated["updated"] == 1

        (local / "Alpha.txt").unlink()
        (local / "Bad.txt").unlink()
        deleted = legacy_presets.sync_presets_from_disk(
            conn, root, set_id="local", convert_fn=_fake_convert
        )
        assert deleted["deleted"] == 1
        assert conn.execute(
            "SELECT 1 FROM app_state WHERE key='active_preset_id'"
        ).fetchone() is None
    finally:
        conn.close()


def test_sync_presets_requires_reference_options(tmp_path):
    conn = db.connect(tmp_path / "empty.sqlite3")
    conn.executescript("""
        CREATE TABLE nfqws2_options (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE presets (id INTEGER PRIMARY KEY);
    """)
    try:
        with pytest.raises(db_migrate.MigrationError):
            legacy_presets.sync_presets_from_disk(conn, tmp_path / "data")
    finally:
        conn.close()
