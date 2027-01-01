"""Дополнительное покрытие db_store: working-set, documents и DNS helpers."""
from __future__ import annotations

import pytest

from app import db, db_reference, db_store
from app.strategies import Strategy


@pytest.fixture()
def db_env(tmp_path, monkeypatch):
    db_path = tmp_path / "zapret2.sqlite3"
    conn = db.connect(db_path)
    try:
        db.init_schema(conn)
        with db.transaction(conn):
            db_reference.seed_reference(conn)
    finally:
        conn.close()
    monkeypatch.setattr(db_store, "DB_PATH", db_path)
    monkeypatch.setattr(db_store, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(db_store, "MATERIALIZE_DIR", tmp_path / "current_strategy")
    return tmp_path, db_path


def test_sync_working_from_config_and_preset_for_apply(db_env, monkeypatch):
    tmp, db_path = db_env
    assert db_store.sync_working_from_config("FWTYPE=nftables\n") is False
    assert db_store.sync_working_from_config(
        'NFQWS2_OPT="--filter-tcp=443"\nNFQWS2_PORTS_TCP=443\n'
    ) is True
    assert db_store.ensure_materialized_runtime() is not None

    monkeypatch.setattr(
        db_store, "convert_preset",
        lambda data, name: {
            "global_lines": [],
            "strategies": [{"name": "s1", "lines": ["--filter-tcp=443"]}],
            "ports": {"tcp": "443", "udp": ""},
            "report": "",
        },
    )
    db_store.save_preset("TestForApply", "--filter-tcp=443\n", "local")
    data = db_store.preset_for_apply("TestForApply", "local")
    assert isinstance(data["strategies"][0], Strategy)


def test_config_document_revisions_and_materialize_existing(db_env):
    assert db_store.ensure_materialized_runtime() is None
    assert db_store.sync_working_from_config('NFQWS2_OPT="--filter-tcp=443"\n') is True
    assert db_store.ensure_materialized_runtime() is not None
    assert db_store.ensure_materialized_runtime() is None

    rev = db_store.create_config_revision("old\n", key="custom", reason="save")
    assert rev["key"] == "custom" and rev["size"] == 4
    saved = db_store.save_config_document("FWTYPE=nftables\n", key="custom")
    assert saved["key"] == "custom"
    assert db_store.read_config_document("custom")["content"] == "FWTYPE=nftables\n"
    assert db_store.list_config_revisions("custom")
    assert db_store.list_config_revisions("custom", "save")
    db_store.delete_config_document("custom")
    assert db_store.read_config_document("custom") is None


def test_db_store_presets_lists_and_active_errors(db_env, monkeypatch):
    monkeypatch.setattr(
        db_store, "convert_preset",
        lambda data, name: {
            "global_lines": [],
            "strategies": [{"name": "s1", "lines": ["--filter-tcp=443"]}],
            "ports": {"tcp": "443", "udp": ""},
            "report": "",
        },
    )
    with pytest.raises(db_store.PresetNotFound):
        db_store.read_preset("missing", "local")
    db_store.save_preset("A", "--filter-tcp=443\n", "local")
    with pytest.raises(db_store.PresetError):
        db_store.copy_preset("A", "A", "local")
    with pytest.raises(db_store.PresetNotFound):
        db_store.copy_preset("missing", "B", "local")
    db_store.copy_preset("A", "B", "local")
    with pytest.raises(db_store.PresetNotFound):
        db_store.delete_preset("missing", "local")
    db_store.delete_preset("B", "local")
    with pytest.raises(db_store.PresetNotFound):
        db_store.set_active("missing")
    db_store.set_active("A")
    assert db_store.get_active() == "local/A"
    db_store.set_active(None)
    assert db_store.get_active() is None

    db_store.create_list("a.txt", "example.com\n")
    with pytest.raises(db_store.ListError):
        db_store.copy_list("a.txt", "a.txt")
    with pytest.raises(db_store.ListNotFound):
        db_store.copy_list("missing.txt", "b.txt")
    with pytest.raises(db_store.ListNotFound):
        db_store.read_list("missing.txt")
    with pytest.raises(db_store.ListNotFound):
        db_store.delete_list("missing.txt")
    with pytest.raises(db_store.ListError):
        db_store._validate_list_input("bad\x00")
    with pytest.raises(db_store.ListError):
        db_store.create_list("a.txt", "example.com\n")
    db_store.delete_list("a.txt")


def test_db_store_invalid_schema_and_backup_validation(db_env, tmp_path, monkeypatch):
    from app import backups

    bad = tmp_path / "bad.sqlite3"
    bad.write_text("not sqlite", encoding="utf-8")
    monkeypatch.setattr(db_store, "DB_PATH", bad)
    assert db_store._schema_version(bad) is None
    assert db_store.enabled() is False
    assert db_store.dns_registry_ready() is False
    assert db_store.dns_active_profile() is None

    empty = tmp_path / "empty.sqlite3"
    conn = db.connect(empty)
    try:
        conn.execute("CREATE TABLE schema_meta(version INTEGER PRIMARY KEY, applied_at TEXT, note TEXT)")
        conn.execute("INSERT INTO schema_meta VALUES (3, 'now', 'old')")
    finally:
        conn.close()
    monkeypatch.setattr(db_store, "DB_PATH", empty)
    assert db_store.ensure_ready() is False

    monkeypatch.setattr(backups, "BACKUP_ROOT", tmp_path / "backups")
    with pytest.raises(backups.BackupError):
        backups._safe_child(tmp_path / "backups", "../escape")
    with pytest.raises(backups.BackupError):
        backups._data_archive_path("data-missing.sqlite3")
    with pytest.raises(backups.BackupError):
        backups.extract_data_archive("missing.sqlite3")
    with pytest.raises(backups.BackupError):
        backups.restore_list("bad", "rev-1")
    with pytest.raises(backups.BackupError):
        backups.restore_preset("bad")


def test_gc_orphans_and_delete_retention(db_env, monkeypatch):
    monkeypatch.setattr(
        db_store, "convert_preset",
        lambda data, name: {
            "global_lines": [],
            "strategies": [{"name": name, "lines": ["--filter-tcp=443"]}],
            "ports": {"tcp": "443", "udp": ""},
            "report": "",
        },
    )
    assert set(db_store.gc_orphans()) >= {"strategies", "asset_blobs"}
    db_store.save_preset("Repeat", "--filter-tcp=443\n", "local")
    for i in range(25):
        db_store.save_preset("Repeat", f"--filter-tcp=443\n# {i}\n", "local")
        db_store.delete_preset("Repeat", "local")
    conn = db.connect(db_store.DB_PATH)
    try:
        count = conn.execute(
            "SELECT COUNT(*) FROM preset_revisions "
            "WHERE set_id = 'local' AND name = 'Repeat'"
        ).fetchone()[0]
        assert count <= 20
        assert conn.execute(
            "SELECT COUNT(*) FROM strategies WHERE id NOT IN ("
            "SELECT strategy_id FROM preset_strategies UNION "
            "SELECT strategy_id FROM working_strategies)"
        ).fetchone()[0] == 0
    finally:
        conn.close()


def test_enabled_cache_and_presets_index_source_size(db_env, monkeypatch):
    db_store._invalidate_db_mode()
    calls: list[str] = []
    orig_schema_version = db_store._schema_version

    def counted(path):
        calls.append(str(path))
        return orig_schema_version(path)

    monkeypatch.setattr(db_store, "_schema_version", counted)
    assert db_store.enabled() is True
    assert db_store.enabled() is True
    assert len(calls) == 1
    db_store._invalidate_db_mode()
    assert db_store.enabled() is True
    assert len(calls) == 2

    monkeypatch.setattr(
        db_store, "convert_preset",
        lambda data, name: {
            "global_lines": [],
            "strategies": [{"name": name, "lines": ["--filter-tcp=443"]}],
            "ports": {"tcp": "443", "udp": ""},
            "report": "",
        },
    )
    content = "тест\n"
    db_store.save_preset("Utf8", content, "local")
    item = next(p for p in db_store.presets_index("local")["presets"] if p["name"] == "Utf8")
    assert item["size"] == len(content.encode("utf-8"))
    preview = db_store.preview_data("Utf8", "local")
    assert preview["name"] == "Utf8"


def test_documents_dns_helpers_and_empty_db(db_env, tmp_path, monkeypatch):
    _, db_path = db_env
    assert db_store.read_config_document("missing") is None
    assert db_store.get_config_revision(999999) is None
    assert db_store.dns_registry_ready() is True
    assert db_store.dns_active_profile() is None
    monkeypatch.setattr(db_store, "DB_PATH", tmp_path / "absent.sqlite3")
    assert db_store.dns_registry_ready() is False
    assert db_store.dns_active_profile() is None
