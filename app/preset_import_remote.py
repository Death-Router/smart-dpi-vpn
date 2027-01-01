"""Проверка и синхронизация удалённых пресетов в SQLite."""
from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

from app import db_migrate, db_store
from app import preset_import_db as core
from app import presets as preset_mod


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
    core._notify(progress, "download", f"скачивание {source['repo']}…", 0.02)
    raw_zip = preset_mod._download_remote_zip(source["url"])
    core._notify(
        progress, "download",
        f"скачано {max(1, len(raw_zip) // 1024)} КБ", 0.30,
    )
    core._notify(progress, "extract", "распаковка архива…", 0.36)
    files = preset_mod._extract_source_files(raw_zip, source)
    core._notify(progress, "classify", f"разобрано файлов: {len(files)}", 0.46)
    presets, assets = preset_mod._classify_files(files)

    new = changed = unchanged = unknown = older = errors = 0
    target_set = source["id"]
    used_names: set[str] = set()
    total = len(presets)
    step = max(1, total // 10)
    core._notify(progress, "compare", f"сравнение пресетов (0/{total})", 0.50, 0, total)
    conn = db_store._connect()
    stage_root = Path(tempfile.mkdtemp(prefix="zapret-check-"))
    stage_cache: set[tuple[str, str]] = set()
    pending_sources: list[tuple[int, str, str, str, str, str]] = []
    try:
        source_root = db_migrate._data_root_stored(conn)
        for index, (rel, text) in enumerate(
            sorted(presets.items(), key=lambda item: item[0].lower())
        ):
            if progress is not None and index and index % step == 0:
                core._notify(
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

            digest = core._sha256_bytes(text.encode("utf-8"))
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
                item, skip = core._prepare_preset(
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
                pending_sources.append((
                    int(row["id"]), source["id"], rel, digest,
                    json.dumps(
                        versions[source["id"]],
                        ensure_ascii=False, sort_keys=True,
                    ),
                    now,
                ))
                unchanged += 1
            else:
                changed += 1
        if pending_sources:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO preset_sources(
                        preset_id, source_id, source_path, source_hash,
                        version_json, checked_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    pending_sources,
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
    finally:
        conn.close()
        shutil.rmtree(stage_root, ignore_errors=True)

    core._notify(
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
    core._notify(progress, "download", f"скачивание {source['repo']}…", 0.02)
    raw_zip = preset_mod._download_remote_zip(source["url"])
    core._notify(
        progress, "download",
        f"скачано {max(1, len(raw_zip) // 1024)} КБ", 0.15,
    )
    core._notify(progress, "extract", "распаковка архива…", 0.18)
    files = preset_mod._extract_source_files(raw_zip, source)
    core._notify(progress, "classify", f"разобрано файлов: {len(files)}", 0.22)

    def scaled(event: dict) -> None:
        if progress is None:
            return
        fraction = event.get("fraction")
        if isinstance(fraction, (int, float)):
            event = {**event, "fraction": 0.25 + 0.75 * float(fraction)}
        progress(event)

    result = core.import_files_db(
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

