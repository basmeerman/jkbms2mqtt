// Pack renderer (spec §4 anatomy). One shared renderer and one set of
// building blocks for the Overview card, the card on top of a pack detail
// page and the compact rows on Bank (VIS-01). No DC power anywhere (UI-01).

import { chargeStripHtml } from "./charge.js";
import { CELLS_CSS, renderCellGrid } from "./cells.js";
import {
  DASH,
  ageLabel,
  alarmListText,
  binaryLabel,
  clock,
  direction,
  displayNumber,
  displayState,
  durationLabel,
  esc,
  freshnessBucket,
  freshnessLabel,
  milliVolts,
  missingReason,
  numericValue,
  parseTimestamp,
  toCelsius,
  valueHtml,
} from "./format.js";
import { navWrap, safeRoute } from "./nav.js";

export const DEFAULT_STALE_AFTER_S = 15;
/** Temperature probes shown on the pack card (3.1). */
export const CARD_PROBES = 2;
export const DEFAULT_NOT_SEEN_AFTER_S = 300;
export const IDLE_THRESHOLD_A = 0.5;
const ROUTE_PREFIX = "/battery-bank-compact/pack-";
const PACK_ID_RE = /^[a-z0-9][a-z0-9_-]*$/;

/** Validate a pack block from the generated YAML (contract C5). */
export function normalizePack(pack) {
  if (!pack || typeof pack !== "object") throw new Error("pack: missing");
  const id = String(pack.pack_id ?? "");
  if (!PACK_ID_RE.test(id)) throw new Error(`pack.pack_id invalid: ${id}`);
  const route = safeRoute(pack.route) ?? `${ROUTE_PREFIX}${id}`;
  const entities = pack.entities && typeof pack.entities === "object" ? pack.entities : {};
  return {
    ...pack,
    pack_id: id,
    name: pack.name ?? id,
    route,
    entities: {
      ...entities,
      probes: Array.isArray(entities.probes) ? entities.probes : [],
      cells: Array.isArray(entities.cells) ? entities.cells : [],
      wire_resistance: Array.isArray(entities.wire_resistance) ? entities.wire_resistance : [],
    },
  };
}

/** Every entity id a pack rendering depends on. */
export function packEntityIds(pack) {
  const e = pack.entities;
  const ids = [];
  for (const [key, value] of Object.entries(e)) {
    if (Array.isArray(value)) ids.push(...value);
    else if (typeof value === "string" && key !== "availability") ids.push(value);
  }
  if (typeof e.availability === "string") ids.push(e.availability);
  ids.push(modeEntity(pack));
  return ids.filter((id) => typeof id === "string" && id.length > 0);
}

const st = (hass, id) => (id ? hass?.states?.[id] : undefined);

/** The bridge's operating-mode sensor (passive_listening / active_polling). */
export const DEFAULT_MODE_ENTITY = "sensor.jkbms2mqtt_mode";
export const modeEntity = (pack) => (typeof pack.mode_entity === "string" && pack.mode_entity) || DEFAULT_MODE_ENTITY;

const OFFLINE_STATES = new Set(["unavailable", "offline", "off", "not_home"]);

/**
 * Freshness of a pack. The backend decides "current" (it takes the pack's
 * entities `unavailable` when it is not); the last_seen age picks the
 * not-current label, and an age beyond `not_seen_after_s` is never current
 * (backstop for a retained `online` that outlived the bridge; skew below that
 * limit is tolerated). `stale_after_s` / `not_seen_after_s`
 * are the backend's effective per-pack values from the generator (contract C5).
 */
export function packFreshness(hass, pack, opts = {}) {
  const now = opts.now ?? clock.now();
  const staleMs = 1000 * (pack.stale_after_s ?? opts.staleAfterS ?? DEFAULT_STALE_AFTER_S);
  const notSeenMs = 1000 * (pack.not_seen_after_s ?? opts.notSeenAfterS ?? DEFAULT_NOT_SEEN_AFTER_S);
  const e = pack.entities;
  const core = [e.soc, e.voltage, e.current].filter(Boolean).map((id) => st(hass, id));
  const avail = typeof e.availability === "string" && e.availability ? st(hass, e.availability) : null;
  // No known SoC / voltage / current at all (e.g. `unknown` right after an HA
  // restart) is not "current" either, even while the entities are available.
  const noValues = core.every((s) => missingReason(s) !== null);
  const unavailable =
    noValues ||
    core.some((s) => s?.state === "unavailable") ||
    (avail !== null && (!avail || OFFLINE_STATES.has(String(avail.state).toLowerCase())));
  const ts = parseTimestamp(st(hass, e.last_seen)?.state);
  const never = ts === null && noValues;
  const ageMs = ts === null ? null : now - ts;
  const bucket = freshnessBucket({ ageMs, staleMs, notSeenMs, unavailable, never });
  // The mode sensor follows the bridge's own availability: unavailable means
  // the bridge itself is offline.
  const mode = st(hass, modeEntity(pack));
  const label = freshnessLabel(bucket, {
    passive: mode?.state === "passive_listening",
    bridgeOffline: mode?.state === "unavailable",
  });
  return { bucket, label, ts, ageMs, staleMs, notSeenMs, unavailable };
}

/** Age label element that keeps ticking without new data. */
export function ageHtml(fresh) {
  if (fresh.ts === null) return "";
  return `<span class="age" data-ts="${fresh.ts}" data-bucket="${fresh.bucket}" data-stale-ms="${fresh.staleMs}" data-notseen-ms="${fresh.notSeenMs}" data-unavailable="${fresh.unavailable ? 1 : 0}">${esc(ageLabel(fresh.ageMs))}</span>`;
}

export function availabilityHtml(fresh) {
  const age = ageHtml(fresh);
  const cls = fresh.bucket === "current" ? "avail" : "avail notcurrent";
  return `<span class="${cls}" data-freshness="${fresh.bucket}"><span class="avail-label">${esc(fresh.label)}</span>${age ? " · " + age : ""}</span>`;
}

/** Suffix + class for a badge whose pack is not current (spec §8: old values dimmed, labelled). */
const STALE_SUFFIX = " · stale";

/**
 * Charge / Discharge / Balance status badge: ON, OFF or UNKNOWN (UI-02). When
 * the pack is not current a known value stays visible but grey, with "stale".
 */
export function statusBadge(label, stateObj, { stale = false } = {}) {
  const value = binaryLabel(stateObj);
  if (stale && value !== "UNKNOWN") {
    return `<span class="badge stale" data-status="${esc(label)}" data-stale="1">${esc(label)} ${value}${STALE_SUFFIX}</span>`;
  }
  return `<span class="badge ${value.toLowerCase()}" data-status="${esc(label)}">${esc(label)} ${value}</span>`;
}

/**
 * Alarm state ON / OFF / UNKNOWN. A configured `alarm` binary wins; when the
 * generator passes `alarm: null` the state is derived from the `alarm_bits`
 * sensor: 0 -> OFF, > 0 -> ON, unknown/unavailable/missing -> UNKNOWN (never a
 * reassuring OFF on missing data, DATA-01).
 */
export function alarmState(hass, pack) {
  const e = pack.entities;
  if (typeof e.alarm === "string" && e.alarm) return binaryLabel(st(hass, e.alarm));
  if (typeof e.alarm_bits === "string" && e.alarm_bits) {
    const bits = numericValue(st(hass, e.alarm_bits));
    if (bits === null) return "UNKNOWN";
    return bits === 0 ? "OFF" : "ON";
  }
  return "UNKNOWN";
}

/**
 * BMS alarm badge: explicit text + icon; never reassuring on missing data.
 * The bridge's comma-joined alarm names are shown readable and wrappable
 * ("Cell undervoltage, Charge overtemperature"), so a long list never
 * overflows a phone-width card (VIS-04). Not current → grey with "stale".
 */
export function alarmBadge(hass, pack, { stale = false } = {}) {
  const e = pack.entities;
  const text = st(hass, e.alarms_text);
  const label = alarmState(hass, pack);
  const staleCls = stale && label !== "UNKNOWN" ? " stale" : "";
  const staleAttr = staleCls ? ' data-stale="1"' : "";
  const suffix = staleCls ? STALE_SUFFIX : "";
  if (label === "ON") {
    const names = missingReason(text) === null && !/^(ok|none|no alarms?)$/i.test(text.state) ? alarmListText(text.state) : "";
    const detail = names ? `: <span class="alarm-detail">${esc(names)}</span>` : "";
    return `<span class="badge alarm${staleCls}" data-alarm="on"${staleAttr}><span aria-hidden="true">⚠</span> BMS alarm${detail}${suffix}</span>`;
  }
  if (label === "OFF") return `<span class="badge${staleCls}" data-alarm="off"${staleAttr}>No BMS alarms${suffix}</span>`;
  return `<span class="badge unknown" data-alarm="unknown">Alarm status UNKNOWN</span>`;
}

/** Battery shape with SoC fill; a missing SoC has no fill at all (never 0 %). */
export function batteryHtml(hass, pack, { size = "large" } = {}) {
  const soc = numericValue(st(hass, pack.entities.soc));
  if (soc === null) {
    const reason = missingReason(st(hass, pack.entities.soc)) ?? "Unknown";
    return `<div class="batt ${size} missing" role="img" aria-label="State of charge ${esc(reason)}"><span class="pct">${DASH}</span></div>`;
  }
  const fill = Math.max(0, Math.min(100, soc));
  const pct = displayNumber(soc, { decimals: 0, hass }).text;
  return `<div class="batt ${size}" role="img" aria-label="State of charge ${pct}%"><div class="fill" style="height:${fill}%"></div><span class="pct">${pct}%</span></div>`;
}

/**
 * This BMS reports an unconnected temperature probe as exactly 0.0 °C and has
 * no "probe present" flag, so an exact 0 °C is treated as "Not connected" —
 * never shown as 0 °C (same rule as the backend's bank max_probe_temp). The
 * comparison is made in °C: HA may convert the entity to the user's unit
 * system, where the same reading is 32 °F. Units come from the entity, never
 * hard-coded.
 */
export const PROBE_NOT_CONNECTED = "Not connected";

const unitOf = (s) => s?.attributes?.unit_of_measurement ?? "";

/** Temperature of an entity in °C, or null. */
export function celsiusOf(stateObj) {
  return toCelsius(numericValue(stateObj), unitOf(stateObj));
}

/** True when a probe reads exactly 0.0 °C (in any unit): no probe connected. */
export function probeNotConnected(stateObj) {
  const c = celsiusOf(stateObj);
  return c !== null && Math.abs(c) < 1e-6;
}

/** A probe's value in its own unit, or null when missing / not connected. */
export function probeValue(stateObj) {
  return probeNotConnected(stateObj) ? null : numericValue(stateObj);
}

export function probeModel(hass, id) {
  const s = st(hass, id);
  if (probeNotConnected(s)) return displayNumber(null, { unit: unitOf(s), reason: PROBE_NOT_CONNECTED });
  return displayState(s, { decimals: 1, hass });
}

/** Hottest connected probe, compared in °C, shown in that probe's own unit. */
function maxProbe(hass, pack) {
  let best = null;
  for (const id of pack.entities.probes) {
    const s = st(hass, id);
    const v = probeValue(s);
    if (v === null) continue;
    const c = celsiusOf(s);
    if (best === null || c > best.c) best = { c, value: v, unit: unitOf(s) };
  }
  return best;
}

function maxProbeReason(hass, pack) {
  const ids = pack.entities.probes;
  if (!ids.length) return "No probe";
  return ids.some((id) => probeNotConnected(st(hass, id))) ? PROBE_NOT_CONNECTED : "Not received";
}

function cellDeltaModel(hass, pack) {
  const s = st(hass, pack.entities.cell_delta);
  const mv = milliVolts(s);
  return displayNumber(mv, { decimals: 0, unit: "mV", hass, reason: missingReason(s) ?? "Unknown" });
}

/**
 * A pack's lowest or highest cell from the BMS cell statistics
 * (`cell_min` / `cell_max` voltage + `cell_min_no` / `cell_max_no` number,
 * contract C5). `which` is "min" or "max". Returns
 * `{ value: V | null, cell: n | null, state }`.
 */
export function cellExtreme(hass, pack, which) {
  const e = pack.entities;
  const s = st(hass, e[`cell_${which}`]);
  const v = numericValue(s);
  const n = numericValue(st(hass, e[`cell_${which}_no`]));
  const unit = unitOf(s);
  const value = v === null ? null : unit === "mV" ? v / 1000 : v;
  return { value, cell: n !== null && Number.isInteger(n) && n > 0 ? n : null, state: s };
}

function cellExtremeTile(hass, pack, which) {
  const x = cellExtreme(hass, pack, which);
  const label = which === "min" ? "Lowest cell" : "Highest cell";
  const model = displayNumber(x.value, { decimals: 3, unit: "V", hass, reason: missingReason(x.state) ?? "Unknown" });
  const sub = x.value !== null && x.cell !== null ? `<span class="sub" data-cell-no>cell ${esc(x.cell)}</span>` : "";
  return tile(label, model, { key: `cell_${which}`, extra: sub });
}

function currentModel(hass, pack) {
  return displayState(st(hass, pack.entities.current), { decimals: 1, unit: "A", hass });
}

function directionHtml(model) {
  const dir = direction(model.value, IDLE_THRESHOLD_A);
  if (!dir) return "";
  const cls = dir === "Discharging" ? "orange" : dir === "Charging" ? "blue" : "secondary";
  return `<span class="dir ${cls}" data-direction="${dir}">${dir}</span>`;
}

/**
 * A metric tile. On detail pages (`interactive`) the tile is a button that
 * opens HA's More info for its entity; on overview pages the whole card is the
 * single navigation target, so tiles stay inert (spec §2).
 */
function tile(label, model, { accent = "", entity = null, interactive = false, extra = "", key = "", html = null } = {}) {
  const inner = html ?? valueHtml(model, { cls: model.missing ? "" : accent });
  const body = `<span class="lbl">${esc(label)}</span><span class="val">${inner}</span>${extra}`;
  if (interactive && entity) {
    return `<button type="button" class="tile" data-key="${esc(key)}" data-more-info="${esc(entity)}">${body}</button>`;
  }
  return `<div class="tile" data-key="${esc(key)}">${body}</div>`;
}

function roleHtml(pack) {
  if (pack.role === "master") return `<span class="badge role">Master</span>`;
  if (pack.bus_address !== undefined && pack.bus_address !== null) {
    return `<span class="secondary role">Address ${esc(pack.bus_address)}</span>`;
  }
  return "";
}

/** Full pack card (Overview and detail). */
export function renderPackCard(hass, rawPack, { navigate = true, now } = {}) {
  const pack = rawPack;
  const e = pack.entities;
  const fresh = packFreshness(hass, pack, { now });
  const interactive = !navigate;
  const stale = fresh.bucket !== "current";
  const current = currentModel(hass, pack);
  const remaining = displayState(st(hass, e.remaining_ah), { decimals: 1, unit: "Ah", hass });
  const lastSeenTile = displayNumber(null, { reason: fresh.label });
  const lastSeenHtml = fresh.ts === null ? null : `<span class="v">${ageHtml(fresh)}</span>`;

  const tiles = [
    tile("Voltage", displayState(st(hass, e.voltage), { decimals: 3, unit: "V", hass }), { accent: "amber", entity: e.voltage, interactive, key: "voltage" }),
    tile("Current", current, { accent: "blue", entity: e.current, interactive, extra: directionHtml(current), key: "current" }),
    tile("Balance current", displayState(st(hass, e.balance_current), { decimals: 2, unit: "A", hass }), { accent: "purple", entity: e.balance_current, interactive, key: "balance_current" }),
    tile("Cell delta", cellDeltaModel(hass, pack), { entity: e.cell_delta, interactive, key: "cell_delta" }),
    tile("Cycles", displayState(st(hass, e.cycles), { decimals: 0, unit: "", hass }), { accent: "cyan", entity: e.cycles, interactive, key: "cycles" }),
    tile("Last data", lastSeenTile, { entity: e.last_seen, interactive, key: "last_data", html: lastSeenHtml }),
  ].join("");

  // Probes 1–2 and MOSFET only (3.1): probes 3–5 are rarely fitted and are
  // never received in passive listening; their history stays on the pack page.
  const temps = [
    ...e.probes.slice(0, CARD_PROBES).map((id, i) =>
      tile(`Temperature ${i + 1}`, probeModel(hass, id), { entity: id, interactive, key: `probe_${i + 1}` }),
    ),
    e.mos_temp ? tile("MOSFET", displayState(st(hass, e.mos_temp), { decimals: 1, hass }), { entity: e.mos_temp, interactive, key: "mos_temp" }) : "",
  ].join("");

  const wire = wireResistanceHtml(hass, pack);
  const notes = footerNotes(hass, pack, fresh);
  const runtime = e.runtime ? numericValue(st(hass, e.runtime)) : null;

  const card = `
<article class="card pack ${fresh.bucket === "current" ? "" : "stale"}" data-pack-id="${esc(pack.pack_id)}">
  <header class="head">
    <div class="title"><h3 class="name sect-h">${esc(pack.name)}</h3>${roleHtml(pack)}</div>
    <div class="headright">${availabilityHtml(fresh)}${alarmBadge(hass, pack, { stale })}</div>
  </header>
  <div class="top">
    <div class="battcol">
      ${batteryHtml(hass, pack)}
      <dl class="ah">
        <div><dt>Remaining</dt><dd>${valueHtml(remaining)}</dd></div>
        <div><dt>Nominal</dt><dd>${nominalHtml(hass, pack)}</dd></div>
      </dl>
    </div>
    <div class="tiles">${tiles}</div>
  </div>
  <div class="badges">
    ${statusBadge("Charge", st(hass, e.charge), { stale })}
    ${statusBadge("Discharge", st(hass, e.discharge), { stale })}
    ${statusBadge("Balance", st(hass, e.balance), { stale })}
  </div>
  ${chargeStripHtml(hass, pack)}
  <section><h4 class="sub-h">Cell voltages</h4>${renderCellGrid(hass, e.cells)}</section>
  ${temps ? `<section><h4 class="sub-h">Temperatures</h4><div class="tiles temps">${temps}</div></section>` : ""}
  ${wire}
  <footer class="foot secondary">
    <span data-freshness-note>${esc(fresh.label)}${fresh.ts === null ? "" : ` · data ${ageHtml(fresh)}`}</span>
    ${runtime !== null ? `<span>Runtime ${esc(durationLabel(runtime))}</span>` : ""}
    ${notes.map((n) => `<span class="note">${esc(n)}</span>`).join("")}
  </footer>
</article>`;
  return navWrap(card, pack.route, null, navigate);
}

const NOMINAL_SOURCE = { bms: "BMS-configured", installation_config: "Installation config" };

/**
 * Nominal Ah is metadata: when the live entity is unavailable (offline pack),
 * the catalog's nominal reference from the pack config is shown, labelled
 * with its source, instead of "Unavailable".
 */
function nominalHtml(hass, pack) {
  const model = displayState(st(hass, pack.entities.nominal_ah), { decimals: 0, unit: "Ah", hass });
  const ah = Number(pack.nominal?.capacity_ah);
  if (!model.missing || pack.nominal?.capacity_ah == null || !Number.isFinite(ah)) return valueHtml(model);
  const source = NOMINAL_SOURCE[pack.nominal.source] ?? "Configured";
  return `${valueHtml(displayNumber(ah, { decimals: 0, unit: "Ah", hass }))}<span class="reason" data-nominal-source>${esc(source)}</span>`;
}

function wireResistanceHtml(hass, pack) {
  const ids = pack.entities.wire_resistance;
  const states = ids.map((id) => st(hass, id));
  if (!states.some((s) => numericValue(s) !== null)) return "";
  const cells = states
    .map((s, i) => {
      const m = displayState(s, { decimals: 3, hass });
      return `<div class="cell${m.missing ? " missing" : ""}"><span class="no">${String(i + 1).padStart(2, "0")}</span><span class="cv">${esc(m.text)}</span></div>`;
    })
    .join("");
  const unit = states.find((s) => s?.attributes?.unit_of_measurement)?.attributes.unit_of_measurement ?? "";
  return `<section><h4 class="sub-h">Wire resistance${unit ? ` (${esc(unit)})` : ""}</h4><div class="cellwrap"><div class="cells" style="--bbc-cols-wide:8;--bbc-cols-narrow:4">${cells}</div></div></section>`;
}

function footerNotes(hass, pack, fresh) {
  const notes = [];
  const cells = pack.entities.cells.map((id) => st(hass, id));
  const missingCells = cells.filter((s) => numericValue(s) === null).length;
  if (missingCells > 0 && missingCells < cells.length) notes.push("Cell analysis incomplete");
  if (binaryLabel(st(hass, pack.entities.balance)) === "UNKNOWN") notes.push("Balance switch not received");
  return notes;
}

/** Compact stacked row for the Bank page: same blocks, fewer fields. */
export function renderPackRow(hass, pack, { now } = {}) {
  const e = pack.entities;
  const fresh = packFreshness(hass, pack, { now });
  const current = currentModel(hass, pack);
  const temp = maxProbe(hass, pack);
  const stale = fresh.bucket !== "current";
  const row = `
<article class="card row ${fresh.bucket === "current" ? "" : "stale"}" data-pack-id="${esc(pack.pack_id)}"><div class="rowin">
  <div class="ident">
    <h3 class="name rowname">${esc(pack.name)}</h3>${roleHtml(pack)}
    ${availabilityHtml(fresh)}
  </div>
  ${batteryHtml(hass, pack, { size: "small" })}
  <div class="tiles rowtiles">
    ${tile("Voltage", displayState(st(hass, e.voltage), { decimals: 3, unit: "V", hass }), { accent: "amber", key: "voltage" })}
    ${tile("Current", current, { accent: "blue", extra: directionHtml(current), key: "current" })}
    ${tile("Cell delta", cellDeltaModel(hass, pack), { key: "cell_delta" })}
    ${tile("Temperature", displayNumber(temp?.value ?? null, { decimals: 1, unit: temp?.unit ?? "", hass, reason: maxProbeReason(hass, pack) }), { key: "temperature" })}
    ${cellExtremeTile(hass, pack, "min")}
    ${cellExtremeTile(hass, pack, "max")}
  </div>
  ${chargeStripHtml(hass, pack)}
  <div class="badges">
    ${statusBadge("Charge", st(hass, e.charge), { stale })}
    ${statusBadge("Discharge", st(hass, e.discharge), { stale })}
    ${statusBadge("Balance", st(hass, e.balance), { stale })}
    ${alarmBadge(hass, pack, { stale })}
  </div>
</div></article>`;
  return navWrap(row, pack.route, null, true);
}

export const PACK_CSS = `
${CELLS_CSS}
.pack { container-type: inline-size; container-name: pack; display: flex; flex-direction: column; gap: 12px; }
.head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; }
.title { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.headright { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 0.85em; }
.name { color: var(--bbc-text); }
.rowname { font-size: 1.05em; }
.avail { color: var(--bbc-text-secondary); }
.avail.notcurrent .avail-label { color: var(--bbc-text); font-weight: 600; }
.top { display: grid; grid-template-columns: auto 1fr; gap: 12px; align-items: start; }
.battcol { display: flex; flex-direction: column; align-items: center; gap: 6px; }
.ah { margin: 0; font-size: 0.8em; display: grid; gap: 2px; }
.ah div { display: flex; gap: 4px; justify-content: space-between; }
.ah dt { color: var(--bbc-text-secondary); }
.ah dd { margin: 0; color: var(--bbc-text); }
.tiles { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
.tiles.temps { grid-template-columns: repeat(auto-fit, minmax(120px, 1fr)); }
@container pack (max-width: 460px) {
  .top { grid-template-columns: 1fr; justify-items: stretch; }
  .battcol { flex-direction: row; justify-content: flex-start; }
  .tiles { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
.tile {
  display: flex; flex-direction: column; gap: 2px; min-width: 0;
  background: var(--bbc-inset); border: 1px solid var(--bbc-border);
  border-radius: 8px; padding: 8px 10px; text-align: left;
  font: inherit; color: var(--bbc-text);
}
button.tile { cursor: pointer; min-height: 44px; }
.tile .lbl { font-size: 0.8em; }
.tile .val { font-size: 1.2em; overflow-wrap: break-word; }
.tile .reason { display: block; margin: 0; font-size: 0.7em; }
.dir { display: block; font-size: 0.8em; font-weight: 600; }
.badges { display: flex; flex-wrap: wrap; gap: 6px; }
section { display: flex; flex-direction: column; gap: 6px; }
h4 { color: var(--bbc-text); }
.tile .sub { display: block; font-size: 0.75em; color: var(--bbc-text-secondary); overflow-wrap: anywhere; }
.foot { display: flex; flex-wrap: wrap; gap: 4px 12px; font-size: 0.8em; }
.batt {
  position: relative; border: 2px solid var(--bbc-text-secondary); border-radius: 8px;
  overflow: hidden; display: flex; align-items: center; justify-content: center;
  background: var(--bbc-inset);
}
.batt.large { width: 64px; height: 104px; }
.batt.small { width: 52px; height: 52px; flex: none; }
.batt.missing { border-style: dashed; }
.batt .fill {
  position: absolute; left: 0; right: 0; bottom: 0;
  background: color-mix(in srgb, var(--bbc-green) 28%, transparent);
}
.batt .pct { position: relative; font-weight: 700; color: var(--bbc-text); }
/* Compact Bank row: a fixed grid so every field sits in the same place in
   every row (spec §3); it folds to more lines on narrower cards. The six
   tiles are equal columns, so they line up across rows at every width. */
.row { container-type: inline-size; container-name: row; padding: 12px 16px; min-height: 44px; }
.rowin {
  display: grid; align-items: center; gap: 10px 12px;
  grid-template-columns: 150px 52px minmax(0, 1fr) minmax(0, 330px);
}
.ident { display: flex; flex-direction: column; align-items: flex-start; gap: 2px; min-width: 0; }
.ident .avail { font-size: 0.8em; }
.rowtiles { grid-template-columns: repeat(6, minmax(0, 1fr)); }
/* Bluetooth: the charge strip sits right under the six tiles, in their column. */
.chargestrip { grid-template-columns: repeat(3, minmax(0, 1fr)); }
.row .chargestrip { grid-column: 3; grid-row: 2; }
.row .badges { justify-content: flex-end; }
@container row (max-width: 1240px) {
  .rowin { grid-template-columns: 150px 52px minmax(0, 1fr); }
  .row .badges { grid-column: 1 / -1; justify-content: flex-start; }
}
@container row (max-width: 820px) {
  .rowin { grid-template-columns: minmax(0, 1fr) 52px; }
  .rowtiles { grid-column: 1 / -1; grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .row .chargestrip { grid-column: 1 / -1; grid-row: auto; }
}
@container row (max-width: 520px) {
  .chargestrip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .chargestrip .tile:first-child { grid-column: 1 / -1; }
}
@container row (max-width: 420px) {
  .rowtiles { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
`;
