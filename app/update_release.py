"""Получение релиза zapret2 с GitHub, скачивание и проверка архива."""

from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import tarfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath

from app.github import request_json as _github_request

GITHUB_API = "https://api.github.com/repos/bol-van/zapret2/releases/latest"
GITHUB_DOWNLOAD = "https://github.com/bol-van/zapret2/releases/download"
USER_AGENT = "zapret2-web/0.9.2"

_TAG_RE = re.compile(r"^v?\d+(?:\.\d+){0,3}$")
_SHA_RE = re.compile(r"^([0-9a-fA-F]{64})\s+[*]?(.+?)\s*$")
_DIGEST_RE = re.compile(r"^sha256:([0-9a-fA-F]{64})$")
_VERSION_RE = re.compile(r"v?\d+(?:\.\d+)*")

_MAX_DOWNLOAD = 64 * 1024 * 1024
_MAX_JSON = 2 * 1024 * 1024
_MAX_EXTRACT = 256 * 1024 * 1024
_MAX_MEMBERS = 6000
_KEEP_UPDATE_BACKUPS = 5

# Файлы, которым upstream install_easy.sh выдаёт права на исполнение.
_EXECUTABLES = {
    "install_bin.sh",
    "blockcheck2.sh",
    "install_easy.sh",
    "install_prereq.sh",
    "uninstall_easy.sh",
    "init.d/pfsense/zapret2.sh",
    "init.d/runit/zapret2/run",
    "init.d/runit/zapret2/finish",
    "init.d/openrc/zapret2",
    "init.d/sysv/zapret2",
    "init.d/openwrt/zapret2",
    "files/huawei/E8372/zapret-ip",
    "files/huawei/E8372/unzapret-ip",
    "files/huawei/E8372/run-zapret-hostlist",
    "files/huawei/E8372/unzapret",
    "files/huawei/E8372/zapret",
    "files/huawei/E8372/run-zapret-ip",
    "ipset/get_exclude.sh",
    "ipset/clear_lists.sh",
    "ipset/create_ipset.sh",
    "ipset/get_config.sh",
    "ipset/get_user.sh",
    "ipset/get_ipban.sh",
    "ipset/get_refilter_domains.sh",
    "ipset/get_refilter_ipsum.sh",
    "ipset/get_reestr_resolvable_domains.sh",
    "ipset/get_reestr_preresolved.sh",
    "ipset/get_reestr_preresolved_smart.sh",
    "ipset/get_reestr_resolve.sh",
    "ipset/get_reestr_hostlist.sh",
    "ipset/get_antifilter_allyouneed.sh",
    "ipset/get_antifilter_ipsum.sh",
    "ipset/get_antifilter_ipsmart.sh",
    "ipset/get_antifilter_ip.sh",
    "ipset/get_antifilter_ipresolve.sh",
    "ipset/get_antizapret_domains.sh",
}

_UNIT_NAMES = (
    "zapret2.service",
    "zapret2-list-update.service",
    "zapret2-list-update.timer",
)

_ARCH_MAP = {
    "x86_64": "linux-x86_64",
    "amd64": "linux-x86_64",
    "i386": "linux-x86",
    "i686": "linux-x86",
    "aarch64": "linux-arm64",
    "arm64": "linux-arm64",
    "armv7l": "linux-arm",
    "armv6l": "linux-arm",
    "mips": "linux-mips",
    "mips64": "linux-mips64",
    "mipsel": "linux-mipsel",
    "ppc": "linux-ppc",
    "ppc64": "linux-ppc",
    "riscv64": "linux-riscv64",
}


class UpdateError(RuntimeError):
    """Не удалось проверить или выполнить обновление."""


@dataclass
class _Txn:
    """Что уже сделано в процессе обновления; нужно для отката."""

    new_tree: Path | None = None
    old_tree: Path | None = None
    agent_old: str | None = None
    swapped: bool = False
    service_stopped: bool = False
    was_active: bool = True
    units_modified: bool = False
    unit_backup: list[tuple[str, Path, Path]] = field(default_factory=list)


def _now() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _version_tuple(text: str) -> tuple[int, ...]:
    match = re.search(r"v?(\d+(?:\.\d+)*)", text or "")
    if not match:
        return ()
    parts = [int(part) for part in match.group(1).split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _safe_version(text: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "-", (text or "").strip())
    return value.strip("-._") or "unknown"


def _request_json(url: str, timeout: float) -> dict:
    data = _github_request(
        url,
        user_agent=USER_AGENT,
        timeout=timeout,
        error_cls=UpdateError,
        max_bytes=_MAX_JSON,
    )
    if not isinstance(data, dict):
        raise UpdateError("GitHub вернул неожиданный ответ")
    return data


def fetch_release(timeout: float = 20.0) -> dict:
    data = _request_json(GITHUB_API, timeout)
    tag = str(data.get("tag_name") or "").strip()
    if not _TAG_RE.match(tag):
        raise UpdateError(f"Некорректный тег релиза: {tag!r}")

    assets: dict[str, dict] = {}
    for item in data.get("assets") or []:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name:
            continue
        assets[name] = {
            "size": int(item.get("size") or 0),
            "digest": str(item.get("digest") or ""),
        }

    return {
        "tag": tag,
        "url": data.get("html_url"),
        "published_at": data.get("published_at"),
        "assets": assets,
    }


def check_updates(current: str, timeout: float = 10.0) -> dict:
    release = fetch_release(timeout)
    latest = release["tag"]
    asset = f"zapret2-{latest}.tar.gz"
    info = release["assets"].get(asset) or {}
    digest = str(info.get("digest") or "")
    match = _DIGEST_RE.match(digest)
    sha256 = match.group(1).lower() if match else None
    available = bool(latest) and _version_tuple(latest) > _version_tuple(current)
    return {
        "current": current,
        "latest": latest,
        "update_available": available,
        "url": release["url"],
        "published_at": release["published_at"],
        "asset": asset,
        "asset_size": info.get("size") or None,
        "sha256": sha256,
    }


def _download(
    url: str,
    dest: Path,
    expected_sha256: str | None,
    timeout: float,
) -> dict:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    digest = hashlib.sha256()
    total = 0
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/octet-stream"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            length = response.headers.get("Content-Length")
            if length:
                try:
                    expected_length = int(length)
                except ValueError:
                    expected_length = 0
                if expected_length > _MAX_DOWNLOAD:
                    raise UpdateError(
                        f"Файл слишком большой: {expected_length} байт"
                    )
            with open(part, "wb") as handle:
                while chunk := response.read(256 * 1024):
                    total += len(chunk)
                    if total > _MAX_DOWNLOAD:
                        raise UpdateError("Загрузка превысила допустимый размер")
                    digest.update(chunk)
                    handle.write(chunk)
                handle.flush()
                os.fsync(handle.fileno())
    except UpdateError:
        part.unlink(missing_ok=True)
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        part.unlink(missing_ok=True)
        raise UpdateError(f"Не удалось скачать {dest.name}: {exc}") from exc

    actual = digest.hexdigest()
    if expected_sha256 and actual.lower() != expected_sha256.lower():
        part.unlink(missing_ok=True)
        raise UpdateError(
            f"SHA-256 не совпал для {dest.name}: "
            f"ожидался {expected_sha256}, получен {actual}"
        )
    os.replace(part, dest)
    return {"size": total, "sha256": actual}


def _extract(tar_path: Path, dest: Path) -> tuple[Path, Path]:
    """Безопасно распаковать архив: только каталоги и обычные файлы."""
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()
    total = 0
    members = 0
    try:
        with tarfile.open(tar_path, "r:gz") as archive:
            for member in archive:
                members += 1
                if members > _MAX_MEMBERS:
                    raise UpdateError("В архиве слишком много файлов")
                name = member.name
                parts = PurePosixPath(name).parts
                if (
                    not parts
                    or PurePosixPath(name).is_absolute()
                    or any(part == ".." for part in parts)
                ):
                    raise UpdateError(f"Небезопасный путь в архиве: {name!r}")
                target = dest.joinpath(*parts)
                try:
                    target.resolve().relative_to(dest_resolved)
                except ValueError as exc:
                    raise UpdateError(
                        f"Путь выходит за пределы каталога: {name!r}"
                    ) from exc

                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    total += max(0, member.size)
                    if total > _MAX_EXTRACT:
                        raise UpdateError(
                            "Распакованный архив превысил допустимый размер"
                        )
                    source = archive.extractfile(member)
                    if source is None:
                        raise UpdateError(f"Не удалось прочитать {name!r}")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with source, open(target, "wb") as handle:
                        shutil.copyfileobj(source, handle)
                    mode = member.mode & 0o777
                    os.chmod(target, mode or 0o644)
                else:
                    raise UpdateError(
                        f"Неподдерживаемый тип файла в архиве: {name!r}"
                    )
    except (tarfile.TarError, OSError) as exc:
        raise UpdateError(f"Не удалось распаковать архив: {exc}") from exc

    roots = [item for item in dest.iterdir() if item.is_dir()]
    if len(roots) != 1:
        raise UpdateError("В архиве ожидался один корневой каталог")
    return roots[0], dest


def _verify_checksums(base: Path, sha_path: Path) -> dict:
    try:
        lines = sha_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise UpdateError(f"Не удалось прочитать sha256sum.txt: {exc}") from exc

    checked = 0
    mismatches: list[str] = []
    missing: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _SHA_RE.match(stripped)
        if not match:
            continue
        expected, raw_name = match.group(1).lower(), match.group(2).strip()
        name = raw_name[2:] if raw_name.startswith("./") else raw_name
        parts = PurePosixPath(name).parts
        if (
            not parts
            or PurePosixPath(name).is_absolute()
            or any(part == ".." for part in parts)
        ):
            raise UpdateError(f"Небезопасный путь в sha256sum.txt: {name!r}")
        target = base.joinpath(*parts)
        checked += 1
        if not target.is_file():
            missing.append(name)
            continue
        digest = hashlib.sha256()
        try:
            with open(target, "rb") as handle:
                while chunk := handle.read(1024 * 1024):
                    digest.update(chunk)
        except OSError as exc:
            raise UpdateError(f"Не удалось проверить {name}: {exc}") from exc
        if digest.hexdigest() != expected:
            mismatches.append(name)

    if not checked:
        raise UpdateError("sha256sum.txt не содержит контрольных сумм")
    if missing or mismatches:
        detail = []
        if missing:
            detail.append("нет файлов: " + ", ".join(missing[:5]))
        if mismatches:
            detail.append("не совпали суммы: " + ", ".join(mismatches[:5]))
        raise UpdateError("Проверка sha256sum не прошла: " + "; ".join(detail))
    return {"checked": checked, "mismatches": 0, "missing": 0}


def _detect_arch(release_root: Path, install: Path) -> str:
    link = install / "nfq2" / "nfqws2"
    if link.is_symlink():
        target = PurePosixPath(os.readlink(link))
        if len(target.parts) >= 2:
            candidate = target.parts[-2]
            if (release_root / "binaries" / candidate / "nfqws2").is_file():
                return candidate

    machine = platform.machine().lower()
    mapped = _ARCH_MAP.get(machine)
    if mapped and (release_root / "binaries" / mapped / "nfqws2").is_file():
        return mapped

    available = [
        item.name
        for item in (release_root / "binaries").iterdir()
        if item.is_dir() and (item / "nfqws2").is_file()
    ]
    if len(available) == 1:
        return available[0]
    raise UpdateError(
        "Не удалось определить архитектуру: "
        + (", ".join(available[:8]) or "нет бинарников в релизе")
    )
