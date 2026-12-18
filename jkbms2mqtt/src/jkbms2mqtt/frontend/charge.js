// Charge strip (Bluetooth, OWNER_DECISIONS_V3 D3): the charge status a pack's
// BMS reports and its charge / float voltage request timers as
// "elapsed / set". Shown in the pack card on a pack tab and in every pack row
// on the Bank tab; a pack without a charge status entity (serial / tcp) gets
// nothing.
//
// The BMS has ONE timer, for its *current* charge status
// (charge_status_elapsed_s). It belongs to RCV only while the pack is in
// Absorption, and to RFV only while it is in Float; otherwise "—" stands in for
// it. Missing values render as "—" plus a reason (DATA-01), never as 0.
//
// Standard library of this frontend only (format.js): pack.js imports this
// module, so it must not import pack.js.

import { DASH, displayNumber, displayState, esc, missingReason, numericValue, valueHtml } from "./format.js";

const TO_SECONDS = { s: 1, min: 60, h: 3600, d: 86400, ms: 0.001 };

/**
 * A duration entity as "1h 05m", "5m 20s" or "20s", converted from its own
 * unit (Home Assistant may display a duration in another unit). Returns null
 * when not known.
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

/**
 * The BMS's charge-phase timer against the configured duration of a phase:
 * "12m 30s / 1h 00m". The elapsed part only while the pack is in `phase`.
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

/** Charge status, RCV time and RFV time of one pack; "" without a charge status entity. */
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
