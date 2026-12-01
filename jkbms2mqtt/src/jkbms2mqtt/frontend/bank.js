// <bbc-bank-card>: bank header, context line and the compact stacked pack
// rows (spec §3). Consumes the bridge's bank_* entities (contract C3); it
// does not recompute totals in the browser. No DC power anywhere (UI-01).

import { BbcElement } from "./base.js";
import {
  DASH,
  direction,
  displayNumber,
  displayState,
  esc,
  milliVolts,
  missingReason,
  numericValue,
  valueHtml,
} from "./format.js";
import { PACK_CSS, normalizePack, renderPackRow } from "./pack.js";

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
  return [...ROW_KEYS.map((k) => e[k]), ...e.probes].filter((id) => typeof id === "string" && id);
}

function headTile(label, inner, key) {
  return `<div class="tile" data-key="${key}"><span class="lbl">${esc(label)}</span><span class="val">${inner}</span></div>`;
}

export function renderBank(hass, config) {
  const b = config.bank;
  const s = (k) => (b[k] ? hass?.states?.[b[k]] : undefined);

  // State of charge — complete total or explicit subtotal (DATA-02).
  const socState = s("soc");
  const soc = displayState(socState, { decimals: 1, unit: "%", hass });
  let socExtra = "";
  const sub = socState?.attributes?.subtotal;
  if (soc.missing && sub !== undefined && sub !== null && Number.isFinite(Number(sub))) {
    soc.reason = "Incomplete";
    const n = socState.attributes.subtotal_packs;
    socExtra = `<span class="sub">Subtotal${n !== undefined ? ` · ${esc(n)} packs` : ""}: ${esc(displayNumber(Number(sub), { decimals: 1, hass }).text)} %</span>`;
  }

  // Bank current + direction text.
  const cur = displayState(s("current"), { decimals: 1, unit: "A", hass });
  const dirState = s("direction");
  const dirKey = missingReason(dirState) === null ? String(dirState.state).toLowerCase() : null;
  const dirText = DIRECTION_TEXT[dirKey] ?? direction(cur.value) ?? null;
  const dirHtml = dirText
    ? `<span class="dir ${dirText === "Discharging" ? "orange" : dirText === "Charging" ? "blue" : "secondary"}" data-direction="${esc(dirText)}">${esc(dirText)}</span>`
    : "";

  const nominal = displayState(s("nominal_energy"), { decimals: 2, unit: "kWh", hass });

  // Packs reporting "6 / 6 current".
  const pc = s("packs_current");
  const nCur = numericValue(pc);
  const nExp = numericValue({ state: pc?.attributes?.expected ?? config.packs.filter((p) => p.expected !== false).length });
  const reporting = nCur === null
    ? valueHtml(displayNumber(null, { reason: missingReason(pc) ?? "Unknown" }))
    : `<span class="v">${esc(nCur)} / ${nExp === null ? DASH : esc(nExp)}</span><span class="u"> current</span>`;

  // BMS alarms — never reassuring on missing data.
  const ap = numericValue(s("alarm_packs"));
  let alarms;
  if (ap === null) alarms = `<span class="v missing" data-alarm="unknown">UNKNOWN</span><span class="reason">${esc(missingReason(s("alarm_packs")) ?? "Unknown")}</span>`;
  else if (ap === 0) alarms = `<span class="v" data-alarm="off">No BMS alarms</span>`;
  else alarms = `<span class="v red" data-alarm="on"><span aria-hidden="true">⚠</span> ${esc(ap)} ${ap === 1 ? "pack" : "packs"} alarming</span>`;

  const header = `
<section class="card bankhead">
  <h2>${esc(config.title ?? "Battery bank")}</h2>
  <div class="tiles head5">
    ${headTile("State of charge", valueHtml(soc) + socExtra, "soc")}
    ${headTile("Bank current", valueHtml(cur, { cls: "blue" }) + dirHtml, "current")}
    ${headTile("Nominal bank capacity", valueHtml(nominal, { cls: "cyan" }), "nominal_energy")}
    ${headTile("Packs reporting", reporting, "packs_current")}
    ${headTile("BMS alarms", alarms, "alarm_packs")}
  </div>
  <p class="context secondary">${contextLine(hass, b, dirText).map(esc).join(" · ")}</p>
</section>`;

  const rows = config.packs.length
    ? `<div class="rows">${config.packs.map((p) => renderPackRow(hass, p)).join("")}</div>`
    : `<div class="card empty secondary">No packs discovered yet. Packs appear here after the bridge has confirmed them.</div>`;
  return `<div class="bank">${header}${rows}</div>`;
}

function contextLine(hass, b, dirText) {
  const s = (k) => (b[k] ? hass?.states?.[b[k]] : undefined);
  const parts = [];
  if (dirText === "Mixed current directions") parts.push(dirText);
  const spread = displayState(s("soc_spread"), { decimals: 0, unit: "pp", hass });
  parts.push(`SoC range ${spread.missing ? DASH : `${spread.text} pp`}`);

  const dState = s("max_cell_delta");
  const dmv = numericValue(dState) === null ? null : (dState.attributes?.unit_of_measurement === "V" ? milliVolts(dState) : numericValue(dState));
  const dPack = dState?.attributes?.pack_name ?? dState?.attributes?.pack_id;
  parts.push(
    dmv === null
      ? `Largest cell delta ${DASH}`
      : `Largest cell delta: ${dPack ? `${dPack} · ` : ""}${displayNumber(dmv, { decimals: 0, hass }).text} mV`,
  );

  const tState = s("max_temperature");
  const t = numericValue(tState);
  const tPack = tState?.attributes?.pack_name ?? tState?.attributes?.pack ?? tState?.attributes?.pack_id;
  parts.push(
    t === null
      ? `Highest probe temperature ${DASH}`
      : `Highest probe temperature: ${tPack ? `${tPack} · ` : ""}${displayNumber(t, { decimals: 1, hass }).text} °C`,
  );

  const vState = s("voltage");
  const v = numericValue(vState);
  if (v !== null) {
    const label = vState.attributes?.source === "bus_sensor" ? "Bus voltage" : "Median pack voltage";
    parts.push(`${label} ${displayNumber(v, { decimals: 2, hass }).text} V`);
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
