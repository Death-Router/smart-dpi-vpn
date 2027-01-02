// Модульные (поведенческие) тесты чистых функций фронтенда и renderStatus.
// Запуск: node tests/js_unit_tests.js app/static/js
// Модули грузятся как ES-модули (package.json type=module в app/static/js),
// DOM — минимальная заглушка с реестром элементов по id.
const path = require('path');
const { pathToFileURL } = require('url');

const dir = process.argv[2];
const names = [
  'core.js', 'config.js', 'strategies.js', 'presets.js', 'lists.js', 'backups.js',
  'system.js', 'vpn-core.js', 'vpn-servers.js', 'vpn-settings.js', 'vpn-targets.js',
  'upgrades.js', 'wire.js',
];

async function main() {

function clearChildren(node) {
  if (!node || typeof node !== 'object') return;
  for (const child of node.children || []) {
    if (child && typeof child === 'object') {
      if (child.id && elements[child.id] === child) delete elements[child.id];
      clearChildren(child);
    }
  }
  if (Array.isArray(node.children)) node.children.length = 0;
  if (Array.isArray(node.childNodes)) node.childNodes.length = 0;
}
function mkEl(tag = 'div') {
  const el = {
    tagName: String(tag).toUpperCase(),
    _id: '',
    get id() { return el._id; },
    set id(v) {
      if (el._id && elements[el._id] === el) delete elements[el._id];
      el._id = String(v || '');
      if (el._id) elements[el._id] = el;
    },
    _text: '',
    _html: '',
    _className: '',
    _handlers: {},
    value: '',
    checked: false,
    style: {},
    dataset: {},
    open: false,
    title: '',
    disabled: false,
    hidden: false,
    type: '',
    placeholder: '',
    spellcheck: true,
    htmlFor: '',
    children: [],
    childNodes: [],
    _attrs: {},
    classList: {
      _s: new Set(),
      _sync() { el._className = Array.from(this._s).join(' '); },
      add(...c) { c.forEach((x) => this._s.add(x)); this._sync(); },
      remove(...c) { c.forEach((x) => this._s.delete(x)); this._sync(); },
      toggle(c, f) {
        if (f === undefined) { this._s.has(c) ? this._s.delete(c) : this._s.add(c); }
        else if (f) this._s.add(c); else this._s.delete(c);
        this._sync();
      },
      contains(c) { return this._s.has(c); },
    },
    get className() { return el._className; },
    set className(v) {
      el._className = String(v);
      el.classList._s = new Set(el._className.split(/\s+/).filter(Boolean));
    },
    addEventListener(type, fn) { (el._handlers[type] ||= []).push(fn); },
    removeEventListener(type, fn) {
      const list = el._handlers[type] || [];
      el._handlers[type] = list.filter((item) => item !== fn);
    },
    click() {
      const event = { target: el, currentTarget: el, preventDefault() {}, stopPropagation() {} };
      for (const fn of (el._handlers.click || []).slice()) fn(event);
    },
    setAttribute(k, v) { el._attrs[k] = String(v); },
    removeAttribute(k) { delete el._attrs[k]; },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(el._attrs, k) ? el._attrs[k] : null; },
    append(...nodes) { for (const n of nodes) { el.children.push(n); el.childNodes.push(n); } },
    appendChild(n) { el.children.push(n); el.childNodes.push(n); return n; },
    prepend(...nodes) { el.children.unshift(...nodes); el.childNodes.unshift(...nodes); },
    replaceChildren(...nodes) {
      clearChildren(el);
      for (const n of nodes) { el.children.push(n); el.childNodes.push(n); }
    },
    remove() {},
    insertBefore(n, ref) {
      const idx = el.children.indexOf(ref);
      if (idx < 0) el.children.push(n);
      else el.children.splice(idx, 0, n);
    },
    querySelector() { return mkEl(); },
    querySelectorAll() { return []; },
    closest() { return null; },
    focus() {},
    contains() { return false; },
    scrollIntoView() {},
    get firstChild() { return el.childNodes[0] || null; },
    get lastElementChild() { return el.children[el.children.length - 1] || null; },
    get textContent() { return el._text; },
    set textContent(v) {
      el._text = String(v);
      clearChildren(el);
    },
    get innerHTML() { return el._html; },
    set innerHTML(v) { el._html = String(v); if (v === '') { el._text = ''; clearChildren(el); } },
  };
  return el;
}

const elements = {};
const document = {
  getElementById(id) {
    if (!elements[id]) { elements[id] = mkEl(); elements[id].id = id; }
    return elements[id];
  },
  querySelector() { return mkEl(); },
  querySelectorAll() { return []; },
  createElement(tag) { return mkEl(tag); },
  createTextNode(t) { return { textContent: String(t), nodeType: 3 }; },
  createDocumentFragment() { return mkEl('fragment'); },
  addEventListener() {},
  removeEventListener() {},
  body: mkEl('body'),
  documentElement: mkEl('html'),
  head: mkEl('head'),
  activeElement: null,
  contains() { return false; },
};

const storage = { getItem() { return null; }, setItem() {}, removeItem() {} };
const pending = () => new Promise(() => {});
const startupFetches = [];
const startupIntervals = [];
let fetchMock = null;
function jsonResponse(data) {
  return Promise.resolve({
    status: 200,
    ok: true,
    json: async () => data,
  });
}
async function withFetch(handler, fn) {
  const previous = fetchMock;
  fetchMock = handler;
  try {
    return await fn();
  } finally {
    fetchMock = previous;
  }
}
function setGlobal(name, value) {
  try {
    Object.defineProperty(globalThis, name, { value, writable: true, configurable: true });
  } catch (e) {
    globalThis[name] = value;
  }
}
setGlobal('document', document);
setGlobal('navigator', { userAgent: 'node', clipboard: { writeText() { return Promise.resolve(); } } });
setGlobal('location', { href: 'http://127.0.0.1/', origin: 'http://127.0.0.1', protocol: 'http:', host: '127.0.0.1' });
setGlobal('sessionStorage', storage);
setGlobal('localStorage', storage);
setGlobal('addEventListener', () => {});
setGlobal('removeEventListener', () => {});
setGlobal('fetch', (url, options) => {
  if (fetchMock) return fetchMock(url, options);
  startupFetches.push(String(url));
  return pending();
});
setGlobal('setTimeout', () => 1);
setGlobal('setInterval', (fn, ms) => {
  startupIntervals.push({ name: fn && fn.name, ms });
  return 1;
});
setGlobal('clearTimeout', () => {});
setGlobal('clearInterval', () => {});
setGlobal('requestAnimationFrame', () => 1);
setGlobal('cancelAnimationFrame', () => {});
setGlobal('URL', URL);
setGlobal('URLSearchParams', URLSearchParams);
setGlobal('performance', { now: () => 0 });
setGlobal('btoa', (s) => Buffer.from(String(s), 'binary').toString('base64'));
setGlobal('atob', (s) => Buffer.from(String(s), 'base64').toString('binary'));
setGlobal('TextEncoder', TextEncoder);
setGlobal('window', globalThis);
setGlobal('self', globalThis);

const modules = {};
for (const name of names) {
  modules[name] = await import(pathToFileURL(path.join(dir, name)).href);
}
const G = Object.assign({}, ...names.map((name) => modules[name]));
// Фиксируем «сейчас» для fmtAgo: 1800000000 c.
Date.now = () => 1800000000000;

let passed = 0;
let failed = 0;
const tests = [];
function test(name, fn) {
  tests.push({ name, fn });
}
async function runTests() {
  for (const { name, fn } of tests) {
    try {
      await fn();
      passed += 1;
      console.log('OK', name);
    } catch (e) {
      failed += 1;
      console.log('FAIL', name, '\n ', (e && e.stack) || e);
    }
  }
  if (failed > 0) {
    console.log(`FAILED ${failed}, passed ${passed}`);
    process.exit(1);
  }
  console.log(`ALL OK (${passed})`);
  Promise.resolve().then(() => process.exit(0));
}
function eq(actual, expected, msg = '') {
  if (actual !== expected) {
    throw new Error(`${msg} ожидалось ${JSON.stringify(expected)}, получено ${JSON.stringify(actual)}`);
  }
}
function ok(value, msg = 'ожидалось истинное значение') {
  if (!value) throw new Error(msg);
}
function walk(node, fn) {
  if (!node || typeof node !== 'object') return;
  fn(node);
  for (const child of node.children || []) walk(child, fn);
}
function byTag(node, tag) {
  const out = [];
  walk(node, (n) => { if (n.tagName === tag) out.push(n); });
  return out;
}
function byClass(node, cls) {
  const out = [];
  walk(node, (n) => {
    if (typeof n.className === 'string' && n.className.split(/\s+/).includes(cls)) out.push(n);
  });
  return out;
}
function allText(node) {
  const parts = [];
  walk(node, (n) => { if (typeof n.textContent === 'string' && n.textContent) parts.push(n.textContent); });
  return parts.join(' | ');
}
function byId(node, id) {
  let found = null;
  walk(node, (n) => { if (n.id === id) found = n; });
  return found;
}
function installFakeTimers() {
  const real = {
    setTimeout: globalThis.setTimeout, clearTimeout: globalThis.clearTimeout,
    setInterval: globalThis.setInterval, clearInterval: globalThis.clearInterval,
  };
  let next = 1;
  const timeouts = [];
  const intervals = [];
  globalThis.setTimeout = (fn, ms) => {
    const item = { id: next++, fn, ms, cleared: false };
    timeouts.push(item);
    return item.id;
  };
  globalThis.clearTimeout = (id) => {
    const item = timeouts.find((t) => t.id === id);
    if (item) item.cleared = true;
  };
  globalThis.setInterval = (fn, ms) => {
    const item = { id: next++, fn, ms, cleared: false };
    intervals.push(item);
    return item.id;
  };
  globalThis.clearInterval = (id) => {
    const item = intervals.find((t) => t.id === id);
    if (item) item.cleared = true;
  };
  return {
    timeouts, intervals,
    activeTimeout(ms) { return timeouts.find((t) => t.ms === ms && !t.cleared); },
    activeInterval(ms) { return intervals.find((t) => t.ms === ms && !t.cleared); },
    restore() {
      globalThis.setTimeout = real.setTimeout;
      globalThis.clearTimeout = real.clearTimeout;
      globalThis.setInterval = real.setInterval;
      globalThis.clearInterval = real.clearInterval;
    },
  };
}
function streamResponse(events) {
  const text = events.map((e) => JSON.stringify(e)).join('\n') + '\n';
  const encoder = new TextEncoder();
  let sent = false;
  return {
    status: 200, ok: true,
    body: {
      getReader() {
        return {
          async read() {
            if (sent) return { done: true, value: undefined };
            sent = true;
            return { done: false, value: encoder.encode(text) };
          },
        };
      },
    },
  };
}
async function flush(count = 30) {
  for (let i = 0; i < count; i += 1) await Promise.resolve();
}

const NOW = 1800000000;

test('fmtVpnTtl', () => {
  eq(G.fmtVpnTtl(0), 'истёк');
  eq(G.fmtVpnTtl(-10), 'истёк');
  eq(G.fmtVpnTtl(null), 'истёк');
  eq(G.fmtVpnTtl(30), 'осталось 1 мин');
  eq(G.fmtVpnTtl(90), 'осталось 2 мин');
  eq(G.fmtVpnTtl(3600), 'осталось 1 ч');
  eq(G.fmtVpnTtl(5400), 'осталось 1 ч 30 мин');
  eq(G.fmtVpnTtl(7200), 'осталось 2 ч');
});

test('fmtBytes', () => {
  eq(G.fmtBytes(0), '0 B');
  eq(G.fmtBytes(1023), '1023 B');
  eq(G.fmtBytes(1024), '1 KiB');
  eq(G.fmtBytes(1536), '2 KiB');
  eq(G.fmtBytes(1048576), '1.0 MiB');
  eq(G.fmtBytes(1572864), '1.5 MiB');
  eq(G.fmtBytes(1073741824), '1.0 GiB');
  eq(G.fmtBytes(2684354560), '2.5 GiB');
});

test('fmtAgo', () => {
  eq(G.fmtAgo(0), 'ещё не обновлялась');
  eq(G.fmtAgo(''), 'ещё не обновлялась');
  eq(G.fmtAgo(NOW), 'только что');
  eq(G.fmtAgo(NOW - 89), 'только что');
  eq(G.fmtAgo(NOW - 90), '2 мин назад');
  eq(G.fmtAgo(NOW - 600), '10 мин назад');
  eq(G.fmtAgo(NOW - 7200), '2 ч назад');
  eq(G.fmtAgo(NOW - 172800), '2 дн назад');
});

test('fmtSince и fmtMtime', () => {
  eq(G.fmtSince(''), '—');
  eq(G.fmtSince(null), '—');
  eq(G.fmtSince('2026-12-25T10:20:30'), '2026-12-25 10:20');
  eq(G.fmtSince('2026-12-25 10:20:30'), '2026-12-25 10:20');
  eq(G.fmtSince('странное значение'), 'странное значение');
  eq(G.fmtMtime(''), '');
  eq(G.fmtMtime('2026-12-25T10:20'), '2026-12-25 10:20');
});

test('vpnServerSearchText: активный сервер', () => {
  const sources = [{ id: 's1', kind: 'subscription', label: 'Geodema Network', url_hint: 'https://sub.example/…' }];
  const s = {
    name: '🇩🇪 DE#1', country_ru: 'Германия', country: 'Германия', country_code: 'de', flag: '🇩🇪',
    source_ids: ['s1'], host: '203.0.113.10', port: 443, protocol: 'vless', transport: 'tcp',
    security: 'reality', state: 'active', ping: 42, speed: 37.2,
  };
  const txt = G.vpnServerSearchText(s, sources);
  for (const part of ['de#1', 'германия', 'geodema network', '203.0.113.10', '443', 'vless', 'tcp',
    'reality', 'активен', '42', '37.2']) {
    ok(txt.includes(part), `search text должен содержать ${part}: ${txt}`);
  }
  ok(!txt.includes('подписка') && !txt.includes('пинг') && !txt.includes('резерв'),
    `лишние подписи в поиске: ${txt}`);
});

test('vpnServerSearchText: missing и резерв', () => {
  const missing = { name: 'DE#1', host: '203.0.113.10', port: 443, state: 'missing', ping: null, ping_at: 1700000000, speed: null };
  const t1 = G.vpnServerSearchText(missing, []);
  ok(t1.includes('нет в подписке') && t1.includes('нет ответа'), t1);
  const reserve = { name: 'NL', host: 'h', state: 'reserve' };
  ok(G.vpnServerSearchText(reserve, []).includes('резерв'));
});

test('vpnSourceCaption и vpnRegistrySourceBadge', () => {
  eq(G.vpnRegistrySourceBadge('subscription'), 'подписка');
  eq(G.vpnRegistrySourceBadge('awg_config'), 'AWG');
  eq(G.vpnRegistrySourceBadge('manual_link'), 'ссылка');
  eq(G.vpnSourceCaption({ label: 'Geodema Network', kind: 'subscription', url_hint: 'https://sub.example/…' }), 'Geodema Network');
  eq(G.vpnSourceCaption({ label: 'XRAY подписка', kind: 'subscription', url_hint: 'https://sub.example/…' }), 'sub.example');
  eq(G.vpnSourceCaption({ label: '', kind: 'manual_link', url_hint: 'vless://…', id: 'link-1' }), 'vless://…');
  eq(G.vpnSourceCaption(null), '—');
});

test('renderStatus: DOM-заглушка обновляет тексты и кнопки', () => {
  G.renderStatus({
    state: 'active', service: 'zapret2', unit_file_state: 'enabled',
    active_since: '2026-12-25T10:20:00', mode: 'nsenter',
  });
  eq(elements['state-text'].textContent, 'работает');
  eq(elements['state-badge'].className, 'badge active');
  eq(elements['state-badge'].title, 'zapret2 · systemd');
  eq(elements['unit-file'].textContent, 'включён');
  eq(elements['active-since'].textContent, '2026-12-25 10:20');
  eq(elements['mode'].textContent, 'nsenter');
  eq(elements['btn-start'].disabled, true);
  eq(elements['btn-stop'].disabled, false);
  eq(elements['btn-restart'].disabled, false);

  G.renderStatus({ state: 'failed', service: '', unit_file_state: '', active_since: '', mode: '' });
  eq(elements['state-text'].textContent, 'ошибка');
  eq(elements['state-badge'].title, 'systemd-сервис');
  eq(elements['unit-file'].textContent, '—');
  eq(elements['active-since'].textContent, '—');
  eq(elements['btn-start'].disabled, false);
  eq(elements['btn-stop'].disabled, false);
});

test('encodeBasicAuth: ASCII и UTF-8', () => {
  eq(G.encodeBasicAuth('admin', 'secret'), 'Basic ' + Buffer.from('admin:secret', 'utf8').toString('base64'));
  eq(G.encodeBasicAuth('админ', 'пароль'), 'Basic ' + Buffer.from('админ:пароль', 'utf8').toString('base64'));
});

test('renderIndicators: DOM-заглушка строит индикаторы', () => {
  G.renderIndicators([
    { key: 'wan', label: 'WAN', ok: true, detail: 'шлюз доступен' },
    { key: 'dns', label: 'DNS', ok: false, detail: 'DoT не активен' },
    { key: 'hold', label: 'Удержание', ok: null, detail: 'fail-open' },
  ]);
  const box = elements['services-indicators'];
  eq(box.children.length, 3);
  eq(box.children[0].className, 'ind ok');
  eq(box.children[1].className, 'ind no');
  eq(box.children[2].className, 'ind idle');
  const first = box.children[0];
  eq(first.children[0].className, 'dot');
  eq(first.children[1].tagName, 'B');
  eq(first.children[1].textContent, 'WAN');
  eq(first.children[2].textContent, 'шлюз доступен');
  eq(box.children[1].children[1].textContent, 'DNS');
  eq(box.children[1].children[2].textContent, 'DoT не активен');
});

test('renderVpnCore: плоские строки ядра и мета-строка', () => {
  const wrap = G.renderVpnCore({
    timer: { state: 'active', state_label: 'работает' },
    fail_policy: 'open',
    hold: false,
    protocols: [
      { label: 'VLESS', state: 'active', state_label: 'работает', active: true, role: 'основной', detail: 'AT · 12 мс' },
      { label: 'AmneziaWG', state: 'inactive', state_label: 'остановлен', active: false, role: 'резерв', detail: 'свои конфиги' },
    ],
    lists: { learned: 2, learned_ips: 1, hopeless: 3 },
  });
  eq(wrap.className, 'vpn-core-flat');
  const rows = byClass(wrap, 'vpn-row');
  eq(rows.length, 3);
  ok(allText(rows[0]).includes('VPN ядро'));
  ok(allText(rows[0]).includes('таймер 10 с · политика: open'));
  eq(byClass(rows[0], 'badge')[0].className, 'badge active');
  const vless = allText(rows[1]);
  ok(vless.includes('VLESS') && vless.includes('активен · основной · AT · 12 мс'), vless);
  const awg = allText(rows[2]);
  ok(awg.includes('AmneziaWG') && awg.includes('резерв · свои конфиги'), awg);
  eq(byClass(rows[2], 'badge')[0].className, 'badge inactive');
  eq(byClass(wrap, 'vpn-core-meta')[0].textContent,
    'списки: 2 domains · 1 IP · 3 безнад. · удержание: нет');
});

test('renderVpnSettingsSummary: сводка и пустое состояние', () => {
  G.renderVpnSettingsSummary(null);
  eq(elements['vpn-settings-summary'].textContent, 'VPN-ядро: статус недоступен');
  eq(elements['vpn-settings-lists-info'].textContent, '—');

  G.renderVpnSettingsSummary({
    timer: { state_label: 'работает' }, fail_policy: 'closed', hold: true,
    lists: { learned: 2, learned_ips: 1, hopeless: 3 },
  });
  eq(elements['vpn-settings-summary'].textContent,
    'VPN-ядро: таймер работает · политика: closed · удержание: да · списки: 2 domains · 1 IP · 3 безнад.');
  ok(elements['vpn-settings-lists-info'].textContent.includes('/var/lib/smart-dpi-vpn/vpn/manual-domains.txt'));
  ok(elements['vpn-settings-lists-info'].textContent.includes('VPN-цели'));
  ok(!elements['vpn-settings-lists-info'].textContent.includes('позже'));
});

test('renderVpnLists: learned/IP/hopeless и ручные списки', () => {
  G.renderVpnLists({
    counts: { learned: 1, learned_ips: 1, hopeless: 1, manual_domains: 2, manual_ips: 1 },
    learned: [{ value: 'example.com', expires_in: 120 }],
    learned_ips: [{ value: '203.0.113.7', expires_in: 3600 }],
    hopeless: [{ value: 'bad.example', expires_in: 0 }],
    manual_domains: ['a.com', 'b.com'],
    manual_ips: ['1.2.3.4'],
  });
  eq(elements['split-tspu-count'].textContent, '(1 domains · 1 IP)');
  eq(elements['vpn-hopeless-count'].textContent, '(1)');
  const targets = elements['vpn-targets-list'];
  eq(targets.children.length, 2);
  const learnedRow = targets.children[0];
  eq(learnedRow.className, 'split-item');
  eq(byClass(learnedRow, 'badge')[0].className, 'badge active');
  eq(byClass(learnedRow, 'badge')[0].textContent, 'домен');
  eq(byClass(learnedRow, 'mono')[0].textContent, 'example.com');
  eq(byClass(learnedRow, 'vpn-ttl')[0].textContent, 'осталось 2 мин');
  const del = byTag(learnedRow, 'BUTTON')[0];
  eq(del.textContent, '✕');
  ok(del.classList.contains('danger'));
  const ipRow = targets.children[1];
  eq(byClass(ipRow, 'badge')[0].textContent, 'IP');
  eq(byClass(ipRow, 'mono')[0].textContent, '203.0.113.7');
  eq(byClass(ipRow, 'vpn-ttl')[0].textContent, 'осталось 1 ч');

  const hopeless = elements['vpn-hopeless-list'];
  eq(hopeless.children.length, 1);
  eq(hopeless.children[0].className, 'split-item');
  eq(byClass(hopeless.children[0], 'badge')[0].className, 'badge inactive');
  eq(byClass(hopeless.children[0], 'badge')[0].textContent, 'авто');
  eq(byClass(hopeless.children[0], 'mono')[0].textContent, 'bad.example');
  eq(byClass(hopeless.children[0], 'vpn-ttl')[0].textContent, 'истёк');

  eq(elements['vpn-manual-domains'].value, 'a.com\nb.com');
  eq(elements['vpn-manual-ips'].value, '1.2.3.4');
  eq(elements['vpn-manual-status'].textContent, 'ручные: 2 domains · 1 IP');

  // пустые авто-списки — заглушки
  G.renderVpnLists({ counts: {}, learned: [], learned_ips: [], hopeless: [], manual_domains: [], manual_ips: [] });
  eq(elements['vpn-targets-list'].children.length, 1);
  eq(elements['vpn-targets-list'].children[0].className, 'log-empty');
  ok(elements['vpn-targets-list'].children[0].textContent.includes('авто-целей нет'));
  eq(elements['vpn-hopeless-list'].children.length, 1);
  eq(elements['vpn-hopeless-list'].children[0].textContent, 'авто-безнадёжных нет');
});

const REGISTRY_FIXTURE = {
  counts: { total: 2, active: 1, reserve: 1, missing: 0, favorite: 1 },
  active: 'vless:203.0.113.10:443',
  missing_retention_days: 14,
  sources: [
    { id: 'sub-1', kind: 'subscription', label: 'Geodema Network', url_hint: 'https://sub.example/…',
      server_count: 2, last_refresh: NOW - 600, last_error: '' },
    { id: 'link-1', kind: 'manual_link', label: 'Ручная ссылка', url_hint: 'vless://…',
      server_count: 0, last_refresh: 0, last_error: 'нет связи' },
  ],
  servers: [
    { id: 'vless:203.0.113.10:443', name: 'DE#1', host: '203.0.113.10', port: 443,
      protocol: 'vless', transport: 'tcp', security: 'reality', country_ru: 'Германия',
      flag: '🇩🇪', state: 'active', favorite: true, ping: 42, ping_at: NOW,
      speed: 37.2, source_ids: ['sub-1'] },
    { id: 'vless:203.0.113.11:443', name: 'NL#2', host: '203.0.113.11', port: 443,
      protocol: 'hysteria2', transport: 'quic', state: 'reserve', favorite: false,
      ping: null, ping_at: NOW - 60, source_ids: ['sub-1'] },
  ],
};

test('renderVpnRegistry: счётчики, источники и плитки', () => {
  modules['vpn-servers.js'].vpnHiddenSources.clear();
  modules['vpn-servers.js'].setVpnServerSearch("");
  G.renderVpnRegistry(REGISTRY_FIXTURE);
  eq(elements['vpn-servers-count'].textContent,
    '(всего 2 · активно 1 · резерв 1 · нет в подписке 0 · ★ 1)');
  eq(elements['vpn-servers-info'].textContent,
    'активный: DE#1 · 203.0.113.10:443 · пропавшие из подписки хранятся 14 дн (★ — бессрочно)');

  const srcTiles = elements['vpn-sources-list'].children;
  eq(srcTiles.length, 2);
  eq(srcTiles[0].className, 'vpn-source-tile kind-subscription');
  eq(byClass(srcTiles[0], 'badge')[0].textContent, 'подписка');
  eq(byClass(srcTiles[0], 'badge')[0].className, 'badge active');
  eq(byClass(srcTiles[0], 'svc-name')[0].textContent, 'Geodema Network');
  const meta0 = byClass(srcTiles[0], 'vpn-source-meta')[0].textContent;
  ok(meta0.includes('серверов: 2') && meta0.includes('обновлён: 10 мин назад'), meta0);
  const srcBtns0 = byTag(srcTiles[0], 'BUTTON').map((b) => b.textContent);
  eq(srcBtns0.join('|'), '⟳ Обновить|Удалить');
  eq(byTag(srcTiles[0], 'INPUT')[0].checked, true);
  ok(byClass(srcTiles[0], 'vpn-source-filter').length === 1);
  eq(srcTiles[1].className, 'vpn-source-tile kind-manual_link');
  eq(byClass(srcTiles[1], 'badge')[0].textContent, 'ссылка');
  eq(byClass(srcTiles[1], 'badge')[0].className, 'badge inactive');
  eq(byTag(srcTiles[1], 'BUTTON').map((b) => b.textContent).join('|'), 'Удалить');
  const errEl = byClass(srcTiles[1], 'vpn-source-error')[0];
  eq(errEl.textContent, 'ошибка: нет связи');

  const tiles = elements['vpn-servers-list'].children;
  eq(tiles.length, 2);
  const t0 = tiles[0];
  eq(t0.className, 'vpn-tile state-active fav');
  eq(t0.title, 'DE#1 — 203.0.113.10:443');
  ok(allText(t0).includes('🇩🇪 Германия'));
  eq(byClass(t0, 'vpn-tile-name')[0].textContent, 'DE#1');
  eq(byClass(t0, 'vpn-tile-sub')[0].textContent, 'Подписка: Geodema Network');
  const ping0 = byClass(t0, 'vpn-tile-ping')[0];
  eq(ping0.textContent, 'Пинг: 42 мс');
  ok(ping0.classList.contains('ok'));
  eq(byClass(t0, 'vpn-tile-state')[0].textContent, 'активен');
  eq(byClass(t0, 'vpn-tile-meta')[0].textContent,
    'vless/tcp · 203.0.113.10:443 · 37.2 Мбит/с');
  eq(byTag(t0, 'BUTTON').map((b) => b.textContent).join('|'), '★|Отключить');

  const t1 = tiles[1];
  eq(t1.className, 'vpn-tile state-reserve');
  const geoBtn = byClass(t1, 'vpn-tile-geo-btn')[0];
  eq(geoBtn.tagName, 'BUTTON');
  eq(geoBtn.textContent, 'страна не определена');
  eq(geoBtn.getAttribute('aria-label'), 'Определить страну для этого сервера');
  eq(byClass(t1, 'vpn-tile-ping')[0].textContent, 'Пинг: нет ответа');
  eq(byClass(t1, 'vpn-tile-state')[0].textContent, 'резерв');
  eq(byClass(t1, 'vpn-tile-meta')[0].textContent, 'Hysteria2/QUIC · 203.0.113.11:443');
  eq(byTag(t1, 'BUTTON').map((b) => b.textContent).join('|'),
    'страна не определена|☆|Подключить|Удалить');
});

test('renderVpnRegistry: поиск и скрытие фильтром подписки', () => {
  modules['vpn-servers.js'].vpnHiddenSources.clear();
  modules['vpn-servers.js'].setVpnServerSearch("германия");
  G.renderVpnRegistry(REGISTRY_FIXTURE);
  eq(elements['vpn-servers-list'].children.length, 1);
  eq(byClass(elements['vpn-servers-list'].children[0], 'vpn-tile-name')[0].textContent, 'DE#1');
  ok(elements['vpn-servers-count'].textContent.endsWith(' · показано 1'));

  modules['vpn-servers.js'].setVpnServerSearch("zzz");
  G.renderVpnRegistry(REGISTRY_FIXTURE);
  eq(elements['vpn-servers-list'].children.length, 1);
  const note = elements['vpn-servers-list'].children[0];
  eq(note.className, 'log-empty');
  ok(note.textContent.includes('ничего не найдено по фильтру «zzz»'), note.textContent);

  modules['vpn-servers.js'].setVpnServerSearch("");
  modules['vpn-servers.js'].vpnHiddenSources.add("sub-1");
  G.renderVpnRegistry(REGISTRY_FIXTURE);
  eq(elements['vpn-servers-list'].children.length, 1);
  ok(elements['vpn-servers-list'].children[0].textContent
    .includes('все серверы скрыты фильтрами подписок'));
  modules['vpn-servers.js'].vpnHiddenSources.clear();
  modules['vpn-servers.js'].setVpnServerSearch("");
});

test('vpnListItem: кнопка удаления danger идёт после TTL', () => {
  G.renderVpnLists({
    counts: { learned: 1, learned_ips: 0, hopeless: 1, manual_domains: 0, manual_ips: 0 },
    learned: [{ value: 'example.com', expires_in: 120 }],
    learned_ips: [], hopeless: [{ value: 'bad.example', expires_in: 3600 }],
    manual_domains: [], manual_ips: [],
  });
  for (const row of [elements['vpn-targets-list'].children[0], elements['vpn-hopeless-list'].children[0]]) {
    eq(row.children.length, 4);
    eq(row.children[0].tagName, 'SPAN');
    eq(row.children[1].tagName, 'SPAN');
    eq(row.children[2].className, 'vpn-ttl');
    eq(row.children[3].tagName, 'BUTTON');
    ok(row.children[3].className.includes('danger'), row.children[3].className);
  }
  let called = 0;
  const btn = G.dangerIconButton('Удалить', () => { called += 1; });
  ok(btn.classList.contains('danger'));
  eq(btn.title, 'Удалить');
  btn.click();
  eq(called, 1);
});

test('detectVpnServerCountry: кнопка только без страны и POST geo', async () => {
  modules['vpn-servers.js'].vpnHiddenSources.clear();
  modules['vpn-servers.js'].setVpnServerSearch("");
  G.renderVpnRegistry(REGISTRY_FIXTURE);
  const activeCountry = byClass(elements['vpn-servers-list'].children[0], 'vpn-tile-country')[0];
  eq(activeCountry.tagName, 'SPAN');
  const reserve = elements['vpn-servers-list'].children[1];
  const geoBtn = byClass(reserve, 'vpn-tile-geo-btn')[0];
  eq(geoBtn.tagName, 'BUTTON');

  const calls = [];
  const updated = {
    ...REGISTRY_FIXTURE,
    servers: REGISTRY_FIXTURE.servers.map((s) => s.id === 'vless:203.0.113.11:443'
      ? { ...s, country_ru: 'Нидерланды', country: 'NL', flag: 'NL' } : s),
  };
  await withFetch((url, options = {}) => {
    calls.push({ url, method: options.method || 'GET', headers: options.headers || {}, body: options.body || '' });
    if (url === '/api/vpn/servers/geo') return jsonResponse(updated);
    return jsonResponse({});
  }, async () => {
    await G.detectVpnServerCountry('vless:203.0.113.11:443', geoBtn);
  });
  const geoCall = calls.find((c) => c.url === '/api/vpn/servers/geo');
  ok(geoCall, 'geo API не вызван');
  eq(geoCall.method, 'POST');
  eq(geoCall.headers['Content-Type'], 'application/json');
  eq(JSON.parse(geoCall.body).id, 'vless:203.0.113.11:443');
  const updatedTile = elements['vpn-servers-list'].children[1];
  ok(allText(updatedTile).includes('Нидерланды'), allText(updatedTile));
  eq(byClass(updatedTile, 'vpn-tile-geo-btn').length, 0);
});

test('renderListList / renderListEdit / renderListModal', async () => {
  const LISTS_FIXTURE = {
    data_root: '/var/lib/zapret2/lists',
    lists: [
      { name: 'hostlist.txt', type: 'hostlist', lines: 12, size: 1536, mtime: '2026-12-25T10:20:30' },
      { name: 'custom-ipset.txt', type: 'ipset', lines: 3, size: 512, mtime: '2026-12-25T11:00:00' },
    ],
  };
  const EDIT_FIXTURE = {
    name: 'hostlist.txt', content: 'example.com\n# comment\n', type: 'hostlist',
    lines: 2, size: 18, mtime: '2026-12-25T10:20:30',
    validation: {
      ok: true,
      counts: { lines: 2, domains: 1, ips: 0, comments: 1 },
      errors: [],
      error_count: 0,
    },
  };
  await withFetch((url) => {
    if (url === '/api/lists') return jsonResponse(LISTS_FIXTURE);
    if (url === '/api/lists/hostlist.txt') return jsonResponse(EDIT_FIXTURE);
    throw new Error('unexpected fetch ' + url);
  }, async () => {
    await G.loadLists();
  });
  eq(elements['list-subtitle'].textContent, '/var/lib/zapret2/lists · 2 списков');
  eq(elements['list-count-badge'].textContent, '(2)');
  eq(elements['list-toolbar'].style.display, '');
  const list = elements['list-body'].children[0];
  eq(list.className, 'strategy-list');
  const rows = byClass(list, 'strategy-row');
  eq(rows.length, 2);
  eq(byClass(rows[0], 'strategy-name')[0].textContent, 'hostlist.txt');
  eq(byClass(rows[0], 'pill').map((p) => p.textContent).join('|'),
    'домены|12 строк|1.5 КБ|2026-12-25 10:20:30');
  eq(byClass(rows[1], 'pill').map((p) => p.textContent).join('|'),
    'IP/CIDR|3 строк|512 Б|2026-12-25 11:00:00');
  const buttons = byTag(byClass(rows[0], 'strategy-actions')[0], 'BUTTON');
  eq(buttons.map((b) => b.textContent).join('|'), '✎|⧉|✕');
  eq(buttons[2].title, 'Удалить');
  ok(buttons[2].classList.contains('danger'));

  modules['lists.js'].setListFilter('zzz');
  G.renderListModal();
  eq(elements['list-body'].children.length, 1);
  eq(elements['list-body'].children[0].className, 'strategy-empty');
  eq(elements['list-body'].children[0].textContent, 'Ничего не найдено');
  modules['lists.js'].setListFilter('');
  G.renderListModal();

  await withFetch((url) => {
    if (url === '/api/lists/hostlist.txt') return jsonResponse(EDIT_FIXTURE);
    throw new Error('unexpected fetch ' + url);
  }, async () => {
    await G.openListEdit('hostlist.txt');
  });
  eq(elements['list-toolbar'].style.display, 'none');
  const wrap = elements['list-body'].children[0];
  eq(wrap.className, 'strategy-edit');
  eq(byClass(wrap, 'strategy-name')[0].textContent, 'hostlist.txt');
  eq(byId(wrap, 'list-edit-meta').textContent,
    'тип: домены · 2 строк · 18 Б · изменён 2026-12-25 10:20:30');
  eq(byId(wrap, 'list-content').value, EDIT_FIXTURE.content);
  eq(byId(wrap, 'list-validation').textContent,
    'проверено: строк 2, доменов 1, IP/CIDR 0, комментариев 1');
  eq(byId(wrap, 'list-validation').className, 'param-hint');
  eq(byId(wrap, 'list-force-label').style.display, 'none');
  eq(byTag(wrap, 'BUTTON').map((b) => b.textContent).join('|'),
    'Проверить|Сохранить|Применить');
  eq(elements['list-edit-head'].classList.contains('hidden'), false);
  elements['btn-list-back'].click();
  eq(elements['list-edit-head'].classList.contains('hidden'), true);
  eq(elements['list-toolbar'].style.display, '');
  eq(elements['list-body'].children[0].className, 'strategy-list');
});

test('renderPresetList / renderPresetPreview / renderPresetEdit', async () => {
  const PRESETS_FIXTURE = {
    data_root: '/var/lib/zapret2/presets',
    active: 'Default',
    sources: [],
    sets: [
      { id: 'local', title: 'Локальные', count: 1 },
      { id: 'zapret2-gui', title: 'Zapret2 GUI', count: 1 },
    ],
    presets: [
      { name: 'Default', set: 'local', strategies: 4, active: true, missing: [],
        mtime: '2026-12-25T09:00:00' },
      { name: 'RemoteOne', set: 'zapret2-gui', strategies: 1, active: false,
        missing: ['a.txt'], mtime: '2026-12-25T09:05:00' },
    ],
  };
  await withFetch((url) => {
    if (url === '/api/presets') return jsonResponse(PRESETS_FIXTURE);
    throw new Error('unexpected fetch ' + url);
  }, async () => {
    await G.loadPresets();
  });
  eq(elements['preset-subtitle'].textContent,
    '/var/lib/zapret2/presets · 2 пресетов · активный: Default');
  eq(elements['preset-count-badge'].textContent, '(2)');
  eq(elements['preset-toolbar'].style.display, '');
  eq(elements['preset-tabs'].style.display, '');
  const tabs = byTag(elements['preset-tabs'], 'BUTTON');
  eq(tabs.length, 3);
  eq(byTag(tabs[0], 'SPAN').map((s) => s.textContent).join('|'), 'Все|2');
  eq(byTag(tabs[1], 'SPAN').map((s) => s.textContent).join('|'), 'Локальные|1');
  eq(byTag(tabs[2], 'SPAN').map((s) => s.textContent).join('|'), 'Zapret2 GUI|1');
  eq(tabs[0].className, 'subnav-tab preset-tab active');
  eq(tabs[0].getAttribute('aria-selected'), 'true');
  eq(tabs[1].getAttribute('aria-selected'), 'false');
  eq(elements['btn-net-update'].textContent, '⟳ Обновление пресетов');

  const rows = byClass(elements['preset-body'], 'strategy-row');
  eq(rows.length, 2);
  eq(byClass(rows[0], 'strategy-name')[0].textContent, 'Default');
  eq(byClass(rows[0], 'pill').map((p) => p.textContent).join('|'),
    'local|4 стратегий|активен|ассеты OK|2026-12-25 09:00:00');
  eq(byClass(rows[1], 'pill').map((p) => p.textContent).join('|'),
    'zapret2-gui|1 стратегий|нет 1 файлов|2026-12-25 09:05:00');
  eq(byTag(rows[0], 'BUTTON').map((b) => b.textContent).join('|'), '▸|✓|✎|⧉|✕');

  modules['presets.js'].setPresetFilter('zzz');
  G.renderPresetList();
  eq(elements['preset-body'].children[0].className, 'strategy-empty');
  eq(elements['preset-body'].children[0].textContent, 'Ничего не найдено');
  modules['presets.js'].setPresetFilter('');
  G.renderPresetList();

  // Переключение вкладки набора фильтрует список и меняет кнопку обновления.
  byTag(elements['preset-tabs'], 'BUTTON')[2].click();
  eq(byClass(elements['preset-body'], 'strategy-row').length, 1);
  eq(byClass(elements['preset-body'], 'strategy-name')[0].textContent, 'RemoteOne');
  eq(byClass(elements['preset-body'], 'pill').map((p) => p.textContent).join('|'),
    '1 стратегий|нет 1 файлов|2026-12-25 09:05:00');
  eq(byTag(elements['preset-tabs'], 'BUTTON')[2].className, 'subnav-tab preset-tab active');
  eq(elements['btn-net-update'].textContent, '⟳ Обновить «Zapret2 GUI»');
  eq(elements['btn-net-update'].title, 'Обновить только набор «Zapret2 GUI»');
  byTag(elements['preset-tabs'], 'BUTTON')[0].click();
  eq(byClass(elements['preset-body'], 'strategy-row').length, 2);
  eq(elements['btn-net-update'].textContent, '⟳ Обновление пресетов');

  await withFetch((url, options = {}) => {
    if (url === '/api/presets/preview' && options.method === 'POST') {
      return jsonResponse({
        filename: 'Default.txt',
        strategies: [{ name: 'YouTube' }, { name: 'Discord' }],
        ports: { tcp: '443', udp: null },
        validation: { skipped: false },
        validation_lua: { skipped: false },
        report: 'converter report',
      });
    }
    throw new Error('unexpected fetch ' + url);
  }, async () => {
    await G.previewPreset('Default', 'local');
  });
  const preview = elements['preset-body'].children[0];
  eq(preview.className, 'strategy-preview');
  eq(byClass(preview, 'strategy-name')[0].textContent, 'Default · Локальные · Default.txt');
  eq(byClass(preview, 'param-hint')[0].textContent,
    '2 стратегий · TCP: 443 · UDP: — · dry-run OK · Lua init OK');
  eq(byTag(preview, 'LI').map((li) => li.textContent).join('|'), '1. YouTube|2. Discord');
  const details = byTag(preview, 'DETAILS')[0];
  eq(byTag(details, 'SUMMARY')[0].textContent, 'Отчёт конвертера');
  eq(byTag(details, 'PRE')[0].textContent, 'converter report');
  eq(byTag(preview, 'BUTTON').map((b) => b.textContent).join('|'),
    '← К списку|Применить|Без перезапуска');

  await withFetch((url) => {
    if (url === '/api/presets/Default?set=local') {
      return jsonResponse({ content: '--filter-tcp=443\n', missing: ['hostlist.txt'] });
    }
    throw new Error('unexpected fetch ' + url);
  }, async () => {
    await G.editPreset('Default', 'local');
  });
  eq(elements['preset-toolbar'].style.display, 'none');
  eq(elements['preset-tabs'].style.display, 'none');
  const edit = elements['preset-body'].children[0];
  eq(edit.className, 'strategy-edit');
  eq(byTag(edit, 'LABEL')[0].textContent, 'Файл пресета local/Default.txt');
  eq(byTag(edit, 'LABEL')[0].htmlFor, 'preset-content');
  eq(byId(edit, 'preset-content').value, '--filter-tcp=443\n');
  ok(byClass(edit, 'param-hint')[0].textContent.includes('Пути к lua/bin/lists уже нормализованы'));
  eq(byTag(edit, 'BUTTON').map((b) => b.textContent).join('|'), 'Сохранить');
  eq(elements['preset-status'].textContent, 'не хватает файлов: hostlist.txt');
});

test('renderStrategyList / renderStrategyImport', async () => {
  const STRATEGIES_FIXTURE = {
    path: '/var/lib/zapret2/strategies',
    global_lines: ['--lua-init=@lua/init.lua'],
    validation_available: true,
    strategies: [
      { name: 'YouTube', lines: ['--filter-tcp=443', '--hostlist=youtube.txt',
        '--lua-desync=fake:blob=tls_google:repeats=6'] },
      { name: 'QUIC', lines: ['--filter-udp=443', '--filter-l7=quic', '--ipset=quic.txt'] },
    ],
  };
  await withFetch((url) => {
    if (url === '/api/strategies') return jsonResponse(STRATEGIES_FIXTURE);
    throw new Error('unexpected fetch ' + url);
  }, async () => {
    await G.loadStrategies();
  });
  eq(elements['strategy-subtitle'].textContent,
    '/var/lib/zapret2/strategies · 2 стратегий · dry-run доступен');
  eq(elements['strategy-count-badge'].textContent, '(2)');
  eq(elements['strategy-status'].textContent, 'изменений нет');
  eq(elements['btn-strategy-save'].disabled, true);
  eq(elements['btn-strategy-apply'].disabled, true);
  eq(elements['btn-strategy-reload'].disabled, true);
  const rows = byClass(elements['strategy-body'], 'strategy-row');
  eq(rows.length, 2);
  eq(byClass(rows[0], 'strategy-index')[0].textContent, '1');
  eq(byClass(rows[0], 'strategy-name')[0].textContent, 'YouTube');
  eq(byClass(rows[0], 'pill').map((p) => p.textContent).join('|'),
    'TCP 443|hostlist×1|desync×1');
  eq(byClass(rows[1], 'pill').map((p) => p.textContent).join('|'),
    'UDP 443|L7 quic|ipset×1');
  const b0 = byTag(byClass(rows[0], 'strategy-actions')[0], 'BUTTON');
  const b1 = byTag(byClass(rows[1], 'strategy-actions')[0], 'BUTTON');
  eq(b0.map((b) => b.textContent).join('|'), '↑|↓|✎|⧉|✕');
  eq(b0[0].disabled, true);
  eq(b0[1].disabled, false);
  eq(b1[0].disabled, false);
  eq(b1[1].disabled, true);
  eq(b0[4].title, 'Удалить');
  ok(b0[4].classList.contains('danger'));

  await withFetch((url, options = {}) => {
    if (url === '/api/presets/convert' && options.method === 'POST') {
      return jsonResponse({
        filename: 'custom.txt',
        strategies: [
          { name: 'S1', lines: ['--filter-tcp=443', '--hostlist=custom.txt'] },
          { name: 'S2', lines: ['--filter-udp=443'] },
        ],
        global_lines: ['--lua-init=@lua/init.lua'],
        ports: { tcp: '443', udp: '443' },
        report: 'convert ok',
      });
    }
    throw new Error('unexpected fetch ' + url);
  }, async () => {
    await G.uploadStrategyPreset({ name: 'custom.txt' });
  });
  const preview = elements['strategy-body'].children[0];
  eq(preview.className, 'strategy-preview');
  eq(byClass(preview, 'strategy-name')[0].textContent, 'Пресет: custom.txt');
  eq(byClass(preview, 'param-hint')[0].textContent, '2 стратегий · TCP: 443 · UDP: 443');
  eq(byTag(preview, 'LI').map((li) => li.textContent).join('|'), '1. S1|2. S2');
  ok(byClass(preview, 'param-hint')[1].textContent.includes('Будут заменены все текущие стратегии'));
  const details = byTag(preview, 'DETAILS')[0];
  eq(byTag(details, 'SUMMARY')[0].textContent, 'Отчёт конвертера');
  eq(byTag(details, 'PRE')[0].textContent, 'convert ok');
  eq(byTag(preview, 'BUTTON').map((b) => b.textContent).join('|'),
    '← К списку|Заменить все стратегии');

  byTag(preview, 'BUTTON')[1].click();
  const updated = byClass(elements['strategy-body'], 'strategy-row');
  eq(updated.length, 2);
  eq(byClass(updated[0], 'strategy-name')[0].textContent, 'S1');
  eq(byClass(updated[1], 'strategy-name')[0].textContent, 'S2');
  eq(elements['strategy-status'].textContent,
    'пресет загружен — проверьте и нажмите «Применить»');
  eq(elements['btn-strategy-save'].disabled, false);
});

test('renderBackupTabs / renderBackupBody: все вкладки бэкапов', async () => {
  const BACKUPS_FIXTURE = {
    backup_root: '/var/backups/zapret2',
    config: [{ name: 'config.bak.20261225-101500', size: 2048, mtime: '2026-12-25T10:15:00' }],
    preset_trash: [{ name: 'trash-1', target: 'YouTube.txt', size: 4096,
      mtime: '2026-12-25T11:00:00' }],
    list_backups: [{ name: 'list-1.txt.bak', target: 'hostlist.txt', size: 512,
      mtime: '2026-12-25T12:00:00' }],
    list_trash: [{ name: 'trash-list.txt', target: 'blocked.txt', size: 256,
      mtime: '2026-12-25T12:30:00' }],
    data: [{ name: 'data-20261225-010203.tar.gz', size: 1048576,
      mtime: '2026-12-25T01:02:03' }],
    config_archives: [{ name: 'config-20261225-010203', size: 1024,
      mtime: '2026-12-25T01:02:03' }],
  };
  await withFetch((url) => {
    if (url === '/api/backups') return jsonResponse(BACKUPS_FIXTURE);
    throw new Error('unexpected fetch ' + url);
  }, async () => {
    await G.loadBackups();
  });
  eq(elements['backup-subtitle'].textContent, '/var/backups/zapret2 · 6 бэкапов');
  eq(elements['backup-count-badge'].textContent, '(6)');
  const tabs = byTag(elements['backup-tabs'], 'BUTTON');
  eq(tabs.map((b) => b.textContent).join('|'),
    'Конфиг (1)|Пресеты (1)|Списки (2)|Архивы (2)');
  eq(tabs[0].className, 'subnav-tab view-tab active');
  eq(tabs[1].className, 'subnav-tab view-tab');

  // Вкладка «Конфиг»: кнопка создания + строка бэкапа.
  let body = elements['backup-body'];
  eq(body.children[0].textContent, '＋ Создать бэкап');
  eq(body.children[1].className, 'strategy-row');
  eq(byClass(body.children[1], 'strategy-name')[0].textContent,
    'config.bak.20261225-101500');
  eq(byClass(body.children[1], 'pill').map((p) => p.textContent).join('|'),
    '2.0 КБ|2026-12-25 10:15:00');
  eq(byTag(body.children[1], 'BUTTON')[0].title, 'Восстановить конфиг');

  // Вкладка «Пресеты»: корзина пресетов.
  byTag(elements['backup-tabs'], 'BUTTON')[1].click();
  body = elements['backup-body'];
  eq(body.children.length, 1);
  eq(byClass(body, 'strategy-name')[0].textContent, 'YouTube.txt');
  eq(byClass(body, 'pill').map((p) => p.textContent).join('|'),
    'корзина|4.0 КБ|2026-12-25 11:00:00');
  eq(byClass(body, 'strategy-actions')[0].children[0].title, 'Восстановить пресет');

  // Вкладка «Списки»: бэкапы и корзина с заголовками секций.
  byTag(elements['backup-tabs'], 'BUTTON')[2].click();
  body = elements['backup-body'];
  eq(body.children.length, 4);
  eq(body.children[0].textContent, 'Бэкапы списков');
  eq(byClass(body.children[1], 'strategy-name')[0].textContent, 'hostlist.txt');
  eq(byClass(body.children[1], 'pill').map((p) => p.textContent).join('|'),
    'бэкап|512 Б|2026-12-25 12:00:00');
  eq(body.children[2].textContent, 'Корзина списков');
  eq(byClass(body.children[3], 'strategy-name')[0].textContent, 'blocked.txt');
  eq(byClass(body.children[3], 'pill').map((p) => p.textContent).join('|'),
    'корзина|256 Б|2026-12-25 12:30:00');
  eq(byClass(body.children[3], 'strategy-actions')[0].children[0].title,
    'Восстановить список');

  // Вкладка «Архивы»: архивы данных + копии конфига.
  byTag(elements['backup-tabs'], 'BUTTON')[3].click();
  body = elements['backup-body'];
  eq(body.children.length, 5);
  eq(body.children[0].textContent, '＋ Создать архив данных');
  eq(body.children[1].textContent, 'Архивы данных');
  eq(byClass(body.children[2], 'strategy-name')[0].textContent,
    'data-20261225-010203.tar.gz');
  eq(byClass(body.children[2], 'pill').map((p) => p.textContent).join('|'),
    '1.0 МБ|2026-12-25 01:02:03');
  eq(body.children[3].textContent, 'Копии конфига в архивах');
  eq(byClass(body.children[4], 'strategy-name')[0].textContent,
    'config-20261225-010203');
  eq(byClass(body.children[4], 'strategy-actions')[0].children[0].title,
    'Восстановить конфиг');
});

test('renderSchemaBody: параметры группы и типы контролов', async () => {
  const SCHEMA_FIXTURE = {
    path: '/opt/zapret2/config',
    groups: [
      { id: 'general', title: 'Основные' },
      { id: 'other', title: 'Прочее' },
      { id: 'strategy', title: 'Стратегии' },
    ],
    params: [
      { name: 'enabled', label: 'Включено', group: 'general', type: 'bool', value: '1',
        active: true, required: false, can_disable: true, hint: 'Подсказка',
        doc: ['Первая строка', 'Вторая строка'] },
      { name: 'ports', label: 'Порты', group: 'general', type: 'ports', value: '80,443',
        active: true, required: true },
      { name: 'other_param', label: 'Другое', group: 'other', type: 'int', value: '5',
        active: true, required: true },
    ],
  };
  await withFetch((url) => {
    if (url === '/api/config/schema') return jsonResponse(SCHEMA_FIXTURE);
    throw new Error('unexpected fetch ' + url);
  }, async () => {
    await G.loadSchema();
  });
  eq(elements['schema-path'].textContent, '/opt/zapret2/config');
  eq(byTag(elements['schema-tabs'], 'BUTTON').map((b) => b.textContent).join('|'),
    'Основные|Прочее|raw редактор');
  eq(byTag(elements['schema-tabs'], 'BUTTON')[0].className, 'subnav-tab view-tab active');
  eq(elements['schema-status'].textContent, 'изменений нет');
  eq(elements['btn-schema-save'].disabled, true);
  eq(elements['btn-schema-apply'].disabled, true);

  const body = elements['schema-body'];
  const params = byClass(body, 'param');
  eq(params.length, 2);
  const boolWrap = params[0];
  eq(byClass(boolWrap, 'param-label')[0].textContent, 'Включено');
  eq(byClass(boolWrap, 'param-name')[0].textContent, 'enabled');
  const select = byTag(boolWrap, 'SELECT')[0];
  eq(select.id, 'param-enabled');
  eq(select.value, '1');
  eq(select.disabled, false);
  eq(byTag(select, 'OPTION').map((o) => o.textContent).join('|'),
    'включено|выключено');
  eq(select.getAttribute('aria-label'), 'Включено (enabled)');
  eq(byId(boolWrap, 'enable-enabled').checked, true);
  eq(byClass(boolWrap, 'switch').length, 1);
  eq(byClass(boolWrap, 'param-hint')[0].textContent, 'Подсказка');
  const doc = byClass(boolWrap, 'param-doc')[0];
  eq(byTag(doc, 'SUMMARY')[0].textContent, 'Описание из config');
  eq(byTag(doc, 'DIV')[0].textContent, 'Первая строка\nВторая строка');

  const portsWrap = params[1];
  eq(byClass(portsWrap, 'param-label')[0].textContent, 'Порты');
  eq(byClass(portsWrap, 'param-name')[0].textContent, 'ports');
  const input = byTag(portsWrap, 'INPUT')[0];
  eq(input.type, 'text');
  eq(input.value, '80,443');
  eq(input.placeholder, '80,443,8000-8100');
  eq(input.id, 'param-ports');
  eq(input.disabled, false);
  eq(byClass(portsWrap, 'switch').length, 0);
});

test('renderServices: строки служб, vpn-core, индикаторы и кэш сигнатуры', () => {
  const SERVICES_FIXTURE = {
    rows: [
      { id: 'zapret2', unit: 'zapret2', state: 'active', state_label: 'работает',
        label: 'zapret2', desc: 'обход DPI', actions: ['start', 'stop', 'restart'] },
      { id: 'awg', unit: 'amneziawg', state: 'inactive', state_label: 'остановлен',
        label: 'AmneziaWG', desc: 'AWG', actions: ['start', 'restart'] },
      { id: 'dns', unit: 'dnsmasq', state: 'active', state_label: 'работает',
        label: 'DNS', desc: '', actions: [] },
    ],
    vpn_core: {
      timer: { state: 'active', state_label: 'работает' },
      fail_policy: 'closed', hold: true,
      protocols: [{ label: 'VLESS', state: 'active', state_label: 'работает',
        active: true, role: 'основной', detail: 'AT' }],
      lists: { learned: 2, learned_ips: 1, hopeless: 3 },
    },
    bottom_indicators: [
      { key: 'wan', label: 'WAN', ok: true, detail: 'доступен' },
      { key: 'dns', label: 'DNS', ok: false, detail: 'DoT не активен' },
    ],
  };
  G.renderServices(SERVICES_FIXTURE);
  const box = elements['services-groups'];
  const grid = box.children[0];
  eq(grid.className, 'svc-grid svc-grid-v2');
  const left = grid.children[0];
  const right = grid.children[1];
  eq(left.className, 'svc-col-main');
  eq(right.className, 'svc-col-core');
  eq(left.children.length, 3);
  eq(left.children[0].id, 'svc-zapret2');
  eq(byClass(left.children[0], 'badge')[0].className, 'badge active');
  eq(byClass(left.children[0], 'svc-name')[0].textContent, 'zapret2');
  eq(byClass(left.children[0], 'svc-desc')[0].textContent, 'обход DPI');
  const acts0 = byTag(byClass(left.children[0], 'svc-actions')[0], 'BUTTON');
  eq(acts0.map((b) => b.textContent).join('|'), '■|⟳');
  eq(acts0[0].title, 'остановить zapret2');
  eq(acts0[1].disabled, false);
  const acts1 = byTag(byClass(left.children[1], 'svc-actions')[0], 'BUTTON');
  eq(acts1.map((b) => b.textContent).join('|'), '▶|⟳');
  eq(acts1[0].title, 'запустить amneziawg');
  eq(acts1[1].disabled, true);
  eq(acts1[1].title, 'служба остановлена — сначала запустите (amneziawg)');
  eq(byClass(left.children[2], 'svc-actions').length, 0);

  const core = right.children[0];
  eq(core.className, 'vpn-core-flat');
  eq(byClass(core, 'vpn-row').length, 2);
  eq(byClass(core, 'vpn-core-meta')[0].textContent,
    'списки: 2 domains · 1 IP · 3 безнад. · удержание: да');
  const inds = elements['services-indicators'].children;
  eq(inds.length, 2);
  eq(inds[0].className, 'ind ok');
  eq(inds[1].className, 'ind no');

  // Та же сигнатура — DOM-сетка не пересобирается; изменилась — пересобирается.
  G.renderServices(SERVICES_FIXTURE);
  eq(elements['services-groups'].children[0], grid);
  G.renderServices({ ...SERVICES_FIXTURE, bottom_indicators: [] });
  ok(elements['services-groups'].children[0] !== grid);
  eq(elements['services-indicators'].children.length, 0);
});

test('showToast: подавление ошибок во время перезапуска панели', () => {
  const toasts = document.getElementById('toasts');
  toasts.textContent = "";
  G.setPanelRestarting(true);
  G.showToast("Smart VPN: Failed to fetch", "err");
  eq(toasts.children.length, 0);
  G.showToast("обычное уведомление", "ok");
  eq(toasts.children.length, 1);
  G.setPanelRestarting(false);
  G.showToast("ошибка после рестарта", "err");
  eq(toasts.children.length, 2);
  toasts.textContent = "";
});

test('api: окно длительной операции (>1с), лог команд, быстрый вызов и ошибка', async () => {
  const realSetTimeout = globalThis.setTimeout;
  const realClearTimeout = globalThis.clearTimeout;
  const realSetInterval = globalThis.setInterval;
  const realClearInterval = globalThis.clearInterval;
  const timeouts = new Map();
  const intervals = new Map();
  let nextTimer = 1;
  globalThis.setTimeout = (fn, ms) => {
    const id = nextTimer++;
    timeouts.set(id, { fn, ms, cleared: false });
    return id;
  };
  globalThis.clearTimeout = (id) => {
    const item = timeouts.get(id);
    if (item) item.cleared = true;
  };
  globalThis.setInterval = (fn, ms) => {
    const id = nextTimer++;
    intervals.set(id, { fn, ms, cleared: false });
    return id;
  };
  globalThis.clearInterval = (id) => {
    const item = intervals.get(id);
    if (item) item.cleared = true;
  };
  try {
    const overlay = document.getElementById('operation-overlay');
    overlay.classList.add('hidden');
    let resolveMain;
    const mainResponse = new Promise((resolve) => { resolveMain = resolve; });
    const calls = [];
    let snapshot = {
      id: '',
      status: 'running',
      running: true,
      log: [
        { ts: '2026-12-25T10:00:00.000Z', level: 'cmd', text: '▶ POST /api/config/values' },
        { ts: '2026-12-25T10:00:00.100Z', level: 'cmd', text: '$ systemctl restart zapret2' },
      ],
    };
    await withFetch((url, options = {}) => {
      calls.push({ url, options });
      if (url === '/api/config/values') return mainResponse;
      if (url.startsWith('/api/operations/')) {
        return jsonResponse({ ...snapshot, log: snapshot.log.slice() });
      }
      throw new Error('unexpected fetch ' + url);
    }, async () => {
      const promise = G.api('/api/config/values', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
      });
      await Promise.resolve();
      await Promise.resolve();
      const mainCall = calls.find((item) => item.url === '/api/config/values');
      const opId = mainCall.options.headers['X-Operation-Id'];
      ok(/^op-[A-Za-z0-9_-]{8,40}$/.test(opId), opId);
      // пока прошло меньше 1 с — окно скрыто
      ok(overlay.classList.contains('hidden'));
      const timer = [...timeouts.values()].find((item) => item.ms === 1000 && !item.cleared);
      ok(timer, 'таймер 1 с не поставлен');
      timer.fn();
      eq(elements['operation-title'].textContent, 'Сохранение параметров zapret2');
      ok(!overlay.classList.contains('hidden'));
      eq(elements['operation-status'].textContent, 'Выполняется…');
      eq(elements['operation-close'].disabled, true);
      const poll = [...intervals.values()].find((item) => !item.cleared);
      ok(poll, 'нет polling-интервала');
      await poll.fn();
      const logBox = elements['operation-log'];
      eq(logBox.children.length, 2);
      ok(logBox.children[1].className.includes('cmd'));
      eq(logBox.children[1].children[1].textContent, '$ systemctl restart zapret2');

      snapshot = {
        id: opId,
        status: 'done',
        running: false,
        log: [
          { ts: '2026-12-25T10:00:00.000Z', level: 'cmd', text: '▶ POST /api/config/values' },
          { ts: '2026-12-25T10:00:00.100Z', level: 'cmd', text: '$ systemctl restart zapret2' },
          { ts: '2026-12-25T10:00:00.200Z', level: 'ok', text: '✓ exit 0 · 10 мс' },
        ],
      };
      resolveMain({ status: 200, ok: true, json: async () => ({ ok: true }) });
      const data = await promise;
      eq(data.ok, true);
      eq(elements['operation-status'].textContent, 'Готово');
      eq(elements['operation-close'].disabled, false);
      eq(logBox.children.length, 3);
      ok(elements['operation-card'].className.includes('done'));
      ok([...intervals.values()].every((item) => item.cleared));
      ok(calls.some((item) => item.url === '/api/operations/' + opId));
    });
    G.closeOperationModal();
    ok(overlay.classList.contains('hidden'));

    // быстрая операция (<1 с) и обычный GET окно не открывают
    overlay.classList.add('hidden');
    const fastCalls = [];
    await withFetch((url, options = {}) => {
      fastCalls.push({ url, headers: options.headers || {} });
      if (url === '/api/lists/copy') return jsonResponse({ ok: true });
      if (url === '/api/status') return jsonResponse({ state: 'active' });
      throw new Error('unexpected fetch ' + url);
    }, async () => {
      await G.api('/api/lists/copy', { method: 'POST', body: '{}' });
      await G.api('/api/status');
    });
    eq(fastCalls.length, 2);
    ok('X-Operation-Id' in fastCalls[0].headers);
    ok(!('X-Operation-Id' in fastCalls[1].headers));
    ok(overlay.classList.contains('hidden'));

    // ошибка длительной операции остаётся в окне
    overlay.classList.add('hidden');
    let resolveErr;
    const errResponse = new Promise((resolve) => { resolveErr = resolve; });
    const errCalls = [];
    await withFetch((url, options = {}) => {
      errCalls.push({ url, options });
      if (url === '/api/lists/hostlist.txt') return errResponse;
      if (url.startsWith('/api/operations/')) {
        return jsonResponse({
          id: '', status: 'error', running: false,
          log: [{ ts: '2026-12-25T10:00:00.000Z', level: 'err', text: 'HTTP 400' }],
        });
      }
      throw new Error('unexpected fetch ' + url);
    }, async () => {
      const promise = G.api('/api/lists/hostlist.txt', { method: 'PUT', body: '{}' });
      await Promise.resolve();
      await Promise.resolve();
      const timer = [...timeouts.values()].filter((item) => item.ms === 1000).pop();
      timer.fn();
      eq(elements['operation-title'].textContent, 'Сохранение списка');
      resolveErr({
        status: 400,
        ok: false,
        json: async () => ({ detail: 'плохо' }),
      });
      let thrown = null;
      try {
        await promise;
      } catch (error) {
        thrown = error;
      }
      ok(thrown && thrown.message === 'плохо');
      eq(elements['operation-status'].textContent, 'Ошибка: плохо');
      ok(elements['operation-card'].className.includes('error'));
      eq(elements['operation-close'].disabled, false);
      const rows = elements['operation-log'].children;
      ok(rows[rows.length - 1].children[1].textContent.includes('Ошибка: плохо'));
    });
    G.closeOperationModal();
    ok(overlay.classList.contains('hidden'));
  } finally {
    G.closeOperationModal();
    globalThis.setTimeout = realSetTimeout;
    globalThis.clearTimeout = realClearTimeout;
    globalThis.setInterval = realSetInterval;
    globalThis.clearInterval = realClearInterval;
  }
});

test('confirmDialog: скрывает поле ввода и dialog-extra, возвращает выбор', async () => {
  const inputWrap = document.getElementById('dialog-input-wrap');
  const extra = document.getElementById('dialog-extra');
  inputWrap.classList.remove('hidden');
  extra.classList.remove('hidden');
  extra.textContent = 'старое';
  const p = G.confirmDialog('Удалить?', { title: 'Удаление', danger: true });
  ok(inputWrap.classList.contains('hidden'));
  ok(extra.classList.contains('hidden'));
  eq(extra.textContent, '');
  eq(elements['dialog-title'].textContent, 'Удаление');
  eq(elements['dialog-ok'].className, 'btn stop');
  G.resolveDialog(true);
  eq(await p, true);
  const p2 = G.confirmDialog('Отмена');
  G.resolveDialog(false);
  eq(await p2, false);
});

test('clearVpnTargets: подтверждение и очистка learned + learned_ips', async () => {
  const calls = [];
  const emptyLists = {
    counts: { learned: 0, learned_ips: 0, hopeless: 0, manual_domains: 0, manual_ips: 0 },
    learned: [], learned_ips: [], hopeless: [], manual_domains: [], manual_ips: [],
  };
  await withFetch((url, options = {}) => {
    calls.push({ url, method: options.method || 'GET', body: options.body || '' });
    if (url === '/api/vpn/lists/clear') return jsonResponse({ ok: true, lists: emptyLists });
    return jsonResponse({});
  }, async () => {
    const promise = G.clearVpnTargets();
    G.resolveDialog(true);
    await promise;
  });
  const clears = calls.filter((c) => c.url === '/api/vpn/lists/clear');
  eq(clears.length, 2);
  eq(clears[0].method, 'POST');
  eq(JSON.parse(clears[0].body).list, 'learned');
  eq(JSON.parse(clears[1].body).list, 'learned_ips');
  eq(elements['vpn-targets-list'].children.length, 1);
  ok(elements['vpn-targets-list'].children[0].className.includes('log-empty'));

  const cancelled = [];
  await withFetch((url) => {
    cancelled.push(url);
    return jsonResponse({});
  }, async () => {
    const promise = G.clearVpnTargets();
    G.resolveDialog(false);
    await promise;
  });
  eq(cancelled.length, 0);
});

test('saveVpnManual: PUT manual и обновление DOM, ошибка статуса', async () => {
  const lists = {
    counts: { learned: 0, learned_ips: 0, hopeless: 0, manual_domains: 2, manual_ips: 1 },
    learned: [], learned_ips: [], hopeless: [],
    manual_domains: ['a.com', 'b.com'], manual_ips: ['1.2.3.4'],
  };
  elements['vpn-manual-domains'].value = 'a.com\nb.com';
  elements['vpn-manual-ips'].value = '1.2.3.4';
  const calls = [];
  await withFetch((url, options = {}) => {
    calls.push({ url, method: options.method || 'GET', body: options.body || '' });
    if (url === '/api/vpn/lists/manual') {
      return jsonResponse({ ok: true, lists, applied: { ok: true } });
    }
    return jsonResponse({});
  }, async () => {
    await G.saveVpnManual();
  });
  const put = calls.find((c) => c.url === '/api/vpn/lists/manual');
  ok(put, 'PUT manual не вызван');
  eq(put.method, 'PUT');
  eq(JSON.stringify(JSON.parse(put.body)), JSON.stringify({ domains: 'a.com\nb.com', ips: '1.2.3.4' }));
  eq(elements['vpn-manual-status'].textContent, 'ручные: 2 domains · 1 IP');
  eq(elements['btn-vpn-manual-save'].disabled, false);

  await withFetch((url) => {
    if (url === '/api/vpn/lists/manual') {
      return Promise.resolve({ status: 500, ok: false, json: async () => ({ detail: 'boom' }) });
    }
    return jsonResponse({});
  }, async () => {
    await G.saveVpnManual();
  });
  eq(elements['vpn-manual-status'].textContent, 'ошибка: boom');
  eq(elements['btn-vpn-manual-save'].disabled, false);
});

test('removeVpnListEntry / clearVpnHopeless: подтверждение и запросы', async () => {
  const lists = {
    counts: { learned: 0, learned_ips: 0, hopeless: 0, manual_domains: 0, manual_ips: 0 },
    learned: [], learned_ips: [], hopeless: [], manual_domains: [], manual_ips: [],
  };
  let calls = [];
  await withFetch((url, options = {}) => {
    calls.push({ url, method: options.method || 'GET', body: options.body || '' });
    if (url === '/api/vpn/lists/remove' || url === '/api/vpn/lists/clear') {
      return jsonResponse({ ok: true, lists });
    }
    return jsonResponse({});
  }, async () => {
    let p = G.removeVpnListEntry('learned', 'example.com');
    G.resolveDialog(false);
    await p;
    eq(calls.filter((c) => c.url === '/api/vpn/lists/remove').length, 0);

    p = G.removeVpnListEntry('learned', 'example.com');
    G.resolveDialog(true);
    await p;
    const remove = calls.find((c) => c.url === '/api/vpn/lists/remove');
    ok(remove, 'remove не вызван');
    eq(remove.method, 'POST');
    eq(JSON.stringify(JSON.parse(remove.body)), JSON.stringify({ list: 'learned', value: 'example.com' }));

    calls = [];
    p = G.clearVpnHopeless();
    G.resolveDialog(false);
    await p;
    eq(calls.filter((c) => c.url === '/api/vpn/lists/clear').length, 0);

    p = G.clearVpnHopeless();
    G.resolveDialog(true);
    await p;
    const clear = calls.find((c) => c.url === '/api/vpn/lists/clear');
    ok(clear, 'clear не вызван');
    eq(JSON.stringify(JSON.parse(clear.body)), JSON.stringify({ list: 'hopeless' }));
  });
});

test('vpnServerAction: favorite/delete и подтверждение удаления', async () => {
  modules['vpn-servers.js'].vpnHiddenSources.clear();
  modules['vpn-servers.js'].setVpnServerSearch("");
  G.renderVpnRegistry(REGISTRY_FIXTURE);
  const calls = [];
  await withFetch((url, options = {}) => {
    calls.push({ url, method: options.method || 'GET', body: options.body || '' });
    if (url === '/api/vpn/servers/action') return jsonResponse(REGISTRY_FIXTURE);
    return jsonResponse({});
  }, async () => {
    await G.vpnServerAction('vless:203.0.113.10:443', 'favorite', true);
    const fav = calls.find((c) => c.url === '/api/vpn/servers/action');
    ok(fav, 'favorite не вызван');
    eq(fav.method, 'POST');
    eq(JSON.stringify(JSON.parse(fav.body)), JSON.stringify({
      id: 'vless:203.0.113.10:443', action: 'favorite', favorite: true,
    }));

    calls.length = 0;
    let p = G.vpnServerAction('vless:203.0.113.10:443', 'delete');
    G.resolveDialog(false);
    await p;
    eq(calls.filter((c) => c.url === '/api/vpn/servers/action').length, 0);

    p = G.vpnServerAction('vless:203.0.113.10:443', 'delete');
    G.resolveDialog(true);
    await p;
    const del = calls.find((c) => c.url === '/api/vpn/servers/action');
    ok(del, 'delete не вызван');
    eq(JSON.stringify(JSON.parse(del.body)), JSON.stringify({
      id: 'vless:203.0.113.10:443', action: 'delete',
    }));
  });
});

test('addVpnSource: promptDialog -> POST address и пустой ввод', async () => {
  const calls = [];
  await withFetch((url, options = {}) => {
    calls.push({ url, method: options.method || 'GET', body: options.body || '' });
    if (url === '/api/vpn/sources') return jsonResponse(REGISTRY_FIXTURE);
    return jsonResponse({});
  }, async () => {
    let p = G.addVpnSource();
    elements['dialog-input'].value = 'https://sub.example/x';
    G.resolveDialog(true);
    await p;
    const add = calls.find((c) => c.url === '/api/vpn/sources');
    ok(add, 'POST sources не вызван');
    eq(add.method, 'POST');
    eq(JSON.stringify(JSON.parse(add.body)), JSON.stringify({ address: 'https://sub.example/x' }));

    calls.length = 0;
    p = G.addVpnSource();
    elements['dialog-input'].value = '   ';
    G.resolveDialog(true);
    await p;
    eq(calls.filter((c) => c.url === '/api/vpn/sources').length, 0);

    calls.length = 0;
    p = G.addVpnSource();
    G.resolveDialog(false);
    await p;
    eq(calls.filter((c) => c.url === '/api/vpn/sources').length, 0);
  });
});

test('checkUpgrades: очередь force, throttle-инфо и retry-таймер', async () => {
  const realSetTimeout = globalThis.setTimeout;
  const realClearTimeout = globalThis.clearTimeout;
  const realSetInterval = globalThis.setInterval;
  const realClearInterval = globalThis.clearInterval;
  const timeouts = [];
  const timeoutsCleared = new Set();
  let nextTimer = 1;
  globalThis.setTimeout = (fn, ms) => {
    const id = nextTimer++;
    timeouts.push({ id, fn, ms });
    return id;
  };
  globalThis.clearTimeout = (id) => { timeoutsCleared.add(id); };
  globalThis.setInterval = (fn, ms) => {
    const id = nextTimer++;
    return id;
  };
  globalThis.clearInterval = () => {};
  try {
    const data = {
      checked_at: '2026-12-31T10:00:00Z',
      items: [
        { id: 'zapret2', label: 'zapret2', current: 'v1', latest: 'v2', update_available: true },
        { id: 'project', label: 'Проект', current: '9.7', latest: '9.8', update_available: false },
      ],
      cached: true,
      throttled: true,
      retry_after_sec: 5,
      cache_age_sec: 25,
    };
    const calls = [];
    let checkCount = 0;
    let resolveFirst = null;
    await withFetch((url) => {
      calls.push(url);
      if (url.startsWith('/api/upgrades/check')) {
        checkCount += 1;
        if (checkCount === 1) {
          return new Promise((resolve) => { resolveFirst = resolve; });
        }
        return jsonResponse(data);
      }
      if (url === '/api/upgrades/status') return jsonResponse({ log: [] });
      return jsonResponse({});
    }, async () => {
      const first = G.checkUpgrades(true);
      await Promise.resolve();
      await Promise.resolve();
      ok(modules['upgrades.js'].upgradesChecking, 'checkUpgrades должен быть в процессе');
      ok(elements['btn-upgrades-check'].disabled, 'кнопка проверки должна быть disabled');
      ok(elements['btn-upgrades-check'].textContent.toLowerCase().includes('провер'));
      await G.checkUpgrades(true);
      resolveFirst({ status: 200, ok: true, json: async () => data });
      await first;
      for (let i = 0; i < 50 && (checkCount < 2 || modules['upgrades.js'].upgradesChecking); i += 1) {
        await Promise.resolve();
      }
    });
    ok(checkCount >= 2, 'отложенная force-проверка не запустилась');
    eq(calls.filter((u) => u === '/api/upgrades/check?refresh=1').length >= 2, true);
    ok(elements['upgrades-info'].textContent.includes('~5 с'), elements['upgrades-info'].textContent);
    ok(elements['btn-upgrades'].classList.contains('has-updates'));
    const rows = elements['upgrades-list'].children;
    eq(rows.length, 2);
    ok(allText(rows[0]).includes('есть обновление'));
    ok(allText(rows[1]).includes('актуально'));
    const retry = timeouts.find((t) => t.ms === 6000 && !timeoutsCleared.has(t.id));
    ok(retry, 'не запланирован retry через (5+1) с');
  } finally {
    G.clearUpgradesRetry();
    globalThis.setTimeout = realSetTimeout;
    globalThis.clearTimeout = realClearTimeout;
    globalThis.setInterval = realSetInterval;
    globalThis.clearInterval = realClearInterval;
  }
});

const DNS_SERVERS_FIXTURE = {
  counts: { total: 2, active: 1, reserve: 1 },
  policy: { ok: true, detail: 'ip rule 0x100 → table 100' },
  engine: { installed: true, active: true, version: 'Release48.5' },
  servers: [
    { id: 'dns-1', name: 'Cloudflare', protocol: 'doh',
      servers: ['https://cloudflare-dns.com/dns-query'], active: true,
      last_check: { ok: true, partial: false, ms: 12, at: 1800000000, protocol: 'doh' } },
    { id: 'dns-2', name: 'Яндекс DNS', protocol: 'dot',
      servers: ['77.88.8.8', '77.88.8.1'], host_ip: '1.2.3.4', pins: ['pin'],
      dnssec: true, active: false,
      last_check: { ok: false, partial: true, at: 1800000000, protocol: 'dot' } },
  ],
};

test('syncDnsAddHint / openAddDnsServer / closeAddDnsServer', () => {
  G.openAddDnsServer();
  elements['dns-add-protocol'].value = 'udp';
  G.syncDnsAddHint();
  eq(elements['dns-add-crypto'].hidden, true);
  ok(elements['dns-add-hint'].textContent.includes('UDP/53'));
  ok(elements['dns-add-servers'].placeholder.includes('1.1.1.1'));
  elements['dns-add-protocol'].value = 'doh';
  G.syncDnsAddHint();
  eq(elements['dns-add-crypto'].hidden, false);
  ok(elements['dns-add-hint'].textContent.includes('DoH'));
  ok(elements['dns-add-servers'].placeholder.includes('https://cloudflare-dns.com/dns-query'));

  elements['dns-add-name'].value = 'old';
  elements['dns-add-servers'].value = '1.1.1.1';
  elements['dns-add-pins'].value = 'pin';
  elements['dns-add-dnssec'].checked = true;
  elements['dns-add-protocol'].value = 'doh';
  elements['dns-add-overlay'].classList.add('hidden');
  G.openAddDnsServer();
  ok(!elements['dns-add-overlay'].classList.contains('hidden'));
  eq(elements['dns-add-name'].value, '');
  eq(elements['dns-add-servers'].value, '');
  eq(elements['dns-add-pins'].value, '');
  eq(elements['dns-add-dnssec'].checked, false);
  eq(elements['dns-add-protocol'].value, 'dot');
  G.closeAddDnsServer();
  ok(elements['dns-add-overlay'].classList.contains('hidden'));
});

test('checkDraftDnsServer: payload, OK/ошибка и пустой ввод', async () => {
  G.openAddDnsServer();
  elements['dns-add-name'].value = 'My DNS';
  elements['dns-add-protocol'].value = 'doh';
  elements['dns-add-servers'].value = 'https://dns.example/dns-query\n1.1.1.1,8.8.8.8';
  elements['dns-add-host-ip'].value = '1.2.3.4';
  elements['dns-add-pins'].value = 'pin1, pin2';
  elements['dns-add-dnssec'].checked = true;
  const calls = [];
  await withFetch((url, options = {}) => {
    calls.push({ url, method: options.method || 'GET', body: options.body || '' });
    if (url === '/api/dns/servers/test') {
      return jsonResponse({ check: { ok: true, partial: false, ms: 12, protocol: 'doh' } });
    }
    return jsonResponse({});
  }, async () => {
    await G.checkDraftDnsServer();
  });
  const testCall = calls.find((c) => c.url === '/api/dns/servers/test');
  ok(testCall, 'POST test не вызван');
  eq(testCall.method, 'POST');
  eq(JSON.stringify(JSON.parse(testCall.body)), JSON.stringify({
    name: 'My DNS', protocol: 'doh',
    servers: ['https://dns.example/dns-query', '1.1.1.1', '8.8.8.8'],
    host_ip: '1.2.3.4', pins: ['pin1', 'pin2'], dnssec: true,
  }));
  ok(elements['dns-add-check-result'].textContent.includes('OK'), elements['dns-add-check-result'].textContent);
  ok(elements['dns-add-check-result'].textContent.includes('12 мс'));
  ok(elements['dns-add-check-result'].className.includes('ok'));
  eq(elements['dns-add-check'].disabled, false);

  calls.length = 0;
  elements['dns-add-servers'].value = '   ';
  await withFetch((url, options = {}) => {
    calls.push(url);
    return jsonResponse({});
  }, async () => { await G.checkDraftDnsServer(); });
  eq(calls.filter((u) => u === '/api/dns/servers/test').length, 0);

  elements['dns-add-servers'].value = 'https://dns.example/dns-query';
  await withFetch((url) => {
    if (url === '/api/dns/servers/test') {
      return Promise.resolve({ status: 500, ok: false, json: async () => ({ detail: 'fail' }) });
    }
    return jsonResponse({});
  }, async () => { await G.checkDraftDnsServer(); });
  eq(elements['dns-add-check-result'].textContent, 'Ошибка: fail');
  ok(elements['dns-add-check-result'].className.includes('err'));
  eq(elements['dns-add-check'].disabled, false);
});

test('addDnsServer: POST профиля, закрытие окна и пустой ввод', async () => {
  G.openAddDnsServer();
  elements['dns-add-name'].value = 'My DNS';
  elements['dns-add-protocol'].value = 'dot';
  elements['dns-add-servers'].value = '1.1.1.1, dns.google';
  const calls = [];
  await withFetch((url, options = {}) => {
    calls.push({ url, method: options.method || 'GET', body: options.body || '' });
    if (url === '/api/dns/servers') return jsonResponse(DNS_SERVERS_FIXTURE);
    return jsonResponse({});
  }, async () => {
    await G.addDnsServer({ preventDefault() {} });
  });
  const post = calls.find((c) => c.url === '/api/dns/servers');
  ok(post, 'POST DNS-сервера не вызван');
  eq(post.method, 'POST');
  eq(JSON.stringify(JSON.parse(post.body).servers), JSON.stringify(['1.1.1.1', 'dns.google']));
  eq(JSON.parse(post.body).protocol, 'dot');
  ok(elements['dns-add-overlay'].classList.contains('hidden'));
  eq(elements['btn-dns-add-ok']?.disabled ?? false, false);

  calls.length = 0;
  elements['dns-add-servers'].value = '';
  await withFetch((url) => { calls.push(url); return jsonResponse({}); }, async () => {
    await G.addDnsServer({ preventDefault() {} });
  });
  eq(calls.filter((u) => u === '/api/dns/servers').length, 0);
});

test('dnsServerAction: activate/delete с подтверждением и check с кнопкой', async () => {
  G.renderDnsServers(DNS_SERVERS_FIXTURE);
  const calls = [];
  await withFetch((url, options = {}) => {
    calls.push({ url, method: options.method || 'GET', body: options.body || '' });
    if (url === '/api/dns/servers/action') {
      return jsonResponse({ ...DNS_SERVERS_FIXTURE, check: { ok: true, partial: false, ms: 15, protocol: 'dot' } });
    }
    if (url === '/api/dns/status') return jsonResponse({ resolvers: [], checked_at: 1800000000 });
    return jsonResponse({});
  }, async () => {
    let p = G.dnsServerAction('dns-2', 'activate');
    G.resolveDialog(false);
    await p;
    eq(calls.filter((c) => c.url === '/api/dns/servers/action').length, 0);

    p = G.dnsServerAction('dns-2', 'activate');
    G.resolveDialog(true);
    await p;
    let act = calls.filter((c) => c.url === '/api/dns/servers/action');
    eq(JSON.stringify(JSON.parse(act[act.length - 1].body)), JSON.stringify({
      id: 'dns-2', action: 'activate',
    }));

    calls.length = 0;
    const btn = document.createElement('button');
    btn.disabled = false;
    btn.title = 'Проверить DNS';
    await G.dnsServerAction('dns-2', 'check', btn);
    const checkCall = calls.find((c) => c.url === '/api/dns/servers/action');
    ok(checkCall, 'check не вызван');
    eq(JSON.stringify(JSON.parse(checkCall.body)), JSON.stringify({
      id: 'dns-2', action: 'check',
    }));
    eq(btn.disabled, false);
    eq(btn.title, 'Проверить DNS');
    ok(!btn.classList.contains('busy'));

    calls.length = 0;
    p = G.dnsServerAction('dns-2', 'delete');
    G.resolveDialog(false);
    await p;
    eq(calls.filter((c) => c.url === '/api/dns/servers/action').length, 0);
    p = G.dnsServerAction('dns-2', 'delete');
    G.resolveDialog(true);
    await p;
    const del = calls.find((c) => c.url === '/api/dns/servers/action');
    ok(del, 'delete не вызван');
    eq(JSON.parse(del.body).action, 'delete');
  });
});

test('refreshVpnSource / removeVpnSource: POST, подтверждение и отмена', async () => {
  const calls = [];
  await withFetch((url, options = {}) => {
    calls.push({ url, method: options.method || 'GET', body: options.body || '' });
    if (url === '/api/vpn/sources/refresh' || url === '/api/vpn/sources/remove'
        || url === '/api/vpn/servers') {
      return jsonResponse(REGISTRY_FIXTURE);
    }
    return jsonResponse({});
  }, async () => {
    await G.refreshVpnSource('sub-1');
    const refresh = calls.find((c) => c.url === '/api/vpn/sources/refresh');
    ok(refresh, 'refresh не вызван');
    eq(refresh.method, 'POST');
    eq(JSON.stringify(JSON.parse(refresh.body)), JSON.stringify({ id: 'sub-1' }));

    calls.length = 0;
    const src = { kind: 'subscription', label: 'Geodema Network' };
    let p = G.removeVpnSource('sub-1', src);
    G.resolveDialog(false);
    await p;
    eq(calls.filter((c) => c.url === '/api/vpn/sources/remove').length, 0);

    p = G.removeVpnSource('sub-1', src);
    G.resolveDialog(true);
    await p;
    const remove = calls.find((c) => c.url === '/api/vpn/sources/remove');
    ok(remove, 'remove не вызван');
    eq(JSON.stringify(JSON.parse(remove.body)), JSON.stringify({ id: 'sub-1' }));
  });
});

test('saveVpnSettings: payload, валидация и ошибка', async () => {
  const settingsMod = modules['vpn-settings.js'];
  for (const [id, key, label, lo] of settingsMod.VPN_SETTINGS_NUM) {
    document.getElementById(id).value = String(lo);
  }
  for (const [id, key] of settingsMod.VPN_SETTINGS_BOOL) {
    document.getElementById(id).checked = false;
  }
  document.getElementById('set-probe-returns').checked = true;
  document.getElementById('set-fail-open').checked = true;
  document.getElementById('set-dns-vpn').checked = true;
  document.getElementById('set-health-url').value = 'https://example.com/health';
  document.getElementById('set-skip-suffixes').value = '.Ru, Example.com\nexample.com';
  document.getElementById('set-skip-countries').value = 'RU, by';
  const calls = [];
  const settingsResponse = {
    fail_policy: 'open', dns_mode: 'vpn_for_targets',
    health_url: 'https://example.com/health', skip_suffixes: ['ru', 'example.com'],
    skip_countries: ['ru', 'by'], probe_returns: true,
  };
  for (const [id, key] of settingsMod.VPN_SETTINGS_NUM) {
    settingsResponse[key] = Number(document.getElementById(id).value);
  }
  await withFetch((url, options = {}) => {
    calls.push({ url, method: options.method || 'GET', body: options.body || '' });
    if (url === '/api/vpn/settings') {
      if ((options.method || 'GET').toUpperCase() === 'PUT') {
        return jsonResponse({ applied: { systemd: { ok: true } } });
      }
      return jsonResponse(settingsResponse);
    }
    if (url === '/api/vpn/geo/status') return jsonResponse({ codes: [], countries: {}, total_networks: 0 });
    if (url === '/api/services') return jsonResponse({ vpn_core: null });
    return jsonResponse({});
  }, async () => {
    await G.saveVpnSettings(true);
  });
  const put = calls.find((c) => c.url === '/api/vpn/settings' && c.method === 'PUT');
  ok(put, 'PUT settings не вызван');
  const body = JSON.parse(put.body);
  eq(body.fail_policy, 'open');
  eq(body.dns_mode, 'vpn_for_targets');
  eq(body.probe_returns, true);
  eq(body.health_url, 'https://example.com/health');
  eq(JSON.stringify(body.skip_suffixes), JSON.stringify(['ru', 'example.com']));
  eq(JSON.stringify(body.skip_countries), JSON.stringify(['ru', 'by']));
  eq(body.domain_ttl, Number(document.getElementById('set-domain-ttl').value));
  eq(document.getElementById('btn-vpn-settings-save').disabled, false);
  ok(elements['vpn-settings-result'].textContent.startsWith('сохранено:'),
    elements['vpn-settings-result'].textContent);

  calls.length = 0;
  document.getElementById('set-skip-countries').value = 'rus';
  await withFetch((url) => { calls.push(url); return jsonResponse({}); }, async () => {
    await G.saveVpnSettings(true);
  });
  eq(calls.filter((u) => u === '/api/vpn/settings').length, 0);
  ok(elements['vpn-settings-result'].textContent.includes('ISO-коды'));

  document.getElementById('set-skip-countries').value = 'ru';
  document.getElementById('set-health-url').value = 'ftp://bad';
  calls.length = 0;
  await withFetch((url) => { calls.push(url); return jsonResponse({}); }, async () => {
    await G.saveVpnSettings(true);
  });
  eq(calls.filter((u) => u === '/api/vpn/settings').length, 0);
  ok(elements['vpn-settings-result'].textContent.includes('http(s)://'));

  document.getElementById('set-health-url').value = 'https://example.com/health';
  calls.length = 0;
  await withFetch((url) => {
    calls.push(url);
    if (url === '/api/vpn/settings') {
      return Promise.resolve({ status: 500, ok: false, json: async () => ({ detail: 'save failed' }) });
    }
    return jsonResponse({});
  }, async () => {
    await G.saveVpnSettings(true);
  });
  eq(elements['vpn-settings-result'].textContent, 'ошибка: save failed');
  eq(document.getElementById('btn-vpn-settings-save').disabled, false);
});

test('promptDialog: extra-кнопка и ввод значения', async () => {
  const extra = document.getElementById('dialog-extra');
  const pExtra = G.promptDialog('Добавить?', { extraLabel: 'Добавить AWG/YAML' });
  ok(!extra.classList.contains('hidden'));
  eq(extra.textContent, 'Добавить AWG/YAML');
  extra.onclick();
  eq(JSON.stringify(await pExtra), JSON.stringify({ extra: true }));
  eq(elements['dialog-ok'].disabled, false);

  const pValue = G.promptDialog('Название', { defaultValue: 'Default', okLabel: 'ОК' });
  eq(elements['dialog-input'].value, 'Default');
  ok(!elements['dialog-input-wrap'].classList.contains('hidden'));
  ok(extra.classList.contains('hidden'));
  elements['dialog-input'].value = 'Моё имя';
  G.resolveDialog(true);
  eq(await pValue, 'Моё имя');
});

test('formatUpgradeLogLine / formatUpgradeLog / refreshUpgradesLog', async () => {
  const iso = '2027-01-01T10:05:09Z';
  const d = new Date(iso);
  const pad = (n) => String(n).padStart(2, '0');
  const expected = pad(d.getDate()) + '.' + pad(d.getMonth() + 1) + '.' + d.getFullYear() +
    ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds()) +
    '  начало';
  eq(G.formatUpgradeLogLine(iso + ' начало'), expected);
  eq(G.formatUpgradeLogLine('просто текст'), 'просто текст');
  eq(G.formatUpgradeLog([iso + ' начало', 'вторая']), expected + '\nвторая');

  const log = elements['upgrades-log'];
  log.hidden = true;
  log.scrollHeight = 321;
  log.scrollTop = 0;
  await withFetch((url) => {
    if (url === '/api/upgrades/status') return jsonResponse({ log: [iso + ' строка'] });
    throw new Error('unexpected fetch ' + url);
  }, async () => { await G.refreshUpgradesLog(); });
  eq(log.hidden, false);
  ok(log.textContent.startsWith(pad(d.getDate()) + '.'), log.textContent);
  eq(log.scrollTop, 321);
});

test('renderUpgradesButton / upgradesHasUpdates / loadUpgradesBadge', async () => {
  eq(G.upgradesHasUpdates({ items: [{ update_available: true }] }), true);
  eq(G.upgradesHasUpdates({ items: [{ update_available: false }] }), false);
  eq(G.upgradesHasUpdates(null), false);
  const btn = elements['btn-upgrades'];
  G.renderUpgradesButton(true);
  ok(btn.classList.contains('has-updates'));
  ok(btn.title.includes('Есть обновления'));
  G.renderUpgradesButton(false);
  ok(!btn.classList.contains('has-updates'));
  ok(btn.title.includes('актуальны'));
  await withFetch((url) => {
    if (url === '/api/upgrades/status') return jsonResponse({ upgrades: { available: true } });
    throw new Error('unexpected fetch ' + url);
  }, async () => { await G.loadUpgradesBadge(); });
  ok(btn.classList.contains('has-updates'));
  G.renderUpgradesButton(false);
});

test('openUpgrades и кнопка «Проверить»: force-проверка', async () => {
  const calls = [];
  await withFetch((url) => {
    calls.push(url);
    if (url === '/api/upgrades/status') {
      return jsonResponse({ log: [], running: false, project_update: false });
    }
    if (url === '/api/upgrades/check?refresh=1') return jsonResponse({ items: [] });
    return jsonResponse({});
  }, async () => {
    G.openUpgrades();
    ok(!elements['upgrades-overlay'].classList.contains('hidden'));
    await flush(50);
    ok(calls.includes('/api/upgrades/check?refresh=1'), calls.join('\n'));
    G.closeUpgrades();
    ok(elements['upgrades-overlay'].classList.contains('hidden'));

    calls.length = 0;
    elements['btn-upgrades-check'].click();
    await flush(50);
    ok(calls.includes('/api/upgrades/check?refresh=1'));
  });
});

test('waitPanelReload: ждёт сброса project_update и перезагружает страницу', async () => {
  const realNow = Date.now;
  const timers = installFakeTimers();
  const realLocation = globalThis.location;
  let reloads = 0;
  const loc = Object.assign({}, realLocation, { reload() { reloads += 1; } });
  globalThis.location = loc;
  globalThis.document;
  let now = 1800000000000;
  Date.now = () => now;
  try {
    let polls = 0;
    await withFetch((url) => {
      if (url === '/api/upgrades/status') {
        polls += 1;
        return jsonResponse({ project_update: polls === 1 });
      }
      return jsonResponse({});
    }, async () => {
      G.waitPanelReload();
      const interval = timers.activeInterval(3000);
      ok(interval, 'нет интервала ожидания панели');
      await interval.fn();
      ok(elements['upgrades-status'].textContent.includes('панель перезапускается… ждём'));
      now += 3000;
      await interval.fn();
      ok(elements['upgrades-status'].textContent.includes('новая панель отвечает'));
      const reloadTimer = timers.activeTimeout(800);
      ok(reloadTimer, 'нет таймера перезагрузки');
      reloadTimer.fn();
      eq(reloads, 1);
    });
  } finally {
    Date.now = realNow;
    globalThis.location = realLocation;
    timers.restore();
  }
});

test('loadUpgradesStatus: после finished_at обновляет версии и перепроверяет', async () => {
  const calls = [];
  const finished = '2027-01-02T10:11:12+00:00';
  await withFetch((url) => {
    calls.push(url);
    if (url === '/api/upgrades/status') {
      return jsonResponse({ running: false, project_update: false, log: [], finished_at: finished });
    }
    if (url === '/api/upgrades/check?refresh=1') return jsonResponse({ items: [] });
    if (url === '/api/version') {
      return jsonResponse({ web_version: '10.1.1', web_revision: 'abc', version: 'v1',
        user: 'admin', auth_enabled: true });
    }
    if (url === '/api/awg/versions') return jsonResponse({ tools: '1', go: '2' });
    if (url === '/api/xray/versions') {
      return jsonResponse({ installed: true, version: '1', transport: 'vless', active: 'x' });
    }
    if (url === '/api/smartdns/versions') {
      return jsonResponse({ installed: true, version: 'R', active: true });
    }
    if (url === '/api/status') return jsonResponse({ state: 'active', active_since: null });
    return jsonResponse({});
  }, async () => {
    await G.loadUpgradesStatus();
    for (let i = 0; i < 100 && modules['upgrades.js'].upgradesChecking; i += 1) {
      await Promise.resolve();
    }
    await flush(50);
  });
  for (const url of ['/api/version', '/api/awg/versions', '/api/xray/versions',
    '/api/smartdns/versions', '/api/upgrades/check?refresh=1']) {
    ok(calls.includes(url), `не запрошен ${url}: ${calls.join(', ')}`);
  }
  G.clearUpgradesRetry();
});

test('loadVpnSettings: заполняет поля, подсказки, сводку и GeoIP', async () => {
  const mod = modules['vpn-settings.js'];
  const settings = {
    fail_policy: 'open', dns_mode: 'vpn_for_targets',
    health_url: 'https://example.com/health',
    skip_suffixes: ['ru', 'example.com'],
    skip_countries: ['ru', 'by'],
    l4_enabled: true, probe_returns: true, nightly_maintenance: false,
  };
  for (const [id, key, label, lo] of mod.VPN_SETTINGS_NUM) {
    document.getElementById(id).value = '';
    settings[key] = lo;
  }
  await withFetch((url) => {
    if (url === '/api/vpn/settings') return jsonResponse(settings);
    if (url === '/api/services') {
      return jsonResponse({ vpn_core: {
        timer: { state_label: 'active' }, fail_policy: 'open', hold: false,
        lists: { learned: 2, learned_ips: 1, hopeless: 0 },
      } });
    }
    if (url === '/api/vpn/geo/status') {
      return jsonResponse({
        codes: ['ru', 'by'], countries: { ru: {}, by: { error: 'boom' } },
        total_networks: 5, updated_at: 1800000000,
      });
    }
    return jsonResponse({});
  }, async () => {
    await G.loadVpnSettings();
    await flush();
  });
  eq(elements['set-fail-open'].checked, true);
  eq(elements['set-fail-closed'].checked, false);
  eq(elements['set-dns-vpn'].checked, true);
  eq(elements['set-dns-direct'].checked, false);
  eq(elements['set-l4-enabled'].checked, true);
  eq(elements['set-probe-returns'].checked, true);
  eq(elements['set-nightly-enabled'].checked, false);
  for (const [id, key, label, lo] of mod.VPN_SETTINGS_NUM) {
    eq(document.getElementById(id).value, String(lo), key);
  }
  eq(document.getElementById('set-health-url').value, 'https://example.com/health');
  eq(document.getElementById('set-skip-suffixes').value, 'ru\nexample.com');
  eq(document.getElementById('set-skip-countries').value, 'ru, by');
  ok(elements['set-fail-policy-hint'].textContent.includes('напрямую'));
  ok(elements['set-dns-mode-hint'].textContent.includes('127.0.0.1:5354'));
  ok(elements['vpn-settings-info'].textContent.startsWith('обновлено '));
  ok(elements['vpn-settings-summary'].textContent.includes('списки: 2 domains · 1 IP'));
  ok(elements['vpn-settings-lists-info'].textContent.includes('VPN-ядро'));
  ok(elements['geoip-status'].textContent.includes('RU/BY · 5 сетей'));
  ok(elements['geoip-status'].textContent.includes('ошибки: BY'));
  eq(elements['vpn-settings-result'].textContent, '');

  await withFetch((url) => {
    if (url === '/api/vpn/settings') {
      return Promise.resolve({ status: 500, ok: false, json: async () => ({ detail: 'boom' }) });
    }
    return jsonResponse({});
  }, async () => { await G.loadVpnSettings(); });
  ok(elements['vpn-settings-result'].textContent.includes('не удалось прочитать настройки'));
  ok(elements['vpn-settings-info'].textContent.includes('ошибка: boom'));
});

test('refreshGeoip: POST, тост и повторная загрузка статуса', async () => {
  const calls = [];
  elements['btn-geoip-refresh'].disabled = false;
  await withFetch((url, options = {}) => {
    calls.push({ url, method: options.method || 'GET' });
    if (url === '/api/vpn/geo/refresh') return jsonResponse({ ok: true, detail: 'done' });
    if (url === '/api/vpn/geo/status') return jsonResponse({ codes: [], countries: {}, total_networks: 0 });
    if (url === '/api/vpn/settings') return jsonResponse({ fail_policy: 'closed', dns_mode: 'direct', health_url: 'https://e/h' });
    if (url === '/api/services') return jsonResponse({});
    return jsonResponse({});
  }, async () => {
    await G.refreshGeoip();
    await flush();
  });
  ok(calls.some((c) => c.url === '/api/vpn/geo/refresh' && c.method === 'POST'));
  ok(calls.some((c) => c.url === '/api/vpn/geo/status'));
  eq(elements['btn-geoip-refresh'].disabled, false);
});

test('openPasswordModal / submitPasswordChange: валидация, смена и ошибка', async () => {
  G.openPasswordModal();
  ok(!elements['password-overlay'].classList.contains('hidden'));
  eq(elements['pw-current'].value, '');
  eq(elements['pw-new'].value, '');
  eq(elements['pw-show'].checked, false);
  G.setPasswordVisibility(true);
  eq(elements['pw-current'].type, 'text');
  G.setPasswordVisibility(false);
  eq(elements['pw-current'].type, 'password');

  const ev = { preventDefault() {} };
  await G.submitPasswordChange(ev);
  eq(elements['pw-error'].textContent, 'Введите текущий пароль');
  elements['pw-current'].value = 'oldpass';
  elements['pw-new'].value = 'short';
  elements['pw-confirm'].value = 'short';
  await G.submitPasswordChange(ev);
  ok(elements['pw-error'].textContent.includes('от 12 до 128'));
  elements['pw-new'].value = 'newpassword123';
  elements['pw-confirm'].value = 'different12345';
  await G.submitPasswordChange(ev);
  ok(elements['pw-error'].textContent.includes('не совпадают'));

  elements['pw-confirm'].value = 'newpassword123';
  const calls = [];
  await withFetch((url, options = {}) => {
    calls.push({ url, options });
    if (url === '/api/auth/password') return jsonResponse({ user: 'admin' });
    if (url === '/') return jsonResponse({});
    return jsonResponse({});
  }, async () => { await G.submitPasswordChange(ev); });
  const post = calls.find((c) => c.url === '/api/auth/password');
  ok(post, 'POST смены пароля не вызван');
  eq(post.options.method, 'POST');
  eq(JSON.stringify(JSON.parse(post.options.body)), JSON.stringify({
    current_password: 'oldpass', new_password: 'newpassword123',
  }));
  ok(!elements['password-overlay'].classList.contains('hidden') === false);
  eq(elements['pw-submit'].disabled, false);
  const rootCall = calls.find((c) => c.url === '/');
  ok(rootCall && rootCall.options.headers.Authorization.startsWith('Basic '));

  G.openPasswordModal();
  elements['pw-current'].value = 'oldpass';
  elements['pw-new'].value = 'newpassword123';
  elements['pw-confirm'].value = 'newpassword123';
  await withFetch((url) => {
    if (url === '/api/auth/password') {
      return Promise.resolve({ status: 400, ok: false, json: async () => ({ detail: 'неверный пароль' }) });
    }
    return jsonResponse({});
  }, async () => { await G.submitPasswordChange(ev); });
  eq(elements['pw-error'].textContent, 'неверный пароль');
  ok(!elements['password-overlay'].classList.contains('hidden'));
  G.closePasswordModal();
});

test('restoreInternet: подтверждение, отмена и POST', async () => {
  const calls = [];
  elements['btn-restore-internet'].disabled = false;
  elements['btn-restore-internet'].textContent = 'Восстановить штатный интернет';
  await withFetch((url, options = {}) => {
    calls.push({ url, method: options.method || 'GET', options });
    if (url === '/api/vpn/restore-internet') return jsonResponse({ message: 'готово' });
    if (url === '/api/services') return jsonResponse({ rows: [], vpn_core: {} });
    if (url === '/api/split/status') {
      return jsonResponse({ tunnel: { endpoint: '1.2.3.4', active: 'x', active_name: 'x', transfer: [0, 0] } });
    }
    if (url === '/api/vpn/servers') return jsonResponse(REGISTRY_FIXTURE);
    if (url === '/api/xray/health') return jsonResponse({ enabled: true });
    return jsonResponse({});
  }, async () => {
    let p = G.restoreInternet();
    G.resolveDialog(false);
    await p;
    eq(calls.filter((c) => c.url === '/api/vpn/restore-internet').length, 0);

    p = G.restoreInternet();
    G.resolveDialog(true);
    await p;
    await flush();
  });
  const post = calls.find((c) => c.url === '/api/vpn/restore-internet');
  ok(post, 'POST restore-internet не вызван');
  eq(post.method, 'POST');
  ok(calls.some((c) => c.url === '/api/services'));
  eq(elements['btn-restore-internet'].disabled, false);
  eq(elements['btn-restore-internet'].textContent, 'Восстановить штатный интернет');
});

test('addVpnSource: extra кликает по выбору файла', async () => {
  const fileInput = document.getElementById('vpn-awg-file');
  const oldClick = fileInput.click;
  let clicked = 0;
  fileInput.click = () => { clicked += 1; };
  try {
    const p = G.addVpnSource();
    const extra = document.getElementById('dialog-extra');
    ok(!extra.classList.contains('hidden'));
    extra.onclick();
    await p;
    eq(clicked, 1);
  } finally {
    fileInput.click = oldClick;
  }
});

test('importVpnAwgFile: YAML, AWG и непонятный файл', async () => {
  const calls = [];
  const makeEvent = (name, text) => ({
    target: { value: name, files: [{ name, text: async () => text }] },
  });
  await withFetch((url, options = {}) => {
    calls.push({ url, options });
    if (url === '/api/vpn/sources') {
      const body = JSON.parse(options.body);
      if (body.kind === 'awg_config') return jsonResponse(REGISTRY_FIXTURE);
      return jsonResponse({ ...REGISTRY_FIXTURE, refresh: { added: 2 } });
    }
    if (url === '/api/vpn/servers') return jsonResponse(REGISTRY_FIXTURE);
    if (url === '/api/xray/health') return jsonResponse({});
    if (url === '/api/services') return jsonResponse({ rows: [], vpn_core: {} });
    if (url === '/api/split/status') {
      return jsonResponse({ tunnel: { endpoint: '1.2.3.4', active: 'x', active_name: 'x', transfer: [0, 0] } });
    }
    return jsonResponse({});
  }, async () => {
    const toast = () => elements['toasts'].children.map((c) => c.textContent).join(' ');
    let p = G.importVpnAwgFile(makeEvent('sub.yaml', 'proxies:\n  - name: A\n'));
    await flush(10);
    ok(elements['dialog-title'].textContent.includes('YAML'));
    elements['dialog-input'].value = 'Моя подписка';
    G.resolveDialog(true);
    await p;
    await flush();
    let post = calls.filter((c) => c.url === '/api/vpn/sources').pop();
    ok(post, 'YAML POST не вызван');
    let body = JSON.parse(post.options.body);
    eq(body.kind, 'yaml_config');
    eq(body.filename, 'sub.yaml');
    eq(body.label, 'Моя подписка');
    ok(body.config.startsWith('proxies:'));
    ok(toast().includes('YAML-подписка добавлена'));

    calls.length = 0;
    p = G.importVpnAwgFile(makeEvent('srv.conf', '[Interface]\nPrivateKey = x\n'));
    await flush(10);
    ok(elements['dialog-title'].textContent.includes('AmneziaWG'));
    eq(elements['dialog-input'].value, 'srv');
    elements['dialog-input'].value = 'FuryNet';
    G.resolveDialog(true);
    await p;
    post = calls.filter((c) => c.url === '/api/vpn/sources').pop();
    ok(post, 'AWG POST не вызван');
    body = JSON.parse(post.options.body);
    eq(body.kind, 'awg_config');
    eq(body.label, 'FuryNet');
    ok(toast().includes('AWG-сервер добавлен'));

    calls.length = 0;
    await G.importVpnAwgFile(makeEvent('bad.txt', 'просто текст'));
    eq(calls.filter((c) => c.url === '/api/vpn/sources').length, 0);
    ok(toast().includes('Не понял файл'));
  });
});

test('openNetDialog / updateNetOverwriteHint / streamPresetTask', async () => {
  elements['net-overwrite'].checked = true;
  G.updateNetOverwriteHint();
  ok(elements['net-overwrite-hint'].classList.contains('on'));
  ok(elements['net-overwrite-hint'].textContent.includes('только более новые версии'));
  elements['net-overwrite'].checked = false;
  G.updateNetOverwriteHint();
  ok(!elements['net-overwrite-hint'].classList.contains('on'));
  ok(elements['net-overwrite-hint'].textContent.includes('существующие пресеты'));

  G.openNetDialog();
  ok(!elements['net-update-overlay'].classList.contains('hidden'));
  G.closeNetDialog();
  ok(elements['net-update-overlay'].classList.contains('hidden'));

  // JSON-режим
  const jsonCalls = [];
  const progress = [];
  await withFetch((url, options = {}) => {
    jsonCalls.push({ url, options });
    return Promise.resolve(streamResponse([
      { type: 'progress', stage: 'import', fraction: 0.5, message: 'половина' },
      { type: 'result', data: { ok: true } },
    ]));
  }, async () => {
    const result = await G.streamPresetTask('/api/presets/sync/stream',
      { source: 's1', overwrite: false }, (e) => progress.push(e));
    eq(result.ok, true);
  });
  eq(jsonCalls[0].url, '/api/presets/sync/stream');
  eq(jsonCalls[0].options.headers['Content-Type'], 'application/json');
  eq(jsonCalls[0].options.body, JSON.stringify({ source: 's1', overwrite: false }));
  eq(progress.length, 1);
  eq(progress[0].stage, 'import');

  // FormData: без ручного Content-Type (границу ставит fetch)
  const formCalls = [];
  const form = new FormData();
  form.append('set', 'local');
  await withFetch((url, options = {}) => {
    formCalls.push({ url, options });
    return Promise.resolve(streamResponse([{ type: 'result', data: { imported: [] } }]));
  }, async () => { await G.streamPresetTask('/api/presets/import/stream', form, () => {}); });
  eq(formCalls[0].options.headers['Content-Type'], undefined);
  ok(formCalls[0].options.body instanceof FormData);

  await withFetch(() => Promise.resolve(
    streamResponse([{ type: 'error', message: 'сбой потока' }])
  ), async () => {
    let err = null;
    try { await G.streamPresetTask('/api/presets/sync/stream', {}, () => {}); }
    catch (e) { err = e; }
    ok(err && err.message === 'сбой потока');
  });
});

test('renderPresetTabs: пустые наборы тоже видны', async () => {
  const fixture = {
    data_root: '', active: null, sources: [],
    sets: [
      { id: 'local', title: 'Локальные', count: 0 },
      { id: 'zapret2-gui', title: 'Zapret2 GUI', count: 0 },
    ],
    presets: [],
  };
  await withFetch((url) => {
    if (url === '/api/presets') return jsonResponse(fixture);
    return jsonResponse({});
  }, async () => { await G.loadPresets(); });
  const tabs = byTag(elements['preset-tabs'], 'BUTTON');
  eq(tabs.length, 3);
  eq(byTag(tabs[2], 'SPAN').map((s) => s.textContent).join('|'), 'Zapret2 GUI|0');
  tabs[2].click();
  eq(elements['preset-body'].children[0].className, 'strategy-empty');
  ok(elements['preset-body'].children[0].textContent.includes('Zapret2 GUI'));
});

test('showInlineView / hideInlineView: переключение и активная кнопка', () => {
  modules['core.js'].showInlineView('preset-view');
  ok(elements['preset-view'].classList.contains('hidden') === false);
  ok(elements['schema-view'].classList.contains('hidden'));
  modules['core.js'].hideInlineView('preset-view');
  ok(elements['preset-view'].classList.contains('hidden'));
});

test('renderDnsServers / loadDnsServers / autoCheck / openDnsLog', async () => {
  const fixture = JSON.parse(JSON.stringify(DNS_SERVERS_FIXTURE));
  fixture.servers[0].ips = ['1.1.1.1'];
  fixture.servers[1].ips = ['77.88.8.8'];
  const unchecked = JSON.parse(JSON.stringify(fixture));
  unchecked.servers[1].last_check = null;
  const calls = [];
  const monitor = {
    checked_at: new Date(1800000000 * 1000).toISOString(),
    resolvers: [
      { ip: '1.1.1.1', verdict: 'ok', ok: 3, total: 3, avg_ms: 10, dot: { ok: true, ms: 5 } },
      { ip: '77.88.8.8', verdict: 'warn', ok: 2, total: 3, avg_ms: 20, dot: { ok: false },
        fails: [{ domain: 'x.example', kind: 'timeout' }] },
    ],
    cached: false,
  };
  await withFetch((url, options = {}) => {
    calls.push({ url, method: options.method || 'GET' });
    if (url === '/api/dns/servers') return jsonResponse(unchecked);
    if (url === '/api/dns/status') return jsonResponse(monitor);
    if (url === '/api/dns/servers/check-unchecked') return jsonResponse(fixture);
    return jsonResponse({});
  }, async () => {
    await G.loadDnsServers(true);
    await flush();
  });
  ok(calls.some((c) => c.url === '/api/dns/servers' && c.method === 'GET'));
  ok(calls.some((c) => c.url === '/api/dns/status'));
  ok(calls.some((c) => c.url === '/api/dns/servers/check-unchecked' && c.method === 'POST'));
  eq(elements['dns-servers-count'].textContent, '(всего 2 · активен 1 · резерв 1)');
  ok(elements['dns-servers-info'].textContent.includes('SmartDNS Release48.5 активен'));
  ok(elements['dns-servers-info'].textContent.includes('policy routing: OK'));
  ok(elements['dns-monitor-info'].textContent.includes('мониторинг:'));
  eq(elements['dns-servers-list'].children.length, 2);
  const tiles = elements['dns-servers-list'].children;
  eq(tiles[0].className, 'vpn-tile dns-tile state-active');
  eq(byClass(tiles[0], 'vpn-tile-state')[0].textContent, 'активен');
  eq(byClass(tiles[1], 'vpn-tile-state')[0].textContent, 'резерв');
  ok(allText(tiles[0]).includes('DoH'));
  ok(allText(tiles[1]).includes('SPKI pin') && allText(tiles[1]).includes('DNSSEC'));
  ok(allText(tiles[0]).includes('Проверка: OK'));
  ok(allText(tiles[1]).includes('Проверка: частично'));
  const btnTitles = byTag(tiles[1], 'BUTTON').map((b) => b.title);
  ok(btnTitles.includes('Подключить') && btnTitles.includes('Проверить DNS')
    && btnTitles.includes('Лог проверки и мониторинга')
    && btnTitles.includes('Удалить DNS-сервер'));

  G.openDnsLog('dns-2');
  ok(!elements['dns-log-overlay'].classList.contains('hidden'));
  ok(elements['dns-log-title'].textContent.includes('Яндекс'));
  ok(elements['dns-log-body'].textContent.includes('Проверка профиля') === false
    || elements['dns-log-body'].children.length >= 4);
  const logText = allText(elements['dns-log-body']);
  ok(logText.includes('Проверка профиля'));
  ok(logText.includes('Мониторинг резолверов'));
  ok(logText.includes('77.88.8.8'));
  ok(logText.includes('таймаут'), logText);
  G.closeDnsLog();
  ok(elements['dns-log-overlay'].classList.contains('hidden'));
});

test('DNS import: дефолты, загрузка списка, проверка и импорт', async () => {
  G.openDnsImport();
  ok(!elements['dns-import-overlay'].classList.contains('hidden'));
  ok(elements['dns-import-urls'].value.includes('yogadns.com/resolvers/resolvers.md'));
  ok(elements['dns-import-urls'].value.includes('raw.githubusercontent.com/DNSCrypt/dnscrypt-resolvers'));
  eq(elements['dns-import-test-domain'].value, 'iana.org');
  eq(elements['dns-import-concurrency'].value, '15');

  elements['dns-import-urls'].value = 'https://a/list\nhttps://b/list';
  const calls = [];
  const items = [
    { name: 'A', protocol: 'doh', servers: ['https://a/dns'], supported: true },
    { name: 'B', protocol: 'dot', servers: ['1.1.1.1'], supported: true },
  ];
  await withFetch((url, options = {}) => {
    const method = options.method || 'GET';
    calls.push({ url, method, body: options.body || '' });
    if (url === '/api/dns/servers/fetch-list') {
      return jsonResponse({ items, totals: { total: 2, supported: 2, unsupported: 0 }, sources: [] });
    }
    if (url === '/api/dns/servers/test') {
      const body = JSON.parse(options.body);
      return jsonResponse({ check: { ok: true, partial: false, ms: 12, protocol: body.protocol } });
    }
    if (url === '/api/dns/servers' && method === 'POST') return jsonResponse(DNS_SERVERS_FIXTURE);
    if (url === '/api/dns/servers') return jsonResponse(DNS_SERVERS_FIXTURE);
    if (url === '/api/dns/status') return jsonResponse({ resolvers: [] });
    return jsonResponse({});
  }, async () => {
    await G.loadDnsImportList();
    const load = calls.find((c) => c.url === '/api/dns/servers/fetch-list');
    ok(load && load.method === 'POST');
    eq(JSON.stringify(JSON.parse(load.body)), JSON.stringify({
      urls: ['https://a/list', 'https://b/list'],
    }));
    ok(elements['dns-import-info'].textContent.includes('Найдено: 2'));
    ok(elements['dns-import-results-pane'].hidden === false);
    ok(elements['dns-import-settings-pane'].hidden === true);
    eq(elements['dns-import-list'].children.length, 2);

    elements['dns-import-mark-all'].checked = true;
    G.toggleDnsImportMarkAll();
    await G.checkDnsImportEntries(false);
    const tests = calls.filter((c) => c.url === '/api/dns/servers/test');
    eq(tests.length, 2);
    const firstTest = JSON.parse(tests[0].body);
    eq(firstTest.test_host, 'iana.org');
    ok(elements['dns-import-result-status'].textContent.includes('Проверено: 2'));
    ok(elements['dns-import-result-status'].textContent.includes('OK: 2'));

    await G.importDnsMarked();
    await flush();
    const posts = calls.filter((c) => c.url === '/api/dns/servers' && c.method === 'POST');
    eq(posts.length, 2);
    const firstPost = JSON.parse(posts[0].body);
    eq(firstPost.name, 'A');
    eq(firstPost.protocol, 'doh');
    eq(JSON.stringify(firstPost.servers), JSON.stringify(['https://a/dns']));
    ok(elements['dns-import-overlay'].classList.contains('hidden'));
  });
});

test('wire: стартовая загрузка и интервалы', () => {
  ok(startupFetches.includes('/api/dns/servers'), startupFetches.join(', '));
  ok(startupFetches.includes('/api/services'));
  ok(startupIntervals.some((x) => x.name === 'loadServices' && x.ms === 8000),
    JSON.stringify(startupIntervals));
  ok(startupIntervals.some((x) => x.name === 'loadUpgradesBadge' && x.ms === 300000),
    JSON.stringify(startupIntervals));
});

test('loadAwgVersions / loadXrayVersions / loadSmartdnsVersion', async () => {
  await withFetch((url) => {
    if (url === '/api/awg/versions') return jsonResponse({ tools: '1.2', go: '3.4' });
    if (url === '/api/xray/versions') {
      return jsonResponse({ installed: true, version: '1.14.11', transport: 'vless', active: 'DE' });
    }
    if (url === '/api/smartdns/versions') {
      return jsonResponse({ installed: true, version: 'Release48.5', active: true });
    }
    throw new Error('unexpected fetch ' + url);
  }, async () => {
    await G.loadAwgVersions();
    await G.loadXrayVersions();
    await G.loadSmartdnsVersion();
  });
  eq(elements['awg-versions'].textContent, 'awg 1.2 · amneziawg-go 3.4');
  eq(elements['xray-versions'].textContent, 'VLESS sing-box v1.14.11');
  ok(elements['xray-versions'].title.includes('активен: DE'));
  eq(elements['smartdns-versions'].textContent, 'SmartDNS Release48.5');
  ok(elements['smartdns-versions'].title.includes('smart-dns активен'));

  await withFetch((url) => {
    if (url === '/api/awg/versions') {
      return Promise.resolve({ status: 500, ok: false, json: async () => ({ detail: 'boom' }) });
    }
    if (url === '/api/xray/versions') return jsonResponse({ installed: false });
    if (url === '/api/smartdns/versions') return jsonResponse({ installed: false, error: 'нет' });
    throw new Error('unexpected fetch ' + url);
  }, async () => {
    await G.loadAwgVersions();
    await G.loadXrayVersions();
    await G.loadSmartdnsVersion();
  });
  eq(elements['awg-versions'].textContent, 'версии недоступны');
  eq(elements['awg-versions'].title, 'boom');
  eq(elements['xray-versions'].textContent, 'VLESS sing-box не установлен');
  eq(elements['smartdns-versions'].textContent, 'SmartDNS не установлен');
});

await runTests();
}

main().catch((e) => {
  console.error(e && e.stack ? e.stack : e);
  process.exit(1);
});
