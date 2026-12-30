"""Пресеты zapret2: файловый слой, наборы, чтение/запись и реэкспорт подмодулей."""

# ruff: noqa: F401
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from app.fsutil import atomic_write_bytes
from app.presets_assets import (
    _classify_files,
    _count_strategies,
    _extract_ports,
    _find_asset,
    _parse_version_date,
    _parse_version_numbers,
    _preset_version,
    _read_zip,
    _read_zip_files,
    _read_zip_member,
    _replace_ref,
    _rewrite_against_existing,
    _safe_asset_target,
    _safe_filename,
    _split_ref,
    _unique_name,
    _version_newer,
    _zip_parts,
    asset_details,
    asset_refs,
    check_assets,
    convert_preset,
)
from app.presets_common import LOCAL_SET, PresetError, PresetNotFound
from app.presets_remote import (
    REMOTE_SOURCES,
    _download_remote_zip,
    _extract_source_files,
    _notify,
    check_remote_presets,
    list_remote_sources,
    sync_remote_presets,
)
from app.presets_transfer import _import_one, import_tree, import_zip

BASE_DIR = Path(__file__).resolve().parent.parent
CONVERTER = (
    BASE_DIR
    / "tools"
    / "zapret-preset-import"
    / "tools"
    / "winws2-to-nfqws2.sh"
)
DATA_ROOT = Path(os.getenv("ZAPRET_DATA_ROOT", "/var/lib/zapret2"))
PRESETS_DIR = DATA_ROOT / "presets"
MANAGED_DIR = DATA_ROOT / "managed"
STATE_FILE = MANAGED_DIR / "state.json"
TRASH_DIR = MANAGED_DIR / "trash"

MAX_PRESET_BYTES = 2_000_000
MAX_ZIP_BYTES = 100 * 1024 * 1024
MAX_ZIP_FILES = 10_000
MAX_PRESET_NAME_LEN = 120
RESERVED_NAMES = frozenset({"sources"})
KINDS = ("lua", "bin", "lists")

_PORT_RE = re.compile(
    r"^#\s*NFQWS2_PORTS_(TCP|UDP)=(\S+)\s*$", re.MULTILINE
)
_REF_PATTERNS = [
    (re.compile(r'--lua-init=@(?:"([^"]+)"|(\S+))'), "lua"),
    (re.compile(r'--blob=[^:\s]+:@(?:"([^"]+)"|(\S+))'), "bin"),
    (re.compile(r'--wf-raw-part=@(?:"([^"]+)"|(\S+))'), "windivert"),
]
_LIST_OPT_RE = re.compile(
    r"(--(?:hostlist|hostlist-exclude|hostlist-auto|ipset|ipset-exclude))="
    r'(?:"([^"]+)"|([^\s"]+))'
)
_NAME_RE = re.compile(rf"^[^\x00/\\]{{1,{MAX_PRESET_NAME_LEN}}}$")
_SET_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")

SET_TITLES: dict[str, str] = {
    LOCAL_SET: "Локальные",
    "zapretgui": "Zapret2 GUI",
    "magisk-zapret2": "Magisk Zapret2",
    "zui": "ZUI",
    "zapret2-youtube-discord": "YouTube & Discord",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    try:
        atomic_write_bytes(path, data)
    except OSError as exc:
        raise PresetError(f"Не удалось записать {path}: {exc}") from exc


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))


def _atomic_write_json(path: Path, data: dict) -> None:
    _atomic_write_text(
        path, json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    )


def _safe_name(name: str) -> str:
    value = (name or "").strip()
    if not value or not _NAME_RE.match(value) or value in (".", ".."):
        raise PresetError(f"Некорректное имя пресета: {name!r}")
    if value.lower() in RESERVED_NAMES:
        raise PresetError(
            f"Имя «{value}» зарезервировано API; выберите другое"
        )
    return value


def normalize_set(set_id: str | None) -> str:
    value = (set_id or "").strip().lower()
    if not value:
        return LOCAL_SET
    if not _SET_RE.match(value):
        raise PresetError(f"Некорректный набор пресетов: {set_id!r}")
    return value


def set_title(set_id: str) -> str:
    return SET_TITLES.get(set_id, set_id)


def _split_preset_ref(name: str, set_id: str | None = None) -> tuple[str, str]:
    """Разобрать ссылку на пресет: `набор/имя` или просто `имя`."""
    if set_id is not None:
        return normalize_set(set_id), str(name or "").strip()
    text = str(name or "").strip()
    if "/" in text:
        prefix, rest = text.split("/", 1)
        if _SET_RE.match(prefix):
            return prefix, rest
    return LOCAL_SET, text


def set_path(set_id: str) -> Path:
    return PRESETS_DIR / normalize_set(set_id)


def preset_path(name: str, set_id: str | None = None) -> Path:
    target_set, target_name = _split_preset_ref(name, set_id)
    safe = _safe_name(target_name)
    directory = set_path(target_set)
    path = directory / f"{safe}.txt"
    try:
        if path.resolve().parent != directory.resolve():
            raise PresetError("Путь пресета выходит за пределы набора")
    except (OSError, RuntimeError) as exc:
        raise PresetError(f"Не удалось проверить путь пресета: {exc}") from exc
    if not path.exists():
        # На Linux «Foo.TXT» и «foo.txt» — разные файлы; ищем без учёта регистра.
        try:
            matches = [
                item
                for item in directory.iterdir()
                if item.is_file() and item.name.lower() == path.name.lower()
            ]
        except OSError:
            matches = []
        if len(matches) == 1:
            return matches[0]
    return path


def meta_path(name: str, set_id: str | None = None) -> Path:
    target_set, target_name = _split_preset_ref(name, set_id)
    return set_path(target_set) / f"{_safe_name(target_name)}.json"


def _read_meta(name: str, set_id: str | None = None) -> dict:
    try:
        return json.loads(meta_path(name, set_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_meta(name: str, data: dict, set_id: str | None = None) -> None:
    try:
        _atomic_write_json(meta_path(name, set_id), data)
    except PresetError:
        pass


def _legacy_meta(name: str) -> dict:
    try:
        return json.loads(
            (PRESETS_DIR / f"{name}.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return {}


def _infer_set(meta: dict) -> str:
    """Определить набор по мета: origin, иначе единственный известный источник."""
    origin = str(meta.get("origin") or "").strip()
    if origin and _SET_RE.match(origin):
        return origin
    hashes = meta.get("source_hashes") or {}
    if isinstance(hashes, dict):
        keys = {
            key
            for key in hashes
            if isinstance(key, str) and _SET_RE.match(key)
        }
        if len(keys) == 1:
            return keys.pop()
    return LOCAL_SET


def _reassign_legacy_sets() -> None:
    """Перенести пресеты без origin из «Локальных» в набор по source_hashes."""
    local_dir = set_path(LOCAL_SET)
    if not local_dir.is_dir():
        return
    active = _read_state_active()
    new_active = active
    for meta_file in sorted(local_dir.glob("*.json")):
        name = meta_file.stem
        try:
            _safe_name(name)
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError, PresetError):
            continue
        if str(meta.get("origin") or "").strip():
            continue
        target_set = _infer_set(meta)
        if target_set == LOCAL_SET:
            continue
        source_txt = local_dir / f"{name}.txt"
        if not source_txt.exists():
            continue
        target_dir = set_path(target_set)
        if (target_dir / source_txt.name).exists():
            continue
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            os.replace(source_txt, target_dir / source_txt.name)
            os.replace(meta_file, target_dir / meta_file.name)
        except OSError:
            continue
        meta["origin"] = target_set
        meta["set"] = target_set
        _write_meta(name, meta, target_set)
        if active == f"{LOCAL_SET}/{name}":
            new_active = f"{target_set}/{name}"
    if new_active != active and new_active:
        _set_state_active(new_active)


def ensure_layout() -> None:
    """Разложить старые плоские пресеты по наборам (идемпотентно)."""
    if not PRESETS_DIR.is_dir():
        return
    try:
        entries = [e for e in os.scandir(PRESETS_DIR) if e.is_file()]
    except OSError:
        return
    if entries:
        _migrate_flat_files(entries)
    key = str(PRESETS_DIR)
    if key not in _LAYOUT_READY:
        _reassign_legacy_sets()
        _LAYOUT_READY.add(key)


def _migrate_flat_files(entries: list[os.DirEntry[str]]) -> None:
    moved: dict[str, str] = {}
    for entry in entries:
        if not entry.name.lower().endswith(".txt"):
            continue
        name = entry.name[:-4]
        try:
            _safe_name(name)
        except PresetError:
            continue
        target_set = _infer_set(_legacy_meta(name))
        directory = set_path(target_set)
        try:
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / entry.name
            if not target.exists():
                os.replace(entry.path, target)
            else:
                Path(entry.path).unlink(missing_ok=True)
            meta_src = PRESETS_DIR / f"{name}.json"
            meta_dst = directory / f"{name}.json"
            if meta_src.exists() and not meta_dst.exists():
                os.replace(meta_src, meta_dst)
            moved[name] = target_set
        except OSError:
            continue

    for entry in entries:
        if not entry.name.lower().endswith(".json"):
            continue
        name = entry.name[:-5]
        try:
            _safe_name(name)
        except PresetError:
            continue
        mapped_set = moved.get(name)
        if mapped_set is None:
            mapped_set = _infer_set(_legacy_meta(name))
        directory = set_path(mapped_set)
        target = directory / entry.name
        try:
            if not target.exists():
                os.replace(entry.path, target)
            else:
                Path(entry.path).unlink(missing_ok=True)
        except OSError:
            continue

    active = _read_state_active()
    if active and "/" not in active:
        _set_state_active(f"{moved.get(active, LOCAL_SET)}/{active}")


def list_sets() -> list[dict]:
    ensure_layout()
    counts: dict[str, int] = {}
    if PRESETS_DIR.is_dir():
        try:
            with os.scandir(PRESETS_DIR) as iterator:
                for entry in iterator:
                    if not entry.is_dir() or not _SET_RE.match(entry.name):
                        continue
                    try:
                        with os.scandir(entry.path) as files:
                            counts[entry.name] = sum(
                                1
                                for item in files
                                if item.name.lower().endswith(".txt")
                            )
                    except OSError:
                        counts[entry.name] = 0
        except OSError:
            pass

    order = [LOCAL_SET, *(sid for sid in REMOTE_SOURCES if sid != LOCAL_SET)]
    order.extend(sorted(sid for sid in counts if sid not in order))
    return [
        {
            "id": sid,
            "title": set_title(sid),
            "count": counts.get(sid, 0),
        }
        for sid in order
    ]


def _read_state_active() -> str | None:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8")).get("active")
    except (OSError, ValueError):
        return None


def _set_state_active(preset_id: str) -> None:
    MANAGED_DIR.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(
        STATE_FILE, {"active": preset_id, "updated_at": _now()}
    )


def get_active() -> str | None:
    value = _read_state_active()
    if not value:
        return None
    if "/" in value:
        prefix, name = value.split("/", 1)
        if _SET_RE.match(prefix):
            return f"{prefix}/{name}"
    for set_id in [s["id"] for s in list_sets()]:
        if preset_path(value, set_id).exists():
            return f"{set_id}/{value}"
    return f"{LOCAL_SET}/{value}"


def set_active(name: str, set_id: str | None = None) -> None:
    target_set, target_name = _split_preset_ref(name, set_id)
    _set_state_active(f"{target_set}/{_safe_name(target_name)}")


def clear_active() -> None:
    try:
        STATE_FILE.unlink()
    except OSError:
        pass


_PRESET_LIST_LOCK = threading.Lock()
_LAYOUT_READY: set[str] = set()
_PRESET_LIST_CACHE: dict[
    str,
    tuple[
        tuple[int, int, int],
        tuple[tuple[tuple[str, str, str], ...], int, str | None],
    ],
] = {}


def list_presets(set_id: str | None = None) -> list[dict]:
    ensure_layout()
    active = get_active()
    items: list[dict] = []
    sets = list_sets()
    if set_id is not None:
        target_set = normalize_set(set_id)
        sets = [item for item in sets if item["id"] == target_set]
    if not PRESETS_DIR.exists():
        return items

    exists_cache: dict[tuple[str, str, str], bool] = {}
    seen_paths: set[str] = set()

    for current in sets:
        directory = set_path(current["id"])
        if not directory.is_dir():
            continue
        try:
            entries = list(os.scandir(directory))
        except OSError:
            continue

        txt_entries: list[os.DirEntry[str]] = []
        json_mtimes: dict[str, int] = {}
        for entry in entries:
            low = entry.name.lower()
            if not entry.is_file():
                continue
            if low.endswith(".txt"):
                txt_entries.append(entry)
            elif low.endswith(".json"):
                try:
                    json_mtimes[entry.name[:-5]] = entry.stat().st_mtime_ns
                except OSError:
                    pass

        txt_entries.sort(key=lambda e: e.name.lower())
        for entry in txt_entries:
            seen_paths.add(entry.path)
            name = entry.name[:-4]
            try:
                stat = entry.stat()
                key = (
                    stat.st_mtime_ns,
                    stat.st_size,
                    json_mtimes.get(name, 0),
                )
                with _PRESET_LIST_LOCK:
                    cached = _PRESET_LIST_CACHE.get(entry.path)
                if cached and cached[0] == key:
                    req_assets, strategies, imported_at = cached[1]
                else:
                    text = Path(entry.path).read_text(encoding="utf-8")
                    refs = asset_refs(text)
                    req_assets = tuple(
                        (ref["kind"], ref["rel"], ref["raw"])
                        for ref in refs
                        if ref["kind"] != "windivert"
                        and not ref.get("optional")
                    )
                    strategies = _count_strategies(text)
                    imported_at = _read_meta(name, current["id"]).get(
                        "imported_at"
                    )
                    with _PRESET_LIST_LOCK:
                        _PRESET_LIST_CACHE[entry.path] = (
                            key,
                            (req_assets, strategies, imported_at),
                        )

                missing: list[str] = []
                for kind, rel, raw in req_assets:
                    akey = (kind, rel, raw)
                    ok = exists_cache.get(akey)
                    if ok is None:
                        try:
                            target = _safe_asset_target(kind, rel)
                            ok = target.exists()
                        except PresetError:
                            ok = False
                        if not ok:
                            raw_path = Path(raw)
                            ok = (
                                raw_path.is_absolute()
                                and ".." not in raw_path.parts
                                and raw_path.exists()
                            )
                        exists_cache[akey] = ok
                    if not ok:
                        missing.append(f"{kind}/{rel}")

                preset_id = f"{current['id']}/{name}"
                items.append(
                    {
                        "id": preset_id,
                        "set": current["id"],
                        "set_title": set_title(current["id"]),
                        "name": name,
                        "file": entry.name,
                        "strategies": strategies,
                        "assets_ok": not missing,
                        "missing": missing,
                        "mtime": datetime.fromtimestamp(
                            stat.st_mtime
                        ).isoformat(timespec="seconds"),
                        "size": stat.st_size,
                        "active": preset_id == active,
                        "imported_at": imported_at,
                    }
                )
            except (OSError, UnicodeDecodeError):
                continue

    with _PRESET_LIST_LOCK:
        stale = [k for k in _PRESET_LIST_CACHE if k not in seen_paths]
        for k in stale:
            _PRESET_LIST_CACHE.pop(k, None)
    return items


def read_preset(name: str, set_id: str | None = None) -> dict:
    target_set, target_name = _split_preset_ref(name, set_id)
    path = preset_path(target_name, target_set)
    try:
        text = path.read_text(encoding="utf-8")
        stat = path.stat()
    except FileNotFoundError as exc:
        raise PresetNotFound(f"Пресет не найден: {name}") from exc
    return {
        "id": f"{target_set}/{target_name}",
        "set": target_set,
        "set_title": set_title(target_set),
        "name": _safe_name(target_name),
        "content": text,
        "strategies": _count_strategies(text),
        "assets": asset_details(text),
        "missing": check_assets(text),
        "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(
            timespec="seconds"
        ),
        "size": stat.st_size,
        "active": get_active() == f"{target_set}/{target_name}",
        "meta": _read_meta(target_name, target_set),
    }


def save_preset(name: str, content: str, set_id: str | None = None) -> dict:
    if "\x00" in content:
        raise PresetError("Пресет содержит нулевые байты")
    data = content.encode("utf-8")
    if len(data) > MAX_PRESET_BYTES:
        raise PresetError("Пресет слишком большой")
    if not content.strip():
        raise PresetError("Пресет пуст")
    target_set, target_name = _split_preset_ref(name, set_id)
    path = preset_path(target_name, target_set)
    _atomic_write_text(path, content)
    meta = _read_meta(target_name, target_set)
    meta.update({"updated_at": _now()})
    _write_meta(target_name, meta, target_set)
    return read_preset(target_name, target_set)


def delete_preset(name: str, set_id: str | None = None) -> None:
    target_set, target_name = _split_preset_ref(name, set_id)
    path = preset_path(target_name, target_set)
    if not path.exists():
        raise PresetNotFound(f"Пресет не найден: {name}")

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    TRASH_DIR.mkdir(parents=True, exist_ok=True)
    target = TRASH_DIR / f"{stamp}-{target_set}@{path.name}"
    counter = 1
    while target.exists():
        target = TRASH_DIR / f"{stamp}-{counter}-{target_set}@{path.name}"
        counter += 1
    _atomic_write_bytes(target, path.read_bytes())
    path.unlink()

    meta = meta_path(target_name, target_set)
    if meta.exists():
        try:
            meta_target = TRASH_DIR / f"{stamp}-{target_set}@{meta.name}"
            _atomic_write_bytes(meta_target, meta.read_bytes())
            meta.unlink()
        except OSError:
            pass
    if get_active() == f"{target_set}/{target_name}":
        clear_active()


def copy_preset(
    name: str, new_name: str, set_id: str | None = None
) -> dict:
    target_set, target_name = _split_preset_ref(name, set_id)
    source = preset_path(target_name, target_set)
    if not source.exists():
        raise PresetNotFound(f"Пресет не найден: {name}")
    target = preset_path(new_name, target_set)
    if target.exists():
        raise PresetError(f"Пресет уже существует: {new_name}")
    text = source.read_text(encoding="utf-8")
    _atomic_write_text(target, text)
    meta = _read_meta(target_name, target_set)
    meta.update(
        {
            "copied_from": f"{target_set}/{target_name}",
            "imported_at": _now(),
        }
    )
    _write_meta(new_name, meta, target_set)
    return read_preset(new_name, target_set)
