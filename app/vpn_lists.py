"""Списки VPN-ядра для панели: SQLite — единственный источник истины.

В БД хранятся:
  * vpn_core_targets — learned-домены, learned-IP и hopeless (TTL-цели);
  * vpn_manual_lists — ручные domains/ips/hopeless;
  * vpn_core_runtime — служебное состояние vpn-core (offset событий, L4 и т.п.).

Файлы в /var/lib/smart-dpi-vpn/vpn (manual-domains.txt, manual-ips.txt,
manual-hopeless.txt) — только материализованные копии для host-скриптов.
state.json.lock остаётся общим flock-файлом панели и vpn-core.
"""
from __future__ import annotations

import contextlib
import ipaddress
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from app import db, hostfs, storage

DOMAIN_TTL = 21600
IP_TTL = 3600
HOPELESS_TTL = 86400
LISTS = ("learned", "learned_ips", "hopeless")
_LIST_KIND = {
    "learned": "learned_domain",
    "learned_ips": "learned_ip",
    "hopeless": "hopeless",
}
_MANUAL_NAMES = ("domains", "ips", "hopeless")
MAX_MANUAL_HOPELESS_BYTES = 16384
_LOCK = threading.Lock()
_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)([a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?\.)*"
    r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?$"
)


def _prefix() -> Path:
    return storage.host_prefix("VPN_LISTS_PREFIX")


def _vpn_dir() -> Path:
    return _prefix() / "var/lib/smart-dpi-vpn/vpn"


def _state_lock_path() -> Path:
    # Историческое имя файла: смонтировано rw в контейнер панели.
    return _vpn_dir() / "state.json.lock"


def _manual_paths() -> dict[str, Path]:
    d = _vpn_dir()
    return {
        "domains": d / "manual-domains.txt",
        "ips": d / "manual-ips.txt",
        "hopeless": d / "manual-hopeless.txt",
    }


def _db_path() -> Path:
    return storage.db_path(
        prefix_env="VPN_LISTS_PREFIX",
        explicit_env="VPN_LISTS_DB_PATH",
    )


def _db_connect() -> sqlite3.Connection:
    try:
        return storage.connect(
            _db_path(),
            tables=(
                "app_state",
                "vpn_manual_lists",
                "vpn_core_targets",
                "vpn_core_runtime",
            ),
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


def _put_list_row(conn: sqlite3.Connection, name: str, content: str) -> None:
    conn.execute(
        "INSERT INTO vpn_manual_lists(name, content, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(name) DO UPDATE SET content = excluded.content, "
        "updated_at = excluded.updated_at",
        (name, content, storage.now_iso()),
    )


def _read_list_rows(conn: sqlite3.Connection) -> dict[str, str]:
    rows = {
        str(row["name"]): str(row["content"])
        for row in conn.execute("SELECT name, content FROM vpn_manual_lists")
    }
    return {name: rows.get(name, "") for name in _MANUAL_NAMES}


def _write_atomic(path: Path, text: str) -> None:
    # 0600: history of manual targets; local host users have no need to read it.
    hostfs.write_file(path, text, mode=0o600)


def _write_manual_files(rows: dict[str, str]) -> None:
    paths = _manual_paths()
    for name in _MANUAL_NAMES:
        _write_atomic(paths[name], rows.get(name, ""))


def materialize() -> dict:
    """Записать materialized manual-* файлы из SQLite для host-скриптов."""
    with _LOCK, _state_flock():
        conn = _db_connect()
        try:
            rows = _read_list_rows(conn)
        finally:
            conn.close()
        _write_manual_files(rows)
    return {
        "manual_domains": _parse_lines(rows["domains"]),
        "manual_ips": _parse_lines(rows["ips"]),
        "manual_hopeless": _parse_lines(rows["hopeless"]),
    }


@contextlib.contextmanager
def _state_flock(timeout: float = 60.0) -> Iterator[None]:
    """Тот же замок state.json.lock, что берёт vpn-core (см. state_lock там).

    Нужен, чтобы read-modify-write панели не потерялся, пока таймер ядра
    выполняет свой цикл (и наоборот). На Windows (dev-тесты) — no-op.
    """
    fcntl: Any = None
    try:
        import fcntl as _fcntl
        fcntl = _fcntl
    except ImportError:  # pragma: no cover - Windows dev
        pass
    if fcntl is None:
        yield
        return
    path = _state_lock_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(path, "a+", encoding="utf-8")
    except OSError:
        yield
        return
    with handle:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"state.json занят другим процессом (> {timeout:g} с)") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def load_lists(now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    conn = _db_connect()
    try:
        rows = _read_list_rows(conn)
        targets = conn.execute(
            "SELECT kind, value, ts, expires_at FROM vpn_core_targets"
        ).fetchall()
    finally:
        conn.close()
    learned: list[dict[str, Any]] = []
    learned_ips: list[dict[str, Any]] = []
    hopeless: list[dict[str, Any]] = []
    for row in targets:
        kind = str(row["kind"])
        value = str(row["value"])
        if kind == "learned_domain":
            ts = int(row["ts"] or 0)
            age = max(0, int(now - ts)) if ts else 0
            learned.append({
                "value": value,
                "age_sec": age,
                "ttl_sec": DOMAIN_TTL,
                "expires_in": max(0, DOMAIN_TTL - age),
            })
        elif kind == "learned_ip":
            ts = int(row["ts"] or 0)
            age = max(0, int(now - ts)) if ts else 0
            learned_ips.append({
                "value": value,
                "age_sec": age,
                "ttl_sec": IP_TTL,
                "expires_in": max(0, IP_TTL - age),
            })
        elif kind == "hopeless":
            hopeless.append({
                "value": value,
                "expires_in": max(0, int(row["expires_at"] or 0) - int(now)),
            })
    learned.sort(key=lambda item: item["value"])
    learned_ips.sort(key=lambda item: item["value"])
    hopeless.sort(key=lambda item: item["value"])
    manual_domains = _parse_lines(rows["domains"])
    manual_ips = _parse_lines(rows["ips"])
    manual_hopeless = _parse_lines(rows["hopeless"])
    return {
        "learned": learned,
        "learned_ips": learned_ips,
        "hopeless": hopeless,
        "manual_domains": manual_domains,
        "manual_ips": manual_ips,
        "manual_hopeless": manual_hopeless,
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


def load_manual_hopeless() -> dict:
    conn = _db_connect()
    try:
        text = _read_list_rows(conn)["hopeless"]
    finally:
        conn.close()
    return {"text": text, "checked_at": int(time.time())}


def remove_entry(list_name: str, value: str) -> dict:
    if list_name not in LISTS:
        raise ValueError(f"неизвестный список: {list_name!r}")
    value = (value or "").strip()
    if not value:
        raise ValueError("пустое значение")
    kind = _LIST_KIND[list_name]
    with _LOCK, _state_flock():
        conn = _db_connect()
        try:
            with db.transaction(conn):
                cur = conn.execute(
                    "DELETE FROM vpn_core_targets WHERE kind = ? AND value = ?",
                    (kind, value),
                )
                removed = cur.rowcount > 0
        finally:
            conn.close()
    return {"removed": removed, "list": list_name, "value": value}


def clear_list(list_name: str) -> dict:
    if list_name not in LISTS:
        raise ValueError(f"неизвестный список: {list_name!r}")
    kind = _LIST_KIND[list_name]
    with _LOCK, _state_flock():
        conn = _db_connect()
        try:
            with db.transaction(conn):
                cur = conn.execute(
                    "DELETE FROM vpn_core_targets WHERE kind = ?", (kind,)
                )
                cleared = cur.rowcount
        finally:
            conn.close()
    return {"cleared": cleared, "list": list_name}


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
            with db.transaction(conn):
                _put_list_row(conn, "domains", domains_content)
                _put_list_row(conn, "ips", ips_content)
            rows = _read_list_rows(conn)
        finally:
            conn.close()
        _write_manual_files(rows)
    return {"manual_domains": domains, "manual_ips": ips}


def save_manual_hopeless(text: str) -> dict:
    """Сохранить ручной список «не проверять» в SQLite и materialized файл."""
    if not isinstance(text, str):
        raise ValueError("ожидался текст списка безнадёжных")
    raw = text.replace("\r\n", "\n").replace("\r", "\n")
    if len(raw.encode("utf-8", errors="replace")) > MAX_MANUAL_HOPELESS_BYTES:
        raise ValueError(
            f"слишком длинный список безнадёжных: > {MAX_MANUAL_HOPELESS_BYTES} байт"
        )
    domains: list[str] = []
    for number, line in enumerate(raw.splitlines(), 1):
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        if not _valid_domain(value):
            raise ValueError(f"Строка {number}: некорректный домен {value!r}")
        domains.append(value)
    with _LOCK, _state_flock():
        conn = _db_connect()
        try:
            with db.transaction(conn):
                _put_list_row(conn, "hopeless", raw)
            rows = _read_list_rows(conn)
        finally:
            conn.close()
        _write_manual_files(rows)
    return {
        "ok": True,
        "message": "список безнадёжных обновлён",
        "manual_hopeless": domains,
        "text": raw,
    }


def apply_core(run_host: Any) -> dict:
    """Перегенерировать domains.txt/hopeless.txt и nft-сеты на хосте."""
    try:
        proc = run_host("/usr/bin/python3", ["/usr/local/sbin/vpn-core.py"], timeout=40)
        return {"ok": proc.returncode == 0,
                "detail": ((proc.stderr or "") + (proc.stdout or "")).strip()[-300:]}
    except Exception as exc:  # noqa: BLE001 - best-effort, таймер ядра всё равно подхватит
        return {"ok": False, "detail": str(exc)}
