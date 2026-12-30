"""Импорт пресетов и ассетов из дерева файлов/ZIP в файловый формат."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path, PurePosixPath

from app.presets_common import LOCAL_SET
from app.presets_common import facade as p


def _import_one(
    name: str,
    text: str,
    assets: dict[tuple[str, str], bytes],
    overwrite: bool,
    source: str,
    validator: Callable[[str, str], None] | None = None,
    origin: str = "",
    set_id: str = LOCAL_SET,
) -> dict:
    target_set = p.normalize_set(set_id)
    path = p.preset_path(name, target_set)
    if path.exists() and not overwrite:
        raise p.PresetError("Пресет уже существует (включите перезапись)")

    refs = p.asset_refs(text)
    missing: list[str] = []
    used: set[str] = set()
    written: set[str] = set()
    pending_writes: list[tuple[Path, bytes]] = []
    pending_dirs: list[Path] = []
    rewritten = text

    for ref in refs:
        if ref["kind"] == "windivert":
            continue
        target = p._safe_asset_target(ref["kind"], ref["rel"])
        source_data = p._find_asset(assets, ref["kind"], ref["rel"])

        if source_data is None:
            if (
                not target.exists()
                and ref["kind"] == "lists"
                and target.name.lower().startswith("list-")
            ):
                alt_name = target.name[5:]
                if alt_name and alt_name not in (".", ".."):
                    alt_target = target.with_name(alt_name)
                    if alt_target.exists():
                        target = alt_target
            if not target.exists():
                if ref.get("optional"):
                    pending_dirs.append(target.parent)
                    used.add(str(target))
                    final_text = str(target)
                    if ref["raw"] != final_text:
                        rewritten = p._replace_ref(rewritten, ref["raw"], final_text)
                    continue
                missing.append(f"{ref['kind']}/{ref['rel']}")
                continue
        else:
            if target.exists():
                try:
                    same = p._sha256(target.read_bytes()) == p._sha256(source_data)
                except OSError:
                    same = False
                if not same:
                    digest = p._sha256(source_data)
                    target = p._safe_asset_target(
                        ref["kind"],
                        ref["rel"],
                        conflict_digest=digest[:16],
                    )
                    already_written = False
                    if target.exists():
                        try:
                            already_written = (
                                p._sha256(target.read_bytes()) == digest
                            )
                        except OSError:
                            already_written = False
                    if not already_written:
                        pending_writes.append((target, source_data))
                        written.add(str(target))
            else:
                pending_writes.append((target, source_data))
                written.add(str(target))

        used.add(str(target))
        final_text = str(target)
        if ref["raw"] != final_text:
            rewritten = p._replace_ref(rewritten, ref["raw"], final_text)

    if missing:
        raise p.PresetError(
            "Не хватает файлов: " + ", ".join(sorted(set(missing))[:20])
        )

    unchanged = False
    if path.exists() and not pending_writes:
        try:
            unchanged = path.read_text(encoding="utf-8") == rewritten
        except OSError:
            unchanged = False

    meta_before = p._read_meta(name, target_set)
    digest = p._sha256(text.encode("utf-8"))
    incoming_version = p._preset_version(text)
    versions = dict(meta_before.get("source_versions") or {})
    stored_version = versions.get(origin) if origin else None

    if not unchanged and stored_version:
        newer = p._version_newer(incoming_version, stored_version)
        if newer is False:
            raise p.PresetError(
                "версия источника старее установленной — обновление пропущено"
            )

    if not unchanged:
        newly_created: list[Path] = []
        try:
            for directory in pending_dirs:
                directory.mkdir(parents=True, exist_ok=True)
            for target_path, target_data in pending_writes:
                existed = target_path.exists()
                p._atomic_write_bytes(target_path, target_data)
                if not existed:
                    newly_created.append(target_path)
            if validator is not None:
                validator(name, rewritten)
        except Exception:
            for created in newly_created:
                try:
                    created.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

        hashes = dict(meta_before.get("source_hashes") or {})
        if origin:
            hashes[origin] = digest
            versions[origin] = {**incoming_version, "hash": digest}
        p._atomic_write_text(path, rewritten)
        p._write_meta(
            name,
            {
                "name": name,
                "set": target_set,
                "source": source,
                "origin": origin or None,
                "source_hashes": hashes,
                "source_versions": versions,
                "imported_at": p._now(),
                "assets_used": sorted(used),
                "assets_written": sorted(written),
                "missing": [],
                "strategies": p._count_strategies(rewritten),
            },
            target_set,
        )
    else:
        # Пресет не изменился: обновляем сведения об источнике, если их не было.
        if origin:
            hashes = dict(meta_before.get("source_hashes") or {})
            changed_meta = False
            if not hashes.get(origin):
                hashes[origin] = digest
                changed_meta = True
            if versions.get(origin) != {**incoming_version, "hash": digest}:
                versions[origin] = {**incoming_version, "hash": digest}
                changed_meta = True
            if changed_meta:
                meta_before.update(
                    {
                        "name": name,
                        "set": target_set,
                        "source": source,
                        "source_hashes": hashes,
                        "source_versions": versions,
                        "imported_at": meta_before.get("imported_at") or p._now(),
                        "strategies": p._count_strategies(rewritten),
                    }
                )
                p._write_meta(name, meta_before, target_set)
    return {
        "name": name,
        "set": target_set,
        "assets_used": sorted(used),
        "assets_written": sorted(written),
        "strategies": p._count_strategies(rewritten),
        "unchanged": unchanged,
    }


def import_tree(
    files: dict[str, bytes],
    overwrite: bool = False,
    validator: Callable[[str, str], None] | None = None,
    origin: str = "",
    progress: Callable[[dict], None] | None = None,
    set_id: str = LOCAL_SET,
) -> dict:
    target_set = p.normalize_set(set_id)
    if not files:
        raise p.PresetError("Не передано ни одного файла")
    if len(files) > p.MAX_ZIP_FILES:
        raise p.PresetError("Слишком много файлов")
    if sum(len(data) for data in files.values()) > p.MAX_ZIP_BYTES:
        raise p.PresetError("Слишком большой объём файлов")

    presets, assets = p._classify_files(files)
    if not presets:
        raise p.PresetError(
            "Не найдено пресетов (ожидается папка presets с *.txt)"
        )

    imported: list[dict] = []
    skipped: list[dict] = []
    errors: list[dict] = []
    used: set[str] = set()
    written: set[str] = set()
    names: set[str] = set()
    unchanged_count = 0
    total = len(presets)
    p._notify(progress, "import", f"импорт пресетов (0/{total})", 0.0, 0, total)

    for index, (rel, text) in enumerate(
        sorted(presets.items(), key=lambda item: item[0].lower())
    ):
        base = PurePosixPath(rel).stem.strip() or "preset"
        p._notify(
            progress,
            "import",
            f"импорт {index + 1}/{total}: {base}",
            (index + 1) / max(1, total),
            index + 1,
            total,
        )
        try:
            name = p._unique_name(p._safe_name(base), names)
            names.add(name)
            result = _import_one(
                name,
                text,
                assets,
                overwrite,
                rel,
                validator,
                origin,
                target_set,
            )
            used.update(result.pop("assets_used", []))
            written.update(result.pop("assets_written", []))
            imported.append(result)
            if result.get("unchanged"):
                unchanged_count += 1
            else:
                p._notify(
                    progress,
                    "updated",
                    f"обновлён: {name}",
                    None,
                    index + 1,
                    total,
                )
        except p.PresetError as exc:
            message = str(exc)
            if (
                "уже существует" in message
                or "старее" in message
            ):
                skipped.append({"preset": base, "reason": message})
                p._notify(
                    progress,
                    "skipped",
                    f"пропущен: {base} — {message}",
                    None,
                    index + 1,
                    total,
                )
            else:
                errors.append({"preset": base, "error": message})
                p._notify(
                    progress,
                    "error",
                    f"ошибка: {base} — {message}",
                    None,
                    index + 1,
                    total,
                )

    updated = len(imported) - unchanged_count
    older_skipped = sum(
        1 for item in skipped if "старее" in item.get("reason", "")
    )
    p._notify(
        progress,
        "done",
        f"обновлено {updated}, без изменений {unchanged_count}, "
        f"пропущено {len(skipped)}"
        + (f" (старее {older_skipped})" if older_skipped else "")
        + f", ошибок {len(errors)}",
        1.0,
        total,
        total,
    )
    return {
        "imported": imported,
        "updated": updated,
        "unchanged": unchanged_count,
        "skipped": skipped,
        "errors": errors,
        "set": target_set,
        "assets_used": len(used),
        "assets_copied": len(written),
    }


def import_zip(
    data: bytes,
    overwrite: bool = False,
    validator: Callable[[str, str], None] | None = None,
    progress: Callable[[dict], None] | None = None,
    set_id: str = LOCAL_SET,
) -> dict:
    return import_tree(
        p._read_zip_files(data),
        overwrite,
        validator=validator,
        progress=progress,
        set_id=set_id,
    )
