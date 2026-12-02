// <bbc-capacity-card> (spec §5 Capacity, §6 Capaciteitsdetails; contract C8).
//
// Two modes:
//   mode: bank  — "Battery bank capacity" aggregation block on top of the
//                 Capacity view, with the shared period selector and the bank
//                 trend + annual development.
//   mode: pack  — the per-pack capacity card (default). With `detail: true`
//                 (pack detail page) it adds the results list, monthly usage
//                 and BMS-reported values next to EFC.
//
// Rules made visible here:
// - The headline estimate is the backend's median of ≤ 3 runs; it never
//   changes with the selected history period (CAP-11).
// - No estimate → "No valid run yet"; never a default 100 % (CAP-04).
// - Estimates above nominal are shown unclamped (spec §5).
// - An incomplete bank shows no total; a subtotal is labelled
//   "Available subtotal · n/m packs" and its ratio uses the same subset (CAP-09).
// - Missing usage is "—" with a reason, never 0 kWh; no DC power (UI-01).
// - Every displayed field label carries `data-field` = its Field legend term
//   (CAP-10); the lists live in legend.js.

import {
  DASH,
  clock,
  displayNumber,
  displayState,
  durationLabel,
  esc,
  missingReason,
  numericValue,
  parseTimestamp,
  valueHtml,
} from "./format.js";
import { navWrap } from "./nav.js";
import { PACK_CSS, normalizePack } from "./pack.js";
import {
  DAY_MS,
  PERIOD_CSS,
  PeriodFollower,
  periodInfo,
  periodSelectorHtml,
  periodStart,
  usageWindow,
  zonedDayStart,
  zonedMidnight,
  zonedParts,
} from "./period.js";
import { fetchUsage, monthlyRows, statisticIds } from "./stats.js";
import { TREND_CSS, filterSince, formatDate, formatMonth, formatRange, renderTrend, toPoints } from "./trend.js";

const SOURCE_TEXT = { bms: "BMS", installation_config: "installation config" };
const NO_RUN = "No valid run yet";
const NO_USAGE = "No recorded usage for this period";
const STATS_ERROR = "Could not load statistics";
/** Backoff after a failed statistics call: 30 s, 2 min, then every 10 min. */
export const STATS_RETRY_MS = [30_000, 120_000, 600_000];
/** Injectable timers (tests). */
export const statsTimers = {
  setTimeout: (fn, ms) => {
    const id = globalThis.setTimeout(fn, ms);
    id?.unref?.(); // Node test runs only; a browser returns a number
    return id;
  },
  clearTimeout: (id) => globalThis.clearTimeout(id),
};

/** Backend RejectReason values (capacity.py) → English UI text. */
export const REASON_TEXT = {
  measurement_gap: "Measurement gap",
  time_jump: "Time jump",
  source_switch: "Data source switched",
  restart: "Bridge restart during the run",
  restore: "Storage restored during the run",
  recharge_exceeded: "Charging within the run above tolerance",
  soc_unavailable: "SoC unavailable",
  soc_jump: "Unexplained SoC jump",
  nominal_unknown: "Nominal capacity unknown",
  configuration_changed: "Configuration changed",
  end_soc_too_high: "End SoC above the profile limit",
  drop_too_small: "SoC drop too small",
};

// ---- small helpers --------------------------------------------------------

function num(v) {
  if (v === null || v === undefined || v === "" || typeof v === "boolean") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

const attrsOf = (s) => (s?.attributes && typeof s.attributes === "object" ? s.attributes : {});

function kwh(value, hass, reason, decimals = 2) {
  return displayNumber(num(value), { decimals, unit: "kWh", hass, reason });
}

function signedPct(value, hass, decimals = 1) {
  const n = num(value);
  if (n === null) return null;
  const t = displayNumber(n, { decimals, hass }).text;
  return `${n > 0 ? "+" : ""}${t} %`;
}

const lbl = (field) => `<span class="lbl" data-field="${esc(field)}">${esc(field)}</span>`;

function tile(field, inner, { key = "", extra = "" } = {}) {
  return `<div class="tile" data-key="${esc(key)}">${lbl(field)}<span class="val">${inner}</span>${extra}</div>`;
}

const sub = (text) => (text ? `<span class="subv secondary">${esc(text)}</span>` : "");

/** Accept `[a, b]`, `{start_utc, end_utc}`, `{start, end}` → [ms, ms] | null. */
function dateRange(v) {
  if (Array.isArray(v) && v.length === 2) {
    const a = parseTimestamp(v[0]);
    const b = parseTimestamp(v[1]);
    return a !== null && b !== null ? [a, b] : null;
  }
  if (v && typeof v === "object") return dateRange([v.start_utc ?? v.start, v.end_utc ?? v.end]);
  return null;
}

/** Estimate / nominal bar: hatched, scaled so > 100 % stays visible (unclamped). */
function ratioBar(pct, hass) {
  if (pct === null) return "";
  const scale = Math.max(100, pct);
  const width = Math.max(0, (pct / scale) * 100).toFixed(2);
  const nominalAt = ((100 / scale) * 100).toFixed(2);
  const text = displayNumber(pct, { decimals: 1, hass }).text;
  return `<div class="ratio" role="img" aria-label="Estimate / nominal ${esc(text)} %"><div class="rfill" style="width:${width}%"></div><div class="rnom" style="left:${nominalAt}%"></div></div>`;
}

function pctHtml(pct, hass, reason) {
  return valueHtml(displayNumber(pct, { decimals: 1, unit: "%", hass, reason }));
}

// ---- shared blocks ----------------------------------------------------------

/** Rolling 24 h usage from the `usage_24h` entity (contract C8). */
// A window starting later than now − 24 h (plus this tolerance) means monitoring
// began less than 24 hours ago: the block then says "Since <time>".
const WINDOW_TOLERANCE_MS = 60_000;

function usage24Html(hass, stateObj, now = clock.now()) {
  const a = attrsOf(stateObj);
  const reason = missingReason(stateObj) ?? NO_USAGE;
  const present = missingReason(stateObj) === null;
  const cov = present ? num(a.coverage) : null;
  const gap = present ? num(a.gap_s) : null;
  const ws = parseTimestamp(a.window_start_utc);
  const we = parseTimestamp(a.window_end_utc);
  const gapHtml = gap === null
    ? valueHtml(displayNumber(null, { reason }))
    : `<span class="v">${gap === 0 ? "None" : esc(durationLabel(gap))}</span>`;
  return `<div class="usage" data-usage="24h">
  <h5 data-usage-title>${esc(ws !== null && ws > now - DAY_MS + WINDOW_TOLERANCE_MS ? `Since ${formatDate(ws, hass, { time: true })}` : "Last 24 hours")}</h5>
  <div class="ctiles">
    ${tile("Charged energy", valueHtml(kwh(present ? a.charged_kwh : null, hass, reason), { cls: "cyan" }), { key: "charged_24h" })}
    ${tile("Discharged energy", valueHtml(kwh(present ? a.discharged_kwh : null, hass, reason), { cls: "cyan" }), { key: "discharged_24h" })}
    ${tile("Data coverage", valueHtml(displayNumber(cov === null ? null : cov * 100, { decimals: 1, unit: "%", hass, reason })), { key: "coverage_24h" })}
    ${tile("Measurement gaps", gapHtml, { key: "gaps_24h" })}
  </div>
  <p class="periodline">${lbl("Period")} <span>${esc(ws !== null && we !== null ? formatRange(ws, we, hass, { time: true }) : DASH)}</span></p>
</div>`;
}

/** Usage over the selected history period. */
function periodUsageHtml(hass, period, usage, lifetime) {
  const info = periodInfo(period);
  let charged;
  let discharged;
  let coverage;
  let window;
  if (info.days === null) {
    // Lifetime: the backend's lifetime counters (same DC measurement boundary).
    charged = displayState(lifetime.charged, { decimals: 1, unit: "kWh", hass });
    discharged = displayState(lifetime.discharged, { decimals: 1, unit: "kWh", hass });
    coverage = valueHtml(displayNumber(null, { reason: "Not tracked for lifetime totals" }));
    window = lifetime.since !== null ? `Since ${formatDate(lifetime.since, hass)} (monitoring start)` : "Since monitoring started";
  } else {
    // A successful call without any rows is still "no recorded usage".
    const ok = usage?.status === "ok" && (usage.charged_kwh !== null || usage.discharged_kwh !== null);
    const reason = !usage || usage.status === "loading" ? "Loading" : usage.status === "error" ? STATS_ERROR : NO_USAGE;
    charged = kwh(ok ? usage.charged_kwh : null, hass, reason, 1);
    discharged = kwh(ok ? usage.discharged_kwh : null, hass, reason, 1);
    if (ok && usage.days_total) {
      coverage = `<span class="v">${esc(usage.days_recorded)} of ${esc(usage.days_total)}</span><span class="u"> days with records</span>`;
    } else {
      coverage = valueHtml(displayNumber(null, { reason }));
    }
    window = usage?.start !== undefined
      ? `${formatRange(usage.start, usage.end - 1, hass)} (${info.days} full local days)`
      : DASH;
  }
  return `<div class="usage" data-usage="period" data-usage-period="${esc(info.key)}">
  <h5>Selected period · ${esc(info.label)}</h5>
  <div class="ctiles">
    ${tile("Charged energy", valueHtml(charged, { cls: "cyan" }), { key: "charged_period" })}
    ${tile("Discharged energy", valueHtml(discharged, { cls: "cyan" }), { key: "discharged_period" })}
    ${tile("Data coverage", coverage, { key: "coverage_period" })}
  </div>
  <p class="periodline">${lbl("Period")} <span>${esc(window)}</span></p>
</div>`;
}

/** Lifetime fields (spec §5 table), independent of the chart window. */
function lifetimeHtml(hass, a, lifetime, { bank = false } = {}) {
  const since = parseTimestamp(a.monitoring_since_utc);
  const first = a.first_valid && typeof a.first_valid === "object" ? a.first_valid : {};
  const firstKwh = num(first.kwh);
  const firstAt = parseTimestamp(first.utc);
  const change = signedPct(a.lifetime_change_pct, hass);
  const efc = num(a.efc_since_monitoring);
  const runs = num(a.lifetime_accepted_runs);
  const seg = segmentText(hass, a, bank);
  return `<div class="lifetime">
  <h5>Lifetime</h5>
  <div class="ctiles">
    ${tile("Monitoring since", since === null ? valueHtml(displayNumber(null, { reason: "Not received" })) : `<span class="v">${esc(formatDate(since, hass))}</span>`, { key: "monitoring_since" })}
    ${tile("First valid capacity estimate", firstKwh === null ? valueHtml(displayNumber(null, { reason: NO_RUN })) : valueHtml(kwh(firstKwh, hass), { cls: "cyan" }), { key: "first_valid", extra: sub(firstAt !== null ? formatDate(firstAt, hass) : "") })}
    ${tile("Lifetime capacity change", change === null ? valueHtml(displayNumber(null, { reason: "No comparable reference" })) : `<span class="v">${esc(change)}</span>`, { key: "lifetime_change", extra: sub(change !== null && a.lifetime_change_provisional ? "Provisional" : "") })}
    ${tile("Lifetime charged energy", valueHtml(displayState(lifetime.charged, { decimals: 1, unit: "kWh", hass }), { cls: "cyan" }), { key: "lifetime_charged" })}
    ${tile("Lifetime discharged energy", valueHtml(displayState(lifetime.discharged, { decimals: 1, unit: "kWh", hass }), { cls: "cyan" }), { key: "lifetime_discharged" })}
    ${tile("Equivalent full cycles", valueHtml(displayNumber(efc, { decimals: 1, hass, reason: "Not received" }), { cls: "cyan" }), { key: "efc" })}
    ${tile("Lifetime accepted runs", runs === null ? valueHtml(displayNumber(null, { reason: "Not received" })) : `<span class="v">${esc(runs)}</span>${bank ? '<span class="u"> pack runs</span>' : ""}`, { key: "lifetime_runs" })}
  </div>
  <p class="periodline">${lbl("Configuration segment")} <span>${esc(seg)}</span></p>
</div>`;
}

function segmentText(hass, a, bank) {
  const segs = Array.isArray(a.segments) ? a.segments : [];
  const seg = (bank && segs.length ? segs[segs.length - 1] : null) ?? (a.segment && typeof a.segment === "object" ? a.segment : null);
  if (!seg) return DASH;
  const start = parseTimestamp(seg.start_utc);
  const parts = [`Segment ${seg.id ?? DASH}`];
  if (start !== null) parts.push(`since ${formatDate(start, hass)}`);
  if (Array.isArray(seg.members)) parts.push(`${seg.members.length} ${seg.members.length === 1 ? "pack" : "packs"}`);
  if (seg.profile) parts.push(String(seg.profile));
  if (bank && segs.length > 1) parts.push(`${segs.length} segments in total`);
  return parts.join(" · ");
}

/** Annual capacity development: per calendar year, no annualisation. */
function annualHtml(hass, a) {
  const rows = Array.isArray(a.annual) ? a.annual : [];
  const head = `<h4 data-field="Annual capacity development">Annual capacity development</h4>`;
  if (!rows.length) return `<section class="annual">${head}<p class="secondary" data-annual="none">Insufficient results</p></section>`;
  const body = rows
    .map((r) => {
      const n = num(r.results);
      const enough = n !== null && n >= 2;
      const change = enough ? signedPct(r.change_pct, hass) : null;
      // Only too few results is "Insufficient results"; a missing change with
      // enough results is a plain dash, so the table never repeats that text.
      const changeHtml = change !== null ? esc(change) : enough ? `${DASH} <span class="reason">Not available</span>` : "Insufficient results";
      const first = num(r.first_kwh);
      const last = num(r.last_kwh);
      const kwhs = first === null && last === null ? DASH : `${esc(kwh(first, hass).text)} → ${esc(kwh(last, hass).text)} kWh`;
      const range = formatRange(parseTimestamp(r.first_utc), parseTimestamp(r.last_utc), hass);
      const label = r.label ? ` · ${r.label}` : "";
      return `<tr><th scope="row">${esc(r.year)}${r.segment !== undefined && r.segment !== null ? ` · segment ${esc(r.segment)}` : ""}${esc(label)}</th>
<td>${kwhs}</td>
<td>${changeHtml}</td><td>${n === null ? DASH : esc(n)}</td><td>${esc(range)}</td></tr>`;
    })
    .join("");
  return `<section class="annual">${head}<div class="tablewrap"><table><thead><tr><th scope="col">Year</th><th scope="col">First → last estimate</th><th scope="col">Change</th><th scope="col">Results</th><th scope="col">Dates</th></tr></thead><tbody>${body}</tbody></table></div></section>`;
}

function trendHtml(hass, points, nominal, period, now, { title = "Capacity development", note = "" } = {}) {
  const info = periodInfo(period);
  const inPeriod = filterSince(points, periodStart(period, now));
  return `<section class="trendsec" data-trend-period="${esc(info.key)}">
  <h4>${esc(title)} <span class="secondary">· ${esc(info.label)}</span></h4>
  ${renderTrend(inPeriod, { nominal, xStart: periodStart(period, now), now, hass })}
  ${note ? `<p class="secondary small">${esc(note)}</p>` : ""}
</section>`;
}

// ---- pack mode --------------------------------------------------------------

export function packCapacityModel(hass, pack) {
  const e = pack.entities;
  const est = e.capacity_estimate ? hass?.states?.[e.capacity_estimate] : undefined;
  const a = attrsOf(est);
  const value = numericValue(est);
  const noRun = value === null && (!e.capacity_estimate || a.status === NO_RUN || num(a.accepted_runs) === 0);
  const n = pack.nominal ?? {};
  const nominalKwh = num(a.nominal_kwh) ?? num(n.energy_kwh);
  const nominalAh = num(a.nominal_ah) ?? num(n.capacity_ah);
  const source = a.nominal_source ?? n.source ?? null;
  let pct = null;
  if (value !== null) pct = num(a.pct_of_nominal) ?? (nominalKwh ? (value / nominalKwh) * 100 : null);
  let status;
  if (value !== null) status = a.status ?? "Estimated";
  else if (noRun) status = NO_RUN;
  else status = `Estimate ${String(missingReason(est) ?? "Unknown").toLowerCase()}`;
  return { est, a, value, noRun, nominalKwh, nominalAh, source, pct, status };
}

function packHeadlineHtml(hass, m) {
  let estimate;
  if (m.value !== null) estimate = valueHtml(kwh(m.value, hass), { cls: "cyan" });
  else if (m.noRun) estimate = `<span class="v missing" data-estimate="none">${NO_RUN}</span>`;
  else estimate = valueHtml(displayNumber(null, { reason: missingReason(m.est) ?? "Unknown" }));
  const ah = num(m.nominalAh);
  const nomExtra = [ah === null ? null : `${displayNumber(ah, { decimals: 0, hass }).text} Ah`, m.source ? `source: ${SOURCE_TEXT[m.source] ?? m.source}` : null]
    .filter(Boolean)
    .join(" · ");
  const pctReason = m.value === null ? (m.noRun ? NO_RUN : "No estimate") : "Nominal unknown";
  const acc = num(m.a.accepted_runs) ?? (m.noRun ? 0 : null);
  const maxRuns = num(m.a.max_runs) ?? 3;
  const range = Array.isArray(m.a.result_range_kwh) && m.a.result_range_kwh.length === 2
    ? `${kwh(m.a.result_range_kwh[0], hass).text}–${kwh(m.a.result_range_kwh[1], hass).text} kWh`
    : null;
  const last = parseTimestamp(m.a.last_result_utc);
  return `<div class="ctiles head3">
    ${tile("Estimated capacity", estimate, { key: "estimate" })}
    ${tile("Nominal capacity", valueHtml(kwh(m.nominalKwh, hass, "Not received"), { cls: "cyan" }), { key: "nominal", extra: sub(nomExtra) })}
    ${tile("Estimate / nominal", pctHtml(m.pct, hass, pctReason), { key: "ratio" })}
  </div>
  ${ratioBar(m.pct, hass)}
  <p class="prov secondary">Estimate based on DC energy and BMS SoC · ${lbl("Profile")} <span>${esc(m.a.profile ?? DASH)}</span></p>
  <div class="ctiles">
    ${tile("Accepted runs", acc === null ? valueHtml(displayNumber(null, { reason: "Unknown" })) : `<span class="v" data-accepted="${esc(acc)}/${esc(maxRuns)}">${esc(acc)}/${esc(maxRuns)}</span>`, { key: "accepted_runs", extra: sub(acc !== null && acc > 0 && acc < maxRuns ? "Provisional" : "") })}
    ${tile("Last result", last === null ? valueHtml(displayNumber(null, { reason: m.noRun ? NO_RUN : "Unknown" })) : `<span class="v">${esc(formatDate(last, hass))}</span>`, { key: "last_result" })}
    ${tile("Result range", range === null ? valueHtml(displayNumber(null, { reason: m.noRun ? NO_RUN : "Unknown" })) : `<span class="v">${esc(range)}</span>`, { key: "result_range" })}
  </div>`;
}

function runsTableHtml(hass, a) {
  const runs = Array.isArray(a.runs) ? a.runs : [];
  const rejected = runs.filter((r) => r && r.accepted === false).length;
  const summary = `<p class="periodline">${lbl("Rejected run")} <span>${esc(rejected)} of ${esc(runs.length)} listed runs, each with its recorded reason</span></p>`;
  if (!runs.length) return `<section class="runs"><h4>Results</h4>${summary}<p class="secondary">No runs recorded yet.</p></section>`;
  const dt = (v) => formatDate(parseTimestamp(v), hass, { time: true });
  const rows = runs
    .map((r) => {
      const soc = `${num(r.soc_start) ?? DASH} % → ${num(r.soc_end) ?? DASH} %`;
      const tmin = num(r.temp_min_c);
      const tmax = num(r.temp_max_c);
      const temp = tmin === null && tmax === null ? DASH : `${tmin === null ? DASH : displayNumber(tmin, { decimals: 1, hass }).text}–${tmax === null ? DASH : displayNumber(tmax, { decimals: 1, hass }).text} °C`;
      const cur = num(r.current_mean_a);
      const result = r.accepted
        ? `<span class="ok">Accepted</span>`
        : `<span class="rej">Rejected: ${esc(REASON_TEXT[r.reason] ?? r.reason ?? "reason not recorded")}</span>`;
      return `<tr data-accepted="${r.accepted ? 1 : 0}"><td>${esc(dt(r.start_utc))}</td><td>${esc(dt(r.end_utc))}</td><td>${esc(soc)}</td>
<td>${esc(kwh(r.net_kwh, hass).text)}</td><td>${r.accepted ? esc(kwh(r.est_full_kwh, hass).text) : DASH}</td><td>${esc(temp)}</td>
<td>${cur === null ? DASH : `${esc(displayNumber(cur, { decimals: 1, hass }).text)} A`}</td><td>${result}</td></tr>`;
    })
    .join("");
  const head = ["Start", "End", "Start / end SoC", "Net discharged energy", "Run estimate", "Temperature", "Discharge current", "Result"]
    .map((h) => {
      const legend = ["Start / end SoC", "Net discharged energy", "Run estimate", "Temperature", "Discharge current"].includes(h);
      const unit = { "Net discharged energy": " (kWh)", "Run estimate": " (kWh)" }[h] ?? "";
      return `<th scope="col"${legend ? ` data-field="${esc(h)}"` : ""}>${esc(h)}${unit}</th>`;
    })
    .join("");
  const trunc = a.runs_truncated ? `<p class="secondary small">Showing the latest ${runs.length} runs; older runs stay stored by the add-on.</p>` : "";
  return `<section class="runs"><h4>Results</h4>${summary}<div class="tablewrap"><table><thead><tr>${head}</tr></thead><tbody>${rows}</tbody></table></div>${trunc}</section>`;
}

function monthlyHtml(hass, monthly) {
  const title = `<h4>Usage per month</h4>`;
  if (!monthly || monthly.status === "loading") return `<section class="monthly">${title}<p class="secondary">${DASH} Loading</p></section>`;
  if (monthly.status === "error") {
    return `<section class="monthly">${title}<p class="secondary" data-monthly="error">${DASH} ${STATS_ERROR}</p></section>`;
  }
  if (monthly.status !== "ok" || !monthly.rows.length) {
    return `<section class="monthly">${title}<p class="secondary" data-monthly="none">${DASH} ${NO_USAGE}</p></section>`;
  }
  const label = (row) => {
    const [y, m] = row.key.split("-").map(Number);
    return formatMonth(y, m);
  };
  const cell = (v) => (v === null ? `${DASH} <span class="reason">No records</span>` : `${esc(displayNumber(v, { decimals: 1, hass }).text)} kWh`);
  const rows = monthly.rows.map((r) => `<tr><th scope="row">${esc(label(r))}</th><td>${cell(r.charged_kwh)}</td><td>${cell(r.discharged_kwh)}</td></tr>`).join("");
  return `<section class="monthly">${title}<div class="tablewrap"><table><thead><tr><th scope="col">Month</th><th scope="col">Charged energy</th><th scope="col">Discharged energy</th></tr></thead><tbody>${rows}</tbody></table></div>
<p class="secondary small">Full local days ${esc(formatRange(monthly.start, monthly.end - 1, hass))}; usage since monitoring began is under Lifetime.</p></section>`;
}

function bmsValuesHtml(hass, pack, a) {
  const e = pack.entities;
  const st = (id) => (id ? hass?.states?.[id] : undefined);
  const soh = e.soh ? valueHtml(displayState(st(e.soh), { decimals: 0, unit: "%", hass })) : valueHtml(displayNumber(null, { reason: "Not configured" }));
  return `<section class="bmsvals">
  <h4>BMS-reported values</h4>
  <div class="ctiles">
    ${tile("Remaining capacity", valueHtml(displayState(st(e.remaining_ah), { decimals: 1, unit: "Ah", hass })), { key: "remaining" })}
    ${tile("BMS SoH", soh, { key: "soh" })}
    ${tile("BMS cycles", valueHtml(displayState(st(e.cycles), { decimals: 0, unit: "", hass }), { cls: "cyan" }), { key: "bms_cycles" })}
    ${tile("EFC since monitoring", valueHtml(displayNumber(num(a.efc_since_monitoring), { decimals: 1, hass, reason: "Not received" }), { cls: "cyan" }), { key: "efc_detail" })}
  </div>
  <p class="secondary small">BMS cycles are the BMS's own counter; EFC counts recorded discharge since monitoring started. They are not the same quantity.</p>
</section>`;
}

export function renderPackCapacity(hass, pack, { navigate = true, detail = false, period, usage, monthly, now, selector = false } = {}) {
  const m = packCapacityModel(hass, pack);
  const e = pack.entities;
  const st = (id) => (id ? hass?.states?.[id] : undefined);
  const lifetime = { charged: st(e.charged_energy), discharged: st(e.discharged_energy), since: parseTimestamp(m.a.monitoring_since_utc) };
  const runs = Array.isArray(m.a.runs) ? m.a.runs : [];
  const points = toPoints(runs.filter((r) => r?.accepted).map((r) => ({ utc: r.end_utc, kwh: r.est_full_kwh, segment: r.segment })));
  const nominal = m.nominalKwh === null ? [] : [{ from: null, to: null, kwh: m.nominalKwh }];
  const card = `
<article class="card cap" data-pack-id="${esc(pack.pack_id)}" data-mode="pack"${detail ? ' data-detail="1"' : ""}>
  <header class="head"><h3 class="name sect-h">${esc(detail ? "Capacity" : pack.name)}</h3><span class="status secondary" data-status="${esc(m.status)}">${esc(m.status)}</span></header>
  ${packHeadlineHtml(hass, m)}
  <section class="usagesec"><h4>Usage</h4>${usage24Html(hass, st(e.usage_24h), now)}${periodUsageHtml(hass, period, usage, lifetime)}</section>
  ${selector ? periodSelectorHtml(period) : ""}
  ${trendHtml(hass, points, nominal, period, now, { note: m.a.runs_truncated ? "The trend uses the latest listed runs." : "" })}
  ${lifetimeHtml(hass, m.a, lifetime)}
  ${detail ? annualHtml(hass, m.a) + runsTableHtml(hass, m.a) + monthlyHtml(hass, monthly) + bmsValuesHtml(hass, pack, m.a) : ""}
</article>`;
  return navWrap(card, pack.route, null, navigate);
}

// ---- bank mode ----------------------------------------------------------------

export function bankCapacityModel(hass, bank) {
  const est = bank.capacity_estimate ? hass?.states?.[bank.capacity_estimate] : undefined;
  const a = attrsOf(est);
  const status = a.status ?? null;
  const incomplete = status === "Incomplete";
  // A complete total exists only when the backend says the bank is complete.
  const total = incomplete ? null : numericValue(est);
  const nominal = num(a.nominal_kwh);
  const ratio = total !== null && nominal ? (num(a.pct_of_nominal) ?? (total / nominal) * 100) : null;
  const subKwh = incomplete ? num(a.subtotal_kwh) : null;
  const subNominal = incomplete ? num(a.subtotal_nominal_kwh) : null;
  const subRatio = subKwh !== null && subNominal ? (subKwh / subNominal) * 100 : null;
  return { est, a, status, incomplete, total, nominal, ratio, subKwh, subNominal, subRatio, availability: a.availability ?? null };
}

export function renderBankCapacity(hass, config, { period, usage, now, selector = true } = {}) {
  const b = config.bank;
  const m = bankCapacityModel(hass, b);
  const st = (id) => (id ? hass?.states?.[id] : undefined);
  const lifetime = { charged: st(b.charged_energy), discharged: st(b.discharged_energy), since: parseTimestamp(m.a.monitoring_since_utc) };
  const totalReason = m.incomplete ? "Incomplete" : missingReason(m.est) ?? "Unknown";
  const range = dateRange(m.a.result_date_range);
  const statusText = m.status ?? (missingReason(m.est) ? DASH : "Unknown");
  const avail = m.availability ? `${m.availability} packs` : DASH;

  let subtotal = "";
  if (m.subKwh !== null) {
    const label = `Available subtotal · ${m.availability ?? DASH} packs`;
    const ratio = m.subRatio === null ? "" : ` · ${displayNumber(m.subRatio, { decimals: 1, hass }).text} % of the same packs' nominal`;
    const nomText = m.subNominal === null ? "" : ` of ${kwh(m.subNominal, hass).text} kWh nominal`;
    subtotal = `<p class="subtotal" data-key="subtotal"><span class="sublabel">${esc(label)}</span>: <span class="v">${esc(kwh(m.subKwh, hass).text)}</span><span class="u"> kWh</span>${esc(nomText)}${esc(ratio)}. Not the bank total.</p>`;
  }

  const points = toPoints(m.a.trend);
  const segs = Array.isArray(m.a.segments) ? m.a.segments : [];
  let nominal = segs
    .map((s) => ({ from: parseTimestamp(s.start_utc), to: parseTimestamp(s.end_utc), kwh: num(s.nominal_kwh ?? (typeof s.nominal === "object" ? s.nominal?.energy_kwh : s.nominal)) }))
    .filter((n) => n.kwh !== null);
  if (!nominal.length && m.nominal !== null) nominal = [{ from: null, to: null, kwh: m.nominal }];

  return `
<section class="card cap capbank" data-mode="bank">
  <header class="head"><h2 class="sect-h">${esc(config.title ?? "Battery bank capacity")}</h2><span class="status secondary" data-status="${esc(statusText)}">${esc(statusText)} · ${esc(avail)}</span></header>
  <div class="ctiles head6">
    ${tile("Estimated bank capacity", valueHtml(kwh(m.total, hass, totalReason), { cls: "cyan" }), { key: "bank_estimate" })}
    ${tile("Nominal bank capacity", valueHtml(kwh(m.nominal, hass, "Not received")), { key: "bank_nominal" })}
    ${tile("Estimate / nominal", pctHtml(m.ratio, hass, totalReason), { key: "bank_ratio" })}
    ${tile("Estimate availability", `<span class="v">${esc(avail)}</span>`, { key: "availability" })}
    ${tile("Result date range", range ? `<span class="v">${esc(formatRange(range[0], range[1], hass))}</span>` : valueHtml(displayNumber(null, { reason: "No contributing runs" })), { key: "date_range" })}
    ${tile("Status", `<span class="v" data-bank-status="${esc(statusText)}">${esc(statusText)}</span>`, { key: "bank_status" })}
  </div>
  ${subtotal}
  ${ratioBar(m.ratio, hass)}
  <p class="prov secondary">Sum of pack estimates based on DC energy and BMS SoC. Results come from different days; this is not a simultaneous bank test.</p>
  <section class="usagesec"><h4>Usage</h4>${usage24Html(hass, st(b.usage_24h), now)}${periodUsageHtml(hass, period, usage, lifetime)}</section>
  ${lifetimeHtml(hass, m.a, lifetime, { bank: true })}
  ${selector ? `<section class="histsel"><h3>Capacity history</h3>${periodSelectorHtml(period)}<p class="secondary small">Applies to every capacity trend and period usage on this page; the current estimates do not change.</p></section>` : ""}
  ${trendHtml(hass, points, nominal, period, now, { title: "Bank capacity development", note: "Each point sums the latest valid pack estimates when every expected pack had one; segments start at configuration changes and are not connected." })}
  ${annualHtml(hass, m.a)}
</section>`;
}

// ---- element -----------------------------------------------------------------

const MODES = new Set(["bank", "pack"]);

export class BbcCapacityCard extends PeriodFollower {
  constructor() {
    super();
    this._usage = null;
    this._usageKey = null;
    this._monthly = null;
    this._monthlyKey = null;
    this._pending = new Set();
    this._retry = { usage: { n: 0, timer: null }, monthly: { n: 0, timer: null } };
  }

  static get styles() {
    return `${PACK_CSS}${PERIOD_CSS}${TREND_CSS}
.cap { display: flex; flex-direction: column; gap: 12px; container-type: inline-size; container-name: pack; }
.status { font-size: 0.85em; }
.ctiles { display: grid; gap: 8px; grid-template-columns: repeat(auto-fit, minmax(min(100%, 150px), 1fr)); }
.ctiles.head3 { grid-template-columns: repeat(3, minmax(0, 1fr)); }
@container pack (max-width: 460px) { .ctiles.head3 { grid-template-columns: 1fr; } }
.subv { display: block; font-size: 0.8em; }
h4, .histsel h3 { font-size: var(--bbc-h-sub); font-weight: 600; }
h5 { margin: 0; font-size: 0.85em; font-weight: 600; color: var(--bbc-text-secondary); }
.usagesec, .usage, .lifetime, .histsel, .trendsec, .annual, .runs, .monthly, .bmsvals { display: flex; flex-direction: column; gap: 6px; }
.prov, .periodline, .small { font-size: 0.85em; }
.periodline .lbl { font-weight: 600; }
.subtotal { padding: 8px 10px; border: 1px dashed var(--bbc-border); border-radius: 8px; background: var(--bbc-inset); }
.sublabel { font-weight: 600; }
.ratio { position: relative; height: 10px; border-radius: 5px; background: var(--bbc-inset); border: 1px solid var(--bbc-border); overflow: visible; }
/* Hatched cyan: visually distinct from the solid green SoC fill. */
.rfill { height: 100%; border-radius: 5px;
  background: repeating-linear-gradient(135deg, var(--bbc-cyan) 0 4px, color-mix(in srgb, var(--bbc-cyan) 45%, transparent) 4px 8px); }
.rnom { position: absolute; top: -3px; bottom: -3px; width: 2px; margin-left: -1px; background: var(--bbc-text-secondary); }
.tablewrap { overflow-x: auto; max-width: 100%; }
table { border-collapse: collapse; width: 100%; font-size: 0.85em; color: var(--bbc-text); }
th, td { text-align: left; padding: 4px 8px; border-bottom: 1px solid var(--bbc-border); white-space: nowrap; color: var(--bbc-text); }
thead th { color: var(--bbc-text-secondary); font-weight: 600; }
.ok { color: var(--bbc-green); }
.rej { color: var(--bbc-text); }`;
  }

  normalizeConfig(config) {
    const mode = config.mode ?? (config.bank && !config.pack ? "bank" : "pack");
    if (!MODES.has(mode)) throw new Error(`bbc-capacity-card: unknown mode ${mode}`);
    const statistics = config.statistics !== false;
    if (mode === "bank") {
      const bank = config.bank && typeof config.bank === "object" ? config.bank : {};
      return {
        ...config,
        mode,
        bank,
        statistics,
        statistic_ids: config.statistic_ids ?? statisticIds("bank"),
        period_selector: config.period_selector !== false,
      };
    }
    const pack = normalizePack(config.pack);
    const detail = config.detail === true;
    const navigate = config.navigate !== false && !detail;
    return {
      ...config,
      mode,
      pack,
      detail,
      navigate,
      statistics,
      statistic_ids: config.statistic_ids ?? statisticIds(pack.pack_id),
      // A selector inside a navigation link would nest controls in a link.
      period_selector: !navigate && (config.period_selector ?? detail),
    };
  }

  entityIds() {
    const c = this._config;
    const src = c.mode === "bank" ? c.bank : c.pack.entities;
    const keys = ["capacity_estimate", "usage_24h", "charged_energy", "discharged_energy"];
    if (c.mode === "pack" && c.detail) keys.push("remaining_ah", "cycles", "soh");
    return keys.map((k) => src[k]).filter((id) => typeof id === "string" && id);
  }

  get hass() {
    return super.hass;
  }

  set hass(hass) {
    // Start (or keep) the statistics request first, so the render below
    // already shows "Loading" instead of a premature "no usage".
    this._hass = hass;
    this._maybeFetch();
    super.hass = hass;
  }

  periodChanged() {
    this._maybeFetch();
    super.periodChanged();
  }

  connectedCallback() {
    super.connectedCallback();
    // Reattached after a failure whose retry timer was dropped: try again now.
    for (const kind of ["usage", "monthly"]) {
      if (this[`_${kind}`]?.status === "error" && this._retry[kind].timer === null) this._clearKey(kind);
    }
    this._maybeFetch();
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    for (const r of Object.values(this._retry)) {
      if (r.timer !== null) statsTimers.clearTimeout(r.timer);
      r.timer = null;
    }
  }

  _clearKey(kind) {
    if (kind === "usage") this._usageKey = null;
    else this._monthlyKey = null;
  }

  /**
   * A failed statistics call is retried with backoff: the key is cleared after
   * the delay so the next fetch pass requests the same window again.
   */
  _scheduleRetry(kind) {
    // A request that fails after the card was detached must not start a retry
    // chain: disconnectedCallback already cleared the timers, and
    // connectedCallback fetches again when the card comes back.
    if (!this.isConnected) return;
    const r = this._retry[kind];
    if (r.timer !== null) return;
    const delay = STATS_RETRY_MS[Math.min(r.n, STATS_RETRY_MS.length - 1)];
    r.n += 1;
    r.timer = statsTimers.setTimeout(() => {
      r.timer = null;
      this._clearKey(kind);
      this._maybeFetch();
      this._render();
    }, delay);
  }

  _fetched(kind, ok) {
    if (ok) this._retry[kind].n = 0;
    else this._scheduleRetry(kind);
  }

  _tz() {
    return this._hass?.config?.time_zone;
  }

  _track(promise) {
    this._pending.add(promise);
    promise.finally(() => this._pending.delete(promise));
    return promise;
  }

  /** Resolves when every outstanding statistics request has rendered (tests). */
  async settled() {
    while (this._pending.size) await Promise.all([...this._pending]);
  }

  _maybeFetch() {
    const c = this._config;
    if (!c || !this._hass || !c.statistics) return;
    const now = clock.now();
    const win = usageWindow(this.period, now, this._tz());
    if (!win.lifetime) {
      const key = `${win.start}|${win.end}`;
      if (key !== this._usageKey) {
        this._usageKey = key;
        this._usage = { status: "loading", start: win.start, end: win.end };
        this._track(
          fetchUsage(this._hass, { start: win.start, end: win.end, ids: c.statistic_ids, period: "day" }).then((res) => {
            if (this._usageKey !== key) return;
            this._usage = { ...res, start: win.start, end: win.end };
            this._fetched("usage", res.status === "ok");
            this._render();
          }),
        );
      }
    }
    if (c.mode === "pack" && c.detail) this._maybeFetchMonthly(now);
  }

  _maybeFetchMonthly(now) {
    const tz = this._tz();
    const end = zonedDayStart(now, tz);
    const p = zonedParts(now, tz);
    let start = zonedMidnight(p.year, p.month - 11, 1, tz);
    const est = this._hass?.states?.[this._config.pack.entities.capacity_estimate];
    const since = parseTimestamp(est?.attributes?.monitoring_since_utc);
    if (since !== null) {
      const sp = zonedParts(since, tz);
      start = Math.max(start, zonedMidnight(sp.year, sp.month, 1, tz));
    }
    const key = `${start}|${end}`;
    if (key === this._monthlyKey) return;
    this._monthlyKey = key;
    if (end <= start) {
      this._monthly = { status: "ok", rows: [], start, end };
      return;
    }
    this._monthly = { status: "loading", start, end };
    const ids = this._config.statistic_ids;
    this._track(
      fetchUsage(this._hass, { start, end, ids, period: "month" }).then((res) => {
        if (this._monthlyKey !== key) return;
        const rows = res.status === "ok" ? monthlyRows(res.result, ids, { start, end, tz }) : [];
        const any = rows.some((r) => r.charged_kwh !== null || r.discharged_kwh !== null);
        this._monthly = { status: res.status, rows: any ? rows : [], start, end };
        this._fetched("monthly", res.status === "ok");
        this._render();
      }),
    );
  }

  _currentUsage(now) {
    const win = usageWindow(this.period, now, this._tz());
    if (win.lifetime) return null;
    const bounds = { start: win.start, end: win.end };
    if (!this._config.statistics || !this._hass) return { status: "disabled", ...bounds };
    if (this._usage && this._usageKey === `${win.start}|${win.end}`) return this._usage;
    return { status: "loading", ...bounds };
  }

  renderHtml() {
    const c = this._config;
    const now = clock.now();
    const period = this.period;
    const usage = this._currentUsage(now);
    if (c.mode === "bank") {
      return renderBankCapacity(this._hass, c, { period, usage, now, selector: c.period_selector });
    }
    return renderPackCapacity(this._hass, c.pack, {
      navigate: c.navigate,
      detail: c.detail,
      period,
      usage,
      monthly: this._monthly,
      now,
      selector: c.period_selector,
    });
  }

  getCardSize() {
    if (this._config?.mode === "bank") return 10;
    return this._config?.detail ? 16 : 8;
  }

  getGridOptions() {
    return this._config?.mode === "bank" || this._config?.detail ? { columns: "full" } : { columns: 6 };
  }
}
