"""Единый центр обновлений: проект, zapret2, AmneziaWG, VLESS (sing-box) и SmartDNS.

Проверки идут напрямую к GitHub из контейнера панели (там уже работает
обновление zapret2). Само обновление выполняет фоновый поток:

  * zapret2 — существующий Updater (скачивание/распаковка/сервис);
  * AmneziaWG — существующий AwgUpdater (awg + amneziawg-go);
  * VLESS — install-vless.sh (статический релиз sing-box) + рестарт юнита;
  * проект — отдельный systemd-юнит на хосте: панель перезапустится, поэтому
    обновление должно пережить её рестарт.

Состояние задания лежит в файле /var/lib/zapret2/upgrades.json — он на
смонтированном томе и переживает пересборку контейнера.
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.github import request_json as _github_request

GITHUB_PROJECT = "Death-Router/smart-dpi-vpn"
GITHUB_SINGBOX = "SagerNet/sing-box"
GITHUB_SMARTDNS = "pymumu/smartdns"
SMARTDNS_ASSET = "smartdns-x86_64"
USER_AGENT = "smart-dpi-vpn-panel/1"
STATE_PATH = Path(os.getenv("UPGRADES_STATE", "/var/lib/zapret2/upgrades.json"))
CHECK_CACHE_PATH = Path(os.getenv("UPGRADES_CHECK_CACHE", "/var/lib/zapret2/upgrades_check.json"))
PROJECT_SCRIPT = "/usr/local/sbin/update-project.sh"
SINGBOX_INSTALL = "/usr/local/sbin/install-vless.sh"
# запасной путь: скрипт лежит в исходниках, если install.sh ещё не переустанавливали
SINGBOX_INSTALL_SRC = "/opt/smart-dpi-vpn.src/packaging/scripts/install-vless.sh"
SMARTDNS_INSTALL = "/usr/local/sbin/install-smartdns.sh"
SMARTDNS_INSTALL_SRC = "/opt/smart-dpi-vpn.src/packaging/scripts/install-smartdns.sh"
SMARTDNS_VERSION_FILE = "/opt/smartdns/VERSION"
VLESS_UNIT = "vless-client"
SMARTDNS_UNIT = "smart-dns"
PROJECT_UNIT = "smart-dpi-project-update"
MAX_LOG = 120

COMPONENTS = {
    "project": "Проект (панель + роутер)",
    "zapret2": "zapret2",
    "awg": "AmneziaWG (awg + amneziawg-go)",
    "vless": "VLESS (sing-box)",
    "smartdns": "SmartDNS (DNS-ядро)",
}
RUN_ORDER = ("zapret2", "awg", "vless", "smartdns", "project")


class UpgradeError(RuntimeError):
    """Проверка или запуск обновления не удались."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _get_json(url: str, timeout: float = 12.0) -> dict:
    data = _github_request(
        url,
        user_agent=USER_AGENT,
        timeout=timeout,
        error_cls=UpgradeError,
    )
    if not isinstance(data, dict):
        raise UpgradeError("GitHub вернул неожиданный ответ")
    return data


def _version_tuple(text: str) -> tuple[int, ...]:
    digits = "".join(ch if ch.isdigit() else "." for ch in str(text))
    return tuple(int(part) for part in digits.split(".") if part) or (0,)


def _latest_singbox() -> str:
    data = _get_json(
        f"https://api.github.com/repos/{GITHUB_SINGBOX}/releases/latest"
    )
    tag = str(data.get("tag_name") or "").strip()
    if not tag:
        raise UpgradeError("GitHub не вернул тег sing-box")
    return tag.lstrip("v")


def _latest_smartdns() -> dict:
    data = _get_json(
        f"https://api.github.com/repos/{GITHUB_SMARTDNS}/releases/latest"
    )
    tag = str(data.get("tag_name") or "").strip()
    if not tag:
        raise UpgradeError("GitHub не вернул тег SmartDNS")
    digest = ""
    url = ""
    for asset in data.get("assets") or []:
        if isinstance(asset, dict) and asset.get("name") == SMARTDNS_ASSET:
            raw = str(asset.get("digest") or "").strip().lower()
            if raw.startswith("sha256:"):
                digest = raw.split(":", 1)[1]
            url = str(asset.get("browser_download_url") or "")
            break
    return {"tag": tag, "digest": digest, "url": url}


def _installed_smartdns_version(control: Any) -> str:
    try:
        proc = control.run_host("cat", [SMARTDNS_VERSION_FILE], timeout=10)
    except Exception:  # noqa: BLE001 - нет файла/доступа
        return ""
    if proc is None or proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip().splitlines()[0].strip() if proc.stdout else ""


def _latest_project_commit() -> dict:
    data = _get_json(
        f"https://api.github.com/repos/{GITHUB_PROJECT}/commits/main"
    )
    sha = str(data.get("sha") or "")
    if not sha:
        raise UpgradeError("GitHub не вернул коммит проекта")
    message = str((data.get("commit") or {}).get("message") or "").splitlines()
    return {"sha": sha, "short": sha[:7], "message": message[0] if message else ""}


def _project_revision() -> str:
    from app.version import revision

    return (revision() or "").strip() or "unknown"


def check_project() -> dict:
    item = {
        "id": "project",
        "label": COMPONENTS["project"],
        "current": _project_revision(),
        "latest": None,
        "update_available": False,
        "detail": "",
        "error": None,
    }
    try:
        commit = _latest_project_commit()
    except UpgradeError as exc:
        item["error"] = str(exc)
        return item
    item["latest"] = commit["short"]
    item["detail"] = commit["message"]
    current = item["current"]
    item["update_available"] = (
        current == "unknown" or not commit["sha"].startswith(current)
    )
    return item


def check_zapret2(control: Any) -> dict:
    from app.update import UpdateError, check_updates

    item: dict[str, Any] = {
        "id": "zapret2",
        "label": COMPONENTS["zapret2"],
        "current": "",
        "latest": None,
        "update_available": False,
        "detail": "",
        "error": None,
    }
    try:
        item["current"] = control.version().get("version") or ""
    except Exception as exc:  # noqa: BLE001
        item["error"] = str(exc)
        return item
    try:
        info = check_updates(item["current"])
    except (UpdateError, UpgradeError, OSError) as exc:
        item["error"] = str(exc)
        return item
    item["latest"] = info.get("latest")
    item["update_available"] = bool(info.get("update_available"))
    item["detail"] = f"релиз {info.get('published_at') or ''}".strip()
    return item


def check_awg(control: Any) -> dict:
    from app.awg_update import AwgUpdateError
    from app.awg_update import check as awg_check

    item = {
        "id": "awg",
        "label": COMPONENTS["awg"],
        "current": "",
        "latest": None,
        "update_available": False,
        "detail": "",
        "error": None,
    }
    try:
        info = awg_check(control)
    except (AwgUpdateError, UpgradeError, OSError) as exc:
        item["error"] = str(exc)
        return item
    tools, go = info.get("tools") or {}, info.get("go") or {}
    item["current"] = f"awg {tools.get('installed') or '—'} · go {go.get('installed') or '—'}"
    item["latest"] = f"awg {tools.get('latest') or '—'} · go {go.get('latest') or '—'}"
    item["update_available"] = bool(
        tools.get("update_available") or go.get("update_available")
    )
    item["error"] = info.get("error")
    return item


def check_vless(xray: Any) -> dict:
    item = {
        "id": "vless",
        "label": COMPONENTS["vless"],
        "current": "",
        "latest": None,
        "update_available": False,
        "detail": "",
        "error": None,
    }
    versions = xray.versions()
    item["current"] = str(versions.get("version") or "не установлен")
    try:
        latest = _latest_singbox()
    except UpgradeError as exc:
        item["error"] = str(exc)
        return item
    item["latest"] = latest
    current = str(versions.get("version") or "")
    item["update_available"] = bool(latest) and (
        not current or _version_tuple(latest) > _version_tuple(current)
    )
    item["detail"] = "движок sing-box" if versions.get("installed") else "не установлен"
    return item


def check_smartdns(control: Any) -> dict:
    item = {
        "id": "smartdns",
        "label": COMPONENTS["smartdns"],
        "current": "",
        "latest": None,
        "update_available": False,
        "detail": "",
        "error": None,
    }
    current = _installed_smartdns_version(control)
    item["current"] = current or "не установлен"
    try:
        info = _latest_smartdns()
    except UpgradeError as exc:
        item["error"] = str(exc)
        return item
    latest = str(info.get("tag") or "")
    item["latest"] = latest or None
    item["update_available"] = bool(latest) and (
        not current or _version_tuple(latest) > _version_tuple(current)
    )
    item["detail"] = "DNS-ядро SmartDNS" if current else "не установлен"
    return item


def check_all(control: Any, xray: Any) -> dict:
    items = [
        check_project(),
        check_zapret2(control),
        check_awg(control),
        check_vless(xray),
        check_smartdns(control),
    ]
    return {"items": items, "checked_at": _now()}


def save_check_cache(data: dict, at: float | None = None) -> float:
    """Сохранить результат проверки обновлений на диск (для бейджа Update)."""
    stamp = float(time.time() if at is None else at)
    try:
        CHECK_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CHECK_CACHE_PATH.with_name(CHECK_CACHE_PATH.name + ".tmp")
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"at": stamp, "data": data}, fh, ensure_ascii=False)
            fh.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, CHECK_CACHE_PATH)
    except OSError:
        pass
    return stamp


def load_check_cache() -> tuple[dict | None, float]:
    try:
        raw = json.loads(CHECK_CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, 0.0
    if not isinstance(raw, dict) or not isinstance(raw.get("data"), dict):
        return None, 0.0
    try:
        at = float(raw.get("at") or 0.0)
    except (TypeError, ValueError):
        at = 0.0
    return raw["data"], at


def _state_finished_epoch() -> float:
    """Время завершения последнего обновления из upgrades.json (0.0 при ошибке)."""
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0.0
    raw = state.get("finished_at") if isinstance(state, dict) else None
    if not raw:
        return 0.0
    try:
        parsed = datetime.fromisoformat(str(raw))
    except ValueError:
        return 0.0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def check_cache_summary() -> dict:
    """Сводка последней проверки для кнопки Update (без походов в GitHub)."""
    data, at = load_check_cache()
    if not data:
        return {"available": False, "count": 0, "checked_at": None, "age_sec": None}
    age = int(max(0.0, time.time() - at)) if at else None
    # После завершённого обновления старый кэш проверки уже неактуален:
    # иначе кнопка остаётся красной до следующей проверки GitHub.
    if at and _state_finished_epoch() > at:
        return {
            "available": False,
            "count": 0,
            "checked_at": data.get("checked_at"),
            "age_sec": age,
            "stale": True,
        }
    items = [item for item in (data.get("items") or []) if isinstance(item, dict)]
    count = sum(1 for item in items if item.get("update_available"))
    return {
        "available": count > 0,
        "count": count,
        "checked_at": data.get("checked_at"),
        "age_sec": age,
    }


class UpgradeRunner:
    def __init__(self, control: Any, updater: Any, awg_updater: Any, xray: Any) -> None:
        self.control = control
        self.updater = updater
        self.awg_updater = awg_updater
        self.xray = xray
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    # --- состояние --------------------------------------------------------

    def status(self) -> dict:
        try:
            data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        running = bool(data.get("running"))
        if self._thread is not None and self._thread.is_alive():
            running = True
        data.setdefault("running", False)
        data["running"] = running
        data.setdefault("components", [])
        data.setdefault("log", [])
        # Самолечение старых состояний: если перезапуск панели уже был,
        # строка проекта не должна оставаться «started» (иначе в модалке
        # навсегда висит «обновляется» и старое время финиша).
        if not data.get("project_update"):
            for comp in data.get("components") or []:
                if (isinstance(comp, dict) and comp.get("id") == "project"
                        and comp.get("state") == "started"):
                    comp["state"] = "done"
                    comp["detail"] = "панель перезапущена"
                    restarted = data.get("project_restarted_at")
                    if restarted:
                        data["finished_at"] = restarted
        return data

    def clear_project_update(self) -> None:
        """Сбросить флаг «панель перезапускается» после старта нового процесса.

        project_update ставится перед запуском update-project.sh и переживает
        перезапуск контейнера в файле состояния. Если его не сбросить, фронтенд
        на каждой загрузке страницы снова открывает окно «Обновления» и ждёт
        перезапуск панели.
        """
        with self._lock:
            data = self._read()
            if not isinstance(data, dict) or not data.get("project_update"):
                return
            data["project_update"] = False
            now = _now()
            data["project_restarted_at"] = now
            data["finished_at"] = now
            data["note"] = "проект обновлён, панель перезапущена"
            # Завершаем строку «обновляется», иначе после перезапуска панели
            # в модалке навсегда висит «started» и старое время финиша.
            for comp in data.get("components") or []:
                if (isinstance(comp, dict) and comp.get("id") == "project"
                        and comp.get("state") == "started"):
                    comp["state"] = "done"
                    comp["detail"] = "панель перезапущена"
            data.setdefault("log", []).append(f"{now} project: панель перезапущена")
            try:
                self._save(data)
            except OSError:
                pass

    def _save(self, data: dict) -> None:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_PATH.with_name(STATE_PATH.name + ".tmp")
        payload = dict(data)
        payload["log"] = list(payload.get("log") or [])[-MAX_LOG:]
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, STATE_PATH)

    # --- запуск -----------------------------------------------------------

    def start(self, components: list[str], force: bool = False) -> dict:
        ids = [item for item in components if item in COMPONENTS]
        if not ids:
            raise UpgradeError("не выбран ни один компонент")
        with self._lock:
            current = self.status()
            if current.get("running"):
                raise UpgradeError("обновление уже выполняется")
            if current.get("project_update"):
                raise UpgradeError(
                    "обновление проекта уже выполняется — панель перезапускается"
                )
            ordered = [item for item in RUN_ORDER if item in ids]
            state = {
                "running": True,
                "started_at": _now(),
                "finished_at": None,
                "error": None,
                "force": bool(force),
                "log": [f"{_now()} начало: {', '.join(ordered)}"],
                "components": [
                    {
                        "id": item,
                        "label": COMPONENTS[item],
                        "state": "queued",
                        "detail": "",
                    }
                    for item in ordered
                ],
            }
            self._save(state)
            worker = threading.Thread(
                target=self._run, args=(ordered, force), name="upgrades", daemon=True
            )
            self._thread = worker
            try:
                worker.start()
            except RuntimeError:
                self._thread = None
                raise
        return {"started": True, "components": ordered}

    # --- выполнение -------------------------------------------------------

    def _read(self) -> dict:
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"components": [], "log": []}

    def _update(self, **changes: Any) -> None:
        with self._lock:
            data = self._read()
            if "components" in changes:
                data["components"] = changes.pop("components")
            if "log_line" in changes:
                data.setdefault("log", []).append(changes.pop("log_line"))
            data.update(changes)
            self._save(data)

    def _set_component(self, comp_id: str, state: str, detail: str = "") -> None:
        with self._lock:
            data = self._read()
            for item in data.get("components") or []:
                if item.get("id") == comp_id:
                    item["state"] = state
                    item["detail"] = detail
            self._save(data)

    def _log(self, message: str) -> None:
        self._update(log_line=f"{_now()} {message}")

    # --- журнал проверок обновлений --------------------------------------

    def check_log_start(self) -> str:
        """Отметить в общем логе начало свежей проверки GitHub."""
        started = _now()
        with self._lock:
            data = self._read()
            data.setdefault("log", []).append(
                f"{started} проверка обновлений: начало (GitHub)"
            )
            self._save(data)
        return started

    def check_log_result(self, result: dict) -> None:
        """Добавить в общий лог итог проверки: обновления / актуально / ошибки."""
        updates: list[str] = []
        current: list[str] = []
        errors: list[str] = []
        for item in (result.get("items") or []):
            if not isinstance(item, dict):
                continue
            comp_id = str(item.get("id") or "")
            label = str(item.get("label") or COMPONENTS.get(comp_id) or comp_id or "?")
            if item.get("error"):
                errors.append(f"{label}: {item.get('error')}")
            elif item.get("update_available"):
                updates.append(
                    f"{label}: {item.get('current') or '—'} → {item.get('latest') or '—'}"
                )
            else:
                current.append(label)
        parts: list[str] = []
        if updates:
            parts.append("доступны обновления: " + "; ".join(updates))
        if current:
            parts.append("актуально: " + ", ".join(current))
        if errors:
            parts.append("ошибки: " + "; ".join(errors))
        summary = " | ".join(parts) or "нет данных"
        with self._lock:
            data = self._read()
            data.setdefault("log", []).append(
                f"{_now()} проверка обновлений: {summary}"
            )
            self._save(data)

    def nightly_check(self) -> dict:
        """Ночная проверка компонентов с записью в лог и дисковый кэш."""
        started = self.check_log_start()
        try:
            data = check_all(self.control, self.xray)
        except Exception:
            if started:
                self.check_log_result({"items": [{
                    "id": "check", "label": "Проверка компонентов",
                    "error": "Не удалось проверить GitHub",
                }]})
            raise
        self.check_log_result(data)
        if not any(item.get("error") for item in data.get("items") or []):
            save_check_cache(data, time.time())
        return data

    def _run(self, components: list[str], force: bool = False) -> None:
        errors: list[str] = []
        try:
            for comp_id in components:
                self._set_component(comp_id, "running", "обновление…")
                self._log(f"{comp_id}: начало")
                try:
                    if comp_id == "project":
                        state, detail = self._run_project(force)
                    else:
                        state, detail = self._run_component(comp_id, force)
                except Exception as exc:  # noqa: BLE001
                    self._set_component(comp_id, "error", str(exc))
                    self._log(f"{comp_id}: ошибка: {exc}")
                    errors.append(f"{comp_id}: {exc}")
                    # Ошибка одного компонента не должна отменять остальные:
                    # иначе упавший VLESS блокирует обновление проекта.
                    continue
                self._set_component(comp_id, state, detail)
                if state == "started":
                    # проект перезапустит панель; running уже снят
                    self._log(f"{comp_id}: {detail}")
                    if errors:
                        self._update(error="; ".join(errors))
                    return
                if state == "skipped":
                    self._log(f"{comp_id}: пропущено — {detail}")
                else:
                    self._log(f"{comp_id}: готово {detail}")
            if errors:
                message = "; ".join(errors)
                self._update(running=False, finished_at=_now(), error=message)
                self._log(f"завершено с ошибками: {message}")
            else:
                self._update(running=False, finished_at=_now(), error=None)
                self._log("выбранные компоненты обработаны")
        except Exception as exc:  # noqa: BLE001
            self._update(running=False, finished_at=_now(), error=str(exc))
            self._log(f"общая ошибка: {exc}")

    def _run_component(self, comp_id: str, force: bool = False) -> tuple[str, str]:
        if comp_id == "zapret2":
            if not force:
                info = check_zapret2(self.control)
                if info.get("error"):
                    raise UpgradeError(str(info["error"]))
                if not info.get("update_available"):
                    return ("skipped", f"версия {info.get('current') or '—'} актуальна")
            return self._run_zapret2(force)
        if comp_id == "awg":
            return self._run_awg(force)
        if comp_id == "vless":
            latest = _latest_singbox()
            current = str(self.xray.versions().get("version") or "")
            if not force and current and _version_tuple(latest) <= _version_tuple(current):
                return ("skipped", f"версия {current} актуальна")
            proc = self.control.run_host(
                "bash", [SINGBOX_INSTALL, "--ref", latest], timeout=900
            )
            out = ((proc.stdout or "") + (proc.stderr or "")).strip()
            if proc.returncode != 0 and "No such file" in out:
                proc = self.control.run_host(
                    "bash", [SINGBOX_INSTALL_SRC, "--ref", latest], timeout=900
                )
                out = ((proc.stdout or "") + (proc.stderr or "")).strip()
            if proc.returncode != 0:
                detail = out.splitlines()[-1] if out else f"код {proc.returncode}"
                raise UpgradeError(detail)
            try:
                self.control.run_host(
                    "systemctl", ["restart", VLESS_UNIT], timeout=60
                )
            except Exception:  # noqa: BLE001 - сервис мог не быть запущен
                pass
            return ("done", f"sing-box {latest}")
        if comp_id == "smartdns":
            info = _latest_smartdns()
            latest = str(info.get("tag") or "")
            current = _installed_smartdns_version(self.control)
            if not force and current and latest and _version_tuple(latest) <= _version_tuple(current):
                return ("skipped", f"версия {current} актуальна")
            digest = str(info.get("digest") or "")
            if not digest:
                raise UpgradeError("GitHub не вернул sha256 для SmartDNS")
            args = ["--ref", latest, "--sha256", digest]
            proc = self.control.run_host(
                "bash", [SMARTDNS_INSTALL, *args], timeout=900
            )
            out = ((proc.stdout or "") + (proc.stderr or "")).strip()
            if proc.returncode != 0 and "No such file" in out:
                proc = self.control.run_host(
                    "bash", [SMARTDNS_INSTALL_SRC, *args], timeout=900
                )
                out = ((proc.stdout or "") + (proc.stderr or "")).strip()
            if proc.returncode != 0:
                detail = out.splitlines()[-1] if out else f"код {proc.returncode}"
                raise UpgradeError(detail)
            try:
                self.control.run_host(
                    "systemctl", ["restart", SMARTDNS_UNIT], timeout=60
                )
            except Exception:  # noqa: BLE001 - сервис мог не быть запущен
                pass
            return ("done", f"SmartDNS {latest}")
        raise UpgradeError(f"неизвестный компонент: {comp_id}")

    # --- обновление с трансляцией лога в модалку --------------------------

    def _append_log(self, comp_id: str, lines: list[str]) -> None:
        for line in lines:
            text = str(line).strip()
            if text:
                self._log(f"[{comp_id}] {text}")

    def _run_zapret2(self, force: bool = False) -> tuple[str, str]:
        """Обновление zapret2 с живым логом из Updater.status()."""
        self.updater.start(None, force=force)
        seen = 0
        deadline = time.time() + 1800
        status: dict = {}
        while time.time() < deadline:
            status = self.updater.status()
            log = status.get("log") or []
            self._append_log("zapret2", log[seen:])
            seen = len(log)
            if not status.get("running"):
                if status.get("error"):
                    raise UpgradeError(str(status["error"]))
                break
            time.sleep(1)
        else:
            raise UpgradeError("обновление zapret2 не завершилось за 30 минут")
        log = status.get("log") or []
        self._append_log("zapret2", log[seen:])
        result = status.get("result") or {}
        if isinstance(result, dict):
            target = result.get("to") or result.get("version") or result.get("tag")
            if target:
                return ("done", f"версия {target}")
        return ("done", "обновлено")

    @staticmethod
    def _new_tail_lines(previous: list[str], tail: str) -> list[str]:
        lines = [line for line in (tail or "").splitlines() if line.strip()]
        if lines[: len(previous)] == previous:
            return lines[len(previous):]
        if lines == previous:
            return []
        return lines

    def _run_awg(self, force: bool = False) -> tuple[str, str]:
        """Обновление AWG с живым логом из AwgUpdater.status() (tail-строка)."""
        from app.awg_update import check as awg_check

        info = awg_check(self.control)
        tools = info.get("tools") or {}
        go = info.get("go") or {}
        need_tools = force or bool(tools.get("update_available"))
        need_go = force or bool(go.get("update_available"))
        tools_tag = tools.get("latest") if need_tools else None
        go_tag = go.get("latest") if need_go else None
        if not force and not tools_tag and not go_tag:
            current = (
                f"awg {tools.get('installed') or '—'} · "
                f"go {go.get('installed') or '—'}"
            )
            return ("skipped", f"версия {current} актуальна")
        self.awg_updater.start(
            tools_tag, go_tag, tools.get("sha256") if tools_tag else None
        )
        previous: list[str] = []
        deadline = time.time() + 1800
        status: dict = {}
        while time.time() < deadline:
            status = self.awg_updater.status()
            self._append_log("awg", self._new_tail_lines(previous, status.get("log") or ""))
            previous = [line for line in (status.get("log") or "").splitlines() if line.strip()]
            if not status.get("running"):
                if status.get("error"):
                    raise UpgradeError(str(status["error"]))
                break
            time.sleep(1)
        else:
            raise UpgradeError("обновление AWG не завершилось за 30 минут")
        return ("done", str(status.get("result") or "обновлено"))

    def _run_project(self, force: bool = False) -> tuple[str, str]:
        """Запустить обновление проекта; вернуть (state, detail)."""
        if not force:
            item = check_project()
            if item.get("error"):
                raise UpgradeError(str(item["error"]))
            if not item.get("update_available"):
                return ("skipped", f"ревизия {item.get('current') or '—'} актуальна")
        self._log("project: запуск update-project.sh через systemd")
        try:
            commit = _latest_project_commit()
        except UpgradeError:
            commit = {"sha": "", "short": ""}
        try:
            self.control.run_host(
                "systemctl", ["reset-failed", PROJECT_UNIT], timeout=10
            )
        except Exception:  # noqa: BLE001
            pass
        args = [f"--unit={PROJECT_UNIT}", "--collect", "bash", PROJECT_SCRIPT]
        if commit.get("sha"):
            args += ["--sha", commit["sha"]]
        try:
            proc = self.control.run_host("systemd-run", args, timeout=30)
        except Exception as exc:  # noqa: BLE001
            raise UpgradeError(str(exc)) from exc
        if proc.returncode != 0:
            detail = ((proc.stderr or "") + (proc.stdout or "")).strip()
            detail = detail.splitlines()[-1] if detail else f"код {proc.returncode}"
            raise UpgradeError(detail)
        self._update(
            running=False,
            finished_at=_now(),
            project_update=True,
            note="обновление проекта выполняется отдельным юнитом, панель перезапустится",
        )
        self._log("project: юнит запущен, ожидаем перезапуск панели")
        return ("started", "обновление идёт, панель перезапустится")
