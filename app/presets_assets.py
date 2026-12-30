"""Парсинг ссылок на ассеты, конвертация и ZIP-упаковка пресетов zapret2."""
from __future__ import annotations

import functools
import io
import re
import subprocess
import tempfile
import zipfile
import zlib
from datetime import datetime
from pathlib import Path, PurePosixPath

from app.presets_common import facade as p
from app.strategies import StrategyError, parse_strategy_options


def _replace_ref(text: str, raw: str, replacement: str) -> str:
    """Заменить ссылку на ассет только там, где она стоит целым аргументом.

    Голая подстрока не подходит: `lists/a.txt` не должен менять `lists/a.txt.bak`
    или `/var/lib/zapret2/lists/a.txt` (уже переписанный путь).
    """
    pattern = re.compile(
        r"(?<![^\s\"'=@])" + re.escape(raw) + r"(?=[\s\"']|$)",
        re.MULTILINE,
    )
    return pattern.sub(lambda _match: replacement, text)


def _safe_asset_target(
    kind: str, rel: str, conflict_digest: str | None = None
) -> Path:
    if kind not in p.KINDS:
        raise p.PresetError(f"Недопустимый тип ассета: {kind!r}")
    if not rel or "\x00" in rel or "\\" in rel:
        raise p.PresetError(f"Недопустимый путь ассета: {kind}/{rel}")
    posix = PurePosixPath(rel)
    if posix.is_absolute() or any(
        part in ("", ".", "..") for part in posix.parts
    ):
        raise p.PresetError(f"Недопустимый путь ассета: {kind}/{rel}")
    if re.match(r"^[A-Za-z]:", posix.parts[0]):
        raise p.PresetError(f"Недопустимый путь ассета: {kind}/{rel}")
    raw_base = p.DATA_ROOT / kind
    if conflict_digest is not None:
        raw_base = raw_base / "_presets" / conflict_digest
    candidate = raw_base.joinpath(*posix.parts)
    try:
        resolved_base = raw_base.resolve()
        resolved_target = candidate.resolve()
    except OSError as exc:
        raise p.PresetError(f"Недопустимый путь ассета: {kind}/{rel}") from exc
    if resolved_target == resolved_base or not resolved_target.is_relative_to(
        resolved_base
    ):
        raise p.PresetError(
            f"Путь ассета выходит за пределы каталога: {kind}/{rel}"
        )
    return candidate


@functools.lru_cache(maxsize=4096)
def _split_ref(raw: str, default_kind: str) -> tuple[str, str] | None:
    value = raw.strip().strip('"').replace("\\", "/")
    if not value or value.startswith("$") or "://" in value:
        return None
    while value.startswith("./"):
        value = value[2:]
    parts = [part for part in value.split("/") if part and part != "."]
    if not parts:
        return None
    lowered = [part.lower() for part in parts]

    for kind in ("lua", "bin", "lists", "windivert.filter"):
        if kind in lowered:
            index = len(lowered) - 1 - lowered[::-1].index(kind)
            rel = "/".join(parts[index + 1 :])
            if not rel:
                return None
            if kind == "windivert.filter":
                return "windivert", rel
            return kind, rel

    if "files" in lowered and default_kind in p.KINDS:
        index = len(lowered) - 1 - lowered[::-1].index("files")
        rel = "/".join(parts[index + 1 :])
        if not rel:
            return None
        return default_kind, rel

    if default_kind == "windivert":
        return "windivert", value
    if default_kind in p.KINDS:
        if value.startswith("/") or re.match(r"^[A-Za-z]:", value):
            return None
        if (
            default_kind == "lists"
            and "/" not in value
            and not lowered[-1].endswith((".txt", ".list", ".gz"))
        ):
            return None
        return default_kind, "/".join(parts)
    return None


def asset_refs(text: str) -> list[dict]:
    seen: set[str] = set()
    refs: list[dict] = []

    def add(raw: str, default_kind: str, optional: bool = False) -> None:
        if raw in seen:
            return
        split = _split_ref(raw, default_kind)
        if split is None:
            return
        seen.add(raw)
        kind, rel = split
        refs.append(
            {
                "raw": raw,
                "kind": kind,
                "rel": rel,
                "optional": optional,
            }
        )

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "@" in stripped:
            for pattern, default_kind in p._REF_PATTERNS:
                for match in pattern.finditer(stripped):
                    value = match.group(1) or match.group(2)
                    add(value.strip(), default_kind)
        if "list" in stripped or "ipset" in stripped:
            for match in p._LIST_OPT_RE.finditer(stripped):
                option = match.group(1)
                value = match.group(2) or match.group(3)
                add(value.strip(), "lists", option == "--hostlist-auto")
    return refs


def check_assets(text: str) -> list[str]:
    missing: list[str] = []
    for ref in asset_refs(text):
        if ref["kind"] == "windivert" or ref.get("optional"):
            continue
        try:
            target = _safe_asset_target(ref["kind"], ref["rel"])
        except p.PresetError:
            missing.append(f"{ref['kind']}/{ref['rel']}")
            continue
        if target.exists():
            continue
        raw_path = Path(ref["raw"])
        if (
            raw_path.is_absolute()
            and ".." not in raw_path.parts
            and raw_path.exists()
        ):
            continue
        missing.append(f"{ref['kind']}/{ref['rel']}")
    return missing


def asset_details(text: str) -> list[dict]:
    details: list[dict] = []
    for ref in asset_refs(text):
        if ref["kind"] == "windivert":
            details.append(
                {
                    "kind": ref["kind"],
                    "rel": ref["rel"],
                    "path": ref["raw"],
                    "exists": True,
                    "optional": bool(ref.get("optional")),
                }
            )
            continue
        try:
            target = _safe_asset_target(ref["kind"], ref["rel"])
            exists = target.exists()
            path_str = str(target)
        except p.PresetError:
            exists = False
            path_str = f"{ref['kind']}/{ref['rel']}"
        details.append(
            {
                "kind": ref["kind"],
                "rel": ref["rel"],
                "path": path_str,
                "exists": exists,
                "optional": bool(ref.get("optional")),
            }
        )
    return details


def _count_strategies(text: str) -> int:
    try:
        return len(parse_strategy_options(text).strategies)
    except StrategyError:
        return max(1, text.count("--new") + 1)


def _safe_filename(filename: str) -> str:
    parts = re.split(r"[\\/]", filename or "preset.txt")
    name = parts[-1].strip() or "preset.txt"
    return name[:120]


def _extract_ports(report: str) -> dict:
    ports = {"tcp": "", "udp": ""}
    for protocol, value in p._PORT_RE.findall(report):
        ports[protocol.lower()] = value
    return ports


def convert_preset(data: bytes, filename: str) -> dict:
    if len(data) > p.MAX_PRESET_BYTES:
        raise p.PresetError("Файл пресета слишком большой (максимум 2 МБ)")
    if b"\x00" in data:
        raise p.PresetError("Файл содержит нулевые байты")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise p.PresetError("Пресет должен быть в кодировке UTF-8") from exc

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if text.startswith("\ufeff"):
        text = text[1:]
    if not text.strip():
        raise p.PresetError("Пресет пуст")
    if not p.CONVERTER.exists():
        raise p.PresetError("Конвертер пресетов не найден в образе")

    with tempfile.TemporaryDirectory(prefix="zapret-preset-") as tmp:
        source = Path(tmp) / "preset.txt"
        source.write_text(text, encoding="utf-8")
        try:
            proc = subprocess.run(
                [
                    "bash",
                    str(p.CONVERTER),
                    "-e",
                    str(p.DATA_ROOT),
                    str(source),
                    "active",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise p.PresetError(
                "Конвертация не завершилась за 60 секунд"
            ) from exc
        except OSError as exc:
            raise p.PresetError(
                f"Не удалось запустить конвертер: {exc}"
            ) from exc

        if proc.returncode != 0:
            stderr = (proc.stderr or "").strip()
            stdout = (proc.stdout or "").strip()
            message = stderr or stdout
            detail = message[-4000:]
            raise p.PresetError(
                f"Конвертер завершился с кодом {proc.returncode}: "
                + (detail or "нет вывода")
            )

        try:
            strategy_set = parse_strategy_options(proc.stdout)
        except StrategyError as exc:
            raise p.PresetError(
                f"Не удалось разобрать результат конвертера: {exc}"
            ) from exc

        if not strategy_set.strategies:
            raise p.PresetError("В пресете не найдено ни одной стратегии")

        report = proc.stderr or ""
        return {
            "filename": _safe_filename(filename),
            "global_lines": strategy_set.global_lines,
            "strategies": [
                {"name": item.name, "lines": item.lines}
                for item in strategy_set.strategies
            ],
            "ports": _extract_ports(report),
            "report": report[-12000:],
        }


def _zip_parts(name: str) -> list[str]:
    normalized = name.replace("\\", "/")
    path = PurePosixPath(normalized)
    if path.is_absolute() or any(part in ("..", "") for part in path.parts):
        raise p.PresetError(f"Недопустимый путь: {name}")
    if path.parts and re.match(r"^[A-Za-z]:$", path.parts[0]):
        raise p.PresetError(
            "Путь содержит диск Windows (C:). Выберите папку, а не диск."
        )
    return list(path.parts)


def _classify_files(
    files: dict[str, bytes],
) -> tuple[dict[str, str], dict[tuple[str, str], bytes]]:
    presets: dict[str, str] = {}
    assets: dict[tuple[str, str], bytes] = {}

    for name, data in files.items():
        parts = _zip_parts(name)
        lowered = [part.lower() for part in parts]

        if "presets" in lowered:
            index = len(lowered) - 1 - lowered[::-1].index("presets")
            rel = "/".join(parts[index + 1 :])
            if rel.lower().endswith(".txt"):
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise p.PresetError(f"Пресет {rel} не в UTF-8") from exc
                # Path.read_text() нормализует CRLF->LF; исходник тоже приводим
                # к LF, иначе сравнение «изменился ли» всегда даёт True.
                presets[rel] = (
                    text.replace("\r\n", "\n").replace("\r", "\n")
                )
            continue

        for kind in p.KINDS:
            if kind in lowered:
                index = len(lowered) - 1 - lowered[::-1].index(kind)
                rel = "/".join(parts[index + 1 :])
                if rel:
                    assets[(kind, rel)] = data
                break

    return presets, assets


def _read_zip_member(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    remaining: int,
    err_msg: str,
) -> bytes:
    if info.file_size > remaining:
        raise p.PresetError(err_msg)
    chunks: list[bytes] = []
    read_total = 0
    try:
        with archive.open(info, "r") as stream:
            while True:
                to_read = min(256 * 1024, remaining - read_total + 1)
                chunk = stream.read(to_read)
                if not chunk:
                    break
                read_total += len(chunk)
                if read_total > remaining:
                    raise p.PresetError(err_msg)
                chunks.append(chunk)
    except (zipfile.BadZipFile, zlib.error, RuntimeError) as exc:
        raise p.PresetError(f"Повреждённый ZIP-архив: {exc}") from exc
    return b"".join(chunks)


def _read_zip_files(data: bytes) -> dict[str, bytes]:
    if len(data) > p.MAX_ZIP_BYTES:
        raise p.PresetError("ZIP слишком большой (максимум 100 МБ)")

    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise p.PresetError("Файл не является корректным ZIP") from exc

    files: dict[str, bytes] = {}
    total = 0
    count = 0
    with archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            count += 1
            if count > p.MAX_ZIP_FILES:
                raise p.PresetError("Слишком много файлов в ZIP")
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise p.PresetError("Симлинки в ZIP не поддерживаются")

            parts = _zip_parts(info.filename)
            payload = _read_zip_member(
                archive,
                info,
                p.MAX_ZIP_BYTES - total,
                "Распакованный ZIP слишком большой",
            )
            total += len(payload)
            files["/".join(parts)] = payload

    return files


def _read_zip(data: bytes) -> tuple[dict[str, str], dict[tuple[str, str], bytes]]:
    return _classify_files(_read_zip_files(data))


def _find_asset(
    assets: dict[tuple[str, str], bytes], kind: str, rel: str
) -> bytes | None:
    exact = assets.get((kind, rel))
    if exact is not None:
        return exact
    basename = PurePosixPath(rel).name.lower()
    matches = [
        data
        for (asset_kind, asset_rel), data in assets.items()
        if asset_kind == kind and PurePosixPath(asset_rel).name.lower() == basename
    ]
    if len(matches) == 1:
        return matches[0]
    return None


def _unique_name(name: str, used: set[str]) -> str:
    candidate = name
    if candidate not in used:
        return candidate
    counter = 2
    while True:
        suffix = f"-{counter}"
        base = name[: max(1, p.MAX_PRESET_NAME_LEN - len(suffix))]
        candidate = f"{base}{suffix}"
        if candidate not in used:
            return candidate
        counter += 1


def _preset_version(text: str) -> dict:
    """Версия пресета из его шапки: дата изменения и BuiltinVersion."""
    found: dict[str, str] = {}
    for line in text.splitlines()[:60]:
        match = re.match(
            r"^#\s*(Modified|Created|BuiltinVersion)\s*:\s*(.+?)\s*$",
            line,
            re.IGNORECASE,
        )
        if not match:
            continue
        key = match.group(1).lower()
        found.setdefault(key, match.group(2).strip())
    return {
        "modified": found.get("modified") or found.get("created") or "",
        "builtin": found.get("builtinversion") or "",
    }


def _parse_version_date(value: str) -> datetime | None:
    if not value:
        return None
    raw = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed.replace(tzinfo=None)


def _parse_version_numbers(value: str) -> tuple[int, ...] | None:
    parts = re.findall(r"\d+", value or "")
    if not parts:
        return None
    return tuple(int(part) for part in parts)


def _version_newer(incoming: dict, stored: dict) -> bool | None:
    """True — входящая версия новее, False — старее, None — сравнить нельзя."""
    if not stored:
        return None
    incoming_date = _parse_version_date(str(incoming.get("modified") or ""))
    stored_date = _parse_version_date(str(stored.get("modified") or ""))
    if incoming_date and stored_date and incoming_date != stored_date:
        return incoming_date > stored_date

    incoming_numbers = _parse_version_numbers(str(incoming.get("builtin") or ""))
    stored_numbers = _parse_version_numbers(str(stored.get("builtin") or ""))
    if (
        incoming_numbers
        and stored_numbers
        and incoming_numbers != stored_numbers
    ):
        return incoming_numbers > stored_numbers
    return None

def _rewrite_against_existing(
    text: str, assets: dict[tuple[str, str], bytes]
) -> str | None:
    """Пересобрать пресет так же, как импорт, но без записи на диск.

    Возвращает ожидаемый текст пресета или None, если ассетов не хватает и
    сравнение невозможно.
    """
    rewritten = text
    cache: dict[str, bytes | None] = {}
    for ref in asset_refs(text):
        kind, rel, raw = ref["kind"], ref["rel"], ref["raw"]
        if kind == "windivert":
            continue
        target = p.DATA_ROOT / kind / rel
        source_data = _find_asset(assets, kind, rel)

        if source_data is None:
            if not target.exists() and not ref.get("optional"):
                return None
            final = target
        elif not target.exists():
            final = target
        else:
            key = str(target)
            if key not in cache:
                try:
                    cache[key] = target.read_bytes()
                except OSError:
                    cache[key] = None
            existing = cache[key]
            if existing is not None and p._sha256(existing) == p._sha256(source_data):
                final = target
            else:
                final = p.DATA_ROOT / kind / "_presets" / p._sha256(source_data)[:16] / rel

        final_text = str(final)
        if raw != final_text:
            rewritten = _replace_ref(rewritten, raw, final_text)
    return rewritten
