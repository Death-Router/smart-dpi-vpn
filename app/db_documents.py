"""Конфиг-документы и их ревизии в SQLite (app/db_store facade)."""
from __future__ import annotations

from app import db
from app.db_store import _connect, _invalidate_cache, _now

# --- конфиг-документ и ревизии ---------------------------------------------

def read_config_document(key: str = "config") -> dict | None:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT content, updated_at FROM documents WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        return {
            "key": key,
            "content": row["content"],
            "updated_at": row["updated_at"],
        }
    finally:
        conn.close()


def save_config_document(
    content: str,
    *,
    key: str = "config",
    reason: str = "save",
    backup: bool = True,
    keep: int = 20,
) -> dict:
    now = _now()
    conn = _connect()
    try:
        with db.transaction(conn):
            old = conn.execute(
                "SELECT content FROM documents WHERE key = ?", (key,)
            ).fetchone()
            revision_id = None
            if backup and old is not None and old["content"] != content:
                cur = conn.execute(
                    """
                    INSERT INTO document_revisions(key, created_at, content, reason)
                    VALUES (?, ?, ?, ?)
                    """,
                    (key, now, old["content"], reason),
                )
                revision_id = int(cur.lastrowid or 0)
                conn.execute(
                    """
                    DELETE FROM document_revisions
                    WHERE key = ? AND id NOT IN (
                        SELECT id FROM document_revisions WHERE key = ?
                        ORDER BY id DESC LIMIT ?
                    )
                    """,
                    (key, key, max(1, keep)),
                )
            conn.execute(
                """
                INSERT INTO documents(key, content, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    content = excluded.content,
                    updated_at = excluded.updated_at
                """,
                (key, content, now),
            )
    finally:
        conn.close()
    _invalidate_cache()
    return {"key": key, "updated_at": now, "revision_id": revision_id}


def delete_config_document(key: str = "config") -> None:
    conn = _connect()
    try:
        with db.transaction(conn):
            conn.execute("DELETE FROM documents WHERE key = ?", (key,))
    finally:
        conn.close()
    _invalidate_cache()


def create_config_revision(content: str, *, key: str = "config", reason: str = "backup") -> dict:
    now = _now()
    conn = _connect()
    try:
        with db.transaction(conn):
            cur = conn.execute(
                """
                INSERT INTO document_revisions(key, created_at, content, reason)
                VALUES (?, ?, ?, ?)
                """,
                (key, now, content, reason),
            )
            revision_id = int(cur.lastrowid or 0)
            conn.execute(
                """
                DELETE FROM document_revisions
                WHERE key = ? AND reason = ? AND id NOT IN (
                    SELECT id FROM document_revisions
                    WHERE key = ? AND reason = ?
                    ORDER BY id DESC LIMIT 20
                )
                """,
                (key, reason, key, reason),
            )
    finally:
        conn.close()
    return {
        "id": revision_id,
        "key": key,
        "created_at": now,
        "size": len(content.encode("utf-8")),
    }


def list_config_revisions(key: str = "config", reason: str | None = None) -> list[dict]:
    conn = _connect()
    try:
        if reason is None:
            rows = conn.execute(
                """
                SELECT id, key, created_at, content, reason
                FROM document_revisions WHERE key = ? ORDER BY id DESC
                """,
                (key,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, key, created_at, content, reason
                FROM document_revisions WHERE key = ? AND reason = ?
                ORDER BY id DESC
                """,
                (key, reason),
            ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "key": r["key"],
                "created_at": r["created_at"],
                "content": r["content"],
                "reason": r["reason"],
                "size": len(str(r["content"]).encode("utf-8")),
            }
            for r in rows
        ]
    finally:
        conn.close()


def get_config_revision(revision_id: int) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute(
            """
            SELECT id, key, created_at, content, reason
            FROM document_revisions WHERE id = ?
            """,
            (int(revision_id),),
        ).fetchone()
        if row is None:
            return None
        return {
            "id": int(row["id"]),
            "key": row["key"],
            "created_at": row["created_at"],
            "content": row["content"],
            "reason": row["reason"],
        }
    finally:
        conn.close()

