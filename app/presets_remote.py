"""Загрузка и синхронизация удалённых источников пресетов."""
from __future__ import annotations

import io
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import PurePosixPath

from app.presets_common import facade as p

REMOTE_SOURCES: dict[str, dict[str, str]] = {
    "zapretgui": {
        "id": "zapretgui",
        "name": "Zapret2 GUI (140 пресетов winws2)",
        "repo": "zapret-discordyoutube/zapretgui",
        "url": "https://codeload.github.com/zapret-discordyoutube/zapretgui/zip/refs/heads/main",
        "html_url": "https://github.com/zapret-discordyoutube/zapretgui/tree/main/src/presets/builtin/winws2",
        "description": "Основной каталог встроенных пресетов Zapret2 GUI (140 шт.)",
        "presets_prefix": "src/presets/builtin/winws2/",
    },
    "magisk-zapret2": {
        "id": "magisk-zapret2",
        "name": "Magisk Zapret2 (98 пресетов + lua/bin/lists)",
        "repo": "zapret-discordyoutube/magisk-zapret2",
        "url": "https://codeload.github.com/zapret-discordyoutube/magisk-zapret2/zip/refs/heads/main",
        "html_url": "https://github.com/zapret-discordyoutube/magisk-zapret2/tree/main/zapret2",
        "description": "Наборы nfqws2, Lua-модули, бинарные фейки и списки хостов",
        "subdir": "zapret2/",
    },
    "zui": {
        "id": "zui",
        "name": "Zapret Universal Interface (82 пресета + lua/bin/lists)",
        "repo": "AmantesNihilo/zapret-universal-interface",
        "url": "https://codeload.github.com/AmantesNihilo/zapret-universal-interface/zip/refs/heads/main",
        "html_url": "https://github.com/AmantesNihilo/zapret-universal-interface/tree/main/resources/zapret2",
        "description": "Коллекция пресетов ZUI и альтернативных Lua-скриптов",
        "subdir": "resources/zapret2/",
    },
    "zapret2-youtube-discord": {
        "id": "zapret2-youtube-discord",
        "name": "Zapret2 YouTube & Discord (70 пресетов + lua/bin/lists)",
        "repo": "zapret-discordyoutube/zapret2-youtube-discord",
        "url": "https://codeload.github.com/zapret-discordyoutube/zapret2-youtube-discord/zip/refs/heads/main",
        "html_url": "https://github.com/zapret-discordyoutube/zapret2-youtube-discord",
        "description": "Базовый набор пресетов, списков и фейков для YouTube и Discord",
        "subdir": "",
    },
}


def list_remote_sources() -> list[dict[str, str]]:
    return [
        {
            "id": item["id"],
            "name": item["name"],
            "repo": item["repo"],
            "html_url": item["html_url"],
            "description": item["description"],
        }
        for item in REMOTE_SOURCES.values()
    ]


def _download_remote_zip(url: str, timeout: float = 45.0) -> bytes:
    last_exc: Exception | None = None
    for attempt in range(3):
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": "zapret2-web/0.9.2",
                "Accept": "application/zip, application/octet-stream",
            },
        )
        chunks: list[bytes] = []
        total = 0
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                while chunk := response.read(256 * 1024):
                    total += len(chunk)
                    if total > p.MAX_ZIP_BYTES:
                        raise p.PresetError("Архив с GitHub слишком большой (>100 МБ)")
                    chunks.append(chunk)
            return b"".join(chunks)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt < 2:
                time.sleep(0.6 * (attempt + 1))
    raise p.PresetError(f"Не удалось скачать архив с GitHub: {last_exc}") from last_exc


def _extract_source_files(data: bytes, source: dict[str, str]) -> dict[str, bytes]:
    if len(data) > p.MAX_ZIP_BYTES:
        raise p.PresetError("ZIP слишком большой (максимум 100 МБ)")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise p.PresetError("Скачанный архив не является корректным ZIP") from exc

    presets_prefix = source.get("presets_prefix", "")
    subdir = source.get("subdir", "")
    allowed_roots = ("presets/", *(f"{k}/" for k in p.KINDS))

    files: dict[str, bytes] = {}
    total = 0
    count = 0
    with archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                continue
            parts = p._zip_parts(info.filename)
            if len(parts) < 2:
                continue
            # Снимаем корневую папку архива GitHub (<repo>-<branch>/).
            rel = "/".join(parts[1:])

            if presets_prefix:
                if not rel.startswith(presets_prefix):
                    continue
                inner = rel[len(presets_prefix) :]
                if not inner or not inner.lower().endswith(".txt"):
                    continue
                mapped = f"presets/{inner}"
            else:
                if subdir and not rel.startswith(subdir):
                    continue
                inner = rel[len(subdir) :] if subdir else rel
                if not inner.startswith(allowed_roots):
                    continue
                mapped = inner

            count += 1
            if count > p.MAX_ZIP_FILES:
                raise p.PresetError("Слишком много файлов в архиве источника")
            payload = p._read_zip_member(
                archive,
                info,
                p.MAX_ZIP_BYTES - total,
                "Распакованный архив источника слишком большой",
            )
            total += len(payload)
            files[mapped] = payload

    return files

def _notify(
    progress: Callable[[dict], None] | None,
    stage: str,
    message: str,
    fraction: float | None = None,
    current: int | None = None,
    total: int | None = None,
) -> None:
    if progress is None:
        return
    progress(
        {
            "stage": stage,
            "message": message,
            "fraction": fraction,
            "current": current,
            "total": total,
        }
    )


def check_remote_presets(
    source_id: str,
    progress: Callable[[dict], None] | None = None,
) -> dict:
    """Скачать источник и сравнить его пресеты с установленными.

    Пресеты не изменяются; в meta лишь кэшируется хеш исходника, если его не было.
    """
    source = REMOTE_SOURCES.get((source_id or "").strip())
    if source is None:
        raise p.PresetError(f"Неизвестный источник пресетов: {source_id!r}")

    _notify(progress, "download", f"скачивание {source['repo']}…", 0.02)
    raw_zip = p._download_remote_zip(source["url"])
    _notify(
        progress,
        "download",
        f"скачано {max(1, len(raw_zip) // 1024)} КБ",
        0.30,
    )
    _notify(progress, "extract", "распаковка архива…", 0.36)
    files = p._extract_source_files(raw_zip, source)
    _notify(progress, "classify", f"разобрано файлов: {len(files)}", 0.46)
    presets, assets = p._classify_files(files)

    new = changed = unchanged = unknown = older = errors = 0
    target_set = source["id"]
    names: set[str] = set()
    total = len(presets)
    step = max(1, total // 10)
    _notify(progress, "compare", f"сравнение пресетов (0/{total})", 0.50, 0, total)
    for index, (rel, text) in enumerate(
        sorted(presets.items(), key=lambda item: item[0].lower())
    ):
        if progress is not None and index and index % step == 0:
            _notify(
                progress,
                "compare",
                f"сравнение {index}/{total}: {PurePosixPath(rel).name}",
                0.50 + 0.5 * index / max(1, total),
                index,
                total,
            )
        base = PurePosixPath(rel).stem.strip() or "preset"
        try:
            name = p._unique_name(p._safe_name(base), names)
        except p.PresetError:
            errors += 1
            continue
        names.add(name)

        path = p.preset_path(name, target_set)
        if not path.exists():
            new += 1
            continue
        digest = p._sha256(text.encode("utf-8"))
        meta = p._read_meta(name, target_set)
        hashes = dict(meta.get("source_hashes") or {})
        versions = dict(meta.get("source_versions") or {})
        expected = str(hashes.get(source["id"]) or "")
        if expected:
            if expected == digest:
                unchanged += 1
            else:
                incoming_version = p._preset_version(text)
                stored_version = versions.get(source["id"]) or {}
                if p._version_newer(incoming_version, stored_version) is False:
                    older += 1
                else:
                    changed += 1
            continue

        candidate = p._rewrite_against_existing(text, assets)
        if candidate is None:
            unknown += 1
            continue
        try:
            same_as_source = path.read_text(encoding="utf-8") == candidate
        except OSError:
            same_as_source = False
        if same_as_source:
            # Хеш этого источника отсутствовал: кэшируем его, не меняя пресет.
            hashes[source["id"]] = digest
            versions[source["id"]] = {**p._preset_version(text), "hash": digest}
            meta.update(
                {
                    "name": name,
                    "set": target_set,
                    "source": rel,
                    "source_hashes": hashes,
                    "source_versions": versions,
                    "imported_at": meta.get("imported_at") or p._now(),
                }
            )
            p._write_meta(name, meta, target_set)
            unchanged += 1
        else:
            changed += 1

    _notify(
        progress,
        "done",
        f"готово: новых {new}, изменённых {changed}, без изменений {unchanged}"
        + (f", старее {older}" if older else "")
        + (f", без хеша {unknown}" if unknown else "")
        + (f", ошибок {errors}" if errors else ""),
        1.0,
        total,
        total,
    )
    return {
        "source": source["id"],
        "repo": source["repo"],
        "html_url": source["html_url"],
        "presets": len(presets),
        "assets": len(assets),
        "new": new,
        "changed": changed,
        "unchanged": unchanged,
        "unknown": unknown,
        "older": older,
        "errors": errors,
    }


def sync_remote_presets(
    source_id: str,
    overwrite: bool = False,
    validator: Callable[[str, str], None] | None = None,
    progress: Callable[[dict], None] | None = None,
) -> dict:
    source = REMOTE_SOURCES.get((source_id or "").strip())
    if source is None:
        raise p.PresetError(f"Неизвестный источник пресетов: {source_id!r}")

    _notify(progress, "download", f"скачивание {source['repo']}…", 0.02)
    raw_zip = p._download_remote_zip(source["url"])
    _notify(
        progress,
        "download",
        f"скачано {max(1, len(raw_zip) // 1024)} КБ",
        0.15,
    )
    _notify(progress, "extract", "распаковка архива…", 0.18)
    files = p._extract_source_files(raw_zip, source)
    _notify(progress, "classify", f"разобрано файлов: {len(files)}", 0.22)

    def scaled(event: dict) -> None:
        if progress is None:
            return
        fraction = event.get("fraction")
        if isinstance(fraction, (int, float)):
            event = {**event, "fraction": 0.25 + 0.75 * float(fraction)}
        progress(event)

    result = p.import_tree(
        files,
        overwrite=overwrite,
        validator=validator,
        origin=source["id"],
        progress=scaled,
        set_id=source["id"],
    )
    return {
        "source": source["id"],
        "repo": source["repo"],
        "html_url": source["html_url"],
        **result,
    }
