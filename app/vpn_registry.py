"""Единый реестр VPN-серверов (XRAY VLESS + ручные ссылки; позже AWG).

Хранение — SQLite (schema v7): таблицы vpn_servers, vpn_server_refs,
vpn_sources, vpn_deleted_servers, vpn_deleted_sources и состояние ночного
обслуживания в app_state. Старые JSON-файлы читаются только один раз как
источник миграции и больше не обновляются.

Правила:
  * новая подписка/ссылка НЕ удаляет старые серверы;
  * сервер, пропавший из подписки → state="missing" (не выбирается),
    хранится 14 дней (избранные — бессрочно), затем prune();
  * ручные ссылки удаляются только вручную;
  * активный сервер привязан к id (endpoint), а не к имени/индексу;
  * страны/пинг/избранное сохраняются при обновлении подписки.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import posixpath
import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from app.countries import flag, ru_name
from app.fsutil import atomic_write_bytes

MISSING_RETENTION_DAYS = 14
_LOCK = threading.RLock()
_FAILOVER_LOCK = threading.Lock()
_AUTO_STOP: threading.Event | None = None
_AUTO_THREAD: threading.Thread | None = None
_VLESS_RE = re.compile(r"^vless://[^\s]+@[^\s]+:\d+", re.I)
_URL_RE = re.compile(r"^(?:https?|file)://\S+$", re.I)
# file://-подписки разрешены только для YAML, сохранённых панелью.
_FILE_SUB_DIR = "/var/lib/amnezia/vpn/subscriptions/"


def _validate_subscription_url(url: str) -> str:
    url = (url or "").strip()
    if not _URL_RE.match(url):
        raise ValueError("ожидается http(s):// ссылка на подписку")
    if url.lower().startswith("file://"):
        parsed = urlparse(url)
        if parsed.netloc not in ("", "localhost"):
            raise ValueError("file:// подписка допустима только для локального файла панели")
        path = posixpath.normpath(unquote(parsed.path or ""))
        if not path.startswith(_FILE_SUB_DIR) or path == _FILE_SUB_DIR.rstrip("/"):
            raise ValueError(
                "file:// подписка допустима только из /var/lib/amnezia/vpn/subscriptions/"
            )
        if any(part in ("..", "") for part in path[len(_FILE_SUB_DIR):].split("/")):
            raise ValueError("недопустимый путь file:// подписки")
        if not path.lower().endswith((".yaml", ".yml")):
            raise ValueError("file:// подписка должна быть .yaml/.yml из каталога subscriptions")
    return url


def _prefix() -> Path:
    return Path((os.getenv("VPN_REGISTRY_PREFIX") or "/host").rstrip("/"))


_HOST_VPN_DIR = "/var/lib/amnezia/vpn"
_MIGRATION_KEY = "vpn_registry_db_v1"
_NIGHTLY_MIGRATION_KEY = "vpn_nightly_db_v1"
_NIGHTLY_STATE_KEY = "vpn_nightly_state"
_SOURCE_CONTENT_MIGRATION_KEY = "vpn_source_contents_db_v1"

_VPN_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vpn_servers (
    id TEXT PRIMARY KEY,
    protocol TEXT NOT NULL,
    host TEXT NOT NULL,
    port INTEGER NOT NULL,
    name TEXT NOT NULL,
    transport TEXT NOT NULL DEFAULT '',
    security TEXT NOT NULL DEFAULT '',
    country TEXT NOT NULL DEFAULT '',
    country_code TEXT NOT NULL DEFAULT '',
    exit_ip TEXT NOT NULL DEFAULT '',
    favorite INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    state TEXT NOT NULL DEFAULT 'reserve',
    first_seen INTEGER NOT NULL DEFAULT 0,
    last_seen INTEGER NOT NULL DEFAULT 0,
    missing_since INTEGER,
    ping INTEGER,
    ping_at INTEGER,
    speed REAL,
    speed_at INTEGER,
    sort_order INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vpn_server_refs (
    server_id TEXT NOT NULL REFERENCES vpn_servers(id) ON DELETE CASCADE,
    source_id TEXT NOT NULL,
    entry_index INTEGER,
    name TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (server_id, source_id)
);
CREATE TABLE IF NOT EXISTS vpn_sources (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL DEFAULT 0,
    last_refresh INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    auto_refresh_hours INTEGER NOT NULL DEFAULT 0,
    url TEXT NOT NULL DEFAULT '',
    hwid TEXT NOT NULL DEFAULT '',
    link TEXT NOT NULL DEFAULT '',
    config_file TEXT NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vpn_deleted_servers (
    server_id TEXT PRIMARY KEY,
    deleted_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS vpn_deleted_sources (
    server_id TEXT NOT NULL REFERENCES vpn_deleted_servers(server_id) ON DELETE CASCADE,
    source_id TEXT NOT NULL,
    PRIMARY KEY (server_id, source_id)
);
CREATE TABLE IF NOT EXISTS vpn_source_contents (
    source_id TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_vpn_server_refs_source ON vpn_server_refs(source_id);
CREATE INDEX IF NOT EXISTS idx_vpn_sources_kind ON vpn_sources(kind);
"""


def _db_path() -> Path:
    explicit = (os.getenv("VPN_REGISTRY_DB_PATH") or "").strip()
    if explicit:
        return Path(explicit)
    env_prefix = (os.getenv("VPN_REGISTRY_PREFIX") or "").strip()
    if env_prefix:
        return Path(env_prefix.rstrip("/")) / "var/lib/zapret2/zapret2.sqlite3"
    return Path(os.getenv("ZAPRET_DB_PATH", str(
        Path(os.getenv("ZAPRET_DATA_ROOT", "/var/lib/zapret2")) / "zapret2.sqlite3"
    )))


def _db_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _db_connect() -> sqlite3.Connection:
    path = _db_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA foreign_keys = ON")
        names = {
            str(row[0]) for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN "
                "('app_state', 'vpn_servers', 'vpn_server_refs', 'vpn_sources', "
                "'vpn_deleted_servers', 'vpn_deleted_sources', 'vpn_source_contents')"
            )
        }
        if len(names) < 7:
            conn.executescript(_VPN_SCHEMA_SQL)
        return conn
    except (OSError, sqlite3.Error) as exc:
        raise RuntimeError(f"не удалось открыть БД VPN-реестра: {exc}") from exc


def _vpn_dir() -> Path:
    return _prefix() / "var/lib/amnezia/vpn"


def _vless_dir() -> Path:
    return _prefix() / "var/lib/amnezia/vless"


def _host_vpn_file(name: str) -> str:
    """Путь к файлу состояния VPN, видимый host-скриптам (не через /host)."""
    return f"{_HOST_VPN_DIR}/{name}"


def _write_secret_tmp(name: str, text: str) -> Path:
    """Записать секрет (URL/ссылку) в 0600-файл, чтобы не светить его в argv."""
    path = _vpn_dir() / name
    atomic_write_bytes(path, (text.strip() + "\n").encode("utf-8"), mode=0o600)
    return path


def _unlink_quiet(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.unlink()
    except OSError:
        pass


def _vless_off_flag() -> bool:
    """VPN явно выключен пользователем (vless/active == off)."""
    try:
        return (_vless_dir() / "active").read_text(encoding="utf-8").strip().lower() == "off"
    except OSError:
        return False


def _servers_path() -> Path:
    return _vpn_dir() / "servers.json"


def _sources_path() -> Path:
    return _vpn_dir() / "sources.json"


def _registry_path() -> Path:
    """Старый снимок реестра (servers+sources) — только источник миграции.

    После перехода на SQLite файл не обновляется; читается один раз, если
    таблицы VPN-реестра ещё пусты."""
    return _vpn_dir() / "registry.json"


def _deleted_path() -> Path:
    """Старый JSON tombstone-серверов — только источник миграции."""
    return _vpn_dir() / "deleted.json"


def _now(now: float | None = None) -> int:
    return int(time.time() if now is None else now)


def _tunable(key: str, default: Any) -> Any:
    """Значение из settings.json (панель настроек), иначе default."""
    try:
        from app import vpn_settings
        val = vpn_settings.load_settings().get(key)
        if val is None:
            return default
        if isinstance(default, bool):
            return bool(val)
        if isinstance(default, int):
            return int(val)
        if isinstance(default, float):
            return float(val)
        return val
    except Exception:  # noqa: BLE001 - настройки не критичны для реестра
        return default


def _retention_days() -> int:
    return max(1, _tunable("missing_retention_days", MISSING_RETENTION_DAYS))


def _read_json(path: Path, default: dict) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return data if isinstance(data, dict) else default


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                   encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _legacy_files_mtime_ns() -> int:
    """mtime более старого из зеркал; -1, если какого-то файла нет.

    Нужен именно минимум: при штатной записи оба зеркала новее registry.json,
    а если запись прервалась между ними — одно из зеркал старше снимка, и
    читать надо согласованный registry.json."""
    try:
        return min(_servers_path().stat().st_mtime_ns,
                   _sources_path().stat().st_mtime_ns)
    except OSError:
        return -1


def _read_legacy_registry() -> tuple[dict, dict]:
    servers = sources = None
    # Канонический registry.json новее зеркал — читаем его; иначе зеркала.
    try:
        reg_mtime = _registry_path().stat().st_mtime_ns
        reg = _read_json(_registry_path(), {})
        if isinstance(reg, dict) and reg_mtime > _legacy_files_mtime_ns():
            servers = reg.get("servers")
            sources = reg.get("sources")
    except OSError:
        pass
    if not (isinstance(servers, dict) and isinstance(sources, dict)):
        servers = _read_json(_servers_path(), {}).get("servers")
        sources = _read_json(_sources_path(), {}).get("sources")
    return (servers if isinstance(servers, dict) else {},
            sources if isinstance(sources, dict) else {})


def _read_legacy_deleted() -> dict[str, dict]:
    raw = _read_json(_deleted_path(), {}).get("deleted")
    out: dict[str, dict] = {}
    if not isinstance(raw, dict):
        return out
    for rid, val in raw.items():
        if not isinstance(val, dict):
            continue
        sids = [str(x) for x in (val.get("sources") or []) if isinstance(x, str)]
        out[str(rid)] = {"sources": sids, "deleted_at": int(val.get("deleted_at") or 0)}
    return out


def _mark_registry_migrated(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO app_state(key, value, updated_at) VALUES (?, '1', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = '1', updated_at = excluded.updated_at",
        (_MIGRATION_KEY, _db_now()),
    )


def _ensure_legacy_import(conn: sqlite3.Connection, *, import_legacy: bool = True) -> None:
    row = conn.execute(
        "SELECT value FROM app_state WHERE key = ?", (_MIGRATION_KEY,)
    ).fetchone()
    if row is not None:
        return
    if import_legacy:
        servers, sources = _read_legacy_registry()
        deleted = _read_legacy_deleted()
        if servers or sources:
            _write_db(conn, servers, sources)
        if deleted:
            _write_deleted_db(conn, deleted)
    _mark_registry_migrated(conn)


def _set_app_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO app_state(key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
        "updated_at = excluded.updated_at",
        (key, value, _db_now()),
    )


def _ensure_nightly_import(conn: sqlite3.Connection, *,
                           import_legacy: bool = True) -> None:
    row = conn.execute(
        "SELECT value FROM app_state WHERE key = ?", (_NIGHTLY_MIGRATION_KEY,)
    ).fetchone()
    if row is not None:
        return
    if import_legacy:
        legacy = _read_json(_nightly_state_path(), {})
        if legacy:
            _set_app_state(
                conn, _NIGHTLY_STATE_KEY,
                json.dumps(legacy, ensure_ascii=False, sort_keys=True),
            )
    _set_app_state(conn, _NIGHTLY_MIGRATION_KEY, "1")


def _read_nightly_state() -> dict:
    conn = _db_connect()
    try:
        _ensure_nightly_import(conn)
        row = conn.execute(
            "SELECT value FROM app_state WHERE key = ?", (_NIGHTLY_STATE_KEY,)
        ).fetchone()
        if row is None:
            return {}
        try:
            data = json.loads(str(row["value"]))
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}
    finally:
        conn.close()


def _write_nightly_state(state: dict) -> None:
    conn = _db_connect()
    try:
        _ensure_nightly_import(conn, import_legacy=False)
        _set_app_state(
            conn, _NIGHTLY_STATE_KEY,
            json.dumps(state, ensure_ascii=False, sort_keys=True),
        )
    finally:
        conn.close()


def _read_db(conn: sqlite3.Connection) -> tuple[dict, dict]:
    refs_map: dict[str, dict[str, dict]] = {}
    for ref in conn.execute(
        "SELECT server_id, source_id, entry_index, name FROM vpn_server_refs ORDER BY rowid"
    ):
        item: dict[str, Any] = {}
        if ref["entry_index"] is not None:
            item["index"] = int(ref["entry_index"])
        if ref["name"]:
            item["name"] = str(ref["name"])
        refs_map.setdefault(str(ref["server_id"]), {})[str(ref["source_id"])] = item
    servers: dict[str, dict] = {}
    for row in conn.execute("SELECT * FROM vpn_servers ORDER BY sort_order, id"):
        rid = str(row["id"])
        rec: dict[str, Any] = {
            "id": rid,
            "protocol": str(row["protocol"] or "vless"),
            "host": str(row["host"] or ""),
            "port": int(row["port"] or 0),
            "name": str(row["name"] or ""),
            "transport": str(row["transport"] or ""),
            "security": str(row["security"] or ""),
            "country": str(row["country"] or ""),
            "country_code": str(row["country_code"] or ""),
            "exit_ip": str(row["exit_ip"] or ""),
            "refs": refs_map.get(rid, {}),
            "favorite": bool(row["favorite"]),
            "enabled": bool(row["enabled"]),
            "state": str(row["state"] or "reserve"),
            "first_seen": int(row["first_seen"] or 0),
            "last_seen": int(row["last_seen"] or 0),
        }
        for key in ("missing_since", "ping", "ping_at", "speed", "speed_at"):
            if row[key] is not None:
                rec[key] = row[key]
        servers[rid] = rec
    sources: dict[str, dict] = {}
    for row in conn.execute("SELECT * FROM vpn_sources ORDER BY sort_order, id"):
        sid = str(row["id"])
        src: dict[str, Any] = {
            "id": sid,
            "kind": str(row["kind"] or "subscription"),
            "label": str(row["label"] or ""),
            "created_at": int(row["created_at"] or 0),
            "last_refresh": int(row["last_refresh"] or 0),
            "last_error": row["last_error"],
            "auto_refresh_hours": int(row["auto_refresh_hours"] or 0),
        }
        for key in ("url", "hwid", "link", "config_file"):
            if row[key]:
                src[key] = str(row[key])
        sources[sid] = src
    return servers, sources


def _write_db(conn: sqlite3.Connection, servers: dict, sources: dict) -> None:
    now = _db_now()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DELETE FROM vpn_server_refs")
            conn.execute("DELETE FROM vpn_servers")
            conn.execute("DELETE FROM vpn_sources")
            for position, rec in enumerate(servers.values()):
                if not isinstance(rec, dict):
                    continue
                rid = str(rec.get("id") or "")
                if not rid:
                    continue
                host = str(rec.get("host") or "")
                protocol = str(rec.get("protocol") or "vless")
                try:
                    port = int(rec.get("port") or 0)
                except (TypeError, ValueError):
                    port = 0
                conn.execute(
                    """
                    INSERT INTO vpn_servers(
                        id, protocol, host, port, name, transport, security,
                        country, country_code, exit_ip, favorite, enabled, state,
                        first_seen, last_seen, missing_since, ping, ping_at,
                        speed, speed_at, sort_order, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rid, protocol, host, port,
                        str(rec.get("name") or rid),
                        str(rec.get("transport") or ""),
                        str(rec.get("security") or ""),
                        str(rec.get("country") or ""),
                        str(rec.get("country_code") or ""),
                        str(rec.get("exit_ip") or ""),
                        1 if rec.get("favorite") else 0,
                        1 if rec.get("enabled", True) else 0,
                        str(rec.get("state") or "reserve"),
                        _as_int(rec.get("first_seen")),
                        _as_int(rec.get("last_seen")),
                        _as_int(rec["missing_since"]) if rec.get("missing_since") is not None else None,
                        _as_int(rec["ping"]) if isinstance(rec.get("ping"), (int, float)) else None,
                        _as_int(rec["ping_at"]) if rec.get("ping_at") is not None else None,
                        _as_float(rec["speed"]) if isinstance(rec.get("speed"), (int, float)) else None,
                        _as_int(rec["speed_at"]) if rec.get("speed_at") is not None else None,
                        position, now,
                    ),
                )
                for ref_sid, ref in (rec.get("refs") or {}).items():
                    ref_map = ref if isinstance(ref, dict) else {}
                    idx = ref_map.get("index")
                    try:
                        entry_index = int(idx) if idx is not None else None
                    except (TypeError, ValueError):
                        entry_index = None
                    conn.execute(
                        """
                        INSERT INTO vpn_server_refs(server_id, source_id, entry_index, name)
                        VALUES (?, ?, ?, ?)
                        """,
                        (rid, str(ref_sid), entry_index, str(ref_map.get("name") or "")),
                    )
            present: list[str] = []
            for position, src in enumerate(sources.values()):
                if not isinstance(src, dict):
                    continue
                sid = str(src.get("id") or "")
                if not sid:
                    continue
                present.append(sid)
                conn.execute(
                    """
                    INSERT INTO vpn_sources(
                        id, kind, label, created_at, last_refresh, last_error,
                        auto_refresh_hours, url, hwid, link, config_file,
                        sort_order, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sid, str(src.get("kind") or "subscription"),
                        str(src.get("label") or ""),
                        _as_int(src.get("created_at")),
                        _as_int(src.get("last_refresh")),
                        src.get("last_error"),
                        _as_int(src.get("auto_refresh_hours")),
                        str(src.get("url") or ""),
                        str(src.get("hwid") or ""),
                        str(src.get("link") or ""),
                        str(src.get("config_file") or ""),
                        position, now,
                    ),
                )
            if present:
                placeholders = ",".join("?" for _ in present)
                conn.execute(
                    f"DELETE FROM vpn_source_contents WHERE source_id NOT IN ({placeholders})",
                    present,
                )
            else:
                conn.execute("DELETE FROM vpn_source_contents")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    except sqlite3.Error as exc:
        raise RuntimeError(f"не удалось сохранить VPN-реестр: {exc}") from exc


def _read_deleted_db(conn: sqlite3.Connection) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for row in conn.execute(
        "SELECT server_id, deleted_at FROM vpn_deleted_servers ORDER BY rowid"
    ):
        rid = str(row["server_id"])
        out[rid] = {"sources": [], "deleted_at": int(row["deleted_at"] or 0)}
    for row in conn.execute(
        "SELECT server_id, source_id FROM vpn_deleted_sources ORDER BY rowid"
    ):
        rid = str(row["server_id"])
        if rid in out and str(row["source_id"]) not in out[rid]["sources"]:
            out[rid]["sources"].append(str(row["source_id"]))
    return out


def _write_deleted_db(conn: sqlite3.Connection, deleted: dict[str, dict]) -> None:
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DELETE FROM vpn_deleted_sources")
            conn.execute("DELETE FROM vpn_deleted_servers")
            for rid, val in deleted.items():
                if not isinstance(val, dict):
                    continue
                conn.execute(
                    "INSERT INTO vpn_deleted_servers(server_id, deleted_at) VALUES (?, ?)",
                    (str(rid), int(val.get("deleted_at") or 0)),
                )
                for sid in val.get("sources") or []:
                    if isinstance(sid, str):
                        conn.execute(
                            "INSERT OR IGNORE INTO vpn_deleted_sources(server_id, source_id) "
                            "VALUES (?, ?)",
                            (str(rid), sid),
                        )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    except sqlite3.Error as exc:
        raise RuntimeError(f"не удалось сохранить tombstone VPN-реестра: {exc}") from exc


def _load() -> tuple[dict, dict]:
    with _LOCK:
        conn = _db_connect()
        try:
            _ensure_legacy_import(conn)
            return _read_db(conn)
        finally:
            conn.close()


def _save(servers: dict, sources: dict) -> None:
    with _LOCK:
        conn = _db_connect()
        try:
            _ensure_legacy_import(conn, import_legacy=False)
            _write_db(conn, servers, sources)
        finally:
            conn.close()


def _load_deleted() -> dict[str, dict]:
    conn = _db_connect()
    try:
        _ensure_legacy_import(conn)
        return _read_deleted_db(conn)
    finally:
        conn.close()


def _save_deleted(deleted: dict[str, dict]) -> None:
    conn = _db_connect()
    try:
        _ensure_legacy_import(conn, import_legacy=False)
        _write_deleted_db(conn, deleted)
    finally:
        conn.close()


def _source_content_path(src: dict) -> Path | None:
    kind = str(src.get("kind") or "")
    if kind == "subscription":
        raw_url = str(src.get("url") or "")
        if not raw_url.lower().startswith("file://"):
            return None
        try:
            parsed = urlparse(raw_url)
        except ValueError:
            return None
        if parsed.netloc not in ("", "localhost"):
            return None
        path = posixpath.normpath(unquote(parsed.path or ""))
        if not path.startswith(_FILE_SUB_DIR) or path == _FILE_SUB_DIR.rstrip("/"):
            return None
        if any(part in ("..", "") for part in path[len(_FILE_SUB_DIR):].split("/")):
            return None
        if not path.lower().endswith((".yaml", ".yml")):
            return None
        return _prefix() / path.lstrip("/")
    if kind == "awg_config":
        rel = str(src.get("config_file") or "")
        if not rel or rel.startswith("/") or ".." in rel.split("/"):
            return None
        return _vpn_dir() / rel
    return None


def _put_source_content_row(conn: sqlite3.Connection, sid: str, content: str) -> None:
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    conn.execute(
        "INSERT INTO vpn_source_contents(source_id, content, content_hash, updated_at) "
        "VALUES (?, ?, ?, ?) ON CONFLICT(source_id) DO UPDATE SET "
        "content = excluded.content, content_hash = excluded.content_hash, "
        "updated_at = excluded.updated_at",
        (sid, content, digest, _db_now()),
    )


def _ensure_source_contents_import(conn: sqlite3.Connection, *,
                                  import_legacy: bool = True) -> None:
    _ensure_legacy_import(conn)
    row = conn.execute(
        "SELECT value FROM app_state WHERE key = ?", (_SOURCE_CONTENT_MIGRATION_KEY,)
    ).fetchone()
    if row is not None:
        return
    if import_legacy:
        _, sources = _read_db(conn)
        for sid, src in sources.items():
            path = _source_content_path(src)
            if path is None:
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except OSError:
                continue
            if content:
                _put_source_content_row(conn, sid, content)
    _set_app_state(conn, _SOURCE_CONTENT_MIGRATION_KEY, "1")


def _materialize_source_content(src: dict, content: str) -> None:
    path = _source_content_path(src)
    if path is None:
        return
    atomic_write_bytes(path, content.encode("utf-8"), mode=0o600)


def _store_source_content(sid: str, content: str) -> None:
    with _LOCK:
        conn = _db_connect()
        try:
            _ensure_source_contents_import(conn)
            _, sources = _read_db(conn)
            _put_source_content_row(conn, sid, content)
            src = sources.get(sid)
            if src is not None:
                _materialize_source_content(src, content)
        finally:
            conn.close()


def _read_source_content(sid: str) -> str | None:
    conn = _db_connect()
    try:
        _ensure_source_contents_import(conn)
        row = conn.execute(
            "SELECT content FROM vpn_source_contents WHERE source_id = ?", (sid,)
        ).fetchone()
        if row is not None:
            return str(row["content"])
        _, sources = _read_db(conn)
        src = sources.get(sid)
        if src is None:
            return None
        path = _source_content_path(src)
        if path is None:
            return None
        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            return None
        _put_source_content_row(conn, sid, content)
        return content
    finally:
        conn.close()


def materialize_source_contents() -> dict:
    """Материализовать YAML-подписки и AWG-конфиги из SQLite для host-утилит."""
    with _LOCK:
        conn = _db_connect()
        try:
            _ensure_source_contents_import(conn)
            _, sources = _read_db(conn)
            rows = conn.execute(
                "SELECT source_id, content FROM vpn_source_contents"
            ).fetchall()
            count = 0
            for row in rows:
                src = sources.get(str(row["source_id"]))
                if src is None:
                    continue
                _materialize_source_content(src, str(row["content"]))
                count += 1
        finally:
            conn.close()
    return {"source_contents": count}


def server_id(protocol: str, host: str, port: int) -> str:
    return f"{protocol}:{host}:{port}"


def _entry_server_id(entry: dict, host: str, port: int) -> str:
    """id сервера из записи подписки: protocol:host:port + uid, если он есть.

    В Clash-подписках бывает несколько конфигов на одном host:port (разные
    uuid/SNI/страна) — uid (хеш имени от vless-tool) не даёт им схлопнуться.
    Записи старых подписок без uid сохраняют прежний id."""
    protocol = str(entry.get("protocol") or "vless").lower()
    if protocol not in ("vless", "hysteria2"):
        protocol = "vless"
    base = server_id(protocol, host, port)
    uid = re.sub(r"[^a-z0-9]", "", str(entry.get("uid") or "").lower())[:16]
    return f"{base}#{uid}" if uid else base


def _source_id(kind: str, value: str) -> str:
    digest = hashlib.sha1(f"{kind}|{value}".encode("utf-8")).hexdigest()[:12]
    return ("sub-" if kind == "subscription" else "link-") + digest


def _vless_host_port(link: str) -> tuple[str, int] | None:
    try:
        parsed = urlparse(link.strip())
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if not host or not port:
        # порт по умолчанию 443, если не указан
        m = re.match(r"^vless://[^@]+@([^:/?#]+)(?::(\d+))?", link.strip(), re.I)
        if not m:
            return None
        host = m.group(1)
        port = int(m.group(2) or 443)
    return host, int(port)


def _new_server(protocol: str, host: str, port: int) -> dict:
    return {
        "id": server_id(protocol, host, port),
        "protocol": protocol,
        "host": host,
        "port": port,
        "name": f"{host}:{port}",
        "transport": "",
        "security": "",
        "country": "",
        "country_code": "",
        "exit_ip": "",
        "refs": {},
        "favorite": False,
        "enabled": True,
        "state": "reserve",
        "first_seen": _now(),
        "last_seen": _now(),
        "missing_since": None,
    }


def migrate_from_xray(now: float | None = None) -> dict:
    """Импортировать текущие subscription.json/link.*/active в реестр (идемпотентно)."""
    now = _now(now)
    with _LOCK:
        servers, sources = _load()
        if servers:
            return {"migrated": False, "servers": len(servers)}
        vdir = _vless_dir()
        sub = _read_json(vdir / "subscription.json", {})
        entries = sub.get("entries") if isinstance(sub.get("entries"), list) else []
        url = ""
        try:
            url = (vdir / "subscription.url").read_text(encoding="utf-8").strip()
        except OSError:
            url = str(sub.get("url") or "")
        try:
            active = (vdir / "active").read_text(encoding="utf-8").strip()
        except OSError:
            active = ""
        active_meta = _read_json(vdir / "active-meta.json", {})
        if url and entries:
            sid = _source_id("subscription", url)
            sources[sid] = {
                "id": sid, "kind": "subscription", "label": "XRAY подписка",
                "url": url, "created_at": now, "last_refresh": now,
                "last_error": None, "auto_refresh_hours": _tunable("default_auto_refresh_hours", 12),
            }
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                host = str(entry.get("server") or "").strip()
                try:
                    port = int(entry.get("port") or 0)
                except (TypeError, ValueError):
                    port = 0
                if not host or not port or not entry.get("supported", False):
                    continue
                rec = _new_server("vless", host, port)
                rec.update({
                    "name": str(entry.get("name") or rec["name"]),
                    "transport": str(entry.get("transport") or ""),
                    "security": str(entry.get("security") or ""),
                    "country": str(entry.get("exit_country") or ""),
                    "country_code": str(entry.get("exit_country_code") or "").lower(),
                    "exit_ip": str(entry.get("exit_ip") or ""),
                    "first_seen": now, "last_seen": now,
                })
                rec["refs"] = {sid: {"index": entry.get("index"), "name": entry.get("name")}}
                is_active = False
                if active.startswith("sub/"):
                    is_active = str(entry.get("name") or "") == active.split("/", 1)[1]
                elif active == "link" and active_meta.get("server") == host and active_meta.get("port") == port:
                    is_active = True
                if is_active:
                    rec["state"] = "active"
                servers.setdefault(rec["id"], rec)
        link = ""
        try:
            link = (vdir / "link.url").read_text(encoding="utf-8").strip()
        except OSError:
            link = ""
        if link and _VLESS_RE.match(link):
            hp = _vless_host_port(link)
            if hp:
                sid = _source_id("manual_link", link)
                meta = _read_json(vdir / "link-meta.json", {})
                sources[sid] = {
                    "id": sid, "kind": "manual_link",
                    "label": str(meta.get("name") or "Ручная ссылка"),
                    "link": link, "created_at": now, "last_refresh": now,
                    "last_error": None, "auto_refresh_hours": 0,
                }
                link_rec = servers.get(server_id("vless", hp[0], hp[1]))
                if link_rec is None:
                    link_rec = _new_server("vless", hp[0], hp[1])
                    servers[link_rec["id"]] = link_rec
                link_rec["name"] = str(meta.get("name") or link_rec["name"])
                link_rec["transport"] = str(meta.get("transport") or link_rec["transport"])
                link_rec["security"] = str(meta.get("security") or link_rec["security"])
                link_rec["refs"][sid] = {}
                if active == "link":
                    link_rec["state"] = "active"
        # ровно один active
        actives = [s for s in servers.values() if s.get("state") == "active"]
        if len(actives) > 1:
            for rec in actives[1:]:
                rec["state"] = "reserve"
        _save(servers, sources)
        return {"migrated": bool(servers), "servers": len(servers), "sources": len(sources)}


def merge_subscription(sid: str, entries: list[dict], now: float | None = None) -> dict:
    """Слить ответ подписки в реестр; пропавшие серверы → missing (не удаляем)."""
    now = _now(now)
    with _LOCK:
        servers, sources = _load()
        if sid not in sources:
            raise ValueError(f"неизвестный источник: {sid}")
        deleted = _load_deleted()
        seen: set[str] = set()
        present: set[str] = set()
        added = updated = 0
        for entry in entries or []:
            if not isinstance(entry, dict) or not entry.get("supported", False):
                continue
            host = str(entry.get("server") or "").strip()
            try:
                port = int(entry.get("port") or 0)
            except (TypeError, ValueError):
                port = 0
            if not host or not port:
                continue
            protocol = str(entry.get("protocol") or "vless").lower()
            if protocol not in ("vless", "hysteria2"):
                protocol = "vless"
            rid = _entry_server_id(entry, host, port)
            present.add(rid)
            if rid in deleted:
                # Сервер удалён пользователем из плиток, но всё ещё есть в
                # подписке — не воскрешаем до её следующего refresh без него.
                continue
            rec = servers.get(rid)
            if rec is None:
                rec = _new_server(protocol, host, port)
                rec["id"] = rid
                rec["first_seen"] = now
                servers[rid] = rec
                added += 1
            else:
                updated += 1
            rec["protocol"] = protocol
            rec["name"] = str(entry.get("name") or rec.get("name") or rec["id"])
            rec["transport"] = str(entry.get("transport") or rec.get("transport") or "")
            rec["security"] = str(entry.get("security") or rec.get("security") or "")
            # страны/exit сохраняем, если в новом ответе их нет
            if entry.get("exit_country"):
                rec["country"] = str(entry["exit_country"])
            if entry.get("exit_country_code"):
                rec["country_code"] = str(entry["exit_country_code"]).lower()
            if entry.get("exit_ip"):
                rec["exit_ip"] = str(entry["exit_ip"])
            rec.setdefault("refs", {})[sid] = {"index": entry.get("index"), "name": entry.get("name")}
            rec["last_seen"] = now
            rec["missing_since"] = None
            if rec.get("state") == "missing":
                rec["state"] = "reserve"
            seen.add(rec["id"])
        # что было в этом источнике, но пропало
        for rec in servers.values():
            refs = rec.get("refs") or {}
            if sid in refs and rec["id"] not in seen:
                refs.pop(sid, None)
                if not refs:
                    rec["state"] = "missing"
                    rec["missing_since"] = now
        # Tombstone живёт, пока удалённый сервер присутствует в подписке; если
        # подписка его убрала — снимаем (появится снова — вернётся как новый).
        tomb_changed = False
        for rid in list(deleted):
            tomb = deleted[rid]
            if sid in tomb["sources"] and rid not in present:
                tomb["sources"].remove(sid)
                tomb_changed = True
                if not tomb["sources"]:
                    deleted.pop(rid)
        if tomb_changed:
            _save_deleted(deleted)
        sources[sid]["last_refresh"] = now
        sources[sid]["last_error"] = None
        _save(servers, sources)
        return {"added": added, "updated": updated, "seen": len(seen)}


def update_source_error(sid: str, error: str, now: float | None = None) -> None:
    with _LOCK:
        servers, sources = _load()
        if sid in sources:
            sources[sid]["last_error"] = error[:500]
            sources[sid]["last_refresh"] = _now(now)
            _save(servers, sources)


def _subscription_title(url: str, run_host: Any) -> str:
    """Название подписки из заголовка Profile-Title (Happ/Remnawave).

    Заголовок приходит и на stub-ответе, поэтому HWID не нужен. Формат:
    `Profile-Title: Geodema Network` или `base64:R2VvZGVtYSBOZXR3b3Jr`.
    """
    if not url.startswith(("http://", "https://")):
        return ""
    cfg_file: Path | None = None
    try:
        escaped = url.replace("\\", "\\\\").replace('"', '\\"')
        cfg_file = _write_secret_tmp("curl-title.conf.tmp", f'url = "{escaped}"')
        proc = run_host("curl", ["-4", "-sS", "-L", "-D", "-", "-o", "/dev/null",
                                 "-m", "20", "-A", "vless-tool/1",
                                 "-K", _host_vpn_file(cfg_file.name)], timeout=25)
    except Exception:  # noqa: BLE001 - название не критично для обновления
        return ""
    finally:
        _unlink_quiet(cfg_file)
    if getattr(proc, "returncode", 1) != 0:
        return ""
    title = ""
    for line in (proc.stdout or "").splitlines():
        if line.lower().startswith("profile-title:"):
            title = line.split(":", 1)[1].strip()
    if not title:
        return ""
    if title.startswith("base64:"):
        try:
            title = base64.b64decode(title[7:] + "=" * (-len(title[7:]) % 4)).decode("utf-8", "replace")
        except (ValueError, TypeError):
            return ""
    title = " ".join(title.split())[:80]
    return title if title and title.lower() not in ("xray подписка", "subscription") else ""


def detect_source(address: str) -> str:
    """Определить тип адреса: vless:// → manual_link, http(s)://|file:// → subscription."""
    value = (address or "").strip()
    low = value.lower()
    if low.startswith("vless://"):
        return "manual_link"
    if low.startswith(("http://", "https://", "file://")):
        return "subscription"
    raise ValueError("адрес должен начинаться с https:// (подписка) или vless:// (ручная ссылка)")


def add_subscription(url: str, label: str = "", auto_refresh_hours: int | None = None,
                     hwid: str = "") -> str:
    url = _validate_subscription_url(url)
    hwid = (hwid or "").strip()
    if hwid and not re.fullmatch(r"[A-Za-z0-9_=-]{10,64}", hwid):
        raise ValueError("HWID: 10–64 латинских букв/цифр/-/= (например UUID устройства)")
    sid = _source_id("subscription", url)
    if auto_refresh_hours is None:
        auto_refresh_hours = _tunable("default_auto_refresh_hours", 12)
    with _LOCK:
        servers, sources = _load()
        if sid not in sources:
            sources[sid] = {
                "id": sid, "kind": "subscription", "label": label or "XRAY подписка",
                "url": url, "created_at": _now(), "last_refresh": 0,
                "last_error": None, "auto_refresh_hours": max(1, int(auto_refresh_hours or 12)),
            }
            if hwid:
                sources[sid]["hwid"] = hwid
            _save(servers, sources)
        elif hwid:
            sources[sid]["hwid"] = hwid
            _save(servers, sources)
    return sid


def add_uploaded_subscription(filename: str, content: str, label: str = "") -> str:
    """Сохранить загруженный Clash/Mihomo YAML в SQLite и добавить file:// источник.

    Содержимое хранится в vpn_source_contents и материализуется в
    /var/lib/amnezia/vpn/subscriptions/<sha12>.yaml (0600) для vless-tool."""
    content = content or ""
    if not re.search(r"(?m)^proxies\s*:", content):
        raise ValueError("это не Clash/Mihomo YAML: нет списка proxies")
    digest = hashlib.sha1(content.encode("utf-8")).hexdigest()[:12]
    path = _vpn_dir() / "subscriptions" / f"{digest}.yaml"
    rel = path.relative_to(_prefix()).as_posix()
    url = "file:///" + rel.lstrip("/")
    stem = os.path.splitext(os.path.basename(filename or ""))[0].strip()
    sid = add_subscription(url, label.strip() or stem or "YAML подписка")
    _store_source_content(sid, content)
    return sid


def add_manual_link(link: str, name: str = "") -> str:
    link = (link or "").strip()
    if not _VLESS_RE.match(link):
        raise ValueError("ожидается ссылка вида vless://uuid@host:port?...")
    hp = _vless_host_port(link)
    if not hp:
        raise ValueError("не удалось разобрать host:port из ссылки")
    sid = _source_id("manual_link", link)
    with _LOCK:
        servers, sources = _load()
        sources.setdefault(sid, {
            "id": sid, "kind": "manual_link", "label": name or "Ручная ссылка",
            "link": link, "created_at": _now(), "last_refresh": _now(),
            "last_error": None, "auto_refresh_hours": 0,
        })
        rec = servers.get(server_id("vless", hp[0], hp[1]))
        if rec is None:
            rec = _new_server("vless", hp[0], hp[1])
            servers[rec["id"]] = rec
        rec.setdefault("refs", {})[sid] = {}
        rec["last_seen"] = _now()
        rec["missing_since"] = None
        if rec.get("state") == "missing":
            rec["state"] = "reserve"
        if name:
            rec["name"] = name
        _save(servers, sources)
    return sid


def remove_source(sid: str, now: float | None = None) -> dict:
    now = _now(now)
    with _LOCK:
        servers, sources = _load()
        src = sources.pop(sid, None)
        if src is None:
            raise ValueError(f"неизвестный источник: {sid}")
        uploaded_path = (
            _source_content_path(src) if src.get("kind") == "subscription" else None
        )
        removed = 0
        for rec_id in list(servers):
            rec = servers[rec_id]
            refs = rec.get("refs") or {}
            if sid not in refs:
                continue
            refs.pop(sid, None)
            if src.get("kind") in ("manual_link", "awg_config"):
                if not refs:
                    servers.pop(rec_id, None)
                    removed += 1
                    if src.get("kind") == "awg_config" and src.get("config_file"):
                        try:
                            (_vpn_dir() / src["config_file"]).unlink(missing_ok=True)
                        except OSError:
                            pass
            elif not refs:
                rec["state"] = "missing"
                rec["missing_since"] = now
        # Источник удалён — его tombstone'ы больше не нужны
        deleted = _load_deleted()
        tomb_changed = False
        for rid in list(deleted):
            if sid in deleted[rid]["sources"]:
                deleted[rid]["sources"].remove(sid)
                tomb_changed = True
                if not deleted[rid]["sources"]:
                    deleted.pop(rid)
        if tomb_changed:
            _save_deleted(deleted)
        _save(servers, sources)
        if uploaded_path is not None:
            _unlink_quiet(uploaded_path)
        return {"removed_source": sid, "removed_servers": removed}


def favorite_server(sid_server: str, favorite: bool) -> dict:
    with _LOCK:
        servers, sources = _load()
        rec = servers.get(sid_server)
        if rec is None:
            raise ValueError(f"сервер не найден: {sid_server}")
        rec["favorite"] = bool(favorite)
        _save(servers, sources)
        return rec


def delete_server(sid_server: str) -> dict:
    with _LOCK:
        servers, sources = _load()
        rec = servers.pop(sid_server, None)
        if rec is None:
            raise ValueError(f"сервер не найден: {sid_server}")
        refs = list((rec.get("refs") or {}).keys())
        sub_sids: list[str] = []
        for ref in refs:
            src = sources.get(ref)
            if src and src.get("kind") == "manual_link":
                others = [s for s in servers.values() if ref in (s.get("refs") or {})]
                if not others:
                    sources.pop(ref, None)
            elif src and src.get("kind") == "subscription":
                sub_sids.append(ref)
        if sub_sids:
            # Сервер из подписки иначе вернулся бы при следующем refresh
            # (merge_subscription). Помним tombstone, пока он есть в подписке.
            deleted = _load_deleted()
            prev = deleted.get(sid_server) or {}
            sids = sorted(set(prev.get("sources") or []) | set(sub_sids))
            deleted[sid_server] = {"sources": sids, "deleted_at": _now()}
            _save_deleted(deleted)
        _save(servers, sources)
        return {"deleted": sid_server}


def prune(now: float | None = None) -> int:
    """Удалить missing-серверы старше 14 дней (избранные — навсегда)."""
    now = _now(now)
    limit = now - _retention_days() * 86400
    with _LOCK:
        servers, sources = _load()
        drop = [rid for rid, rec in servers.items()
                if rec.get("state") == "missing" and not rec.get("favorite")
                and int(rec.get("missing_since") or now) < limit]
        for rid in drop:
            servers.pop(rid, None)
        if drop:
            _save(servers, sources)
        return len(drop)


def mark_active(sid_server: str) -> dict:
    with _LOCK:
        servers, sources = _load()
        rec = servers.get(sid_server)
        if rec is None:
            raise ValueError(f"сервер не найден: {sid_server}")
        for other in servers.values():
            if other.get("state") == "active":
                other["state"] = "reserve"
        rec["state"] = "active"
        rec["missing_since"] = None
        rec["last_seen"] = _now()
        _save(servers, sources)
        return rec


def _best_reserve(servers: dict) -> str | None:
    cands = [rec for rec in servers.values()
             if rec.get("state") == "reserve" and rec.get("enabled", True)
             and not rec.get("missing_since")]
    if not cands:
        return None
    cands.sort(key=lambda r: (0 if r.get("favorite") else 1, int(r.get("ping") or 9999),
                              str(r.get("name") or "")))
    return cands[0]["id"]


def refresh_subscription(sid: str, run_host: Any, now: float | None = None) -> dict:
    """Скачать подписку на хосте через vless-tool и слить в реестр."""
    servers, sources = _load()
    src = sources.get(sid)
    if not src or src.get("kind") != "subscription":
        raise ValueError(f"подписка не найдена: {sid}")
    def fetch(use_hwid: str) -> list[dict]:
        # URL подписки (с токеном) передаём файлом 0600, а не аргументом:
        # argv процесса на хосте виден всем локальным пользователям (ps).
        url_file: Path | None = None
        url_arg = src["url"]
        try:
            if url_arg.startswith(("http://", "https://")):
                url_file = _write_secret_tmp("refresh-sub.url.tmp", url_arg)
                url_arg = _host_vpn_file(url_file.name)
            cmd = ["/usr/local/sbin/vless-tool.py", "sub", url_arg, "--list"]
            if use_hwid:
                cmd += ["--hwid", use_hwid]
            proc = run_host("python3", cmd, timeout=120)
        finally:
            _unlink_quiet(url_file)
        if proc.returncode != 0:
            detail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-300:]
            if detail.startswith("ошибка:"):
                detail = detail[len("ошибка:"):].strip()
            raise RuntimeError(detail or "vless-tool вернул ошибку")
        data = json.loads(proc.stdout or "[]")
        if not isinstance(data, list):
            raise RuntimeError("неожиданный ответ подписки")
        return data

    hwid = str(src.get("hwid") or "")
    hwid_generated = False
    try:
        entries = fetch(hwid)
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        # HWID-гейт Remnawave: без x-hwid панель отдаёт заглушку/пустой конфиг.
        # Один раз генерируем роутеру собственный стабильный HWID и повторяем;
        # он сохраняется в источнике, следующие refresh используют его же.
        if not hwid and any(marker in msg for marker in (
                "HWID", "App not supported", "App%20not%20supported",
                "заглушк", "подписка пуста или не список конфигов")):
            hwid = str(uuid.uuid4())
            hwid_generated = True
            with _LOCK:
                srv2, src2 = _load()
                if sid in src2:
                    src2[sid]["hwid"] = hwid
                    _save(srv2, src2)
            try:
                entries = fetch(hwid)
            except Exception as exc2:  # noqa: BLE001
                update_source_error(sid, str(exc2), now)
                raise
        else:
            update_source_error(sid, msg, now)
            raise
    stats = merge_subscription(sid, entries, now)
    if hwid_generated:
        stats["hwid_generated"] = True
    # Автоназвание: если источник остался с дефолтной подписью — берём
    # Profile-Title из заголовков (Geodema Network, ...), не меняя source id.
    if str(src.get("label") or "").strip() in ("", "XRAY подписка"):
        title = _subscription_title(src["url"], run_host)
        if title:
            with _LOCK:
                srv2, src2 = _load()
                if sid in src2 and str(src2[sid].get("label") or "").strip() in ("", "XRAY подписка"):
                    src2[sid]["label"] = title
                    _save(srv2, src2)
                    stats["label"] = title
    servers, sources = _load()
    active = next((r for r in servers.values() if r.get("state") == "active"), None)
    switched_to = None
    # После «Отключить»/restore-internet (vless/active=off) не поднимаем туннель
    # сами: иначе первое же автообновление подписки включает VPN обратно.
    if not _vless_off_flag() and (active is None or active.get("state") == "missing"):
        best = _best_reserve(servers)
        if best:
            try:
                res = activate_server(best, run_host, already_locked=False)
                switched_to = best
                stats["auto_activated"] = switched_to
                stats["activate_result"] = res
            except Exception as exc:  # noqa: BLE001
                stats["auto_activate_error"] = str(exc)
    stats["active"] = next((r["id"] for r in _load()[0].values() if r.get("state") == "active"), None)
    return stats


def _switch_quiesce(run_host: Any) -> None:
    """Перед сменой транспорта: остановить relay/ядро и снять перехват/hold.
    Короткое окно прямого доступа без удержания — лучше, чем оставить relay
    с мёртвым туннелем (именно это ломало LAN при переходе на AWG)."""
    script = (
        "systemctl stop retry-relay.service 2>/dev/null || true; "
        "systemctl stop vpn-core.timer vpn-core.service 2>/dev/null || true; "
        "nft delete table inet retry_relay 2>/dev/null || true; "
        "nft delete table inet vpn_hold 2>/dev/null || true; true"
    )
    try:
        run_host("bash", ["-c", script], timeout=60)
    except Exception:  # noqa: BLE001 - quiesce best-effort
        pass


def _switch_resume(run_host: Any) -> dict:
    """После успешного переключения: вернуть ядро и relay (обёртка выберет
    socks для VLESS или bind awg0 для AWG), дождаться relay и вернуть перехват,
    если он был включён (intercept.enabled)."""
    result = {"relay": False, "intercept": False}
    try:
        run_host("bash", ["-c", "systemctl start vpn-core.timer 2>/dev/null || true; "
                                  "systemctl restart retry-relay.service 2>/dev/null || true"],
                 timeout=60)
        for _ in range(12):
            probe = run_host("bash", ["-c", "systemctl is-active --quiet retry-relay && "
                                             "ss -lnt 2>/dev/null | grep -q ':11080 ' && echo up || echo down"],
                             timeout=10)
            out = (probe.stdout or "").strip()
            if "up" in out or ("down" not in out and out and probe.returncode == 0):
                result["relay"] = True
                break
            time.sleep(0.3)
        if result["relay"]:
            applied = run_host(
                "bash",
                ["-c", "[ -f /var/lib/amnezia/retry-relay/intercept.enabled ] && "
                       "/usr/local/sbin/retry-relay-nft.sh apply >/dev/null 2>&1 && "
                       "nft list table inet retry_relay >/dev/null 2>&1 && echo on || echo off"],
                timeout=20,
            )
            result["intercept"] = "on" in (applied.stdout or "")
    except Exception:  # noqa: BLE001 - resume best-effort, туннель уже поднят
        pass
    return result


def activate_server(sid_server: str, run_host: Any, already_locked: bool = False) -> dict:
    """Безопасное переключение: quiesce → туннель+проверка → resume; при сбое
    откат на прежний active (VLESS или AWG) и resume."""
    try:
        sync_active_from_xray()
    except Exception:  # noqa: BLE001
        pass
    servers, _ = _load()
    rec = servers.get(sid_server)
    if rec is None:
        raise ValueError(f"сервер не найден: {sid_server}")
    prev_id = next((r["id"] for r in servers.values() if r.get("state") == "active"), None)
    _switch_quiesce(run_host)
    try:
        if rec.get("protocol") == "awg":
            result = _activate_awg(sid_server, run_host)
        else:
            result = _activate_vless_raw(sid_server, run_host)
    except Exception:
        if prev_id and prev_id != sid_server:
            try:
                prev = _load()[0].get(prev_id)
                if prev:
                    if prev.get("protocol") == "awg":
                        _activate_awg(prev_id, run_host)
                    else:
                        _activate_vless_raw(prev_id, run_host)
            except Exception:  # noqa: BLE001 - откат best-effort
                pass
        _switch_resume(run_host)
        raise
    result["resume"] = _switch_resume(run_host)
    return result


def deactivate_vpn(run_host: Any) -> dict:
    """Выключить VPN-туннель и вернуть штатный интернет; active снять.

    Использует штатный vpn-restore-internet.sh (стоп vpn-core/relay/туннеля,
    снятие перехвата и hold, очистка table 100), затем переводит active →
    reserve в реестре и помечает vless/active как «off» — иначе
    sync_active_from_xray() по старому active-файлу снова сделал бы сервер
    активным."""
    proc = run_host("bash", ["/usr/local/sbin/vpn-restore-internet.sh"], timeout=90)
    if proc.returncode != 0:
        detail = ((proc.stderr or "") + (proc.stdout or "")).strip().splitlines()
        raise RuntimeError(detail[-1] if detail else "не удалось выключить VPN")
    with _LOCK:
        servers, sources = _load()
        for rec in servers.values():
            if rec.get("state") == "active":
                rec["state"] = "reserve"
        _save(servers, sources)
    try:
        (_vless_dir() / "active").write_text("off\n", encoding="utf-8")
    except OSError:
        pass
    return {"ok": True, "deactivated": True}


def _activate_vless_raw(sid_server: str, run_host: Any) -> dict:
    """VLESS-переключение без quiesce/resume (vless-switch sub/link)."""
    servers, sources = _load()
    rec = servers.get(sid_server)
    if rec is None:
        raise ValueError(f"сервер не найден: {sid_server}")
    refs = rec.get("refs") or {}
    sub_ref = next((sid for sid in refs if sources.get(sid, {}).get("kind") == "subscription"), None)
    link_ref = next((sid for sid in refs if sources.get(sid, {}).get("kind") == "manual_link"), None)
    # URL/ссылку передаём файлом 0600 (путь в argv), чтобы токены и UUID
    # не были видны в /proc/<pid>/cmdline, пока идёт переключение (до 300 с).
    tmp_file: Path | None = None
    try:
        if sub_ref:
            src = sources[sub_ref]
            idx = (refs[sub_ref] or {}).get("index")
            if idx is None:
                raise ValueError("у сервера нет индекса в подписке")
            url_arg = src["url"]
            if url_arg.startswith(("http://", "https://")):
                tmp_file = _write_secret_tmp("switch-sub.url.tmp", url_arg)
                url_arg = _host_vpn_file(tmp_file.name)
            args = ["/usr/local/sbin/vless-switch.sh", "sub", url_arg, "--index", str(idx)]
            if src.get("hwid"):
                args += ["--hwid", str(src["hwid"])]
        elif link_ref:
            tmp_file = _write_secret_tmp("switch-link.url.tmp", sources[link_ref]["link"])
            args = ["/usr/local/sbin/vless-switch.sh", "link", _host_vpn_file(tmp_file.name)]
        else:
            raise ValueError("у сервера нет активного источника")
        proc = run_host("bash", args, timeout=300)
    finally:
        _unlink_quiet(tmp_file)
    if proc.returncode != 0:
        detail = ((proc.stderr or "") + (proc.stdout or "")).strip().splitlines()
        raise RuntimeError(detail[-1] if detail else "vless-switch не удался")
    message = ((proc.stdout or "").strip().splitlines()[-1]
               if (proc.stdout or "").strip() else "переключено")
    actual = None
    try:
        actual = sync_active_from_xray().get("active")
    except Exception:  # noqa: BLE001
        actual = None
    if not actual:
        mark_active(sid_server)
        actual = sid_server
    result = {"ok": True, "id": sid_server, "active": actual, "message": message}
    if actual != sid_server:
        result["requested"] = sid_server
        result["fallback"] = True
        result["message"] = f"автоподбор: переключено на {actual} ({message})"
    return result


def _fresh_ping(rec: dict, now: int, ttl: int) -> int | None:
    """Свежий TCP-пинг сервера из реестра (устаревший не учитываем)."""
    ping = rec.get("ping")
    at = rec.get("ping_at")
    if isinstance(ping, bool) or not isinstance(ping, (int, float)):
        return None
    if isinstance(at, bool) or not isinstance(at, (int, float)):
        return None
    if now - int(at) > ttl:
        return None
    return int(ping)


def failover(run_host: Any, *, failed_code: str | None = None,
             tries: int | None = None, now: float | None = None) -> dict:
    """Автопереключение на рабочий резервный сервер реестра.

    Использует источники реестра (включая HWID подписок) и vless-switch,
    который проверяет реальный трафик через новый конфиг. Вызывается
    watchdog'ом XrayManager при отказе активного сервера.
    """
    if _vless_off_flag():
        return {"ok": False, "error": "VPN выключен пользователем"}
    if not _FAILOVER_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "переключение уже выполняется"}
    try:
        try:
            sync_active_from_xray(now=now)
        except Exception:  # noqa: BLE001 - синхронизация best-effort
            pass
        now_i = _now(now)
        if tries is None:
            tries = int(_tunable("failover_tries", 3))
        tries = max(1, min(int(tries or 1), 20))
        ping_ttl = max(3600, int(float(_tunable("xray_ping_interval", 300)) * 4))
        servers, _ = _load()
        active = next((r for r in servers.values() if r.get("state") == "active"), None)
        active_id = active.get("id") if active else None
        active_name = active.get("name") if active else None
        candidates: list[tuple[tuple[Any, ...], dict]] = []
        for rec in servers.values():
            if rec.get("state") != "reserve" or not rec.get("enabled", True):
                continue
            if rec.get("missing_since") or not rec.get("refs"):
                continue
            if rec.get("protocol") not in ("vless", "hysteria2"):
                continue
            ping = _fresh_ping(rec, now_i, ping_ttl)
            key = (
                0 if rec.get("favorite") else 1,
                ping if ping is not None else 10**9,
                0 if rec.get("protocol") == "vless" else 1,
                str(rec.get("name") or rec.get("id") or ""),
            )
            candidates.append((key, rec))
        candidates.sort(key=lambda item: item[0])
        if not candidates:
            return {
                "ok": False, "from": active_id, "from_name": active_name,
                "tried": [], "error": "нет резервных серверов",
            }
        tried: list[str] = []
        result: dict = {}
        _switch_quiesce(run_host)
        try:
            for _, rec in candidates[:tries]:
                cand_id = str(rec.get("id") or "")
                name = str(rec.get("name") or cand_id)
                try:
                    activated = _activate_vless_raw(cand_id, run_host)
                except Exception as exc:  # noqa: BLE001 - пробуем следующий
                    detail = str(exc).strip() or "не удалось переключиться"
                    tried.append(f"{name}: {detail}")
                    continue
                actual = str((activated or {}).get("active") or cand_id)
                actual_rec = _load()[0].get(actual) or rec
                actual_name = str(actual_rec.get("name") or name)
                result = {
                    "ok": True,
                    "from": active_id,
                    "from_name": active_name,
                    "to": actual,
                    "to_name": actual_name,
                    "name": actual_name,
                    "tried": tried,
                    "at": int(time.time()),
                    "failed_code": failed_code,
                }
                break
            else:
                error = "; ".join(tried) if tried else "нет рабочего сервера"
                result = {
                    "ok": False, "from": active_id, "from_name": active_name,
                    "tried": tried, "error": error,
                }
        finally:
            result["resume"] = _switch_resume(run_host)
        return result
    finally:
        _FAILOVER_LOCK.release()


def _public_server(rec: dict, now: int) -> dict:
    out = {k: rec.get(k) for k in ("id", "protocol", "host", "port", "name", "transport",
                                   "security", "country", "country_code", "exit_ip",
                                   "favorite", "enabled", "state", "first_seen",
                                   "last_seen", "missing_since", "ping", "ping_at",
                                   "speed", "speed_at")}
    out["source_ids"] = list((rec.get("refs") or {}).keys())
    if rec.get("state") == "missing" and rec.get("missing_since"):
        out["missing_expires"] = int(rec["missing_since"]) + _retention_days() * 86400
    out["missing_age_sec"] = max(0, now - int(rec["missing_since"])) if rec.get("missing_since") else 0
    country_ru, country_flag = _country_ru(rec)
    out["country_ru"] = country_ru
    out["flag"] = country_flag
    return out


def _country_ru(rec: dict) -> tuple[str, str]:
    """Русское название страны и эмодзи-флаг (код → ru_name; иначе флаг из имени)."""
    code = str(rec.get("country_code") or "").strip().lower()
    name = str(rec.get("name") or "").strip()
    if not code and len(name) >= 2 and all(
        0x1F1E6 <= ord(ch) <= 0x1F1FF for ch in name[:2]
    ):
        code = "".join(chr(ord(ch) - 0x1F1E6 + ord("a")) for ch in name[:2])
    if code:
        return ru_name(code, str(rec.get("country") or "")), flag(code)
    return str(rec.get("country") or ""), ""


def _public_source(src: dict, servers: dict) -> dict:
    out = {k: src.get(k) for k in ("id", "kind", "label", "created_at", "last_refresh",
                                   "last_error", "auto_refresh_hours")}
    out["server_count"] = sum(1 for rec in servers.values() if src["id"] in (rec.get("refs") or {}))
    if src.get("kind") == "awg_config":
        out["url_hint"] = "AmneziaWG .conf"
    elif src.get("kind") == "subscription":
        raw_url = str(src.get("url") or "")
        if raw_url.lower().startswith("file://"):
            out["url_hint"] = "локальный файл: " + raw_url.rsplit("/", 1)[-1]
            return out
        try:
            parsed = urlparse(raw_url)
            host = parsed.hostname or ""
            if host and ":" in host:
                host = f"[{host}]"
            if host and parsed.port:
                host = f"{host}:{parsed.port}"
            # только scheme://host[:port]: userinfo (логин/пароль/токен), путь
            # и query подписки в ответ API не попадают
            out["url_hint"] = f"{parsed.scheme}://{host}/…" if host else "—"
        except ValueError:
            out["url_hint"] = "—"
    else:
        out["url_hint"] = "vless://…"
    return out


def payload(now: float | None = None, run_prune: bool = False) -> dict:
    now = _now(now)
    if run_prune:
        prune(now)
    servers, sources = _load()
    items = [_public_server(rec, now) for rec in servers.values()]
    items.sort(key=lambda r: (
        0 if r.get("state") == "active" else 1,
        0 if r.get("favorite") else 1,
        1 if r.get("state") == "missing" else 0,
        str(r.get("country") or "яяя"),
        str(r.get("name") or ""),
    ))
    active = next((r["id"] for r in items if r.get("state") == "active"), None)
    return {
        "servers": items,
        "sources": sorted((_public_source(s, servers) for s in sources.values()),
                          key=lambda s: (s["kind"], s.get("label") or "")),
        "active": active,
        "counts": {
            "total": len(items),
            "active": sum(1 for r in items if r["state"] == "active"),
            "reserve": sum(1 for r in items if r["state"] == "reserve"),
            "missing": sum(1 for r in items if r["state"] == "missing"),
            "favorite": sum(1 for r in items if r.get("favorite")),
        },
        "missing_retention_days": _retention_days(),
        "checked_at": now,
    }


# --- синхронизация с существующими XRAY-файлами (старая вкладка/swith) --------

def _awg_endpoint(text: str) -> tuple[str, int] | None:
    m = re.search(r"(?mi)^\s*Endpoint\s*=\s*(\[[^\]]+\]|[^:\s]+):(\d+)", text)
    if not m:
        return None
    return m.group(1).strip("[]"), int(m.group(2))


_AWG_HOOK_KEYS = {
    "preup", "postup", "predown", "postdown", "up", "down",
}
_AWG_DROP_KEYS = {"dns", "saveconfig", "table"} | _AWG_HOOK_KEYS


def _awg_runtime_text(text: str) -> str:
    """Конфиг для /etc/amnezia/amneziawg/awg0.conf: без DNS/Table и ЛЮБЫХ
    пользовательских хуков (PreUp/PostUp/PreDown/PostDown), с нашими
    PostUp/PostDown awg-hook (table 100 → awg0, NAT, endpoint → WAN).

    awg-quick выполняет хуки от root, поэтому импортированный конфиг не должен
    протаскивать произвольные команды в runtime-файл.
    """
    lines: list[str] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        low = stripped.lower()
        if stripped and not stripped.startswith(("#", ";")):
            key = stripped.split("=", 1)[0].strip().lower() if "=" in stripped else ""
            if key in _AWG_DROP_KEYS:
                continue
        lines.append(raw.rstrip())
        if low == "[interface]":
            # Table=off: иначе awg-quick ставит policy-rules (table 51820) и
            # заворачивает в AWG ВЕСЬ трафик. Нам нужен split: только mark 0x100
            # через table 100 (awg-hook); обычный LAN/WAN — напрямую.
            lines.append("Table = off")
            lines.append("PostUp = /usr/local/sbin/awg-hook.sh up")
            lines.append("PostDown = /usr/local/sbin/awg-hook.sh down")
    return "\n".join(lines).rstrip() + "\n"


def add_awg_config(config_text: str, label: str = "") -> str:
    """Импортировать AmneziaWG .conf: источник awg_config + сервер protocol=awg."""
    text = (config_text or "").strip().replace("\r\n", "\n") + "\n"
    low = text.lower()
    if "[interface]" not in low or "[peer]" not in low:
        raise ValueError("не похоже на AmneziaWG .conf: нужны [Interface] и [Peer]")
    for key in ("privatekey", "address", "endpoint", "publickey"):
        if key not in low:
            raise ValueError(f"в AWG-конфиге нет поля {key}")
    ep = _awg_endpoint(text)
    if not ep:
        raise ValueError("не разобран Endpoint = host:port")
    host, port = ep
    sid = "awg-" + hashlib.sha1(f"{host}:{port}:{text}".encode("utf-8")).hexdigest()[:12]
    label = (label or "").strip() or f"AWG {host}:{port}"
    with _LOCK:
        servers, sources = _load()
        rel = f"awg/{sid}.conf"
        sources[sid] = {
            "id": sid, "kind": "awg_config", "label": label, "config_file": rel,
            "created_at": _now(), "last_refresh": _now(), "last_error": None,
            "auto_refresh_hours": 0,
        }
        rid = server_id("awg", host, port)
        rec = servers.get(rid) or _new_server("awg", host, port)
        rec.update({
            "protocol": "awg", "host": host, "port": port, "name": label,
            "transport": "amneziawg", "security": "awg",
            "last_seen": _now(), "missing_since": None,
        })
        rec.setdefault("refs", {})[sid] = {}
        if rec.get("state") == "missing":
            rec["state"] = "reserve"
        servers[rid] = rec
        _save(servers, sources)
        _store_source_content(sid, text)
    return sid


def _activate_awg(sid_server: str, run_host: Any) -> dict:
    """VLESS → AWG: пишем awg0.conf, vless-off.sh (transport=awg + amneziawg),
    ждём handshake. Quiesce/resume и откат — в activate_server()."""
    servers, sources = _load()
    rec = servers.get(sid_server)
    if rec is None:
        raise ValueError(f"сервер не найден: {sid_server}")
    awg_sid = next((sid for sid in (rec.get("refs") or {})
                    if sources.get(sid, {}).get("kind") == "awg_config"), None)
    if not awg_sid:
        raise ValueError("у сервера нет AWG-источника")
    text = _read_source_content(awg_sid)
    if text is None:
        raise RuntimeError("не читается AWG-конфиг")
    prefix = _prefix()
    transport_path = prefix / "var/lib/amnezia/vpn/transport"
    try:
        prev_transport = transport_path.read_text(encoding="utf-8").strip()
    except OSError:
        prev_transport = ""
    runtime = prefix / "etc/amnezia/amneziawg/awg0.conf"
    runtime.parent.mkdir(parents=True, exist_ok=True)
    runtime.write_text(_awg_runtime_text(text), encoding="utf-8")
    os.chmod(runtime, 0o600)
    try:
        if prev_transport == "vless":
            proc = run_host("bash", ["/usr/local/sbin/vless-off.sh"], timeout=120)
        else:
            transport_path.parent.mkdir(parents=True, exist_ok=True)
            transport_path.write_text("awg\n", encoding="utf-8")
            proc = run_host("bash", ["-c", "systemctl enable amneziawg >/dev/null 2>&1 || true; "
                                            "systemctl restart amneziawg"], timeout=120)
        if proc.returncode != 0:
            detail = ((proc.stderr or "") + (proc.stdout or "")).strip().splitlines()
            raise RuntimeError(detail[-1] if detail else "переключение на AWG не удалось")
        hs = 0
        for _ in range(10):
            probe = run_host("bash", ["-c", "awg show awg0 latest-handshakes 2>/dev/null | "
                                             "awk '{print $NF}' | sort -n | tail -1"], timeout=10)
            try:
                hs = int((probe.stdout or "0").strip().splitlines()[-1])
            except (ValueError, IndexError):
                hs = 0
            if hs > 0:
                break
            time.sleep(1)
        if hs <= 0:
            raise RuntimeError("AWG не установил handshake за 10 с")
        mark_active(sid_server)
        return {"ok": True, "id": sid_server, "active": sid_server,
                "message": f"AmneziaWG поднят, handshake {hs}"}
    except Exception:
        raise

def sync_active_from_xray(now: float | None = None) -> dict:
    """Отметить active в реестре по файлам active/active-meta.json (после switch)."""
    now = _now(now)
    migrated = migrate_from_xray(now)
    try:
        transport = (_prefix() / "var/lib/amnezia/vpn/transport").read_text(
            encoding="utf-8").strip()
    except OSError:
        transport = ""
    if transport == "awg":
        # активен AmneziaWG: active/active-meta от старого VLESS не трогаем
        servers, _ = _load()
        active = next((r["id"] for r in servers.values()
                       if r.get("state") == "active" and r.get("protocol") == "awg"), None)
        return {"active": active, "migrated": bool(migrated.get("migrated")),
                "now": now, "transport": "awg"}
    servers, sources = _load()
    try:
        active = (_vless_dir() / "active").read_text(encoding="utf-8").strip()
    except OSError:
        active = ""
    meta = _read_json(_vless_dir() / "active-meta.json", {})
    target = None
    if active == "link":
        link = ""
        try:
            link = (_vless_dir() / "link.url").read_text(encoding="utf-8").strip()
        except OSError:
            link = ""
        sid = _source_id("manual_link", link) if link else None
        if sid:
            target = next((r["id"] for r in servers.values() if sid in (r.get("refs") or {})), None)
    elif active.startswith("sub/"):
        name = active.split("/", 1)[1]
        for rec in servers.values():
            refs = rec.get("refs") or {}
            if any((ref or {}).get("name") == name for ref in refs.values()):
                target = rec["id"]
                break
        if target is None and meta:
            hp = (str(meta.get("server") or ""), meta.get("port"))
            for rec in servers.values():
                if rec.get("host") == hp[0] and rec.get("port") == hp[1]:
                    target = rec["id"]
                    break
    if target:
        # не воскрешаем пропавший сервер по устаревшему active-файлу
        if (servers.get(target) or {}).get("state") == "missing":
            target = None
    if target:
        mark_active(target)
    return {"active": target, "migrated": bool(migrated.get("migrated")), "now": now}


def sync_current_subscription(now: float | None = None) -> dict:
    """После сохранения/обновления подписки старой вкладкой: добавить источник и слить."""
    now = _now(now)
    migrate_from_xray(now)
    vdir = _vless_dir()
    sub = _read_json(vdir / "subscription.json", {})
    raw_entries = sub.get("entries")
    entries: list[dict] = (
        [e for e in raw_entries if isinstance(e, dict)]
        if isinstance(raw_entries, list) else []
    )
    try:
        url = (vdir / "subscription.url").read_text(encoding="utf-8").strip()
    except OSError:
        url = ""
    if not url:
        return {"ok": False, "error": "subscription.url не найден"}
    sid = add_subscription(url, "XRAY подписка")
    stats = merge_subscription(sid, entries, now)
    act = sync_active_from_xray(now)
    return {"ok": True, "source_id": sid, "stats": stats, "active": act.get("active")}


def sync_current_link(link: str, name: str = "", now: float | None = None) -> dict:
    """После импорта ручной ссылки старой вкладкой: добавить в реестр и отметить active."""
    now = _now(now)
    migrate_from_xray(now)
    try:
        sid = add_manual_link(link, name)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    meta = _read_json(_vless_dir() / "link-meta.json", {})
    hp = _vless_host_port(link)
    target = server_id("vless", hp[0], hp[1]) if hp else None
    if target:
        mark_active(target)
    return {"ok": True, "source_id": sid, "active": target,
            "label": str(meta.get("name") or name or "")}


# --- автообновление подписок (6–12 ч, настраивается auto_refresh_hours) -----

def due_sources(now: float | None = None) -> list[dict]:
    now = _now(now)
    _, sources = _load()
    due = []
    for src in sources.values():
        if src.get("kind") != "subscription" or not src.get("url"):
            continue
        try:
            hours = float(src.get("auto_refresh_hours") or 0)
        except (TypeError, ValueError):
            hours = 0
        if hours <= 0:
            continue
        last = int(src.get("last_refresh") or 0)
        if now - last >= hours * 3600:
            due.append(src)
    return due


def _nightly_state_path() -> Path:
    return _vpn_dir() / "nightly.json"


def nightly_due(now: float | None = None) -> bool:
    """Пора ли запускать ночное обслуживание (раз в сутки после nightly_hour)."""
    if not bool(_tunable("nightly_maintenance", True)):
        return False
    now_i = _now(now)
    lt = time.localtime(now_i)
    if lt.tm_hour < int(_tunable("nightly_hour", 4)):
        return False
    state = _read_nightly_state()
    today = time.strftime("%Y-%m-%d", lt)
    if state.get("date") == today:
        return False
    last = int(state.get("last_run") or 0)
    if last and now_i - last < 6 * 3600:
        return False
    return True


def run_nightly_maintenance(run_host: Any, now: float | None = None,
                            extra: Callable[[], dict] | None = None) -> dict:
    """Ночное обслуживание: обновить все подписки, почистить missing,
    проверить серверы (включая Hysteria2) и обновления компонентов.
    Не чаще раза в сутки."""
    now_i = _now(now)
    state: dict[str, Any] = {
        "last_run": now_i,
        "date": time.strftime("%Y-%m-%d", time.localtime(now_i)),
        "started_at": int(time.time()),
    }
    _write_nightly_state(state)
    _, sources = _load()
    refreshed: list[str] = []
    errors: dict[str, str] = {}
    for sid, src in sorted(sources.items()):
        if src.get("kind") != "subscription" or not src.get("url"):
            continue
        try:
            refresh_subscription(sid, run_host, now=now_i)
            refreshed.append(sid)
        except Exception as exc:  # noqa: BLE001 - сбой одной подписки не срывает ночь
            errors[sid] = str(exc)[:300]
    removed = 0
    try:
        removed = prune(now=now_i)
    except Exception:  # noqa: BLE001
        pass
    try:
        ping = ping_servers(run_host, now=now_i, include_hysteria2=True)
    except Exception as exc:  # noqa: BLE001
        ping = {"error": str(exc)[:300]}
    upgrades: dict | None = None
    if extra is not None:
        try:
            upgrades = extra()
        except Exception as exc:  # noqa: BLE001 - проверка обновлений не срывает ночь
            upgrades = {"error": str(exc)[:300]}
    state.update({
        "refreshed": refreshed,
        "refresh_errors": errors,
        "pruned": removed,
        "ping": ping,
        "finished_at": int(time.time()),
    })
    if upgrades is not None:
        state["upgrades"] = upgrades
    _write_nightly_state(state)
    return state


def nightly_if_due(run_host: Any, now: float | None = None,
                   extra: Callable[[], dict] | None = None) -> dict | None:
    if not nightly_due(now):
        return None
    return run_nightly_maintenance(run_host, now=now, extra=extra)


def _init_nightly_state() -> None:
    """Не запускать ночное обслуживание сразу после старта днём.

    Если файла состояния ещё нет, считаем сегодняшнюю ночь уже «закрытой»
    при старте после nightly_hour; до наступления часа — ждём ближайший час.
    """
    if _read_nightly_state():
        return
    now_i = _now()
    lt = time.localtime(now_i)
    hour = int(_tunable("nightly_hour", 4))
    if lt.tm_hour >= hour:
        date = time.strftime("%Y-%m-%d", lt)
    else:
        date = time.strftime("%Y-%m-%d", time.localtime(now_i - 86400))
    _write_nightly_state({"date": date, "last_run": 0, "initialized_at": now_i})


def auto_refresh_loop(run_host: Any, stop_event: threading.Event,
                      start_delay: float = 60.0, tick: float = 300.0,
                      nightly_extra: Callable[[], dict] | None = None) -> None:
    if stop_event.is_set():
        return
    _init_nightly_state()
    if stop_event.wait(start_delay):
        return
    last_ping = 0.0
    while not stop_event.is_set():
        ping_iv = max(60, int(_tunable("ping_interval_min", 5)) * 60)
        try:
            if nightly_extra is not None:
                nightly = nightly_if_due(run_host, extra=nightly_extra)
            else:
                nightly = nightly_if_due(run_host)
        except Exception:  # noqa: BLE001
            nightly = None
        if nightly is not None:
            last_ping = time.time()
        else:
            try:
                for src in due_sources():
                    try:
                        refresh_subscription(src["id"], run_host)
                    except Exception:  # noqa: BLE001 - ошибка сохраняется в last_error
                        pass
                now_t = time.time()
                if now_t - last_ping >= ping_iv:
                    try:
                        ping_servers(
                            run_host,
                            timeout=float(_tunable("ping_timeout", 2.0)),
                            include_hysteria2=False,
                        )
                    except Exception:  # noqa: BLE001 - пинги не критичны
                        pass
                    last_ping = now_t
            except Exception:  # noqa: BLE001
                pass
        if stop_event.wait(max(15.0, min(tick, ping_iv))):
            return


def _hy2_probe_target(rec: dict, sources: dict[str, dict]) -> tuple[str, dict, int] | None:
    """Найти источник подписки и индекс Hysteria2-сервера в нём."""
    refs = rec.get("refs") or {}
    for ref_sid, ref in refs.items():
        src = sources.get(str(ref_sid)) or {}
        if src.get("kind") != "subscription" or not src.get("url"):
            continue
        index = (ref or {}).get("index")
        if index is None:
            continue
        try:
            idx = int(index)
        except (TypeError, ValueError):
            continue
        return str(ref_sid), src, idx
    return None


def ping_servers(run_host: Any, now: float | None = None, timeout: float | None = None,
                 include_hysteria2: bool = True) -> dict:
    """Пинг серверов реестра: TCP для VLESS, QUIC-проверка для Hysteria2.

    Пинг идёт долго (до десятков секунд на большой подписке), поэтому
    реестр нельзя сохранять из снимка, сделанного до запуска: иначе
    одновременное определение страны/избранное/активация потеряются.
    Обновляем только ping/ping_at поверх свежих данных. Hysteria2 проверяем
    последовательно (vless-tool сам делает паузу между пробами), чтобы не
    создавать лишнюю нагрузку на серверы.
    """
    now = _now(now)
    if timeout is None:
        timeout = float(_tunable("ping_timeout", 2.0))
    hy2_timeout = float(_tunable("hy2_ping_timeout", 6.0))
    temp_files: list[Path] = []
    try:
        with _LOCK:
            servers, sources = _load()
            targets = [rec for rec in servers.values()
                       if rec.get("enabled", True) and rec.get("state") != "missing"
                       and rec.get("protocol", "vless") == "vless"]
            hy2_targets: list[tuple[dict, str, int, str]] = []
            if include_hysteria2:
                source_args: dict[str, tuple[str, str]] = {}
                for rec in servers.values():
                    if not (rec.get("enabled", True) and rec.get("state") != "missing"
                            and rec.get("protocol") == "hysteria2"):
                        continue
                    found = _hy2_probe_target(rec, sources)
                    if found is None:
                        continue
                    ref_sid, src, idx = found
                    if ref_sid not in source_args:
                        url = str(src.get("url") or "")
                        hwid = str(src.get("hwid") or "")
                        if url.startswith(("http://", "https://")):
                            tmp = _write_secret_tmp(
                                f"ping-sub-{len(source_args)}.url.tmp", url
                            )
                            temp_files.append(tmp)
                            src_arg = _host_vpn_file(tmp.name)
                        else:
                            src_arg = url
                        source_args[ref_sid] = (src_arg, hwid)
                    src_arg, hwid = source_args[ref_sid]
                    hy2_targets.append((rec, src_arg, idx, hwid))
            entries = []
            by_index: dict[str, str] = {}
            for i, rec in enumerate(targets):
                entries.append({"index": i, "name": rec.get("name") or rec["id"],
                                "supported": True, "server": rec["host"],
                                "port": int(rec["port"])})
                by_index[str(i)] = rec["id"]
            for rec, src_arg, idx, hwid in hy2_targets:
                i = len(entries)
                entries.append({
                    "index": i, "name": rec.get("name") or rec["id"],
                    "supported": True, "server": rec["host"],
                    "port": int(rec["port"]), "protocol": "hysteria2",
                    "source": src_arg, "entry_index": idx, "hwid": hwid,
                })
                by_index[str(i)] = rec["id"]
            list_path = _vpn_dir() / "ping_list.json"
            _write_json(list_path, {"url": "", "entries": entries})
        host_path = "/var/lib/amnezia/vpn/ping_list.json"
        proc = run_host("python3", [
            "/usr/local/sbin/vless-tool.py", "ping", host_path,
            "--json", "--timeout", str(timeout),
            "--hy2-timeout", str(hy2_timeout),
        ], timeout=240)
        if proc.returncode != 0:
            raise RuntimeError(((proc.stderr or "") + (proc.stdout or "")).strip()[-300:]
                               or "vless-tool ping не удался")
        data = json.loads(proc.stdout or "{}")
        results = data.get("results") or {}
        at = int(data.get("at") or now)
        updated = 0
        with _LOCK:
            servers, sources = _load()
            for key, sid in by_index.items():
                item = results.get(key) or results.get(key.lstrip("0")) or {}
                rec = servers.get(sid)
                if rec is None:
                    continue
                rec["ping"] = (int(item["ms"])
                               if item.get("ok") is True
                               and isinstance(item.get("ms"), (int, float)) else None)
                rec["ping_at"] = at
                updated += 1
            _save(servers, sources)
        return {"pinged": updated, "at": at}
    finally:
        for path in temp_files:
            _unlink_quiet(path)


def detect_server_country(sid_server: str, run_host: Any) -> dict:
    """Определить страну одного сервера по GeoIP его host (vless-tool geo-ip).

    Туннель не переключается, другие записи реестра не меняются: обновляются
    только country/country_code выбранного сервера.
    """
    servers, _ = _load()
    rec = servers.get(sid_server)
    if rec is None:
        raise ValueError(f"сервер не найден: {sid_server}")
    host = str(rec.get("host") or "").strip()
    if not host:
        raise ValueError("у сервера не указан адрес")
    try:
        proc = run_host("python3", ["/usr/local/sbin/vless-tool.py", "geo-ip", host], timeout=30)
    except Exception as exc:  # noqa: BLE001 - ошибка сети/доступа к хосту
        raise RuntimeError(f"не удалось выполнить GeoIP: {exc}") from exc
    if proc.returncode != 0:
        detail = ((proc.stderr or "") + (proc.stdout or "")).strip().splitlines()
        raise RuntimeError(detail[-1] if detail else "не удалось определить страну")
    try:
        info = json.loads(proc.stdout or "")
    except ValueError as exc:
        raise RuntimeError("GeoIP вернул неожиданный ответ") from exc
    code = str((info or {}).get("country_code") or "").strip().lower() if isinstance(info, dict) else ""
    if len(code) != 2 or not code.isalpha():
        raise RuntimeError("GeoIP не вернул код страны")
    country = str(info.get("country") or "").strip()
    with _LOCK:
        servers, sources = _load()
        rec = servers.get(sid_server)
        if rec is None:
            raise ValueError(f"сервер не найден: {sid_server}")
        rec["country_code"] = code
        rec["country"] = country
        _save(servers, sources)
        country_ru, country_flag = _country_ru(rec)
        return {
            "id": sid_server,
            "country_code": code,
            "country": country,
            "country_ru": country_ru,
            "flag": country_flag,
        }


def set_active_speed(result: dict, now: float | None = None) -> dict | None:
    """Сохранить скорость замера (xray.bench) на активном сервере реестра."""
    now = _now(now)
    with _LOCK:
        servers, sources = _load()
        active = next((r for r in servers.values() if r.get("state") == "active"), None)
        if active is None:
            return None
        mbit = result.get("mbit")
        if isinstance(mbit, (int, float)):
            active["speed"] = float(mbit)
            active["speed_at"] = int(result.get("at") or now)
            _save(servers, sources)
        return active


def start_auto_refresh(run_host: Any, nightly_extra: Callable[[], dict] | None = None) -> None:
    global _AUTO_STOP, _AUTO_THREAD
    if os.getenv("VPN_REGISTRY_AUTOREFRESH", "1") == "0":
        return
    if _AUTO_THREAD is not None and _AUTO_THREAD.is_alive():
        return
    _AUTO_STOP = threading.Event()
    _AUTO_THREAD = threading.Thread(
        target=auto_refresh_loop, args=(run_host, _AUTO_STOP, 60.0, 300.0, nightly_extra),
        name="vpn-registry-autorefresh", daemon=True,
    )
    _AUTO_THREAD.start()


def stop_auto_refresh() -> None:
    global _AUTO_STOP
    if _AUTO_STOP is not None:
        _AUTO_STOP.set()
        _AUTO_STOP = None
