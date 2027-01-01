"""Обновление дат проверки DNS-серверов по времени мониторинга."""
from __future__ import annotations

import json
import sqlite3

from app import db_dns, db_store


def _make_db(tmp_path, monkeypatch):
    path = tmp_path / "zapret2.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE dns_servers ("
        "id TEXT PRIMARY KEY, last_check_json TEXT, updated_at TEXT)"
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(db_store, "DB_PATH", path)
    return path


def _insert(path, sid, check):
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO dns_servers(id, last_check_json, updated_at) VALUES (?, ?, ?)",
        (sid, json.dumps(check) if check is not None else None, "old"),
    )
    conn.commit()
    conn.close()


def _row(path, sid):
    conn = sqlite3.connect(path)
    try:
        row = conn.execute(
            "SELECT last_check_json, updated_at FROM dns_servers WHERE id = ?",
            (sid,),
        ).fetchone()
    finally:
        conn.close()
    return row


def test_touch_last_check_updates_only_older_existing_checks(tmp_path, monkeypatch):
    path = _make_db(tmp_path, monkeypatch)
    old = {"at": 100, "ok": True, "ms": 42, "results": [{"ip": "1.1.1.1"}]}
    new = {"at": 300, "ok": True, "ms": 10}
    _insert(path, "old", old)
    _insert(path, "new", new)
    _insert(path, "empty", None)

    changed = db_dns.dns_touch_last_check("1970-01-01T00:03:20+00:00")  # at=200
    assert changed == 1
    saved = json.loads(_row(path, "old")[0])
    assert saved["at"] == 200
    assert saved["ms"] == 42 and saved["results"] == old["results"]
    assert _row(path, "old")[1] != "old"
    assert json.loads(_row(path, "new")[0]) == new
    assert _row(path, "empty") == (None, "old")

    # Повторное время и мусор ничего не меняют.
    assert db_dns.dns_touch_last_check("1970-01-01T00:03:20+00:00") == 0
    assert db_dns.dns_touch_last_check("not-a-date") == 0
    assert db_dns.dns_touch_last_check(None) == 0


def test_touch_last_check_accepts_epoch_and_missing_db(tmp_path, monkeypatch):
    path = _make_db(tmp_path, monkeypatch)
    _insert(path, "s1", {"at": 10, "ok": True})
    assert db_dns.dns_touch_last_check(1700000000) == 1
    assert json.loads(_row(path, "s1")[0])["at"] == 1700000000

    monkeypatch.setattr(db_store, "DB_PATH", tmp_path / "missing.sqlite3")
    assert db_dns.dns_touch_last_check(1800000000) == 0


def test_touch_last_check_bad_json_and_missing_table(tmp_path, monkeypatch):
    path = _make_db(tmp_path, monkeypatch)
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO dns_servers(id, last_check_json, updated_at) VALUES (?, ?, ?)",
        ("bad", "{broken", "old"),
    )
    conn.commit()
    conn.close()
    assert db_dns.dns_touch_last_check(1700000000) == 0
    assert _row(path, "bad")[0] == "{broken"

    empty = tmp_path / "empty.sqlite3"
    sqlite3.connect(empty).close()
    monkeypatch.setattr(db_store, "DB_PATH", empty)
    assert db_dns.dns_touch_last_check(1700000000) == 0
