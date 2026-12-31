"""Ветки валидации и суммирования стратегий (app/strategies.py)."""
from __future__ import annotations

import pytest

from app.strategies import (
    Strategy,
    StrategyError,
    StrategySet,
    _parse_port_intervals,
    _trim_blank,
    merge_ports,
    serialize_strategy_set,
    summarize,
    validate_global_lines,
    validate_port_spec,
    validate_strategy_lines,
)


def test_trim_and_validate_strategy_lines_edges():
    assert _trim_blank(["", "  ", "--a=1", "  "]) == ["--a=1"]
    assert _trim_blank([]) == []

    validate_strategy_lines(["", "  ", "--filter-tcp=443"])
    with pytest.raises(StrategyError):
        validate_strategy_lines([])
    with pytest.raises(StrategyError):
        validate_strategy_lines(["--filter-tcp=443"] * 5001)
    with pytest.raises(StrategyError):
        validate_strategy_lines(["--new"])
    with pytest.raises(StrategyError):
        validate_strategy_lines(["not-a-option"])
    with pytest.raises(StrategyError):
        validate_strategy_lines(["--filter-tcp=443 `id`"])
    with pytest.raises(StrategyError):
        validate_strategy_lines(["--filter-tcp=$(id)"])


def test_validate_global_lines_and_serialize_limits():
    validate_global_lines(["", "--lua-init=@x.lua"])
    with pytest.raises(StrategyError):
        validate_global_lines(["--new"])
    with pytest.raises(StrategyError):
        validate_global_lines(["`id`"])
    with pytest.raises(StrategyError):
        validate_global_lines(["$(id)"])
    with pytest.raises(StrategyError):
        serialize_strategy_set(
            StrategySet(strategies=[Strategy("s", ["--a=1"]) for _ in range(501)])
        )


def test_summarize_and_ports_edges():
    info = summarize(Strategy("s", [
        "--filter-tcp=443",
        "--hostlist=lists/a.txt",
        "--ipset=lists/ip.txt",
        "--lua-desync=fake:repeats=2",
        "--out-range=-d10",
        "--payload=tls",
    ]))
    assert info["ipsets"] == 1
    assert info["out_range"] == "-d10"
    assert info["payload"] == "tls"

    assert _parse_port_intervals("8443-443, 80") == [(443, 8443), (80, 80)]
    assert merge_ports("", "") == ""
    assert validate_port_spec("") == ""
