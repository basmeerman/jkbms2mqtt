// <bbc-bank-card>: bank header, context line and the compact stacked pack
// rows (spec §3). Consumes the bridge's bank_* entities (contract C3) for the
// bank totals. The cell extremes (lowest / highest cell voltage, largest cell
// delta, 3.1) are picked in the browser from each pack's own BMS cell
// statistics, over the current expected packs only; when an expected pack is
// not current the figure is a labelled subtotal, never a complete value
// (DATA-02). No DC power anywhere (UI-01).

import { BbcElement } from "./base.js";
import {
  DASH,
  ageLabel,
  clock,
  direction,
  displayNumber,
  displayState,
  esc,
  milliVolts,
  missingReason,
  numberLocale,
  numericValue,
  parseTimestamp,
  valueHtml,
} from "./format.js";
import { navWrap } from "./nav.js";
import { elapsedText } from "./charge.js";
import { PACK_CSS, cellExtreme, modeEntity, normalizePack, packFreshness, renderPackRow } from "./pack.js";

const BANK_KEYS = [
  "soc",
  "current",
  "voltage",
  "soc_spread",
  "nominal_energy",
  "packs_current",
  "alarm_packs",
  "direction",
];

const ROW_KEYS = [
  "availability",
  "soc",
  "voltage",
  "current",
  "cell_delta",
  "cell_min",
  "cell_max",
  "cell_min_no",
  "cell_max_no",
  "last_seen",
  "charge",
  "discharge",
  "balance",
  "alarm",
  "alarm_bits",
  "alarms_text",
  // Bluetooth: the charge-status comparison (absent on serial / tcp).
  "charge_status",
  "charge_elapsed",
  "rcv_time",
  "rfv_time",
];

const DIRECTION_TEXT = {
  charging: "Charging",
  discharging: "Discharging",
  idle: "Idle",
  mixed: "Mixed current directions",
};

/** Entity ids the compact row depends on (no cells: Bank has no cell matrix). */
export function rowEntityIds(pack) {
  const e = pack.entities;
  return [...ROW_KEYS.map((k) => e[k]), ...e.probes, modeEntity(pack)].filter((id) => typeof id === "string" && id);
}

function headTile(label, inner, key, extra = "") {
  return `<div class="tile" data-key="${key}"><span class="lbl">${esc(label)}</span><span class="val">${inner}</span>${extra}</div>`;
}

/** Inline link to a pack's tab (same `a.nav` mechanism as the pack rows). */
export function packLink(pack) {
  return navWrap(esc(pack.name), pack.route, `Open ${pack.name}`, true).replace('class="nav"', 'class="nav packlink"');
}

/**
 * Bank-wide cell extreme over the expected packs (3.1). `which`: "min"
 * (lowest cell voltage), "max" (highest) or "delta" (largest cell delta).
 * Only current packs with a known value contribute; the figure is complete
 * only when every expected pack contributed.
 * Returns `{ value, pack, cell, complete, n, expected }`, `value` null when
 * nothing contributed.
 */
export function bankCellExtreme(hass, packs, which, { now } = {}) {
  const expected = packs.filter((p) => p.expected !== false);
  let best = null;
  let n = 0;
  for (const p of expected) {
    if (packFreshness(hass, p, { now }).bucket !== "current") continue;
    let value;
    let cell = null;
    if (which === "delta") {
      value = milliVolts(hass?.states?.[p.entities.cell_delta]);
    } else {
      ({ value, cell } = cellExtreme(hass, p, which));
    }
    if (value === null) continue;
    n += 1;
    const better = best === null || (which === "min" ? value < best.value : value > best.value);
    if (better) best = { value, pack: p, cell };
  }
  return {
    value: best?.value ?? null,
    pack: best?.pack ?? null,
    cell: best?.cell ?? null,
    complete: n > 0 && n === expected.length,
    n,
    expected: expected.length,
  };
}

/** Head tile for a bank cell extreme: value + "<pack link> · cell n", or a labelled subtotal. */
function extremeTile(hass, packs, which) {
  const x = bankCellExtreme(hass, packs, which);
  const isDelta = which === "delta";
  const label = which === "min" ? "Lowest cell voltage" : which === "max" ? "Highest cell voltage" : "Largest cell delta";
  const decimals = isDelta ? 0 : 3;
  const unit = isDelta ? "mV" : "V";
  const where = x.pack ? `${packLink(x.pack)}${x.cell !== null ? ` · cell ${esc(x.cell)}` : ""}` : "";
  const key = isDelta ? "max_cell_delta" : `cell_${which}`;
  if (x.value === null) {
    const reason = x.expected === 0 ? "No packs" : "Not received";
    return headTile(label, valueHtml(displayNumber(null, { reason })), key);
  }
  const num = displayNumber(x.value, { decimals, unit, hass });
  if (x.complete) {
    return headTile(label, valueHtml(num), key, `<span class="sub" data-where>${where}</span>`);
  }
  const sub = `<span class="sub" data-subtotal>${esc(`Subtotal · ${x.n}/${x.expected} packs`)}: ${esc(num.text)} ${unit} · ${where}</span>`;
  return headTile(label, valueHtml(displayNumber(null, { reason: "Incomplete" })) + sub, key);
}

const VOLTAGE_SOURCE = { bus_sensor: "Bus voltage sensor", median_of_packs: "Median of pack voltages" };

/**
 * Subtotal of an incomplete bank figure (contract C3: the total is `unknown`,
 * attributes `subtotal` + `subtotal_packs` carry the contributing packs). Only
 * for a missing total; a subtotal is never shown as the total (DATA-02).
 */
export function subtotalOf(stateObj) {
  if (missingReason(stateObj) === null) return null;
  const a = stateObj?.attributes ?? {};
  if (a.subtotal === undefined || a.subtotal === null || a.subtotal === "" || typeof a.subtotal === "boolean") return null;
  const n = Number(a.subtotal);
  if (!Number.isFinite(n)) return null;
  const packs = a.subtotal_packs;
  return { value: n, label: `Subtotal${packs !== undefined && packs !== null ? ` · ${packs} packs` : ""}` };
}

function subLine(sub, text) {
  return `<span class="sub" data-subtotal>${esc(sub.label)}: ${esc(text)}</span>`;
}

/** A numeric head-tile figure: the total, or "— Incomplete" plus the labelled subtotal. */
function figure(stateObj, { decimals, unit, hass, cls = "" }) {
  const model = displayState(stateObj, { decimals, unit, hass });
  const sub = subtotalOf(stateObj);
  if (!model.missing || !sub) return valueHtml(model, { cls });
  model.reason = "Incomplete";
  return valueHtml(model, { cls }) + subLine(sub, `${displayNumber(sub.value, { decimals, hass }).text}${unit ? ` ${unit}` : ""}`);
}

export function renderBank(hass, config) {
  const b = config.bank;
  const s = (k) => (b[k] ? hass?.states?.[b[k]] : undefined);

  // Bank current + direction text.
  const cur = displayState(s("current"), { decimals: 1, unit: "A", hass });
  const dirState = s("direction");
  const dirKey = missingReason(dirState) === null ? String(dirState.state).toLowerCase() : null;
  const dirText = DIRECTION_TEXT[dirKey] ?? direction(cur.value) ?? null;
  const dirHtml = dirText
    ? `<span class="dir ${dirText === "Discharging" ? "orange" : dirText === "Charging" ? "blue" : "secondary"}" data-direction="${esc(dirText)}">${esc(dirText)}</span>`
    : "";

  // Packs reporting "6 / 6 current".
  const pc = s("packs_current");
  const nCur = numericValue(pc);
  const nExp = numericValue({ state: pc?.attributes?.expected ?? config.packs.filter((p) => p.expected !== false).length });
  const reporting = nCur === null
    ? valueHtml(displayNumber(null, { reason: missingReason(pc) ?? "Unknown" }))
    : `<span class="v">${esc(nCur)} / ${nExp === null ? DASH : esc(nExp)}</span><span class="u"> current</span>`;

  // Bank voltage, with its source as small subtext (median of packs or bus sensor).
  const vState = s("voltage");
  const vSource = VOLTAGE_SOURCE[vState?.attributes?.source] ?? (subtotalOf(vState) ? VOLTAGE_SOURCE.median_of_packs : null);
  const vSub = vSource ? `<span class="sub" data-voltage-source>${esc(vSource)}</span>` : "";

  // BMS alarms — never reassuring on missing data; with a subtotal the bank
  // status itself stays UNKNOWN.
  const apState = s("alarm_packs");
  const ap = numericValue(apState);
  let alarms;
  if (ap === null) {
    const sub = subtotalOf(apState);
    alarms = `<span class="v missing" data-alarm="unknown">UNKNOWN</span><span class="reason">${esc(sub ? "Incomplete" : (missingReason(apState) ?? "Unknown"))}</span>`;
    if (sub) alarms += subLine(sub, `${sub.value} ${sub.value === 1 ? "pack" : "packs"} alarming`);
  } else if (ap === 0) alarms = `<span class="v" data-alarm="off">No BMS alarms</span>`;
  else alarms = `<span class="v red" data-alarm="on"><span aria-hidden="true">⚠</span> ${esc(ap)} ${ap === 1 ? "pack" : "packs"} alarming</span>`;

  const header = `
<section class="card bankhead">
  <h2 class="sect-h">${esc(config.title ?? "Battery bank")}</h2>
  <div class="tiles head9">
    ${headTile("State of charge", figure(s("soc"), { decimals: 1, unit: "%", hass }), "soc")}
    ${headTile("Bank voltage", figure(vState, { decimals: 2, unit: "V", hass, cls: "amber" }), "voltage", vSub)}
    ${headTile("Bank current", figure(s("current"), { decimals: 1, unit: "A", hass, cls: "blue" }) + dirHtml, "current")}
    ${headTile("Nominal bank capacity", figure(s("nominal_energy"), { decimals: 2, unit: "kWh", hass, cls: "cyan" }), "nominal_energy")}
    ${headTile("Packs reporting", reporting, "packs_current")}
    ${headTile("BMS alarms", alarms, "alarm_packs")}
    ${extremeTile(hass, config.packs, "min")}
    ${extremeTile(hass, config.packs, "max")}
    ${extremeTile(hass, config.packs, "delta")}
  </div>
  <p class="context secondary">${[...contextLine(hass, b, dirText).map(esc), latestDataHtml(hass, config.packs)].join(" · ")}</p>
</section>`;

  const rows = config.packs.length
    ? `<div class="rows">${config.packs.map((p) => renderPackRow(hass, p, { extraHtml: config.charge_status === true ? chargeStripHtml(hass, p) : "" })).join("")}</div>`
    : `<div class="card empty secondary">No packs discovered yet. Packs appear here after the bridge has confirmed them.</div>`;
  return `<div class="bank">${header}${rows}</div>`;
}

/**
 * The BMS's one charge-phase timer against the configured duration of a
 * phase: "12m 30s / 1h 00m". The timer measures the time in the *current*
 * charge status, so it belongs to this phase only while the pack is in it;
 * otherwise "—" stands in for it. Missing setting: "—" too.
 */
export function phaseTimerModel(hass, e, phase, settingKey) {
  const status = hass?.states?.[e.charge_status];
  const setting = hass?.states?.[e[settingKey]];
  const inPhase = missingReason(status) === null && status.state === phase;
  const elapsed = inPhase ? elapsedText(hass?.states?.[e.charge_elapsed]) : null;
  const set = elapsedText(setting);
  if (elapsed === null && set === null) {
    return displayNumber(null, { reason: missingReason(setting) ?? "Unknown" });
  }
  return { text: `${elapsed ?? DASH} / ${set ?? DASH}`, unit: "", missing: false, reason: null, value: null };
}

function stripTile(label, model, key, sub) {
  return `<div class="tile" data-key="${esc(key)}"><span class="lbl">${esc(label)}</span><span class="val">${valueHtml(model)}</span><span class="sub">${esc(sub)}</span></div>`;
}

/**
 * Bluetooth (OWNER_DECISIONS_V3 D3): per pack row the charge status the BMS
 * reports, and the RCV / RFV timers as "elapsed / set" (``phaseTimerModel``).
 * Empty for a pack without a charge status entity (serial / tcp).
 */
export function chargeStripHtml(hass, pack) {
  const e = pack.entities;
  if (!e.charge_status) return "";
  const status = displayState(hass?.states?.[e.charge_status], { hass });
  return `<div class="tiles chargestrip" data-charge-strip>${[
    stripTile("Charge status", status, "charge_status", "Reported by the BMS"),
    stripTile("RCV time", phaseTimerModel(hass, e, "Absorption", "rcv_time"), "rcv_time", "elapsed in Absorption / set"),
    stripTile("RFV time", phaseTimerModel(hass, e, "Float", "rfv_time"), "rfv_time", "elapsed in Float / set"),
  ].join("")}</div>`;
}

/**
 * Spec §3 item 2: the time of the most recent data of any pack, as an age that
 * keeps ticking without new data (absolute time in the tooltip).
 */
export function latestDataHtml(hass, packs, now = clock.now()) {
  let ts = null;
  for (const p of packs) {
    const t = p.entities.last_seen ? parseTimestamp(hass?.states?.[p.entities.last_seen]?.state) : null;
    if (t !== null && (ts === null || t > ts)) ts = t;
  }
  if (ts === null) return `<span data-latest>Latest data ${DASH}</span>`;
  let when;
  try {
    when = new Date(ts).toLocaleString(numberLocale(hass).locale, { timeZone: hass?.config?.time_zone || undefined });
  } catch {
    when = new Date(ts).toISOString(); // unknown zone or locale: still a correct instant
  }
  return `<span data-latest title="${esc(when)}">Latest data <span class="age" data-ts="${ts}">${esc(ageLabel(now - ts))}</span></span>`;
}

/**
 * One context item: the complete value, else the explicitly labelled subtotal
 * ("SoC range (Subtotal · 5/6 packs): 3 pp"), else "—".
 */
function contextItem(name, stateObj, format) {
  const v = numericValue(stateObj);
  if (v !== null) return `${name}: ${format(v)}`;
  const sub = subtotalOf(stateObj);
  if (sub) return `${name} (${sub.label}): ${format(sub.value)}`;
  return `${name} ${DASH}`;
}

/** Footer (3.1): only SoC range and Latest data; everything else is a tile. */
function contextLine(hass, b, dirText) {
  const s = (k) => (b[k] ? hass?.states?.[b[k]] : undefined);
  const num = (v, d) => displayNumber(v, { decimals: d, hass }).text;
  const parts = [];
  if (dirText === "Mixed current directions") parts.push(dirText);
  parts.push(contextItem("SoC range", s("soc_spread"), (v) => `${num(v, 0)} pp`));
  return parts;
}

export class BbcBankCard extends BbcElement {
  static get styles() {
    return `${PACK_CSS}
.bank { display: flex; flex-direction: column; gap: 12px; }
.bankhead { display: flex; flex-direction: column; gap: 12px; container-type: inline-size; }
/* Nine tiles in order: one row on a wide card, 5 + 4 below that, then 3 and 2 columns. */
.head9 { grid-template-columns: repeat(9, minmax(0, 1fr)); }
@container (max-width: 1100px) { .head9 { grid-template-columns: repeat(5, minmax(0, 1fr)); } }
@container (max-width: 760px) { .head9 { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
@container (max-width: 520px) { .head9 { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
a.packlink { display: inline; min-height: 0; color: var(--bbc-text); text-decoration: underline; text-underline-offset: 2px; }
.sub { display: block; font-size: 0.8em; color: var(--bbc-text-secondary); }
.context { font-size: 0.85em; }
.rows { display: flex; flex-direction: column; gap: 10px; }
`;
  }

  normalizeConfig(config) {
    const bank = config.bank && typeof config.bank === "object" ? config.bank : {};
    const packs = Array.isArray(config.packs) ? config.packs.map(normalizePack) : [];
    return { ...config, bank, packs };
  }

  entityIds() {
    const b = this._config.bank;
    return [...BANK_KEYS.map((k) => b[k]).filter(Boolean), ...this._config.packs.flatMap(rowEntityIds)];
  }

  renderHtml() {
    return renderBank(this._hass, this._config);
  }

  getCardSize() {
    return 3 + 2 * (this._config?.packs?.length ?? 0);
  }

  getGridOptions() {
    return { columns: "full" };
  }
}
