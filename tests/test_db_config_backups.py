"""DB-only конфиг и бэкапы: SQLite-документ, ревизии, SQLite-снимки."""
from __future__ import annotations

import pytest

from app import backups, db, db_reference, db_store
from app.config_store import ConfigError, ConfigNotFound, DBConfigStore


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
    monkeypatch.setattr(
        db_store, "convert_preset",
        lambda data, name: {
            "global_lines": [],
            "strategies": [{"name": name, "lines": ["--filter-tcp=443"]}],
            "ports": {"tcp": "443", "udp": ""},
            "report": "",
        },
    )
    monkeypatch.setattr(backups, "BACKUP_ROOT", tmp_path / "backups")
    monkeypatch.setattr(backups, "CONFIG_PATH", tmp_path / "config")
    monkeypatch.setattr(backups, "CONFIG_DIR", tmp_path)
    return {"tmp": tmp_path, "db": db_path, "config": tmp_path / "config"}


def test_db_config_store_seeds_writes_and_heals_runtime(db_env, monkeypatch):
    cfg = db_env["config"]
    cfg.write_text('FWTYPE=nftables\nNFQWS2_OPT="--filter-tcp=443"\n', encoding="utf-8")
    store = DBConfigStore(str(cfg))
    assert store.ensure_initialized() is True
    assert "FWTYPE=nftables" in store.read()["content"]

    updated = store.read()["content"] + "DISABLE_IPV6=1\n"
    result = store.write(updated)
    assert "DISABLE_IPV6=1" in result["content"]
    assert "DISABLE_IPV6=1" in cfg.read_text(encoding="utf-8")
    revs = db_store.list_config_revisions("config")
    assert revs and "FWTYPE=nftables" in revs[0]["content"]

    # runtime-файл удалён/испорчен — ensure_initialized восстанавливает его из БД
    cfg.write_text("broken\n", encoding="utf-8")
    assert store.ensure_initialized() is True
    assert "DISABLE_IPV6=1" in cfg.read_text(encoding="utf-8")

    with pytest.raises(ConfigError):
        store.write("bad\x00")
    with pytest.raises(ConfigError):
        store.write("x" * 2_000_000)

    empty = DBConfigStore(str(db_env["tmp"] / "missing"), key="missing")
    empty.ensure_initialized()
    with pytest.raises(ConfigNotFound):
        empty.read()


def test_db_backups_config_preset_list_and_sqlite_snapshot(db_env, monkeypatch):
    cfg = db_env["config"]
    cfg.write_text('FWTYPE=nftables\nNFQWS2_OPT="--filter-tcp=443"\n', encoding="utf-8")
    store = DBConfigStore(str(cfg))
    store.ensure_initialized()

    # Конфиг-бэкап в document_revisions
    created = backups.create_config_backup(store)
    assert created["name"].startswith("config.bak.")
    assert backups.read_config_backup(created["name"]) == store.read()["content"]
    assert any(i["name"] == created["name"] for i in backups.list_backups()["config"])
    with pytest.raises(backups.BackupError):
        backups.read_config_backup("bad")

    # Корзина пресета и список восстанавливаются из DB-ревизий
    db_store.save_preset("P1", "--filter-tcp=443\n", "local")
    db_store.delete_preset("P1", "local")
    trashed = backups.list_backups()["preset_trash"]
    assert trashed
    restored = backups.restore_preset(trashed[0]["name"])
    assert restored["restored"] == "local/P1"
    assert db_store.read_preset("P1", "local")["name"] == "P1"

    db_store.create_list("hosts.txt", "example.com\n")
    db_store.save_list("hosts.txt", "example.org\n")
    lb = backups.list_backups()["list_backups"]
    assert lb
    backups.restore_list("backup", lb[0]["name"])
    assert "example.com" in db_store.read_list("hosts.txt")["content"]
    with pytest.raises(backups.BackupError):
        backups.restore_list("bad", "rev-1")

    # SQLite-снимок и восстановление
    archive = backups.create_data_archive()
    assert archive["data"].endswith(".sqlite3")
    entries = backups.list_backups()
    assert any(i["name"] == archive["data"] for i in entries["data"])
    assert any(i["name"] == archive["config"] for i in entries["config_archives"])
    assert "FWTYPE=nftables" in backups.read_config_archive(archive["config"])

    store.write(store.read()["content"] + "CHANGED=1\n")
    extracted = backups.extract_data_archive(archive["data"])
    try:
        backups.replace_data_root(extracted)
    finally:
        import shutil

        shutil.rmtree(extracted, ignore_errors=True)
    assert "CHANGED=1" not in store.read()["content"]
    assert "FWTYPE=nftables" in cfg.read_text(encoding="utf-8")

    with pytest.raises(backups.BackupError):
        backups.extract_data_archive("bad.tar.gz")
    with pytest.raises(backups.BackupError):
        backups.extract_data_archive("data-20000101-000000.sqlite3")


def test_data_snapshot_retention_prunes_old_pairs(db_env, monkeypatch):
    cfg = db_env["config"]
    cfg.write_text('FWTYPE=nftables\nNFQWS2_OPT="--filter-tcp=443"\n', encoding="utf-8")
    store = DBConfigStore(str(cfg))
    store.ensure_initialized()
    backups.BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
    # Старые осиротевшие архивы конфига тоже должны вычищаться.
    (backups.BACKUP_ROOT / "config-20200101-000000").write_text("old\n", encoding="utf-8")

    stamps = iter(["20261227-100001", "20261227-100002", "20261227-100003"])
    monkeypatch.setattr(backups, "_now", lambda: next(stamps))
    monkeypatch.setattr(backups, "KEEP_DATA_ARCHIVES", 2)

    names = [backups.create_data_archive()["data"] for _ in range(3)]
    remaining_data = sorted(p.name for p in backups.BACKUP_ROOT.glob("data-*.sqlite3"))
    remaining_cfg = sorted(p.name for p in backups.BACKUP_ROOT.glob("config-*"))
    assert remaining_data == sorted([names[1], names[2]])
    assert remaining_cfg == sorted([
        "config-20261227-100002", "config-20261227-100003",
    ])
    assert not (backups.BACKUP_ROOT / names[0]).exists()
    assert not (backups.BACKUP_ROOT / "config-20200101-000000").exists()


def test_data_archive_same_timestamp_collision(db_env, monkeypatch):
    cfg = db_env["config"]
    cfg.write_text('FWTYPE=nftables\nNFQWS2_OPT="--filter-tcp=443"\n', encoding="utf-8")
    store = DBConfigStore(str(cfg))
    store.ensure_initialized()
    monkeypatch.setattr(backups, "_now", lambda: "20261125-120000")
    first = backups.create_data_archive()
    second = backups.create_data_archive()
    assert first["data"] != second["data"]
    assert (backups.BACKUP_ROOT / first["data"]).is_file()
    assert (backups.BACKUP_ROOT / second["data"]).is_file()


def test_replace_data_root_rejects_invalid_snapshot(db_env, tmp_path):
    bad = tmp_path / "bad.sqlite3"
    bad.write_text("not sqlite", encoding="utf-8")
    with pytest.raises(backups.BackupError):
        backups.replace_data_root(bad)
