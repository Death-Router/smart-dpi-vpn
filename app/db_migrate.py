"""Черновая миграция пресетов/стратегий zapret2 в SQLite (схема v2).

Стратегия = filter + skeleton + targets. Имя профиля (`--name`) хранится в
привязке к пресету/working-набору, а не в identity стратегии.
Ассеты lua/bin/lists хранятся в БД как content-addressed BLOB-ы и
материализуются в каталог current_strategy перед применением.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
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

FILTER_OPTIONS = frozenset({
    "filter-l3", "filter-tcp", "filter-udp", "filter-icmp", "filter-ipp",
    "filter-l7", "filter-ssid", "filter-ssid-neg", "filter-mark",
})
TARGET_OPTIONS = frozenset({
    "hostlist", "hostlist-domains", "hostlist-exclude",
    "hostlist-exclude-domains", "hostlist-auto",
    "hostlist-auto-fail-threshold", "hostlist-auto-fail-time",
    "hostlist-auto-retrans-threshold", "hostlist-auto-retrans-maxseq",
    "hostlist-auto-retrans-reset", "hostlist-auto-incoming-maxseq",
    "hostlist-auto-udp-out", "hostlist-auto-udp-in", "hostlist-auto-debug",
    "ipset", "ipset-ip", "ipset-exclude", "ipset-exclude-ip",
})
ASSET_PATH_RE = re.compile(r"/var/lib/zapret2/(lua|bin|lists)/[^\s\"']+")
# Для тестов DATA_ROOT может быть временным; используем префикс из env/аргумента.
KIND_DIRS = ("lua", "bin", "lists")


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


def _parse_simple_lines(
    lines: list[str],
    option_ids: dict[str, int],
) -> list[dict[str, Any]]:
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
        parsed.append({"option": name, "value": value})
    return parsed


def _parse_skeleton_lines(
    lines: list[str],
    option_ids: dict[str, int],
    lua_catalog: _LuaCatalog,
) -> list[dict[str, Any]]:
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


def _canonical_plain(directives: list[dict[str, Any]]) -> str:
    return "\n".join(
        serialize_directive(item["option"], item.get("value")) for item in directives
    )


def _canonical_skeleton(directives: list[dict[str, Any]]) -> str:
    return "\n".join(
        serialize_directive(
            item["option"], item.get("value"),
            item.get("lua_function"), item.get("lua_params"),
        )
        for item in directives
    )


def _store_plain_component(
    conn: sqlite3.Connection,
    *,
    table: str,
    hash_column: str,
    directives_table: str,
    fk_column: str,
    directives: list[dict[str, Any]],
    option_ids: dict[str, int],
    cache: dict[str, tuple[int, str]],
) -> tuple[int, str]:
    text = _canonical_plain(directives)
    comp_hash = sha256_text(text)
    cached = cache.get(comp_hash)
    if cached is not None:
        return cached
    row = conn.execute(
        f"SELECT id FROM {table} WHERE {hash_column} = ?", (comp_hash,)
    ).fetchone()
    if row is not None:
        result = (int(row["id"]), comp_hash)
        cache[comp_hash] = result
        return result
    cur = conn.execute(
        f"INSERT INTO {table}({hash_column}, created_at) VALUES (?, ?)",
        (comp_hash, NOW()),
    )
    cid = int(cur.lastrowid)
    for pos, item in enumerate(directives):
        conn.execute(
            f"INSERT INTO {directives_table}({fk_column}, position, option_id, value_text) "
            f"VALUES (?, ?, ?, ?)",
            (cid, pos, option_ids[item["option"]], item.get("value")),
        )
    result = (cid, comp_hash)
    cache[comp_hash] = result
    return result


def _store_skeleton(
    conn: sqlite3.Connection,
    directives: list[dict[str, Any]],
    option_ids: dict[str, int],
    lua_catalog: _LuaCatalog,
    cache: dict[str, tuple[int, str]],
) -> tuple[int, str]:
    text = _canonical_skeleton(directives)
    comp_hash = sha256_text(text)
    cached = cache.get(comp_hash)
    if cached is not None:
        return cached
    row = conn.execute(
        "SELECT id FROM skeletons WHERE skeleton_hash = ?", (comp_hash,)
    ).fetchone()
    if row is not None:
        result = (int(row["id"]), comp_hash)
        cache[comp_hash] = result
        return result
    cur = conn.execute(
        "INSERT INTO skeletons(skeleton_hash, created_at) VALUES (?, ?)",
        (comp_hash, NOW()),
    )
    sid = int(cur.lastrowid)
    for pos, item in enumerate(directives):
        lua_function = item.get("lua_function")
        lua_function_id = None
        if lua_function:
            lua_function_id = lua_catalog.function_id(lua_function)
        conn.execute(
            """
            INSERT INTO skeleton_directives(
                skeleton_id, position, option_id, value_text,
                lua_function_id, lua_function_name
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                sid, pos, option_ids[item["option"]], item.get("value"),
                lua_function_id, lua_function,
            ),
        )
        for ppos, (pname, pval) in enumerate(item.get("lua_params") or []):
            param_id = lua_catalog.param_id(lua_function_id, pname)
            conn.execute(
                """
                INSERT INTO skeleton_lua_params(
                    skeleton_id, directive_position, param_position,
                    lua_param_id, param_name, value_text
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (sid, pos, ppos, param_id, pname, pval),
            )
    result = (sid, comp_hash)
    cache[comp_hash] = result
    return result


def _store_strategy(
    conn: sqlite3.Connection,
    filter_id: int, filter_hash: str,
    target_id: int, target_hash: str,
    skeleton_id: int, skeleton_hash: str,
    strategy_cache: dict[str, int],
) -> tuple[int, bool]:
    strategy_hash = sha256_text(f"{filter_hash}\n{target_hash}\n{skeleton_hash}")
    existing = strategy_cache.get(strategy_hash)
    if existing is not None:
        return existing, False
    row = conn.execute(
        "SELECT id FROM strategies WHERE strategy_hash = ?", (strategy_hash,)
    ).fetchone()
    if row is not None:
        sid = int(row["id"])
        strategy_cache[strategy_hash] = sid
        return sid, False
    cur = conn.execute(
        """
        INSERT INTO strategies(filter_id, skeleton_id, target_id, strategy_hash, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (filter_id, skeleton_id, target_id, strategy_hash, NOW()),
    )
    sid = int(cur.lastrowid)
    strategy_cache[strategy_hash] = sid
    return sid, True


def _register_assets(
    conn: sqlite3.Connection, data_root: Path
) -> tuple[dict[tuple[str, str], str], dict[str, Any]]:
    asset_map: dict[tuple[str, str], str] = {}
    files = 0
    blobs_created = 0
    for kind in KIND_DIRS:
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
                INSERT INTO asset_files(kind, rel, fs_path, blob_hash, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (kind, rel, str(path), digest, NOW()),
            )
            asset_map[(kind, rel)] = digest
            files += 1
    return asset_map, {"asset_files": files, "asset_blobs": blobs_created}


def _split_profile_lines(
    lines: list[str],
) -> tuple[list[str], list[str], list[str]]:
    filter_lines: list[str] = []
    target_lines: list[str] = []
    skeleton_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        item = parse_directive_line(line)
        if item is None:
            continue
        name, _value = item
        if name == "name":
            continue
        if name == "new":
            continue
        if name in FILTER_OPTIONS:
            filter_lines.append(line)
        elif name in TARGET_OPTIONS:
            target_lines.append(line)
        else:
            skeleton_lines.append(line)
    return filter_lines, target_lines, skeleton_lines


def _canonicalize_nfqws2_opt(text: str) -> str:
    """Привести старый NFQWS2_OPT к каноническому порядку filter→target→skeleton."""
    parsed = parse_strategy_options(text)
    global_lines = [
        line.rstrip() for line in parsed.global_lines
        if line.strip() and not line.strip().startswith("#")
    ]
    strategies: list[Strategy] = []
    for strategy in parsed.strategies:
        f_lines: list[str] = []
        t_lines: list[str] = []
        s_lines: list[str] = []
        for line in strategy.lines:
            item = parse_directive_line(line)
            if item is None:
                continue
            name, _value = item
            if name in ("name", "new"):
                continue
            stripped = line.rstrip()
            if name in FILTER_OPTIONS:
                f_lines.append(stripped)
            elif name in TARGET_OPTIONS:
                t_lines.append(stripped)
            else:
                s_lines.append(stripped)
        strategies.append(Strategy(strategy.name, f_lines + t_lines + s_lines))
    return serialize_strategy_set(StrategySet(global_lines=global_lines, strategies=strategies))


def _replace_asset_root(value: str | None, source_root: str, target_root: str | None) -> str | None:
    if value is None or not target_root:
        return value
    src = source_root.rstrip("/\\")
    dst = target_root.rstrip("/\\")
    if src and src != dst:
        for sep in ("/", "\\"):
            value = value.replace(src + sep, dst + sep)
    return value


def _load_simple_directives(
    conn: sqlite3.Connection, table: str, fk: str, cid: int
) -> list[dict[str, Any]]:
    rows = conn.execute(
        f"""
        SELECT o.name AS option_name, d.value_text
        FROM {table} d JOIN nfqws2_options o ON o.id = d.option_id
        WHERE d.{fk} = ? ORDER BY d.position
        """,
        (cid,),
    ).fetchall()
    return [{"option": r["option_name"], "value": r["value_text"]} for r in rows]


def _load_skeleton_directives(
    conn: sqlite3.Connection, skeleton_id: int
) -> list[dict[str, Any]]:
    drows = conn.execute(
        """
        SELECT d.position, d.value_text, d.lua_function_name, o.name AS option_name
        FROM skeleton_directives d JOIN nfqws2_options o ON o.id = d.option_id
        WHERE d.skeleton_id = ? ORDER BY d.position
        """,
        (skeleton_id,),
    ).fetchall()
    dirs: list[dict[str, Any]] = []
    for d in drows:
        if d["option_name"] == "lua-desync":
            prows = conn.execute(
                """
                SELECT param_name, value_text FROM skeleton_lua_params
                WHERE skeleton_id = ? AND directive_position = ?
                ORDER BY param_position
                """,
                (skeleton_id, int(d["position"])),
            ).fetchall()
            dirs.append({
                "option": "lua-desync", "value": None,
                "lua_function": d["lua_function_name"],
                "lua_params": [(p["param_name"], p["value_text"]) for p in prows],
            })
        else:
            dirs.append({
                "option": d["option_name"], "value": d["value_text"],
                "lua_function": None, "lua_params": [],
            })
    return dirs


def _load_strategy_lines(
    conn: sqlite3.Connection, strategy_id: int,
    source_root: str, target_root: str | None = None,
) -> list[str]:
    row = conn.execute(
        "SELECT filter_id, skeleton_id, target_id FROM strategies WHERE id = ?",
        (strategy_id,),
    ).fetchone()
    if row is None:
        raise MigrationError(f"Стратегия не найдена: {strategy_id}")
    lines: list[str] = []
    for table, fk, cid in (
        ("filter_directives", "filter_id", int(row["filter_id"])),
        ("target_directives", "target_id", int(row["target_id"])),
    ):
        for item in _load_simple_directives(conn, table, fk, cid):
            val = _replace_asset_root(item.get("value"), source_root, target_root)
            lines.append(serialize_directive(item["option"], val))
    for item in _load_skeleton_directives(conn, int(row["skeleton_id"])):
        if item["option"] == "lua-desync":
            params = [
                (name, _replace_asset_root(val, source_root, target_root))
                for name, val in item["lua_params"]
            ]
            lines.append(
                serialize_directive("lua-desync", None, item["lua_function"], params)
            )
        else:
            val = _replace_asset_root(item.get("value"), source_root, target_root)
            lines.append(serialize_directive(item["option"], val))
    return lines


def _data_root_stored(conn: sqlite3.Connection, explicit: str | None = None) -> str:
    if explicit:
        return str(explicit)
    row = conn.execute(
        "SELECT value FROM app_state WHERE key = 'source_data_root'"
    ).fetchone()
    if row is not None:
        return str(row["value"])
    return os.getenv("ZAPRET_DATA_ROOT", "/var/lib/zapret2")


def _render_global_lines(
    conn: sqlite3.Connection, global_set_id: int,
    source_root: str, target_root: str | None = None,
) -> list[str]:
    lines: list[str] = []
    for item in _load_simple_directives(conn, "global_directives", "global_set_id", global_set_id):
        val = _replace_asset_root(item.get("value"), source_root, target_root)
        lines.append(serialize_directive(item["option"], val))
    return lines


def render_working_nfqws2(
    conn: sqlite3.Connection,
    *,
    asset_root: str | None = None,
    data_root: str | None = None,
) -> str:
    """Собрать NFQWS2_OPT из working-набора БД."""
    source_root = _data_root_stored(conn, data_root)
    grow = conn.execute(
        "SELECT value FROM app_state WHERE key = 'working_global_set_id'"
    ).fetchone()
    global_lines: list[str] = []
    if grow is not None:
        global_lines = _render_global_lines(
            conn, int(grow["value"]), source_root, asset_root
        )
    strategies: list[Strategy] = []
    rows = conn.execute(
        "SELECT strategy_id, profile_name FROM working_strategies ORDER BY position"
    ).fetchall()
    for row in rows:
        lines = _load_strategy_lines(
            conn, int(row["strategy_id"]), source_root, asset_root
        )
        strategies.append(Strategy(row["profile_name"] or "", lines))
    return serialize_strategy_set(StrategySet(global_lines=global_lines, strategies=strategies))


def render_preset(
    conn: sqlite3.Connection,
    preset_id: int,
    *,
    asset_root: str | None = None,
    data_root: str | None = None,
) -> str:
    """Собрать NFQWS2_OPT конкретного пресета из БД."""
    source_root = _data_root_stored(conn, data_root)
    prow = conn.execute(
        "SELECT global_set_id FROM presets WHERE id = ?", (preset_id,)
    ).fetchone()
    if prow is None:
        raise MigrationError(f"Пресет не найден: {preset_id}")
    global_lines = _render_global_lines(
        conn, int(prow["global_set_id"]), source_root, asset_root
    )
    strategies: list[Strategy] = []
    rows = conn.execute(
        """
        SELECT ps.strategy_id, ps.profile_name
        FROM preset_strategies ps WHERE ps.preset_id = ? ORDER BY ps.position
        """,
        (preset_id,),
    ).fetchall()
    for row in rows:
        lines = _load_strategy_lines(
            conn, int(row["strategy_id"]), source_root, asset_root
        )
        strategies.append(Strategy(row["profile_name"] or "", lines))
    return serialize_strategy_set(StrategySet(global_lines=global_lines, strategies=strategies))


def render_full_config(
    conn: sqlite3.Connection,
    template_content: str,
    *,
    asset_root: str | None = None,
    data_root: str | None = None,
) -> str:
    """Подставить собранные из БД NFQWS2_OPT и порты в копию конфига."""
    model = ConfigModel(template_content)
    updates: dict[str, dict[str, Any]] = {
        "NFQWS2_OPT": {
            "value": render_working_nfqws2(conn, asset_root=asset_root, data_root=data_root),
            "enabled": True,
        }
    }
    for key, name in (("tcp", "NFQWS2_PORTS_TCP"), ("udp", "NFQWS2_PORTS_UDP")):
        row = conn.execute(
            "SELECT value FROM app_state WHERE key = ?", (f"working_ports_{key}",)
        ).fetchone()
        if row is not None:
            updates[name] = {"value": row["value"], "enabled": True}
    return model.apply(updates)


def _collect_working_asset_refs(conn: sqlite3.Connection, data_root: Path) -> dict[tuple[str, str], str]:
    """Собрать (kind, rel) из working-опций (оригинальные пути source_data_root)."""
    source_root = _data_root_stored(conn)
    grow = conn.execute(
        "SELECT value FROM app_state WHERE key = 'working_global_set_id'"
    ).fetchone()
    lines: list[str] = []
    if grow is not None:
        lines.extend(_render_global_lines(conn, int(grow["value"]), source_root))
    for row in conn.execute(
        "SELECT strategy_id FROM working_strategies ORDER BY position"
    ).fetchall():
        lines.extend(_load_strategy_lines(conn, int(row["strategy_id"]), source_root))
    refs: dict[tuple[str, str], str] = {}
    for ref in preset_mod.asset_refs("\n".join(lines)):
        if ref["kind"] == "windivert":
            continue
        refs[(ref["kind"], ref["rel"])] = ref["raw"]
    return refs


def materialize_working(
    conn: sqlite3.Connection,
    target_dir: str | Path,
    *,
    clean: bool = True,
) -> dict[str, Any]:
    """Разложить BLOB-ассеты текущего working-набора в каталог current_strategy."""
    root = Path(target_dir)
    if root.exists():
        if not clean:
            raise MigrationError(f"Каталог уже существует: {root}")
        shutil.rmtree(root)
    root.mkdir(parents=True, exist_ok=True)
    refs = _collect_working_asset_refs(conn, root)
    written: list[dict[str, Any]] = []
    for (kind, rel), _raw in sorted(refs.items()):
        posix = Path(rel)
        if posix.is_absolute() or ".." in posix.parts or not rel:
            raise MigrationError(f"Недопустимый путь ассета: {kind}/{rel}")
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
        dest = root / kind / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        data = bytes(row["content"])
        if hashlib.sha256(data).hexdigest() != row["blob_hash"]:
            raise MigrationError(f"Повреждён blob: {row['blob_hash']}")
        tmp = dest.with_name(dest.name + ".tmp")
        tmp.write_bytes(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, dest)
        written.append({"kind": kind, "rel": rel, "size": int(row["size"]), "sha256": row["blob_hash"]})
    return {"dir": str(root), "files": written, "count": len(written), "bytes": sum(int(w["size"]) for w in written)}


def verify_asset_refs(conn: sqlite3.Connection) -> dict[str, Any]:
    """Проверить, что все файловые ссылки в директивах есть в asset_files."""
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
                exists = conn.execute(
                    "SELECT 1 FROM asset_files WHERE kind = ? AND rel = ?",
                    (ref["kind"], ref["rel"]),
                ).fetchone()
                if exists is None:
                    missing.add(f"{ref['kind']}/{ref['rel']}")
    return {"refs_checked": checked, "missing": sorted(missing)}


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


def migrate_presets(
    *,
    data_root: str | Path,
    config_path: str | Path,
    db_path: str | Path,
    replace: bool = False,
    convert_fn: Callable[[bytes, str], dict[str, Any]] | None = None,
    materialize_dir: str | Path | None = None,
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
            report["assets"] = asset_stats

            preset_count = 0
            strategy_occurrences = 0
            new_strategies = 0
            preset_root = data_root / "presets"
            source_root = str(data_root)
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
                        global_dirs = _parse_simple_lines(conv.get("global_lines", []), option_ids)
                        global_id, _ = _store_plain_component(
                            conn, table="global_sets", hash_column="global_hash",
                            directives_table="global_directives", fk_column="global_set_id",
                            directives=global_dirs, option_ids=option_ids,
                            cache=globals_cache,
                        )
                        strategy_links: list[tuple[int, str]] = []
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
                                directives=f_dirs, option_ids=option_ids,
                                cache=filters_cache,
                            )
                            tid, thash = _store_plain_component(
                                conn, table="targets", hash_column="target_hash",
                                directives_table="target_directives", fk_column="target_id",
                                directives=t_dirs, option_ids=option_ids,
                                cache=targets_cache,
                            )
                            kid, khash = _store_skeleton(
                                conn, s_dirs, option_ids, lua_catalog, skeletons_cache
                            )
                            strategy_id, is_new = _store_strategy(
                                conn, fid, fhash, tid, thash, kid, khash, strategy_cache
                            )
                            strategy_links.append((strategy_id, sname))
                            if is_new:
                                new_strategies += 1
                        origin = str(meta.get("origin") or "")
                        hashes = meta.get("source_hashes") if isinstance(meta.get("source_hashes"), dict) else {}
                        versions = meta.get("source_versions") if isinstance(meta.get("source_versions"), dict) else {}
                        source_hash = str(hashes[origin]) if origin and origin in hashes else None
                        origin_version = versions.get(origin) if origin and isinstance(versions.get(origin), dict) else {}
                        ports = conv.get("ports") if isinstance(conv.get("ports"), dict) else {}
                        imported_at = str(meta.get("imported_at") or now)
                        cur = conn.execute(
                            """
                            INSERT INTO presets(
                                set_id, name, description, global_set_id, content_hash,
                                source_hash, source_path, origin_modified, origin_builtin,
                                ports_tcp, ports_udp, imported_at, updated_at, deleted_at
                            ) VALUES (?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                            """,
                            (
                                sid, name, "", global_id, source_hash,
                                meta.get("source"),
                                str(origin_version.get("modified") or "") if origin_version else "",
                                str(origin_version.get("builtin") or "") if origin_version else "",
                                ports.get("tcp") or None, ports.get("udp") or None,
                                imported_at, now,
                            ),
                        )
                        preset_id = int(cur.lastrowid)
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
                        preset_count += 1
                        strategy_occurrences += len(strategy_links)
                    except Exception as exc:  # noqa: BLE001
                        report["errors"].append(
                            {"preset": f"{sid}/{name}", "error": f"{type(exc).__name__}: {exc}"}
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
            "asset_files", "asset_blobs", "preset_strategies",
            "global_directives", "filter_directives", "target_directives",
            "skeleton_directives", "skeleton_lua_params",
        ):
            report[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        report["lua_functions"] = conn.execute("SELECT COUNT(*) FROM lua_desync_functions").fetchone()[0]
        report["lua_params"] = conn.execute("SELECT COUNT(*) FROM lua_desync_params").fetchone()[0]

        if config_path.exists():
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

        report["verification"] = verify_database(conn)
        asset_verification = verify_asset_refs(conn)
        report["missing_assets"] = asset_verification["missing"]
        report["asset_verification"] = asset_verification

        if materialize_dir:
            mat = materialize_working(conn, materialize_dir, clean=True)
            report["materialization"] = {
                "dir": mat["dir"],
                "count": mat["count"],
                "bytes": mat["bytes"],
            }
            if config_path.exists():
                config_content = config_path.read_text(encoding="utf-8")
                rendered_current = render_full_config(
                    conn, config_content, asset_root=str(materialize_dir)
                )
                candidate_current = db_path.with_name(db_path.name + ".config.current_strategy")
                candidate_current.write_text(rendered_current, encoding="utf-8")
                report["materialization"]["config_path"] = str(candidate_current)
        return report
    finally:
        if conn is not None:
            conn.close()
        preset_mod.DATA_ROOT = old["DATA_ROOT"]
        preset_mod.PRESETS_DIR = old["PRESETS_DIR"]
        preset_mod.MANAGED_DIR = old["MANAGED_DIR"]
        preset_mod.STATE_FILE = old["STATE_FILE"]
        preset_mod.TRASH_DIR = old["TRASH_DIR"]
