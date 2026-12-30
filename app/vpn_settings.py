"""Настройки VPN-ядра: /var/lib/amnezia/vpn/settings.json.

Панель работает в контейнере и видит файл хоста как
/host/var/lib/amnezia/vpn/settings.json (префикс — VPN_SETTINGS_PREFIX).
Пишут/читают его также vpn-core, vpn-policy-ctl, retry-relay.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app import storage
from app.fsutil import atomic_write_bytes

# Сериализует read-modify-write settings.json между потоками панели:
# иначе два параллельных PUT с разными полями затирают изменения друг друга.
_LOCK = threading.Lock()

DEFAULTS: dict = {
    "fail_policy": "closed",
    "dns_mode": "direct",
    # классификация relay (защита от ложных learned/hopeless)
    "relay_learn_n": 2,            # tunnel_ok подряд до learned
    "relay_hopeless_n": 3,         # both_fail подряд до hopeless (при живом туннеле)
    "relay_ok_n": 3,               # direct_ok подряд до возврата из learned
    "relay_direct_retry_interval": 60.0,  # как часто пробовать direct для learned, с
    # таймауты relay, с
    "relay_connect_timeout": 3.0,
    "relay_first_byte_timeout": 6.0,
    "relay_socks_timeout": 5.0,
    "relay_initial_read_timeout": 2.0,
    # VPN-ядро: TTL/лимиты и L4-детектор
    "domain_ttl": 21600,
    "ip_ttl": 3600,
    "hopeless_ttl": 86400,
    "max_targets": 40,
    "l4_enabled": True,
    "l4_cycle_sec": 30,
    "l4_fail_n": 2,
    "l4_bare_fail_n": 5,
    "l4_ok_n": 3,
    "l4_hopeless_n": 3,
    "l4_probe_timeout": 8,
    "skip_suffixes": [
        "googlevideo.com", "ggpht.com", "ytimg.com", "gstatic.com",
        "googleusercontent.com", "googleapis.com", "akamaized.net", "akamai.net",
        "akamaihd.net", "network-lc.ru", "yandex-net.ru",
        "rambler.ru", "ad-tech.ru", "ru",
    ],
    # GeoIP-исключения: авто-learned в этих странах не учим (ISO-коды)
    "skip_countries": ["ru", "by", "kz"],
    "geoip_update_days": 7,
    # реестр серверов / пинги
    "missing_retention_days": 14,
    "default_auto_refresh_hours": 12,
    "ping_timeout": 2.0,
    "ping_interval_min": 5,
    "hy2_ping_timeout": 6.0,
    "nightly_maintenance": True,
    "nightly_hour": 4,
    # VLESS failover / пинги / скорость (xray.py)
    "failover_after": 2,
    "failover_interval": 60.0,
    "failover_tries": 3,
    "failover_cooldown": 120.0,
    "min_speed_mbps": 1.5,
    "xray_ping_interval": 300.0,
    "xray_ping_timeout": 2.0,
    "speed_ttl": 86400,
    # relay advanced
    "buffer_bytes": 16384,
    "log_max_bytes": 2097152,
    # vpn-core advanced (curl-возврат)
    "probe_batch": 5,
    "probe_timeout": 6,
    "probe_returns": False,
    "health_url": "https://www.telegram.org/",
}
VALID: dict[str, set[str]] = {
    "fail_policy": {"closed", "open"},
    "dns_mode": {"direct", "vpn_for_targets"},
}
# key -> (тип, минимум, максимум)
RANGES: dict[str, tuple[type, float, float]] = {
    "relay_learn_n": (int, 1, 5),
    "relay_hopeless_n": (int, 1, 5),
    "relay_ok_n": (int, 1, 10),
    "relay_direct_retry_interval": (float, 10.0, 600.0),
    "relay_connect_timeout": (float, 1.0, 15.0),
    "relay_first_byte_timeout": (float, 1.0, 20.0),
    "relay_socks_timeout": (float, 1.0, 15.0),
    "relay_initial_read_timeout": (float, 0.5, 10.0),
    "domain_ttl": (int, 600, 604800),
    "ip_ttl": (int, 300, 86400),
    "hopeless_ttl": (int, 600, 604800),
    "max_targets": (int, 5, 500),
    "l4_cycle_sec": (int, 10, 300),
    "l4_fail_n": (int, 1, 10),
    "l4_bare_fail_n": (int, 1, 20),
    "l4_ok_n": (int, 1, 10),
    "l4_hopeless_n": (int, 1, 10),
    "l4_probe_timeout": (int, 1, 30),
    "missing_retention_days": (int, 1, 90),
    "default_auto_refresh_hours": (int, 1, 48),
    "ping_timeout": (float, 0.5, 10.0),
    "ping_interval_min": (int, 1, 60),
    "hy2_ping_timeout": (float, 1.0, 20.0),
    "nightly_hour": (int, 0, 23),
    "failover_after": (int, 1, 10),
    "failover_interval": (float, 15.0, 600.0),
    "failover_tries": (int, 1, 10),
    "failover_cooldown": (float, 10.0, 3600.0),
    "min_speed_mbps": (float, 0.0, 100.0),
    "xray_ping_interval": (float, 60.0, 3600.0),
    "xray_ping_timeout": (float, 0.5, 15.0),
    "speed_ttl": (int, 60, 604800),
    "buffer_bytes": (int, 4096, 65536),
    "log_max_bytes": (int, 65536, 20971520),
    "probe_batch": (int, 1, 50),
    "probe_timeout": (int, 1, 30),
    "geoip_update_days": (int, 1, 90),
}
BOOL_KEYS = {"l4_enabled", "probe_returns", "nightly_maintenance"}
TEXT_KEYS = {"health_url"}
LIST_KEYS = {"skip_suffixes", "skip_countries"}


_MIGRATION_KEY = "vpn_settings_db_v1"
_CACHE_KEY: tuple[object, ...] | None = None
_CACHE_DATA: dict = {}


def settings_path() -> Path:
    return storage.host_prefix("VPN_SETTINGS_PREFIX") / "var/lib/amnezia/vpn/settings.json"


def _db_path() -> Path:
    return storage.db_path(
        prefix_env="VPN_SETTINGS_PREFIX",
        explicit_env="VPN_SETTINGS_DB_PATH",
    )


def _db_connect() -> sqlite3.Connection:
    try:
        return storage.connect(_db_path(), tables=("app_state", "vpn_settings"))
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        raise RuntimeError(f"не удалось открыть БД настроек VPN: {exc}") from exc


def _validate_value(key: str, value: Any) -> Any:
    if key in VALID:
        if not isinstance(value, str) or value not in VALID[key]:
            allowed = "|".join(sorted(VALID[key]))
            raise ValueError(f"{key}: допустимо {allowed}, получено {value!r}")
        return value
    if key in BOOL_KEYS:
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)) and value in (0, 1):
            return bool(value)
        if isinstance(value, str) and value.strip().lower() in ("1", "true", "yes", "on", "0", "false", "no", "off"):
            return value.strip().lower() in ("1", "true", "yes", "on")
        raise ValueError(f"{key}: ожидается true/false, получено {value!r}")
    if key in TEXT_KEYS:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{key}: ожидается непустая строка")
        text = value.strip()
        if key == "health_url" and not text.startswith(("http://", "https://")):
            raise ValueError(f"{key}: ожидается http(s):// URL")
        if len(text) > 500:
            raise ValueError(f"{key}: слишком длинное значение")
        return text
    if key in LIST_KEYS:
        if key == "skip_countries":
            items = value if isinstance(value, list) else str(value or "").replace(",", " ").split()
            codes: list[str] = []
            for item in items:
                for part in str(item).replace(",", " ").split():
                    code = part.strip().lower()
                    if not code:
                        continue
                    if len(code) != 2 or not code.isalpha():
                        raise ValueError(f"{key}: ожидаются ISO-коды стран (ru, by, kz), получено {part!r}")
                    if code not in codes:
                        codes.append(code)
            if len(codes) > 50:
                raise ValueError(f"{key}: слишком много стран (макс. 50)")
            return codes
        items = value if isinstance(value, list) else str(value or "").replace(",", "\n").splitlines()
        out: list[str] = []
        for item in items:
            for part in str(item).replace(",", " ").split():
                dom = part.strip().lower().lstrip(".")
                if not dom:
                    continue
                if len(dom) > 200 or not all(c.isalnum() or c in ".-_" for c in dom):
                    raise ValueError(f"{key}: некорректный домен/суффикс {part!r}")
                if dom not in out:
                    out.append(dom)
        if len(out) > 200:
            raise ValueError(f"{key}: слишком много значений (макс. 200)")
        return out
    kind, lo, hi = RANGES[key]
    if isinstance(value, bool):
        raise ValueError(f"{key}: ожидается число {lo:g}..{hi:g}, получено {value!r}")
    try:
        num = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{key}: ожидается число {lo:g}..{hi:g}, получено {value!r}") from None
    if num != num or num < lo or num > hi:
        raise ValueError(f"{key}: допустимо {lo:g}..{hi:g}, получено {value!r}")
    if kind is int:
        if abs(num - round(num)) > 1e-9:
            raise ValueError(f"{key}: ожидается целое число, получено {value!r}")
        return int(round(num))
    return float(num)


def _defaults() -> dict:
    return {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULTS.items()}


def _merge_defaults(overrides: dict) -> dict:
    data = _defaults()
    data.update(overrides)
    return data


def _load_file(p: Path) -> dict:
    data = _defaults()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return data
    if isinstance(raw, dict):
        for key in DEFAULTS:
            if key in raw:
                try:
                    val = _validate_value(key, raw[key])
                    if isinstance(DEFAULTS[key], list):
                        val = list(val)
                    data[key] = val
                except ValueError:
                    pass
    return data


def _write_file(p: Path, data: dict) -> None:
    atomic_write_bytes(
        p,
        (json.dumps(data, ensure_ascii=False, indent=1) + "\n").encode("utf-8"),
        mode=0o600,
    )


def _put_setting(conn: sqlite3.Connection, key: str, value: object) -> None:
    conn.execute(
        "INSERT INTO vpn_settings(key, value_json, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, "
        "updated_at = excluded.updated_at",
        (key, json.dumps(value, ensure_ascii=False), storage.now_iso()),
    )


def _ensure_legacy_import(conn: sqlite3.Connection, *,
                          import_legacy: bool = True) -> None:
    if storage.get_state(conn, _MIGRATION_KEY) is not None:
        return
    if import_legacy:
        raw: object = {}
        try:
            raw = json.loads(settings_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        if isinstance(raw, dict):
            for key in DEFAULTS:
                if key not in raw:
                    continue
                try:
                    val = _validate_value(key, raw[key])
                except ValueError:
                    continue
                if isinstance(DEFAULTS[key], list):
                    val = list(val)
                _put_setting(conn, key, val)
    storage.set_state(conn, _MIGRATION_KEY, "1")


def _read_db_overrides(conn: sqlite3.Connection) -> dict:
    out: dict = {}
    for row in conn.execute("SELECT key, value_json FROM vpn_settings"):
        key = str(row["key"])
        if key not in DEFAULTS:
            continue
        try:
            raw = json.loads(str(row["value_json"]))
        except ValueError:
            continue
        try:
            val = _validate_value(key, raw)
        except ValueError:
            continue
        if isinstance(DEFAULTS[key], list):
            val = list(val)
        out[key] = val
    return out


def _merged_from_db() -> dict:
    conn = _db_connect()
    try:
        _ensure_legacy_import(conn)
        return _merge_defaults(_read_db_overrides(conn))
    finally:
        conn.close()


def _clone(data: dict) -> dict:
    return {k: (list(v) if isinstance(v, list) else v) for k, v in data.items()}


def _cache_key() -> tuple[object, ...]:
    path = _db_path()
    parts: list[object] = [str(path)]
    for suffix in ("", "-wal", "-shm"):
        try:
            stat = Path(str(path) + suffix).stat()
            parts.extend((stat.st_mtime_ns, stat.st_size))
        except OSError:
            parts.extend((0, 0))
    return tuple(parts)


def invalidate_cache() -> None:
    global _CACHE_KEY, _CACHE_DATA
    _CACHE_KEY = None
    _CACHE_DATA = {}


def load_settings(path: str | Path | None = None) -> dict:
    global _CACHE_KEY, _CACHE_DATA
    if path is not None:
        return _load_file(Path(path))
    p = settings_path()
    key = _cache_key()
    if _CACHE_KEY == key and _CACHE_DATA:
        return _clone(_CACHE_DATA)
    try:
        data = _merged_from_db()
    except (OSError, sqlite3.Error, RuntimeError):
        return _load_file(p)
    _CACHE_KEY = _cache_key()
    _CACHE_DATA = _clone(data)
    if not p.is_file():
        try:
            _write_file(p, data)
        except OSError:
            pass
    return _clone(data)


def materialize() -> dict:
    """Записать materialized settings.json из SQLite для host-скриптов."""
    with _LOCK:
        data = _merged_from_db()
        _write_file(settings_path(), data)
        invalidate_cache()
    return data


def load_geo_status() -> dict:
    """Статус GeoIP-базы (пишется vpn-core в geo/status.json)."""
    p = settings_path().parent / "geo" / "status.json"
    data: dict = {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data = raw
    except (OSError, ValueError):
        pass
    settings = load_settings()
    data.setdefault("enabled", bool(settings.get("skip_countries")))
    data.setdefault("codes", list(settings.get("skip_countries") or []))
    data.setdefault("countries", {})
    data.setdefault("total_networks", 0)
    data.setdefault("updated_at", None)
    return data


def validate_updates(updates: dict) -> dict:
    if not isinstance(updates, dict) or not updates:
        raise ValueError("нужно хотя бы одно поле настроек")
    unknown = set(updates) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"неизвестные поля: {', '.join(sorted(unknown))}")
    return {key: _validate_value(key, value) for key, value in updates.items()}


def save_settings(updates: dict, path: str | Path | None = None) -> dict:
    clean = validate_updates(updates)
    if path is not None:
        p = Path(path)
        with _LOCK:
            merged = _load_file(p)
            merged.update(clean)
            _write_file(p, merged)
        return merged
    with _LOCK:
        conn = _db_connect()
        try:
            _ensure_legacy_import(conn)
            conn.execute("BEGIN IMMEDIATE")
            try:
                merged = _merge_defaults(_read_db_overrides(conn))
                merged.update(clean)
                for key in DEFAULTS:
                    _put_setting(conn, key, merged[key])
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        except sqlite3.Error as exc:
            raise RuntimeError(f"не удалось сохранить настройки VPN: {exc}") from exc
        finally:
            conn.close()
        _write_file(settings_path(), merged)
        invalidate_cache()
    return merged


def apply_settings(run_host: Callable[..., Any]) -> dict[str, Any]:
    """Применить настройки на хосте: политика удержания + прогон ядра (DNS/списки)."""
    results: dict = {}
    for name, tool, args in (
        ("policy", "/usr/local/sbin/vpn-policy-ctl.sh", ["apply"]),
        ("core", "/usr/bin/python3", ["/usr/local/sbin/vpn-core.py"]),
    ):
        try:
            proc = run_host(tool, args, timeout=30)
            results[name] = {
                "ok": proc.returncode == 0,
                "detail": ((proc.stderr or "") + (proc.stdout or "")).strip()[-300:],
            }
        except Exception as exc:  # noqa: BLE001 - best-effort для API
            results[name] = {"ok": False, "detail": str(exc)}
    # таймауты/интервал возврата relay читаются при старте — перезапускаем,
    # если сервис активен (в аварийном состоянии не поднимаем его обратно)
    try:
        active = run_host("systemctl", ["is-active", "--quiet", "retry-relay"], timeout=10)
        if active.returncode == 0:
            proc = run_host("systemctl", ["restart", "retry-relay"], timeout=30)
            results["relay"] = {
                "ok": proc.returncode == 0,
                "detail": ((proc.stderr or "") + (proc.stdout or "")).strip()[-300:],
            }
    except Exception as exc:  # noqa: BLE001 - best-effort для API
        results["relay"] = {"ok": False, "detail": str(exc)}
    return results


if __name__ == "__main__":  # отладка: show/set
    import sys

    if len(sys.argv) >= 3 and sys.argv[1] == "set":
        key, _, value = sys.argv[2].partition("=")
        print(json.dumps(save_settings({key: value}), ensure_ascii=False))
    else:
        print(json.dumps(load_settings(), ensure_ascii=False))
