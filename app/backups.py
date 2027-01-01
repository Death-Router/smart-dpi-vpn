"""Бэкапы и восстановление через SQLite (без старого файлового data-root)."""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from app import db, db_store
from app.config_store import ConfigError, ConfigNotFound
from app.fsutil import atomic_write_bytes
from app.lists import ListError
from app.presets import PresetError

HOST_ROOT = Path(os.getenv("HOST_ROOT", "/host"))
CONFIG_PATH = Path(os.getenv("ZAPRET_CONFIG_PATH", "/host/opt/zapret2/config"))
CONFIG_DIR = CONFIG_PATH.parent
BACKUP_ROOT = Path(
    os.getenv("ZAPRET_BACKUP_ROOT", str(HOST_ROOT / "var" / "backups" / "zapret2"))
)

_TS = r"\d{8}-\d{6}"
_CONFIG_BAK_RE = re.compile(r"^config\.bak\.(\d+)$")
_CONFIG_ARCHIVE_RE = re.compile(rf"^config-({_TS}(?:-\d+)?)$")
_DATA_RE = re.compile(rf"^data-({_TS}(?:-\d+)?)\.sqlite3$")
_REV_RE = re.compile(r"^rev-(\d+)$")


def _keep_data_archives() -> int:
    raw = os.getenv("ZAPRET_BACKUP_KEEP", "5")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 5
    return max(1, min(value, 100))


KEEP_DATA_ARCHIVES = _keep_data_archives()


class BackupError(RuntimeError):
    """Ошибка работы с бэкапом."""


def _now() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _safe_child(directory: Path, filename: str) -> Path:
    value = (filename or "").strip()
    if not value or Path(value).name != value:
        raise BackupError(f"Некорректное имя файла: {filename!r}")
    path = directory / value
    try:
        if path.resolve().parent != directory.resolve():
            raise BackupError("Путь выходит за пределы каталога")
    except (OSError, RuntimeError) as exc:
        raise BackupError(f"Не удалось проверить путь: {exc}") from exc
    return path


def _entry(path: Path, **extra: Any) -> dict:
    stat = path.stat()
    return {
        "name": path.name,
        "size": stat.st_size,
        "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
        **extra,
    }


def _rev_entry(kind: str, row: dict[str, Any], **extra: Any) -> dict:
    return {
        "name": f"rev-{row['id']}",
        "size": row["size"],
        "mtime": row.get("created_at") or "",
        "kind": kind,
        **extra,
    }


def list_backups() -> dict:
    config = [
        {
            "name": f"config.bak.{row['id']}",
            "size": row["size"],
            "mtime": row["created_at"],
        }
        for row in db_store.list_config_revisions("config", "backup")
    ]

    conn = db_store._connect()
    try:
        preset_rows = conn.execute(
            """
            SELECT id, set_id, name, created_at,
                   LENGTH(CAST(content AS BLOB)) AS size
            FROM preset_revisions ORDER BY id DESC
            """
        ).fetchall()
        list_rows = conn.execute(
            """
            SELECT id, rel, created_at, reason,
                   LENGTH(CAST(content AS BLOB)) AS size
            FROM list_revisions ORDER BY id DESC
            """
        ).fetchall()
    finally:
        conn.close()

    preset_trash = [
        _rev_entry(
            "preset_trash", {
                "id": int(r["id"]),
                "size": int(r["size"] or 0),
                "created_at": r["created_at"],
            },
            target=f"{r['set_id']}/{r['name']}" if r["set_id"] else r["name"],
            set=r["set_id"] or None,
        )
        for r in preset_rows
    ]
    list_backups = []
    list_trash = []
    for r in list_rows:
        row = {
            "id": int(r["id"]),
            "size": int(r["size"] or 0),
            "created_at": r["created_at"],
        }
        if r["reason"] == "delete":
            list_trash.append(_rev_entry("list_trash", row, target=r["rel"]))
        else:
            list_backups.append(_rev_entry("list_backups", row, target=r["rel"]))

    data: list[dict] = []
    config_archives: list[dict] = []
    if BACKUP_ROOT.exists():
        for path in BACKUP_ROOT.iterdir():
            if not path.is_file():
                continue
            try:
                if _DATA_RE.match(path.name):
                    data.append(_entry(path))
                elif _CONFIG_ARCHIVE_RE.match(path.name):
                    config_archives.append(_entry(path))
            except OSError:
                continue

    def by_mtime(items: list[dict]) -> list[dict]:
        return sorted(items, key=lambda item: item["mtime"], reverse=True)

    return {
        "config": by_mtime(config),
        "preset_trash": by_mtime(preset_trash),
        "list_backups": by_mtime(list_backups),
        "list_trash": by_mtime(list_trash),
        "data": by_mtime(data),
        "config_archives": by_mtime(config_archives),
        "backup_root": str(BACKUP_ROOT).replace(str(HOST_ROOT), "", 1)
        or str(BACKUP_ROOT),
    }


def create_config_backup(store: object | None = None) -> dict:
    content: str | None = None
    if store is not None:
        try:
            content = str(store.read()["content"])  # type: ignore[attr-defined]
        except (ConfigError, ConfigNotFound, AttributeError, KeyError) as exc:
            raise BackupError(str(exc)) from exc
    if content is None:
        doc = db_store.read_config_document("config")
        if doc is None:
            raise BackupError("Конфиг не найден в БД")
        content = doc["content"]
    rev = db_store.create_config_revision(content, key="config", reason="backup")
    return {
        "name": f"config.bak.{rev['id']}",
        "size": rev["size"],
        "mtime": rev["created_at"],
    }


def read_config_backup(name: str) -> str:
    match = _CONFIG_BAK_RE.match(name or "")
    if not match:
        raise BackupError(f"Некорректное имя бэкапа: {name!r}")
    revision = db_store.get_config_revision(int(match.group(1)))
    if revision is None or revision["key"] != "config":
        raise BackupError(f"Бэкап не найден: {name}")
    return str(revision["content"])


def read_config_archive(name: str) -> str:
    if not _CONFIG_ARCHIVE_RE.match(name or ""):
        raise BackupError(f"Некорректное имя архива конфига: {name!r}")
    path = _safe_child(BACKUP_ROOT, name)
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise BackupError(f"Архив не найден: {name}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise BackupError(f"Не удалось прочитать {name}: {exc}") from exc


def restore_preset(filename: str) -> dict:
    match = _REV_RE.match(filename or "")
    if not match:
        raise BackupError(f"Некорректное имя файла корзины: {filename!r}")
    rev_id = int(match.group(1))
    conn = db_store._connect()
    try:
        row = conn.execute(
            """
            SELECT set_id, name, content FROM preset_revisions WHERE id = ?
            """,
            (rev_id,),
        ).fetchone()
        if row is None:
            raise BackupError(f"Запись корзины не найдена: {filename!r}")
        exists = conn.execute(
            """
            SELECT 1 FROM presets
            WHERE set_id = ? AND name = ? AND deleted_at IS NULL
            """,
            (row["set_id"], row["name"]),
        ).fetchone()
        if exists is not None:
            raise BackupError(f"Пресет уже существует: {row['name']}")
    finally:
        conn.close()
    try:
        db_store.save_preset(row["name"], row["content"], row["set_id"])
    except PresetError as exc:
        raise BackupError(str(exc)) from exc
    return {"restored": f"{row['set_id']}/{row['name']}"}


def restore_list(kind: str, filename: str) -> dict:
    if kind == "backup":
        expected_reasons = {"save"}
    elif kind == "trash":
        expected_reasons = {"delete"}
    else:
        raise BackupError(f"Неизвестный тип списка: {kind!r}")
    match = _REV_RE.match(filename or "")
    if not match:
        raise BackupError(f"Некорректное имя файла: {filename!r}")
    rev_id = int(match.group(1))
    conn = db_store._connect()
    try:
        row = conn.execute(
            "SELECT rel, content, reason FROM list_revisions WHERE id = ?",
            (rev_id,),
        ).fetchone()
        if row is None or str(row["reason"]) not in expected_reasons:
            raise BackupError(f"Запись списка не найдена: {filename!r}")
        exists = conn.execute(
            "SELECT 1 FROM target_list_files WHERE rel = ?", (row["rel"],)
        ).fetchone() is not None
    finally:
        conn.close()
    try:
        if exists:
            db_store.save_list(row["rel"], row["content"], force=True)
        else:
            db_store.create_list(row["rel"], row["content"])
    except ListError as exc:
        raise BackupError(str(exc)) from exc
    return {"restored": row["rel"]}


def _atomic_sqlite_backup(destination: Path) -> None:
    source_path = Path(db_store.DB_PATH)
    if not source_path.is_file():
        raise OSError(f"БД не найдена: {source_path}")
    tmp = destination.with_name(destination.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    try:
        src = sqlite3.connect(str(source_path), timeout=10.0)
        try:
            dst = sqlite3.connect(str(tmp))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        os.chmod(tmp, 0o600)
        os.replace(tmp, destination)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _prune_data_archives(keep: int | None = None) -> list[str]:
    """Оставить последние keep SQLite-снимков; старые пары data/config удалить."""
    if not BACKUP_ROOT.exists():
        return []
    limit = KEEP_DATA_ARCHIVES if keep is None else max(1, int(keep))
    snapshots: list[tuple[float, str, Path]] = []
    for path in BACKUP_ROOT.iterdir():
        if not path.is_file():
            continue
        match = _DATA_RE.match(path.name)
        if not match:
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        snapshots.append((mtime, match.group(1), path))
    snapshots.sort(key=lambda item: (item[0], item[1]), reverse=True)
    removed: list[str] = []
    for _mtime, stamp, path in snapshots[limit:]:
        try:
            path.unlink()
            removed.append(path.name)
        except OSError:
            continue
        paired = BACKUP_ROOT / f"config-{stamp}"
        try:
            if paired.exists():
                paired.unlink()
                removed.append(paired.name)
        except OSError:
            pass
    # Удаляем и осиротевшие config-архивы (например, от старых tar-снимков).
    for path in list(BACKUP_ROOT.iterdir()):
        if not path.is_file():
            continue
        match = _CONFIG_ARCHIVE_RE.match(path.name)
        if not match:
            continue
        if not (BACKUP_ROOT / f"data-{match.group(1)}.sqlite3").exists():
            try:
                path.unlink()
                removed.append(path.name)
            except OSError:
                pass
    return removed


def _agent_backup_control() -> Any | None:
    try:
        from app.context import get_context

        control = getattr(get_context(), "control", None)
    except Exception:  # noqa: BLE001 - вне контекста приложения работаем локально
        return None
    if getattr(control, "mode", "") == "agent" and hasattr(
        control, "create_backup_snapshot"
    ):
        return control
    return None


def _write_runtime_config(text: str) -> None:
    try:
        from app.context import get_context

        control = getattr(get_context(), "control", None)
    except Exception:  # noqa: BLE001 - вне контекста пишем локально
        control = None
    writer = getattr(control, "write_zapret2_config", None)
    if getattr(control, "mode", "") == "agent" and callable(writer):
        try:
            writer(text)
        except Exception as exc:  # noqa: BLE001
            raise OSError(str(exc)) from exc
        return
    atomic_write_bytes(CONFIG_PATH, text.encode("utf-8"), mode=0o600)


def create_data_archive() -> dict:
    agent = _agent_backup_control()
    if agent is not None:
        try:
            doc = db_store.read_config_document("config")
            if doc is None:
                if not CONFIG_PATH.is_file():
                    raise OSError("Конфиг не найден")
                content = CONFIG_PATH.read_text(encoding="utf-8")
            else:
                content = doc["content"]
            result = agent.create_backup_snapshot(
                content, KEEP_DATA_ARCHIVES
            )
            return {
                "data": str(result["data"]),
                "config": str(result["config"]),
                "size": int(result["size"]),
            }
        except BackupError:
            raise
        except Exception as exc:  # noqa: BLE001 - ошибка агента наружу BackupError
            raise BackupError(f"Не удалось создать архив: {exc}") from exc
    BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
    stamp = _now()
    suffix = ""
    counter = 1
    while (
        (BACKUP_ROOT / f"data-{stamp}{suffix}.sqlite3").exists()
        or (BACKUP_ROOT / f"config-{stamp}{suffix}").exists()
        or (BACKUP_ROOT / f"data-{stamp}{suffix}.sqlite3.tmp").exists()
    ):
        suffix = f"-{counter}"
        counter += 1
    data_name = f"data-{stamp}{suffix}.sqlite3"
    data_path = BACKUP_ROOT / data_name
    config_name = f"config-{stamp}{suffix}"
    config_path = BACKUP_ROOT / config_name
    try:
        _atomic_sqlite_backup(data_path)
        doc = db_store.read_config_document("config")
        if doc is None:
            if not CONFIG_PATH.is_file():
                raise OSError("Конфиг не найден")
            content = CONFIG_PATH.read_text(encoding="utf-8")
        else:
            content = doc["content"]
        atomic_write_bytes(config_path, content.encode("utf-8"), mode=0o600)
    except (OSError, sqlite3.Error, ConfigError) as exc:
        data_path.unlink(missing_ok=True)
        data_path.with_name(data_path.name + ".tmp").unlink(missing_ok=True)
        config_path.unlink(missing_ok=True)
        raise BackupError(f"Не удалось создать архив: {exc}") from exc
    _prune_data_archives()
    return {
        "data": data_name,
        "config": config_name,
        "size": data_path.stat().st_size,
    }


def _data_archive_path(filename: str) -> Path:
    if not _DATA_RE.match(filename or ""):
        raise BackupError(f"Некорректное имя архива: {filename!r}")
    path = _safe_child(BACKUP_ROOT, filename)
    if not path.exists():
        raise BackupError(f"Архив не найден: {filename}")
    return path


def _validate_sqlite_snapshot(path: Path) -> None:
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise BackupError(f"Не удалось открыть архив: {exc}") from exc
    try:
        check = conn.execute("PRAGMA integrity_check").fetchone()
        if not check or str(check[0]).lower() != "ok":
            raise BackupError("Повреждён SQLite-архив")
        has_schema = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_meta'"
        ).fetchone()
        if has_schema is None:
            raise BackupError("В архиве нет таблицы schema_meta")
    except sqlite3.Error as exc:
        raise BackupError(f"Повреждён SQLite-архив: {exc}") from exc
    finally:
        conn.close()


def extract_data_archive(filename: str) -> Path:
    path = _data_archive_path(filename)
    _validate_sqlite_snapshot(path)
    target = Path(tempfile.mkdtemp(prefix="zapret2-restore-"))
    try:
        shutil.copy2(path, target / "zapret2.sqlite3")
        return target
    except OSError as exc:
        shutil.rmtree(target, ignore_errors=True)
        raise BackupError(f"Не удалось подготовить архив: {exc}") from exc


def _snapshot_from_source(source: Path) -> Path:
    if source.is_dir():
        candidate = source / "zapret2.sqlite3"
        if not candidate.is_file():
            raise BackupError("В архиве нет файла zapret2.sqlite3")
        return candidate
    if source.is_file():
        return source
    raise BackupError("Источник восстановления не найден")


def replace_data_root(extracted: Path) -> None:
    """Заменить SQLite-БД и пересобрать runtime-артефакты из восстановленной БД."""
    from app import db_migrate

    snapshot = _snapshot_from_source(Path(extracted))
    _validate_sqlite_snapshot(snapshot)
    db_path = Path(db_store.DB_PATH)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = db_path.with_name(db_path.name + ".restore.tmp")
    try:
        with db.maintenance(timeout=10.0):
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            os.close(fd)
            shutil.copyfile(snapshot, tmp)
            os.chmod(tmp, 0o600)
            for suffix in ("-wal", "-shm"):
                Path(str(db_path) + suffix).unlink(missing_ok=True)
            os.replace(tmp, db_path)
            for suffix in ("-wal", "-shm"):
                Path(str(db_path) + suffix).unlink(missing_ok=True)
    except TimeoutError as exc:
        raise BackupError(
            f"Не удалось остановить операции с БД перед восстановлением: {exc}"
        ) from exc
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise BackupError(f"Не удалось восстановить данные: {exc}") from exc

    db_store._invalidate_cache()
    db_store._invalidate_db_mode()
    if not db_store.ensure_ready():
        raise BackupError("Не удалось подготовить БД после восстановления")
    db_store._secure_db_files()
    try:
        db_store.refresh_materialized_working()
    except Exception as exc:  # noqa: BLE001
        raise BackupError(f"Не удалось материализовать БД после восстановления: {exc}") from exc
    try:
        conn = db_store._connect()
        try:
            doc = conn.execute(
                "SELECT content FROM documents WHERE key = 'config'"
            ).fetchone()
            if doc is not None:
                template = str(doc["content"])
                try:
                    rendered = db_migrate.render_full_config(
                        conn, template, asset_root=str(db_store.MATERIALIZE_DIR)
                    )
                    rendered_text = rendered
                except Exception:  # noqa: BLE001
                    rendered_text = template
                db_store.save_config_document(
                    rendered_text, key="config", reason="restore", backup=False,
                )
                _write_runtime_config(rendered_text)
        finally:
            conn.close()
    except (OSError, sqlite3.Error) as exc:
        raise BackupError(f"Не удалось восстановить конфиг: {exc}") from exc
    try:
        from app import materialize

        materialize.materialize_vpn_host_files(strict=True)
    except Exception as exc:  # noqa: BLE001
        raise BackupError(
            f"Не удалось материализовать VPN-данные после восстановления: {exc}"
        ) from exc
