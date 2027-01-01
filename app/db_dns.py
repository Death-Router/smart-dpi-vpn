"""DNS-реестр в SQLite: активный профиль и проверка готовности."""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app import db as _db


def _store() -> Any:
    # Ленивый импорт: db_store реэкспортирует функции этого модуля.
    from app import db_store

    return db_store


# --- DNS-реестр (таблица dns_servers, schema v6) ---------------------------

def dns_registry_ready() -> bool:
    """Есть ли в SQLite таблица DNS-реестра (для индикатора активного DNS)."""
    store = _store()
    if not Path(store.DB_PATH).is_file():
        return False
    try:
        conn = store._connect()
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
    store = _store()
    if not Path(store.DB_PATH).is_file():
        return None
    try:
        conn = store._connect()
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


def _checked_at_epoch(value: object) -> int | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def dns_touch_last_check(checked_at: object) -> int:
    """Отметить в last_check.at профилей фактическое время проверки DNS.

    Мониторинг проверяет резолверы при входе в панель/по кнопке, но исторически
    обновлял только верхнюю строку «мониторинг», а даты на плитках оставались
    от ручных проверок. Обновляем дату у всех уже проверенных профилей, если
    время мониторинга новее; ручную более свежую проверку не откатываем.
    """
    ts = _checked_at_epoch(checked_at)
    store = _store()
    if ts is None or not Path(store.DB_PATH).is_file():
        return 0
    try:
        conn = store._connect()
    except Exception:  # noqa: BLE001 - БД недоступна, мониторинг не ломаем
        return 0
    changed = 0
    try:
        rows = conn.execute(
            "SELECT id, last_check_json FROM dns_servers"
        ).fetchall()
        now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
        with _db.transaction(conn):
            for row in rows:
                raw = row["last_check_json"]
                if not raw:
                    continue
                try:
                    check = json.loads(str(raw))
                except ValueError:
                    continue
                if not isinstance(check, dict):
                    continue
                try:
                    old_at = int(check.get("at") or 0)
                except (TypeError, ValueError):
                    old_at = 0
                if ts <= old_at:
                    continue
                check["at"] = ts
                conn.execute(
                    "UPDATE dns_servers SET last_check_json = ?, updated_at = ? "
                    "WHERE id = ?",
                    (json.dumps(check, ensure_ascii=False), now, str(row["id"])),
                )
                changed += 1
    except sqlite3.Error:
        return 0
    finally:
        conn.close()
    return changed
