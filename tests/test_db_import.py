"""Импорт пресетов из ZIP/сети напрямую в SQLite (без файлового хранилища)."""
from __future__ import annotations

import io
import sqlite3
import zipfile
from pathlib import Path

import pytest

from app import db_store, preset_import_db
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


def test_import_zip_writes_only_db_and_validates_staging(import_env):
    env = import_env
    validator_calls: list[tuple[str, list[Path]]] = []

    def validator(name: str, content: str) -> None:
        paths = []
        for line in content.splitlines():
            if line.startswith("--lua-init=@"):
                paths.append(Path(line.split("@", 1)[1]))
            elif line.startswith("--hostlist="):
                paths.append(Path(line.split("=", 1)[1]))
        assert paths and all(path.is_file() for path in paths)
        validator_calls.append((name, paths))

    archive = make_zip({
        "pack/presets/local/Test.txt": _preset_text().encode(),
        "pack/lua/new.lua": b"-- new lua\n",
        "pack/lists/extra.txt": b"extra.example\nsecond.example\n",
    })
    result = preset_import_db.import_zip_db(
        archive, overwrite=False, validator=validator, set_id="local",
    )
    assert result["errors"] == []
    assert result["skipped"] == []
    assert result["updated"] == 1
    assert [item["name"] for item in result["imported"]] == ["Test"]
    assert validator_calls and validator_calls[0][0] == "Test"

    # Файлы не попали в legacy-хранилище.
    data_root = env["data_root"]
    assert not (data_root / "lua" / "new.lua").exists()
    assert not (data_root / "lists" / "extra.txt").exists()

    conn = sqlite3.connect(db_store.DB_PATH)
    try:
        assert conn.execute(
            "SELECT 1 FROM asset_files WHERE kind='lua' AND rel='new.lua'"
        ).fetchone() is not None
        assert conn.execute(
            "SELECT source_sha256 FROM target_list_files WHERE rel='extra.txt'"
        ).fetchone() is not None
    finally:
        conn.close()

    info = db_store.read_preset("Test", "local")
    assert info["missing"] == []
    assert "extra.txt" in info["content"]
    assert "new.lua" in info["content"]
    assert info["strategies"] == 1

    # Повторный импорт без overwrite — skip.
    again = preset_import_db.import_zip_db(archive, overwrite=False, set_id="local")
    assert again["imported"] == []
    assert len(again["skipped"]) == 1
    assert "уже существует" in again["skipped"][0]["reason"]

    # С overwrite и тем же содержимым — unchanged.
    same = preset_import_db.import_zip_db(archive, overwrite=True, set_id="local")
    assert same["unchanged"] == 1 and same["updated"] == 0

    # С overwrite и новым содержимым — обновление только в БД.
    changed_archive = make_zip({
        "pack/presets/local/Test.txt": _preset_text(repeats=5).encode(),
        "pack/lua/new.lua": b"-- new lua\n",
        "pack/lists/extra.txt": b"extra.example\nsecond.example\n",
    })
    changed = preset_import_db.import_zip_db(
        changed_archive, overwrite=True, validator=validator, set_id="local",
    )
    assert changed["updated"] == 1
    assert "repeats=5" in db_store.read_preset("Test", "local")["content"]
    assert not (data_root / "lua" / "new.lua").exists()


def test_check_remote_db_compares_db_metadata(import_env, monkeypatch):
    from app import presets as preset_mod

    files = {
        "presets/Zeta.txt": _preset_text().encode(),
        "lua/new.lua": b"-- new lua\n",
        "lists/extra.txt": b"extra.example\n",
    }
    monkeypatch.setattr(preset_mod, "_download_remote_zip", lambda url: b"zip")
    monkeypatch.setattr(
        preset_mod, "_extract_source_files", lambda data, source: files
    )

    first = preset_import_db.check_remote_db("zui")
    assert first["new"] == 1 and first["changed"] == 0

    imported = preset_import_db.import_files_db(
        files, overwrite=True, origin="zui", set_id="zui",
    )
    assert imported["errors"] == []
    assert db_store.read_preset("Zeta", "zui")["missing"] == []

    second = preset_import_db.check_remote_db("zui")
    assert second["unchanged"] == 1 and second["changed"] == 0

    files["presets/Zeta.txt"] = _preset_text(repeats=7).encode()
    third = preset_import_db.check_remote_db("zui")
    assert third["changed"] == 1 and third["unchanged"] == 0


def test_import_asset_conflict_creates_db_isolated_copy(import_env):
    archive = make_zip({
        "pack/presets/local/Test.txt": _preset_text(list_rel="extra.txt").encode(),
        "pack/lua/new.lua": b"-- lua one\n",
        "pack/lists/extra.txt": b"one.example\n",
    })
    first = preset_import_db.import_zip_db(archive, set_id="local")
    assert first["errors"] == []
    content1 = db_store.read_preset("Test", "local")["content"].replace("\\", "/")
    assert "lists/extra.txt" in content1 and "_presets/" not in content1

    # Другой архив с тем же именем списка, но другим содержимым.
    archive2 = make_zip({
        "pack/presets/local/Test.txt": _preset_text(list_rel="extra.txt").encode(),
        "pack/lua/new.lua": b"-- lua two\n",
        "pack/lists/extra.txt": b"two.example\n",
    })
    second = preset_import_db.import_zip_db(archive2, overwrite=True, set_id="local")
    assert second["errors"] == []
    content2 = db_store.read_preset("Test", "local")["content"].replace("\\", "/")
    assert "lists/extra.txt" not in content2
    assert "_presets/" in content2
    # Первый список остался в БД без изменений.
    assert "_presets/" not in content1
