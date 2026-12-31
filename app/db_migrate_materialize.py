"""Материализация asset-файлов в generation-каталоги и проверки целостности БД."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app import presets as preset_mod
from app.db_migrate_lists import _render_list_rows, _validate_rel
from app.db_migrate_parse import GENERATION_RE, NOW, MigrationError, sha256_text
from app.db_migrate_render import (
    _collect_working_asset_refs,
    _data_root_stored,
    render_preset,
)


def _activate_generation(target: Path, gen_dir: Path) -> Path:
    """Сделать generation-каталог активным по пути target (атомарно, где можно)."""
    if os.name == "posix":
        tmp_link = target.parent / f".{target.name}.link-{os.getpid()}"
        if tmp_link.exists() or tmp_link.is_symlink():
            tmp_link.unlink()
        link_created = False
        try:
            os.symlink(gen_dir.name, tmp_link)
            link_created = True
        except OSError:
            pass
        if link_created:
            backup = target.parent / f".{target.name}.old-{os.getpid()}"
            if backup.exists():
                shutil.rmtree(backup)
            moved = False
            if target.exists() and not target.is_symlink():
                os.rename(target, backup)
                moved = True
            try:
                os.replace(tmp_link, target)
            except BaseException:
                if moved and backup.exists() and not target.exists():
                    os.rename(backup, target)
                if tmp_link.exists() or tmp_link.is_symlink():
                    tmp_link.unlink(missing_ok=True)
                raise
            if moved and backup.exists():
                shutil.rmtree(backup, ignore_errors=True)
            return gen_dir
    # Fallback (Windows без symlink-прав): каталог меняется через rename.
    backup = target.parent / f".{target.name}.old-{os.getpid()}"
    if backup.exists():
        shutil.rmtree(backup)
    moved = False
    if target.is_symlink():
        target.unlink()
    elif target.exists():
        os.rename(target, backup)
        moved = True
    try:
        os.rename(gen_dir, target)
    except BaseException:
        if moved and backup.exists() and not target.exists():
            os.rename(backup, target)
        raise
    if moved and backup.exists():
        shutil.rmtree(backup, ignore_errors=True)
    return target


def _cleanup_generations(target: Path, active_dir: Path, keep: int) -> None:
    """Оставить keep последних generation-каталогов, включая активный."""
    limit = max(1, keep)
    prefix = target.name + "."
    active_resolved = active_dir.resolve()
    candidates: list[Path] = []
    try:
        entries = list(target.parent.iterdir())
    except OSError:
        return
    for entry in entries:
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        if not entry.name.startswith(prefix):
            continue
        try:
            if entry.resolve() == active_resolved:
                continue
        except OSError:
            continue
        candidates.append(entry)
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for old in candidates[max(0, limit - 1):]:
        shutil.rmtree(old, ignore_errors=True)


def _next_generation_id(target: Path, seed: str, generation: str | None) -> str:
    if generation:
        if not GENERATION_RE.match(generation):
            raise MigrationError(f"Некорректный идентификатор generation: {generation!r}")
        gen_dir = target.parent / f"{target.name}.{generation}"
        if gen_dir.exists():
            raise MigrationError(f"Generation уже существует: {gen_dir}")
        return generation
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]
    base = f"{stamp}-{digest}"
    candidate = base
    index = 1
    while (target.parent / f"{target.name}.{candidate}").exists():
        candidate = f"{base}-{index}"
        index += 1
    return candidate


def _write_asset_file(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_bytes(data)
    os.chmod(tmp, 0o644)
    os.replace(tmp, dest)


def materialize_working(
    conn: sqlite3.Connection,
    target_dir: str | Path,
    *,
    generation: str | None = None,
    keep: int = 2,
    clean: bool = True,
) -> dict[str, Any]:
    """Материализовать lua/bin из BLOB и lists из справочников в generation-каталог.

    Активный путь target (current_strategy) переключается на новую generation
    атомарно; работающий nfqws2 не видит подмены файлов внутри старой generation.
    """
    del clean  # совместимость сигнатуры: in-place очистка больше не используется
    target = Path(target_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    refs = _collect_working_asset_refs(conn, target)
    seed = "\n".join(f"{kind}/{rel}={raw}" for (kind, rel), raw in sorted(refs.items()))
    gen_id = _next_generation_id(target, seed, generation)
    gen_dir = target.parent / f"{target.name}.{gen_id}"
    written: list[dict[str, Any]] = []
    blob_count = 0
    list_count = 0
    active_dir: Path | None = None
    try:
        gen_dir.mkdir(parents=True, exist_ok=False)
        for (kind, rel), _raw in sorted(refs.items()):
            posix = _validate_rel(rel)
            if kind == "lists":
                row = conn.execute(
                    """
                    SELECT f.list_id, f.eol, f.final_newline, f.line_count, f.item_count,
                           l.content_hash
                    FROM target_list_files f
                    JOIN target_lists l ON l.id = f.list_id
                    WHERE f.rel = ?
                    """,
                    (rel,),
                ).fetchone()
                if row is None:
                    raise MigrationError(f"Список не найден в БД: lists/{rel}")
                item_rows = conn.execute(
                    """
                    SELECT raw_text FROM target_list_items
                    WHERE list_id = ? ORDER BY position
                    """,
                    (int(row["list_id"]),),
                ).fetchall()
                if len(item_rows) != int(row["line_count"]):
                    raise MigrationError(f"Повреждён список lists/{rel}: не совпало число строк")
                data = _render_list_rows(
                    item_rows, str(row["eol"]), bool(row["final_newline"])
                ).encode("utf-8")
                digest = hashlib.sha256(data).hexdigest()
                if digest != row["content_hash"]:
                    raise MigrationError(f"Повреждён список lists/{rel}: sha256")
                dest = gen_dir / "lists" / posix
                _write_asset_file(dest, data)
                written.append({
                    "kind": "lists", "rel": rel, "size": len(data),
                    "sha256": digest, "source": "list",
                    "list_id": int(row["list_id"]), "items": int(row["item_count"]),
                })
                list_count += 1
                continue
            row = conn.execute(
                """
                SELECT f.blob_hash, b.content, b.size
                FROM asset_files f JOIN asset_blobs b ON b.hash = f.blob_hash
                WHERE f.kind = ? AND f.rel = ?
                """,
                (kind, rel),
            ).fetchone()
            if row is None:
                raise MigrationError(f"Ассет не найден в БД: {kind}/{rel}")
            data = bytes(row["content"])
            if hashlib.sha256(data).hexdigest() != row["blob_hash"]:
                raise MigrationError(f"Повреждён blob: {row['blob_hash']}")
            dest = gen_dir / kind / posix
            _write_asset_file(dest, data)
            written.append({
                "kind": kind, "rel": rel, "size": len(data),
                "sha256": row["blob_hash"], "source": "blob",
            })
            blob_count += 1
        manifest = {
            "generation": gen_id,
            "created_at": NOW(),
            "source_data_root": _data_root_stored(conn),
            "files": written,
        }
        manifest_text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        manifest_path = gen_dir / "manifest.json"
        manifest_path.write_text(manifest_text, encoding="utf-8")
        os.chmod(manifest_path, 0o644)
        manifest_hash = sha256_text(manifest_text)
        active_dir = _activate_generation(target, gen_dir)
        _cleanup_generations(target, active_dir, keep)
    except BaseException:
        if gen_dir.exists() and (active_dir is None or gen_dir != active_dir):
            shutil.rmtree(gen_dir, ignore_errors=True)
        raise
    now = NOW()
    for key, value in (
        ("materialized_generation", gen_id),
        ("materialized_dir", str(active_dir)),
        ("materialized_path", str(target)),
        ("materialized_manifest_sha256", manifest_hash),
        ("materialized_at", now),
    ):
        conn.execute(
            "INSERT OR REPLACE INTO app_state(key, value, updated_at) VALUES (?, ?, ?)",
            (key, value, now),
        )
    return {
        "dir": str(target),
        "generation": gen_id,
        "generation_dir": str(active_dir),
        "manifest_path": str(active_dir / "manifest.json"),
        "manifest_sha256": manifest_hash,
        "files": written,
        "count": len(written),
        "blob_count": blob_count,
        "list_count": list_count,
        "bytes": sum(int(w["size"]) for w in written),
    }


def verify_asset_refs(conn: sqlite3.Connection) -> dict[str, Any]:
    """Проверить, что все файловые ссылки в директивах есть в справочниках."""
    missing: set[str] = set()
    checked = 0
    queries = (
        "SELECT o.name, d.value_text FROM global_directives d JOIN nfqws2_options o ON o.id=d.option_id",
        "SELECT o.name, d.value_text FROM filter_directives d JOIN nfqws2_options o ON o.id=d.option_id",
        "SELECT o.name, d.value_text FROM target_directives d JOIN nfqws2_options o ON o.id=d.option_id",
        "SELECT o.name, d.value_text FROM skeleton_directives d JOIN nfqws2_options o ON o.id=d.option_id",
    )
    for query in queries:
        for row in conn.execute(query):
            val = row["value_text"]
            if val is None:
                continue
            line = f"--{row['name']}={val}"
            for ref in preset_mod.asset_refs(line):
                if ref["kind"] == "windivert":
                    continue
                checked += 1
                if ref["kind"] == "lists":
                    exists = conn.execute(
                        "SELECT 1 FROM target_list_files WHERE rel = ?",
                        (ref["rel"],),
                    ).fetchone()
                else:
                    exists = conn.execute(
                        "SELECT 1 FROM asset_files WHERE kind = ? AND rel = ?",
                        (ref["kind"], ref["rel"]),
                    ).fetchone()
                if exists is None:
                    missing.add(f"{ref['kind']}/{ref['rel']}")
    return {"refs_checked": checked, "missing": sorted(missing)}


def verify_list_content(conn: sqlite3.Connection) -> dict[str, Any]:
    """Проверить, что строки target_list_items восстанавливают target_lists.content_hash."""
    rows = conn.execute(
        """
        SELECT f.rel, f.list_id, f.eol, f.final_newline, f.line_count,
               l.content_hash
        FROM target_list_files f JOIN target_lists l ON l.id = f.list_id
        ORDER BY f.rel
        """
    ).fetchall()
    mismatches: list[str] = []
    for row in rows:
        item_rows = conn.execute(
            "SELECT raw_text FROM target_list_items WHERE list_id = ? ORDER BY position",
            (int(row["list_id"]),),
        ).fetchall()
        data = _render_list_rows(
            item_rows, str(row["eol"]), bool(row["final_newline"])
        ).encode("utf-8")
        if (
            len(item_rows) != int(row["line_count"])
            or hashlib.sha256(data).hexdigest() != row["content_hash"]
        ):
            mismatches.append(str(row["rel"]))
    return {
        "files_checked": len(rows),
        "mismatch_count": len(mismatches),
        "mismatches": mismatches[:20],
    }


def verify_database(conn: sqlite3.Connection) -> dict[str, Any]:
    """Проверить целостность и пересобрать все пресеты из БД."""
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    fk_errors = len(conn.execute("PRAGMA foreign_key_check").fetchall())
    mismatches: list[str] = []
    checked = 0
    source_root = _data_root_stored(conn)
    rows = conn.execute(
        "SELECT id, set_id, name, content_hash FROM presets WHERE deleted_at IS NULL ORDER BY id"
    ).fetchall()
    for row in rows:
        text = render_preset(conn, int(row["id"]), data_root=source_root)
        if sha256_text(text) != row["content_hash"]:
            mismatches.append(f"{row['set_id']}/{row['name']}")
        checked += 1
    return {
        "integrity_check": integrity,
        "foreign_key_errors": fk_errors,
        "presets_checked": checked,
        "content_hash_mismatches": mismatches[:20],
        "content_hash_mismatch_count": len(mismatches),
    }
