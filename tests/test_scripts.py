import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHELL_SCRIPTS = sorted((ROOT / "scripts").glob("*.sh"))


@pytest.mark.skipif(shutil.which("bash") is None, reason="нужен bash")
@pytest.mark.parametrize("script", SHELL_SCRIPTS, ids=lambda p: p.name)
def test_shell_script_syntax(script):
    result = subprocess.run(
        ["bash", "-n", str(script)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def test_installer_declares_locals_in_validate_config():
    text = (ROOT / "scripts" / "install-router.sh").read_text(encoding="utf-8")
    body = text.split("validate_config() {", 1)[1].split("\n}\n", 1)[0]
    assigned = {
        line.split("=", 1)[0].strip()
        for line in body.splitlines()
        if line.strip().startswith("actual=")
    }
    assert assigned == {"actual"}
    assert "local key value zapret_dir host_config actual" in body


def test_installer_stores_password_in_secret_file():
    text = (ROOT / "scripts" / "install-router.sh").read_text(encoding="utf-8")
    assert "secrets/web_password" in text or 'secrets_dir/web_password' in text
    assert 'install -d -m 700 "$secrets_dir"' in text
    assert 'CFG[WEB_PASSWORD_FILE]="/run/secrets/web_password"' in text
    assert 'WEB_PASSWORD_FILE: "${WEB_PASSWORD_FILE}"' in text
    assert 'WEB_AUTH_DISABLED: "${WEB_AUTH_DISABLED}"' in text
    assert '"${INSTALL_DIR}/secrets:/run/secrets:ro"' in text


@pytest.mark.parametrize("name", ["build-image.sh", "install-router.sh"])
def test_gen_password_avoids_sigpipe_pattern(name):
    text = (ROOT / "scripts" / name).read_text(encoding="utf-8")
    assert "tr -dc 'A-Za-z0-9' < /dev/urandom | head -c" not in text
    assert "dd if=/dev/urandom" in text


@pytest.mark.skipif(shutil.which("bash") is None, reason="нужен bash")
@pytest.mark.parametrize("name", ["build-image.sh", "install-router.sh"])
def test_gen_password_runs_cleanly_under_pipefail(name):
    text = (ROOT / "scripts" / name).read_text(encoding="utf-8")
    body = "gen_password() {" + text.split("gen_password() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
    cmd = f"set -euo pipefail\n{body}gen_password\n"
    try:
        result = subprocess.run(
            ["bash", "-c", cmd],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except subprocess.TimeoutExpired as exc:
        # например, WSL-шим System32\bash.exe сам раскрывает $… в аргументе -c
        pytest.fail(f"bash -c не завершился за 60 с: {exc}")
    assert result.returncode == 0, result.stderr
    assert len(result.stdout) == 24
    assert result.stdout.isalnum()


def test_scripts_protect_password_and_quote_yaml():
    installer = (ROOT / "scripts" / "install-router.sh").read_text(encoding="utf-8")
    assert 'WEB_PASSWORD: "${WEB_PASSWORD}"' in installer
    assert "umask 077 && render_env" in installer

    build_sh = (ROOT / "scripts" / "build-image.sh").read_text(encoding="utf-8")
    assert 'chmod 600 "$ARCHIVE_PATH"' in build_sh
    assert "WEB_PASSWORD='%s'" in build_sh

    build_ps1 = (ROOT / "scripts" / "build-image.ps1").read_text(encoding="utf-8")
    assert '"WEB_PASSWORD=\'$WebPassword\'"' in build_ps1
    assert "mkdir -p -m 700 $bundleRemote" in build_ps1
    assert "rm -rf $bundleRemote" in build_ps1

    deploy_ps1 = (ROOT / "scripts" / "deploy-image.ps1").read_text(encoding="utf-8")
    assert '$RemoteDir -eq "/"' in deploy_ps1
    assert "Remove-Item $tar" in deploy_ps1
    assert "finally" in deploy_ps1


@pytest.mark.skipif(shutil.which("bash") is None, reason="нужен bash")
def test_install_panel_waits_for_healthy_and_fails_loudly():
    text = (ROOT / "packaging" / "scripts" / "install-panel.sh").read_text(encoding="utf-8")
    assert "seq 1 150" in text
    assert "не стала healthy за 300 с" in text
    assert "healthy=1" in text
    assert "exit 1" in text


def test_install_panel_preserves_existing_bind_and_port(tmp_path):
    """Обновление панели без --bind/--port не должно менять адрес и порт."""
    text = (ROOT / "packaging" / "scripts" / "install-panel.sh").read_text(encoding="utf-8")
    assert "env_value WEB_BIND" in text
    assert "env_value WEB_PORT" in text
    assert '--port) PORT="$2"; PORT_EXPLICIT=1' in text
    body = "env_value() {" + text.split("env_value() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
    env_file = tmp_path / ".env"
    env_file.write_text(
        "WEB_BIND='10.72.20.100'\nWEB_PORT=8090\n", encoding="utf-8"
    )
    cmd = (
        f"set -euo pipefail\n{body}"
        f"env_value WEB_BIND {env_file}; echo\n"
        f"env_value WEB_PORT {env_file}; echo\n"
    )
    result = subprocess.run(
        ["bash", "-c", cmd], capture_output=True, text=True, check=False, timeout=30
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["10.72.20.100", "8090"]


def test_install_does_not_overwrite_existing_awg_binaries():
    """install.sh install не откатывает AWG, обновлённый через панель."""
    text = (Path(__file__).resolve().parents[1] / "packaging" / "install.sh").read_text(encoding="utf-8")
    assert "AWG уже установлен" in text
    assert 'if [ -x /usr/bin/awg ] && [ -x /usr/bin/awg-quick ] && [ -x /usr/bin/amneziawg-go ]; then' in text


def test_update_project_falls_back_to_vless_socks():
    """При подмене DNS/блокировке GitHub update-project качает через VLESS socks."""
    text = (ROOT / "packaging" / "scripts" / "update-project.sh").read_text(encoding="utf-8")
    assert "--socks5-hostname" in text
    assert "127.0.0.1:10809" in text
    assert "--connect-timeout" in text
    assert "UPDATE_PROJECT_SOCKS" in text
    direct = text.index('curl "${CURL_OPTS[@]}" "$URL"')
    socks = text.index('--socks5-hostname "$SOCKS_PROXY"')
    assert direct < socks


def test_update_project_supports_offline_panel_modes():
    text = (ROOT / "packaging" / "scripts" / "update-project.sh").read_text(encoding="utf-8")
    assert "--image-tar" in text
    assert "--skip-panel" in text
    assert 'install-panel.sh --yes --image-tar "$IMAGE_TAR"' in text
    assert "панель не трогаю" in text
    assert "несовместимы" in text


def test_dockerfile_caches_pip_and_accepts_mirrors():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    pip_run = text.index("pip install -r requirements.txt")
    assert text.index("COPY requirements.txt ./") < pip_run
    # смена APP_REVISION не должна инвалидировать кэш apt/pip
    assert pip_run < text.index("ARG APP_REVISION=unknown")
    assert "ARG APP_REVISION=unknown" not in text[:pip_run]
    for arg in ("APT_MIRROR", "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "PIP_TRUSTED_HOST"):
        assert arg in text
    panel = (ROOT / "packaging" / "scripts" / "install-panel.sh").read_text(encoding="utf-8")
    for var in ("PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "PIP_TRUSTED_HOST",
                "APT_MIRROR", "HTTPS_PROXY"):
        assert f'--build-arg "{var}=' in panel


def test_update_project_loads_build_env_config_and_exports_it():
    """Автообновление из панели берёт зеркала/прокси из root-only env-файла."""
    text = (ROOT / "packaging" / "scripts" / "update-project.sh").read_text(encoding="utf-8")
    assert "/etc/default/smart-dpi-update" in text
    assert "UPDATE_PROJECT_ENV" in text
    start = text.index('PROJECT_ENV=${UPDATE_PROJECT_ENV:-/etc/default/smart-dpi-update}')
    dot = text.index('. "$PROJECT_ENV"', start)
    panel = text.index("packaging/scripts/install-panel.sh --yes", dot)
    block = text[start:text.index('log "настройки сборки загружены', start)]
    assert "set -a" in block and "set +a" in block
    assert start < dot < panel

    install = (ROOT / "packaging" / "install.sh").read_text(encoding="utf-8")
    assert 'install -m 0600 "$F/smart-dpi-update.env" /etc/default/smart-dpi-update' in install
    assert "if [ ! -f /etc/default/smart-dpi-update ]" in install
    template = (ROOT / "packaging" / "files" / "smart-dpi-update.env").read_text(encoding="utf-8")
    for key in ("PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "PIP_TRUSTED_HOST",
                "APT_MIRROR", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY",
                "UPDATE_PROJECT_SOCKS"):
        assert key in template


def test_install_vless_verifies_sha256_from_release_api():
    """В новых релизах sing-box нет checksums.txt — берём digest актива из API."""
    text = (ROOT / "packaging" / "scripts" / "install-vless.sh").read_text(encoding="utf-8")
    assert "--sha256" in text
    assert "releases/tags/v${VERSION}" in text
    assert 'asset.get("digest")' in text
    assert "checksums.txt" in text
    assert "в релизе sing-box" in text
    assert 'find "$TMP" -maxdepth 2 -name sing-box' in text


def test_offline_bundle_includes_host_agent_and_version():
    build_sh = (ROOT / "scripts" / "build-image.sh").read_text(encoding="utf-8")
    build_ps1 = (ROOT / "scripts" / "build-image.ps1").read_text(encoding="utf-8")
    installer = (ROOT / "scripts" / "install-router.sh").read_text(encoding="utf-8")

    assert 'app/version.py' in build_sh and 'WEB_VERSION' in build_sh
    assert 'app\\version.py' in build_ps1 and 'WEB_VERSION' in build_ps1
    assert 'APP_REVISION' in build_sh and 'APP_REVISION' in build_ps1
    assert 'REVISION' in build_sh and 'REVISION' in build_ps1
    assert 'sdv_host_agent.py smart-dpi-agent.service retire-legacy-paths.sh panel-permissions.sh README.txt > SHA256SUMS' in build_sh
    assert '"$OUTPUT/sdv_host_agent.py"' in build_sh
    assert '"$OUTPUT/smart-dpi-agent.service"' in build_sh
    assert '"$OUTPUT/retire-legacy-paths.sh"' in build_sh
    assert '"$OUTPUT/panel-permissions.sh"' in build_sh
    assert 'migrate-legacy-paths.sh' not in build_sh
    assert '"sdv_host_agent.py", "smart-dpi-agent.service", "retire-legacy-paths.sh",\n    "panel-permissions.sh", "README.txt"' in build_ps1
    assert 'migrate-legacy-paths.sh' not in build_ps1
    assert '$bundleFiles = @($imageArchive, $envPath, $installerPath, $agentPyPath,' in build_ps1
    assert '$agentUnitPath, $retirePath, $permsPath, $readmePath, $sumPath)' in build_ps1
    assert 'validate_bundle_files' in installer
    assert 'retire_legacy_paths_if_host_ready' in installer
    assert 'apply_panel_permissions' in installer
    assert 'ask CONTROL_MODE "CONTROL_MODE" "agent"' in installer


def test_panel_runs_as_non_root_with_matching_permissions():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    installer = (ROOT / "scripts" / "install-router.sh").read_text(encoding="utf-8")
    panel = (ROOT / "packaging" / "scripts" / "install-panel.sh").read_text(encoding="utf-8")
    full = (ROOT / "packaging" / "install.sh").read_text(encoding="utf-8")
    helper = (ROOT / "packaging" / "scripts" / "panel-permissions.sh").read_text(encoding="utf-8")

    assert 'user: "${PANEL_UID:-10001}:${PANEL_GID:-10001}"' in compose
    assert 'user: "${PANEL_UID:-10001}:${PANEL_GID:-10001}"' in installer
    assert "useradd --uid 10001 --gid 10001" in dockerfile
    assert "USER 10001:10001" in dockerfile
    assert "panel-permissions.sh" in panel
    assert "PANEL_INSTALL_DIR=\"$DIR\" PANEL_DATA_ROOT=\"$DATA_ROOT\"" in panel
    assert "install -m 0755 \"$DIR/scripts/panel-permissions.sh\" /usr/local/sbin/panel-permissions.sh" in full
    assert "/usr/local/sbin/panel-permissions.sh" in full
    assert "chmod 0660" in helper and "chmod 2770" in helper
    assert "vpn/vpn.lock" in helper and "chmod 0660" in helper
    assert "agent.sock" in helper
    unit = (ROOT / "packaging" / "files" / "vpn-core.service").read_text(encoding="utf-8")
    assert "UMask=0002" in unit
    install_zapret2 = (ROOT / "packaging" / "scripts" / "install-zapret2.sh").read_text(
        encoding="utf-8"
    )
    assert 'chmod 640 "$DEST/config"' in install_zapret2
    update = (ROOT / "packaging" / "scripts" / "update-project.sh").read_text(encoding="utf-8")
    assert 'chgrp "${PANEL_GID:-10001}" "$f"' in update
    assert 'chmod 660 "$f"' in update


def test_retire_removes_legacy_premium_and_restarts_vless():
    retire = (ROOT / "packaging" / "scripts" / "retire-legacy-paths.sh").read_text(
        encoding="utf-8"
    )
    for name in (
        "vpn-probe.timer", "premium-refresh.timer", "premium-ping.timer",
        "premium-ping.service", "premium-collect.service", "vpn-smart.timer",
        "premium-ping.sh", "premium-refresh.sh", "vpn-smart.sh",
    ):
        assert name in retire, name
    assert "cleanup_legacy_units" in retire
    assert "backup_legacy_path" in retire
    assert "backup_legacy_path \"$ROOT/var/lib/amnezia\"" in retire

    install = (ROOT / "packaging" / "install.sh").read_text(encoding="utf-8")
    assert "systemctl start vless-client" not in install
    assert install.count("systemctl restart vless-client") >= 2


@pytest.mark.skipif(shutil.which("bash") is None, reason="нет bash")
def test_install_router_bundle_dry_run_requires_and_accepts_agent_files(tmp_path):
    scripts = tmp_path / "bundle"
    scripts.mkdir()
    shutil.copy2(ROOT / "scripts" / "install-router.sh", scripts / "install-router.sh")
    image = scripts / "image.tar"
    image.write_bytes(b"fake")
    env = tmp_path / "install.env"
    env.write_text(
        "\n".join(
            [
                "APP_VERSION=9.7.12",
                "TARGET_PLATFORM=linux/amd64",
                "IMAGE_NAME=smart-dpi-vpn:test",
                "IMAGE_ARCHIVE=image.tar",
                "CONTAINER_NAME=smart-dpi-vpn",
                "COMPOSE_PROJECT_NAME=smart-dpi-vpn",
                f"INSTALL_DIR={tmp_path / 'install'}",
                "WEB_BIND=127.0.0.1",
                "WEB_PORT=18090",
                "WEB_USER=admin",
                "WEB_PASSWORD='test-password-123'",
                "ZAPRET_SERVICE=zapret2",
                "CONTROL_MODE=agent",
                "CONTROL_TIMEOUT=20",
                "ZAPRET_CONFIG_PATH=/host/opt/zapret2/config",
                "ZAPRET_BIN=/opt/zapret2/nfq2/nfqws2",
                "ZAPRET_DATA_ROOT=/var/lib/zapret2",
                "ZAPRET_INSTALL_DIR=/opt/zapret2",
                "ZAPRET_BACKUP_ROOT=/host/var/backups/zapret2",
                "ZAPRET_UPDATE_TIMEOUT=180",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    base = [
        "bash", str(scripts / "install-router.sh"),
        "--env", str(env), "--dry-run", "--yes",
    ]
    missing = subprocess.run(base, capture_output=True, text=True, timeout=30)
    assert missing.returncode != 0
    assert "sdv_host_agent.py" in (missing.stdout + missing.stderr)

    shutil.copy2(ROOT / "tools" / "host-agent" / "sdv_host_agent.py",
                 scripts / "sdv_host_agent.py")
    shutil.copy2(ROOT / "packaging" / "files" / "smart-dpi-agent.service",
                 scripts / "smart-dpi-agent.service")
    shutil.copy2(ROOT / "packaging" / "scripts" / "retire-legacy-paths.sh",
                 scripts / "retire-legacy-paths.sh")
    shutil.copy2(ROOT / "packaging" / "scripts" / "panel-permissions.sh",
                 scripts / "panel-permissions.sh")
    ok = subprocess.run(base, capture_output=True, text=True, timeout=30)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert 'CONTROL_MODE: "${CONTROL_MODE}"' in ok.stdout
    assert 'SPLIT_INSTALL_SH: "${SPLIT_INSTALL_SH}"' in ok.stdout
    assert 'user: "${PANEL_UID:-10001}:${PANEL_GID:-10001}"' in ok.stdout
    assert "/var/lib/smart-dpi-vpn/vpn/vpn.lock" in ok.stdout
    assert "state.json.lock" not in ok.stdout
    assert "cap_drop:" in ok.stdout and "read_only: true" in ok.stdout


def test_update_project_accepts_local_source_tar():
    """--source-tar отменяет скачивание с GitHub для полностью офлайн-обновления."""
    text = (ROOT / "packaging" / "scripts" / "update-project.sh").read_text(encoding="utf-8")
    assert "--source-tar" in text
    assert '--source-tar) SOURCE_TAR=' in text
    local = text.index('if [ -n "$SOURCE_TAR" ]; then\n    log "использую локальный архив')
    download = text.index('log "скачиваю $URL"')
    assert local < download
    assert 'cp -- "$SOURCE_TAR" "$TMP/src.tar.gz"' in text
    assert "tar -xzf \"$TMP/src.tar.gz\"" in text
