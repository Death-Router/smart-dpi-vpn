// presets.js — часть фронтенда Smart DPI VPN (ES-модуль; импортируется из wire.js и других модулей).
// --- пресеты ---------------------------------------------------------

import { loadConfig, loadSchema, schemaData } from "./config.js";
import {
  $, api, applyButtons, authOverride, busy, canSwitchInlineView, configLoaded,
  confirmDialog, invalidateRefresh, lastState, log, promptDialog, renderStatus,
  setBusy, showInlineView, showToast,
} from "./core.js";
import { dangerIconButton, iconButton } from "./strategies.js";

export let presetData = { presets: [], sets: [], active: null, data_root: "" };

export let presetView = "list";

export let presetFilter = "";

export function setPresetFilter(value) {
    presetFilter = value;
  }

export let presetSetFilter = null;

export let presetDuplicatesOnly = false;

export let presetBusy = false;

export let presetPreview = null;

export let presetEditName = null;

export let presetEditSet = "local";

export let presetEditOriginal = "";

export function setPresetStatus(text) {
    $("preset-status").textContent = text;
  }

export function setPresetToolbarStatus(text) {
    $("preset-toolbar-status").textContent = text;
  }

export function setOfPreset(preset) {
    return preset.set || "local";
  }

export function setTitleOf(setId) {
    const found = (presetData.sets || []).find((item) => item.id === setId);
    if (found) return found.title;
    return setId === "local" ? "Локальные" : setId;
  }

export function updatePresetHeader() {
    const count = presetData.presets.length;
    $("preset-subtitle").textContent =
      (presetData.data_root || "") +
      " · " +
      count +
      " пресетов" +
      (presetData.active ? " · активный: " + presetData.active : "");
    $("preset-count-badge").textContent = count ? "(" + count + ")" : "";
  }

export function presetDuplicateStats() {
    const byHash = new Map();
    let presets = 0;
    for (const preset of (presetData.presets || [])) {
      if ((preset.duplicate_count || 0) <= 0) continue;
      presets += 1;
      const key =
        preset.content_hash || preset.id || (setOfPreset(preset) + "/" + preset.name);
      byHash.set(key, (byHash.get(key) || 0) + 1);
    }
    let extra = 0;
    for (const count of byHash.values()) extra += Math.max(0, count - 1);
    return { presets, groups: byHash.size, extra };
  }

export function updatePresetDuplicatesButton() {
    const button = $("btn-preset-duplicates");
    if (!button) return;
    const stats = presetDuplicateStats();
    button.textContent = "Дубликаты: " + stats.presets;
    button.classList.toggle("apply", presetDuplicatesOnly);
    button.setAttribute("aria-pressed", presetDuplicatesOnly ? "true" : "false");
    button.disabled = stats.presets === 0 && !presetDuplicatesOnly;
    button.title = stats.presets
      ? "Показать только пресеты с дублями: " + stats.presets +
        " шт. в " + stats.groups + " группах (лишних копий: " + stats.extra + ")"
      : "Дубликатов пресетов нет";
  }

export function togglePresetDuplicates() {
    presetDuplicatesOnly = !presetDuplicatesOnly;
    if (presetView !== "list") presetView = "list";
    renderPresetModal();
  }

export function renderPresetTabs() {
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

export function presetEditDirty() {
    if (presetView !== "edit") return false;
    const textarea = $("preset-content");
    return Boolean(textarea && textarea.value !== presetEditOriginal);
  }

export function renderPresetList() {
    const body = $("preset-body");
    body.innerHTML = "";
    const query = presetFilter.trim().toLowerCase();
    const visible = presetData.presets.filter(
      (preset) =>
        (!presetSetFilter || setOfPreset(preset) === presetSetFilter) &&
        (!presetDuplicatesOnly || (preset.duplicate_count || 0) > 0) &&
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
        empty.textContent = query
          ? "Ничего не найдено"
          : (presetDuplicatesOnly ? "Дубликатов нет" : "Пресетов пока нет");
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
      const add = (text, cls, title) => {
        const span = document.createElement("span");
        span.className = "pill" + (cls ? " " + cls : "");
        span.textContent = text;
        if (title) span.title = title;
        badges.append(span);
      };
      if (!presetSetFilter) add(setOfPreset(preset), "blue");
      add(preset.strategies + " стратегий");
      const dupCount = Number(preset.duplicate_count || 0);
      if (dupCount > 0) {
        const otherIds = (preset.duplicate_ids || []).join(", ");
        add(
          "дубль ×" + (dupCount + 1),
          "amber",
          otherIds ? "Тот же пресет: " + otherIds : "Дубликат пресета"
        );
      }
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
        dangerIconButton("Удалить", () =>
          deletePreset(preset.name, setOfPreset(preset))
        )
      );

      row.append(main, actions);
      list.append(row);
    }
    body.append(list);
  }

export function renderPresetPreview() {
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

export function renderPresetEdit() {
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

export function renderPresetModal() {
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
    updatePresetDuplicatesButton();
  }

export async function loadPresets(nested = false) {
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
      presetDuplicatesOnly = false;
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

export async function openPresetModal() {
    if (!(await canSwitchInlineView("preset-view"))) return;
    showInlineView("preset-view");
    $("preset-body").textContent = "загрузка…";
    await loadPresets();
  }

export async function closePresetModal() {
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

export async function previewPreset(name, set = "local") {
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

export async function applyPreset(name, restart, set = "local") {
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
      invalidateRefresh();
      setBusy(true);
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
        setBusy(false);
        applyButtons(lastState);
      }
    }
  }

export async function editPreset(name, set = "local") {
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

export async function savePresetEdit() {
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

export async function copyPreset(name, set = "local") {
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

export async function deletePreset(name, set = "local") {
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

export function applyPresetImportResult(data, label) {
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

export let netRunning = false;

export const netSelected = new Set();

export function resetNetProgress() {
    $("progress-bar").style.width = "0%";
    $("progress-bar").classList.remove("indeterminate");
    $("progress-track").setAttribute("aria-valuenow", "0");
    $("progress-meta").textContent = "готово к работе";
    $("progress-steps").innerHTML = "";
  }

export function setProgress(percent, label) {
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

export function progressLog(message, kind = "info") {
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

export function setNetRunning(value) {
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

export function updateNetOverwriteHint() {
    const box = $("net-overwrite");
    const hint = $("net-overwrite-hint");
    if (!box || !hint) return;
    const enabled = box.checked;
    hint.classList.toggle("on", enabled);
    hint.textContent = enabled
      ? "обновляются только более новые версии внутри каждого набора"
      : "существующие пресеты в наборе пропускаются, добавляются только новые";
  }

export function renderNetSources() {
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

export function openNetDialog() {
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

export function closeNetDialog() {
    if (netRunning) return;
    $("net-update-overlay").classList.add("hidden");
  }

export async function streamPresetTask(path, body, onProgress) {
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

export async function importNetZip(file) {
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

export async function importNetGithub() {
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
