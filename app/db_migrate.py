"""Черновая миграция пресетов/стратегий zapret2 в SQLite.

Не интегрировано в HTTP-панель: скрипт создаёт отдельную БД, переносит
текущие файлы пресетов и активный NFQWS2_OPT, затем пробует собрать
конфиг обратно и сравнить с исходным файлом.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app import db, db_reference
from app import presets as preset_mod
from app.config_model import ConfigModel
from app.strategies import Strategy, StrategySet, parse_strategy_options, serialize_strategy_set

NOW = lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")  # noqa: E731


class MigrationError(RuntimeError):
    """Ошибка первичной миграции."""


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_directive_line(line: str) -> tuple[str, str | None] | None:
    """Разобрать строку-директиву `--name[=value]`."""
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    if not stripped.startswith("--"):
        raise MigrationError(f"Не директива nfqws2: {line!r}")
    body = stripped[2:]
    if "=" in body:
        name, value = body.split("=", 1)
        return name, value
    return body, None


def split_lua_call(value: str) -> tuple[str, list[tuple[str, str | None]]]:
    """Разобрать `<func>[:param[=value]...]` с сохранением escape-последовательностей."""
    tokens: list[str] = []
    cur: list[str] = []
    i = 0
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value):
            cur.append(ch)
            cur.append(value[i + 1])
            i += 2
            continue
        if ch == ":":
            tokens.append("".join(cur))
            cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    tokens.append("".join(cur))
    if not tokens or not tokens[0]:
        raise MigrationError(f"Пустое имя Lua-функции: {value!r}")
    func = tokens[0]
    params: list[tuple[str, str | None]] = []
    for token in tokens[1:]:
        if token == "":
            # Сохраняем пустой сегмент как параметр с пустым именем,
            # чтобы не потерять данные при обратной сборке.
            params.append(("", None))
            continue
        if "=" in token:
            name, val = token.split("=", 1)
            params.append((name, val))
        else:
            params.append((token, None))
    return func, params


def format_lua_call(func: str, params: list[tuple[str, str | None]]) -> str:
    parts = [func]
    for name, val in params:
        parts.append(name if val is None else f"{name}={val}")
    return ":".join(parts)


def serialize_directive(
    option: str,
    value: str | None,
    lua_function: str | None = None,
    lua_params: list[tuple[str, str | None]] | None = None,
) -> str:
    if option == "lua-desync":
        if not lua_function:
            raise MigrationError("lua-desync без имени функции")
        value_text = format_lua_call(lua_function, lua_params or [])
        return f"--{option}={value_text}"
    if value is None:
        return f"--{option}"
    return f"--{option}={value}"


class _LuaCatalog:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.function_ids: dict[str, int] = {}
        self.param_ids: dict[tuple[int, str], int] = {}

    def function_id(self, name: str) -> int:
        fid = self.function_ids.get(name)
        if fid is not None:
            return fid
        row = self.conn.execute(
            "SELECT id FROM lua_desync_functions WHERE name = ?", (name,)
        ).fetchone()
        if row is None:
            cur = self.conn.execute(
                """
                INSERT INTO lua_desync_functions(
                    name, module, description, source_version, is_custom
                ) VALUES (?, ?, ?, ?, 1)
                """,
                (
                    name,
                    "observed",
                    "Функция из пресетов; заполнить из Lua-исходников",
                    "observed",
                ),
            )
            fid = int(cur.lastrowid)
        else:
            fid = int(row["id"])
        self.function_ids[name] = fid
        return fid

    def param_id(self, function_id: int, name: str) -> int:
        key = (function_id, name)
        pid = self.param_ids.get(key)
        if pid is not None:
            return pid
        row = self.conn.execute(
            "SELECT id FROM lua_desync_params WHERE function_id = ? AND name = ?",
            (function_id, name),
        ).fetchone()
        if row is None:
            cur = self.conn.execute(
                """
                INSERT INTO lua_desync_params(
                    function_id, name, value_kind, description, source_version, is_custom
                ) VALUES (?, ?, 'string', ?, 'observed', 1)
                """,
                (
                    function_id,
                    name,
                    "Наблюдаемый параметр из пресетов; заполнить из Lua-исходников",
                ),
            )
            pid = int(cur.lastrowid)
        else:
            pid = int(row["id"])
        self.param_ids[key] = pid
        return pid


def _parse_lines(
    lines: list[str],
    option_ids: dict[str, int],
    lua_catalog: _LuaCatalog,
) -> list[dict[str, Any]]:
    """Разобрать строки директив (без --name/--new) в структуру."""
    parsed: list[dict[str, Any]] = []
    for line in lines:
        item = parse_directive_line(line)
        if item is None:
            continue
        name, value = item
        if name in ("new", "name"):
            continue
        if name not in option_ids:
            raise MigrationError(f"Неизвестная опция nfqws2: --{name}")
        entry: dict[str, Any] = {
            "option": name,
            "value": value,
            "lua_function": None,
            "lua_params": [],
        }
        if name == "lua-desync":
            if value is None:
                raise MigrationError("--lua-desync без значения")
            func, params = split_lua_call(value)
            entry["lua_function"] = func
            entry["lua_params"] = params
            entry["value"] = None
            fid = lua_catalog.function_id(func)
            for pname, _pval in params:
                lua_catalog.param_id(fid, pname)
        parsed.append(entry)
    return parsed


def _canonical_directive_lines(directives: list[dict[str, Any]]) -> list[str]:
    return [
        serialize_directive(
            item["option"],
            item["value"],
            item.get("lua_function"),
            item.get("lua_params"),
        )
        for item in directives
    ]


def _canonical_strategy_lines(name: str, directives: list[dict[str, Any]]) -> list[str]:
    lines = [f"--name={name}"] if name else []
    lines.extend(_canonical_directive_lines(directives))
    return lines


def _canonical_preset_text(
    globals_dirs: list[dict[str, Any]],
    strategies: list[tuple[str, list[dict[str, Any]]]],
) -> str:
    lines = _canonical_directive_lines(globals_dirs)
    for idx, (name, directives) in enumerate(strategies):
        if idx:
            lines.append("--new")
        lines.extend(_canonical_strategy_lines(name, directives))
    return "\n".join(lines)


def _store_strategy(
    conn: sqlite3.Connection,
    name: str,
    directives: list[dict[str, Any]],
    option_ids: dict[str, int],
    lua_catalog: _LuaCatalog,
    cache: dict[str, int],
) -> tuple[int, bool]:
    body_text = "\n".join(_canonical_directive_lines(directives))
    body_hash = sha256_text(body_text)
    strategy_text = "\n".join(_canonical_strategy_lines(name, directives))
    strategy_hash = sha256_text(strategy_text)
    existing_id = cache.get(strategy_hash)
    if existing_id is None:
        row = conn.execute(
            "SELECT id FROM strategies WHERE strategy_hash = ?", (strategy_hash,)
        ).fetchone()
        if row is not None:
            existing_id = int(row["id"])
    if existing_id is not None:
        cache[strategy_hash] = existing_id
        return existing_id, False
    now = NOW()
    cur = conn.execute(
        """
        INSERT INTO strategies(name, description, body_hash, strategy_hash, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (name, "", body_hash, strategy_hash, now, now),
    )
    strategy_id = int(cur.lastrowid)
    for pos, item in enumerate(directives):
        option_id = option_ids[item["option"]]
        lua_function = item.get("lua_function")
        lua_function_id = None
        if lua_function:
            lua_function_id = lua_catalog.function_id(lua_function)
        conn.execute(
            """
            INSERT INTO strategy_directives(
                strategy_id, position, option_id, value_text,
                lua_function_id, lua_function_name
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                strategy_id,
                pos,
                option_id,
                item.get("value"),
                lua_function_id,
                lua_function,
            ),
        )
        for ppos, (pname, pval) in enumerate(item.get("lua_params") or []):
            param_id = lua_catalog.param_id(lua_function_id, pname)
            conn.execute(
                """
                INSERT INTO strategy_lua_params(
                    strategy_id, directive_position, param_position,
                    lua_param_id, param_name, value_text
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (strategy_id, pos, ppos, param_id, pname, pval),
            )
    cache[strategy_hash] = strategy_id
    return strategy_id, True


def _store_globals(
    conn: sqlite3.Connection,
    preset_id: int,
    directives: list[dict[str, Any]],
    option_ids: dict[str, int],
) -> None:
    for pos, item in enumerate(directives):
        conn.execute(
            "INSERT INTO preset_globals(preset_id, position, option_id, value_text) VALUES (?, ?, ?, ?)",
            (preset_id, pos, option_ids[item["option"]], item.get("value")),
        )


def _register_assets(
    conn: sqlite3.Connection, data_root: Path
) -> tuple[dict[tuple[str, str], int], int]:
    asset_ids: dict[tuple[str, str], int] = {}
    count = 0
    for kind in ("lua", "bin", "lists"):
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
            cur = conn.execute(
                """
                INSERT INTO asset_files(kind, rel, fs_path, sha256, size, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    kind,
                    rel,
                    str(path),
                    hashlib.sha256(data).hexdigest(),
                    len(data),
                    NOW(),
                ),
            )
            asset_ids[(kind, rel)] = int(cur.lastrowid)
            count += 1
    return asset_ids, count


def _store_working_set(
    conn: sqlite3.Connection,
    config_content: str,
    option_ids: dict[str, int],
    lua_catalog: _LuaCatalog,
    strategy_cache: dict[str, int],
) -> dict[str, Any]:
    model = ConfigModel(config_content)
    entry = model.by_name.get("NFQWS2_OPT")
    if entry is None:
        raise MigrationError("В конфиге нет NFQWS2_OPT")
    parsed = parse_strategy_options(entry.value)
    global_dirs = _parse_lines(parsed.global_lines, option_ids, lua_catalog)
    for pos, item in enumerate(global_dirs):
        conn.execute(
            "INSERT INTO working_globals(position, option_id, value_text) VALUES (?, ?, ?)",
            (pos, option_ids[item["option"]], item.get("value")),
        )
    strategy_ids: list[int] = []
    for pos, strategy in enumerate(parsed.strategies):
        lines = [ln for ln in strategy.lines if not ln.strip().startswith("--name=")]
        dirs = _parse_lines(lines, option_ids, lua_catalog)
        sid, _ = _store_strategy(
            conn, strategy.name, dirs, option_ids, lua_catalog, strategy_cache
        )
        conn.execute(
            "INSERT INTO working_strategies(position, strategy_id) VALUES (?, ?)",
            (pos, sid),
        )
        strategy_ids.append(sid)
    ports = {}
    for key, name in (("tcp", "NFQWS2_PORTS_TCP"), ("udp", "NFQWS2_PORTS_UDP")):
        e = model.by_name.get(name)
        if e is not None:
            ports[key] = e.value
            conn.execute(
                "INSERT OR REPLACE INTO app_state(key, value, updated_at) VALUES (?, ?, ?)",
                (f"working_ports_{key}", e.value, NOW()),
            )
    return {"strategies": len(strategy_ids), "globals": len(global_dirs), "ports": ports}


def _load_strategy_entry(conn: sqlite3.Connection, strategy_id: int) -> tuple[str, list[dict[str, Any]]]:
    srow = conn.execute("SELECT name FROM strategies WHERE id = ?", (strategy_id,)).fetchone()
    name = str(srow["name"]) if srow is not None else ""
    drows = conn.execute(
        """
        SELECT d.position, d.value_text, d.lua_function_name, o.name AS option_name
        FROM strategy_directives d
        JOIN nfqws2_options o ON o.id = d.option_id
        WHERE d.strategy_id = ? ORDER BY d.position
        """,
        (strategy_id,),
    ).fetchall()
    dirs: list[dict[str, Any]] = []
    for drow in drows:
        if drow["option_name"] == "lua-desync":
            prows = conn.execute(
                """
                SELECT param_name, value_text
                FROM strategy_lua_params
                WHERE strategy_id = ? AND directive_position = ?
                ORDER BY param_position
                """,
                (strategy_id, int(drow["position"])),
            ).fetchall()
            params = [(p["param_name"], p["value_text"]) for p in prows]
            dirs.append({
                "option": "lua-desync", "value": None,
                "lua_function": drow["lua_function_name"], "lua_params": params,
            })
        else:
            dirs.append({
                "option": drow["option_name"], "value": drow["value_text"],
                "lua_function": None, "lua_params": [],
            })
    return name, dirs


def _load_working(conn: sqlite3.Connection) -> dict[str, Any]:
    globals_rows = conn.execute(
        """
        SELECT o.name, g.value_text
        FROM working_globals g JOIN nfqws2_options o ON o.id = g.option_id
        ORDER BY g.position
        """
    ).fetchall()
    globals_lines = [
        serialize_directive(r["name"], r["value_text"]) for r in globals_rows
    ]

    strategies: list[Strategy] = []
    srows = conn.execute(
        """
        SELECT s.id
        FROM working_strategies w JOIN strategies s ON s.id = w.strategy_id
        ORDER BY w.position
        """
    ).fetchall()
    for srow in srows:
        sid = int(srow["id"])
        name, dirs = _load_strategy_entry(conn, sid)
        lines = _canonical_directive_lines(dirs)
        strategies.append(Strategy(name, lines))
    return {"globals_lines": globals_lines, "strategies": strategies}


def verify_database(conn: sqlite3.Connection) -> dict[str, Any]:
    """Пересобрать все пресеты из БД и проверить целостность."""
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    fk_errors = len(conn.execute("PRAGMA foreign_key_check").fetchall())
    mismatches: list[str] = []
    checked = 0
    rows = conn.execute(
        "SELECT id, set_id, name, content_hash FROM presets WHERE deleted_at IS NULL ORDER BY id"
    ).fetchall()
    for row in rows:
        pid = int(row["id"])
        grow = conn.execute(
            """
            SELECT o.name, g.value_text
            FROM preset_globals g JOIN nfqws2_options o ON o.id = g.option_id
            WHERE g.preset_id = ? ORDER BY g.position
            """,
            (pid,),
        ).fetchall()
        globals_dirs = [
            {"option": r["name"], "value": r["value_text"],
             "lua_function": None, "lua_params": []}
            for r in grow
        ]
        srows = conn.execute(
            """
            SELECT s.id FROM preset_strategies ps
            JOIN strategies s ON s.id = ps.strategy_id
            WHERE ps.preset_id = ? ORDER BY ps.position
            """,
            (pid,),
        ).fetchall()
        strategy_entries: list[tuple[str, list[dict[str, Any]]]] = []
        for srow in srows:
            strategy_entries.append(_load_strategy_entry(conn, int(srow["id"])))
        text = _canonical_preset_text(globals_dirs, strategy_entries)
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


def render_working_nfqws2(conn: sqlite3.Connection) -> str:
    """Собрать NFQWS2_OPT из working_* таблиц БД."""
    data = _load_working(conn)
    return serialize_strategy_set(
        StrategySet(global_lines=data["globals_lines"], strategies=data["strategies"])
    )


def render_full_config(conn: sqlite3.Connection, template_content: str) -> str:
    """Подставить собранные из БД NFQWS2_OPT и порты в копию конфига."""
    model = ConfigModel(template_content)
    updates: dict[str, dict[str, Any]] = {
        "NFQWS2_OPT": {"value": render_working_nfqws2(conn), "enabled": True}
    }
    for key, name in (("tcp", "NFQWS2_PORTS_TCP"), ("udp", "NFQWS2_PORTS_UDP")):
        row = conn.execute(
            "SELECT value FROM app_state WHERE key = ?", (f"working_ports_{key}",)
        ).fetchone()
        if row is not None:
            updates[name] = {"value": row["value"], "enabled": True}
    return model.apply(updates)


def migrate_presets(
    *,
    data_root: str | Path,
    config_path: str | Path,
    db_path: str | Path,
    replace: bool = False,
    convert_fn: Callable[[bytes, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Перенести пресеты/стратегии в новую SQLite-БД и вернуть отчёт."""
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
        db.init_schema(conn)
        report: dict[str, Any] = {
            "db": str(db_path),
            "data_root": str(data_root),
            "schema_version": db.SCHEMA_VERSION,
            "errors": [],
            "missing_assets": [],
        }
        with db.transaction(conn):
            seed = db_reference.seed_reference(conn)
            report["reference"] = seed
            option_ids = {
                r["name"]: int(r["id"])
                for r in conn.execute("SELECT id, name FROM nfqws2_options")
            }
            lua_catalog = _LuaCatalog(conn)
            strategy_cache: dict[str, int] = {}

            # --- наборы ---
            now = NOW()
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
                        sid,
                        title,
                        "local" if sid == preset_mod.LOCAL_SET else "remote",
                        src.get("repo"), src.get("url"), src.get("html_url"),
                        src.get("description"), src.get("presets_prefix"),
                        src.get("subdir"), now, now,
                    ),
                )

            # --- реестр файлов-ассетов (без BLOB) ---
            asset_ids, asset_count = _register_assets(conn, data_root)
            report["assets_registered"] = asset_count

            # --- пресеты ---
            preset_count = 0
            strategy_occurrences = 0
            new_strategies = 0
            preset_root = data_root / "presets"
            for sid in set_order:
                directory = preset_root / sid
                if not directory.is_dir():
                    continue
                for path in sorted(directory.glob("*.txt"), key=lambda p: p.name.lower()):
                    name = path.stem
                    try:
                        raw_text = path.read_text(encoding="utf-8")
                    except (OSError, UnicodeDecodeError) as exc:
                        report["errors"].append({"preset": f"{sid}/{name}", "error": str(exc)})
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
                        global_dirs = _parse_lines(conv.get("global_lines", []), option_ids, lua_catalog)
                        strategy_entries: list[tuple[str, list[dict[str, Any]]]] = []
                        strategy_ids: list[int] = []
                        for idx, s in enumerate(conv.get("strategies", [])):
                            sname = str(s.get("name") or f"Стратегия {idx + 1}")
                            lines = [
                                ln for ln in (s.get("lines") or [])
                                if not ln.strip().startswith("--name=")
                            ]
                            dirs = _parse_lines(lines, option_ids, lua_catalog)
                            strategy_entries.append((sname, dirs))
                            sid_strategy, is_new = _store_strategy(
                                conn, sname, dirs, option_ids, lua_catalog, strategy_cache
                            )
                            strategy_ids.append(sid_strategy)
                            if is_new:
                                new_strategies += 1
                        canonical = _canonical_preset_text(global_dirs, strategy_entries)
                        content_hash = sha256_text(canonical)
                        origin = str(meta.get("origin") or "")
                        hashes = meta.get("source_hashes") if isinstance(meta.get("source_hashes"), dict) else {}
                        versions = meta.get("source_versions") if isinstance(meta.get("source_versions"), dict) else {}
                        source_hash = None
                        if origin and origin in hashes:
                            source_hash = str(hashes[origin])
                        origin_version = versions.get(origin) if origin and isinstance(versions.get(origin), dict) else {}
                        ports = conv.get("ports") if isinstance(conv.get("ports"), dict) else {}
                        imported_at = str(meta.get("imported_at") or now)
                        cur = conn.execute(
                            """
                            INSERT INTO presets(
                                set_id, name, description, content_hash, source_hash,
                                source_path, origin_modified, origin_builtin,
                                ports_tcp, ports_udp, imported_at, updated_at, deleted_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                            """,
                            (
                                sid, name, "",
                                content_hash, source_hash,
                                meta.get("source"),
                                str(origin_version.get("modified") or "") if origin_version else "",
                                str(origin_version.get("builtin") or "") if origin_version else "",
                                ports.get("tcp") or None, ports.get("udp") or None,
                                imported_at, now,
                            ),
                        )
                        preset_id = int(cur.lastrowid)
                        _store_globals(conn, preset_id, global_dirs, option_ids)
                        for pos, strategy_id in enumerate(strategy_ids):
                            conn.execute(
                                "INSERT INTO preset_strategies(preset_id, position, strategy_id) VALUES (?, ?, ?)",
                                (preset_id, pos, strategy_id),
                            )
                        # ссылки на файлы-ассеты
                        all_lines = list(conv.get("global_lines", []))
                        for s in conv.get("strategies", []):
                            all_lines.extend(s.get("lines") or [])
                        refs = preset_mod.asset_refs("\n".join(all_lines))
                        for ref in refs:
                            if ref["kind"] == "windivert":
                                continue
                            key = (ref["kind"], ref["rel"])
                            aid = asset_ids.get(key)
                            if aid is None:
                                miss = f"{ref['kind']}/{ref['rel']}"
                                if miss not in report["missing_assets"]:
                                    report["missing_assets"].append(miss)
                                continue
                            conn.execute(
                                "INSERT OR IGNORE INTO preset_assets(preset_id, kind, rel, asset_file_id) VALUES (?, ?, ?, ?)",
                                (preset_id, ref["kind"], ref["rel"], aid),
                            )
                        preset_count += 1
                        strategy_occurrences += len(strategy_ids)
                    except Exception as exc:  # noqa: BLE001
                        report["errors"].append(
                            {"preset": f"{sid}/{name}", "error": f"{type(exc).__name__}: {exc}"}
                        )

            # --- активный конфиг / working set ---
            active_info: dict[str, Any] = {}
            if config_path.exists():
                config_content = config_path.read_text(encoding="utf-8")
                active_info = _store_working_set(
                    conn, config_content, option_ids, lua_catalog, strategy_cache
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
                    SELECT COUNT(*) FROM strategy_directives d
                    WHERE d.lua_function_id = lua_desync_functions.id
                )
                """
            )

        report["presets"] = preset_count
        report["preset_strategies_occurrences"] = strategy_occurrences
        report["strategies"] = conn.execute("SELECT COUNT(*) FROM strategies").fetchone()[0]
        report["strategies_new"] = new_strategies
        report["preset_globals"] = conn.execute("SELECT COUNT(*) FROM preset_globals").fetchone()[0]
        report["preset_assets"] = conn.execute("SELECT COUNT(*) FROM preset_assets").fetchone()[0]
        report["asset_files"] = conn.execute("SELECT COUNT(*) FROM asset_files").fetchone()[0]
        report["lua_functions"] = conn.execute("SELECT COUNT(*) FROM lua_desync_functions").fetchone()[0]
        report["lua_params"] = conn.execute("SELECT COUNT(*) FROM lua_desync_params").fetchone()[0]

        if config_path.exists():
            config_content = config_path.read_text(encoding="utf-8")
            generated_nfqws = render_working_nfqws2(conn)
            model = ConfigModel(config_content)
            original_entry = model.by_name.get("NFQWS2_OPT")
            original_nfqws = original_entry.value if original_entry else ""
            generated_full = render_full_config(conn, config_content)
            report["compare"] = {
                "nfqws2_opt_exact": generated_nfqws == original_nfqws,
                "nfqws2_opt_lines_generated": len(generated_nfqws.splitlines()),
                "nfqws2_opt_lines_original": len(original_nfqws.splitlines()),
                "config_exact": generated_full == config_content,
                "nfqws2_opt_generated_sha256": sha256_text(generated_nfqws),
                "nfqws2_opt_original_sha256": sha256_text(original_nfqws),
            }
            # сохраняем полный кандидат для ручного diff, не трогая рабочий конфиг
            candidate = db_path.with_name(db_path.name + ".config.generated")
            candidate.write_text(generated_full, encoding="utf-8")
            report["compare"]["candidate_config_path"] = str(candidate)
        report["verification"] = verify_database(conn)
        return report
    finally:
        if conn is not None:
            conn.close()
        preset_mod.DATA_ROOT = old["DATA_ROOT"]
        preset_mod.PRESETS_DIR = old["PRESETS_DIR"]
        preset_mod.MANAGED_DIR = old["MANAGED_DIR"]
        preset_mod.STATE_FILE = old["STATE_FILE"]
        preset_mod.TRASH_DIR = old["TRASH_DIR"]
