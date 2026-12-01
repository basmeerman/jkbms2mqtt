// Period usage from Home Assistant long-term statistics (contract C8): the
// backend exports daily totals as external statistics
// `jkbms2mqtt:<pack_id>_charged_energy` / `_discharged_energy` (bank:
// `jkbms2mqtt:bank_…`), read with the supported WebSocket command
// `recorder/statistics_during_period` through `hass.callWS`.
//
// Message shape verified against home-assistant/core
// homeassistant/components/recorder/websocket_api.py at commit
// d3ef5a3655c2949be271c5e3b6dd4978af026322 (dev, 2026-12-01):
//   {type: "recorder/statistics_during_period", start_time: str (required),
//    end_time: str (optional), statistic_ids: [str] (required, non-empty),
//    period: "5minute"|"hour"|"day"|"week"|"month"|"year" (required),
//    units: {...} (optional), types: ["change"|"last_reset"|"max"|"mean"|
//    "min"|"state"|"sum"] (optional)}
// The result is `{<statistic_id>: [{start: ms, end: ms, change: number}, …]}`
// (start/end converted to epoch milliseconds by `_ws_get_statistics_during_period`).
//
// A failed call or a statistic without rows is "no recorded usage", shown as
// "—" — never as 0 kWh (spec §5: a missing registration is not zero usage).

import { DAY_MS, zonedParts } from "./period.js";

export const WS_TYPE = "recorder/statistics_during_period";

/** External statistic ids for a pack id or `"bank"`. */
export function statisticIds(owner) {
  return {
    charged: `jkbms2mqtt:${owner}_charged_energy`,
    discharged: `jkbms2mqtt:${owner}_discharged_energy`,
  };
}

/** The exact WebSocket message for a usage window. */
export function statisticsMessage({ start, end, ids, period }) {
  return {
    type: WS_TYPE,
    start_time: new Date(start).toISOString(),
    end_time: new Date(end).toISOString(),
    statistic_ids: [ids.charged, ids.discharged],
    period,
    types: ["change"],
  };
}

function rowsOf(result, id) {
  const rows = result && typeof result === "object" ? result[id] : null;
  return Array.isArray(rows) ? rows.filter((r) => r && Number.isFinite(Number(r.change)) && r.change !== null) : [];
}

function sumOrNull(rows) {
  return rows.length ? rows.reduce((acc, r) => acc + Number(r.change), 0) : null;
}

/** Number of calendar days in [start, end) (23/25 h DST days count once). */
export function dayCount(start, end) {
  return Math.max(0, Math.round((end - start) / DAY_MS));
}

/**
 * Reduce a statistics result to usage figures.
 * @returns {{charged_kwh: number|null, discharged_kwh: number|null,
 *            days_recorded: number|null, days_total: number|null}}
 */
export function summarizeUsage(result, ids, { start, end, period }) {
  const charged = rowsOf(result, ids.charged);
  const discharged = rowsOf(result, ids.discharged);
  const out = {
    charged_kwh: sumOrNull(charged),
    discharged_kwh: sumOrNull(discharged),
    days_recorded: null,
    days_total: null,
  };
  if (period === "day") {
    const starts = new Set([...charged, ...discharged].map((r) => Number(r.start)));
    out.days_recorded = starts.size;
    out.days_total = dayCount(start, end);
  }
  return out;
}

/**
 * Fetch usage for a window. Resolves `{status: "ok", …summary, rows}` or
 * `{status: "error"}`; never rejects.
 */
export async function fetchUsage(hass, { start, end, ids, period }) {
  if (typeof hass?.callWS !== "function") return { status: "error" };
  try {
    const result = await hass.callWS(statisticsMessage({ start, end, ids, period }));
    return { status: "ok", ...summarizeUsage(result, ids, { start, end, period }), result };
  } catch {
    return { status: "error" };
  }
}

/** Monthly rows `[{month: ms, charged_kwh, discharged_kwh}]` from a `period: "month"` result. */
export function monthlyRows(result, ids, { start, end, tz }) {
  const by = new Map();
  const add = (id, key) => {
    for (const r of rowsOf(result, id)) {
      const p = zonedParts(Number(r.start), tz);
      const k = `${p.year}-${String(p.month).padStart(2, "0")}`;
      const row = by.get(k) ?? { key: k, start: Number(r.start), charged_kwh: null, discharged_kwh: null };
      row[key] = (row[key] ?? 0) + Number(r.change);
      by.set(k, row);
    }
  };
  add(ids.charged, "charged_kwh");
  add(ids.discharged, "discharged_kwh");
  // Every calendar month in the window gets a row; a month without records
  // stays visibly empty instead of reading 0.
  const out = [];
  const s = zonedParts(start, tz);
  const e = zonedParts(end - 1, tz);
  for (let y = s.year, m = s.month; y < e.year || (y === e.year && m <= e.month); m === 12 ? ((y += 1), (m = 1)) : (m += 1)) {
    const k = `${y}-${String(m).padStart(2, "0")}`;
    out.push(by.get(k) ?? { key: k, start: null, charged_kwh: null, discharged_kwh: null });
  }
  return out;
}
