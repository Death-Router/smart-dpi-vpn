"""Тесты единого центра обновлений (app/upgrades.py)."""

from __future__ import annotations

import json
import subprocess

import pytest

from app import upgrades as up


class FakeControl:
    def __init__(self, version="v1.0.8", results=None):
        self._version = version
        self.calls = []
        self.results = results or {}

    def version(self):
        return {"version": self._version}

    def run_host(self, tool, args, timeout=None):
        self.calls.append((tool, list(args)))
        code, out, err = self.results.get(tool, (0, "", ""))
        return subprocess.CompletedProcess([tool, *args], code, out, err)


class FakeXray:
    def __init__(self, version="1.14.9", installed=True):
        self._version = version
        self._installed = installed

    def versions(self):
        return {
            "engine": "sing-box",
            "version": self._version,
            "installed": self._installed,
            "transport": "vless",
            "active": "LTE#4",
        }


class FakeUpdater:
    def __init__(self, result=None, error=None, log=None):
        self.result = result if result is not None else {"to": "v1.0.9"}
        self.error = error
        self.log = log if log is not None else ["скачивание", "установка"]
        self.force = False
        self.started = False

    def start(self, tag=None, *, force=False):
        self.force = force
        self.started = True
        return None

    def status(self):
        return {
            "running": False,
            "result": None if self.error else self.result,
            "error": str(self.error) if self.error else None,
            "log": list(self.log),
        }


class FakeAwgUpdater:
    def __init__(self):
        self.started = None

    def start(self, tools_tag, go_tag, tools_sha):
        self.started = (tools_tag, go_tag, tools_sha)

    def status(self):
        return {"running": False, "result": "awg v3.1.20260812", "error": None}


def test_check_project_reports_update(monkeypatch):
    monkeypatch.setattr(up, "_project_revision", lambda: "abc1234")
    monkeypatch.setattr(
        up,
        "_latest_project_commit",
        lambda: {"sha": "abc1234deadbeef", "short": "abc1234", "message": "fix: x"},
    )
    item = up.check_project()
    assert item["update_available"] is False
    assert item["latest"] == "abc1234"

    monkeypatch.setattr(
        up,
        "_latest_project_commit",
        lambda: {"sha": "fff0000deadbeef", "short": "fff0000", "message": "feat: y"},
    )
    item = up.check_project()
    assert item["update_available"] is True
    assert item["detail"] == "feat: y"


def test_check_project_unknown_revision(monkeypatch):
    monkeypatch.setattr(up, "_project_revision", lambda: "unknown")
    monkeypatch.setattr(
        up,
        "_latest_project_commit",
        lambda: {"sha": "abc1234deadbeef", "short": "abc1234", "message": "x"},
    )
    assert up.check_project()["update_available"] is True


def test_check_project_github_error(monkeypatch):
    def boom():
        raise up.UpgradeError("GitHub недоступен")

    monkeypatch.setattr(up, "_latest_project_commit", boom)
    item = up.check_project()
    assert "GitHub" in item["error"]


def test_check_zapret2(monkeypatch):
    def fake_check(current):
        return {
            "current": current,
            "latest": "v1.0.9",
            "update_available": True,
            "published_at": "2026-12-01",
        }

    monkeypatch.setattr("app.update.check_updates", fake_check)
    item = up.check_zapret2(FakeControl(version="v1.0.8"))
    assert item["current"] == "v1.0.8"
    assert item["latest"] == "v1.0.9"
    assert item["update_available"] is True


def test_check_awg(monkeypatch):
    def fake_check(control):
        return {
            "tools": {"installed": "v3.1.20260101", "latest": "v3.1.20260812",
                      "update_available": True},
            "go": {"installed": "v3.1.20260101", "latest": "v3.1.20261116",
                   "update_available": True},
            "error": None,
        }

    monkeypatch.setattr("app.awg_update.check", fake_check)
    item = up.check_awg(FakeControl())
    assert item["update_available"] is True
    assert "v3.1.20260812" in item["latest"]


def test_check_vless(monkeypatch):
    monkeypatch.setattr(up, "_latest_singbox", lambda: "1.16.0")
    item = up.check_vless(FakeXray(version="1.14.9"))
    assert item["current"] == "1.14.9"
    assert item["latest"] == "1.16.0"
    assert item["update_available"] is True

    monkeypatch.setattr(up, "_latest_singbox", lambda: "1.14.9")
    assert up.check_vless(FakeXray(version="1.14.9"))["update_available"] is False


def test_check_smartdns(monkeypatch):
    monkeypatch.setattr(up, "_latest_smartdns", lambda: {
        "tag": "Release48.5", "digest": "a" * 64, "url": "u",
    })
    control = FakeControl(results={"cat": (0, "Release48.5\n", "")})
    item = up.check_smartdns(control)
    assert item["current"] == "Release48.5" and item["latest"] == "Release48.5"
    assert item["update_available"] is False
    assert item["detail"] == "DNS-ядро SmartDNS"

    monkeypatch.setattr(up, "_latest_smartdns", lambda: {
        "tag": "Release49.0", "digest": "b" * 64, "url": "u",
    })
    item = up.check_smartdns(FakeControl(results={"cat": (1, "", "no file")}))
    assert item["current"] == "не установлен" and item["update_available"] is True
    assert item["detail"] == "не установлен"
    item = up.check_smartdns(FakeControl(results={"cat": (0, "Release48.5\n", "")}))
    assert item["update_available"] is True
    monkeypatch.setattr(up, "_latest_smartdns",
                        lambda: (_ for _ in ()).throw(up.UpgradeError("gh")))
    assert up.check_smartdns(control)["error"] == "gh"


def test_check_all_returns_components(monkeypatch):
    monkeypatch.setattr(up, "check_project", lambda: {"id": "project"})
    monkeypatch.setattr(up, "check_zapret2", lambda c: {"id": "zapret2"})
    monkeypatch.setattr(up, "check_awg", lambda c: {"id": "awg"})
    monkeypatch.setattr(up, "check_vless", lambda x: {"id": "vless"})
    monkeypatch.setattr(up, "check_smartdns", lambda c: {"id": "smartdns"})
    data = up.check_all(FakeControl(), FakeXray())
    assert [item["id"] for item in data["items"]] == [
        "project", "zapret2", "awg", "vless", "smartdns"
    ]
    assert data["checked_at"]


def test_check_cache_roundtrip_and_summary(tmp_path, monkeypatch):
    path = tmp_path / "upgrades_check.json"
    monkeypatch.setattr(up, "CHECK_CACHE_PATH", path)
    assert up.load_check_cache() == (None, 0.0)
    summary = up.check_cache_summary()
    assert summary["available"] is False and summary["count"] == 0
    data = {
        "items": [
            {"id": "project", "update_available": True},
            {"id": "vless", "update_available": False},
            {"id": "awg", "error": "timeout"},
        ],
        "checked_at": "2026-12-30T04:00:00+00:00",
    }
    assert up.save_check_cache(data, 1000.0) == 1000.0
    loaded, at = up.load_check_cache()
    assert loaded == data and at == 1000.0
    summary = up.check_cache_summary()
    assert summary["available"] is True and summary["count"] == 1
    assert summary["checked_at"] == "2026-12-30T04:00:00+00:00"
    assert isinstance(summary["age_sec"], int)
    path.write_text("{broken", encoding="utf-8")
    assert up.load_check_cache() == (None, 0.0)
    path.write_text(json.dumps({"data": []}), encoding="utf-8")
    assert up.load_check_cache() == (None, 0.0)
    path.write_text(json.dumps({"at": "bad", "data": {"items": []}}), encoding="utf-8")
    assert up.load_check_cache() == ({"items": []}, 0.0)
    monkeypatch.setattr(up, "CHECK_CACHE_PATH", tmp_path)
    assert up.save_check_cache(data, 123.0) == 123.0


def test_check_cache_summary_stale_after_finished_update(tmp_path, monkeypatch):
    state_path = tmp_path / "upgrades.json"
    cache_path = tmp_path / "upgrades_check.json"
    monkeypatch.setattr(up, "STATE_PATH", state_path)
    monkeypatch.setattr(up, "CHECK_CACHE_PATH", cache_path)
    data = {
        "items": [{"id": "project", "update_available": True}],
        "checked_at": "2026-12-30T04:00:00+00:00",
    }
    up.save_check_cache(data, 1000.0)
    assert up.check_cache_summary()["available"] is True

    # Обновление завершилось после проверки → старый кэш не красит кнопку.
    state_path.write_text(
        json.dumps({"finished_at": "1970-01-01T00:16:41+00:00"}),
        encoding="utf-8",
    )
    stale = up.check_cache_summary()
    assert stale["available"] is False and stale["count"] == 0
    assert stale["stale"] is True

    # Проверка была уже после завершения обновления → кэш актуален.
    state_path.write_text(
        json.dumps({"finished_at": "1970-01-01T00:16:39"}),
        encoding="utf-8",
    )
    assert up.check_cache_summary()["available"] is True

    # Битый/невалидный state не ломает сводку.
    state_path.write_text("{broken", encoding="utf-8")
    assert up.check_cache_summary()["available"] is True
    state_path.write_text(json.dumps({"finished_at": "bad-date"}), encoding="utf-8")
    assert up.check_cache_summary()["available"] is True
    state_path.write_text(json.dumps({"finished_at": None}), encoding="utf-8")
    assert up.check_cache_summary()["available"] is True


def test_runner_nightly_check_logs_and_saves_cache(tmp_path, monkeypatch):
    runner = make_runner(tmp_path, monkeypatch)
    cache_path = tmp_path / "upgrades_check.json"
    monkeypatch.setattr(up, "CHECK_CACHE_PATH", cache_path)
    monkeypatch.setattr(up, "check_all", lambda control, xray: {
        "items": [{"id": "project", "label": "Проект",
                   "current": "abc1234", "latest": "def5678",
                   "update_available": True, "detail": "", "error": None}],
        "checked_at": "2026-12-30T04:00:00+00:00",
    })
    data = runner.nightly_check()
    assert data["items"][0]["update_available"] is True
    assert cache_path.is_file()
    assert up.check_cache_summary()["available"] is True
    logs = runner.status()["log"]
    assert any("GitHub" in line for line in logs)
    assert any("Проект" in line for line in logs)

    # ошибка проверки не попадает в кэш для красной кнопки
    cache_path.unlink()
    monkeypatch.setattr(up, "check_all", lambda control, xray: {
        "items": [{"id": "vless", "error": "GitHub недоступен"}],
        "checked_at": "2026-12-30T04:01:00+00:00",
    })
    runner.nightly_check()
    assert not cache_path.exists()
    assert up.check_cache_summary()["available"] is False
    monkeypatch.setattr(up, "check_all", lambda control, xray: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError, match="boom"):
        runner.nightly_check()
    assert any("Не удалось проверить GitHub" in line for line in runner.status()["log"])


def make_runner(tmp_path, monkeypatch, control=None, updater=None):
    monkeypatch.setattr(up, "STATE_PATH", tmp_path / "upgrades.json")
    runner = up.UpgradeRunner(
        control or FakeControl(),
        updater or FakeUpdater(),
        FakeAwgUpdater(),
        FakeXray(),
    )
    return runner


def zapret_available(monkeypatch, available=True, latest="v1.0.9"):
    monkeypatch.setattr(
        "app.update.check_updates",
        lambda current: {
            "current": current,
            "latest": latest,
            "update_available": available,
            "published_at": "2026-12-01",
        },
    )


def test_runner_status_default(tmp_path, monkeypatch):
    runner = make_runner(tmp_path, monkeypatch)
    status = runner.status()
    assert status["running"] is False
    assert status["components"] == []


def test_runner_rejects_empty_list(tmp_path, monkeypatch):
    runner = make_runner(tmp_path, monkeypatch)
    with pytest.raises(up.UpgradeError):
        runner.start([])
    with pytest.raises(up.UpgradeError):
        runner.start(["nope"])


def test_runner_project_starts_systemd_unit(tmp_path, monkeypatch):
    monkeypatch.setattr(
        up,
        "check_project",
        lambda: {"current": "old", "update_available": True, "error": None},
    )
    monkeypatch.setattr(
        up,
        "_latest_project_commit",
        lambda: {"sha": "abc1234deadbeef", "short": "abc1234", "message": "x"},
    )
    control = FakeControl()
    runner = make_runner(tmp_path, monkeypatch, control=control)
    runner.start(["project"])
    runner._thread.join(timeout=10)
    status = runner.status()
    assert status["running"] is False
    assert status["project_update"] is True
    comp = status["components"][0]
    assert comp["state"] == "started"
    tool, args = control.calls[0]
    assert tool == "systemctl"
    tool, args = control.calls[-1]
    assert tool == "systemd-run"
    assert "--unit=smart-dpi-project-update" in args
    assert up.PROJECT_SCRIPT in args
    assert "abc1234deadbeef" in args
    # состояние сохранено на диск и переживёт перезапуск панели
    saved = json.loads(up.STATE_PATH.read_text(encoding="utf-8"))
    assert saved["project_update"] is True


def test_runner_vless_updates_engine_and_restarts_unit(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "_latest_singbox", lambda: "1.16.0")
    control = FakeControl()
    runner = make_runner(tmp_path, monkeypatch, control=control)
    runner.start(["vless"])
    runner._thread.join(timeout=10)
    status = runner.status()
    assert status["running"] is False
    assert status["components"][0]["state"] == "done"
    assert ("bash", [up.SINGBOX_INSTALL, "--ref", "1.16.0"]) in control.calls
    assert ("systemctl", ["restart", "vless-client"]) in control.calls


def test_runner_force_passes_force_to_zapret2(tmp_path, monkeypatch):
    updater = FakeUpdater()
    runner = make_runner(tmp_path, monkeypatch, updater=updater)
    runner.start(["zapret2"], force=True)
    runner._thread.join(timeout=10)
    assert updater.force is True
    assert runner.status()["force"] is True


def test_runner_awg_force_uses_latest_tags(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.awg_update.check",
        lambda control: {
            "tools": {
                "installed": "v1", "latest": "v2",
                "update_available": False, "sha256": "abc",
            },
            "go": {"installed": "g1", "latest": "g2", "update_available": False},
            "error": None,
        },
    )
    awg = FakeAwgUpdater()
    monkeypatch.setattr(up, "STATE_PATH", tmp_path / "upgrades.json")
    runner = up.UpgradeRunner(FakeControl(), FakeUpdater(), awg, FakeXray())
    runner.start(["awg"], force=True)
    runner._thread.join(timeout=10)
    assert awg.started == ("v2", "g2", "abc")


def test_runner_vless_skips_when_actual_without_force(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "_latest_singbox", lambda: "1.14.9")
    control = FakeControl()
    runner = make_runner(tmp_path, monkeypatch, control=control)
    runner.start(["vless"])
    runner._thread.join(timeout=10)
    assert control.calls == []
    comp = runner.status()["components"][0]
    assert comp["state"] == "skipped"
    assert comp["detail"] == "версия 1.14.9 актуальна"


def test_runner_vless_force_reinstalls_even_if_actual(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "_latest_singbox", lambda: "1.14.9")
    control = FakeControl()
    runner = make_runner(tmp_path, monkeypatch, control=control)
    runner.start(["vless"], force=True)
    runner._thread.join(timeout=10)
    assert ("bash", [up.SINGBOX_INSTALL, "--ref", "1.14.9"]) in control.calls


class SeqControl(FakeControl):
    """FakeControl с последовательными ответами run_host."""

    def __init__(self, responses):
        super().__init__()
        self._seq = list(responses)

    def run_host(self, tool, args, timeout=None):
        self.calls.append((tool, list(args)))
        code, out, err = self._seq.pop(0) if self._seq else (0, "", "")
        return subprocess.CompletedProcess([tool, *args], code, out, err)


def test_runner_smartdns_updates_and_restarts_service(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "_latest_smartdns", lambda: {
        "tag": "Release49.0", "digest": "c" * 64, "url": "u",
    })
    control = FakeControl(results={"cat": (0, "Release48.5\n", "")})
    runner = make_runner(tmp_path, monkeypatch, control=control)
    runner.start(["smartdns"])
    runner._thread.join(timeout=10)
    comp = runner.status()["components"][0]
    assert comp["state"] == "done" and comp["detail"] == "SmartDNS Release49.0"
    assert ("bash", [up.SMARTDNS_INSTALL, "--ref", "Release49.0",
                     "--sha256", "c" * 64]) in control.calls
    assert ("systemctl", ["restart", "smart-dns"]) in control.calls

    control = FakeControl(results={"cat": (0, "Release49.0\n", "")})
    runner = make_runner(tmp_path, monkeypatch, control=control)
    runner.start(["smartdns"])
    runner._thread.join(timeout=10)
    assert not any(tool in ("bash", "systemctl") for tool, _ in control.calls)
    assert runner.status()["components"][0]["state"] == "skipped"

    monkeypatch.setattr(up, "_latest_smartdns", lambda: {
        "tag": "Release49.0", "digest": "", "url": "u",
    })
    control = FakeControl(results={"cat": (0, "Release48.5\n", "")})
    runner = make_runner(tmp_path, monkeypatch, control=control)
    runner.start(["smartdns"], force=True)
    runner._thread.join(timeout=10)
    assert runner.status()["components"][0]["state"] == "error"


def test_runner_vless_falls_back_to_source_installer(tmp_path, monkeypatch):
    """install.sh ещё не переустанавливали → берём install-vless.sh из исходников."""
    monkeypatch.setattr(up, "_latest_singbox", lambda: "1.14.10")
    control = SeqControl([
        (1, "", "bash: /usr/local/sbin/install-vless.sh: No such file or directory"),
        (0, "ok", ""),
        (0, "", ""),
    ])
    runner = make_runner(tmp_path, monkeypatch, control=control)
    runner.start(["vless"])
    runner._thread.join(timeout=10)
    comp = runner.status()["components"][0]
    assert comp["state"] == "done"
    assert ("bash", [up.SINGBOX_INSTALL_SRC, "--ref", "1.14.10"]) in control.calls


def test_runner_zapret2_and_awg(tmp_path, monkeypatch):
    zapret_available(monkeypatch)
    monkeypatch.setattr(
        "app.awg_update.check",
        lambda control: {
            "tools": {
                "installed": "v1", "latest": "v2",
                "update_available": True, "sha256": "abc",
            },
            "go": {"installed": "g1", "latest": "g2", "update_available": False},
            "error": None,
        },
    )
    runner = make_runner(tmp_path, monkeypatch)
    runner.start(["zapret2", "awg"])
    runner._thread.join(timeout=10)
    status = runner.status()
    assert status["running"] is False
    states = {item["id"]: item["state"] for item in status["components"]}
    assert states == {"zapret2": "done", "awg": "done"}


def test_runner_streams_component_log(tmp_path, monkeypatch):
    zapret_available(monkeypatch)
    updater = FakeUpdater(log=["шаг 1", "шаг 2"])
    runner = make_runner(tmp_path, monkeypatch, updater=updater)
    runner.start(["zapret2"])
    runner._thread.join(timeout=10)
    log = "\n".join(runner.status()["log"])
    assert "[zapret2] шаг 1" in log
    assert "[zapret2] шаг 2" in log


def test_runner_continues_after_component_error(tmp_path, monkeypatch):
    """Ошибка VLESS не должна отменять обновление проекта из той же пачки."""
    zapret_available(monkeypatch)
    monkeypatch.setattr(up, "_latest_singbox", lambda: "1.16.0")
    updater = FakeUpdater(error=up.UpgradeError("скачивание не удалось"))
    runner = make_runner(tmp_path, monkeypatch, updater=updater)
    runner.start(["zapret2", "vless"])
    runner._thread.join(timeout=10)
    status = runner.status()
    assert status["running"] is False
    assert "скачивание" in status["error"]
    states = {item["id"]: item["state"] for item in status["components"]}
    assert states["zapret2"] == "error"
    assert states["vless"] == "done"


def test_runner_rejects_apply_while_project_restarting(tmp_path, monkeypatch):
    """Пока идёт обновление проекта, новый запуск не должен затирать флаг."""
    make_runner(tmp_path, monkeypatch)
    up.STATE_PATH.write_text(
        json.dumps({"running": False, "project_update": True}),
        encoding="utf-8",
    )
    runner = up.UpgradeRunner(FakeControl(), FakeUpdater(), FakeAwgUpdater(), FakeXray())
    with pytest.raises(up.UpgradeError, match="обновление проекта уже выполняется"):
        runner.start(["vless"])


def test_runner_zapret2_skips_when_actual(tmp_path, monkeypatch):
    zapret_available(monkeypatch, available=False)
    updater = FakeUpdater()
    runner = make_runner(tmp_path, monkeypatch, updater=updater)
    runner.start(["zapret2"])
    runner._thread.join(timeout=10)
    comp = runner.status()["components"][0]
    assert comp["state"] == "skipped"
    assert "актуальна" in comp["detail"]
    assert updater.started is False
    assert runner.status()["error"] is None


def test_latest_smartdns_and_installed_version_edges(monkeypatch):
    monkeypatch.setattr(up, "_get_json", lambda url: {
        "tag_name": "Release49.0",
        "assets": [
            "junk",
            {"name": "other", "browser_download_url": "x"},
            {"name": up.SMARTDNS_ASSET, "digest": "sha256:AbC",
             "browser_download_url": "https://dl"},
        ],
    })
    info = up._latest_smartdns()
    assert info == {"tag": "Release49.0", "digest": "abc", "url": "https://dl"}

    monkeypatch.setattr(up, "_get_json", lambda url: {"tag_name": "", "assets": []})
    with pytest.raises(up.UpgradeError, match="GitHub"):
        up._latest_smartdns()

    monkeypatch.setattr(up, "_get_json", lambda url: {"tag_name": "Release1", "assets": []})
    assert up._latest_smartdns() == {"tag": "Release1", "digest": "", "url": ""}

    class NoRun(FakeControl):
        def run_host(self, tool, args, timeout=None):
            raise RuntimeError("no host")

    assert up._installed_smartdns_version(NoRun()) == ""


def test_runner_clear_project_update_save_error(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "STATE_PATH", tmp_path / "upgrades.json")
    up.STATE_PATH.write_text(
        json.dumps({"project_update": True, "components": [
            {"id": "project", "state": "started"}]}),
        encoding="utf-8",
    )
    runner = up.UpgradeRunner(FakeControl(), FakeUpdater(), FakeAwgUpdater(), FakeXray())
    monkeypatch.setattr(
        runner, "_save",
        lambda data: (_ for _ in ()).throw(OSError("disk full")),
    )
    runner.clear_project_update()  # ошибка сохранения проглатывается


def test_runner_run_outer_error_and_started_with_errors(tmp_path, monkeypatch):
    runner = make_runner(tmp_path, monkeypatch)
    monkeypatch.setattr(
        runner, "_set_component",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("outer boom")),
    )
    runner._run(["zapret2"])
    assert runner.status()["error"] == "outer boom"

    runner2 = make_runner(tmp_path / "second", monkeypatch)
    monkeypatch.setattr(
        runner2, "_run_component",
        lambda cid, force=False: (_ for _ in ()).throw(RuntimeError("vless boom")),
    )
    monkeypatch.setattr(
        runner2, "_run_project", lambda force=False: ("started", "перезапущен"),
    )
    runner2._run(["vless", "project"])
    assert "vless: vless boom" in runner2.status()["error"]


def test_runner_component_restart_and_install_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "_latest_singbox", lambda: "1.16.0")

    class RestartFailControl(FakeControl):
        def run_host(self, tool, args, timeout=None):
            self.calls.append((tool, list(args)))
            if tool == "systemctl":
                raise RuntimeError("restart fail")
            return subprocess.CompletedProcess([tool, *args], 0, "", "")

    runner = make_runner(tmp_path, monkeypatch, control=RestartFailControl())
    state, detail = runner._run_component("vless", force=True)
    assert state == "done" and "1.16.0" in detail

    monkeypatch.setattr(up, "_latest_smartdns", lambda: {
        "tag": "Release49.0", "digest": "c" * 64, "url": "u",
    })

    class SmartInstallFail(FakeControl):
        def run_host(self, tool, args, timeout=None):
            self.calls.append((tool, list(args)))
            if "bash" in tool:
                return subprocess.CompletedProcess([tool, *args], 1, "install failed\n", "")
            return subprocess.CompletedProcess([tool, *args], 0, "", "")

    runner2 = make_runner(tmp_path / "s1", monkeypatch, control=SmartInstallFail())
    with pytest.raises(up.UpgradeError, match="install failed"):
        runner2._run_component("smartdns", force=True)

    class SmartRestartFail(FakeControl):
        def run_host(self, tool, args, timeout=None):
            self.calls.append((tool, list(args)))
            if tool == "systemctl":
                raise RuntimeError("restart fail")
            return subprocess.CompletedProcess([tool, *args], 0, "", "")

    runner3 = make_runner(tmp_path / "s2", monkeypatch, control=SmartRestartFail())
    state, detail = runner3._run_component("smartdns", force=True)
    assert state == "done" and "Release49.0" in detail


def test_runner_zapret2_and_awg_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(up.time, "sleep", lambda _s: None)
    times = iter([0.0, 0.0, 2000.0])
    monkeypatch.setattr(up.time, "time", lambda: next(times))
    runner = make_runner(tmp_path / "z", monkeypatch)
    runner.updater = type("RunningUpdater", (), {
        "start": lambda self, tag=None, force=False: None,
        "status": lambda self: {"running": True, "log": []},
    })()
    with pytest.raises(up.UpgradeError, match="zapret2"):
        runner._run_zapret2()

    times2 = iter([0.0, 0.0, 2000.0])
    monkeypatch.setattr(up.time, "time", lambda: next(times2))
    monkeypatch.setattr(
        "app.awg_update.check",
        lambda control: {
            "tools": {"installed": "v1", "latest": "v2",
                      "update_available": True, "sha256": "a" * 64},
            "go": {"installed": "g1", "latest": "g2", "update_available": False},
            "error": None,
        },
    )
    runner2 = make_runner(tmp_path / "a", monkeypatch)
    runner2.awg_updater = type("RunningAwg", (), {
        "start": lambda self, *a: None,
        "status": lambda self: {"running": True, "log": "line1\n"},
    })()
    with pytest.raises(up.UpgradeError, match="AWG"):
        runner2._run_awg()


def test_runner_awg_skips_when_actual(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.awg_update.check",
        lambda control: {
            "tools": {
                "installed": "v2", "latest": "v2",
                "update_available": False, "sha256": "abc",
            },
            "go": {"installed": "g2", "latest": "g2", "update_available": False},
            "error": None,
        },
    )
    awg = FakeAwgUpdater()
    runner = make_runner(tmp_path, monkeypatch)
    runner.awg_updater = awg
    runner.start(["awg"])
    runner._thread.join(timeout=10)
    comp = runner.status()["components"][0]
    assert comp["state"] == "skipped"
    assert awg.started is None


def test_runner_project_skips_when_actual(tmp_path, monkeypatch):
    monkeypatch.setattr(
        up,
        "check_project",
        lambda: {"current": "abc1234", "update_available": False, "error": None},
    )
    control = FakeControl()
    runner = make_runner(tmp_path, monkeypatch, control=control)
    runner.start(["project"])
    runner._thread.join(timeout=10)
    comp = runner.status()["components"][0]
    assert comp["state"] == "skipped"
    assert "актуальна" in comp["detail"]
    assert control.calls == []


def test_revision_from_archive_is_shortened(monkeypatch):
    from app.version import revision

    monkeypatch.setenv("APP_REVISION", "46ab860bba5780af58cded5a2d083aa68fdeae0d")
    assert revision() == "46ab860"
    monkeypatch.setenv("APP_REVISION", "unknown")
    assert revision() == "unknown"
    monkeypatch.delenv("APP_REVISION", raising=False)
    assert revision() == ""


def test_clear_project_update_after_panel_restart(tmp_path, monkeypatch):
    runner = make_runner(tmp_path, monkeypatch)
    runner._save({
        "running": False,
        "project_update": True,
        "finished_at": "2026-12-14T12:05:10+00:00",
        "components": [{
            "id": "project", "label": "Проект",
            "state": "started", "detail": "обновление идёт, панель перезапустится",
        }],
        "log": ["начало: project"],
    })
    runner.clear_project_update()
    state = runner.status()
    assert state["project_update"] is False
    assert any("панель перезапущена" in line for line in state["log"])
    # после перезапуска строка проекта завершена, а не «started» навсегда
    comp = state["components"][0]
    assert comp["state"] == "done"
    assert comp["detail"] == "панель перезапущена"
    assert state["finished_at"] == state["project_restarted_at"]


def test_clear_project_update_noop_without_flag(tmp_path, monkeypatch):
    runner = make_runner(tmp_path, monkeypatch)
    runner._save({"running": False, "components": [], "log": []})
    path = tmp_path / "upgrades.json"
    before = path.read_text(encoding="utf-8")
    runner.clear_project_update()
    assert path.read_text(encoding="utf-8") == before


def test_status_heals_stale_project_started(tmp_path, monkeypatch):
    """Старый файл состояния: project_update=false, но строка проекта «started»."""
    runner = make_runner(tmp_path, monkeypatch)
    runner._save({
        "running": False,
        "project_update": False,
        "finished_at": "2026-12-14T15:12:50+00:00",
        "project_restarted_at": "2026-12-14T15:13:53+00:00",
        "components": [{
            "id": "project", "label": "Проект",
            "state": "started", "detail": "обновление идёт, панель перезапустится",
        }],
        "log": ["начало: project"],
    })
    state = runner.status()
    comp = state["components"][0]
    assert comp["state"] == "done"
    assert comp["detail"] == "панель перезапущена"
    assert state["finished_at"] == "2026-12-14T15:13:53+00:00"
