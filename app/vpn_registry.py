# ruff: noqa: F401
"""Фасад VPN-реестра.

Реализация разнесена по пакету app/vpn/:
  common      — константы и мелкие helpers;
  storage     — SQLite, legacy-импорт, source contents и materialization;
  models      — id/модели и публичный payload;
  registry    — источники, подписки, prune и refresh;
  activation  — VLESS/AWG активация, failover, синхронизация с Xray;
  scheduler   — ночное обслуживание и фоновое автообновление;
  ping        — пинг VLESS/Hysteria2, GeoIP и скорость.

Модуль сохраняет прежний публичный (и тестовый) интерфейс.
"""
from __future__ import annotations

from app.vpn.activation import (
    _AWG_DROP_KEYS,
    _AWG_HOOK_KEYS,
    _FAILOVER_LOCK,
    _activate_awg,
    _activate_vless_raw,
    _awg_endpoint,
    _awg_runtime_text,
    _fresh_ping,
    _switch_quiesce,
    _switch_resume,
    activate_server,
    add_awg_config,
    deactivate_vpn,
    failover,
    sync_active_from_xray,
    sync_current_link,
    sync_current_subscription,
)
from app.vpn.common import (
    _FILE_SUB_DIR,
    _LOCK,
    _URL_RE,
    _VLESS_RE,
    MISSING_RETENTION_DAYS,
    _as_float,
    _as_int,
    _now,
    _validate_subscription_url,
)
from app.vpn.models import (
    _country_ru,
    _entry_server_id,
    _new_server,
    _public_server,
    _public_source,
    _source_id,
    _vless_host_port,
    payload,
    server_id,
)
from app.vpn.ping import (
    _hy2_probe_target,
    detect_server_country,
    ping_servers,
    set_active_speed,
)
from app.vpn.registry import (
    _best_reserve,
    _subscription_title,
    add_manual_link,
    add_subscription,
    add_uploaded_subscription,
    delete_server,
    detect_source,
    favorite_server,
    mark_active,
    merge_subscription,
    migrate_from_xray,
    prune,
    refresh_subscription,
    remove_source,
    update_source_error,
)
from app.vpn.scheduler import (
    _AUTO_STOP,
    _AUTO_THREAD,
    _init_nightly_state,
    auto_refresh_loop,
    due_sources,
    nightly_due,
    nightly_if_due,
    run_nightly_maintenance,
    start_auto_refresh,
    stop_auto_refresh,
)
from app.vpn.storage import (
    _HOST_VPN_DIR,
    _MIGRATION_KEY,
    _NIGHTLY_MIGRATION_KEY,
    _NIGHTLY_STATE_KEY,
    _SOURCE_CONTENT_MIGRATION_KEY,
    _db_connect,
    _db_now,
    _db_path,
    _deleted_path,
    _ensure_legacy_import,
    _ensure_nightly_import,
    _ensure_source_contents_import,
    _host_vpn_file,
    _legacy_files_mtime_ns,
    _load,
    _load_deleted,
    _mark_registry_migrated,
    _materialize_source_content,
    _nightly_state_path,
    _prefix,
    _put_source_content_row,
    _read_db,
    _read_json,
    _read_legacy_deleted,
    _read_legacy_registry,
    _read_nightly_state,
    _read_source_content,
    _registry_path,
    _retention_days,
    _save,
    _save_deleted,
    _servers_path,
    _set_app_state,
    _source_content_path,
    _sources_path,
    _store_source_content,
    _tunable,
    _unlink_quiet,
    _vless_dir,
    _vless_off_flag,
    _vpn_dir,
    _write_db,
    _write_deleted_db,
    _write_json,
    _write_nightly_state,
    _write_secret_tmp,
    materialize_source_contents,
)
