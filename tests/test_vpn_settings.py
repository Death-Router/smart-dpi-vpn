"""Тесты настроек VPN-ядра (app/vpn_settings.py)."""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import vpn_settings as vs  # noqa: E402


def test_defaults_when_missing(tmp_path):
    p = tmp_path / "settings.json"
    d = vs.load_settings(p)
    assert d["fail_policy"] == "closed" and d["dns_mode"] == "direct"
    assert d["relay_learn_n"] == 2 and d["relay_hopeless_n"] == 3 and d["relay_ok_n"] == 3
    assert d["relay_connect_timeout"] == 3.0 and d["relay_first_byte_timeout"] == 6.0
    assert d["relay_socks_timeout"] == 5.0 and d["relay_initial_read_timeout"] == 2.0
    assert d["relay_direct_retry_interval"] == 60.0


def test_save_validate_and_partial(tmp_path):
    p = tmp_path / "settings.json"
    saved = vs.save_settings({"fail_policy": "open"}, p)
    assert saved["fail_policy"] == "open" and saved["dns_mode"] == "direct"
    assert saved["relay_learn_n"] == 2
    saved = vs.save_settings({"dns_mode": "vpn_for_targets"}, p)
    assert saved["fail_policy"] == "open" and saved["dns_mode"] == "vpn_for_targets"
    assert vs.load_settings(p) == saved


def test_invalid_values_rejected(tmp_path):
    p = tmp_path / "settings.json"
    with pytest.raises(ValueError):
        vs.save_settings({"fail_policy": "maybe"}, p)
    with pytest.raises(ValueError):
        vs.save_settings({"dns_mode": "doh"}, p)
    with pytest.raises(ValueError):
        vs.save_settings({"unknown": "x"}, p)
    with pytest.raises(ValueError):
        vs.save_settings({}, p)
    assert not p.exists()


def test_load_ignores_corrupt_and_bad_values(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text("{not json", encoding="utf-8")
    assert vs.load_settings(p)["fail_policy"] == "closed"
    p.write_text('{"fail_policy":"bogus","dns_mode":"direct"}', encoding="utf-8")
    assert vs.load_settings(p)["fail_policy"] == "closed"


def test_apply_settings_runs_policy_and_core():
    calls = []

    class Proc:
        returncode = 0
        stdout = ""
        stderr = ""

    def run_host(tool, args, timeout=None):
        calls.append((tool, list(args)))
        return Proc()

    res = vs.apply_settings(run_host)
    assert res["policy"]["ok"] and res["core"]["ok"]
    assert (calls[0][0], calls[0][1]) == ("/usr/local/sbin/vpn-policy-ctl.sh", ["apply"])
    assert calls[1][0] == "/usr/bin/python3"
    assert calls[1][1] == ["/usr/local/sbin/vpn-core.py"]


def test_apply_settings_best_effort_on_error():
    def run_host(tool, args, timeout=None):
        raise RuntimeError("mock-режим")

    res = vs.apply_settings(run_host)
    assert res["policy"]["ok"] is False and res["core"]["ok"] is False
    assert "mock" in res["policy"]["detail"]


def test_numeric_settings_validated_and_partial(tmp_path):
    p = tmp_path / "settings.json"
    saved = vs.save_settings({
        "relay_learn_n": 3, "relay_hopeless_n": 4, "relay_ok_n": 5,
        "relay_direct_retry_interval": 90,
        "relay_connect_timeout": 2.5, "relay_first_byte_timeout": 7,
        "relay_socks_timeout": 4.5, "relay_initial_read_timeout": 1.5,
    }, p)
    assert saved["relay_learn_n"] == 3 and isinstance(saved["relay_learn_n"], int)
    assert saved["relay_hopeless_n"] == 4 and saved["relay_ok_n"] == 5
    assert saved["relay_direct_retry_interval"] == 90.0
    assert saved["relay_connect_timeout"] == 2.5 and saved["relay_initial_read_timeout"] == 1.5
    loaded = vs.load_settings(p)
    assert loaded["relay_learn_n"] == 3 and loaded["relay_first_byte_timeout"] == 7.0
    # частичное обновление не сбрасывает остальные
    saved = vs.save_settings({"relay_learn_n": 2}, p)
    assert saved["relay_hopeless_n"] == 4 and saved["relay_connect_timeout"] == 2.5
    for bad in ({"relay_learn_n": 0}, {"relay_learn_n": 6}, {"relay_learn_n": 2.5},
                {"relay_hopeless_n": 99}, {"relay_connect_timeout": 0.1},
                {"relay_first_byte_timeout": "abc"}, {"relay_ok_n": True},
                {"relay_socks_timeout": 100}):
        with pytest.raises(ValueError):
            vs.save_settings(bad, p)


def test_extended_settings_defaults_validation(tmp_path):
    p = tmp_path / "settings.json"
    d = vs.load_settings(p)
    assert d["domain_ttl"] == 21600 and d["ip_ttl"] == 3600 and d["hopeless_ttl"] == 86400
    assert d["max_targets"] == 40 and d["l4_enabled"] is True and d["l4_cycle_sec"] == 30
    assert d["l4_fail_n"] == 2 and d["l4_bare_fail_n"] == 5 and d["l4_ok_n"] == 3
    assert d["l4_hopeless_n"] == 3 and d["l4_probe_timeout"] == 8
    assert "googlevideo.com" in d["skip_suffixes"]
    assert "rambler.ru" in d["skip_suffixes"] and "ad-tech.ru" in d["skip_suffixes"]
    assert d["missing_retention_days"] == 14 and d["default_auto_refresh_hours"] == 12
    assert d["ping_timeout"] == 2.0 and d["ping_interval_min"] == 5
    assert d["hy2_ping_timeout"] == 6.0
    assert d["nightly_maintenance"] is True and d["nightly_hour"] == 4
    assert d["failover_after"] == 2 and d["failover_interval"] == 60.0
    assert d["failover_tries"] == 3 and d["failover_cooldown"] == 120.0
    assert d["min_speed_mbps"] == 1.5 and d["xray_ping_interval"] == 300.0
    assert d["xray_ping_timeout"] == 2.0 and d["speed_ttl"] == 86400
    assert d["buffer_bytes"] == 16384 and d["log_max_bytes"] == 2097152
    assert d["probe_batch"] == 5 and d["probe_timeout"] == 6
    assert d["probe_returns"] is False and d["health_url"] == "https://www.telegram.org/"
    saved = vs.save_settings({
        "domain_ttl": 3600, "ip_ttl": 600, "hopeless_ttl": 7200, "max_targets": 80,
        "l4_enabled": False, "l4_cycle_sec": 60, "l4_fail_n": 3, "l4_bare_fail_n": 7,
        "l4_ok_n": 4, "l4_hopeless_n": 5, "l4_probe_timeout": 12,
        "skip_suffixes": ["Ozon.ru", "wildberries.ru", "ozon.ru"],
        "missing_retention_days": 30, "default_auto_refresh_hours": 6,
        "ping_timeout": 3.5, "ping_interval_min": 10,
        "hy2_ping_timeout": 8, "nightly_maintenance": False, "nightly_hour": 2,
        "failover_after": 4, "failover_interval": 90, "failover_tries": 5,
        "failover_cooldown": 300, "min_speed_mbps": 5, "xray_ping_interval": 120,
        "xray_ping_timeout": 4, "speed_ttl": 3600, "buffer_bytes": 32768,
        "log_max_bytes": 1048576, "probe_batch": 10, "probe_timeout": 9,
        "probe_returns": True, "health_url": "https://example.com/",
    }, p)
    assert saved["domain_ttl"] == 3600 and saved["l4_enabled"] is False
    assert saved["l4_cycle_sec"] == 60 and saved["max_targets"] == 80
    assert saved["skip_suffixes"] == ["ozon.ru", "wildberries.ru"]
    assert saved["missing_retention_days"] == 30 and saved["default_auto_refresh_hours"] == 6
    assert saved["hy2_ping_timeout"] == 8.0 and saved["nightly_maintenance"] is False
    assert saved["nightly_hour"] == 2
    assert saved["buffer_bytes"] == 32768 and saved["probe_returns"] is True
    assert saved["health_url"] == "https://example.com/"
    for bad in ({"domain_ttl": 1}, {"ip_ttl": 999999}, {"l4_enabled": "x"},
                {"health_url": "ftp://x"}, {"skip_suffixes": ["bad dom!"]},
                {"buffer_bytes": 1}, {"failover_after": 0}, {"missing_retention_days": 999},
                {"probe_returns": "maybe"}, {"max_targets": 2},
                {"hy2_ping_timeout": 0.5}, {"nightly_hour": 24},
                {"nightly_maintenance": "maybe"}):
        with pytest.raises(ValueError):
            vs.save_settings(bad, p)


def test_settings_db_mode_migrates_persists_and_materializes(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_SETTINGS_PREFIX", str(tmp_path))
    p = tmp_path / "var/lib/amnezia/vpn/settings.json"
    p.parent.mkdir(parents=True)
    p.write_text(
        json.dumps({"fail_policy": "open", "dns_mode": "vpn_for_targets"}),
        encoding="utf-8",
    )
    loaded = vs.load_settings()
    assert loaded["fail_policy"] == "open"
    assert loaded["dns_mode"] == "vpn_for_targets"
    saved = vs.save_settings({"relay_learn_n": 3})
    assert saved["relay_learn_n"] == 3 and saved["fail_policy"] == "open"
    db = tmp_path / "var/lib/zapret2/zapret2.sqlite3"
    conn = sqlite3.connect(db)
    try:
        rows = dict(conn.execute("SELECT key, value_json FROM vpn_settings"))
        assert json.loads(rows["relay_learn_n"]) == 3
        assert json.loads(rows["fail_policy"]) == "open"
        assert conn.execute(
            "SELECT value FROM app_state WHERE key='vpn_settings_db_v1'"
        ).fetchone()[0] == "1"
    finally:
        conn.close()
    p.unlink()
    assert vs.load_settings()["relay_learn_n"] == 3
    assert p.is_file()
    p.unlink()
    vs.materialize()
    assert json.loads(p.read_text(encoding="utf-8"))["relay_learn_n"] == 3
    if os.name == "posix":
        assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_settings_db_cache_reused_and_invalidated(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_SETTINGS_PREFIX", str(tmp_path))
    calls: list[int] = []
    real = vs._merged_from_db

    def counting() -> dict:
        calls.append(1)
        return real()

    monkeypatch.setattr(vs, "_merged_from_db", counting)
    vs.invalidate_cache()
    assert vs.load_settings()["fail_policy"] == "closed"
    assert vs.load_settings()["fail_policy"] == "closed"
    assert len(calls) == 1
    vs.save_settings({"fail_policy": "open"})
    assert vs.load_settings()["fail_policy"] == "open"
    assert len(calls) == 2
    vs.invalidate_cache()


def test_geoip_settings_defaults_and_validation(tmp_path):
    p = tmp_path / "settings.json"
    d = vs.load_settings(p)
    assert d["skip_countries"] == ["ru", "by", "kz"]
    assert "ru" in d["skip_suffixes"]
    assert d["geoip_update_days"] == 7
    saved = vs.save_settings({"skip_countries": ["RU", " by ", "kz", "ru"], "geoip_update_days": 14}, p)
    assert saved["skip_countries"] == ["ru", "by", "kz"] and saved["geoip_update_days"] == 14
    saved = vs.save_settings({"skip_countries": []}, p)
    assert saved["skip_countries"] == []  # GeoIP-исключения выключены
    for bad in ({"skip_countries": ["russia"]}, {"skip_countries": ["r1"]},
                {"skip_countries": "ru, invalid"}, {"geoip_update_days": 0},
                {"geoip_update_days": 100}):
        with pytest.raises(ValueError):
            vs.save_settings(bad, p)
