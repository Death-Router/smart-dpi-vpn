"""Модели и публичное представление VPN-реестра."""
from __future__ import annotations

import hashlib
import re
from urllib.parse import urlparse

from app.countries import flag, ru_name
from app.vpn.common import _now
from app.vpn.storage import _load, _retention_days


def server_id(protocol: str, host: str, port: int) -> str:
    return f"{protocol}:{host}:{port}"


def _entry_server_id(entry: dict, host: str, port: int) -> str:
    """id сервера из записи подписки: protocol:host:port + uid, если он есть.

    В Clash-подписках бывает несколько конфигов на одном host:port (разные
    uuid/SNI/страна) — uid (хеш имени от vless-tool) не даёт им схлопнуться.
    Записи старых подписок без uid сохраняют прежний id."""
    protocol = str(entry.get("protocol") or "vless").lower()
    if protocol not in ("vless", "hysteria2"):
        protocol = "vless"
    base = server_id(protocol, host, port)
    uid = re.sub(r"[^a-z0-9]", "", str(entry.get("uid") or "").lower())[:16]
    return f"{base}#{uid}" if uid else base


def _source_id(kind: str, value: str) -> str:
    digest = hashlib.sha1(f"{kind}|{value}".encode("utf-8")).hexdigest()[:12]
    return ("sub-" if kind == "subscription" else "link-") + digest


def _vless_host_port(link: str) -> tuple[str, int] | None:
    try:
        parsed = urlparse(link.strip())
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if not host or not port:
        # порт по умолчанию 443, если не указан
        m = re.match(r"^vless://[^@]+@([^:/?#]+)(?::(\d+))?", link.strip(), re.I)
        if not m:
            return None
        host = m.group(1)
        port = int(m.group(2) or 443)
    return host, int(port)


def _new_server(protocol: str, host: str, port: int) -> dict:
    return {
        "id": server_id(protocol, host, port),
        "protocol": protocol,
        "host": host,
        "port": port,
        "name": f"{host}:{port}",
        "transport": "",
        "security": "",
        "country": "",
        "country_code": "",
        "exit_ip": "",
        "refs": {},
        "favorite": False,
        "enabled": True,
        "state": "reserve",
        "first_seen": _now(),
        "last_seen": _now(),
        "missing_since": None,
    }

def _public_server(rec: dict, now: int) -> dict:
    out = {k: rec.get(k) for k in ("id", "protocol", "host", "port", "name", "transport",
                                   "security", "country", "country_code", "exit_ip",
                                   "favorite", "enabled", "state", "first_seen",
                                   "last_seen", "missing_since", "ping", "ping_at",
                                   "speed", "speed_at")}
    out["source_ids"] = list((rec.get("refs") or {}).keys())
    if rec.get("state") == "missing" and rec.get("missing_since"):
        out["missing_expires"] = int(rec["missing_since"]) + _retention_days() * 86400
    out["missing_age_sec"] = max(0, now - int(rec["missing_since"])) if rec.get("missing_since") else 0
    country_ru, country_flag = _country_ru(rec)
    out["country_ru"] = country_ru
    out["flag"] = country_flag
    return out


def _country_ru(rec: dict) -> tuple[str, str]:
    """Русское название страны и эмодзи-флаг (код → ru_name; иначе флаг из имени)."""
    code = str(rec.get("country_code") or "").strip().lower()
    name = str(rec.get("name") or "").strip()
    if not code and len(name) >= 2 and all(
        0x1F1E6 <= ord(ch) <= 0x1F1FF for ch in name[:2]
    ):
        code = "".join(chr(ord(ch) - 0x1F1E6 + ord("a")) for ch in name[:2])
    if code:
        return ru_name(code, str(rec.get("country") or "")), flag(code)
    return str(rec.get("country") or ""), ""


def _public_source(src: dict, servers: dict) -> dict:
    out = {k: src.get(k) for k in ("id", "kind", "label", "created_at", "last_refresh",
                                   "last_error", "auto_refresh_hours")}
    out["server_count"] = sum(1 for rec in servers.values() if src["id"] in (rec.get("refs") or {}))
    if src.get("kind") == "awg_config":
        out["url_hint"] = "AmneziaWG .conf"
    elif src.get("kind") == "subscription":
        raw_url = str(src.get("url") or "")
        if raw_url.lower().startswith("file://"):
            out["url_hint"] = "локальный файл: " + raw_url.rsplit("/", 1)[-1]
            return out
        try:
            parsed = urlparse(raw_url)
            host = parsed.hostname or ""
            if host and ":" in host:
                host = f"[{host}]"
            if host and parsed.port:
                host = f"{host}:{parsed.port}"
            # только scheme://host[:port]: userinfo (логин/пароль/токен), путь
            # и query подписки в ответ API не попадают
            out["url_hint"] = f"{parsed.scheme}://{host}/…" if host else "—"
        except ValueError:
            out["url_hint"] = "—"
    else:
        out["url_hint"] = "vless://…"
    return out


def payload(now: float | None = None, run_prune: bool = False) -> dict:
    now = _now(now)
    if run_prune:
        from app.vpn.registry import prune

        prune(now)
    servers, sources = _load()
    items = [_public_server(rec, now) for rec in servers.values()]
    items.sort(key=lambda r: (
        0 if r.get("state") == "active" else 1,
        0 if r.get("favorite") else 1,
        1 if r.get("state") == "missing" else 0,
        str(r.get("country") or "яяя"),
        str(r.get("name") or ""),
    ))
    active = next((r["id"] for r in items if r.get("state") == "active"), None)
    return {
        "servers": items,
        "sources": sorted((_public_source(s, servers) for s in sources.values()),
                          key=lambda s: (s["kind"], s.get("label") or "")),
        "active": active,
        "counts": {
            "total": len(items),
            "active": sum(1 for r in items if r["state"] == "active"),
            "reserve": sum(1 for r in items if r["state"] == "reserve"),
            "missing": sum(1 for r in items if r["state"] == "missing"),
            "favorite": sum(1 for r in items if r.get("favorite")),
        },
        "missing_retention_days": _retention_days(),
        "checked_at": now,
    }

