"""Рендер NFQWS2_OPT из working-набора или пресета."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

from app import presets as preset_mod
from app.config_model import ConfigModel
from app.db_migrate_parse import MigrationError, serialize_directive
from app.strategies import Strategy, StrategySet, serialize_strategy_set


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
