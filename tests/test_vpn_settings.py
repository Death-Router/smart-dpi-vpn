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
    assert vs.load_settings(p) == {"fail_policy": "closed", "dns_mode": "direct"}


def test_save_validate_and_partial(tmp_path):
    p = tmp_path / "settings.json"
    saved = vs.save_settings({"fail_policy": "open"}, p)
    assert saved == {"fail_policy": "open", "dns_mode": "direct"}
    saved = vs.save_settings({"dns_mode": "vpn_for_targets"}, p)
    assert saved == {"fail_policy": "open", "dns_mode": "vpn_for_targets"}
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
    assert vs.load_settings(p) == {"fail_policy": "closed", "dns_mode": "direct"}
    p.write_text('{"fail_policy":"bogus","dns_mode":"direct"}', encoding="utf-8")
    assert vs.load_settings(p) == {"fail_policy": "closed", "dns_mode": "direct"}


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
