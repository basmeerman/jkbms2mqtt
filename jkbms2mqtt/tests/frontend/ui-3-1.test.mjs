// 3.1 user changes to the Battery Bank dashboard (ha-dashboards/design/PLAN.md §9):
// bank header tiles + pack links, footer, pack-row cell tiles, blue/red cell
// borders, pack-card probes, section headings, legend applicability per tab,
// one settings section with a section-wide write note.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { afterEach, test } from "node:test";
import { NOW, S, cleanup, fakeHass, mod, mount, packConfig, packStates, text } from "./helpers.mjs";
import { parseYaml } from "./yaml-lite.mjs";

afterEach(cleanup);

const bank = await mod("bank.js");
const legend = await mod("legend.js");
const tokens = await mod("tokens.js");

const squash = (n) => n.textContent.replace(/\s+/g, " ").trim();
const BANK = {
  soc: "sensor.jkbms2mqtt_bank_state_of_charge",
  current: "sensor.jkbms2mqtt_bank_current",
  voltage: "sensor.jkbms2mqtt_bank_voltage",
  soc_spread: "sensor.jkbms2mqtt_bank_soc_spread",
  nominal_energy: "sensor.jkbms2mqtt_bank_nominal_energy",
  packs_current: "sensor.jkbms2mqtt_bank_packs_current",
  alarm_packs: "sensor.jkbms2mqtt_bank_alarm_packs",
  direction: "sensor.jkbms2mqtt_bank_direction",
};
const V = (v) => S(v, { unit_of_measurement: "V" });

/** Three packs with distinct extremes: lowest in BMS 2 cell 7, highest in BMS 3 cell 12, delta largest in BMS 0. */
function threePacks() {
  const packs = [packConfig(0), packConfig(2), packConfig(3)];
  const [a, b, c] = packs.map((p) => p.entities);
  const st = {
    [BANK.soc]: S("78.5", { unit_of_measurement: "%" }),
    [BANK.voltage]: S("53.28", { unit_of_measurement: "V", source: "median_of_packs" }),
    [BANK.soc_spread]: S("3"),
    ...packStates(packs[0], { [a.cell_min]: V("3.301"), [a.cell_max]: V("3.340"), [a.cell_min_no]: S("4"), [a.cell_max_no]: S("9"), [a.cell_delta]: V("0.039") }),
    ...packStates(packs[1], { [b.cell_min]: V("3.290"), [b.cell_max]: V("3.320"), [b.cell_min_no]: S("7"), [b.cell_max_no]: S("2"), [b.cell_delta]: V("0.030") }),
    ...packStates(packs[2], { [c.cell_min]: V("3.310"), [c.cell_max]: V("3.350"), [c.cell_min_no]: S("1"), [c.cell_max_no]: S("12"), [c.cell_delta]: V("0.040") }),
  };
  return { packs, st };
}

test("Bank header: nine tiles in the requested order", () => {
  const { packs, st } = threePacks();
  const el = mount("bbc-bank-card", { bank: BANK, packs }, fakeHass(st));
  const keys = [...el.shadowRoot.querySelectorAll(".bankhead .tile")].map((t) => t.getAttribute("data-key"));
  assert.deepEqual(keys, ["soc", "voltage", "current", "nominal_energy", "packs_current", "alarm_packs", "cell_min", "cell_max", "max_cell_delta"]);
  const labels = [...el.shadowRoot.querySelectorAll(".bankhead .tile .lbl")].map((l) => l.textContent);
  assert.deepEqual(labels, ["State of charge", "Bank voltage", "Bank current", "Nominal bank capacity", "Packs reporting", "BMS alarms", "Lowest cell voltage", "Highest cell voltage", "Largest cell delta"]);
  assert.equal(squash(el.shadowRoot.querySelector('.bankhead [data-key="voltage"]')), "Bank voltage53.28 VMedian of pack voltages");
});

test("Bank header: lowest / highest / delta name the pack (linked to its tab) and the cell", () => {
  const { packs, st } = threePacks();
  const el = mount("bbc-bank-card", { bank: BANK, packs }, fakeHass(st));
  const tile = (k) => el.shadowRoot.querySelector(`.bankhead [data-key="${k}"]`);
  assert.equal(squash(tile("cell_min")), "Lowest cell voltage3.290 VBMS 2 · cell 7");
  assert.equal(squash(tile("cell_max")), "Highest cell voltage3.350 VBMS 3 · cell 12");
  assert.equal(squash(tile("max_cell_delta")), "Largest cell delta40 mVBMS 3");
  const link = (k) => tile(k).querySelector("a.nav.packlink");
  assert.equal(link("cell_min").getAttribute("href"), packs[1].route);
  assert.equal(link("cell_max").getAttribute("href"), packs[2].route);
  assert.equal(link("max_cell_delta").getAttribute("href"), packs[2].route);
  assert.equal(link("cell_min").getAttribute("aria-label"), "Open BMS 2");
  // The header links are not nested in any other link or button.
  for (const a of el.shadowRoot.querySelectorAll(".bankhead a")) {
    assert.equal(a.parentElement.closest("a, button"), null);
  }
  // A click on the pack name navigates to that pack's tab (same mechanism as the rows).
  let fired = 0;
  const onLoc = () => {
    fired += 1;
  };
  window.addEventListener("location-changed", onLoc);
  link("cell_max").dispatchEvent(new MouseEvent("click", { bubbles: true, composed: true, cancelable: true, button: 0 }));
  window.removeEventListener("location-changed", onLoc);
  assert.equal(fired, 1);
  assert.equal(window.location.pathname, packs[2].route);
});

test("Bank header: an expected pack that is not current → labelled subtotal, never a complete value", () => {
  const { packs, st } = threePacks();
  // BMS 3 (holder of the highest cell and the largest delta) is no longer current.
  // The backend takes a pack that is not current `unavailable`; its last values stay as attributes-free states.
  for (const k of ["soc", "voltage", "current"]) st[packs[2].entities[k]] = S("unavailable");
  const el = mount("bbc-bank-card", { bank: BANK, packs }, fakeHass(st));
  const tile = (k) => squash(el.shadowRoot.querySelector(`.bankhead [data-key="${k}"]`));
  assert.equal(tile("cell_min"), "Lowest cell voltage—IncompleteSubtotal · 2/3 packs: 3.290 V · BMS 2 · cell 7");
  assert.equal(tile("cell_max"), "Highest cell voltage—IncompleteSubtotal · 2/3 packs: 3.340 V · BMS 0 · cell 9");
  assert.equal(tile("max_cell_delta"), "Largest cell delta—IncompleteSubtotal · 2/3 packs: 39 mV · BMS 0");
  for (const k of ["cell_min", "cell_max", "max_cell_delta"]) {
    const v = el.shadowRoot.querySelector(`.bankhead [data-key="${k}"] .v`);
    assert.ok(v.classList.contains("missing"), `${k}: the main value is not a total`);
  }
  // A non-expected pack never counts and never blocks completeness.
  const notExpected = packs.map((p, i) => (i === 2 ? { ...p, expected: false } : p));
  const el2 = mount("bbc-bank-card", { bank: BANK, packs: notExpected }, fakeHass(st));
  assert.equal(squash(el2.shadowRoot.querySelector('.bankhead [data-key="cell_max"]')), "Highest cell voltage3.340 VBMS 0 · cell 9");
});

test("Bank header: unknown extremes show — (no packs current, no packs at all, missing cell number)", () => {
  const { packs, st } = threePacks();
  for (const p of packs) {
    st[p.entities.cell_min] = S("unknown");
    st[p.entities.cell_max] = S("unavailable");
    st[p.entities.cell_delta] = S("unknown");
  }
  const el = mount("bbc-bank-card", { bank: BANK, packs }, fakeHass(st));
  const tile = (k) => squash(el.shadowRoot.querySelector(`.bankhead [data-key="${k}"]`));
  assert.equal(tile("cell_min"), "Lowest cell voltage—Not received");
  assert.equal(tile("cell_max"), "Highest cell voltage—Not received");
  assert.equal(tile("max_cell_delta"), "Largest cell delta—Not received");
  const empty = mount("bbc-bank-card", { bank: BANK, packs: [] }, fakeHass({}));
  assert.equal(squash(empty.shadowRoot.querySelector('[data-key="cell_min"]')), "Lowest cell voltage—No packs");
  // Value known, cell number not: the pack is still named, no "cell" text.
  const x = threePacks();
  delete x.st[x.packs[1].entities.cell_min_no];
  const el3 = mount("bbc-bank-card", { bank: BANK, packs: x.packs }, fakeHass(x.st));
  assert.equal(squash(el3.shadowRoot.querySelector('.bankhead [data-key="cell_min"]')), "Lowest cell voltage3.290 VBMS 2");
  // mV-unit cell statistics are converted to V.
  const y = threePacks();
  y.st[y.packs[0].entities.cell_min] = S("3280", { unit_of_measurement: "mV" });
  const mv = bank.bankCellExtreme(fakeHass(y.st), y.packs, "min");
  assert.equal(mv.value, 3.28);
  assert.equal(mv.pack.pack_id, y.packs[0].pack_id);
  assert.equal(mv.complete, true);
});

test("Bank footer: only SoC range and Latest data", () => {
  const { packs, st } = threePacks();
  const el = mount("bbc-bank-card", { bank: { ...BANK, max_cell_delta: "sensor.x", max_temperature: "sensor.y" }, packs }, fakeHass({
    ...st,
    "sensor.x": S("28", { unit_of_measurement: "mV", pack_name: "BMS 2" }),
    "sensor.y": S("25.9", { unit_of_measurement: "°C", pack_name: "BMS 5" }),
  }));
  const ctx = squash(el.shadowRoot.querySelector(".context"));
  assert.equal(ctx, "SoC range: 3 pp · Latest data 2s ago");
  assert.doesNotMatch(ctx, /delta|temperature|voltage/i);
});

test("Bank pack rows: Lowest / Highest cell tiles with 'cell n', same tile order in every row", () => {
  const { packs, st } = threePacks();
  const el = mount("bbc-bank-card", { bank: BANK, packs }, fakeHass(st));
  const rows = el.shadowRoot.querySelectorAll("article.row");
  assert.equal(rows.length, 3);
  for (const row of rows) {
    const keys = [...row.querySelectorAll(".rowtiles > .tile")].map((t) => t.getAttribute("data-key"));
    assert.deepEqual(keys, ["voltage", "current", "cell_delta", "temperature", "cell_min", "cell_max"]);
  }
  assert.equal(squash(rows[1].querySelector('[data-key="cell_min"]')), "Lowest cell3.290 Vcell 7");
  assert.equal(squash(rows[2].querySelector('[data-key="cell_max"]')), "Highest cell3.350 Vcell 12");
  // Rows stay a single link each (no nested links from the new tiles).
  for (const a of el.shadowRoot.querySelectorAll(".rows a.nav")) assert.equal(a.querySelectorAll("a, button").length, 0);
  // Missing value → "—" with reason, never a cell number.
  st[packs[0].entities.cell_max] = S("unknown");
  const el2 = mount("bbc-bank-card", { bank: BANK, packs }, fakeHass(st));
  assert.equal(squash(el2.shadowRoot.querySelector('article.row [data-key="cell_max"]')), "Highest cell—Unknown");
  // CSS: six equal columns wide, folding to 3 and 2 columns (no overflow at 360 px).
  const css = el.constructor.styles;
  assert.match(css, /\.rowtiles \{ grid-template-columns: repeat\(6, minmax\(0, 1fr\)\); \}/);
  assert.match(css, /@container row \(max-width: 820px\)[^}]*\{[^}]*\}[^}]*repeat\(3, minmax\(0, 1fr\)\)/);
  assert.match(css, /@container row \(max-width: 420px\) \{\s*\.rowtiles \{ grid-template-columns: repeat\(2, minmax\(0, 1fr\)\); \}/);
});

test("Bank row re-renders when a pack's cell statistics change", () => {
  const { packs, st } = threePacks();
  let hass = fakeHass(st);
  const el = mount("bbc-bank-card", { bank: BANK, packs }, hass);
  const n = el.renderCount;
  hass = hass.set({ [packs[0].entities.cell_min_no]: S("5") });
  el.hass = hass;
  assert.equal(el.renderCount, n + 1);
});

test("Cell grid on the pack card: blue lowest, red highest, no MIN/MAX text; all-equal plain", () => {
  const pack = packConfig(1);
  const el = mount("bbc-pack-card", { pack, navigate: false }, fakeHass(packStates(pack)));
  const grid = el.shadowRoot.querySelector(".cells");
  assert.doesNotMatch(grid.textContent, /MIN|MAX/);
  assert.ok(grid.querySelector(".cell.min") && grid.querySelector(".cell.max"));
  assert.match(el.constructor.styles, /\.cell\.min \{ border: 2px solid var\(--bbc-blue\); \}/);
  assert.match(el.constructor.styles, /\.cell\.max \{ border: 2px solid var\(--bbc-red\); \}/);
  // The alarm badge keeps its own labelled style (error border, text label), distinct from a cell border.
  assert.match(tokens.BASE_CSS, /\.badge\.alarm \{ color: var\(--bbc-red\); border-color: var\(--bbc-error\); font-weight: 600; \}/);
  const flat = {};
  for (const id of pack.entities.cells) flat[id] = V("3.330");
  const el2 = mount("bbc-pack-card", { pack, navigate: false }, fakeHass(packStates(pack, flat)));
  assert.equal(el2.shadowRoot.querySelectorAll(".cell.min, .cell.max, .cell[aria-label]").length, 0);
  assert.doesNotMatch(text(el2), /MIN|MAX/);
});

test("Pack card: temperatures are probes 1–2 and MOSFET only", () => {
  const pack = packConfig(1, { probes: 5 });
  const el = mount("bbc-pack-card", { pack, navigate: false }, fakeHass(packStates(pack)));
  const keys = [...el.shadowRoot.querySelectorAll(".temps [data-key]")].map((t) => t.getAttribute("data-key"));
  assert.deepEqual(keys, ["probe_1", "probe_2", "mos_temp"]);
  assert.doesNotMatch(text(el), /Temperature [345]/);
  // Overview uses the same renderer.
  const ov = mount("bbc-overview-card", { packs: [pack] }, fakeHass(packStates(pack)));
  assert.doesNotMatch(text(ov), /Temperature [345]/);
});

test("Section headings: one style on every tab; pack-tab capacity section titled 'Capacity'", () => {
  const pack = { ...packConfig(1), entities: { ...packConfig(1).entities, capacity_estimate: "sensor.c" } };
  const hass = fakeHass(packStates(pack));
  const cap = mount("bbc-capacity-card", { pack, detail: true, navigate: false, statistics: false }, hass);
  assert.equal(cap.shadowRoot.querySelector(".sect-h").textContent, "Capacity");
  const capPage = mount("bbc-capacity-card", { pack, statistics: false }, hass);
  assert.equal(capPage.shadowRoot.querySelector(".sect-h").textContent, "BMS 1");
  const hist = mount("bbc-history-card", { title: "History", groups: [{ title: "Current", entities: ["sensor.a"] }] }, hass);
  assert.equal(hist.shadowRoot.querySelector(".sect-h").textContent, "History");
  const bankEl = mount("bbc-bank-card", { bank: BANK, packs: [pack] }, hass);
  const card = mount("bbc-pack-card", { pack, navigate: false }, hass);
  const leg = mount("bbc-legend-card", { variant: "pack" }, hass);
  const capBank = mount("bbc-capacity-card", { mode: "bank", bank: {}, statistics: false }, hass);
  for (const el of [cap, capPage, hist, bankEl, card, leg, capBank]) {
    const h = el.shadowRoot.querySelectorAll(".sect-h");
    assert.equal(h.length, 1, el.tagName);
    // No component CSS overrides the shared section size.
    assert.doesNotMatch(el.constructor.styles, /\.(capbank|bankhead|hist|pcard) h[23] \{ font-size/);
  }
  for (const el of [card]) {
    assert.deepEqual([...el.shadowRoot.querySelectorAll("h4")].map((h) => h.className), ["sub-h", "sub-h"]);
  }
  assert.match(tokens.BASE_CSS, /\.sect-h \{ font-size: var\(--bbc-h-section\);/);
  assert.match(tokens.BASE_CSS, /\.sub-h \{ font-size: var\(--bbc-h-sub\);/);
  assert.match(tokens.TOKENS_CSS, /--bbc-h-section: var\(--ha-card-header-font-size, 24px\);/);
});

// ---- Settings section: one card, one write note, no per-row passive reason ----------------

const MODE = "sensor.jkbms2mqtt_mode";
const BASIC = "binary_sensor.jkbms2mqtt_basic_writes";
const SAFETY = "binary_sensor.jkbms2mqtt_safety_writes";
const NOTE = { type: "custom:bbc-note-row", kind: "writes", mode_entity: MODE, basic_writes_entity: BASIC, safety_writes_entity: SAFETY };

test("Settings write note: computed once from mode / tiers", () => {
  const cases = [
    [{ [MODE]: S("passive_listening") }, "Passive listening — all settings are read-only"],
    [{ [MODE]: S("unknown") }, "Write permission unknown — settings are read-only"],
    [{ [MODE]: S("something") }, "Write permission unknown — settings are read-only"],
    [{ [MODE]: S("active_polling"), [BASIC]: S("on") }, "Write permission unknown — settings are read-only"],
    [{ [MODE]: S("active_polling"), [BASIC]: S("off"), [SAFETY]: S("off") }, "Basic and safety writes off — all settings are read-only"],
    [{ [MODE]: S("active_polling"), [BASIC]: S("off"), [SAFETY]: S("on") }, "Basic writes off — basic settings are read-only"],
    [{ [MODE]: S("active_polling"), [BASIC]: S("on"), [SAFETY]: S("off") }, "Safety writes off — safety thresholds are read-only"],
  ];
  for (const [st, want] of cases) {
    const el = mount("bbc-note-row", NOTE, fakeHass(st));
    assert.equal(text(el), want);
    assert.equal(el.style.display, "");
    cleanup();
  }
  // Every tier writable → the note is hidden.
  let hass = fakeHass({ [MODE]: S("active_polling"), [BASIC]: S("on"), [SAFETY]: S("on") });
  const el = mount("bbc-note-row", NOTE, hass);
  assert.equal(text(el), "");
  assert.equal(el.style.display, "none");
  // It follows the mode sensor.
  hass = hass.set({ [MODE]: S("passive_listening") });
  el.hass = hass;
  assert.equal(text(el), "Passive listening — all settings are read-only");
  assert.equal(el.getCardSize(), 1);
});

test("Note row text kind: fixed text, optionally only in one mode; text required", () => {
  const cfg = { type: "custom:bbc-note-row", text: "in passive listening: Model.", lead: "Not received from this source", when_mode: "passive_listening" };
  const on = mount("bbc-note-row", cfg, fakeHass({ [MODE]: S("passive_listening") }));
  assert.equal(text(on), "Not received from this source in passive listening: Model.");
  const off = mount("bbc-note-row", cfg, fakeHass({ [MODE]: S("active_polling") }));
  assert.equal(text(off), "");
  const always = mount("bbc-note-row", { text: "Heating · Not verified" }, fakeHass({}));
  assert.equal(text(always), "Heating · Not verified");
  assert.throws(() => document.createElement("bbc-note-row").setConfig({ kind: "text" }));
});

test("Setting rows: no per-row passive subtext; differing reasons stay per row", () => {
  const ROW = {
    type: "custom:bbc-setting-row", source_key: "ovp", label: "Cell OVP", bms_label: "OVP", tier: "safety",
    readonly_entity: "number.bms_1_ovp_ro", control_entity: "number.bms_1_ovp", mode_entity: MODE,
    basic_writes_entity: BASIC, safety_writes_entity: SAFETY, pack_entity: "sensor.bms_1_total_voltage",
  };
  const base = {
    [MODE]: S("passive_listening"), [BASIC]: S("on"), [SAFETY]: S("on"),
    "number.bms_1_ovp_ro": V("3.650"), "number.bms_1_ovp": V("3.650"), "sensor.bms_1_total_voltage": V("53.2"),
  };
  const passive = mount("bbc-setting-row", ROW, fakeHass(base));
  assert.equal(passive.shadowRoot.querySelector("[data-reason]"), null);
  assert.doesNotMatch(text(passive), /Passive listening|read-only/);
  // Not verified differs from the section reason → shown on its row.
  const unverified = mount("bbc-setting-row", { ...ROW, verified: false, note: "Not verified" }, fakeHass(base));
  assert.equal(unverified.shadowRoot.querySelector("[data-reason]").textContent, "Not verified");
  // Active, tiers on, control unknown → "Current value not received" on the row.
  const active = { ...base, [MODE]: S("active_polling"), "number.bms_1_ovp": S("unknown") };
  const unknown = mount("bbc-setting-row", ROW, fakeHass(active));
  assert.equal(unknown.shadowRoot.querySelector("[data-reason]").textContent, "Current value not received");
  // Editable rows in active mode are unchanged.
  const editable = mount("bbc-setting-row", ROW, fakeHass({ ...active, "number.bms_1_ovp": V("3.650") }));
  assert.ok(editable.shadowRoot.querySelector("[data-editor]"));
  // A standalone row may opt back into the per-row section reason.
  const standalone = mount("bbc-setting-row", { ...ROW, section_note: false }, fakeHass(base));
  assert.equal(standalone.shadowRoot.querySelector("[data-reason]").textContent, "Passive listening — read-only");
});

// ---- Legend applicability: render the generated views ------------------------------------

const DASH_FILE = new URL("../../../ha-dashboards/out/battery_bank_compact.yaml", import.meta.url);
const generated = parseYaml(readFileSync(DASH_FILE, "utf8"));

test("generated dashboard: title 'Battery Bank', stable url, one settings card with section rows", () => {
  assert.equal(generated.title, "Battery Bank");
  const packView = generated.views[3];
  assert.equal(packView.path, "pack-p001");
  const cards = packView.cards[0].cards;
  const entities = cards.filter((c) => c.type === "entities");
  assert.equal(entities.length, 1);
  assert.equal(entities[0].title, "BMS settings and details");
  assert.equal(entities[0].entities[0].type, "custom:bbc-note-row");
  assert.ok(entities[0].entities.filter((r) => r.type === "section").length >= 9);
  assert.equal(cards.filter((c) => c.type === "markdown" || c.type === "conditional").length, 0);
  const pack = generated.views[0].cards[0].cards[0].packs[0];
  assert.equal(pack.entities.cell_min, "sensor.bms_1_minimum_cell_voltage");
  assert.equal(pack.entities.cell_max_no, "sensor.bms_1_highest_cell_number");
  for (const g of cards.find((c) => c.type === "custom:bbc-history-card").groups) assert.ok(g.entities.length <= 8);
});

/** Every bbc element config inside a generated view (cards and entities-card rows). */
function bbcConfigs(view) {
  const out = [];
  const visit = (c) => {
    if (!c || typeof c !== "object") return;
    if (typeof c.type === "string" && c.type.startsWith("custom:bbc-") && c.type !== "custom:bbc-legend-card") out.push(c);
    for (const k of ["cards", "entities"]) if (Array.isArray(c[k])) c[k].forEach(visit);
    if (c.card) visit(c.card);
  };
  view.cards.forEach(visit);
  return out;
}

function packsOf(view) {
  const ps = [];
  for (const c of bbcConfigs(view)) {
    if (c.pack) ps.push(c.pack);
    if (Array.isArray(c.packs)) ps.push(...c.packs);
  }
  return ps;
}

function run(end, accepted) {
  return { start_utc: end, end_utc: end, soc_start: 97, soc_end: 14, net_kwh: 12.9, est_full_kwh: accepted ? 15.8 : null, accepted, reason: accepted ? null : "recharge_exceeded", temp_min_c: 11, temp_max_c: 14, current_mean_a: -32, coverage: 1, profile: "p", segment: 1 };
}

/** Scenario states covering every visual state a tab can take. */
function scenarios(view) {
  const ps = packsOf(view);
  const bankIds = {};
  for (const c of bbcConfigs(view)) if (c.bank) Object.assign(bankIds, c.bank);
  const byId = new Map(ps.map((p) => [p.pack_id, p]));
  const uniq = [...byId.values()];
  const capacity = (p) => ({
    [p.entities.capacity_estimate]: S("15.8", { status: "Estimated", accepted_runs: 3, max_runs: 3, nominal_kwh: 16.077, runs: [run("2026-11-25T06:00:00Z", true), run("2026-11-28T06:00:00Z", false)] }),
  });
  const healthy = {
    [MODE]: S("passive_listening"), [BASIC]: S("on"), [SAFETY]: S("on"),
    [bankIds.soc]: S("78"), [bankIds.current]: S("-60"), [bankIds.voltage]: S("53.2", { source: "median_of_packs" }),
    [bankIds.nominal_energy]: S("96"), [bankIds.packs_current]: S("6", { expected: 6 }), [bankIds.alarm_packs]: S("0"),
    [bankIds.direction]: S("discharging"), [bankIds.capacity_estimate]: S("95", { status: "Estimated", nominal_kwh: 96 }),
  };
  for (const p of uniq) Object.assign(healthy, packStates(p, { [p.entities.alarm_bits]: S("0"), [p.entities.balance_current]: S("0.12") }), capacity(p));
  const eventful = { ...healthy, [bankIds.current]: S("40"), [bankIds.direction]: S("charging"), [bankIds.alarm_packs]: S("2"), [bankIds.capacity_estimate]: S("unknown") };
  uniq.forEach((p, i) => {
    const e = p.entities;
    Object.assign(eventful, {
      [e.current]: S(i === 0 ? "12.5" : "0.1"),
      [e.alarm_bits]: S("4"),
      [e.charge]: S(i === 0 ? "off" : "unknown"),
      [e.soc]: S(i === 0 ? "unknown" : "80"),
      [e.capacity_estimate]: S("unknown"),
    });
  });
  // A pack that is not current: its badges turn grey "stale".
  const stale = { ...healthy, [uniq[uniq.length - 1].entities.voltage]: S("unavailable") };
  return [healthy, eventful, stale];
}

/** Legend item ids whose colour selectors occur in the rendered cards. */
function usedColorItems(elements) {
  const used = new Set();
  const unexplained = [];
  const accents = new Set(["amber", "blue", "green", "orange", "purple", "cyan", "red"]);
  for (const el of elements) {
    for (const node of el.shadowRoot.querySelectorAll("*")) {
      if (node.tagName === "STYLE") continue;
      for (const [id, , , , selectors] of legend.COLOR_ITEMS) {
        for (const sel of selectors) {
          // An accent on a missing value is rendered grey (.v.missing wins).
          const greyed = !sel.includes("missing") && node.classList.contains("missing");
          if (!greyed && node.matches(sel)) used.add(id);
        }
      }
      // Any accent class not covered by an item is a colour the legend cannot explain.
      for (const cls of node.classList) {
        if (accents.has(cls) && !node.classList.contains("missing") && !legend.COLOR_SELECTORS.includes(`.${cls}`)) unexplained.push(cls);
      }
    }
  }
  return { used, unexplained };
}

for (const [index, variant] of [[0, "bank"], [1, "overview"], [2, "capacity"], [3, "pack"]]) {
  test(`legend applicability (${variant} tab): legend items == colours the tab's cards use`, async () => {
    const view = generated.views[index];
    const cards = view.cards[0].cards;
    const legendCfg = cards[cards.length - 1];
    assert.equal(legendCfg.type, "custom:bbc-legend-card");
    assert.equal(legendCfg.variant, variant);
    const used = new Set();
    for (const st of scenarios(view)) {
      const hass = fakeHass(st);
      const els = bbcConfigs(view).map((cfg) => mount(cfg.type.slice("custom:".length), cfg.type === "custom:bbc-capacity-card" ? { ...cfg, statistics: false } : cfg, hass));
      const r = usedColorItems(els);
      assert.deepEqual(r.unexplained, [], `${variant}: colour classes without a legend item`);
      for (const id of r.used) used.add(id);
      cleanup();
    }
    const shown = new Set(legend.VARIANT_COLORS[variant]);
    assert.deepEqual([...used].sort(), [...shown].sort(), `${variant}: legend items vs colours used`);
    // And the rendered legend card shows exactly those items.
    const el = mount("bbc-legend-card", legendCfg, fakeHass({}));
    const labels = [...el.shadowRoot.querySelectorAll(".colors .term")].map((t) => t.textContent);
    assert.deepEqual(labels, legend.COLOR_ITEMS.filter(([id]) => shown.has(id)).map(([, l]) => l));
  });
}
