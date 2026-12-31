"""Дополнительное покрытие файловых legacy-функций app/presets.py."""
from __future__ import annotations

import json

import pytest

from app import presets


def _env(tmp_path, monkeypatch):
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
    return data


def test_delete_copy_active_and_errors(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    presets.save_preset("p1", "--name=s1\n")
    presets.set_active("p1")
    assert presets.get_active() == "local/p1"

    copied = presets.copy_preset("p1", "p2")
    assert copied["name"] == "p2" and copied["content"] == "--name=s1\n"
    assert presets._read_meta("p2").get("copied_from") == "local/p1"
    with pytest.raises(presets.PresetError):
        presets.copy_preset("p1", "p2")
    with pytest.raises(presets.PresetNotFound):
        presets.copy_preset("missing", "x")

    presets.delete_preset("p1")
    assert presets.get_active() is None
    assert list(presets.TRASH_DIR.iterdir())
    with pytest.raises(presets.PresetNotFound):
        presets.delete_preset("missing")
    presets.clear_active()
    assert presets.get_active() is None


def test_legacy_flat_migration_reassign_and_list_sets(tmp_path, monkeypatch):
    data = _env(tmp_path, monkeypatch)
    presets_dir = data / "presets"
    (presets_dir / "Old.txt").write_text("--name=s1\n", encoding="utf-8")
    (presets_dir / "Old.json").write_text(
        json.dumps({"origin": "zapretgui", "imported_at": "x"}), encoding="utf-8"
    )
    presets.STATE_FILE.write_text(json.dumps({"active": "Old"}), encoding="utf-8")
    presets.ensure_layout()
    assert (presets_dir / "zapretgui" / "Old.txt").is_file()
    assert presets.get_active() == "zapretgui/Old"
    sets = {s["id"]: s["count"] for s in presets.list_sets()}
    assert sets["zapretgui"] == 1

    # legacy meta без origin, но с одним source_hashes → переносится в этот набор
    local = presets_dir / "local"
    local.mkdir(parents=True, exist_ok=True)
    (local / "Moved.txt").write_text("--name=s2\n", encoding="utf-8")
    (local / "Moved.json").write_text(
        json.dumps({"source_hashes": {"magisk-zapret2": {"hash": "x"}}}),
        encoding="utf-8",
    )
    presets.STATE_FILE.write_text(json.dumps({"active": "local/Moved"}), encoding="utf-8")
    presets._reassign_legacy_sets()
    assert (presets_dir / "magisk-zapret2" / "Moved.txt").is_file()
    assert presets.get_active() == "magisk-zapret2/Moved"
    assert presets._infer_set({}) == "local"
    assert presets._legacy_meta("no-such") == {}


def test_rewrite_against_existing_and_optional_assets(tmp_path, monkeypatch):
    data = _env(tmp_path, monkeypatch)
    assert presets._rewrite_against_existing("--hostlist=lists/a.txt\n", {}) is None
    optional = presets._rewrite_against_existing("--hostlist-auto=lists/auto.txt\n", {})
    assert optional is not None
    assert str(data / "lists" / "auto.txt") in optional
    wind = "--wf-raw-part=@windivert.filter\n"
    assert presets._rewrite_against_existing(wind, {}) == wind

    target = data / "lists" / "a.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"old")
    assets = {("lists", "a.txt"): b"new"}
    rewritten = presets._rewrite_against_existing("--hostlist=lists/a.txt\n", assets)
    assert rewritten is not None and "_presets/" in rewritten
    target.write_bytes(b"new")
    rewritten2 = presets._rewrite_against_existing("--hostlist=lists/a.txt\n", assets)
    assert rewritten2 is not None and "_presets/" not in rewritten2


def test_check_remote_presets_unknown_and_progress(tmp_path, monkeypatch):
    import io
    import zipfile

    _env(tmp_path, monkeypatch)
    source = "zapret2-youtube-discord"
    local = presets.preset_path("Unknown", source)
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text("--name=old\n", encoding="utf-8")
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("repo-main/presets/Unknown.txt", "--hostlist=lists/missing.txt\n")
    monkeypatch.setattr(
        presets, "_download_remote_zip",
        lambda url, timeout=45.0: archive.getvalue(),
    )
    events: list[dict] = []
    result = presets.check_remote_presets(source, progress=events.append)
    assert result["unknown"] == 1
    assert any(e["stage"] == "compare" for e in events)


def test_import_optional_and_conflict_assets(tmp_path, monkeypatch):
    data = _env(tmp_path, monkeypatch)
    (data / "lists").mkdir()
    (data / "lists" / "conf.txt").write_bytes(b"old.example\n")
    files = {
        "presets/opt.txt": (
            b"--hostlist-auto=lists/auto.txt --wf-raw-part=@w.filter\n"
        ),
        "presets/conf.txt": b"--hostlist=lists/conf.txt\n",
        "lists/conf.txt": b"new.example\n",
    }
    result = presets.import_tree(files, overwrite=True)
    assert result["errors"] == []
    opt = presets.preset_path("opt").read_text(encoding="utf-8")
    assert str(data / "lists" / "auto.txt") in opt
    conf = presets.preset_path("conf").read_text(encoding="utf-8")
    assert "_presets/" in conf


def test_download_and_extract_source_errors(tmp_path, monkeypatch):
    import io

    _env(tmp_path, monkeypatch)
    monkeypatch.setattr(presets, "MAX_ZIP_BYTES", 10)
    with pytest.raises(presets.PresetError):
        presets._extract_source_files(b"x" * 20, {})
    with pytest.raises(presets.PresetError):
        presets._extract_source_files(b"not zip", {})

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(
        presets.urllib.request, "urlopen",
        lambda request, timeout=45.0: Resp(b"x" * 20),
    )
    monkeypatch.setattr(presets.time, "sleep", lambda _s: None)
    with pytest.raises(presets.PresetError):
        presets._download_remote_zip("https://example.test/a.zip")


def test_import_tree_alias_oserror_and_origin_meta_backfill(tmp_path, monkeypatch):
    data = _env(tmp_path, monkeypatch)
    lists = data / "lists"
    lists.mkdir()
    (lists / "real.txt").write_bytes(b"example.com\n")

    # Алиас list-<name> подхватывает существующий lists/<name>.
    res = presets.import_tree(
        {"presets/Alias.txt": b"--hostlist=lists/list-real.txt\n--filter-tcp=443\n"},
        overwrite=True,
    )
    assert res["errors"] == [] and res["imported"]
    content = presets.preset_path("Alias").read_text(encoding="utf-8")
    assert "real.txt" in content and "list-real.txt" not in content

    # OSError при чтении существующего ассета и кандидата конфликта.
    (lists / "conf.txt").write_bytes(b"old.example\n")
    files = {
        "presets/Conflict.txt": b"--hostlist=lists/conf.txt\n--filter-tcp=443\n",
        "lists/conf.txt": b"new.example\n",
    }
    orig_read_bytes = presets.Path.read_bytes

    def read_bytes_oserror(self):
        if self.name == "conf.txt":
            raise OSError("read fail")
        return orig_read_bytes(self)

    with monkeypatch.context() as m:
        m.setattr(presets.Path, "read_bytes", read_bytes_oserror)
        conflict = presets.import_tree(files, overwrite=True)
        # повторный импорт: кандидат уже существует, чтение тоже падает
        conflict2 = presets.import_tree(files, overwrite=True)
    assert conflict["errors"] == [] and conflict2["errors"] == []
    assert "_presets/" in presets.preset_path("Conflict").read_text(
        encoding="utf-8",
    )

    # OSError при чтении существующего пресета (unchanged-проверка).
    presets.import_tree(
        {"presets/NoAssets.txt": b"--filter-tcp=443\n"}, overwrite=True,
    )
    orig_read_text = presets.Path.read_text

    def read_text_oserror(self, *args, **kwargs):
        if self.name == "NoAssets.txt":
            raise OSError("preset read fail")
        return orig_read_text(self, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(presets.Path, "read_text", read_text_oserror)
        again = presets.import_tree(
            {"presets/NoAssets.txt": b"--filter-tcp=443\n"}, overwrite=True,
        )
    assert again["unchanged"] == 0 and again["imported"]

    # OSError при удалении временного ассета во время rollback.
    rollback_files = {
        "presets/Rollback.txt": b"--hostlist=lists/rb.txt\n--filter-tcp=443\n",
        "lists/rb.txt": b"rb.example\n",
    }

    def bad_validator(_name, _content):
        raise RuntimeError("validator boom")

    with monkeypatch.context() as m:
        m.setattr(presets.Path, "unlink",
                  lambda *_a, **_kw: (_ for _ in ()).throw(OSError("busy")))
        with pytest.raises(RuntimeError, match="validator boom"):
            presets.import_tree(
                rollback_files, overwrite=True, validator=bad_validator,
            )

    # unchanged + origin: дописываются hashes/versions в метаданные.
    presets.import_tree(
        {"presets/MetaOnly.txt": b"--filter-tcp=443\n"}, overwrite=True,
    )
    synced = presets.import_tree(
        {"presets/MetaOnly.txt": b"--filter-tcp=443\n"},
        overwrite=True, origin="zui",
    )
    assert synced["unchanged"] == 1
    meta = presets._read_meta("MetaOnly")
    assert meta["source_hashes"]["zui"]
    assert meta["source_versions"]["zui"]["hash"] == meta["source_hashes"]["zui"]


def test_check_remote_presets_reports_older_version(tmp_path, monkeypatch):
    import io
    import zipfile

    _env(tmp_path, monkeypatch)
    source = "zapret2-youtube-discord"
    path = presets.preset_path("OldCheck", source)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# BuiltinVersion: 9.0\n--name=old\n", encoding="utf-8")
    presets._write_meta(
        "OldCheck",
        {
            "source_hashes": {source: "different"},
            "source_versions": {source: {"builtin": "9.0", "modified": "", "hash": "different"}},
        },
        source,
    )
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(
            "repo-main/presets/OldCheck.txt",
            "# BuiltinVersion: 1.0\n--name=remote\n",
        )
    monkeypatch.setattr(
        presets, "_download_remote_zip",
        lambda url, timeout=45.0: archive.getvalue(),
    )
    result = presets.check_remote_presets(source)
    assert result["older"] == 1


def test_import_tree_validations_rollback_and_older(tmp_path, monkeypatch):
    data = _env(tmp_path, monkeypatch)
    with pytest.raises(presets.PresetError):
        presets.import_tree({})
    monkeypatch.setattr(presets, "MAX_ZIP_FILES", 1)
    with pytest.raises(presets.PresetError):
        presets.import_tree({"presets/a.txt": b"--name=a", "presets/b.txt": b"--name=b"})
    monkeypatch.setattr(presets, "MAX_ZIP_FILES", 100)
    orig_bytes = presets.MAX_ZIP_BYTES
    monkeypatch.setattr(presets, "MAX_ZIP_BYTES", 4)
    with pytest.raises(presets.PresetError):
        presets.import_tree({"presets/a.txt": b"--name=aa"})
    monkeypatch.setattr(presets, "MAX_ZIP_BYTES", orig_bytes)

    # validator падает -> созданные ассеты откатываются
    files = {"presets/v.txt": b"--hostlist=lists/v.txt\n", "lists/v.txt": b"x\n"}
    with pytest.raises(RuntimeError):
        presets.import_tree(files, validator=lambda _n, _c: (_ for _ in ()).throw(RuntimeError("bad")))
    assert not (data / "lists" / "v.txt").exists()

    # ошибка валидатора PresetError попадает в errors
    res = presets.import_tree(
        files,
        validator=lambda _n, _c: (_ for _ in ()).throw(presets.PresetError("bad preset")),
    )
    assert res["errors"] and res["imported"] == []

    # импорт с origin и более старой версией -> skipped (older)
    first = presets.import_tree(
        {"presets/OldImp.txt": b"# BuiltinVersion: 2.0\n--name=s1\n"},
        overwrite=True, origin="zapret2-youtube-discord",
    )
    assert first["imported"]
    older = presets.import_tree(
        {"presets/OldImp.txt": b"# BuiltinVersion: 1.0\n--name=s1\n"},
        overwrite=True, origin="zapret2-youtube-discord",
    )
    assert older["skipped"] and "старее" in older["skipped"][0]["reason"]
    # существующий пресет без overwrite -> skipped
    skipped = presets.import_tree(
        {"presets/OldImp.txt": b"# BuiltinVersion: 2.0\n--name=s1\n"},
        overwrite=False,
    )
    assert skipped["skipped"]


def test_list_presets_missing_dir_and_classify_other(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    monkeypatch.setattr(presets, "PRESETS_DIR", tmp_path / "missing")
    assert presets.list_presets() == []
    presets_map, assets = presets._classify_files({
        "repo/x/presets/a.txt": b"--name=a\r\n",
        "repo/x/lua/t.lua": b"-- lua",
        "repo/x/other.txt": b"x",
    })
    assert presets_map == {"a.txt": "--name=a\n"}
    assert assets == {("lua", "t.lua"): b"-- lua"}


def test_zip_helpers_classify_and_version_errors(tmp_path, monkeypatch):
    import io
    import zipfile

    _env(tmp_path, monkeypatch)
    with pytest.raises(presets.PresetError):
        presets._zip_parts("../escape.txt")
    with pytest.raises(presets.PresetError):
        presets._zip_parts("/etc/passwd")
    with pytest.raises(presets.PresetError):
        presets._classify_files({"presets/bad.txt": b"\xff\xfe"})

    monkeypatch.setattr(presets, "MAX_ZIP_BYTES", 8)
    with pytest.raises(presets.PresetError):
        presets._read_zip_files(b"x" * 20)
    with pytest.raises(presets.PresetError):
        presets._read_zip_files(b"not zip")
    monkeypatch.setattr(presets, "MAX_ZIP_FILES", 1)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.txt", b"1")
        zf.writestr("b.txt", b"2")
    with pytest.raises(presets.PresetError):
        presets._read_zip_files(buf.getvalue())

    buf2 = io.BytesIO()
    with zipfile.ZipFile(buf2, "w") as zf:
        info = zipfile.ZipInfo("link.txt")
        info.external_attr = 0o120777 << 16
        zf.writestr(info, b"x")
    monkeypatch.setattr(presets, "MAX_ZIP_FILES", 100)
    with pytest.raises(presets.PresetError):
        presets._read_zip_files(buf2.getvalue())

    assert presets._find_asset({("lists", "a/b.txt"): b"x"}, "lists", "a/b.txt") == b"x"
    assert presets._find_asset({("lists", "one/x.txt"): b"x"}, "lists", "two/x.txt") == b"x"
    assert presets._find_asset(
        {("lists", "a/x.txt"): b"1", ("lists", "b/x.txt"): b"2"}, "lists", "c/x.txt"
    ) is None
    assert presets._unique_name("x" * presets.MAX_PRESET_NAME_LEN, {"x" * presets.MAX_PRESET_NAME_LEN}).endswith("-2")
    assert presets._parse_version_date("not-a-date") is None
    assert presets._parse_version_numbers("no digits") is None
    text = "--hostlist=lists/../../escape.txt\n"
    assert presets.check_assets(text)
    assert presets.asset_details(text)[0]["exists"] is False


def test_save_delete_validations_and_read_missing(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    with pytest.raises(presets.PresetError):
        presets.save_preset("x", "bad\x00")
    with pytest.raises(presets.PresetError):
        presets.save_preset("x", "x" * (presets.MAX_PRESET_BYTES + 1))
    with pytest.raises(presets.PresetError):
        presets.save_preset("x", "   ")
    with pytest.raises(presets.PresetNotFound):
        presets.read_preset("missing")
    with pytest.raises(presets.PresetError):
        presets._zip_parts("C:/evil.txt")
