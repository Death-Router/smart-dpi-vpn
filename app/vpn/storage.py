"""SQLite-хранилище VPN-реестра, legacy-импорт и materialization файлов."""
from __future__ import annotations

import hashlib
import json
import os
import posixpath
import sqlite3
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from app import storage
from app.fsutil import atomic_write_bytes
from app.vpn.common import _FILE_SUB_DIR, _LOCK, MISSING_RETENTION_DAYS


def _prefix() -> Path:
    return storage.host_prefix("VPN_REGISTRY_PREFIX")


_HOST_VPN_DIR = "/var/lib/amnezia/vpn"
_NIGHTLY_STATE_KEY = "vpn_nightly_state"
_MIGRATION_STATE_KEY = "vpn_legacy_registry_migration"
_CONTENTS_STATE_KEY = "vpn_legacy_source_contents_imported"


def _db_path() -> Path:
    return storage.db_path(
        prefix_env="VPN_REGISTRY_PREFIX",
        explicit_env="VPN_REGISTRY_DB_PATH",
    )


def _db_now() -> str:
    return storage.now_iso()


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _db_connect() -> sqlite3.Connection:
    try:
        return storage.connect(
            _db_path(),
            tables=(
                "app_state",
                "vpn_servers",
                "vpn_server_refs",
                "vpn_sources",
                "vpn_deleted_servers",
                "vpn_deleted_sources",
                "vpn_source_contents",
            ),
        )
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        raise RuntimeError(f"не удалось открыть БД VPN-реестра: {exc}") from exc


def _vpn_dir() -> Path:
    return _prefix() / "var/lib/amnezia/vpn"


def _vless_dir() -> Path:
    return _prefix() / "var/lib/amnezia/vless"


def _host_vpn_file(name: str) -> str:
    """Путь к файлу состояния VPN, видимый host-скриптам (не через /host)."""
    return f"{_HOST_VPN_DIR}/{name}"


def _write_secret_tmp(name: str, text: str) -> Path:
    """Записать секрет (URL/ссылку) в 0600-файл, чтобы не светить его в argv."""
    path = _vpn_dir() / name
    atomic_write_bytes(path, (text.strip() + "\n").encode("utf-8"), mode=0o600)
    return path


def _unlink_quiet(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.unlink()
    except OSError:
        pass


def _vless_off_flag() -> bool:
    """VPN явно выключен пользователем (vless/active == off)."""
    try:
        return (_vless_dir() / "active").read_text(encoding="utf-8").strip().lower() == "off"
    except OSError:
        return False


def _now(now: float | None = None) -> int:
    return int(time.time() if now is None else now)


def _tunable(key: str, default: Any) -> Any:
    """Значение из settings.json (панель настроек), иначе default."""
    try:
        from app import vpn_settings
        val = vpn_settings.load_settings().get(key)
        if val is None:
            return default
        if isinstance(default, bool):
            return bool(val)
        if isinstance(default, int):
            return int(val)
        if isinstance(default, float):
            return float(val)
        return val
    except Exception:  # noqa: BLE001 - настройки не критичны для реестра
        return default


def _retention_days() -> int:
    return max(1, _tunable("missing_retention_days", MISSING_RETENTION_DAYS))


def _read_json(path: Path, default: dict) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return data if isinstance(data, dict) else default


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                   encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _read_nightly_state() -> dict:
    conn = _db_connect()
    try:
        row = conn.execute(
            "SELECT value FROM app_state WHERE key = ?", (_NIGHTLY_STATE_KEY,)
        ).fetchone()
        if row is None:
            return {}
        try:
            data = json.loads(str(row["value"]))
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}
    finally:
        conn.close()


def _write_nightly_state(state: dict) -> None:
    conn = _db_connect()
    try:
        storage.set_state(
            conn, _NIGHTLY_STATE_KEY,
            json.dumps(state, ensure_ascii=False, sort_keys=True),
        )
    finally:
        conn.close()


def _read_db(conn: sqlite3.Connection) -> tuple[dict, dict]:
    refs_map: dict[str, dict[str, dict]] = {}
    for ref in conn.execute(
        "SELECT server_id, source_id, entry_index, name FROM vpn_server_refs ORDER BY rowid"
    ):
        item: dict[str, Any] = {}
        if ref["entry_index"] is not None:
            item["index"] = int(ref["entry_index"])
        if ref["name"]:
            item["name"] = str(ref["name"])
        refs_map.setdefault(str(ref["server_id"]), {})[str(ref["source_id"])] = item
    servers: dict[str, dict] = {}
    for row in conn.execute("SELECT * FROM vpn_servers ORDER BY sort_order, id"):
        rid = str(row["id"])
        rec: dict[str, Any] = {
            "id": rid,
            "protocol": str(row["protocol"] or "vless"),
            "host": str(row["host"] or ""),
            "port": int(row["port"] or 0),
            "name": str(row["name"] or ""),
            "transport": str(row["transport"] or ""),
            "security": str(row["security"] or ""),
            "country": str(row["country"] or ""),
            "country_code": str(row["country_code"] or ""),
            "exit_ip": str(row["exit_ip"] or ""),
            "refs": refs_map.get(rid, {}),
            "favorite": bool(row["favorite"]),
            "enabled": bool(row["enabled"]),
            "state": str(row["state"] or "reserve"),
            "first_seen": int(row["first_seen"] or 0),
            "last_seen": int(row["last_seen"] or 0),
        }
        for key in ("missing_since", "ping", "ping_at", "speed", "speed_at"):
            if row[key] is not None:
                rec[key] = row[key]
        servers[rid] = rec
    sources: dict[str, dict] = {}
    for row in conn.execute("SELECT * FROM vpn_sources ORDER BY sort_order, id"):
        sid = str(row["id"])
        src: dict[str, Any] = {
            "id": sid,
            "kind": str(row["kind"] or "subscription"),
            "label": str(row["label"] or ""),
            "created_at": int(row["created_at"] or 0),
            "last_refresh": int(row["last_refresh"] or 0),
            "last_error": row["last_error"],
            "auto_refresh_hours": int(row["auto_refresh_hours"] or 0),
        }
        for key in ("url", "hwid", "link", "config_file"):
            if row[key]:
                src[key] = str(row[key])
        sources[sid] = src
    return servers, sources


def _norm_refs(rec: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for ref_sid, ref in (rec.get("refs") or {}).items():
        ref_map = ref if isinstance(ref, dict) else {}
        idx = ref_map.get("index")
        try:
            entry_index = int(idx) if idx is not None else None
        except (TypeError, ValueError):
            entry_index = None
        item: dict[str, Any] = {}
        if entry_index is not None:
            item["index"] = entry_index
        name = str(ref_map.get("name") or "")
        if name:
            item["name"] = name
        out[str(ref_sid)] = item
    return out


def _server_values(rec: dict, position: int) -> tuple[Any, ...]:
    rid = str(rec.get("id") or "")
    try:
        port = int(rec.get("port") or 0)
    except (TypeError, ValueError):
        port = 0
    missing_since = rec.get("missing_since")
    ping = rec.get("ping")
    ping_at = rec.get("ping_at")
    speed = rec.get("speed")
    speed_at = rec.get("speed_at")
    return (
        str(rec.get("protocol") or "vless"),
        str(rec.get("host") or ""),
        port,
        str(rec.get("name") or rid),
        str(rec.get("transport") or ""),
        str(rec.get("security") or ""),
        str(rec.get("country") or ""),
        str(rec.get("country_code") or ""),
        str(rec.get("exit_ip") or ""),
        1 if rec.get("favorite") else 0,
        1 if rec.get("enabled", True) else 0,
        str(rec.get("state") or "reserve"),
        _as_int(rec.get("first_seen")),
        _as_int(rec.get("last_seen")),
        _as_int(missing_since) if missing_since is not None else None,
        _as_int(ping) if isinstance(ping, (int, float)) else None,
        _as_int(ping_at) if ping_at is not None else None,
        _as_float(speed) if isinstance(speed, (int, float)) else None,
        _as_int(speed_at) if speed_at is not None else None,
        position,
    )


def _source_values(src: dict, position: int) -> tuple[Any, ...]:
    return (
        str(src.get("kind") or "subscription"),
        str(src.get("label") or ""),
        _as_int(src.get("created_at")),
        _as_int(src.get("last_refresh")),
        src.get("last_error"),
        _as_int(src.get("auto_refresh_hours")),
        str(src.get("url") or ""),
        str(src.get("hwid") or ""),
        str(src.get("link") or ""),
        str(src.get("config_file") or ""),
        position,
    )


def _write_db(conn: sqlite3.Connection, servers: dict, sources: dict) -> None:
    now = _db_now()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            old_servers, old_sources = _read_db(conn)
            old_pos = {rid: i for i, rid in enumerate(old_servers)}
            new_servers: list[tuple[str, dict]] = []
            for rec in servers.values():
                if not isinstance(rec, dict):
                    continue
                rid = str(rec.get("id") or "")
                if rid:
                    new_servers.append((rid, rec))
            new_pos = {rid: i for i, (rid, _rec) in enumerate(new_servers)}
            for rid, rec in new_servers:
                position = new_pos[rid]
                old_rec = old_servers.get(rid)
                values = _server_values(rec, position)
                if old_rec is None or _server_values(old_rec, old_pos[rid]) != values:
                    conn.execute(
                        """
                        INSERT INTO vpn_servers(
                            id, protocol, host, port, name, transport, security,
                            country, country_code, exit_ip, favorite, enabled, state,
                            first_seen, last_seen, missing_since, ping, ping_at,
                            speed, speed_at, sort_order, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            protocol=excluded.protocol, host=excluded.host,
                            port=excluded.port, name=excluded.name,
                            transport=excluded.transport, security=excluded.security,
                            country=excluded.country, country_code=excluded.country_code,
                            exit_ip=excluded.exit_ip, favorite=excluded.favorite,
                            enabled=excluded.enabled, state=excluded.state,
                            first_seen=excluded.first_seen, last_seen=excluded.last_seen,
                            missing_since=excluded.missing_since, ping=excluded.ping,
                            ping_at=excluded.ping_at, speed=excluded.speed,
                            speed_at=excluded.speed_at, sort_order=excluded.sort_order,
                            updated_at=excluded.updated_at
                        """,
                        (rid, *values, now),
                    )
                refs = _norm_refs(rec)
                old_refs = (old_rec or {}).get("refs") or {}
                if old_rec is None or refs != old_refs:
                    conn.execute(
                        "DELETE FROM vpn_server_refs WHERE server_id = ?", (rid,)
                    )
                    for ref_sid, item in refs.items():
                        conn.execute(
                            """
                            INSERT INTO vpn_server_refs(
                                server_id, source_id, entry_index, name
                            ) VALUES (?, ?, ?, ?)
                            """,
                            (
                                rid,
                                ref_sid,
                                item.get("index"),
                                item.get("name") or "",
                            ),
                        )
            for rid in set(old_servers) - set(new_pos):
                conn.execute("DELETE FROM vpn_servers WHERE id = ?", (rid,))
            old_sources_pos = {sid: i for i, sid in enumerate(old_sources)}
            new_sources: list[tuple[str, dict]] = []
            for src in sources.values():
                if not isinstance(src, dict):
                    continue
                sid = str(src.get("id") or "")
                if sid:
                    new_sources.append((sid, src))
            new_sources_pos = {sid: i for i, (sid, _src) in enumerate(new_sources)}
            for sid, src in new_sources:
                position = new_sources_pos[sid]
                old_src = old_sources.get(sid)
                values = _source_values(src, position)
                if old_src is None or _source_values(old_src, old_sources_pos[sid]) != values:
                    conn.execute(
                        """
                        INSERT INTO vpn_sources(
                            id, kind, label, created_at, last_refresh, last_error,
                            auto_refresh_hours, url, hwid, link, config_file,
                            sort_order, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            kind=excluded.kind, label=excluded.label,
                            created_at=excluded.created_at,
                            last_refresh=excluded.last_refresh,
                            last_error=excluded.last_error,
                            auto_refresh_hours=excluded.auto_refresh_hours,
                            url=excluded.url, hwid=excluded.hwid,
                            link=excluded.link, config_file=excluded.config_file,
                            sort_order=excluded.sort_order,
                            updated_at=excluded.updated_at
                        """,
                        (sid, *values, now),
                    )
            for sid in set(old_sources) - set(new_sources_pos):
                conn.execute("DELETE FROM vpn_sources WHERE id = ?", (sid,))
            conn.execute(
                "DELETE FROM vpn_source_contents "
                "WHERE source_id NOT IN (SELECT id FROM vpn_sources)"
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    except sqlite3.Error as exc:
        raise RuntimeError(f"не удалось сохранить VPN-реестр: {exc}") from exc


def _read_deleted_db(conn: sqlite3.Connection) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for row in conn.execute(
        "SELECT server_id, deleted_at FROM vpn_deleted_servers ORDER BY rowid"
    ):
        rid = str(row["server_id"])
        out[rid] = {"sources": [], "deleted_at": int(row["deleted_at"] or 0)}
    for row in conn.execute(
        "SELECT server_id, source_id FROM vpn_deleted_sources ORDER BY rowid"
    ):
        rid = str(row["server_id"])
        if rid in out and str(row["source_id"]) not in out[rid]["sources"]:
            out[rid]["sources"].append(str(row["source_id"]))
    return out


def _write_deleted_db(conn: sqlite3.Connection, deleted: dict[str, dict]) -> None:
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DELETE FROM vpn_deleted_sources")
            conn.execute("DELETE FROM vpn_deleted_servers")
            for rid, val in deleted.items():
                if not isinstance(val, dict):
                    continue
                conn.execute(
                    "INSERT INTO vpn_deleted_servers(server_id, deleted_at) VALUES (?, ?)",
                    (str(rid), int(val.get("deleted_at") or 0)),
                )
                for sid in val.get("sources") or []:
                    if isinstance(sid, str):
                        conn.execute(
                            "INSERT OR IGNORE INTO vpn_deleted_sources(server_id, source_id) "
                            "VALUES (?, ?)",
                            (str(rid), sid),
                        )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    except sqlite3.Error as exc:
        raise RuntimeError(f"не удалось сохранить tombstone VPN-реестра: {exc}") from exc


def _read_legacy_registry_files() -> tuple[dict, dict, dict | None]:
    """Прочитать legacy JSON-реестр (registry.json или зеркала servers/sources).

    До перехода на SQLite реестр хранился в /var/lib/amnezia/vpn/registry.json.
    Возвращает (servers, sources, deleted_or_None); пустые dict, если файлов нет.
    """
    vpn_dir = _vpn_dir()
    reg = _read_json(vpn_dir / "registry.json", {})
    servers_raw = reg.get("servers") if isinstance(reg, dict) else None
    sources_raw = reg.get("sources") if isinstance(reg, dict) else None
    if not (isinstance(servers_raw, dict) and servers_raw) or not (
        isinstance(sources_raw, dict) and sources_raw
    ):
        srv_mirror = _read_json(vpn_dir / "servers.json", {})
        src_mirror = _read_json(vpn_dir / "sources.json", {})
        mirror_servers = srv_mirror.get("servers") if isinstance(srv_mirror, dict) else None
        mirror_sources = src_mirror.get("sources") if isinstance(src_mirror, dict) else None
        if isinstance(mirror_servers, dict) and mirror_servers:
            servers_raw = mirror_servers
        if isinstance(mirror_sources, dict) and mirror_sources:
            sources_raw = mirror_sources
    servers: dict[str, dict] = {}
    if isinstance(servers_raw, dict):
        for rid, rec in servers_raw.items():
            if isinstance(rec, dict) and str(rid):
                item = dict(rec)
                item["id"] = str(item.get("id") or rid)
                servers[item["id"]] = item
    sources: dict[str, dict] = {}
    if isinstance(sources_raw, dict):
        for sid, src in sources_raw.items():
            if isinstance(src, dict) and str(sid):
                item = dict(src)
                item["id"] = str(item.get("id") or sid)
                sources[item["id"]] = item
    deleted_raw = _read_json(vpn_dir / "deleted.json", {}).get("deleted")
    deleted: dict[str, dict] | None = None
    if isinstance(deleted_raw, dict):
        deleted = {}
        for rid, val in deleted_raw.items():
            if not isinstance(val, dict):
                continue
            deleted[str(rid)] = {
                "sources": [str(x) for x in (val.get("sources") or []) if isinstance(x, str)],
                "deleted_at": _as_int(val.get("deleted_at")),
            }
    return servers, sources, deleted


def _is_xray_placeholder_registry(servers: dict, sources: dict) -> bool:
    """Реестр, созданный ошибочной миграцией только из legacy subscription.json."""
    if not servers or not sources:
        return False
    labels = {str((src or {}).get("label") or "") for src in sources.values()}
    return bool(labels) and labels <= {"XRAY подписка", "Ручная ссылка"}


def _placeholder_source_ids(sources: dict) -> set[str]:
    """Источники-артефакты миграции 9.6.6 из одного subscription.json."""
    return {
        str(sid) for sid, src in sources.items()
        if isinstance(src, dict) and str(src.get("label") or "") == "XRAY подписка"
    }


def _read_app_state_json(key: str) -> dict | None:
    try:
        with _LOCK:
            conn = _db_connect()
            try:
                value = storage.get_state(conn, key)
            finally:
                conn.close()
    except Exception:  # noqa: BLE001 - состояние миграции best-effort
        return None
    if not value:
        return None
    try:
        data = json.loads(value)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _write_app_state_json(key: str, data: dict) -> None:
    with _LOCK:
        conn = _db_connect()
        try:
            storage.set_state(conn, key, json.dumps(data, ensure_ascii=False, sort_keys=True))
        finally:
            conn.close()


def _import_legacy_source_contents(sources: dict) -> int:
    """Перенести содержимое AWG/YAML-файлов в vpn_source_contents (один раз).

    В 9.6.6/9.6.7 содержимое источников оставалось только на диске, а новый
    код активации AWG читает его из SQLite. После успешного переноса ставим
    маркер в app_state, чтобы не читать файлы на каждом запросе.
    """
    if not sources:
        return 0
    with _LOCK:
        conn = _db_connect()
        try:
            if storage.get_state(conn, _CONTENTS_STATE_KEY) is not None:
                return 0
            existing = {
                str(row["source_id"])
                for row in conn.execute("SELECT source_id FROM vpn_source_contents")
            }
            imported = 0
            for sid, src in sources.items():
                sid = str(sid)
                if not isinstance(src, dict) or sid in existing:
                    continue
                path = _source_content_path(src)
                if path is None or not path.is_file():
                    continue
                try:
                    content = path.read_text(encoding="utf-8")
                except (OSError, UnicodeError):
                    continue
                if not content.strip():
                    continue
                _put_source_content_row(conn, sid, content)
                _materialize_source_content(src, content)
                imported += 1
            storage.set_state(
                conn,
                _CONTENTS_STATE_KEY,
                json.dumps({"imported": imported, "at": _db_now()}, ensure_ascii=False),
            )
            return imported
        finally:
            conn.close()


def _archive_legacy_registry_files() -> None:
    """Убрать старые JSON-зеркала реестра после успешного импорта в SQLite.

    Они больше не обновляются и при пересоздании БД вернули бы устаревший
    снимок. Переименовываем (не удаляем), чтобы оставалась возможность
    ручного восстановления.
    """
    vpn_dir = _vpn_dir()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for name in ("registry.json", "servers.json", "sources.json", "deleted.json"):
        path = vpn_dir / name
        if not path.is_file():
            continue
        try:
            path.replace(vpn_dir / f"{name}.imported-{stamp}")
        except OSError:
            pass


def _load() -> tuple[dict, dict]:
    with _LOCK:
        conn = _db_connect()
        try:
            return _read_db(conn)
        finally:
            conn.close()


def _save(servers: dict, sources: dict) -> None:
    with _LOCK:
        conn = _db_connect()
        try:
            _write_db(conn, servers, sources)
        finally:
            conn.close()


def _load_deleted() -> dict[str, dict]:
    conn = _db_connect()
    try:
        return _read_deleted_db(conn)
    finally:
        conn.close()


def _save_deleted(deleted: dict[str, dict]) -> None:
    conn = _db_connect()
    try:
        _write_deleted_db(conn, deleted)
    finally:
        conn.close()


def _source_content_path(src: dict) -> Path | None:
    kind = str(src.get("kind") or "")
    if kind == "subscription":
        raw_url = str(src.get("url") or "")
        if not raw_url.lower().startswith("file://"):
            return None
        try:
            parsed = urlparse(raw_url)
        except ValueError:
            return None
        if parsed.netloc not in ("", "localhost"):
            return None
        path = posixpath.normpath(unquote(parsed.path or ""))
        if not path.startswith(_FILE_SUB_DIR) or path == _FILE_SUB_DIR.rstrip("/"):
            return None
        if any(part in ("..", "") for part in path[len(_FILE_SUB_DIR):].split("/")):
            return None
        if not path.lower().endswith((".yaml", ".yml")):
            return None
        return _prefix() / path.lstrip("/")
    if kind == "awg_config":
        rel = str(src.get("config_file") or "")
        if not rel or rel.startswith("/") or ".." in rel.split("/"):
            return None
        return _vpn_dir() / rel
    return None


def _put_source_content_row(conn: sqlite3.Connection, sid: str, content: str) -> None:
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    conn.execute(
        "INSERT INTO vpn_source_contents(source_id, content, content_hash, updated_at) "
        "VALUES (?, ?, ?, ?) ON CONFLICT(source_id) DO UPDATE SET "
        "content = excluded.content, content_hash = excluded.content_hash, "
        "updated_at = excluded.updated_at",
        (sid, content, digest, _db_now()),
    )


def _materialize_source_content(src: dict, content: str) -> None:
    path = _source_content_path(src)
    if path is None:
        return
    atomic_write_bytes(path, content.encode("utf-8"), mode=0o600)


def _store_source_content(sid: str, content: str) -> None:
    with _LOCK:
        conn = _db_connect()
        try:
            _, sources = _read_db(conn)
            _put_source_content_row(conn, sid, content)
            src = sources.get(sid)
            if src is not None:
                _materialize_source_content(src, content)
        finally:
            conn.close()


def _read_source_content(sid: str) -> str | None:
    conn = _db_connect()
    try:
        row = conn.execute(
            "SELECT content FROM vpn_source_contents WHERE source_id = ?", (sid,)
        ).fetchone()
        return str(row["content"]) if row is not None else None
    finally:
        conn.close()


def materialize_source_contents() -> dict:
    """Материализовать YAML-подписки и AWG-конфиги из SQLite для host-утилит."""
    with _LOCK:
        conn = _db_connect()
        try:
            _, sources = _read_db(conn)
            rows = conn.execute(
                "SELECT source_id, content FROM vpn_source_contents"
            ).fetchall()
            count = 0
            for row in rows:
                src = sources.get(str(row["source_id"]))
                if src is None:
                    continue
                _materialize_source_content(src, str(row["content"]))
                count += 1
        finally:
            conn.close()
    return {"source_contents": count}
