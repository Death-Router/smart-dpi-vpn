"""Общий слой доступа к SQLite и путям приложения.

Единая точка для:
  * вычисления host/data путей (с сохранением тестовых env-префиксов);
  * открытия рабочей БД с актуальной схемой (db.init_schema);
  * операций над app_state.
"""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

from app import db


def host_prefix(prefix_env: str) -> Path:
    raw = (os.getenv(prefix_env) or os.getenv("VPN_HOST_PREFIX") or "/host").strip()
    return Path(raw.rstrip("/") or "/")


def data_root() -> Path:
    return Path(os.getenv("ZAPRET_DATA_ROOT", "/var/lib/zapret2"))


def db_path(prefix_env: str | None = None, explicit_env: str | None = None) -> Path:
    if explicit_env:
        explicit = (os.getenv(explicit_env) or "").strip()
        if explicit:
            return Path(explicit)
    if prefix_env:
        prefix = (os.getenv(prefix_env) or "").strip()
        if prefix:
            return Path(prefix.rstrip("/")) / "var/lib/zapret2/zapret2.sqlite3"
    return Path(os.getenv("ZAPRET_DB_PATH", str(data_root() / "zapret2.sqlite3")))


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())


def connect(
    path: Path | str | None = None,
    *,
    tables: tuple[str, ...] = (),
) -> sqlite3.Connection:
    conn = db.connect(Path(path) if path is not None else db_path())
    try:
        if tables:
            db.ensure_tables(conn, tables)
        return conn
    except Exception:
        conn.close()
        raise


def get_state(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute(
        "SELECT value FROM app_state WHERE key = ?", (key,)
    ).fetchone()
    return str(row["value"]) if row is not None else None


def set_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO app_state(key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
        "updated_at = excluded.updated_at",
        (key, value, now_iso()),
    )
