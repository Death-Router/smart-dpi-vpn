// config.js — часть фронтенда Smart DPI VPN (ES-модуль; импортируется из wire.js и других модулей).
// --- конфиг ----------------------------------------------------------

import {
  $, api, applyButtons, busy, canSwitchInlineView, confirmDialog, hideInlineView,
  configLoaded, fmtMtime, invalidateRefresh, lastState, loadedContent, log,
  renderStatus, setBusy, setConfigLoaded, setLoadedContent, showInlineView,
} from "./core.js";

export function setConfigDirty() {
    const dirty = configLoaded && $("config-text").value !== loadedContent;
    $("btn-config-save").disabled = busy || !dirty;
    $("btn-config-save-restart").disabled = busy || !dirty;
  }

export async function loadConfig() {
    $("config-status").textContent = "загрузка…";
    try {
      const data = await api("/api/config");
      setLoadedContent(data.content);
      setConfigLoaded(true);
      $("config-text").value = data.content;
      $("config-text").disabled = false;
      $("config-path").textContent = data.path;
      $("config-meta").textContent = data.size + " Б · изменён " + fmtMtime(data.mtime);
      $("config-status").textContent = "";
      setConfigDirty();
    } catch (error) {
      $("config-status").textContent = "ошибка: " + error.message;
    }
  }

export async function saveConfig(restart) {
    if (busy || !configLoaded) return;
    setBusy(true);
    setConfigDirty();
    applyButtons(lastState);
    $("config-status").textContent = "сохранение…";
    try {
      const data = await api("/api/config", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content: $("config-text").value }),
      });
      setLoadedContent(data.content);
      $("config-meta").textContent = data.size + " Б · изменён " + fmtMtime(data.mtime);
      $("config-status").textContent = "сохранено, бэкап создан";
      log("Конфиг сохранён", "ok");
      if (schemaData) await loadSchema(true);
      if (restart) {
        $("config-status").textContent = "перезапуск…";
        const status = await api("/api/service/restart", { method: "POST" });
        renderStatus(status);
        $("config-status").textContent = "сохранено и перезапущено";
        log("Сервис перезапущен с новым конфигом", "ok");
      }
    } catch (error) {
      $("config-status").textContent = "ошибка: " + error.message;
      log("Конфиг: " + error.message, "err");
    } finally {
      setBusy(false);
      setConfigDirty();
      applyButtons(lastState);
    }
  }

// --- параметры конфига -----------------------------------------------

export let schemaData = null;

export let schemaDraft = new Map();

export let schemaGroup = null;

export let schemaRaw = false;

export let schemaBusy = false;

export function schemaEnabled(param) {
    return param.required ? true : param.active;
  }

export function resetSchemaDraft() {
    if (!schemaData) return false;
    schemaDraft = new Map();
    for (const param of schemaData.params) {
      schemaDraft.set(param.name, {
        value: param.value,
        enabled: schemaEnabled(param),
      });
    }
    return true;
  }

export function changesFromDraft() {
    const updates = {};
    if (!schemaData) return updates;
    for (const param of schemaData.params) {
      const draft = schemaDraft.get(param.name);
      if (!draft) continue;
      if (draft.value !== param.value || draft.enabled !== schemaEnabled(param)) {
        updates[param.name] = { value: draft.value, enabled: draft.enabled };
      }
    }
    return updates;
  }

export function updateSchemaStatus(extra) {
    const count = Object.keys(changesFromDraft()).length;
    $("schema-status").textContent =
      extra || (count ? "изменено параметров: " + count : "изменений нет");
    $("btn-schema-save").disabled = schemaBusy || count === 0;
    $("btn-schema-apply").disabled = schemaBusy || count === 0;
  }

export function schemaGroups() {
    if (!schemaData) return [];
    return schemaData.groups.filter(
      (group) =>
        group.id !== "strategy" &&
        schemaData.params.some((param) => param.group === group.id)
    );
  }

export function updateSchemaView() {
    $("schema-raw").classList.toggle("hidden", !schemaRaw);
    $("schema-body").classList.toggle("hidden", schemaRaw);
    $("schema-actions").classList.toggle("hidden", schemaRaw);
    renderSchemaTabs();
    if (!schemaRaw) renderSchemaBody();
  }

export function setSchemaRaw(value) {
    schemaRaw = value;
    if (value && !configLoaded) loadConfig();
    updateSchemaView();
  }

export function renderSchemaTabs() {
    const tabs = $("schema-tabs");
    tabs.innerHTML = "";
    for (const group of schemaGroups()) {
      const button = document.createElement("button");
      button.type = "button";
      const active = !schemaRaw && group.id === schemaGroup;
      button.className = "subnav-tab view-tab" + (active ? " active" : "");
      button.setAttribute("role", "tab");
      button.setAttribute("aria-selected", active ? "true" : "false");
      button.textContent = group.title;
      button.addEventListener("click", () => {
        schemaRaw = false;
        schemaGroup = group.id;
        updateSchemaView();
      });
      tabs.append(button);
    }
    const rawTab = document.createElement("button");
    rawTab.type = "button";
    rawTab.className =
      "subnav-tab view-tab raw-tab" + (schemaRaw ? " active" : "");
    rawTab.setAttribute("role", "tab");
    rawTab.setAttribute("aria-selected", schemaRaw ? "true" : "false");
    rawTab.textContent = "raw редактор";
    rawTab.addEventListener("click", () => setSchemaRaw(true));
    tabs.append(rawTab);
  }

export function makeOption(select, value, label) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = label;
    select.append(option);
  }

export function renderSchemaParam(param) {
    const draft = schemaDraft.get(param.name);
    if (!draft) return document.createElement("div");

    const wrap = document.createElement("div");
    wrap.className = "param";

    const head = document.createElement("div");
    head.className = "param-head";

    const title = document.createElement("div");
    title.className = "param-title";
    const label = document.createElement("span");
    label.className = "param-label";
    label.textContent = param.label;
    const name = document.createElement("span");
    name.className = "param-name";
    name.textContent = param.name;
    title.append(label, name);
    head.append(title);

    const controlWrap = document.createElement("div");
    controlWrap.className = "param-control";
    let control;

    if (param.type === "bool") {
      control = document.createElement("select");
      makeOption(control, "1", "включено");
      makeOption(control, "0", "выключено");
      control.value = draft.value === "1" ? "1" : "0";
    } else if (param.type === "enum") {
      control = document.createElement("select");
      for (const option of param.options || []) {
        makeOption(control, option, option === "" ? "(пусто)" : option);
      }
      control.value = draft.value;
      if (control.value !== draft.value) {
        makeOption(control, draft.value, draft.value);
        control.value = draft.value;
      }
    } else if (param.type === "int") {
      control = document.createElement("input");
      control.type = "number";
      if (param.min != null) control.min = String(param.min);
      if (param.max != null) control.max = String(param.max);
      control.value = draft.value;
    } else if (param.type === "textarea") {
      control = document.createElement("textarea");
      control.className = "param-textarea";
      control.spellcheck = false;
      control.value = draft.value;
    } else {
      control = document.createElement("input");
      control.type = "text";
      control.value = draft.value;
      if (param.type === "ports") control.placeholder = "80,443,8000-8100";
      if (param.type === "hex") control.placeholder = "0x40000000";
      if (param.type === "raw") control.className = "param-input-mono";
    }

    control.disabled = !draft.enabled;
    control.id = "param-" + param.name;
    control.setAttribute("aria-label", param.label + " (" + param.name + ")");
    const onEdit = () => {
      draft.value = control.value;
      updateSchemaStatus();
    };
    control.addEventListener("input", onEdit);
    control.addEventListener("change", onEdit);
    controlWrap.append(control);
    wrap.append(head, controlWrap);

    if (param.can_disable && !param.required) {
      const toggle = document.createElement("label");
      toggle.className = "switch";
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.id = "enable-" + param.name;
      checkbox.checked = draft.enabled;
      checkbox.addEventListener("change", () => {
        draft.enabled = checkbox.checked;
        if (
          draft.enabled &&
          param.type === "bool" &&
          draft.value !== "1" &&
          draft.value !== "0"
        ) {
          draft.value = control.value;
        }
        control.disabled = !draft.enabled;
        updateSchemaStatus();
      });
      toggle.append(checkbox, document.createTextNode("включён"));
      head.append(toggle);
    }

    if (param.hint) {
      const hint = document.createElement("div");
      hint.className = "param-hint";
      hint.textContent = param.hint;
      wrap.append(hint);
    }

    if (param.doc && param.doc.length) {
      const details = document.createElement("details");
      details.className = "param-doc";
      const summary = document.createElement("summary");
      summary.textContent = "Описание из config";
      const text = document.createElement("div");
      text.textContent = param.doc.join("\n");
      details.append(summary, text);
      wrap.append(details);
    }

    return wrap;
  }

export function renderSchemaBody() {
    const body = $("schema-body");
    body.innerHTML = "";
    if (!schemaData) return;
    const params = schemaData.params.filter((param) => param.group === schemaGroup);
    if (!params.length) {
      body.textContent = "Нет параметров в этой группе";
      return;
    }
    for (const param of params) body.append(renderSchemaParam(param));
  }

export async function loadSchema(keepGroup = false) {
    const previous = schemaGroup;
    const data = await api("/api/config/schema");
    schemaData = data;
    schemaDraft = new Map();
    for (const param of data.params) {
      schemaDraft.set(param.name, {
        value: param.value,
        enabled: schemaEnabled(param),
      });
    }
    const groups = schemaGroups();
    schemaGroup =
      keepGroup && groups.some((group) => group.id === previous)
        ? previous
        : groups.length
          ? groups[0].id
          : null;
    $("schema-path").textContent = data.path || "";
    renderSchemaTabs();
    renderSchemaBody();
    updateSchemaStatus();
  }

export async function openSchemaModal() {
    if (!(await canSwitchInlineView("schema-view"))) return;
    showInlineView("schema-view");
    schemaRaw = false;
    updateSchemaView();
    $("schema-body").textContent = "загрузка…";
    $("schema-status").textContent = "";
    try {
      await loadSchema();
    } catch (error) {
      $("schema-body").textContent = "ошибка: " + error.message;
    }
  }

export async function closeSchemaModal() {
    if (
      configLoaded &&
      $("config-text").value !== loadedContent &&
      !(await confirmDialog("Закрыть без сохранения изменений в config?", {
        title: "Несохранённые изменения",
        danger: true,
      }))
    ) {
      return;
    }
    if (
      Object.keys(changesFromDraft()).length &&
      !(await confirmDialog("Закрыть без сохранения изменений?", {
        title: "Несохранённые изменения",
        danger: true,
      }))
    ) {
      return;
    }
    hideInlineView("schema-view");
  }

export async function saveSchema(restart) {
    if (schemaBusy || (restart && busy)) return;
    const updates = changesFromDraft();
    if (!Object.keys(updates).length) return;
    schemaBusy = true;
    if (restart) {
      invalidateRefresh();
      setBusy(true);
      applyButtons(lastState);
    }
    $("schema-status").textContent = "сохранение…";
    $("btn-schema-save").disabled = true;
    $("btn-schema-apply").disabled = true;
    let statusMessage = restart ? "применено" : "сохранено";
    try {
      const data = await api("/api/config/values", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ updates }),
      });
      log("Параметры сохранены: " + data.applied.length + " шт.", "ok");
      if (restart) {
        $("schema-status").textContent = "перезапуск…";
        const status = await api("/api/service/restart", { method: "POST" });
        renderStatus(status);
        log("Сервис перезапущен с новым конфигом", "ok");
      }
      await loadSchema(true);
      await loadConfig();
    } catch (error) {
      statusMessage = "ошибка: " + error.message;
      log("Параметры: " + error.message, "err");
    } finally {
      schemaBusy = false;
      if (restart) {
        setBusy(false);
        applyButtons(lastState);
      }
      updateSchemaStatus(statusMessage);
    }
  }
