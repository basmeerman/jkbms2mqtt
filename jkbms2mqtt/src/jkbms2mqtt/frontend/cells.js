// Cell voltage grid (spec §4 "Cellen en temperaturen", DATA-04).
//
// - Variable cell count; numbering follows the source order (never re-sorted).
// - A missing cell is not counted as 0 V: it is excluded from MIN/MAX/AVG.
// - Ties: every cell holding the extreme gets the marker.
// - All valid values equal → no coloured extremes, the text "MIN = MAX".

import { DASH, esc, formatNumber, missingReason, volts } from "./format.js";

/** Pure analysis of a list of cell voltages (V, or null when missing). */
export function analyzeCells(values) {
  const valid = [];
  values.forEach((v, i) => {
    if (v !== null && v !== undefined && Number.isFinite(v)) valid.push([i, v]);
  });
  const missing = values.length - valid.length;
  if (valid.length === 0) {
    return {
      count: values.length,
      validCount: 0,
      missingCount: missing,
      min: null,
      max: null,
      avg: null,
      deltaMv: null,
      minIdx: [],
      maxIdx: [],
      allEqual: false,
    };
  }
  // Compare at millivolt resolution so float noise does not break ties.
  const mv = (v) => Math.round(v * 1000);
  let min = Infinity;
  let max = -Infinity;
  let sum = 0;
  for (const [, v] of valid) {
    min = Math.min(min, mv(v));
    max = Math.max(max, mv(v));
    sum += v;
  }
  const allEqual = min === max;
  const minIdx = allEqual ? [] : valid.filter(([, v]) => mv(v) === min).map(([i]) => i);
  const maxIdx = allEqual ? [] : valid.filter(([, v]) => mv(v) === max).map(([i]) => i);
  return {
    count: values.length,
    validCount: valid.length,
    missingCount: missing,
    min: min / 1000,
    max: max / 1000,
    avg: sum / valid.length,
    deltaMv: max - min,
    minIdx,
    maxIdx,
    allEqual,
  };
}

/** Grid columns: 16 cells → 2×8 wide / 4×4 narrow; other counts scale. */
export function gridColumns(count) {
  const wide = count <= 4 ? Math.max(count, 1) : Math.min(8, Math.ceil(count / 2));
  const narrow = Math.min(4, wide);
  return { wide, narrow };
}

export const CELLS_CSS = `
.cellwrap { container-type: inline-size; container-name: cells; }
.cells {
  display: grid;
  grid-template-columns: repeat(var(--bbc-cols-wide), minmax(0, 1fr));
  gap: 6px;
}
@container cells (max-width: 480px) {
  .cells { grid-template-columns: repeat(var(--bbc-cols-narrow), minmax(0, 1fr)); }
}
.cell {
  border: 1px solid var(--bbc-border);
  border-radius: 6px;
  background: var(--bbc-inset);
  padding: 4px 2px;
  text-align: center;
  line-height: 1.3;
  min-width: 0;
}
.cell .no { display: block; font-size: 0.78em; color: var(--bbc-text-secondary); }
.cell .cv { display: block; font-weight: 600; color: var(--bbc-text); }
.cell.min { border: 2px solid var(--bbc-red); }
.cell.min .no, .cell.min .cv { color: var(--bbc-red); }
.cell.max { border: 2px solid var(--bbc-green); }
.cell.max .no, .cell.max .cv { color: var(--bbc-green); }
.cell.missing .cv { color: var(--bbc-text-secondary); font-weight: 400; }
.cellsum { margin-top: 6px; font-size: 0.85em; color: var(--bbc-text-secondary); }
`;

/**
 * Cell grid markup.
 * @param hass HA object (states + locale)
 * @param entityIds cell voltage entity ids, in source order
 */
export function renderCellGrid(hass, entityIds) {
  const ids = Array.isArray(entityIds) ? entityIds : [];
  if (ids.length === 0) {
    return `<p class="secondary">No cell voltages configured.</p>`;
  }
  const states = ids.map((id) => hass?.states?.[id]);
  const values = states.map((s) => volts(s));
  const a = analyzeCells(values);
  const { wide, narrow } = gridColumns(ids.length);
  const digits = String(ids.length).length < 2 ? 2 : String(ids.length).length;
  const cells = ids
    .map((id, i) => {
      const no = String(i + 1).padStart(digits, "0");
      const v = values[i];
      if (v === null) {
        const reason = missingReason(states[i]) ?? "Unknown";
        return `<div class="cell missing" data-cell="${i + 1}" title="${esc(reason)}"><span class="no">${no}</span><span class="cv">${DASH}</span></div>`;
      }
      const isMin = a.minIdx.includes(i);
      const isMax = a.maxIdx.includes(i);
      const cls = isMin ? " min" : isMax ? " max" : "";
      const tag = isMin ? " MIN" : isMax ? " MAX" : "";
      return `<div class="cell${cls}" data-cell="${i + 1}"><span class="no">${no}${tag}</span><span class="cv">${formatNumber(v, 3, hass)}</span></div>`;
    })
    .join("");
  return `<div class="cellwrap"><div class="cells" style="--bbc-cols-wide:${wide};--bbc-cols-narrow:${narrow}">${cells}</div>${cellSummary(a, hass)}</div>`;
}

export function cellSummary(a, hass) {
  const parts = [];
  if (a.validCount === 0) {
    parts.push("No cell voltages received");
  } else if (a.allEqual) {
    parts.push(`MIN = MAX ${formatNumber(a.min, 3, hass)} V`);
    parts.push(`AVG ${formatNumber(a.avg, 3, hass)} V`);
    parts.push(`Delta ${formatNumber(0, 0, hass)} mV`);
  } else {
    parts.push(`MIN ${formatNumber(a.min, 3, hass)} V`);
    parts.push(`AVG ${formatNumber(a.avg, 3, hass)} V`);
    parts.push(`MAX ${formatNumber(a.max, 3, hass)} V`);
    parts.push(`Delta ${formatNumber(a.deltaMv, 0, hass)} mV`);
  }
  if (a.missingCount > 0 && a.validCount > 0) {
    parts.push(`${a.missingCount} of ${a.count} cells not received; excluded from MIN/MAX/AVG`);
  }
  return `<p class="cellsum">${parts.map(esc).join(" · ")}</p>`;
}
