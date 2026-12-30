"""Списки VPN-ядра для панели: чтение/удаление/ручные цели.

Ручные списки хранятся в SQLite (vpn_manual_lists) и материализуются в
/var/lib/amnezia/vpn/manual-domains.txt и manual-ips.txt для vpn-core/retry-relay.
Runtime-состояние по-прежнему в /var/lib/amnezia/vpn/state.json:
  /var/lib/amnezia/vpn/state.json          — learned / learned_ips / hopeless
  /var/lib/amnezia/vpn/manual-domains.txt  — материализованные ручные домены
  /var/lib/amnezia/vpn/manual-ips.txt      — материализованные ручные IP
  /etc/amnezia/hopeless.txt                — ручной список «не проверять»
"""
from __future__ import annotations

import contextlib
import ipaddress
import json
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from app import storage
from app.fsutil import atomic_write_bytes

DOMAIN_TTL = 21600
IP_TTL = 3600
HOPELESS_TTL = 86400
LISTS = ("learned", "learned_ips", "hopeless")
_LOCK = threading.Lock()
_DOMAIN_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?\.)*[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?$")


def _prefix() -> Path:
    return storage.host_prefix("VPN_LISTS_PREFIX")


def _vpn_dir() -> Path:
    return _prefix() / "var/lib/amnezia/vpn"


_MIGRATION_KEY = "vpn_manual_lists_db_v1"


def _state_path() -> Path:
    return _vpn_dir() / "state.json"


def _manual_domains_path() -> Path:
    return _vpn_dir() / "manual-domains.txt"


def _manual_ips_path() -> Path:
    return _vpn_dir() / "manual-ips.txt"


def _manual_hopeless_path() -> Path:
    return _prefix() / "etc/amnezia/hopeless.txt"


def _db_path() -> Path:
    return storage.db_path(
        prefix_env="VPN_LISTS_PREFIX",
        explicit_env="VPN_LISTS_DB_PATH",
    )


def _db_connect() -> sqlite3.Connection:
    try:
        return storage.connect(
            _db_path(), tables=("app_state", "vpn_manual_lists")
        )
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        raise RuntimeError(f"не удалось открыть БД ручных списков VPN: {exc}") from exc


def _parse_lines(text: str) -> list[str]:
    out: list[str] = []
    for line in text.splitlines():
        value = line.split("#", 1)[0].strip()
        if value:
            out.append(value)
    return out


def _read_lines(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return _parse_lines(text)


def _read_file_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _put_list_row(conn: sqlite3.Connection, name: str, content: str) -> None:
    conn.execute(
        "INSERT INTO vpn_manual_lists(name, content, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(name) DO UPDATE SET content = excluded.content, "
        "updated_at = excluded.updated_at",
        (name, content, storage.now_iso()),
    )


def _ensure_legacy_import(conn: sqlite3.Connection, *,
                          import_legacy: bool = True) -> None:
    if storage.get_state(conn, _MIGRATION_KEY) is not None:
        return
    if import_legacy:
        _put_list_row(conn, "domains", _read_file_text(_manual_domains_path()))
        _put_list_row(conn, "ips", _read_file_text(_manual_ips_path()))
    storage.set_state(conn, _MIGRATION_KEY, "1")


def _read_list_rows(conn: sqlite3.Connection) -> dict[str, str]:
    rows = {
        str(row["name"]): str(row["content"])
        for row in conn.execute("SELECT name, content FROM vpn_manual_lists")
    }
    return {"domains": rows.get("domains", ""), "ips": rows.get("ips", "")}


def _load_manual_db() -> tuple[list[str], list[str]]:
    conn = _db_connect()
    try:
        _ensure_legacy_import(conn)
        rows = _read_list_rows(conn)
    finally:
        conn.close()
    return _parse_lines(rows["domains"]), _parse_lines(rows["ips"])


def _write_manual_files(domains_content: str, ips_content: str) -> None:
    _write_atomic(_manual_domains_path(), domains_content)
    _write_atomic(_manual_ips_path(), ips_content)


def materialize() -> dict:
    """Записать manual-domains.txt/manual-ips.txt из SQLite для host-скриптов."""
    with _LOCK, _state_flock():
        conn = _db_connect()
        try:
            _ensure_legacy_import(conn)
            rows = _read_list_rows(conn)
        finally:
            conn.close()
        _write_manual_files(rows["domains"], rows["ips"])
    return {
        "manual_domains": _parse_lines(rows["domains"]),
        "manual_ips": _parse_lines(rows["ips"]),
    }


def _write_atomic(path: Path, text: str) -> None:
    # 0600: state.json/manual-* содержат историю обращений пользователей,
    # локальным пользователям хоста читать её незачем.
    atomic_write_bytes(path, text.encode("utf-8"), mode=0o600)


def _read_state() -> dict:
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    for key in LISTS:
        if not isinstance(data.get(key), dict):
            data[key] = {}
    return data


def _write_state(data: dict) -> None:
    _write_atomic(_state_path(), json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n")


@contextlib.contextmanager
def _state_flock(timeout: float = 60.0) -> Iterator[None]:
    """Тот же замок state.json.lock, что берёт vpn-core (см. state_lock там).

    Нужен, чтобы read-modify-write панели не потерялся, пока таймер ядра
    выполняет свой цикл (и наоборот). На Windows (dev-тесты) — no-op."""
    try:
        import fcntl
    except ImportError:  # pragma: no cover - Windows dev
        yield
        return
    path = _state_path().with_name(_state_path().name + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+", encoding="utf-8") as handle:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"state.json занят другим процессом (> {timeout:g} с)"
                    ) from None
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def load_lists(now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    state = _read_state()
    learned = []
    for value, entry in sorted(state["learned"].items()):
        ts = int((entry or {}).get("ts") or 0)
        age = max(0, int(now - ts)) if ts else 0
        learned.append({"value": value, "age_sec": age,
                        "ttl_sec": DOMAIN_TTL, "expires_in": max(0, DOMAIN_TTL - age)})
    learned_ips = []
    for value, entry in sorted(state["learned_ips"].items()):
        ts = int((entry or {}).get("ts") or 0)
        age = max(0, int(now - ts)) if ts else 0
        learned_ips.append({"value": value, "age_sec": age,
                            "ttl_sec": IP_TTL, "expires_in": max(0, IP_TTL - age)})
    hopeless = []
    for value, expires in sorted(state["hopeless"].items()):
        try:
            exp = int(expires)
        except (TypeError, ValueError):
            exp = 0
        hopeless.append({"value": value, "expires_in": max(0, exp - int(now))})
    try:
        manual_domains, manual_ips = _load_manual_db()
    except (OSError, sqlite3.Error, RuntimeError):
        manual_domains = _read_lines(_manual_domains_path())
        manual_ips = _read_lines(_manual_ips_path())
    return {
        "learned": learned,
        "learned_ips": learned_ips,
        "hopeless": hopeless,
        "manual_domains": manual_domains,
        "manual_ips": manual_ips,
        "manual_hopeless": _read_lines(_manual_hopeless_path()),
        "counts": {
            "learned": len(learned),
            "learned_ips": len(learned_ips),
            "hopeless": len(hopeless),
            "manual_domains": len(manual_domains),
            "manual_ips": len(manual_ips),
        },
        "ttl": {"domain": DOMAIN_TTL, "ip": IP_TTL, "hopeless": HOPELESS_TTL},
        "checked_at": int(now),
    }


def remove_entry(list_name: str, value: str) -> dict:
    if list_name not in LISTS:
        raise ValueError(f"неизвестный список: {list_name!r}")
    value = (value or "").strip()
    if not value:
        raise ValueError("пустое значение")
    with _LOCK, _state_flock():
        state = _read_state()
        removed = state[list_name].pop(value, None) is not None
        if removed:
            _write_state(state)
    return {"removed": removed, "list": list_name, "value": value}


def clear_list(list_name: str) -> dict:
    if list_name not in LISTS:
        raise ValueError(f"неизвестный список: {list_name!r}")
    with _LOCK, _state_flock():
        state = _read_state()
        count = len(state[list_name])
        state[list_name] = {}
        _write_state(state)
    return {"cleared": count, "list": list_name}


def _valid_domain(value: str) -> bool:
    return bool(_DOMAIN_RE.match(value.lower()))


def _valid_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def save_manual(domains_text: str, ips_text: str) -> dict:
    domains: list[str] = []
    for raw in (domains_text or "").splitlines():
        value = raw.split("#", 1)[0].strip().strip(".").lower()
        if not value:
            continue
        if not _valid_domain(value):
            raise ValueError(f"некорректный домен: {raw.strip()!r}")
        if value not in domains:
            domains.append(value)
    ips: list[str] = []
    for raw in (ips_text or "").splitlines():
        value = raw.split("#", 1)[0].strip()
        if not value:
            continue
        if not _valid_ip(value):
            raise ValueError(f"некорректный IP: {raw.strip()!r}")
        if value not in ips:
            ips.append(value)
    if len(domains) > 200 or len(ips) > 200:
        raise ValueError("слишком много ручных записей (максимум 200 + 200)")
    domains_content = "".join(d + "\n" for d in domains)
    ips_content = "".join(i + "\n" for i in ips)
    with _LOCK, _state_flock():
        conn = _db_connect()
        try:
            _ensure_legacy_import(conn, import_legacy=False)
            conn.execute("BEGIN IMMEDIATE")
            try:
                _put_list_row(conn, "domains", domains_content)
                _put_list_row(conn, "ips", ips_content)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        except sqlite3.Error as exc:
            raise RuntimeError(f"не удалось сохранить ручные списки VPN: {exc}") from exc
        finally:
            conn.close()
        _write_manual_files(domains_content, ips_content)
    return {"manual_domains": domains, "manual_ips": ips}


def apply_core(run_host: Any) -> dict:
    """Перегенерировать domains.txt/hopeless.txt и nft-сеты на хосте."""
    try:
        proc = run_host("/usr/bin/python3", ["/usr/local/sbin/vpn-core.py"], timeout=40)
        return {"ok": proc.returncode == 0,
                "detail": ((proc.stderr or "") + (proc.stdout or "")).strip()[-300:]}
    except Exception as exc:  # noqa: BLE001 - best-effort; таймер ядра всё равно подхватит
        return {"ok": False, "detail": str(exc)}
