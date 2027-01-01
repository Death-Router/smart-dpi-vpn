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
    host = tmp_path / "host"
    for env in (
        "VPN_HOST_PREFIX",
        "VPN_SETTINGS_PREFIX",
        "VPN_LISTS_PREFIX",
        "VPN_REGISTRY_PREFIX",
    ):
        monkeypatch.setenv(env, str(host))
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


def _make_snapshot(path):
    import sqlite3

    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE schema_meta(version INTEGER)")
        conn.execute("INSERT INTO schema_meta VALUES (9)")
        conn.commit()
    finally:
        conn.close()
    return path


def test_backups_small_error_branches(db_env, tmp_path, monkeypatch):
    import os

    from app import backups
    from app.config_store import ConfigError

    monkeypatch.setenv("ZAPRET_BACKUP_KEEP", "bad")
    assert backups._keep_data_archives() == 5
    with pytest.raises(backups.BackupError):
        backups._safe_child(tmp_path, "")
    with pytest.raises(backups.BackupError):
        backups._safe_child(tmp_path, "a/b")
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    with pytest.raises(backups.BackupError):
        backups._safe_child(tmp_path, "loop")

    # read/restore error branches
    with pytest.raises(backups.BackupError):
        backups.read_config_backup("bad")
    with pytest.raises(backups.BackupError):
        backups.read_config_backup("config.bak.999")
    with pytest.raises(backups.BackupError):
        backups.read_config_archive("bad")
    (backups.BACKUP_ROOT).mkdir(parents=True, exist_ok=True)
    (backups.BACKUP_ROOT / "config-20260101-000000").write_bytes(b"\xff\xfe")
    with pytest.raises(backups.BackupError):
        backups.read_config_archive("config-20260101-000000")
    (backups.BACKUP_ROOT / "config-20260102-000000").write_text("ok\n", encoding="utf-8")
    with pytest.raises(backups.BackupError):
        backups.read_config_archive("config-20260103-000000")
    (backups.BACKUP_ROOT / "config-20260102-000000").unlink()

    with pytest.raises(backups.BackupError):
        backups.restore_preset("bad")
    with pytest.raises(backups.BackupError):
        backups.restore_preset("rev-999")

    db_store.save_preset("Exist", "--name=s\n", "local")
    conn = db_store._connect()
    try:
        conn.execute(
            "INSERT INTO preset_revisions(set_id, name, created_at, content, reason) "
            "VALUES ('local', 'Exist', '2026-01-01', '--name=s\n', 'delete')"
        )
        conn.commit()
        rev_id = conn.execute("SELECT MAX(id) FROM preset_revisions").fetchone()[0]
    finally:
        conn.close()
    with pytest.raises(backups.BackupError, match="уже существует"):
        backups.restore_preset(f"rev-{rev_id}")

    conn = db_store._connect()
    try:
        conn.execute(
            "INSERT INTO preset_revisions(set_id, name, created_at, content, reason) "
            "VALUES ('local', 'NewOnly', '2026-01-01', '--name=n\n', 'delete')"
        )
        conn.commit()
        new_rev_id = conn.execute("SELECT MAX(id) FROM preset_revisions").fetchone()[0]
    finally:
        conn.close()
    with monkeypatch.context() as mp:
        mp.setattr(
            db_store, "save_preset",
            lambda *a, **k: (_ for _ in ()).throw(backups.PresetError("boom")),
        )
        with pytest.raises(backups.BackupError, match="boom"):
            backups.restore_preset(f"rev-{new_rev_id}")

    with pytest.raises(backups.BackupError):
        backups.restore_list("bad-kind", "rev-1")
    with pytest.raises(backups.BackupError):
        backups.restore_list("backup", "bad")
    with pytest.raises(backups.BackupError):
        backups.restore_list("backup", "rev-999")

    db_store.create_list("tmp-list.txt", "example.com\n")
    db_store.delete_list("tmp-list.txt")
    conn = db_store._connect()
    try:
        list_rev = conn.execute(
            "SELECT MAX(id) FROM list_revisions WHERE reason='delete'"
        ).fetchone()[0]
    finally:
        conn.close()
    restored = backups.restore_list("trash", f"rev-{list_rev}")
    assert restored["restored"] == "tmp-list.txt"
    db_store.delete_list("tmp-list.txt")
    conn = db_store._connect()
    try:
        list_rev2 = conn.execute(
            "SELECT MAX(id) FROM list_revisions WHERE reason='delete'"
        ).fetchone()[0]
    finally:
        conn.close()
    with monkeypatch.context() as mp:
        mp.setattr(
            db_store, "create_list",
            lambda *a, **k: (_ for _ in ()).throw(backups.ListError("bad-list")),
        )
        with pytest.raises(backups.BackupError, match="bad-list"):
            backups.restore_list("trash", f"rev-{list_rev2}")

    # create_config_backup error paths
    class BadStore:
        def read(self):
            raise ConfigError("no config")

    with pytest.raises(backups.BackupError, match="no config"):
        backups.create_config_backup(BadStore())
    with monkeypatch.context() as mp:
        mp.setattr(db_store, "read_config_document", lambda key: None)
        with pytest.raises(backups.BackupError, match="не найден в БД"):
            backups.create_config_backup(None)

    # list_backups skips dirs and broken entries
    (backups.BACKUP_ROOT / "subdir").mkdir(parents=True, exist_ok=True)
    data_file = backups.BACKUP_ROOT / "data-20260101-000000.sqlite3"
    data_file.write_text("x", encoding="utf-8")
    with monkeypatch.context() as mp:
        mp.setattr(
            backups, "_entry",
            lambda path, **extra: (_ for _ in ()).throw(OSError("stat")),
        )
        listing = backups.list_backups()
        assert listing["data"] == []

    # _atomic_sqlite_backup: missing DB, existing tmp unlink
    with monkeypatch.context() as mp:
        mp.setattr(backups.db_store, "DB_PATH", tmp_path / "missing.sqlite3")
        with pytest.raises(OSError):
            backups._atomic_sqlite_backup(tmp_path / "dest.sqlite3")
    dest = tmp_path / "out.sqlite3"
    tmp_dest = dest.with_name(dest.name + ".tmp")
    tmp_dest.write_text("old", encoding="utf-8")
    backups._atomic_sqlite_backup(dest)
    assert dest.is_file() and not tmp_dest.exists()

    # _prune_data_archives branch paths
    with monkeypatch.context() as mp:
        mp.setattr(backups, "BACKUP_ROOT", tmp_path / "no-backups")
        assert backups._prune_data_archives() == []
    prune = tmp_path / "prune"
    prune.mkdir()
    old_data = prune / "data-20260101-000000.sqlite3"
    old_data.write_text("x", encoding="utf-8")
    os.utime(old_data, (1, 1))
    (prune / "config-20260101-000000").mkdir()
    (prune / "data-20260102-000000.sqlite3").write_text("x", encoding="utf-8")
    (prune / "config-orphan").mkdir()
    (prune / "config-20260103-000000").write_text("orphan", encoding="utf-8")
    with monkeypatch.context() as mp:
        mp.setattr(backups, "BACKUP_ROOT", prune)
        backups._prune_data_archives(keep=1)
    assert not old_data.exists()
    assert (prune / "config-20260101-000000").exists()
    assert not (prune / "config-20260103-000000").exists()

    # helpers fall back when context is unavailable
    import app.context as context_mod

    with monkeypatch.context() as mp:
        mp.setattr(
            context_mod, "get_context",
            lambda: (_ for _ in ()).throw(RuntimeError("no context")),
        )
        assert backups._agent_backup_control() is None
        cfg = tmp_path / "local-config"
        mp.setattr(backups, "CONFIG_PATH", cfg)
        backups._write_runtime_config("CFG=1\n")
        assert cfg.read_text(encoding="utf-8") == "CFG=1\n"


def test_backups_validation_extract_and_replace_errors(db_env, tmp_path, monkeypatch):
    import sqlite3
    import types

    from app import backups, materialize
    from app.config_store import ConfigError

    # _validate_sqlite_snapshot: connect error / corrupt / no schema_meta
    with monkeypatch.context() as mp:
        mp.setattr(
            backups.sqlite3, "connect",
            lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("bad")),
        )
        with pytest.raises(backups.BackupError, match="открыть архив"):
            backups._validate_sqlite_snapshot(tmp_path / "x.sqlite3")

    class CorruptConn:
        def execute(self, sql, *args):
            assert "integrity_check" in sql
            return types.SimpleNamespace(fetchone=lambda: ("corrupt",))

        def close(self):
            pass

    with monkeypatch.context() as mp:
        mp.setattr(backups.sqlite3, "connect", lambda *a, **k: CorruptConn())
        with pytest.raises(backups.BackupError, match="архив"):
            backups._validate_sqlite_snapshot(tmp_path / "y.sqlite3")

    empty_db = tmp_path / "empty.sqlite3"
    sqlite3.connect(str(empty_db)).close()
    with pytest.raises(backups.BackupError, match="schema_meta"):
        backups._validate_sqlite_snapshot(empty_db)

    # extract_data_archive: copy error
    data_name = "data-20260101-000000.sqlite3"
    (backups.BACKUP_ROOT).mkdir(parents=True, exist_ok=True)
    _make_snapshot(backups.BACKUP_ROOT / data_name)
    with monkeypatch.context() as mp:
        mp.setattr(
            backups.shutil, "copy2",
            lambda *a, **k: (_ for _ in ()).throw(OSError("copy")),
        )
        with pytest.raises(backups.BackupError, match="подготовить архив"):
            backups.extract_data_archive(data_name)

    # _snapshot_from_source
    empty_dir = tmp_path / "emptydir"
    empty_dir.mkdir()
    with pytest.raises(backups.BackupError, match="zapret2.sqlite3"):
        backups._snapshot_from_source(empty_dir)
    with pytest.raises(backups.BackupError, match="Источник восстановления"):
        backups._snapshot_from_source(tmp_path / "nope")

    # replace_data_root: copy error / refresh error / render fallback /
    # config error / materialize error
    db_store.save_config_document("FWTYPE=nftables\n", key="config")
    snap = tmp_path / "snap.sqlite3"
    src = sqlite3.connect(str(db_env["db"]))
    dst = sqlite3.connect(str(snap))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    assert snap.is_file()

    with monkeypatch.context() as mp:
        mp.setattr(
            backups.shutil, "copyfile",
            lambda *a, **k: (_ for _ in ()).throw(OSError("copy")),
        )
        with pytest.raises(backups.BackupError, match="подготовить|восстановить"):
            backups.replace_data_root(snap)

    with monkeypatch.context() as mp:
        mp.setattr(
            backups.db, "maintenance",
            lambda timeout=10.0: (_ for _ in ()).throw(TimeoutError("busy")),
        )
        with pytest.raises(backups.BackupError, match="остановить операции"):
            backups.replace_data_root(snap)

    with monkeypatch.context() as mp:
        mp.setattr(
            db_store, "refresh_materialized_working",
            lambda: (_ for _ in ()).throw(RuntimeError("refresh failed")),
        )
        with pytest.raises(backups.BackupError, match="БД после восстановления"):
            backups.replace_data_root(snap)

    cfg_path = db_env["tmp"] / "config"
    from app import db_migrate

    with monkeypatch.context() as mp:
        mp.setattr(
            db_migrate, "render_full_config",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("render")),
        )
        mp.setattr(materialize, "materialize_vpn_host_files", lambda strict=False: {})
        result = backups.replace_data_root(snap)
    assert result is None
    assert "FWTYPE=nftables" in cfg_path.read_text(encoding="utf-8")

    with monkeypatch.context() as mp:
        mp.setattr(db_store, "refresh_materialized_working", lambda: None)
        mp.setattr(
            db_store, "_connect",
            lambda: (_ for _ in ()).throw(sqlite3.OperationalError("db")),
        )
        with pytest.raises(backups.BackupError, match="восстановить конфиг"):
            backups.replace_data_root(snap)

    with monkeypatch.context() as mp:
        mp.setattr(
            materialize, "materialize_vpn_host_files",
            lambda strict=False: (_ for _ in ()).throw(RuntimeError("mat")),
        )
        with pytest.raises(backups.BackupError, match="VPN-данные"):
            backups.replace_data_root(snap)

    # create_data_archive local paths: config file fallback and cleanup
    cfg_path.write_text("FROM_FILE=1\n", encoding="utf-8")
    with monkeypatch.context() as mp:
        mp.setattr(db_store, "read_config_document", lambda key: None)
        archive = backups.create_data_archive()
    assert archive["data"].startswith("data-")
    assert (backups.BACKUP_ROOT / archive["config"]).read_text(
        encoding="utf-8"
    ) == "FROM_FILE=1\n"

    with monkeypatch.context() as mp:
        mp.setattr(
            backups, "_atomic_sqlite_backup",
            lambda dest: (_ for _ in ()).throw(OSError("disk")),
        )
        with pytest.raises(backups.BackupError, match="создать архив"):
            backups.create_data_archive()

    with monkeypatch.context() as mp:
        mp.setattr(
            db_store, "read_config_document",
            lambda key: (_ for _ in ()).throw(ConfigError("bad cfg")),
        )
        with pytest.raises(backups.BackupError, match="создать архив"):
            backups.create_data_archive()


def test_db_config_store_error_branches(db_env, monkeypatch):
    cfg = db_env["config"]
    cfg.write_text("FWTYPE=nftables\n", encoding="utf-8")
    store = DBConfigStore(str(cfg))
    assert store.ensure_initialized() is True

    missing = DBConfigStore(str(cfg), key="nope")
    with pytest.raises(ConfigNotFound):
        missing.read()
    with pytest.raises(ConfigNotFound):
        missing.backup()

    assert DBConfigStore("/host/etc/zapret2/config").display_path == "/etc/zapret2/config"
    assert DBConfigStore(str(cfg)).display_path == str(cfg)

    # unchanged-запись всё равно обновляет runtime
    same = store.write("FWTYPE=nftables\n")
    assert same["content"] == "FWTYPE=nftables\n"

    # ошибка runtime-записи при наличии старого документа -> rollback
    with monkeypatch.context() as m:
        m.setattr(store, "_write_runtime",
                  lambda _c: (_ for _ in ()).throw(RuntimeError("ro")))
        with pytest.raises(ConfigError, match="ro"):
            store.write("FWTYPE=nftables\nCHANGED=1\n")
    assert store.read()["content"] == "FWTYPE=nftables\n"

    # ошибка runtime-записи без старого документа -> удаление документа
    fresh = DBConfigStore(str(cfg), key="fresh")
    with monkeypatch.context() as m:
        m.setattr(fresh, "_write_runtime",
                  lambda _c: (_ for _ in ()).throw(RuntimeError("ro2")))
        with pytest.raises(ConfigError, match="ro2"):
            fresh.write("FWTYPE=nftables\n")
    with pytest.raises(ConfigNotFound):
        fresh.read()

    # ensure_initialized: выключенный DB-режим
    with monkeypatch.context() as m:
        m.setattr(db_store, "enabled", lambda: False)
        assert fresh.ensure_initialized() is False

    # ensure_initialized: битый UTF-8 и слишком большой файл
    bad = db_env["tmp"] / "badcfg"
    bad.write_bytes(b"\xff\xfe")
    with pytest.raises(ConfigError):
        DBConfigStore(str(bad), key="badkey").ensure_initialized()
    big = db_env["tmp"] / "bigcfg"
    big.write_text("x" * 50, encoding="utf-8")
    with pytest.raises(ConfigError):
        DBConfigStore(str(big), key="bigkey", max_bytes=10).ensure_initialized()

    # ensure_initialized: runtime-файл пропал -> восстанавливается из БД
    cfg.unlink()
    assert store.ensure_initialized() is True
    assert cfg.read_text(encoding="utf-8") == "FWTYPE=nftables\n"
