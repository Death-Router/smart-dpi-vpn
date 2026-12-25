"""Тесты реестра длительных операций и журнала команд."""
from __future__ import annotations

import subprocess
import uuid

import pytest

from app import control
from app import operations as ops
from app.control import ControlError, ServiceControl, Settings


def _oid() -> str:
    return "op-" + uuid.uuid4().hex[:16]


@pytest.fixture(autouse=True)
def _clean_ops():
    with ops._lock:
        ops._ops.clear()
    yield
    with ops._lock:
        ops._ops.clear()


def _settings(mode: str = "systemctl") -> Settings:
    return Settings(
        service="zapret2",
        mode=mode,
        nsenter_target="1",
        timeout=5.0,
        bin_path="/x",
    )


def test_operation_id_validation():
    assert ops.is_valid_operation_id("op-12345678")
    assert ops.is_valid_operation_id("A_b-1234")
    for bad in (None, "", "short", "with space 123", "a" * 65, "op/12345678"):
        assert not ops.is_valid_operation_id(bad)


def test_operation_lifecycle_log_and_commands():
    oid = _oid()
    ops.start_operation(oid, "POST /api/test")
    token = ops.set_current_operation(oid)
    try:
        assert ops.current_operation_id() == oid
        ops.log_operation("шаг 1")
        ops.log_operation("многострочно\nвторая")
        ops.log_command_start("systemctl", ["restart", "zapret2"])
        ops.log_command_result(0, "ok\n", "", 12.4)
        ops.log_command_result(0, "", "", None)
        ops.log_command_error("boom", 5)
    finally:
        ops.reset_current_operation(token)

    assert ops.current_operation_id() is None
    ops.log_operation("вне операции")
    snap = ops.get_operation(oid)
    assert snap is not None
    assert snap["id"] == oid
    assert snap["label"] == "POST /api/test"
    assert snap["status"] == "running"
    assert snap["running"] is True
    assert snap["finished_at"] is None
    assert snap["error"] is None
    texts = [entry["text"] for entry in snap["log"]]
    assert texts[0] == "▶ POST /api/test"
    assert "шаг 1" in texts
    assert "многострочно" in texts and "вторая" in texts
    assert "$ systemctl restart zapret2" in texts
    assert "✓ exit 0 · 12 мс" in texts
    assert "  ok" in texts
    assert "✖ boom · 5 мс" in texts
    assert "вне операции" not in texts

    ops.finish_operation(oid, "done")
    snap = ops.get_operation(oid)
    assert snap["status"] == "done"
    assert snap["running"] is False
    assert snap["finished_at"] is not None
    count = len(snap["log"])
    ops.finish_operation(oid, "error", "поздняя ошибка")
    assert ops.get_operation(oid)["status"] == "done"
    token = ops.set_current_operation(oid)
    try:
        ops.log_operation("после завершения")
    finally:
        ops.reset_current_operation(token)
    assert len(ops.get_operation(oid)["log"]) == count
    assert ops.get_operation("missing-op-id") is None
    ops.finish_operation("missing-op-id")
    ops.log_operation("без контекста")
    ops.log_command_start("tool", ["arg"])
    ops.log_command_result(0, "x")
    ops.log_command_error("x")

    # без подписи и с ошибкой в finish_operation
    oid2 = _oid()
    ops.start_operation(oid2)
    assert ops.get_operation(oid2)["log"][0]["text"] == "▶ операция запущена"
    ops.finish_operation(oid2, "error", "упало")
    snap2 = ops.get_operation(oid2)
    assert snap2["status"] == "error"
    assert snap2["error"] == "упало"


def test_operation_redacts_secrets_and_limits_output(monkeypatch):
    oid = _oid()
    ops.start_operation(oid, "test")
    token = ops.set_current_operation(oid)
    secret_url = "https://sub.example/secret-token?x=1"
    secret_uuid = "12345678-1234-1234-1234-123456789abc"
    secret_token = "A" * 40
    try:
        ops.log_operation(
            f"url {secret_url} uuid {secret_uuid} token {secret_token}\x1b[31m red"
        )
        ops.log_operation("x" * 500)
        ops.log_command_start(
            "bash", ["-c", "echo 'hello world'", "", "x" * 200]
        )
        monkeypatch.setattr(ops, "MAX_OUTPUT_LINES", 2)
        ops.log_command_result(1, "line1\nline2\nline3\n", "err line", 3.5)
        ops.log_command_result(0, "\x1b[32mok\x1b[0m", "", 0.4)
    finally:
        ops.reset_current_operation(token)

    snap = ops.get_operation(oid)
    all_text = "\n".join(entry["text"] for entry in snap["log"])
    assert secret_url not in all_text
    assert secret_uuid not in all_text
    assert secret_token not in all_text
    assert "\x1b" not in all_text
    assert "<url>" in all_text and "<uuid>" in all_text and "<token>" in all_text
    assert "…" in all_text
    assert '$ bash -c "echo \'hello world\'" \'\' ' in all_text
    assert "✖ exit 1 · 3 мс" in all_text
    assert "… ещё 2 строк" in all_text
    assert "  line3" in all_text and "  err line" in all_text
    assert "✓ exit 0" in all_text and "  ok" in all_text


def test_operation_registry_limits(monkeypatch):
    monkeypatch.setattr(ops, "MAX_LOG_LINES", 3)
    oid = _oid()
    ops.start_operation(oid, "label")
    token = ops.set_current_operation(oid)
    try:
        for i in range(5):
            ops.log_operation(f"line {i}")
    finally:
        ops.reset_current_operation(token)
    snap = ops.get_operation(oid)
    assert [x["text"] for x in snap["log"]] == ["line 2", "line 3", "line 4"]

    # TTL: завершённая операция исчезает
    monkeypatch.setattr(ops, "OPERATION_TTL", -1.0)
    expired = _oid()
    ops.start_operation(expired, "old")
    ops.finish_operation(expired, "done")
    assert ops.get_operation(expired) is None
    monkeypatch.setattr(ops, "OPERATION_TTL", 600.0)

    # лимит реестра: вытесняется самая старая завершённая
    with ops._lock:
        ops._ops.clear()
    monkeypatch.setattr(ops, "MAX_OPERATIONS", 2)
    ids = [_oid() for _ in range(3)]
    for item in ids:
        ops.start_operation(item, "x")
        ops.finish_operation(item, "done")
    assert ops.get_operation(ids[0]) is None
    assert ops.get_operation(ids[1]) is not None
    assert ops.get_operation(ids[2]) is not None

    # все заняты выполняющимися — вытесняется самая старая
    with ops._lock:
        ops._ops.clear()
    for item in ids:
        ops.start_operation(item, "run")
    assert ops.get_operation(ids[0]) is None
    assert ops.get_operation(ids[2]) is not None


def test_control_run_logs_commands_in_operation(monkeypatch):
    oid = _oid()
    ops.start_operation(oid, "test")
    token = ops.set_current_operation(oid)
    try:
        ctl = ServiceControl(_settings("systemctl"))
        monkeypatch.setattr(
            control.subprocess,
            "run",
            lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0, "ok\n", ""),
        )
        assert ctl._run(["restart", "zapret2"], tool="systemctl").returncode == 0

        def fail(exc):
            def run(*args, **kwargs):
                raise exc

            return run

        monkeypatch.setattr(control.subprocess, "run", fail(FileNotFoundError("no")))
        with pytest.raises(ControlError, match="Не найден исполняемый файл"):
            ctl._run(["restart", "zapret2"], tool="systemctl")

        monkeypatch.setattr(
            control.subprocess, "run", fail(subprocess.TimeoutExpired("cmd", 5))
        )
        with pytest.raises(ControlError, match="не завершилась"):
            ctl._run(["restart", "zapret2"], tool="systemctl")

        monkeypatch.setattr(control.subprocess, "run", fail(OSError("denied")))
        with pytest.raises(ControlError, match="Не удалось выполнить"):
            ctl._run(["restart", "zapret2"], tool="systemctl")

        mock = ServiceControl(_settings("mock"))
        with pytest.raises(ControlError, match="mock-режим"):
            mock._run(["status"], tool="systemctl")
    finally:
        ops.reset_current_operation(token)
    snap = ops.get_operation(oid)
    all_text = "\n".join(entry["text"] for entry in snap["log"])
    assert "$ systemctl restart zapret2" in all_text
    assert "✓ exit 0" in all_text
    assert "  ok" in all_text
    assert "Не найден исполняемый файл" in all_text
    assert "не завершилась" in all_text
    assert "Не удалось выполнить" in all_text
    assert "mock-режим не выполняет команды" in all_text
