"""Legacy-миграция файловых пресетов/ассетов/списков в SQLite.

Одноразовый инструмент миграции и CLI (scripts/migrate_presets_db.py).
Основной runtime-код (db_store) использует только core-функции из app.db_migrate.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app import db, db_reference
from app import presets as preset_mod
from app.config_model import ConfigModel
from app.db_migrate import (
    NOW,
    MigrationError,
    _canonicalize_nfqws2_opt,
    _LuaCatalog,
    _secure_db_files,
    _store_working_set,
    ensure_preset_set,
    materialize_working,
    render_full_config,
    render_working_nfqws2,
    sha256_text,
    store_preset_record,
    verify_asset_refs,
    verify_database,
    verify_list_content,
)
from app.legacy_presets_assets import _register_assets, _register_lists
from app.legacy_presets_assets import sync_assets_and_lists as sync_assets_and_lists


@dataclass
class _PresetJobResult:
    set_id: str
    name: str
    raw_text: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    conv: dict[str, Any] | None = None
    error: dict[str, str] | None = None


def sync_presets_from_disk(
    conn: sqlite3.Connection,
    data_root: Path,
    *,
    set_id: str | None = None,
    names: list[str] | None = None,
    convert_fn: Callable[[bytes, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Инкрементально догрузить/обновить пресеты из data_root/presets."""
    convert = convert_fn or preset_mod.convert_preset
    option_ids = {
        r["name"]: int(r["id"]) for r in conn.execute("SELECT id, name FROM nfqws2_options")
    }
    if not option_ids:
        raise MigrationError("Справочник nfqws2_options пуст; сначала нужна миграция")
    lua_catalog = _LuaCatalog(conn)
    filters_cache: dict[str, tuple[int, str]] = {}
    targets_cache: dict[str, tuple[int, str]] = {}
    skeletons_cache: dict[str, tuple[int, str]] = {}
    strategy_cache: dict[str, int] = {}
    globals_cache: dict[str, tuple[int, str]] = {}
    preset_root = data_root / "presets"
    sets: list[str]
    if set_id:
        sets = [set_id]
    elif preset_root.is_dir():
        sets = sorted(
            p.name for p in preset_root.iterdir()
            if p.is_dir() and preset_mod._SET_RE.match(p.name)
        )
    else:
        sets = []
    stats: dict[str, Any] = {"new": 0, "updated": 0, "unchanged": 0, "deleted": 0, "errors": []}
    old = {
        "DATA_ROOT": preset_mod.DATA_ROOT,
        "PRESETS_DIR": preset_mod.PRESETS_DIR,
        "MANAGED_DIR": preset_mod.MANAGED_DIR,
        "STATE_FILE": preset_mod.STATE_FILE,
        "TRASH_DIR": preset_mod.TRASH_DIR,
    }
    preset_mod.DATA_ROOT = data_root
    preset_mod.PRESETS_DIR = data_root / "presets"
    preset_mod.MANAGED_DIR = data_root / "managed"
    preset_mod.STATE_FILE = data_root / "managed" / "state.json"
    preset_mod.TRASH_DIR = data_root / "managed" / "trash"
    try:
        for sid in sets:
            directory = preset_root / sid
            if names is not None:
                files = [directory / f"{name}.txt" for name in names]
            elif directory.is_dir():
                files = sorted(directory.glob("*.txt"), key=lambda p: p.name.lower())
            else:
                files = []
            seen: set[str] = set()
            for path in files:
                if not path.is_file():
                    continue
                name = path.stem
                try:
                    raw_text = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    stats["errors"].append({"preset": f"{sid}/{name}", "error": str(exc)})
                    continue
                seen.add(name)
                existing = conn.execute(
                    """
                    SELECT id, source_content, deleted_at FROM presets
                    WHERE set_id = ? AND name = ?
                    """,
                    (sid, name),
                ).fetchone()
                if (
                    existing is not None
                    and existing["deleted_at"] is None
                    and existing["source_content"] == raw_text
                ):
                    stats["unchanged"] += 1
                    continue
                meta: dict[str, Any] = {}
                meta_path = directory / f"{name}.json"
                if meta_path.exists():
                    try:
                        loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                        if isinstance(loaded, dict):
                            meta = loaded
                    except (OSError, ValueError):
                        meta = {}
                try:
                    conv = convert(raw_text.encode("utf-8"), name)
                    ensure_preset_set(conn, sid)
                    store_preset_record(
                        conn,
                        set_id=sid,
                        name=name,
                        raw_text=raw_text,
                        conv=conv,
                        meta=meta,
                        option_ids=option_ids,
                        lua_catalog=lua_catalog,
                        filters_cache=filters_cache,
                        targets_cache=targets_cache,
                        skeletons_cache=skeletons_cache,
                        strategy_cache=strategy_cache,
                        globals_cache=globals_cache,
                        source_root=str(data_root),
                    )
                    if existing is None or existing["deleted_at"] is not None:
                        stats["new"] += 1
                    else:
                        stats["updated"] += 1
                except Exception as exc:  # noqa: BLE001
                    stats["errors"].append(
                        {"preset": f"{sid}/{name}", "error": f"{type(exc).__name__}: {exc}"}
                    )
            if names is None and directory.is_dir():
                rows = conn.execute(
                    """
                    SELECT p.id, p.name FROM presets p
                    WHERE p.set_id = ? AND p.deleted_at IS NULL
                    """,
                    (sid,),
                ).fetchall()
                for row in rows:
                    if row["name"] in seen:
                        continue
                    conn.execute(
                        "UPDATE presets SET deleted_at = ?, updated_at = ? WHERE id = ?",
                        (NOW(), NOW(), int(row["id"])),
                    )
                    stats["deleted"] += 1
                    active = conn.execute(
                        "SELECT value FROM app_state WHERE key = 'active_preset_id'"
                    ).fetchone()
                    if active is not None and str(active["value"]) == str(row["id"]):
                        conn.execute(
                            "DELETE FROM app_state WHERE key = 'active_preset_id'"
                        )
    finally:
        preset_mod.DATA_ROOT = old["DATA_ROOT"]
        preset_mod.PRESETS_DIR = old["PRESETS_DIR"]
        preset_mod.MANAGED_DIR = old["MANAGED_DIR"]
        preset_mod.STATE_FILE = old["STATE_FILE"]
        preset_mod.TRASH_DIR = old["TRASH_DIR"]
    return stats
def migrate_presets(
    *,
    data_root: str | Path,
    config_path: str | Path,
    db_path: str | Path,
    replace: bool = False,
    convert_fn: Callable[[bytes, str], dict[str, Any]] | None = None,
    materialize_dir: str | Path | None = None,
    verify: bool = True,
    workers: int = 1,
) -> dict[str, Any]:
    """Перенести пресеты/стратегии/ассеты в новую SQLite-БД (схема v2)."""
    data_root = Path(data_root)
    config_path = Path(config_path)
    db_path = Path(db_path)
    if db_path.exists():
        if not replace:
            raise MigrationError(f"БД уже существует: {db_path} (укажите --replace)")
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(db_path) + suffix)
            if p.exists():
                p.unlink()

    convert = convert_fn or preset_mod.convert_preset
    old = {
        "DATA_ROOT": preset_mod.DATA_ROOT,
        "PRESETS_DIR": preset_mod.PRESETS_DIR,
        "MANAGED_DIR": preset_mod.MANAGED_DIR,
        "STATE_FILE": preset_mod.STATE_FILE,
        "TRASH_DIR": preset_mod.TRASH_DIR,
    }
    preset_mod.DATA_ROOT = data_root
    preset_mod.PRESETS_DIR = data_root / "presets"
    preset_mod.MANAGED_DIR = data_root / "managed"
    preset_mod.STATE_FILE = data_root / "managed" / "state.json"
    preset_mod.TRASH_DIR = data_root / "managed" / "trash"
    conn: sqlite3.Connection | None = None
    try:
        conn = db.connect(db_path)
        _secure_db_files(db_path)
        db.init_schema(conn)
        report: dict[str, Any] = {
            "db": str(db_path),
            "data_root": str(data_root),
            "schema_version": db.SCHEMA_VERSION,
            "errors": [],
            "missing_assets": [],
        }
        with db.transaction(conn):
            report["reference"] = db_reference.seed_reference(conn)
            option_ids = {
                r["name"]: int(r["id"])
                for r in conn.execute("SELECT id, name FROM nfqws2_options")
            }
            lua_catalog = _LuaCatalog(conn)
            filters_cache: dict[str, tuple[int, str]] = {}
            targets_cache: dict[str, tuple[int, str]] = {}
            skeletons_cache: dict[str, tuple[int, str]] = {}
            strategy_cache: dict[str, int] = {}
            globals_cache: dict[str, tuple[int, str]] = {}

            now = NOW()
            conn.execute(
                "INSERT OR REPLACE INTO app_state(key, value, updated_at) VALUES (?, ?, ?)",
                ("source_data_root", str(data_root), now),
            )
            set_order = [preset_mod.LOCAL_SET]
            for sid in preset_mod.REMOTE_SOURCES:
                if sid not in set_order:
                    set_order.append(sid)
            for sid in set_order:
                src = preset_mod.REMOTE_SOURCES.get(sid, {})
                title = preset_mod.SET_TITLES.get(sid, sid)
                conn.execute(
                    """
                    INSERT INTO preset_sets(
                        id, title, kind, repo, url, html_url, description,
                        presets_prefix, subdir, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sid, title, "local" if sid == preset_mod.LOCAL_SET else "remote",
                        src.get("repo"), src.get("url"), src.get("html_url"),
                        src.get("description"), src.get("presets_prefix"),
                        src.get("subdir"), now, now,
                    ),
                )

            asset_map, asset_stats = _register_assets(conn, data_root)
            list_stats = _register_lists(conn, data_root)
            report["assets"] = {**asset_stats, **list_stats}

            preset_count = 0
            strategy_occurrences = 0
            new_strategies = 0
            preset_root = data_root / "presets"
            source_root = str(data_root)
            jobs: list[tuple[str, str, Path]] = []
            for sid in set_order:
                directory = preset_root / sid
                if not directory.is_dir():
                    continue
                for path in sorted(directory.glob("*.txt"), key=lambda p: p.name.lower()):
                    jobs.append((sid, path.stem, path))

            def _convert_job(job: tuple[str, str, Path]) -> _PresetJobResult:
                sid, name, path = job
                try:
                    raw_text = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    return _PresetJobResult(
                        sid, name, error={"preset": f"{sid}/{name}", "error": str(exc)}
                    )
                meta: dict[str, Any] = {}
                meta_path = path.parent / f"{name}.json"
                if meta_path.exists():
                    try:
                        loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                        if isinstance(loaded, dict):
                            meta = loaded
                    except (OSError, ValueError):
                        meta = {}
                try:
                    conv = convert(raw_text.encode("utf-8"), name)
                except Exception as exc:  # noqa: BLE001
                    return _PresetJobResult(
                        sid,
                        name,
                        raw_text=raw_text,
                        meta=meta,
                        error={
                            "preset": f"{sid}/{name}",
                            "error": f"{type(exc).__name__}: {exc}",
                        },
                    )
                return _PresetJobResult(sid, name, raw_text=raw_text, meta=meta, conv=conv)

            worker_count = max(1, int(workers or 1))
            if worker_count > 1 and len(jobs) > 1:
                with ThreadPoolExecutor(max_workers=min(worker_count, len(jobs))) as pool:
                    converted = list(pool.map(_convert_job, jobs))
            else:
                converted = [_convert_job(job) for job in jobs]

            for item in converted:
                if item.error is not None:
                    report["errors"].append(item.error)
                    continue
                if item.raw_text is None or item.conv is None:
                    continue
                try:
                    _preset_id, is_new_count = store_preset_record(
                        conn,
                        set_id=item.set_id,
                        name=item.name,
                        raw_text=item.raw_text,
                        conv=item.conv,
                        meta=item.meta,
                        option_ids=option_ids,
                        lua_catalog=lua_catalog,
                        filters_cache=filters_cache,
                        targets_cache=targets_cache,
                        skeletons_cache=skeletons_cache,
                        strategy_cache=strategy_cache,
                        globals_cache=globals_cache,
                        source_root=source_root,
                    )
                    new_strategies += is_new_count
                    preset_count += 1
                    strategy_occurrences += len(item.conv.get("strategies") or [])
                except Exception as exc:  # noqa: BLE001
                    report["errors"].append(
                        {
                            "preset": f"{item.set_id}/{item.name}",
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                    )

            active_info: dict[str, Any] = {}
            if config_path.exists():
                config_content = config_path.read_text(encoding="utf-8")
                active_info = _store_working_set(
                    conn, config_content, option_ids, lua_catalog,
                    filters_cache, targets_cache, skeletons_cache, strategy_cache,
                    source_root,
                )
                report["active_config"] = {
                    "path": str(config_path),
                    "working_strategies": active_info["strategies"],
                    "working_globals": active_info["globals"],
                    "ports": active_info["ports"],
                }
                state_path = data_root / "managed" / "state.json"
                if state_path.exists():
                    try:
                        state = json.loads(state_path.read_text(encoding="utf-8"))
                        active_ref = str(state.get("active") or "")
                        if active_ref:
                            set_id, _, pname = active_ref.partition("/")
                            row = conn.execute(
                                "SELECT id FROM presets WHERE set_id = ? AND name = ?",
                                (set_id, pname),
                            ).fetchone()
                            if row is not None:
                                conn.execute(
                                    "INSERT OR REPLACE INTO app_state(key, value, updated_at) VALUES (?, ?, ?)",
                                    ("active_preset_id", str(row["id"]), NOW()),
                                )
                                report["active_preset"] = active_ref
                    except (OSError, ValueError):
                        pass
            else:
                report["active_config"] = {"path": str(config_path), "error": "not found"}

            conn.execute(
                """
                UPDATE lua_desync_functions
                SET observed_count = (
                    SELECT COUNT(*) FROM skeleton_directives d
                    WHERE d.lua_function_id = lua_desync_functions.id
                )
                """
            )

        report["presets"] = preset_count
        report["preset_strategies_occurrences"] = strategy_occurrences
        for table in (
            "global_sets", "filters", "targets", "skeletons", "strategies",
            "asset_files", "asset_blobs", "target_lists", "target_list_files",
            "preset_strategies",
            "global_directives", "filter_directives", "target_directives",
            "skeleton_directives", "skeleton_lua_params",
        ):
            report[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        report["target_list_items"] = conn.execute(
            "SELECT COALESCE(SUM(line_count), 0) FROM target_lists"
        ).fetchone()[0]
        report["lua_functions"] = conn.execute("SELECT COUNT(*) FROM lua_desync_functions").fetchone()[0]
        report["lua_params"] = conn.execute("SELECT COUNT(*) FROM lua_desync_params").fetchone()[0]

        if verify and config_path.exists():
            config_content = config_path.read_text(encoding="utf-8")
            generated_nfqws = render_working_nfqws2(conn)
            model = ConfigModel(config_content)
            original_entry = model.by_name.get("NFQWS2_OPT")
            original_nfqws = original_entry.value if original_entry else ""
            generated_full = render_full_config(conn, config_content)
            canonical_original = _canonicalize_nfqws2_opt(original_nfqws)
            ports_updates: dict[str, dict[str, Any]] = {}
            for key, name in (("tcp", "NFQWS2_PORTS_TCP"), ("udp", "NFQWS2_PORTS_UDP")):
                row = conn.execute(
                    "SELECT value FROM app_state WHERE key = ?", (f"working_ports_{key}",)
                ).fetchone()
                if row is not None:
                    ports_updates[name] = {"value": row["value"], "enabled": True}
            canonical_full = model.apply(
                {"NFQWS2_OPT": {"value": canonical_original, "enabled": True}, **ports_updates}
            )
            report["compare"] = {
                "nfqws2_opt_exact": generated_nfqws == original_nfqws,
                "nfqws2_opt_canonical_match": generated_nfqws == canonical_original,
                "nfqws2_opt_same_lines": sorted(generated_nfqws.splitlines())
                == sorted(original_nfqws.splitlines()),
                "nfqws2_opt_lines_generated": len(generated_nfqws.splitlines()),
                "nfqws2_opt_lines_original": len(original_nfqws.splitlines()),
                "config_exact": generated_full == config_content,
                "config_canonical_match": generated_full == canonical_full,
                "config_same_lines": sorted(generated_full.splitlines())
                == sorted(config_content.splitlines()),
                "nfqws2_opt_generated_sha256": sha256_text(generated_nfqws),
                "nfqws2_opt_original_sha256": sha256_text(original_nfqws),
            }
            candidate = db_path.with_name(db_path.name + ".config.generated")
            candidate.write_text(generated_full, encoding="utf-8")
            report["compare"]["candidate_config_path"] = str(candidate)

        if verify:
            report["verification"] = verify_database(conn)
            asset_verification = verify_asset_refs(conn)
            report["missing_assets"] = asset_verification["missing"]
            report["asset_verification"] = asset_verification
            report["list_verification"] = verify_list_content(conn)
        else:
            report["verification"] = {"skipped": True}
            report["missing_assets"] = []
            report["asset_verification"] = {"skipped": True}
            report["list_verification"] = {"skipped": True}

        if materialize_dir:
            mat = materialize_working(conn, materialize_dir)
            report["materialization"] = {
                "dir": mat["dir"],
                "generation": mat["generation"],
                "generation_dir": mat["generation_dir"],
                "manifest_path": mat["manifest_path"],
                "manifest_sha256": mat["manifest_sha256"],
                "count": mat["count"],
                "blob_count": mat["blob_count"],
                "list_count": mat["list_count"],
                "bytes": mat["bytes"],
            }
            if verify and config_path.exists():
                config_content = config_path.read_text(encoding="utf-8")
                rendered_current = render_full_config(
                    conn, config_content, asset_root=str(materialize_dir)
                )
                candidate_current = db_path.with_name(db_path.name + ".config.current_strategy")
                candidate_current.write_text(rendered_current, encoding="utf-8")
                report["materialization"]["config_path"] = str(candidate_current)
        _secure_db_files(db_path)
        return report
    finally:
        if conn is not None:
            conn.close()
        preset_mod.DATA_ROOT = old["DATA_ROOT"]
        preset_mod.PRESETS_DIR = old["PRESETS_DIR"]
        preset_mod.MANAGED_DIR = old["MANAGED_DIR"]
        preset_mod.STATE_FILE = old["STATE_FILE"]
        preset_mod.TRASH_DIR = old["TRASH_DIR"]

