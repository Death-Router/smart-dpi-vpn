// backups.js — часть фронтенда Smart DPI VPN (ES-модуль; импортируется из wire.js и других модулей).
// --- бэкапы ----------------------------------------------------------

import { loadConfig, loadSchema, schemaData } from "./config.js";
import {
  $, api, applyButtons, busy, canSwitchInlineView, configLoaded, confirmDialog,
  hideInlineView, invalidateRefresh, lastState, log, promptDialog, renderStatus, setBusy,
  setVersionData, showInlineView,
} from "./core.js";
import { formatListSize } from "./lists.js";
import { iconButton } from "./strategies.js";

export const BACKUP_TABS = [
    { id: "config", title: "Конфиг" },
    { id: "presets", title: "Пресеты" },
    { id: "lists", title: "Списки" },
    { id: "archives", title: "Архивы" },
  ];

export let backupData = null;

export let backupTab = "config";

export let backupBusy = false;

export function setBackupStatus(text) {
    $("backup-status").textContent = text;
  }

export function backupCount(id, data) {
    if (!data) return 0;
    if (id === "config") return (data.config || []).length;
    if (id === "presets") return (data.preset_trash || []).length;
    if (id === "lists")
      return (data.list_backups || []).length + (data.list_trash || []).length;
    return (data.data || []).length + (data.config_archives || []).length;
  }

export function updateBackupHeader() {
    const total = BACKUP_TABS.reduce(
      (sum, tab) => sum + backupCount(tab.id, backupData || {}),
      0
    );
    $("backup-count-badge").textContent = total ? "(" + total + ")" : "";
    $("backup-subtitle").textContent = backupData
      ? (backupData.backup_root || "") + " · " + total + " бэкапов"
      : "—";
  }

export function emptyBlock(text) {
    const div = document.createElement("div");
    div.className = "strategy-empty";
    div.textContent = text;
    return div;
  }

export function backupSection(title) {
    const heading = document.createElement("div");
    heading.className = "hint backup-section-title";
    heading.textContent = title;
    return heading;
  }

export function backupRow(title, badges, actionTitle, action) {
    const row = document.createElement("div");
    row.className = "strategy-row";
    const main = document.createElement("div");
    main.className = "strategy-main";
    const name = document.createElement("div");
    name.className = "strategy-name";
    name.textContent = title;
    const badgeRow = document.createElement("div");
    badgeRow.className = "strategy-badges";
    for (const text of badges) {
      const span = document.createElement("span");
      span.className = "pill";
      span.textContent = text;
      badgeRow.append(span);
    }
    main.append(name, badgeRow);
    const actions = document.createElement("div");
    actions.className = "strategy-actions";
    actions.append(iconButton("↺", actionTitle, action));
    row.append(main, actions);
    return row;
  }

export function backupActionButton(label, handler) {
    const button = document.createElement("button");
    button.className = "btn small";
    button.textContent = label;
    button.addEventListener("click", handler);
    return button;
  }

export function renderBackupTabs() {
    const tabs = $("backup-tabs");
    tabs.innerHTML = "";
    for (const tab of BACKUP_TABS) {
      const button = document.createElement("button");
      button.type = "button";
      const active = tab.id === backupTab;
      button.className = "subnav-tab view-tab" + (active ? " active" : "");
      button.setAttribute("role", "tab");
      button.setAttribute("aria-selected", active ? "true" : "false");
      const count = backupCount(tab.id, backupData || {});
      button.textContent = tab.title + (count ? " (" + count + ")" : "");
      button.addEventListener("click", () => {
        backupTab = tab.id;
        renderBackupTabs();
        renderBackupBody();
      });
      tabs.append(button);
    }
  }

export function renderBackupBody() {
    const body = $("backup-body");
    body.innerHTML = "";
    if (!backupData) {
      body.textContent = "загрузка…";
      return;
    }

    if (backupTab === "config") {
      body.append(
        backupActionButton("＋ Создать бэкап", createConfigBackup)
      );
      if (!backupData.config.length) {
        body.append(emptyBlock("Нет бэкапов конфига"));
        return;
      }
      for (const item of backupData.config) {
        body.append(
          backupRow(
            item.name,
            [formatListSize(item.size), item.mtime.replace("T", " ")],
            "Восстановить конфиг",
            () => restoreConfig(item.name, false)
          )
        );
      }
    } else if (backupTab === "presets") {
      if (!backupData.preset_trash.length) {
        body.append(emptyBlock("Корзина пресетов пуста"));
        return;
      }
      for (const item of backupData.preset_trash) {
        body.append(
          backupRow(
            item.target || item.name,
            [
              "корзина",
              formatListSize(item.size),
              item.mtime.replace("T", " "),
            ],
            "Восстановить пресет",
            () => restorePresetFromTrash(item.name)
          )
        );
      }
    } else if (backupTab === "lists") {
      body.append(backupSection("Бэкапы списков"));
      if (!backupData.list_backups.length) {
        body.append(emptyBlock("Нет бэкапов списков"));
      }
      for (const item of backupData.list_backups) {
        body.append(
          backupRow(
            item.target || item.name,
            [
              "бэкап",
              formatListSize(item.size),
              item.mtime.replace("T", " "),
            ],
            "Восстановить список",
            () => restoreListFromBackup("backup", item.name)
          )
        );
      }
      body.append(backupSection("Корзина списков"));
      if (!backupData.list_trash.length) {
        body.append(emptyBlock("Корзина списков пуста"));
      }
      for (const item of backupData.list_trash) {
        body.append(
          backupRow(
            item.target || item.name,
            [
              "корзина",
              formatListSize(item.size),
              item.mtime.replace("T", " "),
            ],
            "Восстановить список",
            () => restoreListFromBackup("trash", item.name)
          )
        );
      }
    } else {
      body.append(
        backupActionButton("＋ Создать архив данных", createDataArchive)
      );
      body.append(backupSection("Архивы данных"));
      if (!backupData.data.length) {
        body.append(emptyBlock("Нет архивов данных"));
      }
      for (const item of backupData.data) {
        body.append(
          backupRow(
            item.name,
            [formatListSize(item.size), item.mtime.replace("T", " ")],
            "Восстановить данные",
            () => restoreDataArchive(item.name)
          )
        );
      }
      body.append(backupSection("Копии конфига в архивах"));
      if (!backupData.config_archives.length) {
        body.append(emptyBlock("Нет копий конфига"));
      }
      for (const item of backupData.config_archives) {
        body.append(
          backupRow(
            item.name,
            [formatListSize(item.size), item.mtime.replace("T", " ")],
            "Восстановить конфиг",
            () => restoreConfig(item.name, true)
          )
        );
      }
    }
  }

export async function loadBackups(nested = false) {
    if (!nested && backupBusy) return;
    if (!nested) backupBusy = true;
    try {
      backupData = await api("/api/backups");
      updateBackupHeader();
      renderBackupTabs();
      renderBackupBody();
      setBackupStatus("готово");
    } catch (error) {
      $("backup-body").textContent = "ошибка: " + error.message;
      setBackupStatus("ошибка: " + error.message);
    } finally {
      if (!nested) backupBusy = false;
    }
  }

export async function openBackupModal() {
    if (!(await canSwitchInlineView("backup-view"))) return;
    showInlineView("backup-view");
    $("backup-body").textContent = "загрузка…";
    await loadBackups();
  }

export function closeBackupModal() {
    hideInlineView("backup-view");
  }

export async function createConfigBackup() {
    if (backupBusy) return;
    backupBusy = true;
    setBackupStatus("создание бэкапа…");
    try {
      const data = await api("/api/backups/config", { method: "POST" });
      await loadBackups(true);
      setBackupStatus("создан бэкап: " + data.name);
    } catch (error) {
      setBackupStatus("ошибка: " + error.message);
    } finally {
      backupBusy = false;
    }
  }

export async function restoreConfig(name, archive) {
    if (backupBusy || busy) return;
    if (
      !(await confirmDialog(
        "Восстановить " +
          (archive ? "архив конфига" : "бэкап конфига") +
          " «" +
          name +
          "» и перезапустить zapret2?",
        { okLabel: "Восстановить" }
      ))
    ) {
      return;
    }
    if (backupBusy || busy) return;
    backupBusy = true;
    invalidateRefresh();
    setBusy(true);
    applyButtons(lastState);
    setBackupStatus("восстановление конфига…");
    try {
      const url = archive
        ? "/api/backups/config-archive/restore"
        : "/api/backups/config/restore";
      const data = await api(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, restart: true }),
      });
      if (data.status) renderStatus(data.status);
      await loadBackups(true);
      if (configLoaded) await loadConfig();
      if (schemaData) await loadSchema(true);
      setBackupStatus(
        data.restart_error
          ? "восстановлено, но перезапуск: " + data.restart_error
          : "конфиг восстановлен"
      );
      log("Конфиг восстановлен: " + name, "ok");
    } catch (error) {
      setBackupStatus("ошибка: " + error.message);
      log("Восстановление конфига: " + error.message, "err");
    } finally {
      backupBusy = false;
      setBusy(false);
      applyButtons(lastState);
    }
  }

export async function restorePresetFromTrash(filename) {
    if (backupBusy) return;
    if (
      !(await confirmDialog("Восстановить пресет из корзины: " + filename + "?", {
        okLabel: "Восстановить",
      }))
    ) {
      return;
    }
    if (backupBusy) return;
    backupBusy = true;
    try {
      const data = await api("/api/backups/preset/restore", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename }),
      });
      await loadBackups(true);
      setBackupStatus("пресет восстановлен: " + data.restored);
    } catch (error) {
      setBackupStatus("ошибка: " + error.message);
    } finally {
      backupBusy = false;
    }
  }

export async function restoreListFromBackup(kind, filename) {
    if (backupBusy) return;
    if (
      !(await confirmDialog("Восстановить список: " + filename + "?", {
        okLabel: "Восстановить",
      }))
    ) {
      return;
    }
    if (backupBusy) return;
    backupBusy = true;
    try {
      const data = await api("/api/backups/list/restore", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind, filename }),
      });
      await loadBackups(true);
      setBackupStatus("список восстановлен: " + data.restored);
    } catch (error) {
      setBackupStatus("ошибка: " + error.message);
    } finally {
      backupBusy = false;
    }
  }

export async function createDataArchive() {
    if (backupBusy) return;
    backupBusy = true;
    setBackupStatus("создание архива…");
    try {
      const data = await api("/api/backups/data", { method: "POST" });
      await loadBackups(true);
      setBackupStatus("создан архив: " + data.data);
    } catch (error) {
      setBackupStatus("ошибка: " + error.message);
    } finally {
      backupBusy = false;
    }
  }

export async function restoreDataArchive(filename) {
    if (backupBusy || busy) return;
    if (
      !(await confirmDialog(
        "Восстановить данные из " +
          filename +
          "? Будут заменены пресеты, ассеты и списки. Конфиг не меняется. " +
          "Перед восстановлением создаётся страховочный архив.",
        { okLabel: "Далее", danger: true }
      ))
    ) {
      return;
    }
    const answer = await promptDialog(
      "Введите RESTORE для подтверждения восстановления данных",
      { title: "Подтверждение", expected: "RESTORE", placeholder: "RESTORE" }
    );
    if (answer !== "RESTORE") {
      setBackupStatus("восстановление отменено");
      return;
    }
    if (backupBusy || busy) return;
    backupBusy = true;
    invalidateRefresh();
    setBusy(true);
    applyButtons(lastState);
    setBackupStatus("восстановление данных…");
    try {
      const data = await api("/api/backups/data/restore", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename, confirm: "RESTORE" }),
      });
      if (data.status) renderStatus(data.status);
      await loadBackups(true);
      setBackupStatus(
        "данные восстановлены; safety: " +
          ((data.safety && data.safety.data) || "—")
      );
      log("Данные восстановлены: " + filename, "ok");
    } catch (error) {
      setBackupStatus("ошибка: " + error.message);
      log("Восстановление данных: " + error.message, "err");
    } finally {
      backupBusy = false;
      setBusy(false);
      applyButtons(lastState);
    }
  }

export async function loadVersion() {
    try {
      const data = await api("/api/version");
      setVersionData(data);
      const zapretVersion = data.version || "недоступно";
      $("zapret-version").textContent = zapretVersion;
      const revSuffix = data.web_revision ? " (" + data.web_revision + ")" : "";
      $("web-version").textContent = data.web_version
        ? "v" + data.web_version + revSuffix
        : "—";
      const footer = $("footer-version");
      if (footer) {
        footer.textContent = data.web_version ? "v" + data.web_version + revSuffix : "";
      }
      if (data.user && $("password-user")) {
        $("password-user").textContent = data.user;
      }
      const canChangePassword = data.auth_enabled !== false;
      for (const id of ["btn-header-password", "btn-open-password"]) {
        const button = $(id);
        if (button) button.hidden = !canChangePassword;
      }
    } catch (error) {
      $("zapret-version").textContent = "недоступно";
      $("web-version").textContent = "—";
    }
  }
