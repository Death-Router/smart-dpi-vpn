"""Настройки VPN-ядра: /var/lib/amnezia/vpn/settings.json.

Панель работает в контейнере и видит файл хоста как
/host/var/lib/amnezia/vpn/settings.json (префикс — VPN_SETTINGS_PREFIX).
Пишут/читают его также vpn-core, vpn-policy-ctl, retry-relay.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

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
}


def settings_path() -> Path:
    prefix = (os.getenv("VPN_SETTINGS_PREFIX") or "/host").rstrip("/")
    return Path(prefix) / "var/lib/amnezia/vpn/settings.json"


def _validate_value(key: str, value):
    if key in VALID:
        if not isinstance(value, str) or value not in VALID[key]:
            allowed = "|".join(sorted(VALID[key]))
            raise ValueError(f"{key}: допустимо {allowed}, получено {value!r}")
        return value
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


def load_settings(path: str | Path | None = None) -> dict:
    p = Path(path) if path else settings_path()
    data = dict(DEFAULTS)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return data
    if isinstance(raw, dict):
        for key in DEFAULTS:
            if key in raw:
                try:
                    data[key] = _validate_value(key, raw[key])
                except ValueError:
                    pass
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
    p = Path(path) if path else settings_path()
    merged = load_settings(p)
    merged.update(clean)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return merged


def apply_settings(run_host) -> dict:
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
