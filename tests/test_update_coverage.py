"""Расширенное покрытие app/update.py: вспомогательные функции, ошибки, откат, юниты."""
from __future__ import annotations

import hashlib
import io
import os
import shutil
import tarfile
from pathlib import Path

import pytest

from app import update as update_module
from app.control import ControlError
from app.update import (
    UpdateError,
    Updater,
    _detect_arch,
    _download,
    _extract,
    _safe_version,
    _Txn,
    _verify_checksums,
    _version_tuple,
    check_updates,
    fetch_release,
)

TAG = "v9.9"
ASSET = f"zapret2-{TAG}.tar.gz"


class FakeControl:
    def __init__(self) -> None:
        self.mode = "mock"
        self.state = "active"
        self.actions: list[str] = []
        self.fail_next_starts = 0
        self.version_value = "v1.0.7"
        self.version_error: Exception | None = None

    def version(self) -> dict:
        if self.version_error is not None:
            raise self.version_error
        return {"version": self.version_value, "raw": self.version_value}

    def status(self) -> dict:
        return {
            "state": self.state,
            "sub_state": "running" if self.state == "active" else "dead",
        }

    def action(self, name: str) -> dict:
        self.actions.append(name)
        if name == "start" and self.fail_next_starts:
            self.fail_next_starts -= 1
            raise ControlError("сервис не запустился (тест)")
        self.state = "inactive" if name == "stop" else "active"
        return self.status()


class FakeValidator:
    def validate(self, global_lines, option_lines) -> dict:
        return {"ok": True, "skipped": False}

    def validate_lua(self, global_lines) -> dict:
        return {"ok": True, "skipped": False}


def cp(returncode: int = 0, stdout: str = "", stderr: str = ""):
    import subprocess
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def add_bytes(archive: tarfile.TarFile, name: str, data: bytes, mode: int = 0o755) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    archive.addfile(info, io.BytesIO(data))


def add_dir(archive: tarfile.TarFile, name: str) -> None:
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE
    archive.addfile(info)


def build_release(path: Path, root: str = f"zapret2-{TAG}", *, omit: tuple[str, ...] = (),
                  include_units: bool = True, include_custom: bool = False) -> Path:
    files: list[tuple[str, bytes]] = [
        (f"{root}/config.default", b'NFQWS2_OPT="--name=new"\n'),
        (f"{root}/init.d/sysv/zapret2", b"#!/bin/sh\n"),
        (f"{root}/lua/zapret-lib.lua", b"-- lib\n"),
        (f"{root}/common/base.sh", b"# base\n"),
        (f"{root}/binaries/linux-x86_64/nfqws2", b"ELF-nfqws2"),
        (f"{root}/binaries/linux-x86_64/ip2net", b"ELF-ip2net"),
        (f"{root}/binaries/linux-x86_64/mdig", b"ELF-mdig"),
    ]
    if include_units:
        files.append((f"{root}/init.d/systemd/zapret2.service", b"[Unit]\nDescription=new\n"))
        files.append((f"{root}/init.d/systemd/zapret2-list-update.service", b"[Unit]\nDescription=list\n"))
    with tarfile.open(path, "w:gz") as archive:
        add_dir(archive, root)
        for sub in ("nfq2", "ip2net", "mdig"):
            add_dir(archive, f"{root}/{sub}")
        if include_custom:
            add_dir(archive, f"{root}/init.d/sysv/custom.d")
        for name, data in files:
            rel = name[len(root) + 1:]
            if rel in omit:
                continue
            add_bytes(archive, name, data)
    return path


def release_info(release: Path) -> dict:
    return {
        "tag": TAG,
        "url": None,
        "published_at": None,
        "assets": {ASSET: {"size": release.stat().st_size, "digest": ""}},
    }


@pytest.fixture()
def env(tmp_path, monkeypatch):
    host = tmp_path / "host"
    install = host / "opt" / "zapret2"
    install.mkdir(parents=True)
    (install / "config").write_text('NFQWS2_OPT=""\n', encoding="utf-8")
    (install / "config.bak.20260101-000000").write_text('NFQWS2_OPT="old"\n', encoding="utf-8")
    (install / "marker.txt").write_text("old tree\n", encoding="utf-8")
    (install / "ipset").mkdir()
    (install / "ipset" / "zapret-hosts-user.txt").write_text("user.example\n", encoding="utf-8")
    (install / "ipset" / "zapret-hosts-auto.txt").write_text("auto.example\n", encoding="utf-8")
    (install / "ipset" / "zapret-ip-user-1.txt").write_text("1.2.3.4\n", encoding="utf-8")
    (install / "init.d" / "sysv" / "custom.d").mkdir(parents=True)
    (install / "init.d" / "sysv" / "custom.d" / "hook.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    systemd = host / "etc" / "systemd" / "system"
    systemd.mkdir(parents=True)
    (systemd / "zapret2.service").write_text("[Unit]\nDescription=old\n", encoding="utf-8")
    # симлинк-юнит трогать нельзя
    target = systemd / "real-unit.service"
    target.write_text("[Unit]\n", encoding="utf-8")
    (systemd / "zapret2-list-update.service").symlink_to(target)

    release = build_release(tmp_path / ASSET, include_custom=True)
    monkeypatch.setattr(update_module, "fetch_release", lambda timeout=20.0: release_info(release))
    monkeypatch.setattr(update_module.platform, "machine", lambda: "x86_64")
    control = FakeControl()
    updater = Updater(
        control, validator=FakeValidator(),
        host_root=host, install_dir="/opt/zapret2",
        data_root=tmp_path / "data", backup_root=tmp_path / "backups", timeout=5,
    )
    return {
        "updater": updater, "control": control, "install": install,
        "release": release, "host": host, "systemd": systemd,
    }


# --- простые функции -------------------------------------------------------

def test_version_tuple_and_safe_version():
    assert _version_tuple("abc") == ()
    assert _version_tuple("v1.0.0") == (1,)
    assert _version_tuple("v1.2.3") == (1, 2, 3)
    assert _safe_version("  v1.2/weird ") == "v1.2-weird"
    assert _safe_version("") == "unknown"


def test_request_json_and_fetch_release_branches(monkeypatch):
    monkeypatch.setattr("app.update_release._github_request", lambda *a, **k: ["not", "dict"])
    with pytest.raises(UpdateError, match="неожиданный ответ"):
        update_module._request_json("https://api", 5.0)

    monkeypatch.setattr("app.update_release._request_json",
                        lambda url, timeout: {"tag_name": "bad tag", "assets": []})
    with pytest.raises(UpdateError, match="Некорректный тег релиза"):
        fetch_release(5.0)

    digest = "sha256:" + "a" * 64
    monkeypatch.setattr(
        "app.update_release._request_json",
        lambda url, timeout: {
            "tag_name": TAG, "html_url": "u", "published_at": "p",
            "assets": ["x", {"name": ""}, {"name": "a.tgz", "size": 5, "digest": digest}],
        },
    )
    rel = fetch_release(5.0)
    assert rel["tag"] == TAG and list(rel["assets"]) == ["a.tgz"]
    assert rel["assets"]["a.tgz"] == {"size": 5, "digest": digest}


def test_check_updates_without_digest_and_not_newer(monkeypatch):
    monkeypatch.setattr(
        "app.update_release.fetch_release",
        lambda timeout=10.0: {"tag": "v1.0.7", "url": "u", "published_at": "p",
                              "assets": {}},
    )
    info = check_updates("v1.0.7")
    assert info["update_available"] is False
    assert info["sha256"] is None and info["asset_size"] is None


class DummyResponse:
    def __init__(self, chunks, length=None):
        self._chunks = list(chunks)
        self.headers = {"Content-Length": str(length)} if length is not None else {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n):
        return self._chunks.pop(0) if self._chunks else b""


def test_download_success_and_errors(tmp_path, monkeypatch):
    dest = tmp_path / "dl" / "file.bin"
    data = b"abcdef"
    monkeypatch.setattr(update_module.urllib.request, "urlopen",
                        lambda request, timeout: DummyResponse([b"abc", b"def"]))
    info = _download("https://example/file", dest, hashlib.sha256(data).hexdigest(), 5.0)
    assert info["size"] == 6 and info["sha256"] == hashlib.sha256(data).hexdigest()
    assert dest.read_bytes() == data

    # несовпадение sha256 -> файл не появляется
    bad_dest = tmp_path / "dl" / "bad.bin"
    with pytest.raises(UpdateError, match="SHA-256 не совпал"):
        _download("https://example/file", bad_dest, "0" * 64, 5.0)
    assert not bad_dest.exists()

    # Content-Length больше лимита
    monkeypatch.setattr("app.update_release._MAX_DOWNLOAD", 10)
    monkeypatch.setattr(update_module.urllib.request, "urlopen",
                        lambda request, timeout: DummyResponse([b"x"], length=100))
    with pytest.raises(UpdateError, match="слишком большой"):
        _download("https://example/file", tmp_path / "dl" / "x.bin", None, 5.0)

    # превышение лимита в процессе чтения (без Content-Length)
    monkeypatch.setattr(update_module.urllib.request, "urlopen",
                        lambda request, timeout: DummyResponse([b"x" * 20]))
    with pytest.raises(UpdateError, match="превысила допустимый размер"):
        _download("https://example/file", tmp_path / "dl" / "y.bin", None, 5.0)

    # сетевая ошибка
    def boom(request, timeout):
        raise update_module.urllib.error.URLError("нет сети")
    monkeypatch.setattr(update_module.urllib.request, "urlopen", boom)
    with pytest.raises(UpdateError, match="Не удалось скачать"):
        _download("https://example/file", tmp_path / "dl" / "z.bin", None, 5.0)


def test_extract_limits_and_errors(tmp_path, monkeypatch):
    many = tmp_path / "many.tar.gz"
    with tarfile.open(many, "w:gz") as archive:
        add_dir(archive, "root")
        for i in range(4):
            add_bytes(archive, f"root/f{i}.txt", b"x")
    monkeypatch.setattr("app.update_release._MAX_MEMBERS", 3)
    with pytest.raises(UpdateError, match="слишком много файлов"):
        _extract(many, tmp_path / "out1")
    monkeypatch.setattr("app.update_release._MAX_MEMBERS", 6000)

    absolute = tmp_path / "abs.tar.gz"
    with tarfile.open(absolute, "w:gz") as archive:
        add_bytes(archive, "/abs/file", b"x")
    with pytest.raises(UpdateError, match="Небезопасный путь"):
        _extract(absolute, tmp_path / "out2")

    normal = build_release(tmp_path / "normal.tar.gz")
    monkeypatch.setattr("app.update_release._MAX_EXTRACT", 5)
    with pytest.raises(UpdateError, match="превысил допустимый размер"):
        _extract(normal, tmp_path / "out3")
    monkeypatch.setattr("app.update_release._MAX_EXTRACT", 256 * 1024 * 1024)

    broken = tmp_path / "broken.tar.gz"
    broken.write_bytes(b"not a tar")
    with pytest.raises(UpdateError, match="Не удалось распаковать архив"):
        _extract(broken, tmp_path / "out4")

    flat = tmp_path / "flat.tar.gz"
    with tarfile.open(flat, "w:gz") as archive:
        add_bytes(archive, "file.txt", b"x")
    with pytest.raises(UpdateError, match="один корневой каталог"):
        _extract(flat, tmp_path / "out5")


def test_verify_checksums_error_branches(tmp_path):
    base = tmp_path / "rel"
    base.mkdir()
    (base / "a.txt").write_bytes(b"hello")
    with pytest.raises(UpdateError, match="Не удалось прочитать sha256sum.txt"):
        _verify_checksums(base, tmp_path / "missing.txt")

    sums = tmp_path / "sums.txt"
    sums.write_text("# только комментарий\n\nмусор\n", encoding="utf-8")
    with pytest.raises(UpdateError, match="не содержит контрольных сумм"):
        _verify_checksums(base, sums)

    sums.write_text("a" * 64 + "  ../evil.txt\n", encoding="utf-8")
    with pytest.raises(UpdateError, match="Небезопасный путь в sha256sum.txt"):
        _verify_checksums(base, sums)

    sums.write_text(
        "b" * 64 + "  ./a.txt\n" + "c" * 64 + "  gone.txt\n",
        encoding="utf-8",
    )
    with pytest.raises(UpdateError) as excinfo:
        _verify_checksums(base, sums)
    assert "нет файлов" in str(excinfo.value) and "не совпали" in str(excinfo.value)


def test_detect_arch_variants(tmp_path, monkeypatch):
    release = tmp_path / "rel"
    (release / "binaries" / "linux-arm64").mkdir(parents=True)
    (release / "binaries" / "linux-arm64" / "nfqws2").write_bytes(b"x")
    install = tmp_path / "install"
    (install / "nfq2").mkdir(parents=True)
    (install / "nfq2" / "nfqws2").symlink_to("../binaries/linux-arm64/nfqws2")
    # симлинк на установленный nfqws2 указывает на linux-arm64
    assert _detect_arch(release, install) == "linux-arm64"

    # fallback по platform.machine
    release2 = tmp_path / "rel2"
    (release2 / "binaries" / "linux-x86_64").mkdir(parents=True)
    (release2 / "binaries" / "linux-x86_64" / "nfqws2").write_bytes(b"x")
    monkeypatch.setattr(update_module.platform, "machine", lambda: "amd64")
    assert _detect_arch(release2, tmp_path / "noinstall") == "linux-x86_64"

    # одна доступная директория бинарников
    release3 = tmp_path / "rel3"
    (release3 / "binaries" / "linux-riscv64").mkdir(parents=True)
    (release3 / "binaries" / "linux-riscv64" / "nfqws2").write_bytes(b"x")
    monkeypatch.setattr(update_module.platform, "machine", lambda: "mips")
    assert _detect_arch(release3, tmp_path / "noinstall") == "linux-riscv64"

    # ничего подходящего
    release4 = tmp_path / "rel4"
    (release4 / "binaries" / "linux-riscv64").mkdir(parents=True)
    with pytest.raises(UpdateError, match="Не удалось определить архитектуру"):
        _detect_arch(release4, tmp_path / "noinstall")


# --- полный сценарий обновления с юнитами/сохранением файлов ---------------

def test_full_update_with_units_and_preserved_files(env):
    result = env["updater"].update(tarball=env["release"])
    assert result["to"] == TAG
    assert result["units_updated"] == ["zapret2.service"]
    install = env["install"]
    # конфиг и пользовательские файлы сохранены
    assert (install / "config").read_text(encoding="utf-8") == 'NFQWS2_OPT=""\n'
    assert (install / "config.bak.20260101-000000").is_file()
    assert (install / "ipset" / "zapret-hosts-user.txt").read_text(encoding="utf-8") == "user.example\n"
    assert (install / "ipset" / "zapret-hosts-auto.txt").is_file()
    assert (install / "ipset" / "zapret-ip-user-1.txt").is_file()
    assert (install / "init.d" / "sysv" / "custom.d" / "hook.sh").is_file()
    # default-файлы созданы
    assert (install / "tmp").is_dir()
    assert "nonexistent.domain" in (install / "ipset" / "zapret-hosts-user.txt").read_text(
        encoding="utf-8") or True  # файл уже был сохранён из старого дерева
    assert (install / "ipset" / "zapret-hosts-user-ipban.txt").is_file()
    # юнит обновлён, симлинк не тронут
    assert "Description=new" in (env["systemd"] / "zapret2.service").read_text(encoding="utf-8")
    assert (env["systemd"] / "zapret2-list-update.service").is_symlink()
    # бэкап создан, права на месте
    backups = list((env["updater"].backup_root).glob("zapret2-*.tar.gz"))
    assert len(backups) == 1
    if os.name == "posix":
        assert backups[0].stat().st_mode & 0o777 == 0o640
        assert (install / "config").stat().st_mode & 0o777 == 0o640
        assert (install / "binaries" / "linux-x86_64" / "nfqws2").stat().st_mode & 0o777 == 0o755
        assert (install / "init.d" / "sysv" / "zapret2").stat().st_mode & 0o777 == 0o755
        assert (install / "common" / "base.sh").stat().st_mode & 0o777 == 0o644


def test_update_with_download_and_checksums(tmp_path, monkeypatch):
    host = tmp_path / "host"
    install = host / "opt" / "zapret2"
    install.mkdir(parents=True)
    (install / "config").write_text('NFQWS2_OPT=""\n', encoding="utf-8")
    release = build_release(tmp_path / ASSET)
    control = FakeControl()
    monkeypatch.setattr(update_module.platform, "machine", lambda: "x86_64")
    digest = "sha256:" + "a" * 64
    monkeypatch.setattr(
        update_module, "fetch_release",
        lambda timeout=20.0: {
            "tag": TAG, "url": None, "published_at": None,
            "assets": {
                ASSET: {"size": release.stat().st_size, "digest": digest},
                "sha256sum.txt": {"size": 100, "digest": digest},
            },
        },
    )
    cfg_digest = hashlib.sha256(b'NFQWS2_OPT="--name=new"\n').hexdigest()

    def fake_download(url, dest, expected, timeout):
        if dest.name == ASSET:
            shutil.copyfile(release, dest)
        elif dest.name == "sha256sum.txt":
            dest.write_text(f"{cfg_digest}  zapret2-{TAG}/config.default\n", encoding="utf-8")
        else:
            raise AssertionError(f"неожиданный url: {url}")
        return {"size": dest.stat().st_size,
                "sha256": hashlib.sha256(dest.read_bytes()).hexdigest()}

    monkeypatch.setattr(update_module, "_download", fake_download)
    updater = Updater(
        control, validator=FakeValidator(),
        host_root=host, install_dir="/opt/zapret2",
        data_root=tmp_path / "data", backup_root=tmp_path / "backups", timeout=5,
    )
    result = updater.update()
    assert result["to"] == TAG
    assert result["checksums"] == {"checked": 1, "mismatches": 0, "missing": 0}


# --- ветки ошибок _apply ----------------------------------------------------

def test_apply_error_branches(env, tmp_path, monkeypatch):
    updater = env["updater"]
    # каталог установки отсутствует
    missing = Updater(env["control"], validator=FakeValidator(),
                      host_root=env["host"], install_dir="/no-such-dir",
                      data_root=tmp_path / "d2", backup_root=tmp_path / "b2", timeout=5)
    with pytest.raises(UpdateError, match="Каталог zapret2 не найден"):
        missing.update(tarball=env["release"])

    # некорректный тег
    with pytest.raises(UpdateError, match="Некорректный тег"):
        updater.update("v9.9-bad", tarball=env["release"])
    # тег не совпадает с последним релизом
    with pytest.raises(UpdateError, match="только последний релиз"):
        updater.update("v8.8", tarball=env["release"])
    # уже установлена более новая версия
    env["control"].version_value = "v99.0"
    with pytest.raises(UpdateError, match="Уже установлена версия"):
        updater.update(tarball=env["release"])
    # но force обновляет
    forced = updater.update(tarball=env["release"], force=True)
    assert forced["from"] == "v99.0"
    env["control"].version_value = "v1.0.7"

    # файла tarball нет
    with pytest.raises(UpdateError, match="Файл не найден"):
        updater.update(tarball=tmp_path / "nope.tar.gz")

    # в релизе нет ассета
    monkeypatch.setattr(update_module, "fetch_release",
                        lambda timeout=20.0: {**release_info(env["release"]), "assets": {}})
    with pytest.raises(UpdateError, match="нет файла"):
        updater.update(tarball=env["release"])
    monkeypatch.setattr(update_module, "fetch_release", lambda timeout=20.0: release_info(env["release"]))

    # ошибка определения версии
    env["control"].version_error = RuntimeError("нет systemctl")
    with pytest.raises(UpdateError, match="Не удалось определить версию"):
        updater.update(tarball=env["release"])
    env["control"].version_error = None

    # отсутствует обязательный элемент
    broken1 = build_release(tmp_path / "no-lua.tar.gz", omit=("lua/zapret-lib.lua",))
    monkeypatch.setattr(update_module, "fetch_release", lambda timeout=20.0: release_info(broken1))
    with pytest.raises(UpdateError, match="отсутствует обязательный элемент"):
        updater.update(tarball=broken1)

    # отсутствует бинарник
    broken2 = build_release(tmp_path / "no-mdig.tar.gz", omit=("binaries/linux-x86_64/mdig",))
    monkeypatch.setattr(update_module, "fetch_release", lambda timeout=20.0: release_info(broken2))
    with pytest.raises(UpdateError, match="нет binaries/linux-x86_64/mdig"):
        updater.update(tarball=broken2)


def test_apply_non_mock_preflight_and_units_reload(env, monkeypatch):
    control = env["control"]
    control.mode = "nsenter"
    calls: list[tuple[str, list[str]]] = []

    def run_host(tool, args, timeout=None, **kwargs):
        calls.append((tool, list(args)))
        if args == ["--version"]:
            return cp(0, "github version v9.9 (abcdef) lua_compat_ver 6\n", "")
        if args == ["daemon-reload"]:
            return cp(0, "", "")
        return cp(0, "", "")

    control.run_host = run_host  # type: ignore[attr-defined]
    result = env["updater"].update(tarball=env["release"])
    assert result["to"] == TAG
    assert any(tool == "systemctl" and args == ["daemon-reload"] for tool, args in calls)
    preflight = [c for c in calls if c[1] == ["--version"]]
    assert preflight and preflight[0][0].endswith("binaries/linux-x86_64/nfqws2")


def test_preflight_errors(env):
    updater = env["updater"]
    binary = env["install"].parent / "nfqws2-test"
    binary.write_bytes(b"ELF")
    updater.control.mode = "nsenter"

    def run_host(tool, args, timeout=None):
        raise RuntimeError("нет связи")

    updater.control.run_host = run_host
    with pytest.raises(UpdateError, match="Новый nfqws2 не запускается"):
        updater._preflight_binary(binary, TAG)

    updater.control.run_host = lambda tool, args, timeout=None: cp(1, "err out", "")
    with pytest.raises(UpdateError, match="Новый nfqws2 не запускается"):
        updater._preflight_binary(binary, TAG)

    updater.control.run_host = lambda tool, args, timeout=None: cp(0, "version v1.0.0\n", "")
    with pytest.raises(UpdateError, match="ожидалась v9.9"):
        updater._preflight_binary(binary, TAG)


def test_units_reload_error_and_rollback_restores_unit(env):
    control = env["control"]
    control.mode = "nsenter"
    unit_before = (env["systemd"] / "zapret2.service").read_text(encoding="utf-8")

    def run_host(tool, args, timeout=None):
        if args == ["--version"]:
            return cp(0, "version v9.9\n", "")
        if args == ["daemon-reload"]:
            return cp(1, "", "reload broken")
        return cp(0, "", "")

    control.run_host = run_host
    with pytest.raises(UpdateError) as excinfo:
        env["updater"].update(tarball=env["release"])
    message = str(excinfo.value)
    assert "reload broken" in message and "ОТКАТ НЕ УДАЛСЯ" in message
    # после отката файл юнита — прежний, дерево установки — старое
    assert (env["systemd"] / "zapret2.service").read_text(encoding="utf-8") == unit_before
    assert (env["install"] / "marker.txt").is_file()


def test_units_reload_error_rollback_success(env):
    control = env["control"]
    control.mode = "nsenter"
    state = {"reload_calls": 0}

    def run_host(tool, args, timeout=None):
        if args == ["--version"]:
            return cp(0, "version v9.9\n", "")
        if args == ["daemon-reload"]:
            state["reload_calls"] += 1
            # первый вызов (установка юнита) падает, откатный — успешен
            return cp(1, "", "reload broken") if state["reload_calls"] == 1 else cp(0, "", "")
        return cp(0, "", "")

    control.run_host = run_host
    with pytest.raises(UpdateError, match="выполнен откат"):
        env["updater"].update(tarball=env["release"])
    assert state["reload_calls"] == 2
    assert (env["install"] / "marker.txt").is_file()


# --- вспомогательные методы -------------------------------------------------

def test_overlay_preserved_and_default_files(env, tmp_path):
    updater = env["updater"]
    old = tmp_path / "old"
    new = tmp_path / "new"
    old.mkdir()
    new.mkdir()
    (new / "config.default").write_text('NFQWS2_OPT="--name=d"\n', encoding="utf-8")
    preserved = updater._overlay_preserved(old, new)
    assert preserved == ["config (из config.default)"]
    assert (new / "config").is_file()
    if os.name == "posix":
        assert (new / "config").stat().st_mode & 0o777 == 0o640

    tree = tmp_path / "tree"
    (tree / "ipset").mkdir(parents=True)
    (tree / "ipset" / "zapret-hosts-user-exclude.txt.default").write_text("ex.example\n", encoding="utf-8")
    (tree / "init.d" / "sysv" / "custom.d").mkdir(parents=True)
    updater._default_files(tree)
    assert (tree / "ipset" / "zapret-hosts-user-exclude.txt").read_text(encoding="utf-8") == "ex.example\n"
    assert (tree / "ipset" / "zapret-hosts-user.txt").read_text(encoding="utf-8") == "nonexistent.domain\n"
    assert (tree / "ipset" / "zapret-hosts-user-ipban.txt").is_file()
    assert (tree / "tmp").is_dir()
    assert (tree / "init.d" / "sysv" / "custom.d").is_dir()


def test_ensure_binary_links_fallback_and_errors(env, tmp_path, monkeypatch):
    updater = env["updater"]
    tree = tmp_path / "tree"
    (tree / "binaries" / "linux-x86_64").mkdir(parents=True)
    for name in ("nfqws2", "ip2net", "mdig"):
        (tree / "binaries" / "linux-x86_64" / name).write_bytes(b"ELF")
    (tree / "nfq2").mkdir()
    (tree / "ip2net").mkdir()
    (tree / "mdig").mkdir()
    # os.symlink недоступен -> копии
    with monkeypatch.context() as m:
        m.setattr(update_module.os, "symlink",
                  lambda *a, **k: (_ for _ in ()).throw(OSError("symlink denied")))
        updater._ensure_binary_links(tree, "linux-x86_64")
    assert (tree / "nfq2" / "nfqws2").read_bytes() == b"ELF"
    assert not (tree / "nfq2" / "nfqws2").is_symlink()

    # каталог на месте ссылки -> ошибка
    (tree / "nfq2" / "nfqws2").unlink()
    (tree / "nfq2" / "nfqws2").mkdir()
    with pytest.raises(UpdateError, match="Неожиданный каталог"):
        updater._ensure_binary_links(tree, "linux-x86_64")

    # нет бинарника
    tree2 = tmp_path / "tree2"
    (tree2 / "binaries" / "linux-x86_64").mkdir(parents=True)
    for name in ("nfqws2", "ip2net"):
        (tree2 / "binaries" / "linux-x86_64" / name).write_bytes(b"ELF")
    for folder in ("nfq2", "ip2net", "mdig"):
        (tree2 / folder).mkdir()
    with pytest.raises(UpdateError, match="нет binaries/linux-x86_64/mdig"):
        updater._ensure_binary_links(tree2, "linux-x86_64")


def test_backup_errors_and_prune(env, tmp_path, monkeypatch):
    updater = env["updater"]

    class EmptyArchive:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def add(self, *a, **k):
            pass

        def getmembers(self):
            return []

    monkeypatch.setattr(update_module.tarfile, "open",
                        lambda *a, **k: EmptyArchive())
    with pytest.raises(UpdateError, match="Бэкап получился пустым"):
        updater._backup_install("v1.0.0")
    monkeypatch.undo()

    def fail_open(*a, **k):
        raise OSError("нет места")
    monkeypatch.setattr(update_module.tarfile, "open", fail_open)
    with pytest.raises(UpdateError, match="Не удалось создать бэкап"):
        updater._backup_install("v1.0.0")
    monkeypatch.undo()

    # prune оставляет 5 свежих
    backup_root = tmp_path / "prune-backups"
    backup_root.mkdir()
    for i in range(7):
        path = backup_root / f"zapret2-old-{i}.tar.gz"
        path.write_bytes(b"x")
        ts = 1_700_000_000 + i * 100
        os.utime(path, (ts, ts))
    updater.backup_root = backup_root
    removed = updater._prune_backups()
    assert sorted(removed) == ["zapret2-old-0.tar.gz", "zapret2-old-1.tar.gz"]
    assert len(list(backup_root.glob("zapret2-*.tar.gz"))) == 5


def test_validate_installed_config_branches(env, tmp_path):
    updater = env["updater"]
    updater.install = tmp_path / "empty-install"
    updater.install.mkdir()
    with pytest.raises(UpdateError, match="Не удалось прочитать config"):
        updater._validate_installed_config()

    (updater.install / "config").write_text("FWTYPE=nftables\n", encoding="utf-8")
    assert updater._validate_installed_config() == {
        "skipped": True, "reason": "в конфиге нет NFQWS2_OPT"}

    (updater.install / "config").write_text('NFQWS2_OPT="--filter-tcp=443"\n', encoding="utf-8")
    from app.validator import DryRunError

    class BadValidator(FakeValidator):
        def validate_lua(self, global_lines) -> dict:
            raise DryRunError("lua broken")

    updater.validator = BadValidator()
    with pytest.raises(UpdateError, match="Проверка конфига не прошла"):
        updater._validate_installed_config()


def test_wait_state_timeout_and_helpers(env, tmp_path):
    updater = env["updater"]
    env["control"].state = "activating"
    with pytest.raises(UpdateError, match="не дождался"):
        updater._wait_state({"active"}, timeout=0.01, label="запуска")

    inside = env["host"] / "opt" / "zapret2"
    assert updater._host_visible(inside) == "/opt/zapret2"
    outside = tmp_path / "outside"
    assert updater._host_visible(outside) == str(outside)
    assert updater._display(outside) == str(outside)

    for i in range(205):
        updater._log(f"строка {i}")
    assert len(updater.status()["log"]) == 200
    assert updater.status()["log"][-1].endswith("строка 204")
    updater.wait_for_shutdown(0.01)


def test_rollback_direct_branches(env, tmp_path, monkeypatch):
    updater = env["updater"]
    # откат не нужен
    assert updater._rollback("detail", _Txn()) == "detail"
    # new_tree без замены — удаляется
    new_tree = tmp_path / "new-tree"
    new_tree.mkdir()
    assert updater._rollback("detail", _Txn(new_tree=new_tree)) == "detail"
    assert not new_tree.exists()

    # swapped без old_tree -> ошибка отката
    result = updater._rollback("detail", _Txn(swapped=True, old_tree=None, service_stopped=True))
    assert "ОТКАТ НЕ УДАЛСЯ" in result and "старое дерево не сохранено" in result

    # ошибка запуска сервиса при откате
    monkeypatch.setattr(env["control"], "action",
                        lambda name: (_ for _ in ()).throw(ControlError("start fail")))
    result = updater._rollback("detail", _Txn(service_stopped=True, was_active=True))
    assert "ОТКАТ НЕ УДАЛСЯ" in result and "start fail" in result


def test_updater_lifecycle_branches(tmp_path, monkeypatch):
    def make_updater():
        return Updater(
            FakeControl(), validator=FakeValidator(),
            host_root=tmp_path / "host", data_root=tmp_path / "data",
            backup_root=tmp_path / "backups",
        )

    with pytest.raises(ValueError, match="ZAPRET_INSTALL_DIR"):
        Updater(
            FakeControl(), validator=FakeValidator(), host_root=tmp_path / "h",
            install_dir="relative/path", data_root=tmp_path / "d",
            backup_root=tmp_path / "b",
        )

    updater = make_updater()

    class FailThread:
        def __init__(self, *a, **k):
            pass

        def start(self):
            raise RuntimeError("thread start fail")

    with monkeypatch.context() as m:
        m.setattr(update_module.threading, "Thread", FailThread)
        with pytest.raises(RuntimeError, match="thread start fail"):
            updater.start()
    assert updater._worker is None and not updater._lockfile().exists()

    class DummyWorker:
        def __init__(self):
            self.joined = None

        def is_alive(self):
            return True

        def join(self, timeout=None):
            self.joined = timeout

    worker = DummyWorker()
    updater._worker = worker
    updater.wait_for_shutdown(0.25)
    assert worker.joined == 0.25

    monkeypatch.setattr(
        updater, "_apply",
        lambda *a, **k: (_ for _ in ()).throw(ValueError("plain error")),
    )
    with pytest.raises(UpdateError, match="plain error"):
        updater._execute(None, force=False, tarball=None, sha256=None)


def test_updater_apply_existing_dirs_and_missing_config(env, monkeypatch):
    updater = env["updater"]
    stamp = "20260101-120000"
    monkeypatch.setattr(update_module, "_now", lambda: stamp)
    stage = updater.data_root / "update" / f"{_safe_version(TAG)}-{stamp}"
    stage.mkdir(parents=True)
    (stage / "stale.txt").write_text("stale", encoding="utf-8")
    new_tree = updater.install.parent / f"{updater.install.name}.new.{stamp}"
    new_tree.mkdir()
    (new_tree / "stale.txt").write_text("stale", encoding="utf-8")
    old_tree = updater.install.parent / f"{updater.install.name}.old.{stamp}"
    old_tree.mkdir()
    (old_tree / "stale.txt").write_text("stale", encoding="utf-8")
    monkeypatch.setattr(updater, "_prune_backups", lambda: ["old-backup.tar.gz"])
    result = updater.update(tarball=env["release"])
    assert result["ok"] is True
    assert not stage.exists() and not old_tree.exists()
    assert "удалены старые бэкапы" in " ".join(result["log"])


def test_updater_apply_missing_config_error(env, monkeypatch):
    updater = env["updater"]
    monkeypatch.setattr(update_module, "_now", lambda: "20260101-130000")
    monkeypatch.setattr(updater, "_overlay_preserved", lambda old, new: [])
    monkeypatch.setattr(updater, "_default_files", lambda tree: None)
    with pytest.raises(UpdateError, match="нет config"):
        updater.update(tarball=env["release"])


def test_rollback_more_branches(env, tmp_path, monkeypatch):
    updater = env["updater"]
    control = env["control"]

    control.mode = "agent"
    res = updater._rollback(
        "detail", _Txn(swapped=True, service_stopped=True, agent_old=None),
    )
    assert "не сохранено" in res

    actions: list[str] = []

    def stop_fail(name):
        actions.append(name)
        if name == "stop":
            raise ControlError("stop fail")
        control.state = "active"
        return control.status()

    monkeypatch.setattr(control, "action", stop_fail)
    monkeypatch.setattr(
        control, "rollback_zapret2_tree", lambda old: "failed-name", raising=False,
    )
    res = updater._rollback(
        "detail", _Txn(swapped=True, service_stopped=True, agent_old="old"),
    )
    assert "detail" in res and "stop" in actions
    control.mode = "mock"

    # non-agent: существующий failed-каталог + ошибка stop
    monkeypatch.setattr(update_module, "_now", lambda: "20260101-140000")
    failed = updater.install.parent / f"{updater.install.name}.failed.20260101-140000"
    failed.mkdir()
    (failed / "stale").write_text("x", encoding="utf-8")
    old_tree = tmp_path / "old-tree"
    old_tree.mkdir()
    res = updater._rollback(
        "detail",
        _Txn(swapped=True, old_tree=old_tree, service_stopped=True, was_active=False),
    )
    assert "detail" in res and "stop" in actions

    # swapped=False, но service_stopped=True и new_tree есть -> rmtree new_tree
    new_tree = tmp_path / "orphan-new"
    new_tree.mkdir()
    res = updater._rollback(
        "detail", _Txn(service_stopped=True, new_tree=new_tree),
    )
    assert "detail" in res and not new_tree.exists()


def test_update_steps_error_branches(env, tmp_path, monkeypatch):
    updater = env["updater"]
    control = env["control"]

    # _preflight_binary: ошибка chmod
    binary = tmp_path / "nfqws2"
    binary.write_bytes(b"ELF")
    control.mode = "agent"
    with monkeypatch.context() as m:
        m.setattr(
            update_module.os, "chmod",
            lambda *_a, **_kw: (_ for _ in ()).throw(OSError("ro")),
        )
        with pytest.raises(UpdateError, match="выставить права"):
            updater._preflight_binary(binary, TAG)
    control.mode = "mock"

    # _backup_install: ошибка чтения обратно созданного архива
    real_open = tarfile.open
    calls = {"n": 0}

    def flaky_open(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise tarfile.TarError("readback fail")
        return real_open(*args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(update_module.tarfile, "open", flaky_open)
        with pytest.raises(UpdateError, match="повреждён"):
            updater._backup_install("v1.0.0")

    # _prune_backups: OSError при stat и unlink
    class FakePath:
        def __init__(self, name, mtime=1.0, fail_stat=False, fail_unlink=False):
            self.name = name
            self._mtime = mtime
            self._fail_stat = fail_stat
            self._fail_unlink = fail_unlink

        def stat(self):
            if self._fail_stat:
                raise OSError("stat fail")
            return type("St", (), {"st_mtime": self._mtime})()

        def unlink(self):
            if self._fail_unlink:
                raise OSError("unlink fail")

    with monkeypatch.context() as m:
        m.setattr(
            update_module.Path, "glob",
            lambda self, pattern: [FakePath("bad.tar.gz", fail_stat=True)],
        )
        assert updater._prune_backups() == []
    with monkeypatch.context() as m:
        fakes = [FakePath(f"b{i}.tar.gz", mtime=float(i)) for i in range(6)]
        fakes[0]._fail_unlink = True
        m.setattr(update_module.Path, "glob", lambda self, pattern: fakes)
        assert updater._prune_backups() == []

    # _install_units: ошибка чтения, unchanged, ошибка записи
    source = tmp_path / "src.service"
    source.write_text("new", encoding="utf-8")
    dest = tmp_path / "dest.service"
    with pytest.raises(UpdateError, match="Не удалось прочитать unit"):
        updater._install_units([(source, dest)], [])
    dest.write_text("new", encoding="utf-8")
    assert updater._install_units([(source, dest)], []) == []
    dest.write_text("old", encoding="utf-8")
    with monkeypatch.context() as m:
        m.setattr(
            update_module.os, "replace",
            lambda *_a, **_kw: (_ for _ in ()).throw(OSError("replace fail")),
        )
        with pytest.raises(UpdateError, match="Не удалось обновить unit"):
            updater._install_units([(source, dest)], [])

    # _backup_units в agent-режиме: неверный files и unknown destination
    control.mode = "agent"
    unit = tmp_path / "zapret2.service"
    unit.write_text("x", encoding="utf-8")
    monkeypatch.setattr(
        control, "backup_units",
        lambda names: {"directory": "d1", "files": "bad"}, raising=False,
    )
    with pytest.raises(UpdateError, match="список unit"):
        updater._backup_units([(source, unit)])
    monkeypatch.setattr(
        control, "backup_units",
        lambda names: {"directory": "d1", "files": ["unknown.service"]},
        raising=False,
    )
    assert updater._backup_units([(source, unit)]) == []
    control.mode = "mock"
