"""Тесты списков VPN-ядра для панели (app/vpn_lists.py)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import vpn_lists as vl  # noqa: E402

NOW = 1_800_000_000


def make_env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VPN_LISTS_PREFIX", str(tmp_path))
    vpn = tmp_path / "var/lib/amnezia/vpn"
    vpn.mkdir(parents=True)
    (tmp_path / "etc/amnezia").mkdir(parents=True)
    state = {
        "learned": {"a.example": {"ts": NOW - 100}, "b.example": {"ts": NOW - 70000}},
        "learned_ips": {"203.0.113.1": {"ts": NOW - 100}},
        "hopeless": {"dead.example": NOW + 3600},
    }
    (vpn / "state.json").write_text(json.dumps(state), encoding="utf-8")
    (vpn / "manual-domains.txt").write_text("Manual.Example\n# комментарий\n", encoding="utf-8")
    (vpn / "manual-ips.txt").write_text("198.51.100.7\n", encoding="utf-8")
    (tmp_path / "etc/amnezia/hopeless.txt").write_text("manual-dead.example\n", encoding="utf-8")
    return vpn


def test_load_lists_counts_ttl_and_manual(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    data = vl.load_lists(now=NOW)
    assert data["counts"] == {"learned": 2, "learned_ips": 1, "hopeless": 1,
                              "manual_domains": 1, "manual_ips": 1}
    by_value = {x["value"]: x for x in data["learned"]}
    assert by_value["a.example"]["ttl_sec"] == 21600
    assert by_value["a.example"]["expires_in"] == 21500
    assert by_value["b.example"]["expires_in"] == 0
    assert data["learned_ips"][0]["ttl_sec"] == 3600
    assert data["hopeless"][0] == {"value": "dead.example", "expires_in": 3600}
    assert data["manual_domains"] == ["Manual.Example"]
    assert data["manual_ips"] == ["198.51.100.7"]
    assert data["manual_hopeless"] == ["manual-dead.example"]
    assert data["ttl"] == {"domain": 21600, "ip": 3600, "hopeless": 86400}


def test_remove_and_clear(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    res = vl.remove_entry("learned", "a.example")
    assert res["removed"] is True
    assert vl.load_lists(now=NOW)["counts"]["learned"] == 1
    assert vl.remove_entry("learned", "a.example")["removed"] is False
    res = vl.remove_entry("hopeless", "dead.example")
    assert res["removed"] is True
    assert vl.load_lists(now=NOW)["counts"]["hopeless"] == 0
    vl.remove_entry("learned_ips", "203.0.113.1")
    assert vl.load_lists(now=NOW)["counts"]["learned_ips"] == 0
    res = vl.clear_list("learned")
    assert res["cleared"] == 1
    assert vl.load_lists(now=NOW)["counts"]["learned"] == 0
    with pytest.raises(ValueError):
        vl.remove_entry("bogus", "x")
    with pytest.raises(ValueError):
        vl.clear_list("bogus")
    with pytest.raises(ValueError):
        vl.remove_entry("learned", "  ")


def test_save_manual_validates_and_normalizes(tmp_path, monkeypatch):
    vpn = make_env(tmp_path, monkeypatch)
    res = vl.save_manual("Example.COM.\n# comment\nsub.example.org\n\n", "198.51.100.9\n2001:db8::1\n")
    assert res["manual_domains"] == ["example.com", "sub.example.org"]
    assert res["manual_ips"] == ["198.51.100.9", "2001:db8::1"]
    data = vl.load_lists(now=NOW)
    assert data["manual_domains"] == ["example.com", "sub.example.org"]
    assert data["manual_ips"] == ["198.51.100.9", "2001:db8::1"]
    with pytest.raises(ValueError):
        vl.save_manual("not a domain!", "")
    with pytest.raises(ValueError):
        vl.save_manual("", "999.1.1.1")
    # при ошибке прежние файлы не тронуты
    assert "example.com" in (vpn / "manual-domains.txt").read_text(encoding="utf-8")


def test_apply_core_runs_host_command():
    calls = []

    class Proc:
        returncode = 0
        stdout = "ok"
        stderr = ""

    def run_host(tool, args, timeout=None):
        calls.append((tool, list(args)))
        return Proc()

    res = vl.apply_core(run_host)
    assert res["ok"] is True
    assert calls == [("/usr/bin/python3", ["/usr/local/sbin/vpn-core.py"])]


def test_apply_core_best_effort_on_error():
    def run_host(tool, args, timeout=None):
        raise RuntimeError("mock")

    res = vl.apply_core(run_host)
    assert res["ok"] is False and "mock" in res["detail"]
