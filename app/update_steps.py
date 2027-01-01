"""Этапы обновления zapret2: backup, дерево, systemd-units и валидация."""
from __future__ import annotations

import os
import shutil
import tarfile
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from app.config_model import ConfigModel
from app.strategies import (
    StrategyError,
    StrategySet,
    parse_strategy_options,
    serialize_strategy_set,
)
from app.update_release import (
    _EXECUTABLES,
    _KEEP_UPDATE_BACKUPS,
    _UNIT_NAMES,
    _VERSION_RE,
    UpdateError,
    _now,
    _safe_version,
    _version_tuple,
)
from app.validator import DryRunError


class UpdateStepsMixin:
    if TYPE_CHECKING:
        control: Any
        validator: Any
        install: Path
        backup_root: Path
        systemd_dirs: tuple[Path, ...]

        def _log(self, message: str) -> None: ...

        def _display(self, path: Path) -> str: ...

        def _host_visible(self, path: Path) -> str: ...

    def _preflight_binary(self, binary: Path, target: str) -> None:
        if getattr(self.control, "mode", "") == "mock":
            self._log("preflight: пропущено в mock-режиме")
            return
        if not os.access(binary, os.X_OK):
            try:
                os.chmod(binary, 0o755)
            except OSError as exc:
                raise UpdateError(
                    f"Не удалось выставить права на новый nfqws2: {exc}"
                ) from exc
        try:
            proc = self.control.run_host(
                self._host_visible(binary), ["--version"], timeout=30
            )
        except Exception as exc:  # noqa: BLE001
            raise UpdateError(
                f"Новый nfqws2 не запускается: {exc}"
            ) from exc
        output = ((proc.stdout or "") + (proc.stderr or "")).strip()
        if proc.returncode != 0:
            raise UpdateError(
                "Новый nfqws2 не запускается: "
                + (output[-1000:] or f"код {proc.returncode}")
            )
        match = _VERSION_RE.search(output)
        if match and _version_tuple(match.group(0)) != _version_tuple(target):
            raise UpdateError(
                f"Новый бинарник сообщил версию {match.group(0)}, "
                f"ожидалась {target}"
            )
        self._log(f"preflight: {output.splitlines()[0] if output else 'ok'}")

    def _backup_install(self, current: str) -> Path:
        if getattr(self.control, "mode", "") == "agent":
            try:
                name = self.control.backup_zapret2_install(_safe_version(current))
            except Exception as exc:  # noqa: BLE001 - ошибка агента наружу UpdateError
                raise UpdateError(
                    f"Не удалось создать бэкап /opt/zapret2: {exc}"
                ) from exc
            if not isinstance(name, str) or "/" in name or "\\" in name:
                raise UpdateError("host-agent вернул некорректное имя бэкапа")
            return self.backup_root / name
        self.backup_root.mkdir(parents=True, exist_ok=True)
        stamp = _now()
        name = f"zapret2-{_safe_version(current)}-{stamp}.tar.gz"
        target = self.backup_root / name
        counter = 1
        while target.exists():
            target = self.backup_root / (
                f"zapret2-{_safe_version(current)}-{stamp}-{counter}.tar.gz"
            )
            counter += 1
        try:
            fd = os.open(
                target,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o640,
            )
            with os.fdopen(fd, "wb") as raw_handle:
                with tarfile.open(fileobj=raw_handle, mode="w:gz") as archive:
                    archive.add(self.install, arcname=self.install.name)
            os.chmod(target, 0o640)
        except (OSError, tarfile.TarError) as exc:
            target.unlink(missing_ok=True)
            raise UpdateError(
                f"Не удалось создать бэкап {self._display(target)}: {exc}"
            ) from exc

        try:
            with tarfile.open(target, "r:gz") as archive:
                members = archive.getmembers()
            if not members:
                raise UpdateError("Бэкап получился пустым")
        except (OSError, tarfile.TarError) as exc:
            raise UpdateError(
                f"Бэкап {self._display(target)} повреждён: {exc}"
            ) from exc
        return target

    def _prune_backups(self) -> list[str]:
        if getattr(self.control, "mode", "") == "agent":
            try:
                removed_agent = self.control.prune_zapret2_backups(
                    _KEEP_UPDATE_BACKUPS
                )
            except Exception as exc:  # noqa: BLE001 - чистка best-effort
                self._log(f"не удалось удалить старые бэкапы: {exc}")
                return []
            return [str(item) for item in removed_agent]
        items: list[tuple[float, Path]] = []
        for path in self.backup_root.glob("zapret2-*.tar.gz"):
            try:
                items.append((path.stat().st_mtime, path))
            except OSError:
                continue
        items.sort(key=lambda pair: pair[0], reverse=True)
        removed: list[str] = []
        for _mtime, old in items[_KEEP_UPDATE_BACKUPS:]:
            try:
                old.unlink()
                removed.append(old.name)
            except OSError:
                continue
        return removed

    def _overlay_preserved(self, old: Path, new: Path) -> list[str]:
        preserved: list[str] = []

        def copy_file(source: Path) -> None:
            relative = source.relative_to(old)
            target = new / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target, follow_symlinks=False)
            preserved.append(relative.as_posix())

        config = old / "config"
        if config.is_file():
            copy_file(config)
        for backup in sorted(old.glob("config.bak.*")):
            if backup.is_file():
                copy_file(backup)

        for pattern in (
            "zapret-hosts-user*.txt",
            "zapret-hosts-auto.txt",
            "zapret-ip-user*.txt",
        ):
            for item in sorted((old / "ipset").glob(pattern)):
                if item.is_file():
                    copy_file(item)

        for custom in sorted(old.glob("init.d/*/custom.d")):
            if custom.is_dir():
                relative = custom.relative_to(old)
                target = new / relative
                target.mkdir(parents=True, exist_ok=True)
                shutil.copytree(custom, target, dirs_exist_ok=True, symlinks=True)
                preserved.append(relative.as_posix() + "/")

        if not (new / "config").is_file():
            default = new / "config.default"
            if default.is_file():
                shutil.copy2(default, new / "config")
                os.chmod(new / "config", 0o640)
                preserved.append("config (из config.default)")
        return preserved

    def _default_files(self, tree: Path) -> None:
        """Создать недостающие файлы так же, как default_files в install_easy.sh."""
        ipset = tree / "ipset"
        ipset.mkdir(parents=True, exist_ok=True)
        exclude = ipset / "zapret-hosts-user-exclude.txt"
        exclude_default = ipset / "zapret-hosts-user-exclude.txt.default"
        if not exclude.exists() and exclude_default.is_file():
            shutil.copy2(exclude_default, exclude)
        user = ipset / "zapret-hosts-user.txt"
        if not user.exists():
            user.write_text("nonexistent.domain\n", encoding="utf-8")
        ipban = ipset / "zapret-hosts-user-ipban.txt"
        if not ipban.exists():
            ipban.touch()
        (tree / "tmp").mkdir(exist_ok=True)
        for custom in tree.glob("init.d/*/custom.d"):
            custom.mkdir(parents=True, exist_ok=True)

    def _ensure_binary_links(self, tree: Path, arch: str) -> None:
        for name, folder in (
            ("nfqws2", "nfq2"),
            ("ip2net", "ip2net"),
            ("mdig", "mdig"),
        ):
            binary = tree / "binaries" / arch / name
            if not binary.is_file():
                raise UpdateError(f"В релизе нет {binary.relative_to(tree)}")
            link = tree / folder / name
            if link.is_symlink() or link.exists():
                if link.is_dir() and not link.is_symlink():
                    raise UpdateError(f"Неожиданный каталог: {link}")
                link.unlink()
            try:
                os.symlink(f"../binaries/{arch}/{name}", link)
            except OSError:
                # Windows без режима разработчика — раскладываем копии.
                shutil.copy2(binary, link)
                os.chmod(link, 0o755)

    def _fix_perms(self, tree: Path, arch: str) -> None:
        for current, dirs, files in os.walk(tree, followlinks=False):
            base = Path(current)
            for name in dirs:
                path = base / name
                if not path.is_symlink():
                    os.chmod(path, 0o755)
            for name in files:
                path = base / name
                if path.is_symlink():
                    continue
                relative = path.relative_to(tree).as_posix()
                parts = PurePosixPath(relative).parts
                if (
                    "binaries" in parts
                    and name in {"dvtws2", "nfqws2", "ip2net", "mdig"}
                ):
                    os.chmod(path, 0o755)
                elif relative in _EXECUTABLES:
                    os.chmod(path, 0o755)
                elif relative == "config" or name.startswith("config.bak."):
                    os.chmod(path, 0o640)
                else:
                    os.chmod(path, 0o644)

    def _unit_targets(self, release_root: Path) -> list[tuple[Path, Path]]:
        source_dir = release_root / "init.d" / "systemd"
        targets: list[tuple[Path, Path]] = []
        for name in _UNIT_NAMES:
            source = source_dir / name
            if not source.is_file():
                continue
            for base in self.systemd_dirs:
                destination = base / name
                if destination.is_symlink():
                    self._log(
                        f"unit {destination} — симлинк, не трогаю"
                    )
                    break
                if destination.exists():
                    targets.append((source, destination))
                    break
        return targets

    def _install_units(
        self,
        targets: list[tuple[Path, Path]],
        backups: list[tuple[str, Path, Path]],
    ) -> list[str]:
        if not targets:
            return []
        changed: list[str] = []
        for source, destination in targets:
            try:
                old = destination.read_bytes()
                new = source.read_bytes()
            except OSError as exc:
                raise UpdateError(
                    f"Не удалось прочитать unit {destination.name}: {exc}"
                ) from exc
            if old == new:
                continue
            if getattr(self.control, "mode", "") == "agent":
                try:
                    self.control.write_unit(
                        destination.name, new.decode("utf-8")
                    )
                except Exception as exc:  # noqa: BLE001
                    raise UpdateError(
                        f"Не удалось обновить unit {destination.name}: {exc}"
                    ) from exc
            else:
                temporary = destination.with_name(
                    f".{destination.name}.tmp.{os.getpid()}"
                )
                try:
                    temporary.write_bytes(new)
                    os.chmod(temporary, 0o644)
                    os.replace(temporary, destination)
                except OSError as exc:
                    temporary.unlink(missing_ok=True)
                    raise UpdateError(
                        f"Не удалось обновить unit {destination.name}: {exc}"
                    ) from exc
            changed.append(destination.name)
        return changed

    def _restore_units(
        self, backups: list[tuple[str, Path, Path]]
    ) -> None:
        for _, backup, destination in backups:
            if backup.is_file():
                if getattr(self.control, "mode", "") == "agent":
                    try:
                        self.control.write_unit(
                            destination.name, backup.read_text(encoding="utf-8")
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    continue
                temporary = destination.with_name(
                    f".{destination.name}.restore.{os.getpid()}"
                )
                shutil.copy2(backup, temporary)
                os.replace(temporary, destination)

    def _daemon_reload(self) -> None:
        if getattr(self.control, "mode", "") == "mock":
            return
        proc = self.control.run_host(
            "systemctl", ["daemon-reload"], timeout=30
        )
        if proc.returncode != 0:
            message = (
                (proc.stderr or proc.stdout or "").strip()
                or "systemctl daemon-reload завершился с ошибкой"
            )
            raise UpdateError(message)

    def _validate_installed_config(self) -> dict:
        path = self.install / "config"
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise UpdateError(f"Не удалось прочитать config: {exc}") from exc
        model = ConfigModel(content)
        entry = model.by_name.get("NFQWS2_OPT")
        if entry is None:
            return {
                "skipped": True,
                "reason": "в конфиге нет NFQWS2_OPT",
            }
        try:
            strategy_set = parse_strategy_options(entry.value)
            text = serialize_strategy_set(
                StrategySet(
                    global_lines=[],
                    strategies=strategy_set.strategies,
                )
            )
            dry = self.validator.validate(
                strategy_set.global_lines, text.splitlines()
            )
            lua = self.validator.validate_lua(strategy_set.global_lines)
        except (StrategyError, DryRunError) as exc:
            raise UpdateError(f"Проверка конфига не прошла: {exc}") from exc
        return {"dry_run": dry, "lua": lua}
