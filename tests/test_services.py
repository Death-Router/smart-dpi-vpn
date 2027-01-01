"""Тесты панели статуса служб: разбор systemctl, индикаторы, действия."""

import subprocess
from pathlib import Path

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
        "vless-client",
        "dnsmasq",
        "systemd-resolved",
        "smart-dns",
        "nftables",
    ]
    assert "vpn-smart.timer" not in units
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
    for unit in ("zapret2", "amneziawg", "vless-client"):
        assert by_unit[unit]["actions"] == ["start", "stop", "restart"]
    assert by_unit["smart-dns"]["label"] == "SmartDNS"
    assert by_unit["smart-dns"]["desc"] == "DNS-ядро (127.0.0.1:5300)"
    assert by_unit["smart-dns"]["actions"] == ["restart"]
    assert by_unit["dnsmasq"]["desc"] == "DNS для LAN (→ resolved)"
    assert by_unit["systemd-resolved"]["desc"] == "DNS stub → SmartDNS"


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
    with pytest.raises(ServicesError, match="не под управлением"):
        make().action("vpn-smart.timer", "restart")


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
    # «Старт/Стоп» и «Перезапуск» доступны службам верхней панели
    for unit in ("vless-client",):
        for action in ("start", "stop", "restart"):
            data = make({("systemctl", "show"): show_output()}).action(unit, action)
            assert data["ok"] is True
            assert data["action"] == action
    # SmartDNS в группе «Сеть и DNS» управляется только перезапуском
    with pytest.raises(ServicesError, match="недоступно"):
        make().action("smart-dns", "stop")
    assert make({("systemctl", "show"): show_output()}).action(
        "smart-dns", "restart")["ok"] is True


def test_action_allows_new_panel_units():
    # Retry-перехват и DNS-прокси видны в новом виде панели — их можно
    # запускать/останавливать, VPN-ядро (таймер) — только перезапускать.
    for unit in ("retry-relay", "vpn-dns-proxy"):
        for action in ("start", "stop", "restart"):
            data = make({("systemctl", "show"): show_output()}).action(unit, action)
            assert data["ok"] is True
            assert data["action"] == action
    data = make({("systemctl", "show"): show_output()}).action("vpn-core.timer", "restart")
    assert data["ok"] is True
    with pytest.raises(ServicesError, match="недоступно"):
        make().action("vpn-core.timer", "start")


def test_action_retry_relay_runs_systemctl_start():
    host = FakeHost({("systemctl", "show"): show_output()})
    data = ServicesMonitor(host).action("retry-relay", "start")
    assert data["ok"] is True
    assert ("systemctl", ["start", "--", "retry-relay"]) in host.calls


def test_action_failure_reports_stderr():
    responses = {
        ("systemctl", "restart"): completed("", returncode=1, stderr="Unit not found"),
        ("systemctl", "show"): show_output(),
    }
    with pytest.raises(ServicesError, match="Unit not found"):
        make(responses).action("zapret2", "restart")


def test_tunnel_label_is_amneziawg():
    monitor = make({("systemctl", "show"): show_output()})
    data = monitor.status()
    amnezia = next(
        item for group in data["groups"] for item in group["items"]
        if item["unit"] == "amneziawg"
    )
    assert amnezia["label"] == "AmneziaWG"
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


# --- новый вид статуса: 3 строки, VPN-ядро, нижние индикаторы -----------------

class _V2Host:
    """Хост для проверки нового payload /api/services."""

    def __init__(self, settings=None, state=None, policy=None, domains="",
                 smart_dns_active=False, dns_servers=None, split_env=None):
        self.settings = settings or {"fail_policy": "closed", "dns_mode": "direct"}
        self.state = state or {"learned": {"a.example": {}, "b.example": {}},
                               "learned_ips": {"203.0.113.1": {}},
                               "hopeless": {"dead.example": 1}}
        self.policy = policy or {"hold": False, "healthy": True}
        self.domains = domains
        self.smart_dns_active = smart_dns_active
        self.dns_servers = dns_servers
        self.split_env = split_env or "WAN_IF=enp2s0\nWAN_GW=192.168.1.1\nLAN_IF=enp3s0\n"
        self.calls = []

    def __call__(self, tool, args, timeout=None):
        import json
        self.calls.append((tool, list(args)))
        if tool == "systemctl" and args and args[0] == "is-active":
            if args[-1] == "smart-dns":
                return completed(
                    "active\n" if self.smart_dns_active else "inactive\n",
                    returncode=0 if self.smart_dns_active else 3,
                )
            return completed("active\n")
        if tool == "systemctl" and args and args[0] == "show":
            unit = args[-1]
            states = {
                "zapret2": ("active", "running"),
                "vless-client": ("active", "running"),
                "amneziawg": ("inactive", "dead"),
                "retry-relay": ("active", "running"),
                "vpn-core.timer": ("active", "waiting"),
                "dnsmasq": ("active", "running"),
                "systemd-resolved": ("active", "running"),
                "smart-dns": ("active", "running"),
                "nftables": ("active", "exited"),
            }
            st, sub = states.get(unit, ("inactive", "dead"))
            return completed(f"ActiveState={st}\nSubState={sub}\nUnitFileState=enabled\nActiveEnterTimestamp=Wed 2026-12-19")
        if tool == "cat":
            path = args[0]
            data = {
                "/var/lib/smart-dpi-vpn/vpn/settings.json": json.dumps(self.settings),
                "/var/lib/smart-dpi-vpn/vpn/state.json": json.dumps(self.state),
                "/var/lib/smart-dpi-vpn/vpn/policy-state.json": json.dumps(self.policy),
                "/var/lib/smart-dpi-vpn/vpn/domains.txt": self.domains,
                "/run/retry-relay/status.json": json.dumps({
                    "connections": 209, "direct_ok": 195, "direct_fail": 13,
                    "tunnel_ok": 7, "tunnel_first_ok": 1, "both_fail": 6,
                }),
                "/run/retry-relay-watchdog/state.json": json.dumps({
                    "healthy": 1, "desired": 1, "table": 1, "input": 1,
                    "auto_off": 0, "action": "ok",
                }),
                "/etc/smart-dpi-vpn/split.env": self.split_env,
                "/var/lib/smart-dpi-vpn/vpn/dns-servers.json": (
                    json.dumps(self.dns_servers) if self.dns_servers is not None else ""
                ),
            }
            return completed(data.get(path, ""))
        if tool == "nft":
            if args[:2] == ["list", "table"] and "retry_relay" in args:
                return completed("table inet retry_relay {\n}\n")
            return completed("table inet awg_split {\n}\n")
        if tool == "resolvectl":
            return completed("Protocols: +DNSOverTLS\n")
        if tool == "ping":
            return completed("1 packets transmitted, 1 received\n")
        return completed()


def _v2_xray():
    return {
        "transport": "vless",
        "active_name": "LTE#9",
        "active_country": {"name": "Нидерланды", "flag": "🇳🇱"},
        "active_ping": 29,
        "active_speed": 28.3,
        "probe": {"ok": True, "code": "204"},
        "health": {"enabled": True, "fails": 0, "last_failover": None},
    }


def test_v2_rows_three_main_blocks():
    monitor = ServicesMonitor(_V2Host(), xray_status=_v2_xray)
    data = monitor.status()
    rows = data["rows"]
    assert [r["label"] for r in rows] == ["Zapret2", "VPN-туннель", "Retry-перехват"]
    assert [r["unit"] for r in rows] == ["zapret2", "vless-client", "retry-relay"]
    assert rows[0]["state"] == "active"
    assert rows[0]["desc"].startswith("DPI-обход")
    assert rows[1]["transport"] == "vless"
    assert rows[1]["desc"] == "VLESS · sing-box, TUN vless0"
    assert rows[2]["intercept"] is True
    assert rows[2]["connections"] == 209 and rows[2]["retry_ok"] == 8
    assert "перехват вкл" in rows[2]["desc"] and "retry 8" in rows[2]["desc"]
    for row in rows:
        assert row["actions"] == ["start", "stop", "restart"]


def test_v2_vpn_core_protocols_lists_policy():
    settings = {"fail_policy": "closed", "dns_mode": "vpn_for_targets"}
    monitor = ServicesMonitor(
        _V2Host(settings=settings, domains="a.example\nb.example\n"),
        xray_status=_v2_xray,
        settings_loader=lambda: settings,
        lists_loader=lambda: {"counts": {"learned": 2, "learned_ips": 1, "hopeless": 1}},
    )
    core = monitor.status()["vpn_core"]
    assert core["timer"]["unit"] == "vpn-core.timer"
    assert core["timer"]["state"] == "active"
    assert [p["protocol"] for p in core["protocols"]] == ["vless", "awg"]
    vless, awg = core["protocols"]
    assert vless["active"] is True and vless["role"] == "основной"
    assert "Нидерланды" in vless["detail"] and "29 мс" in vless["detail"]
    assert "28.3 Мбит/с" in vless["detail"]
    assert awg["active"] is False and awg["role"] == "резерв"
    assert "AmneziaWG" in awg["detail"]
    assert core["active"] == "vless"
    assert core["lists"] == {"learned": 2, "learned_ips": 1, "hopeless": 1}
    assert core["fail_policy"] == "closed" and core["dns_mode"] == "vpn_for_targets"
    assert core["hold"] is False and core["tunnel_healthy"] is True


def test_v2_vpn_core_lists_loader_prefers_sqlite_counts_and_falls_back():
    host = _V2Host()
    monitor = ServicesMonitor(
        host,
        xray_status=_v2_xray,
        lists_loader=lambda: {"counts": {"learned": 5, "learned_ips": 2, "hopeless": 3}},
    )
    assert monitor.status()["vpn_core"]["lists"] == {
        "learned": 5, "learned_ips": 2, "hopeless": 3,
    }

    def broken():
        raise RuntimeError("db")

    monitor_broken = ServicesMonitor(host, xray_status=_v2_xray, lists_loader=broken)
    assert monitor_broken.status()["vpn_core"]["lists"] == {
        "learned": 0, "learned_ips": 0, "hopeless": 0,
    }
    # Без DB-loader старый state.json больше не подсовывается.
    monitor_no_loader = ServicesMonitor(host, xray_status=_v2_xray)
    assert monitor_no_loader.status()["vpn_core"]["lists"] == {
        "learned": 0, "learned_ips": 0, "hopeless": 0,
    }


def test_v2_settings_loader_takes_precedence_over_host_file():
    host = _V2Host(settings={"fail_policy": "open", "dns_mode": "vpn_for_targets"})
    monitor = ServicesMonitor(
        host,
        xray_status=_v2_xray,
        settings_loader=lambda: {"fail_policy": "closed", "dns_mode": "direct"},
    )
    core = monitor.status()["vpn_core"]
    assert core["fail_policy"] == "closed" and core["dns_mode"] == "direct"


def test_v2_bottom_indicators_dns_hold_wan_panel():
    settings = {"fail_policy": "closed", "dns_mode": "vpn_for_targets"}
    monitor = ServicesMonitor(_V2Host(settings=settings, domains="a.example\nb.example\n"),
                              xray_status=_v2_xray, settings_loader=lambda: settings)
    ind = {i["key"]: i for i in monitor.status()["bottom_indicators"]}
    assert list(ind) == ["dns", "hold", "wan", "panel"]
    assert ind["dns"]["label"] == "DNS" and ind["dns"]["ok"] is True
    assert "через VPN: 2 дом." in ind["dns"]["detail"]
    assert ind["hold"]["label"] == "Удержание" and ind["hold"]["ok"] is True
    assert "fail-closed" in ind["hold"]["detail"]
    assert ind["wan"]["ok"] is True and "доступен" in ind["wan"]["detail"]
    assert ind["panel"]["ok"] is True


def test_v2_wan_indicator_pppoe_without_gateway():
    host = _V2Host(
        settings={"fail_policy": "closed", "dns_mode": "direct"},
        split_env="WAN_IF=ppp0\nWAN_GW=\nLAN_IF=enp3s0\n",
    )
    monitor = ServicesMonitor(host, xray_status=_v2_xray, settings_loader=lambda: {})
    ind = {i["key"]: i for i in monitor.status()["bottom_indicators"]}
    assert ind["wan"]["ok"] is True
    assert "ppp0" in ind["wan"]["detail"] and "1.1.1.1" in ind["wan"]["detail"]
    assert ("ping", ["-c", "1", "-W", "2", "-I", "ppp0", "1.1.1.1"]) in host.calls


def test_v2_dns_indicator_uses_active_smartdns_profile(monkeypatch):
    from app import db_store

    def ind(protocol):
        host = _V2Host(
            settings={"fail_policy": "closed", "dns_mode": "direct"},
            smart_dns_active=True,
        )
        monkeypatch.setattr(db_store, "dns_registry_ready", lambda: True)
        monkeypatch.setattr(db_store, "dns_active_profile", lambda: {
            "id": "d1", "name": "Google DNS", "protocol": protocol,
        })
        return {i["key"]: i for i in ServicesMonitor(
            host, xray_status=_v2_xray
        ).status()["bottom_indicators"]}["dns"]

    dot = ind("dot")
    assert dot["ok"] is True
    assert dot["detail"] == "DoT · Google DNS · напрямую"
    assert ind("doh")["ok"] is True and "DoH" in ind("doh")["detail"]
    assert ind("doh3")["ok"] is True and "DoH3" in ind("doh3")["detail"]
    plain = ind("udp")
    assert plain["ok"] is False and "UDP" in plain["detail"]


def test_v2_hold_indicator_when_holding_and_open():
    host = _V2Host(policy={"hold": True, "healthy": False}, )
    ind = {i["key"]: i for i in ServicesMonitor(
        host, xray_status=_v2_xray, settings_loader=lambda: host.settings
    ).status()["bottom_indicators"]}
    assert ind["hold"]["ok"] is False
    assert "удержан" in ind["hold"]["detail"]
    host2 = _V2Host(settings={"fail_policy": "open", "dns_mode": "direct"})
    ind2 = {i["key"]: i for i in ServicesMonitor(
        host2, xray_status=_v2_xray, settings_loader=lambda: host2.settings
    ).status()["bottom_indicators"]}
    assert ind2["hold"]["ok"] is None
    assert "fail-open" in ind2["hold"]["detail"]
    assert "напрямую" in ind2["dns"]["detail"]


def test_v2_retry_watchdog_intercept_off_desc():
    host = _V2Host()

    class _Wrapped:
        def __call__(self, tool, args, timeout=None):
            if tool == "nft" and args[:2] == ["list", "table"] and "retry_relay" in args:
                return completed("", returncode=1)
            if tool == "cat" and args[0] == "/run/retry-relay-watchdog/state.json":
                import json
                return completed(json.dumps({"auto_off": 1, "action": "wait_relay"}))
            return host(tool, args, timeout)

    rows = ServicesMonitor(_Wrapped(), xray_status=_v2_xray).status()["rows"]
    retry = rows[2]
    assert retry["intercept"] is False
    assert retry["desc"] == "перехват снят watchdog"


def test_action_rejects_start_stop_for_vpn_core_timer():
    with pytest.raises(ServicesError, match="недоступно"):
        make().action("vpn-core.timer", "stop")
    with pytest.raises(ServicesError, match="недоступно"):
        make().action("vpn-core.timer", "start")


def test_install_sh_enables_and_starts_new_services():
    # После обновления через панель сервисы должны подниматься сами,
    # а не оставаться остановленными до ручного запуска.
    root = Path(__file__).resolve().parents[1]
    text = (root / "packaging/install.sh").read_text(encoding="utf-8")
    assert "systemctl enable retry-relay" in text
    assert "systemctl restart retry-relay" in text
    assert "systemctl enable retry-relay-watchdog.timer" in text
    assert "systemctl enable vpn-core.timer" in text
    assert "systemctl start  vpn-core.timer" in text
    assert "systemctl enable vpn-dns-proxy" in text
    assert "systemctl restart vpn-dns-proxy" in text
    assert "systemctl start vpn-core.timer vpn-dns-proxy retry-relay retry-relay-watchdog.timer" in text


def test_v2_dns_indicator_prefers_sqlite_registry(tmp_path, monkeypatch):
    from app import db, db_store

    db_path = tmp_path / "zapret2.sqlite3"
    conn = db.connect(db_path)
    try:
        db.init_schema(conn)
        with db.transaction(conn):
            conn.execute(
                """
                INSERT INTO dns_servers(
                    id, name, protocol, servers_json, host_ip, pins_json,
                    dnssec, sort_order, created_at, last_check_json, updated_at
                ) VALUES (?, ?, ?, ?, '', '[]', 0, 0, 1, NULL, ?)
                """,
                ("dns-db", "DB DNS", "doh", '["https://dns.google/dns-query"]',
                 "2026-12-30T00:00:00+00:00"),
            )
            conn.execute(
                """
                INSERT INTO app_state(key, value, updated_at)
                VALUES ('dns_active_id', 'dns-db', '2026-12-30T00:00:00+00:00')
                """
            )
    finally:
        conn.close()
    monkeypatch.setattr(db_store, "DB_PATH", db_path)
    assert db_store.dns_registry_ready() is True
    assert db_store.dns_active_profile() == {
        "id": "dns-db", "name": "DB DNS", "protocol": "doh",
    }
    host = _V2Host(
        settings={"fail_policy": "closed", "dns_mode": "direct"},
        smart_dns_active=True,
        dns_servers={"active_id": "json-old", "servers": [
            {"id": "json-old", "name": "JSON Old", "protocol": "udp"},
        ]},
    )
    monitor = ServicesMonitor(host, xray_status=_v2_xray)
    state = monitor._dns_state()
    assert state["engine"] == "smartdns"
    assert state["protocol"] == "doh" and state["name"] == "DB DNS"
    ind = {i["key"]: i for i in monitor.status()["bottom_indicators"]}["dns"]
    assert ind["ok"] is True
    assert "DoH" in ind["detail"] and "DB DNS" in ind["detail"]
    assert "JSON Old" not in ind["detail"]
