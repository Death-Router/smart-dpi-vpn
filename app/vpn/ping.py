"""Пинг VPN-серверов (VLESS TCP и Hysteria2), GeoIP и скорость."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.vpn.common import _LOCK, _now
from app.vpn.models import _country_ru
from app.vpn.storage import (
    _host_vpn_file,
    _load,
    _save,
    _tunable,
    _unlink_quiet,
    _vpn_dir,
    _write_json,
    _write_secret_tmp,
)


def _hy2_probe_target(rec: dict, sources: dict[str, dict]) -> tuple[str, dict, int] | None:
    """Найти источник подписки и индекс Hysteria2-сервера в нём."""
    refs = rec.get("refs") or {}
    for ref_sid, ref in refs.items():
        src = sources.get(str(ref_sid)) or {}
        if src.get("kind") != "subscription" or not src.get("url"):
            continue
        index = (ref or {}).get("index")
        if index is None:
            continue
        try:
            idx = int(index)
        except (TypeError, ValueError):
            continue
        return str(ref_sid), src, idx
    return None


def ping_servers(run_host: Any, now: float | None = None, timeout: float | None = None,
                 include_hysteria2: bool = True) -> dict:
    """Пинг серверов реестра: TCP для VLESS, QUIC-проверка для Hysteria2.

    Пинг идёт долго (до десятков секунд на большой подписке), поэтому
    реестр нельзя сохранять из снимка, сделанного до запуска: иначе
    одновременное определение страны/избранное/активация потеряются.
    Обновляем только ping/ping_at поверх свежих данных. Hysteria2 проверяем
    последовательно (vless-tool сам делает паузу между пробами), чтобы не
    создавать лишнюю нагрузку на серверы.
    """
    now = _now(now)
    if timeout is None:
        timeout = float(_tunable("ping_timeout", 2.0))
    hy2_timeout = float(_tunable("hy2_ping_timeout", 6.0))
    temp_files: list[Path] = []
    try:
        with _LOCK:
            servers, sources = _load()
            targets = [rec for rec in servers.values()
                       if rec.get("enabled", True) and rec.get("state") != "missing"
                       and rec.get("protocol", "vless") == "vless"]
            hy2_targets: list[tuple[dict, str, int, str]] = []
            if include_hysteria2:
                source_args: dict[str, tuple[str, str]] = {}
                for rec in servers.values():
                    if not (rec.get("enabled", True) and rec.get("state") != "missing"
                            and rec.get("protocol") == "hysteria2"):
                        continue
                    found = _hy2_probe_target(rec, sources)
                    if found is None:
                        continue
                    ref_sid, src, idx = found
                    if ref_sid not in source_args:
                        url = str(src.get("url") or "")
                        hwid = str(src.get("hwid") or "")
                        if url.startswith(("http://", "https://")):
                            tmp = _write_secret_tmp(
                                f"ping-sub-{len(source_args)}.url.tmp", url
                            )
                            temp_files.append(tmp)
                            src_arg = _host_vpn_file(tmp.name)
                        else:
                            src_arg = url
                        source_args[ref_sid] = (src_arg, hwid)
                    src_arg, hwid = source_args[ref_sid]
                    hy2_targets.append((rec, src_arg, idx, hwid))
            entries = []
            by_index: dict[str, str] = {}
            for i, rec in enumerate(targets):
                entries.append({"index": i, "name": rec.get("name") or rec["id"],
                                "supported": True, "server": rec["host"],
                                "port": int(rec["port"])})
                by_index[str(i)] = rec["id"]
            for rec, src_arg, idx, hwid in hy2_targets:
                i = len(entries)
                entries.append({
                    "index": i, "name": rec.get("name") or rec["id"],
                    "supported": True, "server": rec["host"],
                    "port": int(rec["port"]), "protocol": "hysteria2",
                    "source": src_arg, "entry_index": idx, "hwid": hwid,
                })
                by_index[str(i)] = rec["id"]
            list_path = _vpn_dir() / "ping_list.json"
            _write_json(list_path, {"url": "", "entries": entries})
        host_path = "/var/lib/smart-dpi-vpn/vpn/ping_list.json"
        proc = run_host("python3", [
            "/usr/local/sbin/vless-tool.py", "ping", host_path,
            "--json", "--timeout", str(timeout),
            "--hy2-timeout", str(hy2_timeout),
        ], timeout=240)
        if proc.returncode != 0:
            raise RuntimeError(((proc.stderr or "") + (proc.stdout or "")).strip()[-300:]
                               or "vless-tool ping не удался")
        data = json.loads(proc.stdout or "{}")
        results = data.get("results") or {}
        at = int(data.get("at") or now)
        updated = 0
        with _LOCK:
            servers, sources = _load()
            for key, sid in by_index.items():
                item = results.get(key) or results.get(key.lstrip("0")) or {}
                rec = servers.get(sid)
                if rec is None:
                    continue
                rec["ping"] = (int(item["ms"])
                               if item.get("ok") is True
                               and isinstance(item.get("ms"), (int, float)) else None)
                rec["ping_at"] = at
                updated += 1
            _save(servers, sources)
        return {"pinged": updated, "at": at}
    finally:
        for path in temp_files:
            _unlink_quiet(path)


def detect_server_country(sid_server: str, run_host: Any) -> dict:
    """Определить страну одного сервера по GeoIP его host (vless-tool geo-ip).

    Туннель не переключается, другие записи реестра не меняются: обновляются
    только country/country_code выбранного сервера.
    """
    servers, _ = _load()
    rec = servers.get(sid_server)
    if rec is None:
        raise ValueError(f"сервер не найден: {sid_server}")
    host = str(rec.get("host") or "").strip()
    if not host:
        raise ValueError("у сервера не указан адрес")
    try:
        proc = run_host("python3", ["/usr/local/sbin/vless-tool.py", "geo-ip", host], timeout=30)
    except Exception as exc:  # noqa: BLE001 - ошибка сети/доступа к хосту
        raise RuntimeError(f"не удалось выполнить GeoIP: {exc}") from exc
    if proc.returncode != 0:
        detail = ((proc.stderr or "") + (proc.stdout or "")).strip().splitlines()
        raise RuntimeError(detail[-1] if detail else "не удалось определить страну")
    try:
        info = json.loads(proc.stdout or "")
    except ValueError as exc:
        raise RuntimeError("GeoIP вернул неожиданный ответ") from exc
    code = str((info or {}).get("country_code") or "").strip().lower() if isinstance(info, dict) else ""
    if len(code) != 2 or not code.isalpha():
        raise RuntimeError("GeoIP не вернул код страны")
    country = str(info.get("country") or "").strip()
    with _LOCK:
        servers, sources = _load()
        rec = servers.get(sid_server)
        if rec is None:
            raise ValueError(f"сервер не найден: {sid_server}")
        rec["country_code"] = code
        rec["country"] = country
        _save(servers, sources)
        country_ru, country_flag = _country_ru(rec)
        return {
            "id": sid_server,
            "country_code": code,
            "country": country,
            "country_ru": country_ru,
            "flag": country_flag,
        }


def set_active_speed(result: dict, now: float | None = None) -> dict | None:
    """Сохранить скорость замера (xray.bench) на активном сервере реестра."""
    now = _now(now)
    with _LOCK:
        servers, sources = _load()
        active = next((r for r in servers.values() if r.get("state") == "active"), None)
        if active is None:
            return None
        mbit = result.get("mbit")
        if isinstance(mbit, (int, float)):
            active["speed"] = float(mbit)
            active["speed_at"] = int(result.get("at") or now)
            _save(servers, sources)
        return active

