"""Импорт и проверка пресетов напрямую в SQLite (без файлового хранилища).

Архив распаковывается в память; ассеты раскладываются в content-addressed
таблицы БД, пресеты — в presets/preset_strategies. Файлы на диске создаются
только во временном staging-каталоге для dry-run валидации и сразу удаляются.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import tempfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

from app import db_migrate, db_store
from app import presets as preset_mod

KINDS = ("lua", "bin", "lists")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _notify(
    progress: Callable[[dict], None] | None,
    stage: str,
    message: str,
    fraction: float | None = None,
    current: int | None = None,
    total: int | None = None,
) -> None:
    if progress is None:
        return
    progress({
        "stage": stage,
        "message": message,
        "fraction": fraction,
        "current": current,
        "total": total,
    })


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


def _prepare_preset(
    conn: sqlite3.Connection,
    *,
    name: str,
    rel: str,
    text: str,
    assets: dict[tuple[str, str], bytes],
    planned: dict[tuple[str, str], bytes],
    source_root: str,
    origin: str,
    existing: sqlite3.Row | None,
    overwrite: bool,
    validator: Callable[[str, str], None] | None,
    stage_root: Path,
    stage_cache: set[tuple[str, str]],
    allow_write: bool,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Вернуть (подготовленный пресет, причина_пропуска)."""
    pending_writes = False
    used: list[tuple[str, str]] = []
    written: list[tuple[str, str]] = []
    rewritten = text

    if existing is not None and not overwrite:
        return None, {
            "preset": PurePosixPath(rel).stem or name,
            "reason": "Пресет уже существует (включите перезапись)",
        }

    for ref in preset_mod.asset_refs(text):
        kind, ref_rel, raw = ref["kind"], ref["rel"], ref["raw"]
        if kind == "windivert":
            continue
        source_data = preset_mod._find_asset(assets, kind, ref_rel)
        if source_data is not None:
            target_rel, wrote = _plan_asset(
                conn, planned, kind, ref_rel, source_data,
                allow_write=allow_write,
            )
            if wrote:
                pending_writes = True
                written.append((kind, target_rel))
        else:
            ref_rel = _validate_asset_rel(kind, ref_rel)
            exists_in_db = _asset_hash(conn, kind, ref_rel) is not None
            exists_planned = _planned_hash(planned, kind, ref_rel) is not None
            if not exists_in_db and not exists_planned and not ref.get("optional"):
                raise preset_mod.PresetError(
                    f"Не хватает файлов: {kind}/{ref_rel}"
                )
            target_rel = ref_rel
        used.append((kind, target_rel))
        final_path = str(Path(source_root) / kind / Path(*target_rel.split("/")))
        if raw != final_path:
            rewritten = preset_mod._replace_ref(rewritten, raw, final_path)

    unchanged = (
        existing is not None
        and not pending_writes
        and (existing["source_content"] or "") == rewritten
    )

    incoming_digest = _sha256_bytes(text.encode("utf-8"))
    incoming_version = preset_mod._preset_version(text)
    old_meta = db_store._preset_meta(conn, existing) if existing is not None else {}
    old_versions = dict(old_meta.get("source_versions") or {})
    stored_version = old_versions.get(origin) if origin else None
    if not unchanged and stored_version:
        if preset_mod._version_newer(incoming_version, stored_version) is False:
            return None, {
                "preset": PurePosixPath(rel).stem or name,
                "reason": "версия источника старее установленной — обновление пропущено",
            }

    conv = None
    if not unchanged:
        if validator is not None:
            for kind, target_rel in used:
                _stage_asset(conn, stage_root, stage_cache, planned, kind, target_rel)
            staged_text = rewritten
            src_base = str(source_root).rstrip("/\\")
            if src_base:
                staged_text = staged_text.replace(src_base, str(stage_root))
            validator(name, staged_text)
        conv = db_store._convert(name, rewritten)

    hashes = dict(old_meta.get("source_hashes") or {})
    versions = dict(old_versions)
    if origin:
        hashes[origin] = incoming_digest
        versions[origin] = {**incoming_version, "hash": incoming_digest}
    now = db_store._now()
    meta: dict[str, Any] = {
        "name": name,
        "set": existing["set_id"] if existing is not None else None,
        "source": rel,
        "origin": origin or None,
        "source_hashes": hashes,
        "source_versions": versions,
        "imported_at": (
            existing["imported_at"]
            if existing is not None and existing["imported_at"]
            else now
        ),
        "description": old_meta.get("description") or "",
    }
    if origin and origin in hashes:
        meta["source_hash"] = hashes[origin]
        version = versions.get(origin) or {}
        meta["origin_modified"] = version.get("modified") or ""
        meta["origin_builtin"] = version.get("builtin") or ""
    return {
        "name": name,
        "rel": rel,
        "text": rewritten,
        "conv": conv,
        "meta": meta,
        "existing": existing,
        "unchanged": unchanged,
        "assets_used": used,
        "assets_written": written,
        "strategies": preset_mod._count_strategies(rewritten),
    }, None


def _update_source_meta_only(
    conn: sqlite3.Connection, preset_id: int, meta: dict[str, Any]
) -> None:
    """Обновить метаданные источника для уже существующего пресета."""
    now = db_store._now()
    origin = str(meta.get("origin") or "")
    hashes = meta.get("source_hashes") or {}
    versions = meta.get("source_versions") or {}
    if origin:
        conn.execute(
            """
            UPDATE presets SET source_hash = ?, source_path = ?,
                origin_modified = ?, origin_builtin = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                hashes.get(origin) or meta.get("source_hash"),
                meta.get("source") or None,
                str((versions.get(origin) or {}).get("modified") or "") or None,
                str((versions.get(origin) or {}).get("builtin") or "") or None,
                now,
                preset_id,
            ),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO preset_sources(
                preset_id, source_id, source_path, source_hash,
                version_json, checked_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                preset_id,
                origin,
                meta.get("source") or None,
                hashes.get(origin),
                json.dumps(
                    versions.get(origin) or {}, ensure_ascii=False, sort_keys=True
                ) if versions.get(origin) else None,
                now,
            ),
        )


def import_files_db(
    files: dict[str, bytes],
    *,
    overwrite: bool = False,
    validator: Callable[[str, str], None] | None = None,
    origin: str = "",
    progress: Callable[[dict], None] | None = None,
    set_id: str = "local",
) -> dict[str, Any]:
    target_set = preset_mod.normalize_set(set_id)
    if not files:
        raise preset_mod.PresetError("Не передано ни одного файла")
    if len(files) > preset_mod.MAX_ZIP_FILES:
        raise preset_mod.PresetError("Слишком много файлов")
    if sum(len(data) for data in files.values()) > preset_mod.MAX_ZIP_BYTES:
        raise preset_mod.PresetError("Слишком большой объём файлов")

    presets, assets = preset_mod._classify_files(files)
    if not presets:
        raise preset_mod.PresetError(
            "Не найдено пресетов (ожидается папка presets с *.txt)"
        )

    # Валидируем списки из архива заранее, чтобы ошибка не откатила импорт.
    for (kind, rel), data in assets.items():
        if kind == "lists":
            try:
                db_migrate._parse_list_file(data, rel)
            except Exception as exc:  # noqa: BLE001
                raise preset_mod.PresetError(
                    f"Некорректный список lists/{rel}: {exc}"
                ) from exc

    imported: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    prepared: list[dict[str, Any]] = []
    planned: dict[tuple[str, str], bytes] = {}
    used_names: set[str] = set()
    used_assets: set[tuple[str, str]] = set()
    written_assets: set[tuple[str, str]] = set()
    unchanged_count = 0
    total = len(presets)
    stage_root = Path(tempfile.mkdtemp(prefix="zapret-import-"))
    stage_cache: set[tuple[str, str]] = set()
    conn = db_store._connect()
    _notify(progress, "import", f"импорт пресетов (0/{total})", 0.0, 0, total)
    try:
        source_root = db_migrate._data_root_stored(conn)
        for index, (rel, text) in enumerate(
            sorted(presets.items(), key=lambda item: item[0].lower())
        ):
            base = PurePosixPath(rel).stem.strip() or "preset"
            _notify(
                progress, "import", f"импорт {index + 1}/{total}: {base}",
                (index + 1) / max(1, total), index + 1, total,
            )
            try:
                name = preset_mod._unique_name(preset_mod._safe_name(base), used_names)
                used_names.add(name)
                existing = conn.execute(
                    """
                    SELECT * FROM presets
                    WHERE set_id = ? AND name = ? AND deleted_at IS NULL
                    """,
                    (target_set, name),
                ).fetchone()
                item, skip = _prepare_preset(
                    conn,
                    name=name,
                    rel=rel,
                    text=text,
                    assets=assets,
                    planned=planned,
                    source_root=source_root,
                    origin=origin,
                    existing=existing,
                    overwrite=overwrite,
                    validator=validator,
                    stage_root=stage_root,
                    stage_cache=stage_cache,
                    allow_write=True,
                )
                if skip is not None:
                    skipped.append(skip)
                    _notify(
                        progress, "skipped",
                        f"пропущен: {base} — {skip['reason']}",
                        None, index + 1, total,
                    )
                    continue
                assert item is not None
                prepared.append(item)
                if item["unchanged"]:
                    unchanged_count += 1
                else:
                    _notify(
                        progress, "updated", f"обновлён: {name}",
                        None, index + 1, total,
                    )
            except preset_mod.PresetError as exc:
                message = str(exc)
                if "уже существует" in message or "старее" in message:
                    skipped.append({"preset": base, "reason": message})
                    _notify(
                        progress, "skipped", f"пропущен: {base} — {message}",
                        None, index + 1, total,
                    )
                else:
                    errors.append({"preset": base, "error": message})
                    _notify(
                        progress, "error", f"ошибка: {base} — {message}",
                        None, index + 1, total,
                    )
            except Exception as exc:  # noqa: BLE001
                message = f"{type(exc).__name__}: {exc}"
                errors.append({"preset": base, "error": message})
                _notify(
                    progress, "error", f"ошибка: {base} — {message}",
                    None, index + 1, total,
                )

        # Запись ассетов и пресетов — одной транзакцией.
        conn.execute("BEGIN IMMEDIATE")
        try:
            for (kind, rel), data in sorted(planned.items()):
                digest = _sha256_bytes(data)
                if kind == "lists":
                    parsed = db_migrate._parse_list_file(data, rel)
                    db_migrate._store_parsed_list(conn, rel, parsed, None)
                else:
                    if conn.execute(
                        "SELECT 1 FROM asset_blobs WHERE hash = ?", (digest,)
                    ).fetchone() is None:
                        conn.execute(
                            """
                            INSERT INTO asset_blobs(hash, size, content, created_at)
                            VALUES (?, ?, ?, ?)
                            """,
                            (
                                digest, len(data), sqlite3.Binary(data),
                                db_migrate.NOW(),
                            ),
                        )
                    existing_file = conn.execute(
                        "SELECT id FROM asset_files WHERE kind = ? AND rel = ?",
                        (kind, rel),
                    ).fetchone()
                    if existing_file is None:
                        conn.execute(
                            """
                            INSERT INTO asset_files(kind, rel, blob_hash, updated_at)
                            VALUES (?, ?, ?, ?)
                            """,
                            (kind, rel, digest, db_migrate.NOW()),
                        )
                    else:
                        conn.execute(
                            """
                            UPDATE asset_files SET blob_hash = ?, updated_at = ?
                            WHERE kind = ? AND rel = ?
                            """,
                            (digest, db_migrate.NOW(), kind, rel),
                        )
                written_assets.add((kind, rel))

            for item in prepared:
                name = item["name"]
                meta = dict(item["meta"])
                meta["set"] = target_set
                if item["unchanged"]:
                    row = conn.execute(
                        "SELECT id FROM presets WHERE set_id = ? AND name = ? AND deleted_at IS NULL",
                        (target_set, name),
                    ).fetchone()
                    preset_id = int(row["id"])
                    _update_source_meta_only(conn, preset_id, meta)
                else:
                    if item["conv"] is None:
                        item["conv"] = db_store._convert(name, item["text"])
                    preset_id = db_store._upsert_preset(
                        conn, set_id=target_set, name=name,
                        raw_text=item["text"], conv=item["conv"], meta=meta,
                    )
                for key in item["assets_used"]:
                    used_assets.add(key)
                for key in item["assets_written"]:
                    written_assets.add(key)
                result = {
                    "name": name,
                    "set": target_set,
                    "assets_used": [
                        str(Path(source_root) / k / r)
                        for k, r in item["assets_used"]
                    ],
                    "assets_written": [
                        str(Path(source_root) / k / r)
                        for k, r in item["assets_written"]
                    ],
                    "strategies": int(item["strategies"]),
                    "unchanged": bool(item["unchanged"]),
                    "preset_id": preset_id,
                }
                imported.append(result)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
        shutil.rmtree(stage_root, ignore_errors=True)

    db_store._invalidate_cache()
    updated = len(imported) - unchanged_count
    older_skipped = sum(
        1 for item in skipped if "старее" in item.get("reason", "")
    )
    _notify(
        progress, "done",
        f"обновлено {updated}, без изменений {unchanged_count}, "
        f"пропущено {len(skipped)}"
        + (f" (старее {older_skipped})" if older_skipped else "")
        + f", ошибок {len(errors)}",
        1.0, total, total,
    )
    return {
        "imported": imported,
        "updated": updated,
        "unchanged": unchanged_count,
        "skipped": skipped,
        "errors": errors,
        "set": target_set,
        "assets_used": len(used_assets),
        "assets_copied": len(written_assets),
    }


def import_zip_db(
    data: bytes,
    *,
    overwrite: bool = False,
    validator: Callable[[str, str], None] | None = None,
    progress: Callable[[dict], None] | None = None,
    set_id: str = "local",
) -> dict[str, Any]:
    return import_files_db(
        preset_mod._read_zip_files(data),
        overwrite=overwrite,
        validator=validator,
        progress=progress,
        set_id=set_id,
    )


def _source_or_raise(source_id: str) -> dict[str, str]:
    source = preset_mod.REMOTE_SOURCES.get((source_id or "").strip())
    if source is None:
        raise preset_mod.PresetError(
            f"Неизвестный источник пресетов: {source_id!r}"
        )
    return source


def check_remote_db(
    source_id: str,
    progress: Callable[[dict], None] | None = None,
) -> dict[str, Any]:
    source = _source_or_raise(source_id)
    _notify(progress, "download", f"скачивание {source['repo']}…", 0.02)
    raw_zip = preset_mod._download_remote_zip(source["url"])
    _notify(
        progress, "download",
        f"скачано {max(1, len(raw_zip) // 1024)} КБ", 0.30,
    )
    _notify(progress, "extract", "распаковка архива…", 0.36)
    files = preset_mod._extract_source_files(raw_zip, source)
    _notify(progress, "classify", f"разобрано файлов: {len(files)}", 0.46)
    presets, assets = preset_mod._classify_files(files)

    new = changed = unchanged = unknown = older = errors = 0
    target_set = source["id"]
    used_names: set[str] = set()
    total = len(presets)
    step = max(1, total // 10)
    _notify(progress, "compare", f"сравнение пресетов (0/{total})", 0.50, 0, total)
    conn = db_store._connect()
    stage_root = Path(tempfile.mkdtemp(prefix="zapret-check-"))
    stage_cache: set[tuple[str, str]] = set()
    try:
        source_root = db_migrate._data_root_stored(conn)
        for index, (rel, text) in enumerate(
            sorted(presets.items(), key=lambda item: item[0].lower())
        ):
            if progress is not None and index and index % step == 0:
                _notify(
                    progress, "compare",
                    f"сравнение {index}/{total}: {PurePosixPath(rel).name}",
                    0.50 + 0.5 * index / max(1, total), index, total,
                )
            base = PurePosixPath(rel).stem.strip() or "preset"
            try:
                name = preset_mod._unique_name(preset_mod._safe_name(base), used_names)
            except preset_mod.PresetError:
                errors += 1
                continue
            used_names.add(name)

            row = conn.execute(
                """
                SELECT * FROM presets
                WHERE set_id = ? AND name = ? AND deleted_at IS NULL
                """,
                (target_set, name),
            ).fetchone()
            if row is None:
                new += 1
                continue

            digest = _sha256_bytes(text.encode("utf-8"))
            meta = db_store._preset_meta(conn, row)
            hashes = dict(meta.get("source_hashes") or {})
            versions = dict(meta.get("source_versions") or {})
            expected = str(hashes.get(source["id"]) or "")
            if not expected and source["id"] == target_set and row["source_hash"]:
                expected = str(row["source_hash"] or "")
            if expected:
                if expected == digest:
                    unchanged += 1
                else:
                    incoming_version = preset_mod._preset_version(text)
                    stored_version = versions.get(source["id"]) or {}
                    if preset_mod._version_newer(incoming_version, stored_version) is False:
                        older += 1
                    else:
                        changed += 1
                continue

            # Хеша источника ещё нет: сравниваем ожидаемый текст с текущим в БД.
            planned: dict[tuple[str, str], bytes] = {}
            try:
                item, skip = _prepare_preset(
                    conn,
                    name=name,
                    rel=rel,
                    text=text,
                    assets=assets,
                    planned=planned,
                    source_root=source_root,
                    origin=source["id"],
                    existing=row,
                    overwrite=True,
                    validator=None,
                    stage_root=stage_root,
                    stage_cache=stage_cache,
                    allow_write=False,
                )
            except preset_mod.PresetError:
                unknown += 1
                continue
            if skip is not None:
                unknown += 1
                continue
            assert item is not None
            if item["text"] == (row["source_content"] or ""):
                now = db_store._now()
                hashes[source["id"]] = digest
                incoming_version = preset_mod._preset_version(text)
                versions[source["id"]] = {**incoming_version, "hash": digest}
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO preset_sources(
                            preset_id, source_id, source_path, source_hash,
                            version_json, checked_at
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            int(row["id"]), source["id"], rel, digest,
                            json.dumps(
                                versions[source["id"]],
                                ensure_ascii=False, sort_keys=True,
                            ),
                            now,
                        ),
                    )
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
                unchanged += 1
            else:
                changed += 1
    finally:
        conn.close()
        shutil.rmtree(stage_root, ignore_errors=True)

    _notify(
        progress, "done",
        f"готово: новых {new}, изменённых {changed}, без изменений {unchanged}"
        + (f", старее {older}" if older else "")
        + (f", без хеша {unknown}" if unknown else "")
        + (f", ошибок {errors}" if errors else ""),
        1.0, total, total,
    )
    return {
        "source": source["id"],
        "repo": source["repo"],
        "html_url": source["html_url"],
        "presets": len(presets),
        "assets": len(assets),
        "new": new,
        "changed": changed,
        "unchanged": unchanged,
        "unknown": unknown,
        "older": older,
        "errors": errors,
    }


def sync_remote_db(
    source_id: str,
    overwrite: bool = False,
    validator: Callable[[str, str], None] | None = None,
    progress: Callable[[dict], None] | None = None,
) -> dict[str, Any]:
    source = _source_or_raise(source_id)
    _notify(progress, "download", f"скачивание {source['repo']}…", 0.02)
    raw_zip = preset_mod._download_remote_zip(source["url"])
    _notify(
        progress, "download",
        f"скачано {max(1, len(raw_zip) // 1024)} КБ", 0.15,
    )
    _notify(progress, "extract", "распаковка архива…", 0.18)
    files = preset_mod._extract_source_files(raw_zip, source)
    _notify(progress, "classify", f"разобрано файлов: {len(files)}", 0.22)

    def scaled(event: dict) -> None:
        if progress is None:
            return
        fraction = event.get("fraction")
        if isinstance(fraction, (int, float)):
            event = {**event, "fraction": 0.25 + 0.75 * float(fraction)}
        progress(event)

    result = import_files_db(
        files,
        overwrite=overwrite,
        validator=validator,
        origin=source["id"],
        progress=scaled,
        set_id=source["id"],
    )
    return {
        "source": source["id"],
        "repo": source["repo"],
        "html_url": source["html_url"],
        **result,
    }
