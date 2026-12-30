import base64

import pytest
from fastapi.testclient import TestClient

from app import main
from app.config_model import encode_assignment
from app.config_schema import SchemaError, validate_value
from app.config_store import ConfigStore
from app.strategies import (
    Strategy,
    StrategyError,
    StrategySet,
    serialize_strategy_set,
    validate_global_lines,
    validate_port_spec,
    validate_strategy_lines,
)


def _auth_header(user: str = "admin", password: str = "test-password-123") -> dict:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


@pytest.mark.parametrize(
    "bad_name",
    [
        "$(touch /tmp/pwn)",
        "`id`",
        "bad$HOME",
        "line1\nline2",
        "line1\rline2",
        "null\x00byte",
    ],
)
def test_strategy_name_rejects_shell_injection(bad_name):
    data = StrategySet(
        strategies=[Strategy(name=bad_name, lines=["--filter-tcp=443"])]
    )
    with pytest.raises(StrategyError):
        serialize_strategy_set(data)


@pytest.mark.parametrize(
    "bad_line",
    [
        "--filter-tcp=443\n--new",
        "--filter-tcp=443\r--extra",
        "--filter-tcp=443\x00",
    ],
)
def test_strategy_and_global_lines_reject_embedded_newlines(bad_line):
    with pytest.raises(StrategyError):
        validate_strategy_lines([bad_line])
    with pytest.raises(StrategyError):
        validate_global_lines([bad_line])


def test_encode_assignment_escapes_backticks_and_dollars_in_multiline():
    encoded = encode_assignment("NFQWS2_OPT", "--a=`id`\n--b=$(id)\n--c=$VAR")
    assert "\\`id\\`" in encoded
    assert "\\$(id)" in encoded
    assert "\\$VAR" in encoded


def test_config_schema_blocks_command_substitution_in_non_raw_fields():
    with pytest.raises(SchemaError):
        validate_value("IPSET_HOOK", "$(touch /tmp/pwn)", {"type": "string"})
    with pytest.raises(SchemaError):
        validate_value("IPSET_HOOK", "`id`", {"type": "string"})
    with pytest.raises(SchemaError):
        validate_value("NFQWS2_OPT", "$(id)", {"type": "textarea"})
    # raw-параметры по-прежнему допускают shell-выражения из config.default
    assert (
        validate_value(
            "NFQWS2_TCP_PKT_OUT",
            "$((6+$AUTOHOSTLIST_RETRANS_THRESHOLD))",
            {"type": "raw"},
        )
        == "$((6+$AUTOHOSTLIST_RETRANS_THRESHOLD))"
    )


@pytest.mark.parametrize(
    "bad_port",
    ["80;id", "$(id)", "80\n443", "0", "70000", "80-443-8080", "8_0", "+80"],
)
def test_validate_port_spec_rejects_invalid_and_injection(bad_port):
    with pytest.raises(StrategyError):
        validate_port_spec(bad_port)


def test_validate_port_spec_accepts_valid():
    assert validate_port_spec("80, 443, 8000-8100") == "80,443,8000-8100"
    assert validate_port_spec("") == ""


def test_strategies_endpoint_rejects_injected_ports_and_name(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    cfg.write_text(
        'NFQWS2_PORTS_TCP=80,443\nNFQWS2_PORTS_UDP=443\nNFQWS2_OPT="--filter-tcp=443"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(main, "config_store", ConfigStore(str(cfg)))

    with TestClient(main.app) as client:
        bad_ports = client.put(
            "/api/strategies",
            json={
                "strategies": [{"name": "ok", "lines": ["--filter-tcp=443"]}],
                "ports": {"tcp": "80;touch /tmp/pwn"},
                "merge_ports": False,
                "validate": False,
            },
            headers=_auth_header(),
        )
        assert bad_ports.status_code == 400

        bad_name = client.put(
            "/api/strategies",
            json={
                "strategies": [
                    {"name": "$(touch /tmp/pwn)", "lines": ["--filter-tcp=443"]}
                ],
                "validate": False,
            },
            headers=_auth_header(),
        )
        assert bad_name.status_code == 400
