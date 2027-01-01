// vpn-settings.js — часть фронтенда Smart DPI VPN (ES-модуль; импортируется из wire.js и других модулей).
// --- Настройки VPN-блока (подвкладка «Настройки» в Smart VPN) -----------

import { $, api, log, showToast } from "./core.js";
import { loadServices } from "./system.js";

export let vpnSettingsData = null;

export function setVpnSettingsResult(text) {
    const el = $("vpn-settings-result");
    if (el) el.textContent = text || "";
  }

export function renderVpnSettingsSummary(core) {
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
        "Ручные списки — файлы на роутере: /var/lib/smart-dpi-vpn/vpn/manual-domains.txt и manual-ips.txt; " +
        "добавлять и редактировать ручные цели можно в разделе «VPN-цели» → «Ручные цели VPN-блока».";
    }
  }

export const VPN_SETTINGS_NUM = [
    ["set-relay-learn-n", "relay_learn_n", "learned: целое 1..5", 1, 5, true],
    ["set-relay-hopeless-n", "relay_hopeless_n", "hopeless: целое 1..5", 1, 5, true],
    ["set-relay-ok-n", "relay_ok_n", "возврат: целое 1..10", 1, 10, true],
    ["set-relay-direct-retry-interval", "relay_direct_retry_interval", "интервал возврата 10..600 с", 10, 600, false],
    ["set-relay-connect-timeout", "relay_connect_timeout", "connect 1..15 с", 1, 15, false],
    ["set-relay-first-byte-timeout", "relay_first_byte_timeout", "первые байты 1..20 с", 1, 20, false],
    ["set-relay-socks-timeout", "relay_socks_timeout", "socks 1..15 с", 1, 15, false],
    ["set-relay-initial-read-timeout", "relay_initial_read_timeout", "чтение запроса 0.5..10 с", 0.5, 10, false],
    ["set-domain-ttl", "domain_ttl", "domain TTL 600..604800 с", 600, 604800, true],
    ["set-ip-ttl", "ip_ttl", "IP TTL 300..86400 с", 300, 86400, true],
    ["set-hopeless-ttl", "hopeless_ttl", "hopeless TTL 600..604800 с", 600, 604800, true],
    ["set-max-targets", "max_targets", "лимит целей 5..500", 5, 500, true],
    ["set-l4-cycle-sec", "l4_cycle_sec", "L4 цикл 10..300 с", 10, 300, true],
    ["set-l4-fail-n", "l4_fail_n", "L4 fail_n 1..10", 1, 10, true],
    ["set-l4-bare-fail-n", "l4_bare_fail_n", "L4 bare_fail_n 1..20", 1, 20, true],
    ["set-l4-ok-n", "l4_ok_n", "L4 ok_n 1..10", 1, 10, true],
    ["set-l4-hopeless-n", "l4_hopeless_n", "L4 hopeless_n 1..10", 1, 10, true],
    ["set-l4-probe-timeout", "l4_probe_timeout", "L4 таймаут 1..30 с", 1, 30, true],
    ["set-missing-retention-days", "missing_retention_days", "missing 1..90 дн", 1, 90, true],
    ["set-default-auto-refresh-hours", "default_auto_refresh_hours", "автообновление 1..48 ч", 1, 48, true],
    ["set-ping-timeout", "ping_timeout", "таймаут пинга 0.5..10 с", 0.5, 10, false],
    ["set-ping-interval-min", "ping_interval_min", "интервал пингов 1..60 мин", 1, 60, true],
    ["set-hy2-ping-timeout", "hy2_ping_timeout", "таймаут Hysteria2 1..20 с", 1, 20, false],
    ["set-nightly-hour", "nightly_hour", "ночное обслуживание 0..23 ч", 0, 23, true],
    ["set-failover-after", "failover_after", "failover_after 1..10", 1, 10, true],
    ["set-failover-interval", "failover_interval", "интервал health 15..600 с", 15, 600, false],
    ["set-min-speed-mbps", "min_speed_mbps", "мин. скорость 0..100", 0, 100, false],
    ["set-buffer-bytes", "buffer_bytes", "буфер relay 4096..65536", 4096, 65536, true],
    ["set-log-max-bytes", "log_max_bytes", "лог relay 65536..20971520", 65536, 20971520, true],
    ["set-xray-ping-interval", "xray_ping_interval", "XRAY пинг 60..3600 с", 60, 3600, false],
    ["set-xray-ping-timeout", "xray_ping_timeout", "XRAY таймаут 0.5..15 с", 0.5, 15, false],
    ["set-speed-ttl", "speed_ttl", "TTL скорости 60..604800 с", 60, 604800, true],
    ["set-failover-tries", "failover_tries", "failover tries 1..10", 1, 10, true],
    ["set-failover-cooldown", "failover_cooldown", "cooldown 10..3600 с", 10, 3600, false],
    ["set-probe-batch", "probe_batch", "probe_batch 1..50", 1, 50, true],
    ["set-probe-timeout", "probe_timeout", "probe_timeout 1..30 с", 1, 30, true],
    ["set-geoip-update-days", "geoip_update_days", "обновлять GeoIP 1..90 дн", 1, 90, true],
  ];

export const VPN_SETTINGS_BOOL = [
    ["set-l4-enabled", "l4_enabled"],
    ["set-probe-returns", "probe_returns"],
    ["set-nightly-enabled", "nightly_maintenance"],
  ];

export const VPN_SETTINGS_TEXT = [
    ["set-health-url", "health_url"],
    ["set-skip-suffixes", "skip_suffixes"],
    ["set-skip-countries", "skip_countries"],
  ];

export async function loadVpnSettings(keepResult) {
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
      for (const [id, key] of VPN_SETTINGS_NUM) {
        if ($(id)) $(id).value = settings[key] !== undefined && settings[key] !== null ? String(settings[key]) : "";
      }
      for (const [id, key] of VPN_SETTINGS_BOOL) {
        if ($(id)) $(id).checked = Boolean(settings[key]);
      }
      for (const [id, key] of VPN_SETTINGS_TEXT) {
        const el = $(id);
        if (!el) continue;
        if (key === "skip_countries") {
          el.value = Array.isArray(settings[key]) ? settings[key].join(", ") : String(settings[key] || "");
        } else if (Array.isArray(settings[key])) {
          el.value = settings[key].join("\n");
        } else {
          el.value = settings[key] !== undefined && settings[key] !== null ? String(settings[key]) : "";
        }
      }
      loadGeoStatus();
      if ($("set-fail-policy-hint")) {
        $("set-fail-policy-hint").textContent = failOpen
          ? "VPN-трафик пускается напрямую, если туннель недоступен"
          : "по умолчанию: VPN-трафик удерживается при мёртвом туннеле";
      }
      if ($("set-dns-mode-hint")) {
        $("set-dns-mode-hint").textContent = dnsVpn
          ? "DNS для доменов из VPN-списка идёт через туннель (127.0.0.1:5354)"
          : "DNS идёт как обычно: dnsmasq → systemd-resolved → SmartDNS";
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

export async function loadGeoStatus() {
    const el = $("geoip-status");
    if (!el) return;
    try {
      const st = await api("/api/vpn/geo/status");
      const codes = (st.codes || []).map((c) => String(c).toUpperCase());
      const countries = st.countries || {};
      const errs = codes.filter((c) => (countries[c.toLowerCase()] || {}).error);
      const hours = st.updated_at ? Math.max(0, Math.round((Date.now() / 1000 - Number(st.updated_at)) / 3600)) : null;
      const when = hours === null ? "не обновлялась" : (hours < 1 ? "обновлена <1 ч назад" : "обновлена " + hours + " ч назад");
      el.textContent = (codes.length ? codes.join("/") : "выкл") +
        " · " + (st.total_networks || 0) + " сетей · " + when +
        (errs.length ? " · ошибки: " + errs.join(", ") : "");
      el.style.color = errs.length ? "var(--amber)" : "";
    } catch (error) {
      el.textContent = "статус недоступен: " + error.message;
    }
  }

export async function refreshGeoip() {
    const btn = $("btn-geoip-refresh");
    if (btn) btn.disabled = true;
    const el = $("geoip-status");
    if (el) el.textContent = "обновляю GeoIP…";
    try {
      const data = await api("/api/vpn/geo/refresh", { method: "POST" });
      showToast(data.ok ? "GeoIP обновлён" : "GeoIP: есть ошибки обновления", data.ok ? "ok" : "err");
      log("GeoIP: " + (data.detail || "обновлено").slice(0, 200), data.ok ? "ok" : "err");
      await loadGeoStatus();
      await loadVpnSettings(true);
    } catch (error) {
      if (el) el.textContent = "ошибка: " + error.message;
      showToast(error.message, "err");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

export async function saveVpnSettings() {
    const btn = $("btn-vpn-settings-save");
    const failOpen = Boolean($("set-fail-open") && $("set-fail-open").checked);
    const dnsVpn = Boolean($("set-dns-vpn") && $("set-dns-vpn").checked);
    const payload = {
      fail_policy: failOpen ? "open" : "closed",
      dns_mode: dnsVpn ? "vpn_for_targets" : "direct",
    };
    for (const [id, key, label, lo, hi, isInt] of VPN_SETTINGS_NUM) {
      const el = $(id);
      const raw = el ? String(el.value || "").trim() : "";
      const num = Number(raw);
      if (!raw || !Number.isFinite(num) || num < lo || num > hi || (isInt && !Number.isInteger(num))) {
        const msg = "Проверьте поле: " + label;
        setVpnSettingsResult("ошибка: " + msg);
        showToast(msg, "err");
        if (el) el.focus();
        return;
      }
      payload[key] = num;
    }
    for (const [id, key] of VPN_SETTINGS_BOOL) {
      if ($(id)) payload[key] = Boolean($(id).checked);
    }
    const urlEl = $("set-health-url");
    const url = urlEl ? urlEl.value.trim() : "";
    if (!/^https?:\/\//.test(url) || url.length > 500) {
      setVpnSettingsResult("ошибка: health URL должен начинаться с http(s)://");
      showToast("Проверьте health URL", "err");
      if (urlEl) urlEl.focus();
      return;
    }
    payload.health_url = url;
    const suffixEl = $("set-skip-suffixes");
    const suffixes = [];
    for (const rawLine of String(suffixEl ? suffixEl.value : "").split(/[\n,]+/)) {
      for (const part of rawLine.trim().split(/\s+/)) {
        const dom = part.trim().toLowerCase().replace(/^\.+/, "");
        if (dom && !suffixes.includes(dom)) suffixes.push(dom);
      }
    }
    if (suffixes.length > 200) {
      setVpnSettingsResult("ошибка: слишком много доменов-исключений (макс. 200)");
      showToast("Домены-исключения: макс. 200", "err");
      return;
    }
    payload.skip_suffixes = suffixes;
    const countries = [];
    const countriesEl = $("set-skip-countries");
    for (const part of String(countriesEl ? countriesEl.value : "").split(/[\s,]+/)) {
      const code = part.trim().toLowerCase();
      if (!code) continue;
      if (!/^[a-z]{2}$/.test(code)) {
        setVpnSettingsResult("ошибка: страны — ISO-коды по 2 буквы (ru, by, kz)");
        showToast("Проверьте список стран GeoIP", "err");
        if (countriesEl) countriesEl.focus();
        return;
      }
      if (!countries.includes(code)) countries.push(code);
    }
    if (countries.length > 50) {
      setVpnSettingsResult("ошибка: слишком много стран (макс. 50)");
      showToast("GeoIP: макс. 50 стран", "err");
      return;
    }
    payload.skip_countries = countries;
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
        ", dns_mode=" + payload.dns_mode +
        ", learned×" + payload.relay_learn_n + ", hopeless×" + payload.relay_hopeless_n +
        ", TTL " + payload.domain_ttl + "/" + payload.ip_ttl + "/" + payload.hopeless_ttl + " с" +
        ", L4 " + (payload.l4_enabled ? "вкл" : "выкл") + ", целей " + payload.max_targets +
        ", missing " + payload.missing_retention_days + " дн, автообновление " + payload.default_auto_refresh_hours + " ч" +
        ", GeoIP " + (payload.skip_countries.length ? payload.skip_countries.map((c) => c.toUpperCase()).join("/") : "выкл") +
        (bad.length ? " (не применено: " + bad.join(", ") + ")" : "");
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
