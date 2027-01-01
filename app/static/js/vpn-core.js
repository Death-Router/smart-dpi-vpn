// vpn-core.js — часть фронтенда Smart DPI VPN (ES-модуль; импортируется из wire.js и других модулей).
// --- Smart VPN (split) ------------------------------------------------

import { $, activeTab, api, confirmDialog, log, showToast } from "./core.js";
import { loadVpnRegistry } from "./vpn-servers.js";
import { loadVpnSettings } from "./vpn-settings.js";
import { emptyNote, loadHopelessText, loadVpnLists } from "./vpn-targets.js";

export let splitLogTimer = null;

export let splitCheckBusy = false;

export function fmtBytes(n) {
    if (n >= 1073741824) return (n / 1073741824).toFixed(1) + " GiB";
    if (n >= 1048576) return (n / 1048576).toFixed(1) + " MiB";
    if (n >= 1024) return (n / 1024).toFixed(0) + " KiB";
    return n + " B";
  }

export async function loadSplit() {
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

export function renderSplit(data) {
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

// Верхний уровень Smart VPN: Настройки / VPN-серверы + общие разделы (VPN-цели/безнадёжные/журнал)

// settings | servers

export let sourcePane = "settings";

// null | tspu | hopeless | log

export let commonView = null;

export function setSplitStatus(text) {
    const el = $("split-status");
    if (el) el.textContent = text || "";
    const top = $("split-status-top");
    if (top) top.textContent = text || "";
  }

export async function splitCheck() {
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

// --- DNS-серверы (реестр + встроенный мониторинг в плитках) ---------------
export let dnsMonitorData = null;

let dnsMonitorPending = null;

export let dnsServersData = null;

let dnsServersBusy = false;

let dnsUncheckedPending = null;

let dnsAutoChecking = false;

const DNS_VERDICT_TEXT = {
    ok: "норма", warn: "подозрительно", info: "другой IP", down: "недоступен",
  };

const DNS_STATUS_TEXT = {
    ok: "OK", timeout: "таймаут", servfail: "SERVFAIL", nxdomain: "NXDOMAIN",
    refused: "REFUSED", nodata: "нет A", error: "ошибка",
  };

const DNS_PROTO_LABELS = {
    udp: "UDP", tcp: "TCP", dot: "DoT", doh: "DoH", doq: "DoQ", doh3: "DoH3",
  };

const DNS_ADD_HINTS = {
    udp: {
      placeholder: "1.1.1.1, 1.0.0.1",
      hint: "UDP/53 — обычный DNS. IP-адреса через запятую; можно указать порт: 1.1.1.1:53.",
    },
    tcp: {
      placeholder: "8.8.8.8, 8.8.4.4",
      hint: "TCP/53 — обычный DNS поверх TCP. IP-адреса; можно указать порт: 8.8.8.8:53.",
    },
    dot: {
      placeholder: "1.1.1.1, dns.google или tls://dns.google",
      hint: "DoT/853 — шифрованный DNS. IP, hostname или tls://hostname[:port]; несколько серверов — через запятую или с новой строки.",
    },
    doh: {
      placeholder: "https://cloudflare-dns.com/dns-query",
      hint: "DoH — DNS over HTTPS. Укажите https://хост[:порт]/путь; если путь не указан, добавится /dns-query.",
    },
    doq: {
      placeholder: "quic://dns.adguard-dns.com или 1.1.1.1",
      hint: "DoQ/853 — DNS over QUIC. quic://хост[:порт], hostname или IP-адрес.",
    },
    doh3: {
      placeholder: "https://dns.google/dns-query",
      hint: "DoH3 — DNS over HTTP/3. Укажите https://хост[:порт]/путь; транспорт выбирается по протоколу DoH3.",
    },
  };

function dnsProtoLabel(protocol) {
    return DNS_PROTO_LABELS[protocol] || String(protocol || "DNS").toUpperCase();
}

function dnsMonitorResolver(ip) {
    return (dnsMonitorData && (dnsMonitorData.resolvers || [])
      .find((r) => r.ip === ip)) || null;
  }

function dnsMonitorStatusCounts() {
    const counts = { ok: 0, info: 0, warn: 0, down: 0 };
    for (const srv of ((dnsServersData && dnsServersData.servers) || [])) {
      const status = dnsTileLogStatus(srv);
      if (status && counts[status] != null) counts[status] += 1;
    }
    return counts;
  }

function syncDnsCheckDatesFromMonitor(data, mon) {
    const raw = mon && mon.checked_at;
    const ms = raw ? Date.parse(raw) : NaN;
    if (!Number.isFinite(ms) || !data || !Array.isArray(data.servers)) return;
    const ts = Math.floor(ms / 1000);
    for (const srv of data.servers) {
      if (!srv || !srv.last_check || typeof srv.last_check !== "object") continue;
      const old = Number(srv.last_check.at || 0);
      if (ts > old) srv.last_check.at = ts;
    }
}

function renderDnsMonitorInfo() {
    const el = $("dns-monitor-info");
    if (!el) return;
    el.replaceChildren();
    el.style.color = "";
    if (!dnsMonitorData) {
      el.textContent = "мониторинг: нет данных";
      el.title = "";
      return;
    }
    const when = dnsMonitorData.checked_at
      ? new Date(dnsMonitorData.checked_at).toLocaleTimeString("ru-RU") : "-";
    el.title = "Цвета как у строки «проверен» в плитках: " +
      "зелёный — норма, синий — другой IP, янтарный — подозрительно, красный — ошибка";
    el.append(document.createTextNode("мониторинг: " + when + " · "));
    const counts = dnsMonitorStatusCounts();
    const entries = ["ok", "info", "warn", "down"].filter((key) => counts[key] > 0);
    if (!entries.length) {
      el.append(document.createTextNode("—"));
    } else {
      entries.forEach((key, index) => {
        if (index) el.append(document.createTextNode(" / "));
        const count = document.createElement("span");
        count.className = "dns-mon-count " + key;
        count.textContent = String(counts[key]);
        count.title = dnsMonitorCountTitle(key);
        el.append(count);
      });
    }
    if (dnsMonitorData.cached) el.append(document.createTextNode(" (кэш)"));
  }

function dnsMonitorCountTitle(status) {
    return {
      ok: "норма",
      info: "другой IP",
      warn: "подозрительно",
      down: "недоступен / ошибка",
    }[status] || status;
  }

async function refreshDnsMonitor(force = false) {
    if (dnsMonitorPending && !force) return dnsMonitorPending;
    const req = force
      ? api("/api/dns/check", { method: "POST" })
      : api("/api/dns/status");
    dnsMonitorPending = req
      .then((mon) => {
        dnsMonitorData = mon;
        renderDnsMonitorInfo();
        if (dnsServersData) {
          syncDnsCheckDatesFromMonitor(dnsServersData, mon);
          renderDnsServers(dnsServersData);
        }
        return mon;
      })
      .catch((error) => {
        const el = $("dns-monitor-info");
        if (el) {
          el.textContent = "мониторинг: ошибка " + error.message;
          el.style.color = "var(--amber)";
        }
        return null;
      })
      .finally(() => { dnsMonitorPending = null; });
    return dnsMonitorPending;
  }

function dnsCheckSummary(check, protocol) {
    if (!check) return "";
    const label = dnsProtoLabel(check.protocol || protocol);
    if (check.ok && !check.partial) {
      const ms = check.ms != null ? " · " + check.ms + " мс" : "";
      return "Проверка: OK" + ms + (label ? " · " + label + " ✓" : "");
    }
    if (check.partial) return "Проверка: частично" + (label ? " · " + label : "");
    return "Проверка: ошибка" + (label ? " · " + label : "");
  }

function dnsCheckClass(check) {
    if (!check) return "";
    return check.ok && !check.partial ? "ok" : "warn";
  }

function dnsTileLogStatus(srv) {
    const order = { ok: 0, info: 1, warn: 2, down: 3 };
    let worst = "";
    const consider = (value) => {
      if (!value) return;
      if (!worst || order[value] > order[worst]) worst = value;
    };
    if (srv.last_check) {
      if (srv.last_check.ok && !srv.last_check.partial) consider("ok");
      else if (srv.last_check.partial) consider("warn");
      else consider("down");
    }
    for (const ip of (srv.ips || [])) {
      const r = dnsMonitorResolver(ip);
      if (!r) continue;
      const verdict = r.verdict || "ok";
      if (verdict === "down") consider("down");
      else if (verdict === "warn") consider("warn");
      else if (verdict === "info") consider("info");
      else consider("ok");
    }
    return worst;
  }

function dnsIconButton(icon, title, handler, extraClass = "") {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "icon-btn mini" + (extraClass ? " " + extraClass : "");
    button.textContent = icon;
    button.title = title;
    button.setAttribute("aria-label", title);
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      handler();
    });
    return button;
  }

  function dnsMonitorRowsFor(ips) {
    const rows = [];
    for (const ip of (ips || [])) {
      const r = dnsMonitorResolver(ip);
      if (r) rows.push([ip, r]);
    }
    if (!rows.length) return null;
    const box = document.createElement("div");
    box.className = "dns-log-monitor";
    for (const [ip, r] of rows) {
      const line = document.createElement("div");
      const verdict = r.verdict || "ok";
      line.className = "dns-mon-row" +
        (verdict === "down" ? " down"
          : verdict === "warn" ? " warn"
            : (verdict === "info" ? " info" : " ok"));
      const dot = r.dot || {};
      const total = r.total != null ? r.total : 0;
      const okCount = r.ok != null ? r.ok : 0;
      line.textContent = ip + " · UDP/53 " + okCount + "/" + total +
        (r.avg_ms != null ? " · ~" + r.avg_ms + " мс" : "") +
        " · DoT " + (dot.ok
          ? "✓" + (dot.ms != null ? " " + dot.ms + " мс" : "")
          : "✗") +
        " · " + (DNS_VERDICT_TEXT[verdict] || verdict || "—");
      box.append(line);
      const anomalies = [];
      for (const x of (r.fails || [])) {
        anomalies.push((x.domain || "?") + ": " +
          (DNS_STATUS_TEXT[x.kind] || x.kind || "ошибка"));
      }
      for (const x of (r.diffs || [])) {
        anomalies.push((x.domain || "?") + ": другой IP");
      }
      if (anomalies.length) {
        const an = document.createElement("div");
        an.className = "dns-mon-anom" + ((r.fails || []).length ? "" : " diff");
        an.textContent = anomalies.join("; ");
        box.append(an);
      }
    }
    return box;
  }

export function renderDnsServers(data) {
    dnsServersData = data;
    const counts = data.counts || {};
    if ($("dns-servers-count")) {
      $("dns-servers-count").textContent =
        "(всего " + (counts.total || 0) +
        " · активен " + (counts.active || 0) +
        " · резерв " + (counts.reserve || 0) + ")";
    }
    if ($("dns-servers-info")) {
      const policy = data.policy || {};
      const engine = data.engine || {};
      const active = (data.servers || []).find((s) => s.active);
      const parts = [];
      if (engine.installed) {
        const ver = engine.version ? " " + engine.version : "";
        parts.push("SmartDNS" + ver + (engine.active ? " активен" : " не активен"));
      } else {
        parts.push("SmartDNS не установлен");
      }
      if (active) {
        parts.push("активный: " + (active.name || active.id) +
          " (" + dnsProtoLabel(active.protocol) + ")");
      } else {
        parts.push("активный: —");
      }
      parts.push("policy routing: " + (policy.ok ? "OK" : "требует восстановления"));
      $("dns-servers-info").textContent = parts.join(" · ");
    }
    renderDnsMonitorInfo();
    const box = $("dns-servers-list");
    if (!box) return;
    box.replaceChildren();
    const list = data.servers || [];
    if (!list.length) {
      box.append(emptyNote("DNS-серверы не добавлены — нажмите «Добавить»"));
    }
    for (const s of list) {
      const active = Boolean(s.active);
      const protocol = s.protocol || "dot";
      const protoLabel = dnsProtoLabel(protocol);
      const endpoints = s.servers || s.ips || [];
      const tile = document.createElement("div");
      tile.className = "vpn-tile dns-tile state-" + (active ? "active" : "reserve");
      tile.title = (s.name || "") + " — " + protoLabel + " · " + endpoints.join(", ");
      const head = document.createElement("div");
      head.className = "vpn-tile-head";
      const name = document.createElement("span");
      name.className = "vpn-tile-country";
      name.textContent = s.name || s.id;
      const state = document.createElement("span");
      state.className = "vpn-tile-state state-" + (active ? "active" : "reserve");
      state.textContent = active ? "активен" : "резерв";
      head.append(name, state);

      const sub = document.createElement("div");
      sub.className = "vpn-tile-sub";
      let subText = protoLabel + " · " + endpoints.join(", ");
      if (s.host_ip) subText += " · IP " + s.host_ip;
      const flags = [];
      if (s.pins && s.pins.length) flags.push("SPKI pin");
      if (s.dnssec) flags.push("DNSSEC");
      if (flags.length) subText += " · " + flags.join(" · ");
      sub.textContent = subText;

      const stats = document.createElement("div");
      stats.className = "vpn-tile-stats";
      const checkEl = document.createElement("span");
      let checkText = "Проверка: не выполнялась";
      let checkClass = "";
      if (s.last_check) {
        checkText = dnsCheckSummary(s.last_check, protocol);
        checkClass = dnsCheckClass(s.last_check);
      } else if (dnsAutoChecking) {
        checkText = "Проверка: выполняется…";
      }
      checkEl.className = "vpn-tile-ping " + checkClass;
      checkEl.textContent = checkText;
      stats.append(checkEl);

      const meta = document.createElement("div");
      const metaStatus = dnsTileLogStatus(s);
      meta.className = "vpn-tile-meta" + (metaStatus ? " " + metaStatus : "");
      if (metaStatus) {
        const statusText = {
          ok: "норма",
          info: "другой IP",
          warn: "подозрительно",
          down: "недоступен / ошибка",
        }[metaStatus] || metaStatus;
        meta.title = "Статус проверки: " + statusText;
      }
      meta.textContent = s.last_check && s.last_check.at
        ? "проверен " + new Date(Number(s.last_check.at) * 1000).toLocaleString("ru-RU")
        : "SmartDNS · " + protoLabel;

      const acts = document.createElement("div");
      acts.className = "vpn-tile-actions";
      if (!active) {
        const go = dnsIconButton(
          "✓", "Подключить",
          () => dnsServerAction(s.id, "activate", go), "connect",
        );
        acts.append(go);
      }
      const checkBtn = dnsIconButton(
        "⟳", "Проверить DNS",
        () => dnsServerAction(s.id, "check", checkBtn),
      );
      acts.append(checkBtn);
      const logBtn = dnsIconButton(
        "☰", "Лог проверки и мониторинга",
        () => openDnsLog(s.id),
      );
      acts.append(logBtn);
      if (!active) {
        const del = dnsIconButton(
          "✕", "Удалить DNS-сервер",
          () => dnsServerAction(s.id, "delete", del), "danger",
        );
        acts.append(del);
      }
      tile.append(head, sub, stats, meta, acts);
      box.append(tile);
    }
  }

function dnsLogResultRow(res) {
    const line = document.createElement("div");
    line.className = "dns-log-result-row";
    const target = res.server || res.ip || "—";
    let verdict;
    if (res.ok) {
      verdict = "OK" + (res.ms != null ? " · " + res.ms + " мс" : "");
    } else {
      verdict = DNS_STATUS_TEXT[res.status] || res.status || "ошибка";
      if (res.ms != null) verdict += " · " + res.ms + " мс";
    }
    if (res.dot_ok != null) {
      verdict += " · DoT " + (res.dot_ok
        ? "✓" + (res.dot_ms != null ? " " + res.dot_ms + " мс" : "")
        : "✗");
    }
    line.textContent = target + " · " + verdict;
    return line;
  }

export function openDnsLog(id) {
    const srv = dnsServersData && (dnsServersData.servers || []).find((s) => s.id === id);
    if (!srv) return;
    const overlay = $("dns-log-overlay");
    const body = $("dns-log-body");
    if (!overlay || !body) return;
    const proto = srv.protocol || "dot";
    if ($("dns-log-title")) {
      $("dns-log-title").textContent = "Лог проверки — " + (srv.name || id);
    }
    if ($("dns-log-subtitle")) {
      const endpoints = srv.servers || srv.ips || [];
      let sub = dnsProtoLabel(proto) + " · " + endpoints.join(", ");
      if (srv.host_ip) sub += " · IP " + srv.host_ip;
      $("dns-log-subtitle").textContent = sub;
    }
    body.replaceChildren();

    const checkTitle = document.createElement("div");
    checkTitle.className = "dns-log-section";
    checkTitle.textContent = "Проверка профиля";
    body.append(checkTitle);
    const check = srv.last_check;
    if (!check) {
      const empty = document.createElement("div");
      empty.className = "dns-log-empty";
      empty.textContent = "Проверка ещё не выполнялась";
      body.append(empty);
    } else {
      const summary = document.createElement("div");
      summary.className = "dns-log-summary " + dnsCheckClass(check);
      summary.textContent = dnsCheckSummary(check, proto) +
        (check.at ? " · " + new Date(Number(check.at) * 1000).toLocaleString("ru-RU") : "");
      body.append(summary);
      for (const res of (check.results || [])) {
        body.append(dnsLogResultRow(res));
      }
    }

    const monTitle = document.createElement("div");
    monTitle.className = "dns-log-section";
    monTitle.textContent = "Мониторинг резолверов";
    body.append(monTitle);
    if (!dnsMonitorData) {
      const empty = document.createElement("div");
      empty.className = "dns-log-empty";
      empty.textContent = "Данные мониторинга ещё не загружены";
      body.append(empty);
    } else {
      const when = dnsMonitorData.checked_at
        ? new Date(dnsMonitorData.checked_at).toLocaleString("ru-RU")
        : "—";
      const meta = document.createElement("div");
      meta.className = "dns-log-result-row";
      meta.textContent = "мониторинг от " + when +
        (dnsMonitorData.cached ? " (кэш)" : "");
      body.append(meta);
      const mon = dnsMonitorRowsFor(srv.ips || srv.servers || []);
      if (mon) {
        body.append(mon);
      } else {
        const empty = document.createElement("div");
        empty.className = "dns-log-empty";
        empty.textContent = "Для IP этого сервера нет данных в контрольном списке мониторинга";
        body.append(empty);
      }
    }
    overlay.classList.remove("hidden");
  }

export function closeDnsLog() {
    $("dns-log-overlay")?.classList.add("hidden");
  }

async function autoCheckUncheckedDnsServers() {
    if (dnsUncheckedPending) return dnsUncheckedPending;
    const servers = (dnsServersData && dnsServersData.servers) || [];
    if (!servers.some((s) => !s.last_check)) return null;
    dnsAutoChecking = true;
    renderDnsServers(dnsServersData);
    dnsUncheckedPending = api("/api/dns/servers/check-unchecked", { method: "POST" })
      .then((data) => {
        dnsAutoChecking = false;
        if (data && data.servers) renderDnsServers(data);
        return data;
      })
      .catch((error) => {
        dnsAutoChecking = false;
        if (dnsServersData) renderDnsServers(dnsServersData);
        log("DNS автопроверка: " + error.message, "err");
        return null;
      })
      .finally(() => {
        dnsAutoChecking = false;
        dnsUncheckedPending = null;
      });
    return dnsUncheckedPending;
  }

export async function loadDnsServers(autoCheck = false) {
    try {
      const data = await api("/api/dns/servers");
      renderDnsServers(data);
      await refreshDnsMonitor(false);
      if (autoCheck) await autoCheckUncheckedDnsServers();
    } catch (error) {
      if ($("dns-servers-list")) {
        $("dns-servers-list").replaceChildren(emptyNote("ошибка: " + error.message));
      }
      if ($("dns-servers-info")) $("dns-servers-info").textContent = "ошибка: " + error.message;
      showToast("DNS: " + error.message, "err");
    }
  }

function dnsAddDraft() {
    const name = ($("dns-add-name")?.value || "").trim();
    const protocol = $("dns-add-protocol")?.value || "dot";
    const raw = $("dns-add-servers")?.value || "";
    const servers = raw.split(/[\s,]+/).map((part) => part.trim()).filter(Boolean);
    const hostIp = ($("dns-add-host-ip")?.value || "").trim();
    const rawPins = $("dns-add-pins")?.value || "";
    const pins = rawPins.split(/[\s,]+/).map((part) => part.trim()).filter(Boolean);
    const dnssec = Boolean($("dns-add-dnssec")?.checked);
    return { name, protocol, servers, host_ip: hostIp, pins, dnssec };
  }

export function syncDnsAddHint() {
    const proto = $("dns-add-protocol")?.value || "dot";
    const conf = DNS_ADD_HINTS[proto] || DNS_ADD_HINTS.dot;
    const input = $("dns-add-servers");
    const hint = $("dns-add-hint");
    const crypto = $("dns-add-crypto");
    if (input) input.placeholder = conf.placeholder;
    if (hint) hint.textContent = conf.hint;
    if (crypto) crypto.hidden = proto === "udp" || proto === "tcp";
    const result = $("dns-add-check-result");
    if (result) { result.textContent = ""; result.className = "hint"; }
  }

export function openAddDnsServer() {
    const overlay = $("dns-add-overlay");
    if (!overlay) return;
    if ($("dns-add-name")) $("dns-add-name").value = "";
    if ($("dns-add-servers")) $("dns-add-servers").value = "";
    if ($("dns-add-host-ip")) $("dns-add-host-ip").value = "";
    if ($("dns-add-pins")) $("dns-add-pins").value = "";
    if ($("dns-add-dnssec")) $("dns-add-dnssec").checked = false;
    if ($("dns-add-protocol")) $("dns-add-protocol").value = "dot";
    if ($("dns-add-check-result")) {
      $("dns-add-check-result").textContent = "";
      $("dns-add-check-result").className = "hint";
    }
    syncDnsAddHint();
    overlay.classList.remove("hidden");
    $("dns-add-name")?.focus();
  }

export function closeAddDnsServer() {
    $("dns-add-overlay")?.classList.add("hidden");
  }

export async function checkDraftDnsServer() {
    const draft = dnsAddDraft();
    if (!draft.servers.length) {
      showToast("Укажите хотя бы один DNS-сервер", "err");
      return;
    }
    const btn = $("dns-add-check");
    const output = $("dns-add-check-result");
    if (btn) btn.disabled = true;
    if (output) {
      output.textContent = "Проверяю…";
      output.className = "hint";
    }
    try {
      const data = await api("/api/dns/servers/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(draft),
      });
      const check = data.check || {};
      const summary = dnsCheckSummary(check, draft.protocol);
      if (output) {
        output.textContent = summary;
        output.className = "hint " + (check.ok && !check.partial ? "ok" : "err");
      }
    } catch (error) {
      if (output) {
        output.textContent = "Ошибка: " + error.message;
        output.className = "hint err";
      }
      showToast(error.message, "err");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

export async function addDnsServer(event) {
    if (event) event.preventDefault();
    const draft = dnsAddDraft();
    if (!draft.servers.length) {
      showToast("Укажите хотя бы один DNS-сервер", "err");
      return;
    }
    const btn = $("dns-add-ok");
    if (btn) btn.disabled = true;
    try {
      const data = await api("/api/dns/servers", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(draft),
      });
      renderDnsServers(data);
      closeAddDnsServer();
      const label = dnsProtoLabel(draft.protocol);
      showToast("DNS-сервер добавлен (" + label + ") — нажмите «Подключить»", "ok");
    } catch (error) {
      showToast(error.message, "err");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

// --- импорт DNS-серверов из сети (YogaDNS / DNSCrypt-списки) ---------------

const DNS_IMPORT_DEFAULT_URLS = [
  "https://yogadns.com/resolvers/resolvers.md",
  "https://raw.githubusercontent.com/DNSCrypt/dnscrypt-resolvers/master/v3/public-resolvers.md",
];

let dnsImportItems = [];
let dnsImportBusy = false;

function dnsImportUrls() {
  return ($("dns-import-urls")?.value || "")
    .split(/\s+/).map((part) => part.trim()).filter(Boolean);
}

function updateDnsImportControls() {
  const busy = dnsImportBusy;
  for (const id of ["dns-import-load", "dns-import-apply", "dns-import-reload",
                    "dns-import-check", "dns-import-check-all",
                    "dns-import-close", "dns-import-cancel"]) {
    const el = $(id);
    if (el) el.disabled = busy;
  }
  const markAll = $("dns-import-mark-all");
  if (markAll) {
    const supported = dnsImportItems.filter((item) => item.supported);
    markAll.disabled = busy || !supported.length;
  }
}

function updateDnsImportMarkAll() {
  const markAll = $("dns-import-mark-all");
  if (!markAll) return;
  const supported = dnsImportItems.filter((item) => item.supported);
  const selected = supported.filter((item) => item._checked).length;
  markAll.checked = supported.length > 0 && selected === supported.length;
  markAll.indeterminate = selected > 0 && selected < supported.length;
}

function updateDnsImportRowStatus(item) {
  const el = document.querySelector(
    '#dns-import-list [data-status-idx="' + item._index + '"]'
  );
  if (!el) return;
  el.textContent = item._status || (item.supported ? "не проверено" : item.reason || "не поддерживается");
  el.className = "dns-imp-status" + (item._ok === true ? " ok" : item._ok === false ? " err" : "");
  el.title = el.textContent;
}

function renderDnsImportList() {
  const box = $("dns-import-list");
  if (!box) return;
  box.replaceChildren();
  if (!dnsImportItems.length) {
    box.append(emptyNote("В списках не найдено DNS-серверов"));
    updateDnsImportMarkAll();
    return;
  }
  for (const item of dnsImportItems) {
    const row = document.createElement("div");
    row.className = "dns-import-row-item" + (item.supported ? "" : " unsupported");
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.disabled = dnsImportBusy || !item.supported;
    cb.checked = Boolean(item._checked);
    cb.dataset.importIdx = String(item._index);
    cb.title = item.supported ? "Отметить для импорта" : (item.reason || "не поддерживается");
    cb.addEventListener("change", () => {
      item._checked = cb.checked;
      updateDnsImportMarkAll();
    });
    const name = document.createElement("span");
    name.className = "dns-imp-name";
    name.textContent = item.name || "DNS";
    name.title = item.name || "";
    const proto = document.createElement("span");
    proto.className = "dns-imp-proto";
    proto.textContent = item.protocol_label || item.protocol || "—";
    const addr = document.createElement("span");
    addr.className = "dns-imp-addr";
    addr.textContent = item.address || (item.servers || []).join(", ") || "—";
    addr.title = addr.textContent;
    const status = document.createElement("span");
    status.className = "dns-imp-status";
    status.dataset.statusIdx = String(item._index);
    row.append(cb, name, proto, addr, status);
    box.append(row);
    updateDnsImportRowStatus(item);
  }
  updateDnsImportMarkAll();
}

export function openDnsImport() {
  const overlay = $("dns-import-overlay");
  if (!overlay) return;
  if (!($("dns-import-urls")?.value || "").trim()) {
    $("dns-import-urls").value = DNS_IMPORT_DEFAULT_URLS.join("\n");
  }
  if (!($("dns-import-test-domain")?.value || "").trim()) {
    $("dns-import-test-domain").value = "iana.org";
  }
  if ($("dns-import-concurrency") && !$("dns-import-concurrency").value) {
    $("dns-import-concurrency").value = "15";
  }
  dnsImportBusy = false;
  dnsImportItems = [];
  if ($("dns-import-settings-pane")) $("dns-import-settings-pane").hidden = false;
  if ($("dns-import-results-pane")) $("dns-import-results-pane").hidden = true;
  if ($("dns-import-status")) $("dns-import-status").textContent = "";
  if ($("dns-import-result-status")) $("dns-import-result-status").textContent = "";
  updateDnsImportControls();
  overlay.classList.remove("hidden");
}

export function closeDnsImport() {
  if (dnsImportBusy) return;
  $("dns-import-overlay")?.classList.add("hidden");
}

export function resetDnsImportDefaults() {
  if ($("dns-import-urls")) $("dns-import-urls").value = DNS_IMPORT_DEFAULT_URLS.join("\n");
  if ($("dns-import-test-domain")) $("dns-import-test-domain").value = "iana.org";
  if ($("dns-import-concurrency")) $("dns-import-concurrency").value = "15";
  if ($("dns-import-status")) $("dns-import-status").textContent = "Настройки сброшены";
}

export async function loadDnsImportList() {
  if (dnsImportBusy) return;
  const urls = dnsImportUrls();
  const status = $("dns-import-status");
  if (!urls.length) {
    if (status) status.textContent = "Укажите хотя бы один URL списка DNS";
    return;
  }
  dnsImportBusy = true;
  updateDnsImportControls();
  if (status) status.textContent = "Загружаю списки DNS из сети…";
  try {
    const data = await api("/api/dns/servers/fetch-list", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ urls }),
    });
    dnsImportBusy = false;
    dnsImportItems = (data.items || []).map((item, index) => ({
      ...item,
      _index: index,
      _checked: false,
      _ok: null,
      _status: "",
    }));
    const totals = data.totals || {};
    const errors = (data.sources || [])
      .filter((source) => !source.ok)
      .map((source) => source.url + ": " + source.error);
    if ($("dns-import-info")) {
      $("dns-import-info").textContent =
        "Найдено: " + (totals.total || 0) +
        " · поддерживаются: " + (totals.supported || 0) +
        " · не поддерживаются: " + (totals.unsupported || 0) +
        (errors.length ? " · ошибки загрузки: " + errors.join("; ") : "");
    }
    if ($("dns-import-result-status")) $("dns-import-result-status").textContent = "";
    if ($("dns-import-settings-pane")) $("dns-import-settings-pane").hidden = true;
    if ($("dns-import-results-pane")) $("dns-import-results-pane").hidden = false;
    renderDnsImportList();
    updateDnsImportControls();
  } catch (error) {
    dnsImportBusy = false;
    updateDnsImportControls();
    if (status) status.textContent = "Ошибка загрузки: " + error.message;
  }
}

export function toggleDnsImportMarkAll() {
  if (dnsImportBusy) return;
  const checked = Boolean($("dns-import-mark-all")?.checked);
  for (const item of dnsImportItems) {
    if (item.supported) item._checked = checked;
  }
  renderDnsImportList();
}

export async function checkDnsImportEntries(all = false) {
  if (dnsImportBusy) return;
  const targets = dnsImportItems.filter((item) =>
    item.supported && (all || item._checked)
  );
  if (!targets.length) {
    showToast(all ? "Нет поддерживаемых серверов" : "Отметьте серверы для проверки", "err");
    return;
  }
  const testHost = ($("dns-import-test-domain")?.value || "").trim() || "iana.org";
  let concurrency = parseInt($("dns-import-concurrency")?.value || "15", 10);
  if (!Number.isFinite(concurrency) || concurrency < 1) concurrency = 15;
  concurrency = Math.min(32, concurrency);
  for (const item of targets) { item._ok = null; item._status = "ожидает"; }
  dnsImportBusy = true;
  updateDnsImportControls();
  renderDnsImportList();
  const resultStatus = $("dns-import-result-status");
  let next = 0;
  let done = 0;
  let okCount = 0;
  let failCount = 0;
  const progress = () => {
    if (!resultStatus) return;
    resultStatus.textContent =
      "Проверка (" + testHost + "): " + done + "/" + targets.length +
      " · OK: " + okCount + " · ошибок: " + failCount;
  };
  progress();
  async function worker() {
    while (next < targets.length) {
      const item = targets[next++];
      item._status = "Проверяю…";
      updateDnsImportRowStatus(item);
      try {
        const data = await api("/api/dns/servers/test", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: item.name || "",
            protocol: item.protocol,
            servers: item.servers || [],
            host_ip: item.host_ip || "",
            pins: item.pins || [],
            dnssec: Boolean(item.dnssec),
            test_host: testHost,
          }),
        });
        const check = data.check || {};
        item._ok = Boolean(check.ok && !check.partial);
        item._status = dnsCheckSummary(check, item.protocol);
      } catch (error) {
        item._ok = false;
        item._status = "ошибка: " + error.message;
      }
      if (item._ok) okCount += 1;
      else failCount += 1;
      done += 1;
      updateDnsImportRowStatus(item);
      progress();
    }
  }
  try {
    await Promise.all(Array.from(
      { length: Math.min(concurrency, targets.length) }, () => worker()
    ));
  } finally {
    dnsImportBusy = false;
    updateDnsImportControls();
    updateDnsImportMarkAll();
    if (resultStatus) {
      resultStatus.textContent =
        "Проверено: " + targets.length + " · OK: " + okCount +
        " · ошибок: " + failCount + " · домен: " + testHost;
    }
  }
}

export async function importDnsMarked() {
  if (dnsImportBusy) return;
  const chosen = dnsImportItems.filter((item) => item.supported && item._checked);
  if (!chosen.length) {
    showToast("Отметьте серверы для импорта", "err");
    return;
  }
  dnsImportBusy = true;
  updateDnsImportControls();
  const resultStatus = $("dns-import-result-status");
  let added = 0;
  let lastPayload = null;
  const errors = [];
  try {
    for (let i = 0; i < chosen.length; i += 1) {
      const item = chosen[i];
      if (resultStatus) {
        resultStatus.textContent = "Импорт: " + (i + 1) + "/" + chosen.length + "…";
      }
      try {
        const data = await api("/api/dns/servers", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: item.name || "",
            protocol: item.protocol,
            servers: item.servers || [],
            host_ip: item.host_ip || "",
            pins: item.pins || [],
            dnssec: Boolean(item.dnssec),
          }),
        });
        added += 1;
        lastPayload = data;
        item._imported = true;
      } catch (error) {
        errors.push((item.name || "DNS") + ": " + error.message);
      }
    }
  } finally {
    dnsImportBusy = false;
    updateDnsImportControls();
  }
  if (lastPayload) renderDnsServers(lastPayload);
  if (added > 0) {
    const summary = "Импортировано: " + added +
      (errors.length ? " · пропущено: " + errors.length : "");
    showToast(summary, errors.length ? "info" : "ok");
    log("DNS импорт: " + summary, errors.length ? "err" : "ok");
    closeDnsImport();
    await loadDnsServers();
  } else if (resultStatus) {
    resultStatus.textContent = "Ничего не импортировано: " +
      (errors.length ? errors.slice(0, 3).join("; ") : "ошибка");
  }
  if (errors.length) {
    showToast(errors[0], "err");
  }
}

export async function dnsServerAction(id, action, btn) {
    if (dnsServersBusy) return;
    const srv = dnsServersData && (dnsServersData.servers || []).find((s) => s.id === id);
    const title = srv ? (srv.name || id) : id;
    if (action === "activate") {
      const label = srv ? dnsProtoLabel(srv.protocol) : "DNS";
      const ok = await confirmDialog(
        "Переключить SmartDNS на DNS «" + title + "» (" + label + ")?\n\nДоступность выбранного сервера будет проверена; после смены проверяется policy routing (ip rule 0x100 → table 100) и восстанавливается при необходимости. При ошибке настройки откатываются.",
        { title: "Подключение DNS" }
      );
      if (!ok) return;
    }
    if (action === "delete") {
      const ok = await confirmDialog("Удалить DNS-сервер «" + title + "»?", {
        title: "Удаление DNS-сервера", danger: true,
      });
      if (!ok) return;
    }
    dnsServersBusy = true;
    const oldTitle = btn ? btn.title : "";
    if (btn) {
      btn.disabled = true;
      btn.classList.add("busy");
      btn.title = action === "check" ? "Проверяю…" : "Выполняю…";
    }
    try {
      const data = await api("/api/dns/servers/action", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id, action }),
      });
      renderDnsServers(data);
      if (action === "activate") {
        const msg = data.message || "DNS подключён";
        showToast(data.policy_restored
          ? "DNS подключён, policy routing восстановлен"
          : "DNS подключён", "ok");
        log(msg, "ok");
      } else if (action === "check") {
        const check = data.check || {};
        const result = data.message || (check.ok ? "Проверка: OK" : "Проверка: ошибка");
        showToast(result, check.ok && !check.partial ? "ok" : "err");
        await refreshDnsMonitor(true);
      } else {
        showToast("DNS-сервер удалён", "ok");
      }
    } catch (error) {
      showToast(error.message, "err");
      await loadDnsServers();
    } finally {
      dnsServersBusy = false;
      if (btn) {
        btn.disabled = false;
        btn.classList.remove("busy");
        btn.title = oldTitle;
      }
    }
  }

export async function loadSplitLog() {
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

export function updateSplitLogTimer() {
    const enabled = activeTab() === "split" && commonView === "log" && $("split-log-auto").checked;
    if (splitLogTimer) {
      clearInterval(splitLogTimer);
      splitLogTimer = null;
    }
    if (enabled) splitLogTimer = setInterval(loadSplitLog, 5000);
  }

export function fitScrollView(id) {
    const view = $(id);
    if (!view || view.hidden) return;
    const top = view.getBoundingClientRect().top;
    view.style.maxHeight = Math.max(220, window.innerHeight - top - 20) + "px";
    view.style.overflow = "auto";
  }

export function fitHopeless() {
    const textarea = $("split-hopeless-text");
    const view = $("common-view") || $("split-view");
    if (!textarea || !view || view.hidden) return;
    const top = view.getBoundingClientRect().top;
    const height = Math.max(220, window.innerHeight - top - 20);
    textarea.style.height = Math.max(140, height - 120) + "px";
    textarea.style.maxHeight = (height - 120) + "px";
  }

export function fitSplitView() {
    fitScrollView("split-view");
    fitHopeless();
  }

export function fitCommonView() {
    fitScrollView("common-view");
    fitHopeless();
  }

export function fitCurrent() {
    if (commonView) fitCommonView();
    else if (sourcePane === "settings") fitScrollView("settings-view");
    else if (sourcePane === "servers") fitScrollView("servers-view");
    else fitSplitView();
  }

export function loadCommonView(name) {
    if (name === "tspu") loadVpnLists();
    if (name === "hopeless") { loadVpnLists(); loadHopelessText(); }
    if (name === "log") loadSplitLog();
  }

export function showPane() {
    const isCommon = Boolean(commonView);
    document.querySelectorAll("[data-vpn-level]").forEach((btn) => {
      btn.classList.toggle("active", !isCommon && btn.dataset.vpnLevel === sourcePane);
    });
    document.querySelectorAll("[data-split-view]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.splitView === commonView);
    });
    const common = $("level-common");
    const settings = $("level-settings");
    const servers = $("level-servers");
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
    } else if (sourcePane === "settings") {
      loadVpnSettings();
      fitScrollView("settings-view");
    }
    updateSplitLogTimer();
  }

export function selectSource(name) {
    sourcePane = name === "servers" ? "servers" : "settings";
    commonView = null;
    showPane();
  }

export function selectCommonView(name) {
    commonView = name;
    showPane();
  }
