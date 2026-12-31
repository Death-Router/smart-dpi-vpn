"""Ассеты пресетов: валидация путей, конфликтные копии и staging."""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path, PurePosixPath

from app import db_migrate
from app import presets as preset_mod

KINDS = ("lua", "bin", "lists")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _validate_asset_rel(kind: str, rel: str) -> str:
    if kind not in KINDS:
        raise preset_mod.PresetError(f"Недопустимый тип ассета: {kind!r}")
    if not rel or "\x00" in rel or "\\" in rel:
        raise preset_mod.PresetError(f"Недопустимый путь ассета: {kind}/{rel}")
    posix = PurePosixPath(rel)
    if posix.is_absolute() or any(part in ("", ".", "..") for part in posix.parts):
        raise preset_mod.PresetError(f"Недопустимый путь ассета: {kind}/{rel}")
    if len(posix.parts[0]) >= 2 and posix.parts[0][1] == ":":
        raise preset_mod.PresetError(f"Недопустимый путь ассета: {kind}/{rel}")
    return posix.as_posix()


def _asset_hash(conn: sqlite3.Connection, kind: str, rel: str) -> str | None:
    if kind == "lists":
        row = conn.execute(
            "SELECT source_sha256 FROM target_list_files WHERE rel = ?", (rel,)
        ).fetchone()
        return str(row["source_sha256"]) if row is not None else None
    row = conn.execute(
        """
        SELECT f.blob_hash FROM asset_files f
        WHERE f.kind = ? AND f.rel = ?
        """,
        (kind, rel),
    ).fetchone()
    return str(row["blob_hash"]) if row is not None else None


def _asset_bytes(conn: sqlite3.Connection, kind: str, rel: str) -> bytes | None:
    if kind == "lists":
        row = conn.execute(
            """
            SELECT f.list_id, f.eol, f.final_newline, f.line_count
            FROM target_list_files f WHERE f.rel = ?
            """,
            (rel,),
        ).fetchone()
        if row is None:
            return None
        items = conn.execute(
            "SELECT raw_text FROM target_list_items WHERE list_id = ? ORDER BY position",
            (int(row["list_id"]),),
        ).fetchall()
        return db_migrate._render_list_rows(
            items, str(row["eol"]), bool(row["final_newline"])
        ).encode("utf-8")
    row = conn.execute(
        """
        SELECT b.content FROM asset_files f
        JOIN asset_blobs b ON b.hash = f.blob_hash
        WHERE f.kind = ? AND f.rel = ?
        """,
        (kind, rel),
    ).fetchone()
    return bytes(row["content"]) if row is not None else None


def _planned_hash(planned: dict[tuple[str, str], bytes], kind: str, rel: str) -> str | None:
    data = planned.get((kind, rel))
    return _sha256_bytes(data) if data is not None else None


def _plan_asset(
    conn: sqlite3.Connection,
    planned: dict[tuple[str, str], bytes],
    kind: str,
    rel: str,
    data: bytes,
    *,
    allow_write: bool,
) -> tuple[str, bool]:
    """Выбрать rel ассета с учётом конфликтов; вернуть (target_rel, записан ли)."""
    rel = _validate_asset_rel(kind, rel)
    digest = _sha256_bytes(data)
    current = _planned_hash(planned, kind, rel)
    if current is None:
        current = _asset_hash(conn, kind, rel)
    if current == digest:
        return rel, False
    if current is not None:
        candidate = f"_presets/{digest[:16]}/{rel}"
        cand_existing = _planned_hash(planned, kind, candidate)
        if cand_existing is None:
            cand_existing = _asset_hash(conn, kind, candidate)
        if cand_existing == digest:
            return candidate, False
        if cand_existing is None:
            if not allow_write:
                return candidate, False
            planned[(kind, candidate)] = data
            return candidate, True
        candidate = f"_presets/{digest}/{rel}"
        cand_existing = _planned_hash(planned, kind, candidate)
        if cand_existing is None:
            cand_existing = _asset_hash(conn, kind, candidate)
        if cand_existing == digest:
            return candidate, False
        if cand_existing is None:
            if not allow_write:
                return candidate, False
            planned[(kind, candidate)] = data
            return candidate, True
        raise preset_mod.PresetError(f"Конфликт ассета {kind}/{rel}")
    if not allow_write:
        return rel, False
    planned[(kind, rel)] = data
    return rel, True


def _stage_asset(
    conn: sqlite3.Connection, stage_root: Path, stage_cache: set[tuple[str, str]],
    planned: dict[tuple[str, str], bytes], kind: str, rel: str,
) -> None:
    key = (kind, rel)
    if key in stage_cache:
        return
    rel_posix = _validate_asset_rel(kind, rel)
    data = planned.get(key)
    if data is None:
        data = _asset_bytes(conn, kind, rel)
    if data is None:
        return
    dest = stage_root / kind / Path(*rel_posix.split("/"))
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    stage_cache.add(key)
