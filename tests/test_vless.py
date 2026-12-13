"""Тесты VlessManager: состояние транспорта и вызов host-скриптов."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.vless import HOST_TMP_LINK, OFF, SWITCH, VlessError, VlessManager


class FakeControl:
    def __init__(
        self,
        result: tuple[int, str, str] = (0, "", ""),
        raise_on: set[str] | None = None,
    ) -> None:
        self.calls: list[tuple[str, list[str]]] = []
        self.result = result
        self.raise_on: set[str] = raise_on or set()

    def run_host(self, tool: str, args: list[str], timeout=None):
        self.calls.append((tool, list(args)))
        if tool in self.raise_on:
            raise RuntimeError("mock-режим не выполняет команды")
        code, out, err = self.result
        return subprocess.CompletedProcess([tool, *args], code, out, err)


def make_manager(tmp_path: Path, control: FakeControl) -> VlessManager:
    return VlessManager(control, tmp_path)


def test_transport_defaults_to_awg(tmp_path):
    mgr = make_manager(tmp_path, FakeControl())
    assert mgr.transport() == "awg"
    assert mgr.active() is None
    assert mgr.active_country() is None


def test_transport_and_active_country(tmp_path):
    prem = tmp_path / "var/lib/amnezia/premium"
    prem.mkdir(parents=True)
    (prem / "transport").write_text("vless\n", encoding="utf-8")
    state = tmp_path / "var/lib/amnezia/vless"
    state.mkdir(parents=True)
    (state / "active").write_text("premium/kz\n", encoding="utf-8")
    (state / "config.json").write_text("{}", encoding="utf-8")
    mgr = make_manager(tmp_path, FakeControl())
    assert mgr.transport() == "vless"
    assert mgr.active() == "premium/kz"
    assert mgr.active_country() == "kz"
    status = mgr.status()
    assert status["transport"] == "vless"
    assert status["active_country"] == "kz"
    assert status["config_present"] is True


def test_link_active_has_no_country(tmp_path):
    state = tmp_path / "var/lib/amnezia/vless"
    state.mkdir(parents=True)
    (state / "active").write_text("link\n", encoding="utf-8")
    mgr = make_manager(tmp_path, FakeControl())
    assert mgr.active() == "link"
    assert mgr.active_country() is None


def test_status_without_control_does_not_fail(tmp_path):
    mgr = VlessManager(FakeControl(raise_on={"systemctl", "curl"}), tmp_path)
    status = mgr.status(probe=True)
    assert status["transport"] == "awg"
    assert status["unit"] == "unknown"
    assert status["probe"]["ok"] is False


def test_probe_parses_http_code(tmp_path):
    mgr = make_manager(tmp_path, FakeControl(result=(0, "204", "")))
    assert mgr.probe()["ok"] is True
    mgr2 = make_manager(tmp_path, FakeControl(result=(0, "000", "")))
    assert mgr2.probe()["ok"] is False


@pytest.mark.parametrize(
    "link",
    ["", "https://example.com/sub", "vless://short", "vless://bad link", " "],
)
def test_import_rejects_bad_link(tmp_path, link):
    control = FakeControl()
    mgr = make_manager(tmp_path, control)
    with pytest.raises(VlessError):
        mgr.import_link(link)
    assert control.calls == []


def test_import_calls_switch_and_cleans_temp(tmp_path):
    tmp = tmp_path / "var/lib/zapret2/vless-link.tmp"
    control = FakeControl()
    mgr = make_manager(tmp_path, control)
    link = "vless://11111111-2222-3333-4444-555555555555@1.2.3.4:443?security=reality&pbk=abc"
    result = mgr.import_link(link)
    assert result["ok"] is True
    assert control.calls == [("bash", [SWITCH, "file", HOST_TMP_LINK])]
    assert not tmp.exists(), "временный файл со ссылкой должен удаляться"


def test_import_surfaces_script_error(tmp_path):
    control = FakeControl(result=(4, "проверка не прошла\n", ""))
    mgr = make_manager(tmp_path, control)
    with pytest.raises(VlessError) as exc:
        mgr.import_link(
            "vless://11111111-2222-3333-4444-555555555555@1.2.3.4:443?security=reality&pbk=abc"
        )
    assert "проверка не прошла" in str(exc.value)


def test_connect_premium_requires_slots(tmp_path):
    prem = tmp_path / "var/lib/amnezia/premium"
    prem.mkdir(parents=True)
    control = FakeControl()
    mgr = make_manager(tmp_path, control)
    with pytest.raises(VlessError, match="слот"):
        mgr.connect_premium("kz")
    assert control.calls == []


def test_connect_premium_validates_country(tmp_path):
    prem = tmp_path / "var/lib/amnezia/premium"
    prem.mkdir(parents=True)
    (prem / "router-slots").write_text("SLOT_A=x\nSLOT_B=y\nACTIVE=A\n", encoding="utf-8")
    control = FakeControl()
    mgr = make_manager(tmp_path, control)
    with pytest.raises(VlessError):
        mgr.connect_premium("../etc")
    assert control.calls == []


def test_connect_premium_runs_switch(tmp_path):
    prem = tmp_path / "var/lib/amnezia/premium"
    prem.mkdir(parents=True)
    (prem / "router-slots").write_text("SLOT_A=x\nSLOT_B=y\nACTIVE=A\n", encoding="utf-8")
    (prem / "transport").write_text("vless\n", encoding="utf-8")
    control = FakeControl(result=(0, "транспорт переключён на VLESS (premium kz)\n", ""))
    mgr = make_manager(tmp_path, control)
    result = mgr.connect_premium("kz")
    assert result["ok"] is True
    assert result["transport"] == "vless"
    assert control.calls == [("bash", [SWITCH, "premium", "kz"])]


def test_off_runs_script_and_reports_failure(tmp_path):
    control = FakeControl(result=(1, "", "amneziawg не запустился\n"))
    mgr = make_manager(tmp_path, control)
    with pytest.raises(VlessError, match="amneziawg"):
        mgr.off()
    assert control.calls == [("bash", [OFF])]


@pytest.mark.parametrize(
    "url",
    ["", "ftp://example.com/list.json", "file:///etc/passwd", "vless://x", "https://"],
)
def test_subscription_rejects_bad_url(tmp_path, url):
    control = FakeControl()
    mgr = make_manager(tmp_path, control)
    with pytest.raises(VlessError):
        mgr.import_subscription(url)
    assert control.calls == []


def test_subscription_runs_switch(tmp_path):
    control = FakeControl(result=(0, "транспорт переключён на VLESS (sub/DE)\n", ""))
    mgr = make_manager(tmp_path, control)
    result = mgr.import_subscription("https://example.com/list.json?format=xray-list")
    assert result["ok"] is True
    assert control.calls == [
        ("bash", [SWITCH, "sub", "https://example.com/list.json?format=xray-list"])
    ]
