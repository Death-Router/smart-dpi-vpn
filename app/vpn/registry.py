"""Источники/подписки VPN-реестра: CRUD, обновление и prune."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

from app.vpn.common import _LOCK, _VLESS_RE, _now, _validate_subscription_url
from app.vpn.models import (
    _entry_server_id,
    _new_server,
    _source_id,
    _vless_host_port,
    server_id,
)
from app.vpn.storage import (
    _MIGRATION_STATE_KEY,
    _archive_legacy_registry_files,
    _host_vpn_file,
    _import_legacy_source_contents,
    _load,
    _load_deleted,
    _placeholder_source_ids,
    _prefix,
    _read_app_state_json,
    _read_json,
    _read_legacy_registry_files,
    _retention_days,
    _save,
    _save_deleted,
    _source_content_path,
    _store_source_content,
    _tunable,
    _unlink_quiet,
    _vless_dir,
    _vless_off_flag,
    _vpn_dir,
    _write_app_state_json,
    _write_secret_tmp,
)


def _merge_legacy_deleted(legacy_deleted: dict | None) -> None:
    if legacy_deleted is None:
        return
    current = _load_deleted()
    for rid, val in legacy_deleted.items():
        if not isinstance(val, dict):
            continue
        item = current.setdefault(str(rid), {"sources": [], "deleted_at": 0})
        for sid in val.get("sources") or []:
            if sid not in item["sources"]:
                item["sources"].append(sid)
        item["deleted_at"] = max(
            int(item.get("deleted_at") or 0),
            int(val.get("deleted_at") or 0),
        )
    _save_deleted(current)


def migrate_from_xray(now: float | None = None) -> dict:
    """Импортировать legacy-состояние в SQLite-реестр (идемпотентно).

    Сначала берём полноценный JSON-реестр прошлой версии (registry.json или
    зеркала servers/sources) — в нём все подписки, HWID и активный сервер.
    Только если его нет, импортируем старые subscription.json/link.*.
    Ошибочную миграцию 9.6.6 из одного subscription.json исправляем, сохраняя
    источники, добавленные пользователем после неё.
    """
    now = _now(now)
    with _LOCK:
        servers, sources = _load()
        if _read_app_state_json(_MIGRATION_STATE_KEY) is not None:
            _import_legacy_source_contents(sources)
            return {"migrated": False, "servers": len(servers)}
        placeholder_ids = _placeholder_source_ids(sources)
        if servers and not placeholder_ids:
            # Нормальный реестр без маркера (например, уже восстановленный 9.6.7).
            _write_app_state_json(_MIGRATION_STATE_KEY, {
                "version": 1, "migrated": False, "at": now,
            })
            _import_legacy_source_contents(sources)
            _archive_legacy_registry_files()
            return {"migrated": False, "servers": len(servers)}
        legacy_servers, legacy_sources, legacy_deleted = _read_legacy_registry_files()
        if legacy_servers and legacy_sources:
            if servers and placeholder_ids:
                # Убираем только артефакты ошибочной миграции, не трогая
                # источники/серверы, добавленные пользователем.
                for sid in placeholder_ids:
                    sources.pop(sid, None)
                for rid in list(servers):
                    rec = servers[rid]
                    refs = rec.get("refs") or {}
                    for sid in placeholder_ids:
                        refs.pop(sid, None)
                    if refs:
                        rec["refs"] = refs
                    else:
                        servers.pop(rid, None)
            kept_active = any(rec.get("state") == "active" for rec in servers.values())
            for sid, src in legacy_sources.items():
                if isinstance(src, dict):
                    sources[str(sid)] = dict(src)
            for rid, rec in legacy_servers.items():
                if not isinstance(rec, dict):
                    continue
                item = dict(rec)
                if kept_active and item.get("state") == "active":
                    item["state"] = "reserve"
                servers[str(rid)] = item
            seen_active = False
            for rec in servers.values():
                if rec.get("state") != "active":
                    continue
                if seen_active:
                    rec["state"] = "reserve"
                else:
                    seen_active = True
            _save(servers, sources)
            _merge_legacy_deleted(legacy_deleted)
            _import_legacy_source_contents(sources)
            _archive_legacy_registry_files()
            _write_app_state_json(_MIGRATION_STATE_KEY, {
                "version": 1, "migrated": True, "at": now,
            })
            return {
                "migrated": True,
                "servers": len(servers),
                "sources": len(sources),
            }
        if servers:
            # placeholder-миграция без registry.json: оставляем как есть,
            # но больше не перечитываем legacy-файлы на каждом запросе.
            _write_app_state_json(_MIGRATION_STATE_KEY, {
                "version": 1, "migrated": False, "at": now,
            })
            _import_legacy_source_contents(sources)
            return {"migrated": False, "servers": len(servers)}
        vdir = _vless_dir()
        sub = _read_json(vdir / "subscription.json", {})
        entries = sub.get("entries") if isinstance(sub.get("entries"), list) else []
        url = ""
        try:
            url = (vdir / "subscription.url").read_text(encoding="utf-8").strip()
        except OSError:
            url = str(sub.get("url") or "")
        try:
            active = (vdir / "active").read_text(encoding="utf-8").strip()
        except OSError:
            active = ""
        active_meta = _read_json(vdir / "active-meta.json", {})
        if url and entries:
            sid = _source_id("subscription", url)
            sources[sid] = {
                "id": sid, "kind": "subscription", "label": "XRAY подписка",
                "url": url, "created_at": now, "last_refresh": now,
                "last_error": None, "auto_refresh_hours": _tunable("default_auto_refresh_hours", 12),
            }
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                host = str(entry.get("server") or "").strip()
                try:
                    port = int(entry.get("port") or 0)
                except (TypeError, ValueError):
                    port = 0
                if not host or not port or not entry.get("supported", False):
                    continue
                rec = _new_server("vless", host, port)
                rec.update({
                    "name": str(entry.get("name") or rec["name"]),
                    "transport": str(entry.get("transport") or ""),
                    "security": str(entry.get("security") or ""),
                    "country": str(entry.get("exit_country") or ""),
                    "country_code": str(entry.get("exit_country_code") or "").lower(),
                    "exit_ip": str(entry.get("exit_ip") or ""),
                    "first_seen": now, "last_seen": now,
                })
                rec["refs"] = {sid: {"index": entry.get("index"), "name": entry.get("name")}}
                is_active = False
                if active.startswith("sub/"):
                    is_active = str(entry.get("name") or "") == active.split("/", 1)[1]
                elif active == "link" and active_meta.get("server") == host and active_meta.get("port") == port:
                    is_active = True
                if is_active:
                    rec["state"] = "active"
                servers.setdefault(rec["id"], rec)
        link = ""
        try:
            link = (vdir / "link.url").read_text(encoding="utf-8").strip()
        except OSError:
            link = ""
        if link and _VLESS_RE.match(link):
            hp = _vless_host_port(link)
            if hp:
                sid = _source_id("manual_link", link)
                meta = _read_json(vdir / "link-meta.json", {})
                sources[sid] = {
                    "id": sid, "kind": "manual_link",
                    "label": str(meta.get("name") or "Ручная ссылка"),
                    "link": link, "created_at": now, "last_refresh": now,
                    "last_error": None, "auto_refresh_hours": 0,
                }
                link_rec = servers.get(server_id("vless", hp[0], hp[1]))
                if link_rec is None:
                    link_rec = _new_server("vless", hp[0], hp[1])
                    servers[link_rec["id"]] = link_rec
                link_rec["name"] = str(meta.get("name") or link_rec["name"])
                link_rec["transport"] = str(meta.get("transport") or link_rec["transport"])
                link_rec["security"] = str(meta.get("security") or link_rec["security"])
                link_rec["refs"][sid] = {}
                if active == "link":
                    link_rec["state"] = "active"
        # ровно один active
        actives = [s for s in servers.values() if s.get("state") == "active"]
        if len(actives) > 1:
            for rec in actives[1:]:
                rec["state"] = "reserve"
        _save(servers, sources)
        _write_app_state_json(_MIGRATION_STATE_KEY, {
            "version": 1, "migrated": bool(servers), "at": now,
        })
        _import_legacy_source_contents(sources)
        return {"migrated": bool(servers), "servers": len(servers), "sources": len(sources)}


def merge_subscription(sid: str, entries: list[dict], now: float | None = None) -> dict:
    """Слить ответ подписки в реестр; пропавшие серверы → missing (не удаляем)."""
    now = _now(now)
    with _LOCK:
        servers, sources = _load()
        if sid not in sources:
            raise ValueError(f"неизвестный источник: {sid}")
        deleted = _load_deleted()
        seen: set[str] = set()
        present: set[str] = set()
        added = updated = 0
        for entry in entries or []:
            if not isinstance(entry, dict) or not entry.get("supported", False):
                continue
            host = str(entry.get("server") or "").strip()
            try:
                port = int(entry.get("port") or 0)
            except (TypeError, ValueError):
                port = 0
            if not host or not port:
                continue
            protocol = str(entry.get("protocol") or "vless").lower()
            if protocol not in ("vless", "hysteria2"):
                protocol = "vless"
            rid = _entry_server_id(entry, host, port)
            present.add(rid)
            if rid in deleted:
                # Сервер удалён пользователем из плиток, но всё ещё есть в
                # подписке — не воскрешаем до её следующего refresh без него.
                continue
            rec = servers.get(rid)
            if rec is None:
                rec = _new_server(protocol, host, port)
                rec["id"] = rid
                rec["first_seen"] = now
                servers[rid] = rec
                added += 1
            else:
                updated += 1
            rec["protocol"] = protocol
            rec["name"] = str(entry.get("name") or rec.get("name") or rec["id"])
            rec["transport"] = str(entry.get("transport") or rec.get("transport") or "")
            rec["security"] = str(entry.get("security") or rec.get("security") or "")
            # страны/exit сохраняем, если в новом ответе их нет
            if entry.get("exit_country"):
                rec["country"] = str(entry["exit_country"])
            if entry.get("exit_country_code"):
                rec["country_code"] = str(entry["exit_country_code"]).lower()
            if entry.get("exit_ip"):
                rec["exit_ip"] = str(entry["exit_ip"])
            rec.setdefault("refs", {})[sid] = {"index": entry.get("index"), "name": entry.get("name")}
            rec["last_seen"] = now
            rec["missing_since"] = None
            if rec.get("state") == "missing":
                rec["state"] = "reserve"
            seen.add(rec["id"])
        # что было в этом источнике, но пропало
        for rec in servers.values():
            refs = rec.get("refs") or {}
            if sid in refs and rec["id"] not in seen:
                refs.pop(sid, None)
                if not refs:
                    rec["state"] = "missing"
                    rec["missing_since"] = now
        # Tombstone живёт, пока удалённый сервер присутствует в подписке; если
        # подписка его убрала — снимаем (появится снова — вернётся как новый).
        tomb_changed = False
        for rid in list(deleted):
            tomb = deleted[rid]
            if sid in tomb["sources"] and rid not in present:
                tomb["sources"].remove(sid)
                tomb_changed = True
                if not tomb["sources"]:
                    deleted.pop(rid)
        if tomb_changed:
            _save_deleted(deleted)
        sources[sid]["last_refresh"] = now
        sources[sid]["last_error"] = None
        _save(servers, sources)
        return {"added": added, "updated": updated, "seen": len(seen)}


def update_source_error(sid: str, error: str, now: float | None = None) -> None:
    with _LOCK:
        servers, sources = _load()
        if sid in sources:
            sources[sid]["last_error"] = error[:500]
            sources[sid]["last_refresh"] = _now(now)
            _save(servers, sources)


def _subscription_title(url: str, run_host: Any) -> str:
    """Название подписки из заголовка Profile-Title (Happ/Remnawave).

    Заголовок приходит и на stub-ответе, поэтому HWID не нужен. Формат:
    `Profile-Title: Geodema Network` или `base64:R2VvZGVtYSBOZXR3b3Jr`.
    """
    if not url.startswith(("http://", "https://")):
        return ""
    cfg_file: Path | None = None
    try:
        escaped = url.replace("\\", "\\\\").replace('"', '\\"')
        cfg_file = _write_secret_tmp("curl-title.conf.tmp", f'url = "{escaped}"')
        proc = run_host("curl", ["-4", "-sS", "-L", "-D", "-", "-o", "/dev/null",
                                 "-m", "20", "-A", "vless-tool/1",
                                 "-K", _host_vpn_file(cfg_file.name)], timeout=25)
    except Exception:  # noqa: BLE001 - название не критично для обновления
        return ""
    finally:
        _unlink_quiet(cfg_file)
    if getattr(proc, "returncode", 1) != 0:
        return ""
    title = ""
    for line in (proc.stdout or "").splitlines():
        if line.lower().startswith("profile-title:"):
            title = line.split(":", 1)[1].strip()
    if not title:
        return ""
    if title.startswith("base64:"):
        try:
            title = base64.b64decode(title[7:] + "=" * (-len(title[7:]) % 4)).decode("utf-8", "replace")
        except (ValueError, TypeError):
            return ""
    title = " ".join(title.split())[:80]
    return title if title and title.lower() not in ("xray подписка", "subscription") else ""


def detect_source(address: str) -> str:
    """Определить тип адреса: vless:// → manual_link, http(s)://|file:// → subscription."""
    value = (address or "").strip()
    low = value.lower()
    if low.startswith("vless://"):
        return "manual_link"
    if low.startswith(("http://", "https://", "file://")):
        return "subscription"
    raise ValueError("адрес должен начинаться с https:// (подписка) или vless:// (ручная ссылка)")


def add_subscription(url: str, label: str = "", auto_refresh_hours: int | None = None,
                     hwid: str = "") -> str:
    url = _validate_subscription_url(url)
    hwid = (hwid or "").strip()
    if hwid and not re.fullmatch(r"[A-Za-z0-9_=-]{10,64}", hwid):
        raise ValueError("HWID: 10–64 латинских букв/цифр/-/= (например UUID устройства)")
    sid = _source_id("subscription", url)
    if auto_refresh_hours is None:
        auto_refresh_hours = _tunable("default_auto_refresh_hours", 12)
    with _LOCK:
        servers, sources = _load()
        if sid not in sources:
            sources[sid] = {
                "id": sid, "kind": "subscription", "label": label or "XRAY подписка",
                "url": url, "created_at": _now(), "last_refresh": 0,
                "last_error": None, "auto_refresh_hours": max(1, int(auto_refresh_hours or 12)),
            }
            if hwid:
                sources[sid]["hwid"] = hwid
            _save(servers, sources)
        elif hwid:
            sources[sid]["hwid"] = hwid
            _save(servers, sources)
    return sid


def add_uploaded_subscription(filename: str, content: str, label: str = "") -> str:
    """Сохранить загруженный Clash/Mihomo YAML в SQLite и добавить file:// источник.

    Содержимое хранится в vpn_source_contents и материализуется в
    /var/lib/amnezia/vpn/subscriptions/<sha12>.yaml (0600) для vless-tool."""
    content = content or ""
    if not re.search(r"(?m)^proxies\s*:", content):
        raise ValueError("это не Clash/Mihomo YAML: нет списка proxies")
    digest = hashlib.sha1(content.encode("utf-8")).hexdigest()[:12]
    path = _vpn_dir() / "subscriptions" / f"{digest}.yaml"
    rel = path.relative_to(_prefix()).as_posix()
    url = "file:///" + rel.lstrip("/")
    stem = os.path.splitext(os.path.basename(filename or ""))[0].strip()
    sid = add_subscription(url, label.strip() or stem or "YAML подписка")
    _store_source_content(sid, content)
    return sid


def add_manual_link(link: str, name: str = "") -> str:
    link = (link or "").strip()
    if not _VLESS_RE.match(link):
        raise ValueError("ожидается ссылка вида vless://uuid@host:port?...")
    hp = _vless_host_port(link)
    if not hp:
        raise ValueError("не удалось разобрать host:port из ссылки")
    sid = _source_id("manual_link", link)
    with _LOCK:
        servers, sources = _load()
        sources.setdefault(sid, {
            "id": sid, "kind": "manual_link", "label": name or "Ручная ссылка",
            "link": link, "created_at": _now(), "last_refresh": _now(),
            "last_error": None, "auto_refresh_hours": 0,
        })
        rec = servers.get(server_id("vless", hp[0], hp[1]))
        if rec is None:
            rec = _new_server("vless", hp[0], hp[1])
            servers[rec["id"]] = rec
        rec.setdefault("refs", {})[sid] = {}
        rec["last_seen"] = _now()
        rec["missing_since"] = None
        if rec.get("state") == "missing":
            rec["state"] = "reserve"
        if name:
            rec["name"] = name
        _save(servers, sources)
    return sid


def remove_source(sid: str, now: float | None = None) -> dict:
    now = _now(now)
    with _LOCK:
        servers, sources = _load()
        src = sources.pop(sid, None)
        if src is None:
            raise ValueError(f"неизвестный источник: {sid}")
        uploaded_path = (
            _source_content_path(src) if src.get("kind") == "subscription" else None
        )
        removed = 0
        for rec_id in list(servers):
            rec = servers[rec_id]
            refs = rec.get("refs") or {}
            if sid not in refs:
                continue
            refs.pop(sid, None)
            if src.get("kind") in ("manual_link", "awg_config"):
                if not refs:
                    servers.pop(rec_id, None)
                    removed += 1
                    if src.get("kind") == "awg_config" and src.get("config_file"):
                        try:
                            (_vpn_dir() / src["config_file"]).unlink(missing_ok=True)
                        except OSError:
                            pass
            elif not refs:
                rec["state"] = "missing"
                rec["missing_since"] = now
        # Источник удалён — его tombstone'ы больше не нужны
        deleted = _load_deleted()
        tomb_changed = False
        for rid in list(deleted):
            if sid in deleted[rid]["sources"]:
                deleted[rid]["sources"].remove(sid)
                tomb_changed = True
                if not deleted[rid]["sources"]:
                    deleted.pop(rid)
        if tomb_changed:
            _save_deleted(deleted)
        _save(servers, sources)
        if uploaded_path is not None:
            _unlink_quiet(uploaded_path)
        return {"removed_source": sid, "removed_servers": removed}


def favorite_server(sid_server: str, favorite: bool) -> dict:
    with _LOCK:
        servers, sources = _load()
        rec = servers.get(sid_server)
        if rec is None:
            raise ValueError(f"сервер не найден: {sid_server}")
        rec["favorite"] = bool(favorite)
        _save(servers, sources)
        return rec


def delete_server(sid_server: str) -> dict:
    with _LOCK:
        servers, sources = _load()
        rec = servers.pop(sid_server, None)
        if rec is None:
            raise ValueError(f"сервер не найден: {sid_server}")
        refs = list((rec.get("refs") or {}).keys())
        sub_sids: list[str] = []
        for ref in refs:
            src = sources.get(ref)
            if src and src.get("kind") == "manual_link":
                others = [s for s in servers.values() if ref in (s.get("refs") or {})]
                if not others:
                    sources.pop(ref, None)
            elif src and src.get("kind") == "subscription":
                sub_sids.append(ref)
        if sub_sids:
            # Сервер из подписки иначе вернулся бы при следующем refresh
            # (merge_subscription). Помним tombstone, пока он есть в подписке.
            deleted = _load_deleted()
            prev = deleted.get(sid_server) or {}
            sids = sorted(set(prev.get("sources") or []) | set(sub_sids))
            deleted[sid_server] = {"sources": sids, "deleted_at": _now()}
            _save_deleted(deleted)
        _save(servers, sources)
        return {"deleted": sid_server}


def prune(now: float | None = None) -> int:
    """Удалить missing-серверы старше 14 дней (избранные — навсегда)."""
    now = _now(now)
    limit = now - _retention_days() * 86400
    with _LOCK:
        servers, sources = _load()
        drop = [rid for rid, rec in servers.items()
                if rec.get("state") == "missing" and not rec.get("favorite")
                and int(rec.get("missing_since") or now) < limit]
        for rid in drop:
            servers.pop(rid, None)
        if drop:
            _save(servers, sources)
        return len(drop)


def mark_active(sid_server: str) -> dict:
    with _LOCK:
        servers, sources = _load()
        rec = servers.get(sid_server)
        if rec is None:
            raise ValueError(f"сервер не найден: {sid_server}")
        for other in servers.values():
            if other.get("state") == "active":
                other["state"] = "reserve"
        rec["state"] = "active"
        rec["missing_since"] = None
        rec["last_seen"] = _now()
        _save(servers, sources)
        return rec


def _best_reserve(servers: dict) -> str | None:
    cands = [rec for rec in servers.values()
             if rec.get("state") == "reserve" and rec.get("enabled", True)
             and not rec.get("missing_since")]
    if not cands:
        return None
    cands.sort(key=lambda r: (0 if r.get("favorite") else 1, int(r.get("ping") or 9999),
                              str(r.get("name") or "")))
    return cands[0]["id"]


def refresh_subscription(sid: str, run_host: Any, now: float | None = None) -> dict:
    """Скачать подписку на хосте через vless-tool и слить в реестр."""
    servers, sources = _load()
    src = sources.get(sid)
    if not src or src.get("kind") != "subscription":
        raise ValueError(f"подписка не найдена: {sid}")
    def fetch(use_hwid: str) -> list[dict]:
        # URL подписки (с токеном) передаём файлом 0600, а не аргументом:
        # argv процесса на хосте виден всем локальным пользователям (ps).
        url_file: Path | None = None
        url_arg = src["url"]
        try:
            if url_arg.startswith(("http://", "https://")):
                url_file = _write_secret_tmp("refresh-sub.url.tmp", url_arg)
                url_arg = _host_vpn_file(url_file.name)
            cmd = ["/usr/local/sbin/vless-tool.py", "sub", url_arg, "--list"]
            if use_hwid:
                cmd += ["--hwid", use_hwid]
            proc = run_host("python3", cmd, timeout=120)
        finally:
            _unlink_quiet(url_file)
        if proc.returncode != 0:
            detail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-300:]
            if detail.startswith("ошибка:"):
                detail = detail[len("ошибка:"):].strip()
            raise RuntimeError(detail or "vless-tool вернул ошибку")
        data = json.loads(proc.stdout or "[]")
        if not isinstance(data, list):
            raise RuntimeError("неожиданный ответ подписки")
        return data

    hwid = str(src.get("hwid") or "")
    hwid_generated = False
    try:
        entries = fetch(hwid)
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        # HWID-гейт Remnawave: без x-hwid панель отдаёт заглушку/пустой конфиг.
        # Один раз генерируем роутеру собственный стабильный HWID и повторяем;
        # он сохраняется в источнике, следующие refresh используют его же.
        if not hwid and any(marker in msg for marker in (
                "HWID", "App not supported", "App%20not%20supported",
                "заглушк", "подписка пуста или не список конфигов")):
            hwid = str(uuid.uuid4())
            hwid_generated = True
            with _LOCK:
                srv2, src2 = _load()
                if sid in src2:
                    src2[sid]["hwid"] = hwid
                    _save(srv2, src2)
            try:
                entries = fetch(hwid)
            except Exception as exc2:  # noqa: BLE001
                update_source_error(sid, str(exc2), now)
                raise
        else:
            update_source_error(sid, msg, now)
            raise
    stats = merge_subscription(sid, entries, now)
    if hwid_generated:
        stats["hwid_generated"] = True
    # Автоназвание: если источник остался с дефолтной подписью — берём
    # Profile-Title из заголовков (Geodema Network, ...), не меняя source id.
    if str(src.get("label") or "").strip() in ("", "XRAY подписка"):
        title = _subscription_title(src["url"], run_host)
        if title:
            with _LOCK:
                srv2, src2 = _load()
                if sid in src2 and str(src2[sid].get("label") or "").strip() in ("", "XRAY подписка"):
                    src2[sid]["label"] = title
                    _save(srv2, src2)
                    stats["label"] = title
    servers, sources = _load()
    active = next((r for r in servers.values() if r.get("state") == "active"), None)
    switched_to = None
    # После «Отключить»/restore-internet (vless/active=off) не поднимаем туннель
    # сами: иначе первое же автообновление подписки включает VPN обратно.
    if not _vless_off_flag() and (active is None or active.get("state") == "missing"):
        best = _best_reserve(servers)
        if best:
            try:
                from app.vpn.activation import activate_server

                res = activate_server(best, run_host, already_locked=False)
                switched_to = best
                stats["auto_activated"] = switched_to
                stats["activate_result"] = res
            except Exception as exc:  # noqa: BLE001
                stats["auto_activate_error"] = str(exc)
    stats["active"] = next((r["id"] for r in _load()[0].values() if r.get("state") == "active"), None)
    return stats
