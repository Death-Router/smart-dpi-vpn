"""Фасад миграции/хранения пресетов и стратегий zapret2 в SQLite (схема v9).

Реализация разнесена по модулям:
  db_migrate_parse       — разбор директив, Lua-каталог, хэшируемые компоненты;
  db_migrate_lists       — парсинг/хранение списков;
  db_migrate_render      — рендер NFQWS2_OPT из working-набора/пресета;
  db_migrate_materialize — материализация ассетов и проверки целостности;
  db_migrate_store       — запись working-набора и пресетов.

Публичные и приватные имена реэкспортируются для совместимости импортов.
"""
from __future__ import annotations

# ruff: noqa: F401
import os  # noqa: F401  (тесты патчат db_migrate.os.chmod)

from app.db_migrate_lists import (
    _classify_list_item,
    _parse_list_file,
    _render_list_rows,
    _split_list_lines,
    _store_parsed_list,
    _validate_rel,
)
from app.db_migrate_materialize import (
    _activate_generation,
    _cleanup_generations,
    _next_generation_id,
    _write_asset_file,
    materialize_working,
    verify_asset_refs,
    verify_database,
    verify_list_content,
)
from app.db_migrate_parse import (
    ASSET_PATH_RE,
    BLOB_KINDS,
    FILTER_OPTIONS,
    GENERATION_RE,
    LIST_IP_TYPES,
    NOW,
    TARGET_OPTIONS,
    MigrationError,
    _canonical_plain,
    _canonical_skeleton,
    _canonicalize_nfqws2_opt,
    _lastrowid,
    _LuaCatalog,
    _parse_simple_lines,
    _parse_skeleton_lines,
    _secure_db_files,
    _split_profile_lines,
    _store_plain_component,
    _store_skeleton,
    _store_strategy,
    format_lua_call,
    parse_directive_line,
    serialize_directive,
    sha256_text,
    split_lua_call,
)
from app.db_migrate_render import (
    _collect_working_asset_refs,
    _data_root_stored,
    _load_simple_directives,
    _load_skeleton_directives,
    _load_strategy_lines,
    _render_global_lines,
    _replace_asset_root,
    render_full_config,
    render_preset,
    render_working_nfqws2,
)
from app.db_migrate_store import (
    _store_working_set,
    ensure_preset_set,
    store_preset_record,
    store_working_set_from_lines,
)
