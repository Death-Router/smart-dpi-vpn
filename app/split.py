"""Мониторинг и управление Smart VPN (smart-dpi-vpn) на хосте.

Читает состояние Smart VPN из файлов (через монтирование /host) и
выполняет команды на хосте через nsenter, используя готовый
ServiceControl.run_host() из app.control. В mock-режиме команды
недоступны — маршруты честно сообщают об этом, но файловое состояние
(фикстуры в тестах) читается как обычно.
"""

from __future__ import annotations

import os
import re
import shutil
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_CC_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,31}$")
_URL_RE = re.compile(r"^https?://[A-Za-z0-9._:/?=&%#-]+$")
_DOMAIN_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9_-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9_-]*[A-Za-z0-9])?)+$")
_CHECK_LINE_RE = re.compile(r"^(PASS|FAIL)\s+(.+?)\s*$")
_JOURNAL_PREFIX_RE = re.compile(
    r"^(\w{3}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2})\s+\S+\s+[^:\[\]]+(?:\[\d+\])?:\s?(.*)$"
)
_HEALTH_URL = "https://www.telegram.org/"

MAX_HOPELESS_BYTES = 16384

# Полные названия стран по кодам (для совместимости)
from app.countries import COUNTRY_NAMES


class SplitError(RuntimeError):
    """Не удалось выполнить операцию со Smart VPN."""


@dataclass(frozen=True)
class Settings:
    hopeless_path: Path
    state_dir: Path
    sysfs_dir: Path
    smart_dir: Path
    install_sh: str
    iface: str
    check_timeout: float

    @classmethod
    def from_env(cls) -> "Settings":
        base = Path((os.getenv("SPLIT_HOST_PREFIX") or "/host").rstrip("/"))

        def path(var: str, default: str) -> Path:
            raw = (os.getenv(var) or "").strip()
            return Path(raw) if raw else base / default

        def positive_float(var: str, default: float) -> float:
            try:
                value = float((os.getenv(var) or "").strip() or default)
            except ValueError as exc:
                raise ValueError(f"Некорректный {var}") from exc
            if value <= 0:
                raise ValueError(f"{var} должен быть > 0")
            return value

        return cls(
            hopeless_path=path("SPLIT_HOPELESS_PATH", "var/lib/smart-dpi-vpn/vpn/manual-hopeless.txt"),
            state_dir=path("SPLIT_STATE_DIR", "var/lib/smart-dpi-vpn"),
            sysfs_dir=path("SPLIT_SYSFS_DIR", "sys/class/net"),
            smart_dir=path("SPLIT_SMART_STATE", "run/smart-dpi-vpn"),
            install_sh=(os.getenv("SPLIT_INSTALL_SH") or "/root/smart-dpi-vpn/packaging/install.sh").strip(),
            iface=(os.getenv("SPLIT_IFACE") or "awg0").strip(),
            check_timeout=positive_float("SPLIT_CHECK_TIMEOUT", 150.0),
        )


class SplitMonitor:
    """Читает состояние и выполняет действия Smart VPN на хосте."""

    def __init__(
        self,
        run_host: Any,
        settings: Settings,
        write_host_file: Any = None,
    ) -> None:
        self._run_host = run_host
        self.settings = settings
        self._write_host_file = write_host_file

    def _run(self, tool: str, args: list[str], timeout: float | None = None) -> Any:
        try:
            return self._run_host(tool, args, timeout=timeout)
        except Exception as exc:
            raise SplitError(str(exc)) from exc

    def _try_run(self, tool: str, args: list[str], timeout: float | None = None) -> Any:
        try:
            return self._run(tool, args, timeout=timeout)
        except SplitError:
            return None

    def _read_text(self, path: Path) -> str | None:
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    def _read_int(self, path: Path) -> int | None:
        raw = self._read_text(path)
        if raw is None:
            return None
        try:
            return int(raw.strip() or "0")
        except ValueError:
            return None

    # --- статус -------------------------------------------------------------

    def status(self) -> dict:
        return {
            "tunnel": self._tunnel_info(),
            "tspu": self._tspu(),
            "checked_at": _now(),
        }

    def _tunnel_info(self) -> dict:
        st = self.settings
        # Amnezia Premium удалён: активная страна теперь в реестре/xray (не в premium)
        # приложении Amnezia: один активный конфиг, пула серверов нет).
        active = None
        endpoint = (self._read_text(st.state_dir / "endpoint") or "").strip() or None

        def _name(cc: str) -> str:
            return COUNTRY_NAMES.get(cc, cc.upper())

        up: bool | None = None
        if st.sysfs_dir.exists():
            up = (st.sysfs_dir / st.iface).exists()

        handshake_age: int | None = None
        proc = self._try_run("awg", ["show", st.iface, "latest-handshakes"])
        if proc is not None and proc.returncode == 0:
            for line in proc.stdout.splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[-1].isdigit():
                    last = int(parts[-1])
                    # 0 — handshake ещё не было: возраст не epoch, а «нет данных»
                    handshake_age = max(0, int(time.time()) - last) if last else None
                    break

        transfer: list[int] | None = None
        proc = self._try_run("awg", ["show", st.iface, "transfer"])
        if proc is not None and proc.returncode == 0:
            for line in proc.stdout.splitlines():
                parts = line.split()
                if len(parts) >= 3 and parts[1].isdigit() and parts[2].isdigit():
                    transfer = [int(parts[1]), int(parts[2])]
                    break

        return {
            "iface": st.iface,
            "up": up,
            "active": active,
            "active_name": _name(active) if active else None,
            "endpoint": endpoint,
            "handshake_age": handshake_age,
            "transfer": transfer,
        }

    def _tspu(self) -> dict:
        st = self.settings
        routed: list[dict] = []
        try:
            for f in sorted((st.smart_dir / "routed").iterdir()):
                if not f.is_file():
                    continue
                name = f.name
                if name.endswith((".ips", ".chk", ".vchk")):
                    continue
                if name.endswith(".bare"):
                    routed.append({"name": name[: -len(".bare")], "bare": True})
                else:
                    routed.append({"name": name, "bare": False})
        except OSError:
            pass

        hopeless_auto: list[str] = []
        try:
            hopeless_auto = sorted(f.name for f in (st.smart_dir / "hopeless").iterdir() if f.is_file())
        except OSError:
            pass

        candidates = 0
        try:
            candidates = len(list((st.smart_dir / "cand").iterdir()))
        except OSError:
            pass

        return {
            "routed": routed,
            "hopeless_auto": hopeless_auto,
            "hopeless_manual": self.settings.hopeless_path.exists(),
            "candidates": candidates,
        }

    # --- диагностика ----------------------------------------------------------

    def check(self) -> dict:
        proc = self._run("bash", [self.settings.install_sh, "check"], timeout=self.settings.check_timeout)
        out = _ANSI_RE.sub("", (proc.stdout or "") + (proc.stderr or ""))
        items: list[dict] = []
        passed = failed = 0
        for line in out.splitlines():
            line = line.strip()
            match = _CHECK_LINE_RE.match(line)
            if not match:
                continue
            ok = match.group(1) == "PASS"
            items.append({"name": match.group(2), "ok": ok})
            if ok:
                passed += 1
            else:
                failed += 1
        if not items:
            tail = " | ".join(out.splitlines()[-2:])
            raise SplitError(f"install.sh check не дал результатов (Smart VPN установлена?): {tail}")
        return {
            "items": items,
            "passed": passed,
            "failed": failed,
            "raw_tail": out.splitlines()[-8:],
            "checked_at": _now(),
        }

    def logs(self, tag: str, lines: int = 200) -> dict:
        if tag not in ("smart", "tspu"):
            raise SplitError(f"Неизвестный журнал: {tag!r}")
        count = max(1, min(int(lines), 2000))
        proc = self._run("journalctl", ["-t", "smart-vpn", "-n", str(count), "--no-pager", "--output=short", "-q"])
        if proc.returncode != 0:
            raise SplitError((proc.stderr or proc.stdout or "journalctl завершился с ошибкой").strip())
        raw_lines = proc.stdout.rstrip("\n").splitlines()
        decoded = [_strip_journal_prefix(line) for line in raw_lines]
        return {"tag": tag, "lines": decoded, "checked_at": _now()}

    def health(self) -> dict:
        proc = self._run("curl", ["-s", "-o", "/dev/null", "-m", "12", "--interface", self.settings.iface, "-w", "%{http_code}", _HEALTH_URL], timeout=20)
        raw = (proc.stdout or "").strip()
        try:
            code = int(raw)
        except ValueError as exc:
            raise SplitError(f"curl вернул неожиданное: {raw!r}") from exc
        return {"code": code, "checked_at": _now()}

    # --- действия ----------------------------------------------------------

    def restart_tunnel(self) -> dict:
        proc = self._run("systemctl", ["restart", "amneziawg"], timeout=40)
        if proc.returncode != 0:
            raise SplitError((proc.stderr or proc.stdout or "systemctl restart не удался").strip())
        return {"ok": True, "message": "amneziawg перезапущен", "checked_at": _now()}

    def service_action(self, action: str) -> dict:
        if action not in ("stop", "start"):
            raise SplitError(f"Недопустимое действие: {action!r}")
        proc = self._run("bash", [self.settings.install_sh, action], timeout=90)
        if proc.returncode != 0:
            raise SplitError((proc.stderr or proc.stdout or "install.sh не удался").strip())
        out = (proc.stdout or "") + (proc.stderr or "")
        message = _ANSI_RE.sub("", next((ln.strip() for ln in reversed(out.splitlines()) if ln.strip()), f"{action} выполнен"))
        return {"ok": True, "message": message, "checked_at": _now()}

    # --- hopeless -------------------------------------------------------------

    def get_hopeless(self) -> dict:
        text = self._read_text(self.settings.hopeless_path)
        if text is None:
            raise SplitError("hopeless.txt не найден — Smart VPN установлена?")
        return {"text": text, "checked_at": _now()}

    def set_hopeless(self, text: str) -> dict:
        data = _require_text(text, MAX_HOPELESS_BYTES, "hopeless")
        _validate_hopeless(data)
        writer = self._write_host_file
        if callable(writer):
            try:
                writer(str(self.settings.hopeless_path), data)
            except Exception as exc:  # noqa: BLE001 - ошибка агента наружу SplitError
                raise SplitError(f"Не удалось записать hopeless.txt: {exc}") from exc
        else:
            _backup_and_write(self.settings.hopeless_path, data)
        return {"ok": True, "message": "список безнадёжных обновлён", "checked_at": _now()}


# --- вспомогательное --------------------------------------------------------


def _strip_journal_prefix(line: str) -> str:
    """Оставить «время + сообщение», убрать хост и идентификатор[pid]."""
    match = _JOURNAL_PREFIX_RE.match(line)
    if match:
        return f"{match.group(1)}  {match.group(2).strip()}"
    return line


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _require_text(text: str, limit: int, what: str) -> str:
    if not isinstance(text, str):
        raise SplitError(f"Ожидался текст {what}")
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) > limit:
        raise SplitError(f"Слишком длинный текст {what}: {len(encoded)} > {limit} байт")
    return text


def _validate_hopeless(text: str) -> None:
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if not _DOMAIN_RE.match(line):
            raise SplitError(f"Строка {number}: некорректный домен {line!r}")


def _backup_and_write(path: Path, text: str) -> None:
    if path.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = path.with_name(f"{path.name}.bak.{stamp}")
        counter = 1
        while backup.exists():
            backup = path.with_name(f"{path.name}.bak.{stamp}-{counter}")
            counter += 1
        try:
            shutil.copy2(path, backup)
        except OSError as exc:
            raise SplitError(f"Не удалось создать бэкап {backup}: {exc}") from exc
        _prune_backups(path, keep=10)
    from app.fsutil import atomic_write_bytes

    try:
        atomic_write_bytes(path, text.encode("utf-8"), mode=0o600)
    except OSError as exc:
        raise SplitError(f"Не удалось записать {path}: {exc}") from exc


def _prune_backups(path: Path, keep: int = 10) -> None:
    """Оставить только keep последних бэкапов (иначе их число растёт безлимитно).

    Сортируем по имени: метка времени в имени новее — значит, имя больше
    (mtime копии бесполезен: copy2 сохраняет старое время файла).
    """
    try:
        candidates = [p for p in path.parent.glob(f"{path.name}.bak.*") if p.is_file()]
    except OSError:
        return
    candidates.sort(key=lambda item: item.name, reverse=True)
    for old in candidates[keep:]:
        try:
            old.unlink()
        except OSError:
            pass


