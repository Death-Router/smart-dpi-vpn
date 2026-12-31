import base64
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.auth import (
    AuthConfigError,
    AuthSettings,
    PasswordValidationError,
    is_authorized,
    load_auth_settings,
    save_persisted_password,
    validate_new_password,
)

ROOT = Path(__file__).resolve().parents[1]


def basic(user: str, password: str) -> str:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return f"Basic {token}"


def test_missing_password_refuses_to_start():
    with pytest.raises(AuthConfigError, match="WEB_PASSWORD"):
        load_auth_settings({})


def test_empty_password_refuses_to_start():
    with pytest.raises(AuthConfigError):
        load_auth_settings({"WEB_PASSWORD": "   "})


def test_auth_can_be_disabled_only_explicitly():
    settings = load_auth_settings({"WEB_AUTH_DISABLED": "1"})
    assert settings.enabled is False


def test_password_from_env_is_used():
    settings = load_auth_settings({"WEB_USER": "oleg", "WEB_PASSWORD": "pw-long-enough"})
    assert settings == AuthSettings(user="oleg", password="pw-long-enough")


def test_default_user_is_admin():
    assert load_auth_settings({"WEB_PASSWORD": "x"}).user == "admin"


def test_password_file_is_read_and_stripped(tmp_path):
    secret = tmp_path / "web_password"
    secret.write_text("file-secret-value\n", encoding="utf-8")
    settings = load_auth_settings({"WEB_PASSWORD_FILE": str(secret), "WEB_PASSWORD": "ignored"})
    assert settings.password == "file-secret-value"


def test_missing_password_file_refuses_to_start(tmp_path):
    with pytest.raises(AuthConfigError, match="WEB_PASSWORD_FILE"):
        load_auth_settings({"WEB_PASSWORD_FILE": str(tmp_path / "nope")})


def test_app_refuses_to_import_without_password(tmp_path):
    env = {
        "PATH": os.environ.get("PATH", ""),
        "CONTROL_MODE": "mock",
        "ZAPRET_CONFIG_PATH": str(tmp_path / "config"),
        "ZAPRET_DATA_ROOT": str(tmp_path / "data"),
    }
    result = subprocess.run(
        [sys.executable, "-c", "import app.main"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "zapret2-web: Пароль не задан" in result.stderr
    assert "Traceback" not in result.stderr


SETTINGS = AuthSettings(user="admin", password="correct-horse")


def test_valid_credentials_are_accepted():
    assert is_authorized(basic("admin", "correct-horse"), SETTINGS)


@pytest.mark.parametrize(
    "header",
    [
        None,
        "",
        "Bearer token",
        "Basic !!!not-base64!!!",
        "Basic " + base64.b64encode(b"no-colon").decode(),
        basic("admin", "wrong"),
        basic("root", "correct-horse"),
        basic("admin", ""),
    ],
)
def test_invalid_credentials_are_rejected(header):
    assert not is_authorized(header, SETTINGS)


@pytest.mark.parametrize(
    "valid",
    [
        "123456789012",
        "123456789012345678901234",
        "aB!@#$%^&*()",
        "пароль123456",
        "a 'b' \"c\" длинный пароль",
        "x" * 128,
    ],
)
def test_validate_new_password_accepts_12_to_128_any_chars(valid):
    assert validate_new_password(valid) == valid


@pytest.mark.parametrize(
    "invalid",
    [
        "",
        "1234",
        "12345678901",
        "x" * 129,
        "abc\ndef",
        "abc\rdef",
        "abc\x00def",
    ],
)
def test_validate_new_password_rejects_out_of_range_or_control_chars(invalid):
    with pytest.raises(PasswordValidationError):
        validate_new_password(invalid)


def test_persisted_password_takes_precedence_over_env(tmp_path):
    save_persisted_password(tmp_path, "admin", "new!pass#9-long")
    settings = load_auth_settings(
        {"ZAPRET_DATA_ROOT": str(tmp_path), "WEB_PASSWORD": "old-env-password"}
    )
    assert settings.password == "new!pass#9-long"


def test_sync_host_env_writes_secret_and_blanks_env(tmp_path):
    from app.auth import _sync_host_env

    install = tmp_path / "install"
    (install / "secrets").mkdir(parents=True)
    env = install / ".env"
    env.write_text("WEB_USER='admin'\nWEB_PASSWORD='old'\n", encoding="utf-8")

    _sync_host_env(env, "newpass1")

    assert "WEB_PASSWORD=''" in env.read_text(encoding="utf-8")
    secret = install / "secrets" / "web_password"
    assert secret.read_text(encoding="utf-8") == "newpass1"
    if os.name == "posix":
        assert oct(secret.stat().st_mode & 0o777) == "0o600"


def test_sync_host_env_falls_back_to_in_place_for_bind_mounted_file(tmp_path, monkeypatch):
    from app import auth as auth_mod

    install = tmp_path / "install"
    (install / "secrets").mkdir(parents=True)
    env = install / ".env"
    env.write_text("WEB_USER='admin'\nWEB_PASSWORD='old'\n", encoding="utf-8")
    real_atomic = auth_mod.atomic_write_bytes

    def fail_env_atomic(path, data, mode=0o644):
        if path == env:
            raise OSError("EBUSY")
        return real_atomic(path, data, mode=mode)

    monkeypatch.setattr(auth_mod, "atomic_write_bytes", fail_env_atomic)
    auth_mod._sync_host_env(env, "newpass1")
    assert "WEB_PASSWORD=''" in env.read_text(encoding="utf-8")
    secret = install / "secrets" / "web_password"
    assert secret.read_text(encoding="utf-8") == "newpass1"


def test_sync_host_env_without_secrets_dir_keeps_password_in_env(tmp_path):
    from app.auth import _sync_host_env

    install = tmp_path / "install"
    install.mkdir()
    env = install / ".env"
    env.write_text("WEB_USER='admin'\nWEB_PASSWORD='old'\n", encoding="utf-8")

    _sync_host_env(env, "newpass1")

    assert "WEB_PASSWORD='newpass1'" in env.read_text(encoding="utf-8")
    assert not (install / "secrets").exists()
