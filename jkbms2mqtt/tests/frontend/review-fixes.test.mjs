// Regression tests for the frontend review findings (VIS-04 overflow,
// backend-driven freshness, temperature units, statistics retry, period
// consistency, setting-row write gate and read-back, bank context, legend,
// annual table, capacity field legend, shared ticker) and the end-to-end
// findings (bank subtotals, offline nominal, freshness wording, usage window).

import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";
import { NOW, S, cleanup, fakeHass, mod, mount, packConfig, packStates, text } from "./helpers.mjs";

const fmt = await mod("format.js");
const tokens = await mod("tokens.js");
const pack = await mod("pack.js");
const base = await mod("base.js");
const period = await mod("period.js");
const capacity = await mod("capacity.js");
const legend = await mod("legend.js");
const row = await mod("setting-row.js");

beforeEach(() => {
  try {
    localStorage.clear();
  } catch {
    // ignore
  }
  period.resetPeriodMemory();
});
afterEach(() => {
  fmt.clock.now = () => NOW;
  cleanup();
});

const squash = (n) => n.textContent.replace(/\s+/g, " ").trim();
const MODE = "sensor.jkbms2mqtt_mode";

/** Manual timer queue standing in for setTimeout / setInterval. */
function fakeTimers() {
  const q = [];
  let id = 0;
  return {
    q,
    setTimeout: (fn, ms) => {
      q.push({ id: ++id, fn, ms });
      return id;
    },
    clearTimeout: (h) => {
      const i = q.findIndex((t) => t.id === h);
      if (i >= 0) q.splice(i, 1);
    },
    async fire() {
      const t = q.shift();
      t.fn();
      return t.ms;
    },
  };
}

// ---- 1. VIS-04: badges wrap, alarm names readable --------------------------------------

test("VIS-04: badge CSS wraps inside a 360 px card (no nowrap)", () => {
  const rule = tokens.BASE_CSS.match(/\.badge \{[^}]*\}/)[0];
  assert.doesNotMatch(rule, /white-space:\s*nowrap/);
  assert.match(rule, /overflow-wrap:\s*anywhere/);
  assert.match(rule, /max-width:\s*100%/);
});

test("VIS-04: comma-joined alarm names render readable, separated by ', '", () => {
  assert.equal(fmt.humanizeName("cell_undervoltage"), "Cell undervoltage");
  assert.equal(fmt.humanizeName("mos_overtemperature"), "MOS overtemperature");
  assert.equal(fmt.alarmListText("cell_undervoltage,charge_overtemperature, discharge_overcurrent"), "Cell undervoltage, Charge overtemperature, Discharge overcurrent");
  assert.equal(fmt.alarmListText("Cell overvoltage"), "Cell overvoltage");
  const p = packConfig(1);
  p.entities.alarm = null;
  p.entities.alarm_bits = "sensor.bms_1_alarm_bits";
  const hass = fakeHass(packStates(p, { [p.entities.alarm_bits]: S("5"), [p.entities.alarms_text]: S("cell_undervoltage,charge_overtemperature,discharge_overcurrent") }));
  for (const el of [mount("bbc-pack-card", { pack: p }, hass), mount("bbc-bank-card", { bank: {}, packs: [p] }, hass)]) {
    const badge = el.shadowRoot.querySelector('[data-alarm="on"]');
    assert.equal(squash(badge), "⚠ BMS alarm: Cell undervoltage, Charge overtemperature, Discharge overcurrent");
    assert.ok(badge.querySelector(".alarm-detail"), "names in their own wrappable span");
    assert.doesNotMatch(badge.textContent, /_|,\S/);
  }
});

// ---- 2. Freshness: the backend is the source of truth ------------------------------------

test("freshness: available entities are current under clock skew below not_seen_after_s", () => {
  const p = packConfig(1);
  // Ahead (negative age) by any amount, behind by up to not_seen_after_s (300 s).
  for (const skew of [-3600_000, -10 * 60_000, 4 * 60_000, 300_000]) {
    const hass = fakeHass(packStates(p, { [p.entities.last_seen]: S(new Date(NOW - skew).toISOString()) }));
    assert.equal(pack.packFreshness(hass, p, { now: NOW }).bucket, "current", `skew ${skew}`);
    const el = mount("bbc-pack-card", { pack: p }, hass);
    assert.doesNotMatch(text(el), /Stale|Not seen/);
    assert.match(text(el), /Reporting/);
    assert.equal(el.shadowRoot.querySelector("article.stale"), null);
    cleanup();
  }
});

test("freshness: age backstop — available entities older than not_seen_after_s are not current", () => {
  // Review 2 #1: a retained `online` can outlive the bridge; the pack must not
  // read "Reporting" forever. The age is the backstop beyond not_seen_after_s.
  const p = packConfig(1);
  for (const age of [300_001, 3600_000, 86_400_000]) {
    const hass = fakeHass(packStates(p, { [p.entities.last_seen]: S(new Date(NOW - age).toISOString()) }));
    const fresh = pack.packFreshness(hass, p, { now: NOW });
    assert.equal(fresh.bucket, "not_seen", `age ${age}`);
    assert.equal(fresh.label, "Not seen for a long time");
    const el = mount("bbc-pack-card", { pack: p }, hass);
    assert.doesNotMatch(text(el), /Reporting/);
    assert.ok(el.shadowRoot.querySelector("article.stale"));
    cleanup();
  }
  // Per pack: a generator value of 900 s keeps a 600 s old pack current.
  const slow = { ...p, not_seen_after_s: 900 };
  const hass = fakeHass(packStates(slow, { [p.entities.last_seen]: S(new Date(NOW - 600_000).toISOString()) }));
  assert.equal(pack.packFreshness(hass, slow, { now: NOW }).bucket, "current");
  assert.equal(fmt.freshnessBucket({ ageMs: 900_001, notSeenMs: 900_000, unavailable: false, never: false }), "not_seen");
  assert.equal(fmt.freshnessBucket({ ageMs: null, notSeenMs: 900_000, unavailable: false, never: false }), "current");
});

test("freshness: the ticker turns an available pack 'not seen' once its age passes the limit", async () => {
  const p = packConfig(1);
  const hass = fakeHass(packStates(p, { [p.entities.last_seen]: S(new Date(NOW - 290_000).toISOString()) }));
  const el = mount("bbc-pack-card", { pack: p }, hass);
  assert.match(text(el), /Reporting/);
  fmt.clock.now = () => NOW + 20_000;
  el.tick();
  assert.match(text(el), /Not seen for a long time/);
});

test("freshness: per-pack not_seen_after_s from the generator, never a hard-coded 300 s", () => {
  const p = { ...packConfig(1), not_seen_after_s: 600 };
  const e = p.entities;
  const off = { [e.soc]: S("unavailable"), [e.voltage]: S("unavailable"), [e.current]: S("unavailable") };
  const hass = fakeHass(packStates(p, { ...off, [e.last_seen]: S(new Date(NOW - 400_000).toISOString()) }));
  assert.equal(pack.packFreshness(hass, p, { now: NOW }).bucket, "stale");
  assert.equal(pack.packFreshness(hass, { ...p, not_seen_after_s: 300 }, { now: NOW }).bucket, "not_seen");
});

test("freshness: a not-current pack greys its Charge/Discharge/Balance/alarm badges with 'stale'", () => {
  const p = packConfig(1);
  p.entities.availability = "binary_sensor.bms_1_online";
  const hass = fakeHass(packStates(p, { "binary_sensor.bms_1_online": S("off") }));
  for (const el of [mount("bbc-pack-card", { pack: p }, hass), mount("bbc-bank-card", { bank: {}, packs: [p] }, hass)]) {
    const badges = [...el.shadowRoot.querySelectorAll("[data-status]")].filter((b) => b.classList.contains("badge"));
    assert.equal(badges.length, 3);
    for (const b of badges) {
      assert.ok(b.classList.contains("stale"), b.outerHTML);
      assert.ok(!b.classList.contains("on"), "no green ON for an old value");
      assert.match(b.textContent, / · stale$/);
    }
    const alarm = el.shadowRoot.querySelector(".badge[data-alarm]");
    assert.ok(alarm.classList.contains("stale"));
    assert.equal(squash(alarm), "No BMS alarms · stale");
  }
  assert.match(tokens.BASE_CSS, /\.badge\.stale \{[^}]*color: var\(--bbc-text-secondary\)/);
});

// ---- 3. Temperature units --------------------------------------------------------------

test("temperatures use the entity's unit; 'Not connected' only for exactly 0 °C (32 °F)", () => {
  const p = packConfig(1, { probes: 3 });
  const e = p.entities;
  const F = { unit_of_measurement: "°F", device_class: "temperature" };
  const hass = fakeHass(packStates(p, {
    [e.mos_temp]: S("80.6", F),
    [e.probes[0]]: S("32.0", F), // 0 °C → not connected
    [e.probes[1]]: S("0.0", F), // −17.8 °C: a real (cold) reading
    [e.probes[2]]: S("77.0", F),
  }));
  const el = mount("bbc-pack-card", { pack: p, navigate: false }, hass);
  const tileOf = (k) => squash(el.shadowRoot.querySelector(`[data-key="${k}"]`));
  assert.equal(tileOf("mos_temp"), "MOSFET80.6 °F");
  assert.equal(tileOf("probe_1"), "Temperature 1—Not connected");
  assert.equal(tileOf("probe_2"), "Temperature 20.0 °F");
  // 3.1: the card shows probes 1–2 and MOSFET only; probe 3 counts on the bank row.
  assert.equal(el.shadowRoot.querySelector('[data-key="probe_3"]'), null);
  assert.doesNotMatch(text(el), /°C/);
  const bank = mount("bbc-bank-card", { bank: {}, packs: [p] }, hass);
  assert.equal(squash(bank.shadowRoot.querySelector('[data-key="temperature"]')), "Temperature77.0 °F");
  // A Kelvin entity at 273.15 K is 0 °C as well.
  assert.equal(pack.probeNotConnected(S("273.15", { unit_of_measurement: "K" })), true);
  assert.equal(pack.probeNotConnected(S("0.0", { unit_of_measurement: "°C" })), true);
});

test("bank footer (3.1): only SoC range and Latest data; no temperature, delta or voltage", () => {
  const hass = fakeHass({
    "sensor.t": S("78.6", { unit_of_measurement: "°F", pack_name: "BMS 5" }),
    "sensor.v": S("53.2", { unit_of_measurement: "V", source: "bus_sensor" }),
  });
  const el = mount("bbc-bank-card", { bank: { max_temperature: "sensor.t", voltage: "sensor.v" }, packs: [] }, hass);
  const ctx = squash(el.shadowRoot.querySelector(".context"));
  assert.equal(ctx, "SoC range — · Latest data —");
  // The bus-sensor source is the voltage tile's subtext instead.
  assert.equal(squash(el.shadowRoot.querySelector('[data-key="voltage"]')), "Bank voltage53.20 VBus voltage sensor");
});

// ---- 4. Statistics retry -------------------------------------------------------------------

function capPack() {
  const p = packConfig(0);
  Object.assign(p.entities, {
    capacity_estimate: "sensor.bms_0_capacity_estimate",
    usage_24h: "sensor.bms_0_usage_24h",
    charged_energy: "sensor.bms_0_charged_energy",
    discharged_energy: "sensor.bms_0_discharged_energy",
  });
  return p;
}
const settle = async (el) => {
  await el.settled();
  await new Promise((r) => setTimeout(r, 0));
};
const usageText = (el) => squash(el.shadowRoot.querySelector('[data-key="charged_period"] .val'));

test("statistics: a failed call shows 'Could not load statistics' and retries with backoff", async () => {
  const timers = fakeTimers();
  const saved = { ...capacity.statsTimers };
  Object.assign(capacity.statsTimers, timers);
  try {
    period.setPeriod("30d");
    let fail = 3;
    const ws = (msg) => {
      if (fail > 0) {
        fail -= 1;
        throw new Error("timeout");
      }
      return { [msg.statistic_ids[0]]: [{ start: 0, end: 1, change: 4 }] };
    };
    const p = capPack();
    const hass = fakeHass(packStates(p), { ws });
    const el = mount("bbc-capacity-card", { pack: p }, hass);
    await settle(el);
    assert.equal(usageText(el), "—Could not load statistics");
    // A new hass object does not hammer the recorder.
    el.hass = hass.set({ "sensor.x": S("1") });
    await settle(el);
    assert.equal(hass.wsCalls.length, 1);
    const delays = [];
    for (let i = 0; i < 3; i += 1) {
      delays.push(await timers.fire());
      await settle(el);
    }
    assert.deepEqual(delays, capacity.STATS_RETRY_MS);
    assert.equal(hass.wsCalls.length, 4);
    assert.equal(usageText(el), "4.0 kWh");
    assert.equal(timers.q.length, 0, "no retry after success");
  } finally {
    Object.assign(capacity.statsTimers, saved);
  }
});

test("statistics: the monthly table retries too and says it could not load", async () => {
  const timers = fakeTimers();
  const saved = { ...capacity.statsTimers };
  Object.assign(capacity.statsTimers, timers);
  try {
    let fail = true;
    const ws = () => {
      if (fail) throw new Error("down");
      return {};
    };
    const p = capPack();
    const hass = fakeHass(packStates(p), { ws });
    const el = mount("bbc-capacity-card", { pack: p, detail: true }, hass);
    await settle(el);
    assert.match(text(el), /Usage per month\s*— Could not load statistics/);
    fail = false;
    assert.equal(await timers.fire(), 30_000);
    await settle(el);
    assert.match(text(el), /Usage per month\s*— No recorded usage for this period/);
  } finally {
    Object.assign(capacity.statsTimers, saved);
  }
});

test("statistics: a request failing after the card was detached starts no retry chain", async () => {
  // Review 2 #3: disconnectedCallback clears the timers, but a request still in
  // flight used to schedule a fresh retry when it failed afterwards.
  const timers = fakeTimers();
  const saved = { ...capacity.statsTimers };
  Object.assign(capacity.statsTimers, timers);
  try {
    const rejects = [];
    const ws = () => new Promise((_, reject) => rejects.push(reject));
    const p = capPack();
    const hass = fakeHass(packStates(p), { ws });
    const el = mount("bbc-capacity-card", { pack: p, detail: true }, hass);
    assert.ok(rejects.length >= 1, "requests in flight");
    el.remove();
    for (const reject of rejects) reject(new Error("timeout"));
    await settle(el);
    assert.equal(timers.q.length, 0, "no retry timer for a detached card");
    // Reattached: it fetches again at once (connectedCallback), and a failure
    // now does schedule a retry.
    const calls = hass.wsCalls.length;
    document.body.appendChild(el);
    assert.ok(hass.wsCalls.length > calls, "refetched on reattach");
    for (const reject of rejects.splice(0)) reject(new Error("timeout"));
    await settle(el);
    assert.ok(timers.q.length >= 1, "a connected card retries");
  } finally {
    Object.assign(capacity.statsTimers, saved);
  }
});

// ---- 5. Period selection consistency -------------------------------------------------

test("period: the page keeps its selection; another tab's change switches every card together", () => {
  const p = capPack();
  const a = mount("bbc-capacity-card", { pack: p, statistics: false }, fakeHass(packStates(p)));
  const b = mount("bbc-capacity-period", {}, fakeHass({}));
  period.setPeriod("30d");
  // Storage written behind the page's back (no event): the page does not drift.
  localStorage.setItem(period.STORAGE_KEY, "1y");
  assert.equal(period.getPeriod(), "30d");
  // The real cross-tab signal: a `storage` event.
  window.dispatchEvent(new StorageEvent("storage", { key: period.STORAGE_KEY, newValue: "90d" }));
  assert.equal(period.getPeriod(), "90d");
  assert.equal(a.shadowRoot.querySelector(".trendsec").getAttribute("data-trend-period"), "90d");
  assert.equal(b.shadowRoot.querySelector('[data-period="90d"]').getAttribute("aria-pressed"), "true");
  // Unrelated keys and invalid values are ignored.
  window.dispatchEvent(new StorageEvent("storage", { key: "other", newValue: "1y" }));
  window.dispatchEvent(new StorageEvent("storage", { key: period.STORAGE_KEY, newValue: "bogus" }));
  assert.equal(period.getPeriod(), "90d");
});

test("period: initialised once from storage", () => {
  localStorage.setItem(period.STORAGE_KEY, "1y");
  period.resetPeriodMemory();
  assert.equal(period.getPeriod(), "1y");
});

// ---- 6 + b. Setting row --------------------------------------------------------------------

const RO = "sensor.bms_0_ovp";
const CTRL = "number.bms_0_ovp_control";
const ROW = {
  source_key: "ovp",
  label: "Cell OVP",
  bms_label: "OVP",
  readonly_entity: RO,
  control_entity: CTRL,
  tier: "basic",
  mode_entity: MODE,
  basic_writes_entity: "binary_sensor.jkbms2mqtt_basic_writes",
};
function rowStates(over = {}) {
  return {
    [MODE]: S("active_polling"),
    "binary_sensor.jkbms2mqtt_basic_writes": S("on"),
    [RO]: S("3.650", { unit_of_measurement: "V" }),
    [CTRL]: S("3.650", { unit_of_measurement: "V", min: 1.2, max: 4.5, step: 0.001 }),
    ...over,
  };
}

test("setting row: a control without a known value is not writable (spec §11 condition 4)", () => {
  const el = mount("bbc-setting-row", ROW, fakeHass(rowStates({ [CTRL]: S("unknown", { min: 1.2, max: 4.5 }) })));
  assert.equal(el.shadowRoot.querySelector("[data-editor]"), null);
  assert.equal(el.shadowRoot.querySelector("[data-reason]").textContent, "Current value not received");
  assert.equal(row.writeDecision(fakeHass(rowStates({ [CTRL]: S("unavailable") })), row.BbcSettingRow.prototype.normalizeConfig(ROW)).reason, "Control unavailable");
});

test("setting row: no read-back within 30 s → 'No change read back from BMS', never success", async () => {
  const timers = fakeTimers();
  const saved = { ...row.rowTimers };
  Object.assign(row.rowTimers, timers);
  try {
    const hass = fakeHass(rowStates());
    const el = mount("bbc-setting-row", ROW, hass);
    el.shadowRoot.querySelector("input").value = "3.600";
    el.shadowRoot.querySelector('[data-action="apply"]').click();
    await Promise.resolve();
    await Promise.resolve();
    assert.match(text(el), /waiting for read-back/);
    // A new state object with the same value is not a read-back.
    el.hass = hass.set({ [RO]: S("3.650", { unit_of_measurement: "V" }) });
    assert.match(text(el), /waiting for read-back/);
    assert.equal(await timers.fire(), row.READBACK_TIMEOUT_MS);
    assert.match(text(el), /No change read back from BMS/);
    assert.doesNotMatch(text(el), /Read back from BMS:/);

    // A real read-back in time cancels the timeout.
    el.shadowRoot.querySelector("input").value = "3.600";
    el.shadowRoot.querySelector('[data-action="apply"]').click();
    await Promise.resolve();
    await Promise.resolve();
    el.hass = el.hass.set({ [RO]: S("3.600", { unit_of_measurement: "V" }) });
    assert.match(text(el), /Read back from BMS: 3\.600 V/);
    assert.equal(timers.q.length, 0);
  } finally {
    Object.assign(row.rowTimers, saved);
  }
});

// ---- 7. Bank context: time of the most recent data -----------------------------------------

test("bank context line shows the age of the most recent data and keeps ticking", () => {
  const a = packConfig(1);
  const b = packConfig(2);
  const hass = fakeHass({
    ...packStates(a, { [a.entities.last_seen]: S(new Date(NOW - 40_000).toISOString()) }),
    ...packStates(b, { [b.entities.last_seen]: S(new Date(NOW - 5_000).toISOString()) }),
  });
  const el = mount("bbc-bank-card", { bank: {}, packs: [a, b] }, hass);
  const latest = () => squash(el.shadowRoot.querySelector("[data-latest]"));
  assert.equal(latest(), "Latest data 5s ago");
  assert.ok(el.shadowRoot.querySelector("[data-latest]").getAttribute("title"));
  fmt.clock.now = () => NOW + 60_000;
  el.tick();
  assert.equal(latest(), "Latest data 1m ago");
  const none = mount("bbc-bank-card", { bank: {}, packs: [] }, fakeHass({}));
  assert.equal(squash(none.shadowRoot.querySelector("[data-latest]")), "Latest data —");
});

// ---- a. Color legend: orange direction --------------------------------------------------------

test("Color legend: required spec texts (3.1 cell colours), plus 'Discharging · orange'", () => {
  const required = [
    "Lowest cell · blue border", "Highest cell · red border", "Voltage · amber", "Current · blue",
    "Balance current · purple", "Capacity / cycles · cyan", "ON · green status badge",
    "OFF · grey status badge", "UNKNOWN / stale · grey", "Alarm · red labeled badge",
  ];
  const labels = legend.COLOR_LEGEND.map(([l]) => l);
  assert.deepEqual(labels.filter((l) => required.includes(l)), required);
  const orange = legend.COLOR_LEGEND.find(([l]) => l === "Discharging · orange");
  assert.ok(orange, "orange item present");
  assert.match(orange[1], /Discharging in orange, Charging in blue, Idle in grey/);
  const el = mount("bbc-legend-card", { variant: "bank" }, fakeHass({}));
  assert.ok(el.shadowRoot.querySelector(".sw-orange"));
  assert.match(el.constructor.styles, /\.sw-orange \{ background: var\(--bbc-orange\)/);
});

// ---- c. Annual table ---------------------------------------------------------------------------

test("annual table: a missing change with enough results is a dash, not a second 'Insufficient results'", () => {
  const p = capPack();
  const annual = [
    { year: 2026, first_kwh: 16.0, last_kwh: 15.7, change_pct: null, results: 4, first_utc: "2026-03-10T06:00:00Z", last_utc: "2026-11-25T06:00:00Z" },
    { year: 2025, first_kwh: 16.1, last_kwh: 16.1, change_pct: null, results: 1, first_utc: "2025-05-01T06:00:00Z", last_utc: "2025-05-01T06:00:00Z" },
  ];
  const hass = fakeHass({ ...packStates(p), [p.entities.capacity_estimate]: S("15.8", { annual }) });
  const el = mount("bbc-capacity-card", { pack: p, detail: true, statistics: false }, hass);
  const rows = [...el.shadowRoot.querySelectorAll(".annual tbody tr")].map(squash);
  assert.match(rows[0], /16\.00 → 15\.70 kWh — Not available\s*4/);
  assert.doesNotMatch(rows[0], /Insufficient results/);
  assert.match(rows[1], /Insufficient results\s*1/);
});

// ---- d. Capacity Field legend without packs -------------------------------------------------

test("capacity Field legend with zero packs (bank_only) lists only the bank fields", () => {
  const el = mount("bbc-legend-card", { variant: "capacity", bank_only: true }, fakeHass({}));
  const terms = [...el.shadowRoot.querySelectorAll(".defs dt")].map((d) => d.textContent);
  assert.deepEqual([...terms].sort(), [...legend.CAPACITY_BANK_FIELDS].sort());
  assert.ok(!terms.includes("Accepted runs"));
});

// ---- e. One shared ticker ------------------------------------------------------------------------

test("one shared ticker for the page; only elements with ticking content are ticked", () => {
  cleanup();
  const calls = { set: 0, clear: 0 };
  const saved = { ...base.ticker.timers };
  base.ticker.timers.setInterval = () => {
    calls.set += 1;
    return { unref() {} };
  };
  base.ticker.timers.clearInterval = () => {
    calls.clear += 1;
  };
  try {
    const p = packConfig(1);
    const hass = fakeHass(packStates(p));
    const cards = [mount("bbc-pack-card", { pack: p }, hass), mount("bbc-pack-card", { pack: p }, hass)];
    const leg = mount("bbc-legend-card", { variant: "bank" }, hass);
    assert.equal(calls.set, 1, "one interval for every element");
    assert.equal(base.ticker.members.size, 3);
    const ticked = [];
    for (const el of [...cards, leg]) {
      const orig = el.tick.bind(el);
      el.tick = () => {
        ticked.push(el.tagName.toLowerCase());
        orig();
      };
    }
    base.ticker.tickAll();
    assert.deepEqual(ticked, ["bbc-pack-card", "bbc-pack-card"], "the legend has nothing to tick");
    cleanup();
    assert.equal(base.ticker.members.size, 0);
    assert.equal(calls.clear, 1, "interval stopped when the last element left");
    assert.equal(base.ticker.handle, null);
  } finally {
    Object.assign(base.ticker.timers, saved);
  }
});

// ---- E1. Incomplete bank: every figure shows its labelled subtotal ---------------------------------

test("incomplete bank: current, nominal, alarms and context show labelled subtotals, never totals", () => {
  const sub = (v, extra = {}) => S("unknown", { subtotal: v, subtotal_packs: "5/6", ...extra });
  const B = {
    soc: "sensor.b_soc", current: "sensor.b_cur", voltage: "sensor.b_v", soc_spread: "sensor.b_spread",
    nominal_energy: "sensor.b_nom", alarm_packs: "sensor.b_alarm",
  };
  const hass = fakeHass({
    [B.soc]: sub(77.0),
    [B.current]: sub(-177.337),
    [B.voltage]: sub(53.21, { source: "median_of_packs" }),
    [B.soc_spread]: sub(3),
    [B.nominal_energy]: sub(80.38),
    [B.alarm_packs]: sub(0),
  });
  const el = mount("bbc-bank-card", { bank: B, packs: [] }, hass);
  const tile = (k) => squash(el.shadowRoot.querySelector(`[data-key="${k}"]`));
  assert.equal(tile("soc"), "State of charge—IncompleteSubtotal · 5/6 packs: 77.0 %");
  assert.equal(tile("current"), "Bank current—IncompleteSubtotal · 5/6 packs: -177.3 A");
  assert.equal(tile("nominal_energy"), "Nominal bank capacity—IncompleteSubtotal · 5/6 packs: 80.38 kWh");
  assert.equal(tile("alarm_packs"), "BMS alarmsUNKNOWNIncompleteSubtotal · 5/6 packs: 0 packs alarming");
  assert.doesNotMatch(tile("alarm_packs"), /No BMS alarms/);
  assert.equal(tile("voltage"), "Bank voltage—IncompleteSubtotal · 5/6 packs: 53.21 VMedian of pack voltages");
  const ctx = squash(el.shadowRoot.querySelector(".context"));
  assert.match(ctx, /^SoC range \(Subtotal · 5\/6 packs\): 3 pp · Latest data —$/);
});

// ---- E3. Nominal of an offline pack ---------------------------------------------------------------

test("offline pack: Nominal Ah falls back to the catalog nominal, labelled BMS-configured", () => {
  const p = { ...packConfig(1), nominal: { capacity_ah: 314, voltage_v: 51.2, energy_kwh: 16.077, source: "bms" } };
  const e = p.entities;
  const hass = fakeHass(packStates(p, { [e.nominal_ah]: S("unavailable"), [e.soc]: S("unavailable") }));
  const el = mount("bbc-pack-card", { pack: p }, hass);
  const dd = [...el.shadowRoot.querySelectorAll(".ah div")].find((d) => d.querySelector("dt").textContent === "Nominal");
  assert.equal(squash(dd.querySelector("dd")), "314 AhBMS-configured");
  // Without a catalog nominal the missing state stays explicit.
  const bare = mount("bbc-pack-card", { pack: packConfig(2) }, fakeHass(packStates(packConfig(2), { [packConfig(2).entities.nominal_ah]: S("unavailable") })));
  const dd2 = [...bare.shadowRoot.querySelectorAll(".ah div")].find((d) => d.querySelector("dt").textContent === "Nominal");
  assert.equal(squash(dd2.querySelector("dd")), "—Unavailable");
});

// ---- E4. Freshness wording ----------------------------------------------------------------------------

test("wording: 'Stale' / 'No recent bus data' / 'Not seen for a long time'; 'offline' only for the bridge", () => {
  assert.equal(fmt.freshnessLabel("stale"), "Stale");
  assert.equal(fmt.freshnessLabel("stale", { passive: true }), "No recent bus data");
  assert.equal(fmt.freshnessLabel("not_seen", { passive: true }), "Not seen for a long time");
  assert.equal(fmt.freshnessLabel("stale", { bridgeOffline: true }), "Bridge offline");
  assert.equal(fmt.freshnessLabel("current", { bridgeOffline: true }), "Reporting");
  for (const label of Object.values(fmt.FRESHNESS_LABEL)) assert.doesNotMatch(label, /offline/i);
});

// ---- E5. usage_24h younger than a day --------------------------------------------------------------

test("usage_24h window younger than 24 h is labelled 'Since <time>'", () => {
  const p = capPack();
  const u = (start) => S("1.0", { charged_kwh: 1, discharged_kwh: 1, coverage: 1, gap_s: 0, window_start_utc: start, window_end_utc: new Date(NOW).toISOString() });
  const title = (el) => el.shadowRoot.querySelector("[data-usage-title]").textContent;
  const young = mount("bbc-capacity-card", { pack: p, statistics: false }, fakeHass({ ...packStates(p), [p.entities.usage_24h]: u("2026-12-01T08:30:00Z") }));
  assert.equal(title(young), "Since 1 Dec 2026, 09:30"); // Europe/Amsterdam
  const full = mount("bbc-capacity-card", { pack: p, statistics: false }, fakeHass({ ...packStates(p), [p.entities.usage_24h]: u("2026-11-30T12:00:00Z") }));
  assert.equal(title(full), "Last 24 hours");
});
