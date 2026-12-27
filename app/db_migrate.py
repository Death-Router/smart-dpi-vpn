"""Черновая миграция пресетов/стратегий zapret2 в SQLite (схема v3).

Стратегия = filter + skeleton + targets. Имя профиля (`--name`) хранится в
привязке к пресету/working-набору, а не в identity стратегии.
Lua/bin-ассеты хранятся в БД как content-addressed BLOB-ы, а списки целей
(hostlist/ipset) импортируются в таблицы-справочники target_lists /
target_list_items / target_list_files. Все нужные файлы материализуются в
каталог current_strategy (generation-каталог + атомарное переключение).
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import shutil
import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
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
# BLOB-ы храним только для lua/bin; lists импортируются в справочники.
BLOB_KINDS = ("lua", "bin")
LIST_IP_TYPES = frozenset({"ipv4", "ipv6", "cidr4", "cidr6"})
GENERATION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,100}$")


class MigrationError(RuntimeError):
    """Ошибка первичной миграции."""


@dataclass
class _PresetJobResult:
    set_id: str
    name: str
    raw_text: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    conv: dict[str, Any] | None = None
    error: dict[str, str] | None = None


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


def _register_assets(
    conn: sqlite3.Connection, data_root: Path
) -> tuple[dict[tuple[str, str], str], dict[str, Any]]:
    asset_map: dict[tuple[str, str], str] = {}
    files = 0
    blobs_created = 0
    for kind in BLOB_KINDS:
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
            _validate_rel(rel)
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
                INSERT INTO asset_files(kind, rel, blob_hash, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (kind, rel, digest, NOW()),
            )
            asset_map[(kind, rel)] = digest
            files += 1
    return asset_map, {"asset_files": files, "asset_blobs": blobs_created}


def _validate_rel(rel: str) -> PurePosixPath:
    """Проверить относительный путь ассета/списка от path traversal."""
    if not rel or "\\" in rel:
        raise MigrationError(f"Недопустимый относительный путь: {rel!r}")
    posix = PurePosixPath(rel)
    if posix.is_absolute() or ".." in posix.parts or not posix.parts:
        raise MigrationError(f"Недопустимый относительный путь: {rel!r}")
    return posix


def _classify_list_item(value: str) -> str:
    """Тип строки списка: домен, IP/CIDR, wildcard, regex, include или other."""
    if value.startswith("@"):
        return "include"
    if value.startswith("/") or (len(value) > 1 and value.endswith("/")):
        return "regex"
    if value and (value[0].isdigit() or ":" in value):
        try:
            net = ipaddress.ip_network(value, strict=False)
        except ValueError:
            pass
        else:
            has_prefix = "/" in value
            if isinstance(net, ipaddress.IPv4Network):
                return "cidr4" if has_prefix else "ipv4"
            return "cidr6" if has_prefix else "ipv6"
    if "*" in value or "?" in value:
        return "wildcard"
    if "/" in value or ":" in value or any(ch.isspace() for ch in value):
        return "other"
    return "domain"


def _split_list_lines(text: str) -> tuple[list[str], str, bool]:
    """Разделить текст списка на строки, сохранив EOL и наличие финального перевода."""
    eol = "crlf" if "\r\n" in text else "lf"
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    final_newline = normalized.endswith("\n")
    if not normalized:
        return [], eol, final_newline
    if final_newline:
        normalized = normalized[:-1]
    return normalized.split("\n"), eol, final_newline


def _render_list_rows(
    rows: list[sqlite3.Row] | list[dict[str, Any]],
    eol: str,
    final_newline: bool,
) -> str:
    """Восстановить текст списка из строк справочника."""
    sep = "\r\n" if eol == "crlf" else "\n"
    lines: list[str] = []
    for row in rows:
        lines.append(str(row["raw_text"]))
    text = sep.join(lines)
    if lines and final_newline:
        text += sep
    return text


def _parse_list_file(
    data: bytes, rel: str
) -> dict[str, Any]:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MigrationError(f"Список {rel} не в UTF-8: {exc}") from exc
    lines, eol, final_newline = _split_list_lines(text)
    entries: list[dict[str, Any]] = []
    item_types: set[str] = set()
    item_count = 0
    comment_count = 0
    for position, raw_line in enumerate(lines):
        stripped = raw_line.strip()
        if not stripped:
            entries.append({
                "position": position, "entry_type": "blank",
                "item_type": None, "value": None, "raw_text": raw_line,
            })
        elif stripped.startswith("#"):
            comment_count += 1
            entries.append({
                "position": position, "entry_type": "comment",
                "item_type": None, "value": stripped, "raw_text": raw_line,
            })
        else:
            item_count += 1
            item_type = _classify_list_item(stripped)
            item_types.add(item_type)
            entries.append({
                "position": position, "entry_type": "item",
                "item_type": item_type, "value": stripped, "raw_text": raw_line,
            })
    has_ip = bool(item_types & LIST_IP_TYPES)
    has_non_ip = bool(item_types - LIST_IP_TYPES)
    if not item_types:
        list_format = "empty"
    elif has_ip and has_non_ip:
        list_format = "mixed"
    elif has_ip:
        list_format = "ipset"
    else:
        list_format = "hostlist"
    canonical = _render_list_rows(entries, eol, final_newline).encode("utf-8")
    return {
        "entries": entries,
        "format": list_format,
        "line_count": len(entries),
        "item_count": item_count,
        "comment_count": comment_count,
        "eol": eol,
        "final_newline": final_newline,
        "source_sha256": hashlib.sha256(data).hexdigest(),
        "content_hash": hashlib.sha256(canonical).hexdigest(),
        "size": len(data),
    }


def _store_parsed_list(
    conn: sqlite3.Connection,
    rel: str,
    parsed: dict[str, Any],
    source_path: str | None = None,
) -> int:
    """Сохранить разобранный список в target_lists* и вернуть list_id."""
    del source_path  # совместимость сигнатуры: путь на диске больше не хранится
    content_hash = parsed["content_hash"]
    row = conn.execute(
        "SELECT id FROM target_lists WHERE content_hash = ?", (content_hash,)
    ).fetchone()
    if row is None:
        cur = conn.execute(
            """
            INSERT INTO target_lists(
                content_hash, format, line_count, item_count, comment_count, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                content_hash, parsed["format"], parsed["line_count"],
                parsed["item_count"], parsed["comment_count"], NOW(),
            ),
        )
        list_id = _lastrowid(cur)
        conn.executemany(
            """
            INSERT INTO target_list_items(
                list_id, position, entry_type, item_type, value, raw_text
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    list_id, entry["position"], entry["entry_type"],
                    entry["item_type"], entry["value"], entry["raw_text"],
                )
                for entry in parsed["entries"]
            ],
        )
    else:
        list_id = int(row["id"])
    existing = conn.execute(
        "SELECT id FROM target_list_files WHERE rel = ?", (rel,)
    ).fetchone()
    values = (
        list_id, parsed["source_sha256"], parsed["size"], parsed["line_count"],
        parsed["item_count"], parsed["comment_count"], parsed["eol"],
        1 if parsed["final_newline"] else 0, NOW(),
    )
    if existing is None:
        conn.execute(
            """
            INSERT INTO target_list_files(
                rel, list_id, source_sha256, size, line_count, item_count,
                comment_count, eol, final_newline, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (rel, *values),
        )
    else:
        conn.execute(
            """
            UPDATE target_list_files SET
                list_id = ?, source_sha256 = ?, size = ?, line_count = ?,
                item_count = ?, comment_count = ?, eol = ?, final_newline = ?,
                updated_at = ?
            WHERE rel = ?
            """,
            (*values, rel),
        )
    return list_id


def _register_lists(conn: sqlite3.Connection, data_root: Path) -> dict[str, Any]:
    """Импортировать lists/*.txt в таблицы-справочники target_lists*."""
    stats = {
        "target_lists": 0,
        "target_list_files": 0,
        "target_list_items": 0,
        "target_list_host_items": 0,
        "target_list_ip_items": 0,
    }
    root = data_root / "lists"
    if not root.is_dir():
        return stats
    by_hash: dict[str, int] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        _validate_rel(rel)
        try:
            data = path.read_bytes()
        except OSError:
            continue
        parsed = _parse_list_file(data, rel)
        content_hash = parsed["content_hash"]
        list_id = by_hash.get(content_hash)
        if list_id is None:
            row = conn.execute(
                "SELECT id FROM target_lists WHERE content_hash = ?", (content_hash,)
            ).fetchone()
            if row is not None:
                list_id = int(row["id"])
            else:
                cur = conn.execute(
                    """
                    INSERT INTO target_lists(
                        content_hash, format, line_count, item_count, comment_count, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        content_hash, parsed["format"], parsed["line_count"],
                        parsed["item_count"], parsed["comment_count"], NOW(),
                    ),
                )
                list_id = _lastrowid(cur)
                conn.executemany(
                    """
                    INSERT INTO target_list_items(
                        list_id, position, entry_type, item_type, value, raw_text
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            list_id, entry["position"], entry["entry_type"],
                            entry["item_type"], entry["value"], entry["raw_text"],
                        )
                        for entry in parsed["entries"]
                    ],
                )
                stats["target_lists"] += 1
                stats["target_list_items"] += parsed["line_count"]
                stats["target_list_host_items"] += sum(
                    1 for e in parsed["entries"]
                    if e["entry_type"] == "item" and e["item_type"] not in LIST_IP_TYPES
                )
                stats["target_list_ip_items"] += sum(
                    1 for e in parsed["entries"]
                    if e["entry_type"] == "item" and e["item_type"] in LIST_IP_TYPES
                )
            by_hash[content_hash] = list_id
        conn.execute(
            """
            INSERT INTO target_list_files(
                rel, list_id, source_sha256, size, line_count, item_count,
                comment_count, eol, final_newline, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rel, list_id, parsed["source_sha256"], parsed["size"],
                parsed["line_count"], parsed["item_count"],
                parsed["comment_count"], parsed["eol"],
                1 if parsed["final_newline"] else 0, NOW(),
            ),
        )
        stats["target_list_files"] += 1
    return stats


def sync_assets_and_lists(conn: sqlite3.Connection, data_root: Path) -> dict[str, Any]:
    """Инкрементально синхронизировать lua/bin BLOB-ы и lists со справочниками."""
    stats = {
        "asset_files_updated": 0,
        "asset_files_removed": 0,
        "target_list_files_updated": 0,
        "target_list_files_removed": 0,
        "target_lists_created": 0,
    }
    for kind in BLOB_KINDS:
        root = data_root / kind
        seen: set[str] = set()
        if root.is_dir():
            for path in sorted(root.rglob("*")):
                if not path.is_file():
                    continue
                rel = path.relative_to(root).as_posix()
                _validate_rel(rel)
                try:
                    data = path.read_bytes()
                except OSError:
                    continue
                digest = hashlib.sha256(data).hexdigest()
                seen.add(rel)
                row = conn.execute(
                    "SELECT blob_hash FROM asset_files WHERE kind = ? AND rel = ?",
                    (kind, rel),
                ).fetchone()
                if row is not None and row["blob_hash"] == digest:
                    continue
                if conn.execute(
                    "SELECT 1 FROM asset_blobs WHERE hash = ?", (digest,)
                ).fetchone() is None:
                    conn.execute(
                        "INSERT INTO asset_blobs(hash, size, content, created_at) VALUES (?, ?, ?, ?)",
                        (digest, len(data), sqlite3.Binary(data), NOW()),
                    )
                if row is None:
                    conn.execute(
                        """
                        INSERT INTO asset_files(kind, rel, blob_hash, updated_at)
                        VALUES (?, ?, ?, ?)
                        """,
                        (kind, rel, digest, NOW()),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE asset_files SET blob_hash = ?, updated_at = ?
                        WHERE kind = ? AND rel = ?
                        """,
                        (digest, NOW(), kind, rel),
                    )
                stats["asset_files_updated"] += 1
        if root.is_dir():
            existing = conn.execute(
                "SELECT rel FROM asset_files WHERE kind = ?", (kind,)
            ).fetchall()
            for row in existing:
                if row["rel"] not in seen:
                    conn.execute(
                        "DELETE FROM asset_files WHERE kind = ? AND rel = ?",
                        (kind, row["rel"]),
                    )
                    stats["asset_files_removed"] += 1

    root = data_root / "lists"
    seen_lists: set[str] = set()
    if root.is_dir():
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            _validate_rel(rel)
            try:
                data = path.read_bytes()
            except OSError:
                continue
            seen_lists.add(rel)
            digest = hashlib.sha256(data).hexdigest()
            row = conn.execute(
                "SELECT source_sha256 FROM target_list_files WHERE rel = ?", (rel,)
            ).fetchone()
            if row is not None and row["source_sha256"] == digest:
                continue
            try:
                parsed = _parse_list_file(data, rel)
            except MigrationError:
                continue
            before = conn.execute(
                "SELECT 1 FROM target_lists WHERE content_hash = ?",
                (parsed["content_hash"],),
            ).fetchone()
            _store_parsed_list(conn, rel, parsed, str(path))
            if before is None:
                stats["target_lists_created"] += 1
            stats["target_list_files_updated"] += 1
    if root.is_dir():
        existing_lists = conn.execute("SELECT rel FROM target_list_files").fetchall()
        for row in existing_lists:
            if row["rel"] not in seen_lists:
                conn.execute("DELETE FROM target_list_files WHERE rel = ?", (row["rel"],))
                stats["target_list_files_removed"] += 1
        conn.execute(
            "DELETE FROM target_lists WHERE id NOT IN (SELECT list_id FROM target_list_files)"
        )
    return stats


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
            # Идемпотентность: путь уже мог быть переписан на previous
            # generation/current_strategy — сначала возвращаем исходный корень.
            value = value.replace(dst + sep, src + sep)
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
            "target_list_items", "preset_strategies",
            "global_directives", "filter_directives", "target_directives",
            "skeleton_directives", "skeleton_lua_params",
        ):
            report[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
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
