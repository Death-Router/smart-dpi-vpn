"""Дополнительное покрытие DB-импорта пресетов (ошибки/метаданные/remote)."""
from __future__ import annotations

import io
import sqlite3
import zipfile

import pytest

from app import db_store, preset_import_db
from app import presets as preset_mod
from app.config_model import encode_assignment
from app.legacy_presets import migrate_presets
from app.strategies import Strategy, StrategySet, serialize_strategy_set


def make_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.fixture()
def import_env(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    (data_root / "lua").mkdir(parents=True)
    (data_root / "bin").mkdir(parents=True)
    (data_root / "lists").mkdir(parents=True)
    (data_root / "presets" / "local").mkdir(parents=True)
    base_lua = data_root / "lua" / "base.lua"
    base_lua.write_bytes(b"-- base lua\n")
    base_list = data_root / "lists" / "base.txt"
    base_list.write_bytes(b"base.example\n")
    (data_root / "presets" / "local" / "Base.txt").write_text(
        f"--lua-init=@{base_lua}\n--hostlist={base_list}\n"
        "--filter-tcp=443\n--lua-desync=fake:repeats=2\n",
        encoding="utf-8",
    )

    def fake_convert(data: bytes, name: str) -> dict:
        lines = [line.strip() for line in data.decode("utf-8").splitlines() if line.strip()]
        globals_lines = [line for line in lines if line.startswith("--lua-init=")]
        strategies = [line for line in lines if not line.startswith("--lua-init=")]
        return {
            "global_lines": globals_lines,
            "strategies": [{"name": name, "lines": strategies}],
            "ports": {"tcp": "443", "udp": ""},
            "report": "ok",
        }

    monkeypatch.setattr(db_store, "DB_PATH", tmp_path / "zapret2.sqlite3")
    monkeypatch.setattr(db_store, "DATA_ROOT", data_root)
    monkeypatch.setattr(db_store, "MATERIALIZE_DIR", data_root / "current_strategy")
    monkeypatch.setattr(db_store, "convert_preset", fake_convert)
    monkeypatch.setattr("app.presets.DATA_ROOT", data_root)

    seed = StrategySet(
        global_lines=[f"--lua-init=@{base_lua}"],
        strategies=[Strategy("Base", [f"--hostlist={base_list}", "--filter-tcp=443"])],
    )
    cfg = tmp_path / "config"
    cfg.write_text(
        encode_assignment("NFQWS2_OPT", serialize_strategy_set(seed)) + "\n",
        encoding="utf-8",
    )
    report = migrate_presets(
        data_root=data_root,
        config_path=cfg,
        db_path=db_store.DB_PATH,
        replace=True,
        convert_fn=fake_convert,
    )
    assert report["errors"] == []
    return {"data_root": data_root, "tmp_path": tmp_path, "convert": fake_convert}


def _preset_text(lua_rel="new.lua", list_rel="extra.txt", repeats=2):
    return (
        "--lua-init=@/var/lib/zapret2/lua/" + lua_rel + "\n"
        "--hostlist=/var/lib/zapret2/lists/" + list_rel + "\n"
        "--filter-tcp=443\n"
        f"--lua-desync=fake:repeats={repeats}\n"
    )


def test_import_files_db_validations_and_asset_validate(import_env):
    env = import_env
    with pytest.raises(preset_mod.PresetError):
        preset_import_db.import_files_db({})
    orig_files = preset_mod.MAX_ZIP_FILES
    orig_bytes = preset_mod.MAX_ZIP_BYTES
    try:
        preset_mod.MAX_ZIP_FILES = 1
        with pytest.raises(preset_mod.PresetError):
            preset_import_db.import_files_db({
                "presets/a.txt": b"--name=a\n",
                "presets/b.txt": b"--name=b\n",
            })
        preset_mod.MAX_ZIP_FILES = orig_files
        preset_mod.MAX_ZIP_BYTES = 4
        with pytest.raises(preset_mod.PresetError):
            preset_import_db.import_files_db({"presets/a.txt": b"--name=a\n"})
    finally:
        preset_mod.MAX_ZIP_FILES = orig_files
        preset_mod.MAX_ZIP_BYTES = orig_bytes
    with pytest.raises(preset_mod.PresetError):
        preset_import_db.import_files_db({"lua/x.lua": b"-- x\n"})
    with pytest.raises(preset_mod.PresetError, match="lists/bad.txt"):
        preset_import_db.import_files_db({
            "presets/Bad.txt": (
                b"--hostlist=/var/lib/zapret2/lists/bad.txt\n"
            ),
            "lists/bad.txt": b"\xff\xfe\x00bad\n",
        })
    assert env["data_root"].is_dir()

    for kind, rel in (
        ("bogus", "x"),
        ("lua", ""),
        ("lua", "a\\b"),
        ("lua", "/abs.lua"),
        ("lua", "a/../b.lua"),
        ("lua", "C:/x.lua"),
    ):
        with pytest.raises(preset_mod.PresetError):
            preset_import_db._validate_asset_rel(kind, rel)

    preset_import_db._notify(None, "x", "y")


def test_import_files_db_optional_windivert_errors_and_skips(import_env, monkeypatch):
    from app import db_store as ds

    events: list[dict] = []
    archive = make_zip({
        "pack/presets/local/Opt.txt": (
            b"--hostlist-auto=/var/lib/zapret2/lists/auto.txt\n"
            b"--filter-tcp=443\n--lua-desync=fake:repeats=2\n"
        ),
        "pack/presets/local/Miss.txt": (
            b"--lua-init=@/var/lib/zapret2/lua/missing.lua\n"
        ),
        "pack/presets/local/Escape.txt": (
            b"--lua-init=@../escape.lua\n"
        ),
    })
    result = preset_import_db.import_zip_db(
        archive, overwrite=True, progress=events.append, set_id="local",
    )
    assert result["errors"] and len(result["errors"]) == 2
    errors = " ".join(item["error"] for item in result["errors"])
    assert "missing.lua" in errors and "escape.lua" in errors
    assert [item["name"] for item in result["imported"]] == ["Opt"]
    assert any(e["stage"] == "error" for e in events)
    assert any(e["stage"] == "done" for e in events)

    # PresetError со словом «уже существует» в _prepare_preset -> skipped.
    real_prepare = preset_import_db._prepare_preset

    def skip_prepare(*_a, **_kw):
        raise preset_mod.PresetError("уже существует тестовый пропуск")

    monkeypatch.setattr(preset_import_db, "_prepare_preset", skip_prepare)
    skipped = preset_import_db.import_files_db(
        {"presets/local/Test.txt": b"--name=s\n"}, overwrite=True,
    )
    assert skipped["skipped"] and skipped["errors"] == []
    assert "уже существует" in skipped["skipped"][0]["reason"]

    # Неожиданное исключение в _prepare_preset -> errors, не падаем.
    def boom_prepare(*_a, **_kw):
        raise RuntimeError("boom-prepare")

    monkeypatch.setattr(preset_import_db, "_prepare_preset", boom_prepare)
    failed = preset_import_db.import_files_db(
        {"presets/local/Test.txt": b"--name=s\n"}, overwrite=True,
    )
    assert failed["errors"] and "RuntimeError: boom-prepare" in failed["errors"][0]["error"]

    monkeypatch.setattr(preset_import_db, "_prepare_preset", real_prepare)
    # Непредвиденная ошибка в DB-записи откатывает транзакцию.
    real_upsert = ds._upsert_preset

    def broken_upsert(*_a, **_kw):
        raise RuntimeError("upsert fail")

    monkeypatch.setattr(ds, "_upsert_preset", broken_upsert)
    with pytest.raises(RuntimeError, match="upsert fail"):
        preset_import_db.import_files_db(
            {"presets/local/Roll.txt": b"--name=r\n",
             "lua/r.lua": b"-- lua\n"},
            overwrite=True,
        )
    monkeypatch.setattr(ds, "_upsert_preset", real_upsert)

    conn = sqlite3.connect(ds.DB_PATH)
    try:
        assert conn.execute(
            "SELECT 1 FROM presets WHERE name = 'Roll'"
        ).fetchone() is None
        # Ассета из откатившейся транзакции тоже нет.
        assert conn.execute(
            "SELECT 1 FROM asset_files WHERE rel = 'r.lua'"
        ).fetchone() is None
    finally:
        conn.close()


def test_preset_import_assets_plan_and_stage_edges(tmp_path, monkeypatch):
    from app import preset_import_assets as pia

    digest = "a" * 64
    old = "b" * 64
    monkeypatch.setattr(pia, "_sha256_bytes", lambda _data: digest)
    conn = object()  # _asset_hash/_planned_hash замоканы ниже

    # текущего ассета нет: без записи и с записью
    planned: dict = {}
    monkeypatch.setattr(pia, "_asset_hash", lambda *_a, **_kw: None)
    assert pia._plan_asset(conn, planned, "lua", "x.lua", b"x", allow_write=False) == ("x.lua", False)
    assert pia._plan_asset(conn, planned, "lua", "x.lua", b"x", allow_write=True) == ("x.lua", True)
    assert planned[("lua", "x.lua")] == b"x"

    # конфликт в базе: короткий кандидат отсутствует
    planned = {}
    calls = {"n": 0}

    def hashes_short_missing(_conn, kind, rel):
        calls["n"] += 1
        return old if rel == "x.lua" else None

    monkeypatch.setattr(pia, "_asset_hash", hashes_short_missing)
    short_name = f"_presets/{digest[:16]}/x.lua"
    assert pia._plan_asset(conn, planned, "lua", "x.lua", b"x", allow_write=False) == (short_name, False)
    assert pia._plan_asset(conn, planned, "lua", "x.lua", b"x", allow_write=True) == (short_name, True)

    # короткий кандидат уже есть с тем же содержимым
    planned = {}

    def hashes_short_same(_conn, kind, rel):
        if rel == "x.lua":
            return old
        if rel == short_name:
            return digest
        return None

    monkeypatch.setattr(pia, "_asset_hash", hashes_short_same)
    assert pia._plan_asset(conn, planned, "lua", "x.lua", b"x", allow_write=True) == (short_name, False)

    # короткий кандидат занят другим содержимым -> полный digest
    full_name = f"_presets/{digest}/x.lua"
    planned = {}

    def hashes_full(_conn, kind, rel):
        if rel == "x.lua":
            return old
        if rel == short_name:
            return "c" * 64
        return None

    monkeypatch.setattr(pia, "_asset_hash", hashes_full)
    assert pia._plan_asset(conn, planned, "lua", "x.lua", b"x", allow_write=False) == (full_name, False)
    assert pia._plan_asset(conn, planned, "lua", "x.lua", b"x", allow_write=True) == (full_name, True)

    # полный кандидат уже есть с тем же содержимым
    planned = {}

    def hashes_full_same(_conn, kind, rel):
        if rel == "x.lua":
            return old
        if rel == short_name:
            return "c" * 64
        if rel == full_name:
            return digest
        return None

    monkeypatch.setattr(pia, "_asset_hash", hashes_full_same)
    assert pia._plan_asset(conn, planned, "lua", "x.lua", b"x", allow_write=True) == (full_name, False)

    # оба кандидата заняты другим содержимым -> ошибка
    def hashes_full_conflict(_conn, kind, rel):
        if rel == "x.lua":
            return old
        if rel in (short_name, full_name):
            return "c" * 64
        return None

    monkeypatch.setattr(pia, "_asset_hash", hashes_full_conflict)
    with pytest.raises(preset_mod.PresetError):
        pia._plan_asset(conn, {}, "lua", "x.lua", b"x", allow_write=True)

    # _asset_bytes: отсутствие записей и рендер списка
    conn2 = sqlite3.connect(":memory:")
    conn2.row_factory = sqlite3.Row
    conn2.executescript("""
        CREATE TABLE target_list_files (
            rel TEXT, list_id INTEGER, eol TEXT, final_newline INTEGER, line_count INTEGER
        );
        CREATE TABLE target_list_items (list_id INTEGER, position INTEGER, raw_text TEXT);
        CREATE TABLE asset_files (kind TEXT, rel TEXT, blob_hash TEXT);
        CREATE TABLE asset_blobs (hash TEXT, content BLOB);
    """)
    assert pia._asset_bytes(conn2, "lists", "missing.txt") is None
    assert pia._asset_bytes(conn2, "lua", "missing.lua") is None
    conn2.execute("INSERT INTO target_list_files VALUES ('a.txt', 1, 'lf', 1, 2)")
    conn2.executemany(
        "INSERT INTO target_list_items VALUES (1, ?, ?)",
        [(0, "one.example"), (1, "two.example")],
    )
    assert pia._asset_bytes(conn2, "lists", "a.txt") == b"one.example\ntwo.example\n"

    # _stage_asset: кэш, отсутствующий ассет и запись
    stage_root = tmp_path / "stage"
    cache: set = {("lua", "cached.lua")}
    pia._stage_asset(conn2, stage_root, cache, {}, "lua", "cached.lua")
    assert not stage_root.exists()
    pia._stage_asset(conn2, stage_root, set(), {}, "lua", "missing.lua")
    assert not stage_root.exists()
    planned = {("lua", "new.lua"): b"-- lua\n"}
    pia._stage_asset(conn2, stage_root, set(), planned, "lua", "new.lua")
    assert (stage_root / "lua" / "new.lua").read_bytes() == b"-- lua\n"


def test_prepare_preset_skips_windivert_ref(import_env, tmp_path):
    conn = db_store._connect()
    try:
        item, skip = preset_import_db._prepare_preset(
            conn, name="Wind", rel="Wind.txt",
            text="--wf-raw-part=@my.filter\n--filter-tcp=443\n",
            assets={}, planned={}, source_root=str(import_env["data_root"]),
            origin="", existing=None, overwrite=True, validator=None,
            stage_root=tmp_path / "stage", stage_cache=set(), allow_write=True,
        )
    finally:
        conn.close()
    assert skip is None and item is not None
    assert item["text"] == "--wf-raw-part=@my.filter\n--filter-tcp=443\n"


def test_import_files_db_unchanged_origin_updates_metadata(import_env):
    files = {
        "presets/Zeta.txt": _preset_text().encode(),
        "lua/new.lua": b"-- new lua\n",
        "lists/extra.txt": b"extra.example\n",
    }
    first = preset_import_db.import_files_db(
        files, overwrite=True, origin="zui", set_id="zui",
    )
    assert first["updated"] == 1 and first["errors"] == []
    events: list[dict] = []
    second = preset_import_db.import_files_db(
        files, overwrite=True, origin="zui", set_id="zui",
        progress=events.append,
    )
    assert second["unchanged"] == 1 and second["updated"] == 0
    assert any(e["stage"] == "done" for e in events)

    conn = sqlite3.connect(db_store.DB_PATH)
    try:
        row = conn.execute(
            "SELECT id FROM presets WHERE set_id = 'zui' AND name = 'Zeta'"
        ).fetchone()
        assert row is not None
        src = conn.execute(
            "SELECT source_id, source_hash, version_json FROM preset_sources "
            "WHERE preset_id = ?", (row[0],),
        ).fetchone()
        assert src is not None and src[0] == "zui" and src[1]
    finally:
        conn.close()

    # Более старая версия с тем же origin -> skipped (ниже установленной).
    older_files = dict(files)
    older_files["presets/Zeta.txt"] = (
        "# BuiltinVersion: 1.0\n" + _preset_text(repeats=9)
    ).encode()
    newer_files = dict(files)
    newer_files["presets/Zeta.txt"] = (
        "# BuiltinVersion: 2.0\n" + _preset_text(repeats=8)
    ).encode()
    imported_v2 = preset_import_db.import_files_db(
        newer_files, overwrite=True, origin="zui", set_id="zui",
    )
    assert imported_v2["updated"] == 1
    skipped = preset_import_db.import_files_db(
        older_files, overwrite=True, origin="zui", set_id="zui",
    )
    assert skipped["skipped"] and "старее" in skipped["skipped"][0]["reason"]


def test_remote_db_check_and_sync_gaps(import_env, monkeypatch):
    files = {
        "presets/remote/Old.txt": (
            "# BuiltinVersion: 2.0\n--filter-tcp=443\n"
            "--lua-desync=fake:repeats=2\n"
        ).encode(),
        "presets/remote/Legacy.txt": b"--filter-tcp=443\n--lua-desync=fake:repeats=3\n",
        "presets/remote/Bad.txt": b"--filter-tcp=443\n--lua-desync=fake:repeats=4\n",
    }
    monkeypatch.setattr(preset_mod, "_download_remote_zip", lambda url: b"zip")
    monkeypatch.setattr(
        preset_mod, "_extract_source_files",
        lambda data, source: dict(files),
    )

    # sync_remote_db без progress (scaled -> return) и с progress.
    synced = preset_import_db.sync_remote_db("zui", overwrite=True)
    assert synced["source"] == "zui" and synced["errors"] == []
    assert synced["updated"] == 3
    events: list[dict] = []
    synced2 = preset_import_db.sync_remote_db(
        "zui", overwrite=True, progress=events.append,
    )
    assert synced2["unchanged"] == 3
    assert any(e["stage"] == "import" for e in events)
    fractions = [e["fraction"] for e in events if e["fraction"] is not None]
    assert fractions and fractions[-1] == 1.0

    # source_hash fallback: удаляем preset_sources, оставляем presets.source_hash.
    conn = sqlite3.connect(db_store.DB_PATH)
    try:
        conn.execute("DELETE FROM preset_sources")
        conn.commit()
    finally:
        conn.close()
    fallback = preset_import_db.check_remote_db("zui")
    assert fallback["unchanged"] == 3 and fallback["changed"] == 0

    # Legacy-пресет без source_hash: метаданные дописываются после сверки.
    legacy_files = {"presets/remote/Legacy.txt": files["presets/remote/Legacy.txt"]}
    monkeypatch.setattr(
        preset_mod, "_extract_source_files",
        lambda data, source: dict(legacy_files),
    )
    conn = sqlite3.connect(db_store.DB_PATH)
    try:
        row = conn.execute(
            "SELECT id FROM presets WHERE set_id = 'zui' AND name = 'Legacy'"
        ).fetchone()
        conn.execute("DELETE FROM preset_sources WHERE preset_id = ?", (row[0],))
        conn.execute(
            "UPDATE presets SET source_hash = NULL WHERE id = ?", (row[0],),
        )
        conn.commit()
    finally:
        conn.close()
    legacy_check = preset_import_db.check_remote_db("zui")
    assert legacy_check["unchanged"] == 1 and legacy_check["unknown"] == 0
    conn = sqlite3.connect(db_store.DB_PATH)
    try:
        assert conn.execute(
            "SELECT 1 FROM preset_sources WHERE source_id = 'zui'"
        ).fetchone() is not None
    finally:
        conn.close()

    # Более старая версия в check_remote_db -> older.
    v2_old = {"presets/remote/Old.txt": files["presets/remote/Old.txt"]}
    monkeypatch.setattr(
        preset_mod, "_extract_source_files",
        lambda data, source: dict(v2_old),
    )
    preset_import_db.sync_remote_db("zui", overwrite=True)
    older_files = {"presets/remote/Old.txt": (
        "# BuiltinVersion: 1.0\n--filter-tcp=443\n"
        "--lua-desync=fake:repeats=5\n"
    ).encode()}
    monkeypatch.setattr(
        preset_mod, "_extract_source_files",
        lambda data, source: dict(older_files),
    )
    older = preset_import_db.check_remote_db("zui")
    assert older["older"] == 1 and older["changed"] == 0

    # Некорректное имя файла (sources) -> errors в check_remote_db.
    bad_name = {"presets/remote/sources.txt": b"--name=bad\n"}
    monkeypatch.setattr(
        preset_mod, "_extract_source_files",
        lambda data, source: dict(bad_name),
    )
    bad = preset_import_db.check_remote_db("zui")
    assert bad["errors"] == 1
