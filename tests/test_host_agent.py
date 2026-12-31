"""Тесты ограниченного host-agent и режима CONTROL_MODE=agent."""
from __future__ import annotations

import importlib.util
import json
import socket
import subprocess
import threading
import time
import types
from pathlib import Path

import pytest

from app.control import ControlError, ServiceControl, Settings

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "tools" / "host-agent" / "sdv_host_agent.py"


def load_agent():
    spec = importlib.util.spec_from_file_location("sdv_host_agent_test", AGENT)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("systemctl", ["show", "-p", "ActiveState", "-p", "SubState",
                       "-p", "UnitFileState", "-p", "ActiveEnterTimestamp",
                       "--", "zapret2"]),
        ("systemctl", ["restart", "--", "retry-relay"]),
        ("systemctl", ["is-active", "--quiet", "retry-relay"]),
        ("systemctl", ["daemon-reload"]),
        ("systemctl", ["reset-failed", "smart-dpi-project-update"]),
        ("journalctl", ["-u", "zapret2", "-n", "20", "--no-pager",
                        "--output=short-iso", "-q"]),
        ("journalctl", ["-t", "smart-vpn", "-n", "10", "--no-pager",
                        "--output=short", "-q"]),
        ("cat", ["/run/retry-relay/status.json"]),
        ("cat", ["/opt/smartdns/VERSION"]),
        ("nft", ["list", "table", "inet", "retry_relay"]),
        ("ping", ["-c", "1", "-W", "2", "-I", "enp2s0", "10.0.0.1"]),
        ("resolvectl", ["status"]),
        ("ip", ["link", "show", "vless0"]),
        ("awg", ["show", "awg0", "latest-handshakes"]),
        ("awg", ["--version"]),
        ("amneziawg-go", ["--version"]),
        ("curl", ["-s", "-o", "/dev/null", "-m", "10", "-w", "%{http_code}",
                  "--socks5-hostname", "127.0.0.1:10809",
                  "https://www.google.com/generate_204"]),
        ("curl", ["-4", "-sS", "-L", "-D", "-", "-o", "/dev/null", "-m", "20",
                  "-A", "vless-tool/1", "-K",
                  "/var/lib/amnezia/vpn/curl-title.conf.tmp"]),
        ("python3", ["/usr/local/sbin/vless-tool.py", "ping",
                     "/var/lib/amnezia/vless/subscription.json", "--json",
                     "--timeout", "2.0"]),
        ("python3", ["/usr/local/sbin/vless-tool.py", "geo-ip", "1.2.3.4"]),
        ("python3", ["/usr/local/sbin/vless-tool.py", "sub",
                     "/var/lib/amnezia/vpn/refresh-sub.url.tmp", "--list",
                     "--hwid", "test-hwid"]),
        ("/usr/bin/python3", ["/usr/local/sbin/dns-config.py", "list"]),
        ("/usr/bin/python3", ["/usr/local/sbin/dns-config.py", "add", "My",
                              "doh", "https://dns.example/dns-query",
                              "--host-ip", "1.2.3.4", "--dnssec"]),
        ("/usr/bin/python3", ["/usr/local/sbin/dns-monitor.py", "--json"]),
        ("/usr/bin/python3", ["/usr/local/sbin/vpn-core.py",
                              "--geo-refresh"]),
        ("/usr/local/sbin/vpn-policy-ctl.sh", ["apply"]),
        ("bash", ["/usr/local/sbin/vpn-restore-internet.sh"]),
        ("bash", ["/usr/local/sbin/vless-off.sh"]),
        ("bash", ["/usr/local/sbin/vless-exit-geo.sh"]),
        ("bash", ["/usr/local/sbin/vless-switch.sh", "sub",
                  "/var/lib/amnezia/vpn/switch-sub.url.tmp",
                  "--index", "3", "--hwid", "hw"]),
        ("bash", ["/usr/local/sbin/vless-switch.sh", "link",
                  "/var/lib/amnezia/vless/link.url"]),
        ("bash", ["/opt/smart-dpi-vpn.src/packaging/install.sh", "check"]),
        ("bash", ["/usr/local/sbin/awg-update.sh", "install",
                  "--tools-tag", "v3.1.1", "--tools-sha", "a" * 64,
                  "--go-tag", "v3.1.2"]),
        ("bash", ["/usr/local/sbin/install-vless.sh", "--ref", "1.14.12"]),
        ("bash", ["/usr/local/sbin/install-smartdns.sh", "--ref",
                  "Release48.5", "--sha256", "b" * 64]),
        ("bash", ["-c",
                  "systemctl enable amneziawg >/dev/null 2>&1 || true; "
                  "systemctl restart amneziawg"]),
        ("systemd-run", ["--unit=smart-dpi-project-update", "--collect",
                         "bash", "/usr/local/sbin/update-project.sh",
                         "--sha", "c" * 40]),
        ("/opt/zapret2/nfq2/nfqws2", ["--dry-run", "--qnum=9999",
                                      "--filter-tcp=443"]),
        ("/opt/zapret2/nfq2/nfqws2", ["--version"]),
        ("/opt/sing-box/sing-box", ["version"]),
        ("/opt/smartdns/smartdns", ["-v"]),
        ("/var/lib/zapret2/update/v1.0.9-20261230/extract/repo/binaries/"
         "linux-x86_64/nfqws2", ["--version"]),
    ],
)
def test_agent_allows_known_commands(tool, args):
    agent = load_agent()
    cmd = agent.validate_command(tool, args)
    assert cmd


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("systemctl", ["poweroff"]),
        ("systemctl", ["restart", "--", "sshd"]),
        ("cat", ["/etc/shadow"]),
        ("nft", ["flush", "ruleset"]),
        ("ping", ["-c", "1", "-W", "2", "-I", "x;id", "1.1.1.1"]),
        ("curl", ["-s", "-o", "/tmp/x", "https://example.com"]),
        ("curl", ["-s", "-o", "/dev/null", "file:///etc/passwd"]),
        ("python3", ["/bin/sh", "-c", "id"]),
        ("python3", ["/usr/local/sbin/dns-config.py", "import-evil"]),
        ("bash", ["-c", "rm -rf /"]),
        ("bash", ["/tmp/evil.sh"]),
        ("bash", ["/usr/local/sbin/install-vless.sh", "--ref", "bad tag"]),
        ("systemd-run", ["--unit=x", "bash", "/tmp/evil.sh"]),
        ("/opt/zapret2/nfq2/nfqws2", ["--evil"]),
        ("/usr/bin/id", []),
        ("cat", ["/run/retry-relay/status.json", "extra"]),
    ],
)
def test_agent_rejects_unknown_commands(tool, args):
    agent = load_agent()
    with pytest.raises(agent.AgentPolicyError):
        agent.validate_command(tool, args)


def test_agent_write_unit_only_known_files(tmp_path, monkeypatch):
    agent = load_agent()
    system_dir = tmp_path / "etc"
    lib_dir = tmp_path / "lib"
    system_dir.mkdir()
    lib_dir.mkdir()
    unit = system_dir / "zapret2.service"
    unit.write_text("[Unit]\nDescription=old\n", encoding="utf-8")
    monkeypatch.setattr(agent, "UNIT_DIRS", (system_dir, lib_dir))

    res = agent.handle_request({
        "op": "write_unit", "name": "zapret2.service",
        "content": "[Unit]\nDescription=new\n",
    })
    assert res == {"ok": True}
    assert unit.read_text(encoding="utf-8") == "[Unit]\nDescription=new\n"
    assert (unit.stat().st_mode & 0o777) == 0o644

    bad = agent.handle_request({
        "op": "write_unit", "name": "evil.service", "content": "x",
    })
    assert "запрещён" in bad["error"]
    missing = agent.handle_request({
        "op": "write_unit", "name": "zapret2-list-update.service",
        "content": "x",
    })
    assert "не найден" in missing["error"]
    symlink = system_dir / "zapret2-list-update.timer"
    symlink.symlink_to(unit)
    res_link = agent.handle_request({
        "op": "write_unit", "name": "zapret2-list-update.timer",
        "content": "x",
    })
    assert "не найден" in res_link["error"]
    bad_content = agent.handle_request({
        "op": "write_unit", "name": "zapret2.service", "content": 123,
    })
    assert "недопустимое" in bad_content["error"]


def test_agent_handle_request_validation_and_execute(monkeypatch):
    agent = load_agent()
    assert "некорректный" in agent.handle_request([])["error"]
    assert "операция" in agent.handle_request({"op": "shell"})["error"]
    assert "tool" in agent.handle_request({"tool": 1, "args": []})["error"]
    assert "timeout" in agent.handle_request(
        {"tool": "resolvectl", "args": ["status"], "timeout": True}
    )["error"]
    assert "timeout" in agent.handle_request(
        {"tool": "resolvectl", "args": ["status"], "timeout": 9999}
    )["error"]
    assert "timeout" in agent.handle_request(
        {"tool": "resolvectl", "args": ["status"], "timeout": "bad"}
    )["error"]
    assert "args" in agent.handle_request(
        {"tool": "resolvectl", "args": "status"}
    )["error"]

    def fake_run(cmd, **kwargs):
        assert cmd == ["resolvectl", "status"]
        return types.SimpleNamespace(returncode=0, stdout="ok\n", stderr="")

    monkeypatch.setattr(agent.subprocess, "run", fake_run)
    ok = agent.handle_request({"tool": "resolvectl", "args": ["status"]})
    assert ok == {"returncode": 0, "stdout": "ok\n", "stderr": ""}

    def timeout_run(*args, **kwargs):
        raise subprocess.TimeoutExpired("x", 1)

    monkeypatch.setattr(agent.subprocess, "run", timeout_run)
    assert agent.handle_request(
        {"tool": "resolvectl", "args": ["status"], "timeout": 1}
    )["returncode"] == 124

    def oserror_run(*args, **kwargs):
        raise OSError("no exec")

    monkeypatch.setattr(agent.subprocess, "run", oserror_run)
    assert agent.handle_request(
        {"tool": "resolvectl", "args": ["status"]}
    )["returncode"] == 127


def test_agent_server_and_control_agent_mode(tmp_path, monkeypatch):
    agent = load_agent()
    system_dir = tmp_path / "systemd"
    system_dir.mkdir()
    unit = system_dir / "zapret2.service"
    unit.write_text("[Unit]\n", encoding="utf-8")
    monkeypatch.setattr(agent, "UNIT_DIRS", (system_dir,))
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return types.SimpleNamespace(returncode=0, stdout="active\n", stderr="")

    monkeypatch.setattr(agent.subprocess, "run", fake_run)
    sock_path = tmp_path / "agent.sock"
    server = agent.HostAgentServer(str(sock_path), agent._Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        deadline = time.time() + 2
        while not sock_path.exists() and time.time() < deadline:
            time.sleep(0.01)
        settings = Settings(
            service="zapret2", mode="agent", nsenter_target="1",
            timeout=5.0, bin_path="/opt/zapret2/nfq2/nfqws2",
            agent_socket=str(sock_path),
        )
        ctrl = ServiceControl(settings)
        assert ctrl.mode == "agent"
        proc = ctrl.run_host("systemctl", ["is-active", "zapret2"])
        assert proc.returncode == 0 and proc.stdout == "active\n"
        assert calls[-1][:3] == ["systemctl", "is-active", "zapret2"]
        ctrl.write_unit("zapret2.service", "[Unit]\nDescription=agent\n")
        assert "agent" in unit.read_text(encoding="utf-8")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    with pytest.raises(ControlError, match="host-agent"):
        ServiceControl(settings).run_host("resolvectl", ["status"])


def test_agent_server_large_and_bad_requests(tmp_path, monkeypatch):
    agent = load_agent()
    monkeypatch.setattr(agent, "MAX_REQUEST", 512)
    sock_path = tmp_path / "agent.sock"
    server = agent.HostAgentServer(str(sock_path), agent._Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        deadline = time.time() + 2
        while not sock_path.exists() and time.time() < deadline:
            time.sleep(0.01)
        for payload in (b"{bad json\n", b"x" * 1024 + b"\n"):
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                conn.connect(str(sock_path))
                conn.sendall(payload)
                data = conn.recv(4096)
            response = json.loads(data.decode("utf-8"))
            assert "error" in response
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_agent_wait_unit_paths_validation(tmp_path, monkeypatch):
    agent = load_agent()
    assert agent._valid_path("/var/lib/amnezia/vpn/x.tmp", ("/var/lib/amnezia/vpn/",))
    assert not agent._valid_path("/var/lib/amnezia/vpn/../etc/x", ("/var/lib/amnezia/vpn/",))
    assert not agent._valid_path("/etc/shadow", ("/var/lib/amnezia/vpn/",))
    assert agent._valid_subscription_source("https://example.com/sub")
    assert agent._valid_subscription_source(
        "file:///var/lib/amnezia/vpn/subscriptions/a.yaml"
    )
    assert not agent._valid_subscription_source("file:///etc/passwd")
    assert not agent._valid_subscription_source("/etc/passwd")


def test_compose_uses_host_agent_and_unprivileged_container():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "\n    privileged: true" not in compose
    assert "\n    pid: host" not in compose
    assert "\n      - /:/host" not in compose
    assert "read_only: true" in compose
    assert "cap_drop:" in compose
    assert "no-new-privileges:true" in compose
    assert "CONTROL_MODE: ${CONTROL_MODE:-agent}" in compose
    assert "/run/sdv-agent:/run/sdv-agent:rslave" in compose
    assert "/etc/amnezia:/host/etc/amnezia:ro" in compose
    assert "${INSTALL_DIR:-/opt/smart-dpi-vpn}/secrets:" in compose
    assert "${INSTALL_DIR:-/opt/smart-dpi-vpn}/.env:" in compose
    assert "\n      - /opt/smart-dpi-vpn:/host/opt/smart-dpi-vpn" not in compose


def test_agent_unit_keeps_socket_directory_on_restart():
    unit = (ROOT / "packaging" / "files" / "smart-dpi-agent.service").read_text(
        encoding="utf-8"
    )
    assert "RuntimeDirectory=" not in unit
    assert "ExecStartPre=/bin/mkdir -p /run/sdv-agent" in unit
    assert "Restart=always" in unit


def test_agent_mode_settings_and_write_unit_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTROL_MODE", "agent")
    monkeypatch.setenv("HOST_AGENT_SOCKET", str(tmp_path / "x.sock"))
    settings = Settings.from_env()
    assert settings.mode == "agent"
    assert settings.agent_socket == str(tmp_path / "x.sock")
    mock = ServiceControl(Settings(
        service="zapret2", mode="mock", nsenter_target="1",
        timeout=5.0, bin_path="/bin/true",
    ))
    assert mock.mode == "mock"
    with pytest.raises(ControlError, match="write_unit"):
        mock.write_unit("zapret2.service", "[Unit]\n")


def test_agent_write_host_file_policy_and_backups(tmp_path, monkeypatch):
    import os
    import stat

    agent = load_agent()
    root = tmp_path / "etc" / "amnezia"
    root.mkdir(parents=True)
    hopeless = root / "hopeless.txt"
    hopeless.write_text("old.example\n", encoding="utf-8")
    for i in range(12):
        (root / f"hopeless.txt.bak.20260101-0000{i:02d}").write_text(
            "x\n", encoding="utf-8"
        )
    awg_dir = root / "amneziawg"
    awg_dir.mkdir()
    awg = awg_dir / "awg0.conf"
    monkeypatch.setattr(
        agent, "WRITE_HOST_PATHS", frozenset({str(hopeless), str(awg)})
    )

    res = agent.handle_request({
        "op": "write_host_file", "path": str(hopeless),
        "content": "new.example\n",
    })
    assert res == {"ok": True}
    assert hopeless.read_text(encoding="utf-8") == "new.example\n"
    backups = list(root.glob("hopeless.txt.bak.*"))
    assert len(backups) == 10
    if os.name == "posix":
        assert stat.S_IMODE(hopeless.stat().st_mode) == 0o600

    res_awg = agent.handle_request({
        "op": "write_host_file", "path": str(awg), "content": "[Interface]\n",
    })
    assert res_awg == {"ok": True}
    assert awg.read_text(encoding="utf-8") == "[Interface]\n"
    assert not list(awg_dir.glob("awg0.conf.bak.*"))

    bad = agent.handle_request({
        "op": "write_host_file", "path": "/etc/passwd", "content": "x",
    })
    assert "запрещён" in bad["error"]
    bad_content = agent.handle_request({
        "op": "write_host_file", "path": str(awg), "content": None,
    })
    assert "недопустимое" in bad_content["error"]
    link_target = root / "hopeless.txt"
    symlink = root / "link"
    try:
        symlink.symlink_to(link_target)
    except OSError:
        pass
    else:
        monkeypatch.setattr(
            agent, "WRITE_HOST_PATHS",
            frozenset({str(hopeless), str(awg), str(symlink)}),
        )
        res_link = agent.handle_request({
            "op": "write_host_file", "path": str(symlink), "content": "x",
        })
        assert "недопустимый путь" in res_link["error"]


def test_control_write_host_file_payload_and_errors(monkeypatch):
    settings = Settings(
        service="zapret2", mode="agent", nsenter_target="1",
        timeout=5.0, bin_path="/bin/true", agent_socket="/tmp/x.sock",
    )
    ctrl = ServiceControl(settings)
    captured = {}

    def fake_request(payload, timeout):
        captured["payload"] = payload
        captured["timeout"] = timeout
        return {"ok": True}

    monkeypatch.setattr(ctrl, "_agent_request", fake_request)
    ctrl.write_host_file("/host/etc/amnezia/hopeless.txt", "example.org\n")
    assert captured["payload"] == {
        "op": "write_host_file",
        "path": "/etc/amnezia/hopeless.txt",
        "content": "example.org\n",
    }
    assert captured["timeout"] == 5.0
    mock = ServiceControl(Settings(
        service="zapret2", mode="mock", nsenter_target="1",
        timeout=5.0, bin_path="/bin/true",
    ))
    with pytest.raises(ControlError, match="write_host_file"):
        mock.write_host_file("/host/etc/amnezia/hopeless.txt", "x")


def test_split_and_awg_use_agent_writer(tmp_path):
    from app.split import SplitError, SplitMonitor
    from app.vpn.activation import _write_awg_runtime

    hopeless_path = tmp_path / "hopeless.txt"
    settings = types.SimpleNamespace(hopeless_path=hopeless_path)
    calls = []
    monitor = SplitMonitor(
        lambda *a, **k: None,
        settings,
        write_host_file=lambda path, content: calls.append((path, content)),
    )
    assert monitor.set_hopeless("example.org\n")["ok"] is True
    assert calls == [(str(hopeless_path), "example.org\n")]

    def fail_writer(path, content):
        raise RuntimeError("agent down")

    failing = SplitMonitor(lambda *a, **k: None, settings, write_host_file=fail_writer)
    with pytest.raises(SplitError, match="agent down"):
        failing.set_hopeless("example.org\n")

    class Owner:
        mode = "agent"

        def __init__(self):
            self.written = []

        def run_host(self, *args, **kwargs):
            return None

        def write_host_file(self, path, content):
            self.written.append((path, content))

    owner = Owner()
    runtime = tmp_path / "etc" / "amnezia" / "amneziawg" / "awg0.conf"
    _write_awg_runtime(owner.run_host, runtime, "[Interface]\n")
    assert owner.written == [(str(runtime), "[Interface]\n")]
    assert not runtime.exists()

    _write_awg_runtime(lambda *a, **k: None, runtime, "[Interface]\n")
    assert runtime.read_text(encoding="utf-8") == "[Interface]\n"


def test_updater_units_use_agent_write_unit(tmp_path):
    from app.update import UpdateError, Updater

    class FakeControl:
        mode = "agent"

        def __init__(self):
            self.written = []

        def write_unit(self, name, content):
            self.written.append((name, content))

    control = FakeControl()
    updater = Updater(control, types.SimpleNamespace(), host_root=tmp_path)
    source = tmp_path / "source.service"
    source.write_text("[Unit]\nDescription=new\n", encoding="utf-8")
    destination = tmp_path / "zapret2.service"
    destination.write_text("[Unit]\nDescription=old\n", encoding="utf-8")
    changed = updater._install_units([(source, destination)], [])
    assert changed == ["zapret2.service"]
    assert control.written == [
        ("zapret2.service", "[Unit]\nDescription=new\n")
    ]
    backup = tmp_path / "backup.service"
    backup.write_text("[Unit]\nDescription=old\n", encoding="utf-8")
    updater._restore_units([("zapret2.service", backup, destination)])
    assert control.written[-1][1] == "[Unit]\nDescription=old\n"

    class FailControl(FakeControl):
        def write_unit(self, name, content):
            raise RuntimeError("agent down")

    fail_updater = Updater(FailControl(), types.SimpleNamespace(), host_root=tmp_path)
    destination.write_text("[Unit]\nDescription=older\n", encoding="utf-8")
    with pytest.raises(UpdateError, match="agent down"):
        fail_updater._install_units([(source, destination)], [])
    fail_updater._restore_units([("zapret2.service", backup, destination)])
