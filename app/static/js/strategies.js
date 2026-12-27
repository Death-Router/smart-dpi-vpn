// strategies.js — часть фронтенда Smart DPI VPN (ES-модуль; импортируется из wire.js и других модулей).
// --- стратегии -------------------------------------------------------

import { loadConfig, loadSchema, schemaData } from "./config.js";
import {
  $, api, applyButtons, busy, canSwitchInlineView, confirmDialog, hideInlineView,
  invalidateRefresh, lastState, log, renderStatus, setBusy, showInlineView,
  showToast,
} from "./core.js";

export let strategyData = null;

export let strategyDraft = [];

export let strategyGlobals = [];

export let strategyPorts = null;

export let strategyBaseline = "";

export let strategyView = "list";

export let strategyEditIndex = -1;

export let strategyFilter = "";

export function setStrategyFilter(value) {
    strategyFilter = value;
  }

export let strategyBusy = false;

export let strategyImportPreview = null;

export function strategySnapshot() {
    return JSON.stringify({
      g: strategyGlobals,
      s: strategyDraft.map((item) => ({ name: item.name, lines: item.lines })),
      p: strategyPorts,
    });
  }

export function strategyDirty() {
    return strategySnapshot() !== strategyBaseline;
  }

export function setStrategyStatus(text) {
    $("strategy-status").textContent = text;
  }

export function updateStrategyFooter() {
    const dirty = strategyDirty();
    const valid = strategyDraft.length > 0;
    $("btn-strategy-save").disabled = strategyBusy || !dirty || !valid;
    $("btn-strategy-apply").disabled = strategyBusy || !dirty || !valid;
    $("btn-strategy-reload").disabled = strategyBusy || !dirty;
    if (strategyData) {
      const backend = strategyData.backend === "sqlite" ? " · SQLite" : "";
      $("strategy-subtitle").textContent =
        (strategyData.path || "") +
        " · " +
        strategyDraft.length +
        " стратегий" +
        backend +
        (strategyData.validation_available
          ? " · dry-run доступен"
          : " · dry-run недоступен");
    }
    $("strategy-count-badge").textContent = strategyDraft.length
      ? "(" + strategyDraft.length + ")"
      : "";
  }

export function markStrategyDirty() {
    updateStrategyFooter();
    setStrategyStatus(
      strategyDirty() ? "есть несохранённые изменения" : "изменений нет"
    );
  }

export function summarizeLines(lines) {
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

export function badgeRow(lines) {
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

export function iconButton(label, title, handler, disabled) {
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

export function dangerIconButton(title, handler) {
    const button = iconButton("✕", title, handler);
    button.classList.add("danger");
    return button;
  }

export function renderStrategyList() {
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
        dangerIconButton("Удалить", () => deleteStrategy(index))
      );

      row.append(indexEl, main, actions);
      list.append(row);
    }
    body.append(list);
  }

export function moveStrategy(index, delta) {
    const target = index + delta;
    if (target < 0 || target >= strategyDraft.length) return;
    [strategyDraft[index], strategyDraft[target]] = [
      strategyDraft[target],
      strategyDraft[index],
    ];
    markStrategyDirty();
    renderStrategyList();
  }

export function copyStrategy(index) {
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

export async function deleteStrategy(index) {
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

export function createStrategy() {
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

export function strategyLinesWithoutName(lines) {
    return lines.filter((line) => !line.trim().startsWith("--name="));
  }

export function getStrategyEditValue() {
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

export function validateStrategyEdit(name, lines) {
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

export function setStrategyCheckStatus(text) {
    const element = $("strategy-check-status");
    if (element) element.textContent = text;
  }

export function applyStrategyEdit() {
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

export async function checkStrategyEdit() {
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

export function renderStrategyEdit() {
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

export function renderStrategyImport() {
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

export function renderStrategy() {
    $("strategy-toolbar").style.display =
      strategyView === "edit" ? "none" : "";
    if (strategyView === "edit") renderStrategyEdit();
    else if (strategyView === "import") renderStrategyImport();
    else renderStrategyList();
    updateStrategyFooter();
  }

export async function loadStrategies() {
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

export async function openStrategyModal() {
    if (!(await canSwitchInlineView("strategy-view"))) return;
    showInlineView("strategy-view");
    $("strategy-body").textContent = "загрузка…";
    await loadStrategies();
  }

export function strategyEditFormChanged() {
    if (strategyView !== "edit") return false;
    const item = strategyDraft[strategyEditIndex];
    if (!item) return false;
    const { name, lines } = getStrategyEditValue();
    const baseLines = strategyLinesWithoutName(item.lines);
    return (
      name !== item.name || JSON.stringify(lines) !== JSON.stringify(baseLines)
    );
  }

export async function closeStrategyModal() {
    if (
      (strategyDirty() || strategyEditFormChanged()) &&
      !(await confirmDialog("Закрыть без сохранения изменений?", {
        title: "Несохранённые изменения",
        danger: true,
      }))
    ) {
      return;
    }
    hideInlineView("strategy-view");
  }

export async function reloadStrategies() {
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

export async function saveStrategies(restart) {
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
      invalidateRefresh();
      setBusy(true);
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
        setBusy(false);
        applyButtons(lastState);
      }
      updateStrategyFooter();
    }
  }

export async function uploadStrategyPreset(file) {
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

export function setupStrategyDrop(element) {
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
