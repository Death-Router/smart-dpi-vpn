"""Тесты настроек VPN-ядра (app/vpn_settings.py)."""
from __future__ import annotations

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
