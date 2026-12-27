// lists.js — часть фронтенда Smart DPI VPN (ES-модуль; импортируется из wire.js и других модулей).
// --- списки ----------------------------------------------------------

import {
  $, api, applyButtons, busy, canSwitchInlineView, confirmDialog, hideInlineView,
  invalidateRefresh, lastState, log, promptDialog, renderStatus, setBusy,
  showInlineView,
} from "./core.js";
import { dangerIconButton, iconButton } from "./strategies.js";

export let listData = { lists: [], data_root: "" };

export let listView = "list";

export let listFilter = "";

export function setListFilter(value) {
    listFilter = value;
  }

export let listBusy = false;

export let listEditName = null;

export let listEditOriginal = "";

export let listEditMeta = null;

export let listValidation = null;

export function setListStatus(text) {
    $("list-status").textContent = text;
  }

export function setListToolbarStatus(text) {
    $("list-toolbar-status").textContent = text;
  }

export function formatListSize(bytes) {
    if (bytes < 1024) return bytes + " Б";
    if (bytes < 1048576) return (bytes / 1024).toFixed(1) + " КБ";
    return (bytes / 1048576).toFixed(1) + " МБ";
  }

export function listTypeLabel(type) {
    return (
      {
        hostlist: "домены",
        ipset: "IP/CIDR",
        mixed: "смешанный",
        empty: "пустой",
      }[type] || type || "—"
    );
  }

export function updateListHeader() {
    const count = listData.lists.length;
    const backend = listData.backend === "sqlite" ? " · SQLite" : "";
    $("list-subtitle").textContent =
      (listData.data_root || "") + " · " + count + " списков" + backend;
    $("list-count-badge").textContent = count ? "(" + count + ")" : "";
  }

export function listEditDirty() {
    if (listView !== "edit") return false;
    const textarea = $("list-content");
    return Boolean(textarea && textarea.value !== listEditOriginal);
  }

export function renderListValidation(validation) {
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

export function renderListList() {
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
        dangerIconButton("Удалить", () => deleteList(item.name))
      );

      row.append(main, actions);
      list.append(row);
    }
    body.append(list);
  }

export function renderListEdit() {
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

export function renderListModal() {
    $("list-toolbar").style.display = listView === "edit" ? "none" : "";
    if (listView === "edit") renderListEdit();
    else renderListList();
    updateListHeader();
  }

export async function loadLists(nested = false) {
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

export async function openListModal() {
    if (!(await canSwitchInlineView("list-view"))) return;
    showInlineView("list-view");
    $("list-body").textContent = "загрузка…";
    await loadLists();
  }

export async function closeListModal() {
    if (
      listEditDirty() &&
      !(await confirmDialog("Закрыть без сохранения изменений?", {
        title: "Несохранённые изменения",
        danger: true,
      }))
    ) {
      return;
    }
    hideInlineView("list-view");
  }

export async function openListEdit(name, nested = false) {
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

export async function validateListEdit(preserveStatus = false) {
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

export async function saveListEdit(restart) {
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
      invalidateRefresh();
      setBusy(true);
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
        setBusy(false);
        applyButtons(lastState);
      }
    }
  }

export async function createList() {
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

export async function copyList(name) {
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

export async function deleteList(name) {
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
