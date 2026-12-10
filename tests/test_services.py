"""Тесты панели статуса служб: разбор systemctl, индикаторы, действия."""

import subprocess

import pytest

from app.services import ServicesError, ServicesMonitor


def completed(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class FakeHost:
    def __init__(self, responses=None, fail=()):
        self.responses = responses or {}
        self.fail = set(fail)
        self.calls = []

    def __call__(self, tool, args, timeout=None):
        self.calls.append((tool, list(args)))
        if tool in self.fail:
            raise RuntimeError("mock: команды недоступны")
        key = (tool, args[0] if args else "")
        return self.responses.get(key, completed())


def show_output(state="active", sub="running", enabled="enabled", since="Wed 2026-12-10"):
    return completed(
        f"ActiveState={state}\nSubState={sub}\nUnitFileState={enabled}\n"
        f"ActiveEnterTimestamp={since}\n"
    )


def make(responses=None, fail=()):
    return ServicesMonitor(FakeHost(responses, fail))


def test_status_groups_and_items():
    monitor = make({("systemctl", "show"): show_output()})
    data = monitor.status()
    names = [g["name"] for g in data["groups"]]
    assert names == ["Обход DPI", "Smart VPN", "Сеть и DNS"]
    units = [i["unit"] for g in data["groups"] for i in g["items"]]
    assert units == [
        "zapret2",
        "amneziawg",
        "vpn-smart.timer",
        "dnsmasq",
        "systemd-resolved",
        "nftables",
    ]
    first = data["groups"][0]["items"][0]
    assert first["state"] == "active"
    assert first["state_label"] == "работает"
    assert first["ok"] is True
    assert first["actions"] == ["start", "stop", "restart"]


def test_status_failed_unit():
    monitor = make({("systemctl", "show"): show_output(state="failed", sub="failed")})
    data = monitor.status()
    item = data["groups"][0]["items"][0]
    assert item["ok"] is False
    assert item["state_label"] == "ошибка"


def test_status_survives_missing_systemd():
    monitor = make(fail=("systemctl",))
    data = monitor.status()
    item = data["groups"][0]["items"][0]
    assert item["state"] == "unknown"
    assert item["ok"] is False
    assert data["indicators"]


def test_indicators_all_ok():
    import time

    fresh = int(time.time()) - 10
    monitor = make(
        {
            ("awg", "show"): completed(f"peer\t{fresh}\n"),
            ("nft", "list"): completed("table inet awg_split {\n}\n"),
            ("resolvectl", "status"): completed("Protocols: +DNSOverTLS\n"),
        }
    )
    indicators = {i["key"]: i for i in monitor._indicators()}
    assert indicators["tunnel"]["ok"] is True
    assert "handshake" in indicators["tunnel"]["detail"]
    assert indicators["nft"]["ok"] is True
    assert indicators["dot"]["ok"] is True
    assert indicators["panel"]["ok"] is True


def test_indicators_degraded():
    monitor = make(
        {
            ("awg", "show"): completed("", returncode=1),
            ("nft", "list"): completed("", returncode=1),
            ("resolvectl", "status"): completed("Protocols: -DNSOverTLS\n"),
        }
    )
    indicators = {i["key"]: i for i in monitor._indicators()}
    assert indicators["tunnel"]["ok"] is False
    assert indicators["nft"]["ok"] is False
    assert indicators["dot"]["ok"] is False


def test_action_rejects_unknown_unit():
    with pytest.raises(ServicesError, match="не под управлением"):
        make().action("docker", "restart")


def test_action_rejects_bad_action():
    with pytest.raises(ServicesError, match="Недопустимое действие"):
        make().action("zapret2", "destroy")


def test_action_rejects_disallowed_for_unit():
    # таймеру разрешён только restart
    with pytest.raises(ServicesError, match="недоступно"):
        make().action("vpn-smart.timer", "stop")


def test_action_success_and_state():
    monitor = make({("systemctl", "show"): show_output()})
    data = monitor.action("zapret2", "restart")
    assert data["ok"] is True
    assert data["action"] == "restart"
    assert data["state"] == "active"


def test_action_failure_reports_stderr():
    responses = {
        ("systemctl", "restart"): completed("", returncode=1, stderr="Unit not found"),
        ("systemctl", "show"): show_output(),
    }
    with pytest.raises(ServicesError, match="Unit not found"):
        make(responses).action("zapret2", "restart")
