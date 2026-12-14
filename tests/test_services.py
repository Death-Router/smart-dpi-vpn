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
        "vless-client",
        "dnsmasq",
        "systemd-resolved",
        "nftables",
    ]
    first = data["groups"][0]["items"][0]
    assert first["state"] == "active"
    assert first["state_label"] == "работает"
    assert first["ok"] is True
    assert first["actions"] == ["start", "stop", "restart"]
    # у всех служб верхней панели — «Старт/Стоп» и «Перезапуск»
    by_unit = {
        item["unit"]: item
        for group in data["groups"]
        for item in group["items"]
    }
    for unit in ("zapret2", "amneziawg", "vpn-smart.timer", "vless-client"):
        assert by_unit[unit]["actions"] == ["start", "stop", "restart"]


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


def test_status_includes_preset_and_vless():
    monitor = ServicesMonitor(
        FakeHost({("systemctl", "show"): show_output()}),
        xray_status=lambda: {
            "transport": "vless",
            "active_name": "LTE#10",
            "active_country": {"name": "Нидерланды", "flag": "🇳🇱"},
            "active_ping": 29,
            "probe": {"ok": True, "code": "204"},
            "health": {"enabled": True, "fails": 0, "last_failover": None},
        },
    )
    data = monitor.status()
    assert data["preset"] == {"id": None, "name": None, "set": None}
    vless = data["vless"]
    assert vless["transport"] == "vless"
    assert vless["country"] == "Нидерланды"
    assert vless["flag"] == "🇳🇱"
    assert vless["ping"] == 29
    assert vless["probe_ok"] is True
    assert vless["failover_enabled"] is True


def test_status_reads_active_preset(monkeypatch):
    import app.presets as presets

    monkeypatch.setattr(presets, "get_active", lambda: "zapretgui/Default")
    monitor = make()
    data = monitor.status()
    assert data["preset"]["id"] == "zapretgui/Default"
    assert data["preset"]["name"] == "Default"
    assert data["preset"]["set"] == "Zapret2 GUI"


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


def test_tunnel_indicator_without_handshake_hides_age():
    monitor = make({("awg", "show"): completed("peer\t0\n")})
    tunnel = next(i for i in monitor._indicators() if i["key"] == "tunnel")
    assert tunnel["ok"] is False
    assert tunnel["detail"] == "нет соединения"
    assert "handshake" not in tunnel["detail"]
    assert not any(ch.isdigit() for ch in tunnel["detail"])


def test_tunnel_indicator_stale_handshake_hides_age():
    import time

    old = int(time.time()) - 3600
    monitor = make({("awg", "show"): completed(f"peer\t{old}\n")})
    tunnel = next(i for i in monitor._indicators() if i["key"] == "tunnel")
    assert tunnel["ok"] is False
    assert tunnel["detail"] == "нет соединения"


def test_xray_indicator_idle_when_not_used():
    monitor = ServicesMonitor(
        FakeHost({("awg", "show"): completed("")}),
        xray_status=lambda: {"transport": "awg", "active_name": None, "probe": None},
    )
    xray = next(i for i in monitor._indicators() if i["key"] == "xray")
    assert xray["ok"] is None
    assert xray["detail"] == "не используется"


def test_xray_indicator_active_with_traffic():
    monitor = ServicesMonitor(
        FakeHost({("awg", "show"): completed("")}),
        xray_status=lambda: {
            "transport": "vless",
            "active_name": "LTE#4",
            "probe": {"ok": True, "code": "204"},
        },
    )
    xray = next(i for i in monitor._indicators() if i["key"] == "xray")
    assert xray["ok"] is True
    assert xray["detail"] == "активен: LTE#4"


def test_xray_indicator_active_without_traffic():
    monitor = ServicesMonitor(
        FakeHost({("awg", "show"): completed("")}),
        xray_status=lambda: {
            "transport": "vless",
            "active_name": "LTE#4",
            "probe": {"ok": False, "code": "000"},
        },
    )
    xray = next(i for i in monitor._indicators() if i["key"] == "xray")
    assert xray["ok"] is False
    assert xray["detail"] == "нет соединения: LTE#4"


def test_xray_indicator_shows_country_instead_of_name():
    monitor = ServicesMonitor(
        FakeHost({("awg", "show"): completed("")}),
        xray_status=lambda: {
            "transport": "vless",
            "active_name": "LTE#4",
            "active_country": {"name": "Германия", "flag": "🇩🇪"},
            "probe": {"ok": True, "code": "204"},
        },
    )
    xray = next(i for i in monitor._indicators() if i["key"] == "xray")
    assert xray["ok"] is True
    assert xray["detail"] == "активен: 🇩🇪 Германия"


def test_xray_indicator_shows_active_ping():
    monitor = ServicesMonitor(
        FakeHost({("awg", "show"): completed("")}),
        xray_status=lambda: {
            "transport": "vless",
            "active_name": "LTE#4",
            "active_country": {"name": "Германия", "flag": "🇩🇪"},
            "active_ping": 29,
            "probe": {"ok": True, "code": "204"},
        },
    )
    xray = next(i for i in monitor._indicators() if i["key"] == "xray")
    assert xray["detail"] == "активен: 🇩🇪 Германия · 29 мс"


def test_xray_indicator_country_without_traffic():
    monitor = ServicesMonitor(
        FakeHost({("awg", "show"): completed("")}),
        xray_status=lambda: {
            "transport": "vless",
            "active_name": "LTE#4",
            "active_country": {"name": "Германия", "flag": "🇩🇪"},
            "probe": {"ok": False, "code": "000"},
        },
    )
    xray = next(i for i in monitor._indicators() if i["key"] == "xray")
    assert xray["detail"] == "нет соединения: 🇩🇪 Германия"


def test_xray_indicator_survives_provider_error():
    def boom():
        raise RuntimeError("нет данных")

    monitor = ServicesMonitor(
        FakeHost({("awg", "show"): completed("")}), xray_status=boom
    )
    xray = next(i for i in monitor._indicators() if i["key"] == "xray")
    assert xray["ok"] is False
    assert "недоступен" in xray["detail"]


def test_action_rejects_unknown_unit():
    with pytest.raises(ServicesError, match="не под управлением"):
        make().action("docker", "restart")


def test_action_rejects_bad_action():
    with pytest.raises(ServicesError, match="Недопустимое действие"):
        make().action("zapret2", "destroy")


def test_action_rejects_disallowed_for_unit():
    # dnsmasq управляется только перезапуском
    with pytest.raises(ServicesError, match="недоступно"):
        make().action("dnsmasq", "stop")


def test_action_success_and_state():
    monitor = make({("systemctl", "show"): show_output()})
    data = monitor.action("zapret2", "restart")
    assert data["ok"] is True
    assert data["action"] == "restart"
    assert data["state"] == "active"


def test_action_allows_start_stop_for_smart_units():
    # «Старт/Стоп» и «Перезапуск» доступны всем службам верхней панели
    for unit in ("vpn-smart.timer", "vless-client"):
        for action in ("start", "stop", "restart"):
            data = make({("systemctl", "show"): show_output()}).action(unit, action)
            assert data["ok"] is True
            assert data["action"] == action


def test_action_failure_reports_stderr():
    responses = {
        ("systemctl", "restart"): completed("", returncode=1, stderr="Unit not found"),
        ("systemctl", "show"): show_output(),
    }
    with pytest.raises(ServicesError, match="Unit not found"):
        make(responses).action("zapret2", "restart")


def test_tunnel_label_is_amnezia():
    monitor = make({("systemctl", "show"): show_output()})
    data = monitor.status()
    amnezia = next(
        item for group in data["groups"] for item in group["items"]
        if item["unit"] == "amneziawg"
    )
    assert amnezia["label"] == "Amnezia"
    assert amnezia["desc"] == "amneziawg-go, TUN awg0"


def _xray_vless():
    return {
        "transport": "vless",
        "active_name": "LTE#9",
        "active_country": {"name": "Нидерланды", "flag": "🇳🇱"},
        "active_ping": 32,
        "active_speed": 26.4,
        "probe": {"ok": True},
        "health": {"enabled": True, "fails": 0},
    }


def test_vless_tunnel_indicator_ok():
    host = FakeHost({
        ("systemctl", "is-active"): completed("active"),
        ("ip", "link"): completed(""),
    })
    monitor = ServicesMonitor(host, xray_status=_xray_vless)
    tunnel = next(i for i in monitor._indicators() if i["key"] == "tunnel")
    assert tunnel["label"] == "Туннель VLESS"
    assert tunnel["ok"] is True
    assert "Нидерланды" in tunnel["detail"]
    assert "26.4" in tunnel["detail"]


def test_vless_tunnel_indicator_down_without_unit():
    host = FakeHost({
        ("systemctl", "is-active"): completed("inactive", returncode=3),
        ("ip", "link"): completed(""),
    })
    monitor = ServicesMonitor(host, xray_status=_xray_vless)
    tunnel = next(i for i in monitor._indicators() if i["key"] == "tunnel")
    assert tunnel["label"] == "Туннель VLESS"
    assert tunnel["ok"] is False
    assert tunnel["detail"] == "нет соединения"


def test_vless_tunnel_indicator_down_without_link():
    host = FakeHost({
        ("systemctl", "is-active"): completed("active"),
        ("ip", "link"): completed("", returncode=1, stderr="no device"),
    })
    monitor = ServicesMonitor(host, xray_status=_xray_vless)
    tunnel = next(i for i in monitor._indicators() if i["key"] == "tunnel")
    assert tunnel["ok"] is False
