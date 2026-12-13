#!/usr/bin/env python3
"""vless-tool — подготовка sing-box конфига для VLESS-транспорта роутера.

Источники outbound'а:
  * `vless://` ссылка (ручной импорт, работает даже когда gateway провайдера
    отдаёт битые конфиги);
  * готовый sing-box outbound (JSON) — например, собранный `premium_fetch.py
    fetch <cc> --proto vless`.

Конфиг sing-box:
  * TUN `vless0` (172.19.0.1/30) — сюда попадают помеченные nftables пакеты
    (маршрут по умолчанию в table 100 ставит vless-switch.sh);
  * socks `127.0.0.1:10809` — проверка трафика и панель;
  * outbound vless (REALITY/TLS/без шифрования).

Секреты (uuid/reality-ключи) пишутся только в файлы состояния с правами 600.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from urllib.parse import unquote, urlparse

DEFAULT_STATE = "/var/lib/amnezia/vless"
TUN_IF = "vless0"
TUN_ADDR = "172.19.0.1/30"
SOCKS_PORT = 10809


class ToolError(RuntimeError):
    pass


def _bool(value: str | None) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def parse_vless_link(link: str) -> dict:
    """vless://uuid@host:port?security=reality&pbk=...&sid=...&sni=...#name."""
    link = link.strip()
    if not link.startswith("vless://"):
        raise ToolError("ссылка должна начинаться с vless://")
    parsed = urlparse(link)
    try:
        uuid = unquote(parsed.username or "")
    except ValueError as exc:  # pragma: no cover - urlparse редко бросает
        raise ToolError(f"не разобрал uuid: {exc}") from exc
    host = parsed.hostname or ""
    if not uuid or not host:
        raise ToolError("в ссылке нет uuid или адреса сервера")
    port = parsed.port or 443
    # Разбираем query вручную: parse_qs превращает '+' в пробел, а REALITY-ключи
    # и uuid — обычный base64, где '+' допустим. unquote его сохраняет.
    query: dict[str, str] = {}
    for item in parsed.query.split("&"):
        if not item:
            continue
        key, _, value = item.partition("=")
        query[unquote(key)] = unquote(value)

    network = (query.get("type") or "tcp").lower()
    if network not in ("tcp", "raw"):
        raise ToolError(f"транспорт '{network}' пока не поддерживается (только tcp)")

    outbound = {
        "type": "vless",
        "tag": "proxy",
        "server": host,
        "server_port": int(port),
        "uuid": uuid,
    }
    flow = query.get("flow") or ""
    if flow:
        outbound["flow"] = flow

    security = (query.get("security") or "none").lower()
    if security in ("reality", "tls"):
        tls = {
            "enabled": True,
            "server_name": query.get("sni") or query.get("host") or host,
            "utls": {
                "enabled": True,
                "fingerprint": query.get("fp") or "chrome",
            },
        }
        alpn = query.get("alpn")
        if alpn:
            tls["alpn"] = [a.strip() for a in alpn.split(",") if a.strip()]
        if security == "reality":
            pbk = query.get("pbk") or ""
            if not pbk:
                raise ToolError("REALITY-ссылка без параметра pbk")
            tls["reality"] = {
                "enabled": True,
                "public_key": pbk,
                "short_id": query.get("sid") or "",
            }
        elif _bool(query.get("allowInsecure")) or _bool(query.get("insecure")):
            tls["insecure"] = True
        outbound["tls"] = tls
    return outbound


def load_outbound(source: str) -> dict:
    """Прочитать outbound из файла (JSON или текст с vless://)."""
    try:
        text = open(source, encoding="utf-8").read().strip()
    except OSError as exc:
        raise ToolError(f"не читается {source}: {exc}") from exc
    if text.startswith("vless://"):
        return parse_vless_link(text)
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ToolError(f"не JSON и не vless://: {exc}") from exc
    if data.get("type") != "vless":
        raise ToolError("в файле не vless-outbound")
    return data


def build_config(outbound: dict) -> dict:
    """sing-box конфиг: TUN + socks + vless-outbound."""
    if outbound.get("type") != "vless":
        raise ToolError("outbound должен быть type=vless")
    return {
        "log": {"level": "warn", "timestamp": True},
        "inbounds": [
            {
                "type": "tun",
                "tag": "tun-in",
                "interface_name": TUN_IF,
                "address": [TUN_ADDR],
                "mtu": 1500,
                "auto_route": False,
                "stack": "gvisor",
            },
            {
                "type": "socks",
                "tag": "socks-in",
                "listen": "127.0.0.1",
                "listen_port": SOCKS_PORT,
            },
        ],
        "outbounds": [outbound],
        "route": {"final": "proxy"},
    }


def _write(path: str, data: dict) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def cmd_link(args) -> int:
    outbound = parse_vless_link(args.source)
    _write(args.outbound, outbound)
    _write(args.config, build_config(outbound))
    print(
        f"vless: {outbound['server']}:{outbound['server_port']} "
        f"(tls={(outbound.get('tls') or {}).get('server_name') or '—'}) -> {args.config}"
    )
    return 0


def cmd_file(args) -> int:
    outbound = load_outbound(args.source)
    _write(args.outbound, outbound)
    _write(args.config, build_config(outbound))
    print(f"outbound -> {args.config}")
    return 0


def cmd_build(args) -> int:
    outbound = load_outbound(args.outbound_file)
    _write(args.config, build_config(outbound))
    print(f"собран sing-box конфиг: {args.config}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="sing-box конфиг для VLESS-транспорта")
    ap.add_argument("--state", default=DEFAULT_STATE, help="каталог состояния")
    sub = ap.add_subparsers(dest="cmd", required=True)

    default_outbound = f"{DEFAULT_STATE}/outbound.json"
    default_config = f"{DEFAULT_STATE}/config.json"

    p = sub.add_parser("link", help="vless:// ссылка -> outbound + sing-box конфиг")
    p.add_argument("source")
    p.add_argument("--outbound", default=default_outbound)
    p.add_argument("--config", default=default_config)
    p.set_defaults(func=cmd_link)

    p = sub.add_parser("file", help="файл (JSON outbound или vless://) -> конфиг")
    p.add_argument("source")
    p.add_argument("--outbound", default=default_outbound)
    p.add_argument("--config", default=default_config)
    p.set_defaults(func=cmd_file)

    p = sub.add_parser("build", help="собрать sing-box конфиг из outbound.json")
    p.add_argument("--outbound-file", default=default_outbound)
    p.add_argument("--config", default=default_config)
    p.set_defaults(func=cmd_build)

    args = ap.parse_args()
    try:
        return args.func(args)
    except ToolError as exc:
        print("ошибка:", exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
