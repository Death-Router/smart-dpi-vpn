import subprocess
import time

import pytest

from app import awg_update


class FakeControl:
    def __init__(self, log_path=None, rc=0):
        self.log_path = log_path
        self.rc = rc
        self.calls = []

    def run_host(self, tool, args, timeout=None):
        self.calls.append((tool, list(args)))
        if tool == "awg":
            return subprocess.CompletedProcess(args, 0, "amneziawg-tools v3.1.20260812 - https://amnezia.org\n", "")
        if tool == "amneziawg-go":
            return subprocess.CompletedProcess(args, 0, "amneziawg-go v3.1.20261116\n", "")
        if self.log_path is not None:
            with open(self.log_path, "a", encoding="utf-8") as handle:
                handle.write("шаг: обновление\n")
        return subprocess.CompletedProcess(args, self.rc, "ok", "boom" if self.rc else "")


@pytest.mark.parametrize(
    "text,expected",
    [
        ("amneziawg-tools v3.1.20260812 - https://amnezia.org", (3, 1, 20260812)),
        ("amneziawg-go v3.1.20261116", (3, 1, 20261116)),
        ("no version here", ()),
    ],
)
def test_version_tuple(text, expected):
    assert awg_update._version_tuple(text) == expected


def test_installed_versions():
    control = FakeControl()
    result = awg_update.installed_versions(control)
    assert result["tools"] == "v3.1.20260812"
    assert result["go"] == "v3.1.20261116"
    assert result["error"] is None


def test_check_reports_update(monkeypatch):
    monkeypatch.setattr(
        awg_update,
        "_tools_release",
        lambda: {"tag": "v3.1.20261201", "sha256": "a" * 64, "size": 100},
    )
    monkeypatch.setattr(awg_update, "_go_latest_tag", lambda: "v3.1.20261202")
    data = awg_update.check(FakeControl())
    assert data["tools"]["installed"] == "v3.1.20260812"
    assert data["tools"]["update_available"] is True
    assert data["tools"]["sha256"] == "a" * 64
    assert data["go"]["latest"] == "v3.1.20261202"
    assert data["go"]["update_available"] is True


def test_check_no_update_when_same(tmp_path, monkeypatch):
    monkeypatch.setattr(
        awg_update,
        "_tools_release",
        lambda: {"tag": "v3.1.20260812", "sha256": "", "size": 0},
    )
    monkeypatch.setattr(awg_update, "_go_latest_tag", lambda: "v3.1.20261116")
    data = awg_update.check(FakeControl())
    assert data["tools"]["update_available"] is False
    assert data["go"]["update_available"] is False


def test_updater_runs_script_and_reports_ok(tmp_path):
    log_path = tmp_path / "awg-update.log"
    log_path.write_text("")
    control = FakeControl(log_path=log_path)
    updater = awg_update.AwgUpdater(control, log_path=log_path)
    updater.start("v3.1.20260901", "v3.1.20260902", "b" * 64)

    deadline = time.time() + 5
    while time.time() < deadline:
        status = updater.status()
        if not status["running"]:
            break
        time.sleep(0.05)

    status = updater.status()
    assert status["running"] is False
    assert status["result"] == "ok"
    assert "шаг: обновление" in status["log"]
    args = control.calls[-1][1]
    assert "--tools-tag" in args and "v3.1.20260901" in args
    assert "--go-tag" in args and "v3.1.20260902" in args
    assert "--tools-sha" in args


def test_updater_reports_failure(tmp_path):
    log_path = tmp_path / "awg-update.log"
    log_path.write_text("")
    updater = awg_update.AwgUpdater(FakeControl(log_path=log_path, rc=1), log_path=log_path)
    updater.start(None, "v3.1.20260902", None)
    deadline = time.time() + 5
    while time.time() < deadline and updater.status()["running"]:
        time.sleep(0.05)
    status = updater.status()
    assert status["result"] == "failed"
    assert "boom" in status["error"]


def test_start_requires_target(tmp_path):
    updater = awg_update.AwgUpdater(FakeControl(), log_path=tmp_path / "x.log")
    with pytest.raises(awg_update.AwgUpdateError):
        updater.start(None, None, None)


@pytest.mark.parametrize(
    "tools_tag,go_tag,tools_sha",
    [
        ("v3.1.20260901; rm -rf /", None, "b" * 64),
        ("v3.1.20260901", "v3.1.20260902$(id)", None),
        ("v3.1.20260901", None, "not-a-sha"),
        ("v3.1.20260901", None, "b" * 63),
        ("v3.1.20260901", None, None),
        (None, "v3.1.20260902", "b" * 64),
    ],
)
def test_start_rejects_untrusted_tags_and_sha(tmp_path, tools_tag, go_tag, tools_sha):
    updater = awg_update.AwgUpdater(FakeControl(), log_path=tmp_path / "x.log")
    with pytest.raises(awg_update.AwgUpdateError):
        updater.start(tools_tag, go_tag, tools_sha)
    assert updater.status()["running"] is False


def test_start_normalizes_valid_tag_and_sha(tmp_path):
    control = FakeControl()
    updater = awg_update.AwgUpdater(control, log_path=tmp_path / "x.log")
    result = updater.start(" v3.1.20260901 ", None, "B" * 64)
    assert result == {"started": True, "tools": "v3.1.20260901", "go": None}
    deadline = time.time() + 5
    while time.time() < deadline and updater.status()["running"]:
        time.sleep(0.05)
    args = control.calls[-1][1]
    assert args[args.index("--tools-sha") + 1] == "b" * 64
