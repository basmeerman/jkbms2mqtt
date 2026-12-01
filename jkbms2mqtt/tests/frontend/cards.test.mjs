import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { S, cleanup, fakeHass, mod, mount, packConfig, packStates, text } from "./helpers.mjs";

afterEach(cleanup);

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

function bankStates() {
  return {
    [BANK.soc]: S("78.5", { unit_of_measurement: "%" }),
    [BANK.current]: S("-63.9", { unit_of_measurement: "A" }),
    [BANK.voltage]: S("53.28", { unit_of_measurement: "V", source: "median_of_packs" }),
    [BANK.soc_spread]: S("3", { unit_of_measurement: "pp" }),
    [BANK.nominal_energy]: S("96.46", { unit_of_measurement: "kWh" }),
    [BANK.packs_current]: S("6", { expected: 6 }),
    [BANK.alarm_packs]: S("0"),
    [BANK.direction]: S("discharging"),
  };
}

function allUnknown(pack) {
  const out = {};
  for (const k of Object.keys(packStates(pack))) out[k] = S("unknown");
  return out;
}

const packs = [packConfig(0), packConfig(2), packConfig(3)];
const allStates = () => Object.assign(bankStates(), ...packs.map((p) => packStates(p)));

test("DATA-01 / UI-02: unknown pack shows no 0, OFF or reassuring alarm text", () => {
  const pack = packConfig(4);
  for (const states of [allUnknown(pack), {}]) {
    const el = mount("bbc-pack-card", { pack, navigate: false }, fakeHass(states));
    const t = text(el);
    assert.doesNotMatch(t, /\bOFF\b/, "unknown binary must not read OFF");
    assert.match(t, /Charge UNKNOWN/);
    assert.match(t, /Discharge UNKNOWN/);
    assert.match(t, /Balance UNKNOWN/);
    assert.doesNotMatch(t, /No BMS alarms/);
    assert.match(t, /Alarm status UNKNOWN/);
    assert.doesNotMatch(t, /Reporting/);
    for (const v of el.shadowRoot.querySelectorAll(".v")) {
      assert.doesNotMatch(v.textContent, /^-?0([.,]0+)?$/, `value rendered as zero: ${v.outerHTML}`);
    }
    assert.ok(el.shadowRoot.querySelector(".batt.missing"), "SoC missing → no fill");
    assert.equal(el.shadowRoot.querySelector(".batt .fill"), null);
    cleanup();
  }
});

test("UI-02: Balance uses the balance *switch*, not the balancing state", () => {
  const pack = packConfig(0);
  const e = pack.entities;
  const el = mount("bbc-pack-card", { pack }, fakeHass(packStates(pack, { [e.balance]: S("unknown"), [e.balancing]: S("on") })));
  assert.match(text(el), /Balance UNKNOWN/);
  assert.match(text(el), /Balance switch not received/);
});

test("DATA-01: bank with unknown alarm count is never 'No BMS alarms'", () => {
  const st = allStates();
  st[BANK.alarm_packs] = S("unknown");
  st[BANK.soc] = S("unknown", { subtotal: 77.9, subtotal_packs: "5/6" });
  const el = mount("bbc-bank-card", { bank: BANK, packs }, fakeHass(st));
  const head = el.shadowRoot.querySelector(".bankhead").textContent;
  assert.doesNotMatch(head, /No BMS alarms/);
  assert.match(head, /UNKNOWN/);
  assert.match(head, /Subtotal · 5\/6 packs: 77\.9 %/);
});

test("bank header shows totals, direction and context line", () => {
  const el = mount("bbc-bank-card", { bank: BANK, packs }, fakeHass(allStates()));
  const t = text(el);
  assert.match(t, /State of charge\s*78\.5 %/);
  assert.match(t, /Bank voltage\s*53\.28 V\s*Median of pack voltages/);
  assert.match(t, /Bank current\s*-63\.9 A\s*Discharging/);
  assert.match(t, /Nominal bank capacity\s*96\.46 kWh/);
  assert.match(t, /6 \/ 6 current/);
  assert.match(t, /No BMS alarms/);
  assert.match(t, /Largest cell delta\s*4 mV\s*BMS 0/);
  const ctx = el.shadowRoot.querySelector(".context").textContent.replace(/\s+/g, " ").trim();
  assert.match(ctx, /^SoC range: 3 pp · Latest data 2s ago$/);
  assert.equal(el.shadowRoot.querySelectorAll("article.row").length, 3);
});

test("bank: mixed directions are named", () => {
  const st = allStates();
  st[BANK.direction] = S("mixed");
  const el = mount("bbc-bank-card", { bank: BANK, packs }, fakeHass(st));
  assert.match(text(el), /Mixed current directions/);
});

test("zero packs: Bank and Overview show an understandable empty state", () => {
  const b = mount("bbc-bank-card", { bank: BANK, packs: [] }, fakeHass(bankStates()));
  assert.match(text(b), /No packs discovered yet/);
  const o = mount("bbc-overview-card", { packs: [] }, fakeHass({}));
  assert.match(text(o), /No packs discovered yet/);
});

test("NAV-03: bank row, overview card and capacity card link to the identical route; none on detail", () => {
  const hass = fakeHass(allStates());
  const bank = mount("bbc-bank-card", { bank: BANK, packs }, hass);
  const ov = mount("bbc-overview-card", { packs }, hass);
  const cap = mount("bbc-capacity-card", { pack: packs[1] }, hass);
  const detail = mount("bbc-pack-card", { pack: packs[1], navigate: false }, hass);

  const hrefs = (el, sel = "a.nav") => [...el.shadowRoot.querySelectorAll(sel)].map((a) => a.getAttribute("href"));
  const expected = packs.map((p) => p.route);
  assert.deepEqual(hrefs(bank, ".rows a.nav"), expected);
  // Header pack links (lowest/highest cell, largest delta) use the same routes.
  for (const h of hrefs(bank, ".bankhead a.nav")) assert.ok(expected.includes(h));
  assert.deepEqual(hrefs(ov), expected);
  assert.deepEqual(hrefs(cap), [packs[1].route]);
  assert.deepEqual(hrefs(detail), [], "no navigation on the pack's own detail page");
  // One primary action per pack: no nested links or buttons inside the link.
  for (const a of ov.shadowRoot.querySelectorAll("a.nav")) {
    assert.equal(a.querySelectorAll("a, button").length, 0);
  }
});

test("NAV-03: a plain click pushes the route and fires location-changed", () => {
  const hass = fakeHass(allStates());
  const ov = mount("bbc-overview-card", { packs }, hass);
  let fired = 0;
  const onLoc = () => {
    fired += 1;
  };
  window.addEventListener("location-changed", onLoc);
  const a = ov.shadowRoot.querySelectorAll("a.nav")[1];
  const ev = new MouseEvent("click", { bubbles: true, composed: true, cancelable: true, button: 0 });
  a.querySelector(".name").dispatchEvent(ev);
  window.removeEventListener("location-changed", onLoc);
  assert.equal(fired, 1);
  assert.equal(window.location.pathname, packs[1].route);
  assert.equal(ev.defaultPrevented, true);

  // Modifier click is left to the browser (open in new tab).
  const ev2 = new MouseEvent("click", { bubbles: true, composed: true, cancelable: true, button: 0, ctrlKey: true });
  a.dispatchEvent(ev2);
  assert.equal(ev2.defaultPrevented, false);
});

test("detail page: tiles open HA More info instead of navigating", () => {
  const pack = packConfig(0);
  const el = mount("bbc-pack-card", { pack, navigate: false }, fakeHass(packStates(pack)));
  let got = null;
  el.addEventListener("hass-more-info", (ev) => {
    got = ev.detail.entityId;
  });
  el.shadowRoot.querySelector('[data-key="voltage"]').click();
  assert.equal(got, pack.entities.voltage);
});

test("UI-01: no W, kW or Power text on any card", () => {
  const hass = fakeHass(allStates());
  const els = [
    mount("bbc-bank-card", { bank: BANK, packs }, hass),
    mount("bbc-overview-card", { packs }, hass),
    mount("bbc-pack-card", { pack: packs[0], navigate: false }, hass),
    mount("bbc-capacity-card", { pack: { ...packs[0], nominal: { capacity_ah: 314, energy_kwh: 16.08, source: "bms" } } }, hass),
    ...["bank", "overview", "capacity", "pack"].map((variant) => mount("bbc-legend-card", { variant }, hass)),
  ];
  for (const el of els) {
    const t = text(el);
    assert.ok(t.length > 0);
    assert.doesNotMatch(t, /\bk?W\b/, `${el.tagName}: DC power unit rendered`);
    assert.doesNotMatch(t, /power/i, `${el.tagName}: power text rendered`);
  }
});

test("re-render only when one of the card's own entities changed", () => {
  const pack = packConfig(0);
  let hass = fakeHass({ ...packStates(pack), "light.kitchen": S("off") });
  const el = mount("bbc-pack-card", { pack }, hass);
  const bank = mount("bbc-bank-card", { bank: BANK, packs: [pack] }, hass);
  const n = el.renderCount;
  const nb = bank.renderCount;

  hass = hass.set({ "light.kitchen": S("on") });
  el.hass = hass;
  bank.hass = hass;
  assert.equal(el.renderCount, n, "unrelated entity → no render");
  assert.equal(bank.renderCount, nb);

  hass = hass.set({ [pack.entities.cells[3]]: S("3.401", { unit_of_measurement: "V" }) });
  el.hass = hass;
  bank.hass = hass;
  assert.equal(el.renderCount, n + 1, "own cell changed → render");
  assert.equal(bank.renderCount, nb, "Bank has no cell matrix → no render");

  hass = hass.set({ [pack.entities.current]: S("5.0", { unit_of_measurement: "A" }) });
  bank.hass = hass;
  assert.equal(bank.renderCount, nb + 1);
});

test("VIS-02: dark accents follow hass.themes.darkMode, not prefers-color-scheme", async () => {
  const { BASE_CSS } = await mod("tokens.js");
  assert.doesNotMatch(BASE_CSS, /prefers-color-scheme/);
  // OS says dark; HA says light → light.
  const orig = window.matchMedia;
  window.matchMedia = (q) => ({ matches: q.includes("dark"), media: q, addEventListener() {}, removeEventListener() {} });
  const pack = packConfig(0);
  let hass = fakeHass(packStates(pack), { dark: false });
  const el = mount("bbc-pack-card", { pack }, hass);
  assert.equal(el.getAttribute("data-mode"), "light");
  const n = el.renderCount;
  // HA switches to dark live, no other change → re-render with dark tokens.
  hass = hass.set({}, { dark: true });
  el.hass = hass;
  assert.equal(el.getAttribute("data-mode"), "dark");
  assert.equal(el.renderCount, n + 1);
  window.matchMedia = orig;
});

test("double-loading the entry module does not throw", async () => {
  await import(new URL("../../src/jkbms2mqtt/frontend/battery-bank-compact.js?again", import.meta.url).href);
  assert.ok(customElements.get("bbc-pack-card"));
});

test("CAP-04/CAP-07: capacity card without an estimator entity: nominal + 'No valid run yet', no 100 %", () => {
  const pack = { ...packConfig(0), nominal: { capacity_ah: 314, voltage_v: 51.2, energy_kwh: 16.077, source: "bms" } };
  const el = mount("bbc-capacity-card", { pack }, fakeHass(packStates(pack)));
  const t = text(el);
  assert.match(t, /Estimated capacity\s*No valid run yet/);
  assert.match(t, /16\.08 kWh/);
  assert.match(t, /314 Ah · source: BMS/);
  assert.doesNotMatch(t, /100\s*%/);
  // BMS-reported values stay separate and appear on the pack detail page.
  const detail = mount("bbc-capacity-card", { pack, detail: true, statistics: false }, fakeHass(packStates(pack)));
  assert.match(text(detail), /Remaining capacity\s*248\.1 Ah/);
});
