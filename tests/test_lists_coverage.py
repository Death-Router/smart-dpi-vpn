"""Покрытие app/lists.py: валидация, CRUD списков, бэкапы/корзина, ошибки."""
from __future__ import annotations

from datetime import datetime

import pytest

from app import lists as L


@pytest.fixture()
def env(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    lists_dir = data_root / "lists"
    backup_dir = lists_dir / ".backups"
    trash_dir = lists_dir / ".trash"
    lists_dir.mkdir(parents=True)
    monkeypatch.setattr(L, "DATA_ROOT", data_root)
    monkeypatch.setattr(L, "LISTS_DIR", lists_dir)
    monkeypatch.setattr(L, "BACKUP_DIR", backup_dir)
    monkeypatch.setattr(L, "TRASH_DIR", trash_dir)
    return {"root": data_root, "lists": lists_dir, "backups": backup_dir, "trash": trash_dir}


class FixedDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 25, 12, 0, 0)


def test_is_valid_domain_and_classify():
    assert L._is_valid_domain("example.com")
    assert L._is_valid_domain("*.wild.example.com")
    assert not L._is_valid_domain("bad_tld.123")
    assert not L._is_valid_domain("localhost")
    assert not L._is_valid_domain("-bad.example.com")
    assert L._classify_line("1.2.3.4")[0] == "ip"
    assert L._classify_line("10.0.0.0/8")[0] == "ip"
    assert L._classify_line("example.com")[0] == "domain"
    assert L._classify_line("not a domain") == ("other", "не домен и не IP/CIDR")
    assert L._classify_line("# comment")[0] == "comment"
    assert L._classify_line("  ") [0] == "comment"


def test_validate_content_and_detect_type():
    content = (
        "\n# comment\n; comment2\n1.2.3.4\n10.0.0.0/8\n"
        "example.com\n*.wild.example.com\nnot a domain\n"
    )
    v = L.validate_content(content)
    assert v["ok"] is False and v["error_count"] == 1 and len(v["errors"]) == 1
    assert v["errors"][0]["line"] == 8
    assert v["counts"] == {"lines": 8, "domains": 2, "ips": 2, "comments": 2, "blank": 1}

    many = "\n".join("bad line" for _ in range(130)) + "\n"
    v2 = L.validate_content(many)
    assert v2["error_count"] == 130 and len(v2["errors"]) == L.MAX_ERRORS

    assert L.detect_type("x.txt", "1.2.3.4\n") == "ipset"
    assert L.detect_type("x.txt", "example.com\n") == "hostlist"
    assert L.detect_type("x.txt", "example.com\n1.2.3.4\n") == "mixed"
    assert L.detect_type("my-ipset.txt", "") == "ipset"
    assert L.detect_type("foo.txt", "") == "empty"
    assert L.detect_type("foo.txt", "# comment\n") == "empty"
    assert L._line_count("") == 0
    assert L._line_count("a\nb\n") == 2
    assert L._line_count("a\nb") == 2


def test_safe_name_and_read_text_errors(env, monkeypatch):
    assert L._safe_name("hosts") == "hosts.txt"
    assert L._safe_name("hosts.TXT") == "hosts.TXT"
    for bad in ("", "a/b.txt", "../x.txt", ".txt", "a\x00.txt", "a*b.txt", "a[b].txt"):
        with pytest.raises(L.ListError):
            L._safe_name(bad)

    with pytest.raises(L.ListNotFound):
        L._read_text(env["lists"] / "nope.txt")

    big = env["lists"] / "big.txt"
    big.write_text("x" * 50, encoding="utf-8")
    monkeypatch.setattr(L, "MAX_LIST_BYTES", 10)
    with pytest.raises(L.ListError, match="слишком большой"):
        L._read_text(big)
    monkeypatch.setattr(L, "MAX_LIST_BYTES", 5_000_000)

    directory = env["lists"] / "dir.txt"
    directory.mkdir()
    with pytest.raises(L.ListError, match="Не удалось прочитать"):
        L._read_text(directory)

    def boom(path, data, mode=0o644):
        raise OSError("disk full")
    monkeypatch.setattr(L, "atomic_write_bytes", boom)
    with pytest.raises(L.ListError, match="Не удалось записать"):
        L._atomic_write(env["lists"] / "x.txt", b"x")


def test_list_files_filters_and_missing_dir(env, monkeypatch):
    assert L.list_files() == []
    (env["lists"] / "b.txt").write_text("example.com\n", encoding="utf-8")
    (env["lists"] / "a.txt").write_text("1.2.3.4\n8.8.8.8", encoding="utf-8")
    (env["lists"] / "binary.txt").write_bytes(b"\xff\xfe\x00")
    (env["lists"] / "note.md").write_text("x", encoding="utf-8")
    (env["lists"] / "huge.txt").write_text("x" * 100, encoding="utf-8")
    monkeypatch.setattr(L, "MAX_LIST_BYTES", 50)
    items = L.list_files()
    assert [i["name"] for i in items] == ["a.txt", "b.txt"]
    first = items[0]
    assert first["type"] == "ipset" and first["lines"] == 2 and first["size"] > 0
    assert first["mtime"]
    assert items[1]["type"] == "hostlist"

    monkeypatch.setattr(L, "LISTS_DIR", env["root"] / "missing")
    assert L.list_files() == []


def test_read_save_create_copy_delete(env, monkeypatch):
    with pytest.raises(L.ListNotFound):
        L.read_list("nope")

    created = L.create_list("hosts", "example.com\n1.2.3.4\n")
    assert created["name"] == "hosts.txt" and created["type"] == "mixed"
    assert created["validation"]["ok"] is True
    with pytest.raises(L.ListError, match="уже существует"):
        L.create_list("hosts")
    with pytest.raises(L.ListError, match="нулевые байты"):
        L.create_list("zero", "a\x00b")
    monkeypatch.setattr(L, "MAX_LIST_BYTES", 5)
    with pytest.raises(L.ListError, match="слишком большой"):
        L.create_list("big", "1234567890")
    monkeypatch.setattr(L, "MAX_LIST_BYTES", 5_000_000)
    with pytest.raises(L.ListValidationError):
        L.create_list("bad", "not a domain\n")

    got = L.read_list("hosts")
    assert got["content"] == "example.com\n1.2.3.4\n" and got["lines"] == 2

    same = L.save_list("hosts", "example.com\n1.2.3.4\n")
    assert same["changed"] is False and same["backup"] is None
    with pytest.raises(L.ListValidationError):
        L.save_list("hosts", "bad line\n")
    saved = L.save_list("hosts", "other.example\n", force=True)
    assert saved["changed"] is True and saved["backup"].startswith("hosts.txt.")
    assert list(env["backups"].glob("hosts.txt.*"))

    fresh = L.save_list("fresh", "fresh.example\n")
    assert fresh["changed"] is True and fresh["backup"] is None

    with pytest.raises(L.ListError, match="нулевые байты"):
        L.save_list("hosts", "x\x00")
    monkeypatch.setattr(L, "MAX_LIST_BYTES", 5)
    with pytest.raises(L.ListError, match="слишком большой"):
        L.save_list("hosts", "1234567890")
    monkeypatch.setattr(L, "MAX_LIST_BYTES", 5_000_000)

    with pytest.raises(L.ListNotFound):
        L.copy_list("nope", "dest")
    with pytest.raises(L.ListError, match="уже существует"):
        L.copy_list("hosts", "fresh")
    copied = L.copy_list("hosts", "copy-of-hosts")
    assert copied["name"] == "copy-of-hosts.txt" and copied["content"] == "other.example\n"

    with pytest.raises(L.ListNotFound):
        L.delete_list("nope")
    L.delete_list("copy-of-hosts")
    assert not (env["lists"] / "copy-of-hosts.txt").exists()
    trash = list(env["trash"].iterdir())
    assert len(trash) == 1 and trash[0].name.endswith("-copy-of-hosts.txt")
    assert trash[0].read_text(encoding="utf-8") == "other.example\n"


def test_backup_and_trash_collisions_with_fixed_time(env, monkeypatch):
    monkeypatch.setattr(L, "datetime", FixedDateTime)
    L.create_list("hosts", "a.example\n")
    first = L.save_list("hosts", "b.example\n")
    second = L.save_list("hosts", "c.example\n")
    assert first["backup"] == "hosts.txt.20261225-120000"
    assert second["backup"] == "hosts.txt.20261225-120000-1"

    L.delete_list("hosts")
    L.create_list("hosts", "d.example\n")
    L.delete_list("hosts")
    names = sorted(p.name for p in env["trash"].iterdir())
    assert names == ["20261225-120000-1-hosts.txt", "20261225-120000-hosts.txt"]
