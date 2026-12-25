"""Покрытие app/config_schema.py и app/awg_update.py."""
from __future__ import annotations

import threading
import time

import pytest

from app import awg_update
from app import config_schema as cs
from app.awg_update import AwgUpdateError
from app.config_model import ParamEntry


def entry(name: str, value: str, active: bool = True) -> ParamEntry:
    return ParamEntry(name=name, start=0, end=1, active=active, value=value)


# --- config_schema ----------------------------------------------------------

def test_infer_type_and_param_meta():
    assert cs._infer_type("0") == "bool"
    assert cs._infer_type("1") == "bool"
    assert cs._infer_type("0x1A") == "hex"
    assert cs._infer_type("0xZZ") == "string"
    assert cs._infer_type("-42") == "int"
    assert cs._infer_type("hello") == "string"

    unknown = cs.param_meta("MY_UNKNOWN", entry("MY_UNKNOWN", "1"))
    assert unknown["group"] == "other" and unknown["type"] == "bool"
    assert unknown["label"] == "MY_UNKNOWN" and unknown["can_disable"] is True
    assert unknown["hint"] == ""

    known = cs.param_meta("FWTYPE", entry("FWTYPE", "nftables"))
    assert known["group"] == "general" and known["type"] == "enum"
    assert known["can_disable"] is False  # required

    required = cs.param_meta("NFQWS2_OPT", entry("NFQWS2_OPT", "--filter-tcp=80"))
    assert required["can_disable"] is False

    # известный тип, но без required — можно отключать
    flow = cs.param_meta("FLOWOFFLOAD", entry("FLOWOFFLOAD", "none"))
    assert flow["can_disable"] is True and flow["options"][0] == "donttouch"


def test_validate_value_bool_int_hex_enum():
    with pytest.raises(cs.SchemaError, match="0 или 1"):
        cs.validate_value("FLAG", "yes", {"type": "bool"})
    assert cs.validate_value("FLAG", "1", {"type": "bool"}) == "1"

    with pytest.raises(cs.SchemaError, match="целое число"):
        cs.validate_value("NUM", "abc", {"type": "int"})
    with pytest.raises(cs.SchemaError, match="минимум 1"):
        cs.validate_value("NUM", "0", {"type": "int", "min": 1, "max": 5})
    with pytest.raises(cs.SchemaError, match="максимум 5"):
        cs.validate_value("NUM", "9", {"type": "int", "min": 1, "max": 5})
    assert cs.validate_value("NUM", "3", {"type": "int", "min": 1, "max": 5}) == "3"

    with pytest.raises(cs.SchemaError, match="hex"):
        cs.validate_value("H", "123", {"type": "hex"})
    with pytest.raises(cs.SchemaError, match="hex"):
        cs.validate_value("H", "0xGG", {"type": "hex"})
    assert cs.validate_value("H", "0x40000000", {"type": "hex"}) == "0x40000000"

    with pytest.raises(cs.SchemaError, match="недопустимое значение"):
        cs.validate_value("ENUM", "bad", {"type": "enum", "options": ["a", "b"]})
    assert cs.validate_value("ENUM", "a", {"type": "enum", "options": ["a", "b"]}) == "a"


def test_validate_value_ports():
    meta = {"type": "ports"}
    assert cs.validate_value("P", "", meta) == ""
    assert cs.validate_value("P", "80,443,8000-8100", meta) == "80,443,8000-8100"
    with pytest.raises(cs.SchemaError, match="список портов"):
        cs.validate_value("P", "80,,443", meta)
    with pytest.raises(cs.SchemaError, match="диапазон"):
        cs.validate_value("P", "80-443-1", meta)
    with pytest.raises(cs.SchemaError, match="вне 1..65535"):
        cs.validate_value("P", "70000-70001", meta)
    with pytest.raises(cs.SchemaError, match="вне 1..65535"):
        cs.validate_value("P", "500-400", meta)
    with pytest.raises(cs.SchemaError, match="список портов"):
        cs.validate_value("P", "abc", meta)
    with pytest.raises(cs.SchemaError, match="порт вне диапазона"):
        cs.validate_value("P", "70000", meta)


def test_validate_value_textarea_raw_and_string():
    with pytest.raises(cs.SchemaError, match="слишком большой"):
        cs.validate_value("T", "a" * 200_001, {"type": "textarea"})
    with pytest.raises(cs.SchemaError, match="управляющие"):
        cs.validate_value("T", "a\x00b", {"type": "textarea"})
    with pytest.raises(cs.SchemaError, match="управляющие"):
        cs.validate_value("T", "a\rb", {"type": "textarea"})
    with pytest.raises(cs.SchemaError, match="подстановка команд"):
        cs.validate_value("T", "--filter `id`", {"type": "textarea"})
    with pytest.raises(cs.SchemaError, match="подстановка команд"):
        cs.validate_value("T", "--filter $(id)", {"type": "textarea"})
    assert cs.validate_value("T", "--filter-tcp=80", {"type": "textarea"}) == "--filter-tcp=80"

    with pytest.raises(cs.SchemaError, match="слишком длинное"):
        cs.validate_value("R", "x" * 4097, {"type": "raw"})
    with pytest.raises(cs.SchemaError, match="перевод строки"):
        cs.validate_value("R", "a\nb", {"type": "raw"})
    assert cs.validate_value("R", "ok", {"type": "raw"}) == "ok"

    with pytest.raises(cs.SchemaError, match="слишком длинное"):
        cs.validate_value("S", "x" * 4097, {"type": "string"})
    with pytest.raises(cs.SchemaError, match="перевод строки"):
        cs.validate_value("S", "a\rb", {"type": "string"})
    with pytest.raises(cs.SchemaError, match="подстановка команд"):
        cs.validate_value("S", "`id`", {"type": "string"})
    with pytest.raises(cs.SchemaError, match="подстановка команд"):
        cs.validate_value("S", "$(id)", {"type": "string"})
    assert cs.validate_value("S", "eth0", {"type": "string"}) == "eth0"


# --- awg_update -------------------------------------------------------------

class StubControl:
    def __init__(self, result: str = "", exc: Exception | None = None):
        self.result = result
        self.exc = exc
        self.calls: list[tuple[str, list[str]]] = []

    def run_host(self, tool, args, timeout=None):
        self.calls.append((tool, list(args)))
        if self.exc is not None:
            raise self.exc
        return self.result


def test_awg_validators():
    assert awg_update._validate_tag(None, "x") is None
    assert awg_update._validate_tag("   ", "x") is None
    with pytest.raises(AwgUpdateError, match="Некорректный тег"):
        awg_update._validate_tag(123, "x")  # type: ignore[arg-type]
    with pytest.raises(AwgUpdateError, match="Некорректный тег"):
        awg_update._validate_tag("v1", "x")
    assert awg_update._validate_sha256(None, "x") is None
    assert awg_update._validate_sha256("  ", "x") is None
    with pytest.raises(AwgUpdateError, match="Некорректный sha256"):
        awg_update._validate_sha256(123, "x")  # type: ignore[arg-type]
    with pytest.raises(AwgUpdateError, match="Некорректный sha256"):
        awg_update._validate_sha256("zz", "x")
    assert awg_update._validate_sha256("A" * 64, "x") == "a" * 64


def test_awg_fetch_and_tools_release(monkeypatch):
    seen = {}

    def fake_request(url, **kwargs):
        seen["url"] = url
        seen["kwargs"] = kwargs
        return {"ok": True}

    monkeypatch.setattr(awg_update, "_github_request", fake_request)
    assert awg_update._fetch_json("https://api/x", 3.0) == {"ok": True}
    assert seen["url"] == "https://api/x" and seen["kwargs"]["error_cls"] is AwgUpdateError
    assert seen["kwargs"]["timeout"] == 3.0

    monkeypatch.setattr(awg_update, "_fetch_json", lambda url, timeout=10.0: "not a dict")
    with pytest.raises(AwgUpdateError, match="неожиданный ответ"):
        awg_update._tools_release()

    monkeypatch.setattr(awg_update, "_fetch_json",
                        lambda url, timeout=10.0: {"tag_name": "bad tag", "assets": []})
    with pytest.raises(AwgUpdateError, match="Некорректный тег amneziawg-tools"):
        awg_update._tools_release()

    monkeypatch.setattr(
        awg_update, "_fetch_json",
        lambda url, timeout=10.0: {
            "tag_name": "v3.1.20261201",
            "assets": ["junk", {"name": "other.zip", "size": 1},
                       {"name": awg_update.TOOLS_ASSET, "size": 123,
                        "digest": "sha256:" + "A" * 64}],
        },
    )
    release = awg_update._tools_release()
    assert release == {"tag": "v3.1.20261201", "sha256": "a" * 64, "size": 123}

    monkeypatch.setattr(
        awg_update, "_fetch_json",
        lambda url, timeout=10.0: {"tag_name": "v3.1.20261201", "assets": []},
    )
    assert awg_update._tools_release()["sha256"] == ""


def test_awg_go_latest_tag(monkeypatch):
    monkeypatch.setattr(
        awg_update, "_fetch_json",
        lambda url, timeout=10.0: [
            "junk", {"name": ""}, {"name": "v1.0"}, {"name": "v3.1.20260101"},
            {"name": "v3.1.20261201"}, {"name": "v2.9.0"},
        ],
    )
    assert awg_update._go_latest_tag() == "v3.1.20261201"

    monkeypatch.setattr(awg_update, "_fetch_json", lambda url, timeout=10.0: {"not": "list"})
    with pytest.raises(AwgUpdateError, match="не найдено тегов"):
        awg_update._go_latest_tag()

    monkeypatch.setattr(awg_update, "_fetch_json",
                        lambda url, timeout=10.0: [{"name": "not-a-tag"}, "x"])
    with pytest.raises(AwgUpdateError, match="не найдено тегов"):
        awg_update._go_latest_tag()


def test_awg_updater_log_missing_and_run_exception(tmp_path):
    control = StubControl(exc=RuntimeError("нет nsenter"))
    updater = awg_update.AwgUpdater(control, log_path=tmp_path / "missing.log")
    status = updater.status()
    assert status["log"] == "" and status["running"] is False
    assert isinstance(status["script"], bool)

    updater.start(None, "v3.1.20260902", None)
    deadline = time.time() + 5
    while time.time() < deadline and updater.status()["running"]:
        time.sleep(0.02)
    status = updater.status()
    assert status["result"] == "failed" and "нет nsenter" in str(status["error"])
    assert control.calls and control.calls[-1][1][-2:] == ["--go-tag", "v3.1.20260902"]


def test_awg_updater_rejects_concurrent_start(tmp_path):
    gate = threading.Event()
    updater = awg_update.AwgUpdater(StubControl(), log_path=tmp_path / "x.log")

    def slow_run(tools_tag, go_tag, tools_sha):
        gate.wait(1.0)

    updater._run = slow_run  # type: ignore[method-assign]
    result = updater.start("v3.1.20260901", None, "b" * 64)
    assert result["started"] is True
    with pytest.raises(AwgUpdateError, match="уже выполняется"):
        updater.start("v3.1.20260901", None, "b" * 64)
    gate.set()
