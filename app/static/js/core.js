// core.js — часть фронтенда Smart DPI VPN (ES-модуль; импортируется из wire.js и других модулей).
import { changesFromDraft, loadConfig } from "./config.js";
import { listEditDirty } from "./lists.js";
import { presetEditDirty } from "./presets.js";
import { strategyDirty, strategyEditFormChanged } from "./strategies.js";
import { loadDnsConfig, loadDnsMonitor, splitCheck } from "./vpn-core.js";

export const $ = (id) => document.getElementById(id);

export const STATE_LABELS = {
    active: "работает",
    inactive: "остановлен",
    failed: "ошибка",
    activating: "запускается",
    deactivating: "останавливается",
    unknown: "неизвестно",
  };

export const UNIT_LABELS = {
    enabled: "включён",
    disabled: "отключён",
    static: "статический",
    masked: "замаскирован",
    generated: "сгенерирован",
    indirect: "косвенный",
  };

// --- тосты и диалоги -------------------------------------------------

export function showToast(message, kind = "info") {
    const wrap = $("toasts");
    if (!wrap) return;
    const el = document.createElement("div");
    el.className = "toast " + kind;
    el.textContent = message;
    wrap.append(el);
    setTimeout(() => el.classList.add("out"), 4500);
    setTimeout(() => el.remove(), 5000);
  }

export let dialogOkHandler = null;

export let dialogCancelHandler = null;

export let dialogPrevFocus = null;

export function openDialog(onOk, onCancel, focusTarget) {
    if (dialogCancelHandler) {
      const prevCancel = dialogCancelHandler;
      dialogOkHandler = null;
      dialogCancelHandler = null;
      prevCancel();
    }
    dialogOkHandler = onOk;
    dialogCancelHandler = onCancel;
    dialogPrevFocus = document.activeElement;
    $("dialog-overlay").classList.remove("hidden");
    if (focusTarget) focusTarget.focus();
    else $("dialog-ok").focus();
  }

export function closeDialog() {
    $("dialog-overlay").classList.add("hidden");
    dialogOkHandler = null;
    dialogCancelHandler = null;
    if (dialogPrevFocus && document.contains(dialogPrevFocus)) {
      dialogPrevFocus.focus();
    }
    dialogPrevFocus = null;
  }

export function resolveDialog(result) {
    const handler = result ? dialogOkHandler : dialogCancelHandler;
    if (handler) handler();
  }

export function confirmDialog(message, opts = {}) {
    return new Promise((resolve) => {
      $("dialog-title").textContent = opts.title || "Подтверждение";
      $("dialog-message").textContent = message;
      $("dialog-input-wrap").classList.add("hidden");
      const extra = $("dialog-extra");
      extra.classList.add("hidden");
      extra.textContent = "";
      extra.onclick = null;
      $("dialog-ok").textContent = opts.okLabel || "Да";
      $("dialog-ok").className = "btn " + (opts.danger ? "stop" : "apply");
      openDialog(
        () => {
          closeDialog();
          resolve(true);
        },
        () => {
          closeDialog();
          resolve(false);
        }
      );
    });
  }

export function promptDialog(message, opts = {}) {
    return new Promise((resolve) => {
      $("dialog-title").textContent = opts.title || "Ввод";
      $("dialog-message").textContent = message;
      const input = $("dialog-input");
      input.value = opts.defaultValue || "";
      input.placeholder = opts.placeholder || "";
      $("dialog-input-wrap").classList.remove("hidden");
      $("dialog-ok").textContent = opts.okLabel || "ОК";
      $("dialog-ok").className = "btn apply";
      const extra = $("dialog-extra");
      if (opts.extraLabel) {
        extra.textContent = opts.extraLabel;
        extra.classList.remove("hidden");
        extra.onclick = () => {
          closeDialog();
          resolve({ extra: true });
        };
      } else {
        extra.classList.add("hidden");
        extra.onclick = null;
      }
      openDialog(
        () => {
          const value = input.value;
          if (opts.expected && value !== opts.expected) {
            showToast("Нужно ввести «" + opts.expected + "»", "err");
            return;
          }
          closeDialog();
          resolve(value);
        },
        () => {
          closeDialog();
          resolve(null);
        },
        input
      );
    });
  }

export const INLINE_VIEWS = [
    "schema-view",
    "strategy-view",
    "preset-view",
    "list-view",
    "backup-view",
  ];

// The former view cards are rendered inline in the Settings panel.

export const inlineHost = $("inline-views");

// Move the raw config editor into the Parameters view.

export const rawEditor = $("raw-editor-block");

export const rawHost = $("schema-raw");

export function showInlineView(id) {
    for (const view of INLINE_VIEWS) {
      const element = $(view);
      if (element) element.classList.toggle("hidden", view !== id);
    }
  }

export async function canSwitchInlineView(target) {
    const current = INLINE_VIEWS.find(
      (id) => $(id) && !$(id).classList.contains("hidden")
    );
    if (!current) return true;
    let dirty = false;
    if (current === "schema-view") {
      dirty =
        Object.keys(changesFromDraft()).length > 0 ||
        (configLoaded && $("config-text").value !== loadedContent);
    } else if (current === "strategy-view") {
      dirty = strategyDirty() || strategyEditFormChanged();
    } else if (current === "preset-view") {
      dirty = presetEditDirty();
    } else if (current === "list-view") {
      dirty = listEditDirty();
    }
    if (!dirty) return true;
    return await confirmDialog("Продолжить без сохранения изменений?", {
      title: "Несохранённые изменения",
      danger: true,
    });
  }

export let busy = false;

export function setBusy(value) {
    busy = value;
  }

export let lastState = null;

export let logsTimer = null;

export let logsLoading = false;

export let logsPending = false;

export let configLoaded = false;

export let loadedContent = "";

export let versionData = {};

export function setConfigLoaded(value) {
    configLoaded = value;
  }

export function setLoadedContent(value) {
    loadedContent = value;
  }

export function setVersionData(value) {
    versionData = value;
  }

export function log(message, kind = "info") {
    const box = $("log");
    const empty = box.querySelector(".log-empty");
    if (empty) empty.remove();
    const line = document.createElement("div");
    line.className = "log-line " + kind;
    const time = document.createElement("span");
    time.className = "time";
    time.textContent = new Date().toLocaleTimeString("ru-RU");
    const msg = document.createElement("span");
    msg.className = "msg";
    msg.textContent = message;
    line.append(time, msg);
    box.prepend(line);
    while (box.children.length > 60) box.lastElementChild.remove();
  }

export function fmtSince(raw) {
    if (!raw) return "—";
    const match = raw.match(/(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})/);
    return match ? `${match[1]} ${match[2]}` : raw;
  }

export function fmtMtime(raw) {
    return raw ? raw.replace("T", " ") : "";
  }

export function applyButtons(state) {
    if (!$("btn-start")) return;
    $("btn-start").disabled = busy || state === "active" || state === "activating";
    $("btn-stop").disabled = busy || state === "inactive" || state === "unknown";
    $("btn-restart").disabled = busy;
  }

export function renderStatus(status) {
    const state = status.state || "unknown";
    lastState = state;
    if (!$("state-badge")) {
      applyButtons(state);
      return;
    }
    const serviceLabel = status.service
      ? status.service + " · systemd"
      : "systemd-сервис";
    $("state-badge").title = serviceLabel;
    $("state-badge").className = "badge " + state;
    $("state-text").textContent = STATE_LABELS[state] || state;
    $("unit-file").textContent = UNIT_LABELS[status.unit_file_state] || status.unit_file_state || "—";
    $("active-since").textContent = fmtSince(status.active_since);
    $("active-since").title = status.active_since || "";
    $("mode").textContent = status.mode || "—";
    applyButtons(state);
  }

export let authOverride = null;

export function setAuthOverride(value) {
    authOverride = value;
  }

export function encodeBasicAuth(user, password) {
    const bytes = new TextEncoder().encode(user + ":" + password);
    let binary = "";
    for (const b of bytes) binary += String.fromCharCode(b);
    return "Basic " + btoa(binary);
  }

export function clearAuthOverride() {
    authOverride = null;
    try {
      sessionStorage.removeItem("z2w_auth");
    } catch (error) {
      // sessionStorage может быть недоступен в приватном режиме.
    }
  }

export async function api(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (authOverride && !headers.Authorization) {
      headers.Authorization = authOverride;
    }
    const response = await fetch(path, {
      cache: "no-store",
      ...options,
      headers,
    });
    if (response.status === 401 && authOverride) {
      clearAuthOverride();
    }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = data.detail;
      let message = "HTTP " + response.status;
      if (typeof detail === "string") {
        message = detail;
      } else if (detail && typeof detail === "object") {
        message = detail.message || JSON.stringify(detail);
      }
      const err = new Error(message);
      err.status = response.status;
      throw err;
    }
    return data;
  }

export let offline = false;

export let authFailed = false;

export let refreshInFlight = false;

export let refreshSeq = 0;

export function invalidateRefresh() {
    refreshSeq++;
  }

export function setOffline(value) {
    offline = value;
    if (value) {
      if ($("state-badge")) $("state-badge").className = "badge failed";
      $("state-text").textContent = "нет связи";
      applyButtons("unknown");
    }
  }

export async function refresh() {
    if (busy || refreshInFlight) return;
    refreshInFlight = true;
    const seq = ++refreshSeq;
    try {
      const status = await api("/api/status");
      if (seq !== refreshSeq || busy) return;
      renderStatus(status);
      authFailed = false;
      if (offline) {
        offline = false;
        showToast("Соединение восстановлено", "ok");
      }
    } catch (error) {
      if (seq !== refreshSeq || busy) return;
      if (error.status === 401) {
        if (!authFailed) {
          authFailed = true;
          if ($("state-badge")) $("state-badge").className = "badge failed";
          $("state-text").textContent = "нужен вход";
          applyButtons("unknown");
          showToast(
            "Требуется повторная авторизация — обновите страницу",
            "err"
          );
        }
        return;
      }
      if (!offline) {
        setOffline(true);
        showToast("Нет связи с сервером", "err");
      }
    } finally {
      refreshInFlight = false;
    }
  }

export const SERVICE_ACTIONS = {
    start: {
      request: "Запрос на запуск сервиса zapret2",
      success: "Запуск сервиса zapret2 выполнен успешно.",
      failure: "Запуск сервиса zapret2 неудачен.",
    },
    stop: {
      confirm: "Остановить сервис zapret2?",
      request: "Запрос на остановку сервиса zapret2",
      success: "Остановка сервиса zapret2 выполнена успешно.",
      failure: "Остановка сервиса zapret2 неудачна.",
    },
    restart: {
      confirm: "Перезапустить сервис zapret2?",
      request: "Запрос на перезапуск сервиса zapret2",
      success: "Перезапуск сервиса zapret2 выполнен успешно.",
      failure: "Перезапуск сервиса zapret2 неудачен.",
    },
  };

export async function act(action) {
    const info = SERVICE_ACTIONS[action];
    if (!info || busy) return;
    if (info.confirm && !(await confirmDialog(info.confirm))) return;
    if (busy) return;
    refreshSeq++;
    busy = true;
    applyButtons(lastState);
    log(info.request + "…", "pending");
    try {
      const status = await api("/api/service/" + action, { method: "POST" });
      renderStatus(status);
      log(info.success, "ok");
      showToast(info.success, "ok");
    } catch (error) {
      log(info.failure + " " + error.message, "err");
      showToast(info.failure, "err");
    } finally {
      busy = false;
      applyButtons(lastState);
      refresh();
    }
  }

// --- вкладки ---------------------------------------------------------

export function activeTab() {
    const tab = document.querySelector(".tab.active");
    return tab ? tab.dataset.panel : "control";
  }

export function updateLogTimer() {
    const enabled = activeTab() === "logs" && $("log-auto").checked;
    if (logsTimer) {
      clearInterval(logsTimer);
      logsTimer = null;
    }
    if (enabled) logsTimer = setInterval(loadLogs, 5000);
  }

export function showTab(name) {
    document.querySelectorAll(".tab").forEach((tab) => {
      tab.classList.toggle("active", tab.dataset.panel === name);
    });
    document.querySelectorAll(".panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === "panel-" + name);
    });
    if (name === "logs") loadLogs();
    if (name === "config" && !configLoaded) loadConfig();
    if (name === "diagnostics") { splitCheck(); loadDnsMonitor(); loadDnsConfig(); }
    updateLogTimer();
  }

// --- логи ------------------------------------------------------------

export async function loadLogs() {
    if (logsLoading) {
      logsPending = true;
      return;
    }
    logsLoading = true;
    $("log-status").textContent = "обновление…";
    try {
      const data = await api("/api/logs?lines=" + encodeURIComponent($("log-lines").value));
      const box = $("service-log");
      // Держим позицию чтения: автопрокрутка только если пользователь внизу.
      const nearBottom =
        box.scrollHeight - box.scrollTop - box.clientHeight < 24;
      box.textContent = data.lines.length ? data.lines.join("\n") : "(пусто)";
      if (nearBottom) box.scrollTop = box.scrollHeight;
      $("log-status").textContent =
        "обновлено " + new Date().toLocaleTimeString("ru-RU");
    } catch (error) {
      $("log-status").textContent = "ошибка: " + error.message;
    } finally {
      logsLoading = false;
      if (logsPending) {
        logsPending = false;
        loadLogs();
      }
    }
  }
