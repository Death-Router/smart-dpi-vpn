"""Покрытие второго раунда: split, vpn_settings, backups, updates, registry, upgrades."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import tarfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import backups as backups_mod
from app import main
from app import split as split_mod
from app import upgrades as upg
from app import vpn_registry as vr
from app import vpn_settings as vs


def completed(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def auth_header() -> dict:
    import base64
    token = base64.b64encode(b"admin:test-password-123").decode()
    return {"Authorization": f"Basic {token}"}


# --- split -----------------------------------------------------------------

def _split_settings(tmp_path: Path) -> tuple[split_mod.Settings, Path]:
    host = tmp_path / "host"
    for sub in ("etc/amnezia", "var/lib/amnezia", "sys/class/net",
                "run/amnezia-smart/routed", "run/amnezia-smart/hopeless", "run/amnezia-smart/cand"):
        (host / sub).mkdir(parents=True, exist_ok=True)
    smart = host / "run/amnezia-smart"
    (smart / "routed" / "site.example").write_text("x")
    (smart / "routed" / "raw.bare").write_text("x")
    (smart / "routed" / "skip.ips").write_text("x")
    (smart / "routed" / "skip.chk").write_text("x")
    (smart / "hopeless" / "bad.example").write_text("x")
    (smart / "cand" / "c1").write_text("x")
    (host / "sys/class/net/awg0").mkdir(parents=True)
    (host / "var/lib/amnezia/endpoint").write_text("198.51.100.7\n")
    settings = split_mod.Settings(
        hopeless_path=host / "etc/amnezia/hopeless.txt",
        state_dir=host / "var/lib/amnezia",
        sysfs_dir=host / "sys/class/net",
        smart_dir=smart,
        install_sh="/bin/true",
        iface="awg0",
        check_timeout=10.0,
    )
    return settings, host


def test_split_monitor_status_logs_health_actions(tmp_path):
    settings, host = _split_settings(tmp_path)

    def host_run(tool, args, timeout=None):
        if tool == "awg" and args[-1] == "latest-handshakes":
            return completed("peer\t0\n")
        if tool == "awg" and args[-1] == "transfer":
            return completed("peer\t100\t200\n")
        if tool == "curl":
            return completed("204")
        if tool == "bash" and args[1:] == ["check"]:
            return completed("\x1b[1;32mPASS\x1b[0m one\nFAIL two\nPASS three\n")
        if tool == "bash":
            return completed("строка1\n\x1b[32mготово\x1b[0m\n")
        if tool == "journalctl":
            return completed("Dec 10 09:41:57 host smart-vpn[344266]: сообщение\n")
        return completed("")

    mon = split_mod.SplitMonitor(host_run, settings)
    tunnel = mon._tunnel_info()
    assert tunnel["handshake_age"] is None and tunnel["transfer"] == [100, 200]
    assert tunnel["up"] is True and tunnel["endpoint"] == "198.51.100.7"
    tspu = mon._tspu()
    assert tspu["routed"] == [
        {"name": "raw", "bare": True}, {"name": "site.example", "bare": False}]
    assert tspu["hopeless_auto"] == ["bad.example"] and tspu["candidates"] == 1
    res = mon.check()
    assert res["passed"] == 2 and res["failed"] == 1
    logs = mon.logs("tspu", 10)
    assert logs["lines"][0].endswith("сообщение")
    assert mon.health()["code"] == 204
    assert mon.restart_tunnel()["ok"] is True
    assert mon.service_action("stop")["message"] == "готово"
    assert mon.status()["tunnel"]["iface"] == "awg0"

    # _read_int: отсутствует / не число / число
    assert mon._read_int(host / "nope") is None
    bad = host / "bad-int"
    bad.write_text("abc", encoding="utf-8")
    assert mon._read_int(bad) is None
    good = host / "good-int"
    good.write_text("42", encoding="utf-8")
    assert mon._read_int(good) == 42


def test_split_monitor_errors_and_missing_dirs(tmp_path):
    settings, _host = _split_settings(tmp_path)

    def err_run(tool, args, timeout=None):
        if tool == "bash" and args[1:] == ["check"]:
            return completed("no results", 0)
        if tool == "bash":
            return completed("", 1, "install fail")
        if tool == "curl":
            return completed("not-a-code")
        if tool == "journalctl":
            return completed("", 1, "journal fail")
        if tool == "systemctl":
            return completed("", 1, "restart fail")
        return completed("", 1, "awg fail")

    mon = split_mod.SplitMonitor(err_run, settings)
    with pytest.raises(split_mod.SplitError, match="не дал результатов"):
        mon.check()
    with pytest.raises(split_mod.SplitError, match="Неизвестный журнал"):
        mon.logs("bad")
    with pytest.raises(split_mod.SplitError, match="journal fail"):
        mon.logs("smart")
    with pytest.raises(split_mod.SplitError, match="неожиданное"):
        mon.health()
    with pytest.raises(split_mod.SplitError, match="restart fail"):
        mon.restart_tunnel()
    with pytest.raises(split_mod.SplitError, match="Недопустимое действие"):
        mon.service_action("reload")
    with pytest.raises(split_mod.SplitError, match="install fail"):
        mon.service_action("stop")

    # отсутствующие каталоги состояния — не падаем
    empty_settings = split_mod.Settings(
        hopeless_path=settings.hopeless_path,
        state_dir=settings.state_dir,
        sysfs_dir=tmp_path / "no-sysfs",
        smart_dir=tmp_path / "no-smart",
        install_sh="/bin/true", iface="awg0", check_timeout=10.0,
    )

    def plain_run(tool, args, timeout=None):
        return completed("", 0)

    mon2 = split_mod.SplitMonitor(plain_run, empty_settings)
    tspu = mon2._tspu()
    assert tspu["routed"] == [] and tspu["hopeless_auto"] == [] and tspu["candidates"] == 0
    assert mon2._tunnel_info()["up"] is None


def test_split_validate_helpers_failures(tmp_path):
    # get_hopeless без файла
    settings, _ = _split_settings(tmp_path)
    mon = split_mod.SplitMonitor(lambda *a, **k: completed(""), settings)
    with pytest.raises(split_mod.SplitError, match="не найден"):
        mon.get_hopeless()
    # битый номер строки в hopeless
    with pytest.raises(split_mod.SplitError, match="некорректный домен"):
        mon.set_hopeless("bad domain\n")


# --- vpn_settings ----------------------------------------------------------

def test_vpn_settings_validation_all_types(tmp_path, monkeypatch):
    assert vs._validate_value("probe_returns", 1) is True
    assert vs._validate_value("l4_enabled", 0) is False
    assert vs._validate_value("probe_returns", " YES ") is True
    assert vs._validate_value("l4_enabled", "off") is False
    with pytest.raises(ValueError):
        vs._validate_value("l4_enabled", "maybe")

    assert vs._validate_value("health_url", " https://example.com/h ") == "https://example.com/h"
    with pytest.raises(ValueError):
        vs._validate_value("health_url", "ftp://x")
    with pytest.raises(ValueError):
        vs._validate_value("health_url", "x" * 501)
    with pytest.raises(ValueError):
        vs._validate_value("health_url", "  ")

    assert vs._validate_value("skip_countries", "RU, by kz ru") == ["ru", "by", "kz"]
    assert vs._validate_value("skip_countries", ["", "ru, by", "RU"]) == ["ru", "by"]
    with pytest.raises(ValueError, match="ISO"):
        vs._validate_value("skip_countries", ["rus"])
    with pytest.raises(ValueError, match="слишком много стран"):
        vs._validate_value("skip_countries", [f"{chr(97 + i // 26)}{chr(97 + i % 26)}" for i in range(51)])

    assert vs._validate_value("skip_suffixes", "google.com, .youtube.com\nfoo.org") == [
        "google.com", "youtube.com", "foo.org"]
    assert vs._validate_value("skip_suffixes", ["", ".A.com", "a.com"]) == ["a.com"]
    with pytest.raises(ValueError):
        vs._validate_value("skip_suffixes", ["bad domain!"])
    with pytest.raises(ValueError, match="слишком много"):
        vs._validate_value("skip_suffixes", [f"d{i}.example" for i in range(201)])

    # числовые ошибки
    with pytest.raises(ValueError):
        vs._validate_value("domain_ttl", True)
    with pytest.raises(ValueError):
        vs._validate_value("domain_ttl", "abc")
    with pytest.raises(ValueError):
        vs._validate_value("domain_ttl", "not-int")
    assert vs._validate_value("relay_connect_timeout", "5") == 5.0
    with pytest.raises(ValueError):
        vs._validate_value("domain_ttl", 10.5)


def test_vpn_settings_geo_status(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_SETTINGS_PREFIX", str(tmp_path))
    vdir = tmp_path / "var/lib/amnezia/vpn"
    geo = vdir / "geo"
    geo.mkdir(parents=True)
    (vdir / "settings.json").write_text(json.dumps({"skip_countries": ["ru"]}), encoding="utf-8")
    status = vs.load_geo_status()
    assert status["enabled"] is True and status["codes"] == ["ru"]
    assert status["countries"] == {} and status["total_networks"] == 0
    assert status["updated_at"] is None

    (geo / "status.json").write_text(
        json.dumps({"countries": {"ru": {"networks": 1}}, "total_networks": 5}), encoding="utf-8")
    status2 = vs.load_geo_status()
    assert status2["total_networks"] == 5 and status2["codes"] == ["ru"]

    (geo / "status.json").write_text("not json", encoding="utf-8")
    assert vs.load_geo_status()["codes"] == ["ru"]


# --- backups ---------------------------------------------------------------

def test_backups_archive_errors(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    backups_root = tmp_path / "backups"
    cfg_dir = tmp_path / "cfg"
    data_root.mkdir()
    backups_root.mkdir()
    cfg_dir.mkdir()
    monkeypatch.setattr(backups_mod, "DATA_ROOT", data_root)
    monkeypatch.setattr(backups_mod, "CONFIG_PATH", cfg_dir / "config")
    monkeypatch.setattr(backups_mod, "BACKUP_ROOT", backups_root)
    monkeypatch.setattr(backups_mod, "HOST_ROOT", tmp_path)

    # create_data_archive: нет config -> ошибка и никаких файлов не остаётся
    with pytest.raises(backups_mod.BackupError, match="Не удалось создать архив"):
        backups_mod.create_data_archive()
    assert list(backups_root.iterdir()) == []

    with pytest.raises(backups_mod.BackupError, match="Некорректное имя архива"):
        backups_mod._data_archive_path("bad.tar.gz")
    with pytest.raises(backups_mod.BackupError, match="Архив не найден"):
        backups_mod._data_archive_path("data-20261225-010203.tar.gz")

    def make_tar(name, members):
        with tarfile.open(backups_root / name, "w:gz") as archive:
            for mname, kind, data in members:
                info = tarfile.TarInfo(mname)
                if kind == "dir":
                    info.type = tarfile.DIRTYPE
                    archive.addfile(info)
                elif kind == "symlink":
                    info.type = tarfile.SYMTYPE
                    info.linkname = "/etc/passwd"
                    archive.addfile(info)
                else:
                    info.size = len(data)
                    archive.addfile(info, io.BytesIO(data))

    good = "data-20261225-010203.tar.gz"
    make_tar(good, [("zapret2", "dir", b""), ("zapret2/a.txt", "file", b"x")])
    extracted = backups_mod.extract_data_archive(good)
    assert (extracted / "zapret2" / "a.txt").read_bytes() == b"x"
    shutil.rmtree(extracted, ignore_errors=True)

    make_tar("data-20261225-010204.tar.gz", [("other/file", "file", b"x")])
    with pytest.raises(backups_mod.BackupError, match="нет каталога zapret2"):
        backups_mod.extract_data_archive("data-20261225-010204.tar.gz")

    make_tar("data-20261225-010205.tar.gz", [("zapret2", "dir", b""), ("../evil", "file", b"x")])
    with pytest.raises(backups_mod.BackupError, match="Некорректный путь"):
        backups_mod.extract_data_archive("data-20261225-010205.tar.gz")

    make_tar("data-20261225-010206.tar.gz", [("zapret2", "dir", b""), ("zapret2/link", "symlink", b"")])
    with pytest.raises(backups_mod.BackupError, match="Специальный файл"):
        backups_mod.extract_data_archive("data-20261225-010206.tar.gz")

    make_tar("data-20261225-010207.tar.gz", [
        ("zapret2", "dir", b""), ("zapret2/a", "file", b"x"), ("zapret2/b", "file", b"x")])
    monkeypatch.setattr(backups_mod, "MAX_ARCHIVE_MEMBERS", 2)
    with pytest.raises(backups_mod.BackupError, match="Слишком много файлов"):
        backups_mod.extract_data_archive("data-20261225-010207.tar.gz")
    monkeypatch.setattr(backups_mod, "MAX_ARCHIVE_MEMBERS", 20000)

    monkeypatch.setattr(backups_mod, "MAX_ARCHIVE_BYTES", 0)
    with pytest.raises(backups_mod.BackupError, match="слишком большой"):
        backups_mod.extract_data_archive(good)
    monkeypatch.setattr(backups_mod, "MAX_ARCHIVE_BYTES", 512 * 1024 * 1024)

    (backups_root / "data-20261225-010208.tar.gz").write_bytes(b"not gzip")
    with pytest.raises(backups_mod.BackupError, match="Не удалось распаковать архив"):
        backups_mod.extract_data_archive("data-20261225-010208.tar.gz")

    empty = tmp_path / "empty-extract"
    empty.mkdir()
    with pytest.raises(backups_mod.BackupError, match="нет каталога zapret2"):
        backups_mod.replace_data_root(empty)

    # replace_data_root: успех с сохранением auth.json и удалением старых детей
    (data_root / "managed").mkdir(parents=True)
    (data_root / "managed" / "auth.json").write_text('{"p":1}', encoding="utf-8")
    (data_root / "file.txt").write_text("x", encoding="utf-8")
    (data_root / "olddir").mkdir()
    (data_root / "olddir" / "f").write_text("x", encoding="utf-8")
    source = tmp_path / "src-extract"
    (source / "zapret2" / "managed").mkdir(parents=True)
    (source / "zapret2" / "new.txt").write_text("n", encoding="utf-8")
    (source / "zapret2" / "managed" / "auth.json").write_text('{"p":"evil"}', encoding="utf-8")
    backups_mod.replace_data_root(source)
    assert (data_root / "new.txt").read_text(encoding="utf-8") == "n"
    assert (data_root / "managed" / "auth.json").read_text(encoding="utf-8") == '{"p":1}'
    assert not (data_root / "olddir").exists() and not (data_root / "file.txt").exists()

    def boom_copytree(*a, **k):
        raise OSError("copy fail")
    monkeypatch.setattr(backups_mod.shutil, "copytree", boom_copytree)
    with pytest.raises(backups_mod.BackupError, match="Не удалось восстановить данные"):
        backups_mod.replace_data_root(source)


# --- routers/updates -------------------------------------------------------

def test_upgrades_router_cache_stale_and_errors(monkeypatch):
    from app.routers import updates as ur

    h = auth_header()
    calls: list[int] = []
    data = {"items": [{"id": "zapret2", "label": "zapret2", "current": "1",
                       "latest": "2", "update_available": True}]}

    def fake_check_all(control, xray):
        calls.append(1)
        return data

    monkeypatch.setattr(ur, "check_all", fake_check_all)
    monkeypatch.setattr(main.upgrades, "check_log_start", lambda: "t0")
    monkeypatch.setattr(main.upgrades, "check_log_result", lambda res: None)
    finished = datetime.now(timezone.utc).isoformat(timespec="seconds")
    monkeypatch.setattr(main.upgrades, "status", lambda: {"finished_at": finished})
    monkeypatch.setattr(ur, "CHECK_CACHE_TTL", 600.0)
    monkeypatch.setattr(ur, "CHECK_CACHE_MIN_INTERVAL", 30.0)
    monkeypatch.setitem(ur._check_cache, "data", {"items": []})
    monkeypatch.setitem(ur._check_cache, "at", time.time() - 2.0)

    with TestClient(main.app) as client:
        r = client.get("/api/upgrades/check", headers=h)
        assert r.status_code == 200 and len(calls) == 1
        assert r.json()["items"][0]["latest"] == "2"

    logged: list[dict] = []
    monkeypatch.setattr(main.upgrades, "check_log_result", lambda res: logged.append(res))

    def boom(control, xray):
        raise RuntimeError("github down")

    monkeypatch.setattr(ur, "check_all", boom)
    monkeypatch.setitem(ur._check_cache, "at", 0.0)
    monkeypatch.setitem(ur._check_cache, "data", None)
    with TestClient(main.app, raise_server_exceptions=False) as client2:
        r = client2.get("/api/upgrades/check", headers=h)
    assert r.status_code == 500
    assert logged and logged[-1]["items"][0]["error"] == "исключение при обращении к GitHub"

    monkeypatch.setattr(ur, "check_all", lambda control, xray: {"items": []})
    monkeypatch.setattr(main.upgrades, "check_log_result",
                        lambda res: (_ for _ in ()).throw(RuntimeError("log fail")))
    monkeypatch.setattr(main.upgrades, "check_log_start", lambda: None)
    monkeypatch.setitem(ur._check_cache, "at", 0.0)
    monkeypatch.setitem(ur._check_cache, "data", None)
    with TestClient(main.app) as client3:
        r = client3.get("/api/upgrades/check", headers=h)
    assert r.status_code == 200 and r.json() == {"items": []}
    monkeypatch.setitem(ur._check_cache, "at", 0.0)
    monkeypatch.setitem(ur._check_cache, "data", None)


# --- vpn_registry ----------------------------------------------------------

def test_registry_sync_link_subscription_and_due(monkeypatch, tmp_path):
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    vdir = tmp_path / "var/lib/amnezia/vless"
    vdir.mkdir(parents=True)
    (vdir / "active").write_text("link\n", encoding="utf-8")
    (vdir / "link.url").write_text(
        "vless://uuid@203.0.113.50:8443?security=tls#Manual\n", encoding="utf-8")
    (vdir / "link-meta.json").write_text(json.dumps({"name": "Manual"}), encoding="utf-8")
    res = vr.sync_current_link("vless://uuid@203.0.113.50:8443?security=tls#Manual", "Name", now=1000)
    assert res["ok"] is True and res["active"] == "vless:203.0.113.50:8443"
    assert res["label"] == "Manual"
    bad = vr.sync_current_link("http://bad", "x", now=1000)
    assert bad["ok"] is False

    # sync_current_subscription без subscription.url — ok False
    res_missing = vr.sync_current_subscription(now=1000)
    assert res_missing["ok"] is False and "subscription.url" in res_missing["error"]
    # с subscription.url и entries
    (vdir / "subscription.url").write_text("https://sub.example/x\n", encoding="utf-8")
    (vdir / "active").write_text("sub/NEW#1\n", encoding="utf-8")
    (vdir / "subscription.json").write_text(json.dumps({"entries": [
        {"index": 0, "name": "NEW#1", "supported": True, "server": "203.0.113.70", "port": 443},
        "junk",
    ]}), encoding="utf-8")
    res2 = vr.sync_current_subscription(now=2000)
    assert res2["ok"] is True and res2["active"] == "vless:203.0.113.70:443"
    assert res2["stats"]["seen"] == 1

    # due_sources: валидные/битые часы/не subscription/свежий last_refresh
    _, sources = vr._load()
    sources["bad"] = {"id": "bad", "kind": "subscription", "url": "https://x", "auto_refresh_hours": "bad", "last_refresh": 0}
    sources["zero"] = {"id": "zero", "kind": "subscription", "url": "https://x", "auto_refresh_hours": 0, "last_refresh": 0}
    sources["manual"] = {"id": "manual", "kind": "manual_link", "url": "", "auto_refresh_hours": 6, "last_refresh": 0}
    due = vr.due_sources(now=10_000_000)
    assert isinstance(due, list)
    monkeypatch.setitem(sources, "fresh", {"id": "fresh", "kind": "subscription", "url": "https://x",
                                           "auto_refresh_hours": 6, "last_refresh": 10_000_000})
    vr._save({}, sources)
    due2 = vr.due_sources(now=10_000_000)
    assert all(s["id"] != "fresh" for s in due2)
    assert all(s["id"] not in ("bad", "zero", "manual") for s in due2)


def test_registry_auto_refresh_loop_and_ping_servers(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    called: list[tuple] = []
    real_ping = vr.ping_servers
    monkeypatch.setattr(vr, "due_sources", lambda now=None: [{"id": "sub-1"}])

    def fake_refresh(sid, run_host, now=None):
        called.append(("refresh", sid))
        raise RuntimeError("boom")

    def fake_ping(run_host, now=None, timeout=None):
        called.append(("ping", timeout))
        raise RuntimeError("ping fail")

    monkeypatch.setattr(vr, "refresh_subscription", fake_refresh)
    monkeypatch.setattr(vr, "ping_servers", fake_ping)
    stop = threading.Event()
    t = threading.Thread(target=vr.auto_refresh_loop, args=(object(), stop, 0.0, 1.0))
    t.start()
    deadline = time.time() + 2
    while time.time() < deadline and not any(c[0] == "ping" for c in called):
        time.sleep(0.01)
    stop.set()
    t.join(2)
    assert ("refresh", "sub-1") in called and any(c[0] == "ping" for c in called)

    already = threading.Event()
    already.set()
    vr.auto_refresh_loop(object(), already, 0.0, 1.0)  # ранний выход

    # ping_servers: успешный и ошибочный ответы
    monkeypatch.setattr(vr, "ping_servers", real_ping)
    sid = vr.add_subscription("https://sub.example/ping", "Ping", 6)
    vr.merge_subscription(sid, [
        {"index": 0, "name": "DE#1", "supported": True, "server": "203.0.113.10", "port": 443},
        {"index": 1, "name": "NL#1", "supported": True, "server": "203.0.113.11", "port": 443},
    ], now=100)
    calls = []

    def run_host(tool, args, timeout=None):
        calls.append((tool, list(args)))
        return completed(stdout=json.dumps({
            "at": 105, "results": {"0": {"ok": True, "ms": 42}, "1": {"ok": True, "ms": None}}}))

    res = vr.ping_servers(run_host, now=105, timeout=1.5)
    assert res == {"pinged": 2, "at": 105}
    data = {s["id"]: s for s in vr.payload(now=105)["servers"]}
    assert data["vless:203.0.113.10:443"]["ping"] == 42
    assert data["vless:203.0.113.11:443"]["ping"] is None
    assert data["vless:203.0.113.10:443"]["ping_at"] == 105
    assert calls[0][0] == "python3" and "--timeout" in calls[0][1]

    with pytest.raises(RuntimeError, match="ping fail"):
        vr.ping_servers(lambda *a, **k: completed(returncode=2, stderr="ping fail"), now=105)

    # set_active_speed: нет активного / не число / число
    servers, sources = vr._load()
    for rec in servers.values():
        if rec.get("state") == "active":
            rec["state"] = "reserve"
    vr._save(servers, sources)
    assert vr.set_active_speed({"mbit": 10.0, "at": 200}, now=200) is None
    vr.mark_active("vless:203.0.113.10:443")
    active = vr.set_active_speed({"mbit": "bad"}, now=201)
    assert active["id"] == "vless:203.0.113.10:443"
    active = vr.set_active_speed({"mbit": 42.5, "at": 202}, now=202)
    assert active["speed"] == 42.5 and active["speed_at"] == 202

    # detect_server_country: ошибки пробы
    with pytest.raises(ValueError, match="не найден"):
        vr.detect_server_country("missing", run_host)
    with pytest.raises(RuntimeError, match="не удалось выполнить GeoIP"):
        vr.detect_server_country("vless:203.0.113.10:443",
                                 lambda *a, **k: (_ for _ in ()).throw(OSError("no")))
    with pytest.raises(RuntimeError, match="не удалось определить страну"):
        vr.detect_server_country("vless:203.0.113.10:443", lambda *a, **k: completed("", 2))
    with pytest.raises(RuntimeError, match="неожиданный ответ"):
        vr.detect_server_country("vless:203.0.113.10:443", lambda *a, **k: completed("not json", 0))
    with pytest.raises(RuntimeError, match="не вернул код"):
        vr.detect_server_country("vless:203.0.113.10:443", lambda *a, **k: completed('{"country": "X"}', 0))


# --- upgrades --------------------------------------------------------------

class FakeHostControl:
    def __init__(self, responses=None, exc=None):
        self.responses = responses or {}
        self.exc = exc
        self.calls: list[tuple] = []

    def run_host(self, tool, args, timeout=None):
        self.calls.append((tool, list(args)))
        if self.exc is not None:
            raise self.exc
        key = (tool, tuple(args[:1]))
        value = self.responses.get(key, completed())
        if isinstance(value, Exception):
            raise value
        return value


class FakeUpdater:
    def __init__(self, statuses):
        self.statuses = list(statuses)
        self.started = []

    def start(self, tag=None, *, force=False):
        self.started.append((tag, force))

    def status(self):
        return self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]


class FakeAwgUpdater:
    def __init__(self, statuses):
        self.statuses = list(statuses)
        self.started = []

    def start(self, tools_tag, go_tag, tools_sha):
        self.started.append((tools_tag, go_tag, tools_sha))

    def status(self):
        return self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]


class FakeXray:
    def __init__(self, version="1.14.10", installed=True):
        self._v = {"version": version, "installed": installed}

    def versions(self):
        return self._v


def test_upgrades_checks(monkeypatch):
    assert upg._version_tuple("v1.2.3") == (1, 2, 3)
    assert upg._version_tuple("abc") == (0,)

    monkeypatch.setattr(upg, "_github_request", lambda *a, **k: ["not", "dict"])
    with pytest.raises(upg.UpgradeError, match="неожиданный ответ"):
        upg._get_json("https://api")
    monkeypatch.setattr(upg, "_github_request", lambda *a, **k: {"tag_name": "v1.2.3"})
    assert upg._get_json("https://api") == {"tag_name": "v1.2.3"}

    monkeypatch.setattr(upg, "_get_json", lambda url, timeout=12.0: {})
    with pytest.raises(upg.UpgradeError, match="не вернул тег sing-box"):
        upg._latest_singbox()
    with pytest.raises(upg.UpgradeError, match="не вернул коммит проекта"):
        upg._latest_project_commit()
    monkeypatch.setattr(upg, "_get_json", lambda url, timeout=12.0: {"tag_name": "v1.2.3"})
    assert upg._latest_singbox() == "1.2.3"
    monkeypatch.setattr(upg, "_get_json",
                        lambda url, timeout=12.0: {"sha": "abc1234def", "commit": {"message": "m1\nm2"}})
    assert upg._latest_project_commit() == {"sha": "abc1234def", "short": "abc1234", "message": "m1"}

    # check_project
    monkeypatch.setattr(upg, "_latest_project_commit",
                        lambda: (_ for _ in ()).throw(upg.UpgradeError("gh")))
    assert upg.check_project()["error"] == "gh"
    monkeypatch.setattr(upg, "_project_revision", lambda: "unknown")
    monkeypatch.setattr(upg, "_latest_project_commit",
                        lambda: {"sha": "a" * 40, "short": "aaaaaaa", "message": "msg"})
    assert upg.check_project()["update_available"] is True
    monkeypatch.setattr(upg, "_project_revision", lambda: "aaaaaaa")
    assert upg.check_project()["update_available"] is False

    # check_zapret2
    class BadControl:
        def version(self):
            raise RuntimeError("ver fail")

    assert upg.check_zapret2(BadControl())["error"] == "ver fail"

    class GoodControl:
        def version(self):
            return {"version": "v1.0.7"}

    import app.update as upd_mod
    monkeypatch.setattr(upd_mod, "check_updates",
                        lambda current, timeout=10.0: (_ for _ in ()).throw(upd_mod.UpdateError("gh2")))
    assert upg.check_zapret2(GoodControl())["error"] == "gh2"
    monkeypatch.setattr(upd_mod, "check_updates",
                        lambda current, timeout=10.0: {"latest": "v1.0.9", "update_available": True,
                                                       "published_at": "2026"})
    item = upg.check_zapret2(GoodControl())
    assert item["latest"] == "v1.0.9" and item["update_available"] is True

    # check_awg
    import app.awg_update as awg_mod
    monkeypatch.setattr(awg_mod, "check",
                        lambda control: (_ for _ in ()).throw(awg_mod.AwgUpdateError("awg err")))
    assert upg.check_awg(GoodControl())["error"] == "awg err"
    monkeypatch.setattr(awg_mod, "check", lambda control: {
        "tools": {"installed": "a", "latest": "b", "update_available": True},
        "go": {"installed": "c", "latest": "d"}, "error": None})
    item = upg.check_awg(GoodControl())
    assert item["update_available"] is True and "awg a" in item["current"]

    # check_vless
    monkeypatch.setattr(upg, "_latest_singbox",
                        lambda: (_ for _ in ()).throw(upg.UpgradeError("sb down")))
    assert upg.check_vless(FakeXray())["error"] == "sb down"
    monkeypatch.setattr(upg, "_latest_singbox", lambda: "1.15.0")
    item = upg.check_vless(FakeXray(version="1.14.10"))
    assert item["update_available"] is True and item["detail"] == "движок sing-box"
    item = upg.check_vless(FakeXray(version="", installed=False))
    assert item["update_available"] is True and item["detail"] == "не установлен"
    item = upg.check_vless(FakeXray(version="1.15.0"))
    assert item["update_available"] is False

    # check_smartdns
    monkeypatch.setattr(upg, "_latest_smartdns", lambda: {
        "tag": "Release49.0", "digest": "d" * 64, "url": "u",
    })
    monkeypatch.setattr(upg, "_installed_smartdns_version", lambda control: "Release48.5")
    item = upg.check_smartdns(GoodControl())
    assert item["update_available"] is True and item["current"] == "Release48.5"
    monkeypatch.setattr(upg, "_installed_smartdns_version", lambda control: "Release49.0")
    assert upg.check_smartdns(GoodControl())["update_available"] is False
    monkeypatch.setattr(upg, "_installed_smartdns_version", lambda control: "")
    item = upg.check_smartdns(GoodControl())
    assert item["current"] == "не установлен" and item["detail"] == "не установлен"

    monkeypatch.setattr(upg, "check_project", lambda: {"id": "project"})
    monkeypatch.setattr(upg, "check_zapret2", lambda control: {"id": "zapret2"})
    monkeypatch.setattr(upg, "check_awg", lambda control: {"id": "awg"})
    monkeypatch.setattr(upg, "check_vless", lambda xray: {"id": "vless"})
    monkeypatch.setattr(upg, "check_smartdns", lambda control: {"id": "smartdns"})
    all_items = upg.check_all(GoodControl(), FakeXray())
    assert [i["id"] for i in all_items["items"]] == [
        "project", "zapret2", "awg", "vless", "smartdns"
    ]


def test_upgrades_runner_state_and_component_branches(tmp_path, monkeypatch):
    state_path = tmp_path / "upgrades.json"
    monkeypatch.setattr(upg, "STATE_PATH", state_path)
    runner = upg.UpgradeRunner(FakeHostControl(), FakeUpdater([]), FakeAwgUpdater([]), FakeXray())

    # start: пустой/неизвестный список
    with pytest.raises(upg.UpgradeError, match="не выбран"):
        runner.start(["bogus"])
    # status: файла нет -> дефолтные поля
    st = runner.status()
    assert st["running"] is False and st["components"] == [] and st["log"] == []

    # status: самолечение project started -> done
    state_path.write_text(json.dumps({
        "running": False, "project_update": False,
        "project_restarted_at": "T1",
        "components": [{"id": "project", "state": "started", "detail": ""}],
    }), encoding="utf-8")
    st = runner.status()
    assert st["components"][0]["state"] == "done"
    assert st["components"][0]["detail"] == "панель перезапущена"
    assert st["finished_at"] == "T1"

    # clear_project_update: без флага — no-op; с флагом — сбрасывает и завершает project
    runner.clear_project_update()
    assert json.loads(state_path.read_text(encoding="utf-8"))["project_update"] is False
    state_path.write_text(json.dumps({
        "project_update": True,
        "components": [{"id": "project", "state": "started", "detail": ""}],
        "log": [],
    }), encoding="utf-8")
    runner.clear_project_update()
    data = json.loads(state_path.read_text(encoding="utf-8"))
    assert data["project_update"] is False
    assert data["components"][0]["state"] == "done"
    assert data["note"] == "проект обновлён, панель перезапущена"
    assert any("панель перезапущена" in line for line in data["log"])
    runner.clear_project_update()  # повторно — early return

    # _save обрезает лог до MAX_LOG
    runner._save({"log": ["x"] * (upg.MAX_LOG + 5)})
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert len(saved["log"]) == upg.MAX_LOG

    # check_log_start / check_log_result
    started = runner.check_log_start()
    assert started
    runner.check_log_result({"items": [
        "junk",
        {"id": "project", "update_available": True, "current": "a", "latest": "b"},
        {"id": "zapret2", "update_available": False, "label": "zapret2"},
        {"id": "awg", "error": "boom"},
    ]})
    text = state_path.read_text(encoding="utf-8")
    assert "доступны обновления" in text and "актуально: zapret2" in text and "ошибки" in text
    runner.check_log_result({"items": []})
    assert "нет данных" in state_path.read_text(encoding="utf-8")

    # _run: ошибка компонента -> error в состоянии и выход
    runner._update(components=[{"id": "zapret2", "label": "zapret2", "state": "queued", "detail": ""}])
    monkeypatch.setattr(runner, "_run_component",
                        lambda comp_id, force=False: (_ for _ in ()).throw(upg.UpgradeError("comp boom")))
    runner._run(["zapret2"], force=False)
    st = runner.status()
    assert st["components"][0]["state"] == "error" and st["running"] is False

    # _run: skipped и done
    monkeypatch.setattr(runner, "_run_component", lambda comp_id, force=False: ("skipped", "актуально"))
    runner._update(components=[{"id": "zapret2", "label": "zapret2", "state": "queued", "detail": ""}])
    runner._run(["zapret2"], force=False)
    assert any("пропущено" in line for line in runner.status()["log"])
    monkeypatch.setattr(runner, "_run_component", lambda comp_id, force=False: ("done", "ok"))
    runner._update(components=[{"id": "zapret2", "label": "zapret2", "state": "queued", "detail": ""}])
    runner._run(["zapret2"], force=False)
    assert any("готово ok" in line for line in runner.status()["log"])

    # _run: started завершает цикл без общей ошибки
    monkeypatch.setattr(runner, "_run_component", lambda comp_id, force=False: ("started", "ждём"))
    runner._update(components=[{"id": "project", "label": "project", "state": "queued", "detail": ""}])
    runner._run(["project"], force=False)
    st = runner.status()
    assert st["components"][0]["state"] == "started"

    # _run_component: неизвестный
    runner = upg.UpgradeRunner(FakeHostControl(), FakeUpdater([]), FakeAwgUpdater([]), FakeXray())
    with pytest.raises(upg.UpgradeError, match="неизвестный компонент"):
        runner._run_component("bogus")

    # _run_component: zapret2 (error/актуально/обновление/force)
    monkeypatch.setattr(upg, "check_zapret2", lambda control: {"error": "err1"})
    with pytest.raises(upg.UpgradeError, match="err1"):
        runner._run_component("zapret2")
    monkeypatch.setattr(upg, "check_zapret2",
                        lambda control: {"update_available": False, "current": "1.0"})
    assert runner._run_component("zapret2")[0] == "skipped"
    monkeypatch.setattr(upg, "check_zapret2", lambda control: {"update_available": True})
    monkeypatch.setattr(runner, "_run_zapret2", lambda force=False: ("done", "z"))
    assert runner._run_component("zapret2", force=True) == ("done", "z")

    # _run_component: vless (актуально / force + fallback / ошибка)
    monkeypatch.setattr(upg, "_latest_singbox", lambda: "1.14.10")
    assert runner._run_component("vless")[0] == "skipped"
    calls = []

    monkeypatch.setattr(upg, "_latest_singbox", lambda: "1.16.0")
    monkeypatch.setattr(upg, "_latest_smartdns", lambda: {
        "tag": "Release49.0", "digest": "e" * 64, "url": "u",
    })
    monkeypatch.setattr(upg, "_installed_smartdns_version", lambda control: "Release48.5")

    def run_host(tool, args, timeout=None):
        calls.append((tool, list(args)))
        if tool == "bash" and args[0] == upg.SMARTDNS_INSTALL:
            return completed("No such file or directory", 1)
        if tool == "bash" and args[0] == upg.SMARTDNS_INSTALL_SRC:
            return completed("installed", 0)
        if tool == "systemctl":
            return completed("ok", 0)
        if tool == "bash" and args[0] == upg.SINGBOX_INSTALL:
            return completed("No such file or directory", 1)
        if tool == "bash" and args[0] == upg.SINGBOX_INSTALL_SRC:
            return completed("installed", 0)
        return completed()

    control = FakeHostControl()
    control.run_host = run_host
    runner.control = control
    monkeypatch.setattr(upg, "_latest_singbox", lambda: "1.15.0")
    assert runner._run_component("vless", force=True)[0] == "done"
    assert len(calls) == 3  # основной скрипт + запасной + restart
    res = runner._run_component("smartdns", force=True)
    assert res == ("done", "SmartDNS Release49.0")
    assert ("bash", [upg.SMARTDNS_INSTALL_SRC, "--ref", "Release49.0",
                     "--sha256", "e" * 64]) in calls
    assert ("systemctl", ["restart", upg.SMARTDNS_UNIT]) in calls
    control.run_host = FakeHostControl(responses={
        ("bash", (upg.SINGBOX_INSTALL,)): completed("boom last", 1)}).run_host
    with pytest.raises(upg.UpgradeError, match="boom last"):
        runner._run_component("vless", force=True)


def test_upgrades_run_zapret2_awg_project_and_tail(tmp_path, monkeypatch):
    state_path = tmp_path / "upgrades.json"
    monkeypatch.setattr(upg, "STATE_PATH", state_path)
    monkeypatch.setattr(upg.time, "sleep", lambda s: None)

    runner = upg.UpgradeRunner(FakeHostControl(), FakeUpdater([]), FakeAwgUpdater([]), FakeXray())

    # _new_tail_lines
    assert runner._new_tail_lines([], "a\nb") == ["a", "b"]
    assert runner._new_tail_lines(["a"], "a\nb") == ["b"]
    assert runner._new_tail_lines(["a"], "a") == []
    assert runner._new_tail_lines(["a"], "x\ny") == ["x", "y"]

    # _run_zapret2: успех с версией из result
    runner.updater = FakeUpdater([
        {"running": True, "log": ["l1"]},
        {"running": False, "log": ["l1", "l2"], "result": {"to": "v1.2"}},
    ])
    assert runner._run_zapret2() == ("done", "версия v1.2")
    assert runner.updater.started == [(None, False)]
    # result не dict
    runner.updater = FakeUpdater([{"running": False, "log": [], "result": "x"}])
    assert runner._run_zapret2(force=True) == ("done", "обновлено")
    # ошибка в статусе
    runner.updater = FakeUpdater([{"running": False, "log": [], "error": "upd fail"}])
    with pytest.raises(upg.UpgradeError, match="upd fail"):
        runner._run_zapret2()

    # _run_awg: актуально
    import app.awg_update as awg_mod
    monkeypatch.setattr(awg_mod, "check", lambda control: {
        "tools": {"installed": "a", "latest": "a", "update_available": False},
        "go": {"installed": "c", "latest": "c", "update_available": False}})
    res = runner._run_awg()
    assert res[0] == "skipped" and "a" in res[1]
    # обновление с логом (tail) и ошибкой
    monkeypatch.setattr(awg_mod, "check", lambda control: {
        "tools": {"installed": "a", "latest": "b", "update_available": True, "sha256": "b" * 64},
        "go": {"installed": "c", "latest": "d", "update_available": True}})
    runner.awg_updater = FakeAwgUpdater([
        {"running": True, "log": "line1\n"},
        {"running": False, "log": "line1\nline2\n", "result": "ok"},
    ])
    assert runner._run_awg() == ("done", "ok")
    assert runner.awg_updater.started == [("b", "d", "b" * 64)]
    runner.awg_updater = FakeAwgUpdater([{"running": False, "log": "", "error": "awg boom"}])
    with pytest.raises(upg.UpgradeError, match="awg boom"):
        runner._run_awg()
    # force при отсутствии update_available
    monkeypatch.setattr(awg_mod, "check", lambda control: {
        "tools": {"installed": "a", "latest": "b", "update_available": False, "sha256": "b" * 64},
        "go": {"installed": "c", "latest": "d", "update_available": False}})
    runner.awg_updater = FakeAwgUpdater([{"running": False, "log": "", "result": "ok"}])
    assert runner._run_awg(force=True) == ("done", "ok")

    # _run_project: актуально / ошибка check_project
    monkeypatch.setattr(upg, "check_project",
                        lambda: {"error": "proj err"})
    with pytest.raises(upg.UpgradeError, match="proj err"):
        runner._run_project()
    monkeypatch.setattr(upg, "check_project",
                        lambda: {"update_available": False, "current": "rev1"})
    assert runner._run_project()[0] == "skipped"

    # _run_project: успешный запуск + commit error fallback
    monkeypatch.setattr(upg, "_latest_project_commit",
                        lambda: (_ for _ in ()).throw(upg.UpgradeError("gh down")))
    control = FakeHostControl(responses={
        ("systemctl", ("reset-failed",)): completed("", 0),
        ("systemd-run", ("--unit=smart-dpi-project-update",)): completed("running", 0),
    })
    runner.control = control
    res = runner._run_project(force=True)
    assert res[0] == "started"
    srun_args = [a for t, a in control.calls if t == "systemd-run"][0]
    assert "--sha" not in srun_args
    # с sha
    monkeypatch.setattr(upg, "_latest_project_commit",
                        lambda: {"sha": "a" * 40, "short": "aaaaaaa", "message": "m"})
    runner._run_project(force=True)
    srun_args = [a for t, a in runner.control.calls if t == "systemd-run"][-1]
    assert "--sha" in srun_args
    # reset-failed падает — не критично; systemd-run падает -> ошибка
    def bad_run(tool, args, timeout=None):
        if tool == "systemd-run":
            raise OSError("systemd down")
        raise RuntimeError("reset fail")
    runner.control.run_host = bad_run
    with pytest.raises(upg.UpgradeError, match="systemd down"):
        runner._run_project(force=True)
    # systemd-run вернул код
    runner.control.run_host = lambda tool, args, timeout=None: completed(
        "ранее\nпоследняя ошибка", 1) if tool == "systemd-run" else completed("", 1)
    with pytest.raises(upg.UpgradeError, match="последняя ошибка"):
        runner._run_project(force=True)


def test_upgrades_start_concurrency_and_thread_errors(tmp_path, monkeypatch):
    state_path = tmp_path / "upgrades.json"
    monkeypatch.setattr(upg, "STATE_PATH", state_path)
    runner = upg.UpgradeRunner(FakeHostControl(), FakeUpdater([]), FakeAwgUpdater([]), FakeXray())

    # status running из файла -> start отклонён
    state_path.write_text(json.dumps({"running": True}), encoding="utf-8")
    with pytest.raises(upg.UpgradeError, match="уже выполняется"):
        runner.start(["zapret2"])
    state_path.unlink()

    # штатный запуск в фоне
    monkeypatch.setattr(runner, "_run_component", lambda comp_id, force=False: ("done", "ok"))
    res = runner.start(["zapret2"])
    assert res == {"started": True, "components": ["zapret2"]}
    deadline = time.time() + 3
    while time.time() < deadline and runner.status()["running"]:
        time.sleep(0.02)
    assert runner.status()["running"] is False

    # ошибка запуска потока -> _thread сброшен, исключение проброшено
    class BadThread:
        def __init__(self, *a, **k):
            pass

        def start(self):
            raise RuntimeError("no threads")

    monkeypatch.setattr(upg.threading, "Thread", BadThread)
    state_path.unlink()
    with pytest.raises(RuntimeError, match="no threads"):
        runner.start(["zapret2"])
    assert runner._thread is None
