"""Проверка и установка обновлений zapret2 с GitHub Releases."""

# ruff: noqa: F401
from __future__ import annotations

import os
import platform
import shutil
import tarfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from app.update_release import (
    _ARCH_MAP,
    _DIGEST_RE,
    _EXECUTABLES,
    _KEEP_UPDATE_BACKUPS,
    _MAX_DOWNLOAD,
    _MAX_EXTRACT,
    _MAX_JSON,
    _MAX_MEMBERS,
    _SHA_RE,
    _TAG_RE,
    _UNIT_NAMES,
    _VERSION_RE,
    GITHUB_API,
    GITHUB_DOWNLOAD,
    USER_AGENT,
    UpdateError,
    _detect_arch,
    _download,
    _extract,
    _now,
    _request_json,
    _safe_version,
    _Txn,
    _verify_checksums,
    _version_tuple,
    check_updates,
    fetch_release,
)
from app.update_steps import UpdateStepsMixin


class Updater(UpdateStepsMixin):
    def __init__(
        self,
        control: Any,
        validator: Any,
        *,
        host_root: str | Path | None = None,
        install_dir: str | None = None,
        data_root: str | Path | None = None,
        backup_root: str | Path | None = None,
        timeout: float | None = None,
    ) -> None:
        self.control = control
        self.validator = validator
        self.host_root = Path(
            str(host_root or os.getenv("HOST_ROOT", "/host") or "/host")
        ).resolve()
        install_dir = str(
            install_dir or os.getenv("ZAPRET_INSTALL_DIR", "/opt/zapret2") or "/opt/zapret2"
        ).strip()
        if not install_dir.startswith("/") or ".." in PurePosixPath(install_dir).parts:
            raise ValueError(f"Некорректный ZAPRET_INSTALL_DIR: {install_dir!r}")
        self.install_dir = install_dir
        self.install = self.host_root / install_dir.lstrip("/")
        self.data_root = Path(str(
            data_root or os.getenv("ZAPRET_DATA_ROOT", "/var/lib/zapret2") or "/var/lib/zapret2"
        ))
        self.backup_root = Path(str(
            backup_root
            or os.getenv(
                "ZAPRET_BACKUP_ROOT",
                str(self.host_root / "var" / "backups" / "zapret2"),
            )
            or str(self.host_root / "var" / "backups" / "zapret2")
        ))
        self.timeout = float(
            timeout or os.getenv("ZAPRET_UPDATE_TIMEOUT", "180") or "180"
        )
        self.systemd_dirs = (
            self.host_root / "etc" / "systemd" / "system",
            self.host_root / "usr" / "lib" / "systemd" / "system",
        )
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._worker: threading.Thread | None = None
        self._state: dict[str, Any] = {
            "running": False,
            "stage": "idle",
            "started_at": None,
            "finished_at": None,
            "result": None,
            "error": None,
            "log": [],
        }

    # --- публичное API ----------------------------------------------------

    def status(self) -> dict:
        with self._state_lock:
            data = {
                **self._state,
                "log": list(self._state.get("log") or []),
            }
        data["interrupted"] = self._lockfile().exists() and not data["running"]
        return data

    def _lockfile(self) -> Path:
        return self.data_root / "update" / ".updating"

    def update(
        self,
        tag: str | None = None,
        *,
        force: bool = False,
        tarball: str | Path | None = None,
        sha256: str | None = None,
    ) -> dict:
        self._acquire()
        try:
            return self._execute(tag, force=force, tarball=tarball, sha256=sha256)
        finally:
            self._release()

    def start(self, tag: str | None = None, *, force: bool = False) -> None:
        """Запустить обновление в фоне. Прогресс и итог — в status()."""
        self._acquire()
        worker = threading.Thread(
            target=self._background,
            args=(tag,),
            kwargs={"force": force},
            name="zapret2-update",
            daemon=True,
        )
        self._worker = worker
        try:
            worker.start()
        except RuntimeError:
            self._worker = None
            self._release()
            raise

    def wait_for_shutdown(self, timeout: float = 25.0) -> None:
        """Дождаться завершения активного обновления при штатной остановке."""
        worker = self._worker
        if worker is not None and worker.is_alive():
            worker.join(timeout=timeout)

    def _background(self, tag: str | None, *, force: bool) -> None:
        try:
            self._execute(tag, force=force, tarball=None, sha256=None)
        except UpdateError:
            pass
        finally:
            self._release()

    def _acquire(self) -> None:
        if not self._lock.acquire(blocking=False):
            raise UpdateError("Обновление уже выполняется")
        lockfile = self._lockfile()
        try:
            lockfile.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(
                lockfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
            )
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(str(os.getpid()))
        except FileExistsError:
            self._lock.release()
            raise UpdateError(
                "Предыдущее обновление не завершилось: остался маркер "
                f"{lockfile}. Проверьте сервис и удалите маркер вручную."
            ) from None
        except OSError as exc:
            self._lock.release()
            raise UpdateError(
                f"Не удалось создать маркер обновления {lockfile}: {exc}"
            ) from exc
        with self._state_lock:
            self._state.update(
                running=True,
                stage="start",
                started_at=datetime.now().isoformat(timespec="seconds"),
                finished_at=None,
                result=None,
                error=None,
                log=[],
            )
        self._log("старт обновления")

    def _release(self) -> None:
        self._lockfile().unlink(missing_ok=True)
        with self._state_lock:
            self._state["running"] = False
        self._lock.release()

    def _execute(
        self,
        tag: str | None,
        *,
        force: bool,
        tarball: str | Path | None,
        sha256: str | None,
    ) -> dict:
        started = time.monotonic()
        try:
            result = self._apply(
                tag,
                force=force,
                tarball=tarball,
                sha256=sha256,
            )
            duration = round(time.monotonic() - started, 1)
            result["duration"] = duration
            self._log(f"готово за {duration} с")
            with self._state_lock:
                self._state.update(
                    stage="done",
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                    result=dict(result),
                    error=None,
                )
                result["log"] = list(self._state["log"])
            return result
        except Exception as exc:  # noqa: BLE001
            message = str(exc) or exc.__class__.__name__
            with self._state_lock:
                self._state.update(
                    stage="failed",
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                    error=message,
                )
            self._log(f"ошибка: {message}")
            if isinstance(exc, UpdateError):
                raise
            raise UpdateError(message) from exc

    # --- этапы ------------------------------------------------------------

    def _apply(
        self,
        tag: str | None,
        *,
        force: bool,
        tarball: str | Path | None,
        sha256: str | None,
    ) -> dict:
        if not self.install.is_dir():
            raise UpdateError(f"Каталог zapret2 не найден: {self.install}")

        self._stage("current version")
        try:
            current = self.control.version().get("version") or ""
        except Exception as exc:  # noqa: BLE001
            raise UpdateError(f"Не удалось определить версию zapret2: {exc}") from exc

        self._stage("release info")
        release = fetch_release(self.timeout)
        target = (tag or release["tag"]).strip()
        if not _TAG_RE.match(target):
            raise UpdateError(f"Некорректный тег: {target!r}")
        if target != release["tag"]:
            raise UpdateError(
                f"Можно установить только последний релиз {release['tag']}"
            )
        if (
            not force
            and current
            and _version_tuple(target) <= _version_tuple(current)
        ):
            raise UpdateError(
                f"Уже установлена версия {current}; обновление не требуется"
            )

        asset_name = f"zapret2-{target}.tar.gz"
        asset = release["assets"].get(asset_name)
        if not asset:
            raise UpdateError(f"В релизе {target} нет файла {asset_name}")
        digest = _DIGEST_RE.match(str(asset.get("digest") or ""))
        expected = digest.group(1).lower() if digest else sha256

        stage = self.data_root / "update" / f"{_safe_version(target)}-{_now()}"
        if stage.exists():
            shutil.rmtree(stage)
        stage.mkdir(parents=True, exist_ok=True)
        self._log(f"релиз {target}, текущая версия {current or 'неизвестна'}")
        self._log(f"временный каталог: {stage}")

        txn = _Txn()
        try:
            self._stage("download")
            if tarball:
                tarball_path = Path(tarball)
                if not tarball_path.is_file():
                    raise UpdateError(f"Файл не найден: {tarball_path}")
            else:
                tarball_path = stage / asset_name
                self._log(f"скачивание {asset_name}")
                info = _download(
                    f"{GITHUB_DOWNLOAD}/{target}/{asset_name}",
                    tarball_path,
                    expected,
                    self.timeout,
                )
                self._log(
                    f"скачано {info['size']} байт, sha256 {info['sha256']}"
                )

            sha_path = stage / "sha256sum.txt"
            sha_asset = release["assets"].get("sha256sum.txt")
            sha_digest = _DIGEST_RE.match(
                str((sha_asset or {}).get("digest") or "")
            )
            if not tarball:
                self._log("скачивание sha256sum.txt")
                _download(
                    f"{GITHUB_DOWNLOAD}/{target}/sha256sum.txt",
                    sha_path,
                    sha_digest.group(1).lower() if sha_digest else None,
                    self.timeout,
                )

            self._stage("extract")
            release_root, extract_base = _extract(
                tarball_path, stage / "extract"
            )
            self._log(f"распаковано: {release_root.name}")

            self._stage("checksums")
            checks = None
            if sha_path.is_file():
                checks = _verify_checksums(extract_base, sha_path)
                self._log(
                    f"sha256sum: проверено {checks['checked']} файлов"
                )
            else:
                self._log("sha256sum: пропущено (локальный архив)")

            self._stage("sanity")
            for required in (
                "config.default",
                "init.d/sysv/zapret2",
                "lua/zapret-lib.lua",
                "common",
            ):
                if not (release_root / required).exists():
                    raise UpdateError(
                        f"В релизе отсутствует обязательный элемент: {required}"
                    )
            arch = _detect_arch(release_root, self.install)
            bin_dir = release_root / "binaries" / arch
            for name in ("nfqws2", "ip2net", "mdig"):
                if not (bin_dir / name).is_file():
                    raise UpdateError(
                        f"В релизе нет binaries/{arch}/{name}"
                    )
            self._log(f"архитектура: {arch}")

            self._stage("preflight")
            self._preflight_binary(bin_dir / "nfqws2", target)

            self._stage("backup")
            backup = self._backup_install(current)
            self._log(f"бэкап: {self._display(backup)}")
            removed = self._prune_backups()
            if removed:
                self._log(
                    "удалены старые бэкапы обновления: "
                    + ", ".join(removed)
                )

            self._stage("stage tree")
            agent_mode = getattr(self.control, "mode", "") == "agent"
            if agent_mode:
                new_tree = stage / "new"
            else:
                new_tree = self.install.parent / (
                    f"{self.install.name}.new.{_now()}"
                )
            if new_tree.exists():
                shutil.rmtree(new_tree)
            shutil.copytree(release_root, new_tree, symlinks=True)
            preserved = self._overlay_preserved(self.install, new_tree)
            self._log(
                "сохранено: " + (", ".join(preserved) if preserved else "—")
            )
            self._ensure_binary_links(new_tree, arch)
            self._default_files(new_tree)
            self._fix_perms(new_tree, arch)
            if not (new_tree / "config").is_file():
                raise UpdateError("В новом дереве нет config")
            self._log(f"подготовлено дерево: {new_tree}")
            txn.new_tree = new_tree

            self._stage("units")
            unit_targets = self._unit_targets(release_root)
            txn.unit_backup = self._backup_units(unit_targets)

            self._stage("stop")
            try:
                txn.was_active = (
                    self.control.status().get("state") == "active"
                )
            except Exception:  # noqa: BLE001
                txn.was_active = True
            txn.service_stopped = True
            self._service_stop()

            self._stage("swap")
            old_tree: Path | None = None
            old_name: str | None = None
            if agent_mode:
                try:
                    old_name = self.control.install_zapret2_tree(
                        self._host_visible(new_tree)
                    )
                except Exception as exc:  # noqa: BLE001
                    raise UpdateError(
                        f"Не удалось заменить файлы zapret2: {exc}"
                    ) from exc
                txn.agent_old = old_name
            else:
                old_tree = self.install.parent / (
                    f"{self.install.name}.old.{_now()}"
                )
                if old_tree.exists():
                    shutil.rmtree(old_tree)
                txn.old_tree = old_tree
                os.replace(self.install, old_tree)
                try:
                    os.replace(new_tree, self.install)
                except Exception:
                    os.replace(old_tree, self.install)
                    raise
            txn.swapped = True
            self._log(f"установлены файлы {target}")

            self._stage("units install")
            changed_units = self._install_units(unit_targets, txn.unit_backup)
            if changed_units:
                txn.units_modified = True
                self._daemon_reload()
                self._log("обновлены unit-файлы: " + ", ".join(changed_units))
            else:
                self._log("unit-файлы без изменений")

            self._stage("validate")
            validation = self._validate_installed_config()
            self._log(
                "конфиг проверен: dry-run={} lua={}".format(
                    "ok" if validation.get("dry_run", {}).get("ok") else "—",
                    "ok" if validation.get("lua", {}).get("ok") else "—",
                )
            )

            self._stage("start")
            status = self._service_start()

            self._stage("cleanup")
            if agent_mode and old_name:
                try:
                    self.control.cleanup_zapret2_backup(old_name)
                    self._log(f"удалено старое дерево: {old_name}")
                except Exception as exc:  # noqa: BLE001
                    self._log(f"не удалось удалить старое дерево: {exc}")
            elif old_tree is not None:
                shutil.rmtree(old_tree, ignore_errors=True)
                self._log(f"удалено старое дерево: {old_tree.name}")

            return {
                "ok": True,
                "from": current or None,
                "to": target,
                "asset": asset_name,
                "asset_size": asset.get("size") or None,
                "sha256": expected,
                "backup": self._display(backup),
                "checksums": checks,
                "validation": validation,
                "units_updated": changed_units,
                "status": status,
            }
        except Exception as exc:
            detail = str(exc) or exc.__class__.__name__
            detail = self._rollback(detail, txn)
            raise UpdateError(detail) from exc
        finally:
            shutil.rmtree(stage, ignore_errors=True)

    def _backup_units(
        self, targets: list[tuple[Path, Path]]
    ) -> list[tuple[str, Path, Path]]:
        if not targets:
            return []
        if getattr(self.control, "mode", "") == "agent":
            destinations = {dest.name: dest for _source, dest in targets}
            try:
                result = self.control.backup_units(list(destinations))
            except Exception as exc:  # noqa: BLE001
                raise UpdateError(
                    f"Не удалось сохранить unit-файлы: {exc}"
                ) from exc
            directory_name = str(result.get("directory") or "")
            if not directory_name or "/" in directory_name or "\\" in directory_name:
                raise UpdateError("host-agent вернул некорректный каталог unit-бэкапа")
            directory = self.backup_root / directory_name
            files = result.get("files") if isinstance(result, dict) else None
            if not isinstance(files, list):
                raise UpdateError("host-agent вернул некорректный список unit-бэкапа")
            agent_backups: list[tuple[str, Path, Path]] = []
            for name in files:
                destination = destinations.get(str(name))
                if destination is None:
                    continue
                agent_backups.append((
                    destination.name, directory / destination.name, destination,
                ))
            self._log(f"бэкап unit-файлов: {self._display(directory)}")
            return agent_backups
        stamp = _now()
        directory = self.backup_root / f"units-{stamp}"
        counter = 1
        while directory.exists():
            directory = self.backup_root / f"units-{stamp}-{counter}"
            counter += 1
        directory.mkdir(parents=True, exist_ok=True)
        backups: list[tuple[str, Path, Path]] = []
        for _source, destination in targets:
            backup = directory / destination.name
            shutil.copy2(destination, backup)
            backups.append((destination.name, backup, destination))
        self._log(f"бэкап unit-файлов: {self._display(directory)}")
        return backups

    def _service_stop(self) -> None:
        self.control.action("stop")
        self._wait_state({"inactive", "failed"}, 15, "остановки")

    def _service_start(self) -> dict:
        self.control.action("start")
        self._wait_state({"active"}, 20, "запуска")
        return self.control.status()

    def _wait_state(
        self, wanted: set[str], timeout: float, label: str
    ) -> None:
        deadline = time.monotonic() + timeout
        last: dict | None = None
        while time.monotonic() < deadline:
            last = self.control.status()
            if last.get("state") in wanted:
                if wanted != {"active"} or last.get("sub_state") in (
                    "running",
                    "exited",
                ):
                    return
            time.sleep(0.5)
        raise UpdateError(
            f"Сервис не дождался {label}: "
            f"{last.get('state') if last else '—'}"
            f"/{last.get('sub_state') if last else '—'}"
        )

    def _rollback(self, detail: str, txn: _Txn) -> str:
        swapped = txn.swapped
        service_stopped = txn.service_stopped
        old_tree = txn.old_tree
        new_tree = txn.new_tree
        install = self.install
        backup_units = txn.unit_backup if txn.units_modified else []

        if not swapped and not service_stopped and not backup_units:
            if new_tree is not None:
                shutil.rmtree(new_tree, ignore_errors=True)
            return detail

        self._log("откат…")
        rollback_errors: list[str] = []

        try:
            if swapped:
                if getattr(self.control, "mode", "") == "agent":
                    if not txn.agent_old:
                        raise UpdateError("откат: старое дерево не сохранено")
                    try:
                        self.control.action("stop")
                    except Exception:  # noqa: BLE001
                        pass
                    failed_name = self.control.rollback_zapret2_tree(
                        txn.agent_old
                    )
                    self._log(
                        f"файлы возвращены, сбойное дерево: {failed_name}"
                    )
                else:
                    if old_tree is None:
                        raise UpdateError("откат: старое дерево не сохранено")
                    failed = install.parent / (
                        f"{install.name}.failed.{_now()}"
                    )
                    try:
                        self.control.action("stop")
                    except Exception:  # noqa: BLE001
                        pass
                    if failed.exists():
                        shutil.rmtree(failed, ignore_errors=True)
                    os.replace(install, failed)
                    os.replace(old_tree, install)
                    self._log(f"файлы возвращены, сбойное дерево: {failed.name}")
            elif new_tree is not None:
                shutil.rmtree(new_tree, ignore_errors=True)
        except Exception as exc:  # noqa: BLE001
            rollback_errors.append(str(exc) or exc.__class__.__name__)

        if backup_units:
            try:
                self._restore_units(backup_units)
                self._daemon_reload()
                self._log("unit-файлы восстановлены")
            except Exception as exc:  # noqa: BLE001
                rollback_errors.append(str(exc) or exc.__class__.__name__)

        if (swapped or service_stopped) and txn.was_active:
            try:
                self._service_start()
                self._log("сервис запущен после отката")
            except Exception as exc:  # noqa: BLE001
                rollback_errors.append(str(exc) or exc.__class__.__name__)

        if rollback_errors:
            return (
                detail
                + "; ОТКАТ НЕ УДАЛСЯ: "
                + "; ".join(rollback_errors)
            )
        return detail + "; выполнен откат"

    # --- утилиты ----------------------------------------------------------

    def _stage(self, name: str) -> None:
        with self._state_lock:
            self._state["stage"] = name
        self._log("этап: " + name)

    def _log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        with self._state_lock:
            log = self._state.setdefault("log", [])
            log.append(f"{stamp} {message}")
            if len(log) > 200:
                del log[:-200]

    def _host_visible(self, path: Path) -> str:
        try:
            relative = path.resolve().relative_to(self.host_root)
        except (OSError, ValueError):
            return str(path)
        return "/" + relative.as_posix()

    def _display(self, path: Path) -> str:
        return self._host_visible(path)

