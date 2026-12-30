"""Сервисный слой SQLite-БД zapret2 для API и рабочего режима.

SQLite v8 — единственный источник пресетов, списков, lua/bin-ассетов, DNS- и VPN-данных и
рабочего набора. Файловая система используется только для производной
runtime-материализации в current_strategy.<generation>.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from app import db, db_migrate
from app import lists as lists_mod
from app import presets as preset_mod
from app.config_model import ConfigModel
from app.lists import ListError, ListNotFound, ListValidationError
from app.presets import PresetError, PresetNotFound
from app.strategies import (
    Strategy,
    StrategyError,
    parse_strategy_options,
)

logger = logging.getLogger("zapret2.db")

DATA_ROOT = Path(os.getenv("ZAPRET_DATA_ROOT", "/var/lib/zapret2"))
DB_PATH = Path(os.getenv("ZAPRET_DB_PATH", str(DATA_ROOT / "zapret2.sqlite3")))
MATERIALIZE_DIR = Path(os.getenv(
    "ZAPRET_MATERIALIZE_DIR", str(DATA_ROOT / "current_strategy")
))
convert_preset = preset_mod.convert_preset

_ENSURE_LOCK = threading.Lock()
_PRESET_CACHE: dict[tuple[str, int, str, int], tuple[str, tuple[str, ...]]] = {}
_CACHE_EPOCH = 0


def _invalidate_cache() -> None:
    global _CACHE_EPOCH
    _CACHE_EPOCH += 1
    _PRESET_CACHE.clear()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _schema_version(path: Path) -> int | None:
    if not path.is_file():
        return None
    try:
        conn = db.connect(path)
    except Exception:  # noqa: BLE001
        return None
    try:
        row = conn.execute(
            "SELECT version FROM schema_meta ORDER BY version DESC LIMIT 1"
        ).fetchone()
        return int(row["version"]) if row is not None else None
    except Exception:  # noqa: BLE001
        return None
    finally:
        conn.close()


def enabled() -> bool:
    """Готова ли SQLite v8 (используется только для служебных проверок)."""
    return _schema_version(DB_PATH) == db.SCHEMA_VERSION


def _secure_db_files() -> None:
    for suffix in ("", "-wal", "-shm"):
        try:
            os.chmod(str(DB_PATH) + suffix, 0o600)
        except OSError:
            pass


def ensure_ready() -> bool:
    """Подготовить БД v8 при старте: миграция v4/v5/v6/v7 на месте или legacy-импорт."""
    if _schema_version(DB_PATH) == db.SCHEMA_VERSION:
        return True
    with _ENSURE_LOCK:
        version = _schema_version(DB_PATH)
        if version == db.SCHEMA_VERSION:
            return True
        if version in (4, 5, 6, 7):
            logger.info("Мигрирую SQLite-БД zapret2 v%d -> v%d: %s",
                        version, db.SCHEMA_VERSION, DB_PATH)
            conn = _connect()
            try:
                db.init_schema(conn)
                if version == 4:
                    db_migrate.materialize_working(conn, MATERIALIZE_DIR)
            finally:
                conn.close()
            _secure_db_files()
            _invalidate_cache()
            return _schema_version(DB_PATH) == db.SCHEMA_VERSION
        if version is None:
            if (os.getenv("CONTROL_MODE") or "").strip().lower() == "mock":
                return False
            from app import db_reference

            logger.info("Создаю пустую SQLite-БД zapret2 v%d: %s", db.SCHEMA_VERSION, DB_PATH)
            conn = _connect()
            try:
                db.init_schema(conn)
                with db.transaction(conn):
                    db_reference.seed_reference(conn)
            finally:
                conn.close()
            _secure_db_files()
            _invalidate_cache()
            return _schema_version(DB_PATH) == db.SCHEMA_VERSION
        return False


def _connect() -> sqlite3.Connection:
    return db.connect(DB_PATH)


def _source_root() -> str:
    return str(DATA_ROOT)


def _normalize_set(set_id: str | None) -> str:
    return preset_mod.normalize_set(set_id)


def _safe_preset_name(name: str) -> str:
    return preset_mod._safe_name(name)


def _find_preset_row(conn: sqlite3.Connection, name: str, set_id: str | None) -> sqlite3.Row:
    target_set, target_name = preset_mod._split_preset_ref(name, set_id)
    safe_name = _safe_preset_name(target_name)
    row = conn.execute(
        """
        SELECT p.*, s.title AS set_title
        FROM presets p JOIN preset_sets s ON s.id = p.set_id
        WHERE p.set_id = ? AND p.name = ? AND p.deleted_at IS NULL
        """,
        (target_set, safe_name),
    ).fetchone()
    if row is None:
        raise PresetNotFound(f"Пресет не найден: {name}")
    return row


def _list_sets(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT s.id, s.title,
               (SELECT COUNT(*) FROM presets p
                WHERE p.set_id = s.id AND p.deleted_at IS NULL) AS count
        FROM preset_sets s ORDER BY s.rowid
        """
    ).fetchall()
    return [
        {"id": r["id"], "title": r["title"], "count": int(r["count"])}
        for r in rows
    ]


def _active_ref(conn: sqlite3.Connection) -> str | None:
    row = conn.execute(
        """
        SELECT p.set_id, p.name
        FROM app_state st JOIN presets p ON p.id = CAST(st.value AS INTEGER)
        WHERE st.key = 'active_preset_id' AND p.deleted_at IS NULL
        """
    ).fetchone()
    if row is None:
        return None
    return f"{row['set_id']}/{row['name']}"


def get_active() -> str | None:
    conn = _connect()
    try:
        return _active_ref(conn)
    finally:
        conn.close()


def set_active(ref: str | None) -> None:
    if not ref:
        clear_active()
        return
    target_set, target_name = preset_mod._split_preset_ref(ref)
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT id FROM presets WHERE set_id = ? AND name = ? AND deleted_at IS NULL",
            (target_set, target_name),
        ).fetchone()
        if row is None:
            raise PresetNotFound(f"Пресет не найден: {ref}")
        with db.transaction(conn):
            conn.execute(
                "INSERT OR REPLACE INTO app_state(key, value, updated_at) VALUES (?, ?, ?)",
                ("active_preset_id", str(row["id"]), _now()),
            )
    finally:
        conn.close()


def clear_active() -> None:
    conn = _connect()
    try:
        with db.transaction(conn):
            conn.execute("DELETE FROM app_state WHERE key = 'active_preset_id'")
    finally:
        conn.close()


def _rendered_preset(conn: sqlite3.Connection, preset_id: int) -> str:
    return db_migrate.render_preset(
        conn, preset_id, data_root=db_migrate._data_root_stored(conn, None)
    )


def _asset_exists(conn: sqlite3.Connection, ref: dict) -> bool:
    kind = ref["kind"]
    rel = ref["rel"]
    if kind == "windivert":
        return True
    if kind == "lists":
        return conn.execute(
            "SELECT 1 FROM target_list_files WHERE rel = ?", (rel,)
        ).fetchone() is not None
    return conn.execute(
        "SELECT 1 FROM asset_files WHERE kind = ? AND rel = ?", (kind, rel)
    ).fetchone() is not None


def _missing_for_text(conn: sqlite3.Connection, text: str) -> list[str]:
    missing: list[str] = []
    for ref in preset_mod.asset_refs(text):
        if ref["kind"] == "windivert" or ref.get("optional"):
            continue
        if not _asset_exists(conn, ref):
            name = f"{ref['kind']}/{ref['rel']}"
            if name not in missing:
                missing.append(name)
    return list(missing)


def _db_token() -> int:
    return _CACHE_EPOCH


def _preset_missing(
    conn: sqlite3.Connection, row: sqlite3.Row, token: int | None = None
) -> tuple[str, list[str]]:
    stamp = _db_token() if token is None else token
    cache_key = (
        str(DB_PATH),
        int(row["id"]),
        str(row["content_hash"] or ""),
        stamp,
    )
    cached = _PRESET_CACHE.get(cache_key)
    if cached is not None:
        return cached[0], list(cached[1])
    rendered = _rendered_preset(conn, int(row["id"]))
    missing = _missing_for_text(conn, rendered)
    _PRESET_CACHE[cache_key] = (rendered, tuple(missing))
    return rendered, list(missing)


def presets_index(set_id: str | None = None) -> dict:
    conn = _connect()
    try:
        sets = _list_sets(conn)
        active = _active_ref(conn)
        rows = conn.execute(
            """
            SELECT p.id, p.set_id, p.name, p.updated_at, p.imported_at,
                   p.content_hash, p.source_sha256, p.source_content,
                   s.title AS set_title,
                   (SELECT COUNT(*) FROM preset_strategies ps
                    WHERE ps.preset_id = p.id) AS strategy_count
            FROM presets p JOIN preset_sets s ON s.id = p.set_id
            WHERE p.deleted_at IS NULL
            ORDER BY p.id
            """
        ).fetchall()
        if set_id:
            target_set = _normalize_set(set_id)
            rows = [r for r in rows if r["set_id"] == target_set]
        set_order = {s["id"]: idx for idx, s in enumerate(sets)}
        rows = sorted(
            rows,
            key=lambda r: (set_order.get(r["set_id"], 999), r["name"].lower()),
        )
        token = _db_token()
        items: list[dict] = []
        for row in rows:
            rendered, missing = _preset_missing(conn, row, token)
            source_text = row["source_content"]
            size = len(source_text.encode("utf-8")) if source_text else len(rendered.encode("utf-8"))
            preset_id = f"{row['set_id']}/{row['name']}"
            items.append({
                "id": preset_id,
                "set": row["set_id"],
                "set_title": row["set_title"],
                "name": row["name"],
                "file": f"{row['name']}.txt",
                "strategies": int(row["strategy_count"]),
                "assets_ok": not missing,
                "missing": missing,
                "mtime": row["updated_at"],
                "size": size,
                "active": preset_id == active,
                "imported_at": row["imported_at"],
            })
        return {
            "presets": items,
            "sets": sets,
            "active": active,
            "data_root": str(DATA_ROOT),
            "db_path": str(DB_PATH),
            "backend": "sqlite",
            "sources": preset_mod.list_remote_sources(),
        }
    finally:
        conn.close()


def _asset_details(
    conn: sqlite3.Connection, refs: list[dict]
) -> tuple[list[dict], list[str]]:
    details: list[dict] = []
    missing: list[str] = []
    for ref in refs:
        if ref["kind"] == "windivert":
            details.append({
                "kind": "windivert", "rel": ref["rel"], "path": ref["raw"],
                "exists": True, "optional": bool(ref.get("optional")),
            })
            continue
        rel = ref["rel"]
        exists = _asset_exists(conn, ref)
        path = str(DATA_ROOT / ref["kind"] / rel)
        details.append({
            "kind": ref["kind"], "rel": rel, "path": path,
            "exists": exists, "optional": bool(ref.get("optional")),
        })
        if not exists and not ref.get("optional"):
            name = f"{ref['kind']}/{rel}"
            if name not in missing:
                missing.append(name)
    return details, missing


def read_preset(name: str, set_id: str | None = None) -> dict:
    conn = _connect()
    try:
        row = _find_preset_row(conn, name, set_id)
        rendered = _rendered_preset(conn, int(row["id"]))
        content = row["source_content"] or rendered
        refs = preset_mod.asset_refs(rendered)
        assets, missing = _asset_details(conn, refs)
        preset_id = f"{row['set_id']}/{row['name']}"
        return {
            "id": preset_id,
            "set": row["set_id"],
            "set_title": row["set_title"],
            "name": row["name"],
            "content": content,
            "strategies": conn.execute(
                "SELECT COUNT(*) FROM preset_strategies WHERE preset_id = ?",
                (int(row["id"]),),
            ).fetchone()[0],
            "assets": assets,
            "missing": missing,
            "mtime": row["updated_at"],
            "size": len(content.encode("utf-8")),
            "active": _active_ref(conn) == preset_id,
            "meta": {
                "set": row["set_id"],
                "name": row["name"],
                "source": row["source_path"],
                "source_hash": row["source_hash"],
                "origin_modified": row["origin_modified"],
                "origin_builtin": row["origin_builtin"],
                "backend": "sqlite",
            },
        }
    finally:
        conn.close()


def _convert(name: str, content: str) -> dict:
    if "\x00" in content:
        raise PresetError("Пресет содержит нулевые байты")
    data = content.encode("utf-8")
    if len(data) > preset_mod.MAX_PRESET_BYTES:
        raise PresetError("Пресет слишком большой")
    if not content.strip():
        raise PresetError("Пресет пуст")
    return convert_preset(data, name)


def _upsert_preset(
    conn: sqlite3.Connection,
    *,
    set_id: str,
    name: str,
    raw_text: str,
    conv: dict,
    meta: dict,
) -> int:
    option_ids = {
        r["name"]: int(r["id"]) for r in conn.execute("SELECT id, name FROM nfqws2_options")
    }
    if not option_ids:
        raise PresetError("Справочник nfqws2_options пуст")
    lua_catalog = db_migrate._LuaCatalog(conn)
    preset_id, _ = db_migrate.store_preset_record(
        conn,
        set_id=set_id,
        name=name,
        raw_text=raw_text,
        conv=conv,
        meta=meta,
        option_ids=option_ids,
        lua_catalog=lua_catalog,
        filters_cache={},
        targets_cache={},
        skeletons_cache={},
        strategy_cache={},
        globals_cache={},
        source_root=str(DATA_ROOT),
    )
    return preset_id


def _preset_meta(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    """Собрать meta пресета из строки presets + таблицы preset_sources."""
    meta: dict = {
        "source": row["source_path"],
        "description": row["description"] or "",
    }
    hashes: dict[str, str] = {}
    versions: dict[str, dict] = {}
    for src in conn.execute(
        "SELECT source_id, source_path, source_hash, version_json FROM preset_sources WHERE preset_id = ?",
        (int(row["id"]),),
    ):
        sid = str(src["source_id"])
        if src["source_hash"]:
            hashes[sid] = str(src["source_hash"])
        if src["version_json"]:
            try:
                value = json.loads(src["version_json"])
                if isinstance(value, dict):
                    versions[sid] = value
            except ValueError:
                pass
        if src["source_path"] and not meta.get("source"):
            meta["source"] = src["source_path"]
    if hashes:
        meta["source_hashes"] = hashes
    if versions:
        meta["source_versions"] = versions
    if row["set_id"] in hashes or row["set_id"] in versions:
        meta["origin"] = row["set_id"]
    elif len(hashes) == 1 and len(versions) <= 1:
        meta["origin"] = next(iter(hashes))
    if row["source_hash"]:
        meta["source_hash"] = row["source_hash"]
    if row["origin_modified"]:
        meta["origin_modified"] = row["origin_modified"]
    if row["origin_builtin"]:
        meta["origin_builtin"] = row["origin_builtin"]
    return meta


def save_preset(name: str, content: str, set_id: str | None = None) -> dict:
    target_set, target_name = preset_mod._split_preset_ref(name, set_id)
    safe_name = _safe_preset_name(target_name)
    conv = _convert(safe_name, content)
    conn = _connect()
    try:
        existing = conn.execute(
            "SELECT * FROM presets WHERE set_id = ? AND name = ?",
            (target_set, safe_name),
        ).fetchone()
        meta: dict = {}
        if existing is not None:
            meta = _preset_meta(conn, existing)
        with db.transaction(conn):
            _upsert_preset(
                conn, set_id=target_set, name=safe_name,
                raw_text=content, conv=conv, meta=meta,
            )
    finally:
        conn.close()
    _invalidate_cache()
    return read_preset(safe_name, target_set)


def delete_preset(name: str, set_id: str | None = None) -> None:
    target_set, target_name = preset_mod._split_preset_ref(name, set_id)
    safe_name = _safe_preset_name(target_name)
    conn = _connect()
    try:
        row = _find_preset_row(conn, safe_name, target_set)
        content = row["source_content"] or _rendered_preset(conn, int(row["id"]))
        now = _now()
        with db.transaction(conn):
            conn.execute(
                """
                INSERT INTO preset_revisions(set_id, name, created_at, content, reason)
                VALUES (?, ?, ?, ?, 'delete')
                """,
                (target_set, safe_name, now, content),
            )
            conn.execute(
                "UPDATE presets SET deleted_at = ?, updated_at = ? WHERE id = ?",
                (now, now, int(row["id"])),
            )
            conn.execute(
                "DELETE FROM app_state WHERE key = 'active_preset_id' AND value = ?",
                (str(row["id"]),),
            )
    finally:
        conn.close()
    _invalidate_cache()


def copy_preset(name: str, new_name: str, set_id: str | None = None) -> dict:
    target_set, target_name = preset_mod._split_preset_ref(name, set_id)
    safe_source = _safe_preset_name(target_name)
    safe_new = _safe_preset_name(new_name)
    conn = _connect()
    try:
        source = _find_preset_row(conn, safe_source, target_set)
        exists = conn.execute(
            "SELECT 1 FROM presets WHERE set_id = ? AND name = ? AND deleted_at IS NULL",
            (target_set, safe_new),
        ).fetchone()
        if exists is not None:
            raise PresetError(f"Пресет уже существует: {new_name}")
        content = source["source_content"] or _rendered_preset(conn, int(source["id"]))
        conv = _convert(safe_new, content)
        meta = _preset_meta(conn, source)
        meta.update({
            "source": source["source_path"],
            "copied_from": f"{target_set}/{safe_source}",
            "imported_at": _now(),
        })
        with db.transaction(conn):
            _upsert_preset(
                conn, set_id=target_set, name=safe_new,
                raw_text=content, conv=conv, meta=meta,
            )
    finally:
        conn.close()
    _invalidate_cache()
    return read_preset(safe_new, target_set)


def preview_data(name: str, set_id: str | None = None) -> dict:
    conn = _connect()
    try:
        row = _find_preset_row(conn, name, set_id)
        rendered = _rendered_preset(conn, int(row["id"]))
        parsed = parse_strategy_options(rendered)
        missing = _missing_for_text(conn, rendered)
        return {
            "id": f"{row['set_id']}/{row['name']}",
            "set": row["set_id"],
            "name": row["name"],
            "filename": f"{row['name']}.txt",
            "global_lines": list(parsed.global_lines),
            "strategies": [
                {"name": item.name, "lines": list(item.lines)}
                for item in parsed.strategies
            ],
            "ports": {
                "tcp": row["ports_tcp"] or "",
                "udp": row["ports_udp"] or "",
            },
            "missing": missing,
            "report": row["source_report"] or "",
            "validation_available": True,
            "backend": "sqlite",
        }
    finally:
        conn.close()


def preset_for_apply(name: str, set_id: str | None = None) -> dict:
    data = preview_data(name, set_id)
    return {
        **data,
        "strategies": [
            Strategy(item["name"], list(item["lines"]))
            for item in data["strategies"]
        ],
    }


def sync_working_from_config(config_content: str) -> bool:
    """Синхронизировать working_* из текста /opt/zapret2/config."""
    model = ConfigModel(config_content)
    entry = model.by_name.get("NFQWS2_OPT")
    if entry is None:
        return False
    try:
        parsed = parse_strategy_options(entry.value)
    except StrategyError:
        return False
    ports: dict[str, str] = {}
    for key, param in (("tcp", "NFQWS2_PORTS_TCP"), ("udp", "NFQWS2_PORTS_UDP")):
        item = model.by_name.get(param)
        if item is not None:
            ports[key] = item.value
    conn = _connect()
    try:
        with db.transaction(conn):
            db_migrate.store_working_set_from_lines(
                conn, list(parsed.global_lines), list(parsed.strategies), ports
            )
        return True
    finally:
        conn.close()


def store_working_strategy_set(
    global_lines: list[str],
    strategies: list[Strategy],
    ports: dict[str, str] | None = None,
) -> dict:
    conn = _connect()
    try:
        with db.transaction(conn):
            return db_migrate.store_working_set_from_lines(
                conn,
                list(global_lines),
                list(strategies),
                ports,
            )
    finally:
        conn.close()


def set_working_ports(ports: dict[str, str]) -> None:
    conn = _connect()
    try:
        with db.transaction(conn):
            for key in ("tcp", "udp"):
                if key not in ports:
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO app_state(key, value, updated_at) VALUES (?, ?, ?)",
                    (f"working_ports_{key}", str(ports.get(key) or ""), _now()),
                )
    finally:
        conn.close()


def snapshot_working_state() -> dict:
    conn = _connect()
    try:
        keys = (
            "working_global_set_id", "working_ports_tcp",
            "working_ports_udp", "active_preset_id",
        )
        state = {
            r["key"]: r["value"]
            for r in conn.execute(
                "SELECT key, value FROM app_state WHERE key IN (?, ?, ?, ?)", keys
            )
        }
        rows = [
            (int(r["position"]), int(r["strategy_id"]), r["profile_name"])
            for r in conn.execute(
                "SELECT position, strategy_id, profile_name FROM working_strategies ORDER BY position"
            )
        ]
        return {"app_state": state, "working_strategies": rows}
    finally:
        conn.close()


def restore_working_state(snapshot: dict) -> None:
    conn = _connect()
    try:
        with db.transaction(conn):
            for key in (
                "working_global_set_id", "working_ports_tcp",
                "working_ports_udp", "active_preset_id",
            ):
                if key in snapshot.get("app_state", {}):
                    conn.execute(
                        "INSERT OR REPLACE INTO app_state(key, value, updated_at) VALUES (?, ?, ?)",
                        (key, snapshot["app_state"][key], _now()),
                    )
                else:
                    conn.execute("DELETE FROM app_state WHERE key = ?", (key,))
            conn.execute("DELETE FROM working_strategies")
            conn.executemany(
                "INSERT INTO working_strategies(position, strategy_id, profile_name) VALUES (?, ?, ?)",
                snapshot.get("working_strategies", []),
            )
    finally:
        conn.close()


def materialize_current() -> dict:
    conn = _connect()
    try:
        return db_migrate.materialize_working(conn, MATERIALIZE_DIR)
    finally:
        conn.close()


def render_working_option_text() -> str:
    conn = _connect()
    try:
        return db_migrate.render_working_nfqws2(
            conn, asset_root=str(MATERIALIZE_DIR)
        )
    finally:
        conn.close()


def refresh_materialized_working() -> dict | None:
    conn = _connect()
    try:
        count = conn.execute("SELECT COUNT(*) FROM working_strategies").fetchone()[0]
        if not count:
            return None
        return db_migrate.materialize_working(conn, MATERIALIZE_DIR)
    finally:
        conn.close()


def ensure_materialized_runtime() -> dict | None:
    """Самовосстановление generation-каталога из БД при старте/после сбоя."""
    conn = _connect()
    try:
        count = conn.execute("SELECT COUNT(*) FROM working_strategies").fetchone()[0]
        if not count:
            return None
        manifest = MATERIALIZE_DIR / "manifest.json"
        try:
            if MATERIALIZE_DIR.is_dir() and manifest.is_file():
                return None
        except OSError:
            pass
        return db_migrate.materialize_working(conn, MATERIALIZE_DIR)
    finally:
        conn.close()


# --- конфиг-документ и ревизии ---------------------------------------------

def read_config_document(key: str = "config") -> dict | None:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT content, updated_at FROM documents WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        return {
            "key": key,
            "content": row["content"],
            "updated_at": row["updated_at"],
        }
    finally:
        conn.close()


def save_config_document(
    content: str,
    *,
    key: str = "config",
    reason: str = "save",
    backup: bool = True,
    keep: int = 20,
) -> dict:
    now = _now()
    conn = _connect()
    try:
        with db.transaction(conn):
            old = conn.execute(
                "SELECT content FROM documents WHERE key = ?", (key,)
            ).fetchone()
            revision_id = None
            if backup and old is not None and old["content"] != content:
                cur = conn.execute(
                    """
                    INSERT INTO document_revisions(key, created_at, content, reason)
                    VALUES (?, ?, ?, ?)
                    """,
                    (key, now, old["content"], reason),
                )
                revision_id = int(cur.lastrowid or 0)
                conn.execute(
                    """
                    DELETE FROM document_revisions
                    WHERE key = ? AND id NOT IN (
                        SELECT id FROM document_revisions WHERE key = ?
                        ORDER BY id DESC LIMIT ?
                    )
                    """,
                    (key, key, max(1, keep)),
                )
            conn.execute(
                """
                INSERT INTO documents(key, content, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    content = excluded.content,
                    updated_at = excluded.updated_at
                """,
                (key, content, now),
            )
    finally:
        conn.close()
    _invalidate_cache()
    return {"key": key, "updated_at": now, "revision_id": revision_id}


def delete_config_document(key: str = "config") -> None:
    conn = _connect()
    try:
        with db.transaction(conn):
            conn.execute("DELETE FROM documents WHERE key = ?", (key,))
    finally:
        conn.close()
    _invalidate_cache()


def create_config_revision(content: str, *, key: str = "config", reason: str = "backup") -> dict:
    now = _now()
    conn = _connect()
    try:
        with db.transaction(conn):
            cur = conn.execute(
                """
                INSERT INTO document_revisions(key, created_at, content, reason)
                VALUES (?, ?, ?, ?)
                """,
                (key, now, content, reason),
            )
            revision_id = int(cur.lastrowid or 0)
            conn.execute(
                """
                DELETE FROM document_revisions
                WHERE key = ? AND reason = ? AND id NOT IN (
                    SELECT id FROM document_revisions
                    WHERE key = ? AND reason = ?
                    ORDER BY id DESC LIMIT 20
                )
                """,
                (key, reason, key, reason),
            )
    finally:
        conn.close()
    return {
        "id": revision_id,
        "key": key,
        "created_at": now,
        "size": len(content.encode("utf-8")),
    }


def list_config_revisions(key: str = "config", reason: str | None = None) -> list[dict]:
    conn = _connect()
    try:
        if reason is None:
            rows = conn.execute(
                """
                SELECT id, key, created_at, content, reason
                FROM document_revisions WHERE key = ? ORDER BY id DESC
                """,
                (key,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, key, created_at, content, reason
                FROM document_revisions WHERE key = ? AND reason = ?
                ORDER BY id DESC
                """,
                (key, reason),
            ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "key": r["key"],
                "created_at": r["created_at"],
                "content": r["content"],
                "reason": r["reason"],
                "size": len(str(r["content"]).encode("utf-8")),
            }
            for r in rows
        ]
    finally:
        conn.close()


def get_config_revision(revision_id: int) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute(
            """
            SELECT id, key, created_at, content, reason
            FROM document_revisions WHERE id = ?
            """,
            (int(revision_id),),
        ).fetchone()
        if row is None:
            return None
        return {
            "id": int(row["id"]),
            "key": row["key"],
            "created_at": row["created_at"],
            "content": row["content"],
            "reason": row["reason"],
        }
    finally:
        conn.close()


# --- DNS-реестр (таблица dns_servers, schema v6) ---------------------------

def dns_registry_ready() -> bool:
    """Есть ли в SQLite таблица DNS-реестра (для индикатора активного DNS)."""
    if not Path(DB_PATH).is_file():
        return False
    try:
        conn = _connect()
    except Exception:  # noqa: BLE001
        return False
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'dns_servers'"
        ).fetchone()
        return row is not None
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def dns_active_profile() -> dict | None:
    """Активный DNS-профиль из SQLite (id/name/protocol) или None."""
    if not Path(DB_PATH).is_file():
        return None
    try:
        conn = _connect()
    except Exception:  # noqa: BLE001
        return None
    try:
        row = conn.execute(
            "SELECT value FROM app_state WHERE key = 'dns_active_id'"
        ).fetchone()
        if row is None:
            return None
        srv = conn.execute(
            "SELECT id, name, protocol FROM dns_servers WHERE id = ?",
            (str(row["value"]),),
        ).fetchone()
        if srv is None:
            return None
        return {
            "id": str(srv["id"]),
            "name": str(srv["name"]),
            "protocol": str(srv["protocol"]),
        }
    except sqlite3.Error:
        return None
    finally:
        conn.close()


# --- списки ---------------------------------------------------------------

def _safe_list_name(name: str) -> str:
    return lists_mod._safe_name(name)


def _list_row(conn: sqlite3.Connection, name: str) -> sqlite3.Row:
    safe = _safe_list_name(name)
    row = conn.execute(
        """
        SELECT f.id, f.rel, f.list_id, f.source_sha256, f.size, f.line_count,
               f.item_count, f.comment_count, f.eol, f.final_newline,
               f.updated_at, l.format
        FROM target_list_files f JOIN target_lists l ON l.id = f.list_id
        WHERE f.rel = ?
        """,
        (safe,),
    ).fetchone()
    if row is None:
        raise ListNotFound(f"Список не найден: {name}")
    return row


def _list_content(conn: sqlite3.Connection, row: sqlite3.Row) -> str:
    items = conn.execute(
        "SELECT raw_text FROM target_list_items WHERE list_id = ? ORDER BY position",
        (int(row["list_id"]),),
    ).fetchall()
    return db_migrate._render_list_rows(
        items, str(row["eol"]), bool(row["final_newline"])
    )


def _list_payload(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    content = _list_content(conn, row)
    data = content.encode("utf-8")
    return {
        "name": row["rel"],
        "content": content,
        "size": len(data),
        "lines": int(row["line_count"]),
        "type": row["format"],
        "mtime": row["updated_at"],
        "validation": lists_mod.validate_content(content),
        "items": int(row["item_count"]),
        "comments": int(row["comment_count"]),
        "sha256": row["source_sha256"],
        "backend": "sqlite",
    }


def list_files() -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT f.rel, f.size, f.line_count, f.item_count, f.comment_count,
                   f.updated_at, l.format, f.list_id
            FROM target_list_files f JOIN target_lists l ON l.id = f.list_id
            WHERE f.rel NOT LIKE '%/%'
            ORDER BY lower(f.rel)
            """
        ).fetchall()
        return [
            {
                "name": row["rel"],
                "size": int(row["size"]),
                "lines": int(row["line_count"]),
                "type": row["format"],
                "mtime": row["updated_at"],
                "items": int(row["item_count"]),
                "comments": int(row["comment_count"]),
            }
            for row in rows
        ]
    finally:
        conn.close()


def read_list(name: str) -> dict:
    conn = _connect()
    try:
        return _list_payload(conn, _list_row(conn, name))
    finally:
        conn.close()


def _sync_list_bytes(
    conn: sqlite3.Connection, rel: str, data: bytes, source_path: str | None
) -> int:
    parsed = db_migrate._parse_list_file(data, rel)
    list_id = db_migrate._store_parsed_list(conn, rel, parsed, source_path)
    conn.execute(
        "DELETE FROM target_lists WHERE id NOT IN (SELECT list_id FROM target_list_files)"
    )
    return list_id


def _validate_list_input(content: str) -> bytes:
    if "\x00" in content:
        raise ListError("Список содержит нулевые байты")
    data = content.encode("utf-8")
    if len(data) > lists_mod.MAX_LIST_BYTES:
        raise ListError("Список слишком большой (максимум 5 МБ)")
    return data


def save_list(name: str, content: str, force: bool = False) -> dict:
    safe = _safe_list_name(name)
    data = _validate_list_input(content)
    conn = _connect()
    try:
        row = _list_row(conn, safe)
        original = _list_content(conn, row)
        if original == content:
            return {**_list_payload(conn, row), "changed": False, "backup": None}
        validation = lists_mod.validate_content(content)
        if not validation["ok"] and not force:
            raise ListValidationError(validation)
        now = _now()
        with db.transaction(conn):
            conn.execute(
                """
                INSERT INTO list_revisions(rel, created_at, content, reason)
                VALUES (?, ?, ?, 'save')
                """,
                (safe, now, original),
            )
            conn.execute(
                """
                DELETE FROM list_revisions
                WHERE rel = ? AND id NOT IN (
                    SELECT id FROM list_revisions WHERE rel = ?
                    ORDER BY id DESC LIMIT 10
                )
                """,
                (safe, safe),
            )
            _sync_list_bytes(conn, safe, data, None)
        try:
            refresh_materialized_working()
        except Exception as exc:  # noqa: BLE001
            raise ListError(
                f"Список сохранён, но не материализован: {exc}"
            ) from exc
        payload = _list_payload(conn, _list_row(conn, safe))
    finally:
        conn.close()
    _invalidate_cache()
    return {**payload, "changed": True, "backup": None}


def create_list(name: str, content: str = "") -> dict:
    safe = _safe_list_name(name)
    data = _validate_list_input(content)
    validation = lists_mod.validate_content(content)
    if not validation["ok"]:
        raise ListValidationError(validation)
    conn = _connect()
    try:
        exists = conn.execute(
            "SELECT 1 FROM target_list_files WHERE rel = ?", (safe,)
        ).fetchone()
        if exists is not None:
            raise ListError(f"Список уже существует: {safe}")
        with db.transaction(conn):
            _sync_list_bytes(conn, safe, data, None)
        payload = _list_payload(conn, _list_row(conn, safe))
    finally:
        conn.close()
    _invalidate_cache()
    return payload


def copy_list(name: str, new_name: str) -> dict:
    safe_source = _safe_list_name(name)
    safe_target = _safe_list_name(new_name)
    conn = _connect()
    try:
        source_row = _list_row(conn, safe_source)
        exists = conn.execute(
            "SELECT 1 FROM target_list_files WHERE rel = ?", (safe_target,)
        ).fetchone()
        if exists is not None:
            raise ListError(f"Список уже существует: {safe_target}")
        content = _list_content(conn, source_row)
        with db.transaction(conn):
            _sync_list_bytes(conn, safe_target, content.encode("utf-8"), None)
        payload = _list_payload(conn, _list_row(conn, safe_target))
    finally:
        conn.close()
    _invalidate_cache()
    return payload


def delete_list(name: str) -> None:
    safe = _safe_list_name(name)
    conn = _connect()
    try:
        row = _list_row(conn, safe)
        content = _list_content(conn, row)
        now = _now()
        with db.transaction(conn):
            conn.execute(
                """
                INSERT INTO list_revisions(rel, created_at, content, reason)
                VALUES (?, ?, ?, 'delete')
                """,
                (safe, now, content),
            )
            conn.execute("DELETE FROM target_list_files WHERE id = ?", (int(row["id"]),))
            conn.execute(
                "DELETE FROM target_lists WHERE id NOT IN (SELECT list_id FROM target_list_files)"
            )
    finally:
        conn.close()
    _invalidate_cache()


# Публичные исключения для роутеров.
__all__ = [
    "DB_PATH", "DATA_ROOT", "MATERIALIZE_DIR",
    "dns_registry_ready", "dns_active_profile",
    "ListError", "ListNotFound", "ListValidationError",
    "PresetError", "PresetNotFound",
    "clear_active", "copy_list", "copy_preset", "create_list", "delete_list",
    "delete_preset", "enabled", "ensure_ready", "get_active", "list_files",
    "materialize_current", "preset_for_apply", "presets_index", "preview_data",
    "read_list", "read_preset", "refresh_materialized_working",
    "render_working_option_text", "restore_working_state", "save_list",
    "save_preset", "set_active", "set_working_ports", "snapshot_working_state",
    "store_working_strategy_set", "sync_working_from_config",
]
