// Capacity trend (spec §5 "Historische capaciteitsontwikkeling", §6
// "Capaciteitsdetails"): a small inline SVG drawn here, no chart library.
// - real result points at their real dates, nothing interpolated per day;
// - a nominal reference line (per configuration segment when known);
// - an optional, separately styled median-of-last-3 line;
// - configuration segments are never connected to each other (a change in
//   bank size is not wear or recovery); a dashed boundary marks each change;
// - above `max` points the drawing is simplified, keeping per-bucket extrema
//   and every segment's first and last point; the full list stays available
//   (results table / attributes);
// - an aria-label summary is the text alternative.

import { DASH, displayNumber, esc } from "./format.js";
import { DAY_MS } from "./period.js";

export const DEFAULT_MAX_POINTS = 120;
const W = 600;
const H = 160;
const PAD = 8;

/** Normalise raw points `{utc|t, kwh, segment}` → sorted `{t, kwh, segment}`. */
export function toPoints(raw) {
  const out = [];
  for (const p of Array.isArray(raw) ? raw : []) {
    const t = typeof p?.t === "number" ? p.t : Date.parse(p?.utc ?? p?.end_utc ?? "");
    const v = p?.kwh ?? p?.est_full_kwh;
    const kwh = v === null || v === undefined || v === "" ? NaN : Number(v);
    if (!Number.isFinite(t) || !Number.isFinite(kwh)) continue;
    out.push({ t, kwh, segment: p?.segment ?? null });
  }
  return out.sort((a, b) => a.t - b.t);
}

/** Keep points at or after `start` (null = keep all). */
export function filterSince(points, start) {
  return start === null || start === undefined ? points : points.filter((p) => p.t >= start);
}

/** Split time-sorted points into runs of the same segment id. */
export function segmentsOf(points) {
  const groups = [];
  for (const p of points) {
    const last = groups[groups.length - 1];
    if (last && last[0].segment === p.segment) last.push(p);
    else groups.push([p]);
  }
  return groups;
}

/**
 * Reduce the number of drawn points to about `max` while keeping each
 * segment's first and last point and the min/max of every bucket.
 */
export function simplify(points, max = DEFAULT_MAX_POINTS) {
  if (points.length <= max) return points;
  const out = [];
  for (const seg of segmentsOf(points)) {
    if (seg.length <= 2) {
      out.push(...seg);
      continue;
    }
    const budget = Math.max(2, Math.floor((max * seg.length) / points.length));
    const inner = seg.slice(1, -1);
    const buckets = Math.max(1, Math.floor((budget - 2) / 2));
    const size = Math.ceil(inner.length / buckets);
    out.push(seg[0]);
    for (let i = 0; i < inner.length; i += size) {
      const b = inner.slice(i, i + size);
      let lo = b[0];
      let hi = b[0];
      for (const p of b) {
        if (p.kwh < lo.kwh) lo = p;
        if (p.kwh > hi.kwh) hi = p;
      }
      if (lo === hi) out.push(lo);
      else out.push(...(lo.t <= hi.t ? [lo, hi] : [hi, lo]));
    }
    out.push(seg[seg.length - 1]);
  }
  return out;
}

/** Median of the last ≤ 3 points at each point, per segment (visual guide). */
export function medianLine(points) {
  const out = [];
  for (const seg of segmentsOf(points)) {
    const line = seg.map((p, i) => {
      const w = seg.slice(Math.max(0, i - 2), i + 1).map((q) => q.kwh).sort((a, b) => a - b);
      const mid = Math.floor(w.length / 2);
      return { t: p.t, kwh: w.length % 2 ? w[mid] : (w[mid - 1] + w[mid]) / 2, segment: p.segment };
    });
    out.push(line);
  }
  return out;
}

const dateFmtCache = new Map();
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function partsFormatter(tz) {
  const key = tz ?? "";
  let f = dateFmtCache.get(key);
  if (!f) {
    const opts = { day: "numeric", month: "numeric", year: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" };
    try {
      f = new Intl.DateTimeFormat("en-GB", { ...opts, timeZone: tz });
    } catch {
      f = new Intl.DateTimeFormat("en-GB", { ...opts, timeZone: "UTC" });
    }
    dateFmtCache.set(key, f);
  }
  return f;
}

/**
 * "5 Oct 2026" (or "5 Oct 2026, 14:03") in the HA time zone. Month names are
 * fixed English abbreviations (all UI text English; ICU versions differ on
 * e.g. "Sep" vs "Sept").
 */
export function formatDate(ms, hass, { time = false } = {}) {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return DASH;
  const p = {};
  for (const part of partsFormatter(hass?.config?.time_zone).formatToParts(new Date(ms))) p[part.type] = part.value;
  const date = `${Number(p.day)} ${MONTHS[Number(p.month) - 1]} ${p.year}`;
  return time ? `${date}, ${p.hour}:${p.minute}` : date;
}

/** "Sep 2026" for a year + 1-based month. */
export function formatMonth(year, month) {
  return `${MONTHS[month - 1]} ${year}`;
}

/** "5 Oct – 28 Nov 2026" style range (both dates in full for clarity). */
export function formatRange(a, b, hass, opts) {
  if (a === null || b === null || !Number.isFinite(a) || !Number.isFinite(b)) return DASH;
  const x = formatDate(a, hass, opts);
  const y = formatDate(b, hass, opts);
  return x === y ? x : `${x} – ${y}`;
}

/**
 * Trend markup.
 * @param points  sorted `{t, kwh, segment}` already filtered to the period
 * @param opts.nominal  `[{from, to, kwh}]` reference lines (from/to null = chart edge)
 * @param opts.boundaries  extra segment start times (ms) to mark
 * @param opts.xStart  left edge (period start) or null
 * @param opts.now  right edge
 */
export function renderTrend(points, { nominal = [], xStart = null, now, hass, max = DEFAULT_MAX_POINTS, median = true, label = "Capacity trend", emptyText = "No capacity results in this period" } = {}) {
  if (!points.length) {
    return `<div class="trend empty" data-trend="empty"><p class="secondary">${esc(emptyText)}</p></div>`;
  }
  const drawn = simplify(points, max);
  const nominals = nominal.filter((n) => Number.isFinite(n?.kwh));
  const values = [...points.map((p) => p.kwh), ...nominals.map((n) => n.kwh)];
  let lo = Math.min(...values);
  let hi = Math.max(...values);
  const pad = hi === lo ? 0.5 : (hi - lo) * 0.08;
  lo -= pad;
  hi += pad;
  let x0 = xStart ?? points[0].t;
  const x1 = Math.max(now ?? points[points.length - 1].t, points[points.length - 1].t);
  if (x1 - x0 < DAY_MS) x0 = x1 - DAY_MS;
  const sx = (t) => (PAD + ((t - x0) / (x1 - x0)) * (W - 2 * PAD)).toFixed(1);
  const sy = (v) => (PAD + ((hi - v) / (hi - lo)) * (H - 2 * PAD)).toFixed(1);
  const groups = segmentsOf(drawn);

  const nominalSvg = nominals
    .map((n) => {
      const a = Math.max(x0, n.from ?? x0);
      const b = Math.min(x1, n.to ?? x1);
      if (b < a) return "";
      return `<line class="nominal" x1="${sx(a)}" x2="${sx(b)}" y1="${sy(n.kwh)}" y2="${sy(n.kwh)}"/>`;
    })
    .join("");
  const boundarySvg = groups
    .slice(1)
    .map((g) => `<line class="boundary" data-boundary="${esc(g[0].segment)}" x1="${sx(g[0].t)}" x2="${sx(g[0].t)}" y1="0" y2="${H}"/>`)
    .join("");
  const lineSvg = groups
    .filter((g) => g.length > 1)
    .map((g) => `<polyline class="seg" data-segment="${esc(g[0].segment)}" points="${g.map((p) => `${sx(p.t)},${sy(p.kwh)}`).join(" ")}"/>`)
    .join("");
  const medianSvg = median && points.length >= 3
    ? medianLine(drawn)
        .filter((g) => g.length > 1)
        .map((g) => `<polyline class="median" data-segment="${esc(g[0].segment)}" points="${g.map((p) => `${sx(p.t)},${sy(p.kwh)}`).join(" ")}"/>`)
        .join("")
    : "";
  const dots = drawn.map((p) => `<circle class="pt" cx="${sx(p.t)}" cy="${sy(p.kwh)}" r="3.5"/>`).join("");

  const n2 = (v) => displayNumber(v, { decimals: 2, hass }).text;
  const kwhValues = points.map((p) => p.kwh);
  const minK = Math.min(...kwhValues);
  const maxK = Math.max(...kwhValues);
  const nSeg = segmentsOf(points).length;
  const nomText = nominals.length ? `; nominal ${[...new Set(nominals.map((n) => n2(n.kwh)))].join(" / ")} kWh` : "";
  const summary = `${label}: ${points.length} ${points.length === 1 ? "result" : "results"} from ${formatRange(points[0].t, points[points.length - 1].t, hass)}, ${n2(minK)}–${n2(maxK)} kWh${nomText}; ${nSeg} configuration ${nSeg === 1 ? "segment" : "segments"}.`;
  const simplified = drawn.length < points.length ? ` Showing ${drawn.length} of ${points.length} points (extremes and segment edges kept).` : "";

  return `<div class="trend" data-trend="points" data-points="${points.length}">
  <div class="ylab secondary"><span>${esc(n2(hi - pad))} kWh</span><span>${esc(n2(lo + pad))} kWh</span></div>
  <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(summary + simplified)}" focusable="false"><title>${esc(summary)}</title>${nominalSvg}${boundarySvg}${lineSvg}${medianSvg}${dots}</svg>
  <div class="xlab secondary"><span>${esc(formatDate(x0, hass))}</span><span>${esc(formatDate(x1, hass))}</span></div>
  <p class="tnote secondary"><span class="key"><span class="kpt" aria-hidden="true"></span>Result</span><span class="key"><span class="knom" aria-hidden="true"></span>Nominal reference</span>${medianSvg ? `<span class="key"><span class="kmed" aria-hidden="true"></span>Median of last 3</span>` : ""}${nSeg > 1 ? `<span class="key"><span class="kbnd" aria-hidden="true"></span>Configuration change</span>` : ""} Lines only connect results visually; there is no measurement between points.${esc(simplified)}</p>
</div>`;
}

export const TREND_CSS = `
.trend { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 2px 8px; }
.trend.empty { display: block; }
.trend svg { grid-column: 2; width: 100%; height: auto; display: block; background: var(--bbc-inset); border-radius: 6px; }
.ylab { grid-column: 1; grid-row: 1 / span 1; display: flex; flex-direction: column; justify-content: space-between; font-size: 0.75em; white-space: nowrap; }
.trend .ylab { grid-row: 1; }
.trend svg { grid-row: 1; }
.xlab { grid-column: 2; display: flex; justify-content: space-between; font-size: 0.75em; }
.tnote { grid-column: 1 / -1; font-size: 0.75em; display: flex; flex-wrap: wrap; gap: 4px 12px; align-items: center; }
.key { display: inline-flex; align-items: center; gap: 4px; }
.kpt { width: 8px; height: 8px; border-radius: 50%; background: var(--bbc-cyan); }
.knom, .kmed, .kbnd { width: 16px; height: 0; border-top: 2px dashed var(--bbc-text-secondary); }
.kmed { border-top: 2px dotted var(--bbc-blue); }
.kbnd { width: 0; height: 12px; border-top: 0; border-left: 2px dashed var(--bbc-border); }
svg .seg { fill: none; stroke: var(--bbc-cyan); stroke-width: 1.5; vector-effect: non-scaling-stroke; }
svg .median { fill: none; stroke: var(--bbc-blue); stroke-width: 1.5; stroke-dasharray: 2 3; vector-effect: non-scaling-stroke; }
svg .nominal { stroke: var(--bbc-text-secondary); stroke-width: 1; stroke-dasharray: 6 4; vector-effect: non-scaling-stroke; }
svg .boundary { stroke: var(--bbc-text-secondary); stroke-width: 1; stroke-dasharray: 3 3; vector-effect: non-scaling-stroke; }
svg .pt { fill: var(--bbc-cyan); }
`;
