"""Тесты XrayManager: отдельная XRAY-подписка (xray-list)."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from app.xray import (
    EXIT_GEO,
    HOST_LINK_URL,
    HOST_LIST,
    HOST_URL,
    SINGBOX,
    SWITCH,
    TOOL,
    XrayError,
    XrayManager,
)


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


def make_manager(tmp_path: Path, control: FakeControl) -> XrayManager:
    return XrayManager(control, tmp_path)


def write_state(tmp_path: Path, active: str = "sub/DE#1") -> None:
    state = tmp_path / "var/lib/smart-dpi-vpn/vless"
    state.mkdir(parents=True)
    (state / "active").write_text(active + "\n", encoding="utf-8")
    (state / "subscription.url").write_text(
        "https://example.com/list.json\n", encoding="utf-8"
    )
    (state / "subscription.json").write_text(
        json.dumps(
            {
                "url": "https://example.com/list.json",
                "entries": [
                    {
                        "index": 0,
                        "name": "DE#1",
                        "supported": True,
                        "transport": "tcp",
                        "server": "1.2.3.4",
                        "port": 443,
                        "security": "reality",
                    },
                    {
                        "index": 1,
                        "name": "XX",
                        "supported": False,
                        "error": "транспорт xhttp не поддерживается sing-box",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    prem = tmp_path / "var/lib/smart-dpi-vpn/vpn"
    prem.mkdir(parents=True)
    (prem / "transport").write_text("vless\n", encoding="utf-8")


def test_servers_get_country_name_and_flag(tmp_path):
    write_state(tmp_path)
    path = tmp_path / "var/lib/smart-dpi-vpn/vless/subscription.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["entries"][0].update(
        {
            "exit_country_code": "de",
            "exit_country": "Germany",
            "exit_ip": "194.187.166.7",
        }
    )
    path.write_text(json.dumps(data), encoding="utf-8")
    mgr = make_manager(tmp_path, FakeControl())
    servers = mgr.servers()
    assert servers[0]["country_name"] == "Германия"
    assert servers[0]["flag"] == "🇩🇪"
    assert servers[0]["exit_country"] == "Germany"
    # запись без страны остаётся как была
    assert "country_name" not in servers[1]


def test_servers_sorted_by_country_then_name(tmp_path):
    state = tmp_path / "var/lib/smart-dpi-vpn/vless"
    state.mkdir(parents=True)
    entries = [
        {"index": 0, "name": "LTE#4", "supported": True,
         "exit_country_code": "de", "exit_country": "Germany"},
        {"index": 1, "name": "Резервный", "supported": True},
        {"index": 2, "name": "Франция#42", "supported": True,
         "exit_country_code": "fr", "exit_country": "France"},
        {"index": 3, "name": "LTE#12", "supported": True,
         "exit_country_code": "de", "exit_country": "Germany"},
        {"index": 4, "name": "LTE#9", "supported": True,
         "exit_country_code": "nl", "exit_country": "Netherlands"},
    ]
    (state / "subscription.json").write_text(
        json.dumps({"entries": entries}), encoding="utf-8"
    )
    mgr = make_manager(tmp_path, FakeControl())
    names = [item["name"] for item in mgr.servers()]
    assert names == ["LTE#12", "LTE#4", "LTE#9", "Франция#42", "Резервный"]


def test_active_name_none_for_unknown_source(tmp_path):
    write_state(tmp_path, active="legacy/kz")
    mgr = make_manager(tmp_path, FakeControl())
    assert mgr.active_name() is None


def test_switch_validates_index(tmp_path):
    write_state(tmp_path)
    control = FakeControl()
    mgr = make_manager(tmp_path, control)
    for bad in (-1, 100000):
        with pytest.raises(XrayError):
            mgr.switch(bad)
    assert control.calls == []


def test_switch_runs_script_with_saved_url(tmp_path):
    write_state(tmp_path)
    control = FakeControl(result=(0, "транспорт переключён на VLESS (sub/DE#1)\n", ""))
    mgr = make_manager(tmp_path, control)
    result = mgr.switch(0)
    assert result["ok"] is True
    assert control.calls == [("bash", [SWITCH, "sub", HOST_URL, "--index", "0"])]


def test_detect_countries_requires_subscription(tmp_path):
    control = FakeControl()
    mgr = make_manager(tmp_path, control)
    with pytest.raises(XrayError, match="подписк"):
        mgr.detect_countries()
    assert control.calls == []


def test_detect_countries_runs_host_script(tmp_path):
    write_state(tmp_path)
    control = FakeControl(result=(0, "готово: возвращён vless DE#1\n", ""))
    mgr = make_manager(tmp_path, control)
    result = mgr.detect_countries()
    assert result["ok"] is True
    assert control.calls == [("bash", [EXIT_GEO])]
    assert "servers" in result


def test_versions_parses_singbox_output(tmp_path):
    write_state(tmp_path)
    control = FakeControl(
        result=(0, "sing-box version 1.14.9\nEnvironment: go1.24\n", "")
    )
    mgr = make_manager(tmp_path, control)
    info = mgr.versions()
    assert info["installed"] is True
    assert info["version"] == "1.14.9"
    assert info["engine"] == "sing-box"
    assert info["transport"] == "vless"
    assert info["active"] == "DE#1"
    assert control.calls == [(SINGBOX, ["version"])]


def test_versions_without_engine(tmp_path):
    mgr = make_manager(tmp_path, FakeControl(raise_on={SINGBOX}))
    info = mgr.versions()
    assert info["installed"] is False
    assert info["version"] is None


def test_refresh_pings_parses_host_json(tmp_path):
    write_state(tmp_path)
    payload = {
        "at": 1700000000,
        "results": {"0": {"ok": True, "ms": 42}, "1": {"ok": False, "ms": None}},
    }
    control = FakeControl(result=(0, json.dumps(payload), ""))
    mgr = make_manager(tmp_path, control)
    pings = mgr.refresh_pings()
    assert pings["at"] == 1700000000
    assert pings["results"]["0"]["ms"] == 42
    tool, args = control.calls[0]
    assert tool == "python3"
    assert args[:2] == [TOOL, "ping"]
    assert HOST_LIST in args
    assert "--json" in args
    assert mgr.pings()["at"] == 1700000000


def test_refresh_pings_requires_subscription(tmp_path):
    control = FakeControl()
    mgr = make_manager(tmp_path, control)
    with pytest.raises(XrayError, match="подписка"):
        mgr.refresh_pings()
    assert control.calls == []


def test_refresh_pings_error_from_host(tmp_path):
    write_state(tmp_path)
    control = FakeControl(result=(2, "", "не читается подписка\n"))
    mgr = make_manager(tmp_path, control)
    with pytest.raises(XrayError, match="не читается"):
        mgr.refresh_pings()


def test_indicator_uses_cached_probe(tmp_path):
    write_state(tmp_path)
    control = FakeControl(result=(0, "204", ""))
    mgr = make_manager(tmp_path, control)
    indicator = mgr.indicator()
    assert indicator["transport"] == "vless"
    assert indicator["active_name"] == "DE#1"
    assert indicator["probe"] is None
    assert indicator["active_country"] is None  # страна ещё не определена
    mgr.probe()  # заполняет кэш
    indicator = mgr.indicator()
    assert indicator["probe"]["ok"] is True
    calls_before = len(control.calls)
    mgr.indicator()  # не должен ходить на хост
    assert len(control.calls) == calls_before


def test_active_country_from_exit_geo(tmp_path):
    write_state(tmp_path)
    path = tmp_path / "var/lib/smart-dpi-vpn/vless/subscription.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["entries"][0].update(
        {"exit_country_code": "de", "exit_country": "Germany"}
    )
    path.write_text(json.dumps(data), encoding="utf-8")
    mgr = make_manager(tmp_path, FakeControl())
    country = mgr.active_country()
    assert country == {"name": "Германия", "flag": "🇩🇪"}
    assert mgr.indicator()["active_country"] == country


def test_active_country_none_when_unknown(tmp_path):
    write_state(tmp_path)
    mgr = make_manager(tmp_path, FakeControl())
    assert mgr.active_country() is None


# --- watchdog доступности и авто-переключение ----------------------------


def write_servers(tmp_path: Path, entries: list[dict], active: str = "sub/DE#1") -> None:
    write_state(tmp_path, active)
    path = tmp_path / "var/lib/smart-dpi-vpn/vless/subscription.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["entries"] = entries
    path.write_text(json.dumps(data), encoding="utf-8")


def server(index: int, name: str) -> dict:
    return {
        "index": index,
        "name": name,
        "supported": True,
        "transport": "tcp",
        "server": "1.2.3.4",
        "port": 443,
        "security": "reality",
    }


def test_health_defaults_and_toggle(tmp_path):
    mgr = make_manager(tmp_path, FakeControl())
    health = mgr.health()
    assert health["enabled"] is True
    assert health["fails"] == 0
    assert health["last_failover"] is None

    assert mgr.set_failover_enabled(False)["enabled"] is False
    path = tmp_path / "var/lib/smart-dpi-vpn/vless/health.json"
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["enabled"] is False

    assert mgr.set_failover_enabled(True)["enabled"] is True


def test_health_check_ok_resets_failures(tmp_path, monkeypatch):
    mgr = make_manager(tmp_path, FakeControl())
    monkeypatch.setattr(mgr, "transport", lambda: "vless")
    monkeypatch.setattr(mgr, "configured", lambda: True)
    monkeypatch.setattr(
        mgr, "probe",
        lambda force=False: {"ok": True, "code": "204", "at": int(time.time())},
    )
    mgr._health["fails"] = 3
    state = mgr.health_check()
    assert state["fails"] == 0


def test_health_check_skips_when_vpn_deactivated(tmp_path, monkeypatch):
    """После «Отключить» (active=off) watchdog не должен считать сбои и жечь failover."""
    write_state(tmp_path, active="off")
    mgr = make_manager(tmp_path, FakeControl())
    probed: list = []
    monkeypatch.setattr(
        mgr, "probe",
        lambda force=False: probed.append(force) or {"ok": False, "code": "000"},
    )
    calls = []
    monkeypatch.setattr(mgr, "failover", lambda probe=None: calls.append(probe))
    mgr._health["fails"] = 1
    state = mgr.health_check()
    assert state["fails"] == 0
    assert calls == [] and probed == []


def test_failover_noop_when_vpn_deactivated(tmp_path, monkeypatch):
    write_state(tmp_path, active="off")
    mgr = make_manager(tmp_path, FakeControl())
    switched: list = []
    monkeypatch.setattr(mgr, "switch", lambda index: switched.append(index) or {})
    result = mgr.failover({"ok": False, "code": "000"})
    assert result["ok"] is False
    assert "выключен" in result["error"]
    assert switched == []


def test_health_check_skips_when_awg(tmp_path, monkeypatch):
    mgr = make_manager(tmp_path, FakeControl())
    monkeypatch.setattr(mgr, "transport", lambda: "awg")
    monkeypatch.setattr(mgr, "probe", lambda force=False: {"ok": True})
    mgr._health["fails"] = 5
    state = mgr.health_check()
    assert state["fails"] == 0


def test_health_check_failover_after_threshold(tmp_path, monkeypatch):
    mgr = make_manager(tmp_path, FakeControl())
    monkeypatch.setattr(mgr, "transport", lambda: "vless")
    monkeypatch.setattr(mgr, "configured", lambda: True)
    monkeypatch.setattr(
        mgr, "probe",
        lambda force=False: {"ok": False, "code": "000", "at": int(time.time())},
    )
    calls: list = []
    monkeypatch.setattr(
        mgr,
        "failover",
        lambda probe=None: calls.append(probe) or {"ok": True, "to": "X"},
    )
    mgr.health_check()
    assert calls == []
    assert mgr.health()["fails"] == 1
    mgr.health_check()
    assert len(calls) == 1


def test_failover_prefers_lowest_ping(tmp_path, monkeypatch):
    entries = [server(0, "DE#1"), server(1, "XX"), server(2, "NL#1"),
               server(3, "FR#1"), server(4, "US#1")]
    write_servers(tmp_path, entries)
    mgr = make_manager(tmp_path, FakeControl())
    mgr._pings = {
        "2": {"ok": True, "ms": 50},
        "3": {"ok": True, "ms": 10},
        "4": {"ok": False, "ms": None},
    }
    mgr._pings_at = int(time.time())
    switched: list[int] = []
    monkeypatch.setattr(mgr, "switch", lambda index: switched.append(index) or {})
    monkeypatch.setattr(mgr, "probe", lambda force=False: {"ok": True, "code": "204"})

    result = mgr.failover({"ok": False, "code": "000"})
    assert result["ok"] is True
    assert switched == [3]
    assert result["to"] == "FR#1"
    last = mgr.health()["last_failover"]
    assert last["from"] == "DE#1"
    assert last["to"] == "FR#1"
    assert last["index"] == 3


def test_failover_retries_next_candidate(tmp_path, monkeypatch):
    entries = [server(0, "DE#1"), server(2, "NL#1"), server(3, "FR#1")]
    write_servers(tmp_path, entries)
    mgr = make_manager(tmp_path, FakeControl())
    mgr._pings = {"2": {"ok": True, "ms": 50}, "3": {"ok": True, "ms": 10}}
    mgr._pings_at = int(time.time())
    switched: list[int] = []

    def fake_switch(index: int) -> dict:
        switched.append(index)
        if index == 3:
            raise XrayError("не поднялся")
        return {}

    monkeypatch.setattr(mgr, "switch", fake_switch)
    monkeypatch.setattr(mgr, "probe", lambda force=False: {"ok": True, "code": "204"})
    result = mgr.failover({"ok": False})
    assert result["ok"] is True
    assert switched == [3, 2]
    assert result["to"] == "NL#1"
    assert result["tried"]


def test_failover_delegates_to_registry_backend(tmp_path, monkeypatch):
    """Watchdog переключает через реестр (свежие серверы + HWID подписок)."""
    write_state(tmp_path)
    seen: list = []

    def backend(probe):
        seen.append(probe)
        return {
            "ok": True,
            "to": "vless:203.0.113.88:443",
            "to_name": "🇩🇪 ⚡ Германия",
            "tried": ["DE#1: не поднялся"],
        }

    mgr = XrayManager(FakeControl(), tmp_path, failover_backend=backend)
    switched: list = []
    monkeypatch.setattr(mgr, "switch", lambda index: switched.append(index) or {})
    result = mgr.failover({"ok": False, "code": "000"})
    assert result["ok"] is True
    assert result["to"] == "🇩🇪 ⚡ Германия"
    assert result["index"] == "vless:203.0.113.88:443"
    assert switched == []
    assert seen == [{"ok": False, "code": "000"}]
    health = mgr.health()
    assert health["fails"] == 0 and health["last_error"] is None
    assert health["last_failover"]["from"] == "DE#1"
    assert health["last_failover"]["to"] == "🇩🇪 ⚡ Германия"


def test_failover_registry_error_is_reported(tmp_path, monkeypatch):
    write_state(tmp_path)
    mgr = XrayManager(
        FakeControl(), tmp_path,
        failover_backend=lambda probe: {
            "ok": False, "error": "нет резервных серверов",
            "tried": ["NL#1: нет трафика"],
        },
    )
    switched: list = []
    monkeypatch.setattr(mgr, "switch", lambda index: switched.append(index) or {})
    result = mgr.failover({"ok": False})
    assert result["ok"] is False
    assert result["error"] == "нет резервных серверов"
    assert result["tried"] == ["NL#1: нет трафика"]
    assert switched == []
    assert mgr.health()["last_error"] == "нет резервных серверов"


def test_failover_falls_back_to_legacy_if_registry_raises(tmp_path, monkeypatch):
    entries = [server(0, "DE#1"), server(2, "NL#1")]
    write_servers(tmp_path, entries)
    mgr = XrayManager(
        FakeControl(), tmp_path,
        failover_backend=lambda probe: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    mgr._pings = {"2": {"ok": True, "ms": 10}}
    mgr._pings_at = int(time.time())
    switched: list[int] = []
    monkeypatch.setattr(mgr, "switch", lambda index: switched.append(index) or {})
    monkeypatch.setattr(mgr, "probe", lambda force=False: {"ok": True, "code": "204"})
    result = mgr.failover({"ok": False})
    assert result["ok"] is True
    assert switched == [2]


def test_failover_all_candidates_fail(tmp_path, monkeypatch):
    entries = [server(0, "DE#1"), server(2, "NL#1")]
    write_servers(tmp_path, entries)
    mgr = make_manager(tmp_path, FakeControl())
    mgr._pings = {"2": {"ok": True, "ms": 50}}
    mgr._pings_at = int(time.time())
    monkeypatch.setattr(
        mgr, "switch", lambda index: (_ for _ in ()).throw(XrayError("сломан"))
    )
    result = mgr.failover({"ok": False})
    assert result["ok"] is False
    assert mgr.health()["last_error"]


def test_active_ping_from_last_measurement(tmp_path):
    write_state(tmp_path)
    mgr = make_manager(tmp_path, FakeControl())
    mgr._pings = {"0": {"ok": True, "ms": 42}}
    mgr._pings_at = int(time.time())
    assert mgr.active_ping() == 42

# --- скорость сервера -------------------------------------------------------


def _speed_control(tmp_path: Path, answer: str) -> "FakeControl":
    return FakeControl(result=(0, answer, ""))


def test_measure_speed_parses_bytes_per_second(tmp_path):
    mgr = make_manager(tmp_path, _speed_control(tmp_path, "5000000"))
    speed = mgr.measure_speed()
    assert speed["mbit"] == 40.0
    assert speed["ok"] is True
    assert speed["at"]


def test_measure_speed_below_threshold_is_not_ok(tmp_path):
    mgr = make_manager(tmp_path, _speed_control(tmp_path, "100000"))
    speed = mgr.measure_speed()
    assert speed["mbit"] == 0.8
    assert speed["ok"] is False


def test_measure_speed_without_answer(tmp_path):
    mgr = make_manager(tmp_path, _speed_control(tmp_path, ""))
    speed = mgr.measure_speed()
    assert speed["mbit"] is None
    assert speed["ok"] is False
    assert speed["error"]


def test_bench_saves_speed_for_active_server(tmp_path, monkeypatch):
    write_state(tmp_path)
    mgr = make_manager(tmp_path, FakeControl())
    monkeypatch.setattr(
        mgr, "measure_speed", lambda: {"mbit": 42.0, "at": int(time.time()), "ok": True}
    )
    result = mgr.bench()
    assert result["name"] == "DE#1"
    assert result["mbit"] == 42.0
    assert mgr.speeds()["DE#1"]["mbit"] == 42.0
    saved = json.loads(
        (tmp_path / "var/lib/smart-dpi-vpn/vless/health.json").read_text(encoding="utf-8")
    )
    assert saved["speeds"]["DE#1"]["mbit"] == 42.0


def test_bench_requires_active_server(tmp_path):
    mgr = make_manager(tmp_path, FakeControl())
    with pytest.raises(XrayError, match="активный сервер"):
        mgr.bench()


def test_failover_prefers_faster_measured_server(tmp_path, monkeypatch):
    entries = [server(0, "DE#1"), server(2, "NL#1"), server(4, "US#1")]
    write_servers(tmp_path, entries)
    mgr = make_manager(tmp_path, FakeControl())
    mgr._pings = {
        "2": {"ok": True, "ms": 10},
        "4": {"ok": True, "ms": 30},
    }
    mgr._pings_at = int(time.time())
    mgr._health["speeds"] = {
        "NL#1": {"mbit": 4.0, "at": int(time.time()), "ok": True},
        "US#1": {"mbit": 37.0, "at": int(time.time()), "ok": True},
    }
    switched: list[int] = []
    monkeypatch.setattr(mgr, "switch", lambda index: switched.append(index) or {})
    monkeypatch.setattr(mgr, "probe", lambda force=False: {"ok": True, "code": "204"})
    monkeypatch.setattr(
        mgr, "measure_speed", lambda: {"mbit": 35.0, "at": int(time.time()), "ok": True}
    )
    result = mgr.failover({"ok": False})
    assert result["ok"] is True
    assert switched == [4], "быстрый сервер должен идти раньше низкого пинга"
    assert result["mbit"] == 35.0


def test_failover_skips_slow_server(tmp_path, monkeypatch):
    entries = [server(0, "DE#1"), server(3, "FR#1"), server(2, "NL#1")]
    write_servers(tmp_path, entries)
    mgr = make_manager(tmp_path, FakeControl())
    mgr._pings = {"3": {"ok": True, "ms": 10}, "2": {"ok": True, "ms": 50}}
    mgr._pings_at = int(time.time())
    switched: list[int] = []
    monkeypatch.setattr(mgr, "switch", lambda index: switched.append(index) or {})
    monkeypatch.setattr(mgr, "probe", lambda force=False: {"ok": True, "code": "204"})
    answers = iter([
        {"mbit": 0.5, "at": int(time.time()), "ok": False},
        {"mbit": 30.0, "at": int(time.time()), "ok": True},
    ])
    monkeypatch.setattr(mgr, "measure_speed", lambda: next(answers))
    result = mgr.failover({"ok": False})
    assert switched == [3, 2]
    assert result["to"] == "NL#1"
    assert any("медленно" in item for item in result["tried"])


def test_indicator_includes_active_endpoint(tmp_path):
    write_state(tmp_path)
    meta = tmp_path / "var/lib/smart-dpi-vpn/vless/active-meta.json"
    meta.write_text(
        json.dumps({"index": 0, "name": "DE#1", "server": "1.2.3.4", "port": 443}),
        encoding="utf-8",
    )
    mgr = make_manager(tmp_path, FakeControl())
    info = mgr.indicator()
    assert info["active_name"] == "DE#1"
    assert info["active_endpoint"] == "1.2.3.4:443"


def write_link_state(tmp_path: Path, name: str = "Мой сервер") -> None:
    state = tmp_path / "var/lib/smart-dpi-vpn/vless"
    state.mkdir(parents=True, exist_ok=True)
    (state / "link.url").write_text(
        "vless://uuid@5.6.7.8:443?security=tls#%D0%9C%D0%BE%D0%B9\n",
        encoding="utf-8",
    )
    (state / "link-meta.json").write_text(
        json.dumps(
            {
                "index": -1,
                "name": name,
                "server": "5.6.7.8",
                "port": 443,
                "transport": "tcp",
                "security": "tls",
                "link": True,
            }
        ),
        encoding="utf-8",
    )


def test_link_tile_appears_in_servers(tmp_path):
    write_state(tmp_path)
    write_link_state(tmp_path)
    mgr = make_manager(tmp_path, FakeControl())
    links = [item for item in mgr.servers() if item.get("link")]
    assert len(links) == 1
    assert links[0]["index"] == -1
    assert links[0]["name"] == "Мой сервер"
    assert links[0]["supported"] is True


def test_link_active_name_and_servers(tmp_path):
    write_state(tmp_path, active="link")
    write_link_state(tmp_path)
    mgr = make_manager(tmp_path, FakeControl())
    assert mgr.active_name() == "Мой сервер"
    assert any(
        item.get("link") and item["name"] == "Мой сервер"
        for item in mgr.servers()
    )


def test_link_tile_from_active_outbound_without_meta(tmp_path):
    """Импорт старой версией: link-meta.json нет, но ссылка активна."""
    write_state(tmp_path, active="link")
    state = tmp_path / "var/lib/smart-dpi-vpn/vless"
    (state / "outbound.json").write_text(
        json.dumps(
            {
                "type": "vless",
                "server": "5.6.7.8",
                "server_port": 443,
                "tls": {"enabled": True, "reality": {"enabled": True}},
            }
        ),
        encoding="utf-8",
    )
    mgr = make_manager(tmp_path, FakeControl())
    info = mgr._link_info()
    assert info["server"] == "5.6.7.8"
    assert info["port"] == 443
    assert info["security"] == "reality"
    assert info["link"] is True
    assert info["name"] == "VLESS по ссылке"
    assert mgr.active_name() == "VLESS по ссылке"


def test_switch_to_link_uses_saved_url(tmp_path):
    write_state(tmp_path)
    write_link_state(tmp_path)
    control = FakeControl(result=(0, "транспорт переключён на VLESS (link)\n", ""))
    mgr = make_manager(tmp_path, control)
    result = mgr.switch(-1)
    assert result["index"] == -1
    # передаётся путь к файлу, а не сама ссылка: UUID не светится в argv (ps)
    assert control.calls == [("bash", [SWITCH, "link", HOST_LINK_URL])]


def test_switch_to_link_without_saved_url(tmp_path):
    write_state(tmp_path)
    control = FakeControl()
    mgr = make_manager(tmp_path, control)
    with pytest.raises(XrayError):
        mgr.switch(-1)
    assert control.calls == []


def test_xray_speed_probe_and_fresh_speed_errors(tmp_path):
    write_state(tmp_path)
    mgr = make_manager(tmp_path, FakeControl(result=(0, "not-a-number", "")))
    res = mgr.measure_speed()
    assert res["ok"] is False and res["mbit"] is None
    assert mgr.bench()["name"] == "DE#1"
    mgr2 = make_manager(tmp_path, FakeControl(raise_on={"curl"}))
    assert mgr2.measure_speed()["ok"] is False
    assert mgr2._fresh_speed(None, {}) is None
    assert mgr2._fresh_speed("DE#1", {"DE#1": {"mbit": "x", "at": 1}}) is None
    assert mgr2._fresh_speed("DE#1", {"DE#1": {"mbit": 1, "at": 1}}) is None
    assert mgr2._fresh_speed("DE#1", {"DE#1": {"mbit": 2.5, "at": int(time.time())}}) == 2.5


def test_xray_failover_vpn_off_backend_error_and_link_branches(tmp_path):
    write_state(tmp_path, active="off")
    mgr = make_manager(tmp_path, FakeControl())
    res = mgr.failover()
    assert res["ok"] is False and "VPN" in res["error"]

    state = tmp_path / "var/lib/smart-dpi-vpn/vless"
    (state / "active").write_text("link\n", encoding="utf-8")
    (state / "outbound.json").write_text(
        json.dumps({"type": "vless", "server": "5.6.7.8", "server_port": 443,
                    "tls": {"enabled": True}}),
        encoding="utf-8",
    )
    mgr2 = make_manager(tmp_path, FakeControl())
    assert mgr2._link_info()["security"] == "tls"
    (state / "outbound.json").write_text("not json", encoding="utf-8")
    assert mgr2._link_info() is None


def test_xray_servers_invalid_and_health_disabled(tmp_path):
    state = tmp_path / "var/lib/smart-dpi-vpn/vless"
    state.mkdir(parents=True)
    (state / "subscription.json").write_text("not json", encoding="utf-8")
    mgr = make_manager(tmp_path, FakeControl())
    assert mgr.servers() == []
    mgr._health["enabled"] = False
    assert mgr.health_check()["enabled"] is False
    assert mgr.configured() is False


def test_xray_probe_cache_measure_success_and_save_speed(tmp_path):
    write_state(tmp_path)
    mgr = make_manager(tmp_path, FakeControl(result=(0, "204", "")))
    probed = mgr.probe(force=True)
    assert probed["ok"] is True and probed["code"] == "204"
    assert mgr.cached_probe()["code"] == "204"
    assert mgr.probe()["code"] == "204"

    mgr2 = make_manager(tmp_path, FakeControl(result=(0, "1250000", "")))
    speed = mgr2.measure_speed()
    assert speed["ok"] is True and speed["mbit"] == 10.0
    mgr2._save_speed(None, speed)
    mgr2._save_speed("DE#1", speed)
    assert mgr2.speeds()["DE#1"]["mbit"] == 10.0


def test_xray_health_check_vpn_off_and_disabled(tmp_path):
    write_state(tmp_path, active="off")
    mgr = make_manager(tmp_path, FakeControl())
    state = mgr.health_check()
    assert state["fails"] == 0 and state["last_error"] is None
    mgr._health["enabled"] = False
    assert mgr.health_check()["enabled"] is False


def test_xray_misc_branches(tmp_path, monkeypatch):
    import app.xray as xray_mod

    write_state(tmp_path)
    mgr = XrayManager(
        FakeControl(), tmp_path,
        settings_loader=lambda: {
            "b": True, "i": "3.6", "f": "2.5", "s": "str",
        },
    )
    assert mgr._tune("b", False) is True
    assert mgr._tune("i", 1) == 4
    assert mgr._tune("f", 1.0) == 2.5
    assert mgr._tune("s", "x") == "str"
    bad_mgr = XrayManager(
        FakeControl(), tmp_path,
        settings_loader=lambda: (_ for _ in ()).throw(ValueError("bad")),
    )
    assert bad_mgr._tune("x", 5) == 5

    # servers: не-список и не-dict записи
    vless = tmp_path / "var/lib/smart-dpi-vpn/vless"
    sub_path = vless / "subscription.json"
    sub_path.write_text(json.dumps({"entries": "bad"}), encoding="utf-8")
    assert mgr.servers() == []
    sub_path.write_text(json.dumps({"entries": [
        1,
        {"index": 0, "name": "DE#1", "supported": True, "server": "1.2.3.4",
         "port": 443},
    ]}), encoding="utf-8")
    assert len(mgr.servers()) == 1

    # _link_info: security none и невалидный port
    (vless / "active").write_text("link\n", encoding="utf-8")
    (vless / "link-meta.json").write_text("{}", encoding="utf-8")
    (vless / "outbound.json").write_text(json.dumps({
        "type": "vless", "server": "h", "server_port": "bad",
        "tls": {"enabled": False},
    }), encoding="utf-8")
    link = XrayManager(FakeControl(), tmp_path)._link_info()
    assert link["security"] == "none" and link["port"] == 0

    # probe: исключение run_host
    err_mgr = XrayManager(FakeControl(raise_on={"curl"}), tmp_path)
    probe = err_mgr.probe()
    assert probe["ok"] is False and "mock" in probe["error"]

    # _load_health: не-dict JSON
    (vless / "health.json").write_text("[]", encoding="utf-8")
    assert XrayManager(FakeControl(), tmp_path)._load_health()["fails"] == 0

    # _save_health_locked: agent-ошибка и OSError локальной записи
    class AgentControl(FakeControl):
        mode = "agent"

        def write_host_file(self, path, text):
            raise RuntimeError("agent write fail")

    agent_mgr = XrayManager(AgentControl(), tmp_path)
    agent_mgr._health = agent_mgr._load_health()
    agent_mgr._save_health_locked()

    mgr._health = mgr._load_health()
    with monkeypatch.context() as m:
        m.setattr(
            xray_mod.os, "replace",
            lambda *_a, **_kw: (_ for _ in ()).throw(OSError("ro")),
        )
        mgr._save_health_locked()

    # health_check: cooldown после недавнего failover
    (vless / "active").write_text("sub/DE#1\n", encoding="utf-8")
    mgr._health = mgr._load_health()
    mgr._health.update(enabled=True, fails=10,
                       last_failover={"at": int(time.time())})
    monkeypatch.setattr(mgr, "probe", lambda force=False: {"ok": False, "at": 1})
    monkeypatch.setattr(mgr, "configured", lambda: True)
    result = mgr.health_check()
    assert result["fails"] == 11

    # failover: guard занят
    assert mgr._failover_guard.acquire(blocking=False)
    try:
        assert mgr.failover()["ok"] is False
    finally:
        mgr._failover_guard.release()

    # failover: кандидат не отвечает на probe
    sub_path.write_text(json.dumps({"entries": [
        {"index": 0, "name": "DE#1", "supported": True, "server": "1.2.3.4",
         "port": 443, "exit_country_code": "de"},
        {"index": 1, "name": "ALT", "supported": True, "server": "5.6.7.8",
         "port": 443, "exit_country_code": "nl"},
    ]}), encoding="utf-8")
    fail_mgr = XrayManager(FakeControl(), tmp_path)
    monkeypatch.setattr(fail_mgr, "refresh_pings",
                        lambda: {"results": {}, "at": int(time.time())})
    monkeypatch.setattr(fail_mgr, "switch", lambda idx: None)
    monkeypatch.setattr(fail_mgr, "probe", lambda force=False: {"ok": False})
    res = fail_mgr.failover({"ok": False, "code": "000"})
    assert res["ok"] is False and "ALT" in res["error"]

    # _run: текст ошибки из stderr
    run_mgr = XrayManager(FakeControl(result=(1, "", "err line\n")), tmp_path)
    with pytest.raises(XrayError, match="err line"):
        run_mgr._run(["x"], 1)

    # switch: нет url-файла подписки
    (vless / "subscription.url").unlink()
    with pytest.raises(XrayError, match="URL подписки"):
        run_mgr.switch(0)

    # refresh_pings: исключение run_host
    (vless / "subscription.url").write_text("https://x\n", encoding="utf-8")
    ping_mgr = XrayManager(FakeControl(raise_on={"python3"}), tmp_path)
    with pytest.raises(XrayError, match="выполнить пинг"):
        ping_mgr.refresh_pings()

    # watchdog и background refresh: ветки while/return
    class FakeStop:
        def __init__(self):
            self.waits = 0

        def wait(self, _timeout):
            self.waits += 1
            return self.waits >= 2

        def is_set(self):
            return self.waits >= 2

    class SyncThread:
        def __init__(self, target=None, name=None, daemon=None):
            self._target = target

        def start(self):
            self._target()

    with monkeypatch.context() as m:
        m.setattr(xray_mod.threading, "Thread", SyncThread)
        wd = XrayManager(FakeControl(), tmp_path)
        wd._watchdog_stop = FakeStop()
        monkeypatch.setattr(wd, "health_check", lambda: {})
        wd.start_health_watchdog(0.01)
        bg = XrayManager(FakeControl(), tmp_path)
        bg._bg_stop = FakeStop()
        monkeypatch.setattr(bg, "refresh_pings",
                            lambda: {"results": {}, "at": 0})
        bg.start_background_refresh(0.01)


def test_xray_failover_invalid_candidate_indices(tmp_path):
    write_state(tmp_path)
    path = tmp_path / "var/lib/smart-dpi-vpn/vless/subscription.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["entries"] += [
        {"index": None, "name": "NoIndex", "supported": True},
        {"index": "bad", "name": "BadIndex", "supported": True},
    ]
    path.write_text(json.dumps(data), encoding="utf-8")
    mgr = make_manager(tmp_path, FakeControl())
    res = mgr.failover()
    assert res["ok"] is False
    assert any("NoIndex" in t for t in res["tried"])
    assert any("BadIndex" in t for t in res["tried"])


def test_xray_run_error_paths(tmp_path):
    write_state(tmp_path)
    mgr = make_manager(tmp_path, FakeControl(raise_on={"bash"}))
    with pytest.raises(XrayError):
        mgr.switch(0)
    mgr2 = make_manager(tmp_path, FakeControl(result=(2, "", "")))
    with pytest.raises(XrayError):
        mgr2.switch(0)


def test_xray_tunables_from_settings_loader(tmp_path):
    write_state(tmp_path)
    mgr = XrayManager(
        FakeControl(), tmp_path,
        settings_loader=lambda: {"failover_after": 6, "speed_ttl": 900},
    )
    assert mgr._tune("failover_after", 2) == 6
    assert mgr._tune("speed_ttl", 86400) == 900
    assert mgr._tune("missing_key", 42) == 42


def test_xray_tunables_from_db_settings(tmp_path, monkeypatch):
    from app import vpn_settings

    write_state(tmp_path)
    monkeypatch.setenv("VPN_SETTINGS_PREFIX", str(tmp_path))
    vpn_settings.save_settings({
        "failover_after": 4, "failover_interval": 90.0, "failover_tries": 5,
        "failover_cooldown": 300.0, "min_speed_mbps": 7.5, "speed_ttl": 1800,
        "xray_ping_interval": 120.0, "xray_ping_timeout": 4.0,
    })
    mgr = make_manager(tmp_path, FakeControl())
    assert mgr._tune("failover_after", 2) == 4
    assert mgr._tune("failover_interval", 60.0) == 90.0
    assert mgr._tune("min_speed_mbps", 1.5) == 7.5
    assert mgr._tune("speed_ttl", 86400) == 1800
    assert mgr._tune("xray_ping_timeout", 2.0) == 4.0
    assert mgr.health()["after"] == 4 and mgr.health()["interval"] == 90.0
