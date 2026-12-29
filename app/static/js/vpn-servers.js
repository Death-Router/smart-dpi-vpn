// vpn-servers.js — часть фронтенда Smart DPI VPN (ES-модуль; импортируется из wire.js и других модулей).
// --- VPN-серверы: единый реестр (подписки + ручные ссылки) ---------------

import { $, api, confirmDialog, promptDialog, showToast } from "./core.js";
import { loadServices } from "./system.js";
import { loadSplit } from "./vpn-core.js";
import { emptyNote, loadVpnLists } from "./vpn-targets.js";

export let vpnRegistryData = null;

export const vpnHiddenSources = new Set();

export let vpnServerSearch = "";

export function setVpnServerSearch(value) {
    vpnServerSearch = value;
  }

export function vpnRegistrySourceBadge(kind) {
    if (kind === "subscription") return "подписка";
    if (kind === "awg_config") return "AWG";
    return "ссылка";
  }

export function fmtAgo(ts) {
    const n = Number(ts) || 0;
    if (!n) return "ещё не обновлялась";
    const sec = Math.max(0, Math.floor(Date.now() / 1000 - n));
    if (sec < 90) return "только что";
    if (sec < 3600) return Math.round(sec / 60) + " мин назад";
    if (sec < 86400) return Math.round(sec / 3600) + " ч назад";
    return Math.round(sec / 86400) + " дн назад";
  }

export function vpnSourceCaption(src) {
    if (!src) return "—";
    const label = String(src.label || "").trim();
    // Человеческое название из Profile-Title (Geodema Network, FuryNet…)
    // важнее хоста; дефолтную «XRAY подписка» заменяем доменом.
    if (label && label.toLowerCase() !== "xray подписка") return label;
    if (src.kind === "subscription") {
      const m = String(src.url_hint || "").match(/^https?:\/\/([^/]+)/);
      if (m) return m[1];
    }
    return label || src.url_hint || src.id || "—";
  }

export function vpnServerSource(srcIds, sources) {
    const src = (sources || []).find((x) => (srcIds || []).includes(x.id));
    return vpnSourceCaption(src);
  }

export function vpnServerSearchText(s, sources) {
    // Только значения плитки: без постоянных подписей «Подписка», «Пинг» и т.п.
    const stateText = s.state === "active" ? "активен"
      : (s.state === "missing" ? "нет в подписке" : "резерв");
    return [
      s.name, s.country_ru, s.country, s.country_code, s.flag,
      vpnServerSource(s.source_ids, sources),
      s.host, s.port, s.protocol, s.transport, s.security,
      typeof s.ping === "number" ? s.ping : (s.ping_at ? "нет ответа" : ""),
      typeof s.speed === "number" ? s.speed.toFixed(1) : "",
      stateText,
    ].filter((x) => x !== undefined && x !== null && x !== "").join(" ").toLowerCase();
  }

export function renderVpnRegistry(data) {
    vpnRegistryData = data;
    const knownSourceIds = new Set((data.sources || []).map((x) => x.id));
    for (const id of [...vpnHiddenSources]) {
      if (!knownSourceIds.has(id)) vpnHiddenSources.delete(id);
    }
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
        const tile = document.createElement("div");
        tile.className = "vpn-source-tile kind-" + (src.kind || "other");
        const head = document.createElement("div");
        head.className = "vpn-source-head";
        const badge = document.createElement("span");
        badge.className = "badge " + (src.kind === "subscription" ? "active" : "inactive");
        badge.textContent = vpnRegistrySourceBadge(src.kind);
        const name = document.createElement("span");
        name.className = "svc-name vpn-source-name";
        name.textContent = vpnSourceCaption(src);
        head.append(badge, name);
        const meta = document.createElement("div");
        meta.className = "vpn-source-meta";
        const bits = [
          src.url_hint || "",
          "серверов: " + (src.server_count || 0),
          "обновлён: " + fmtAgo(src.last_refresh),
        ];
        meta.textContent = bits.filter(Boolean).join(" · ");
        meta.title = meta.textContent;
        const filterLabel = document.createElement("label");
        filterLabel.className = "check vpn-source-filter";
        filterLabel.title = "показывать серверы этой подписки";
        const filterBox = document.createElement("input");
        filterBox.type = "checkbox";
        filterBox.checked = !vpnHiddenSources.has(src.id);
        filterBox.addEventListener("change", () => {
          if (filterBox.checked) vpnHiddenSources.delete(src.id);
          else vpnHiddenSources.add(src.id);
          renderVpnRegistry(vpnRegistryData);
        });
        filterLabel.append(filterBox, document.createTextNode(" показывать серверы"));
        tile.append(head, meta, filterLabel);
        if (src.last_error) {
          const err = document.createElement("div");
          err.className = "vpn-source-error";
          err.textContent = "ошибка: " + src.last_error;
          err.title = src.last_error;
          tile.append(err);
        }
        const acts = document.createElement("div");
        acts.className = "vpn-tile-actions";
        if (src.kind === "subscription") {
          const refresh = document.createElement("button");
          refresh.className = "btn small";
          refresh.textContent = "⟳ Обновить";
          refresh.title = "обновить подписку (старые пропавшие серверы сохранятся 14 дней)";
          refresh.addEventListener("click", () => refreshVpnSource(src.id));
          acts.append(refresh);
        }
        const del = document.createElement("button");
        del.className = "btn small stop";
        del.textContent = "Удалить";
        del.title = "удалить источник";
        del.addEventListener("click", () => removeVpnSource(src.id, src));
        acts.append(del);
        tile.append(acts);
        sources.append(tile);
      }
    }
    const box = $("vpn-servers-list");
    if (box) {
      box.replaceChildren();
      const allServers = data.servers || [];
      const query = vpnServerSearch.trim().toLowerCase();
      const tokens = query ? query.split(/\s+/) : [];
      const list = allServers.filter((s) => {
        const ids = s.source_ids || [];
        if (ids.length && !ids.some((id) => !vpnHiddenSources.has(id))) return false;
        if (!tokens.length) return true;
        const hay = vpnServerSearchText(s, data.sources);
        return tokens.every((token) => hay.includes(token));
      });
      if ($("vpn-servers-count") && list.length !== allServers.length) {
        $("vpn-servers-count").textContent += " · показано " + list.length;
      }
      if (!list.length) {
        box.append(emptyNote(allServers.length
          ? (query ? "ничего не найдено по фильтру «" + vpnServerSearch.trim() + "» — измените запрос"
            : "все серверы скрыты фильтрами подписок — включите флажок у подписки")
          : "серверов нет — добавьте подписку или ручную ссылку"));
      }
      for (const s of list) {
        const state = s.state || "reserve";
        const tile = document.createElement("div");
        tile.className = "vpn-tile state-" + state + (s.favorite ? " fav" : "");
        tile.title = (s.name || "") + " — " + (s.host || "") + ":" + (s.port || "");

        const head = document.createElement("div");
        head.className = "vpn-tile-head";
        const geo = s.country_ru || s.country || "";
        const country = document.createElement(geo ? "span" : "button");
        country.className = "vpn-tile-country" + (geo ? "" : " vpn-tile-geo-btn");
        if (geo) {
          country.textContent = ((s.flag ? s.flag + " " : "") + geo).trim();
        } else {
          country.type = "button";
          country.textContent = "страна не определена";
          country.title = "Определить страну для этого сервера";
          country.setAttribute("aria-label", "Определить страну для этого сервера");
          country.addEventListener("click", () => detectVpnServerCountry(s.id, country));
        }
        const star = document.createElement("button");
        star.className = "star-btn" + (s.favorite ? " on" : "");
        star.textContent = s.favorite ? "★" : "☆";
        star.title = s.favorite ? "снять из избранного" : "добавить в избранное (не удалять при пропаже)";
        star.addEventListener("click", () => vpnServerAction(s.id, "favorite", !s.favorite));
        head.append(country, star);

        const name = document.createElement("div");
        name.className = "vpn-tile-name";
        name.textContent = s.name || s.id;
        const sub = document.createElement("div");
        sub.className = "vpn-tile-sub";
        sub.textContent = "Подписка: " + vpnServerSource(s.source_ids, data.sources);

        const stats = document.createElement("div");
        stats.className = "vpn-tile-stats";
        const ping = document.createElement("span");
        ping.className = "vpn-tile-ping";
        ping.textContent = "Пинг: " + (typeof s.ping === "number" ? s.ping + " мс"
          : (s.ping === null && s.ping_at ? "нет ответа" : "—"));
        if (typeof s.ping === "number") ping.classList.add(
          s.ping <= (s.protocol === "hysteria2" ? 1500 : 120) ? "ok" : "warn");
        const badge = document.createElement("span");
        badge.className = "vpn-tile-state state-" + state;
        badge.textContent = state === "active" ? "активен"
          : (state === "missing" ? "нет в подписке" : "резерв");
        stats.append(ping, badge);

        const meta = document.createElement("div");
        meta.className = "vpn-tile-meta";
        const bits = [
          s.protocol === "awg" ? "AmneziaWG"
            : (s.protocol === "hysteria2" ? "Hysteria2/QUIC"
              : (s.transport ? (s.protocol + "/" + s.transport) : (s.protocol || ""))),
          s.host + ":" + s.port,
        ];
        if (typeof s.speed === "number") bits.push(s.speed.toFixed(1) + " Мбит/с");
        if (state === "missing" && s.missing_expires) {
          const days = Math.max(0, Math.ceil((s.missing_expires - Date.now() / 1000) / 86400));
          bits.push("удалится через ~" + days + " дн.");
        }
        meta.textContent = bits.filter(Boolean).join(" · ");

        const acts = document.createElement("div");
        acts.className = "vpn-tile-actions";
        if (state === "active") {
          const off = document.createElement("button");
          off.className = "btn small stop";
          off.textContent = "Отключить";
          off.title = "выключить VPN-туннель и вернуть штатный интернет";
          off.addEventListener("click", () => vpnServerAction(s.id, "deactivate"));
          acts.append(off);
        } else if (state === "reserve") {
          const go = document.createElement("button");
          go.className = "btn small apply";
          go.textContent = "Подключить";
          go.addEventListener("click", () => vpnServerAction(s.id, "activate"));
          acts.append(go);
        }
        if (state !== "active") {
          const del = document.createElement("button");
          del.className = "btn small";
          del.textContent = "Удалить";
          del.addEventListener("click", () => vpnServerAction(s.id, "delete"));
          acts.append(del);
        }
        tile.append(head, name, sub, stats, meta, acts);
        box.append(tile);
      }
    }
  }

export async function loadVpnRegistry() {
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

export async function toggleVpnFailover() {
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

export async function pingVpnServers() {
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

export async function measureVpnSpeed() {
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

export async function detectVpnCountries() {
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

export async function detectVpnServerCountry(id, btn) {
    if (btn) { btn.disabled = true; btn.textContent = "определяю…"; }
    try {
      const data = await api("/api/vpn/servers/geo", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id }),
      });
      renderVpnRegistry(data);
      const info = data.detected || {};
      const label = info.country_ru || info.country || info.country_code || "";
      showToast(label ? "Страна: " + label : "Страна определена", "ok");
    } catch (error) {
      if (btn) { btn.disabled = false; btn.textContent = "страна не определена"; }
      showToast(error.message, "err");
    }
  }

export async function importVpnAwgFile(event) {
    const file = event.target.files && event.target.files[0];
    event.target.value = "";
    if (!file) return;
    let text = "";
    try {
      text = await file.text();
    } catch (error) {
      showToast("Не удалось прочитать файл: " + error.message, "err");
      return;
    }
    const isAwg = /^\s*\[Interface\]/im.test(text);
    const isYaml = /^proxies\s*:/m.test(text);
    if (!isAwg && !isYaml) {
      showToast("Не понял файл: ожидается AmneziaWG .conf ([Interface]) или Clash/Mihomo YAML (proxies:)", "err");
      return;
    }
    if (isYaml && !isAwg) {
      const stem = file.name.replace(/\.(ya?ml|txt)$/i, "");
      const label = await promptDialog(
        "Название подписки (например, Geodema Network)",
        { title: "Добавить YAML-подписку", defaultValue: stem, okLabel: "Добавить" }
      );
      if (label === null) return;
      try {
        const data = await api("/api/vpn/sources", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ kind: "yaml_config", config: text, filename: file.name, label: label.trim() }),
        });
        if (data.refresh && data.refresh.error) {
          showToast("YAML-подписка добавлена, но не обновилась: " + data.refresh.error, "err");
        } else {
          const added = data.refresh && typeof data.refresh.added === "number" ? " · серверов: " + data.refresh.added : "";
          showToast("YAML-подписка добавлена" + added, "ok");
        }
        renderVpnRegistry(data);
        loadSplit();
        loadServices();
      } catch (error) {
        showToast(error.message, "err");
      }
      return;
    }
    const label = await promptDialog(
      "Название AWG-сервера (например, FuryNet · Германия)",
      { title: "Добавить AmneziaWG", defaultValue: file.name.replace(/\.(conf|txt)$/i, ""), okLabel: "Добавить" }
    );
    if (label === null) return;
    try {
      const data = await api("/api/vpn/sources", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind: "awg_config", config: text, label: label.trim() }),
      });
      showToast("AWG-сервер добавлен — нажмите «Подключить»", "ok");
      renderVpnRegistry(data);
    } catch (error) {
      showToast(error.message, "err");
    }
  }

export async function addVpnSource() {
    const raw = await promptDialog(
      "Вставьте адрес: https://… — подписка (Xray-список, base64-ссылки или Clash/Mihomo YAML; VLESS и Hysteria2), vless://… — ручная ссылка, file:///… — файл на роутере. Тип определится автоматически. Или нажмите «Добавить AWG/YAML» и выберите файл .conf или .yaml/.yml.",
      { title: "Добавить источник", placeholder: "https://…, vless://… или file://…", okLabel: "Добавить",
        extraLabel: "Добавить AWG/YAML" }
    );
    if (raw === null) return;
    if (raw && raw.extra) {
      $("vpn-awg-file").click();
      return;
    }
    const address = raw.trim();
    if (!address) {
      showToast("Пустой адрес", "err");
      return;
    }
    const btn = $("btn-vpn-add");
    if (btn) btn.disabled = true;
    try {
      const data = await api("/api/vpn/sources", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ address }),
      });
      if (data.refresh && data.refresh.error) {
        showToast("Подписка добавлена, но не обновилась: " + data.refresh.error, "err");
      } else if (data.source_kind === "manual_link") {
        showToast("Ручная ссылка добавлена (прежние сохранены)", "ok");
      } else {
        showToast("Подписка добавлена; старые серверы сохранены", "ok");
      }
      renderVpnRegistry(data);
      loadSplit();
      loadServices();
    } catch (error) {
      showToast(error.message, "err");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

export async function refreshVpnSource(id) {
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

export async function removeVpnSource(id, src) {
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

export async function vpnServerAction(id, action, favorite) {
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
    if (action === "deactivate") {
      const ok = await confirmDialog("Отключить VPN-туннель «" + (srv ? (srv.name || srv.id) : id) + "»?\n\nVPN-туннель, relay и VPN-ядро будут остановлены, перехват и удержание сняты — интернет пойдёт напрямую. Настройки, списки и серверы сохранятся.", {
        title: "Отключение VPN",
        danger: true,
      });
      if (!ok) return;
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
      } else if (action === "deactivate") {
        showToast("VPN-туннель отключён — штатный интернет", "ok");
        loadSplit();
        loadVpnLists();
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
