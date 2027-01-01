"""Регрессионные тесты по ревью 7.8.0 (отключение VPN, docker-proxy лимит, argv-секреты)."""
from __future__ import annotations

import base64
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main, vpn_lists, vpn_registry, vpn_settings
from app import split as split_mod

ROOT = Path(__file__).resolve().parents[1]


def auth_header(user: str = "admin", password: str = "test-password-123") -> dict:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


@pytest.fixture()
def client():
    with TestClient(main.app) as test_client:
        yield test_client


def test_rate_limit_does_not_block_valid_credentials(client):
    """docker-proxy скрывает IP: чужие ошибки не должны запирать админа."""
    main._auth_failures.clear()
    try:
        for _ in range(main._AUTH_MAX_FAILS):
            resp = client.get("/api/status", headers=auth_header(password="wrong"))
            assert resp.status_code == 401
        blocked = client.get("/api/status", headers=auth_header(password="wrong"))
        assert blocked.status_code == 429
        # верные креды проходят даже при исчерпанном лимите и сбрасывают счётчик
        ok = client.get("/api/status", headers=auth_header())
        assert ok.status_code == 200
        assert client.get("/api/status", headers=auth_header(password="wrong")).status_code == 401
    finally:
        main._auth_failures.clear()


def test_auth_failure_tracking_evicts_oldest_not_all(monkeypatch):
    monkeypatch.setattr(main, "_AUTH_MAX_TRACKED_IPS", 2)
    main._auth_failures.clear()
    try:
        main._record_auth_failure("a", 100.0)
        main._record_auth_failure("b", 101.0)
        main._record_auth_failure("c", 102.0)
        assert set(main._auth_failures) == {"b", "c"}
        # окно истекло — клиент больше не ограничен
        assert main._is_auth_rate_limited("c", 102.0 + main._AUTH_FAIL_WINDOW + 1) is False
    finally:
        main._auth_failures.clear()


def test_restore_internet_uses_deactivate_vpn(client, monkeypatch):
    calls: list = []

    def fake_deactivate(run_host):
        calls.append(run_host)
        return {"ok": True, "deactivated": True}

    monkeypatch.setattr(main.vpn_registry_store, "deactivate_vpn", fake_deactivate)
    resp = client.post("/api/vpn/restore-internet", headers=auth_header())
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True and body["deactivated"] is True
    assert "message" in body
    assert calls == [main.control.run_host]


def test_restore_internet_error_returns_502(client, monkeypatch):
    def boom(run_host):
        raise RuntimeError("скрипт упал")

    monkeypatch.setattr(main.vpn_registry_store, "deactivate_vpn", boom)
    resp = client.post("/api/vpn/restore-internet", headers=auth_header())
    assert resp.status_code == 502
    assert "скрипт упал" in resp.json()["detail"]


def test_detect_bind_ip_prefers_lan_over_wan():
    text = (ROOT / "scripts" / "install-router.sh").read_text(encoding="utf-8")
    body = text.split("detect_bind_ip() {", 1)[1].split("\n}\n", 1)[0]
    assert "/etc/smart-dpi-vpn/split.env" in body and "LAN_IF" in body
    assert "wan" in body and "192\\.168\\." in body


def test_vless_switch_reads_link_from_file():
    text = (ROOT / "packaging" / "scripts" / "vless-switch.sh").read_text(encoding="utf-8")
    assert "resolve_link_source()" in text
    assert 'python3 "$TOOL" link "$ARG"' in text
    assert 'printf \'%s\\n\' "$LINK_SRC" > "$STATE/link.url.tmp"' in text
    # внутренний python тоже получает файл, а не URL/UUID (не светим в ps)
    assert '"$TOOL" link "$LINK_SRC"' not in text
    assert '"$TOOL" sub "$SUB_SRC"' not in text
    assert '"$TOOL" sub "$ARG"' in text


def _fake_cmd(bin_dir: Path, name: str, body: str) -> None:
    path = bin_dir / name
    path.write_text("#!/bin/bash\n" + body + "\n", encoding="utf-8")
    path.chmod(0o755)


@pytest.mark.skipif(shutil.which("bash") is None, reason="нужен bash")
def test_panel_guard_apply_check_remove(tmp_path):
    script = ROOT / "packaging" / "scripts" / "panel-guard.sh"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    nft_log = tmp_path / "nft.log"
    loaded = tmp_path / "loaded.nft"
    _fake_cmd(bin_dir, "id", "echo 0")
    _fake_cmd(bin_dir, "ip", 'echo "default via 10.72.20.125 dev enp2s0 proto static"')
    _fake_cmd(
        bin_dir, "nft",
        f'printf \'%s\\n\' "$*" >> "{nft_log}"\n'
        f'if [ "${{1:-}}" = "-f" ]; then cp "$2" "{loaded}"; exit 0; fi\n'
        f'if [ "${{1:-}}" = "list" ]; then cat "{loaded}" 2>/dev/null; exit 0; fi\n'
        "exit 0",
    )
    guard_file = tmp_path / "nftables.d" / "15-sddpi-guard.nft"
    env = {
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "PANEL_GUARD_FILE": str(guard_file),
        "PANEL_ENV_FILE": str(tmp_path / "panel.env"),
        "SPLIT_ENV_FILE": str(tmp_path / "split.env"),
        "HOME": str(tmp_path),
    }
    (tmp_path / "split.env").write_text("WAN_IF=enp2s0\nLAN_IF=enp3s0\n", encoding="utf-8")
    (tmp_path / "panel.env").write_text("WEB_PORT=8090\n", encoding="utf-8")

    def run(*args):
        return subprocess.run(
            ["bash", str(script), *args], env=env,
            capture_output=True, text=True, check=False,
        )

    res = run("apply")
    assert res.returncode == 0, res.stderr
    guard = guard_file.read_text(encoding="utf-8")
    assert 'iifname "enp2s0" tcp dport 8090 counter drop' in guard
    assert "destroy table inet sddpi_guard" in guard
    assert "priority dstnat - 10" in guard
    assert run("check").returncode == 0
    # порт сменился: check видит несоответствие, apply обновляет правило
    (tmp_path / "panel.env").write_text("WEB_PORT=8443\n", encoding="utf-8")
    assert run("check").returncode != 0
    assert run("apply").returncode == 0
    assert 'iifname "enp2s0" tcp dport 8443 counter drop' in guard_file.read_text(encoding="utf-8")
    assert run("check").returncode == 0
    # панель не опубликована — правило не требуется
    (tmp_path / "panel.env").unlink()
    assert run("check").returncode == 0
    assert run("apply").returncode == 0
    # remove снимает таблицу и файл
    assert run("remove").returncode == 0
    assert not guard_file.exists()
    assert "delete table inet sddpi_guard" in nft_log.read_text(encoding="utf-8")


def test_panel_guard_wired_into_installers():
    install = (ROOT / "packaging" / "install.sh").read_text(encoding="utf-8")
    assert 'install -m 0755 "$DIR/scripts/panel-guard.sh" /usr/local/sbin/panel-guard.sh' in install
    assert '/usr/local/sbin/panel-guard.sh check' in install
    assert '/usr/local/sbin/panel-guard.sh apply' in install
    panel = (ROOT / "packaging" / "scripts" / "install-panel.sh").read_text(encoding="utf-8")
    assert '"$SCRIPT_DIR/panel-guard.sh" apply' in panel


def test_hopeless_backups_pruned_and_private(tmp_path):
    path = tmp_path / "hopeless.txt"
    path.write_text("example.com\n", encoding="utf-8")
    # старые бэкапы не должны накапливаться без предела
    for i in range(15):
        (tmp_path / f"hopeless.txt.bak.20260101-0000{i:02d}").write_text("x\n")
    split_mod._backup_and_write(path, "example.org\n")
    backups = sorted(p.name for p in tmp_path.glob("hopeless.txt.bak.*"))
    assert len(backups) <= 10
    assert path.read_text(encoding="utf-8") == "example.org\n"
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_vpn_settings_saved_private(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_SETTINGS_PREFIX", str(tmp_path))
    p = tmp_path / "var/lib/smart-dpi-vpn/vpn/settings.json"
    saved = vpn_settings.save_settings({"fail_policy": "open"})
    assert saved["fail_policy"] == "open"
    assert vpn_settings.load_settings()["fail_policy"] == "open"
    assert p.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_vpn_lists_saved_private(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_LISTS_PREFIX", str(tmp_path))
    vpn_lists.save_manual("example.com\n", "203.0.113.5\n")
    vdir = tmp_path / "var/lib/smart-dpi-vpn/vpn"
    if os.name == "posix":
        assert stat.S_IMODE((vdir / "manual-domains.txt").stat().st_mode) == 0o600
        assert stat.S_IMODE((vdir / "manual-ips.txt").stat().st_mode) == 0o600


def test_registry_save_load_thread_safe_shape(tmp_path, monkeypatch):
    monkeypatch.setenv("VPN_REGISTRY_PREFIX", str(tmp_path))
    sid = vpn_registry.add_subscription("https://sub.example/x")
    data = vpn_registry.payload()
    assert data["sources"] and data["sources"][0]["id"] == sid
    _, sources = vpn_registry._load()
    assert sources[sid]["url"] == "https://sub.example/x"
    assert not (tmp_path / "var/lib/smart-dpi-vpn/vpn/sources.json").exists()
