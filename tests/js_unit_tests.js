// Модульные (поведенческие) тесты чистых функций фронтенда и renderStatus.
// Запуск: node tests/js_unit_tests.js app/static/js
// Скрипты грузятся в общем VM-контексте (как classic-скрипты в браузере),
// DOM — минимальная заглушка с реестром элементов по id.
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const dir = process.argv[2];
const names = [
  'core.js', 'config.js', 'strategies.js', 'presets.js', 'lists.js', 'backups.js',
  'system.js', 'vpn-core.js', 'vpn-servers.js', 'vpn-settings.js', 'vpn-targets.js',
  'upgrades.js', 'wire.js',
];

function mkEl(tag = 'div') {
  const el = {
    tagName: String(tag).toUpperCase(),
    id: '',
    _text: '',
    _html: '',
    value: '',
    checked: false,
    style: {},
    dataset: {},
    open: false,
    title: '',
    disabled: false,
    hidden: false,
    className: '',
    type: '',
    children: [],
    childNodes: [],
    classList: {
      _s: new Set(),
      add(...c) { c.forEach((x) => this._s.add(x)); },
      remove(...c) { c.forEach((x) => this._s.delete(x)); },
      toggle(c, f) {
        if (f === undefined) { this._s.has(c) ? this._s.delete(c) : this._s.add(c); }
        else if (f) this._s.add(c); else this._s.delete(c);
      },
      contains(c) { return this._s.has(c); },
    },
    addEventListener() {},
    removeEventListener() {},
    setAttribute() {},
    removeAttribute() {},
    getAttribute() { return null; },
    append(...nodes) { for (const n of nodes) { el.children.push(n); el.childNodes.push(n); } },
    appendChild(n) { el.children.push(n); el.childNodes.push(n); return n; },
    prepend(...nodes) { el.children.unshift(...nodes); el.childNodes.unshift(...nodes); },
    remove() {},
    insertBefore() {},
    querySelector() { return mkEl(); },
    querySelectorAll() { return []; },
    closest() { return null; },
    focus() {},
    click() {},
    contains() { return false; },
    scrollIntoView() {},
    get firstChild() { return el.childNodes[0] || null; },
    get lastElementChild() { return el.children[el.children.length - 1] || null; },
    get textContent() { return el._text; },
    set textContent(v) { el._text = String(v); },
    get innerHTML() { return el._html; },
    set innerHTML(v) { el._html = String(v); if (v === '') { el.children.length = 0; el.childNodes.length = 0; } },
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
const sandbox = {
  console, document,
  navigator: { userAgent: 'node', clipboard: { writeText() { return Promise.resolve(); } } },
  location: { href: 'http://127.0.0.1/', origin: 'http://127.0.0.1', protocol: 'http:', host: '127.0.0.1' },
  sessionStorage: storage, localStorage: storage,
  addEventListener() {}, removeEventListener() {},
  fetch: pending,
  setTimeout() { return 1; }, setInterval() { return 1; },
  clearTimeout() {}, clearInterval() {},
  requestAnimationFrame() { return 1; }, cancelAnimationFrame() {},
  URL, URLSearchParams,
  performance: { now: () => 0 },
  btoa: (s) => Buffer.from(String(s), 'binary').toString('base64'),
  atob: (s) => Buffer.from(String(s), 'base64').toString('binary'),
  TextEncoder,
};
sandbox.window = sandbox;
sandbox.self = sandbox;
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
for (const name of names) {
  const code = fs.readFileSync(path.join(dir, name), 'utf8');
  vm.runInContext(code, sandbox, { filename: name });
}
const G = vm.runInContext(
  '({fmtVpnTtl, fmtAgo, fmtBytes, fmtSince, fmtMtime, vpnServerSearchText,' +
  ' vpnSourceCaption, vpnRegistrySourceBadge, renderStatus, encodeBasicAuth})',
  sandbox,
);
// Фиксируем «сейчас» для fmtAgo: 1800000000 c.
vm.runInContext('Date.now = () => 1800000000000;', sandbox);

let passed = 0;
let failed = 0;
function test(name, fn) {
  try {
    fn();
    passed += 1;
    console.log('OK', name);
  } catch (e) {
    failed += 1;
    console.log('FAIL', name, '\n ', (e && e.stack) || e);
  }
}
function eq(actual, expected, msg = '') {
  if (actual !== expected) {
    throw new Error(`${msg} ожидалось ${JSON.stringify(expected)}, получено ${JSON.stringify(actual)}`);
  }
}
function ok(value, msg = 'ожидалось истинное значение') {
  if (!value) throw new Error(msg);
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

if (failed > 0) {
  console.log(`FAILED ${failed}, passed ${passed}`);
  process.exit(1);
}
console.log(`ALL OK (${passed})`);
Promise.resolve().then(() => process.exit(0));
