"""Тесты списков VPN-ядра для панели (app/vpn_lists.py)."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

try:  # POSIX flock (Linux CI); на Windows dev-тестах его нет
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import vpn_lists as vl  # noqa: E402

NOW = 1_800_000_000


def make_env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VPN_LISTS_PREFIX", str(tmp_path))
    vpn = tmp_path / "var/lib/smart-dpi-vpn/vpn"
    vpn.mkdir(parents=True)
    (tmp_path / "etc/smart-dpi-vpn").mkdir(parents=True)
    conn = vl._db_connect()
    try:
        rows = [
            ("learned_domain", "a.example", NOW - 100, 0, "[]"),
            ("learned_domain", "b.example", NOW - 70000, 0, "[]"),
            ("learned_ip", "203.0.113.1", NOW - 100, 0, "[]"),
            ("hopeless", "dead.example", 0, NOW + 3600, "[]"),
        ]
        for kind, value, ts, expires, ips in rows:
            conn.execute(
                "INSERT INTO vpn_core_targets"
                "(kind,value,ts,oks,last_probe,source,vf,ips_json,expires_at,updated_at)"
                " VALUES (?,?,?,0,0,'',0,?,?,?)",
                (kind, value, ts, ips, expires, "2026-01-01T00:00:00+00:00"),
            )
        vl._put_list_row(conn, "domains", "Manual.Example\n# комментарий\n")
        vl._put_list_row(conn, "ips", "198.51.100.7\n")
        vl._put_list_row(conn, "hopeless", "# comment\nmanual-dead.example\n")
    finally:
        conn.close()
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


def test_manual_hopeless_roundtrip_and_db_source(tmp_path, monkeypatch):
    make_env(tmp_path, monkeypatch)
    # legacy /etc/smart-dpi-vpn/hopeless.txt больше не источник истины
    (tmp_path / "etc/smart-dpi-vpn/hopeless.txt").write_text("legacy.example\n", encoding="utf-8")
    (tmp_path / "var/lib/smart-dpi-vpn/vpn/state.json").write_text(
        json.dumps({"hopeless": {"old.example": 9999999999}}), encoding="utf-8"
    )
    data = vl.load_lists(now=NOW)
    assert data["manual_hopeless"] == ["manual-dead.example"]
    assert [x["value"] for x in data["hopeless"]] == ["dead.example"]
    assert vl.load_manual_hopeless()["text"].startswith("# comment")
    res = vl.save_manual_hopeless("# ручной\nManual-Dead.Example\n")
    assert res["ok"] is True and res["manual_hopeless"] == ["Manual-Dead.Example"]
    assert vl.load_lists(now=NOW)["manual_hopeless"] == ["Manual-Dead.Example"]
    file = tmp_path / "var/lib/smart-dpi-vpn/vpn/manual-hopeless.txt"
    assert "Manual-Dead.Example" in file.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="некорректный домен"):
        vl.save_manual_hopeless("not a domain!\n")
    with pytest.raises(ValueError, match="слишком длинный"):
        vl.save_manual_hopeless("a" * (vl.MAX_MANUAL_HOPELESS_BYTES + 1))
    # ошибка валидации не меняет БД и файл
    assert "Manual-Dead.Example" in vl.load_manual_hopeless()["text"]
    assert "Manual-Dead.Example" in file.read_text(encoding="utf-8")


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


def test_manual_lists_db_materializes_and_survives_file_loss(tmp_path, monkeypatch):
    vpn = make_env(tmp_path, monkeypatch)
    data = vl.load_lists(now=NOW)
    assert data["manual_domains"] == ["Manual.Example"]
    db = tmp_path / "var/lib/zapret2/zapret2.sqlite3"
    conn = sqlite3.connect(db)
    try:
        rows = dict(conn.execute("SELECT name, content FROM vpn_manual_lists"))
        assert "Manual.Example" in rows["domains"]
        assert "198.51.100.7" in rows["ips"]
    finally:
        conn.close()
    vl.save_manual("example.com\nsub.example.org\n", "198.51.100.9\n")
    assert vl.load_lists(now=NOW)["manual_domains"] == ["example.com", "sub.example.org"]
    (vpn / "manual-domains.txt").unlink()
    (vpn / "manual-ips.txt").unlink()
    (vpn / "manual-hopeless.txt").unlink()
    assert vl.load_lists(now=NOW)["manual_ips"] == ["198.51.100.9"]
    res = vl.materialize()
    assert res["manual_domains"] == ["example.com", "sub.example.org"]
    assert res["manual_ips"] == ["198.51.100.9"]
    assert res["manual_hopeless"] == ["manual-dead.example"]
    assert "sub.example.org" in (vpn / "manual-domains.txt").read_text(encoding="utf-8")
    assert "198.51.100.9" in (vpn / "manual-ips.txt").read_text(encoding="utf-8")
    assert "manual-dead.example" in (vpn / "manual-hopeless.txt").read_text(encoding="utf-8")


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


@pytest.mark.skipif(fcntl is None, reason="flock только POSIX")
def test_remove_waits_for_external_state_lock(tmp_path, monkeypatch):
    """Панель не должна затирать state, пока его держит другой процесс (vpn-core)."""
    vpn = make_env(tmp_path, monkeypatch)
    lock = vpn / "state.json.lock"
    holder_code = (
        "import fcntl, sys, time\n"
        "handle = open(sys.argv[1], 'a+')\n"
        "fcntl.flock(handle.fileno(), fcntl.LOCK_EX)\n"
        "print('locked', flush=True)\n"
        "time.sleep(1.5)\n"
    )
    holder = subprocess.Popen([sys.executable, "-c", holder_code, str(lock)],
                              stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "locked"
        started = time.monotonic()
        res = vl.remove_entry("learned", "a.example")
        elapsed = time.monotonic() - started
        assert res["removed"] is True
        assert elapsed >= 1.0  # ждали освобождения flock
    finally:
        holder.communicate(timeout=10)
    assert vl.load_lists(now=NOW)["counts"]["learned"] == 1
