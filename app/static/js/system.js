// system.js — часть фронтенда Smart DPI VPN (ES-модуль; импортируется из wire.js и других модулей).
// --- смена пароля ----------------------------------------------------

import {
  $, api, confirmDialog, encodeBasicAuth, log, setAuthOverride, showToast,
  versionData,
} from "./core.js";
import { loadSplit } from "./vpn-core.js";
import { loadVpnRegistry } from "./vpn-servers.js";

export let passwordPrevFocus = null;

export function setPasswordError(message) {
    const box = $("pw-error");
    if (!box) return;
    box.textContent = message || "";
    box.classList.toggle("hidden", !message);
  }

export function setPasswordVisibility(visible) {
    const type = visible ? "text" : "password";
    for (const id of ["pw-current", "pw-new", "pw-confirm"]) {
      const input = $(id);
      if (input) input.type = type;
    }
  }

export function openPasswordModal() {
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

export function closePasswordModal() {
    $("password-overlay").classList.add("hidden");
    setPasswordVisibility(false);
    if (passwordPrevFocus && document.contains(passwordPrevFocus)) {
      passwordPrevFocus.focus();
    }
    passwordPrevFocus = null;
  }

export async function submitPasswordChange(event) {
    event.preventDefault();
    const currentPassword = $("pw-current").value;
    const newPassword = $("pw-new").value;
    const confirmPassword = $("pw-confirm").value;

    if (!currentPassword) {
      setPasswordError("Введите текущий пароль");
      $("pw-current").focus();
      return;
    }
    if (newPassword.length < 12 || newPassword.length > 128) {
      setPasswordError("Новый пароль должен быть от 12 до 128 символов");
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
      const override = encodeBasicAuth(user, newPassword);
      setAuthOverride(override);
      try {
        sessionStorage.setItem("z2w_auth", override);
      } catch (error) {
        // sessionStorage может быть недоступен в приватном режиме.
      }
      fetch("/", {
        cache: "no-store",
        headers: { Authorization: override },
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

// --- запуск ----------------------------------------------------------

// --- Панель статуса служб ----------------------------------------------

export let servicesLoaded = false;

// Открытый <select> стран нельзя трогать: любое перемещение/пересборка

// его узла или родителя закрывает native-dropdown. Поэтому:

//  - список служб пересобирается только при реальном изменении состояния;

//  - если он изменился, пока список открыт, пересборка ждёт закрытия.

export let splitSelectOpen = false;

export let servicesGroupsSig = "";

export let pendingServicesData = null;

// Сколько хостов маршрутизируется в VPN (из /api/split/status), для панели.

export let splitVpnHosts = null;

export function vpnHostsText() {
    if (splitVpnHosts === null) return "—";
    const n = splitVpnHosts;
    const word = n % 10 === 1 && n % 100 !== 11
      ? "хост"
      : (n % 10 >= 2 && n % 10 <= 4 && (n % 100 < 10 || n % 100 >= 20))
        ? "хоста"
        : "хостов";
    return n + " " + word;
  }

export function updateVpnHostsCell() {
    const cell = document.getElementById("svc-vpn-hosts");
    if (!cell) return;
    const value = cell.querySelector(".svc-info-value");
    if (value) value.textContent = vpnHostsText();
  }

export async function loadServices() {
    try {
      const data = await api("/api/services");
      renderServices(data);
      $("services-status").textContent =
        "обновлено " + new Date().toLocaleTimeString("ru-RU");
    } catch (error) {
      $("services-status").textContent = "ошибка: " + error.message;
    }
  }

export function servicesSignature(data) {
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

export function renderIndicators(items) {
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

export function badgeEl(state, label) {
    const badge = document.createElement("span");
    badge.className = "badge " + (state || "unknown");
    const dot = document.createElement("span");
    dot.className = "dot";
    const text = document.createElement("span");
    text.textContent = label || state || "—";
    badge.append(dot, text);
    return badge;
  }

export function vpnFlatRow(state, stateLabel, name, desc) {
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

export function renderVpnCore(core) {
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

export function renderServices(data) {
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

export function renderServiceRow(item) {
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

export async function serviceAction(unit, action) {
    if (action === "stop") {
      let message = "Остановить " + unit + "?";
      if (unit === "vless-client") {
        message += "\n\nVLESS-транспорт оборвётся; вернуть — кнопкой «Старт» " +
          "или выбором сервера в Smart VPN → Серверы.";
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

export async function restoreInternet() {
    const ok = await confirmDialog(
      "Аварийно восстановить штатный интернет?\n\nБудут остановлены retry-relay, VPN-туннель (VLESS/AWG) и VPN-ядро, сняты перехват и удержание (vpn_hold), очищена table 100. Zapret2, DNS и панель продолжат работать. Настройки, списки и серверы не удаляются. VPN-цели временно перестанут работать.",
      { title: "Восстановить штатный интернет", danger: true }
    );
    if (!ok) return;
    const btn = $("btn-restore-internet");
    if (btn) { btn.disabled = true; btn.textContent = "Восстанавливаю…"; }
    try {
      const data = await api("/api/vpn/restore-internet", { method: "POST" });
      showToast(data.message || "Штатный интернет восстановлен", "ok");
      if (typeof log === "function") log("Штатный интернет восстановлен: " + (data.message || ""), "ok");
      await loadServices();
      loadSplit();
      if (typeof loadVpnRegistry === "function") loadVpnRegistry();
    } catch (error) {
      showToast(error.message, "err");
      if (typeof log === "function") log("Восстановление интернета: " + error.message, "err");
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "Восстановить штатный интернет"; }
    }
  }
