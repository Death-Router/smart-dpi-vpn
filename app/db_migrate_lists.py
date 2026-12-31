"""Разбор и хранение списков (hostlist/ipset) в нормализованных таблицах."""
from __future__ import annotations

import hashlib
import ipaddress
import sqlite3
from pathlib import PurePosixPath
from typing import Any

from app.db_migrate_parse import LIST_IP_TYPES, NOW, MigrationError, _lastrowid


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
