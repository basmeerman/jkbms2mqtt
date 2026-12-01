import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";
import { NOW, S, cleanup, fakeHass, mod, mount, packConfig, packStates, text } from "./helpers.mjs";

const period = await mod("period.js");
const trend = await mod("trend.js");
const stats = await mod("stats.js");
const legend = await mod("legend.js");

beforeEach(() => {
  try {
    localStorage.clear();
  } catch {
    // ignore
  }
  period.resetPeriodMemory();
});
afterEach(cleanup);

const iso = (s) => new Date(s).toISOString();

/** Pack config with the C8 capacity entities. */
function capPack(addr = 0) {
  const p = packConfig(addr);
  const b = `bms_${addr}`;
  p.entities.capacity_estimate = `sensor.${b}_capacity_estimate`;
  p.entities.usage_24h = `sensor.${b}_usage_24h`;
  p.entities.charged_energy = `sensor.${b}_charged_energy`;
  p.entities.discharged_energy = `sensor.${b}_discharged_energy`;
  p.nominal = { capacity_ah: 314, voltage_v: 51.2, energy_kwh: 16.077, source: "bms" };
  return p;
}

function run(end, est, { segment = 1, accepted = true, reason = null } = {}) {
  return {
    start_utc: iso(Date.parse(end) - 8 * 3600e3),
    end_utc: end,
    soc_start: 97,
    soc_end: 14,
    net_kwh: 12.9,
    est_full_kwh: accepted ? est : null,
    accepted,
    reason,
    temp_min_c: 11.0,
    temp_max_c: 14.0,
    current_mean_a: -32.1,
    coverage: 1.0,
    profile: "soc_dc_estimate_v1",
    segment,
  };
}

const RUNS = [
  run("2026-11-28T06:00:00Z", null, { segment: 2, accepted: false, reason: "recharge_exceeded" }),
  run("2026-11-25T06:00:00Z", 15.7, { segment: 2 }),
  run("2026-11-05T06:00:00Z", 15.8, { segment: 2 }),
  run("2026-09-20T06:00:00Z", 15.9, { segment: 1 }),
  run("2026-03-10T06:00:00Z", 16.0, { segment: 1 }),
];

function capAttrs(over = {}) {
  return {
    profile: "soc_dc_estimate_v1",
    status: "Estimated",
    accepted_runs: 3,
    max_runs: 3,
    result_range_kwh: [15.7, 15.9],
    last_result_utc: "2026-11-25T06:00:00Z",
    nominal_kwh: 16.077,
    nominal_ah: 314,
    nominal_source: "bms",
    pct_of_nominal: 98.3,
    monitoring_since_utc: "2026-09-01T00:00:00Z",
    first_valid: { kwh: 16.0, utc: "2026-03-10T06:00:00Z" },
    lifetime_change_pct: -1.2,
    lifetime_change_provisional: true,
    lifetime_accepted_runs: 4,
    efc_since_monitoring: 8.6,
    segment: { id: 2, start_utc: "2026-10-01T00:00:00Z", profile: "soc_dc_estimate_v1" },
    runs: RUNS,
    runs_truncated: false,
    annual: [],
    ...over,
  };
}

function capStates(pack, { state = "15.8", attrs = {} } = {}) {
  const e = pack.entities;
  return {
    ...packStates(pack),
    [e.capacity_estimate]: S(state, capAttrs(attrs)),
    [e.usage_24h]: S("10.4", {
      charged_kwh: 11.2,
      discharged_kwh: 10.4,
      charged_ah: 210,
      discharged_ah: 196,
      coverage: 0.985,
      gap_s: 720,
      window_start_utc: "2026-11-30T11:59:00Z",
      window_end_utc: "2026-12-01T11:59:00Z",
    }),
    [e.charged_energy]: S("864.04", { unit_of_measurement: "kWh" }),
    [e.discharged_energy]: S("810.5", { unit_of_measurement: "kWh" }),
  };
}

const DAY = 86_400_000;
/** Fake statistics backend: one row per day with the given change values. */
function statsWs({ days = 30, charged = 2, discharged = 1.5, missingDays = 0 } = {}) {
  return (msg) => {
    if (msg.type !== stats.WS_TYPE) throw new Error("unknown command");
    const start = Date.parse(msg.start_time);
    const end = Date.parse(msg.end_time);
    const step = msg.period === "month" ? 31 * DAY : DAY;
    const out = {};
    for (const id of msg.statistic_ids) {
      out[id] = [];
      let i = 0;
      for (let t = start; t < end && i < days; t += step, i += 1) {
        if (i < missingDays) continue;
        out[id].push({ start: t, end: t + step, change: id.endsWith("_charged_energy") ? charged : discharged });
      }
    }
    return out;
  };
}

const settle = async (el) => {
  await el.settled();
  await new Promise((r) => setTimeout(r, 0));
};

const BANK = {
  capacity_estimate: "sensor.jkbms2mqtt_bank_capacity_estimate",
  usage_24h: "sensor.jkbms2mqtt_bank_usage_24h",
  charged_energy: "sensor.jkbms2mqtt_bank_charged_energy",
  discharged_energy: "sensor.jkbms2mqtt_bank_discharged_energy",
};

function bankAttrs(over = {}) {
  return {
    status: "Estimated",
    availability: "6/6",
    nominal_kwh: 96.46,
    pct_of_nominal: 98.3,
    subtotal_kwh: null,
    subtotal_nominal_kwh: null,
    subtotal_label: null,
    result_date_range: ["2026-10-05T06:00:00Z", "2026-11-28T06:00:00Z"],
    monitoring_since_utc: "2026-09-01T00:00:00Z",
    first_valid: { kwh: 95.98, utc: "2026-10-05T06:00:00Z" },
    lifetime_change_pct: -1.2,
    lifetime_change_provisional: false,
    lifetime_accepted_runs: 18,
    efc_since_monitoring: 8.6,
    trend: [
      { utc: "2026-10-05T06:00:00Z", kwh: 95.0, segment: 1 },
      { utc: "2026-10-20T06:00:00Z", kwh: 94.9, segment: 1 },
      { utc: "2026-11-10T06:00:00Z", kwh: 110.1, segment: 2 },
      { utc: "2026-11-28T06:00:00Z", kwh: 109.9, segment: 2 },
    ],
    segments: [
      { id: 1, start_utc: "2026-09-01T00:00:00Z", end_utc: "2026-11-01T00:00:00Z", members: ["p001", "p002", "p003", "p004", "p005", "p006"], nominal_kwh: 96.46, profile: "soc_dc_estimate_v1" },
      { id: 2, start_utc: "2026-11-01T00:00:00Z", end_utc: null, members: ["p001", "p002", "p003", "p004", "p005", "p006", "p007"], nominal_kwh: 112.54, profile: "soc_dc_estimate_v1" },
    ],
    annual: [],
    ...over,
  };
}

function bankStates(state, attrs) {
  return {
    [BANK.capacity_estimate]: S(state, bankAttrs(attrs)),
    [BANK.usage_24h]: S("60.1", { charged_kwh: 66.0, discharged_kwh: 60.1, coverage: 1, gap_s: 0, window_start_utc: "2026-11-30T11:59:00Z", window_end_utc: "2026-12-01T11:59:00Z" }),
    [BANK.charged_energy]: S("864.0", { unit_of_measurement: "kWh" }),
    [BANK.discharged_energy]: S("810.0", { unit_of_measurement: "kWh" }),
  };
}

/** Text of a tile with element boundaries as spaces (what a reader sees). */
function spaced(node) {
  const out = [];
  const walk = (n) => {
    if (n.nodeType === 3) out.push(n.textContent);
    else for (const c of n.childNodes) walk(c);
  };
  walk(node);
  return out.join(" ").replace(/\s+/g, " ").trim();
}
const tileText = (el, key) => spaced(el.shadowRoot.querySelector(`[data-key="${key}"]`));

// ---- bank aggregation ----------------------------------------------------------

test("CAP-08: complete bank shows sum, nominal, ratio, availability, status and date range", () => {
  const el = mount("bbc-capacity-card", { mode: "bank", bank: BANK, statistics: false }, fakeHass(bankStates("94.80")));
  assert.equal(tileText(el, "bank_estimate"), "Estimated bank capacity 94.80 kWh");
  assert.equal(tileText(el, "bank_nominal"), "Nominal bank capacity 96.46 kWh");
  assert.equal(tileText(el, "bank_ratio"), "Estimate / nominal 98.3 %");
  assert.equal(tileText(el, "availability"), "Estimate availability 6/6 packs");
  assert.equal(tileText(el, "bank_status"), "Status Estimated");
  assert.equal(tileText(el, "date_range"), "Result date range 5 Oct 2026 – 28 Nov 2026");
  assert.equal(el.shadowRoot.querySelector(".subtotal"), null);
  assert.ok(el.shadowRoot.querySelector(".ratio"));
});

test("CAP-09: Incomplete bank shows no total; subtotal is labelled and uses the same subset", () => {
  // Even a (buggy) numeric state must not be shown as the bank total when Incomplete.
  for (const state of ["unknown", "78.90"]) {
    const attrs = { status: "Incomplete", availability: "5/6", pct_of_nominal: null, subtotal_kwh: 78.9, subtotal_nominal_kwh: 80.38, subtotal_label: "Available subtotal · 5/6 packs" };
    const el = mount("bbc-capacity-card", { mode: "bank", bank: BANK, statistics: false }, fakeHass(bankStates(state, attrs)));
    assert.equal(tileText(el, "bank_estimate"), "Estimated bank capacity — Incomplete");
    assert.equal(tileText(el, "bank_ratio"), "Estimate / nominal — Incomplete");
    assert.equal(tileText(el, "bank_status"), "Status Incomplete");
    assert.equal(tileText(el, "availability"), "Estimate availability 5/6 packs");
    const sub = el.shadowRoot.querySelector(".subtotal").textContent.replace(/\s+/g, " ");
    // 78.9 / 80.38 = 98.16 % — numerator and denominator from the same 5 packs.
    assert.equal(sub, "Available subtotal · 5/6 packs: 78.90 kWh of 80.38 kWh nominal · 98.2 % of the same packs' nominal. Not the bank total.");
    assert.equal(el.shadowRoot.querySelector(".ratio"), null, "no bar for an incomplete bank");
    assert.doesNotMatch(text(el), /Estimated bank capacity\s*78/);
    cleanup();
  }
});

test("CAP-09: subtotal without a same-subset nominal shows no percentage", () => {
  const attrs = { status: "Incomplete", availability: "5/6", subtotal_kwh: 78.9, subtotal_nominal_kwh: null };
  const el = mount("bbc-capacity-card", { mode: "bank", bank: BANK, statistics: false }, fakeHass(bankStates("unknown", attrs)));
  const sub = el.shadowRoot.querySelector(".subtotal").textContent;
  assert.match(sub, /Available subtotal · 5\/6 packs: 78\.90 kWh/);
  assert.doesNotMatch(sub, /%/);
});

test("bank Provisional status and unknown estimate entity", () => {
  const el = mount("bbc-capacity-card", { mode: "bank", bank: BANK, statistics: false }, fakeHass(bankStates("94.80", { status: "Provisional" })));
  assert.equal(tileText(el, "bank_status"), "Status Provisional");
  assert.equal(tileText(el, "bank_estimate"), "Estimated bank capacity 94.80 kWh");
  cleanup();
  const none = mount("bbc-capacity-card", { mode: "bank", bank: BANK, statistics: false }, fakeHass({}));
  assert.equal(tileText(none, "bank_estimate"), "Estimated bank capacity — Not received");
  assert.equal(tileText(none, "bank_ratio"), "Estimate / nominal — Not received");
  assert.equal(tileText(none, "date_range"), "Result date range — No contributing runs");
  assert.doesNotMatch(text(none), /(^|[^\d.,])0([.,]0+)? kWh/);
});

test("CAP-12: bank lifetime fields, segments and annual development", () => {
  const annual = [
    { year: 2026, segment: 1, first_kwh: 95.98, last_kwh: 94.8, change_pct: -1.23, results: 4, first_utc: "2026-10-05T06:00:00Z", last_utc: "2026-11-28T06:00:00Z", label: null },
    { year: 2027, segment: 2, first_kwh: 110.1, last_kwh: 110.1, change_pct: 0, results: 1, first_utc: "2027-01-05T06:00:00Z", last_utc: "2027-01-05T06:00:00Z", label: null },
  ];
  const el = mount("bbc-capacity-card", { mode: "bank", bank: BANK, statistics: false }, fakeHass(bankStates("94.80", { annual })));
  assert.equal(tileText(el, "monitoring_since"), "Monitoring since 1 Sep 2026");
  assert.equal(tileText(el, "first_valid"), "First valid capacity estimate 95.98 kWh 5 Oct 2026");
  assert.equal(tileText(el, "lifetime_change"), "Lifetime capacity change -1.2 %");
  assert.equal(tileText(el, "lifetime_charged"), "Lifetime charged energy 864.0 kWh");
  assert.equal(tileText(el, "lifetime_discharged"), "Lifetime discharged energy 810.0 kWh");
  assert.equal(tileText(el, "efc"), "Equivalent full cycles 8.6");
  assert.equal(tileText(el, "lifetime_runs"), "Lifetime accepted runs 18 pack runs");
  const t = text(el);
  assert.match(t, /Configuration segment Segment 2 · since 1 Nov 2026 · 7 packs · soc_dc_estimate_v1 · 2 segments in total/);
  const rows = [...el.shadowRoot.querySelectorAll(".annual tbody tr")].map(spaced);
  assert.equal(rows[0], "2026 · segment 1 95.98 → 94.80 kWh -1.2 % 4 5 Oct 2026 – 28 Nov 2026");
  assert.match(rows[1], /Insufficient results/, "one result is not annualised");
  // 24 h usage keeps its own window and coverage.
  assert.match(t, /Last 24 hours Charged energy\s*66\.00 kWh Discharged energy\s*60\.10 kWh Data coverage\s*100\.0 % Measurement gaps\s*None/);
});

test("bank trend: segments are not connected and each has its own nominal line", () => {
  const el = mount("bbc-capacity-card", { mode: "bank", bank: BANK, statistics: false }, fakeHass(bankStates("94.80")));
  const svg = el.shadowRoot.querySelector(".trend svg");
  const lines = [...svg.querySelectorAll("polyline.seg")];
  assert.deepEqual(lines.map((l) => l.getAttribute("data-segment")), ["1", "2"]);
  for (const l of lines) assert.equal(l.getAttribute("points").split(" ").length, 2);
  assert.equal(svg.querySelectorAll("line.boundary").length, 1);
  const nominal = [...svg.querySelectorAll("line.nominal")];
  assert.equal(nominal.length, 2);
  assert.notEqual(nominal[0].getAttribute("y1"), nominal[1].getAttribute("y1"));
  assert.match(svg.getAttribute("aria-label"), /4 results from 5 Oct 2026 – 28 Nov 2026, 94\.90–110\.10 kWh; nominal 96\.46 \/ 112\.54 kWh; 2 configuration segments\./);
});

// ---- per-pack card ---------------------------------------------------------------

test("CAP-04: no valid run → 'No valid run yet', no percentage, no 100 %", () => {
  const pack = capPack();
  const attrs = { status: "No valid run yet", accepted_runs: 0, pct_of_nominal: null, result_range_kwh: null, last_result_utc: null, first_valid: null, lifetime_change_pct: null, runs: [] };
  const el = mount("bbc-capacity-card", { pack, statistics: false }, fakeHass(capStates(pack, { state: "unknown", attrs })));
  assert.equal(tileText(el, "estimate"), "Estimated capacity No valid run yet");
  assert.equal(tileText(el, "ratio"), "Estimate / nominal — No valid run yet");
  assert.equal(tileText(el, "accepted_runs"), "Accepted runs 0/3");
  assert.equal(el.shadowRoot.querySelector(".ratio"), null);
  assert.equal(el.shadowRoot.querySelector("[data-status]").textContent, "No valid run yet");
  assert.match(text(el), /No capacity results in this period/);
  assert.doesNotMatch(text(el), /100([.,]0)?\s*%/);
});

test("pack estimate entity unavailable → dash with reason, not 'No valid run yet'", () => {
  const pack = capPack();
  const st = capStates(pack);
  st[pack.entities.capacity_estimate] = S("unavailable");
  const el = mount("bbc-capacity-card", { pack, statistics: false }, fakeHass(st));
  assert.equal(tileText(el, "estimate"), "Estimated capacity — Unavailable");
  assert.equal(el.shadowRoot.querySelector("[data-status]").textContent, "Estimate unavailable");
});

test("Provisional · 1/3 renders the run count and provisional status", () => {
  const pack = capPack();
  const attrs = { status: "Provisional · 1/3", accepted_runs: 1, result_range_kwh: [15.7, 15.7] };
  const el = mount("bbc-capacity-card", { pack, statistics: false }, fakeHass(capStates(pack, { state: "15.7", attrs })));
  assert.equal(el.shadowRoot.querySelector("[data-status]").textContent, "Provisional · 1/3");
  assert.equal(tileText(el, "accepted_runs"), "Accepted runs 1/3 Provisional");
  assert.equal(tileText(el, "result_range"), "Result range 15.70–15.70 kWh");
  assert.equal(tileText(el, "last_result"), "Last result 25 Nov 2026");
});

test("estimate above nominal is shown unclamped (spec §5)", () => {
  const pack = capPack();
  const el = mount("bbc-capacity-card", { pack, statistics: false }, fakeHass(capStates(pack, { state: "16.9", attrs: { pct_of_nominal: 105.12 } })));
  assert.equal(tileText(el, "estimate"), "Estimated capacity 16.90 kWh");
  assert.equal(tileText(el, "ratio"), "Estimate / nominal 105.1 %");
  const bar = el.shadowRoot.querySelector(".ratio");
  assert.equal(bar.getAttribute("aria-label"), "Estimate / nominal 105.1 %");
  const nominalAt = parseFloat(bar.querySelector(".rnom").style.left);
  assert.ok(nominalAt < 100 && nominalAt > 90, `nominal marker inside the bar at ${nominalAt}%`);
  assert.equal(parseFloat(bar.querySelector(".rfill").style.width), 100);
  // Without pct_of_nominal the ratio is computed, still unclamped.
  cleanup();
  const el2 = mount("bbc-capacity-card", { pack, statistics: false }, fakeHass(capStates(pack, { state: "16.9", attrs: { pct_of_nominal: null } })));
  assert.equal(tileText(el2, "ratio"), "Estimate / nominal 105.1 %");
});

test("CAP-07: provenance, nominal source, BMS values and EFC stay separate", () => {
  const pack = capPack();
  pack.entities.soh = "sensor.bms_0_state_of_health";
  const st = { ...capStates(pack), [pack.entities.soh]: S("100", { unit_of_measurement: "%" }) };
  const el = mount("bbc-capacity-card", { pack, detail: true, statistics: false }, fakeHass(st));
  const t = text(el);
  assert.match(t, /Estimate based on DC energy and BMS SoC · Profile soc_dc_estimate_v1/);
  assert.equal(tileText(el, "nominal"), "Nominal capacity 16.08 kWh 314 Ah · source: BMS");
  assert.equal(tileText(el, "remaining"), "Remaining capacity 248.1 Ah");
  assert.equal(tileText(el, "soh"), "BMS SoH 100 %");
  assert.equal(tileText(el, "bms_cycles"), "BMS cycles 12");
  assert.equal(tileText(el, "efc_detail"), "EFC since monitoring 8.6");
  assert.doesNotMatch(t, /healthy/i);
  // SoH not configured → explicit, not 100 %.
  cleanup();
  const el2 = mount("bbc-capacity-card", { pack: capPack(), detail: true, statistics: false }, fakeHass(capStates(capPack())));
  assert.equal(tileText(el2, "soh"), "BMS SoH — Not configured");
});

test("detail: results list with SoC, kWh, temperature, current in A and rejection reason", () => {
  const pack = capPack();
  const el = mount("bbc-capacity-card", { pack, detail: true, statistics: false }, fakeHass(capStates(pack)));
  const rows = [...el.shadowRoot.querySelectorAll(".runs tbody tr")];
  assert.equal(rows.length, RUNS.length);
  const first = spaced(rows[0]);
  assert.match(first, /97 % → 14 %/);
  assert.match(first, /11\.0–14\.0 °C/);
  assert.match(first, /-32\.1 A/);
  assert.match(first, /Rejected: Charging within the run above tolerance/);
  assert.equal(rows[0].getAttribute("data-accepted"), "0");
  const second = spaced(rows[1]);
  assert.match(second, /12\.90 15\.70/);
  assert.match(second, /Accepted/);
  assert.match(text(el), /Rejected run 1 of 5 listed runs/);
  assert.equal(el.shadowRoot.querySelector("a.nav"), null, "detail card is not a link");
  assert.ok(el.shadowRoot.querySelector(".period"), "detail card carries the period selector");
});

test("detail: runs_truncated note and empty results list", () => {
  const pack = capPack();
  const el = mount("bbc-capacity-card", { pack, detail: true, statistics: false }, fakeHass(capStates(pack, { attrs: { runs_truncated: true } })));
  assert.match(text(el), /Showing the latest 5 runs/);
  cleanup();
  const el2 = mount("bbc-capacity-card", { pack, detail: true, statistics: false }, fakeHass(capStates(pack, { attrs: { runs: [] } })));
  assert.match(text(el2), /No runs recorded yet\./);
  assert.match(text(el2), /Annual capacity development\s*Insufficient results/);
});

// ---- period selection (CAP-11) --------------------------------------------------

test("CAP-11: Lifetime is the default; a period filters trend and usage, never the headline", async () => {
  const pack = capPack();
  const hass = fakeHass(capStates(pack), { ws: statsWs({ days: 30, missingDays: 1 }) });
  const el = mount("bbc-capacity-card", { pack }, hass);
  const other = mount("bbc-capacity-card", { pack: capPack(2) }, fakeHass(capStates(capPack(2)), { ws: statsWs() }));
  assert.equal(period.getPeriod(), "lifetime");
  const headline = tileText(el, "estimate");
  assert.equal(headline, "Estimated capacity 15.80 kWh");
  assert.equal(el.shadowRoot.querySelector(".trend").getAttribute("data-points"), "4");
  assert.equal(hass.wsCalls.length, 0, "Lifetime uses the lifetime counters, no statistics call");
  assert.equal(tileText(el, "charged_period"), "Charged energy 864.0 kWh");

  period.setPeriod("30d");
  assert.equal(localStorage.getItem(period.STORAGE_KEY), "30d");
  // Both cards follow the shared selection.
  for (const card of [el, other]) assert.equal(card.shadowRoot.querySelector(".trendsec").getAttribute("data-trend-period"), "30d");
  assert.equal(tileText(el, "charged_period"), "Charged energy — Loading");
  await settle(el);
  // 30 days before 1 Dec 12:00Z: only the 5 Nov and 25 Nov results remain.
  assert.equal(el.shadowRoot.querySelector(".trend").getAttribute("data-points"), "2");
  assert.equal(tileText(el, "estimate"), headline, "headline unchanged");
  assert.equal(tileText(el, "charged_period"), "Charged energy 58.0 kWh"); // 29 recorded days × 2
  assert.equal(tileText(el, "discharged_period"), "Discharged energy 43.5 kWh");
  assert.equal(tileText(el, "coverage_period"), "Data coverage 29 of 30 days with records");
  assert.match(text(el), /Period 1 Nov 2026 – 30 Nov 2026 \(30 full local days\)/);

  period.setPeriod("90d");
  await settle(el);
  assert.equal(el.shadowRoot.querySelector(".trend").getAttribute("data-points"), "3");
  period.setPeriod("1y");
  await settle(el);
  assert.equal(el.shadowRoot.querySelector(".trend").getAttribute("data-points"), "4");
  assert.equal(tileText(el, "estimate"), headline);
});

test("CAP-11: an empty period says so instead of drawing a fictitious line", () => {
  const pack = capPack();
  const runs = [run("2026-03-10T06:00:00Z", 16.0)];
  period.setPeriod("30d");
  const el = mount("bbc-capacity-card", { pack, statistics: false }, fakeHass(capStates(pack, { attrs: { runs } })));
  assert.match(text(el), /No capacity results in this period/);
  assert.equal(el.shadowRoot.querySelector(".trend svg"), null);
  assert.equal(tileText(el, "estimate"), "Estimated capacity 15.80 kWh");
});

test("period selector buttons switch every card; choice survives blocked storage", () => {
  const pack = capPack();
  const bank = mount("bbc-capacity-card", { mode: "bank", bank: BANK, statistics: false }, fakeHass(bankStates("94.80")));
  const card = mount("bbc-capacity-card", { pack, statistics: false }, fakeHass(capStates(pack)));
  const standalone = mount("bbc-capacity-period", {}, fakeHass({}));
  const btn = bank.shadowRoot.querySelector('[data-period="90d"]');
  assert.equal(bank.shadowRoot.querySelector('[data-period="lifetime"]').getAttribute("aria-pressed"), "true");
  btn.click();
  assert.equal(card.shadowRoot.querySelector(".trendsec").getAttribute("data-trend-period"), "90d");
  assert.equal(standalone.shadowRoot.querySelector('[data-period="90d"]').getAttribute("aria-pressed"), "true");
  assert.equal(card.shadowRoot.querySelector(".period"), null, "no control inside the navigation link");

  // Blocked storage: reading/writing throws → in-memory choice still works.
  const desc = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  Object.defineProperty(globalThis, "localStorage", { configurable: true, get() { throw new Error("SecurityError"); } });
  try {
    assert.equal(period.setPeriod("1y"), true);
    assert.equal(period.getPeriod(), "1y");
    assert.equal(period.setPeriod("bogus"), false);
  } finally {
    Object.defineProperty(globalThis, "localStorage", desc);
  }
  // A disconnected card stops listening.
  card.remove();
  const n = card.renderCount;
  period.setPeriod("30d");
  assert.equal(card.renderCount, n);
});

// ---- statistics (C8 long periods) --------------------------------------------------

test("statistics WS payload matches recorder/statistics_during_period", async () => {
  const pack = capPack();
  period.setPeriod("30d");
  const hass = fakeHass(capStates(pack), { ws: statsWs() });
  const el = mount("bbc-capacity-card", { pack }, hass);
  await settle(el);
  assert.equal(hass.wsCalls.length, 1);
  // Europe/Amsterdam: today starts 2026-12-01 00:00 local = 2026-11-30T23:00Z.
  assert.deepEqual(hass.wsCalls[0], {
    type: "recorder/statistics_during_period",
    start_time: "2026-10-31T23:00:00.000Z",
    end_time: "2026-11-30T23:00:00.000Z",
    statistic_ids: ["jkbms2mqtt:p001_charged_energy", "jkbms2mqtt:p001_discharged_energy"],
    period: "day",
    types: ["change"],
  });
  // Same window → no repeated call on a new hass object.
  el.hass = hass.set({ [pack.entities.usage_24h]: S("11") });
  await settle(el);
  assert.equal(hass.wsCalls.length, 1);

  const bank = mount("bbc-capacity-card", { mode: "bank", bank: BANK }, fakeHass(bankStates("94.80"), { ws: statsWs() }));
  await settle(bank);
  assert.deepEqual(bank.hass.wsCalls[0].statistic_ids, ["jkbms2mqtt:bank_charged_energy", "jkbms2mqtt:bank_discharged_energy"]);
});

test("statistics without rows → '—' with 'No recorded usage for this period'; a failed call says so; never 0", async () => {
  const pack = capPack();
  period.setPeriod("90d");
  for (const ws of [() => ({}), () => ({ "jkbms2mqtt:p001_charged_energy": [{ start: 0, end: 1, change: null }] })]) {
    const el = mount("bbc-capacity-card", { pack }, fakeHass(capStates(pack), { ws }));
    await settle(el);
    assert.equal(tileText(el, "charged_period"), "Charged energy — No recorded usage for this period");
    assert.equal(tileText(el, "discharged_period"), "Discharged energy — No recorded usage for this period");
    assert.equal(tileText(el, "coverage_period"), "Data coverage — No recorded usage for this period");
    assert.doesNotMatch(text(el), /(^|[^\d.,])0([.,]0+)? kWh/);
    cleanup();
  }
  // A failing call (or no callWS at all, very old frontend) is an error, not "no usage".
  const failing = mount("bbc-capacity-card", { pack }, fakeHass(capStates(pack)));
  await settle(failing);
  assert.equal(tileText(failing, "charged_period"), "Charged energy — Could not load statistics");
  assert.doesNotMatch(text(failing), /No recorded usage/);
  cleanup();
  const h = fakeHass(capStates(pack));
  delete h.callWS;
  const el = mount("bbc-capacity-card", { pack }, h);
  await settle(el);
  assert.equal(tileText(el, "charged_period"), "Charged energy — Could not load statistics");
});

test("detail monthly usage via period: month, months without records stay empty", async () => {
  const pack = capPack();
  const hass = fakeHass(capStates(pack), { ws: statsWs({ days: 2 }) });
  const el = mount("bbc-capacity-card", { pack, detail: true }, hass);
  assert.match(text(el), /Usage per month\s*— Loading/);
  await settle(el);
  const call = hass.wsCalls.find((c) => c.period === "month");
  // Monitoring since 1 Sep 2026 → months Sep..Nov, complete days up to 30 Nov.
  assert.equal(call.start_time, "2026-08-31T22:00:00.000Z");
  assert.equal(call.end_time, "2026-11-30T23:00:00.000Z");
  const rows = [...el.shadowRoot.querySelectorAll(".monthly tbody tr")].map(spaced);
  assert.deepEqual(rows, ["Sep 2026 2.0 kWh 1.5 kWh", "Oct 2026 2.0 kWh 1.5 kWh", "Nov 2026 — No records — No records"]);
  cleanup();
  const failing = mount("bbc-capacity-card", { pack, detail: true }, fakeHass(capStates(pack)));
  await settle(failing);
  assert.match(text(failing), /Usage per month\s*— Could not load statistics/);
});

test("stats helpers: summarize, day count across DST, monthly rows", () => {
  const ids = stats.statisticIds("p009");
  assert.deepEqual(ids, { charged: "jkbms2mqtt:p009_charged_energy", discharged: "jkbms2mqtt:p009_discharged_energy" });
  // 25 h day at the end of DST (Europe/Amsterdam, 25 Oct 2026).
  const a = period.zonedMidnight(2026, 10, 25, "Europe/Amsterdam");
  const b = period.zonedMidnight(2026, 10, 26, "Europe/Amsterdam");
  assert.equal(new Date(a).toISOString(), "2026-10-24T22:00:00.000Z");
  assert.equal(b - a, 25 * 3600e3);
  assert.equal(stats.dayCount(a, b), 1);
  assert.equal(stats.summarizeUsage(null, ids, { start: a, end: b, period: "month" }).charged_kwh, null);
  // Unknown time zone falls back to UTC instead of throwing.
  assert.equal(period.zonedDayStart(NOW, "Not/AZone"), Date.parse("2026-12-01T00:00:00Z"));
});

test("pack 24 h usage: coverage, gaps and window; missing entity is not zero", () => {
  const pack = capPack();
  const el = mount("bbc-capacity-card", { pack, statistics: false }, fakeHass(capStates(pack)));
  assert.equal(tileText(el, "charged_24h"), "Charged energy 11.20 kWh");
  assert.equal(tileText(el, "coverage_24h"), "Data coverage 98.5 %");
  assert.equal(tileText(el, "gaps_24h"), "Measurement gaps 12m");
  assert.match(text(el), /Period 30 Nov 2026, 12:59 – 1 Dec 2026, 12:59/);
  cleanup();
  const st = capStates(pack);
  delete st[pack.entities.usage_24h];
  const el2 = mount("bbc-capacity-card", { pack, statistics: false }, fakeHass(st));
  assert.equal(tileText(el2, "charged_24h"), "Charged energy — Not received");
  assert.equal(tileText(el2, "gaps_24h"), "Measurement gaps — Not received");
});

// ---- trend unit behaviour ------------------------------------------------------------

test("trend: simplification keeps extrema and segment edges; segments never joined", () => {
  const pts = [];
  for (let i = 0; i < 600; i += 1) pts.push({ t: Date.UTC(2025, 0, 1) + i * DAY, kwh: 16 + Math.sin(i / 7) * 0.3 + (i === 250 ? -2 : 0), segment: i < 400 ? 1 : 2 });
  const out = trend.simplify(pts, 100);
  assert.ok(out.length < pts.length && out.length <= 100 + 4, `simplified to ${out.length}`);
  const min = pts.reduce((m, p) => (p.kwh < m.kwh ? p : m));
  const max = pts.reduce((m, p) => (p.kwh > m.kwh ? p : m));
  assert.ok(out.includes(min), "minimum kept");
  assert.ok(out.includes(max) || out.some((p) => p.kwh === max.kwh), "maximum kept");
  for (const edge of [pts[0], pts[399], pts[400], pts[599]]) assert.ok(out.includes(edge), "segment edge kept");
  assert.deepEqual(out.map((p) => p.t), [...out.map((p) => p.t)].sort((x, y) => x - y), "time order kept");
  assert.equal(trend.simplify(pts.slice(0, 10), 100).length, 10);

  const html = trend.renderTrend(pts, { nominal: [{ from: null, to: null, kwh: 16.077 }], now: pts[599].t, max: 100 });
  const div = document.createElement("div");
  div.innerHTML = html;
  assert.equal(div.querySelectorAll("polyline.seg").length, 2);
  assert.equal(div.querySelectorAll("line.boundary").length, 1);
  assert.match(div.querySelector("svg").getAttribute("aria-label"), /Showing \d+ of 600 points/);
  assert.ok(div.querySelectorAll("circle.pt").length <= 104);
  // Median line exists per segment and is separately styled.
  assert.equal(div.querySelectorAll("polyline.median").length, 2);
});

test("trend: single point, median of even windows, run normalisation", () => {
  const pts = trend.toPoints([{ end_utc: "2026-11-25T06:00:00Z", est_full_kwh: 15.7, segment: 1 }, { utc: "x", kwh: 1 }, { utc: "2026-11-26T06:00:00Z", kwh: null }]);
  assert.equal(pts.length, 1);
  const div = document.createElement("div");
  div.innerHTML = trend.renderTrend(pts, { now: NOW });
  assert.equal(div.querySelectorAll("circle.pt").length, 1);
  assert.equal(div.querySelectorAll("polyline").length, 0);
  assert.match(div.querySelector("svg").getAttribute("aria-label"), /1 result from 25 Nov 2026/);
  const med = trend.medianLine([{ t: 1, kwh: 1, segment: 1 }, { t: 2, kwh: 3, segment: 1 }]);
  assert.deepEqual(med[0].map((p) => p.kwh), [1, 2]);
});

// ---- CAP-10, UI-01, theme -----------------------------------------------------------

function displayedFields(el) {
  return new Set([...el.shadowRoot.querySelectorAll("[data-field]")].map((n) => n.getAttribute("data-field")));
}
const legendTerms = (el) => [...el.shadowRoot.querySelectorAll("dt")].map((d) => d.textContent);

test("CAP-10: the Field legend explains exactly the fields displayed", () => {
  const pack = capPack();
  const hass = fakeHass({ ...capStates(pack), ...bankStates("94.80") });
  const bank = mount("bbc-capacity-card", { mode: "bank", bank: BANK, statistics: false }, hass);
  const card = mount("bbc-capacity-card", { pack, statistics: false }, hass);
  const detail = mount("bbc-capacity-card", { pack, detail: true, statistics: false }, hass);
  const all = new Set(legend.FIELD_LEGEND.map(([t]) => t));

  assert.deepEqual(displayedFields(bank), new Set(legend.CAPACITY_BANK_FIELDS));
  assert.deepEqual(displayedFields(card), new Set(legend.CAPACITY_PACK_FIELDS));
  assert.deepEqual(displayedFields(detail), new Set(legend.CAPACITY_DETAIL_FIELDS));
  for (const f of displayedFields(detail)) assert.ok(all.has(f), f);

  const page = new Set([...displayedFields(bank), ...displayedFields(card)]);
  const capLegend = mount("bbc-legend-card", { variant: "capacity" }, hass);
  assert.deepEqual(new Set(legendTerms(capLegend)), page);
  const packLegend = mount("bbc-legend-card", { variant: "pack" }, hass);
  const packTerms = legendTerms(packLegend).filter((t) => all.has(t));
  assert.deepEqual(new Set(packTerms), displayedFields(detail));
  // Same definitions as the contract text.
  for (const [t, d] of legend.FIELD_LEGEND) {
    if (page.has(t)) assert.ok(text(capLegend).includes(`${t}${d}`) || text(capLegend).includes(d), t);
  }
});

test("UI-01: capacity, period and history cards render no W/kW or power text", () => {
  const pack = capPack();
  const hass = fakeHass({ ...capStates(pack), ...bankStates("94.80") });
  const els = [
    mount("bbc-capacity-card", { mode: "bank", bank: BANK, statistics: false }, hass),
    mount("bbc-capacity-card", { pack, statistics: false }, hass),
    mount("bbc-capacity-card", { pack, detail: true, statistics: false }, hass),
    mount("bbc-capacity-period", {}, hass),
    mount("bbc-history-card", { groups: [{ title: "Current", entities: [pack.entities.current] }] }, hass),
  ];
  for (const el of els) {
    const t = text(el) + " " + [...el.shadowRoot.querySelectorAll("[aria-label]")].map((n) => n.getAttribute("aria-label")).join(" ");
    assert.ok(t.length > 0);
    assert.doesNotMatch(t, /\bk?W\b/, `${el.tagName}: DC power unit rendered`);
    assert.doesNotMatch(t, /power/i, `${el.tagName}: power text rendered`);
    assert.doesNotMatch(t, /healthy/i);
  }
});

test("VIS-02/VIS-08: capacity card follows HA dark mode and uses only theme tokens", () => {
  const pack = capPack();
  let hass = fakeHass(capStates(pack), { dark: false });
  const el = mount("bbc-capacity-card", { pack, statistics: false }, hass);
  assert.equal(el.getAttribute("data-mode"), "light");
  hass = hass.set({}, { dark: true });
  el.hass = hass;
  assert.equal(el.getAttribute("data-mode"), "dark");
  const css = el.shadowRoot.querySelector("style").textContent;
  assert.doesNotMatch(css, /prefers-color-scheme/);
  // No hard-coded colours in the new styles: every colour is a --bbc-* token.
  const own = [trend.TREND_CSS, period.PERIOD_CSS, el.constructor.styles.split("@container")[0]].join("\n");
  assert.doesNotMatch(own.replace(/var\(--[a-z-]+\)/g, ""), /#[0-9a-f]{3,6}\b|rgb\(/i);
});

test("config validation and re-render discipline", () => {
  assert.throws(() => document.createElement("bbc-capacity-card").setConfig({ mode: "nope", pack: capPack() }));
  assert.throws(() => document.createElement("bbc-capacity-card").setConfig({ mode: "pack" }));
  const pack = capPack();
  let hass = fakeHass({ ...capStates(pack), "light.kitchen": S("off") });
  const el = mount("bbc-capacity-card", { pack, statistics: false }, hass);
  const n = el.renderCount;
  hass = hass.set({ "light.kitchen": S("on") });
  el.hass = hass;
  assert.equal(el.renderCount, n);
  hass = hass.set({ [pack.entities.capacity_estimate]: S("15.6", capAttrs()) });
  el.hass = hass;
  assert.equal(el.renderCount, n + 1);
  assert.equal(el.getCardSize(), 8);
  assert.deepEqual(el.getGridOptions(), { columns: 6 });
  const bank = mount("bbc-capacity-card", { mode: "bank", bank: BANK, statistics: false }, hass);
  const detail = mount("bbc-capacity-card", { pack, detail: true, statistics: false }, hass);
  const sel = mount("bbc-capacity-period", { title: "History" }, hass);
  assert.equal(bank.getCardSize(), 10);
  assert.equal(detail.getCardSize(), 16);
  assert.deepEqual(detail.getGridOptions(), { columns: "full" });
  assert.equal(sel.getCardSize(), 2);
  assert.deepEqual(sel.getGridOptions(), { columns: "full" });
  assert.match(text(sel), /^History/);
});

test("detail: monitoring started today → no monthly request, no fictitious months", () => {
  const pack = capPack();
  const hass = fakeHass(capStates(pack, { attrs: { monitoring_since_utc: "2026-12-01T08:00:00Z" } }), { ws: statsWs() });
  const el = mount("bbc-capacity-card", { pack, detail: true }, hass);
  assert.equal(hass.wsCalls.filter((c) => c.period === "month").length, 0);
  assert.match(text(el), /Usage per month\s*— No recorded usage for this period/);
});

test("simplify keeps tiny segments whole", () => {
  const pts = [{ t: 1, kwh: 1, segment: 1 }];
  for (let i = 0; i < 50; i += 1) pts.push({ t: 10 + i, kwh: 16 + (i % 5), segment: 2 });
  const out = trend.simplify(pts, 10);
  assert.equal(out[0], pts[0]);
  assert.ok(out.length <= 14);
});
