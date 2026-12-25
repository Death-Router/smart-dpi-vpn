"""Покрытие вспомогательных модулей: healthcheck, serve, validator, control, backups, config_store."""
from __future__ import annotations

import os
import subprocess
import sys
import types

import pytest

from app import backups, healthcheck, serve
from app.config_store import ConfigError, ConfigNotFound, ConfigStore
from app.control import ControlError, ServiceControl, Settings
from app.validator import DryRunError, DryRunValidator


def cp(returncode: int = 0, stdout: str = "", stderr: str = ""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


# --- healthcheck -----------------------------------------------------------

def test_healthcheck_url_main_success_and_errors(monkeypatch, capsys):
    assert healthcheck.health_url({}) == "http://127.0.0.1:8080/api/health"
    assert healthcheck.health_url(
        {"WEB_CONTAINER_PORT": "9000", "WEB_TLS_CERT": "/c.crt"}
    ) == "https://127.0.0.1:9000/api/health"

    class Resp:
        def __init__(self, status):
            self.status = status

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    seen = {}

    def fake_urlopen(url, **kwargs):
        seen["url"] = url
        seen["kwargs"] = kwargs
        return Resp(200)

    monkeypatch.delenv("WEB_TLS_CERT", raising=False)
    monkeypatch.delenv("WEB_CONTAINER_PORT", raising=False)
    monkeypatch.setattr(healthcheck.urllib.request, "urlopen", fake_urlopen)
    assert healthcheck.main() == 0
    assert seen["url"] == "http://127.0.0.1:8080/api/health" and "context" not in seen["kwargs"]

    monkeypatch.setenv("WEB_TLS_CERT", "/x.crt")
    monkeypatch.setenv("WEB_CONTAINER_PORT", "8443")
    assert healthcheck.main() == 0
    assert seen["url"].startswith("https://127.0.0.1:8443") and "context" in seen["kwargs"]

    monkeypatch.setattr(healthcheck.urllib.request, "urlopen", lambda url, **kw: Resp(500))
    assert healthcheck.main() == 1

    def boom(*a, **k):
        raise OSError("connection refused")
    monkeypatch.setattr(healthcheck.urllib.request, "urlopen", boom)
    assert healthcheck.main() == 1
    assert "healthcheck: connection refused" in capsys.readouterr().err


# --- serve -----------------------------------------------------------------

def test_serve_uvicorn_options_and_main(monkeypatch):
    assert serve.uvicorn_options({}) == {"host": "0.0.0.0", "port": 8080}
    assert serve.uvicorn_options({
        "WEB_HOST": "127.0.0.1", "WEB_CONTAINER_PORT": "9001",
        "WEB_TLS_CERT": "/c", "WEB_TLS_KEY": "/k",
    }) == {"host": "127.0.0.1", "port": 9001, "ssl_certfile": "/c", "ssl_keyfile": "/k"}
    with pytest.raises(ValueError):
        serve.uvicorn_options({"WEB_CONTAINER_PORT": "abc"})
    with pytest.raises(ValueError):
        serve.uvicorn_options({"WEB_CONTAINER_PORT": "70000"})
    with pytest.raises(ValueError, match="вместе"):
        serve.uvicorn_options({"WEB_TLS_CERT": "/c"})

    calls = {}
    fake_uvicorn = types.SimpleNamespace(
        run=lambda app, **kw: calls.update(app=app, kw=kw)
    )
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.setenv("WEB_HOST", "127.0.0.1")
    monkeypatch.setenv("WEB_CONTAINER_PORT", "9090")
    monkeypatch.delenv("WEB_TLS_CERT", raising=False)
    monkeypatch.delenv("WEB_TLS_KEY", raising=False)
    assert serve.main() == 0
    assert calls["app"] == "app.main:app" and calls["kw"] == {"host": "127.0.0.1", "port": 9090}

    monkeypatch.setenv("WEB_CONTAINER_PORT", "bad")
    assert serve.main() == 2


# --- validator -------------------------------------------------------------

class FakeValidatorControl:
    mode = "nsenter"

    def __init__(self, result=None, exc=None):
        self.result = result if result is not None else cp(0, "ok", "")
        self.exc = exc
        self.settings = types.SimpleNamespace(bin_path="/opt/zapret2/nfq2/nfqws2")
        self.calls: list[tuple[str, list[str]]] = []

    def run_host(self, tool, args, timeout=None):
        self.calls.append((tool, list(args)))
        if self.exc is not None:
            raise self.exc
        return self.result


def test_validator_dry_run_and_lua_paths():
    ctrl = FakeValidatorControl(cp(0, "dry ok", ""))
    v = DryRunValidator(ctrl, lib_path="/lib/zapret.lua")
    assert v.available is True
    res = v.validate(["FLOWOFFLOAD=none"], ["--filter-tcp=80", "--name=skip me", ""])
    assert res == {"ok": True, "skipped": False, "label": "nfqws2 --dry-run", "output": "dry ok"}
    tool, args = ctrl.calls[-1]
    assert tool == "/opt/zapret2/nfq2/nfqws2"
    assert args[0] == "--dry-run" and "--lua-init=@/lib/zapret.lua" in args
    assert "--filter-tcp=80" in args and "--name=skip me" not in args

    # если lib уже в global_lines — повторно не добавляем
    ctrl.calls.clear()
    v.validate(["--lua-init=@/lib/zapret.lua"], [])
    assert sum(1 for a in ctrl.calls[-1][1] if a.startswith("--lua-init=")) == 1

    res_lua = v.validate_lua(["FLOWOFFLOAD=none"])
    assert res_lua["label"].startswith("nfqws2 --intercept=0")
    assert "--intercept=0" in ctrl.calls[-1][1]

    # ненулевой код возврата -> DryRunError с выводом
    ctrl = FakeValidatorControl(cp(1, "out", "err text"))
    v = DryRunValidator(ctrl)
    with pytest.raises(DryRunError, match="err text"):
        v.validate([], [])
    ctrl = FakeValidatorControl(cp(1, "", ""))
    with pytest.raises(DryRunError, match="кодом 1"):
        DryRunValidator(ctrl).validate([], [])

    # битая строка опций (shlex)
    with pytest.raises(DryRunError, match="Некорректная строка"):
        DryRunValidator(FakeValidatorControl()).validate([], ['--filter-tcp="80'])

    # исключения запуска
    with pytest.raises(DryRunError, match="нет nsenter"):
        DryRunValidator(FakeValidatorControl(exc=ControlError("нет nsenter"))).validate([], [])
    with pytest.raises(DryRunError, match="Не удалось запустить"):
        DryRunValidator(FakeValidatorControl(exc=OSError("no exec"))).validate([], [])


def test_validator_unavailable_in_mock_mode():
    class MockControl:
        mode = "mock"
        settings = types.SimpleNamespace(bin_path="x")

    v = DryRunValidator(MockControl(), lib_path="/x")
    assert v.available is False
    res = v.validate([], ["--filter-tcp=80"])
    assert res["skipped"] is True and res["ok"] is True
    res_lua = v.validate_lua([])
    assert res_lua["skipped"] is True and res_lua["ok"] is True


# --- control ---------------------------------------------------------------

def test_control_settings_validation(monkeypatch):
    def clean():
        for key in ("ZAPRET_SERVICE", "CONTROL_MODE", "NSENTER_TARGET",
                    "CONTROL_TIMEOUT", "ZAPRET_BIN"):
            monkeypatch.delenv(key, raising=False)

    cases = [
        ({"ZAPRET_SERVICE": "-bad"}, "Некорректное имя сервиса"),
        ({"CONTROL_MODE": "weird"}, "Неизвестный CONTROL_MODE"),
        ({"NSENTER_TARGET": "abc"}, "NSENTER_TARGET"),
        ({"CONTROL_TIMEOUT": "abc"}, "CONTROL_TIMEOUT"),
        ({"CONTROL_TIMEOUT": "0"}, "CONTROL_TIMEOUT"),
    ]
    for env, match in cases:
        clean()
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        with pytest.raises(ValueError, match=match):
            Settings.from_env()
    clean()
    settings = Settings.from_env()
    assert settings.service == "zapret2" and settings.mode == "auto"


def test_control_resolve_auto_without_tools(monkeypatch):
    monkeypatch.setattr("app.control.shutil.which", lambda name: None)
    settings = Settings(service="zapret2", mode="auto", nsenter_target="1",
                        timeout=5.0, bin_path="/bin/true")
    with pytest.raises(ValueError, match="CONTROL_MODE=auto"):
        settings.resolve_mode()
    monkeypatch.setattr("app.control.shutil.which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr("app.control._host_systemd_visible", lambda: False)
    assert settings.resolve_mode() == "systemctl"
    monkeypatch.setattr("app.control._host_systemd_visible", lambda: True)
    assert settings.resolve_mode() == "nsenter"
    assert "app.control._host_systemd_visible"  # непрозрачный no-op для линтера


def test_control_nsenter_status_logs_version_action(monkeypatch):
    settings = Settings(service="zapret2", mode="nsenter", nsenter_target="1",
                        timeout=5.0, bin_path="/opt/zapret2/nfq2/nfqws2")
    ctrl = ServiceControl(settings)
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[-1] == "--version" or (len(cmd) > 1 and cmd[-2:] == ["nfqws2", "--version"]):
            return cp(0, "nfqws2 v1.2.3\n", "")
        if "-u" in cmd:
            return cp(0, "line1\nline2\n", "")
        if "show" in cmd:
            return cp(0, "ActiveState=active\nSubState=running\nUnitFileState=enabled\n"
                         "ActiveEnterTimestamp=now\n", "")
        return cp(0, "", "")

    monkeypatch.setattr("app.control.subprocess.run", fake_run)
    st = ctrl.status()
    assert st["state"] == "active" and st["sub_state"] == "running" and st["active_since"] == "now"
    assert calls[-1][0] == "nsenter" and "systemctl" in calls[-1]
    logs = ctrl.logs(5000)  # обрезается до 2000
    assert logs["lines"] == ["line1", "line2"]
    assert "2000" in calls[-1]
    ver = ctrl.version()
    assert ver["version"] == "v1.2.3"
    res = ctrl.action("restart")
    assert res["state"] == "active"
    with pytest.raises(ControlError, match="Недопустимое действие"):
        ctrl.action("reload")

    # status с ошибкой systemctl -> unknown + error
    monkeypatch.setattr("app.control.subprocess.run",
                        lambda cmd, **kw: cp(1, "", "unit not found"))
    st = ctrl.status()
    assert st["state"] == "unknown" and st["error"] == "unit not found"
    # logs с ошибкой -> ControlError
    monkeypatch.setattr("app.control.subprocess.run", lambda cmd, **kw: cp(1, "", ""))
    with pytest.raises(ControlError, match="journalctl"):
        ctrl.logs(5)
    # version с ошибкой -> ControlError
    with pytest.raises(ControlError, match="версию"):
        ctrl.version()
    # action с ошибкой -> ControlError
    monkeypatch.setattr("app.control.subprocess.run",
                        lambda cmd, **kw: cp(1, "", "restart fail"))
    with pytest.raises(ControlError, match="restart fail"):
        ctrl.action("restart")

    # ошибки запуска subprocess
    def no_file(cmd, **kw):
        raise FileNotFoundError("no nsenter")
    monkeypatch.setattr("app.control.subprocess.run", no_file)
    with pytest.raises(ControlError, match="Не найден исполняемый файл"):
        ctrl.status()

    def timeout(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 5)
    monkeypatch.setattr("app.control.subprocess.run", timeout)
    with pytest.raises(ControlError, match="не завершилась"):
        ctrl.status()

    def os_err(cmd, **kw):
        raise OSError("boom")
    monkeypatch.setattr("app.control.subprocess.run", os_err)
    with pytest.raises(ControlError, match="Не удалось выполнить"):
        ctrl.status()


def test_control_mock_mode_logs_version_action():
    settings = Settings(service="zapret2", mode="mock", nsenter_target="1",
                        timeout=5.0, bin_path="/bin/true")
    ctrl = ServiceControl(settings)
    assert ctrl.logs(10)["lines"] == ["mock-режим: journalctl недоступен"]
    assert ctrl.version() == {"version": "v0.0.0-mock", "raw": "mock"}
    assert ctrl.action("start")["state"] == "active"
    assert ctrl.action("stop")["state"] == "inactive"
    assert ctrl.status()["mode"] == "mock"


# --- config_store ----------------------------------------------------------

def test_config_store_error_and_prune_paths(tmp_path, monkeypatch):
    missing = tmp_path / "nope"
    store = ConfigStore(str(missing))
    with pytest.raises(ConfigNotFound):
        store.read()
    with pytest.raises(ConfigNotFound):
        store.write("X=1\n")
    with pytest.raises(ConfigNotFound):
        store.backup()

    # каталог вместо файла -> ConfigError при чтении
    directory = tmp_path / "dirconfig"
    directory.mkdir()
    with pytest.raises(ConfigError, match="Не удалось прочитать"):
        ConfigStore(str(directory)).read()

    path = tmp_path / "config"
    path.write_text('NFQWS2_OPT="--name=a"\n', encoding="utf-8")
    store = ConfigStore(str(path), keep_backups=1)

    # слишком большой файл
    small = ConfigStore(str(path), max_bytes=5)
    with pytest.raises(ConfigError, match="слишком большой"):
        small.read()
    # нулевые байты и слишком большой объём при записи
    with pytest.raises(ConfigError, match="нулевые байты"):
        store.write("X\x00=1")
    with pytest.raises(ConfigError, match="Слишком большой"):
        ConfigStore(str(path), max_bytes=5).write('NFQWS2_OPT="--name=bigvalue"\n')

    name = store.backup()
    assert (tmp_path / name).is_file()
    assert store.backup()  # повторный бэкап (файлы с одинаковым timestamp получают суффикс)

    # старая резервная копия сверх лимита удаляется при записи (prune)
    old_backup = tmp_path / "config.bak.20000101-000000"
    old_backup.write_text("old\n", encoding="utf-8")
    old_ts = 946684800  # 2000-01-01, чтобы mtime был точно старше нового бэкапа
    os.utime(old_backup, (old_ts, old_ts))
    store.write('NFQWS2_OPT="--name=b"\n')
    assert not old_backup.exists()
    assert len(list(tmp_path.glob("config.bak.*"))) == 1


# --- backups ---------------------------------------------------------------

def test_backups_module_paths(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    backup_root = tmp_path / "backups"
    cfg_dir = tmp_path / "opt"
    cfg_dir.mkdir()
    (cfg_dir / "config").write_text('NFQWS2_OPT="--name=a"\n', encoding="utf-8")
    preset_trash = data_root / "managed" / "trash"
    list_backup = data_root / "lists" / ".backups"
    list_trash = data_root / "lists" / ".trash"
    for d in (preset_trash, list_backup, list_trash, backup_root):
        d.mkdir(parents=True)
    monkeypatch.setattr(backups, "HOST_ROOT", tmp_path)
    monkeypatch.setattr(backups, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(backups, "CONFIG_PATH", cfg_dir / "config")
    monkeypatch.setattr(backups, "DATA_ROOT", data_root)
    monkeypatch.setattr(backups, "PRESET_TRASH", preset_trash)
    monkeypatch.setattr(backups, "LIST_BACKUP", list_backup)
    monkeypatch.setattr(backups, "LIST_TRASH", list_trash)
    monkeypatch.setattr(backups, "BACKUP_ROOT", backup_root)

    (cfg_dir / "config.bak.20261225-010203").write_text("x\n", encoding="utf-8")
    (preset_trash / "20261225-010203-local@my-preset.txt").write_text("--filter-tcp=443\n", encoding="utf-8")
    (preset_trash / "20261225-010203-old-default.txt").write_text("--filter-tcp=80\n", encoding="utf-8")
    (preset_trash / "garbage.txt").write_text("x\n", encoding="utf-8")
    (list_backup / "hosts.txt.20261225-010203").write_text("a.com\n", encoding="utf-8")
    (list_backup / "junk.dat").write_text("x\n", encoding="utf-8")
    (list_trash / "20261225-010203-hosts.txt").write_text("b.com\n", encoding="utf-8")
    (list_trash / "junk.txt").write_text("x\n", encoding="utf-8")
    (backup_root / "data-20261225-010203.tar.gz").write_bytes(b"x")
    (backup_root / "config-20261225-010203").write_text("c\n", encoding="utf-8")
    (backup_root / "other.bin").write_bytes(b"x")
    (backup_root / "subdir").mkdir()

    listed = backups.list_backups()
    assert listed["config"][0]["name"] == "config.bak.20261225-010203"
    assert listed["preset_trash"] and listed["list_backups"] and listed["list_trash"]
    assert listed["data"][0]["name"] == "data-20261225-010203.tar.gz"
    assert listed["config_archives"][0]["name"] == "config-20261225-010203"
    assert listed["backup_root"] == (str(backup_root).replace(str(tmp_path), "", 1) or str(backup_root))

    # путь вне каталога
    with pytest.raises(backups.BackupError, match="Некорректное имя"):
        backups.read_config_backup("../etc/passwd")
    assert backups.read_config_backup("config.bak.20261225-010203") == "x\n"
    with pytest.raises(backups.BackupError, match="не найден"):
        backups.read_config_backup("config.bak.20000101-000000")
    with pytest.raises(backups.BackupError, match="Некорректное имя"):
        backups.read_config_archive("bad")
    assert backups.read_config_archive("config-20261225-010203") == "c\n"
    with pytest.raises(backups.BackupError, match="не найден"):
        backups.read_config_archive("config-20000101-000000")

    # create_config_backup
    info = backups.create_config_backup()
    assert info["name"].startswith("config.bak.")
    with pytest.raises(backups.BackupError):
        backups.create_config_backup(ConfigStore(str(tmp_path / "missing")))

    # restore_preset
    saved = {}
    monkeypatch.setattr(backups, "preset_path",
                        lambda name, set_id: tmp_path / "presets" / set_id / (name + ".txt"))
    def fake_save(name, content, set_id="local"):
        saved["args"] = (name, content, set_id)
    monkeypatch.setattr(backups, "save_preset", fake_save)
    res = backups.restore_preset("20261225-010203-local@my-preset.txt")
    assert res == {"restored": "local/my-preset"}
    assert saved["args"] == ("my-preset", "--filter-tcp=443\n", "local")
    res = backups.restore_preset("20261225-010203-old-default.txt")
    assert res == {"restored": "local/old-default"}
    with pytest.raises(backups.BackupError, match="Некорректное имя файла корзины"):
        backups.restore_preset("garbage.txt")
    # цель уже существует
    existing = tmp_path / "presets" / "local" / "my-preset.txt"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_text("x", encoding="utf-8")
    with pytest.raises(backups.BackupError, match="уже существует"):
        backups.restore_preset("20261225-010203-local@my-preset.txt")
    # ошибка save_preset -> BackupError
    monkeypatch.setattr(backups, "save_preset",
                        lambda *a, **k: (_ for _ in ()).throw(backups.PresetError("bad preset")))
    with pytest.raises(backups.BackupError, match="bad preset"):
        backups.restore_preset("20261225-010203-old-default.txt")

    # restore_list
    saved_lists = {}
    monkeypatch.setattr(backups, "save_list",
                        lambda name, content, force=False: saved_lists.update(
                            name=name, content=content, force=force))
    assert backups.restore_list("backup", "hosts.txt.20261225-010203") == {"restored": "hosts.txt"}
    assert saved_lists == {"name": "hosts.txt", "content": "a.com\n", "force": True}
    assert backups.restore_list("trash", "20261225-010203-hosts.txt") == {"restored": "hosts.txt"}
    with pytest.raises(backups.BackupError, match="Неизвестный тип"):
        backups.restore_list("nope", "x")
    with pytest.raises(backups.BackupError, match="Некорректное имя файла"):
        backups.restore_list("backup", "junk.dat")
    monkeypatch.setattr(backups, "save_list",
                        lambda *a, **k: (_ for _ in ()).throw(backups.ListError("list fail")))
    with pytest.raises(backups.BackupError, match="list fail"):
        backups.restore_list("backup", "hosts.txt.20261225-010203")
