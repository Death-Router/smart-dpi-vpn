// upgrades.js — часть фронтенда Smart DPI VPN (ES-модуль; импортируется из wire.js и других модулей).
// --- версии движков (zapret2/AWG/VLESS/SmartDNS) в шапке ----------------

import {
  $, api, confirmDialog, log, refresh, setPanelRestarting, showToast,
} from "./core.js";
import { loadVersion } from "./backups.js";

export async function loadAwgVersions() {
    try {
      const data = await api("/api/awg/versions");
      const tools = data.tools || "—";
      const go = data.go || "—";
      $("awg-versions").textContent = "awg " + tools + " · amneziawg-go " + go;
      $("awg-versions").title = data.error || "";
    } catch (error) {
      $("awg-versions").textContent = "версии недоступны";
      $("awg-versions").title = error.message;
    }
  }

export async function loadSmartdnsVersion() {
    const el = $("smartdns-versions");
    if (!el) return;
    try {
      const data = await api("/api/smartdns/versions");
      if (!data.installed) {
        el.textContent = "SmartDNS не установлен";
        el.title = data.error || "Движок DNS SmartDNS не установлен";
        return;
      }
      el.textContent = "SmartDNS " + (data.version || "—");
      el.title = "DNS-ядро SmartDNS; smart-dns " +
        (data.active ? "активен" : "не активен");
    } catch (error) {
      el.textContent = "SmartDNS версия недоступна";
      el.title = error.message;
    }
  }

export async function loadXrayVersions() {
    const el = $("xray-versions");
    if (!el) return;
    try {
      const data = await api("/api/xray/versions");
      if (!data.installed) {
        el.textContent = "VLESS sing-box не установлен";
        el.title = "Движок VLESS-транспорта ставится: install.sh vless";
        return;
      }
      el.textContent = "VLESS sing-box v" + (data.version || "—");
      let where = "транспорт AmneziaWG";
      if (data.transport === "vless") {
        where = data.active ? "активен: " + data.active : "активен";
      }
      el.title = "Движок VLESS (sing-box); " + where;
    } catch (error) {
      el.textContent = "VLESS версия недоступна";
      el.title = error.message;
    }
  }

// --- единый центр обновлений: проект, zapret2, AWG, VLESS --------------

export let upgradesData = null;

export let upgradesTimer = null;

export let upgradesBusy = false;

export let upgradesChecking = false;

export let upgradesReloadTimer = null;

export let upgradesQueuedCheck = false;

export let upgradesRetryTimer = null;

// Отметка последнего обработанного завершения: версии в шапке обновляем

// один раз на каждое завершённое обновление, без перезагрузки страницы.

export let upgradesFinishedSeen = null;

export function upgradesHasUpdates(data) {
    return ((data && data.items) || []).some((item) => Boolean(item && item.update_available));
  }

export function renderUpgradesButton(hasUpdates) {
    const btn = $("btn-upgrades");
    if (!btn) return;
    const available = Boolean(hasUpdates);
    btn.classList.toggle("has-updates", available);
    btn.title = available
      ? "Есть обновления компонентов — откройте окно Update"
      : "Обновления компонентов актуальны";
  }

export async function loadUpgradesBadge() {
    try {
      const state = await api("/api/upgrades/status");
      const info = (state && state.upgrades) || {};
      renderUpgradesButton(Boolean(info.available));
      if (state.running || state.project_update) openUpgrades();
    } catch (error) {
      renderUpgradesButton(false);
    }
  }

export function upgradesInfo(text) {
    const el = $("upgrades-info");
    if (el) el.textContent = text || "-";
  }

export function upgradesStatusText(text) {
    const el = $("upgrades-status");
    if (el) el.textContent = text || "";
  }

export function formatUpgradeLogLine(line) {
    const text = String(line == null ? "" : line);
    const m = text.match(/^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))\s+(.*)$/);
    if (!m) return text;
    const d = new Date(m[1]);
    if (Number.isNaN(d.getTime())) return m[2];
    const pad = (n) => String(n).padStart(2, "0");
    return pad(d.getDate()) + "." + pad(d.getMonth() + 1) + "." + d.getFullYear() +
      " " + pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds()) +
      "  " + m[2];
  }

export function formatUpgradeLog(lines) {
    return (lines || []).map(formatUpgradeLogLine).join("\n");
  }

export async function refreshUpgradesLog() {
    try {
      const state = await api("/api/upgrades/status");
      const log = $("upgrades-log");
      if (!log) return;
      if (state.log && state.log.length) {
        log.hidden = false;
        log.textContent = formatUpgradeLog(state.log);
        log.scrollTop = log.scrollHeight;
      }
    } catch (error) {
      // журнал не критичен для проверки
    }
  }

export function setUpgradesCheckBusy(busy) {
    const btn = $("btn-upgrades-check");
    if (!btn) return;
    btn.disabled = busy;
    btn.textContent = busy ? "Проверяю…" : "Проверить";
  }

export function upgradesInfoText(data) {
    const ts = data.checked_at
      ? new Date(data.checked_at).toLocaleString("ru-RU", { hour12: false })
      : "—";
    const count = (data.items || []).filter((item) => item.update_available).length;
    if (data.cached && data.throttled) {
      return "показаны данные проверки " + ts + " · доступно обновлений: " + count +
        " · GitHub проверялся " + (data.cache_age_sec || 0) + " с назад, " +
        "повторная проверка через ~" + (data.retry_after_sec || 30) + " с";
    }
    if (data.cached) {
      return "кэш: проверено " + ts + " · доступно обновлений: " + count +
        " · нажмите «Проверить» для свежей проверки GitHub";
    }
    return "проверено " + ts + " · доступно обновлений: " + count;
  }

export function upgradesChecks() {
    return Array.from(document.querySelectorAll("#upgrades-list input[type=checkbox]"));
  }

export function updateUpgradesApply() {
    const btn = $("btn-upgrades-apply");
    if (!btn) return;
    btn.disabled = upgradesBusy || !upgradesChecks().some((cb) => cb.checked);
  }

export function makeBadge(text, cls) {
    const badge = document.createElement("span");
    badge.className = "upg-badge " + cls;
    badge.textContent = text;
    return badge;
  }

export function renderUpgrades(live) {
    const box = $("upgrades-list");
    if (!box) return;
    box.replaceChildren();
    const items = (upgradesData && upgradesData.items) || [];
    if (!items.length) {
      const empty = document.createElement("div");
      empty.className = "log-empty";
      empty.textContent = "нажмите «Проверить», чтобы узнать доступные обновления";
      box.append(empty);
      updateUpgradesApply();
      return;
    }
    const states = {};
    for (const comp of (live && live.components) || []) states[comp.id] = comp;
    const forceMode = Boolean($("upgrades-force") && $("upgrades-force").checked);
    const allMode = Boolean($("upgrades-all") && $("upgrades-all").checked);
    for (const item of items) {
      const comp = states[item.id];
      const row = document.createElement("div");
      row.className = "upg-row" + (item.id === "project" ? " main" : "");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.dataset.id = item.id;
      cb.disabled = upgradesBusy;
      cb.checked = !item.error && (
        forceMode || allMode ||
        (Boolean(item.update_available) && item.id !== "project")
      );
      const name = document.createElement("div");
      name.className = "upg-name";
      name.textContent = item.label;
      const note = item.error || item.detail;
      if (note) {
        const small = document.createElement("small");
        small.textContent = note;
        name.append(small);
      }
      const ver = document.createElement("div");
      ver.className = "upg-ver";
      const current = document.createElement("b");
      current.textContent = item.current || "—";
      const latest = document.createElement("span");
      latest.textContent = item.latest || "—";
      ver.append(document.createTextNode("сейчас "), current,
        document.createTextNode(" → "), latest);
      let badge;
      if (comp && (comp.state === "queued" || comp.state === "running")) {
        badge = makeBadge(comp.state === "queued" ? "в очереди" : "обновляется", "run");
      } else if (comp && comp.state === "done") {
        badge = makeBadge("готово", "ok");
      } else if (comp && comp.state === "skipped") {
        badge = makeBadge("актуально", "ok");
      } else if (comp && comp.state === "started") {
        badge = makeBadge("запущено", "new");
      } else if (comp && comp.state === "error") {
        badge = makeBadge("ошибка", "err");
      } else if (item.error) {
        badge = makeBadge("ошибка", "err");
      } else if (item.update_available) {
        badge = makeBadge("есть обновление", "new");
      } else {
        badge = makeBadge("актуально", "ok");
      }
      row.append(cb, name, ver, badge);
      box.append(row);
    }
    updateUpgradesApply();
  }

export function clearUpgradesRetry() {
    if (upgradesRetryTimer) {
      clearTimeout(upgradesRetryTimer);
      upgradesRetryTimer = null;
    }
  }

export function scheduleUpgradesRetry() {
    clearUpgradesRetry();
    const delay = Number((upgradesData && upgradesData.throttled && upgradesData.retry_after_sec) || 0);
    if (!delay || !upgradesData) return;
    upgradesRetryTimer = setTimeout(() => {
      upgradesRetryTimer = null;
      checkUpgrades(true);
    }, (delay + 1) * 1000);
  }

export async function checkUpgrades(force = false) {
    if (upgradesBusy) return;
    if (upgradesChecking) {
      // Проверка уже идёт (открыли окно и сразу запустили обновление):
      // не теряем запрос на свежие данные после завершения.
      if (force) upgradesQueuedCheck = true;
      return;
    }
    upgradesChecking = true;
    clearUpgradesRetry();
    setUpgradesCheckBusy(true);
    upgradesInfo(force ? "проверяю GitHub (свежая проверка)…" : "проверяю GitHub…");
    const logPoller = setInterval(refreshUpgradesLog, 800);
    try {
      upgradesData = await api("/api/upgrades/check" + (force ? "?refresh=1" : ""));
      renderUpgradesButton(upgradesHasUpdates(upgradesData));
      renderUpgrades();
      upgradesInfo(upgradesInfoText(upgradesData));
    } catch (error) {
      upgradesInfo("ошибка проверки: " + error.message);
      showToast("Проверка обновлений: " + error.message, "err");
    } finally {
      clearInterval(logPoller);
      await refreshUpgradesLog();
      upgradesChecking = false;
      setUpgradesCheckBusy(false);
      if (upgradesQueuedCheck) {
        upgradesQueuedCheck = false;
        checkUpgrades(true);
      } else {
        scheduleUpgradesRetry();
      }
    }
  }

export function stopUpgradesPoll() {
    if (upgradesTimer) {
      clearInterval(upgradesTimer);
      upgradesTimer = null;
    }
  }

export function waitPanelReload() {
    if (upgradesReloadTimer) return;
    setPanelRestarting(true);
    const started = Date.now();
    upgradesReloadTimer = setInterval(async () => {
      // старую панель не перезагружаем: ждём, пока новая поднимется и сбросит
      // project_update (иначе окно обновлений будет открываться по кругу)
      const elapsed = Math.round((Date.now() - started) / 1000);
      if (Date.now() - started > 15 * 60 * 1000) {
        clearInterval(upgradesReloadTimer);
        upgradesReloadTimer = null;
        setPanelRestarting(false);
        upgradesStatusText(
          "панель не перезапустилась за 15 минут — проверьте журнал обновления"
        );
        return;
      }
      let state;
      try {
        state = await api("/api/upgrades/status");
      } catch (error) {
        // панель перезапускается: показываем, что ожидание живое
        upgradesStatusText("панель перезапускается… ждём " + elapsed + " с");
        return;
      }
      if (state && state.project_update) {
        upgradesStatusText("панель перезапускается… ждём " + elapsed + " с");
        return;
      }
      clearInterval(upgradesReloadTimer);
      upgradesReloadTimer = null;
      upgradesStatusText("новая панель отвечает — перезагружаю страницу…");
      setPanelRestarting(false);
      setTimeout(() => location.reload(), 800);
    }, 3000);
  }

export async function loadUpgradesStatus() {
    let state;
    try {
      state = await api("/api/upgrades/status");
    } catch (error) {
      upgradesStatusText("статус недоступен: " + error.message);
      return;
    }
    renderUpgrades(state);
    const log = $("upgrades-log");
    if (state.log && state.log.length) {
      log.hidden = false;
      log.textContent = formatUpgradeLog(state.log);
      log.scrollTop = log.scrollHeight;
    }
    if (state.running) {
      upgradesBusy = true;
      upgradesFinishedSeen = null;
      upgradesStatusText("выполняется…");
      updateUpgradesApply();
      if (!upgradesTimer) upgradesTimer = setInterval(loadUpgradesStatus, 1000);
      return;
    }
    upgradesBusy = false;
    updateUpgradesApply();
    stopUpgradesPoll();
    if (state.project_update) {
      upgradesStatusText("панель перезапускается — страница обновится автоматически");
      waitPanelReload();
      return;
    }
    if (state.error) {
      upgradesStatusText("ошибка: " + state.error);
    } else {
      // Без строки «готово: ЧЧ:ММ:СС» — время завершения уже есть в логе.
      upgradesStatusText("");
    }
    if (state.finished_at && state.finished_at !== upgradesFinishedSeen) {
      // zapret2/AWG/VLESS обновляются без перезапуска панели — версии
      // в шапке и в модалке надо перечитать, иначе остаются старые до F5.
      // Делаем это и при частичной ошибке: что-то могло обновиться.
      upgradesFinishedSeen = state.finished_at;
      refreshAfterUpgrade();
    }
  }

export async function refreshAfterUpgrade() {
    await Promise.allSettled([
      loadVersion(), loadAwgVersions(), loadXrayVersions(), loadSmartdnsVersion(),
    ]);
    try {
      await refresh();
    } catch (error) {
      // обновление версий не должно ломать статус
    }
    try {
      await checkUpgrades(true);
    } catch (error) {
      // повторная проверка GitHub не критична
    }
    scheduleUpgradesRetry();
  }

export async function applyUpgrades() {
    const ids = upgradesChecks()
      .filter((cb) => cb.checked)
      .map((cb) => cb.dataset.id);
    if (!ids.length) {
      upgradesStatusText("выберите хотя бы один компонент");
      return;
    }
    const force = Boolean($("upgrades-force") && $("upgrades-force").checked);
    const ok = await confirmDialog(
      (force ? "Принудительно переустановить: " : "Обновить: ") +
      ids.join(", ") + "?\n\n" +
      (force
        ? "Версии будут скачаны и установлены заново, даже если уже актуальны. "
        : "") +
      "Сервисы кратко перезапустятся. Обновление проекта перезапустит панель.",
      { okLabel: force ? "Переустановить" : "Обновить" }
    );
    if (!ok) return;
    upgradesBusy = true;
    clearUpgradesRetry();
    upgradesQueuedCheck = false;
    updateUpgradesApply();
    upgradesStatusText("запуск обновления…");
    try {
      await api("/api/upgrades/apply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ components: ids, confirm: "UPDATE", force }),
      });
      showToast("Обновления запущены", "ok");
      await loadUpgradesStatus();
      if (!upgradesTimer) upgradesTimer = setInterval(loadUpgradesStatus, 1000);
    } catch (error) {
      upgradesBusy = false;
      updateUpgradesApply();
      upgradesStatusText("ошибка: " + error.message);
      showToast(error.message, "err");
    }
  }

export function openUpgrades() {
    $("upgrades-overlay").classList.remove("hidden");
    clearUpgradesRetry();
    upgradesQueuedCheck = false;
    upgradesStatusText("");
    renderUpgrades();
    loadUpgradesStatus();
    // При каждом открытии — свежая проверка GitHub (сервер кэширует
    // результат на 30 с и явно сообщает, если показан кэш).
    checkUpgrades(true);
  }

export function closeUpgrades() {
    $("upgrades-overlay").classList.add("hidden");
    clearUpgradesRetry();
    upgradesQueuedCheck = false;
    stopUpgradesPoll();
  }

// если панель перезапустилась во время обновления проекта — показать прогресс
