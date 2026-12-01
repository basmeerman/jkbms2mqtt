// <bbc-legend-card>: always-visible Color legend (spec §7, VIS-07), plus the
// variant-specific additions: bank SoC explanation (§3), pack-detail status
// meanings (§4/§7) and the Capacity Field legend (§5). The texts are the
// spec's English contract text; swatches use the same tokens as the values.

import { BbcElement } from "./base.js";
import { esc } from "./format.js";

/** [label, explanation, swatch class] — spec §7 "Zichtbare legenda". */
export const COLOR_LEGEND = [
  ["MIN · red cell border", "Lowest cell voltage in this pack.", "sw-min"],
  ["MAX · green cell border", "Highest cell voltage in this pack.", "sw-max"],
  ["Voltage · amber", "Voltage measurements; the accent is not an alarm threshold.", "sw-amber"],
  ["Current · blue", "Current in A; positive means charging, negative means discharging.", "sw-blue"],
  ["Discharging · orange", "Direction next to Current: Discharging in orange, Charging in blue, Idle in grey; the direction is always written out.", "sw-orange"],
  ["Balance current · purple", "Actual balancing current in A.", "sw-purple"],
  ["Capacity / cycles · cyan", "Capacity estimates, energy or cycle information, as labeled.", "sw-cyan"],
  ["ON · green status badge", "Reported BMS function or MOSFET state is on.", "sw-on"],
  ["OFF · grey status badge", "Reported BMS function or MOSFET state is off.", "sw-off"],
  ["UNKNOWN / stale · grey", "The value is not known or is no longer current.", "sw-unknown"],
  ["Alarm · red labeled badge", "An actual reported alarm or a configured alarm condition.", "sw-alarm"],
];

export const COLOR_NOTE = "MIN and MAX identify relative cell voltages. Alarms have a separate labeled indicator.";

/** Spec §3: bank SoC explanation. */
export const BANK_SOC_TEXT = "Pack SoC weighted by nominal energy. Equal-size packs contribute equally.";

/** Spec §4 source semantics of the pack status labels (pack detail legend). */
export const PACK_STATUS_LEGEND = [
  ["Charge ON/OFF", "Actual charge MOSFET state reported by the BMS; ON does not by itself mean charge current is flowing."],
  ["Discharge ON/OFF", "Actual discharge MOSFET state; the measured Current shows the actual direction."],
  ["Balance ON/OFF", "The BMS balance switch: the balancing function is enabled or disabled, not necessarily balancing now."],
  ["Balance current", "Actual balancing current in A, separate from the enabled function."],
  ["Wire resistance", "Balance-lead wire resistance, not internal cell resistance."],
];

/** Spec §5 Field legend (English contract text). */
export const FIELD_LEGEND = [
  ["Estimated bank capacity", "Sum of the current capacity estimates for all expected packs."],
  ["Nominal bank capacity", "Combined configured nameplate energy of all expected packs."],
  ["Estimate / nominal", "Estimated capacity as a percentage of nominal capacity; not independently measured SoH."],
  ["Estimate availability", "Packs with a usable estimate compared with all expected packs."],
  ["Result date range", "Earliest and latest dates of all contributing runs; packs were not necessarily measured together."],
  ["Status", "Estimated, Provisional, or Incomplete, according to result availability and contributing run counts."],
  ["Estimated capacity", "Median of up to three valid run estimates based on DC energy and BMS SoC."],
  ["Nominal capacity", "Configured nameplate capacity in Ah and kWh; a fixed reference."],
  ["Accepted runs", "Valid runs used in the estimate, from 1/3 to 3/3; fewer than three is provisional."],
  ["Last result", "End date of the latest accepted run used in the estimate."],
  ["Result range", "Lowest and highest contributing estimates; not a confidence interval."],
  ["Charged energy", "Recorded DC energy entering the pack during the selected period, in kWh."],
  ["Discharged energy", "Recorded DC energy leaving the pack during the selected period, in kWh."],
  ["Period", "Exact time window covered by the usage figures."],
  ["Data coverage", "Share of the selected period covered by valid integration intervals."],
  ["Measurement gaps", "Intervals without sufficient valid samples; missing energy is not assumed to be zero."],
  ["Start / end SoC", "BMS-reported charge percentages at the selected run endpoints."],
  ["Net discharged energy", "Discharged energy minus permitted charging within the run."],
  ["Run estimate", "Net discharged kWh divided by the SoC drop expressed as a fraction."],
  ["Temperature", "Pack-probe temperature during the run; cold results alone do not indicate damage."],
  ["Discharge current", "Pack current during the run, in A, showing the load context."],
  ["Remaining capacity", "Remaining charge reported by the BMS, in Ah; not an independent capacity measurement."],
  ["BMS SoH", "Health value reported by the BMS, separate from the automatic estimate."],
  ["BMS cycles", "Cycle count reported by the BMS."],
  ["EFC since monitoring", "Recorded discharged Ah divided by nominal Ah since monitoring started."],
  ["Profile", "Versioned estimator rules and calibration context."],
  ["Rejected run", "Excluded trajectory with its recorded rejection reason."],
  ["Capacity test", "Separately validated capacity result with its own test profile, if available."],
  ["Monitoring since", "Earliest reliable recorded monitoring date, including verified imported data if available."],
  ["First valid capacity estimate", "First comparable valid estimate and its date."],
  ["Lifetime capacity change", "Percentage change from the first comparable estimate; not an independent health measurement."],
  ["Lifetime charged energy", "Recorded DC energy entering the pack or bank since monitoring began."],
  ["Lifetime discharged energy", "Recorded DC energy leaving the pack or bank since monitoring began."],
  ["Equivalent full cycles", "Recorded discharged Ah relative to nominal Ah, accumulated across applicable configuration intervals; not the BMS cycle counter."],
  ["Annual capacity development", "First and last comparable estimates within each calendar year, with change and run count."],
  ["Lifetime accepted runs", "Total accepted pack runs; bank count is not a count of simultaneous bank tests."],
  ["Configuration segment", "Period with comparable pack membership, nominal reference and estimator profile."],
  ["Imported history", "Historical data reconstructed from verified Home Assistant records, with provenance and coverage."],
];

/**
 * Field-legend terms each capacity view actually displays (CAP-10). The
 * capacity card tags every displayed field label with `data-field="<term>"`;
 * a test proves the rendered set equals these lists, so the legend explains
 * exactly the fields on screen — no more, no less.
 */
export const CAPACITY_BANK_FIELDS = [
  "Estimated bank capacity",
  "Nominal bank capacity",
  "Estimate / nominal",
  "Estimate availability",
  "Result date range",
  "Status",
  "Charged energy",
  "Discharged energy",
  "Period",
  "Data coverage",
  "Measurement gaps",
  "Monitoring since",
  "First valid capacity estimate",
  "Lifetime capacity change",
  "Lifetime charged energy",
  "Lifetime discharged energy",
  "Equivalent full cycles",
  "Lifetime accepted runs",
  "Annual capacity development",
  "Configuration segment",
];

/** Per-pack capacity card on the Capacity page. */
export const CAPACITY_PACK_FIELDS = [
  "Estimated capacity",
  "Nominal capacity",
  "Estimate / nominal",
  "Accepted runs",
  "Last result",
  "Result range",
  "Profile",
  "Charged energy",
  "Discharged energy",
  "Period",
  "Data coverage",
  "Measurement gaps",
  "Monitoring since",
  "First valid capacity estimate",
  "Lifetime capacity change",
  "Lifetime charged energy",
  "Lifetime discharged energy",
  "Equivalent full cycles",
  "Lifetime accepted runs",
  "Configuration segment",
];

/** Capacity card on a pack detail page (`detail: true`). */
export const CAPACITY_DETAIL_FIELDS = [
  ...CAPACITY_PACK_FIELDS,
  "Annual capacity development",
  "Start / end SoC",
  "Net discharged energy",
  "Run estimate",
  "Temperature",
  "Discharge current",
  "Rejected run",
  "Remaining capacity",
  "BMS SoH",
  "BMS cycles",
  "EFC since monitoring",
];

const inLegendOrder = (names) => FIELD_LEGEND.map(([t]) => t).filter((t) => names.includes(t));

/** Capacity page = bank aggregation + per-pack cards. */
export const CAPACITY_PAGE_FIELDS = inLegendOrder([...CAPACITY_BANK_FIELDS, ...CAPACITY_PACK_FIELDS]);

/** Capacity fields shown on a pack detail page by default. */
const PACK_FIELDS = inLegendOrder(CAPACITY_DETAIL_FIELDS);

const VARIANTS = new Set(["bank", "overview", "capacity", "pack"]);

function dl(rows) {
  return `<dl class="defs">${rows
    .map(([t, d]) => `<div class="def"><dt>${esc(t)}</dt><dd>${esc(d)}</dd></div>`)
    .join("")}</dl>`;
}

export function renderLegend(variant, { fields } = {}) {
  const colors = `<ul class="colors">${COLOR_LEGEND.map(
    ([label, text, sw]) =>
      `<li><span class="sw ${sw}" aria-hidden="true"></span><span><span class="term">${esc(label)}</span> <span class="desc">${esc(text)}</span></span></li>`,
  ).join("")}</ul><p class="note">${esc(COLOR_NOTE)}</p>`;

  const parts = [];
  if (variant === "bank") {
    parts.push(`<h3>State of charge</h3><p class="note">${esc(BANK_SOC_TEXT)}</p>`);
  }
  if (variant === "pack") {
    parts.push(`<h3>Status labels</h3>${dl(PACK_STATUS_LEGEND)}`);
    const wanted = fields ?? PACK_FIELDS;
    parts.push(`<h3>Capacity fields</h3>${dl(FIELD_LEGEND.filter(([t]) => wanted.includes(t)))}`);
  }
  if (variant === "capacity") {
    const wanted = fields ?? CAPACITY_PAGE_FIELDS;
    const rows = FIELD_LEGEND.filter(([t]) => wanted.includes(t));
    parts.push(`<h3>Field legend</h3>${dl(rows)}`);
  }
  return `<section class="card legend" data-variant="${esc(variant)}">${parts.join("")}<h3>Color legend</h3>${colors}</section>`;
}

export class BbcLegendCard extends BbcElement {
  static get styles() {
    return `
.legend { display: flex; flex-direction: column; gap: 8px; }
.legend h3 { font-size: 1em; color: var(--bbc-text); }
.colors { list-style: none; margin: 0; padding: 0; display: grid; gap: 4px 16px;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 320px), 1fr)); }
.colors li { display: grid; grid-template-columns: 12px minmax(0, 1fr); gap: 8px; align-items: start; font-size: 0.9em; }
.term { font-weight: 600; color: var(--bbc-text); }
.desc, .note, dd { color: var(--bbc-text-secondary); }
.note { font-size: 0.9em; }
.sw { width: 12px; height: 12px; margin-top: 0.25em; border-radius: 3px; border: 2px solid transparent; }
.sw-min { border-color: var(--bbc-red); }
.sw-max { border-color: var(--bbc-green); }
.sw-amber { background: var(--bbc-amber); }
.sw-blue { background: var(--bbc-blue); }
.sw-orange { background: var(--bbc-orange); }
.sw-purple { background: var(--bbc-purple); }
.sw-cyan { background: var(--bbc-cyan); }
.sw-on { border-color: var(--bbc-green); }
.sw-off { border-color: var(--bbc-text-secondary); }
.sw-unknown { border-color: var(--bbc-text-secondary); border-style: dashed; }
.sw-alarm { background: var(--bbc-error); }
.defs { margin: 0; display: grid; gap: 4px; }
.def { display: grid; grid-template-columns: minmax(0, 14em) minmax(0, 1fr); gap: 8px; font-size: 0.9em; }
@container (max-width: 520px) { .def { grid-template-columns: 1fr; gap: 0; } }
.legend { container-type: inline-size; }
dt { font-weight: 600; color: var(--bbc-text); }
dd { margin: 0; }`;
  }

  normalizeConfig(config) {
    const variant = config.variant ?? "overview";
    if (!VARIANTS.has(variant)) throw new Error(`bbc-legend-card: unknown variant ${variant}`);
    // `bank_only`: a Capacity page without pack cards explains only the bank fields.
    const fields = Array.isArray(config.fields)
      ? config.fields.map(String)
      : config.bank_only === true
        ? CAPACITY_BANK_FIELDS
        : undefined;
    return { ...config, variant, fields };
  }

  renderHtml() {
    return renderLegend(this._config.variant, { fields: this._config.fields });
  }

  getCardSize() {
    return this._config?.variant === "capacity" ? 10 : 3;
  }

  getGridOptions() {
    return { columns: "full" };
  }
}
