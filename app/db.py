"""SQLite-хранилище справочников, стратегий и пресетов zapret2 (draft).

На этапе миграции БД ещё не используется панелью в работе: модуль содержит
схему v1, подключение и транзакционный помощник для скрипта переноса.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 1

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

CREATE TABLE IF NOT EXISTS asset_files (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('lua', 'bin', 'lists')),
    rel TEXT NOT NULL,
    fs_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (kind, rel)
);

CREATE TABLE IF NOT EXISTS strategies (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    description TEXT,
    body_hash TEXT NOT NULL,
    strategy_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS strategy_directives (
    strategy_id INTEGER NOT NULL REFERENCES strategies(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    option_id INTEGER NOT NULL REFERENCES nfqws2_options(id),
    value_text TEXT,
    lua_function_id INTEGER REFERENCES lua_desync_functions(id),
    lua_function_name TEXT,
    PRIMARY KEY (strategy_id, position)
);

CREATE TABLE IF NOT EXISTS strategy_lua_params (
    strategy_id INTEGER NOT NULL,
    directive_position INTEGER NOT NULL,
    param_position INTEGER NOT NULL,
    lua_param_id INTEGER REFERENCES lua_desync_params(id),
    param_name TEXT NOT NULL,
    value_text TEXT,
    PRIMARY KEY (strategy_id, directive_position, param_position),
    FOREIGN KEY (strategy_id, directive_position)
        REFERENCES strategy_directives(strategy_id, position) ON DELETE CASCADE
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
    content_hash TEXT NOT NULL,
    source_hash TEXT,
    source_path TEXT,
    origin_modified TEXT,
    origin_builtin TEXT,
    ports_tcp TEXT,
    ports_udp TEXT,
    imported_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    UNIQUE (set_id, name)
);

CREATE TABLE IF NOT EXISTS preset_globals (
    preset_id INTEGER NOT NULL REFERENCES presets(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    option_id INTEGER NOT NULL REFERENCES nfqws2_options(id),
    value_text TEXT,
    PRIMARY KEY (preset_id, position)
);

CREATE TABLE IF NOT EXISTS preset_strategies (
    preset_id INTEGER NOT NULL REFERENCES presets(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    strategy_id INTEGER NOT NULL REFERENCES strategies(id) ON DELETE RESTRICT,
    PRIMARY KEY (preset_id, position)
);

CREATE TABLE IF NOT EXISTS preset_assets (
    preset_id INTEGER NOT NULL REFERENCES presets(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    rel TEXT NOT NULL,
    asset_file_id INTEGER NOT NULL REFERENCES asset_files(id),
    PRIMARY KEY (preset_id, kind, rel)
);

CREATE TABLE IF NOT EXISTS working_globals (
    position INTEGER PRIMARY KEY,
    option_id INTEGER NOT NULL REFERENCES nfqws2_options(id),
    value_text TEXT
);

CREATE TABLE IF NOT EXISTS working_strategies (
    position INTEGER PRIMARY KEY,
    strategy_id INTEGER NOT NULL REFERENCES strategies(id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_strategies_body_hash ON strategies(body_hash);
CREATE INDEX IF NOT EXISTS idx_presets_content_hash ON presets(content_hash);
CREATE INDEX IF NOT EXISTS idx_preset_strategies_strategy ON preset_strategies(strategy_id);
CREATE INDEX IF NOT EXISTS idx_strategy_directives_option ON strategy_directives(option_id);
CREATE INDEX IF NOT EXISTS idx_strategy_lua_params_param ON strategy_lua_params(lua_param_id);
CREATE INDEX IF NOT EXISTS idx_asset_files_sha256 ON asset_files(sha256);
CREATE INDEX IF NOT EXISTS idx_preset_assets_asset ON preset_assets(asset_file_id);
CREATE INDEX IF NOT EXISTS idx_nfqws2_options_scope ON nfqws2_options(scope);
"""


def connect(path: str | Path) -> sqlite3.Connection:
    """Открыть SQLite-файл с нужными PRAGMA."""
    db_path = Path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    """Создать схему v1 (идемпотентно)."""
    conn.executescript(SCHEMA_SQL)
    row = conn.execute(
        "SELECT version FROM schema_meta ORDER BY version DESC LIMIT 1"
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO schema_meta(version, applied_at, note) VALUES (?, ?, ?)",
            (SCHEMA_VERSION, _now(), "initial schema: references, strategies, presets"),
        )
    elif int(row["version"]) != SCHEMA_VERSION:
        raise RuntimeError(
            f"Несовместимая версия схемы: {row['version']} (ожидается {SCHEMA_VERSION})"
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
