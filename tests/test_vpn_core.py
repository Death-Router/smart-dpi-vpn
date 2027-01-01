"""Тесты VPN-ядра (vpn_core.py): события relay, TTL, возврат, лимит, endpoints, nft."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "vpn-core"))
import vpn_core as vc  # noqa: E402

NOW = 1_800_000_000


def make_core(tmp_path: Path, **kw):
    from app import db as app_db

    explicit_db = "db_path" in kw and bool(kw["db_path"])
    db_path = str(kw.get("db_path") or (tmp_path / "zapret2.sqlite3"))
    kw["db_path"] = db_path
    if not explicit_db and not Path(db_path).is_file():
        conn = sqlite3.connect(db_path)
        try:
            app_db.init_schema(conn)
        finally:
            conn.close()
    cfg = vc.CoreConfig(
        vpn_dir=str(tmp_path / "vpn"),
        events_file=str(tmp_path / "events.jsonl"),
        vless_dir=str(tmp_path / "vless"),
        awg_endpoint_file=str(tmp_path / "endpoint"),
        split_env=str(tmp_path / "split.env"),
        nft_bin="nft",
        wan_if="",
        dnsmasq_conf=str(tmp_path / "dnsmasq.conf"),
        manual_hopeless_file=str(tmp_path / "manual-hopeless.txt"),
        dns_reload=False,
        policy_ctl="",
        probe_interval=30,
        probe_batch=5,
        relay_learn_n=1,
        relay_hopeless_n=1,
    )
    for k, v in kw.items():
        setattr(cfg, k, v)
    cfg.__post_init__()
    core = vc.VpnCore(cfg)
    core.calls = []  # type: ignore[attr-defined]

    def fake_nft(args, script=None):
        core.calls.append((list(args), script or ""))  # type: ignore[attr-defined]
        return True

    core._run_nft = fake_nft  # type: ignore[method-assign]
    return core, tmp_path


def nft_log(core) -> str:
    parts = []
    for args, script in core.calls:
        parts.append("ARGS: " + " ".join(args))
        if script:
            parts.append(script.rstrip())
    return "\n".join(parts) + "\n"


def write_events(tmp_path: Path, events: list[dict]) -> None:
    p = tmp_path / "events.jsonl"
    with open(p, "a", encoding="utf-8") as fh:
        for e in events:
            fh.write(json.dumps(e, ensure_ascii=False) + "\n")


def read_domains(tmp_path: Path) -> list[str]:
    p = tmp_path / "vpn" / "domains.txt"
    return [x for x in p.read_text(encoding="utf-8").splitlines() if x] if p.exists() else []


def test_tunnel_ok_adds_domain_and_direct_ok_returns(tmp_path):
    core, t = make_core(tmp_path)
    write_events(t, [
        {"event": "direct_fail", "dst": "203.0.113.10:443", "domain": "learn.example"},
        {"event": "tunnel_ok", "dst": "203.0.113.10:443", "domain": "learn.example"},
    ])
    res = core.run(now=NOW, tunnel_healthy=False)
    assert res["learned_domains"] == 1
    assert read_domains(t) == ["learn.example"]
    assert "learn.example" in core.state["learned"]
    # direct_ok x2 — ещё не возврат
    write_events(t, [{"event": "direct_ok", "dst": "203.0.113.10:443", "domain": "learn.example"}] * 2)
    core.run(now=NOW + 5, tunnel_healthy=False)
    assert "learn.example" in core.state["learned"]
    # третий direct_ok — возврат
    write_events(t, [{"event": "direct_ok", "dst": "203.0.113.10:443", "domain": "learn.example"}])
    core.run(now=NOW + 10, tunnel_healthy=False)
    assert "learn.example" not in core.state["learned"]
    assert read_domains(t) == []


def test_hopeless_drops_domain_from_learned(tmp_path):
    """both_fail-«hopeless» должен убирать домен из learned (иначе hopeless_skip
    закрывал бы его, хотя он всё ещё в domains.txt)."""
    core, t = make_core(tmp_path, relay_learn_n=1, relay_hopeless_n=1)
    write_events(t, [{"event": "tunnel_ok", "dst": "203.0.113.80:443", "domain": "flap.example"}])
    core.run(now=NOW, tunnel_healthy=True)
    assert "flap.example" in core.state["learned"]
    write_events(t, [{"event": "both_fail", "dst": "203.0.113.80:443", "domain": "flap.example"}])
    core.run(now=NOW + 1, tunnel_healthy=True)
    assert "flap.example" in core.state["hopeless"]
    assert "flap.example" not in core.state["learned"]
    assert "flap.example" not in read_domains(t)
    assert "flap.example" in (t / "vpn" / "hopeless.txt").read_text(encoding="utf-8").splitlines()


def test_invalid_and_skipped_domains_are_not_learned_or_hopeless(tmp_path):
    core, t = make_core(tmp_path, relay_learn_n=1, relay_hopeless_n=1,
                        skip_suffixes=("skip.example",))
    # старые «грязные» записи из state/ручных списков тоже фильтруются
    core.state["learned"]["bad domain"] = {"ts": NOW, "oks": 0}
    core.state["hopeless"]["skip.example"] = NOW + 9999
    core.save_state()
    (t / "vpn").mkdir(parents=True, exist_ok=True)
    (t / "vpn" / "manual-domains.txt").write_text(
        "manual.example\nbad domain\n", encoding="utf-8"
    )
    write_events(t, [
        {"event": "both_fail", "dst": "198.51.100.7:443", "domain": "skip.example"},
        {"event": "both_fail", "dst": "198.51.100.8:443", "domain": "bad domain; id"},
        {"event": "tunnel_ok", "dst": "198.51.100.9:443", "domain": "good.example"},
    ])
    core.run(now=NOW, tunnel_healthy=True)
    assert "good.example" in core.state["learned"]
    assert "skip.example" not in core.state["hopeless"]
    assert "bad domain; id" not in core.state["learned"]
    assert "bad domain" not in core.state["learned"]
    domains = read_domains(t)
    assert "good.example" in domains and "manual.example" in domains
    assert "bad domain" not in domains
    hop = (t / "vpn" / "hopeless.txt").read_text(encoding="utf-8").splitlines()
    assert "skip.example" not in hop and "bad domain; id" not in hop


def test_both_fail_hopeless_only_when_tunnel_healthy(tmp_path):
    core, t = make_core(tmp_path)
    write_events(t, [{"event": "both_fail", "dst": "203.0.113.20:443", "domain": "dead.example"}])
    core.run(now=NOW, tunnel_healthy=False)
    assert "dead.example" not in core.state["hopeless"]
    core.run(now=NOW + 1, tunnel_healthy=True)
    # событие уже прочитано (offset), поэтому специально добавим новое
    write_events(t, [{"event": "both_fail", "dst": "203.0.113.21:443", "domain": "dead2.example"}])
    core.run(now=NOW + 2, tunnel_healthy=True)
    assert "dead2.example" in core.state["hopeless"]
    hop = (t / "vpn" / "hopeless.txt").read_text(encoding="utf-8").splitlines()
    assert hop == ["dead2.example"]
    # протухание TTL 24ч
    core.run(now=NOW + 2 + 86400 + 1, tunnel_healthy=False)
    assert "dead2.example" not in core.state["hopeless"]


def test_ttl_expiry_and_limit(tmp_path):
    core, t = make_core(tmp_path, max_targets=3)
    write_events(t, [
        {"event": "tunnel_ok", "dst": f"203.0.113.{i}:443", "domain": f"d{i}.example"}
        for i in range(1, 5)
    ])
    core.run(now=NOW, tunnel_healthy=False)
    assert len(core.state["learned"]) == 3
    assert "d1.example" not in core.state["learned"]  # самый старый вытеснен
    core.run(now=NOW + 21601, tunnel_healthy=False)
    assert core.state["learned"] == {}


def test_ip_only_and_manual_lists_and_nft(tmp_path):
    core, t = make_core(tmp_path)
    (t / "vpn").mkdir(parents=True, exist_ok=True)
    (t / "vpn" / "manual-domains.txt").write_text("# ручной\nmanual.example\n", encoding="utf-8")
    (t / "vpn" / "manual-ips.txt").write_text("198.51.100.7\n", encoding="utf-8")
    write_events(t, [
        {"event": "tunnel_ok", "dst": "203.0.113.30:443", "domain": None},
        {"event": "tunnel_ok", "dst": "203.0.113.31:443", "domain": "learned.example"},
    ])
    core.run(now=NOW, tunnel_healthy=False)
    assert "203.0.113.30" in core.state["learned_ips"]
    assert set(read_domains(t)) == {"manual.example", "learned.example"}
    log = nft_log(core)
    assert "vpn_learned_ip { 198.51.100.7, 203.0.113.30 }" in log
    # ручной IP переживает TTL
    core.run(now=NOW + 4000, tunnel_healthy=False)
    assert "198.51.100.7" in log


def test_events_offset_and_rotation(tmp_path):
    core, t = make_core(tmp_path)
    write_events(t, [{"event": "tunnel_ok", "dst": "203.0.113.40:443", "domain": "a.example"}])
    core.run(now=NOW, tunnel_healthy=False)
    assert core.state["events_offset"] > 0
    write_events(t, [{"event": "tunnel_ok", "dst": "203.0.113.41:443", "domain": "b.example"}])
    core.run(now=NOW + 1, tunnel_healthy=False)
    assert set(read_domains(t)) == {"a.example", "b.example"}
    # «ротация»: файл стал короче offset — читаем заново
    (t / "events.jsonl").write_text(
        json.dumps({"event": "tunnel_ok", "dst": "203.0.113.42:443", "domain": "c.example"}) + "\n",
        encoding="utf-8",
    )
    core.run(now=NOW + 2, tunnel_healthy=False)
    assert "c.example" in core.state["learned"]


def test_endpoints_collected_to_nft_and_nozapret(tmp_path):
    core, t = make_core(tmp_path)
    v = t / "vless"
    v.mkdir(parents=True, exist_ok=True)
    (v / "outbound.json").write_text(json.dumps({"type": "vless", "server": "185.86.147.182", "server_port": 443}), encoding="utf-8")
    (v / "subscription.json").write_text(json.dumps({"entries": [
        {"supported": True, "server": "185.230.142.39", "port": 443},
        {"supported": False, "name": "x"},
    ]}), encoding="utf-8")
    (t / "endpoint").write_text("37.235.244.17\n", encoding="utf-8")
    core.run(now=NOW, tunnel_healthy=False)
    log = nft_log(core)
    for ip in ("185.86.147.182", "185.230.142.39", "37.235.244.17"):
        assert ip in log
    assert "vpn_endpoints {" in log
    assert "add element inet zapret2 nozapret { 185.86.147.182 }" in log
    assert core.state["endpoints_added"] == ["37.235.244.17", "185.86.147.182", "185.230.142.39"]


def test_hostname_endpoint_resolved_for_nft_and_cached(tmp_path, monkeypatch):
    """Hysteria2-домен должен попасть в vpn_endpoints/nozapret как его A-запись."""
    core, t = make_core(tmp_path)
    v = t / "vless"
    v.mkdir(parents=True, exist_ok=True)
    (v / "outbound.json").write_text(json.dumps({
        "type": "hysteria2", "server": "eu125.cdn77.icu", "server_port": 8453,
    }), encoding="utf-8")
    calls = []

    def fake_getaddrinfo(host, *args, **kwargs):
        calls.append(host)
        return [(vc.socket.AF_INET, vc.socket.SOCK_STREAM, 6, "",
                 ("203.0.113.77", 0))]

    monkeypatch.setattr(vc.socket, "getaddrinfo", fake_getaddrinfo)
    core.run(now=NOW, tunnel_healthy=False)
    log = nft_log(core)
    assert "203.0.113.77" in log
    assert "add element inet zapret2 nozapret { 203.0.113.77 }" in log
    assert core.state["endpoints_added"] == ["203.0.113.77"]
    assert calls == ["eu125.cdn77.icu"]
    # в пределах TTL повторно DNS не дёргаем
    core.run(now=NOW + 10, tunnel_healthy=False)
    assert calls == ["eu125.cdn77.icu"]


def test_return_by_direct_probes(tmp_path):
    core, t = make_core(tmp_path)
    core.cfg.probe_returns = True
    core.cfg.wan_if = "enp2s0"  # чтобы проба не пропускалась
    core.cfg.probe_interval = 30
    core.probe_direct = lambda d: True  # type: ignore[method-assign]
    write_events(t, [{"event": "tunnel_ok", "dst": "203.0.113.50:443", "domain": "probe.example"}])
    core.run(now=NOW, tunnel_healthy=False)
    assert "probe.example" in core.state["learned"]
    for i in range(1, 4):
        core.run(now=NOW + i * 31, tunnel_healthy=False)
    assert "probe.example" not in core.state["learned"]
    assert "возврат" in " ".join(core.notes)


def test_direct_probe_fail_resets_oks(tmp_path):
    core, t = make_core(tmp_path)
    core.cfg.probe_returns = True
    core.cfg.wan_if = "enp2s0"
    core.probe_direct = lambda d: False  # type: ignore[method-assign]
    write_events(t, [{"event": "tunnel_ok", "dst": "203.0.113.51:443", "domain": "stay.example"}])
    core.run(now=NOW, tunnel_healthy=False)
    for i in range(1, 4):
        core.run(now=NOW + i * 31, tunnel_healthy=False)
    assert "stay.example" in core.state["learned"]
    assert int(core.state["learned"]["stay.example"]["oks"]) == 0


def test_dns_mode_block_and_direct(tmp_path):
    core, t = make_core(tmp_path)
    conf = t / "dnsmasq.conf"
    conf.write_text("bind-interfaces\nno-resolv\nserver=127.0.0.53\n", encoding="utf-8")
    (t / "vpn").mkdir(parents=True, exist_ok=True)
    (t / "vpn" / "settings.json").write_text('{"dns_mode":"vpn_for_targets"}', encoding="utf-8")
    (t / "vpn" / "manual-domains.txt").write_text("dns.example\n", encoding="utf-8")
    core.run(now=NOW, tunnel_healthy=False)
    text = conf.read_text(encoding="utf-8")
    assert "server=/dns.example/127.0.0.1#5354" in text
    assert "server=127.0.0.53" in text
    assert text.count("# >>> vpn-core dns >>>") == 1
    assert "dnsmasq:" in " ".join(core.notes)
    # повторный прогон идемпотентен
    core.run(now=NOW + 1, tunnel_healthy=False)
    assert conf.read_text(encoding="utf-8") == text
    # возврат на direct — блок убирается
    (t / "vpn" / "settings.json").write_text('{"dns_mode":"direct"}', encoding="utf-8")
    core.run(now=NOW + 2, tunnel_healthy=False)
    text2 = conf.read_text(encoding="utf-8")
    assert "vpn-core dns" not in text2
    assert "server=127.0.0.53" in text2


def test_manual_hopeless_merged_into_output(tmp_path):
    core, t = make_core(tmp_path)
    (t / "manual-hopeless.txt").write_text("# ручной\nmanual-dead.example\n", encoding="utf-8")
    write_events(t, [{"event": "both_fail", "dst": "203.0.113.90:443", "domain": "auto-dead.example"}])
    core.run(now=NOW, tunnel_healthy=True)
    hop = (t / "vpn" / "hopeless.txt").read_text(encoding="utf-8").splitlines()
    assert hop == ["auto-dead.example", "manual-dead.example"]


def test_l4_udp_domain_learn_then_return(tmp_path):
    core, t = make_core(tmp_path, l4_cycle_sec=0, l4_fail_n=2, l4_ok_n=3)
    core.l4_sample_ips = lambda: ["203.0.113.77"]  # type: ignore[method-assign]
    core.l4_dns_map = lambda: {"203.0.113.77": "quic.example"}  # type: ignore[method-assign]
    core.l4_resolve = lambda d: ["203.0.113.78"]  # type: ignore[method-assign]
    seq = iter([(False, True), (True, False), (True, False), (True, False)])
    core.l4_probe = lambda d: next(seq)  # type: ignore[method-assign]
    core.run(now=NOW, tunnel_healthy=False)
    assert "quic.example" not in core.state["learned"]  # 1 цикл < 2
    core.run(now=NOW + 10, tunnel_healthy=False)  # 2-й цикл → проба → learn
    assert core.state["learned"]["quic.example"]["source"] == "l4"
    assert "203.0.113.78" in core.state["learned_ips"]
    assert read_domains(t) == ["quic.example"]
    core.run(now=NOW + 20, tunnel_healthy=False)  # direct ok 1/3
    assert "quic.example" in core.state["learned"]
    core.run(now=NOW + 30, tunnel_healthy=False)  # direct ok 2/3
    core.run(now=NOW + 40, tunnel_healthy=False)  # direct ok 3/3 → возврат
    assert "quic.example" not in core.state["learned"]
    assert "203.0.113.78" not in core.state["learned_ips"]
    assert read_domains(t) == []


def test_l4_pure_ip_after_five_cycles_and_nft(tmp_path):
    core, t = make_core(tmp_path, l4_cycle_sec=0, l4_bare_fail_n=5)
    core.l4_sample_ips = lambda: ["203.0.113.90"]  # type: ignore[method-assign]
    core.l4_dns_map = lambda: {}  # type: ignore[method-assign]
    for i in range(4):
        core.run(now=NOW + i * 10, tunnel_healthy=False)
        assert "203.0.113.90" not in core.state["learned_ips"]
    core.run(now=NOW + 40, tunnel_healthy=False)
    assert core.state["learned_ips"]["203.0.113.90"]["source"] == "l4"
    assert "vpn_learned_ip { 203.0.113.90 }" in nft_log(core)


def test_l4_both_fail_marks_hopeless(tmp_path):
    core, t = make_core(tmp_path, l4_cycle_sec=0, l4_fail_n=2)
    core.l4_sample_ips = lambda: ["203.0.113.91"]  # type: ignore[method-assign]
    core.l4_dns_map = lambda: {"203.0.113.91": "deadquic.example"}  # type: ignore[method-assign]
    core.l4_probe = lambda d: (False, False)  # type: ignore[method-assign]
    core.run(now=NOW, tunnel_healthy=False)
    core.run(now=NOW + 10, tunnel_healthy=False)
    assert "deadquic.example" in core.state["hopeless"]
    assert "deadquic.example" not in core.state["learned"]


def test_relay_learn_requires_confirmations_and_direct_ok_resets(tmp_path):
    core, t = make_core(tmp_path, relay_learn_n=2, relay_hopeless_n=3)
    ev = {"event": "tunnel_ok", "dst": "203.0.113.60:443", "domain": "twice.example"}
    write_events(t, [{"event": "direct_fail", "dst": "203.0.113.60:443", "domain": "twice.example"}, ev])
    core.run(now=NOW, tunnel_healthy=False)
    assert "twice.example" not in core.state["learned"], "одного tunnel_ok недостаточно"
    write_events(t, [ev])
    core.run(now=NOW + 5, tunnel_healthy=False)
    assert "twice.example" in core.state["learned"]
    assert read_domains(t) == ["twice.example"]
    # прямой успех сбрасывает кандидата: 1 tunnel_ok → direct_ok → снова 1 tunnel_ok = не учим
    ev2 = {"event": "tunnel_ok", "dst": "203.0.113.61:443", "domain": "reset.example"}
    write_events(t, [ev2])
    core.run(now=NOW + 10, tunnel_healthy=False)
    assert "reset.example" not in core.state["learned"]
    write_events(t, [{"event": "direct_ok", "dst": "203.0.113.61:443", "domain": "reset.example"}])
    core.run(now=NOW + 11, tunnel_healthy=False)
    write_events(t, [ev2])
    core.run(now=NOW + 12, tunnel_healthy=False)
    assert "reset.example" not in core.state["learned"]
    write_events(t, [ev2])
    core.run(now=NOW + 13, tunnel_healthy=False)
    assert "reset.example" in core.state["learned"]


def test_relay_hopeless_requires_consecutive_both_fail_and_direct_ok_resets(tmp_path):
    core, t = make_core(tmp_path, relay_learn_n=2, relay_hopeless_n=3)
    bf = {"event": "both_fail", "dst": "203.0.113.70:443", "domain": "bad.example"}
    ok = {"event": "direct_ok", "dst": "203.0.113.70:443", "domain": "bad.example"}
    write_events(t, [bf]); core.run(now=NOW, tunnel_healthy=True)
    write_events(t, [bf]); core.run(now=NOW + 5, tunnel_healthy=True)
    assert "bad.example" not in core.state["hopeless"], "2 both_fail недостаточно"
    write_events(t, [ok]); core.run(now=NOW + 10, tunnel_healthy=True)
    write_events(t, [bf]); core.run(now=NOW + 15, tunnel_healthy=True)
    assert "bad.example" not in core.state["hopeless"], "direct_ok должен сбросить счётчик"
    write_events(t, [bf]); core.run(now=NOW + 20, tunnel_healthy=True)
    assert "bad.example" not in core.state["hopeless"]
    write_events(t, [bf]); core.run(now=NOW + 25, tunnel_healthy=True)
    assert "bad.example" in core.state["hopeless"]
    assert (t / "vpn" / "hopeless.txt").read_text(encoding="utf-8").splitlines() == ["bad.example"]
    # при неподтверждённом туннеле both_fail не копит hopeless
    ev = {"event": "both_fail", "dst": "203.0.113.71:443", "domain": "dead2.example"}
    for i in range(4):
        write_events(t, [ev]); core.run(now=NOW + 30 + i, tunnel_healthy=False)
    assert "dead2.example" not in core.state["hopeless"]


def test_settings_override_relay_thresholds(tmp_path):
    core, t = make_core(tmp_path, relay_learn_n=1, relay_hopeless_n=1)
    (t / "vpn").mkdir(parents=True, exist_ok=True)
    (t / "vpn" / "settings.json").write_text(json.dumps({
        "fail_policy": "closed", "dns_mode": "direct",
        "relay_learn_n": 3, "relay_hopeless_n": 2, "ok_n": 2,
    }), encoding="utf-8")
    ev = {"event": "tunnel_ok", "dst": "203.0.113.80:443", "domain": "settings.example"}
    for i in range(2):
        write_events(t, [ev]); core.run(now=NOW + i * 5, tunnel_healthy=False)
        assert "settings.example" not in core.state["learned"]
    write_events(t, [ev]); core.run(now=NOW + 20, tunnel_healthy=False)
    assert "settings.example" in core.state["learned"]
    # ok_n=2 из настроек: два direct_ok возвращают
    write_events(t, [{"event": "direct_ok", "dst": "203.0.113.80:443", "domain": "settings.example"}] * 2)
    core.run(now=NOW + 25, tunnel_healthy=False)
    assert "settings.example" not in core.state["learned"]


def test_extended_core_settings_ttl_limits_l4_skip_suffixes(tmp_path):
    core, t = make_core(tmp_path, relay_learn_n=1, relay_hopeless_n=1)
    (t / "vpn").mkdir(parents=True, exist_ok=True)
    (t / "vpn" / "settings.json").write_text(json.dumps({
        "fail_policy": "closed", "dns_mode": "direct",
        "domain_ttl": 3600, "ip_ttl": 120, "hopeless_ttl": 7200, "max_targets": 8,
        "l4_enabled": False, "l4_cycle_sec": 60, "l4_fail_n": 3,
        "skip_suffixes": ["ignored.example", "cdn.example"],
    }), encoding="utf-8")
    ev = lambda d: {"event": "tunnel_ok", "dst": "203.0.113.90:443", "domain": d}
    write_events(t, [ev("ignored.example"), ev("ignored.example"),
                     ev("normal.example"), ev("normal.example")])
    core.run(now=NOW, tunnel_healthy=False)
    assert "ignored.example" not in core.state["learned"]
    assert "normal.example" in core.state["learned"]
    assert core.cfg.domain_ttl == 3600 and core.cfg.max_targets == 8
    assert core.cfg.l4_enabled is False and core.cfg.l4_cycle_sec == 60
    assert "ignored.example" in core.cfg.skip_suffixes
    # ignored домен не попадает и в hopeless
    write_events(t, [{"event": "both_fail", "dst": "203.0.113.91:443", "domain": "ignored.example"}])
    core.run(now=NOW + 5, tunnel_healthy=True)
    assert "ignored.example" not in core.state["hopeless"]
    # TTL из настроек: через 3601 с normal.example протухает
    core.run(now=NOW + 3601, tunnel_healthy=False)
    assert "normal.example" not in core.state["learned"]


def test_geoip_exclusions_in_core(tmp_path):
    core, t = make_core(tmp_path, relay_learn_n=1, relay_hopeless_n=1, skip_countries=("ru",))
    gdir = t / "vpn" / "geo"
    gdir.mkdir(parents=True, exist_ok=True)
    (gdir / "ru.zone").write_text("203.0.113.0/24\n", encoding="utf-8")
    (t / "vpn" / "settings.json").write_text(json.dumps({
        "skip_countries": ["ru"], "geoip_update_days": 7,
    }), encoding="utf-8")
    assert core.geo_excluded("203.0.113.10") is True
    assert core.geo_excluded("198.51.100.10") is False
    core.state["learned"]["old.example"] = {"ts": NOW, "oks": 0, "last_probe": NOW}
    core.save_state()
    write_events(t, [
        {"event": "tunnel_ok", "dst": "203.0.113.10:443", "domain": "ru.example"},
        {"event": "tunnel_ok", "dst": "203.0.113.11:443", "domain": "old.example"},
    ])
    core.run(now=NOW, tunnel_healthy=False)
    assert "ru.example" not in core.state["learned"]
    assert "old.example" not in core.state["learned"]  # RU IP снимает ранее learned
    write_events(t, [{"event": "both_fail", "dst": "203.0.113.12:443", "domain": "ru2.example"}])
    core.run(now=NOW + 5, tunnel_healthy=True)
    assert "ru2.example" not in core.state["hopeless"]  # RU не хороним
    write_events(t, [{"event": "tunnel_ok", "dst": "198.51.100.20:443", "domain": "foreign.example"}])
    core.run(now=NOW + 10, tunnel_healthy=False)
    assert "foreign.example" in core.state["learned"]  # не-RU учится как раньше
    core.state["learned_ips"]["203.0.113.30"] = {"ts": NOW + 10, "oks": 0}
    core.save_state()
    core.run(now=NOW + 15, tunnel_healthy=False)
    assert "203.0.113.30" not in core.state["learned_ips"]  # RU learned-IP вычищен


def test_run_reloads_state_changed_by_panel(tmp_path):
    """Удаление цели панелью в SQLite не затирается циклом ядра."""
    core, t = make_core(tmp_path)
    write_events(t, [{"event": "tunnel_ok", "dst": "203.0.113.50:443", "domain": "keep.example"}])
    core.run(now=NOW, tunnel_healthy=False)
    assert core.storage == "sqlite" and "keep.example" in core.state["learned"]
    conn = sqlite3.connect(core.cfg.db_path)
    try:
        conn.execute(
            "DELETE FROM vpn_core_targets WHERE kind = 'learned_domain' AND value = ?",
            ("keep.example",),
        )
        conn.commit()
    finally:
        conn.close()
    core.run(now=NOW + 1, tunnel_healthy=False)
    assert "keep.example" not in core.state["learned"]
    assert read_domains(t) == []


def _make_db(tmp_path: Path) -> Path:
    from app import db as app_db

    db_path = tmp_path / "zapret2.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        app_db.init_schema(conn)
    finally:
        conn.close()
    return db_path


def test_db_state_roundtrip_and_panel_remove(tmp_path, monkeypatch):
    from app import vpn_lists

    db_path = _make_db(tmp_path)
    core, t = make_core(tmp_path, db_path=str(db_path),
                        relay_learn_n=1, relay_hopeless_n=1)
    write_events(t, [
        {"event": "tunnel_ok", "dst": "203.0.113.100:443", "domain": "db.example"},
        {"event": "both_fail", "dst": "203.0.113.101:443", "domain": "dead-db.example"},
    ])
    core.run(now=NOW, tunnel_healthy=True)
    assert core.storage == "sqlite"
    assert "db.example" in core.state["learned"]
    assert "dead-db.example" in core.state["hopeless"]
    assert not (t / "vpn" / "state.json").exists()
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = {
            (r["kind"], r["value"]) for r in conn.execute(
                "SELECT kind, value FROM vpn_core_targets"
            )
        }
        assert ("learned_domain", "db.example") in rows
        assert ("hopeless", "dead-db.example") in rows
        event_offset = conn.execute(
            "SELECT value_json FROM vpn_core_runtime WHERE key = 'events_offset'"
        ).fetchone()[0]
        assert int(event_offset) > 0
    finally:
        conn.close()

    # «панель» удаляет learned-цель из SQLite; следующий тик vpn-core её не воскрешает
    monkeypatch.setenv("VPN_LISTS_DB_PATH", str(db_path))
    assert vpn_lists.remove_entry("learned", "db.example")["removed"] is True
    core.run(now=NOW + 1, tunnel_healthy=False)
    assert "db.example" not in core.state["learned"]
    listed = vpn_lists.load_lists(now=NOW + 1)
    assert [x["value"] for x in listed["learned"]] == []
    assert [x["value"] for x in listed["hopeless"]] == ["dead-db.example"]


def test_db_state_pending_l4_and_runtime_roundtrip(tmp_path):
    db_path = _make_db(tmp_path)
    core, t = make_core(tmp_path, db_path=str(db_path), relay_learn_n=2)
    write_events(t, [
        {"event": "tunnel_ok", "dst": "203.0.113.110:443", "domain": "pending.example"},
    ])
    core.run(now=NOW, tunnel_healthy=False)
    assert "pending.example" in core.state["pending_learn"]
    # новый экземпляр ядра читает pending/offset из SQLite, второй успех учит
    core2, t2 = make_core(tmp_path, db_path=str(db_path), relay_learn_n=2)
    assert "pending.example" in core2.state["pending_learn"]
    assert core2.storage == "sqlite"
    write_events(t2, [
        {"event": "tunnel_ok", "dst": "203.0.113.110:443", "domain": "pending.example"},
    ])
    core2.run(now=NOW + 5, tunnel_healthy=False)
    assert "pending.example" in core2.state["learned"]
    assert core2.state["learned"]["pending.example"]["ts"] == NOW + 5


def test_db_error_does_not_fall_back_to_state_file(tmp_path):
    db_path = _make_db(tmp_path)
    core, t = make_core(tmp_path, db_path=str(db_path))
    state_path = t / "vpn" / "state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({"learned": {"stale.example": {"ts": NOW}}}), encoding="utf-8")
    before = state_path.read_text(encoding="utf-8")

    def broken_connect():
        raise sqlite3.OperationalError("database is locked")

    core._db_connect = broken_connect  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="SQLite state"):
        core.run(now=NOW, tunnel_healthy=False)
    assert core.storage == "sqlite"
    assert state_path.read_text(encoding="utf-8") == before
    assert "stale.example" not in core.state["learned"]

    # ошибка SQL-запроса при живом подключении — тоже error, не fallback
    core2, _ = make_core(tmp_path, db_path=str(db_path))
    class BadConn:
        def execute(self, *a, **k):
            raise sqlite3.OperationalError("disk I/O error")
        def close(self):
            pass
    core2._db_connect = lambda: BadConn()  # type: ignore[method-assign]
    assert core2._db_status() == "error"
    with pytest.raises(RuntimeError, match="SQLite state"):
        core2._load_state()


def test_db_tables_without_marker_raise_no_file_fallback(tmp_path):
    db_path = tmp_path / "empty.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE vpn_core_runtime(key TEXT PRIMARY KEY, value_json TEXT, updated_at TEXT)")
    conn.execute("CREATE TABLE vpn_core_targets(kind TEXT, value TEXT)")
    conn.commit()
    conn.close()
    (tmp_path / "vpn").mkdir(parents=True, exist_ok=True)
    (tmp_path / "vpn" / "state.json").write_text(
        json.dumps({"learned": {"legacy.example": {"ts": NOW, "oks": 0, "last_probe": NOW}}}),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="SQLite state"):
        make_core(tmp_path, db_path=str(db_path))
    with pytest.raises(RuntimeError, match="SQLite state"):
        make_core(tmp_path, db_path=str(tmp_path / "missing.sqlite3"))
