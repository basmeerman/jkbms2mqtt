import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { S, cleanup, fakeHass, mount, text } from "./helpers.mjs";

afterEach(cleanup);

const MODE = "sensor.jkbms2mqtt_mode";
const BASIC = "binary_sensor.jkbms2mqtt_basic_writes";
const SAFETY = "binary_sensor.jkbms2mqtt_safety_writes";
const RO = "sensor.bms_0_cell_voltage_overvoltage_protection";
const CTRL = "number.bms_0_cell_voltage_overvoltage_protection_control";
const SW_RO = "binary_sensor.bms_0_charging_switch";
const SW_CTRL = "switch.bms_0_charging_switch_control";

const OVP = {
  type: "custom:bbc-setting-row",
  source_key: "cell_voltage_overvoltage_protection",
  label: "Cell overvoltage protection",
  bms_label: "Cell OVP",
  bms_label_source: "OnVOLT JK Inverter BMS manual p.6",
  readonly_entity: RO,
  control_entity: CTRL,
  tier: "safety",
  unit: "V",
  mode_entity: MODE,
  safety_writes_entity: SAFETY,
  basic_writes_entity: BASIC,
};
const CHARGING = {
  type: "custom:bbc-setting-row",
  source_key: "charging_switch",
  label: "Charging",
  bms_label: "Charge",
  readonly_entity: SW_RO,
  control_entity: SW_CTRL,
  tier: "basic",
  mode_entity: MODE,
  basic_writes_entity: BASIC,
};

function states(over = {}) {
  return {
    [MODE]: S("active_polling"),
    [BASIC]: S("on"),
    [SAFETY]: S("on"),
    [RO]: S("3.650", { unit_of_measurement: "V" }),
    [CTRL]: S("3.650", { unit_of_measurement: "V", min: 1.2, max: 4.5, step: 0.001 }),
    [SW_RO]: S("on"),
    [SW_CTRL]: S("on"),
    ...over,
  };
}

const editable = (el) => el.shadowRoot.querySelector("[data-editor]") !== null;
const reason = (el) => el.shadowRoot.querySelector("[data-reason]")?.textContent;
/** 3.1: the full read-only reason stays on the value as its tooltip. */
const fullReason = (el) => el.shadowRoot.querySelector("[data-readonly]")?.getAttribute("title");
/** A section-wide reason: not printed under the row, only in its tooltip. */
function sectionWide(el, text) {
  assert.equal(reason(el), undefined, "no per-row subtext for a section-wide reason");
  assert.equal(fullReason(el), text);
}

test("SET-02: passive listening is read-only even when the control entity exists", () => {
  const hass = fakeHass(states({ [MODE]: S("passive_listening") }));
  for (const cfg of [OVP, CHARGING]) {
    const el = mount("bbc-setting-row", cfg, hass);
    assert.equal(editable(el), false);
    sectionWide(el, "Passive listening — read-only");
    assert.doesNotMatch(text(el), /Passive listening/);
    assert.equal(el.shadowRoot.querySelectorAll("input, button.act").length, 0);
  }
  assert.equal(hass.calls.length, 0);
});

test("SET-03: unknown/unavailable tier or mode → read-only row that stays visible", () => {
  for (const over of [
    { [SAFETY]: S("unknown") },
    { [SAFETY]: S("unavailable") },
    { [SAFETY]: undefined },
    { [MODE]: S("unknown") },
  ]) {
    const st = states(over);
    for (const [k, v] of Object.entries(over)) if (v === undefined) delete st[k];
    const el = mount("bbc-setting-row", OVP, fakeHass(st));
    assert.equal(editable(el), false);
    sectionWide(el, "Write permission unknown");
    assert.match(text(el), /Cell overvoltage protection/);
    assert.match(text(el), /3\.650 V/, "read-only value still shown");
  }
});

test("tier off / pack not current give their own reasons", () => {
  let el = mount("bbc-setting-row", OVP, fakeHass(states({ [SAFETY]: S("off") })));
  sectionWide(el, "Safety writes off");
  el = mount("bbc-setting-row", CHARGING, fakeHass(states({ [BASIC]: S("off") })));
  sectionWide(el, "Basic writes off");
  el = mount("bbc-setting-row", OVP, fakeHass(states({ [RO]: S("unavailable") })));
  assert.equal(reason(el), "Pack not current");
  assert.match(text(el), /Unavailable · V/);
});

test("read-only value missing → 'Not received · <unit>', never 0", () => {
  const el = mount("bbc-setting-row", OVP, fakeHass(states({ [MODE]: S("passive_listening"), [RO]: S("unknown") })));
  assert.match(text(el), /Not received · V/);
  const sw = mount("bbc-setting-row", CHARGING, fakeHass(states({ [MODE]: S("passive_listening"), [SW_RO]: S("unknown") })));
  assert.match(text(sw), /Not received/);
  assert.doesNotMatch(text(sw), /\bOFF\b/);
});

test("SET-04: basic switch writes exactly switch.turn_off / turn_on on the control entity", async () => {
  const hass = fakeHass(states());
  const el = mount("bbc-setting-row", CHARGING, hass);
  assert.ok(editable(el));
  el.shadowRoot.querySelector('[data-action="off"]').click();
  await Promise.resolve();
  assert.deepEqual(hass.calls, [{ domain: "switch", service: "turn_off", data: { entity_id: SW_CTRL } }]);
  assert.match(text(el), /waiting for read-back/);
});

test("SET-04: safety number writes number.set_value only after explicit confirmation", async () => {
  const hass = fakeHass(states());
  const el = mount("bbc-setting-row", OVP, hass);
  const input = el.shadowRoot.querySelector("input");
  assert.equal(input.getAttribute("min"), "1.2");
  input.value = "3.600";
  el.shadowRoot.querySelector('[data-action="apply"]').click();
  assert.equal(hass.calls.length, 0, "safety tier needs a confirmation click");
  el.shadowRoot.querySelector('[data-action="confirm"]').click();
  await Promise.resolve();
  assert.deepEqual(hass.calls, [{ domain: "number", service: "set_value", data: { entity_id: CTRL, value: 3.6 } }]);

  // Read-back: the read-only entity updates → status reports the BMS value.
  el.hass = hass.set({ [RO]: S("3.600", { unit_of_measurement: "V" }) });
  assert.match(text(el), /Read back from BMS: 3\.600 V/);
});

test("invalid input is rejected before any service call", () => {
  const hass = fakeHass(states());
  const el = mount("bbc-setting-row", { ...OVP, tier: "basic" }, hass);
  el.shadowRoot.querySelector("input").value = "9";
  el.shadowRoot.querySelector('[data-action="apply"]').click();
  assert.equal(hass.calls.length, 0);
  assert.match(text(el), /Value must be at most 4\.5/);
});

test("permissions are re-checked at click time", () => {
  let hass = fakeHass(states());
  const el = mount("bbc-setting-row", CHARGING, hass);
  const btn = el.shadowRoot.querySelector('[data-action="off"]');
  // The tier goes off, but this element has not been given the new hass yet
  // through a render; simulate by swapping hass without render.
  hass = hass.set({ [BASIC]: S("off") });
  el._hass = hass;
  btn.click();
  assert.equal(hass.calls.length, 0);
});

test("SET-07/08: main label plus secondary BMS label; unverified label is explicit", () => {
  const el = mount("bbc-setting-row", OVP, fakeHass(states()));
  assert.equal(el.shadowRoot.querySelector(".label").textContent, "Cell overvoltage protection");
  assert.equal(el.shadowRoot.querySelector("[data-bms-label]").textContent, "BMS: Cell OVP");
  const un = mount("bbc-setting-row", { ...OVP, bms_label: null }, fakeHass(states()));
  assert.equal(un.shadowRoot.querySelector("[data-bms-label]").textContent, "BMS label not verified");
  assert.match(un.shadowRoot.querySelector(".label").textContent, /Cell overvoltage protection/);
});

test("tap on the label block opens More info for the read-only entity", () => {
  const el = mount("bbc-setting-row", OVP, fakeHass(states({ [MODE]: S("passive_listening") })));
  let got = null;
  el.addEventListener("hass-more-info", (ev) => {
    got = ev.detail.entityId;
  });
  el.shadowRoot.querySelector('[data-action="more-info"]').click();
  assert.equal(got, RO);
});

test("row re-renders only for its own entities", () => {
  let hass = fakeHass(states());
  const el = mount("bbc-setting-row", OVP, hass);
  const n = el.renderCount;
  hass = hass.set({ "sensor.other": S("1") });
  el.hass = hass;
  assert.equal(el.renderCount, n);
  hass = hass.set({ [SAFETY]: S("off") });
  el.hass = hass;
  assert.equal(el.renderCount, n + 1);
  assert.equal(fullReason(el), "Safety writes off");
});
