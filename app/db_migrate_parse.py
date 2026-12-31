"""Разбор директив и хэшируемое хранение компонентов стратегий (filter/target/skeleton)."""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.strategies import (
    Strategy,
    StrategySet,
    parse_strategy_options,
    serialize_strategy_set,
)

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
# BLOB-ы храним только для lua/bin; lists импортируются в справочники.
BLOB_KINDS = ("lua", "bin")
LIST_IP_TYPES = frozenset({"ipv4", "ipv6", "cidr4", "cidr6"})
GENERATION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,100}$")


class MigrationError(RuntimeError):
    """Ошибка первичной миграции."""



def _lastrowid(cur: sqlite3.Cursor) -> int:
    value = cur.lastrowid
    if value is None:
        raise MigrationError("SQLite не вернул lastrowid")
    return int(value)


def _secure_db_files(db_path: Path) -> None:
    """Ограничить права на файлы SQLite (DB + WAL/SHM) до 0600."""
    for suffix in ("", "-wal", "-shm"):
        try:
            os.chmod(str(db_path) + suffix, 0o600)
        except OSError:
            pass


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
            fid = _lastrowid(cur)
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
            pid = _lastrowid(cur)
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
    cid = _lastrowid(cur)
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
    sid = _lastrowid(cur)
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
        if lua_function_id is not None:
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
    sid = _lastrowid(cur)
    strategy_cache[strategy_hash] = sid
    return sid, True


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
