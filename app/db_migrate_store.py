"""Запись working-набора и пресетов в SQLite."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from app import presets as preset_mod
from app.config_model import ConfigModel
from app.db_migrate_parse import (
    NOW,
    MigrationError,
    _lastrowid,
    _LuaCatalog,
    _parse_simple_lines,
    _parse_skeleton_lines,
    _split_profile_lines,
    _store_plain_component,
    _store_skeleton,
    _store_strategy,
    sha256_text,
)
from app.db_migrate_render import render_preset
from app.strategies import Strategy, parse_strategy_options


def store_working_set_from_lines(
    conn: sqlite3.Connection,
    global_lines: list[str],
    strategies: list[Strategy],
    ports: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Заменить working_* на переданный StrategySet (без активного пресета)."""
    option_ids = {
        r["name"]: int(r["id"]) for r in conn.execute("SELECT id, name FROM nfqws2_options")
    }
    if not option_ids:
        raise MigrationError("Справочник nfqws2_options пуст")
    lua_catalog = _LuaCatalog(conn)
    filters_cache: dict[str, tuple[int, str]] = {}
    targets_cache: dict[str, tuple[int, str]] = {}
    skeletons_cache: dict[str, tuple[int, str]] = {}
    strategy_cache: dict[str, int] = {}
    globals_dirs = _parse_simple_lines(global_lines, option_ids)
    global_id, _ = _store_plain_component(
        conn, table="global_sets", hash_column="global_hash",
        directives_table="global_directives", fk_column="global_set_id",
        directives=globals_dirs, option_ids=option_ids, cache={},
    )
    conn.execute(
        "INSERT OR REPLACE INTO app_state(key, value, updated_at) VALUES (?, ?, ?)",
        ("working_global_set_id", str(global_id), NOW()),
    )
    conn.execute("DELETE FROM working_strategies")
    count = 0
    for pos, strategy in enumerate(strategies):
        lines = [ln for ln in strategy.lines if not ln.strip().startswith("--name=")]
        f_lines, t_lines, s_lines = _split_profile_lines(lines)
        f_dirs = _parse_simple_lines(f_lines, option_ids)
        t_dirs = _parse_simple_lines(t_lines, option_ids)
        s_dirs = _parse_skeleton_lines(s_lines, option_ids, lua_catalog)
        fid, fhash = _store_plain_component(
            conn, table="filters", hash_column="filter_hash",
            directives_table="filter_directives", fk_column="filter_id",
            directives=f_dirs, option_ids=option_ids, cache=filters_cache,
        )
        tid, thash = _store_plain_component(
            conn, table="targets", hash_column="target_hash",
            directives_table="target_directives", fk_column="target_id",
            directives=t_dirs, option_ids=option_ids, cache=targets_cache,
        )
        kid, khash = _store_skeleton(conn, s_dirs, option_ids, lua_catalog, skeletons_cache)
        sid, _ = _store_strategy(conn, fid, fhash, tid, thash, kid, khash, strategy_cache)
        conn.execute(
            "INSERT INTO working_strategies(position, strategy_id, profile_name) VALUES (?, ?, ?)",
            (pos, sid, strategy.name),
        )
        count += 1
    if ports is not None:
        for key in ("tcp", "udp"):
            if key not in ports:
                continue
            conn.execute(
                "INSERT OR REPLACE INTO app_state(key, value, updated_at) VALUES (?, ?, ?)",
                (f"working_ports_{key}", str(ports.get(key) or ""), NOW()),
            )
    return {"strategies": count, "globals": len(globals_dirs), "ports": ports or {}}


def _store_working_set(
    conn: sqlite3.Connection,
    config_content: str,
    option_ids: dict[str, int],
    lua_catalog: _LuaCatalog,
    filters_cache: dict[str, tuple[int, str]],
    targets_cache: dict[str, tuple[int, str]],
    skeletons_cache: dict[str, tuple[int, str]],
    strategy_cache: dict[str, int],
    source_root: str,
) -> dict[str, Any]:
    model = ConfigModel(config_content)
    entry = model.by_name.get("NFQWS2_OPT")
    if entry is None:
        raise MigrationError("В конфиге нет NFQWS2_OPT")
    parsed = parse_strategy_options(entry.value)
    globals_dirs = _parse_simple_lines(parsed.global_lines, option_ids)
    global_id, _ = _store_plain_component(
        conn, table="global_sets", hash_column="global_hash",
        directives_table="global_directives", fk_column="global_set_id",
        directives=globals_dirs, option_ids=option_ids,
        cache={},
    )
    conn.execute(
        "INSERT OR REPLACE INTO app_state(key, value, updated_at) VALUES (?, ?, ?)",
        ("working_global_set_id", str(global_id), NOW()),
    )
    strategies = 0
    for pos, strategy in enumerate(parsed.strategies):
        lines = [ln for ln in strategy.lines if not ln.strip().startswith("--name=")]
        f_lines, t_lines, s_lines = _split_profile_lines(lines)
        f_dirs = _parse_simple_lines(f_lines, option_ids)
        t_dirs = _parse_simple_lines(t_lines, option_ids)
        s_dirs = _parse_skeleton_lines(s_lines, option_ids, lua_catalog)
        fid, fhash = _store_plain_component(
            conn, table="filters", hash_column="filter_hash",
            directives_table="filter_directives", fk_column="filter_id",
            directives=f_dirs, option_ids=option_ids, cache=filters_cache,
        )
        tid, thash = _store_plain_component(
            conn, table="targets", hash_column="target_hash",
            directives_table="target_directives", fk_column="target_id",
            directives=t_dirs, option_ids=option_ids, cache=targets_cache,
        )
        kid, khash = _store_skeleton(conn, s_dirs, option_ids, lua_catalog, skeletons_cache)
        sid, _ = _store_strategy(conn, fid, fhash, tid, thash, kid, khash, strategy_cache)
        conn.execute(
            "INSERT INTO working_strategies(position, strategy_id, profile_name) VALUES (?, ?, ?)",
            (pos, sid, strategy.name),
        )
        strategies += 1
    ports: dict[str, str] = {}
    for key, name in (("tcp", "NFQWS2_PORTS_TCP"), ("udp", "NFQWS2_PORTS_UDP")):
        e = model.by_name.get(name)
        if e is not None:
            ports[key] = e.value
            conn.execute(
                "INSERT OR REPLACE INTO app_state(key, value, updated_at) VALUES (?, ?, ?)",
                (f"working_ports_{key}", e.value, NOW()),
            )
    return {"strategies": strategies, "globals": len(globals_dirs), "ports": ports}




def ensure_preset_set(conn: sqlite3.Connection, set_id: str, now: str | None = None) -> None:
    """Создать строку preset_sets для известного/нового набора."""
    if conn.execute("SELECT 1 FROM preset_sets WHERE id = ?", (set_id,)).fetchone():
        return
    src = preset_mod.REMOTE_SOURCES.get(set_id, {})
    title = preset_mod.SET_TITLES.get(set_id, set_id)
    stamp = now or NOW()
    conn.execute(
        """
        INSERT INTO preset_sets(
            id, title, kind, repo, url, html_url, description,
            presets_prefix, subdir, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            set_id, title,
            "local" if set_id == preset_mod.LOCAL_SET else "remote",
            src.get("repo"), src.get("url"), src.get("html_url"),
            src.get("description"), src.get("presets_prefix"),
            src.get("subdir"), stamp, stamp,
        ),
    )


def store_preset_record(
    conn: sqlite3.Connection,
    *,
    set_id: str,
    name: str,
    raw_text: str,
    conv: dict[str, Any],
    meta: dict[str, Any] | None,
    option_ids: dict[str, int],
    lua_catalog: _LuaCatalog,
    filters_cache: dict[str, tuple[int, str]],
    targets_cache: dict[str, tuple[int, str]],
    skeletons_cache: dict[str, tuple[int, str]],
    strategy_cache: dict[str, int],
    globals_cache: dict[str, tuple[int, str]],
    source_root: str | None = None,
) -> tuple[int, int]:
    """Вставить/обновить пресет и его компоненты. Возвращает (preset_id, новых стратегий)."""
    meta = meta or {}
    now = NOW()
    ensure_preset_set(conn, set_id, now)
    global_dirs = _parse_simple_lines(conv.get("global_lines", []), option_ids)
    global_id, _ = _store_plain_component(
        conn, table="global_sets", hash_column="global_hash",
        directives_table="global_directives", fk_column="global_set_id",
        directives=global_dirs, option_ids=option_ids, cache=globals_cache,
    )
    strategy_links: list[tuple[int, str]] = []
    new_strategies = 0
    for idx, s in enumerate(conv.get("strategies", [])):
        sname = str(s.get("name") or f"Стратегия {idx + 1}")
        raw_lines = s.get("lines") or []
        f_lines, t_lines, s_lines = _split_profile_lines(raw_lines)
        f_dirs = _parse_simple_lines(f_lines, option_ids)
        t_dirs = _parse_simple_lines(t_lines, option_ids)
        s_dirs = _parse_skeleton_lines(s_lines, option_ids, lua_catalog)
        fid, fhash = _store_plain_component(
            conn, table="filters", hash_column="filter_hash",
            directives_table="filter_directives", fk_column="filter_id",
            directives=f_dirs, option_ids=option_ids, cache=filters_cache,
        )
        tid, thash = _store_plain_component(
            conn, table="targets", hash_column="target_hash",
            directives_table="target_directives", fk_column="target_id",
            directives=t_dirs, option_ids=option_ids, cache=targets_cache,
        )
        kid, khash = _store_skeleton(conn, s_dirs, option_ids, lua_catalog, skeletons_cache)
        strategy_id, is_new = _store_strategy(
            conn, fid, fhash, tid, thash, kid, khash, strategy_cache
        )
        strategy_links.append((strategy_id, sname))
        if is_new:
            new_strategies += 1

    origin = str(meta.get("origin") or "")
    hashes: dict[str, Any] = {}
    raw_hashes = meta.get("source_hashes")
    if isinstance(raw_hashes, dict):
        hashes = raw_hashes
    versions: dict[str, Any] = {}
    raw_versions = meta.get("source_versions")
    if isinstance(raw_versions, dict):
        versions = raw_versions
    source_hash = str(hashes[origin]) if origin and origin in hashes else None
    origin_version: dict[str, Any] = {}
    raw_origin_version = versions.get(origin) if origin else None
    if isinstance(raw_origin_version, dict):
        origin_version = raw_origin_version
    ports: dict[str, Any] = {}
    raw_ports = conv.get("ports")
    if isinstance(raw_ports, dict):
        ports = raw_ports
    source_text = str(meta.get("source") or "") or None
    report_text = conv.get("report")
    report_value = str(report_text) if report_text else None
    fields = (
        str(meta.get("description") or ""),
        global_id,
        source_hash,
        source_text,
        str(origin_version.get("modified") or "") if origin_version else "",
        str(origin_version.get("builtin") or "") if origin_version else "",
        ports.get("tcp") or None,
        ports.get("udp") or None,
        raw_text,
        report_value,
        sha256_text(raw_text),
        now,
    )
    existing = conn.execute(
        "SELECT id, imported_at FROM presets WHERE set_id = ? AND name = ?",
        (set_id, name),
    ).fetchone()
    if existing is None:
        imported_at = str(meta.get("imported_at") or now)
        cur = conn.execute(
            """
            INSERT INTO presets(
                set_id, name, description, global_set_id, content_hash,
                source_hash, source_path, origin_modified, origin_builtin,
                ports_tcp, ports_udp, source_content, source_report,
                source_sha256, imported_at, updated_at, deleted_at
            ) VALUES (?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
            """,
            (
                set_id, name, fields[0], fields[1], fields[2], fields[3],
                fields[4], fields[5], fields[6], fields[7], fields[8],
                fields[9], fields[10], imported_at, now,
            ),
        )
        preset_id = _lastrowid(cur)
    else:
        preset_id = int(existing["id"])
        imported_at = str(meta.get("imported_at") or existing["imported_at"] or now)
        conn.execute(
            """
            UPDATE presets SET
                description = ?, global_set_id = ?, source_hash = ?,
                source_path = ?, origin_modified = ?, origin_builtin = ?,
                ports_tcp = ?, ports_udp = ?, source_content = ?,
                source_report = ?, source_sha256 = ?, imported_at = ?,
                updated_at = ?, deleted_at = NULL
            WHERE id = ?
            """,
            (*fields[:11], imported_at, now, preset_id),
        )
        conn.execute("DELETE FROM preset_strategies WHERE preset_id = ?", (preset_id,))
    for pos, (strategy_id, profile_name) in enumerate(strategy_links):
        conn.execute(
            """
            INSERT INTO preset_strategies(preset_id, position, strategy_id, profile_name)
            VALUES (?, ?, ?, ?)
            """,
            (preset_id, pos, strategy_id, profile_name),
        )
    rendered = render_preset(conn, preset_id, data_root=source_root)
    conn.execute(
        "UPDATE presets SET content_hash = ? WHERE id = ?",
        (sha256_text(rendered), preset_id),
    )
    conn.execute("DELETE FROM preset_sources WHERE preset_id = ?", (preset_id,))
    source_ids = set(hashes) | set(versions)
    if origin:
        source_ids.add(origin)
    for sid in sorted(str(x) for x in source_ids if x):
        src_hash = hashes.get(sid)
        ver = versions.get(sid)
        if not src_hash and isinstance(ver, dict):
            src_hash = ver.get("hash")
        if not src_hash and sid == origin:
            src_hash = source_hash
        if not src_hash and not ver and not source_text:
            continue
        conn.execute(
            """
            INSERT OR REPLACE INTO preset_sources(
                preset_id, source_id, source_path, source_hash,
                version_json, checked_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                preset_id,
                sid,
                source_text if (sid == origin or len(source_ids) == 1) else None,
                str(src_hash) if src_hash else None,
                json.dumps(ver, ensure_ascii=False, sort_keys=True) if isinstance(ver, dict) else None,
                now,
            ),
        )
    return preset_id, new_strategies

