"""Тесты host-скрипта DNS-мониторинга (packaging/scripts/dns-monitor.py)."""
from __future__ import annotations

import importlib.util
import socket
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "packaging" / "scripts" / "dns-monitor.py"


def load_module():
    spec = importlib.util.spec_from_file_location("dns_monitor", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _response(ip: str, *, rcode: int = 0, flags: int = 0x8180) -> bytes:
    qname = b"".join(bytes([len(p)]) + p.encode() for p in "example.com".split(".")) + b"\0"
    header = struct.pack(">HHHHHH", 0x1234, flags | rcode, 1, 1 if rcode == 0 else 0, 0, 0)
    question = qname + struct.pack(">HH", 1, 1)
    if rcode != 0:
        return header + question
    answer = b"\xc0\x0c" + struct.pack(">HHIH", 1, 1, 60, 4) + socket.inet_aton(ip)
    return header + question + answer


def test_parse_response_ok_and_servfail():
    dm = load_module()
    assert dm._parse_response(_response("1.2.3.4")) == (0, ["1.2.3.4"])
    assert dm._parse_response(_response("", rcode=2)) == (2, [])


def _normal_results(dm):
    results = {}
    for _, ip in dm.RESOLVERS:
        for d in dm.DOMAINS:
            results[(ip, d)] = {"status": "ok", "ips": ["203.0.113.10"], "ms": 10}
    dots = {ip: {"ok": True, "ms": 5} for _, ip in dm.RESOLVERS}
    return results, dots


def test_analyze_flags_selective_quad9_failure_like_vtb_ru():
    dm = load_module()
    results, dots = _normal_results(dm)
    # Quad9 не ответил SERVFAIL на www.vtb.ru, остальные — OK
    results[("9.9.9.9", "www.vtb.ru")] = {"status": "servfail", "ips": [], "ms": 40}
    out = dm.analyze(results, dots, ["1.1.1.1"])
    susp = out["suspicious"]
    assert any(s["ip"] == "9.9.9.9" and s["domain"] == "www.vtb.ru"
               and s["kind"] == "servfail" and s["severity"] == "fail" for s in susp)
    q = next(r for r in out["resolvers"] if r["ip"] == "9.9.9.9")
    assert q["verdict"] == "warn" and q["failed"] == 1
    assert out["matrix"]["9.9.9.9"]["www.vtb.ru"]["flag"] == "servfail"
    cf = next(r for r in out["resolvers"] if r["ip"] == "1.1.1.1")
    assert cf["verdict"] == "ok"


def test_analyze_marks_different_ip_as_info_not_failure():
    dm = load_module()
    results, dots = _normal_results(dm)
    # Cloudflare вернул другой CDN-IP, но успешно — это «другой ответ», не отказ
    results[("1.1.1.1", "example.com")] = {"status": "ok", "ips": ["198.51.100.7"], "ms": 8}
    out = dm.analyze(results, dots, ["1.1.1.1"])
    diff = [s for s in out["suspicious"] if s["severity"] == "diff"]
    assert any(s["ip"] == "1.1.1.1" and s["domain"] == "example.com" for s in diff)
    cf = next(r for r in out["resolvers"] if r["ip"] == "1.1.1.1")
    assert cf["verdict"] == "info"
    assert out["matrix"]["1.1.1.1"]["example.com"]["flag"] == "different"


def test_analyze_dot_down_and_no_majority():
    dm = load_module()
    results, dots = _normal_results(dm)
    dots["8.8.4.4"] = {"ok": False, "ms": None}
    out = dm.analyze(results, dots, [])
    g = next(r for r in out["resolvers"] if r["ip"] == "8.8.4.4")
    assert g["verdict"] == "warn" and g["dot"]["ok"] is False
    # если почти все резолверы не ответили — выборочных отказов нет
    for _, ip in dm.RESOLVERS:
        for d in dm.DOMAINS:
            results[(ip, d)] = {"status": "timeout", "ips": [], "ms": 2000}
    out2 = dm.analyze(results, dots, [])
    assert out2["suspicious"] == []
    assert all(r["verdict"] == "down" for r in out2["resolvers"])
