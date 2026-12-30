"""DNS-реестр в SQLite: активный профиль и проверка готовности."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from app import db_store as _store

# --- DNS-реестр (таблица dns_servers, schema v6) ---------------------------

def dns_registry_ready() -> bool:
    """Есть ли в SQLite таблица DNS-реестра (для индикатора активного DNS)."""
    if not Path(_store.DB_PATH).is_file():
        return False
    try:
        conn = _store._connect()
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
    if not Path(_store.DB_PATH).is_file():
        return None
    try:
        conn = _store._connect()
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

