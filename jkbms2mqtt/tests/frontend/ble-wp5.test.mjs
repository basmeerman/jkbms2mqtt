// WP5 (protocol bluetooth): the D3 charge card on a pack tab, the bank
// charge-status comparison, the O12 timeline on Capacity, settings rows that
// are writable over Bluetooth / not supported by the BMS / read-only, and
// legends that list only what each tab shows. Rendered from the committed
// generator sample dashboards/out/battery_bank_compact.bluetooth.yaml.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { afterEach, test } from "node:test";
import { NOW, S, cleanup, fakeHass, mod, mount, packStates, text } from "./helpers.mjs";
import { parseYaml } from "./yaml-lite.mjs";

afterEach(() => {
  cleanup();
  delete window.loadCardHelpers;
});

const charge = await mod("charge.js");
const bank = await mod("bank.js");
const legend = await mod("legend.js");
const row = await mod("setting-row.js");

const BLE_FILE = new URL("../../../dashboards/out/battery_bank_compact.bluetooth.yaml", import.meta.url);
const SERIAL_FILE = new URL("../../../dashboards/out/battery_bank_compact.yaml", import.meta.url);
const ble = parseYaml(readFileSync(BLE_FILE, "utf8"));
const serial = parseYaml(readFileSync(SERIAL_FILE, "utf8"));

const MODE = "sensor.jkbms2mqtt_mode";
const BASIC = "binary_sensor.jkbms2mqtt_basic_writes";
const SAFETY = "binary_sensor.jkbms2mqtt_safety_writes";
const squash = (n) => n.textContent.replace(/\s+/g, " ").trim();
const cards = (view) => view.cards[0].cards;

const chargeCfg = cards(ble.views[3]).find((c) => c.type === "custom:bbc-charge-card");
const P = chargeCfg.pack.entities;
const SP = Object.fromEntries(chargeCfg.setpoints.map((s) => [s.key, s]));

/** Healthy bluetooth states of one pack (BMS 0): absorption for 5 min 20 s. */
function chargeStates(overrides = {}) {
  return {
    ...packStates(chargeCfg.pack),
    [MODE]: S("bluetooth"),
    [P.charge_status]: S("Absorption"),
    [P.charge_elapsed]: S("320", { unit_of_measurement: "s", device_class: "duration" }),
    [P.balancer_status]: S("Charge balancing"),
    [P.balance_current]: S("0.120", { unit_of_measurement: "A" }),
    [SP.cell_request_charge_voltage.entity]: S("3.450", { unit_of_measurement: "V" }),
    [SP.cell_request_float_voltage.entity]: S("3.350", { unit_of_measurement: "V" }),
    [SP.cell_soc100_voltage.entity]: S("3.449", { unit_of_measurement: "V" }),
    [SP.cell_request_charge_voltage_time.entity]: S("1.0", { unit_of_measurement: "h" }),
    [SP.cell_request_float_voltage_time.entity]: S("6.0", { unit_of_measurement: "h" }),
    [SP.cell_request_charge_voltage.read_entity]: S(new Date(NOW - 12_000).toISOString()),
    [SP.cell_request_charge_voltage_time.read_entity]: S(new Date(NOW - 45_000).toISOString()),
    ...overrides,
  };
}

// ---- generator shape --------------------------------------------------------------------------

test("bluetooth sample: pack tab order, setpoints, charge legend; serial sample has none of it", () => {
  const types = cards(ble.views[3]).map((c) => c.type);
  assert.deepEqual(types, ["custom:bbc-pack-card", "custom:bbc-charge-card", "custom:bbc-history-card", "custom:bbc-capacity-card", "entities", "custom:bbc-legend-card"]);
  assert.deepEqual(chargeCfg.setpoints.map((s) => s.key), ["cell_request_charge_voltage", "cell_request_float_voltage", "cell_soc100_voltage", "cell_request_charge_voltage_time", "cell_request_float_voltage_time"]);
  const all = JSON.stringify(serial);
  for (const marker of ["bbc-charge-card", "charge_status", "support_entity", "Charge timeline"]) assert.ok(!all.includes(marker), marker);
  for (const view of serial.views) {
    const leg = cards(view).at(-1);
    assert.ok(!leg.charge && !leg.timeline, view.path);
  }
});

test("bluetooth sample: Capacity ends with the O12 timeline (one column, 7 graphs, all packs, ≤ 8 each)", () => {
  const cap = cards(ble.views[2]);
  const tl = cap.at(-2);
  assert.equal(tl.type, "custom:bbc-history-card");
  assert.equal(tl.layout, "column");
  assert.deepEqual(tl.groups.map((g) => g.title), ["Charge status", "Time in charge status", "State of charge", "Remaining capacity", "Pack voltage", "Lowest cell voltage", "Highest cell voltage"]);
  for (const g of tl.groups) {
    assert.deepEqual(g.entities.map((e) => e.name), ["BMS 0", "BMS 2", "BMS 3", "BMS 4", "BMS 5", "BMS 6"]);
    assert.ok(g.entities.length <= 8);
  }
  assert.equal(cap.at(-1).timeline, true);
});

// ---- charge card ------------------------------------------------------------------------------

test("charge card: actual state, measured elapsed time and read-back setpoints are three separate kinds", () => {
  const el = mount("bbc-charge-card", chargeCfg, fakeHass(chargeStates()));
  const kinds = [...el.shadowRoot.querySelectorAll("[data-kind]")].map((k) => k.getAttribute("data-kind"));
  assert.deepEqual(kinds, ["actual", "setpoints"]);
  const tile = (k) => squash(el.shadowRoot.querySelector(`[data-key="${k}"]`));
  assert.equal(tile("charge_status"), "Charge statusAbsorption");
  assert.equal(tile("charge_elapsed"), "Time in charge status5m 20sMeasured by the BMS");
  assert.equal(tile("balancer_status"), "Balancer statusCharge balancing");
  assert.equal(tile("balance_current"), "Balancing current0.12 A");
  assert.ok(el.shadowRoot.querySelector('[data-key="balance_current"] .v.purple'));
  const sp = (k) => squash(el.shadowRoot.querySelector(`[data-setpoint="${k}"]`));
  assert.equal(sp("cell_request_charge_voltage"), "Charge voltage requestBMS: Vol. Cell RCV3.450 Vread 12s ago");
  assert.equal(sp("cell_soc100_voltage"), "Cell voltage at 100% SoCBMS: SOC-100% Volt.3.449 Vread 12s ago");
  assert.equal(sp("cell_request_charge_voltage_time"), "Charge voltage request time (absorption)BMS label not verified1.0 hread 45s ago");
  // The configured RCV time sits under Setpoints, the measured timer under Actual state.
  const setpoints = el.shadowRoot.querySelector('[data-kind="setpoints"]');
  assert.ok(!setpoints.textContent.includes("5m 20s"));
  assert.ok(!el.shadowRoot.querySelector('[data-kind="actual"]').textContent.includes("1.0 h"));
  // Ages tick without new data; no fake zeros.
  assert.ok(el.shadowRoot.querySelector('[data-setpoint] .age[data-ts]'));
  assert.doesNotMatch(text(el), /\b0(\.0+)? V\b/);
  assert.match(squash(el.shadowRoot.querySelector('[data-kind="actual"] .badges')), /Balance ON/);
});

test("charge card: missing values are '—' with a reason; a pack that is not current is greyed", () => {
  const st = chargeStates();
  delete st[P.charge_status];
  st[P.charge_elapsed] = S("unknown");
  delete st[SP.cell_request_float_voltage_time.read_entity];
  const el = mount("bbc-charge-card", chargeCfg, fakeHass(st));
  const tile = (k) => squash(el.shadowRoot.querySelector(`[data-key="${k}"]`));
  assert.equal(tile("charge_status"), "Charge status—Not received");
  assert.equal(tile("charge_elapsed"), "Time in charge status—UnknownMeasured by the BMS");
  assert.match(squash(el.shadowRoot.querySelector('[data-setpoint="cell_request_float_voltage_time"]')), /Not read yet$/);
  assert.ok(!el.shadowRoot.querySelector(".charge").classList.contains("stale"));
  const stale = mount("bbc-charge-card", chargeCfg, fakeHass(chargeStates({ [P.voltage]: S("unavailable"), [P.charge_status]: S("unavailable") })));
  assert.ok(stale.shadowRoot.querySelector(".charge").classList.contains("stale"));
  assert.equal(squash(stale.shadowRoot.querySelector('[data-key="charge_status"]')), "Charge status—Unavailable");
});

test("charge card: an update patches text in place (no rebuild, no scroll jump)", () => {
  let hass = fakeHass(chargeStates());
  const el = mount("bbc-charge-card", chargeCfg, hass);
  const section = el.shadowRoot.querySelector(".charge");
  const style = el.shadowRoot.querySelector("style");
  const value = el.shadowRoot.querySelector('[data-key="charge_elapsed"] .v');
  const n = el.renderCount;
  hass = hass.set({ [P.charge_elapsed]: S("325", { unit_of_measurement: "s" }) });
  el.hass = hass;
  assert.equal(el.renderCount, n + 1);
  assert.equal(el.shadowRoot.querySelector(".charge"), section);
  assert.equal(el.shadowRoot.querySelector("style"), style);
  assert.equal(el.shadowRoot.querySelector('[data-key="charge_elapsed"] .v'), value);
  assert.equal(value.textContent, "5m 25s");
  // An entity the card does not show: no render at all.
  el.hass = hass.set({ "sensor.other": S("1") });
  assert.equal(el.renderCount, n + 1);
});

test("elapsedText: seconds, minutes, hours and the entity's own unit", () => {
  assert.equal(charge.elapsedText(S("7", { unit_of_measurement: "s" })), "7s");
  assert.equal(charge.elapsedText(S("3725")), "1h 02m");
  assert.equal(charge.elapsedText(S("5.5", { unit_of_measurement: "min" })), "5m 30s");
  assert.equal(charge.elapsedText(S("1.5", { unit_of_measurement: "h" })), "1h 30m");
  assert.equal(charge.elapsedText(S("unknown")), null);
  assert.equal(charge.elapsedText(S("-3")), null);
  assert.equal(charge.elapsedText(undefined), null);
  assert.throws(() => mount("bbc-charge-card", { type: "custom:bbc-charge-card" }, fakeHass({})), /pack is required/);
  const bare = mount("bbc-charge-card", { pack: chargeCfg.pack }, fakeHass({}));
  assert.match(squash(bare.shadowRoot.querySelector('[data-kind="setpoints"]')), /—$/);
});

// ---- bank: charge strip per pack row ---------------------------------------------------------

test("bank: every pack row shows charge status and RCV / RFV as elapsed / set; serial rows have none", () => {
  const bankCfg = cards(ble.views[0])[0];
  const st = { [MODE]: S("bluetooth") };
  bankCfg.packs.forEach((p, i) => {
    Object.assign(st, packStates(p), {
      [p.entities.charge_status]: S(["Bulk", "Absorption", "Float"][i % 3]),
      [p.entities.charge_elapsed]: S(String(750 * (i + 1)), { unit_of_measurement: "s" }),
      [p.entities.rcv_time]: S("1.0", { unit_of_measurement: "h" }),
      [p.entities.rfv_time]: S("6.0", { unit_of_measurement: "h" }),
    });
  });
  delete st[bankCfg.packs[5].entities.charge_status];
  delete st[bankCfg.packs[5].entities.rcv_time];
  delete st[bankCfg.packs[5].entities.rfv_time];
  const el = mount("bbc-bank-card", bankCfg, fakeHass(st));
  const rows = [...el.shadowRoot.querySelectorAll(".rows .row")];
  assert.equal(rows.length, 6);
  const strip = (r) => [...r.querySelectorAll("[data-charge-strip] .tile .val")].map(squash);
  // Bulk: no phase timer runs, only the settings.
  assert.deepEqual(strip(rows[0]), ["Bulk", "— / 1h 00m", "— / 6h 00m"]);
  // Absorption: the BMS timer (1500 s) against RCV time.
  assert.deepEqual(strip(rows[1]), ["Absorption", "25m 00s / 1h 00m", "— / 6h 00m"]);
  // Float: the timer (2250 s) against RFV time.
  assert.deepEqual(strip(rows[2]), ["Float", "— / 1h 00m", "37m 30s / 6h 00m"]);
  // Nothing known: a reason, never a made-up value.
  assert.deepEqual(strip(rows[5]), ["—Not received", "—Not received", "—Not received"]);
  // No separate comparison block any more.
  assert.equal(el.shadowRoot.querySelector(".chargecmp"), null);
  const plain = mount("bbc-bank-card", cards(serial.views[0])[0], fakeHass({}));
  assert.equal(plain.shadowRoot.querySelector("[data-charge-strip]"), null);
});

test("bank: charge strip only when the card asks for it; a pack without charge entities has none", () => {
  const bankCfg = cards(ble.views[0])[0];
  const off = mount("bbc-bank-card", { ...bankCfg, charge_status: false }, fakeHass({}));
  assert.equal(off.shadowRoot.querySelector("[data-charge-strip]"), null);
  const p = bankCfg.packs[0];
  assert.equal(bank.chargeStripHtml(fakeHass({}), { ...p, entities: { ...p.entities, charge_status: undefined } }), "");
});

test("bank card: an update of an entity it does not show causes no render (ids listed twice count once)", () => {
  const bankCfg = cards(ble.views[0])[0];
  const st = { [MODE]: S("bluetooth") };
  for (const p of bankCfg.packs) Object.assign(st, packStates(p));
  let hass = fakeHass(st);
  const el = mount("bbc-bank-card", bankCfg, hass);
  const n = el.renderCount;
  hass = hass.set({ "sensor.unrelated": S("1") });
  el.hass = hass;
  assert.equal(el.renderCount, n);
  el.hass = hass.set({ [bankCfg.packs[2].entities.charge_status]: S("Float") });
  assert.equal(el.renderCount, n + 1);
});

// ---- setting rows -----------------------------------------------------------------------------

const settingRows = cards(ble.views[3]).find((c) => c.type === "entities").entities.filter((r) => r.type === "custom:bbc-setting-row");
const rowOf = (key) => settingRows.find((r) => r.source_key === key);

test("setting rows: writable over Bluetooth, per row 'Not supported by this BMS', read-only with reason", () => {
  const rcvTime = rowOf("cell_request_charge_voltage_time");
  const rcv = rowOf("cell_request_charge_voltage");
  const port = rowOf("multiplexed_port_rs485");
  const support = rcv.support_entity;
  const base = {
    ...packStates(chargeCfg.pack),
    [MODE]: S("bluetooth"), [BASIC]: S("on"), [SAFETY]: S("on"),
    [rcvTime.readonly_entity]: S("1.0", { unit_of_measurement: "h" }),
    [rcvTime.control_entity]: S("1.0", { unit_of_measurement: "h", min: 0, max: 18.2, step: 0.1 }),
    [rcv.readonly_entity]: S("3.450", { unit_of_measurement: "V" }),
    [rcv.control_entity]: S("3.450", { unit_of_measurement: "V", min: 3, max: 3.65, step: 0.001 }),
    [port.readonly_entity]: S("off"),
    [support]: S("1", { keys: ["cell_request_charge_voltage"], reason: "Not supported by this BMS" }),
  };
  const hass = fakeHass(base);
  // Bluetooth is a write mode: the BLE-only RCV time row is editable.
  const t = mount("bbc-setting-row", rcvTime, hass);
  assert.ok(t.shadowRoot.querySelector('[data-editor="number"]'));
  assert.match(squash(t.shadowRoot.querySelector("[data-bms-label]")), /BMS label not verified/);
  // RCV is not in this BMS's supported commands: read-only with that reason.
  const r = mount("bbc-setting-row", rcv, hass);
  assert.equal(r.shadowRoot.querySelector("[data-editor]"), null);
  assert.equal(r.shadowRoot.querySelector("[data-reason]").textContent, "Not supported by this BMS");
  // Communication setting: never written.
  const p = mount("bbc-setting-row", port, hass);
  assert.equal(p.shadowRoot.querySelector("[data-reason]").textContent, "Read-only: communication setting");
  assert.equal(p.shadowRoot.querySelectorAll("input, button.act").length, 0);
  p._request("on");
  assert.equal(hass.calls.length, 0);
  // A JK02_24S pack: every row read-only with the layout reason.
  const layout = "Read-only: writes are not supported for the JK02_24S frame layout";
  const h24 = fakeHass({ ...base, [support]: S("2", { keys: ["cell_request_charge_voltage_time", "cell_request_charge_voltage"], reason: layout }) });
  const t24 = mount("bbc-setting-row", rcvTime, h24);
  assert.equal(t24.shadowRoot.querySelector("[data-reason]").textContent, layout);
  // Unsupported without a reason attribute, and nothing known yet.
  assert.equal(row.unsupportedReason(fakeHass({ s: S("1", { keys: ["x"] }) }), { support_entity: "s", source_key: "x" }), "Not supported by this BMS");
  assert.equal(row.unsupportedReason(fakeHass({ s: S("unknown") }), { support_entity: "s", source_key: "x" }), null);
  assert.equal(row.unsupportedReason(fakeHass({}), { source_key: "x" }), null);
  assert.equal(row.writeDecision(fakeHass({}), { read_only: true }).reason, "Read-only");
});

test("settings write note: bluetooth with both tiers on is writable (no note); tier off is said once", () => {
  const cfg = { mode_entity: MODE, basic_writes_entity: BASIC, safety_writes_entity: SAFETY };
  assert.equal(row.writesNote(fakeHass({ [MODE]: S("bluetooth"), [BASIC]: S("on"), [SAFETY]: S("on") }), cfg), null);
  assert.equal(row.writesNote(fakeHass({ [MODE]: S("bluetooth"), [BASIC]: S("off"), [SAFETY]: S("off") }), cfg), row.SECTION_NOTES.bothOff);
  assert.equal(row.writesNote(fakeHass({ [MODE]: S("something_else") }), cfg), row.SECTION_NOTES.unknown);
});

// ---- timeline card ----------------------------------------------------------------------------

test("timeline: one column, provenance note, native graphs share the window", async () => {
  const created = [];
  window.loadCardHelpers = async () => ({
    createCardElement(config) {
      const el = document.createElement("div");
      el.config = config;
      created.push(el);
      return el;
    },
  });
  const tl = cards(ble.views[2]).at(-2);
  const el = mount("bbc-history-card", tl, fakeHass({}));
  await el.settled();
  assert.ok(el.shadowRoot.querySelector(".graphs.one"));
  assert.match(el.shadowRoot.querySelector("[data-note]").textContent, /Bluetooth frames/);
  assert.equal(created.length, 7);
  assert.deepEqual(new Set(created.map((c) => c.config.hours_to_show)).size, 1);
  assert.equal(created[0].config.entities.length, 6);
  // The pack history card stays two-column, without a note.
  const packHist = mount("bbc-history-card", cards(ble.views[3])[2], fakeHass({}));
  await packHist.settled();
  assert.equal(packHist.shadowRoot.querySelector(".graphs.one"), null);
  assert.equal(packHist.shadowRoot.querySelector("[data-note]"), null);
});

// ---- legends: only what each tab shows -------------------------------------------------------

test("legends: charge / timeline definitions only on the bluetooth tabs that show them", () => {
  const dts = (cfg) => {
    const el = mount("bbc-legend-card", cfg, fakeHass({}));
    const out = [...el.shadowRoot.querySelectorAll("h3")].map((h) => h.textContent);
    cleanup();
    return out;
  };
  assert.deepEqual(dts(cards(ble.views[0]).at(-1)), ["State of charge", "Charge status", "Color legend"]);
  assert.deepEqual(dts(cards(ble.views[1]).at(-1)), ["Color legend"]);
  assert.deepEqual(dts(cards(ble.views[2]).at(-1)), ["Field legend", "Charge timeline", "Color legend"]);
  assert.deepEqual(dts(cards(ble.views[3]).at(-1)), ["Status labels", "Charging", "Capacity fields", "Color legend"]);
  for (const [i, want] of [[0, ["State of charge", "Color legend"]], [2, ["Field legend", "Color legend"]], [3, ["Status labels", "Capacity fields", "Color legend"]]]) {
    assert.deepEqual(dts(cards(serial.views[i]).at(-1)), want);
  }
  const el = mount("bbc-legend-card", { variant: "pack", charge: true }, fakeHass({}));
  const terms = [...el.shadowRoot.querySelectorAll("dt")].map((d) => d.textContent);
  for (const [t] of legend.CHARGE_LEGEND) assert.ok(terms.includes(t), t);
});

/** Every bbc element config inside a generated view (cards and entities-card rows). */
function bbcConfigs(view) {
  const out = [];
  const visit = (c) => {
    if (!c || typeof c !== "object") return;
    if (typeof c.type === "string" && c.type.startsWith("custom:bbc-") && c.type !== "custom:bbc-legend-card") out.push(c);
    for (const k of ["cards", "entities"]) if (Array.isArray(c[k])) c[k].forEach(visit);
  };
  view.cards.forEach(visit);
  return out;
}

const ACCENTS = new Set(["amber", "blue", "green", "orange", "purple", "cyan", "red"]);

for (const [index, variant] of [[0, "bank"], [1, "overview"], [2, "capacity"], [3, "pack"]]) {
  test(`bluetooth legend applicability (${variant} tab): no colour the legend cannot explain, none listed unused`, () => {
    const view = ble.views[index];
    const packs = [];
    for (const c of bbcConfigs(view)) {
      if (c.pack) packs.push(c.pack);
      if (Array.isArray(c.packs)) packs.push(...c.packs);
    }
    const st = { [MODE]: S("bluetooth"), [BASIC]: S("on"), [SAFETY]: S("on") };
    for (const p of packs) {
      Object.assign(st, packStates(p, { [p.entities.alarm_bits]: S("4"), [p.entities.balance_current]: S("0.12") }), {
        [p.entities.charge_status]: S("Float"),
        [p.entities.charge_elapsed]: S("90"),
        [p.entities.balancer_status]: S("Idle"),
        [p.entities.current]: S("12"),
      });
    }
    // One pack not current, one value missing: the grey states.
    if (packs.length) {
      st[packs.at(-1).entities.voltage] = S("unavailable");
      st[packs[0].entities.soc] = S("unknown");
    }
    const hass = fakeHass(st);
    const used = new Set();
    for (const cfg of bbcConfigs(view)) {
      const el = mount(cfg.type.slice("custom:".length), cfg.type === "custom:bbc-capacity-card" ? { ...cfg, statistics: false } : cfg, hass);
      for (const node of el.shadowRoot.querySelectorAll("*")) {
        if (node.tagName === "STYLE") continue;
        for (const [id, , , , selectors] of legend.COLOR_ITEMS) {
          for (const sel of selectors) {
            const greyed = !sel.includes("missing") && node.classList.contains("missing");
            if (!greyed && node.matches(sel)) used.add(id);
          }
        }
        for (const cls of node.classList) {
          if (ACCENTS.has(cls) && !node.classList.contains("missing")) {
            assert.ok(legend.COLOR_SELECTORS.includes(`.${cls}`), `${variant}: .${cls} has no legend item`);
          }
        }
      }
    }
    cleanup();
    const shown = new Set(legend.VARIANT_COLORS[variant]);
    for (const id of used) assert.ok(shown.has(id), `${variant}: colour '${id}' used but not in the legend`);
  });
}
