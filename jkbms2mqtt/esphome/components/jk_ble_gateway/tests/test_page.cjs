// Node test for the gateway page decoder and the in-place table update (no browser needed).
// Run: node jkbms2mqtt/esphome/components/jk_ble_gateway/tests/test_page.cjs
'use strict';
const assert = require('assert');
const path = require('path');
const fs = require('fs');
const vm = require('vm');

const WEB = path.resolve(__dirname, '../../../web');
// Load gateway.js as the browser does (plain script, no module system; the repo package.json is "type": "module")
const gwSandbox = {};
vm.runInNewContext(fs.readFileSync(path.join(WEB, 'gateway.js'), 'utf8'), gwSandbox);
const gw = gwSandbox.JKGW;

// Load the sample table the way the browser does (window.JK_FIELD_TABLE = ...)
function loadTable(file) {
  const sandbox = { window: {} };
  vm.runInNewContext(fs.readFileSync(file, 'utf8'), sandbox);
  return sandbox.window.JK_FIELD_TABLE;
}
const TABLE = loadTable(path.join(WEB, 'field_table.sample.js'));

// ---- table format checks (shared format with the bridge) ----
assert.strictEqual(TABLE.version, 1);
const TYPES = ['u8', 'i8', 'u16', 'i16', 'u32', 'i32', 'str', 'hex'];
let nrows = 0;
for (const g of TABLE.groups) {
  assert.ok(typeof g.name === 'string');
  for (const r of g.rows) {
    nrows++;
    for (const k of ['key', 'label', 'frame', 'offset', 'type', 'variant']) assert.ok(k in r, `${r.key} lacks ${k}`);
    assert.ok(TYPES.includes(r.type), r.type);
    assert.ok(['24S', '32S', 'both'].includes(r.variant));
    assert.ok([1, 2, 3].includes(r.frame));
    assert.ok(r.offset >= 6 && r.offset < 299, `${r.key} offset ${r.offset}`);
    if (r.type === 'str' || r.type === 'hex') assert.ok(r.len > 0 && r.offset + r.len <= 299);
    // Never a password range of the device-info frame (62..77, 97..101, 118..133)
    if (r.frame === 3) {
      const end = r.offset + (r.len || 4);
      for (const [b, l] of [[62, 16], [97, 5], [118, 16]]) assert.ok(end <= b || r.offset >= b + l, `${r.key} overlaps secrets`);
    }
  }
}
assert.ok(nrows >= 15, 'sample has ~15+ fields');

// ---- frame builders ----
function frame(type, fill) {
  const b = new Uint8Array(300);
  b.set([0x55, 0xaa, 0xeb, 0x90, type, 0x01]);
  if (fill) fill(b);
  let s = 0;
  for (let i = 0; i < 299; i++) s = (s + b[i]) & 0xff;
  b[299] = s;
  return b;
}
const hexOf = (b) => Buffer.from(b).toString('hex');
const le = (b, off, v, n) => { for (let i = 0; i < n; i++) b[off + i] = (v >>> (8 * i)) & 0xff; };
const ascii = (b, off, s) => { for (let i = 0; i < s.length; i++) b[off + i] = s.charCodeAt(i); };

// Real JK02_32S device-info example from syssi jk_bms_ble.cpp:2083-2095, passwords zeroed like the ESP does
const DEV32 = Buffer.from(
  '55aaeb9003c94a4b5f5042324131365331355000000031342e584100000031342e323000000054e601009c0000004a4b5f50423241313653' +
  '31355000000031323334000000000000000000000000323331313138000033303932353732313334003030303000496e7075742055736572' +
  '64617461000031323334353700000000000000000000496e7075742055736572646174610000feffffffafe9010200000000901f00000000' +
  'c0d8e7fe1f00000100000000000000000104cf030000000000000000000000000000df07000000000000000000000000000001cf03000000' +
  '00000000000000000000000b00010000000000000000090000000b0000000000000000000000805100000a50010000000000000000000000' +
  '00000000000000fe9fe9fe03000000000000001b', 'hex');
assert.strictEqual(DEV32.length, 300);

function cell32({ volt = 53123, cur = -12345, soc = 87, t1 = 215, cell1 = 3321, chg = 1, dry = 0x02 } = {}) {
  return frame(2, (b) => {
    le(b, 6, cell1, 2);
    le(b, 150, volt, 4);
    le(b, 158, cur >>> 0, 4);
    b[173] = soc;
    le(b, 174, 280000, 4);
    le(b, 182, 17, 4);
    le(b, 162, t1 & 0xffff, 2);
    le(b, 144, (-25) & 0xffff, 2);
    b[198] = chg;
    b[281] = dry;
  });
}
const SETTINGS = frame(1, (b) => {
  le(b, 6, 0x0258, 4);
  le(b, 10, 2900, 4);
  le(b, 18, 3650, 4);
  le(b, 50, 100000, 4);
  le(b, 62, 150000, 4);
});

// ---- decoder unit checks ----
assert.strictEqual(gw.readInt(Uint8Array.from([0xff, 0xff]), 0, 'i16'), -1);
assert.strictEqual(gw.readInt(Uint8Array.from([0xff, 0xff, 0xff, 0xff]), 0, 'u32'), 4294967295);
assert.strictEqual(gw.readInt(Uint8Array.from([0xc7, 0xcf, 0xff, 0xff]), 0, 'i32'), -12345);
assert.strictEqual(gw.readInt(Uint8Array.from([1]), 0, 'u16'), null, 'out of range');
assert.strictEqual(gw.decodeField({ type: 'u32', offset: 150, scale: 0.001, unit: 'V' }, cell32()), '53.123 V');
assert.strictEqual(gw.decodeField({ type: 'i32', offset: 158, scale: 0.001, unit: 'A' }, cell32()), '-12.345 A');
assert.strictEqual(gw.decodeField({ type: 'i16', offset: 162, scale: 0.1, unit: 'C' }, cell32({ t1: -52 })), '-5.2 C');
assert.strictEqual(gw.decodeField({ type: 'u8', offset: 281, bit: 1 }, cell32({ dry: 0x02 })), 'on');
assert.strictEqual(gw.decodeField({ type: 'u8', offset: 281, bit: 1 }, cell32({ dry: 0x05 })), 'off');
assert.strictEqual(gw.decodeField({ type: 'str', offset: 6, len: 16 }, DEV32), 'JK_PB2A16S15P');
assert.strictEqual(gw.decodeField({ type: 'hex', offset: 6, len: 4 }, SETTINGS), '58020000');

// ---- variant selection (syssi cpp:1999-2004: software major >= 11 -> 32S) ----
const frames32 = { 3: DEV32 };
assert.strictEqual(gw.variantOf({ variant: 'auto' }, frames32), '32S'); // sw "14.20"
const dev24 = Buffer.from(DEV32);
ascii(dev24, 30, '10.07\0\0\0');
assert.strictEqual(gw.variantOf({ variant: 'auto' }, { 3: dev24 }), '24S');
assert.strictEqual(gw.variantOf({ variant: 'auto' }, {}), null);
assert.strictEqual(gw.variantOf({ variant: '24S' }, frames32), '24S', 'explicit YAML variant wins');

// ---- model merges per-variant rows by key ----
const model = gw.buildModel(TABLE);
const live = model.find((g) => g.name === 'Live');
const tv = live.rows.find((r) => r.key === 'total_voltage');
assert.ok(tv.defs['24S'] && tv.defs['32S']);
assert.strictEqual(live.rows.filter((r) => r.key === 'total_voltage').length, 1);

// ---- fake DOM for the in-place update test ----
class El {
  constructor(tag) { this.tagName = tag; this.children = []; this._text = ''; this.className = ''; this.title = ''; this.writes = 0; this.parent = null;
    const self = this;
    this.classList = {
      add(c) { const s = new Set(self.className.split(' ').filter(Boolean)); s.add(c); self.className = [...s].join(' '); },
      remove(c) { self.className = self.className.split(' ').filter((x) => x && x !== c).join(' '); },
      contains(c) { return self.className.split(' ').includes(c); },
    };
  }
  appendChild(c) { c.parent = this; this.children.push(c); return c; }
  removeChild(c) { this.children = this.children.filter((x) => x !== c); return c; }
  get firstChild() { return this.children[0] || null; }
  get textContent() { return this._text; }
  set textContent(v) { this._text = String(v); this.writes++; }
}
let created = 0;
const doc = { createElement: (t) => { created++; return new El(t); } };
const timers = [];
const container = new El('div');
const view = gw.createView(doc, container, TABLE, { setTimeout: (fn) => timers.push(fn) });

function payload(links) { return { gateway_id: 'gw', uptime_ms: 1000, links }; }
const L0 = (over = {}) => Object.assign({
  address: 0, mac_suffix: 'AB:CD', configured: true, state: 'connected', rssi: -61, reconnects: 0, variant: 'auto',
  frames: { 1: { age_ms: 3000, hex: hexOf(SETTINGS) }, 2: { age_ms: 400, hex: hexOf(cell32()) }, 3: { age_ms: 9000, hex: hexOf(DEV32) } },
}, over);
const L3 = (over = {}) => Object.assign({
  address: 3, mac_suffix: '12:34', configured: true, state: 'connecting', rssi: null, reconnects: 2, variant: 'auto', frames: {},
}, over);

view.update(payload([L0(), L3()]));
assert.strictEqual(view.stats.builds, 1);
const cells = view.cells();
assert.strictEqual(cells.total_voltage[0].textContent, '53.123 V');
assert.strictEqual(cells.current[0].textContent, '-12.345 A');
assert.strictEqual(cells.state_of_charge[0].textContent, '87 %');
assert.strictEqual(cells.mosfet_temperature[0].textContent, '-2.5 °C');
assert.strictEqual(cells.charging[0].textContent, 'on');
assert.strictEqual(cells.dry_contact_1[0].textContent, 'on');
assert.strictEqual(cells.device_model[0].textContent, 'JK_PB2A16S15P');
assert.strictEqual(cells.software_version[0].textContent, '14.20');
assert.strictEqual(cells.serial_number[0].textContent, '3092572134');
assert.strictEqual(cells.cell_uvp[0].textContent, '2.900 V');
assert.strictEqual(cells.max_charge_current[0].textContent, '100.000 A');
// Column without frames: placeholder, not a crash
assert.strictEqual(cells.cell_uvp[1].textContent, '…');

// Second identical poll: no DOM writes at all, no rebuild, no new elements
const createdBefore = created;
const writesBefore = view.stats.writes;
view.update(payload([L0(), L3()]));
assert.strictEqual(view.stats.builds, 1);
assert.strictEqual(created, createdBefore, 'no elements created on update');
assert.strictEqual(view.stats.writes, writesBefore, 'unchanged values are not rewritten');

// One value changes: exactly that cell is written and highlighted, the highlight is removed by the timer
timers.length = 0;
const vcell = cells.total_voltage[0];
const vwrites = vcell.writes;
const nwrites = cells.current[0].writes;
view.update(payload([L0({ frames: Object.assign({}, L0().frames, { 2: { age_ms: 400, hex: hexOf(cell32({ volt: 53200 })) } }) }), L3()]));
assert.strictEqual(vcell.textContent, '53.200 V');
assert.strictEqual(vcell.writes, vwrites + 1);
assert.ok(vcell.classList.contains('chg'));
assert.strictEqual(cells.current[0].writes, nwrites, 'unchanged neighbour untouched');
assert.strictEqual(timers.length, view.stats.writes - writesBefore);
timers.forEach((fn) => fn());
assert.ok(!vcell.classList.contains('chg'));
assert.strictEqual(view.stats.builds, 1);

// Link state change updates header text and state class in place
view.update(payload([L0({ state: 'disconnected', rssi: null }), L3()]));
const tableEl = container.children[0];
const thead = tableEl.children[0];
const stateRow = thead.children.find((r) => r.className === 'h-state');
assert.strictEqual(stateRow.children[1].textContent, 'disconnected');
assert.ok(stateRow.children[1].classList.contains('st-disconnected'));
assert.ok(!stateRow.children[1].classList.contains('st-connected'));
assert.strictEqual(view.stats.builds, 1);

// 24S column: 24S offsets are used, 32S-only rows stay empty
const cell24 = frame(2, (b) => { le(b, 118, 26500, 4); le(b, 126, 1500, 4); b[141] = 55; });
view.update(payload([L0(), L3({ variant: '24S', state: 'connected', frames: { 2: { age_ms: 100, hex: hexOf(cell24) } } })]));
assert.strictEqual(cells.total_voltage[1].textContent, '26.500 V');
assert.strictEqual(cells.current[1].textContent, '1.500 A');
assert.strictEqual(cells.state_of_charge[1].textContent, '55 %');
assert.strictEqual(cells.mosfet_temperature[1].textContent, '');

// A different set of links rebuilds once
view.update(payload([L0()]));
assert.strictEqual(view.stats.builds, 2);

// Age formatting
assert.strictEqual(gw.fmtAge(400), '0.4s');
assert.strictEqual(gw.fmtAge(65000), '65s');
assert.strictEqual(gw.fmtAge(600000), '10m');

console.log(`page tests passed (${nrows} sample rows)`);

// Parity with the bridge decoder: readInt must give the same raw integer as
// jkbms2mqtt.protocol.jk_ble._raw for every numeric field of the syssi fixture frames
// (decoder_parity.json is generated from tests/fixtures/ble/syssi_frames.json).
{
  const parity = JSON.parse(fs.readFileSync(path.join(__dirname, 'decoder_parity.json'), 'utf8'));
  let checked = 0;
  for (const p of parity) {
    const got = gw.readInt(gw.hexToBytes(p.hex), p.offset, p.type);
    assert.strictEqual(got, p.raw, `readInt ${p.type}@${p.offset}`);
    checked++;
  }
  // The generated table must use the contract's variant and type vocabulary.
  const real = loadTable(path.join(WEB, 'field_table.js'));
  for (const g of real.groups) for (const r of g.rows) {
    assert.ok(['24S', '32S', 'both'].includes(r.variant), `variant ${r.key}=${r.variant}`);
    assert.ok(['u8', 'i8', 'u16', 'i16', 'u32', 'i32', 'str', 'hex'].includes(r.type), `type ${r.key}=${r.type}`);
    assert.ok([1, 2, 3].includes(r.frame), `frame ${r.key}`);
  }
  console.log(`decoder parity: ${checked} fields match the bridge decoder`);
}
