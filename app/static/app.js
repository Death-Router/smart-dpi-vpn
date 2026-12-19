(() => {
  const $ = (id) => document.getElementById(id);
  const STATE_LABELS = {
    active: "работает",
    inactive: "остановлен",
    failed: "ошибка",
    activating: "запускается",
    deactivating: "останавливается",
    unknown: "неизвестно",
  };
  const UNIT_LABELS = {
    enabled: "включён",
    disabled: "отключён",
    static: "статический",
    masked: "замаскирован",
    generated: "сгенерирован",
    indirect: "косвенный",
  };

  // --- тосты и диалоги -------------------------------------------------

  function showToast(message, kind = "info") {
    const wrap = $("toasts");
    if (!wrap) return;
    const el = document.createElement("div");
    el.className = "toast " + kind;
    el.textContent = message;
    wrap.append(el);
    setTimeout(() => el.classList.add("out"), 4500);
    setTimeout(() => el.remove(), 5000);
  }

  let dialogOkHandler = null;
  let dialogCancelHandler = null;
  let dialogPrevFocus = null;

  function openDialog(onOk, onCancel, focusTarget) {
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

  function closeDialog() {
    $("dialog-overlay").classList.add("hidden");
    dialogOkHandler = null;
    dialogCancelHandler = null;
    if (dialogPrevFocus && document.contains(dialogPrevFocus)) {
      dialogPrevFocus.focus();
    }
    dialogPrevFocus = null;
  }

  function resolveDialog(result) {
    const handler = result ? dialogOkHandler : dialogCancelHandler;
    if (handler) handler();
  }

  function confirmDialog(message, opts = {}) {
    return new Promise((resolve) => {
      $("dialog-title").textContent = opts.title || "Подтверждение";
      $("dialog-message").textContent = message;
      $("dialog-input-wrap").classList.add("hidden");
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

  function promptDialog(message, opts = {}) {
    return new Promise((resolve) => {
      $("dialog-title").textContent = opts.title || "Ввод";
      $("dialog-message").textContent = message;
      const input = $("dialog-input");
      input.value = opts.defaultValue || "";
      input.placeholder = opts.placeholder || "";
      $("dialog-input-wrap").classList.remove("hidden");
      $("dialog-ok").textContent = opts.okLabel || "ОК";
      $("dialog-ok").className = "btn apply";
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

  $("dialog-ok").addEventListener("click", () => resolveDialog(true));
  $("dialog-cancel").addEventListener("click", () => resolveDialog(false));
  $("dialog-overlay").addEventListener("click", (event) => {
    if (event.target === $("dialog-overlay")) resolveDialog(false);
  });
  $("dialog-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter") resolveDialog(true);
  });

  const INLINE_VIEWS = [
    "schema-view",
    "strategy-view",
    "preset-view",
    "list-view",
    "backup-view",
  ];

  // The former view cards are rendered inline in the Settings panel.
  const inlineHost = $("inline-views");
  for (const id of INLINE_VIEWS) {
    const view = $(id);
    if (view && inlineHost) inlineHost.append(view);
  }

  // Move the raw config editor into the Parameters view.
  const rawEditor = $("raw-editor-block");
  const rawHost = $("schema-raw");
  if (rawEditor && rawHost) {
    const summary = rawEditor.querySelector("summary");
    if (summary) summary.remove();
    rawEditor.open = true;
    rawHost.append(rawEditor);
  }

  function showInlineView(id) {
    for (const view of INLINE_VIEWS) {
      const element = $(view);
      if (element) element.classList.toggle("hidden", view !== id);
    }
  }

  async function canSwitchInlineView(target) {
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

  let busy = false;
  let lastState = null;
  let logsTimer = null;
  let logsLoading = false;
  let logsPending = false;
  let configLoaded = false;
  let loadedContent = "";
  let versionData = {};

  function log(message, kind = "info") {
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

  function fmtSince(raw) {
    if (!raw) return "—";
    const match = raw.match(/(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})/);
    return match ? `${match[1]} ${match[2]}` : raw;
  }

  function fmtMtime(raw) {
    return raw ? raw.replace("T", " ") : "";
  }

  function applyButtons(state) {
    if (!$("btn-start")) return;
    $("btn-start").disabled = busy || state === "active" || state === "activating";
    $("btn-stop").disabled = busy || state === "inactive" || state === "unknown";
    $("btn-restart").disabled = busy;
  }

  function renderStatus(status) {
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

  let authOverride = null;
  try {
    authOverride = sessionStorage.getItem("z2w_auth");
  } catch (error) {
    authOverride = null;
  }

  function encodeBasicAuth(user, password) {
    const bytes = new TextEncoder().encode(user + ":" + password);
    let binary = "";
    for (const b of bytes) binary += String.fromCharCode(b);
    return "Basic " + btoa(binary);
  }

  function clearAuthOverride() {
    authOverride = null;
    try {
      sessionStorage.removeItem("z2w_auth");
    } catch (error) {
      // sessionStorage может быть недоступен в приватном режиме.
    }
  }

  async function api(path, options = {}) {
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

  let offline = false;
  let authFailed = false;
  let refreshInFlight = false;
  let refreshSeq = 0;

  function setOffline(value) {
    offline = value;
    if (value) {
      if ($("state-badge")) $("state-badge").className = "badge failed";
      $("state-text").textContent = "нет связи";
      applyButtons("unknown");
    }
  }

  async function refresh() {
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

  const SERVICE_ACTIONS = {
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

  async function act(action) {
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

  function activeTab() {
    const tab = document.querySelector(".tab.active");
    return tab ? tab.dataset.panel : "control";
  }

  function updateLogTimer() {
    const enabled = activeTab() === "logs" && $("log-auto").checked;
    if (logsTimer) {
      clearInterval(logsTimer);
      logsTimer = null;
    }
    if (enabled) logsTimer = setInterval(loadLogs, 5000);
  }

  function showTab(name) {
    document.querySelectorAll(".tab").forEach((tab) => {
      tab.classList.toggle("active", tab.dataset.panel === name);
    });
    document.querySelectorAll(".panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === "panel-" + name);
    });
    if (name === "logs") loadLogs();
    if (name === "config" && !configLoaded) loadConfig();
    if (name === "diagnostics") splitCheck();
    updateLogTimer();
  }

  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => showTab(tab.dataset.panel));
  });

  // --- логи ------------------------------------------------------------

  async function loadLogs() {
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

  $("btn-log-refresh").addEventListener("click", loadLogs);
  $("log-lines").addEventListener("change", loadLogs);
  $("log-auto").addEventListener("change", updateLogTimer);

  // --- конфиг ----------------------------------------------------------

  function setConfigDirty() {
    const dirty = configLoaded && $("config-text").value !== loadedContent;
    $("btn-config-save").disabled = busy || !dirty;
    $("btn-config-save-restart").disabled = busy || !dirty;
  }

  async function loadConfig() {
    $("config-status").textContent = "загрузка…";
    try {
      const data = await api("/api/config");
      loadedContent = data.content;
      configLoaded = true;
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

  async function saveConfig(restart) {
    if (busy || !configLoaded) return;
    busy = true;
    setConfigDirty();
    applyButtons(lastState);
    $("config-status").textContent = "сохранение…";
    try {
      const data = await api("/api/config", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content: $("config-text").value }),
      });
      loadedContent = data.content;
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
      busy = false;
      setConfigDirty();
      applyButtons(lastState);
    }
  }

  $("config-text").addEventListener("input", setConfigDirty);
  $("btn-config-save").addEventListener("click", () => saveConfig(false));
  $("btn-config-save-restart").addEventListener("click", () => saveConfig(true));
  $("btn-config-reload").addEventListener("click", loadConfig);

  // --- параметры конфига -----------------------------------------------

  let schemaData = null;
  let schemaDraft = new Map();
  let schemaGroup = null;
  let schemaRaw = false;
  let schemaBusy = false;

  function schemaEnabled(param) {
    return param.required ? true : param.active;
  }

  function changesFromDraft() {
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

  function updateSchemaStatus(extra) {
    const count = Object.keys(changesFromDraft()).length;
    $("schema-status").textContent =
      extra || (count ? "изменено параметров: " + count : "изменений нет");
    $("btn-schema-save").disabled = schemaBusy || count === 0;
    $("btn-schema-apply").disabled = schemaBusy || count === 0;
  }

  function schemaGroups() {
    if (!schemaData) return [];
    return schemaData.groups.filter(
      (group) =>
        group.id !== "strategy" &&
        schemaData.params.some((param) => param.group === group.id)
    );
  }

  function updateSchemaView() {
    $("schema-raw").classList.toggle("hidden", !schemaRaw);
    $("schema-body").classList.toggle("hidden", schemaRaw);
    $("schema-actions").classList.toggle("hidden", schemaRaw);
    renderSchemaTabs();
    if (!schemaRaw) renderSchemaBody();
  }

  function setSchemaRaw(value) {
    schemaRaw = value;
    if (value && !configLoaded) loadConfig();
    updateSchemaView();
  }

  function renderSchemaTabs() {
    const tabs = $("schema-tabs");
    tabs.innerHTML = "";
    for (const group of schemaGroups()) {
      const button = document.createElement("button");
      button.className =
        "view-tab" + (!schemaRaw && group.id === schemaGroup ? " active" : "");
      button.textContent = group.title;
      button.addEventListener("click", () => {
        schemaRaw = false;
        schemaGroup = group.id;
        updateSchemaView();
      });
      tabs.append(button);
    }
    const rawTab = document.createElement("button");
    rawTab.className =
      "view-tab raw-tab" + (schemaRaw ? " active" : "");
    rawTab.textContent = "raw редактор";
    rawTab.addEventListener("click", () => setSchemaRaw(true));
    tabs.append(rawTab);
  }

  function makeOption(select, value, label) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = label;
    select.append(option);
  }

  function renderSchemaParam(param) {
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

  function renderSchemaBody() {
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

  async function loadSchema(keepGroup = false) {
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

  async function openSchemaModal() {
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

  async function closeSchemaModal() {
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
    $("schema-view").classList.add("hidden");
  }

  async function saveSchema(restart) {
    if (schemaBusy || (restart && busy)) return;
    const updates = changesFromDraft();
    if (!Object.keys(updates).length) return;
    schemaBusy = true;
    if (restart) {
      refreshSeq++;
      busy = true;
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
        busy = false;
        applyButtons(lastState);
      }
      updateSchemaStatus(statusMessage);
    }
  }

  $("btn-open-schema").addEventListener("click", openSchemaModal);
  $("btn-schema-close").addEventListener("click", closeSchemaModal);
  $("btn-schema-reset").addEventListener("click", () => {
    if (!schemaData) return;
    schemaDraft = new Map();
    for (const param of schemaData.params) {
      schemaDraft.set(param.name, {
        value: param.value,
        enabled: schemaEnabled(param),
      });
    }
    renderSchemaBody();
    updateSchemaStatus("изменения сброшены");
  });
  $("btn-schema-save").addEventListener("click", () => saveSchema(false));
  $("btn-schema-apply").addEventListener("click", () => saveSchema(true));
  $("schema-view").addEventListener("click", (event) => {
    if (event.target === $("schema-view")) closeSchemaModal();
  });

  // --- стратегии -------------------------------------------------------

  let strategyData = null;
  let strategyDraft = [];
  let strategyGlobals = [];
  let strategyPorts = null;
  let strategyBaseline = "";
  let strategyView = "list";
  let strategyEditIndex = -1;
  let strategyFilter = "";
  let strategyBusy = false;
  let strategyImportPreview = null;

  function strategySnapshot() {
    return JSON.stringify({
      g: strategyGlobals,
      s: strategyDraft.map((item) => ({ name: item.name, lines: item.lines })),
      p: strategyPorts,
    });
  }

  function strategyDirty() {
    return strategySnapshot() !== strategyBaseline;
  }

  function setStrategyStatus(text) {
    $("strategy-status").textContent = text;
  }

  function updateStrategyFooter() {
    const dirty = strategyDirty();
    const valid = strategyDraft.length > 0;
    $("btn-strategy-save").disabled = strategyBusy || !dirty || !valid;
    $("btn-strategy-apply").disabled = strategyBusy || !dirty || !valid;
    $("btn-strategy-reload").disabled = strategyBusy || !dirty;
    if (strategyData) {
      $("strategy-subtitle").textContent =
        (strategyData.path || "") +
        " · " +
        strategyDraft.length +
        " стратегий" +
        (strategyData.validation_available
          ? " · dry-run доступен"
          : " · dry-run недоступен");
    }
    $("strategy-count-badge").textContent = strategyDraft.length
      ? "(" + strategyDraft.length + ")"
      : "";
  }

  function markStrategyDirty() {
    updateStrategyFooter();
    setStrategyStatus(
      strategyDirty() ? "есть несохранённые изменения" : "изменений нет"
    );
  }

  function summarizeLines(lines) {
    const summary = {
      filters: [],
      hostlists: 0,
      ipsets: 0,
      desync: 0,
      out_range: null,
      payload: null,
    };
    for (const line of lines) {
      const value = line.trim();
      if (!value) continue;
      if (value.startsWith("--filter-")) summary.filters.push(value);
      else if (value.startsWith("--hostlist")) summary.hostlists += 1;
      else if (value.startsWith("--ipset")) summary.ipsets += 1;
      else if (value.startsWith("--lua-desync=")) summary.desync += 1;
      else if (value.startsWith("--out-range="))
        summary.out_range = value.slice("--out-range=".length);
      else if (value.startsWith("--payload="))
        summary.payload = value.slice("--payload=".length);
    }
    return summary;
  }

  function badgeRow(lines) {
    const summary = summarizeLines(lines);
    const row = document.createElement("div");
    row.className = "strategy-badges";
    const add = (text, cls) => {
      const span = document.createElement("span");
      span.className = "pill" + (cls ? " " + cls : "");
      span.textContent = text;
      row.append(span);
    };
    for (const filter of summary.filters) {
      const parts = filter.replace("--filter-", "").split("=");
      add(parts[0].toUpperCase() + (parts[1] ? " " + parts[1] : ""));
    }
    if (summary.hostlists) add("hostlist×" + summary.hostlists, "green");
    if (summary.ipsets) add("ipset×" + summary.ipsets, "green");
    if (summary.desync) add("desync×" + summary.desync, "amber");
    if (summary.payload) add("payload " + summary.payload, "amber");
    if (summary.out_range) add("out " + summary.out_range);
    return row;
  }

  function iconButton(label, title, handler, disabled) {
    const button = document.createElement("button");
    button.className = "icon-btn mini";
    button.textContent = label;
    button.title = title;
    button.setAttribute("aria-label", title);
    button.disabled = Boolean(disabled);
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      handler();
    });
    return button;
  }

  function renderStrategyList() {
    const body = $("strategy-body");
    body.innerHTML = "";
    if (!strategyDraft.length) {
      const empty = document.createElement("div");
      empty.className = "strategy-empty";
      empty.textContent = "Нет стратегий";
      body.append(empty);
      return;
    }

    const query = strategyFilter.trim().toLowerCase();
    const visible = [];
    strategyDraft.forEach((item, index) => {
      const haystack = (item.name + "\n" + item.lines.join("\n")).toLowerCase();
      if (!query || haystack.includes(query)) visible.push({ item, index });
    });

    if (!visible.length) {
      const empty = document.createElement("div");
      empty.className = "strategy-empty";
      empty.textContent = "Ничего не найдено";
      body.append(empty);
      return;
    }

    const list = document.createElement("div");
    list.className = "strategy-list";
    for (const { item, index } of visible) {
      const row = document.createElement("div");
      row.className = "strategy-row";

      const indexEl = document.createElement("div");
      indexEl.className = "strategy-index";
      indexEl.textContent = String(index + 1);

      const main = document.createElement("div");
      main.className = "strategy-main";
      main.title = "Изменить стратегию";
      const name = document.createElement("div");
      name.className = "strategy-name";
      name.textContent = item.name || "(без имени)";
      main.append(name, badgeRow(item.lines));
      main.addEventListener("click", () => {
        strategyEditIndex = index;
        strategyView = "edit";
        renderStrategy();
      });

      const actions = document.createElement("div");
      actions.className = "strategy-actions";
      actions.append(
        iconButton("↑", "Выше", () => moveStrategy(index, -1), index === 0),
        iconButton(
          "↓",
          "Ниже",
          () => moveStrategy(index, 1),
          index === strategyDraft.length - 1
        ),
        iconButton("✎", "Изменить", () => {
          strategyEditIndex = index;
          strategyView = "edit";
          renderStrategy();
        }),
        iconButton("⧉", "Копировать", () => copyStrategy(index)),
        iconButton("✕", "Удалить", () => deleteStrategy(index))
      );

      row.append(indexEl, main, actions);
      list.append(row);
    }
    body.append(list);
  }

  function moveStrategy(index, delta) {
    const target = index + delta;
    if (target < 0 || target >= strategyDraft.length) return;
    [strategyDraft[index], strategyDraft[target]] = [
      strategyDraft[target],
      strategyDraft[index],
    ];
    markStrategyDirty();
    renderStrategyList();
  }

  function copyStrategy(index) {
    const source = strategyDraft[index];
    let name = source.name + " (копия)";
    let counter = 2;
    while (strategyDraft.some((item) => item.name === name)) {
      name = source.name + " (копия " + counter + ")";
      counter += 1;
    }
    strategyDraft.splice(index + 1, 0, {
      name,
      lines: source.lines.slice(),
    });
    strategyEditIndex = index + 1;
    strategyView = "edit";
    markStrategyDirty();
    renderStrategy();
  }

  async function deleteStrategy(index) {
    if (strategyDraft.length <= 1) {
      showToast("Нужна хотя бы одна стратегия", "err");
      return;
    }
    const item = strategyDraft[index];
    if (
      !(await confirmDialog(
        "Удалить стратегию «" + (item.name || "без имени") + "»?",
        { danger: true }
      ))
    ) {
      return;
    }
    strategyDraft.splice(index, 1);
    markStrategyDirty();
    renderStrategyList();
  }

  function createStrategy() {
    strategyDraft.push({
      name: "Новая стратегия",
      lines: [
        "--filter-tcp=443",
        "--out-range=-d8",
        "--lua-desync=fake:blob=tls_google:repeats=6",
        "--lua-desync=multidisorder:pos=1,host+2,sld+2,sld+5,sniext+1,sniext+2,endhost-2:seqovl=1",
      ],
    });
    strategyEditIndex = strategyDraft.length - 1;
    strategyView = "edit";
    markStrategyDirty();
    renderStrategy();
  }

  function strategyLinesWithoutName(lines) {
    return lines.filter((line) => !line.trim().startsWith("--name="));
  }

  function getStrategyEditValue() {
    const nameInput = document.getElementById("strategy-name");
    const textarea = document.getElementById("strategy-lines");
    return {
      name: nameInput ? nameInput.value.trim() : "",
      lines: (textarea ? textarea.value : "")
        .split("\n")
        .map((line) => line.trimEnd())
        .filter((line) => line.trim() && !line.trim().startsWith("--name=")),
    };
  }

  function validateStrategyEdit(name, lines) {
    if (!name) return "Укажите имя стратегии";
    if (!lines.length) return "Стратегия пуста";
    for (const line of lines) {
      const value = line.trim();
      if (value.startsWith("--new")) {
        return "Внутри стратегии не должно быть --new: блоки разделяются автоматически";
      }
      if (!value.startsWith("--")) {
        return "Строка должна начинаться с --: " + value.slice(0, 100);
      }
      if (value.includes("$(") || value.includes("`")) {
        return "Подстановка команд ($(...) или обратные кавычки) недопустима";
      }
    }
    return null;
  }

  function setStrategyCheckStatus(text) {
    const element = $("strategy-check-status");
    if (element) element.textContent = text;
  }

  function applyStrategyEdit() {
    const { name, lines } = getStrategyEditValue();
    const error = validateStrategyEdit(name, lines);
    if (error) {
      setStrategyCheckStatus(error);
      return;
    }
    const item = strategyDraft[strategyEditIndex];
    if (!item) return;
    item.name = name;
    item.lines = lines;
    strategyView = "list";
    markStrategyDirty();
    renderStrategy();
  }

  async function checkStrategyEdit() {
    const { name, lines } = getStrategyEditValue();
    const error = validateStrategyEdit(name, lines);
    if (error) {
      setStrategyCheckStatus(error);
      return;
    }
    const candidate = strategyDraft.map((item, index) =>
      index === strategyEditIndex
        ? { name, lines }
        : { name: item.name, lines: item.lines }
    );
    setStrategyCheckStatus("проверка…");
    try {
      const data = await api("/api/strategies/validate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          global_lines: strategyGlobals,
          strategies: candidate,
        }),
      });
      setStrategyCheckStatus(
        data.skipped
          ? "dry-run недоступен в этом режиме"
          : "проверено: nfqws2 --dry-run OK"
      );
    } catch (checkError) {
      setStrategyCheckStatus("ошибка: " + checkError.message);
    }
  }

  function renderStrategyEdit() {
    const body = $("strategy-body");
    body.innerHTML = "";
    const item = strategyDraft[strategyEditIndex];
    if (!item) {
      strategyView = "list";
      renderStrategy();
      return;
    }

    const wrap = document.createElement("div");
    wrap.className = "strategy-edit";

    const back = document.createElement("button");
    back.className = "btn small";
    back.textContent = "← К списку";
    back.addEventListener("click", async () => {
      if (
        strategyEditFormChanged() &&
        !(await confirmDialog("Отменить несохранённые изменения стратегии?", {
          title: "Несохранённые изменения",
          danger: true,
        }))
      ) {
        return;
      }
      strategyView = "list";
      renderStrategy();
    });

    const nameLabel = document.createElement("label");
    nameLabel.textContent = "Имя стратегии";
    nameLabel.htmlFor = "strategy-name";

    const nameInput = document.createElement("input");
    nameInput.type = "text";
    nameInput.id = "strategy-name";
    nameInput.value = item.name;
    nameInput.placeholder = "Например: YouTube · видео";

    const linesLabel = document.createElement("label");
    linesLabel.textContent = "Опции стратегии (без --name=)";
    linesLabel.htmlFor = "strategy-lines";

    const textarea = document.createElement("textarea");
    textarea.id = "strategy-lines";
    textarea.spellcheck = false;
    textarea.value = strategyLinesWithoutName(item.lines).join("\n");

    const hint = document.createElement("div");
    hint.className = "param-hint";
    hint.textContent =
      "Одна опция на строку. Блоки разделяются автоматически через --new. " +
      "Имя добавляется в --name= при сохранении.";

    const checkStatus = document.createElement("div");
    checkStatus.className = "param-hint strategy-check";
    checkStatus.id = "strategy-check-status";

    const actions = document.createElement("div");
    actions.className = "row";
    const checkButton = document.createElement("button");
    checkButton.className = "btn small";
    checkButton.textContent = "Проверить";
    checkButton.addEventListener("click", checkStrategyEdit);
    const doneButton = document.createElement("button");
    doneButton.className = "btn small start";
    doneButton.textContent = "Готово";
    doneButton.addEventListener("click", applyStrategyEdit);
    actions.append(checkButton, doneButton);

    wrap.append(
      back,
      nameLabel,
      nameInput,
      linesLabel,
      textarea,
      hint,
      checkStatus,
      actions
    );
    body.append(wrap);
  }

  function renderStrategyImport() {
    const body = $("strategy-body");
    body.innerHTML = "";
    const preview = strategyImportPreview;
    if (!preview) {
      strategyView = "list";
      renderStrategy();
      return;
    }

    const wrap = document.createElement("div");
    wrap.className = "strategy-preview";

    const title = document.createElement("div");
    title.className = "strategy-name";
    title.textContent = "Пресет: " + preview.filename;
    const info = document.createElement("div");
    info.className = "param-hint";
    info.textContent =
      preview.strategies.length +
      " стратегий · TCP: " +
      (preview.ports.tcp || "—") +
      " · UDP: " +
      (preview.ports.udp || "—");

    const names = document.createElement("ul");
    preview.strategies.forEach((item, index) => {
      const li = document.createElement("li");
      li.textContent = index + 1 + ". " + item.name;
      names.append(li);
    });

    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.className = "param-hint";
    summary.textContent = "Отчёт конвертера";
    const report = document.createElement("pre");
    report.textContent = preview.report || "(пусто)";
    details.append(summary, report);

    const note = document.createElement("div");
    note.className = "param-hint";
    note.textContent =
      "Будут заменены все текущие стратегии. Глобальные --lua-init/--blob " +
      "возьмутся из пресета, порты объединятся с текущими.";

    const actions = document.createElement("div");
    actions.className = "row";
    const cancel = document.createElement("button");
    cancel.className = "btn small";
    cancel.textContent = "← К списку";
    cancel.addEventListener("click", () => {
      strategyImportPreview = null;
      strategyView = "list";
      renderStrategy();
    });
    const apply = document.createElement("button");
    apply.className = "btn small apply";
    apply.textContent = "Заменить все стратегии";
    apply.addEventListener("click", () => {
      strategyGlobals = preview.global_lines.slice();
      strategyDraft = preview.strategies.map((item) => ({
        name: item.name,
        lines: item.lines.slice(),
      }));
      strategyPorts = preview.ports || null;
      strategyImportPreview = null;
      strategyView = "list";
      markStrategyDirty();
      renderStrategy();
      setStrategyStatus("пресет загружен — проверьте и нажмите «Применить»");
    });
    actions.append(cancel, apply);

    wrap.append(title, info, names, note, details, actions);
    body.append(wrap);
  }

  function renderStrategy() {
    $("strategy-toolbar").style.display =
      strategyView === "edit" ? "none" : "";
    if (strategyView === "edit") renderStrategyEdit();
    else if (strategyView === "import") renderStrategyImport();
    else renderStrategyList();
    updateStrategyFooter();
  }

  async function loadStrategies() {
    strategyBusy = true;
    $("strategy-body").textContent = "загрузка…";
    $("strategy-toolbar-status").textContent = "";
    try {
      const data = await api("/api/strategies");
      strategyData = data;
      strategyGlobals = data.global_lines.slice();
      strategyDraft = data.strategies.map((item) => ({
        name: item.name,
        lines: item.lines.slice(),
      }));
      strategyPorts = null;
      strategyBaseline = strategySnapshot();
      strategyView = "list";
      strategyEditIndex = -1;
      strategyImportPreview = null;
      strategyFilter = "";
      $("strategy-search").value = "";
      renderStrategy();
      setStrategyStatus("изменений нет");
    } catch (error) {
      $("strategy-body").textContent = "ошибка: " + error.message;
    } finally {
      strategyBusy = false;
      updateStrategyFooter();
    }
  }

  async function openStrategyModal() {
    if (!(await canSwitchInlineView("strategy-view"))) return;
    showInlineView("strategy-view");
    $("strategy-body").textContent = "загрузка…";
    await loadStrategies();
  }

  function strategyEditFormChanged() {
    if (strategyView !== "edit") return false;
    const item = strategyDraft[strategyEditIndex];
    if (!item) return false;
    const { name, lines } = getStrategyEditValue();
    const baseLines = strategyLinesWithoutName(item.lines);
    return (
      name !== item.name || JSON.stringify(lines) !== JSON.stringify(baseLines)
    );
  }

  async function closeStrategyModal() {
    if (
      (strategyDirty() || strategyEditFormChanged()) &&
      !(await confirmDialog("Закрыть без сохранения изменений?", {
        title: "Несохранённые изменения",
        danger: true,
      }))
    ) {
      return;
    }
    $("strategy-view").classList.add("hidden");
  }

  async function reloadStrategies() {
    if (
      (strategyDirty() || strategyEditFormChanged()) &&
      !(await confirmDialog("Отменить несохранённые изменения?", {
        title: "Несохранённые изменения",
        danger: true,
      }))
    ) {
      return;
    }
    await loadStrategies();
  }

  async function saveStrategies(restart) {
    if (strategyBusy || !strategyDirty() || !strategyDraft.length || (restart && busy)) return;
    if (
      restart &&
      !(await confirmDialog(
        "Применить стратегии и перезапустить zapret2?",
        { okLabel: "Применить" }
      ))
    ) {
      return;
    }
    if (strategyBusy || (restart && busy)) return;

    strategyBusy = true;
    if (restart) {
      refreshSeq++;
      busy = true;
      applyButtons(lastState);
    }
    updateStrategyFooter();
    setStrategyStatus(
      restart ? "проверка и применение…" : "проверка и сохранение…"
    );
    try {
      const payload = {
        global_lines: strategyGlobals,
        strategies: strategyDraft.map((item) => ({
          name: item.name,
          lines: item.lines,
        })),
        validate: true,
        restart,
      };
      if (strategyPorts) {
        payload.ports = strategyPorts;
        payload.merge_ports = true;
      }
      const data = await api("/api/strategies", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      strategyData = {
        ...strategyData,
        path: data.path,
        validation_available: data.validation
          ? !data.validation.skipped
          : strategyData.validation_available,
      };
      strategyGlobals = data.global_lines.slice();
      strategyDraft = data.strategies.map((item) => ({
        name: item.name,
        lines: item.lines.slice(),
      }));
      strategyPorts = null;
      strategyBaseline = strategySnapshot();
      strategyView = "list";
      if (data.status) renderStatus(data.status);
      renderStrategy();
      const suffix =
        data.validation && data.validation.skipped
          ? " (dry-run недоступен)"
          : "";
      if (data.changed === false) {
        setStrategyStatus("изменений в конфиге нет (перезапуск не требовался)");
      } else {
        setStrategyStatus((restart ? "применено" : "сохранено") + suffix);
      }
      log("Стратегии сохранены: " + strategyDraft.length + " шт.", "ok");
      if (data.restart_error) {
        setStrategyStatus("сохранено, но перезапуск: " + data.restart_error);
        log("Перезапуск: " + data.restart_error, "err");
      }
      await loadConfig();
      if (schemaData) await loadSchema(true);
    } catch (error) {
      setStrategyStatus("ошибка: " + error.message);
      log("Стратегии: " + error.message, "err");
    } finally {
      strategyBusy = false;
      if (restart) {
        busy = false;
        applyButtons(lastState);
      }
      updateStrategyFooter();
    }
  }

  async function uploadStrategyPreset(file) {
    strategyBusy = true;
    updateStrategyFooter();
    $("strategy-toolbar-status").textContent = "конвертация…";
    try {
      const form = new FormData();
      form.append("file", file);
      const data = await api("/api/presets/convert", {
        method: "POST",
        body: form,
      });
      strategyImportPreview = data;
      strategyView = "import";
      renderStrategy();
      $("strategy-toolbar-status").textContent = "";
    } catch (error) {
      $("strategy-toolbar-status").textContent = "ошибка: " + error.message;
    } finally {
      strategyBusy = false;
      updateStrategyFooter();
      $("strategy-file").value = "";
    }
  }

  $("btn-open-strategies").addEventListener("click", openStrategyModal);
  $("btn-strategy-close").addEventListener("click", closeStrategyModal);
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
    strategyFilter = event.target.value;
    if (strategyView === "list") renderStrategyList();
  });
  $("strategy-view").addEventListener("click", (event) => {
    if (event.target === $("strategy-view")) closeStrategyModal();
  });

  function setupStrategyDrop(element) {
    element.addEventListener("dragover", (event) => {
      event.preventDefault();
      element.classList.add("drag");
    });
    element.addEventListener("dragleave", () => {
      element.classList.remove("drag");
    });
    element.addEventListener("drop", (event) => {
      event.preventDefault();
      element.classList.remove("drag");
      const file = event.dataTransfer && event.dataTransfer.files[0];
      if (file) uploadStrategyPreset(file);
    });
  }
  setupStrategyDrop($("btn-strategy-import"));
  setupStrategyDrop($("strategy-body"));

  // --- пресеты ---------------------------------------------------------

  let presetData = { presets: [], sets: [], active: null, data_root: "" };
  let presetView = "list";
  let presetFilter = "";
  let presetSetFilter = null;
  let presetBusy = false;
  let presetPreview = null;
  let presetEditName = null;
  let presetEditSet = "local";
  let presetEditOriginal = "";

  function setPresetStatus(text) {
    $("preset-status").textContent = text;
  }

  function setPresetToolbarStatus(text) {
    $("preset-toolbar-status").textContent = text;
  }

  function setOfPreset(preset) {
    return preset.set || "local";
  }

  function setTitleOf(setId) {
    const found = (presetData.sets || []).find((item) => item.id === setId);
    if (found) return found.title;
    return setId === "local" ? "Локальные" : setId;
  }

  function updatePresetHeader() {
    const count = presetData.presets.length;
    $("preset-subtitle").textContent =
      (presetData.data_root || "") +
      " · " +
      count +
      " пресетов" +
      (presetData.active ? " · активный: " + presetData.active : "");
    $("preset-count-badge").textContent = count ? "(" + count + ")" : "";
  }

  function renderPresetTabs() {
    const host = $("preset-tabs");
    if (!host) return;
    host.innerHTML = "";
    const sets = (presetData.sets || []);
    if (!sets.length) {
      host.classList.add("hidden");
      return;
    }
    host.classList.remove("hidden");

    const addTab = (id, title, count) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "preset-tab" + (presetSetFilter === id ? " active" : "");
      button.setAttribute("role", "tab");
      button.setAttribute("aria-selected", presetSetFilter === id ? "true" : "false");
      const label = document.createElement("span");
      label.textContent = title;
      const badge = document.createElement("span");
      badge.className = "count";
      badge.textContent = String(count);
      button.append(label, badge);
      button.addEventListener("click", () => {
        presetSetFilter = id;
        presetView = "list";
        presetPreview = null;
        presetEditName = null;
        renderPresetModal();
      });
      host.append(button);
    };

    addTab(null, "Все", presetData.presets.length);
    for (const item of sets) addTab(item.id, item.title, item.count);
  }

  function presetEditDirty() {
    if (presetView !== "edit") return false;
    const textarea = $("preset-content");
    return Boolean(textarea && textarea.value !== presetEditOriginal);
  }

  function renderPresetList() {
    const body = $("preset-body");
    body.innerHTML = "";
    const query = presetFilter.trim().toLowerCase();
    const visible = presetData.presets.filter(
      (preset) =>
        (!presetSetFilter || setOfPreset(preset) === presetSetFilter) &&
        (!query || preset.name.toLowerCase().includes(query))
    );
    if (!visible.length) {
      const empty = document.createElement("div");
      empty.className = "strategy-empty";
      if (presetSetFilter) {
        const title = setTitleOf(presetSetFilter);
        empty.textContent = `В наборе «${title}» пока нет пресетов.`;
        if (presetSetFilter !== "local") {
          const update = document.createElement("button");
          update.className = "btn small apply";
          update.textContent = `⟳ Обновить «${title}»`;
          update.addEventListener("click", openNetDialog);
          empty.append(document.createElement("br"), update);
        } else {
          const hint = document.createElement("div");
          hint.className = "param-hint";
          hint.textContent =
            "Сюда попадают пресеты из ZIP-импорта «Обновление пресетов».";
          empty.append(hint);
        }
      } else {
        empty.textContent = query ? "Ничего не найдено" : "Пресетов пока нет";
      }
      body.append(empty);
      return;
    }

    const list = document.createElement("div");
    list.className = "strategy-list";
    for (const preset of visible) {
      const row = document.createElement("div");
      row.className = "strategy-row";

      const main = document.createElement("div");
      main.className = "strategy-main";
      main.title = "Просмотр и применение";
      const name = document.createElement("div");
      name.className = "strategy-name";
      name.textContent = preset.name;
      const badges = document.createElement("div");
      badges.className = "strategy-badges";
      const add = (text, cls) => {
        const span = document.createElement("span");
        span.className = "pill" + (cls ? " " + cls : "");
        span.textContent = text;
        badges.append(span);
      };
      if (!presetSetFilter) add(setOfPreset(preset), "blue");
      add(preset.strategies + " стратегий");
      if (preset.active) add("активен", "green");
      if (preset.missing.length) add("нет " + preset.missing.length + " файлов", "red");
      else add("ассеты OK", "green");
      if (preset.mtime) add(preset.mtime.replace("T", " "));
      main.append(name, badges);
      main.addEventListener("click", () =>
        previewPreset(preset.name, setOfPreset(preset))
      );

      const actions = document.createElement("div");
      actions.className = "strategy-actions";
      actions.append(
        iconButton("▸", "Просмотр", () =>
          previewPreset(preset.name, setOfPreset(preset))
        ),
        iconButton("✓", "Применить с перезапуском", () =>
          applyPreset(preset.name, true, setOfPreset(preset))
        ),
        iconButton("✎", "Редактировать", () =>
          editPreset(preset.name, setOfPreset(preset))
        ),
        iconButton("⧉", "Копировать", () =>
          copyPreset(preset.name, setOfPreset(preset))
        ),
        iconButton("✕", "Удалить", () =>
          deletePreset(preset.name, setOfPreset(preset))
        )
      );

      row.append(main, actions);
      list.append(row);
    }
    body.append(list);
  }

  function renderPresetPreview() {
    const body = $("preset-body");
    body.innerHTML = "";
    if (!presetPreview) {
      presetView = "list";
      renderPresetModal();
      return;
    }
    const { name, set, data } = presetPreview;

    const wrap = document.createElement("div");
    wrap.className = "strategy-preview";

    const title = document.createElement("div");
    title.className = "strategy-name";
    title.textContent =
      name +
      " · " +
      setTitleOf(set) +
      (data.filename ? " · " + data.filename : "");

    const info = document.createElement("div");
    info.className = "param-hint";
    const dry = data.validation && !data.validation.skipped ? "dry-run OK" : "dry-run н/д";
    const lua =
      data.validation_lua && !data.validation_lua.skipped
        ? "Lua init OK"
        : "Lua init н/д";
    info.textContent =
      data.strategies.length +
      " стратегий · TCP: " +
      (data.ports.tcp || "—") +
      " · UDP: " +
      (data.ports.udp || "—") +
      " · " +
      dry +
      " · " +
      lua;

    const names = document.createElement("ul");
    data.strategies.forEach((item, index) => {
      const li = document.createElement("li");
      li.textContent = index + 1 + ". " + item.name;
      names.append(li);
    });

    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.className = "param-hint";
    summary.textContent = "Отчёт конвертера";
    const report = document.createElement("pre");
    report.textContent = data.report || "(пусто)";
    details.append(summary, report);

    const actions = document.createElement("div");
    actions.className = "row";
    const back = document.createElement("button");
    back.className = "btn small";
    back.textContent = "← К списку";
    back.addEventListener("click", () => {
      presetPreview = null;
      presetView = "list";
      renderPresetModal();
    });
    const applyRestart = document.createElement("button");
    applyRestart.className = "btn small apply";
    applyRestart.textContent = "Применить";
    applyRestart.addEventListener("click", () => applyPreset(name, true, set));
    const applyOnly = document.createElement("button");
    applyOnly.className = "btn small";
    applyOnly.textContent = "Без перезапуска";
    applyOnly.addEventListener("click", () => applyPreset(name, false, set));
    actions.append(back, applyRestart, applyOnly);

    wrap.append(title, info, names, details, actions);
    body.append(wrap);
  }

  function renderPresetEdit() {
    const body = $("preset-body");
    body.innerHTML = "";
    if (!presetEditName) {
      presetView = "list";
      renderPresetModal();
      return;
    }

    const wrap = document.createElement("div");
    wrap.className = "strategy-edit";

    const back = document.createElement("button");
    back.className = "btn small";
    back.textContent = "← К списку";
    back.addEventListener("click", async () => {
      if (
        presetEditDirty() &&
        !(await confirmDialog("Отменить несохранённые изменения?", {
          title: "Несохранённые изменения",
          danger: true,
        }))
      ) {
        return;
      }
      presetView = "list";
      renderPresetModal();
    });

    const label = document.createElement("label");
    label.textContent =
      "Файл пресета " + presetEditSet + "/" + presetEditName + ".txt";
    label.htmlFor = "preset-content";

    const textarea = document.createElement("textarea");
    textarea.id = "preset-content";
    textarea.spellcheck = false;
    textarea.value = presetEditOriginal;

    const hint = document.createElement("div");
    hint.className = "param-hint";
    hint.textContent =
      "Пути к lua/bin/lists уже нормализованы под /var/lib/zapret2. " +
      "После сохранения пресет можно проверить и применить.";

    const actions = document.createElement("div");
    actions.className = "row";
    const save = document.createElement("button");
    save.className = "btn small apply";
    save.textContent = "Сохранить";
    save.addEventListener("click", savePresetEdit);
    actions.append(save);

    wrap.append(back, label, textarea, hint, actions);
    body.append(wrap);
  }

  function renderPresetModal() {
    $("preset-toolbar").style.display =
      presetView === "edit" ? "none" : "";
    const tabs = $("preset-tabs");
    if (tabs) {
      tabs.style.display = presetView === "edit" ? "none" : "";
    }
    if (presetView !== "edit") renderPresetTabs();
    const updateButton = $("btn-net-update");
    if (updateButton) {
      const setTitle =
        presetSetFilter && presetSetFilter !== "local"
          ? setTitleOf(presetSetFilter)
          : "";
      updateButton.textContent = setTitle
        ? "⟳ Обновить «" + setTitle + "»"
        : "⟳ Обновление пресетов";
      updateButton.title = setTitle
        ? "Обновить только набор «" + setTitle + "»"
        : "Импорт пресетов из ZIP или с GitHub";
    }
    if (presetView === "preview") renderPresetPreview();
    else if (presetView === "edit") renderPresetEdit();
    else renderPresetList();
    updatePresetHeader();
  }

  async function loadPresets(nested = false) {
    if (!nested && presetBusy) return;
    if (!nested) presetBusy = true;
    $("preset-body").textContent = "загрузка…";
    setPresetToolbarStatus("");
    try {
      const data = await api("/api/presets");
      presetData = data;
      if (
        presetSetFilter &&
        !(data.sets || []).some((item) => item.id === presetSetFilter)
      ) {
        presetSetFilter = null;
      }
      if (Array.isArray(data.sources) && data.sources.length) {
        renderNetSources();
      }
      presetView = "list";
      presetPreview = null;
      presetEditName = null;
      presetFilter = "";
      $("preset-search").value = "";
      renderPresetModal();
      setPresetStatus("готово");
    } catch (error) {
      $("preset-body").textContent = "ошибка: " + error.message;
      setPresetStatus("ошибка: " + error.message);
    } finally {
      if (!nested) presetBusy = false;
    }
  }

  async function openPresetModal() {
    if (!(await canSwitchInlineView("preset-view"))) return;
    showInlineView("preset-view");
    $("preset-body").textContent = "загрузка…";
    await loadPresets();
  }

  async function closePresetModal() {
    if (
      presetEditDirty() &&
      !(await confirmDialog("Закрыть без сохранения изменений?", {
        title: "Несохранённые изменения",
        danger: true,
      }))
    ) {
      return;
    }
    $("preset-view").classList.add("hidden");
  }

  async function previewPreset(name, set = "local") {
    if (presetBusy) return;
    presetBusy = true;
    setPresetStatus("конвертация и проверка…");
    try {
      const data = await api("/api/presets/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, set }),
      });
      presetPreview = { name, set, data };
      presetView = "preview";
      renderPresetModal();
      setPresetStatus("проверено");
    } catch (error) {
      setPresetStatus("ошибка: " + error.message);
    } finally {
      presetBusy = false;
    }
  }

  async function applyPreset(name, restart, set = "local") {
    if (presetBusy || (restart && busy)) return;
    if (
      restart &&
      !(await confirmDialog(
        "Применить пресет «" + name + "» и перезапустить zapret2?",
        { okLabel: "Применить" }
      ))
    ) {
      return;
    }
    if (presetBusy || (restart && busy)) return;
    presetBusy = true;
    if (restart) {
      refreshSeq++;
      busy = true;
      applyButtons(lastState);
    }
    setPresetStatus("применение…");
    try {
      const data = await api("/api/presets/apply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, set, restart }),
      });
      if (data.status) renderStatus(data.status);
      log(
        "Пресет «" + name + "» " + (restart ? "применён" : "сохранён"),
        "ok"
      );
      await loadPresets(true);
      if (configLoaded) await loadConfig();
      if (schemaData) await loadSchema(true);
      setPresetStatus(
        data.restart_error
          ? "сохранено, но перезапуск: " + data.restart_error
          : data.changed === false
            ? "изменений в конфиге нет (перезапуск не требовался)"
            : restart
              ? "применено"
              : "сохранено без перезапуска"
      );
    } catch (error) {
      setPresetStatus("ошибка: " + error.message);
      log("Пресет: " + error.message, "err");
    } finally {
      presetBusy = false;
      if (restart) {
        busy = false;
        applyButtons(lastState);
      }
    }
  }

  async function editPreset(name, set = "local") {
    if (presetBusy) return;
    presetBusy = true;
    setPresetStatus("загрузка…");
    try {
      const data = await api(
        "/api/presets/" + encodeURIComponent(name) + "?set=" + encodeURIComponent(set)
      );
      presetEditName = name;
      presetEditSet = set;
      presetEditOriginal = data.content;
      presetView = "edit";
      renderPresetModal();
      setPresetStatus(
        data.missing.length
          ? "не хватает файлов: " + data.missing.slice(0, 3).join(", ")
          : ""
      );
    } catch (error) {
      setPresetStatus("ошибка: " + error.message);
    } finally {
      presetBusy = false;
    }
  }

  async function savePresetEdit() {
    if (!presetEditName || presetBusy) return;
    const content = $("preset-content").value;
    if (!content.trim()) {
      setPresetStatus("Пресет пуст");
      return;
    }
    presetBusy = true;
    setPresetStatus("сохранение…");
    try {
      const data = await api(
        "/api/presets/" +
          encodeURIComponent(presetEditName) +
          "?set=" +
          encodeURIComponent(presetEditSet),
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ content }),
        }
      );
      presetEditOriginal = data.content;
      const note = data.missing.length
        ? "сохранено, не хватает: " + data.missing.slice(0, 3).join(", ")
        : "сохранено";
      await loadPresets(true);
      setPresetStatus(note);
    } catch (error) {
      setPresetStatus("ошибка: " + error.message);
    } finally {
      presetBusy = false;
    }
  }

  async function copyPreset(name, set = "local") {
    const newName = await promptDialog("Новое имя пресета", {
      title: "Копия пресета",
      defaultValue: name + " (копия)",
      okLabel: "Копировать",
    });
    if (!newName) return;
    if (presetBusy) return;
    presetBusy = true;
    try {
      await api("/api/presets/copy", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, set, new_name: newName }),
      });
      await loadPresets(true);
      setPresetStatus("скопировано: " + newName);
    } catch (error) {
      setPresetStatus("ошибка: " + error.message);
    } finally {
      presetBusy = false;
    }
  }

  async function deletePreset(name, set = "local") {
    if (presetBusy) return;
    if (
      !(await confirmDialog("Удалить пресет «" + name + "»?", { danger: true }))
    ) {
      return;
    }
    if (presetBusy) return;
    presetBusy = true;
    try {
      await api(
        "/api/presets/" + encodeURIComponent(name) + "?set=" + encodeURIComponent(set),
        {
          method: "DELETE",
        }
      );
      await loadPresets(true);
      setPresetStatus("в корзину: " + name);
    } catch (error) {
      setPresetStatus("ошибка: " + error.message);
    } finally {
      presetBusy = false;
    }
  }

  function applyPresetImportResult(data, label) {
    const updatedCount = data.imported.filter((item) => !item.unchanged).length;
    const unchangedCount = data.imported.length - updatedCount;
    const importedLabel = unchangedCount
      ? `${updatedCount} (без изменений: ${unchangedCount})`
      : String(data.imported.length);
    const summary =
      "импортировано " +
      importedLabel +
      ", пропущено " +
      data.skipped.length +
      ", ошибок " +
      data.errors.length +
      ", ассетов: " +
      (data.assets_used ?? data.assets_copied) +
      " (записано " +
      data.assets_copied +
      ")";
    setPresetToolbarStatus(summary);
    showToast(label + ": " + summary, data.errors.length ? "pending" : "ok");
    if (data.errors.length) {
      const first = data.errors
        .slice(0, 3)
        .map((item) => item.preset + ": " + item.error)
        .join(" | ");
      setPresetStatus(
        "ошибок: " + data.errors.length + " — подробности в журнале"
      );
      log(label + ": " + first, "err");
    } else {
      log(label + ": " + summary, "ok");
    }
  }

  // --- обновление пресетов из сети -----------------------------------

  let netRunning = false;
  const netSelected = new Set();

  function resetNetProgress() {
    $("progress-bar").style.width = "0%";
    $("progress-bar").classList.remove("indeterminate");
    $("progress-track").setAttribute("aria-valuenow", "0");
    $("progress-meta").textContent = "готово к работе";
    $("progress-steps").innerHTML = "";
  }

  function setProgress(percent, label) {
    const bar = $("progress-bar");
    const track = $("progress-track");
    if (percent === null || percent === undefined) {
      bar.classList.add("indeterminate");
      bar.style.width = "35%";
      track.removeAttribute("aria-valuenow");
    } else {
      const value = Math.max(0, Math.min(100, Math.round(percent)));
      bar.classList.remove("indeterminate");
      bar.style.width = value + "%";
      track.setAttribute("aria-valuenow", String(value));
    }
    if (label) $("progress-meta").textContent = label;
  }

  function progressLog(message, kind = "info") {
    const box = $("progress-steps");
    const empty = box.querySelector(".empty");
    if (empty) empty.remove();
    const line = document.createElement("div");
    line.className = "step " + kind;
    const time = document.createElement("span");
    time.className = "t";
    time.textContent = new Date().toLocaleTimeString("ru-RU");
    const msg = document.createElement("span");
    msg.className = "m";
    msg.textContent = message;
    line.append(time, msg);
    box.append(line);
    box.scrollTop = box.scrollHeight;
  }

  function setNetRunning(value) {
    netRunning = value;
    $("progress-close").disabled = value;
    $("net-zip-import").disabled = value;
    $("net-github-import").disabled = value;
    $("net-overwrite").disabled = value;
    document
      .querySelectorAll("#net-sources input[type=checkbox]")
      .forEach((box) => {
        box.disabled = value;
      });
  }

  function updateNetOverwriteHint() {
    const box = $("net-overwrite");
    const hint = $("net-overwrite-hint");
    if (!box || !hint) return;
    const enabled = box.checked;
    hint.classList.toggle("on", enabled);
    hint.textContent = enabled
      ? "обновляются только более новые версии внутри каждого набора"
      : "существующие пресеты в наборе пропускаются, добавляются только новые";
  }

  function renderNetSources() {
    const host = $("net-sources");
    if (!host) return;
    const sources = presetData.sources || [];
    host.innerHTML = "";
    if (!sources.length) {
      host.textContent = "источники не загружены";
      return;
    }
    for (const source of sources) {
      const label = document.createElement("label");
      label.className = "check net-source";
      label.title = source.description || source.repo;
      const box = document.createElement("input");
      box.type = "checkbox";
      box.value = source.id;
      box.checked = netSelected.has(source.id);
      box.addEventListener("change", () => {
        if (box.checked) netSelected.add(source.id);
        else netSelected.delete(source.id);
      });
      const text = document.createElement("span");
      text.textContent = source.name;
      label.append(box, text);
      host.append(label);
    }
  }

  function openNetDialog() {
    if (presetSetFilter && presetSetFilter !== "local") {
      netSelected.clear();
      netSelected.add(presetSetFilter);
    }
    renderNetSources();
    setNetRunning(false);
    updateNetOverwriteHint();
    $("net-update-overlay").classList.remove("hidden");
    $("net-zip-import").focus();
  }

  function closeNetDialog() {
    if (netRunning) return;
    $("net-update-overlay").classList.add("hidden");
  }

  async function streamPresetTask(path, body, onProgress) {
    const headers = {};
    if (authOverride) headers.Authorization = authOverride;
    const isForm = body instanceof FormData;
    if (!isForm) headers["Content-Type"] = "application/json";
    const response = await fetch(path, {
      method: "POST",
      cache: "no-store",
      headers,
      body: isForm ? body : JSON.stringify(body),
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail || "HTTP " + response.status);
    }
    if (!response.body) throw new Error("Потоковый ответ недоступен");

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let result = null;
    let failure = null;

    const handleLine = (line) => {
      const text = line.trim();
      if (!text) return;
      const event = JSON.parse(text);
      if (event.type === "progress") onProgress(event);
      else if (event.type === "result") result = event.data;
      else if (event.type === "error") failure = event.message;
    };

    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let index;
      while ((index = buffer.indexOf("\n")) >= 0) {
        handleLine(buffer.slice(0, index));
        buffer = buffer.slice(index + 1);
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) handleLine(buffer);
    if (failure) throw new Error(failure);
    if (!result) throw new Error("Задача завершилась без результата");
    return result;
  }

  async function importNetZip(file) {
    if (netRunning) return;
    const overwrite = $("net-overwrite").checked;
    const modeNote = overwrite
      ? "Изменённые пресеты будут обновлены."
      : "Существующие пресеты будут пропущены.";
    if (
      !(await confirmDialog(
        `Импортировать ZIP «${file.name}»?\n\n` +
          "Нужны папки presets/, lua/, bin/, lists/.\n" +
          modeNote,
        { title: "Импорт ZIP", okLabel: "Импортировать" }
      ))
    ) {
      $("net-zip-file").value = "";
      return;
    }

    resetNetProgress();
    setNetRunning(true);
    setProgress(undefined, `ZIP: ${file.name}`);
    progressLog(`ZIP: импорт ${file.name}…`, "run");
    try {
      const form = new FormData();
      form.append("file", file);
      form.append("overwrite", overwrite ? "true" : "false");
      form.append("set", "local");
      const data = await streamPresetTask(
        "/api/presets/import/stream",
        form,
        (event) => {
          if (event.stage === "import") {
            if (typeof event.fraction === "number") {
              setProgress(
                event.fraction * 100,
                `ZIP: ${event.message || "импорт…"}`
              );
            }
            return;
          }
          if (event.message) {
            progressLog(
              `ZIP: ${event.message}`,
              event.stage === "done"
                ? "ok"
                : event.stage === "error"
                  ? "err"
                  : event.stage === "skipped"
                    ? "pending"
                    : "ok"
            );
          }
          if (typeof event.fraction === "number") {
            setProgress(
              event.fraction * 100,
              `ZIP: ${event.message || "импорт…"}`
            );
          }
        }
      );
      await loadPresets(true);
      presetSetFilter = "local";
      renderPresetModal();
      applyPresetImportResult(data, `Импорт ZIP (${file.name})`);
      setProgress(100, "импорт завершён");
    } catch (error) {
      setPresetToolbarStatus("ошибка: " + error.message);
      progressLog(`ZIP: ошибка — ${error.message}`, "err");
      showToast("Ошибка импорта ZIP: " + error.message, "err");
    } finally {
      setNetRunning(false);
      $("net-zip-file").value = "";
    }
  }

  async function importNetGithub() {
    if (netRunning) return;
    const sources = (presetData.sources || []).filter((source) =>
      netSelected.has(source.id)
    );
    if (!sources.length) {
      showToast("Выберите хотя бы один источник", "err");
      return;
    }
    const overwrite = $("net-overwrite").checked;
    const modeNote = overwrite
      ? "Изменённые пресеты будут обновлены, неизменённые пропущены."
      : "Существующие пресеты будут пропущены, добавятся только новые.";
    if (
      !(await confirmDialog(
        `Импортировать пресеты из выбранных источников (${sources.length})?\n\n` +
          sources.map((source) => "• " + source.repo).join("\n") +
          "\n\n" +
          modeNote,
        { title: "Импорт с GitHub", okLabel: "Импортировать" }
      ))
    ) {
      return;
    }

    resetNetProgress();
    setNetRunning(true);
    progressLog(`Источников выбрано: ${sources.length}`);
    let updated = 0;
    let unchanged = 0;
    let skipped = 0;
    let errors = 0;
    try {
      for (let index = 0; index < sources.length; index += 1) {
        const source = sources[index];
        const prefix = `${index + 1}/${sources.length}`;
        progressLog(`${prefix} ${source.repo}`, "run");
        setProgress(
          (index / sources.length) * 100,
          `импорт ${prefix}: ${source.repo}`
        );
        try {
          const data = await streamPresetTask(
            "/api/presets/sync/stream",
            {
              source: source.id,
              overwrite,
            },
            (event) => {
              if (event.stage === "import") {
                if (typeof event.fraction === "number") {
                  setProgress(
                    ((index + event.fraction) / sources.length) * 100,
                    `${source.repo}: ${event.message || "импорт…"}`
                  );
                }
                return;
              }
              if (event.message) {
                progressLog(
                  `${prefix} ${event.message}`,
                  event.stage === "done"
                    ? "ok"
                    : event.stage === "error"
                      ? "err"
                      : event.stage === "skipped"
                        ? "pending"
                        : "ok"
                );
              }
              if (typeof event.fraction === "number") {
                setProgress(
                  ((index + event.fraction) / sources.length) * 100,
                  `${source.repo}: ${event.message || "импорт…"}`
                );
              }
            }
          );
          updated += data.updated;
          unchanged += data.unchanged;
          skipped += data.skipped.length;
          errors += data.errors.length;
        } catch (error) {
          errors += 1;
          progressLog(
            `${prefix} ${source.repo}: ошибка — ${error.message}`,
            "err"
          );
        }
      }
      await loadPresets(true);
      if (sources.length === 1) {
        presetSetFilter = sources[0].id;
        renderPresetModal();
      }
      setProgress(100, "импорт завершён");
      progressLog(
        `Итог: обновлено ${updated}, без изменений ${unchanged}, пропущено ${skipped}, ошибок ${errors}`,
        errors ? "pending" : "ok"
      );
      showToast(
        `Обновление: обновлено ${updated}, без изменений ${unchanged}, ошибок ${errors}`,
        errors ? "pending" : "ok"
      );
      setPresetToolbarStatus(
        `обновление: обновлено ${updated}, без изменений ${unchanged}, ` +
          `пропущено ${skipped}, ошибок ${errors}`
      );
    } finally {
      setNetRunning(false);
    }
  }

  $("btn-open-presets").addEventListener("click", openPresetModal);
  $("btn-preset-close").addEventListener("click", closePresetModal);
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
    presetFilter = event.target.value;
    if (presetView === "list") renderPresetList();
  });
  $("preset-view").addEventListener("click", (event) => {
    if (event.target === $("preset-view")) closePresetModal();
  });

  // --- списки ----------------------------------------------------------

  let listData = { lists: [], data_root: "" };
  let listView = "list";
  let listFilter = "";
  let listBusy = false;
  let listEditName = null;
  let listEditOriginal = "";
  let listEditMeta = null;
  let listValidation = null;

  function setListStatus(text) {
    $("list-status").textContent = text;
  }

  function setListToolbarStatus(text) {
    $("list-toolbar-status").textContent = text;
  }

  function formatListSize(bytes) {
    if (bytes < 1024) return bytes + " Б";
    if (bytes < 1048576) return (bytes / 1024).toFixed(1) + " КБ";
    return (bytes / 1048576).toFixed(1) + " МБ";
  }

  function listTypeLabel(type) {
    return (
      {
        hostlist: "домены",
        ipset: "IP/CIDR",
        mixed: "смешанный",
        empty: "пустой",
      }[type] || type || "—"
    );
  }

  function updateListHeader() {
    const count = listData.lists.length;
    $("list-subtitle").textContent =
      (listData.data_root || "") + " · " + count + " списков";
    $("list-count-badge").textContent = count ? "(" + count + ")" : "";
  }

  function listEditDirty() {
    if (listView !== "edit") return false;
    const textarea = $("list-content");
    return Boolean(textarea && textarea.value !== listEditOriginal);
  }

  function renderListValidation(validation) {
    const box = $("list-validation");
    if (!box || !validation) return;
    const counts = validation.counts || {};
    const summary =
      "строк " +
      (counts.lines || 0) +
      ", доменов " +
      (counts.domains || 0) +
      ", IP/CIDR " +
      (counts.ips || 0) +
      ", комментариев " +
      (counts.comments || 0);
    if (validation.ok) {
      box.className = "param-hint";
      box.textContent = "проверено: " + summary;
    } else {
      box.className = "param-hint strategy-check";
      const errors = validation.errors
        .slice(0, 20)
        .map(
          (item) =>
            "строка " + item.line + ": " + item.reason + " — " + item.text
        )
        .join("\n");
      box.textContent =
        "ошибки: " + validation.error_count + "\n" + errors;
    }
    const forceLabel = $("list-force-label");
    if (forceLabel) {
      forceLabel.style.display =
        validation.ok ? "none" : "inline-flex";
    }
  }

  function renderListList() {
    const body = $("list-body");
    body.innerHTML = "";
    const query = listFilter.trim().toLowerCase();
    const visible = listData.lists.filter(
      (item) => !query || item.name.toLowerCase().includes(query)
    );
    if (!visible.length) {
      const empty = document.createElement("div");
      empty.className = "strategy-empty";
      empty.textContent = "Ничего не найдено";
      body.append(empty);
      return;
    }

    const list = document.createElement("div");
    list.className = "strategy-list";
    for (const item of visible) {
      const row = document.createElement("div");
      row.className = "strategy-row";

      const main = document.createElement("div");
      main.className = "strategy-main";
      main.title = "Редактировать список";
      const name = document.createElement("div");
      name.className = "strategy-name";
      name.textContent = item.name;
      const badges = document.createElement("div");
      badges.className = "strategy-badges";
      const add = (text, cls) => {
        const span = document.createElement("span");
        span.className = "pill" + (cls ? " " + cls : "");
        span.textContent = text;
        badges.append(span);
      };
      add(listTypeLabel(item.type), "green");
      add(item.lines + " строк");
      add(formatListSize(item.size));
      if (item.mtime) add(item.mtime.replace("T", " "));
      main.append(name, badges);
      main.addEventListener("click", () => openListEdit(item.name));

      const actions = document.createElement("div");
      actions.className = "strategy-actions";
      actions.append(
        iconButton("✎", "Редактировать", () => openListEdit(item.name)),
        iconButton("⧉", "Копировать", () => copyList(item.name)),
        iconButton("✕", "Удалить", () => deleteList(item.name))
      );

      row.append(main, actions);
      list.append(row);
    }
    body.append(list);
  }

  function renderListEdit() {
    const body = $("list-body");
    body.innerHTML = "";
    if (!listEditName) {
      listView = "list";
      renderListModal();
      return;
    }

    const wrap = document.createElement("div");
    wrap.className = "strategy-edit";

    const back = document.createElement("button");
    back.className = "btn small";
    back.textContent = "← К списку";
    back.addEventListener("click", async () => {
      if (
        listEditDirty() &&
        !(await confirmDialog("Отменить несохранённые изменения?", {
          title: "Несохранённые изменения",
          danger: true,
        }))
      ) {
        return;
      }
      listView = "list";
      renderListModal();
    });

    const title = document.createElement("div");
    title.className = "strategy-name";
    title.textContent = listEditName;

    const meta = document.createElement("div");
    meta.className = "param-hint";
    meta.id = "list-edit-meta";
    if (listEditMeta) {
      meta.textContent =
        "тип: " +
        listTypeLabel(listEditMeta.type) +
        " · " +
        listEditMeta.lines +
        " строк · " +
        formatListSize(listEditMeta.size) +
        " · изменён " +
        String(listEditMeta.mtime || "").replace("T", " ");
    }

    const textarea = document.createElement("textarea");
    textarea.id = "list-content";
    textarea.className = "param-textarea";
    textarea.spellcheck = false;
    textarea.style.height = "420px";
    textarea.value = listEditOriginal;

    const hint = document.createElement("div");
    hint.className = "param-hint";
    hint.textContent =
      "Одна запись на строку: домен, IP или CIDR. Строки, начинающиеся с # или ;, — комментарии.";

    const validation = document.createElement("div");
    validation.className = "param-hint strategy-check";
    validation.id = "list-validation";

    const forceLabel = document.createElement("label");
    forceLabel.className = "check";
    forceLabel.id = "list-force-label";
    forceLabel.style.display = "none";
    const force = document.createElement("input");
    force.type = "checkbox";
    force.id = "list-force";
    forceLabel.append(force, document.createTextNode(" сохранить несмотря на ошибки"));

    const actions = document.createElement("div");
    actions.className = "row";
    const check = document.createElement("button");
    check.className = "btn small";
    check.textContent = "Проверить";
    check.addEventListener("click", validateListEdit);
    const save = document.createElement("button");
    save.className = "btn small";
    save.textContent = "Сохранить";
    save.addEventListener("click", () => saveListEdit(false));
    const apply = document.createElement("button");
    apply.className = "btn small apply";
    apply.textContent = "Применить";
    apply.title = "Сохранить список и перезапустить zapret2";
    apply.addEventListener("click", () => saveListEdit(true));
    actions.append(check, save, apply);

    wrap.append(
      back,
      title,
      meta,
      textarea,
      hint,
      validation,
      forceLabel,
      actions
    );
    body.append(wrap);
    renderListValidation(listValidation);
  }

  function renderListModal() {
    $("list-toolbar").style.display = listView === "edit" ? "none" : "";
    if (listView === "edit") renderListEdit();
    else renderListList();
    updateListHeader();
  }

  async function loadLists(nested = false) {
    if (!nested && listBusy) return;
    if (!nested) listBusy = true;
    $("list-body").textContent = "загрузка…";
    setListToolbarStatus("");
    try {
      const data = await api("/api/lists");
      listData = data;
      listView = "list";
      listEditName = null;
      listFilter = "";
      $("list-search").value = "";
      renderListModal();
      setListStatus("готово");
    } catch (error) {
      $("list-body").textContent = "ошибка: " + error.message;
      setListStatus("ошибка: " + error.message);
    } finally {
      if (!nested) listBusy = false;
    }
  }

  async function openListModal() {
    if (!(await canSwitchInlineView("list-view"))) return;
    showInlineView("list-view");
    $("list-body").textContent = "загрузка…";
    await loadLists();
  }

  async function closeListModal() {
    if (
      listEditDirty() &&
      !(await confirmDialog("Закрыть без сохранения изменений?", {
        title: "Несохранённые изменения",
        danger: true,
      }))
    ) {
      return;
    }
    $("list-view").classList.add("hidden");
  }

  async function openListEdit(name, nested = false) {
    if (!nested && listBusy) return;
    if (!nested) listBusy = true;
    setListStatus("загрузка…");
    try {
      const data = await api("/api/lists/" + encodeURIComponent(name));
      listEditName = data.name;
      listEditOriginal = data.content;
      listEditMeta = data;
      listValidation = data.validation;
      listView = "edit";
      renderListModal();
      setListStatus("готово");
    } catch (error) {
      setListStatus("ошибка: " + error.message);
    } finally {
      if (!nested) listBusy = false;
    }
  }

  async function validateListEdit(preserveStatus = false) {
    const textarea = $("list-content");
    if (!textarea) return;
    if (!preserveStatus) setListStatus("проверка…");
    try {
      const validation = await api("/api/lists/validate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content: textarea.value }),
      });
      listValidation = validation;
      renderListValidation(validation);
      if (!preserveStatus) {
        setListStatus(
          validation.ok
            ? "проверено"
            : "ошибки: " + validation.error_count
        );
      }
    } catch (error) {
      if (!preserveStatus) setListStatus("ошибка: " + error.message);
    }
  }

  async function saveListEdit(restart) {
    if (listBusy || !listEditName || (restart && busy)) return;
    if (
      restart &&
      !(await confirmDialog("Сохранить список и перезапустить zapret2?", {
        okLabel: "Применить",
      }))
    ) {
      return;
    }
    if (listBusy || !listEditName || (restart && busy)) return;
    const textarea = $("list-content");
    if (!textarea) return;
    const savedName = listEditName;
    listBusy = true;
    if (restart) {
      refreshSeq++;
      busy = true;
      applyButtons(lastState);
    }
    setListStatus(restart ? "применение…" : "сохранение…");
    try {
      const data = await api(
        "/api/lists/" + encodeURIComponent(savedName),
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            content: textarea.value,
            force: $("list-force").checked,
          }),
        }
      );
      listEditOriginal = data.content;
      listEditMeta = data;
      listValidation = data.validation;
      let note = data.changed
        ? "сохранено" + (data.backup ? " (бэкап " + data.backup + ")" : "")
        : "без изменений";
      if (restart) {
        const status = await api("/api/service/restart", {
          method: "POST",
        });
        renderStatus(status);
        note += ", zapret2 перезапущен";
      }
      await loadLists(true);
      setListStatus(note);
      log("Список " + savedName + ": " + note, "ok");
    } catch (error) {
      const errMsg = "ошибка: " + error.message;
      setListStatus(errMsg);
      log("Список " + savedName + ": " + error.message, "err");
      await validateListEdit(true);
    } finally {
      listBusy = false;
      if (restart) {
        busy = false;
        applyButtons(lastState);
      }
    }
  }

  async function createList() {
    const raw = await promptDialog("Имя нового списка", {
      title: "Новый список",
      defaultValue: "new-list.txt",
      okLabel: "Создать",
    });
    if (!raw) return;
    if (listBusy) return;
    listBusy = true;
    try {
      const data = await api("/api/lists", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: raw, content: "" }),
      });
      await loadLists(true);
      await openListEdit(data.name, true);
    } catch (error) {
      setListStatus("ошибка: " + error.message);
    } finally {
      listBusy = false;
    }
  }

  async function copyList(name) {
    const raw = await promptDialog("Новое имя списка", {
      title: "Копия списка",
      defaultValue: name,
      okLabel: "Копировать",
    });
    if (!raw) return;
    if (listBusy) return;
    listBusy = true;
    try {
      const data = await api("/api/lists/copy", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, new_name: raw }),
      });
      await loadLists(true);
      setListToolbarStatus("скопировано: " + data.name);
    } catch (error) {
      setListStatus("ошибка: " + error.message);
    } finally {
      listBusy = false;
    }
  }

  async function deleteList(name) {
    if (listBusy) return;
    if (
      !(await confirmDialog(
        "Удалить список «" +
          name +
          "»? Он может использоваться пресетами или стратегиями. Файл уйдёт в .trash.",
        { danger: true }
      ))
    ) {
      return;
    }
    if (listBusy) return;
    listBusy = true;
    try {
      await api("/api/lists/" + encodeURIComponent(name), {
        method: "DELETE",
      });
      await loadLists(true);
      setListToolbarStatus("в корзину: " + name);
    } catch (error) {
      setListStatus("ошибка: " + error.message);
    } finally {
      listBusy = false;
    }
  }

  $("btn-open-lists").addEventListener("click", openListModal);
  $("btn-list-close").addEventListener("click", closeListModal);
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
    listFilter = event.target.value;
    if (listView === "list") renderListList();
  });
  $("list-view").addEventListener("click", (event) => {
    if (event.target === $("list-view")) closeListModal();
  });

  // --- бэкапы ----------------------------------------------------------

  const BACKUP_TABS = [
    { id: "config", title: "Конфиг" },
    { id: "presets", title: "Пресеты" },
    { id: "lists", title: "Списки" },
    { id: "archives", title: "Архивы" },
  ];

  let backupData = null;
  let backupTab = "config";
  let backupBusy = false;

  function setBackupStatus(text) {
    $("backup-status").textContent = text;
  }

  function backupCount(id, data) {
    if (!data) return 0;
    if (id === "config") return (data.config || []).length;
    if (id === "presets") return (data.preset_trash || []).length;
    if (id === "lists")
      return (data.list_backups || []).length + (data.list_trash || []).length;
    return (data.data || []).length + (data.config_archives || []).length;
  }

  function updateBackupHeader() {
    const total = BACKUP_TABS.reduce(
      (sum, tab) => sum + backupCount(tab.id, backupData || {}),
      0
    );
    $("backup-count-badge").textContent = total ? "(" + total + ")" : "";
    $("backup-subtitle").textContent = backupData
      ? (backupData.backup_root || "") + " · " + total + " бэкапов"
      : "—";
  }

  function emptyBlock(text) {
    const div = document.createElement("div");
    div.className = "strategy-empty";
    div.textContent = text;
    return div;
  }

  function backupSection(title) {
    const heading = document.createElement("div");
    heading.className = "hint backup-section-title";
    heading.textContent = title;
    return heading;
  }

  function backupRow(title, badges, actionTitle, action) {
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

  function backupActionButton(label, handler) {
    const button = document.createElement("button");
    button.className = "btn small";
    button.textContent = label;
    button.addEventListener("click", handler);
    return button;
  }

  function renderBackupTabs() {
    const tabs = $("backup-tabs");
    tabs.innerHTML = "";
    for (const tab of BACKUP_TABS) {
      const button = document.createElement("button");
      button.className = "view-tab" + (tab.id === backupTab ? " active" : "");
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

  function renderBackupBody() {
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

  async function loadBackups(nested = false) {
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

  async function openBackupModal() {
    if (!(await canSwitchInlineView("backup-view"))) return;
    showInlineView("backup-view");
    $("backup-body").textContent = "загрузка…";
    await loadBackups();
  }

  function closeBackupModal() {
    $("backup-view").classList.add("hidden");
  }

  async function createConfigBackup() {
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

  async function restoreConfig(name, archive) {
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
    refreshSeq++;
    busy = true;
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
      busy = false;
      applyButtons(lastState);
    }
  }

  async function restorePresetFromTrash(filename) {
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

  async function restoreListFromBackup(kind, filename) {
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

  async function createDataArchive() {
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

  async function restoreDataArchive(filename) {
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
    refreshSeq++;
    busy = true;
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
      busy = false;
      applyButtons(lastState);
    }
  }

  $("btn-open-backups").addEventListener("click", openBackupModal);
  $("btn-backup-close").addEventListener("click", closeBackupModal);
  $("btn-backup-close-foot").addEventListener("click", closeBackupModal);
  $("btn-backup-reload").addEventListener("click", () => loadBackups());
  $("backup-view").addEventListener("click", (event) => {
    if (event.target === $("backup-view")) closeBackupModal();
  });

  async function loadVersion() {
    try {
      const data = await api("/api/version");
      versionData = data;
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

  // --- смена пароля ----------------------------------------------------

  let passwordPrevFocus = null;

  function setPasswordError(message) {
    const box = $("pw-error");
    if (!box) return;
    box.textContent = message || "";
    box.classList.toggle("hidden", !message);
  }

  function setPasswordVisibility(visible) {
    const type = visible ? "text" : "password";
    for (const id of ["pw-current", "pw-new", "pw-confirm"]) {
      const input = $(id);
      if (input) input.type = type;
    }
  }

  function openPasswordModal() {
    passwordPrevFocus = document.activeElement;
    $("pw-current").value = "";
    $("pw-new").value = "";
    $("pw-confirm").value = "";
    $("pw-show").checked = false;
    setPasswordVisibility(false);
    setPasswordError("");
    $("password-overlay").classList.remove("hidden");
    $("pw-current").focus();
  }

  function closePasswordModal() {
    $("password-overlay").classList.add("hidden");
    setPasswordVisibility(false);
    if (passwordPrevFocus && document.contains(passwordPrevFocus)) {
      passwordPrevFocus.focus();
    }
    passwordPrevFocus = null;
  }

  async function submitPasswordChange(event) {
    event.preventDefault();
    const currentPassword = $("pw-current").value;
    const newPassword = $("pw-new").value;
    const confirmPassword = $("pw-confirm").value;

    if (!currentPassword) {
      setPasswordError("Введите текущий пароль");
      $("pw-current").focus();
      return;
    }
    if (newPassword.length < 5 || newPassword.length > 12) {
      setPasswordError("Новый пароль должен быть от 5 до 12 символов");
      $("pw-new").focus();
      return;
    }
    if (newPassword !== confirmPassword) {
      setPasswordError("Новый пароль и повтор не совпадают");
      $("pw-confirm").focus();
      return;
    }

    $("pw-submit").disabled = true;
    setPasswordError("");
    try {
      const data = await api("/api/auth/password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          current_password: currentPassword,
          new_password: newPassword,
        }),
      });
      const user = data.user || versionData.user || "admin";
      authOverride = encodeBasicAuth(user, newPassword);
      try {
        sessionStorage.setItem("z2w_auth", authOverride);
      } catch (error) {
        // sessionStorage может быть недоступен в приватном режиме.
      }
      fetch("/", {
        cache: "no-store",
        headers: { Authorization: authOverride },
      }).catch(() => {});
      closePasswordModal();
      log("Пароль пользователя " + user + " изменён.", "ok");
      showToast("Пароль успешно изменён", "ok");
    } catch (error) {
      setPasswordError(error.message);
    } finally {
      $("pw-submit").disabled = false;
    }
  }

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

  // --- запуск ----------------------------------------------------------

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

    // --- Панель статуса служб ----------------------------------------------

  let servicesLoaded = false;
  // Открытый <select> стран нельзя трогать: любое перемещение/пересборка
  // его узла или родителя закрывает native-dropdown. Поэтому:
  //  - список служб пересобирается только при реальном изменении состояния;
  //  - если он изменился, пока список открыт, пересборка ждёт закрытия.
  let splitSelectOpen = false;
  let servicesGroupsSig = "";
  let pendingServicesData = null;
  // Сколько хостов маршрутизируется в VPN (из /api/split/status), для панели.
  let splitVpnHosts = null;

  function vpnHostsText() {
    if (splitVpnHosts === null) return "—";
    const n = splitVpnHosts;
    const word = n % 10 === 1 && n % 100 !== 11
      ? "хост"
      : (n % 10 >= 2 && n % 10 <= 4 && (n % 100 < 10 || n % 100 >= 20))
        ? "хоста"
        : "хостов";
    return n + " " + word;
  }

  function updateVpnHostsCell() {
    const cell = document.getElementById("svc-vpn-hosts");
    if (!cell) return;
    const value = cell.querySelector(".svc-info-value");
    if (value) value.textContent = vpnHostsText();
  }

  async function loadServices() {
    try {
      const data = await api("/api/services");
      renderServices(data);
      $("services-status").textContent =
        "обновлено " + new Date().toLocaleTimeString("ru-RU");
    } catch (error) {
      $("services-status").textContent = "ошибка: " + error.message;
    }
  }

  function servicesSignature(data) {
    return JSON.stringify({
      rows: (data.rows || []).map((r) => [
        r.id, r.unit, r.state, r.state_label, r.label, r.desc,
        (r.actions || []).join(","), r.intercept, r.transport,
      ]),
      core: data.vpn_core || {},
      indicators: data.bottom_indicators || [],
      preset: (data.preset || {}).id || null,
    });
  }

  function renderIndicators(items) {
    const ind = $("services-indicators");
    ind.textContent = "";
    for (const item of items) {
      const el = document.createElement("span");
      el.className = "ind " + (item.ok === null || item.ok === undefined ? "idle" : (item.ok ? "ok" : "no"));
      const dot = document.createElement("i");
      dot.className = "dot";
      const name = document.createElement("b");
      name.textContent = item.label;
      const detail = document.createElement("span");
      detail.textContent = item.detail || "";
      el.append(dot, name, detail);
      ind.append(el);
    }
  }

  function badgeEl(state, label) {
    const badge = document.createElement("span");
    badge.className = "badge " + (state || "unknown");
    const dot = document.createElement("span");
    dot.className = "dot";
    const text = document.createElement("span");
    text.textContent = label || state || "—";
    badge.append(dot, text);
    return badge;
  }

  function vpnFlatRow(state, stateLabel, name, desc) {
    const row = document.createElement("div");
    row.className = "svc-row vpn-row";
    row.append(badgeEl(state, stateLabel));
    const n = document.createElement("span");
    n.className = "svc-name";
    n.textContent = name;
    const d = document.createElement("span");
    d.className = "svc-desc";
    d.textContent = desc || "";
    d.title = desc || "";
    row.append(n, d);
    return row;
  }

  function renderVpnCore(core) {
    const wrap = document.createElement("div");
    wrap.className = "vpn-core-flat";
    const timer = core.timer || {};
    wrap.append(vpnFlatRow(
      timer.state || "unknown",
      timer.state_label || "неизвестно",
      "VPN ядро",
      "таймер 10 с · политика: " + (core.fail_policy || "closed")
    ));
    for (const p of core.protocols || []) {
      const role = p.active ? "активен · " + (p.role || "") : (p.role || "");
      const desc = [role, p.detail].filter(Boolean).join(" · ");
      wrap.append(vpnFlatRow(
        p.state || "unknown",
        p.state_label || "неизвестно",
        p.label || p.protocol || "—",
        desc
      ));
    }
    const lists = core.lists || {};
    const meta = document.createElement("div");
    meta.className = "vpn-core-meta";
    meta.textContent = "списки: " + (lists.learned || 0) + " domains · " +
      (lists.learned_ips || 0) + " IP · " + (lists.hopeless || 0) +
      " безнад. · удержание: " + (core.hold ? "да" : "нет");
    wrap.append(meta);
    return wrap;
  }

  function renderServices(data) {
    const box = $("services-groups");
    const sig = servicesSignature(data);
    if (sig !== servicesGroupsSig) {
      servicesGroupsSig = sig;
      box.textContent = "";
      const grid = document.createElement("div");
      grid.className = "svc-grid svc-grid-v2";
      const left = document.createElement("div");
      left.className = "svc-col-main";
      for (const row of data.rows || []) left.append(renderServiceRow(row));
      const right = document.createElement("div");
      right.className = "svc-col-core";
      right.append(renderVpnCore(data.vpn_core || {}));
      grid.append(left, right);
      box.append(grid);
    }
    renderIndicators(data.bottom_indicators || []);
  }

  function renderServiceRow(item) {
    const row = document.createElement("div");
    row.className = "svc-row";
    row.id = "svc-" + item.unit;

    const badge = document.createElement("span");
    badge.className = "badge " + item.state;
    const dot = document.createElement("span");
    dot.className = "dot";
    const text = document.createElement("span");
    text.textContent = item.state_label;
    badge.append(dot, text);

    const name = document.createElement("span");
    name.className = "svc-name";
    name.textContent = item.label;

    const desc = document.createElement("span");
    desc.className = "svc-desc";
    desc.textContent = item.desc;

    row.append(badge, name, desc);

    const actions = item.actions || [];
    if (actions.includes("start") || actions.includes("stop")) {
      const acts = document.createElement("span");
      acts.className = "svc-actions";
      const running = item.state === "active";
      const toggle = document.createElement("button");
      toggle.className = "btn small " + (running ? "stop" : "start");
      toggle.textContent = running ? "■" : "▶";
      toggle.title = (running ? "остановить " : "запустить ") + item.unit;
      toggle.addEventListener("click", () =>
        serviceAction(item.unit, running ? "stop" : "start"));
      acts.append(toggle);
      if (actions.includes("restart")) {
        const restart = document.createElement("button");
        restart.className = "btn small restart";
        restart.textContent = "⟳";
        restart.title = "перезапустить " + item.unit;
        if (!running) {
          // Остановленную службу сначала нужно запустить.
          restart.disabled = true;
          restart.title = "служба остановлена — сначала запустите (" + item.unit + ")";
        }
        restart.addEventListener("click", () =>
          serviceAction(item.unit, "restart"));
        acts.append(restart);
      }
      row.append(acts);
    }
    return row;
  }

  async function serviceAction(unit, action) {
    if (action === "stop") {
      let message = "Остановить " + unit + "?";
      if (unit === "vless-client") {
        message += "\n\nVLESS-транспорт оборвётся; вернуть — кнопкой «Старт» " +
          "или выбором сервера в XRAY.";
      } else if (unit === "amneziawg") {
        message += "\n\nAmnezia (AmneziaWG) и маршрут через awg0 перестанут работать.";
      } else if (unit === "zapret2") {
        message += "\n\nОбход DPI перестанет работать до запуска.";
      } else if (unit === "retry-relay") {
        message += "\n\nПрозрачный retry LAN TCP 80/443 перестанет работать; watchdog через ~10 с снимет перехват — интернет пойдёт напрямую.";
      }
      const ok = await confirmDialog(message, {
        title: "Остановка службы",
        danger: true,
      });
      if (!ok) return;
    }
    try {
      const data = await api(
        "/api/services/" + encodeURIComponent(unit) + "/" + action,
        { method: "POST" }
      );
      log("Служба " + unit + ": " + action + " (" + data.state + ")", "ok");
      showToast(unit + ": " + action, "ok");
      setTimeout(loadServices, 800);
    } catch (error) {
      showToast(error.message, "err");
      log("Служба " + unit + ": " + error.message, "err");
    }
  }

  $("btn-services-refresh").addEventListener("click", loadServices);
  loadServices();
  setInterval(loadServices, 8000);
  loadSplit();
  setInterval(loadSplit, 15000);
  window.addEventListener("resize", fitCurrent);

  // --- Smart VPN (split) ------------------------------------------------

  let splitLoaded = false;
  let splitLogTimer = null;
  let splitCheckBusy = false;

  function fmtBytes(n) {
    if (n >= 1073741824) return (n / 1073741824).toFixed(1) + " GiB";
    if (n >= 1048576) return (n / 1048576).toFixed(1) + " MiB";
    if (n >= 1024) return (n / 1024).toFixed(0) + " KiB";
    return n + " B";
  }

  async function loadSplit() {
    setSplitStatus("обновление…");
    try {
      const data = await api("/api/split/status");
      renderSplit(data);
        setSplitStatus("обновлено " + new Date().toLocaleTimeString("ru-RU"));
    } catch (error) {
      setSplitStatus("ошибка: " + error.message);
      showToast("Smart VPN: " + error.message, "err");
    }
  }

  function renderSplit(data) {
    const t = data.tunnel;
    const setText = (id, value) => {
      const el = $(id);
      if (el) el.textContent = value;
    };
    setText("split-transfer", t.transfer
      ? fmtBytes(t.transfer[0]) + " ↓ / " + fmtBytes(t.transfer[1]) + " ↑"
      : "—");
    $("split-tunnel").textContent = t.endpoint || "—";
    setText("split-active-country", t.active_name || t.active || "—");

  }

  // Верхний уровень Smart VPN: источник (Amnezia/XRAY) + разделы ТСПУ/безнадёжные
  let sourcePane = "settings";  // settings | servers | amnezia | xray
  let amneziaView = "servers";  // servers | premium
  let commonView = null;        // null | tspu | hopeless | log

  function setSplitStatus(text) {
    const el = $("split-status");
    if (el) el.textContent = text || "";
    const top = $("split-status-top");
    if (top) top.textContent = text || "";
  }

  async function splitCheck() {
    if (splitCheckBusy) return;
    splitCheckBusy = true;
    setSplitStatus("диагностика (до минуты)…");
    const box = $("split-check-result");
    box.textContent = "";
    const msg = document.createElement("div");
    msg.className = "log-empty";
    msg.textContent = "выполняется проверка…";
    box.append(msg);
    try {
      const data = await api("/api/split/check");
      box.innerHTML = "";
      for (const item of data.items) {
        const row = document.createElement("div");
        row.className = "split-check-item";
        const mark = document.createElement("span");
        mark.className = item.ok ? "ok" : "no";
        mark.textContent = item.ok ? "✓" : "✗";
        const name = document.createElement("span");
        name.textContent = item.name;
        row.append(mark, name);
        box.append(row);
      }
      const summary = document.createElement("div");
      summary.className = "hint";
      summary.style.marginTop = "6px";
      summary.textContent = "PASS=" + data.passed + " FAIL=" + data.failed;
      box.append(summary);
      log("VPN: диагностика PASS=" + data.passed + " FAIL=" + data.failed,
          data.failed === 0 ? "ok" : "err");
      setSplitStatus("PASS=" + data.passed + " FAIL=" + data.failed);
    } catch (error) {
      box.textContent = "";
      const msg = document.createElement("div");
      msg.className = "log-empty";
      msg.textContent = "ошибка: " + error.message;
      box.append(msg);
      setSplitStatus("ошибка: " + error.message);
    } finally {
      splitCheckBusy = false;
    }
  }

  async function loadSplitLog() {
    try {
      const tag = "smart";
      const data = await api("/api/split/logs?tag=" + tag + "&lines=200");
      const box = $("split-log");
      const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 24;
      box.textContent = data.lines.length ? data.lines.join("\n") : "(пусто)";
      if (nearBottom) box.scrollTop = box.scrollHeight;
    } catch (error) {
      // журнал не критичен
    }
  }

  function updateSplitLogTimer() {
    const enabled = activeTab() === "split" && commonView === "log" && $("split-log-auto").checked;
    if (splitLogTimer) {
      clearInterval(splitLogTimer);
      splitLogTimer = null;
    }
    if (enabled) splitLogTimer = setInterval(loadSplitLog, 5000);
  }

  function fitScrollView(id) {
    const view = $(id);
    if (!view || view.hidden) return;
    const top = view.getBoundingClientRect().top;
    view.style.maxHeight = Math.max(220, window.innerHeight - top - 20) + "px";
    view.style.overflow = "auto";
  }

  function fitHopeless() {
    const textarea = $("split-hopeless-text");
    const view = $("common-view") || $("split-view");
    if (!textarea || !view || view.hidden) return;
    const top = view.getBoundingClientRect().top;
    const height = Math.max(220, window.innerHeight - top - 20);
    textarea.style.height = Math.max(140, height - 120) + "px";
    textarea.style.maxHeight = (height - 120) + "px";
  }

  function fitSplitView() {
    fitScrollView("split-view");
    fitHopeless();
  }

  function fitCommonView() {
    fitScrollView("common-view");
    fitHopeless();
  }

  function fitXrayView() {
    fitScrollView("xray-view");
  }

  function fitCurrent() {
    if (commonView) fitCommonView();
    else if (sourcePane === "xray") fitXrayView();
    else if (sourcePane === "settings") fitScrollView("settings-view");
    else if (sourcePane === "servers") fitScrollView("servers-view");
    else fitSplitView();
  }

  function loadAmneziaView(name) {
    if (name === "servers") loadServers();
    if (name === "premium") loadPremium();
  }

  function loadCommonView(name) {
    if (name === "tspu") loadVpnLists();
    if (name === "hopeless") { loadVpnLists(); loadHopelessText(); }
    if (name === "log") loadSplitLog();
  }

  function showPane() {
    const isCommon = Boolean(commonView);
    document.querySelectorAll("[data-vpn-level]").forEach((btn) => {
      btn.classList.toggle("active", !isCommon && btn.dataset.vpnLevel === sourcePane);
    });
    document.querySelectorAll("[data-split-view]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.splitView === commonView);
    });
    document.querySelectorAll("[data-amnezia-view]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.amneziaView === amneziaView);
    });
    const amnezia = $("level-amnezia");
    const xray = $("level-xray");
    const common = $("level-common");
    const settings = $("level-settings");
    const servers = $("level-servers");
    if (amnezia) amnezia.hidden = isCommon || sourcePane !== "amnezia";
    if (xray) xray.hidden = isCommon || sourcePane !== "xray";
    if (common) common.hidden = !isCommon;
    if (settings) settings.hidden = isCommon || sourcePane !== "settings";
    if (servers) servers.hidden = isCommon || sourcePane !== "servers";
    if (isCommon) {
      document.querySelectorAll("#common-view .split-view-panel").forEach((panel) => {
        panel.classList.toggle("active", panel.id === "sv-panel-" + commonView);
      });
      loadCommonView(commonView);
      fitCommonView();
    } else if (sourcePane === "servers") {
      loadVpnRegistry();
      fitScrollView("servers-view");
    } else if (sourcePane === "xray") {
      loadXray();
      fitXrayView();
    } else if (sourcePane === "settings") {
      loadVpnSettings();
      fitScrollView("settings-view");
    } else {
      document.querySelectorAll("#split-view .split-view-panel").forEach((panel) => {
        panel.classList.toggle("active", panel.id === "sv-panel-" + amneziaView);
      });
      loadAmneziaView(amneziaView);
      fitSplitView();
    }
    updateSplitLogTimer();
    updateXrayTimer();
  }

  function selectSource(name) {
    sourcePane = name === "xray" ? "xray" : (name === "settings" ? "settings" : (name === "servers" ? "servers" : "amnezia"));
    commonView = null;
    showPane();
  }

  function selectAmneziaView(name) {
    amneziaView = name === "premium" ? "premium" : "servers";
    commonView = null;
    sourcePane = "amnezia";
    showPane();
  }

  function selectCommonView(name) {
    commonView = name;
    showPane();
  }

  // --- VPN-серверы: единый реестр (подписки + ручные ссылки) ---------------
  let vpnRegistryData = null;

  function vpnRegistrySourceBadge(kind) {
    return kind === "subscription" ? "подписка" : "ссылка";
  }

  function fmtAgo(ts) {
    const n = Number(ts) || 0;
    if (!n) return "ещё не обновлялась";
    const sec = Math.max(0, Math.floor(Date.now() / 1000 - n));
    if (sec < 90) return "только что";
    if (sec < 3600) return Math.round(sec / 60) + " мин назад";
    if (sec < 86400) return Math.round(sec / 3600) + " ч назад";
    return Math.round(sec / 86400) + " дн назад";
  }

  function renderVpnRegistry(data) {
    vpnRegistryData = data;
    const counts = data.counts || {};
    const active = (data.servers || []).find((s) => s.id === data.active);
    if ($("vpn-servers-count")) {
      $("vpn-servers-count").textContent =
        "(всего " + (counts.total || 0) + " · активно " + (counts.active || 0) +
        " · резерв " + (counts.reserve || 0) + " · нет в подписке " + (counts.missing || 0) +
        " · ★ " + (counts.favorite || 0) + ")";
    }
    if ($("vpn-servers-info")) {
      $("vpn-servers-info").textContent =
        "активный: " + (active ? (active.name + " · " + active.host + ":" + active.port) : "—") +
        " · пропавшие из подписки хранятся " + (data.missing_retention_days || 14) + " дн (★ — бессрочно)";
    }
    const sources = $("vpn-sources-list");
    if (sources) {
      sources.replaceChildren();
      const list = data.sources || [];
      if (!list.length) {
        sources.append(emptyNote("источников нет — добавьте подписку или ссылку"));
      }
      for (const src of list) {
        const row = document.createElement("div");
        row.className = "split-item vpn-source-row";
        const badge = document.createElement("span");
        badge.className = "badge " + (src.kind === "subscription" ? "active" : "inactive");
        badge.textContent = vpnRegistrySourceBadge(src.kind);
        const name = document.createElement("span");
        name.className = "svc-name";
        name.textContent = src.label || src.url_hint || src.id;
        const meta = document.createElement("span");
        meta.className = "vpn-ttl";
        const bits = [
          src.url_hint || "",
          "серверов: " + (src.server_count || 0),
          "обновлён: " + fmtAgo(src.last_refresh),
        ];
        if (src.last_error) bits.push("ошибка: " + src.last_error);
        meta.textContent = bits.filter(Boolean).join(" · ");
        meta.title = meta.textContent;
        row.append(badge, name, meta);
        if (src.kind === "subscription") {
          const refresh = document.createElement("button");
          refresh.className = "btn small";
          refresh.textContent = "⟳ Обновить";
          refresh.title = "обновить подписку (старые пропавшие серверы сохранятся 14 дней)";
          refresh.addEventListener("click", () => refreshVpnSource(src.id));
          row.append(refresh);
        }
        const del = document.createElement("button");
        del.className = "btn small stop";
        del.textContent = "Удалить";
        del.title = "удалить источник";
        del.addEventListener("click", () => removeVpnSource(src.id, src));
        row.append(del);
        sources.append(row);
      }
    }
    const box = $("vpn-servers-list");
    if (box) {
      box.replaceChildren();
      const list = data.servers || [];
      if (!list.length) {
        box.append(emptyNote("серверов нет — добавьте подписку или ручную ссылку"));
      }
      for (const s of list) {
        const row = document.createElement("div");
        row.className = "split-item vpn-server-row" + (s.state === "active" ? " active" : "");
        const badge = document.createElement("span");
        badge.className = "badge " + (s.state === "active" ? "active"
          : (s.state === "missing" ? "failed" : "inactive"));
        badge.textContent = s.state === "active" ? "активен"
          : (s.state === "missing" ? "нет в подписке" : "резерв");
        const star = document.createElement("button");
        star.className = "star-btn" + (s.favorite ? " on" : "");
        star.textContent = s.favorite ? "★" : "☆";
        star.title = s.favorite ? "снять из избранного" : "в избранное (не удалять при пропаже)";
        star.addEventListener("click", () => vpnServerAction(s.id, "favorite", !s.favorite));
        const name = document.createElement("b");
        name.className = "svc-name";
        name.textContent = s.name || s.id;
        const meta = document.createElement("span");
        meta.className = "vpn-ttl";
        const bits = [
          s.host + ":" + s.port,
          s.transport ? (s.protocol + "/" + s.transport) : (s.protocol || ""),
          s.country || "",
        ];
        if (typeof s.ping === "number") bits.push("пинг " + s.ping + " мс");
        else if (s.ping === null && s.ping_at) bits.push("пинг нет");
        if (typeof s.speed === "number") bits.push(s.speed.toFixed(1) + " Мбит/с");
        if (s.state === "missing" && s.missing_expires) {
          const days = Math.max(0, Math.ceil((s.missing_expires - Date.now() / 1000) / 86400));
          bits.push("удалится через ~" + days + " дн.");
        }
        meta.textContent = bits.filter(Boolean).join(" · ");
        row.append(star, badge, name, meta);
        if (s.state === "reserve") {
          const go = document.createElement("button");
          go.className = "btn small apply";
          go.textContent = "Подключить";
          go.addEventListener("click", () => vpnServerAction(s.id, "activate"));
          row.append(go);
        }
        if (s.state !== "active") {
          const del = document.createElement("button");
          del.className = "btn small";
          del.textContent = "Удалить";
          del.addEventListener("click", () => vpnServerAction(s.id, "delete"));
          row.append(del);
        }
        box.append(row);
      }
    }
  }

  async function loadVpnRegistry() {
    try {
      const data = await api("/api/vpn/servers");
      renderVpnRegistry(data);
      try {
        const health = await api("/api/xray/health");
        if ($("vpn-failover")) $("vpn-failover").checked = Boolean(health && health.enabled);
      } catch (error) {
        // health не критичен
      }
    } catch (error) {
      if ($("vpn-servers-list")) $("vpn-servers-list").replaceChildren(emptyNote("ошибка: " + error.message));
      showToast("VPN-серверы: " + error.message, "err");
    }
  }

  async function toggleVpnFailover() {
    const cb = $("vpn-failover");
    if (!cb) return;
    const enabled = cb.checked;
    try {
      await api("/api/xray/health", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled }),
      });
      showToast("Автопереключение " + (enabled ? "включено" : "выключено"), "ok");
    } catch (error) {
      cb.checked = !enabled;
      showToast(error.message, "err");
    }
  }

  async function pingVpnServers() {
    const btn = $("btn-vpn-ping");
    if (btn) { btn.disabled = true; btn.textContent = "Пингую…"; }
    try {
      const data = await api("/api/vpn/servers/ping", { method: "POST" });
      renderVpnRegistry(data);
      showToast("Пинги обновлены", "ok");
    } catch (error) {
      showToast(error.message, "err");
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "Пинги"; }
    }
  }

  async function measureVpnSpeed() {
    const btn = $("btn-vpn-speed");
    if (btn) { btn.disabled = true; btn.textContent = "Замеряю…"; }
    try {
      const data = await api("/api/vpn/servers/speed", { method: "POST" });
      renderVpnRegistry(data);
      const bench = data.bench || {};
      showToast(typeof bench.mbit === "number" ? "Скорость: " + bench.mbit.toFixed(1) + " Мбит/с" : "Замер выполнен", "ok");
    } catch (error) {
      showToast(error.message, "err");
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "Замерить скорость"; }
    }
  }

  async function detectVpnCountries() {
    const btn = $("btn-vpn-geo");
    if (btn) { btn.disabled = true; btn.textContent = "Определяю…"; }
    try {
      const data = await api("/api/vpn/servers/geo", { method: "POST" });
      renderVpnRegistry(data);
      showToast("Страны определены", "ok");
    } catch (error) {
      showToast(error.message, "err");
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "Определить страны"; }
    }
  }

  async function addVpnSubscription() {
    const url = ($("vpn-sub-url") ? $("vpn-sub-url").value : "").trim();
    if (!url) {
      showToast("Укажите URL подписки", "err");
      return;
    }
    const btn = $("btn-vpn-sub-add");
    btn.disabled = true;
    try {
      const data = await api("/api/vpn/sources", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kind: "subscription", url,
          label: ($("vpn-sub-label") ? $("vpn-sub-label").value : "").trim(),
          auto_refresh_hours: 12,
        }),
      });
      if (data.refresh && data.refresh.error) {
        showToast("Подписка добавлена, но не обновилась: " + data.refresh.error, "err");
      } else {
        showToast("Подписка добавлена; старые серверы сохранены", "ok");
        $("vpn-sub-url").value = "";
        if ($("vpn-sub-label")) $("vpn-sub-label").value = "";
      }
      renderVpnRegistry(data);
      loadSplit();
      loadServices();
    } catch (error) {
      showToast(error.message, "err");
    } finally {
      btn.disabled = false;
    }
  }

  async function addVpnLink() {
    const link = ($("vpn-link-url") ? $("vpn-link-url").value : "").trim();
    if (!link) {
      showToast("Укажите vless:// ссылку", "err");
      return;
    }
    try {
      const data = await api("/api/vpn/sources", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind: "manual_link", link }),
      });
      showToast("Ручная ссылка добавлена (прежние сохранены)", "ok");
      $("vpn-link-url").value = "";
      renderVpnRegistry(data);
    } catch (error) {
      showToast(error.message, "err");
    }
  }

  async function refreshVpnSource(id) {
    try {
      const data = await api("/api/vpn/sources/refresh", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id }),
      });
      renderVpnRegistry(data);
      showToast("Подписка обновлена", "ok");
      loadSplit();
      loadServices();
    } catch (error) {
      showToast(error.message, "err");
      loadVpnRegistry();
    }
  }

  async function removeVpnSource(id, src) {
    const label = (src && (src.label || src.url_hint)) || id;
    const ok = await confirmDialog(
      "Удалить источник «" + label + "»?\n\n" +
      (src && src.kind === "manual_link"
        ? "Ручная ссылка и её сервер будут удалены."
        : "Серверы этого источника, оставшиеся только в нём, станут «нет в подписке» (хранятся 14 дней)."),
      { title: "Удаление источника", danger: true },
    );
    if (!ok) return;
    try {
      const data = await api("/api/vpn/sources/remove", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id }),
      });
      renderVpnRegistry(data);
      showToast("Источник удалён", "ok");
      loadServices();
    } catch (error) {
      showToast(error.message, "err");
    }
  }

  async function vpnServerAction(id, action, favorite) {
    const srv = vpnRegistryData && (vpnRegistryData.servers || []).find((s) => s.id === id);
    if (action === "delete") {
      const ok = await confirmDialog("Удалить сервер «" + (srv ? (srv.name || srv.id) : id) + "» из реестра?", {
        title: "Удаление сервера", danger: true,
      });
      if (!ok) return;
    }
    if (action === "activate") {
      const ok = await confirmDialog("Переключить VPN-туннель на «" + (srv ? (srv.name || srv.id) : id) + "»?", {
        title: "Подключение сервера",
      });
      if (!ok) return;
      showToast("Переключаю туннель…", "ok");
    }
    try {
      const payload = { id, action };
      if (action === "favorite") payload.favorite = Boolean(favorite);
      const data = await api("/api/vpn/servers/action", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      renderVpnRegistry(data);
      if (action === "activate") {
        showToast("Туннель переключён", "ok");
        loadSplit();
      } else if (action === "favorite") {
        showToast(favorite ? "Добавлен в избранное" : "Убран из избранного", "ok");
      } else {
        showToast("Сервер удалён", "ok");
      }
      loadServices();
    } catch (error) {
      showToast(error.message, "err");
      loadVpnRegistry();
    }
  }

  // --- Настройки VPN-блока (подвкладка «Настройки» в Smart VPN) -----------
  let vpnSettingsData = null;

  function setVpnSettingsResult(text) {
    const el = $("vpn-settings-result");
    if (el) el.textContent = text || "";
  }

  function renderVpnSettingsSummary(core) {
    const box = $("vpn-settings-summary");
    const listsBox = $("vpn-settings-lists-info");
    if (!box) return;
    if (!core) {
      box.textContent = "VPN-ядро: статус недоступен";
      if (listsBox) listsBox.textContent = "—";
      return;
    }
    const timer = core.timer || {};
    const lists = core.lists || {};
    box.textContent = "VPN-ядро: таймер " + (timer.state_label || "неизвестно") +
      " · политика: " + (core.fail_policy || "closed") +
      " · удержание: " + (core.hold ? "да" : "нет") +
      " · списки: " + (lists.learned || 0) + " domains · " + (lists.learned_ips || 0) +
      " IP · " + (lists.hopeless || 0) + " безнад.";
    if (listsBox) {
      listsBox.textContent = "Авто-цели ведёт VPN-ядро (learned, TTL 6 ч/1 ч, hopeless 24 ч, лимит 40). " +
        "Ручные списки — файлы на роутере: /var/lib/amnezia/vpn/manual-domains.txt и manual-ips.txt " +
        "(добавление целей из панели — позже).";
    }
  }

  async function loadVpnSettings(keepResult) {
    setVpnSettingsResult("загрузка…");
    try {
      const settings = await api("/api/vpn/settings");
      let svc = null;
      try {
        svc = await api("/api/services");
      } catch (error) {
        svc = null;
      }
      vpnSettingsData = settings || {};
      const failOpen = settings.fail_policy === "open";
      const dnsVpn = settings.dns_mode === "vpn_for_targets";
      if ($("set-fail-closed")) $("set-fail-closed").checked = !failOpen;
      if ($("set-fail-open")) $("set-fail-open").checked = failOpen;
      if ($("set-dns-direct")) $("set-dns-direct").checked = !dnsVpn;
      if ($("set-dns-vpn")) $("set-dns-vpn").checked = dnsVpn;
      if ($("set-fail-policy-hint")) {
        $("set-fail-policy-hint").textContent = failOpen
          ? "VPN-трафик пускается напрямую, если туннель недоступен"
          : "по умолчанию: VPN-трафик удерживается при мёртвом туннеле";
      }
      if ($("set-dns-mode-hint")) {
        $("set-dns-mode-hint").textContent = dnsVpn
          ? "DNS для доменов из VPN-списка идёт через туннель (127.0.0.1:5353)"
          : "DNS идёт как обычно: dnsmasq → systemd-resolved → DoT";
      }
      if ($("vpn-settings-info")) {
        $("vpn-settings-info").textContent = "обновлено " + new Date().toLocaleTimeString("ru-RU");
      }
      renderVpnSettingsSummary(svc && svc.vpn_core);
      if (!keepResult) setVpnSettingsResult("");
    } catch (error) {
      if ($("vpn-settings-info")) $("vpn-settings-info").textContent = "ошибка: " + error.message;
      setVpnSettingsResult("не удалось прочитать настройки: " + error.message);
    }
  }

  async function saveVpnSettings() {
    const btn = $("btn-vpn-settings-save");
    const failOpen = Boolean($("set-fail-open") && $("set-fail-open").checked);
    const dnsVpn = Boolean($("set-dns-vpn") && $("set-dns-vpn").checked);
    const payload = {
      fail_policy: failOpen ? "open" : "closed",
      dns_mode: dnsVpn ? "vpn_for_targets" : "direct",
    };
    btn.disabled = true;
    setVpnSettingsResult("сохраняю и применяю…");
    try {
      const data = await api("/api/vpn/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const applied = data.applied || {};
      const bad = Object.keys(applied).filter((k) => applied[k] && applied[k].ok === false);
      const msg = "сохранено: fail_policy=" + payload.fail_policy +
        ", dns_mode=" + payload.dns_mode + (bad.length ? " (не применено: " + bad.join(", ") + ")" : "");
      showToast("VPN: настройки применены", bad.length ? "err" : "ok");
      log("VPN: " + msg, bad.length ? "err" : "ok");
      await loadVpnSettings(true);
      setVpnSettingsResult(msg);
      loadServices();
    } catch (error) {
      setVpnSettingsResult("ошибка: " + error.message);
      showToast(error.message, "err");
    } finally {
      btn.disabled = false;
    }
  }

  // --- VPN-цели / безнадёжные (данные VPN-ядра) ---------------------------
  let vpnListsData = null;

  function fmtVpnTtl(sec) {
    const s = Math.max(0, Number(sec) || 0);
    if (s <= 0) return "истёк";
    if (s >= 3600) {
      const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
      return "осталось " + h + " ч" + (m ? " " + m + " мин" : "");
    }
    return "осталось " + Math.max(1, Math.round(s / 60)) + " мин";
  }

  function vpnListItem(value, badgeText, badgeClass, hint, removeList) {
    const row = document.createElement("div");
    row.className = "split-item";
    const badge = document.createElement("span");
    badge.className = "badge " + badgeClass;
    badge.textContent = badgeText;
    const name = document.createElement("span");
    name.className = "mono";
    name.textContent = value;
    const extra = document.createElement("span");
    extra.className = "vpn-ttl";
    extra.textContent = hint || "";
    row.append(badge, name, extra);
    if (removeList) {
      const btn = document.createElement("button");
      btn.className = "btn small";
      btn.textContent = "убрать";
      btn.title = "удалить из списка VPN-ядра";
      btn.addEventListener("click", () => removeVpnListEntry(removeList, value));
      row.append(btn);
    }
    return row;
  }

  function emptyNote(text) {
    const el = document.createElement("div");
    el.className = "log-empty";
    el.textContent = text;
    return el;
  }

  function renderVpnLists(data) {
    vpnListsData = data;
    const counts = data.counts || {};
    const targets = $("vpn-targets-list");
    const hopeless = $("vpn-hopeless-list");
    if ($("split-tspu-count")) {
      $("split-tspu-count").textContent =
        "(" + (counts.learned || 0) + " domains · " + (counts.learned_ips || 0) + " IP)";
    }
    if ($("vpn-hopeless-count")) {
      $("vpn-hopeless-count").textContent = "(" + (counts.hopeless || 0) + ")";
    }
    if (targets) {
      targets.replaceChildren();
      const learned = data.learned || [];
      const ips = data.learned_ips || [];
      for (const item of learned) {
        targets.append(vpnListItem(item.value, "домен", "active",
          fmtVpnTtl(item.expires_in), "learned"));
      }
      for (const item of ips) {
        targets.append(vpnListItem(item.value, "IP", "active",
          fmtVpnTtl(item.expires_in), "learned_ips"));
      }
      if (!learned.length && !ips.length) {
        targets.append(emptyNote("авто-целей нет: relay добавит домен/IP после direct_fail → tunnel_ok"));
      }
    }
    if (hopeless) {
      hopeless.replaceChildren();
      for (const item of data.hopeless || []) {
        hopeless.append(vpnListItem(item.value, "авто", "inactive",
          fmtVpnTtl(item.expires_in), "hopeless"));
      }
      if (!(data.hopeless || []).length) {
        hopeless.append(emptyNote("авто-безнадёжных нет"));
      }
    }
    if ($("vpn-manual-domains")) $("vpn-manual-domains").value = (data.manual_domains || []).join("\n");
    if ($("vpn-manual-ips")) $("vpn-manual-ips").value = (data.manual_ips || []).join("\n");
    if ($("vpn-manual-status")) {
      $("vpn-manual-status").textContent =
        "ручные: " + (counts.manual_domains || 0) + " domains · " + (counts.manual_ips || 0) + " IP";
    }
  }

  async function loadVpnLists() {
    try {
      const data = await api("/api/vpn/lists");
      renderVpnLists(data);
    } catch (error) {
      if ($("vpn-targets-list")) {
        $("vpn-targets-list").replaceChildren(emptyNote("ошибка: " + error.message));
      }
      showToast("VPN-списки: " + error.message, "err");
    }
  }

  async function removeVpnListEntry(listName, value) {
    const names = { learned: "learned-домены", learned_ips: "learned-IP", hopeless: "безнадёжные" };
    const ok = await confirmDialog("Убрать «" + value + "» из списка " + (names[listName] || listName) + "?", {
      title: "Удаление из VPN-списка",
    });
    if (!ok) return;
    try {
      const data = await api("/api/vpn/lists/remove", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ list: listName, value }),
      });
      if (data.lists) renderVpnLists(data.lists);
      showToast("Убрано: " + value, "ok");
      log("VPN-список " + listName + ": убрано " + value, "ok");
      loadSplit();
      loadServices();
    } catch (error) {
      showToast(error.message, "err");
    }
  }

  async function clearVpnHopeless() {
    const ok = await confirmDialog("Очистить все автоматические «безнадёжные» VPN-ядра?\n\nОни снова начнут проверяться relay.", {
      title: "Очистка безнадёжных",
      danger: true,
    });
    if (!ok) return;
    try {
      const data = await api("/api/vpn/lists/clear", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ list: "hopeless" }),
      });
      if (data.lists) renderVpnLists(data.lists);
      showToast("Безнадёжные очищены", "ok");
      loadSplit();
      loadServices();
    } catch (error) {
      showToast(error.message, "err");
    }
  }

  async function saveVpnManual() {
    const btn = $("btn-vpn-manual-save");
    btn.disabled = true;
    if ($("vpn-manual-status")) $("vpn-manual-status").textContent = "сохраняю…";
    try {
      const data = await api("/api/vpn/lists/manual", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          domains: $("vpn-manual-domains").value,
          ips: $("vpn-manual-ips").value,
        }),
      });
      if (data.lists) renderVpnLists(data.lists);
      showToast("Ручные списки сохранены", "ok");
      loadSplit();
      loadServices();
    } catch (error) {
      if ($("vpn-manual-status")) $("vpn-manual-status").textContent = "ошибка: " + error.message;
      showToast(error.message, "err");
    } finally {
      btn.disabled = false;
    }
  }

  async function loadHopelessText() {
    try {
      const data = await api("/api/split/hopeless");
      $("split-hopeless-text").value = data.text;
      $("btn-split-hopeless-save").disabled = false;
    } catch (error) {
      showToast(error.message, "err");
    }
  }

  async function saveHopeless() {
    const btn = $("btn-split-hopeless-save");
    btn.disabled = true;
    try {
      const data = await api("/api/split/hopeless", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: $("split-hopeless-text").value }),
      });
      log("VPN: " + data.message, "ok");
      showToast(data.message, "ok");
      loadHopelessText();
      loadVpnLists();
      loadSplit();
    } catch (error) {
      showToast(error.message, "err");
    } finally {
      btn.disabled = false;
    }
  }

  document.querySelectorAll("[data-split-view]").forEach((btn) => {
    btn.addEventListener("click", () => selectCommonView(btn.dataset.splitView));
  });
  function refreshSplitPane() {
    if (commonView) selectCommonView(commonView);
    else if (sourcePane === "xray") loadXray(true);
    else if (sourcePane === "servers") loadVpnRegistry();
    else if (sourcePane === "settings") loadVpnSettings();
    else selectAmneziaView(amneziaView);
  }
  $("btn-global-refresh").addEventListener("click", () => {
    const tab = activeTab();
    if (tab === "split") refreshSplitPane();
    else if (tab === "diagnostics") splitCheck();
    else if (tab === "logs") loadLogs();
    else if (tab === "config") loadConfig();
    else if (tab === "control") loadServices();
  });
  $("btn-split-hopeless-save").addEventListener("click", saveHopeless);
  $("btn-vpn-targets-refresh").addEventListener("click", loadVpnLists);
  $("btn-vpn-hopeless-refresh").addEventListener("click", loadVpnLists);
  $("btn-vpn-hopeless-clear").addEventListener("click", clearVpnHopeless);
  $("btn-vpn-manual-save").addEventListener("click", saveVpnManual);
  // --- Серверы Amnezia Premium -------------------------------------------

  let serversData = null;
  let serversBusy = false;

  function serversInfo(text) {
    const el = $("servers-info");
    if (el) el.textContent = text || "";
  }

  function renderServers() {
    const box = $("servers-list");
    if (!box) return;
    box.replaceChildren();
    const data = serversData || { servers: [] };
    const query = ($("servers-search").value || "").trim().toLowerCase();
    const all = data.servers || [];
    const items = query
      ? all.filter((item) => (item.name || "").toLowerCase().includes(query) ||
          (item.code || "").includes(query))
      : all;
    $("servers-count").textContent = all.length ? "(" + items.length + " из " + all.length + ")" : "";
    if (!items.length) {
      const empty = document.createElement("div");
      empty.className = "log-empty";
      empty.textContent = data.error ? "список недоступен" : "ничего не найдено";
      box.append(empty);
      return;
    }
    for (const server of items) {
      const row = document.createElement("button");
      row.type = "button";
      row.className = "server-tile" + (server.active ? " active" : "") +
        (server.status === "fail" ? " down" : "");
      const dot = document.createElement("span");
      dot.className = "server-dot";
      const name = document.createElement("span");
      name.className = "server-name";
      name.textContent = server.name || server.code;
      const code = document.createElement("span");
      code.className = "server-code mono";
      code.textContent = server.code;
      const star = document.createElement("span");
      star.className = "server-star" + (server.favorite ? " on" : "");
      star.textContent = server.favorite ? "★" : "☆";
      star.title = "в избранное";
      star.addEventListener("click", (event) => {
        event.stopPropagation();
        toggleFavorite(server.code, !server.favorite);
      });
      row.append(dot, name, code, star);
      row.addEventListener("click", () => connectServer(server));
      box.append(row);
    }
  }

  async function loadServers() {
    serversInfo("обновляю…");
    try {
      serversData = await api("/api/servers");
      renderServers();
      serversInfo(serversData.error ? "ошибка: " + serversData.error
        : "обновлено " + new Date().toLocaleTimeString("ru-RU"));
    } catch (error) {
      serversInfo("ошибка: " + error.message);
    }
  }

  async function connectServer(server) {
    if (serversBusy) return;
    serversBusy = true;
    serversInfo("переключаю на " + server.name + "… проверка до ~40 с");
    try {
      const data = await api("/api/servers/connect", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cc: server.code }),
      });
      showToast("VPN: " + data.message, "ok");
      log("VPN: " + data.message, "ok");
      await loadServers();
      await loadSplit();
    } catch (error) {
      serversInfo("ошибка: " + error.message);
      showToast(error.message, "err");
      await loadServers();
    } finally {
      serversBusy = false;
    }
  }

  // --- XRAY подписка (отдельный список серверов, не Amnezia) --------------
  let xrayData = null;
  let xrayBusy = false;

  function xrayInfo(text) {
    const el = $("xray-info");
    if (el) el.textContent = text || "—";
  }

  function renderXray() {
    const box = $("xray-servers");
    if (!box) return;
    box.replaceChildren();
    const servers = ((xrayData && xrayData.servers) || []).filter((item) => item.supported);
    if (!servers.length) {
      const empty = document.createElement("div");
      empty.className = "log-empty";
      empty.textContent = xrayData && xrayData.configured
        ? "в подписке нет поддерживаемых серверов"
        : "сохраните URL подписки, чтобы увидеть серверы";
      box.append(empty);
      return;
    }
    const activeName = xrayData && xrayData.active_name;
    const pings = (xrayData && xrayData.pings) || {};
    for (const server of servers) {
      const row = document.createElement("button");
      row.type = "button";
      row.className = "server-tile" + (server.name === activeName ? " active" : "");
      const dot = document.createElement("span");
      dot.className = "server-dot";
      const name = document.createElement("span");
      name.className = "server-name";
      const geoTxt = server.country_name
        ? ((server.flag ? server.flag + " " : "") + server.country_name).trim()
        : "";
      name.textContent = geoTxt || server.name || ("#" + server.index);
      const code = document.createElement("span");
      code.className = "server-code mono";
      const remark = geoTxt && server.name && server.name !== geoTxt
        ? (server.name + " · ")
        : "";
      if (server.link) {
        // сервер из ручной vless:// ссылки: показываем «вручную» и endpoint
        code.textContent = "вручную · " + (server.server || "") +
          (server.port ? ":" + server.port : "") + " · " + (server.transport || "");
      } else {
        code.textContent = remark + (server.transport || "");
      }
      row.title = (server.name || "") + " — " + (server.server || "") + ":" +
        (server.port || "");
      const ping = pings[String(server.index)] || pings[server.index];
      const speed = typeof server.speed_mbit === "number" ? server.speed_mbit : null;
      const pingEl = document.createElement("span");
      pingEl.className = "server-ping";
      if (ping && ping.ok) {
        pingEl.textContent = ping.ms + " мс";
        pingEl.classList.add("ok");
      } else if (ping) {
        pingEl.textContent = "нет";
        pingEl.classList.add("bad");
      } else {
        pingEl.textContent = "—";
      }
      if (speed !== null) {
        pingEl.textContent += " · " + speed + " Мбит/с";
        if (xrayData && typeof xrayData.min_speed_mbit === "number" &&
            speed < xrayData.min_speed_mbit) {
          pingEl.classList.remove("ok");
          pingEl.classList.add("bad");
        }
      }
      row.append(dot, name, code, pingEl);
      row.addEventListener("click", () => xraySwitch(server));
      box.append(row);
    }
  }

  function renderXrayHealth(health) {
    const toggle = $("xray-failover");
    if (toggle) toggle.checked = Boolean(health.enabled);
    const el = $("xray-health");
    if (!el) return;
    if (!health.enabled) {
      el.textContent = "автопереключение выключено";
      return;
    }
    const bits = ["watchdog: раз в " + (health.interval || 60) + " с"];
    if (health.fails) {
      bits.push("сбоев подряд: " + health.fails + "/" + (health.after || 2));
    }
    const last = health.last_failover;
    if (last && last.at) {
      const when = new Date(last.at * 1000).toLocaleTimeString("ru-RU");
      bits.push("авто: " + (last.from || "?") + " → " + (last.to || "?") +
        " в " + when);
    }
    if (health.last_error) bits.push("ошибка: " + health.last_error);
    el.textContent = bits.join(" · ");
  }

  async function loadXray(probe) {
    try {
      xrayData = await api("/api/xray/status" + (probe ? "?probe=1" : ""));
      renderXray();
      const refreshBtn = $("btn-xray-refresh");
      if (refreshBtn) refreshBtn.disabled = !xrayData.configured;
      const geoBtn = $("btn-xray-geo");
      if (geoBtn) geoBtn.disabled = !xrayData.configured || xrayBusy;
      const speedBtn = $("btn-xray-speed");
      if (speedBtn) {
        speedBtn.disabled = !xrayData.active_name || xrayData.transport !== "vless" ||
          xrayBusy;
      }
      const activeEl = $("xray-active");
      if (activeEl) {
        const activeName = xrayData.active_name;
        let label = activeName || "—";
        if (activeName) {
          const activeServer = (xrayData.servers || []).find(
            (item) => item.name === activeName
          );
          if (activeServer && activeServer.country_name) {
            const geo = ((activeServer.flag || "") + " " +
              activeServer.country_name).trim();
            label = geo + " (" + activeName + ")";
          }
          if (activeServer && typeof activeServer.speed_mbit === "number") {
            label += " · " + activeServer.speed_mbit + " Мбит/с";
          }
        }
        activeEl.textContent = "активный сервер: " + label;
      }
      const probeEl = $("xray-probe");
      const result = xrayData.probe;
      if (probeEl) {
        const traffic = result
          ? (result.ok ? "трафик ok" : "трафика нет (" + (result.code || "?") + ")")
          : "";
        const pingAt = xrayData.pings_at
          ? new Date(xrayData.pings_at * 1000).toLocaleTimeString("ru-RU")
          : "—";
        probeEl.textContent = (traffic ? traffic + " · " : "") + "пинги: " + pingAt;
      }
      renderXrayHealth(xrayData.health || {});
      xrayInfo(xrayData.configured
        ? "серверов: " + ((xrayData.servers || []).filter((item) => item.supported).length)
        : "URL подписки не сохранён");
    } catch (error) {
      xrayInfo("ошибка: " + error.message);
    }
  }

  let xrayTimer = null;

  function updateXrayTimer() {
    const enabled = activeTab() === "split" && !commonView && sourcePane === "xray";
    if (xrayTimer) {
      clearInterval(xrayTimer);
      xrayTimer = null;
    }
    if (enabled) xrayTimer = setInterval(() => loadXray(false), 30000);
  }

  async function xraySwitch(server) {
    if (xrayBusy) return;
    xrayBusy = true;
    xrayInfo("переключаю: " + (server.name || ("#" + server.index)) + "…");
    try {
      const data = await api("/api/xray/switch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ index: server.index }),
      });
      showToast("XRAY: " + data.message, "ok");
      log("XRAY: " + data.message, "ok");
      await loadXray(true);
      await loadSplit();
    } catch (error) {
      xrayInfo("ошибка: " + error.message);
      showToast(error.message, "err");
      await loadXray(false);
    } finally {
      xrayBusy = false;
    }
  }

  async function saveXraySub() {
    const input = $("xray-sub-url");
    const url = (input && input.value ? input.value : "").trim();
    if (!url) {
      xrayInfo("вставьте URL подписки");
      return;
    }
    if (xrayBusy) return;
    xrayBusy = true;
    xrayInfo("читаю подписку…");
    try {
      await api("/api/xray/subscription", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      if (input) input.value = "";
      showToast("XRAY: подписка сохранена", "ok");
      log("XRAY: подписка сохранена", "ok");
      await loadXray(false);
    } catch (error) {
      xrayInfo("ошибка: " + error.message);
      showToast(error.message, "err");
    } finally {
      xrayBusy = false;
    }
  }

  async function refreshXrayList() {
    if (xrayBusy) return;
    xrayBusy = true;
    xrayInfo("обновляю список…");
    try {
      await api("/api/xray/refresh", { method: "POST" });
      await loadXray(false);
      showToast("XRAY: список обновлён", "ok");
    } catch (error) {
      xrayInfo("ошибка: " + error.message);
      showToast(error.message, "err");
    } finally {
      xrayBusy = false;
    }
  }

  async function detectXrayCountries() {
    if (xrayBusy) return;
    const confirmed = await confirmDialog(
      "Определить страны выхода? Панель по очереди переключится на каждый " +
      "сервер подписки и проверит внешний IP. Это займёт 1–3 минуты, " +
      "интернет будет коротко прерываться. В конце вернётся прежний сервер.",
      { okLabel: "Определить" }
    );
    if (!confirmed) return;
    xrayBusy = true;
    xrayInfo("определяю страны выхода… 1–3 мин, не закрывай страницу");
    const geoBtn = $("btn-xray-geo");
    if (geoBtn) geoBtn.disabled = true;
    try {
      await api("/api/xray/geo", { method: "POST" });
      await loadXray(true);
      showToast("XRAY: страны определены", "ok");
      log("XRAY: страны выхода определены", "ok");
    } catch (error) {
      xrayInfo("ошибка: " + error.message);
      showToast(error.message, "err");
    } finally {
      xrayBusy = false;
      if (geoBtn) geoBtn.disabled = false;
    }
  }

  async function xraySpeed() {
    if (xrayBusy) return;
    if (!xrayData || !xrayData.active_name) {
      showToast("сначала выберите активный сервер", "err");
      return;
    }
    xrayBusy = true;
    const speedBtn = $("btn-xray-speed");
    if (speedBtn) speedBtn.disabled = true;
    xrayInfo("замеряю скорость активного сервера…");
    try {
      const result = await api("/api/xray/speed", { method: "POST" });
      const mbit = typeof result.mbit === "number" ? result.mbit : null;
      const text = mbit === null
        ? "скорость не измерена"
        : mbit + " Мбит/с";
      xrayInfo(result.name + ": " + text);
      showToast("XRAY: " + result.name + " — " + text, result.ok ? "ok" : "err");
      await loadXray(false);
    } catch (error) {
      xrayInfo("ошибка: " + error.message);
      showToast(error.message, "err");
    } finally {
      xrayBusy = false;
      if (speedBtn) speedBtn.disabled = false;
    }
  }

  async function xrayOff() {
    if (xrayBusy) return;
    xrayBusy = true;
    xrayInfo("возвращаю AmneziaWG…");
    try {
      await api("/api/xray/off", { method: "POST" });
      showToast("XRAY: возврат на AmneziaWG", "ok");
      log("XRAY: транспорт AmneziaWG", "ok");
      await loadXray(true);
      await loadServers();
      await loadSplit();
    } catch (error) {
      xrayInfo("ошибка: " + error.message);
      showToast(error.message, "err");
    } finally {
      xrayBusy = false;
    }
  }

  async function importXrayLink() {
    const input = $("xray-link");
    const link = (input && input.value ? input.value : "").trim();
    if (!link) {
      xrayInfo("вставьте vless:// ссылку");
      return;
    }
    if (xrayBusy) return;
    xrayBusy = true;
    xrayInfo("подключаю по ссылке… до ~40 с");
    try {
      const data = await api("/api/xray/import", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ link }),
      });
      showToast("XRAY: " + data.message, "ok");
      log("XRAY: " + data.message, "ok");
      if (input) input.value = "";
      await loadXray(true);
      await loadSplit();
    } catch (error) {
      xrayInfo("ошибка: " + error.message);
      showToast(error.message, "err");
    } finally {
      xrayBusy = false;
    }
  }

  async function toggleFavorite(cc, on) {
    try {
      await api("/api/servers/favorite", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cc, favorite: on }),
      });
      await loadServers();
    } catch (error) {
      serversInfo("ошибка: " + error.message);
    }
  }

  $("btn-servers-refresh").addEventListener("click", loadServers);
  $("servers-search").addEventListener("input", renderServers);
  $("btn-vpn-settings-save").addEventListener("click", saveVpnSettings);
  $("btn-vpn-servers-refresh").addEventListener("click", loadVpnRegistry);
  $("btn-vpn-sub-add").addEventListener("click", addVpnSubscription);
  $("btn-vpn-link-add").addEventListener("click", addVpnLink);
  $("btn-vpn-ping").addEventListener("click", pingVpnServers);
  $("btn-vpn-speed").addEventListener("click", measureVpnSpeed);
  $("btn-vpn-geo").addEventListener("click", detectVpnCountries);
  $("vpn-failover").addEventListener("change", toggleVpnFailover);
  document.querySelectorAll("[data-vpn-level]").forEach((btn) => {
    btn.addEventListener("click", () => selectSource(btn.dataset.vpnLevel));
  });
  document.querySelectorAll("[data-amnezia-view]").forEach((btn) => {
    btn.addEventListener("click", () => selectAmneziaView(btn.dataset.amneziaView));
  });
  $("btn-xray-save").addEventListener("click", saveXraySub);
  $("btn-xray-refresh").addEventListener("click", refreshXrayList);
  $("btn-xray-geo").addEventListener("click", detectXrayCountries);
  $("btn-xray-speed").addEventListener("click", xraySpeed);
  $("xray-failover").addEventListener("change", async () => {
    const enabled = $("xray-failover").checked;
    try {
      const data = await api("/api/xray/health", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled }),
      });
      renderXrayHealth(data);
      showToast("XRAY: автопереключение " + (enabled ? "включено" : "выключено"),
        "ok");
    } catch (error) {
      $("xray-failover").checked = !enabled;
      showToast(error.message, "err");
    }
  });
  $("btn-xray-off").addEventListener("click", xrayOff);
  $("btn-xray-import").addEventListener("click", importXrayLink);
  $("xray-sub-url").addEventListener("keydown", (event) => {
    if (event.key === "Enter") saveXraySub();
  });
  $("xray-link").addEventListener("keydown", (event) => {
    if (event.key === "Enter") importXrayLink();
  });
  $("split-log-auto").addEventListener("change", updateSplitLogTimer);
  splitLoaded = false;
  const origShowTab = showTab;
  showTab = function (name) {
    origShowTab(name);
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
    updateXrayTimer();
  };

  // --- версии движков (zapret2/AWG/VLESS) в шапке ------------------------

  async function loadAwgVersions() {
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

  async function loadXrayVersions() {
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

// --- Amnezia Premium: ключ и слоты -------------------------------------

  let premiumLoaded = false;

  function premiumSetInfo(text) {
    $("premium-info").textContent = text || "";
  }

  function premiumStatusText(data) {
    if (!data.configured) return "ключ не задан";
    const account = data.account;
    const bits = ["ключ сохранён"];
    if (account) {
      bits.push((account.devices ?? "?") + "/" + (account.max_devices ?? "?") + " слотов");
      const countries = (account.countries || []).length;
      if (countries) bits.push(countries + " стран");
      if (account.subscription_end) {
        bits.push("до " + account.subscription_end.slice(0, 10));
      }
    }
    return bits.join(" · ");
  }

  function renderPremiumCountries(account) {
    const box = $("premium-countries");
    const list = $("premium-country-list");
    const countries = (account && account.countries) || [];
    list.replaceChildren();
    if (!countries.length) {
      box.hidden = true;
      return;
    }
    const inSlots = new Set(((account && account.slots) || []).map((slot) => slot.country));
    for (const country of countries) {
      const chip = document.createElement("span");
      chip.className = "premium-country" + (inSlots.has(country.code) ? " slot" : "");
      chip.textContent = country.name || country.code || "?";
      chip.title = (country.code || "") +
        (country.protocols && country.protocols.length ? " · " + country.protocols.join("/") : "");
      list.append(chip);
    }
    $("premium-countries-summary").textContent = "страны подписки: " + countries.length;
    box.hidden = false;
  }

  function renderPremium(account) {
    const box = $("premium-slots");
    box.replaceChildren();
    const slots = (account && account.slots) || [];
    if (!slots.length) {
      box.hidden = true;
      return;
    }
    const table = document.createElement("table");
    const head = document.createElement("tr");
    for (const title of ["страна", "тип", "выдан", "uuid"]) {
      const th = document.createElement("th");
      th.textContent = title;
      head.append(th);
    }
    table.append(head);
    for (const slot of slots) {
      const tr = document.createElement("tr");
      const values = [
        slot.country || "—",
        slot.type === "country_config" ? "native" : "gateway",
        (slot.last_downloaded || "").slice(0, 10),
        (slot.uuid || "").slice(0, 8),
      ];
      for (const value of values) {
        const td = document.createElement("td");
        td.textContent = value;
        tr.append(td);
      }
      table.append(tr);
    }
    box.append(table);
    box.hidden = false;
  }

  async function loadPremium(refresh = false) {
    try {
      const data = await api("/api/premium/status" + (refresh ? "?refresh=true" : ""));
      $("premium-status").textContent = premiumStatusText(data);
      renderPremium(data.account);
      renderPremiumCountries(data.account);
      if (data.error) {
        premiumSetInfo("ошибка: " + data.error);
      } else if (!data.configured) {
        premiumSetInfo("вставьте ключ vpn:// из backup AmneziaVPN");
      } else {
        premiumSetInfo("");
      }
    } catch (error) {
      $("premium-status").textContent = "недоступно";
      premiumSetInfo("ошибка: " + error.message);
    }
  }

  $("btn-premium-save").addEventListener("click", async () => {
    const key = $("premium-key").value.trim();
    if (!key) {
      premiumSetInfo("вставьте ключ vpn://");
      return;
    }
    $("btn-premium-save").disabled = true;
    premiumSetInfo("проверяю ключ через gateway…");
    try {
      const data = await api("/api/premium/key", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ key }),
      });
      $("premium-key").value = "";
      $("premium-status").textContent = premiumStatusText({
        configured: true,
        account: data.account,
      });
      renderPremium(data.account);
      renderPremiumCountries(data.account);
      premiumSetInfo("ключ сохранён и проверен");
      log("Amnezia Premium: ключ сохранён", "ok");
    } catch (error) {
      premiumSetInfo("ошибка: " + error.message);
    } finally {
      $("btn-premium-save").disabled = false;
    }
  });

  $("btn-premium-check").addEventListener("click", async () => {
    $("btn-premium-check").disabled = true;
    premiumSetInfo("запрашиваю gateway…");
    await loadPremium(true);
    premiumSetInfo("проверено");
    $("btn-premium-check").disabled = false;
  });

  // --- единый центр обновлений: проект, zapret2, AWG, VLESS --------------
  let upgradesData = null;
  let upgradesTimer = null;
  let upgradesBusy = false;
  let upgradesChecking = false;
  let upgradesReloadTimer = null;
  // Отметка последнего обработанного завершения: версии в шапке обновляем
  // один раз на каждое завершённое обновление, без перезагрузки страницы.
  let upgradesFinishedSeen = null;

  function upgradesInfo(text) {
    const el = $("upgrades-info");
    if (el) el.textContent = text || "—";
  }

  function upgradesStatusText(text) {
    const el = $("upgrades-status");
    if (el) el.textContent = text || "";
  }

  function formatUpgradeLogLine(line) {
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

  function formatUpgradeLog(lines) {
    return (lines || []).map(formatUpgradeLogLine).join("\n");
  }

  async function refreshUpgradesLog() {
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

  function setUpgradesCheckBusy(busy) {
    const btn = $("btn-upgrades-check");
    if (!btn) return;
    btn.disabled = busy;
    btn.textContent = busy ? "Проверяю…" : "Проверить";
  }

  function upgradesInfoText(data) {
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

  function upgradesChecks() {
    return Array.from(document.querySelectorAll("#upgrades-list input[type=checkbox]"));
  }

  function updateUpgradesApply() {
    const btn = $("btn-upgrades-apply");
    if (!btn) return;
    btn.disabled = upgradesBusy || !upgradesChecks().some((cb) => cb.checked);
  }

  function makeBadge(text, cls) {
    const badge = document.createElement("span");
    badge.className = "upg-badge " + cls;
    badge.textContent = text;
    return badge;
  }

  function renderUpgrades(live) {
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

  async function checkUpgrades(force = false) {
    if (upgradesChecking || upgradesBusy) return;
    upgradesChecking = true;
    setUpgradesCheckBusy(true);
    upgradesInfo(force ? "проверяю GitHub (свежая проверка)…" : "проверяю GitHub…");
    const logPoller = setInterval(refreshUpgradesLog, 800);
    try {
      upgradesData = await api("/api/upgrades/check" + (force ? "?refresh=1" : ""));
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
    }
  }

  function stopUpgradesPoll() {
    if (upgradesTimer) {
      clearInterval(upgradesTimer);
      upgradesTimer = null;
    }
  }

  function waitPanelReload() {
    if (upgradesReloadTimer) return;
    const started = Date.now();
    upgradesReloadTimer = setInterval(async () => {
      // старую панель не перезагружаем: ждём, пока новая поднимется и сбросит
      // project_update (иначе окно обновлений будет открываться по кругу)
      if (Date.now() - started > 15 * 60 * 1000) {
        clearInterval(upgradesReloadTimer);
        upgradesReloadTimer = null;
        upgradesStatusText(
          "панель не перезапустилась за 15 минут — проверьте журнал обновления"
        );
        return;
      }
      let state;
      try {
        state = await api("/api/upgrades/status");
      } catch (error) {
        return; // панель перезапускается
      }
      if (state && state.project_update) return;
      clearInterval(upgradesReloadTimer);
      upgradesReloadTimer = null;
      setTimeout(() => location.reload(), 800);
    }, 3000);
  }

  async function loadUpgradesStatus() {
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

  async function refreshAfterUpgrade() {
    await Promise.allSettled([loadVersion(), loadAwgVersions(), loadXrayVersions()]);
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
  }

  async function applyUpgrades() {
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

  function openUpgrades() {
    $("upgrades-overlay").classList.remove("hidden");
    upgradesStatusText("");
    renderUpgrades();
    loadUpgradesStatus();
    // При каждом открытии — свежая проверка GitHub (сервер кэширует
    // результат на 30 с и явно сообщает, если показан кэш).
    checkUpgrades(true);
  }

  function closeUpgrades() {
    $("upgrades-overlay").classList.add("hidden");
    stopUpgradesPoll();
  }

  $("btn-upgrades").addEventListener("click", openUpgrades);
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

  // если панель перезапустилась во время обновления проекта — показать прогресс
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
})();
