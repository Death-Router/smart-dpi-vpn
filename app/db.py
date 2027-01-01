"""SQLite-хранилище zapret2 (пресеты/списки/стратегии), DNS и VPN-данных (v10).

Стратегия — композиция filter + skeleton + targets; имя профиля хранится
в привязке к пресету. Бинарные/lua-ассеты лежат в БД как content-addressed
BLOB-ы, а списки целей (hostlist/ipset) хранятся в target_lists.content /
target_list_files. В presets хранится
исходный текст пресета (source_content) для редактирования и предпросмотра.
Файловая система — только runtime-материализация, не источник данных.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_LOG = logging.getLogger(__name__)
SCHEMA_VERSION = 10

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL,
    note TEXT
);

CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dns_servers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    protocol TEXT NOT NULL,
    servers_json TEXT NOT NULL,
    host_ip TEXT NOT NULL DEFAULT '',
    pins_json TEXT NOT NULL DEFAULT '[]',
    dnssec INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL DEFAULT 0,
    last_check_json TEXT,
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

CREATE TABLE IF NOT EXISTS vpn_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS vpn_manual_lists (
    name TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS vpn_core_targets (
    kind TEXT NOT NULL CHECK (kind IN ('learned_domain', 'learned_ip', 'hopeless')),
    value TEXT NOT NULL,
    ts INTEGER NOT NULL DEFAULT 0,
    oks INTEGER NOT NULL DEFAULT 0,
    last_probe INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT '',
    vf INTEGER NOT NULL DEFAULT 0,
    ips_json TEXT NOT NULL DEFAULT '[]',
    expires_at INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (kind, value)
);

CREATE TABLE IF NOT EXISTS vpn_core_runtime (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS value_domains (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT
);

CREATE TABLE IF NOT EXISTS value_domain_items (
    domain_id TEXT NOT NULL REFERENCES value_domains(id) ON DELETE CASCADE,
    value TEXT NOT NULL,
    label TEXT,
    description TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (domain_id, value)
);

CREATE TABLE IF NOT EXISTS nfqws2_options (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    group_name TEXT NOT NULL,
    scope TEXT NOT NULL CHECK (scope IN (
        'global', 'profile', 'in_profile', 'action', 'structural', 'config-file'
    )),
    value_kind TEXT NOT NULL,
    value_domain_id TEXT REFERENCES value_domains(id),
    default_value TEXT,
    repeatable INTEGER NOT NULL DEFAULT 0,
    is_structural INTEGER NOT NULL DEFAULT 0,
    description TEXT NOT NULL,
    notes TEXT,
    source_version TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS winws2_source_options (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    action TEXT NOT NULL CHECK (action IN ('drop', 'map', 'warn')),
    maps_to_option_id INTEGER REFERENCES nfqws2_options(id),
    description TEXT NOT NULL,
    notes TEXT,
    source_version TEXT
);

CREATE TABLE IF NOT EXISTS lua_desync_functions (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    module TEXT,
    description TEXT,
    source_version TEXT,
    is_custom INTEGER NOT NULL DEFAULT 0,
    observed_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS lua_desync_params (
    id INTEGER PRIMARY KEY,
    function_id INTEGER NOT NULL REFERENCES lua_desync_functions(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    value_kind TEXT NOT NULL,
    value_domain_id TEXT REFERENCES value_domains(id),
    required INTEGER NOT NULL DEFAULT 0,
    default_expr TEXT,
    description TEXT,
    notes TEXT,
    source_version TEXT,
    is_custom INTEGER NOT NULL DEFAULT 0,
    UNIQUE (function_id, name)
);

CREATE TABLE IF NOT EXISTS asset_blobs (
    hash TEXT PRIMARY KEY,
    size INTEGER NOT NULL,
    content BLOB NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS asset_files (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('lua', 'bin')),
    rel TEXT NOT NULL,
    blob_hash TEXT NOT NULL REFERENCES asset_blobs(hash),
    updated_at TEXT NOT NULL,
    UNIQUE (kind, rel)
);

CREATE TABLE IF NOT EXISTS target_lists (
    id INTEGER PRIMARY KEY,
    content_hash TEXT NOT NULL UNIQUE,
    format TEXT NOT NULL CHECK (format IN ('hostlist', 'ipset', 'mixed', 'empty')),
    line_count INTEGER NOT NULL,
    item_count INTEGER NOT NULL,
    comment_count INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS target_list_files (
    id INTEGER PRIMARY KEY,
    rel TEXT NOT NULL UNIQUE,
    list_id INTEGER NOT NULL REFERENCES target_lists(id) ON DELETE RESTRICT,
    source_sha256 TEXT NOT NULL,
    size INTEGER NOT NULL,
    line_count INTEGER NOT NULL,
    item_count INTEGER NOT NULL,
    comment_count INTEGER NOT NULL,
    eol TEXT NOT NULL DEFAULT 'lf',
    final_newline INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS global_sets (
    id INTEGER PRIMARY KEY,
    global_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS global_directives (
    global_set_id INTEGER NOT NULL REFERENCES global_sets(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    option_id INTEGER NOT NULL REFERENCES nfqws2_options(id),
    value_text TEXT,
    PRIMARY KEY (global_set_id, position)
);

CREATE TABLE IF NOT EXISTS filters (
    id INTEGER PRIMARY KEY,
    filter_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS filter_directives (
    filter_id INTEGER NOT NULL REFERENCES filters(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    option_id INTEGER NOT NULL REFERENCES nfqws2_options(id),
    value_text TEXT,
    PRIMARY KEY (filter_id, position)
);

CREATE TABLE IF NOT EXISTS targets (
    id INTEGER PRIMARY KEY,
    target_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS target_directives (
    target_id INTEGER NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    option_id INTEGER NOT NULL REFERENCES nfqws2_options(id),
    value_text TEXT,
    PRIMARY KEY (target_id, position)
);

CREATE TABLE IF NOT EXISTS skeletons (
    id INTEGER PRIMARY KEY,
    skeleton_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS skeleton_directives (
    skeleton_id INTEGER NOT NULL REFERENCES skeletons(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    option_id INTEGER NOT NULL REFERENCES nfqws2_options(id),
    value_text TEXT,
    lua_function_id INTEGER REFERENCES lua_desync_functions(id),
    lua_function_name TEXT,
    PRIMARY KEY (skeleton_id, position)
);

CREATE TABLE IF NOT EXISTS skeleton_lua_params (
    skeleton_id INTEGER NOT NULL,
    directive_position INTEGER NOT NULL,
    param_position INTEGER NOT NULL,
    lua_param_id INTEGER REFERENCES lua_desync_params(id),
    param_name TEXT NOT NULL,
    value_text TEXT,
    PRIMARY KEY (skeleton_id, directive_position, param_position),
    FOREIGN KEY (skeleton_id, directive_position)
        REFERENCES skeleton_directives(skeleton_id, position) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS strategies (
    id INTEGER PRIMARY KEY,
    filter_id INTEGER NOT NULL REFERENCES filters(id) ON DELETE RESTRICT,
    skeleton_id INTEGER NOT NULL REFERENCES skeletons(id) ON DELETE RESTRICT,
    target_id INTEGER NOT NULL REFERENCES targets(id) ON DELETE RESTRICT,
    strategy_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS preset_sets (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('local', 'remote')),
    repo TEXT,
    url TEXT,
    html_url TEXT,
    description TEXT,
    presets_prefix TEXT,
    subdir TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS presets (
    id INTEGER PRIMARY KEY,
    set_id TEXT NOT NULL REFERENCES preset_sets(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    description TEXT,
    global_set_id INTEGER NOT NULL REFERENCES global_sets(id) ON DELETE RESTRICT,
    content_hash TEXT NOT NULL,
    source_hash TEXT,
    source_path TEXT,
    origin_modified TEXT,
    origin_builtin TEXT,
    ports_tcp TEXT,
    ports_udp TEXT,
    source_content TEXT,
    source_report TEXT,
    source_sha256 TEXT,
    imported_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    UNIQUE (set_id, name)
);

CREATE TABLE IF NOT EXISTS preset_strategies (
    preset_id INTEGER NOT NULL REFERENCES presets(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    strategy_id INTEGER NOT NULL REFERENCES strategies(id) ON DELETE RESTRICT,
    profile_name TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (preset_id, position)
);

CREATE TABLE IF NOT EXISTS preset_sources (
    preset_id INTEGER NOT NULL REFERENCES presets(id) ON DELETE CASCADE,
    source_id TEXT NOT NULL,
    source_path TEXT,
    source_hash TEXT,
    version_json TEXT,
    checked_at TEXT NOT NULL,
    PRIMARY KEY (preset_id, source_id)
);

CREATE TABLE IF NOT EXISTS preset_revisions (
    id INTEGER PRIMARY KEY,
    set_id TEXT NOT NULL,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    content TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT 'delete'
);

CREATE TABLE IF NOT EXISTS list_revisions (
    id INTEGER PRIMARY KEY,
    rel TEXT NOT NULL,
    created_at TEXT NOT NULL,
    content TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT 'save'
);

CREATE TABLE IF NOT EXISTS documents (
    key TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_revisions (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    content TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT 'save'
);

CREATE TABLE IF NOT EXISTS working_strategies (
    position INTEGER PRIMARY KEY,
    strategy_id INTEGER NOT NULL REFERENCES strategies(id) ON DELETE RESTRICT,
    profile_name TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_presets_content_hash ON presets(content_hash);
CREATE INDEX IF NOT EXISTS idx_preset_strategies_strategy ON preset_strategies(strategy_id);
CREATE INDEX IF NOT EXISTS idx_preset_sources_source ON preset_sources(source_id);
CREATE INDEX IF NOT EXISTS idx_preset_revisions_target ON preset_revisions(set_id, name);
CREATE INDEX IF NOT EXISTS idx_list_revisions_target ON list_revisions(rel);
CREATE INDEX IF NOT EXISTS idx_document_revisions_key ON document_revisions(key);
CREATE INDEX IF NOT EXISTS idx_strategies_filter ON strategies(filter_id);
CREATE INDEX IF NOT EXISTS idx_strategies_skeleton ON strategies(skeleton_id);
CREATE INDEX IF NOT EXISTS idx_strategies_target ON strategies(target_id);
CREATE INDEX IF NOT EXISTS idx_filter_directives_option ON filter_directives(option_id);
CREATE INDEX IF NOT EXISTS idx_target_directives_option ON target_directives(option_id);
CREATE INDEX IF NOT EXISTS idx_skeleton_directives_option ON skeleton_directives(option_id);
CREATE INDEX IF NOT EXISTS idx_skeleton_lua_params_param ON skeleton_lua_params(lua_param_id);
CREATE INDEX IF NOT EXISTS idx_global_directives_option ON global_directives(option_id);
CREATE INDEX IF NOT EXISTS idx_asset_files_blob ON asset_files(blob_hash);
CREATE INDEX IF NOT EXISTS idx_asset_blobs_size ON asset_blobs(size);
CREATE INDEX IF NOT EXISTS idx_target_list_files_list ON target_list_files(list_id);
CREATE INDEX IF NOT EXISTS idx_nfqws2_options_scope ON nfqws2_options(scope);
CREATE INDEX IF NOT EXISTS idx_vpn_server_refs_source ON vpn_server_refs(source_id);
CREATE INDEX IF NOT EXISTS idx_vpn_sources_kind ON vpn_sources(kind);
"""


def ensure_tables(conn: sqlite3.Connection, names: tuple[str, ...]) -> None:
    """Создать отсутствующие таблицы из канонического SCHEMA_SQL.

    Используется standalone-модулями/тестами, когда полный init_schema ещё
    не выполнялся; не трогает schema_meta и не создаёт весь набор таблиц.
    """
    wanted = set(names)
    existing = {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    missing = wanted - existing
    if not missing:
        return
    for statement in SCHEMA_SQL.split(";"):
        stmt = statement.strip()
        if not stmt.startswith("CREATE TABLE IF NOT EXISTS "):
            continue
        table_name = stmt.split()[5].strip('"`[]')
        if table_name in missing:
            conn.execute(stmt)


class _ReadWriteLock:
    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._readers = 0
        self._writer = False
        self._writer_waiting = False

    def acquire_read(self) -> None:
        with self._cond:
            while self._writer or self._writer_waiting:
                self._cond.wait()
            self._readers += 1

    def release_read(self) -> None:
        with self._cond:
            self._readers = max(0, self._readers - 1)
            if self._readers == 0:
                self._cond.notify_all()

    def acquire_write(self, timeout: float) -> None:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._cond:
            self._writer_waiting = True
            try:
                while self._writer or self._readers:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("база данных занята другими операциями")
                    self._cond.wait(remaining)
                self._writer = True
            finally:
                self._writer_waiting = False
                self._cond.notify_all()

    def release_write(self) -> None:
        with self._cond:
            self._writer = False
            self._cond.notify_all()


_STATE_LOCK = _ReadWriteLock()


@contextmanager
def maintenance(timeout: float = 10.0) -> Iterator[None]:
    """Эксклюзивный доступ к файлу БД (например, на время подмены при restore)."""
    _STATE_LOCK.acquire_write(timeout)
    try:
        yield
    finally:
        _STATE_LOCK.release_write()


class _GuardedConnection(sqlite3.Connection):
    _read_lock_released = False

    def close(self) -> None:
        try:
            super().close()
        finally:
            if not self._read_lock_released:
                self._read_lock_released = True
                _STATE_LOCK.release_read()


def connect(path: str | Path) -> sqlite3.Connection:
    """Открыть SQLite-файл с нужными PRAGMA."""
    db_path = Path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    is_new = not db_path.exists()
    _STATE_LOCK.acquire_read()
    conn: _GuardedConnection | None = None
    try:
        conn = sqlite3.connect(
            str(db_path), timeout=10.0, isolation_level=None,
            factory=_GuardedConnection,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        if is_new:
            conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("PRAGMA synchronous = NORMAL")
        return conn
    except BaseException:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
        else:
            _STATE_LOCK.release_read()
        raise


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table})")}


def _migrate_v4_to_v5(conn: sqlite3.Connection) -> None:
    """Убрать файловые пути из схемы и завести метаданные источников пресетов."""
    if "fs_path" in _columns(conn, "asset_files"):
        conn.execute("ALTER TABLE asset_files DROP COLUMN fs_path")
    if "source_path" in _columns(conn, "target_list_files"):
        conn.execute("ALTER TABLE target_list_files DROP COLUMN source_path")
    rows = conn.execute(
        """
        SELECT p.id, p.set_id, p.source_path, p.source_hash,
               p.origin_modified, p.origin_builtin, p.imported_at, p.updated_at
        FROM presets p JOIN preset_sets s ON s.id = p.set_id
        WHERE s.kind = 'remote'
          AND (p.source_hash IS NOT NULL OR p.source_path IS NOT NULL)
        """
    ).fetchall()
    for row in rows:
        version = {}
        if row["origin_modified"]:
            version["modified"] = row["origin_modified"]
        if row["origin_builtin"]:
            version["builtin"] = row["origin_builtin"]
        if row["source_hash"]:
            version["hash"] = row["source_hash"]
        conn.execute(
            """
            INSERT OR IGNORE INTO preset_sources(
                preset_id, source_id, source_path, source_hash,
                version_json, checked_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                int(row["id"]),
                str(row["set_id"]),
                row["source_path"],
                row["source_hash"],
                json.dumps(version, ensure_ascii=False, sort_keys=True) if version else None,
                row["imported_at"] or row["updated_at"],
            ),
        )
    conn.execute(
        "INSERT OR IGNORE INTO schema_meta(version, applied_at, note) VALUES (?, ?, ?)",
        (
            5,
            _now(),
            "v5: DB-only storage; preset_sources metadata in SQLite",
        ),
    )


def _migrate_v5_to_v6(conn: sqlite3.Connection) -> None:
    """v6: реестр DNS-серверов в том же SQLite (dns_servers + app_state)."""
    conn.execute(
        "INSERT OR IGNORE INTO schema_meta(version, applied_at, note) VALUES (?, ?, ?)",
        (
            6,
            _now(),
            "v6: DNS registry in SQLite",
        ),
    )


def _migrate_v6_to_v7(conn: sqlite3.Connection) -> None:
    """v7: VPN-реестр (серверы, источники, tombstone) в SQLite."""
    conn.execute(
        "INSERT OR IGNORE INTO schema_meta(version, applied_at, note) VALUES (?, ?, ?)",
        (
            7,
            _now(),
            "v7: VPN registry in SQLite",
        ),
    )


def _migrate_v7_to_v8(conn: sqlite3.Connection) -> None:
    """v8: содержимое VPN-источников, настройки и ручные списки в SQLite."""
    conn.execute(
        "INSERT OR IGNORE INTO schema_meta(version, applied_at, note) VALUES (?, ?, ?)",
        (
            8,
            _now(),
            "v8: VPN source contents, settings and manual lists in SQLite",
        ),
    )


def _migrate_v8_to_v9(conn: sqlite3.Connection) -> None:
    """v9: содержимое списков одним полем target_lists.content; строки-пункты удаляются."""
    if "content" not in _columns(conn, "target_lists"):
        conn.execute("ALTER TABLE target_lists ADD COLUMN content TEXT NOT NULL DEFAULT ''")
    has_items = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'target_list_items'"
    ).fetchone() is not None
    if has_items:
        list_ids = [
            int(row["id"])
            for row in conn.execute("SELECT id FROM target_lists WHERE content = ''")
        ]
        for list_id in list_ids:
            meta = conn.execute(
                "SELECT eol, final_newline FROM target_list_files WHERE list_id = ? LIMIT 1",
                (list_id,),
            ).fetchone()
            eol = str(meta["eol"]) if meta is not None else "lf"
            final_newline = bool(meta["final_newline"]) if meta is not None else True
            rows = conn.execute(
                "SELECT raw_text FROM target_list_items WHERE list_id = ? ORDER BY position",
                (list_id,),
            ).fetchall()
            lines = [str(row["raw_text"]) for row in rows]
            sep = "\r\n" if eol == "crlf" else "\n"
            content = sep.join(lines)
            if lines and final_newline:
                content += sep
            conn.execute(
                "UPDATE target_lists SET content = ? WHERE id = ?",
                (content, list_id),
            )
        conn.execute("DROP INDEX IF EXISTS idx_target_list_items_value")
        conn.execute("DROP INDEX IF EXISTS idx_target_list_items_type")
        conn.execute("DROP TABLE IF EXISTS target_list_items")
    conn.execute(
        "INSERT OR IGNORE INTO schema_meta(version, applied_at, note) VALUES (?, ?, ?)",
        (
            9,
            _now(),
            "v9: list content in target_lists.content; drop per-line target_list_items",
        ),
    )


def _legacy_vpn_prefix() -> Path:
    """Каталог /host (или тестовый префикс) для одноразового импорта v10."""
    raw = (
        os.getenv("VPN_LISTS_PREFIX")
        or os.getenv("VPN_HOST_PREFIX")
        or "/host"
    ).strip()
    return Path(raw.rstrip("/") or "/")


@contextlib.contextmanager
def _legacy_state_lock(prefix: Path) -> Iterator[None]:
    """Не читать state.json, пока vpn-core в старом файловом режиме его пишет."""
    lock_new = prefix / "var/lib/smart-dpi-vpn/vpn/state.json.lock"
    lock_old = prefix / "var/lib/amnezia/vpn/state.json.lock"
    lock_path = lock_new if lock_new.exists() or not lock_old.exists() else lock_old
    handle = None
    fcntl = None
    try:
        try:
            import fcntl as _fcntl
            fcntl = _fcntl
        except ImportError:  # pragma: no cover - Windows dev
            fcntl = None
        if fcntl is None:
            yield
            return
        try:
            handle = open(lock_path, "a+", encoding="utf-8")
        except OSError:
            yield
            return
        deadline = time.monotonic() + 10.0
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    _LOG.warning("v10: state.json.lock занят дольше 10 с — импорт без блокировки")
                    break
                time.sleep(0.05)
        try:
            yield
        finally:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        if handle is not None:
            handle.close()


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _target_row(
    kind: str, value: str, entry: object, now: str,
) -> tuple:
    """Строка vpn_core_targets из элемента legacy state.json."""
    if kind == "hopeless":
        return (kind, value, 0, 0, 0, "", 0, "[]", _as_int(entry), now)
    data = entry if isinstance(entry, dict) else {}
    ips = data.get("ips")
    ips_json = json.dumps(ips if isinstance(ips, list) else [], ensure_ascii=False)
    return (
        kind,
        value,
        _as_int(data.get("ts")),
        _as_int(data.get("oks")),
        _as_int(data.get("last_probe")),
        str(data.get("source") or ""),
        _as_int(data.get("vf")),
        ips_json,
        0,
        now,
    )


def _migrate_v9_to_v10(conn: sqlite3.Connection) -> None:
    """v10: цели/состояние vpn-core и ручные «безнадёжные» в SQLite."""
    now = _now()
    prefix = _legacy_vpn_prefix()
    state_candidates = (
        prefix / "var/lib/smart-dpi-vpn/vpn/state.json",
        prefix / "var/lib/amnezia/vpn/state.json",
    )
    manual_candidates = (
        prefix / "etc/smart-dpi-vpn/hopeless.txt",
        prefix / "etc/amnezia/hopeless.txt",
    )
    state_path = next((p for p in state_candidates if p.is_file()), state_candidates[-1])
    manual_hopeless_path = next(
        (p for p in manual_candidates if p.is_file()), manual_candidates[-1]
    )
    with _legacy_state_lock(prefix):
        state: dict = {}
        if state_path.is_file():
            # Битый/нечитаемый state.json не должен молча терять цели: отменяем
            # миграцию (транзакция откатится, schema останется v9, vpn-core
            # продолжит legacy-fallback), пока файл не починят/не уберут.
            try:
                raw = json.loads(state_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ValueError(
                    f"v10: не удалось прочитать legacy {state_path}: {exc}"
                ) from exc
            if not isinstance(raw, dict):
                raise ValueError(
                    f"v10: legacy {state_path} не объект JSON — миграция отменена"
                )
            state = raw
        for domain, entry in (state.get("learned") or {}).items():
            if isinstance(domain, str) and domain:
                conn.execute(
                    "INSERT OR REPLACE INTO vpn_core_targets"
                    "(kind,value,ts,oks,last_probe,source,vf,ips_json,expires_at,updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?)",
                    _target_row("learned_domain", domain, entry, now),
                )
        for ip, entry in (state.get("learned_ips") or {}).items():
            if isinstance(ip, str) and ip:
                conn.execute(
                    "INSERT OR REPLACE INTO vpn_core_targets"
                    "(kind,value,ts,oks,last_probe,source,vf,ips_json,expires_at,updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?)",
                    _target_row("learned_ip", ip, entry, now),
                )
        for domain, expires in (state.get("hopeless") or {}).items():
            if isinstance(domain, str) and domain:
                conn.execute(
                    "INSERT OR REPLACE INTO vpn_core_targets"
                    "(kind,value,ts,oks,last_probe,source,vf,ips_json,expires_at,updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?)",
                    _target_row("hopeless", domain, expires, now),
                )
        for key, value in state.items():
            if key in ("learned", "learned_ips", "hopeless"):
                continue
            conn.execute(
                "INSERT OR REPLACE INTO vpn_core_runtime(key,value_json,updated_at)"
                " VALUES (?,?,?)",
                (str(key), json.dumps(value, ensure_ascii=False, sort_keys=True), now),
            )
        conn.execute(
            "INSERT OR REPLACE INTO vpn_core_runtime(key,value_json,updated_at)"
            " VALUES ('storage', ?, ?)",
            (json.dumps("sqlite"), now),
        )
        manual_text = ""
        if manual_hopeless_path.is_file():
            try:
                manual_text = manual_hopeless_path.read_text(encoding="utf-8")
            except OSError as exc:
                raise ValueError(
                    f"v10: не удалось прочитать {manual_hopeless_path}: {exc}"
                ) from exc
        if manual_text.strip():
            row = conn.execute(
                "SELECT content FROM vpn_manual_lists WHERE name = 'hopeless'"
            ).fetchone()
            if row is None or not str(row["content"] or "").strip():
                conn.execute(
                    "INSERT OR REPLACE INTO vpn_manual_lists(name,content,updated_at)"
                    " VALUES ('hopeless', ?, ?)",
                    (manual_text, now),
                )
    conn.execute(
        "INSERT OR IGNORE INTO schema_meta(version, applied_at, note) VALUES (?, ?, ?)",
        (
            10,
            now,
            "v10: vpn-core targets/runtime and manual hopeless in SQLite",
        ),
    )


def init_schema(conn: sqlite3.Connection) -> None:
    """Создать схему v10 (идемпотентно) и мигрировать v4..v9."""
    mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    if str(mode or "").lower() != "wal":
        conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA_SQL)
    row = conn.execute(
        "SELECT version FROM schema_meta ORDER BY version DESC LIMIT 1"
    ).fetchone()
    version = int(row["version"]) if row is not None else None
    if version is None:
        now = _now()
        with transaction(conn):
            conn.execute(
                "INSERT INTO schema_meta(version, applied_at, note) VALUES (?, ?, ?)",
                (
                    SCHEMA_VERSION,
                    now,
                    "v10: DB-only storage + list content blobs + DNS/VPN data + vpn-core state",
                ),
            )
            conn.execute(
                "INSERT OR REPLACE INTO vpn_core_runtime(key,value_json,updated_at)"
                " VALUES ('storage', ?, ?)",
                (json.dumps("sqlite"), now),
            )
        return
    if version != SCHEMA_VERSION:
        with transaction(conn):
            if version == 4:
                _migrate_v4_to_v5(conn)
                version = 5
            if version == 5:
                _migrate_v5_to_v6(conn)
                version = 6
            if version == 6:
                _migrate_v6_to_v7(conn)
                version = 7
            if version == 7:
                _migrate_v7_to_v8(conn)
                version = 8
            if version == 8:
                _migrate_v8_to_v9(conn)
                version = 9
            if version == 9:
                _migrate_v9_to_v10(conn)
                version = SCHEMA_VERSION
            if version != SCHEMA_VERSION:
                raise RuntimeError(
                    f"Несовместимая версия схемы: {version} (ожидается {SCHEMA_VERSION})"
                )


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Транзакция с немедленной блокировкой писателя."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")
