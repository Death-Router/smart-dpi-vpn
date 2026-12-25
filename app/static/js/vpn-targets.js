// vpn-targets.js — часть фронтенда Smart DPI VPN (ES-модуль; импортируется из wire.js и других модулей).
// --- VPN-цели / безнадёжные (данные VPN-ядра) ---------------------------

import { $, api, confirmDialog, log, showToast } from "./core.js";
import { dangerIconButton } from "./strategies.js";
import { loadServices } from "./system.js";
import {
  commonView, loadSplit, selectCommonView, selectSource, sourcePane,
} from "./vpn-core.js";
import { loadVpnRegistry } from "./vpn-servers.js";
import { loadVpnSettings } from "./vpn-settings.js";

export let vpnListsData = null;

export function fmtVpnTtl(sec) {
    const s = Math.max(0, Number(sec) || 0);
    if (s <= 0) return "истёк";
    if (s >= 3600) {
      const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
      return "осталось " + h + " ч" + (m ? " " + m + " мин" : "");
    }
    return "осталось " + Math.max(1, Math.round(s / 60)) + " мин";
  }

export function vpnListItem(value, badgeText, badgeClass, hint, removeList) {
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
      const btn = dangerIconButton(
        "Удалить из списка VPN-ядра",
        () => removeVpnListEntry(removeList, value)
      );
      row.append(btn);
    }
    return row;
  }

export function emptyNote(text) {
    const el = document.createElement("div");
    el.className = "log-empty";
    el.textContent = text;
    return el;
  }

export function renderVpnLists(data) {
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

export async function loadVpnLists() {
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

export async function removeVpnListEntry(listName, value) {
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

export async function clearVpnHopeless() {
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

export async function clearVpnTargets() {
    const ok = await confirmDialog("Очистить все автоматические VPN-цели (learned-домены и learned-IP)?\n\nRelay снова будет проверять их напрямую и учить заново при необходимости. Ручные списки не затрагиваются.", {
      title: "Очистка VPN-целей",
      danger: true,
    });
    if (!ok) return;
    try {
      let data = await api("/api/vpn/lists/clear", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ list: "learned" }),
      });
      data = await api("/api/vpn/lists/clear", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ list: "learned_ips" }),
      });
      if (data.lists) renderVpnLists(data.lists);
      showToast("VPN-цели очищены", "ok");
      log("VPN-цели: очищены learned и learned_ips", "ok");
      loadSplit();
      loadServices();
    } catch (error) {
      showToast(error.message, "err");
    }
  }

export async function saveVpnManual() {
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

export async function loadHopelessText() {
    try {
      const data = await api("/api/split/hopeless");
      $("split-hopeless-text").value = data.text;
      $("btn-split-hopeless-save").disabled = false;
    } catch (error) {
      showToast(error.message, "err");
    }
  }

export async function saveHopeless() {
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

export function refreshSplitPane() {
    if (commonView) selectCommonView(commonView);
    else if (sourcePane === "servers") loadVpnRegistry();
    else if (sourcePane === "settings") loadVpnSettings();
    else selectSource("settings");
  }

// общие слушатели подвкладок Smart VPN и VPN-серверов
