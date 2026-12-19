"""Настройки VPN-ядра: /var/lib/amnezia/vpn/settings.json.

Панель работает в контейнере и видит файл хоста как
/host/var/lib/amnezia/vpn/settings.json (префикс — VPN_SETTINGS_PREFIX).
Пишут/читают его также vpn-core, vpn-policy-ctl, retry-relay.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULTS: dict = {"fail_policy": "closed", "dns_mode": "direct"}
VALID: dict[str, set[str]] = {
    "fail_policy": {"closed", "open"},
    "dns_mode": {"direct", "vpn_for_targets"},
}


def settings_path() -> Path:
    prefix = (os.getenv("VPN_SETTINGS_PREFIX") or "/host").rstrip("/")
    return Path(prefix) / "var/lib/amnezia/vpn/settings.json"


def _validate_value(key: str, value) -> str:
    if not isinstance(value, str) or value not in VALID[key]:
        allowed = "|".join(sorted(VALID[key]))
        raise ValueError(f"{key}: допустимо {allowed}, получено {value!r}")
    return value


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
        raise ValueError("нужно хотя бы одно поле: fail_policy, dns_mode")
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
    return results


if __name__ == "__main__":  # отладка: show/set
    import sys

    if len(sys.argv) >= 3 and sys.argv[1] == "set":
        key, _, value = sys.argv[2].partition("=")
        print(json.dumps(save_settings({key: value}), ensure_ascii=False))
    else:
        print(json.dumps(load_settings(), ensure_ascii=False))
