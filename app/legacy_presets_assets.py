"""Синхронизация legacy-ассетов и списков (lua/bin/lists) в SQLite."""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from typing import Any

from app.db_migrate import (
    BLOB_KINDS,
    LIST_IP_TYPES,
    NOW,
    MigrationError,
    _lastrowid,
    _parse_list_file,
    _store_parsed_list,
    _validate_rel,
)


def _register_assets(
    conn: sqlite3.Connection, data_root: Path
) -> tuple[dict[tuple[str, str], str], dict[str, Any]]:
    asset_map: dict[tuple[str, str], str] = {}
    files = 0
    blobs_created = 0
    for kind in BLOB_KINDS:
        root = data_root / kind
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            try:
                data = path.read_bytes()
            except OSError:
                continue
            rel = path.relative_to(root).as_posix()
            _validate_rel(rel)
            digest = hashlib.sha256(data).hexdigest()
            before = conn.execute(
                "SELECT 1 FROM asset_blobs WHERE hash = ?", (digest,)
            ).fetchone()
            if before is None:
                conn.execute(
                    "INSERT INTO asset_blobs(hash, size, content, created_at) VALUES (?, ?, ?, ?)",
                    (digest, len(data), sqlite3.Binary(data), NOW()),
                )
                blobs_created += 1
            conn.execute(
                """
                INSERT INTO asset_files(kind, rel, blob_hash, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (kind, rel, digest, NOW()),
            )
            asset_map[(kind, rel)] = digest
            files += 1
    return asset_map, {"asset_files": files, "asset_blobs": blobs_created}
def _register_lists(conn: sqlite3.Connection, data_root: Path) -> dict[str, Any]:
    """Импортировать lists/*.txt в таблицы-справочники target_lists*."""
    stats = {
        "target_lists": 0,
        "target_list_files": 0,
        "target_list_items": 0,
        "target_list_host_items": 0,
        "target_list_ip_items": 0,
    }
    root = data_root / "lists"
    if not root.is_dir():
        return stats
    by_hash: dict[str, int] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        _validate_rel(rel)
        try:
            data = path.read_bytes()
        except OSError:
            continue
        parsed = _parse_list_file(data, rel)
        content_hash = parsed["content_hash"]
        list_id = by_hash.get(content_hash)
        if list_id is None:
            row = conn.execute(
                "SELECT id FROM target_lists WHERE content_hash = ?", (content_hash,)
            ).fetchone()
            if row is not None:
                list_id = int(row["id"])
            else:
                cur = conn.execute(
                    """
                    INSERT INTO target_lists(
                        content_hash, format, line_count, item_count, comment_count, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        content_hash, parsed["format"], parsed["line_count"],
                        parsed["item_count"], parsed["comment_count"], NOW(),
                    ),
                )
                list_id = _lastrowid(cur)
                conn.executemany(
                    """
                    INSERT INTO target_list_items(
                        list_id, position, entry_type, item_type, value, raw_text
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            list_id, entry["position"], entry["entry_type"],
                            entry["item_type"], entry["value"], entry["raw_text"],
                        )
                        for entry in parsed["entries"]
                    ],
                )
                stats["target_lists"] += 1
                stats["target_list_items"] += parsed["line_count"]
                stats["target_list_host_items"] += sum(
                    1 for e in parsed["entries"]
                    if e["entry_type"] == "item" and e["item_type"] not in LIST_IP_TYPES
                )
                stats["target_list_ip_items"] += sum(
                    1 for e in parsed["entries"]
                    if e["entry_type"] == "item" and e["item_type"] in LIST_IP_TYPES
                )
            by_hash[content_hash] = list_id
        conn.execute(
            """
            INSERT INTO target_list_files(
                rel, list_id, source_sha256, size, line_count, item_count,
                comment_count, eol, final_newline, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rel, list_id, parsed["source_sha256"], parsed["size"],
                parsed["line_count"], parsed["item_count"],
                parsed["comment_count"], parsed["eol"],
                1 if parsed["final_newline"] else 0, NOW(),
            ),
        )
        stats["target_list_files"] += 1
    return stats


def sync_assets_and_lists(conn: sqlite3.Connection, data_root: Path) -> dict[str, Any]:
    """Инкрементально синхронизировать lua/bin BLOB-ы и lists со справочниками."""
    stats = {
        "asset_files_updated": 0,
        "asset_files_removed": 0,
        "target_list_files_updated": 0,
        "target_list_files_removed": 0,
        "target_lists_created": 0,
    }
    for kind in BLOB_KINDS:
        root = data_root / kind
        seen: set[str] = set()
        if root.is_dir():
            for path in sorted(root.rglob("*")):
                if not path.is_file():
                    continue
                rel = path.relative_to(root).as_posix()
                _validate_rel(rel)
                try:
                    data = path.read_bytes()
                except OSError:
                    continue
                digest = hashlib.sha256(data).hexdigest()
                seen.add(rel)
                row = conn.execute(
                    "SELECT blob_hash FROM asset_files WHERE kind = ? AND rel = ?",
                    (kind, rel),
                ).fetchone()
                if row is not None and row["blob_hash"] == digest:
                    continue
                if conn.execute(
                    "SELECT 1 FROM asset_blobs WHERE hash = ?", (digest,)
                ).fetchone() is None:
                    conn.execute(
                        "INSERT INTO asset_blobs(hash, size, content, created_at) VALUES (?, ?, ?, ?)",
                        (digest, len(data), sqlite3.Binary(data), NOW()),
                    )
                if row is None:
                    conn.execute(
                        """
                        INSERT INTO asset_files(kind, rel, blob_hash, updated_at)
                        VALUES (?, ?, ?, ?)
                        """,
                        (kind, rel, digest, NOW()),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE asset_files SET blob_hash = ?, updated_at = ?
                        WHERE kind = ? AND rel = ?
                        """,
                        (digest, NOW(), kind, rel),
                    )
                stats["asset_files_updated"] += 1
        if root.is_dir():
            existing = conn.execute(
                "SELECT rel FROM asset_files WHERE kind = ?", (kind,)
            ).fetchall()
            for row in existing:
                if row["rel"] not in seen:
                    conn.execute(
                        "DELETE FROM asset_files WHERE kind = ? AND rel = ?",
                        (kind, row["rel"]),
                    )
                    stats["asset_files_removed"] += 1

    root = data_root / "lists"
    seen_lists: set[str] = set()
    if root.is_dir():
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            _validate_rel(rel)
            try:
                data = path.read_bytes()
            except OSError:
                continue
            seen_lists.add(rel)
            digest = hashlib.sha256(data).hexdigest()
            row = conn.execute(
                "SELECT source_sha256 FROM target_list_files WHERE rel = ?", (rel,)
            ).fetchone()
            if row is not None and row["source_sha256"] == digest:
                continue
            try:
                parsed = _parse_list_file(data, rel)
            except MigrationError:
                continue
            before = conn.execute(
                "SELECT 1 FROM target_lists WHERE content_hash = ?",
                (parsed["content_hash"],),
            ).fetchone()
            _store_parsed_list(conn, rel, parsed, str(path))
            if before is None:
                stats["target_lists_created"] += 1
            stats["target_list_files_updated"] += 1
    if root.is_dir():
        existing_lists = conn.execute("SELECT rel FROM target_list_files").fetchall()
        for row in existing_lists:
            if row["rel"] not in seen_lists:
                conn.execute("DELETE FROM target_list_files WHERE rel = ?", (row["rel"],))
                stats["target_list_files_removed"] += 1
        conn.execute(
            "DELETE FROM target_lists WHERE id NOT IN (SELECT list_id FROM target_list_files)"
        )
    return stats
