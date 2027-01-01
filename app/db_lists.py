"""Списки целей (hostlist/ipset) в SQLite."""
from __future__ import annotations

import sqlite3

from app import db, db_migrate
from app import lists as lists_mod
from app.db_store import (
    _connect,
    _invalidate_cache,
    _now,
    refresh_materialized_working,
)
from app.lists import ListError, ListNotFound, ListValidationError

# --- списки ---------------------------------------------------------------

def _safe_list_name(name: str) -> str:
    return lists_mod._safe_name(name)


def _list_row(conn: sqlite3.Connection, name: str) -> sqlite3.Row:
    safe = _safe_list_name(name)
    row = conn.execute(
        """
        SELECT f.id, f.rel, f.list_id, f.source_sha256, f.size, f.line_count,
               f.item_count, f.comment_count, f.eol, f.final_newline,
               f.updated_at, l.format, l.content AS list_content
        FROM target_list_files f JOIN target_lists l ON l.id = f.list_id
        WHERE f.rel = ?
        """,
        (safe,),
    ).fetchone()
    if row is None:
        raise ListNotFound(f"Список не найден: {name}")
    return row


def _list_content(conn: sqlite3.Connection, row: sqlite3.Row) -> str:
    del conn
    return str(row["list_content"])


def _list_payload(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    content = _list_content(conn, row)
    data = content.encode("utf-8")
    return {
        "name": row["rel"],
        "content": content,
        "size": len(data),
        "lines": int(row["line_count"]),
        "type": row["format"],
        "mtime": row["updated_at"],
        "validation": lists_mod.validate_content(content),
        "items": int(row["item_count"]),
        "comments": int(row["comment_count"]),
        "sha256": row["source_sha256"],
        "backend": "sqlite",
    }


def list_files() -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT f.rel, f.size, f.line_count, f.item_count, f.comment_count,
                   f.updated_at, l.format, f.list_id
            FROM target_list_files f JOIN target_lists l ON l.id = f.list_id
            WHERE f.rel NOT LIKE '%/%'
            ORDER BY lower(f.rel)
            """
        ).fetchall()
        return [
            {
                "name": row["rel"],
                "size": int(row["size"]),
                "lines": int(row["line_count"]),
                "type": row["format"],
                "mtime": row["updated_at"],
                "items": int(row["item_count"]),
                "comments": int(row["comment_count"]),
            }
            for row in rows
        ]
    finally:
        conn.close()


def read_list(name: str) -> dict:
    conn = _connect()
    try:
        return _list_payload(conn, _list_row(conn, name))
    finally:
        conn.close()


def _sync_list_bytes(
    conn: sqlite3.Connection, rel: str, data: bytes, source_path: str | None
) -> int:
    parsed = db_migrate._parse_list_file(data, rel)
    list_id = db_migrate._store_parsed_list(conn, rel, parsed, source_path)
    conn.execute(
        "DELETE FROM target_lists WHERE id NOT IN (SELECT list_id FROM target_list_files)"
    )
    return list_id


def _validate_list_input(content: str) -> bytes:
    if "\x00" in content:
        raise ListError("Список содержит нулевые байты")
    data = content.encode("utf-8")
    if len(data) > lists_mod.MAX_LIST_BYTES:
        raise ListError("Список слишком большой (максимум 5 МБ)")
    return data


def save_list(name: str, content: str, force: bool = False) -> dict:
    safe = _safe_list_name(name)
    data = _validate_list_input(content)
    validation = lists_mod.validate_content(content)
    if not validation["ok"] and not force:
        raise ListValidationError(validation)
    conn = _connect()
    try:
        unchanged_payload = None
        with db.transaction(conn):
            row = _list_row(conn, safe)
            original = _list_content(conn, row)
            if original == content:
                unchanged_payload = {
                    **_list_payload(conn, row), "changed": False, "backup": None,
                }
            else:
                now = _now()
                conn.execute(
                    """
                    INSERT INTO list_revisions(rel, created_at, content, reason)
                    VALUES (?, ?, ?, 'save')
                    """,
                    (safe, now, original),
                )
                conn.execute(
                    """
                    DELETE FROM list_revisions
                    WHERE rel = ? AND id NOT IN (
                        SELECT id FROM list_revisions WHERE rel = ?
                        ORDER BY id DESC LIMIT 10
                    )
                    """,
                    (safe, safe),
                )
                _sync_list_bytes(conn, safe, data, None)
        if unchanged_payload is not None:
            return unchanged_payload
        try:
            refresh_materialized_working()
        except Exception as exc:  # noqa: BLE001
            raise ListError(
                f"Список сохранён, но не материализован: {exc}"
            ) from exc
        payload = _list_payload(conn, _list_row(conn, safe))
    finally:
        conn.close()
    return {**payload, "changed": True, "backup": None}


def create_list(name: str, content: str = "") -> dict:
    safe = _safe_list_name(name)
    data = _validate_list_input(content)
    validation = lists_mod.validate_content(content)
    if not validation["ok"]:
        raise ListValidationError(validation)
    conn = _connect()
    try:
        with db.transaction(conn):
            exists = conn.execute(
                "SELECT 1 FROM target_list_files WHERE rel = ?", (safe,)
            ).fetchone()
            if exists is not None:
                raise ListError(f"Список уже существует: {safe}")
            _sync_list_bytes(conn, safe, data, None)
        payload = _list_payload(conn, _list_row(conn, safe))
    finally:
        conn.close()
    _invalidate_cache()
    return payload


def copy_list(name: str, new_name: str) -> dict:
    safe_source = _safe_list_name(name)
    safe_target = _safe_list_name(new_name)
    conn = _connect()
    try:
        with db.transaction(conn):
            source_row = _list_row(conn, safe_source)
            exists = conn.execute(
                "SELECT 1 FROM target_list_files WHERE rel = ?", (safe_target,)
            ).fetchone()
            if exists is not None:
                raise ListError(f"Список уже существует: {safe_target}")
            content = _list_content(conn, source_row)
            _sync_list_bytes(conn, safe_target, content.encode("utf-8"), None)
        payload = _list_payload(conn, _list_row(conn, safe_target))
    finally:
        conn.close()
    _invalidate_cache()
    return payload


def delete_list(name: str) -> None:
    safe = _safe_list_name(name)
    conn = _connect()
    try:
        with db.transaction(conn):
            row = _list_row(conn, safe)
            content = _list_content(conn, row)
            now = _now()
            conn.execute(
                """
                INSERT INTO list_revisions(rel, created_at, content, reason)
                VALUES (?, ?, ?, 'delete')
                """,
                (safe, now, content),
            )
            conn.execute(
                """
                DELETE FROM list_revisions
                WHERE rel = ? AND id NOT IN (
                    SELECT id FROM list_revisions WHERE rel = ?
                    ORDER BY id DESC LIMIT 10
                )
                """,
                (safe, safe),
            )
            conn.execute("DELETE FROM target_list_files WHERE id = ?", (int(row["id"]),))
            conn.execute(
                "DELETE FROM target_lists WHERE id NOT IN (SELECT list_id FROM target_list_files)"
            )
    finally:
        conn.close()
    _invalidate_cache()
