"""Управление systemd-сервисом zapret2 из контейнера на хосте."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from app.operations import (
    log_command_error,
    log_command_result,
    log_command_start,
)

ALLOWED_ACTIONS = ("start", "stop", "restart")

# Имя юнита не должно начинаться с '-' или давать подсунуть лишние аргументы systemctl.
_SERVICE_RE = re.compile(r"^[A-Za-z0-9@_.:][A-Za-z0-9@_.:\-]*$")
_PID_RE = re.compile(r"^[1-9][0-9]*$")


class ControlError(RuntimeError):
    """Не удалось выполнить операцию управления сервисом."""


@dataclass(frozen=True)
class Settings:
    service: str
    mode: str
    nsenter_target: str
    timeout: float
    bin_path: str
    agent_socket: str = "/run/sdv-agent/agent.sock"

    @classmethod
    def from_env(cls) -> "Settings":
        service = (os.getenv("ZAPRET_SERVICE") or "zapret2").strip()
        if not _SERVICE_RE.match(service):
            raise ValueError(f"Некорректное имя сервиса: {service!r}")

        mode = (os.getenv("CONTROL_MODE") or "auto").strip().lower()
        if mode not in ("auto", "agent", "nsenter", "systemctl", "mock"):
            raise ValueError(f"Неизвестный CONTROL_MODE: {mode!r}")

        nsenter_target = (os.getenv("NSENTER_TARGET") or "1").strip()
        if not _PID_RE.match(nsenter_target):
            raise ValueError(f"Некорректный NSENTER_TARGET: {nsenter_target!r}")

        timeout_raw = (os.getenv("CONTROL_TIMEOUT") or "20").strip()
        try:
            timeout = float(timeout_raw)
        except ValueError as exc:
            raise ValueError(
                f"Некорректный CONTROL_TIMEOUT: {timeout_raw!r}"
            ) from exc
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError(f"CONTROL_TIMEOUT должен быть > 0: {timeout_raw!r}")

        return cls(
            service=service,
            mode=mode,
            nsenter_target=nsenter_target,
            timeout=timeout,
            bin_path=(
                os.getenv("ZAPRET_BIN") or "/opt/zapret2/nfq2/nfqws2"
            ).strip(),
            agent_socket=(
                os.getenv("HOST_AGENT_SOCKET") or "/run/sdv-agent/agent.sock"
            ).strip(),
        )

    def resolve_mode(self) -> str:
        """Определяет, как дотянуться до systemd хоста."""
        if self.mode != "auto":
            return self.mode
        if shutil.which("nsenter") and _host_systemd_visible():
            return "nsenter"
        if shutil.which("systemctl"):
            return "systemctl"
        raise ValueError(
            "CONTROL_MODE=auto не может управлять systemd: нет nsenter "
            "(нужен pid: host и systemd как PID 1) и нет systemctl. "
            "Для разработки задайте CONTROL_MODE=mock явно."
        )


def _host_systemd_visible() -> bool:
    """PID 1 должен быть systemd хоста (работает при pid: host)."""
    try:
        with open("/proc/1/comm", "r", encoding="utf-8") as handle:
            return handle.read().strip() == "systemd"
    except OSError:
        return False


class ServiceControl:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.mode = settings.resolve_mode()
        self._mock_lock = threading.Lock()
        self._mock_state = {
            "state": "inactive",
            "sub_state": "dead",
            "unit_file_state": "enabled",
            "active_since": None,
        }

    # --- низкий уровень ---------------------------------------------------

    def _agent_request(self, payload: dict, timeout: float) -> dict:
        raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                conn.settimeout(timeout)
                conn.connect(self.settings.agent_socket)
                conn.sendall(raw)
                chunks = bytearray()
                while len(chunks) < 8 * 1024 * 1024:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    chunks.extend(chunk)
                    if b"\n" in chunk:
                        break
        except OSError as exc:
            raise ControlError(
                f"host-agent недоступен ({self.settings.agent_socket}): {exc}"
            ) from exc
        if len(chunks) >= 8 * 1024 * 1024:
            raise ControlError("host-agent: слишком большой ответ")
        try:
            data = json.loads(chunks.decode("utf-8").strip())
        except (UnicodeDecodeError, ValueError) as exc:
            raise ControlError(f"host-agent вернул некорректный ответ: {exc}") from exc
        if not isinstance(data, dict):
            raise ControlError("host-agent вернул некорректный ответ")
        if data.get("error"):
            raise ControlError(str(data["error"]))
        return data

    def write_unit(self, name: str, content: str) -> None:
        """Записать разрешённый systemd unit через host-agent."""
        if self.mode != "agent":
            raise ControlError("write_unit поддерживается только в режиме agent")
        self._agent_request(
            {"op": "write_unit", "name": name, "content": content},
            timeout=self.settings.timeout,
        )

    def write_host_file(self, path: str, content: str) -> None:
        """Записать разрешённый конфиг на хосте через host-agent."""
        if self.mode != "agent":
            raise ControlError("write_host_file поддерживается только в режиме agent")
        host_path = str(path)
        if host_path.startswith("/host/"):
            host_path = host_path[len("/host"):]
        self._agent_request(
            {"op": "write_host_file", "path": host_path, "content": content},
            timeout=self.settings.timeout,
        )

    def delete_host_file(self, path: str) -> None:
        """Удалить разрешённый host-файл через host-agent."""
        if self.mode != "agent":
            raise ControlError(
                "delete_host_file поддерживается только в режиме agent"
            )
        host_path = str(path)
        if host_path.startswith("/host/"):
            host_path = host_path[len("/host"):]
        self._agent_request(
            {"op": "delete_host_file", "path": host_path},
            timeout=self.settings.timeout,
        )

    def _agent_operation(self, payload: dict, timeout: float | None = None) -> dict:
        if self.mode != "agent":
            raise ControlError("операция поддерживается только в режиме agent")
        return self._agent_request(
            payload, timeout=timeout or self.settings.timeout
        )

    def create_backup_snapshot(self, content: str, keep: int) -> dict:
        """Создать SQLite-снимок и config-архив в каталоге бэкапов на хосте."""
        return self._agent_operation(
            {
                "op": "backup_snapshot",
                "content": content,
                "keep": int(keep),
            },
            timeout=max(self.settings.timeout, 120.0),
        )

    def backup_zapret2_install(self, version: str) -> str:
        """Создать tar.gz-бэкап /opt/zapret2 через host-agent."""
        data = self._agent_operation(
            {"op": "backup_zapret2_install", "version": version},
            timeout=max(self.settings.timeout, 180.0),
        )
        name = data.get("name")
        if not isinstance(name, str) or not name:
            raise ControlError("host-agent не вернул имя бэкапа")
        return name

    def prune_zapret2_backups(self, keep: int) -> list[str]:
        data = self._agent_operation(
            {"op": "prune_zapret2_backups", "keep": int(keep)}
        )
        removed = data.get("removed")
        if not isinstance(removed, list):
            return []
        return [str(item) for item in removed]

    def backup_units(self, names: list[str]) -> dict:
        data = self._agent_operation(
            {"op": "backup_units", "names": list(names)}
        )
        directory = data.get("directory")
        files = data.get("files")
        if not isinstance(directory, str) or not isinstance(files, list):
            raise ControlError("host-agent вернул некорректный ответ backup_units")
        return {"directory": directory, "files": [str(x) for x in files]}

    def write_zapret2_config(self, content: str) -> None:
        """Записать runtime-копию /opt/zapret2/config через host-agent."""
        self._agent_operation(
            {"op": "write_zapret2_config", "content": content}
        )

    def install_zapret2_tree(self, source_path: str) -> str:
        data = self._agent_operation(
            {"op": "install_zapret2_tree", "source": source_path},
            timeout=max(self.settings.timeout, 300.0),
        )
        old = data.get("old")
        if not isinstance(old, str) or not old or "/" in old or old == "..":
            raise ControlError("host-agent вернул некорректное имя старого дерева")
        return old

    def rollback_zapret2_tree(self, old_name: str) -> str:
        data = self._agent_operation(
            {"op": "rollback_zapret2_tree", "old": old_name},
            timeout=max(self.settings.timeout, 300.0),
        )
        failed = data.get("failed")
        if not isinstance(failed, str) or not failed or "/" in failed or failed == "..":
            raise ControlError("host-agent вернул некорректное имя сбойного дерева")
        return failed

    def cleanup_zapret2_backup(self, name: str) -> None:
        self._agent_operation(
            {"op": "cleanup_zapret2_backup", "name": name},
            timeout=max(self.settings.timeout, 120.0),
        )

    def _host_prefix(self, tool: str) -> list[str]:
        if self.mode == "nsenter":
            return [
                "nsenter",
                f"--target={self.settings.nsenter_target}",
                "--mount",
                "--uts",
                "--ipc",
                "--net",
                "--pid",
                "--",
                tool,
            ]
        if self.mode == "systemctl":
            return [tool]
        raise ControlError("mock-режим не выполняет команды")

    def _run(
        self,
        args: list[str],
        tool: str = "systemctl",
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        log_command_start(tool, list(args))
        started = time.monotonic()
        limit = timeout or self.settings.timeout
        if self.mode == "agent":
            try:
                data = self._agent_request(
                    {"tool": tool, "args": list(args), "timeout": limit},
                    timeout=limit + 5.0,
                )
            except ControlError as exc:
                duration = (time.monotonic() - started) * 1000
                log_command_error(str(exc), duration)
                raise
            rc_raw = data.get("returncode")
            returncode = int(rc_raw) if isinstance(rc_raw, (int, float)) else 1
            proc = subprocess.CompletedProcess(
                [tool, *args],
                returncode,
                str(data.get("stdout") or ""),
                str(data.get("stderr") or ""),
            )
            duration = (time.monotonic() - started) * 1000
            log_command_result(
                proc.returncode, proc.stdout or "", proc.stderr or "", duration
            )
            return proc
        try:
            cmd = self._host_prefix(tool) + args
        except ControlError as exc:
            log_command_error(str(exc))
            raise
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=limit,
                check=False,
            )
        except FileNotFoundError as exc:
            duration = (time.monotonic() - started) * 1000
            message = f"Не найден исполняемый файл: {cmd[0]}"
            log_command_error(message, duration)
            raise ControlError(message) from exc
        except subprocess.TimeoutExpired as exc:
            duration = (time.monotonic() - started) * 1000
            message = f"Команда не завершилась за {limit:g} с"
            log_command_error(message, duration)
            raise ControlError(message) from exc
        except OSError as exc:
            duration = (time.monotonic() - started) * 1000
            message = f"Не удалось выполнить {cmd[0]}: {exc}"
            log_command_error(message, duration)
            raise ControlError(message) from exc
        duration = (time.monotonic() - started) * 1000
        log_command_result(
            proc.returncode,
            proc.stdout or "",
            proc.stderr or "",
            duration,
        )
        return proc

    def run_host(
        self,
        tool: str,
        args: list[str],
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Запустить произвольный бинарник на хосте (через nsenter)."""
        return self._run(args, tool=tool, timeout=timeout)

    # --- публичное API ----------------------------------------------------

    def status(self) -> dict:
        if self.mode == "mock":
            with self._mock_lock:
                snapshot = dict(self._mock_state)
            return self._payload(snapshot)

        proc = self._run(
            [
                "show",
                "-p",
                "ActiveState",
                "-p",
                "SubState",
                "-p",
                "UnitFileState",
                "-p",
                "ActiveEnterTimestamp",
                "--",
                self.settings.service,
            ]
        )
        if proc.returncode != 0:
            message = (
                (proc.stderr or proc.stdout or "").strip()
                or "systemctl show завершился с ошибкой"
            )
            return self._payload(
                {
                    "state": "unknown",
                    "sub_state": None,
                    "unit_file_state": None,
                    "active_since": None,
                },
                error=message,
            )

        props: dict[str, str] = {}
        for line in proc.stdout.splitlines():
            key, sep, value = line.partition("=")
            if sep:
                props[key.strip()] = value.strip()

        return self._payload(
            {
                "state": props.get("ActiveState") or "unknown",
                "sub_state": props.get("SubState") or None,
                "unit_file_state": props.get("UnitFileState") or None,
                "active_since": (
                    props.get("ActiveEnterTimestamp") or None
                    if (props.get("ActiveState") or "") == "active"
                    else None
                ),
            }
        )

    def logs(self, lines: int = 200) -> dict:
        count = max(1, min(int(lines), 2000))
        if self.mode == "mock":
            return {
                "service": self.settings.service,
                "lines": ["mock-режим: journalctl недоступен"],
                "checked_at": datetime.now(timezone.utc).isoformat(
                    timespec="seconds"
                ),
            }
        proc = self._run(
            [
                "-u",
                self.settings.service,
                "-n",
                str(count),
                "--no-pager",
                "--output=short-iso",
                "-q",
            ],
            tool="journalctl",
        )
        if proc.returncode != 0:
            message = (
                (proc.stderr or proc.stdout or "").strip()
                or "journalctl завершился с ошибкой"
            )
            raise ControlError(message)
        return {
            "service": self.settings.service,
            "lines": proc.stdout.rstrip("\n").splitlines(),
            "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }

    def version(self) -> dict:
        if self.mode == "mock":
            return {"version": "v0.0.0-mock", "raw": "mock"}
        proc = self._run(["--version"], tool=self.settings.bin_path)
        raw = (proc.stdout or proc.stderr or "").strip()
        if proc.returncode != 0 or not raw:
            raise ControlError(raw or "не удалось получить версию zapret2")
        line = raw.splitlines()[0].strip()
        match = re.search(r"v\d+(?:\.\d+)*", line)
        return {"version": match.group(0) if match else line, "raw": line}

    def action(self, action: str) -> dict:
        if action not in ALLOWED_ACTIONS:
            raise ControlError(f"Недопустимое действие: {action!r}")

        if self.mode == "mock":
            self._mock_action(action)
            return self.status()

        proc = self._run([action, "--", self.settings.service])
        if proc.returncode != 0:
            message = (
                (proc.stderr or proc.stdout or "").strip()
                or f"systemctl {action} завершился с кодом {proc.returncode}"
            )
            raise ControlError(message)

        # Даём systemd мгновение обновить состояние юнита.
        time.sleep(0.2)
        return self.status()

    # --- вспомогательное --------------------------------------------------

    def _payload(self, data: dict, error: str | None = None) -> dict:
        payload = {
            "service": self.settings.service,
            "mode": self.mode,
            "state": data.get("state") or "unknown",
            "sub_state": data.get("sub_state"),
            "unit_file_state": data.get("unit_file_state"),
            "active_since": data.get("active_since"),
            "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        if error:
            payload["error"] = error
        return payload

    def _mock_action(self, action: str) -> None:
        now = datetime.now().strftime("%a %Y-%m-%d %H:%M:%S")
        with self._mock_lock:
            if action == "stop":
                self._mock_state.update(
                    state="inactive", sub_state="dead", active_since=None
                )
            else:
                self._mock_state.update(
                    state="active", sub_state="running", active_since=now
                )
        time.sleep(0.15)
