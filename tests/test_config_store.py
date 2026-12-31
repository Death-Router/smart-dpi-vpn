import subprocess

import pytest

from app import config_store
from app.config_store import ConfigError, ConfigStore

VALID = 'NFQWS2_OPT="--name=a --lua-desync=fake"\n'


@pytest.fixture()
def store(tmp_path):
    path = tmp_path / "config"
    path.write_text(VALID, encoding="utf-8")
    return ConfigStore(str(path))


def test_valid_config_is_written_with_backup(store):
    store.write(VALID.replace("fake", "multisplit"))
    assert "multisplit" in store.path.read_text(encoding="utf-8")
    assert any(p.name.startswith("config.bak.") for p in store.path.parent.iterdir())


def test_syntax_error_is_rejected_and_file_untouched(store):
    with pytest.raises(ConfigError, match="Синтаксис"):
        store.write('NFQWS2_OPT="unclosed\n')
    assert store.path.read_text(encoding="utf-8") == VALID


def test_missing_sh_refuses_write_instead_of_skipping_check(store, monkeypatch):
    def no_sh(*args, **kwargs):
        raise FileNotFoundError("sh")

    monkeypatch.setattr(config_store.subprocess, "run", no_sh)
    with pytest.raises(ConfigError, match="sh"):
        store.write(VALID.replace("fake", "other"))
    assert store.path.read_text(encoding="utf-8") == VALID


def test_check_timeout_refuses_write(store, monkeypatch):
    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="sh", timeout=10)

    monkeypatch.setattr(config_store.subprocess, "run", slow)
    with pytest.raises(ConfigError, match="вовремя"):
        store.write(VALID)


def test_config_store_error_branches(tmp_path, monkeypatch):
    host_path = config_store.ConfigStore("/host/opt/zapret2/config")
    assert host_path.display_path == "/opt/zapret2/config"

    missing = config_store.ConfigStore(str(tmp_path / "missing"))
    with pytest.raises(config_store.ConfigNotFound):
        missing.read()
    with pytest.raises(config_store.ConfigNotFound):
        missing.backup()

    big = tmp_path / "big"
    big.write_text("x" * 100, encoding="utf-8")
    with pytest.raises(ConfigError, match="слишком"):
        config_store.ConfigStore(str(big), max_bytes=10).read()

    # backup_locked: путь-каталог -> OSError -> ConfigError
    directory = tmp_path / "as-dir"
    directory.mkdir()
    dir_store = config_store.ConfigStore(str(directory))
    monkeypatch.setattr(dir_store, "_check_syntax", lambda data: None)
    with pytest.raises(ConfigError, match="резервную копию"):
        dir_store.write("x")

    # _replace_locked: ошибка atomic_write
    file_store = config_store.ConfigStore(str(big))
    monkeypatch.setattr(file_store, "_check_syntax", lambda data: None)
    monkeypatch.setattr(
        config_store, "atomic_write_bytes",
        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")),
    )
    with pytest.raises(ConfigError, match="записать конфиг"):
        file_store.write("new")
    monkeypatch.undo()

    # _prune_locked: битый symlink (stat OSError) и каталог (unlink OSError)
    prune_dir = tmp_path / "prune"
    prune_dir.mkdir()
    cfg = prune_dir / "config"
    cfg.write_text("old\n", encoding="utf-8")
    (prune_dir / "config.bak.broken").symlink_to(prune_dir / "nope")
    bad_dir = prune_dir / "config.bak.dir"
    bad_dir.mkdir()
    (bad_dir / "x").write_text("x", encoding="utf-8")
    prune_store = config_store.ConfigStore(str(cfg), keep_backups=0)
    prune_store._prune_locked()
    assert bad_dir.exists()

    # _check_syntax: ошибка создания temp и ошибка удаления temp
    monkeypatch.setattr(
        config_store.tempfile, "NamedTemporaryFile",
        lambda *a, **k: (_ for _ in ()).throw(OSError("no temp")),
    )
    with pytest.raises(ConfigError, match="временный файл"):
        config_store.ConfigStore._check_syntax(b"x")
    monkeypatch.undo()
    monkeypatch.setattr(
        config_store.subprocess, "run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 0, "", ""),
    )
    monkeypatch.setattr(
        config_store.os, "unlink",
        lambda *a, **k: (_ for _ in ()).throw(OSError("busy")),
    )
    config_store.ConfigStore._check_syntax(b"x")
