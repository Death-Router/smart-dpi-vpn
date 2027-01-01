"""Тесты SplitMonitor: парсинг состояния, валидация, действия, HTTP-маршруты."""

import subprocess
from pathlib import Path

import pytest

from app.split import (
    Settings,
    SplitError,
    SplitMonitor,
    _strip_journal_prefix,
)


def make_settings(tmp_path: Path) -> Settings:
    host = tmp_path / "host"
    for sub in (
        "etc/smart-dpi-vpn",
        "var/lib/smart-dpi-vpn",
        "sys/class/net",
        "run/smart-dpi-vpn/routed",
        "run/smart-dpi-vpn/hopeless",
        "run/smart-dpi-vpn/cand",
    ):
        (host / sub).mkdir(parents=True, exist_ok=True)
    return Settings(
        hopeless_path=host / "etc/smart-dpi-vpn/hopeless.txt",
        state_dir=host / "var/lib/smart-dpi-vpn",
        sysfs_dir=host / "sys/class/net",
        smart_dir=host / "run/smart-dpi-vpn",
        install_sh="/root/smart-dpi-vpn/packaging/install.sh",
        iface="awg0",
        check_timeout=150.0,
    )


def completed(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


class FakeHost:
    def __init__(self, responses=None, fail_tools=()):
        self.responses = responses or {}
        self.fail_tools = set(fail_tools)
        self.calls = []

    def __call__(self, tool, args, timeout=None):
        self.calls.append((tool, list(args)))
        if tool in self.fail_tools:
            raise RuntimeError(f"{tool} недоступен (mock)")
        key = (tool, args[0] if args else "")
        proc = self.responses.get(key)
        if proc is None:
            proc = completed()
        return proc


@pytest.fixture()
def env(tmp_path):
    st = make_settings(tmp_path)
    (st.state_dir / "premium").mkdir()
    (st.state_dir / "premium" / "active_country").write_text("gl\n")
    (st.state_dir / "endpoint").write_text("198.51.100.7\n")
    (st.sysfs_dir / "awg0").mkdir()
    host = FakeHost(
        responses={
            ("awg", "show"): completed("peer\t1796836423\n"),
            ("journalctl", "-t"): completed("line1\nline2\n"),
        }
    )
    return {"settings": st, "host": host, "monitor": SplitMonitor(host, st)}


# --- статус -----------------------------------------------------------------


def test_status_tunnel(env):
    data = env["monitor"].status()
    assert data["tunnel"]["up"] is True
    # Amnezia Premium удалён: старое premium/active_country (gl из фикстуры)
    # больше не читается, страна живёт в реестре/xray — здесь legacy-поля None.
    assert data["tunnel"]["active"] is None
    assert data["tunnel"]["active_name"] is None
    assert "pool" not in data["tunnel"]
    assert data["tunnel"]["handshake_age"] >= 0


def test_status_handshake_age_is_none_without_handshake(env):
    env["host"].responses[("awg", "show")] = completed("peer\t0\n")
    data = env["monitor"].status()
    assert data["tunnel"]["handshake_age"] is None


def test_status_tspu_entries(env):
    st = env["settings"]
    routed = st.smart_dir / "routed"
    (routed / "api.mixpanel.com").write_text("1 0 0\n")
    (routed / "api.mixpanel.com.ips").write_text("1.2.3.4\n")
    (routed / "90.156.232.26.bare").write_text("123\n")
    (routed / "90.156.232.26.bare.ips").write_text("90.156.232.26\n")
    (routed / "x.chk").write_text("ok\n")
    (st.smart_dir / "hopeless" / "wns.notify.trafficmanager.net").write_text("999\n")
    (st.smart_dir / "cand" / "1.2.3.4").write_text("3\n")
    data = env["monitor"].status()["tspu"]
    assert {"name": "api.mixpanel.com", "bare": False} in data["routed"]
    assert {"name": "90.156.232.26", "bare": True} in data["routed"]
    assert len(data["routed"]) == 2
    assert data["hopeless_auto"] == ["wns.notify.trafficmanager.net"]
    assert data["candidates"] == 1


def test_status_degrades_when_host_unavailable(tmp_path):
    st = make_settings(tmp_path)
    monitor = SplitMonitor(FakeHost(fail_tools=("awg", "journalctl")), st)
    data = monitor.status()
    assert data["tunnel"]["handshake_age"] is None
    assert data["tunnel"]["transfer"] is None


# --- check ------------------------------------------------------------------


def test_check_parses_pass_fail(env):
    output = (
        "\x1b[32mPASS\x1b[0m split.env\n"
        "PASS интерфейс awg0\n"
        "\x1b[31mFAIL\x1b[0m маяк через awg0\n"
        "———\n"
        "PASS=2 FAIL=1\n"
    )
    env["host"].responses[("bash", "/root/smart-dpi-vpn/packaging/install.sh")] = completed(
        output, returncode=1
    )
    data = env["monitor"].check()
    assert data["passed"] == 2
    assert data["failed"] == 1
    assert data["items"][0] == {"name": "split.env", "ok": True}
    assert data["items"][2] == {"name": "маяк через awg0", "ok": False}


def test_check_requires_results(env):
    env["host"].responses[("bash", "/root/smart-dpi-vpn/packaging/install.sh")] = completed("")
    with pytest.raises(SplitError, match="не дал результатов"):
        env["monitor"].check()


# --- журналы и маяк -----------------------------------------------------------


def test_logs_smart(env):
    data = env["monitor"].logs("smart", 50)
    assert data["tag"] == "smart"
    assert data["lines"] == ["line1", "line2"]


def test_logs_rejects_unknown_tag(env):
    with pytest.raises(SplitError, match="Неизвестный журнал"):
        env["monitor"].logs("bogus", 10)


def test_health_parses_code(env):
    env["host"].responses[("curl", "-s")] = completed("200")
    data = env["monitor"].health()
    assert data["code"] == 200


# --- действия -----------------------------------------------------------------


def test_service_action_rejects_unknown(env):
    with pytest.raises(SplitError, match="Недопустимое"):
        env["monitor"].service_action("destroy")


def test_restart_tunnel(env):
    data = env["monitor"].restart_tunnel()
    assert data["ok"] is True
    assert ("systemctl", ["restart", "amneziawg"]) in env["host"].calls


# --- hopeless -----------------------------------------------------------------


def test_hopeless_roundtrip_and_validation(env):
    st = env["settings"]
    st.hopeless_path.write_text("# пусто\n")
    assert "пусто" in env["monitor"].get_hopeless()["text"]
    env["monitor"].set_hopeless("# вручную\nwns.notify.trafficmanager.net\n")
    assert "wns" in st.hopeless_path.read_text(encoding="utf-8")
    with pytest.raises(SplitError, match="некорректный домен"):
        env["monitor"].set_hopeless("не домен\n")

def test_strip_journal_prefix_with_pid():
    line = "Dec 10 09:41:57 mini-pc-ubuntu smart-vpn[344266]: TSPU: 1.2.3.4 — коннекты"
    assert _strip_journal_prefix(line) == "Dec 10 09:41:57  TSPU: 1.2.3.4 — коннекты"


def test_strip_journal_prefix_without_pid():
    line = "Dec 10 09:43:46 host smart-vpn: сообщение"
    assert _strip_journal_prefix(line) == "Dec 10 09:43:46  сообщение"


def test_strip_journal_prefix_keeps_unknown_lines():
    assert _strip_journal_prefix("garbage") == "garbage"
