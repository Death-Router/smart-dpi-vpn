#!/usr/bin/env python3
"""dns-monitor — проверка основных DNS-резолверов и выборочных отказов.

Запускается панелью на хосте (как vless-tool): из Docker наружу DNS/853 закрыт.
Для каждого резолвера (Cloudflare, Google, Quad9, Yandex DNS) проверяются:
  * UDP/53 A-запросы по контрольному набору доменов (RU-сервисы + глобальные);
  * доступность DoT TCP/853;
  * аномалии: резолвер не ответил/SERVFAIL/NXDOMAIN там, где большинство
    резолверов дали A-запись («выборочный отказ»), либо вернул IP, не
    пересекающийся с ответами остальных («другой ответ» — может быть CDN/гео).

JSON-вывод: --json. Код возврата 0 даже при аномалиях (они в JSON).
"""
from __future__ import annotations

import argparse
import json
import random
import socket
import struct
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

RESOLVERS = [
    ("Cloudflare", "1.1.1.1"),
    ("Cloudflare-2", "1.0.0.1"),
    ("Google", "8.8.4.4"),
    ("Google-2", "8.8.8.8"),
    ("Quad9", "9.9.9.9"),
    ("Quad9-2", "149.112.112.112"),
    ("Yandex DNS", "77.88.8.8"),
    ("Yandex DNS-2", "77.88.8.1"),
]
# www.vtb.ru — канарейка: Quad9 отдавал по нему SERVFAIL (проверено 23.12.2026).
DOMAINS = [
    "www.vtb.ru", "www.sber.ru", "www.gosuslugi.ru", "ya.ru", "www.ozon.ru",
    "example.com", "www.cloudflare.com", "github.com", "www.google.com",
]
TIMEOUT = 2.5
UDP_ATTEMPTS = 2
RCODES = {0: "ok", 1: "formerr", 2: "servfail", 3: "nxdomain", 4: "notimp", 5: "refused"}


def _qname(domain: str) -> bytes:
    return b"".join(bytes([len(p)]) + p.encode("ascii") for p in domain.strip(".").split(".")) + b"\0"


def _skip_name(data: bytes, off: int) -> int:
    while off < len(data):
        ln = data[off]
        if ln == 0:
            return off + 1
        if ln & 0xC0 == 0xC0:
            return off + 2
        off += 1 + ln
    raise ValueError("bad dns name")


def _parse_response(data: bytes) -> tuple[int, list[str]]:
    if len(data) < 12:
        raise ValueError("short dns response")
    rcode = data[3] & 0x0F
    qd, an = struct.unpack(">HH", data[4:8])
    off = 12
    for _ in range(qd):
        off = _skip_name(data, off) + 4
    ips: list[str] = []
    for _ in range(an):
        off = _skip_name(data, off)
        if off + 10 > len(data):
            break
        typ, _cls, _ttl, rdlen = struct.unpack(">HHIH", data[off:off + 10])
        off += 10
        rdata = data[off:off + rdlen]
        if typ == 1 and rdlen == 4:
            ips.append(socket.inet_ntoa(rdata))
        off += rdlen
    return rcode, sorted(set(ips))


def _build_query(domain: str) -> bytes:
    tid = random.randrange(0, 65536)
    return struct.pack(">HHHHHH", tid, 0x0100, 1, 0, 0, 0) + _qname(domain) + struct.pack(">HH", 1, 1)


def _probe_udp_once(ip: str, domain: str, timeout: float) -> dict:
    pkt = _build_query(domain)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    started = time.monotonic()
    try:
        sock.sendto(pkt, (ip, 53))
        data, _ = sock.recvfrom(4096)
        ms = int(round((time.monotonic() - started) * 1000))
        rcode, ips = _parse_response(data)
        status = RCODES.get(rcode, f"rcode{rcode}")
        if rcode == 0 and not ips:
            status = "nodata"
        return {"status": status, "ips": ips, "ms": ms}
    except socket.timeout:
        return {"status": "timeout", "ips": [], "ms": int(round((time.monotonic() - started) * 1000))}
    except OSError as exc:
        return {"status": "error", "ips": [], "ms": None, "error": str(exc)[:80]}
    finally:
        sock.close()


def _probe_tcp(ip: str, domain: str, timeout: float) -> dict:
    """DNS over TCP/53: резерв при потерях UDP (например, Google под нагрузкой)."""
    pkt = _build_query(domain)
    started = time.monotonic()
    conn = None
    try:
        conn = socket.create_connection((ip, 53), timeout=timeout)
        conn.settimeout(timeout)
        conn.sendall(struct.pack(">H", len(pkt)) + pkt)
        hdr = b""
        while len(hdr) < 2:
            chunk = conn.recv(2 - len(hdr))
            if not chunk:
                raise OSError("tcp closed")
            hdr += chunk
        ln = struct.unpack(">H", hdr)[0]
        data = b""
        while len(data) < ln:
            chunk = conn.recv(ln - len(data))
            if not chunk:
                raise OSError("tcp closed")
            data += chunk
        ms = int(round((time.monotonic() - started) * 1000))
        rcode, ips = _parse_response(data)
        status = RCODES.get(rcode, f"rcode{rcode}")
        if rcode == 0 and not ips:
            status = "nodata"
        return {"status": status, "ips": ips, "ms": ms, "via": "tcp"}
    except (OSError, ValueError) as exc:
        return {"status": "timeout", "ips": [], "ms": int(round((time.monotonic() - started) * 1000)),
                "error": str(exc)[:80]}
    finally:
        if conn is not None:
            conn.close()


def probe_udp(ip: str, domain: str, timeout: float = TIMEOUT, attempts: int = UDP_ATTEMPTS) -> dict:
    """UDP-проба с повтором при таймауте (под нагрузкой пакеты теряются)."""
    last = {"status": "timeout", "ips": [], "ms": int(timeout * 1000)}
    for _ in range(max(1, attempts)):
        last = _probe_udp_once(ip, domain, timeout)
        if last["status"] != "timeout":
            return last
    # UDP не ответил — пробуем TCP/53, чтобы не путать потерю пакетов с отказом.
    tcp = _probe_tcp(ip, domain, timeout)
    if tcp["status"] != "timeout":
        return {**tcp, "udp_timeout": True}
    return last


def probe_dot(ip: str, timeout: float = TIMEOUT) -> dict:
    started = time.monotonic()
    try:
        conn = socket.create_connection((ip, 853), timeout=timeout)
        conn.close()
        return {"ok": True, "ms": int(round((time.monotonic() - started) * 1000))}
    except OSError:
        return {"ok": False, "ms": None}


def analyze(results: dict, dots: dict, upstream: list[str]) -> dict:
    """Сравнить ответы резолверов: выборочные отказы и расхождения IP."""
    domain_stats: dict[str, dict] = {}
    suspicious: list[dict] = []
    for domain in DOMAINS:
        ok = [(name, ip, set(results[(ip, domain)]["ips"]))
              for name, ip in RESOLVERS
              if results[(ip, domain)]["status"] == "ok" and results[(ip, domain)]["ips"]]
        union: set[str] = set()
        ok_by_ip = {}
        for _, ip, ips in ok:
            union |= ips
            ok_by_ip[ip] = ips
        domain_stats[domain] = {
            "ok": len(ok),
            "majority": len(ok) >= 2,
            "ips": sorted(union)[:8],
        }
        for name, ip in RESOLVERS:
            res = results[(ip, domain)]
            if res["status"] != "ok":
                # Нет ответа/ошибка там, где большинство резолверов домен разрешили.
                if len(ok) >= 2:
                    suspicious.append({"resolver": name, "ip": ip, "domain": domain,
                                       "kind": res["status"], "severity": "fail"})
                    res["flag"] = res["status"]
            elif len(ok) >= 2:
                # Успешный ответ, но IP не пересекается ни с кем из большинства:
                # может быть CDN/гео, поэтому отдельная категория «другой ответ».
                others_union: set[str] = set()
                for other_ip, other_ips in ok_by_ip.items():
                    if other_ip != ip:
                        others_union |= other_ips
                if len(ok_by_ip) - 1 >= 2 and others_union and not (set(res["ips"]) & others_union):
                    suspicious.append({"resolver": name, "ip": ip, "domain": domain,
                                       "kind": "different", "severity": "diff"})
                    res["flag"] = "different"

    resolvers_out = []
    for name, ip in RESOLVERS:
        vals = [results[(ip, domain)] for domain in DOMAINS]
        ok_vals = [v for v in vals if v["status"] == "ok"]
        fails = [s for s in suspicious if s["ip"] == ip and s["severity"] == "fail"]
        diffs = [s for s in suspicious if s["ip"] == ip and s["severity"] == "diff"]
        dot = dots.get(ip, {"ok": False, "ms": None})
        if not ok_vals:
            verdict = "down"
        elif fails or not dot.get("ok"):
            verdict = "warn"
        elif diffs:
            verdict = "info"
        else:
            verdict = "ok"
        resolvers_out.append({
            "name": name, "ip": ip, "verdict": verdict,
            "ok": len(ok_vals), "total": len(DOMAINS),
            "failed": len(vals) - len(ok_vals),
            "avg_ms": int(round(sum(v["ms"] for v in ok_vals) / len(ok_vals))) if ok_vals else None,
            "dot": dot, "fails": fails, "diffs": diffs,
        })
    matrix = {ip: {d: results[(ip, d)] for d in DOMAINS} for _, ip in RESOLVERS}
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "upstream": upstream,
        "domains": list(DOMAINS),
        "domain_stats": domain_stats,
        "resolvers": resolvers_out,
        "matrix": matrix,
        "suspicious": suspicious,
        "timeout_sec": TIMEOUT,
    }


def read_upstream() -> list[str]:
    out: list[str] = []
    for path in ("/run/systemd/resolve/resolv.conf", "/etc/resolv.conf"):
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line.startswith("nameserver "):
                        val = line.split(None, 1)[1].strip()
                        if val and val not in out:
                            out.append(val)
            if out:
                break
        except OSError:
            continue
    return out


def run_monitor(timeout: float = TIMEOUT) -> dict:
    global TIMEOUT
    TIMEOUT = timeout
    results: dict[tuple[str, str], dict] = {}
    dots: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = {}
        for _, ip in RESOLVERS:
            futs[pool.submit(probe_dot, ip, timeout)] = ("dot", ip)
            for domain in DOMAINS:
                futs[pool.submit(probe_udp, ip, domain, timeout)] = ("udp", ip, domain)
        for fut in as_completed(futs):
            key = futs[fut]
            try:
                val = fut.result()
            except Exception as exc:  # noqa: BLE001 - проба не должна ронять монитор
                val = {"status": "error", "ips": [], "ms": None, "error": str(exc)[:80]}
            if key[0] == "dot":
                dots[key[1]] = val
            else:
                results[(key[1], key[2])] = val
    return analyze(results, dots, read_upstream())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DNS-мониторинг: резолверы и выборочные отказы")
    parser.add_argument("--json", action="store_true", help="JSON-вывод (для панели)")
    parser.add_argument("--timeout", type=float, default=TIMEOUT, help="таймаут одной пробы, с")
    args = parser.parse_args(argv)
    data = run_monitor(max(0.5, args.timeout))
    if args.json:
        print(json.dumps(data, ensure_ascii=False))
    else:
        print(f"upstream: {', '.join(data['upstream']) or '—'}")
        for r in data["resolvers"]:
            marks = ", ".join(f"{s['domain']}:{s['kind']}" for s in r["fails"] + r["diffs"])
            print(f"{r['name']:14} {r['ip']:16} {r['verdict']:4} ok={r['ok']}/{r['total']} "
                  f"avg={r['avg_ms']}ms dot={'yes' if r['dot']['ok'] else 'no'} {marks}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
