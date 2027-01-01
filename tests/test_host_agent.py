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
                  "/var/lib/smart-dpi-vpn/vpn/curl-title.conf.tmp"]),
        ("python3", ["/usr/local/sbin/vless-tool.py", "ping",
                     "/var/lib/smart-dpi-vpn/vless/subscription.json", "--json",
                     "--timeout", "2.0"]),
        ("python3", ["/usr/local/sbin/vless-tool.py", "geo-ip", "1.2.3.4"]),
        ("python3", ["/usr/local/sbin/vless-tool.py", "sub",
                     "/var/lib/smart-dpi-vpn/vpn/refresh-sub.url.tmp", "--list",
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
                  "/var/lib/smart-dpi-vpn/vpn/switch-sub.url.tmp",
                  "--index", "3", "--hwid", "hw"]),
        ("bash", ["/usr/local/sbin/vless-switch.sh", "link",
                  "/var/lib/smart-dpi-vpn/vless/link.url"]),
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
    assert agent._valid_path("/var/lib/smart-dpi-vpn/vpn/x.tmp", ("/var/lib/smart-dpi-vpn/vpn/",))
    assert not agent._valid_path("/var/lib/smart-dpi-vpn/vpn/../etc/x", ("/var/lib/smart-dpi-vpn/vpn/",))
    assert not agent._valid_path("/etc/shadow", ("/var/lib/smart-dpi-vpn/vpn/",))
    assert agent._valid_subscription_source("https://example.com/sub")
    assert agent._valid_subscription_source(
        "file:///var/lib/smart-dpi-vpn/vpn/subscriptions/a.yaml"
    )
    # совместимость этапа 1: старые пути тоже разрешены
    assert agent._valid_subscription_source(
        "file:///var/lib/amnezia/vpn/subscriptions/a.yaml"
    )
    assert agent._write_host_path_allowed("/var/lib/smart-dpi-vpn/vpn/settings.json")
    assert agent._write_host_path_allowed("/var/lib/amnezia/vpn/settings.json")
    assert agent._write_host_path_allowed("/etc/smart-dpi-vpn/awg/awg0.conf")
    assert agent._write_host_path_allowed("/etc/amnezia/amneziawg/awg0.conf")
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
    assert "/etc/smart-dpi-vpn:/host/etc/smart-dpi-vpn:ro" in compose
    assert "/var/backups/zapret2:/host/var/backups/zapret2:ro" in compose
    assert "/var/lib/zapret2:/host/var/lib/zapret2:ro" in compose
    assert "/var/lib/smart-dpi-vpn:/host/var/lib/smart-dpi-vpn:ro" in compose
    assert "/var/lib/smart-dpi-vpn/vpn:/host/var/lib/smart-dpi-vpn/vpn:ro" in compose
    assert "/var/lib/smart-dpi-vpn/vpn/state.json.lock:/host/var/lib/smart-dpi-vpn/vpn/state.json.lock" in compose
    assert "/var/lib/smart-dpi-vpn/vless:/host/var/lib/smart-dpi-vpn/vless:ro" in compose
    assert "/opt/zapret2:/host/opt/zapret2:ro" in compose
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
    root = tmp_path / "etc" / "smart-dpi-vpn"
    root.mkdir(parents=True)
    hopeless = root / "hopeless.txt"
    hopeless.write_text("old.example\n", encoding="utf-8")
    for i in range(12):
        (root / f"hopeless.txt.bak.20260101-0000{i:02d}").write_text(
            "x\n", encoding="utf-8"
        )
    awg_dir = root / "awg"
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


def test_agent_write_vless_health_and_active_modes(tmp_path, monkeypatch):
    import os
    import stat

    agent = load_agent()
    root = tmp_path / "vless"
    root.mkdir()
    active = root / "active"
    active.write_text("old\n", encoding="utf-8")
    health = root / "health.json"
    health.write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(agent, "WRITE_HOST_PATHS", frozenset({str(active), str(health)}))
    monkeypatch.setattr(
        agent, "WRITE_HOST_MODES", {str(active): 0o644, str(health): 0o600}
    )
    assert agent.handle_request({
        "op": "write_host_file", "path": str(active), "content": "off\n",
    }) == {"ok": True}
    assert agent.handle_request({
        "op": "write_host_file", "path": str(health),
        "content": '{"fails": 0}\n',
    }) == {"ok": True}
    assert active.read_text(encoding="utf-8") == "off\n"
    assert health.read_text(encoding="utf-8") == '{"fails": 0}\n'
    if os.name == "posix":
        assert stat.S_IMODE(active.stat().st_mode) == 0o644
        assert stat.S_IMODE(health.stat().st_mode) == 0o600


def test_xray_and_vless_active_use_agent_writers(tmp_path):
    from app.vpn.activation import _write_vless_active
    from app.xray import XrayManager

    class FakeControl:
        mode = "agent"

        def __init__(self):
            self.writes = []

        def write_host_file(self, path, content):
            self.writes.append((path, content))

    control = FakeControl()
    manager = XrayManager(control, tmp_path / "host")
    manager._health["fails"] = 2
    manager._save_health_locked()
    assert control.writes[-1][0].endswith("/var/lib/smart-dpi-vpn/vless/health.json")
    assert '"fails": 2' in control.writes[-1][1]

    path = tmp_path / "vless" / "active"
    path.parent.mkdir(parents=True)

    class Owner(FakeControl):
        def run_host(self, *args, **kwargs):
            return None

    owner = Owner()
    _write_vless_active(owner.run_host, path, "off\n")
    assert owner.writes[-1] == (str(path), "off\n")
    assert not path.exists()
    _write_vless_active(lambda *a, **k: None, path, "off\n")
    assert path.read_text(encoding="utf-8") == "off\n"


def test_agent_vpn_file_writes_delete_and_restrictions(tmp_path, monkeypatch):
    import os
    import re
    import stat

    agent = load_agent()
    root = tmp_path / "vpn"
    (root / "subscriptions").mkdir(parents=True)
    (root / "awg").mkdir()
    root_str = re.escape(str(root))
    monkeypatch.setattr(
        agent, "_VPN_WRITE_RE",
        re.compile(
            rf"^{root_str}/(?:settings\.json|state\.json|"
            rf"[A-Za-z0-9][A-Za-z0-9._-]{{0,63}}\.tmp)$"
        ),
    )
    monkeypatch.setattr(
        agent, "_VPN_SUB_RE",
        re.compile(rf"^{root_str}/subscriptions/[A-Za-z0-9][A-Za-z0-9._-]{{0,63}}\.ya?ml$"),
    )
    monkeypatch.setattr(
        agent, "_VPN_AWG_RE",
        re.compile(rf"^{root_str}/awg/[A-Za-z0-9][A-Za-z0-9._-]{{0,63}}\.conf$"),
    )
    monkeypatch.setattr(
        agent, "WRITE_HOST_MODES",
        {**agent.WRITE_HOST_MODES, str(root / "state.json"): 0o644},
    )
    state = root / "state.json"
    tmp = root / "switch-sub.url.tmp"
    sub = root / "subscriptions" / "abc123.yaml"
    awg = root / "awg" / "awg-abc123.conf"

    for path, content in (
        (state, '{"learned": {}}\n'),
        (tmp, "https://example/sub\n"),
        (sub, "proxies:\n"),
        (awg, "[Interface]\n"),
    ):
        assert agent.handle_request({
            "op": "write_host_file", "path": str(path), "content": content,
        }) == {"ok": True}
        assert path.read_text(encoding="utf-8") == content
    if os.name == "posix":
        assert stat.S_IMODE(state.stat().st_mode) == 0o644
        assert stat.S_IMODE(tmp.stat().st_mode) == 0o600

    for path in (tmp, sub, awg):
        assert agent.handle_request({
            "op": "delete_host_file", "path": str(path),
        }) == {"ok": True, "removed": True}
        assert not path.exists()
    assert agent.handle_request({
        "op": "delete_host_file", "path": str(tmp),
    }) == {"ok": True, "removed": False}

    bad_paths = (
        str(root / "policy-state.json"),
        str(root / "subscriptions" / "../evil.yaml"),
        str(root / "awg" / "bad name.conf"),
        "/etc/passwd",
    )
    for bad in bad_paths:
        assert "запрещён" in agent.handle_request({
            "op": "write_host_file", "path": bad, "content": "x",
        })["error"]
        assert "запрещён" in agent.handle_request({
            "op": "delete_host_file", "path": bad,
        })["error"]
    link = root / "link.tmp"
    target = root / "target.tmp"
    target.write_text("x", encoding="utf-8")
    try:
        link.symlink_to(target)
    except OSError:
        pass
    else:
        assert "симлинк" in agent.handle_request({
            "op": "delete_host_file", "path": str(link),
        })["error"]


def test_hostfs_agent_and_local_paths(tmp_path):
    from app import hostfs
    from app.context import AppContext, context_scope

    local = tmp_path / "local" / "file.txt"
    with context_scope(AppContext(control=None)):
        hostfs.write_file(local, "hello\n", mode=0o600)
        assert local.read_text(encoding="utf-8") == "hello\n"
        hostfs.delete_file(local)
        assert not local.exists()
        hostfs.delete_file(local)

    class WriteControl:
        mode = "agent"

        def __init__(self):
            self.writes = []
            self.deletes = []

        def write_host_file(self, path, content):
            self.writes.append((path, content))

        def delete_host_file(self, path):
            self.deletes.append(path)

    control = WriteControl()
    vpn_file = Path("/host/var/lib/smart-dpi-vpn/vpn/settings.json")
    with context_scope(AppContext(control=control)):
        hostfs.write_file(vpn_file, "DATA=1\n")
        assert control.writes == [(str(vpn_file), "DATA=1\n")]
        hostfs.delete_file(vpn_file)
        assert control.deletes == [str(vpn_file)]
        other = tmp_path / "other.txt"
        other.write_text("x", encoding="utf-8")
        hostfs.delete_file(other)
        assert not other.exists()


def test_control_delete_host_file_payload_and_errors(monkeypatch):
    settings = Settings(
        service="zapret2", mode="agent", nsenter_target="1",
        timeout=5.0, bin_path="/bin/true", agent_socket="/tmp/x.sock",
    )
    ctrl = ServiceControl(settings)
    captured = {}

    def fake_request(payload, timeout):
        captured["payload"] = payload
        captured["timeout"] = timeout
        return {"ok": True, "removed": True}

    monkeypatch.setattr(ctrl, "_agent_request", fake_request)
    ctrl.delete_host_file("/host/var/lib/smart-dpi-vpn/vpn/switch-sub.url.tmp")
    assert captured["payload"] == {
        "op": "delete_host_file",
        "path": "/var/lib/smart-dpi-vpn/vpn/switch-sub.url.tmp",
    }
    assert captured["timeout"] == 5.0
    mock = ServiceControl(Settings(
        service="zapret2", mode="mock", nsenter_target="1",
        timeout=5.0, bin_path="/bin/true",
    ))
    with pytest.raises(ControlError, match="delete_host_file"):
        mock.delete_host_file("/host/var/lib/smart-dpi-vpn/vpn/x.tmp")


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
    ctrl.write_host_file("/host/etc/smart-dpi-vpn/hopeless.txt", "example.org\n")
    assert captured["payload"] == {
        "op": "write_host_file",
        "path": "/etc/smart-dpi-vpn/hopeless.txt",
        "content": "example.org\n",
    }
    assert captured["timeout"] == 5.0
    mock = ServiceControl(Settings(
        service="zapret2", mode="mock", nsenter_target="1",
        timeout=5.0, bin_path="/bin/true",
    ))
    with pytest.raises(ControlError, match="write_host_file"):
        mock.write_host_file("/host/etc/smart-dpi-vpn/hopeless.txt", "x")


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
    runtime = tmp_path / "etc" / "smart-dpi-vpn" / "awg" / "awg0.conf"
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


def test_agent_backup_snapshot_and_prune(tmp_path, monkeypatch):
    import os
    import sqlite3

    agent = load_agent()
    db = tmp_path / "zapret2.sqlite3"
    conn = sqlite3.connect(str(db))
    try:
        conn.execute("CREATE TABLE t(x INTEGER)")
        conn.execute("INSERT INTO t VALUES (42)")
        conn.commit()
    finally:
        conn.close()
    backups = tmp_path / "backups"
    backups.mkdir()
    monkeypatch.setattr(agent, "ZAPRET_DB_PATH", db)
    monkeypatch.setattr(agent, "BACKUP_DIR", backups)

    first = agent.handle_request({
        "op": "backup_snapshot", "content": "FWTYPE=nftables\n", "keep": 1,
    })
    assert first["data"].startswith("data-")
    assert first["config"].startswith("config-")
    assert (backups / first["data"]).is_file()
    assert (backups / first["config"]).read_text(encoding="utf-8") == "FWTYPE=nftables\n"
    check = sqlite3.connect(str(backups / first["data"]))
    try:
        assert check.execute("SELECT x FROM t").fetchone()[0] == 42
    finally:
        check.close()
    for path in backups.iterdir():
        os.utime(path, (1, 1))

    second = agent.handle_request({
        "op": "backup_snapshot", "content": "FWTYPE=nftables\nNEW=1\n", "keep": 1,
    })
    assert (backups / second["data"]).is_file()
    assert not (backups / first["data"]).exists()
    assert not (backups / first["config"]).exists()

    assert "недопустимый keep" in agent.handle_request({
        "op": "backup_snapshot", "content": "x", "keep": 0,
    })["error"]
    assert "недопустимое содержимое" in agent.handle_request({
        "op": "backup_snapshot", "content": None, "keep": 1,
    })["error"]
    monkeypatch.setattr(agent, "ZAPRET_DB_PATH", tmp_path / "missing.sqlite3")
    assert "нет БД" in agent.handle_request({
        "op": "backup_snapshot", "content": "x", "keep": 1,
    })["error"]


def test_agent_backup_zapret2_install_prune_and_units(tmp_path, monkeypatch):
    import os
    import tarfile

    agent = load_agent()
    source = tmp_path / "opt" / "zapret2"
    (source / "bin").mkdir(parents=True)
    (source / "bin" / "nfqws2").write_text("bin", encoding="utf-8")
    backups = tmp_path / "backups"
    backups.mkdir()
    units_dir = tmp_path / "systemd"
    units_dir.mkdir()
    (units_dir / "zapret2.service").write_text("[Unit]\nDescription=old\n", encoding="utf-8")
    monkeypatch.setattr(agent, "ZAPRET_INSTALL_DIR", source)
    monkeypatch.setattr(agent, "BACKUP_DIR", backups)
    monkeypatch.setattr(agent, "UNIT_DIRS", (units_dir,))

    res = agent.handle_request({
        "op": "backup_zapret2_install", "version": "v1.0.9",
    })
    archive = backups / res["name"]
    assert res["name"].startswith("zapret2-v1.0.9-") and archive.is_file()
    with tarfile.open(archive, "r:gz") as tar:
        names = tar.getnames()
    assert any(name.endswith("bin/nfqws2") for name in names)
    assert "недопустимая версия" in agent.handle_request({
        "op": "backup_zapret2_install", "version": "../evil",
    })["error"]
    monkeypatch.setattr(agent, "ZAPRET_INSTALL_DIR", tmp_path / "missing")
    assert "нет каталога" in agent.handle_request({
        "op": "backup_zapret2_install", "version": "v1.0.9",
    })["error"]
    monkeypatch.setattr(agent, "ZAPRET_INSTALL_DIR", source)

    for i in range(7):
        path = backups / f"zapret2-old-{i}.tar.gz"
        path.write_bytes(b"x")
        ts = 1_700_000_000 + i * 100
        os.utime(path, (ts, ts))
    pruned = agent.handle_request({"op": "prune_zapret2_backups", "keep": 5})
    assert sorted(pruned["removed"]) == [
        "zapret2-old-0.tar.gz", "zapret2-old-1.tar.gz",
        "zapret2-old-2.tar.gz",
    ]
    assert archive.is_file()
    assert len(list(backups.glob("zapret2-*.tar.gz"))) == 5
    assert "недопустимый keep" in agent.handle_request({
        "op": "prune_zapret2_backups", "keep": 0,
    })["error"]

    units = agent.handle_request({
        "op": "backup_units", "names": ["zapret2.service"],
    })
    target_dir = backups / units["directory"]
    assert units["files"] == ["zapret2.service"]
    assert (target_dir / "zapret2.service").read_text(encoding="utf-8") == (
        "[Unit]\nDescription=old\n"
    )
    assert "unit запрещён" in agent.handle_request({
        "op": "backup_units", "names": ["evil.service"],
    })["error"]
    (units_dir / "zapret2.service").unlink()
    assert "не найдены" in agent.handle_request({
        "op": "backup_units", "names": ["zapret2.service"],
    })["error"]


def test_control_backup_operations_payloads(monkeypatch):
    settings = Settings(
        service="zapret2", mode="agent", nsenter_target="1",
        timeout=5.0, bin_path="/bin/true", agent_socket="/tmp/x.sock",
    )
    ctrl = ServiceControl(settings)
    calls = []

    def fake_request(payload, timeout):
        calls.append((payload, timeout))
        op = payload["op"]
        if op == "backup_snapshot":
            return {"data": "data-1.sqlite3", "config": "config-1", "size": 42}
        if op == "backup_zapret2_install":
            return {"name": "zapret2-v1.0.9-1.tar.gz"}
        if op == "prune_zapret2_backups":
            return {"removed": ["old.tar.gz"]}
        if op == "backup_units":
            return {"directory": "units-1", "files": ["zapret2.service"]}
        return {}

    monkeypatch.setattr(ctrl, "_agent_request", fake_request)
    assert ctrl.create_backup_snapshot("CFG=1\n", 3)["size"] == 42
    assert ctrl.backup_zapret2_install("v1.0.9") == "zapret2-v1.0.9-1.tar.gz"
    assert ctrl.prune_zapret2_backups(5) == ["old.tar.gz"]
    assert ctrl.backup_units(["zapret2.service"]) == {
        "directory": "units-1", "files": ["zapret2.service"],
    }
    assert calls[0][0] == {
        "op": "backup_snapshot", "content": "CFG=1\n", "keep": 3,
    }
    assert calls[0][1] >= 120.0
    assert calls[1][1] >= 180.0

    def bad_request(payload, timeout):
        if payload["op"] == "backup_zapret2_install":
            return {}
        return {"directory": 1, "files": "bad"}

    monkeypatch.setattr(ctrl, "_agent_request", bad_request)
    with pytest.raises(ControlError, match="имя бэкапа"):
        ctrl.backup_zapret2_install("v1.0.9")
    with pytest.raises(ControlError, match="backup_units"):
        ctrl.backup_units(["zapret2.service"])

    mock = ServiceControl(Settings(
        service="zapret2", mode="mock", nsenter_target="1",
        timeout=5.0, bin_path="/bin/true",
    ))
    with pytest.raises(ControlError, match="режиме agent"):
        mock.create_backup_snapshot("x", 1)


def test_updater_backups_via_agent(tmp_path):
    from app.update import UpdateError, Updater

    class FakeControl:
        mode = "agent"

        def __init__(self, fail=False):
            self.fail = fail
            self.calls = []

        def backup_zapret2_install(self, version):
            self.calls.append(("backup", version))
            if self.fail:
                raise RuntimeError("agent down")
            return "zapret2-v1.0.9-20260101-000000.tar.gz"

        def prune_zapret2_backups(self, keep):
            self.calls.append(("prune", keep))
            if self.fail:
                raise RuntimeError("agent down")
            return ["old.tar.gz"]

        def backup_units(self, names):
            self.calls.append(("units", list(names)))
            if self.fail:
                raise RuntimeError("agent down")
            return {"directory": "units-20260101-000000",
                    "files": ["zapret2.service"]}

    control = FakeControl()
    updater = Updater(
        control, types.SimpleNamespace(), host_root=tmp_path / "host",
        backup_root=tmp_path / "backups", install_dir="/opt/zapret2",
        data_root=tmp_path / "data",
    )
    backup = updater._backup_install("v1.0.9 bad!")
    assert backup == tmp_path / "backups" / "zapret2-v1.0.9-20260101-000000.tar.gz"
    assert control.calls[-1] == ("backup", "v1.0.9-bad")
    assert updater._prune_backups() == ["old.tar.gz"]
    assert control.calls[-1] == ("prune", 5)
    source = tmp_path / "source.service"
    destination = tmp_path / "host" / "etc" / "zapret2.service"
    units = updater._backup_units([(source, destination)])
    assert units == [(
        "zapret2.service",
        tmp_path / "backups" / "units-20260101-000000" / "zapret2.service",
        destination,
    )]
    assert control.calls[-1] == ("units", ["zapret2.service"])

    fail = FakeControl(fail=True)
    bad_updater = Updater(
        fail, types.SimpleNamespace(), host_root=tmp_path / "host",
        backup_root=tmp_path / "backups", install_dir="/opt/zapret2",
        data_root=tmp_path / "data",
    )
    with pytest.raises(UpdateError, match="бэкап /opt/zapret2"):
        bad_updater._backup_install("v1.0.9")
    assert bad_updater._prune_backups() == []
    with pytest.raises(UpdateError, match="unit-файлы"):
        bad_updater._backup_units([(source, destination)])

    class MalformedControl(FakeControl):
        def backup_zapret2_install(self, version):
            return "../evil.tar.gz"

        def backup_units(self, names):
            return {"directory": "../evil", "files": []}

    malformed = MalformedControl()
    weird = Updater(
        malformed, types.SimpleNamespace(), host_root=tmp_path / "host",
        backup_root=tmp_path / "backups", install_dir="/opt/zapret2",
        data_root=tmp_path / "data",
    )
    with pytest.raises(UpdateError, match="имя бэкапа"):
        weird._backup_install("v1.0.9")
    with pytest.raises(UpdateError, match="каталог unit-бэкапа"):
        weird._backup_units([(source, destination)])


def test_agent_zapret2_config_tree_install_rollback_cleanup(tmp_path, monkeypatch):
    import os
    import stat

    agent = load_agent()
    install = tmp_path / "opt" / "zapret2"
    install.mkdir(parents=True)
    (install / "config").write_text("old\n", encoding="utf-8")
    (install / "marker.txt").write_text("old tree\n", encoding="utf-8")
    update_root = tmp_path / "var" / "lib" / "zapret2" / "update"
    stage = update_root / "v9.9-20260101-000000" / "new"
    (stage / "bin").mkdir(parents=True)
    (stage / "config").write_text("new\n", encoding="utf-8")
    (stage / "bin" / "nfqws2").write_text("bin\n", encoding="utf-8")
    monkeypatch.setattr(agent, "ZAPRET_INSTALL_DIR", install)
    monkeypatch.setattr(agent, "ZAPRET_UPDATE_ROOT", update_root)

    assert agent.handle_request({
        "op": "write_zapret2_config", "content": "runtime\n",
    }) == {"ok": True}
    assert (install / "config").read_text(encoding="utf-8") == "runtime\n"
    if os.name == "posix":
        assert stat.S_IMODE((install / "config").stat().st_mode) == 0o600
    assert "недопустимое" in agent.handle_request({
        "op": "write_zapret2_config", "content": None,
    })["error"]

    bad = agent.handle_request({
        "op": "install_zapret2_tree", "source": str(tmp_path / "evil"),
    })
    assert "вне staging" in bad["error"]
    empty = update_root / "empty" / "new"
    empty.mkdir(parents=True)
    assert "нет config" in agent.handle_request({
        "op": "install_zapret2_tree", "source": str(empty),
    })["error"]
    bad_name = update_root / "stage" / "other"
    bad_name.mkdir(parents=True)
    assert "ожидается" in agent.handle_request({
        "op": "install_zapret2_tree", "source": str(bad_name),
    })["error"]

    res = agent.handle_request({
        "op": "install_zapret2_tree", "source": str(stage),
    })
    assert res["ok"] is True
    old = install.parent / res["old"]
    assert res["old"].startswith("zapret2.old.")
    assert (old / "marker.txt").read_text(encoding="utf-8") == "old tree\n"
    assert (old / "config").read_text(encoding="utf-8") == "runtime\n"
    assert (install / "config").read_text(encoding="utf-8") == "new\n"
    assert (install / "bin" / "nfqws2").read_text(encoding="utf-8") == "bin\n"
    assert not (install / "marker.txt").exists()

    rb = agent.handle_request({
        "op": "rollback_zapret2_tree", "old": res["old"],
    })
    assert rb["failed"].startswith("zapret2.failed.")
    failed = install.parent / rb["failed"]
    assert (failed / "config").read_text(encoding="utf-8") == "new\n"
    assert (install / "config").read_text(encoding="utf-8") == "runtime\n"
    assert (install / "marker.txt").read_text(encoding="utf-8") == "old tree\n"
    assert not old.exists()
    assert "недопустимое имя" in agent.handle_request({
        "op": "rollback_zapret2_tree", "old": "../evil",
    })["error"]
    assert "не найден" in agent.handle_request({
        "op": "rollback_zapret2_tree", "old": "zapret2.old.20200101-000000",
    })["error"]

    assert agent.handle_request({
        "op": "cleanup_zapret2_backup", "name": rb["failed"],
    }) == {"ok": True, "removed": True}
    assert not failed.exists()
    assert agent.handle_request({
        "op": "cleanup_zapret2_backup", "name": rb["failed"],
    }) == {"ok": True, "removed": False}
    assert "недопустимое имя" in agent.handle_request({
        "op": "cleanup_zapret2_backup", "name": "evil",
    })["error"]


def test_control_zapret2_tree_and_config_operations(monkeypatch):
    settings = Settings(
        service="zapret2", mode="agent", nsenter_target="1",
        timeout=5.0, bin_path="/bin/true", agent_socket="/tmp/x.sock",
    )
    ctrl = ServiceControl(settings)
    calls = []

    def fake_request(payload, timeout):
        calls.append((payload, timeout))
        if payload["op"] == "install_zapret2_tree":
            return {"old": "zapret2.old.20260101-000000"}
        if payload["op"] == "rollback_zapret2_tree":
            return {"failed": "zapret2.failed.20260101-000000"}
        return {"ok": True}

    monkeypatch.setattr(ctrl, "_agent_request", fake_request)
    ctrl.write_zapret2_config("FWTYPE=nftables\n")
    assert ctrl.install_zapret2_tree("/var/lib/zapret2/update/x/new") == (
        "zapret2.old.20260101-000000"
    )
    assert ctrl.rollback_zapret2_tree("zapret2.old.20260101-000000") == (
        "zapret2.failed.20260101-000000"
    )
    ctrl.cleanup_zapret2_backup("zapret2.old.20260101-000000")
    assert calls[0][0] == {
        "op": "write_zapret2_config", "content": "FWTYPE=nftables\n",
    }
    assert calls[1][1] >= 300.0
    assert calls[2][1] >= 300.0
    assert calls[3][1] >= 120.0

    def bad_response(payload, timeout):
        if payload["op"] == "install_zapret2_tree":
            return {"old": "../evil"}
        if payload["op"] == "rollback_zapret2_tree":
            return {}
        return {"ok": True}

    monkeypatch.setattr(ctrl, "_agent_request", bad_response)
    with pytest.raises(ControlError, match="старого дерева"):
        ctrl.install_zapret2_tree("/var/lib/zapret2/update/x/new")
    with pytest.raises(ControlError, match="сбойного дерева"):
        ctrl.rollback_zapret2_tree("zapret2.old.20260101-000000")

    mock = ServiceControl(Settings(
        service="zapret2", mode="mock", nsenter_target="1",
        timeout=5.0, bin_path="/bin/true",
    ))
    with pytest.raises(ControlError, match="режиме agent"):
        mock.write_zapret2_config("x")


def test_db_config_store_uses_agent_runtime_writer(tmp_path):
    from app.config_store import DBConfigStore

    calls = []
    store = DBConfigStore(
        str(tmp_path / "config"),
        runtime_writer=lambda content: calls.append(content),
    )
    store._write_runtime("FWTYPE=nftables\n")
    assert calls == ["FWTYPE=nftables\n"]
    assert not (tmp_path / "config").exists()


def test_backups_write_runtime_config_via_agent(tmp_path, monkeypatch):
    from app import backups
    from app.context import AppContext, context_scope

    class WriterControl:
        mode = "agent"

        def __init__(self, fail=False):
            self.fail = fail
            self.written = []

        def write_zapret2_config(self, content):
            if self.fail:
                raise RuntimeError("agent down")
            self.written.append(content)

    control = WriterControl()
    with context_scope(AppContext(control=control)):
        backups._write_runtime_config("FWTYPE=nftables\n")
    assert control.written == ["FWTYPE=nftables\n"]
    with context_scope(AppContext(control=WriterControl(fail=True))):
        with pytest.raises(OSError, match="agent down"):
            backups._write_runtime_config("x")
    cfg = tmp_path / "config"
    monkeypatch.setattr(backups, "CONFIG_PATH", cfg)
    with context_scope(AppContext(control=AppContext().control)):
        backups._write_runtime_config("LOCAL=1\n")
    assert cfg.read_text(encoding="utf-8") == "LOCAL=1\n"


def test_backups_create_data_archive_via_agent(tmp_path, monkeypatch):
    from app import backups
    from app.context import AppContext, context_scope

    class FakeControl:
        mode = "agent"

        def __init__(self, fail=False):
            self.fail = fail
            self.called = None

        def create_backup_snapshot(self, content, keep):
            self.called = (content, keep)
            if self.fail:
                raise RuntimeError("agent down")
            return {"data": "data-1.sqlite3", "config": "config-1", "size": 7}

    monkeypatch.setattr(
        backups.db_store, "read_config_document",
        lambda key: {"content": "FWTYPE=nftables\n"},
    )
    control = FakeControl()
    with context_scope(AppContext(control=control)):
        result = backups.create_data_archive()
    assert result == {
        "data": "data-1.sqlite3", "config": "config-1", "size": 7,
    }
    assert control.called == ("FWTYPE=nftables\n", backups.KEEP_DATA_ARCHIVES)

    cfg = tmp_path / "config"
    cfg.write_text("FROM_FILE=1\n", encoding="utf-8")
    monkeypatch.setattr(backups, "CONFIG_PATH", cfg)
    monkeypatch.setattr(
        backups.db_store, "read_config_document", lambda key: None
    )
    control2 = FakeControl()
    with context_scope(AppContext(control=control2)):
        assert backups.create_data_archive()["data"] == "data-1.sqlite3"
    assert control2.called[0] == "FROM_FILE=1\n"

    bad = FakeControl(fail=True)
    with context_scope(AppContext(control=bad)):
        with pytest.raises(backups.BackupError, match="agent down"):
            backups.create_data_archive()
    monkeypatch.setattr(backups, "CONFIG_PATH", tmp_path / "missing")
    with context_scope(AppContext(control=FakeControl())):
        with pytest.raises(backups.BackupError):
            backups.create_data_archive()
