"""Мониторинг и управление Smart VPN (amnezia-split) на хосте.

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

# Полные названия стран по кодам Amnezia Premium
COUNTRY_NAMES = {
    "ae": "ОАЭ", "al": "Албания", "ar": "Аргентина", "at": "Австрия",
    "au": "Австралия", "az": "Азербайджан", "be": "Бельгия", "bg": "Болгария",
    "br": "Бразилия", "ca": "Канада", "ch": "Швейцария", "cl": "Чили",
    "co": "Колумбия", "cy": "Кипр", "cz": "Чехия", "de": "Германия",
    "dk": "Дания", "eg": "Египет", "ee": "Эстония", "es": "Испания",
    "fi": "Финляндия", "fr": "Франция", "gb": "Великобритания", "ge": "Грузия",
    "gl": "Гренландия", "gr": "Греция", "hk": "Гонконг", "hr": "Хорватия",
    "hu": "Венгрия", "id": "Индонезия", "ie": "Ирландия", "in": "Индия",
    "it": "Италия", "jp": "Япония", "kz": "Казахстан", "kr": "Корея",
    "lu": "Люксембург", "md": "Молдова", "mk": "Македония", "mx": "Мексика",
    "my": "Малайзия", "ng": "Нигерия", "nl": "Нидерланды", "no": "Норвегия",
    "nz": "Новая Зеландия", "pe": "Перу", "ph": "Филиппины", "pl": "Польша",
    "pt": "Португалия", "ro": "Румыния", "rs": "Сербия", "ru": "Россия",
    "se": "Швеция", "sg": "Сингапур", "si": "Словения", "sk": "Словакия",
    "th": "Таиланд", "tr": "Турция", "ua": "Украина", "us": "США",
    "us-east": "США (восток)", "us-west": "США (запад)", "uz": "Узбекистан",
    "vn": "Вьетнам", "za": "ЮАР",
}


class SplitError(RuntimeError):
    """Не удалось выполнить операцию со Smart VPN."""


@dataclass(frozen=True)
class Settings:
    hopeless_path: Path
    servers_dir: Path
    state_dir: Path
    sysfs_dir: Path
    smart_dir: Path
    install_sh: str
    select_bin: str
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
            hopeless_path=path("SPLIT_HOPELESS_PATH", "etc/amnezia/hopeless.txt"),
            servers_dir=path("SPLIT_SERVERS_DIR", "etc/amnezia/amneziawg/servers"),
            state_dir=path("SPLIT_STATE_DIR", "var/lib/amnezia"),
            sysfs_dir=path("SPLIT_SYSFS_DIR", "sys/class/net"),
            smart_dir=path("SPLIT_SMART_STATE", "run/amnezia-smart"),
            install_sh=(os.getenv("SPLIT_INSTALL_SH") or "/root/amnezia-split/install.sh").strip(),
            select_bin=(os.getenv("SPLIT_SELECT_BIN") or "/usr/local/sbin/awg-select.sh").strip(),
            iface=(os.getenv("SPLIT_IFACE") or "awg0").strip(),
            check_timeout=positive_float("SPLIT_CHECK_TIMEOUT", 150.0),
        )


class SplitMonitor:
    """Читает состояние и выполняет действия Smart VPN на хосте."""

    def __init__(self, run_host, settings: Settings) -> None:
        self._run_host = run_host
        self.settings = settings

    def _run(self, tool: str, args: list[str], timeout: float | None = None):
        try:
            return self._run_host(tool, args, timeout=timeout)
        except Exception as exc:
            raise SplitError(str(exc)) from exc

    def _try_run(self, tool: str, args: list[str], timeout: float | None = None):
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
        # app-like режим: активная страна живёт в состоянии premium-switch;
        # active_server оставлен как fallback для старого пула.
        active = (self._read_text(st.state_dir / "premium" / "active_country") or "").strip() or None
        if not active:
            active = (self._read_text(st.state_dir / "active_server") or "").strip() or None
        try:
            pool = sorted(f.stem for f in st.servers_dir.glob("*.conf"))
        except OSError:
            pool = []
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
                    handshake_age = max(0, int(time.time()) - int(parts[-1]))
                    break

        transfer: list[int] | None = None
        proc = self._try_run("awg", ["show", st.iface, "transfer"])
        if proc is not None and proc.returncode == 0:
            for line in proc.stdout.splitlines():
                parts = line.split()
                if len(parts) >= 3 and parts[1].isdigit() and parts[2].isdigit():
                    transfer = [int(parts[1]), int(parts[2])]
                    break

        pool_items: list[dict] = []
        for cc in pool:
            quality = self._quality(cc)
            state = self._pool_state(cc)
            metric_alive = quality.get("alive")
            if state == "bad" or metric_alive is False:
                status = "down"
            elif metric_alive is True or state == "ok":
                status = "up"
            else:
                status = None
            pool_items.append({
                "code": cc,
                "name": _name(cc),
                "pool_state": state,
                "status": status,
                **quality,
            })

        return {
            "iface": st.iface,
            "up": up,
            "active": active,
            "active_name": _name(active) if active else None,
            "pool": pool_items,
            "endpoint": endpoint,
            "handshake_age": handshake_age,
            "transfer": transfer,
        }

    def _pool_state(self, cc: str) -> str | None:
        """ok/bad по памяти детектора (fail-<cc>, failcount-<cc>, BAD_TTL=3600)."""
        st = self.settings
        fail = self._read_int(st.state_dir / f"fail-{cc}")
        count = self._read_int(st.state_dir / f"failcount-{cc}")
        if fail is not None and (count or 0) >= 2 and \
                max(0, int(time.time()) - fail) < 3600:
            return "bad"
        if (st.state_dir / f"ok-{cc}").exists():
            return "ok"
        return None

    def _quality(self, cc: str) -> dict:
        """Последний ночной замер probe-servers: ping/потери/скорость."""
        raw = self._read_text(self.settings.state_dir / "metrics" / cc)
        if not raw:
            return {
                "alive": None,
                "checked_at": None,
                "ping_ms": None,
                "jitter_ms": None,
                "loss_pct": None,
                "down_mbps": None,
                "up_mbps": None,
                "method": None,
            }
        data: dict[str, str] = {}
        for line in raw.splitlines():
            key, sep, value = line.partition("=")
            if sep:
                data[key.strip()] = value.strip()

        def num_float(key: str) -> float | None:
            try:
                return float(data[key]) if data.get(key) else None
            except (KeyError, ValueError):
                return None

        def num_int(key: str) -> int | None:
            try:
                return int(data[key]) if data.get(key) else None
            except (KeyError, ValueError):
                return None

        alive = data.get("alive")
        return {
            "alive": None if alive is None else alive == "1",
            "checked_at": num_int("checked_at"),
            "ping_ms": num_float("ping_ms"),
            "jitter_ms": num_float("jitter_ms"),
            "loss_pct": num_float("loss_pct"),
            "down_mbps": num_float("down_mbps"),
            "up_mbps": num_float("up_mbps"),
            "method": data.get("method") or None,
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
        lines = [_strip_journal_prefix(line) for line in raw_lines]
        return {"tag": tag, "lines": lines, "checked_at": _now()}

    def health(self) -> dict:
        proc = self._run("curl", ["-s", "-o", "/dev/null", "-m", "12", "--interface", self.settings.iface, "-w", "%{http_code}", _HEALTH_URL], timeout=20)
        raw = (proc.stdout or "").strip()
        try:
            code = int(raw)
        except ValueError as exc:
            raise SplitError(f"curl вернул неожиданное: {raw!r}") from exc
        return {"code": code, "checked_at": _now()}

    # --- действия ----------------------------------------------------------

    def switch_server(self, cc: str) -> dict:
        cc = (cc or "").strip().lower()
        if not _CC_RE.match(cc):
            raise SplitError("Некорректное имя сервера")
        pool_codes = sorted(f.stem for f in self.settings.servers_dir.glob("*.conf"))
        if cc not in pool_codes:
            raise SplitError(f"Сервера {cc!r} нет в пуле: {', '.join(pool_codes) or '—'}")
        proc = self._run(self.settings.select_bin, [cc], timeout=40)
        out = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode != 0:
            raise SplitError(out.strip() or f"awg-select завершился с кодом {proc.returncode}")
        message = next((ln.strip() for ln in reversed(out.splitlines()) if ln.strip()), f"переключено на {cc}")
        return {"ok": True, "message": message, "checked_at": _now()}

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
        try:
            shutil.copy2(path, backup)
        except OSError as exc:
            raise SplitError(f"Не удалось создать бэкап {backup}: {exc}") from exc
    from app.fsutil import atomic_write_bytes

    try:
        atomic_write_bytes(path, text.encode("utf-8"), mode=0o644)
    except OSError as exc:
        raise SplitError(f"Не удалось записать {path}: {exc}") from exc


