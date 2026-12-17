// <bbc-charge-card>: the OWNER_DECISIONS_V3 D3 priority fields of one pack,
// shown on its tab right under the pack card when the bridge runs on
// Bluetooth. Three kinds of data, never mixed:
//
// - Actual state, as the BMS reports it now: charge status (Bulk /
//   Absorption / Float), the balancer status with the balancing current and
//   the Balance switch;
// - Time in charge status: the BMS's *measured* timer of the current charge
//   status — never a configured duration;
// - Setpoints: configured values (RCV, RFV, SoC 100 %, RCV time, RFV time)
//   as read back from the BMS, each with the age of the frame it was read
//   from. Changing them is done in "BMS settings and details" below.
//
// Missing values render as "—" plus a reason (DATA-01), never as 0. The ages
// keep ticking through the shared ticker in base.js (`data-ts`), and renders
// patch the DOM in place (no scroll jumps).

import { BbcElement } from "./base.js";
import { DASH, ageLabel, clock, displayNumber, displayState, esc, missingReason, numericValue, parseTimestamp, valueHtml } from "./format.js";
import { modeEntity, normalizePack, packFreshness, statusBadge } from "./pack.js";

/** Decimals of a setpoint by its unit (V: mV resolution, h: 0.1 h steps). */
const SETPOINT_DECIMALS = { V: 3, mV: 0, h: 1, min: 0, s: 0, "%": 0 };
const TO_SECONDS = { s: 1, min: 60, h: 3600, d: 86400, ms: 0.001 };

export const KIND_NOTES = {
  actual: "Reported by the BMS now",
  setpoints: "Configured; read back from the BMS",
};
export const ELAPSED_NOTE = "Measured by the BMS";

/**
 * The measured time in charge status as "1h 05m", "5m 20s" or "20s". The
 * entity is a duration; Home Assistant may display it in another unit, so the
 * state is converted from its own unit. Returns null when not known.
 */
export function elapsedText(stateObj) {
  const n = numericValue(stateObj);
  if (n === null || n < 0) return null;
  const factor = TO_SECONDS[stateObj?.attributes?.unit_of_measurement ?? "s"] ?? 1;
  const s = Math.floor(n * factor);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  if (h > 0) return `${h}h ${String(m).padStart(2, "0")}m`;
  if (m > 0) return `${m}m ${String(sec).padStart(2, "0")}s`;
  return `${sec}s`;
}

/** Display model of the elapsed timer. */
export function elapsedModel(stateObj) {
  const text = elapsedText(stateObj);
  if (text === null) return displayNumber(null, { reason: missingReason(stateObj) ?? "Unknown" });
  return { text, unit: "", missing: false, reason: null, value: numericValue(stateObj) };
}

const st = (hass, id) => (id ? hass?.states?.[id] : undefined);

function tile(label, model, { key, entity, accent = "", sub = "" }) {
  const inner = valueHtml(model, { cls: model.missing ? "" : accent });
  const subHtml = sub ? `<span class="sub">${esc(sub)}</span>` : "";
  const body = `<span class="lbl">${esc(label)}</span><span class="val">${inner}</span>${subHtml}`;
  if (entity) return `<button type="button" class="tile" data-key="${esc(key)}" data-more-info="${esc(entity)}">${body}</button>`;
  return `<div class="tile" data-key="${esc(key)}">${body}</div>`;
}

/** "read 12s ago" for a setpoint, from the read-time sensor of its frame. */
function readAgeHtml(hass, id, now) {
  const ts = parseTimestamp(st(hass, id)?.state);
  if (ts === null) return `<span class="read" data-read>Not read yet</span>`;
  return `<span class="read" data-read>read <span class="age" data-ts="${ts}">${esc(ageLabel(now - ts))}</span></span>`;
}

function setpointRow(hass, sp, now) {
  const s = st(hass, sp.entity);
  const unit = sp.unit ?? s?.attributes?.unit_of_measurement ?? "";
  const model = displayState(s, { decimals: SETPOINT_DECIMALS[unit] ?? 1, unit, hass });
  const bms = sp.bms_label
    ? `<span class="bms" data-bms-label>BMS: ${esc(sp.bms_label)}</span>`
    : `<span class="bms unverified" data-bms-label>BMS label not verified</span>`;
  const label = `<button type="button" class="splabel" data-more-info="${esc(sp.entity)}"><span class="label">${esc(sp.label)}</span>${bms}</button>`;
  const value = `<div class="spval"><span class="value">${valueHtml(model)}</span>${readAgeHtml(hass, sp.read_entity, now)}</div>`;
  return `<div class="sp" data-setpoint="${esc(sp.key)}">${label}${value}</div>`;
}

export function renderCharge(hass, config, { now = clock.now() } = {}) {
  const pack = config.pack;
  const e = pack.entities;
  const fresh = packFreshness(hass, pack, { now });
  const stale = fresh.bucket !== "current";
  const tiles = [
    tile("Charge status", displayState(st(hass, e.charge_status), { hass }), { key: "charge_status", entity: e.charge_status }),
    tile("Time in charge status", elapsedModel(st(hass, e.charge_elapsed)), { key: "charge_elapsed", entity: e.charge_elapsed, sub: ELAPSED_NOTE }),
    tile("Balancer status", displayState(st(hass, e.balancer_status), { hass }), { key: "balancer_status", entity: e.balancer_status }),
    tile("Balancing current", displayState(st(hass, e.balance_current), { decimals: 2, unit: "A", hass }), { key: "balance_current", entity: e.balance_current, accent: "purple" }),
  ].join("");
  const setpoints = (config.setpoints ?? []).map((sp) => setpointRow(hass, sp, now)).join("");
  const title = config.title ?? "Charging";
  return `<section class="card charge${stale ? " stale" : ""}" data-pack-id="${esc(pack.pack_id)}">
  <h3 class="sect-h">${esc(title)}</h3>
  <div class="kind" data-kind="actual">
    <h4 class="sub-h">Actual state <span class="kindnote">${esc(KIND_NOTES.actual)}</span></h4>
    <div class="tiles ctiles">${tiles}</div>
    <div class="badges">${statusBadge("Balance", st(hass, e.balance), { stale })}</div>
  </div>
  <div class="kind" data-kind="setpoints">
    <h4 class="sub-h">Setpoints <span class="kindnote">${esc(KIND_NOTES.setpoints)}</span></h4>
    <div class="sps">${setpoints || `<p class="secondary">${DASH}</p>`}</div>
  </div>
</section>`;
}

export class BbcChargeCard extends BbcElement {
  static get styles() {
    return `
.charge { container-type: inline-size; display: flex; flex-direction: column; gap: 14px; }
.kind { display: flex; flex-direction: column; gap: 8px; }
.kindnote { display: block; font-size: 0.8em; font-weight: 400; color: var(--bbc-text-secondary); }
.tiles { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; }
@container (max-width: 640px) { .tiles { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
.tile {
  display: flex; flex-direction: column; gap: 2px; min-width: 0; min-height: 44px;
  background: var(--bbc-inset); border: 1px solid var(--bbc-border);
  border-radius: 8px; padding: 8px 10px; text-align: left; font: inherit; color: var(--bbc-text);
}
button.tile { cursor: pointer; }
.tile .lbl { font-size: 0.8em; }
.tile .val { font-size: 1.2em; overflow-wrap: anywhere; }
.tile .reason { display: block; margin: 0; font-size: 0.7em; }
.tile .sub { font-size: 0.75em; color: var(--bbc-text-secondary); }
.badges { display: flex; flex-wrap: wrap; gap: 6px; }
.sps { display: flex; flex-direction: column; }
.sp {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 2px 16px; padding: 6px 0; border-top: 1px solid var(--bbc-border);
}
.sp:first-child { border-top: 0; }
.splabel {
  display: flex; flex-direction: column; align-items: flex-start; gap: 1px; flex: 1 1 14em; min-width: 0;
  background: none; border: 0; padding: 4px 0; margin: 0; font: inherit; color: var(--bbc-text);
  text-align: left; cursor: pointer; min-height: 44px; justify-content: center;
}
.label { color: var(--bbc-text); overflow-wrap: anywhere; }
.bms { color: var(--bbc-text-secondary); font-size: 0.85em; overflow-wrap: anywhere; }
.bms.unverified { font-style: italic; }
.spval { display: flex; flex-direction: column; align-items: flex-end; gap: 2px; text-align: right; }
.read { font-size: 0.8em; color: var(--bbc-text-secondary); }
@container (max-width: 420px) { .spval { align-items: flex-start; text-align: left; flex-basis: 100%; } }`;
  }

  normalizeConfig(config) {
    if (!config.pack) throw new Error("bbc-charge-card: pack is required");
    const setpoints = Array.isArray(config.setpoints) ? config.setpoints.filter((s) => s && typeof s.entity === "string") : [];
    return { ...config, pack: normalizePack(config.pack), setpoints };
  }

  entityIds() {
    const c = this._config;
    const e = c.pack.entities;
    // Unique: several setpoints share one read-time sensor (base.js compares counts).
    const ids = [
      e.charge_status, e.charge_elapsed, e.balancer_status, e.balance_current, e.balance,
      e.soc, e.voltage, e.current, e.last_seen, modeEntity(c.pack),
      ...c.setpoints.flatMap((s) => [s.entity, s.read_entity]),
    ].filter((id) => typeof id === "string" && id);
    return [...new Set(ids)];
  }

  renderHtml() {
    return renderCharge(this._hass, this._config);
  }

  getCardSize() {
    return 6;
  }

  getGridOptions() {
    return { columns: "full" };
  }
}
