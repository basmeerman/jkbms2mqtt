// Card configs as the generator (dashboard_bbc.py) emits them: `alarm: null`
// plus `alarm_bits`, five temperature probes of which unconnected ones read
// exactly 0.0 °C, and setting rows with `verified: false` + `note`.

import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { S, cleanup, fakeHass, mount, packConfig, packStates, text } from "./helpers.mjs";

afterEach(cleanup);

const BANK = {
  soc: "sensor.jkbms2mqtt_bank_state_of_charge",
  current: "sensor.jkbms2mqtt_bank_current",
  alarm_packs: "sensor.jkbms2mqtt_bank_alarm_packs",
};

/** Generator shape: `alarm: null` plus an `alarm_bits` sensor. */
function bitsPack(addr) {
  const p = packConfig(addr);
  p.entities.alarm = null;
  p.entities.alarm_bits = `sensor.bms_${addr}_alarm_bits`;
  return p;
}

const squash = (n) => n.textContent.replace(/\s+/g, " ").trim();

test("DATA-01: alarm derived from alarm_bits when alarm is null (pack card and bank row)", () => {
  const pack = bitsPack(1);
  const e = pack.entities;
  const cases = [
    [S("0"), "off", /No BMS alarms/],
    [S("4"), "on", /BMS alarm: Cell overvoltage/],
    [S("unknown"), "unknown", /Alarm status UNKNOWN/],
    [S("unavailable"), "unknown", /Alarm status UNKNOWN/],
    [undefined, "unknown", /Alarm status UNKNOWN/],
  ];
  for (const [bits, attr, re] of cases) {
    const st = packStates(pack, { [e.alarms_text]: S("Cell overvoltage") });
    if (bits) st[e.alarm_bits] = bits;
    const hass = fakeHass(st);
    const card = mount("bbc-pack-card", { pack }, hass);
    const bank = mount("bbc-bank-card", { bank: BANK, packs: [pack] }, hass);
    for (const el of [card, bank]) {
      const badge = el.shadowRoot.querySelector(".pack [data-alarm], .row [data-alarm]");
      assert.equal(badge.getAttribute("data-alarm"), attr, `${el.tagName} bits=${bits?.state}`);
      assert.match(badge.textContent, re);
    }
    cleanup();
  }
  // Neither alarm nor alarm_bits → UNKNOWN, never OFF.
  const bare = packConfig(2);
  bare.entities.alarm = null;
  const el = mount("bbc-pack-card", { pack: bare }, fakeHass(packStates(bare)));
  assert.equal(el.shadowRoot.querySelector("[data-alarm]").getAttribute("data-alarm"), "unknown");
});

test("bank row re-renders when alarm_bits changes", () => {
  const pack = bitsPack(1);
  let hass = fakeHass({ ...packStates(pack), [pack.entities.alarm_bits]: S("0") });
  const bank = mount("bbc-bank-card", { bank: BANK, packs: [pack] }, hass);
  const n = bank.renderCount;
  hass = hass.set({ [pack.entities.alarm_bits]: S("2") });
  bank.hass = hass;
  assert.equal(bank.renderCount, n + 1);
  assert.equal(bank.shadowRoot.querySelector(".row [data-alarm]").getAttribute("data-alarm"), "on");
});

test("probe reading exactly 0.0 °C is 'Not connected', never 0 °C (card and bank row)", () => {
  const pack = packConfig(1, { probes: 5 });
  const e = pack.entities;
  const st = packStates(pack, {
    [e.probes[0]]: S("24.4", { unit_of_measurement: "°C" }),
    [e.probes[1]]: S("0.0", { unit_of_measurement: "°C" }),
    [e.probes[2]]: S("unknown"),
    [e.probes[3]]: S("0", { unit_of_measurement: "°C" }),
  });
  delete st[e.probes[4]];
  const hass = fakeHass(st);
  const card = mount("bbc-pack-card", { pack, navigate: false }, hass);
  const tileOf = (k) => squash(card.shadowRoot.querySelector(`[data-key="${k}"]`));
  assert.match(tileOf("probe_1"), /24\.4 °C/);
  assert.equal(tileOf("probe_2"), "Temperature 2—Not connected");
  // 3.1: probes 3–5 are not on the card (history keeps them).
  for (const k of ["probe_3", "probe_4", "probe_5"]) assert.equal(card.shadowRoot.querySelector(`[data-key="${k}"]`), null);
  assert.deepEqual([...card.shadowRoot.querySelectorAll(".temps [data-key]")].map((n) => n.getAttribute("data-key")), ["probe_1", "probe_2", "mos_temp"]);
  assert.doesNotMatch(text(card), /(^|[^\d.,])0([.,]0)? °C/);
  // Bank row: maximum over connected probes only.
  const bank = mount("bbc-bank-card", { bank: BANK, packs: [pack] }, hass);
  assert.match(bank.shadowRoot.querySelector('.row [data-key="temperature"]').textContent, /24\.4/);
  cleanup();
  // Every probe at 0.0 → "Not connected", not 0 °C.
  const zero = packStates(pack);
  for (const id of e.probes) zero[id] = S("0.0", { unit_of_measurement: "°C" });
  const bank2 = mount("bbc-bank-card", { bank: BANK, packs: [pack] }, fakeHass(zero));
  assert.equal(squash(bank2.shadowRoot.querySelector('.row [data-key="temperature"]')), "Temperature—Not connected");
});

const MODE = "sensor.jkbms2mqtt_mode";
const BASIC = "binary_sensor.jkbms2mqtt_basic_writes";
const SMART_SLEEP = {
  type: "custom:bbc-setting-row",
  source_key: "smart_sleep_switch",
  label: "Smart sleep",
  bms_label: "Smart Sleep On",
  tier: "basic",
  readonly_entity: "binary_sensor.bms_1_smart_sleep",
  control_entity: "switch.bms_1_smart_sleep",
  verified: false,
  note: "Not verified",
  mode_entity: MODE,
  basic_writes_entity: BASIC,
};

test("SET-02/SET-03: verified: false → read-only with its note, never a control", () => {
  // Every other condition allows writing.
  const hass = fakeHass({
    [MODE]: S("active_polling"),
    [BASIC]: S("on"),
    "binary_sensor.bms_1_smart_sleep": S("on"),
    "switch.bms_1_smart_sleep": S("on"),
  });
  const reason = (el) => el.shadowRoot.querySelector("[data-reason]")?.textContent;
  for (const cfg of [SMART_SLEEP, { ...SMART_SLEEP, note: undefined }, { ...SMART_SLEEP, control_entity: undefined }]) {
    const el = mount("bbc-setting-row", cfg, hass);
    assert.equal(reason(el), "Not verified");
    assert.equal(el.shadowRoot.querySelectorAll("input, button.act").length, 0);
    assert.doesNotMatch(text(el), /Control unavailable/);
    assert.match(text(el), /Smart sleep/);
    el._request("on"); // a forced action is refused as well
    cleanup();
  }
  assert.equal(hass.calls.length, 0);
  const custom = mount("bbc-setting-row", { ...SMART_SLEEP, note: "Decoding unconfirmed" }, hass);
  assert.equal(reason(custom), "Decoding unconfirmed");
  const verified = mount("bbc-setting-row", { ...SMART_SLEEP, verified: true }, hass);
  assert.ok(verified.shadowRoot.querySelector("[data-editor]"), "verified rows keep the normal rules");
});
