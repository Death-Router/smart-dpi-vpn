"""Активация/переключение VLESS и AWG, failover и синхронизация с Xray."""
from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from app.vpn.common import _LOCK, _now
from app.vpn.models import (
    _new_server,
    _source_id,
    _vless_host_port,
    server_id,
)
from app.vpn.registry import (
    add_manual_link,
    add_subscription,
    mark_active,
    merge_subscription,
    migrate_from_xray,
)
from app.vpn.storage import (
    _host_vpn_file,
    _load,
    _prefix,
    _read_json,
    _read_source_content,
    _save,
    _store_source_content,
    _tunable,
    _unlink_quiet,
    _vless_dir,
    _vless_off_flag,
    _write_secret_tmp,
)

_FAILOVER_LOCK = threading.Lock()

def _switch_quiesce(run_host: Any) -> None:
    """Перед сменой транспорта: остановить relay/ядро и снять перехват/hold.
    Короткое окно прямого доступа без удержания — лучше, чем оставить relay
    с мёртвым туннелем (именно это ломало LAN при переходе на AWG)."""
    script = (
        "systemctl stop retry-relay.service 2>/dev/null || true; "
        "systemctl stop vpn-core.timer vpn-core.service 2>/dev/null || true; "
        "nft delete table inet retry_relay 2>/dev/null || true; "
        "nft delete table inet vpn_hold 2>/dev/null || true; true"
    )
    try:
        run_host("bash", ["-c", script], timeout=60)
    except Exception:  # noqa: BLE001 - quiesce best-effort
        pass


def _switch_resume(run_host: Any) -> dict:
    """После успешного переключения: вернуть ядро и relay (обёртка выберет
    socks для VLESS или bind awg0 для AWG), дождаться relay и вернуть перехват,
    если он был включён (intercept.enabled)."""
    result = {"relay": False, "intercept": False}
    try:
        run_host("bash", ["-c", "systemctl start vpn-core.timer 2>/dev/null || true; "
                                  "systemctl restart retry-relay.service 2>/dev/null || true"],
                 timeout=60)
        for _ in range(12):
            probe = run_host("bash", ["-c", "systemctl is-active --quiet retry-relay && "
                                             "ss -lnt 2>/dev/null | grep -q ':11080 ' && echo up || echo down"],
                             timeout=10)
            out = (probe.stdout or "").strip()
            if "up" in out or ("down" not in out and out and probe.returncode == 0):
                result["relay"] = True
                break
            time.sleep(0.3)
        if result["relay"]:
            applied = run_host(
                "bash",
                ["-c", "[ -f /var/lib/amnezia/retry-relay/intercept.enabled ] && "
                       "/usr/local/sbin/retry-relay-nft.sh apply >/dev/null 2>&1 && "
                       "nft list table inet retry_relay >/dev/null 2>&1 && echo on || echo off"],
                timeout=20,
            )
            result["intercept"] = "on" in (applied.stdout or "")
    except Exception:  # noqa: BLE001 - resume best-effort, туннель уже поднят
        pass
    return result


def activate_server(sid_server: str, run_host: Any, already_locked: bool = False) -> dict:
    """Безопасное переключение: quiesce → туннель+проверка → resume; при сбое
    откат на прежний active (VLESS или AWG) и resume."""
    try:
        sync_active_from_xray()
    except Exception:  # noqa: BLE001
        pass
    servers, _ = _load()
    rec = servers.get(sid_server)
    if rec is None:
        raise ValueError(f"сервер не найден: {sid_server}")
    prev_id = next((r["id"] for r in servers.values() if r.get("state") == "active"), None)
    _switch_quiesce(run_host)
    try:
        if rec.get("protocol") == "awg":
            result = _activate_awg(sid_server, run_host)
        else:
            result = _activate_vless_raw(sid_server, run_host)
    except Exception:
        if prev_id and prev_id != sid_server:
            try:
                prev = _load()[0].get(prev_id)
                if prev:
                    if prev.get("protocol") == "awg":
                        _activate_awg(prev_id, run_host)
                    else:
                        _activate_vless_raw(prev_id, run_host)
            except Exception:  # noqa: BLE001 - откат best-effort
                pass
        _switch_resume(run_host)
        raise
    result["resume"] = _switch_resume(run_host)
    return result


def _write_vless_active(run_host: Any, path: Path, content: str) -> None:
    owner = getattr(run_host, "__self__", None)
    writer = getattr(owner, "write_host_file", None)
    if getattr(owner, "mode", "") == "agent" and callable(writer):
        writer(str(path), content)
        return
    path.write_text(content, encoding="utf-8")


def deactivate_vpn(run_host: Any) -> dict:
    """Выключить VPN-туннель и вернуть штатный интернет; active снять.

    Использует штатный vpn-restore-internet.sh (стоп vpn-core/relay/туннеля,
    снятие перехвата и hold, очистка table 100), затем переводит active →
    reserve в реестре и помечает vless/active как «off» — иначе
    sync_active_from_xray() по старому active-файлу снова сделал бы сервер
    активным."""
    proc = run_host("bash", ["/usr/local/sbin/vpn-restore-internet.sh"], timeout=90)
    if proc.returncode != 0:
        detail = ((proc.stderr or "") + (proc.stdout or "")).strip().splitlines()
        raise RuntimeError(detail[-1] if detail else "не удалось выключить VPN")
    with _LOCK:
        servers, sources = _load()
        for rec in servers.values():
            if rec.get("state") == "active":
                rec["state"] = "reserve"
        _save(servers, sources)
    try:
        _write_vless_active(run_host, _vless_dir() / "active", "off\n")
    except Exception:  # noqa: BLE001 - active уже сброшен в реестре
        pass
    return {"ok": True, "deactivated": True}


def _activate_vless_raw(sid_server: str, run_host: Any) -> dict:
    """VLESS-переключение без quiesce/resume (vless-switch sub/link)."""
    servers, sources = _load()
    rec = servers.get(sid_server)
    if rec is None:
        raise ValueError(f"сервер не найден: {sid_server}")
    refs = rec.get("refs") or {}
    sub_ref = next((sid for sid in refs if sources.get(sid, {}).get("kind") == "subscription"), None)
    link_ref = next((sid for sid in refs if sources.get(sid, {}).get("kind") == "manual_link"), None)
    # URL/ссылку передаём файлом 0600 (путь в argv), чтобы токены и UUID
    # не были видны в /proc/<pid>/cmdline, пока идёт переключение (до 300 с).
    tmp_file: Path | None = None
    try:
        if sub_ref:
            src = sources[sub_ref]
            idx = (refs[sub_ref] or {}).get("index")
            if idx is None:
                raise ValueError("у сервера нет индекса в подписке")
            url_arg = src["url"]
            if url_arg.startswith(("http://", "https://")):
                tmp_file = _write_secret_tmp("switch-sub.url.tmp", url_arg)
                url_arg = _host_vpn_file(tmp_file.name)
            args = ["/usr/local/sbin/vless-switch.sh", "sub", url_arg, "--index", str(idx)]
            if src.get("hwid"):
                args += ["--hwid", str(src["hwid"])]
        elif link_ref:
            tmp_file = _write_secret_tmp("switch-link.url.tmp", sources[link_ref]["link"])
            args = ["/usr/local/sbin/vless-switch.sh", "link", _host_vpn_file(tmp_file.name)]
        else:
            raise ValueError("у сервера нет активного источника")
        proc = run_host("bash", args, timeout=300)
    finally:
        _unlink_quiet(tmp_file)
    if proc.returncode != 0:
        detail = ((proc.stderr or "") + (proc.stdout or "")).strip().splitlines()
        raise RuntimeError(detail[-1] if detail else "vless-switch не удался")
    message = ((proc.stdout or "").strip().splitlines()[-1]
               if (proc.stdout or "").strip() else "переключено")
    actual = None
    try:
        actual = sync_active_from_xray().get("active")
    except Exception:  # noqa: BLE001
        actual = None
    if not actual:
        mark_active(sid_server)
        actual = sid_server
    result = {"ok": True, "id": sid_server, "active": actual, "message": message}
    if actual != sid_server:
        result["requested"] = sid_server
        result["fallback"] = True
        result["message"] = f"автоподбор: переключено на {actual} ({message})"
    return result


def _fresh_ping(rec: dict, now: int, ttl: int) -> int | None:
    """Свежий TCP-пинг сервера из реестра (устаревший не учитываем)."""
    ping = rec.get("ping")
    at = rec.get("ping_at")
    if isinstance(ping, bool) or not isinstance(ping, (int, float)):
        return None
    if isinstance(at, bool) or not isinstance(at, (int, float)):
        return None
    if now - int(at) > ttl:
        return None
    return int(ping)


def failover(run_host: Any, *, failed_code: str | None = None,
             tries: int | None = None, now: float | None = None) -> dict:
    """Автопереключение на рабочий резервный сервер реестра.

    Использует источники реестра (включая HWID подписок) и vless-switch,
    который проверяет реальный трафик через новый конфиг. Вызывается
    watchdog'ом XrayManager при отказе активного сервера.
    """
    if _vless_off_flag():
        return {"ok": False, "error": "VPN выключен пользователем"}
    if not _FAILOVER_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "переключение уже выполняется"}
    try:
        try:
            sync_active_from_xray(now=now)
        except Exception:  # noqa: BLE001 - синхронизация best-effort
            pass
        now_i = _now(now)
        if tries is None:
            tries = int(_tunable("failover_tries", 3))
        tries = max(1, min(int(tries or 1), 20))
        ping_ttl = max(3600, int(float(_tunable("xray_ping_interval", 300)) * 4))
        servers, _ = _load()
        active = next((r for r in servers.values() if r.get("state") == "active"), None)
        active_id = active.get("id") if active else None
        active_name = active.get("name") if active else None
        candidates: list[tuple[tuple[Any, ...], dict]] = []
        for rec in servers.values():
            if rec.get("state") != "reserve" or not rec.get("enabled", True):
                continue
            if rec.get("missing_since") or not rec.get("refs"):
                continue
            if rec.get("protocol") not in ("vless", "hysteria2"):
                continue
            ping = _fresh_ping(rec, now_i, ping_ttl)
            key = (
                0 if rec.get("favorite") else 1,
                ping if ping is not None else 10**9,
                0 if rec.get("protocol") == "vless" else 1,
                str(rec.get("name") or rec.get("id") or ""),
            )
            candidates.append((key, rec))
        candidates.sort(key=lambda item: item[0])
        if not candidates:
            return {
                "ok": False, "from": active_id, "from_name": active_name,
                "tried": [], "error": "нет резервных серверов",
            }
        tried: list[str] = []
        result: dict = {}
        _switch_quiesce(run_host)
        try:
            for _, rec in candidates[:tries]:
                cand_id = str(rec.get("id") or "")
                name = str(rec.get("name") or cand_id)
                try:
                    activated = _activate_vless_raw(cand_id, run_host)
                except Exception as exc:  # noqa: BLE001 - пробуем следующий
                    detail = str(exc).strip() or "не удалось переключиться"
                    tried.append(f"{name}: {detail}")
                    continue
                actual = str((activated or {}).get("active") or cand_id)
                actual_rec = _load()[0].get(actual) or rec
                actual_name = str(actual_rec.get("name") or name)
                result = {
                    "ok": True,
                    "from": active_id,
                    "from_name": active_name,
                    "to": actual,
                    "to_name": actual_name,
                    "name": actual_name,
                    "tried": tried,
                    "at": int(time.time()),
                    "failed_code": failed_code,
                }
                break
            else:
                error = "; ".join(tried) if tried else "нет рабочего сервера"
                result = {
                    "ok": False, "from": active_id, "from_name": active_name,
                    "tried": tried, "error": error,
                }
        finally:
            result["resume"] = _switch_resume(run_host)
        return result
    finally:
        _FAILOVER_LOCK.release()

# --- синхронизация с существующими XRAY-файлами (старая вкладка/swith) --------

def _awg_endpoint(text: str) -> tuple[str, int] | None:
    m = re.search(r"(?mi)^\s*Endpoint\s*=\s*(\[[^\]]+\]|[^:\s]+):(\d+)", text)
    if not m:
        return None
    return m.group(1).strip("[]"), int(m.group(2))


_AWG_HOOK_KEYS = {
    "preup", "postup", "predown", "postdown", "up", "down",
}
_AWG_DROP_KEYS = {"dns", "saveconfig", "table"} | _AWG_HOOK_KEYS


def _awg_runtime_text(text: str) -> str:
    """Конфиг для /etc/amnezia/amneziawg/awg0.conf: без DNS/Table и ЛЮБЫХ
    пользовательских хуков (PreUp/PostUp/PreDown/PostDown), с нашими
    PostUp/PostDown awg-hook (table 100 → awg0, NAT, endpoint → WAN).

    awg-quick выполняет хуки от root, поэтому импортированный конфиг не должен
    протаскивать произвольные команды в runtime-файл.
    """
    lines: list[str] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        low = stripped.lower()
        if stripped and not stripped.startswith(("#", ";")):
            key = stripped.split("=", 1)[0].strip().lower() if "=" in stripped else ""
            if key in _AWG_DROP_KEYS:
                continue
        lines.append(raw.rstrip())
        if low == "[interface]":
            # Table=off: иначе awg-quick ставит policy-rules (table 51820) и
            # заворачивает в AWG ВЕСЬ трафик. Нам нужен split: только mark 0x100
            # через table 100 (awg-hook); обычный LAN/WAN — напрямую.
            lines.append("Table = off")
            lines.append("PostUp = /usr/local/sbin/awg-hook.sh up")
            lines.append("PostDown = /usr/local/sbin/awg-hook.sh down")
    return "\n".join(lines).rstrip() + "\n"


def add_awg_config(config_text: str, label: str = "") -> str:
    """Импортировать AmneziaWG .conf: источник awg_config + сервер protocol=awg."""
    text = (config_text or "").strip().replace("\r\n", "\n") + "\n"
    low = text.lower()
    if "[interface]" not in low or "[peer]" not in low:
        raise ValueError("не похоже на AmneziaWG .conf: нужны [Interface] и [Peer]")
    for key in ("privatekey", "address", "endpoint", "publickey"):
        if key not in low:
            raise ValueError(f"в AWG-конфиге нет поля {key}")
    ep = _awg_endpoint(text)
    if not ep:
        raise ValueError("не разобран Endpoint = host:port")
    host, port = ep
    sid = "awg-" + hashlib.sha1(f"{host}:{port}:{text}".encode("utf-8")).hexdigest()[:12]
    label = (label or "").strip() or f"AWG {host}:{port}"
    with _LOCK:
        servers, sources = _load()
        rel = f"awg/{sid}.conf"
        sources[sid] = {
            "id": sid, "kind": "awg_config", "label": label, "config_file": rel,
            "created_at": _now(), "last_refresh": _now(), "last_error": None,
            "auto_refresh_hours": 0,
        }
        rid = server_id("awg", host, port)
        rec = servers.get(rid) or _new_server("awg", host, port)
        rec.update({
            "protocol": "awg", "host": host, "port": port, "name": label,
            "transport": "amneziawg", "security": "awg",
            "last_seen": _now(), "missing_since": None,
        })
        rec.setdefault("refs", {})[sid] = {}
        if rec.get("state") == "missing":
            rec["state"] = "reserve"
        servers[rid] = rec
        _save(servers, sources)
        _store_source_content(sid, text)
    return sid


def _write_awg_runtime(run_host: Any, path: Path, content: str) -> None:
    """Записать awg0.conf: через host-agent в agent-режиме, иначе напрямую."""
    owner = getattr(run_host, "__self__", None)
    writer = getattr(owner, "write_host_file", None)
    if callable(writer) and getattr(owner, "mode", "") == "agent":
        writer(str(path), content)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    os.chmod(path, 0o600)


def _activate_awg(sid_server: str, run_host: Any) -> dict:
    """VLESS → AWG: пишем awg0.conf, vless-off.sh (transport=awg + amneziawg),
    ждём handshake. Quiesce/resume и откат — в activate_server()."""
    servers, sources = _load()
    rec = servers.get(sid_server)
    if rec is None:
        raise ValueError(f"сервер не найден: {sid_server}")
    awg_sid = next((sid for sid in (rec.get("refs") or {})
                    if sources.get(sid, {}).get("kind") == "awg_config"), None)
    if not awg_sid:
        raise ValueError("у сервера нет AWG-источника")
    text = _read_source_content(awg_sid)
    if text is None:
        raise RuntimeError("не читается AWG-конфиг")
    prefix = _prefix()
    transport_path = prefix / "var/lib/amnezia/vpn/transport"
    try:
        prev_transport = transport_path.read_text(encoding="utf-8").strip()
    except OSError:
        prev_transport = ""
    runtime = prefix / "etc/amnezia/amneziawg/awg0.conf"
    _write_awg_runtime(run_host, runtime, _awg_runtime_text(text))
    try:
        if prev_transport == "vless":
            proc = run_host("bash", ["/usr/local/sbin/vless-off.sh"], timeout=120)
        else:
            transport_path.parent.mkdir(parents=True, exist_ok=True)
            transport_path.write_text("awg\n", encoding="utf-8")
            proc = run_host("bash", ["-c", "systemctl enable amneziawg >/dev/null 2>&1 || true; "
                                            "systemctl restart amneziawg"], timeout=120)
        if proc.returncode != 0:
            detail = ((proc.stderr or "") + (proc.stdout or "")).strip().splitlines()
            raise RuntimeError(detail[-1] if detail else "переключение на AWG не удалось")
        hs = 0
        for _ in range(10):
            probe = run_host("bash", ["-c", "awg show awg0 latest-handshakes 2>/dev/null | "
                                             "awk '{print $NF}' | sort -n | tail -1"], timeout=10)
            try:
                hs = int((probe.stdout or "0").strip().splitlines()[-1])
            except (ValueError, IndexError):
                hs = 0
            if hs > 0:
                break
            time.sleep(1)
        if hs <= 0:
            raise RuntimeError("AWG не установил handshake за 10 с")
        mark_active(sid_server)
        return {"ok": True, "id": sid_server, "active": sid_server,
                "message": f"AmneziaWG поднят, handshake {hs}"}
    except Exception:
        raise

def sync_active_from_xray(now: float | None = None) -> dict:
    """Отметить active в реестре по файлам active/active-meta.json (после switch)."""
    now = _now(now)
    migrated = migrate_from_xray(now)
    try:
        transport = (_prefix() / "var/lib/amnezia/vpn/transport").read_text(
            encoding="utf-8").strip()
    except OSError:
        transport = ""
    if transport == "awg":
        # активен AmneziaWG: active/active-meta от старого VLESS не трогаем
        servers, _ = _load()
        active = next((r["id"] for r in servers.values()
                       if r.get("state") == "active" and r.get("protocol") == "awg"), None)
        return {"active": active, "migrated": bool(migrated.get("migrated")),
                "now": now, "transport": "awg"}
    servers, sources = _load()
    try:
        active = (_vless_dir() / "active").read_text(encoding="utf-8").strip()
    except OSError:
        active = ""
    meta = _read_json(_vless_dir() / "active-meta.json", {})
    target = None
    if active == "link":
        link = ""
        try:
            link = (_vless_dir() / "link.url").read_text(encoding="utf-8").strip()
        except OSError:
            link = ""
        sid = _source_id("manual_link", link) if link else None
        if sid:
            target = next((r["id"] for r in servers.values() if sid in (r.get("refs") or {})), None)
    elif active.startswith("sub/"):
        name = active.split("/", 1)[1]
        host = str(meta.get("server") or "").strip() if meta else ""
        port = meta.get("port") if meta else None

        def _meta_match(rec: dict, *, with_name: bool) -> bool:
            if not host or port is None:
                return False
            if str(rec.get("host") or "").strip() != host:
                return False
            try:
                if int(str(rec.get("port"))) != int(port):
                    return False
            except (TypeError, ValueError):
                if str(rec.get("port")) != str(port):
                    return False
            if not with_name:
                return True
            refs = rec.get("refs") or {}
            return (
                str(rec.get("name") or "") == name
                or any((ref or {}).get("name") == name for ref in refs.values())
            )

        # Сначала точное совпадение host:port+имени (в подписках бывают и
        # одинаковые имена на разных адресах, и одна IP:port под разными именами).
        if host and port is not None:
            for rec in servers.values():
                if _meta_match(rec, with_name=True):
                    target = rec["id"]
                    break
        if target is None:
            for rec in servers.values():
                refs = rec.get("refs") or {}
                if any((ref or {}).get("name") == name for ref in refs.values()):
                    target = rec["id"]
                    break
        if target is None and host and port is not None:
            for rec in servers.values():
                if _meta_match(rec, with_name=False):
                    target = rec["id"]
                    break
    if target:
        # не воскрешаем пропавший сервер по устаревшему active-файлу
        if (servers.get(target) or {}).get("state") == "missing":
            target = None
    if target:
        mark_active(target)
    return {"active": target, "migrated": bool(migrated.get("migrated")), "now": now}


def sync_current_subscription(now: float | None = None) -> dict:
    """После сохранения/обновления подписки старой вкладкой: добавить источник и слить."""
    now = _now(now)
    migrate_from_xray(now)
    vdir = _vless_dir()
    sub = _read_json(vdir / "subscription.json", {})
    raw_entries = sub.get("entries")
    entries: list[dict] = (
        [e for e in raw_entries if isinstance(e, dict)]
        if isinstance(raw_entries, list) else []
    )
    try:
        url = (vdir / "subscription.url").read_text(encoding="utf-8").strip()
    except OSError:
        url = ""
    if not url:
        return {"ok": False, "error": "subscription.url не найден"}
    sid = add_subscription(url, "XRAY подписка")
    stats = merge_subscription(sid, entries, now)
    act = sync_active_from_xray(now)
    return {"ok": True, "source_id": sid, "stats": stats, "active": act.get("active")}


def sync_current_link(link: str, name: str = "", now: float | None = None) -> dict:
    """После импорта ручной ссылки старой вкладкой: добавить в реестр и отметить active."""
    now = _now(now)
    migrate_from_xray(now)
    try:
        sid = add_manual_link(link, name)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    meta = _read_json(_vless_dir() / "link-meta.json", {})
    hp = _vless_host_port(link)
    target = server_id("vless", hp[0], hp[1]) if hp else None
    if target:
        mark_active(target)
    return {"ok": True, "source_id": sid, "active": target,
            "label": str(meta.get("name") or name or "")}
