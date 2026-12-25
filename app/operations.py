"""Реестр длительных операций панели и журнал выполняемых host-команд.

Фронтенд передаёт X-Operation-Id для отслеживаемых запросов. Middleware
открывает операцию, а control._run пишет в её журнал запускаемые команды
(без секретов) и результат. Пока запрос не завершился, UI опрашивает
GET /api/operations/{id} и показывает небольшое окно с логом.
"""
from __future__ import annotations

import contextvars
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

MAX_OPERATIONS = 64
MAX_LOG_LINES = 300
OPERATION_TTL = 600.0
MAX_LINE_LEN = 400
MAX_OUTPUT_LINES = 20
MAX_ARG_LEN = 160

_OP_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_URL_RE = re.compile(r"\b(?:https?|vless|hysteria2?|vmess|ss)://[^\s'\"<>]+", re.I)
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_TOKEN_RE = re.compile(r"\b[A-Za-z0-9_+=-]{32,}\b")


@dataclass
class Operation:
    id: str
    label: str
    status: str = "running"
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    error: str | None = None
    log: list[dict[str, Any]] = field(default_factory=list)


_ops: dict[str, Operation] = {}
_lock = threading.RLock()
_current_op: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "smart_dpi_operation", default=None
)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="milliseconds")


def _clip(text: str, limit: int = MAX_LINE_LEN) -> str:
    text = str(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _redact(text: str) -> str:
    value = _ANSI_RE.sub("", str(text or ""))
    value = value.replace("\r", "").replace("\x00", "")
    value = _URL_RE.sub("<url>", value)
    value = _UUID_RE.sub("<uuid>", value)
    value = _TOKEN_RE.sub("<token>", value)
    return value


def is_valid_operation_id(value: str | None) -> bool:
    return isinstance(value, str) and bool(_OP_ID_RE.match(value))


def set_current_operation(op_id: str) -> contextvars.Token[str | None]:
    return _current_op.set(op_id)


def reset_current_operation(token: contextvars.Token[str | None]) -> None:
    _current_op.reset(token)


def current_operation_id() -> str | None:
    return _current_op.get()


def _prune_locked(now: float) -> None:
    for op_id, op in list(_ops.items()):
        if op.finished_at is not None and now - op.finished_at > OPERATION_TTL:
            _ops.pop(op_id, None)


def _trim_locked(op: Operation) -> None:
    if len(op.log) > MAX_LOG_LINES:
        del op.log[: len(op.log) - MAX_LOG_LINES]


def _append_locked(
    op: Operation, text: str, level: str, now: float
) -> None:
    op.log.append(
        {
            "ts": _iso(now),
            "level": level,
            "text": _clip(_redact(text)),
        }
    )
    op.updated_at = now
    _trim_locked(op)


def _append_current(text: str, level: str) -> None:
    op_id = _current_op.get()
    if not op_id:
        return
    now = time.time()
    with _lock:
        op = _ops.get(op_id)
        if op is None or op.finished_at is not None:
            return
        lines = str(text).splitlines() or [""]
        for line in lines:
            _append_locked(op, line, level, now)


def start_operation(op_id: str, label: str = "") -> None:
    now = time.time()
    with _lock:
        _prune_locked(now)
        if op_id not in _ops and len(_ops) >= MAX_OPERATIONS:
            finished = sorted(
                (op.finished_at or 0.0, oid)
                for oid, op in _ops.items()
                if op.finished_at is not None
            )
            victim = finished[0][1] if finished else next(iter(_ops))
            _ops.pop(victim, None)
        op = Operation(id=op_id, label=_clip(_redact(label), 200))
        _ops[op_id] = op
        _append_locked(op, "▶ " + (op.label or "операция запущена"), "cmd", now)


def finish_operation(
    op_id: str, status: str = "done", error: str | None = None
) -> None:
    now = time.time()
    with _lock:
        op = _ops.get(op_id)
        if op is None or op.finished_at is not None:
            return
        op.status = status
        op.finished_at = now
        op.updated_at = now
        if error:
            op.error = _clip(_redact(error), 300)


def get_operation(op_id: str) -> dict[str, Any] | None:
    now = time.time()
    with _lock:
        _prune_locked(now)
        op = _ops.get(op_id)
        if op is None:
            return None
        return {
            "id": op.id,
            "label": op.label,
            "status": op.status,
            "running": op.finished_at is None,
            "error": op.error,
            "created_at": _iso(op.created_at),
            "finished_at": (
                _iso(op.finished_at) if op.finished_at is not None else None
            ),
            "log": [dict(item) for item in op.log],
        }


def log_operation(message: str, level: str = "info") -> None:
    _append_current(message, level)


def _fmt_arg(value: Any) -> str:
    text = _redact(str(value)).replace("\n", " ")
    text = _clip(text, MAX_ARG_LEN)
    if not text:
        return "''"
    if re.search(r"\s", text):
        return '"' + text.replace('"', '\\"') + '"'
    return text


def _format_command(tool: str, args: list[Any]) -> str:
    parts = [_fmt_arg(tool)]
    parts.extend(_fmt_arg(arg) for arg in args)
    return _clip(" ".join(parts))


def log_command_start(tool: str, args: list[Any]) -> None:
    if not _current_op.get():
        return
    _append_current("$ " + _format_command(tool, args), "cmd")


def log_command_result(
    returncode: int,
    stdout: str = "",
    stderr: str = "",
    duration_ms: float | None = None,
) -> None:
    if not _current_op.get():
        return
    dur = f" · {int(duration_ms)} мс" if duration_ms is not None else ""
    if returncode == 0:
        _append_current(f"✓ exit 0{dur}", "ok")
    else:
        _append_current(f"✖ exit {returncode}{dur}", "err")
    lines: list[str] = []
    for source in (stdout or "", stderr or ""):
        for raw in str(source).splitlines():
            cleaned = _ANSI_RE.sub("", raw).rstrip()
            if cleaned.strip():
                lines.append(cleaned)
    if not lines:
        return
    if len(lines) > MAX_OUTPUT_LINES:
        skipped = len(lines) - MAX_OUTPUT_LINES
        lines = lines[-MAX_OUTPUT_LINES:]
        _append_current(f"  … ещё {skipped} строк", "muted")
    level = "out" if returncode == 0 else "err"
    for line in lines:
        _append_current("  " + line, level)


def log_command_error(error: str, duration_ms: float | None = None) -> None:
    if not _current_op.get():
        return
    dur = f" · {int(duration_ms)} мс" if duration_ms is not None else ""
    _append_current(f"✖ {error}{dur}", "err")
