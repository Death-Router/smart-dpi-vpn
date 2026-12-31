"""Чтение и безопасная запись конфига zapret2 (через смонтированный /host)."""

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from app.fsutil import atomic_write_bytes

MAX_BYTES = 1_000_000
KEEP_BACKUPS = 10


class ConfigError(RuntimeError):
    """Ошибка чтения/записи конфига."""


class ConfigNotFound(ConfigError):
    """Файл конфига не найден."""


class ConfigStore:
    def __init__(
        self,
        path: str,
        max_bytes: int = MAX_BYTES,
        keep_backups: int = KEEP_BACKUPS,
    ) -> None:
        self.path = Path(path)
        self.max_bytes = max_bytes
        self.keep_backups = keep_backups
        self._lock = threading.RLock()

    @property
    def display_path(self) -> str:
        text = str(self.path)
        if text.startswith("/host/"):
            return text[len("/host") :]
        return text

    def read(self) -> dict:
        with self._lock:
            return self._read_locked()

    def _read_locked(self) -> dict:
        try:
            stat = self.path.stat()
        except FileNotFoundError as exc:
            raise ConfigNotFound(
                f"Файл не найден: {self.display_path}"
            ) from exc
        if stat.st_size > self.max_bytes:
            raise ConfigError("Файл слишком большой для редактирования")
        try:
            content = self.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ConfigError(f"Не удалось прочитать файл: {exc}") from exc
        return {
            "path": self.display_path,
            "content": content,
            "size": stat.st_size,
            "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(
                timespec="seconds"
            ),
        }

    def write(self, content: str) -> dict:
        if "\x00" in content:
            raise ConfigError("Конфиг содержит нулевые байты")
        data = content.encode("utf-8")
        if len(data) > self.max_bytes:
            raise ConfigError("Слишком большой объём для записи")

        with self._lock:
            if not self.path.exists():
                raise ConfigNotFound(
                    f"Файл не найден: {self.display_path}"
                )
            self._check_syntax(data)
            self.backup_locked()
            self._replace_locked(data)
            self._prune_locked()
            return self._read_locked()

    def backup(self) -> str:
        with self._lock:
            if not self.path.exists():
                raise ConfigNotFound(
                    f"Файл не найден: {self.display_path}"
                )
            return self.backup_locked()

    def backup_locked(self) -> str:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = self.path.with_name(f"{self.path.name}.bak.{stamp}")
        counter = 1
        while target.exists():
            target = self.path.with_name(
                f"{self.path.name}.bak.{stamp}-{counter}"
            )
            counter += 1
        try:
            with open(self.path, "rb") as src, open(target, "wb") as dst:
                while chunk := src.read(65536):
                    dst.write(chunk)
            os.chmod(target, 0o600)
        except OSError as exc:
            raise ConfigError(
                f"Не удалось создать резервную копию: {exc}"
            ) from exc
        return target.name

    def _replace_locked(self, data: bytes) -> None:
        try:
            atomic_write_bytes(self.path, data, mode=0o600)
        except OSError as exc:
            raise ConfigError(f"Не удалось записать конфиг: {exc}") from exc

    def _prune_locked(self) -> None:
        items: list[tuple[float, Path]] = []
        for path in self.path.parent.glob(f"{self.path.name}.bak.*"):
            try:
                items.append((path.stat().st_mtime, path))
            except OSError:
                continue
        items.sort(key=lambda pair: pair[0], reverse=True)
        for _mtime, old in items[self.keep_backups :]:
            try:
                old.unlink()
            except OSError:
                pass

    @staticmethod
    def _check_syntax(data: bytes) -> None:
        try:
            handle = tempfile.NamedTemporaryFile(  # noqa: SIM115
                "wb", prefix="zapret-config-", suffix=".sh", delete=False
            )
        except OSError as exc:
            raise ConfigError(f"Не удалось создать временный файл: {exc}") from exc

        tmp_name = handle.name
        try:
            with handle:
                handle.write(data)
            proc = subprocess.run(
                ["sh", "-n", tmp_name],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
        except FileNotFoundError as exc:
            raise ConfigError(
                "Нет sh для проверки синтаксиса конфига; запись отменена"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise ConfigError(
                "Проверка синтаксиса не завершилась вовремя"
            ) from exc
        finally:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass

        if proc.returncode != 0:
            message = (proc.stderr or proc.stdout or "").strip()
            raise ConfigError(
                "Синтаксис конфига некорректен:\n" + (message or "sh -n")
            )


class DBConfigStore:
    """Конфиг zapret2 в SQLite; файл /opt/zapret2/config — runtime-копия."""

    def __init__(
        self,
        path: str,
        key: str = "config",
        max_bytes: int = MAX_BYTES,
        keep_backups: int = KEEP_BACKUPS,
        runtime_writer: Callable[[str], None] | None = None,
    ) -> None:
        self.path = Path(path)
        self.key = key
        self.max_bytes = max_bytes
        self.keep_backups = keep_backups
        self._runtime_writer = runtime_writer
        self._lock = threading.RLock()

    @property
    def display_path(self) -> str:
        text = str(self.path)
        if text.startswith("/host/"):
            return text[len("/host") :]
        return text

    def _read_locked(self) -> dict:
        from app import db_store

        doc = db_store.read_config_document(self.key)
        if doc is None:
            raise ConfigNotFound(f"Конфиг не найден в БД: {self.display_path}")
        content = doc["content"]
        return {
            "path": self.display_path,
            "content": content,
            "size": len(content.encode("utf-8")),
            "mtime": doc["updated_at"],
        }

    def read(self) -> dict:
        with self._lock:
            return self._read_locked()

    def _check_syntax(self, data: bytes) -> None:
        ConfigStore._check_syntax(data)

    def _write_runtime(self, content: str) -> None:
        if self._runtime_writer is not None:
            self._runtime_writer(content)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(self.path, content.encode("utf-8"), mode=0o600)

    def write(self, content: str) -> dict:
        if "\x00" in content:
            raise ConfigError("Конфиг содержит нулевые байты")
        data = content.encode("utf-8")
        if len(data) > self.max_bytes:
            raise ConfigError("Слишком большой объём для записи")
        from app import db_store

        with self._lock:
            self._check_syntax(data)
            old = db_store.read_config_document(self.key)
            if old is not None and old["content"] == content:
                self._write_runtime(content)
                return self._read_locked()
            db_store.save_config_document(
                content, key=self.key, reason="save",
                keep=max(20, self.keep_backups),
            )
            try:
                self._write_runtime(content)
            except Exception as exc:  # noqa: BLE001
                if old is not None:
                    db_store.save_config_document(
                        old["content"], key=self.key,
                        reason="rollback", backup=False,
                    )
                else:
                    db_store.delete_config_document(self.key)
                raise ConfigError(f"Не удалось записать конфиг: {exc}") from exc
            return self._read_locked()

    def ensure_initialized(self) -> bool:
        """Однократный seed конфига из файла и самовосстановление runtime-файла."""
        from app import db_store

        if not db_store.enabled():
            return False
        with self._lock:
            doc = db_store.read_config_document(self.key)
            if doc is None:
                if not self.path.is_file():
                    return False
                try:
                    content = self.path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    raise ConfigError(f"Не удалось прочитать конфиг: {exc}") from exc
                if len(content.encode("utf-8")) > self.max_bytes:
                    raise ConfigError("Файл слишком большой для редактирования")
                db_store.save_config_document(
                    content, key=self.key, reason="bootstrap", backup=False,
                )
                return True
            content = doc["content"]
            try:
                current = self.path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                current = None
            if current != content and (not self.path.exists() or self.path.parent.exists()):
                self._write_runtime(content)
            return True

    def backup(self) -> str:
        from app import db_store

        with self._lock:
            doc = db_store.read_config_document(self.key)
            if doc is None:
                raise ConfigNotFound(f"Конфиг не найден в БД: {self.display_path}")
            rev = db_store.create_config_revision(doc["content"], key=self.key)
            return f"config.bak.{rev['id']}"
