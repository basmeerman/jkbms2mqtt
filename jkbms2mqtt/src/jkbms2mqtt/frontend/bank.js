// <bbc-bank-card>: bank header, context line and the compact stacked pack
// rows (spec §3). Consumes the bridge's bank_* entities (contract C3); it
// does not recompute totals in the browser. No DC power anywhere (UI-01).

import { BbcElement } from "./base.js";
import {
  DASH,
  ageLabel,
  clock,
  direction,
  displayNumber,
  displayState,
  esc,
  missingReason,
  numberLocale,
  numericValue,
  parseTimestamp,
  valueHtml,
} from "./format.js";
import { PACK_CSS, modeEntity, normalizePack, renderPackRow } from "./pack.js";

const BANK_KEYS = [
  "soc",
  "current",
  "voltage",
  "soc_spread",
  "max_cell_delta",
  "max_temperature",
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
  "last_seen",
  "charge",
  "discharge",
  "balance",
  "alarm",
  "alarm_bits",
  "alarms_text",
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

function headTile(label, inner, key) {
  return `<div class="tile" data-key="${key}"><span class="lbl">${esc(label)}</span><span class="val">${inner}</span></div>`;
}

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
  <h2>${esc(config.title ?? "Battery bank")}</h2>
  <div class="tiles head5">
    ${headTile("State of charge", figure(s("soc"), { decimals: 1, unit: "%", hass }), "soc")}
    ${headTile("Bank current", figure(s("current"), { decimals: 1, unit: "A", hass, cls: "blue" }) + dirHtml, "current")}
    ${headTile("Nominal bank capacity", figure(s("nominal_energy"), { decimals: 2, unit: "kWh", hass, cls: "cyan" }), "nominal_energy")}
    ${headTile("Packs reporting", reporting, "packs_current")}
    ${headTile("BMS alarms", alarms, "alarm_packs")}
  </div>
  <p class="context secondary">${[...contextLine(hass, b, dirText).map(esc), latestDataHtml(hass, config.packs)].join(" · ")}</p>
</section>`;

  const rows = config.packs.length
    ? `<div class="rows">${config.packs.map((p) => renderPackRow(hass, p)).join("")}</div>`
    : `<div class="card empty secondary">No packs discovered yet. Packs appear here after the bridge has confirmed them.</div>`;
  return `<div class="bank">${header}${rows}</div>`;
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
function contextItem(name, stateObj, format, { named = false } = {}) {
  const a = stateObj?.attributes ?? {};
  const v = numericValue(stateObj);
  if (v !== null) {
    const pack = named ? (a.pack_name ?? a.pack ?? a.pack_id) : null;
    return `${name}: ${pack ? `${pack} · ` : ""}${format(v, a)}`;
  }
  const sub = subtotalOf(stateObj);
  if (sub) {
    const pack = named ? (a.subtotal_pack_name ?? a.subtotal_pack_id) : null;
    return `${name} (${sub.label}): ${pack ? `${pack} · ` : ""}${format(sub.value, a)}`;
  }
  return `${name} ${DASH}`;
}

function contextLine(hass, b, dirText) {
  const s = (k) => (b[k] ? hass?.states?.[b[k]] : undefined);
  const num = (v, d) => displayNumber(v, { decimals: d, hass }).text;
  const parts = [];
  if (dirText === "Mixed current directions") parts.push(dirText);
  parts.push(contextItem("SoC range", s("soc_spread"), (v) => `${num(v, 0)} pp`));
  parts.push(
    contextItem("Largest cell delta", s("max_cell_delta"), (v, a) => `${num(a.unit_of_measurement === "V" ? v * 1000 : v, 0)} mV`, { named: true }),
  );
  parts.push(
    contextItem(
      "Highest probe temperature",
      s("max_temperature"),
      (v, a) => `${num(v, 1)}${a.unit_of_measurement ? ` ${a.unit_of_measurement}` : ""}`,
      { named: true },
    ),
  );
  const vState = s("voltage");
  if (numericValue(vState) !== null || subtotalOf(vState)) {
    const label = vState.attributes?.source === "bus_sensor" ? "Bus voltage" : "Median pack voltage";
    parts.push(contextItem(label, vState, (v) => `${num(v, 2)} V`));
  }
  return parts;
}

export class BbcBankCard extends BbcElement {
  static get styles() {
    return `${PACK_CSS}
.bank { display: flex; flex-direction: column; gap: 12px; }
.bankhead { display: flex; flex-direction: column; gap: 12px; container-type: inline-size; }
.bankhead h2 { font-size: 1.2em; }
.head5 { grid-template-columns: repeat(5, minmax(0, 1fr)); }
@container (max-width: 760px) { .head5 { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
.sub { display: block; font-size: 0.8em; color: var(--bbc-text-secondary); }
.context { font-size: 0.85em; }
.rows { display: flex; flex-direction: column; gap: 10px; }`;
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
