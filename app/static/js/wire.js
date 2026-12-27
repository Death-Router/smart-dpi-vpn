// wire.js — точка входа ES-модулей: DOM-обработчики и стартовая инициализация панели.
// Подключается из index.html одним <script type="module"> и импортирует остальные модули.
import {
  $, INLINE_VIEWS, act, activeTab, api, applyButtons, closeOperationModal,
  confirmDialog, inlineHost, loadLogs, rawEditor, rawHost, refresh,
  resolveDialog, setAuthOverride, showInlineView, showTab as origShowTab,
  updateLogTimer,
} from "./core.js";
import {
  closeBackupModal, loadBackups, loadVersion, openBackupModal,
} from "./backups.js";
import {
  closeSchemaModal, loadConfig, openSchemaModal, renderSchemaBody,
  resetSchemaDraft, saveConfig, saveSchema, setConfigDirty, updateSchemaStatus,
} from "./config.js";
import {
  cancelListEdit, closeListModal, createList, listBusy, listEditDirty, listView,
  loadLists, openListModal, renderListList, setListFilter,
} from "./lists.js";
import {
  cancelPresetEdit, closeNetDialog, closePresetModal, importNetGithub, importNetZip,
  loadPresets, openNetDialog, openPresetModal, presetBusy, presetEditDirty,
  presetView, renderPresetList, setPresetFilter, updateNetOverwriteHint,
} from "./presets.js";
import {
  cancelStrategyEdit, closeStrategyModal, createStrategy, openStrategyModal,
  reloadStrategies, renderStrategyList, saveStrategies, setStrategyFilter,
  setupStrategyDrop, strategyView, uploadStrategyPreset,
} from "./strategies.js";
import {
  closePasswordModal, loadServices, openPasswordModal, restoreInternet,
  setPasswordVisibility, submitPasswordChange,
} from "./system.js";
import {
  closeUpgrades, applyUpgrades, checkUpgrades, loadAwgVersions,
  loadSmartdnsVersion, loadXrayVersions, openUpgrades, renderUpgrades,
  updateUpgradesApply, upgradesData,
} from "./upgrades.js";
import {
  addDnsServer, checkDraftDnsServer, checkDnsImportEntries, closeAddDnsServer,
  closeDnsImport, closeDnsLog, fitCurrent, importDnsMarked, loadDnsImportList,
  loadDnsServers, loadSplit, openAddDnsServer, openDnsImport,
  resetDnsImportDefaults, selectCommonView, selectSource, showDnsImportSettings,
  showPane, splitCheck, syncDnsAddHint, toggleDnsImportMarkAll,
  updateSplitLogTimer,
} from "./vpn-core.js";
import {
  addVpnSource, detectVpnCountries, importVpnAwgFile, loadVpnRegistry,
  measureVpnSpeed, pingVpnServers, renderVpnRegistry, setVpnServerSearch,
  toggleVpnFailover, vpnRegistryData, vpnServerSearch,
} from "./vpn-servers.js";
import { refreshGeoip, saveVpnSettings } from "./vpn-settings.js";
import {
  clearVpnHopeless, clearVpnTargets, loadVpnLists, refreshSplitPane,
  saveHopeless, saveVpnManual,
} from "./vpn-targets.js";

$("dialog-ok").addEventListener("click", () => resolveDialog(true));

$("dialog-cancel").addEventListener("click", () => resolveDialog(false));

$("dialog-overlay").addEventListener("click", (event) => {
    if (event.target === $("dialog-overlay")) resolveDialog(false);
  });

$("dialog-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter") resolveDialog(true);
  });

for (const id of INLINE_VIEWS) {
    const view = $(id);
    if (view && inlineHost) inlineHost.append(view);
  }

if (rawEditor && rawHost) {
    const summary = rawEditor.querySelector("summary");
    if (summary) summary.remove();
    rawEditor.open = true;
    rawHost.append(rawEditor);
  }

try {
    setAuthOverride(sessionStorage.getItem("z2w_auth"));
  } catch (error) {
    setAuthOverride(null);
  }

document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => showTab(tab.dataset.panel));
  });

$("btn-log-refresh").addEventListener("click", loadLogs);

$("log-lines").addEventListener("change", loadLogs);

$("log-auto").addEventListener("change", updateLogTimer);

$("config-text").addEventListener("input", setConfigDirty);

$("btn-config-save").addEventListener("click", () => saveConfig(false));

$("btn-config-save-restart").addEventListener("click", () => saveConfig(true));

$("btn-config-reload").addEventListener("click", loadConfig);

$("btn-open-schema").addEventListener("click", openSchemaModal);

$("btn-schema-close").addEventListener("click", closeSchemaModal);

$("btn-schema-reset").addEventListener("click", () => {
    if (!resetSchemaDraft()) return;
    renderSchemaBody();
    updateSchemaStatus("изменения сброшены");
  });

$("btn-schema-save").addEventListener("click", () => saveSchema(false));

$("btn-schema-apply").addEventListener("click", () => saveSchema(true));

$("schema-view").addEventListener("click", (event) => {
    if (event.target === $("schema-view")) closeSchemaModal();
  });

$("btn-open-strategies").addEventListener("click", openStrategyModal);

$("btn-strategy-close").addEventListener("click", closeStrategyModal);

$("btn-strategy-back").addEventListener("click", cancelStrategyEdit);

$("btn-strategy-reload").addEventListener("click", reloadStrategies);

$("btn-strategy-save").addEventListener("click", () => saveStrategies(false));

$("btn-strategy-apply").addEventListener("click", () => saveStrategies(true));

$("btn-strategy-create").addEventListener("click", createStrategy);

$("btn-strategy-import").addEventListener("click", () => {
    $("strategy-file").click();
  });

$("strategy-file").addEventListener("change", (event) => {
    const file = event.target.files && event.target.files[0];
    if (file) uploadStrategyPreset(file);
  });

$("strategy-search").addEventListener("input", (event) => {
    setStrategyFilter(event.target.value);
    if (strategyView === "list") renderStrategyList();
  });

$("strategy-view").addEventListener("click", (event) => {
    if (event.target === $("strategy-view")) closeStrategyModal();
  });

setupStrategyDrop($("btn-strategy-import"));

setupStrategyDrop($("strategy-body"));

$("btn-open-presets").addEventListener("click", openPresetModal);

$("btn-preset-close").addEventListener("click", closePresetModal);

$("btn-preset-back").addEventListener("click", cancelPresetEdit);

$("btn-preset-close-foot").addEventListener("click", closePresetModal);

$("btn-preset-reload").addEventListener("click", async () => {
    if (presetBusy) return;
    if (
      presetEditDirty() &&
      !(await confirmDialog("Обновить список без сохранения изменений?", {
        title: "Несохранённые изменения",
        danger: true,
      }))
    ) {
      return;
    }
    await loadPresets();
  });

$("btn-net-update").addEventListener("click", openNetDialog);

$("progress-close").addEventListener("click", closeNetDialog);

$("net-update-overlay").addEventListener("click", (event) => {
    if (event.target === $("net-update-overlay")) closeNetDialog();
  });

document.addEventListener("keydown", (event) => {
    if (
      event.key === "Escape" &&
      !$("net-update-overlay").classList.contains("hidden")
    ) {
      event.stopImmediatePropagation();
      closeNetDialog();
    }
  });

$("net-overwrite").addEventListener("change", updateNetOverwriteHint);

$("net-zip-import").addEventListener("click", () => {
    $("net-zip-file").click();
  });

$("net-zip-file").addEventListener("change", (event) => {
    const file = event.target.files && event.target.files[0];
    if (file) importNetZip(file);
  });

$("net-github-import").addEventListener("click", importNetGithub);

updateNetOverwriteHint();

$("preset-search").addEventListener("input", (event) => {
    setPresetFilter(event.target.value);
    if (presetView === "list") renderPresetList();
  });

$("preset-view").addEventListener("click", (event) => {
    if (event.target === $("preset-view")) closePresetModal();
  });

$("btn-open-lists").addEventListener("click", openListModal);

$("btn-list-close").addEventListener("click", closeListModal);

$("btn-list-back").addEventListener("click", cancelListEdit);

$("btn-list-close-foot").addEventListener("click", closeListModal);

$("btn-list-reload").addEventListener("click", async () => {
    if (listBusy) return;
    if (
      listEditDirty() &&
      !(await confirmDialog("Обновить список без сохранения изменений?", {
        title: "Несохранённые изменения",
        danger: true,
      }))
    ) {
      return;
    }
    await loadLists();
  });

$("btn-list-create").addEventListener("click", createList);

$("list-search").addEventListener("input", (event) => {
    setListFilter(event.target.value);
    if (listView === "list") renderListList();
  });

$("list-view").addEventListener("click", (event) => {
    if (event.target === $("list-view")) closeListModal();
  });

$("btn-open-backups").addEventListener("click", openBackupModal);

$("btn-backup-close").addEventListener("click", closeBackupModal);

$("btn-backup-close-foot").addEventListener("click", closeBackupModal);

$("btn-backup-reload").addEventListener("click", () => loadBackups());

$("backup-view").addEventListener("click", (event) => {
    if (event.target === $("backup-view")) closeBackupModal();
  });

$("btn-open-password").addEventListener("click", openPasswordModal);

if ($("btn-header-password")) $("btn-header-password").addEventListener("click", openPasswordModal);

$("pw-cancel").addEventListener("click", closePasswordModal);

$("pw-show").addEventListener("change", (event) => {
    setPasswordVisibility(event.target.checked);
  });

$("password-form").addEventListener("submit", submitPasswordChange);

$("password-overlay").addEventListener("click", (event) => {
    if (event.target === $("password-overlay")) closePasswordModal();
  });

document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!$("dialog-overlay").classList.contains("hidden")) {
      resolveDialog(false);
      return;
    }
    if (!$("password-overlay").classList.contains("hidden")) {
      closePasswordModal();
      return;
    }
    if (activeTab() !== "config") return;
    if (!$("schema-view").classList.contains("hidden")) {
      closeSchemaModal();
    } else if (!$("strategy-view").classList.contains("hidden")) {
      closeStrategyModal();
    } else if (!$("preset-view").classList.contains("hidden")) {
      closePresetModal();
    } else if (!$("list-view").classList.contains("hidden")) {
      closeListModal();
    } else if (!$("backup-view").classList.contains("hidden")) {
      closeBackupModal();
    }
  });

if ($("btn-start")) $("btn-start").addEventListener("click", () => act("start"));

if ($("btn-stop")) $("btn-stop").addEventListener("click", () => act("stop"));

if ($("btn-restart")) $("btn-restart").addEventListener("click", () => act("restart"));

$("btn-clear").addEventListener("click", () => {
    $("log").innerHTML = '<div class="log-empty">пока пусто</div>';
  });

applyButtons(null);

refresh();

loadVersion();

setInterval(refresh, 3000);

$("btn-restore-internet").addEventListener("click", restoreInternet);

loadServices();

setInterval(loadServices, 8000);

loadSplit();

setInterval(loadSplit, 15000);

loadDnsServers(true);

window.addEventListener("resize", fitCurrent);

document.querySelectorAll("[data-split-view]").forEach((btn) => {
    btn.addEventListener("click", () => selectCommonView(btn.dataset.splitView));
  });

$("btn-global-refresh").addEventListener("click", () => {
    const tab = activeTab();
    if (tab === "split") refreshSplitPane();
    else if (tab === "dns") loadDnsServers();
    else if (tab === "diagnostics") splitCheck();
    else if (tab === "logs") loadLogs();
    else if (tab === "config") loadConfig();
  });

$("btn-split-hopeless-save").addEventListener("click", saveHopeless);

$("btn-dns-add")?.addEventListener("click", openAddDnsServer);

$("btn-dns-servers-refresh")?.addEventListener("click", () => loadDnsServers(false));

$("btn-dns-import")?.addEventListener("click", openDnsImport);

$("dns-add-cancel")?.addEventListener("click", closeAddDnsServer);

$("dns-log-close")?.addEventListener("click", closeDnsLog);

$("dns-log-overlay")?.addEventListener("click", (event) => {
    if (event.target === $("dns-log-overlay")) closeDnsLog();
  });

$("dns-import-cancel")?.addEventListener("click", closeDnsImport);

$("dns-import-close")?.addEventListener("click", closeDnsImport);

$("dns-import-load")?.addEventListener("click", loadDnsImportList);

$("dns-import-reload")?.addEventListener("click", loadDnsImportList);

$("dns-import-reset")?.addEventListener("click", resetDnsImportDefaults);

$("dns-import-settings-btn")?.addEventListener("click", showDnsImportSettings);

$("dns-import-mark-all")?.addEventListener("change", toggleDnsImportMarkAll);

$("dns-import-apply")?.addEventListener("click", importDnsMarked);

$("dns-import-check")?.addEventListener("click", () => checkDnsImportEntries(false));

$("dns-import-check-all")?.addEventListener("click", () => checkDnsImportEntries(true));

$("dns-import-overlay")?.addEventListener("click", (event) => {
    if (event.target === $("dns-import-overlay")) closeDnsImport();
  });

$("dns-add-form")?.addEventListener("submit", addDnsServer);

$("dns-add-check")?.addEventListener("click", checkDraftDnsServer);

$("dns-add-protocol")?.addEventListener("change", syncDnsAddHint);

$("dns-add-overlay")?.addEventListener("click", (event) => {
    if (event.target === $("dns-add-overlay")) closeAddDnsServer();
  });

$("btn-vpn-targets-refresh").addEventListener("click", loadVpnLists);

$("btn-vpn-targets-clear").addEventListener("click", clearVpnTargets);

$("btn-vpn-hopeless-refresh").addEventListener("click", loadVpnLists);

$("btn-vpn-hopeless-clear").addEventListener("click", clearVpnHopeless);

$("btn-vpn-manual-save").addEventListener("click", saveVpnManual);

$("btn-vpn-settings-save").addEventListener("click", saveVpnSettings);

$("btn-geoip-refresh")?.addEventListener("click", refreshGeoip);

$("btn-vpn-servers-refresh").addEventListener("click", loadVpnRegistry);

$("vpn-server-search")?.addEventListener("input", () => {
    const input = $("vpn-server-search");
    setVpnServerSearch(input.value);
    input.classList.toggle("filtering", Boolean(vpnServerSearch.trim()));
    if (vpnRegistryData) renderVpnRegistry(vpnRegistryData);
  });

$("btn-vpn-add").addEventListener("click", addVpnSource);

$("vpn-awg-file").addEventListener("change", importVpnAwgFile);

$("btn-vpn-ping").addEventListener("click", pingVpnServers);

$("btn-vpn-speed").addEventListener("click", measureVpnSpeed);

$("btn-vpn-geo").addEventListener("click", detectVpnCountries);

$("vpn-failover").addEventListener("change", toggleVpnFailover);

document.querySelectorAll("[data-vpn-level]").forEach((btn) => {
    btn.addEventListener("click", () => selectSource(btn.dataset.vpnLevel));
  });

$("split-log-auto").addEventListener("change", updateSplitLogTimer);

let splitLoaded = false;

function showTab(name) {
    const prevPanel = activeTab();
    origShowTab(name);
    // При переходе на вкладку Zapret2 с другой вкладки сразу открываем пресеты
    // (основной рабочий экран zapret2), как и ожидается по клику на вкладку.
    if (name === "config" && prevPanel !== "config") {
      showInlineView("preset-view");
      loadPresets();
    }
    if (name === "dns") {
      loadDnsServers(true);
    }
    if (name === "split") {
      if (!splitLoaded) {
        splitLoaded = true;
        loadSplit();  // заголовок/сводка Smart VPN
        showPane();
      } else {
        fitCurrent();
      }
    }
    updateSplitLogTimer();
  }

$("btn-upgrades").addEventListener("click", openUpgrades);

$("operation-close").addEventListener("click", closeOperationModal);

$("btn-upgrades-close").addEventListener("click", closeUpgrades);

$("btn-upgrades-check").addEventListener("click", () => checkUpgrades(true));

$("btn-upgrades-apply").addEventListener("click", applyUpgrades);

for (const id of ["upgrades-force", "upgrades-all"]) {
    $(id).addEventListener("change", () => {
      if (upgradesData) renderUpgrades();
      else checkUpgrades();
    });
  }

$("upgrades-overlay").addEventListener("click", (event) => {
    if (event.target === $("upgrades-overlay")) closeUpgrades();
  });

document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !$("upgrades-overlay").classList.contains("hidden")) {
      closeUpgrades();
    }
  });

$("upgrades-list").addEventListener("change", (event) => {
    if (event.target && event.target.type === "checkbox") updateUpgradesApply();
  });

(async () => {
    try {
      const state = await api("/api/upgrades/status");
      if (state.running || state.project_update) openUpgrades();
    } catch (error) {
      // не критично
    }
  })();

loadAwgVersions();

loadXrayVersions();

loadSmartdnsVersion();
