// <bbc-setting-row>: one BMS setting as a row inside a native `entities`
// card (spec §6 "Instellingen in één kolom", §11, contract C5).
//
// - Two labels: readable English main label, and below it `BMS: <app-label>`
//   in the secondary theme colour, or "BMS label not verified" (SET-07/08).
// - Editable only when ALL hold: mode == active_polling or bluetooth, tier ==
//   on, pack current, control entity available with a known current value,
//   and (bluetooth) the BMS supports the setting (`support_entity`). Otherwise
//   the read-only value with a reason; the row never disappears (SET-02,
//   SET-03). `read_only: true` rows (settings the bridge never writes) show
//   their `note` as the reason.
// - 3.1: a reason that follows from mode / write tiers alone (passive
//   listening, writes off, permission unknown) is the same for the whole
//   section and is shown once by <bbc-note-row kind="writes"> at the top of
//   the settings section, not under every row; per row only the reasons that
//   differ (Not verified, Current value not received, …). The row keeps the
//   reason as its tooltip.
// - Writes go only through the existing HA control entity:
//   number.set_value / switch.turn_on / switch.turn_off (SET-04). Never MQTT.
// - Safety-tier writes need an explicit second "Confirm" click.
// - Tapping the label block opens HA's More info for the read-only entity.

import { BbcElement, fireMoreInfo } from "./base.js";
import { binaryLabel, esc, formatNumber, missingReason } from "./format.js";

export const DEFAULT_MODE_ENTITY = "sensor.jkbms2mqtt_mode";
/** Without a changed read-only value this long after a write, say so (spec §11). */
export const READBACK_TIMEOUT_MS = 30_000;
export const NO_READBACK = "No change read back from BMS";
/** Injectable timers (tests). */
export const rowTimers = {
  setTimeout: (fn, ms) => {
    const id = globalThis.setTimeout(fn, ms);
    id?.unref?.(); // Node test runs only; a browser returns a number
    return id;
  },
  clearTimeout: (id) => globalThis.clearTimeout(id),
};
export const REASONS = {
  passive: "Passive listening — read-only",
  basicOff: "Basic writes off",
  safetyOff: "Safety writes off",
  unknown: "Write permission unknown",
  packNotCurrent: "Pack not current",
  controlUnavailable: "Control unavailable",
  controlUnknown: "Current value not received",
  notVerified: "Not verified",
  readOnly: "Read-only",
  notSupported: "Not supported by this BMS",
};

/**
 * Modes in which the bridge writes settings: active polling (RS485) and
 * bluetooth (signed BLE writes, OWNER_DECISIONS_V3 D4). Passive listening
 * never writes.
 */
export const WRITE_MODES = new Set(["active_polling", "bluetooth"]);

/**
 * Why the bridge refuses this setting on this pack, from its
 * `unsupported_settings` sensor (bluetooth): attributes `keys` (setting keys)
 * and `reason` ("Not supported by this BMS", or the JK02_24S read-only
 * reason). Null when the setting is supported or nothing is known yet.
 */
export function unsupportedReason(hass, cfg) {
  const s = cfg.support_entity ? hass?.states?.[cfg.support_entity] : undefined;
  const keys = s?.attributes?.keys;
  if (!Array.isArray(keys) || !keys.includes(cfg.source_key)) return null;
  return s.attributes.reason ? String(s.attributes.reason) : REASONS.notSupported;
}

/** Reasons that depend only on mode / write tiers: shown once per section (3.1). */
export const SECTION_REASONS = new Set([REASONS.passive, REASONS.basicOff, REASONS.safetyOff, REASONS.unknown]);

/** The reason to print under a read-only row, or null when the section note already says it. */
export function rowReason(decision, cfg = {}) {
  if (decision.editable || !decision.reason) return null;
  if (cfg.section_note !== false && SECTION_REASONS.has(decision.reason)) return null;
  return decision.reason;
}

export const SECTION_NOTES = {
  passive: "Passive listening — all settings are read-only",
  unknown: "Write permission unknown — settings are read-only",
  bothOff: "Basic and safety writes off — all settings are read-only",
  basicOff: "Basic writes off — basic settings are read-only",
  safetyOff: "Safety writes off — safety thresholds are read-only",
};

/** Section-wide write note from mode + write tiers; null when every tier is writable. */
export function writesNote(hass, cfg) {
  const mode = st(hass, cfg.mode_entity ?? DEFAULT_MODE_ENTITY);
  if (missingReason(mode) !== null) return SECTION_NOTES.unknown;
  if (mode.state === "passive_listening") return SECTION_NOTES.passive;
  if (!WRITE_MODES.has(mode.state)) return SECTION_NOTES.unknown;
  const basic = binaryLabel(st(hass, cfg.basic_writes_entity));
  const safety = binaryLabel(st(hass, cfg.safety_writes_entity));
  if (basic === "UNKNOWN" || safety === "UNKNOWN") return SECTION_NOTES.unknown;
  if (basic === "OFF" && safety === "OFF") return SECTION_NOTES.bothOff;
  if (basic === "OFF") return SECTION_NOTES.basicOff;
  if (safety === "OFF") return SECTION_NOTES.safetyOff;
  return null;
}

const st = (hass, id) => (id ? hass?.states?.[id] : undefined);
const domainOf = (id) => (typeof id === "string" ? id.split(".")[0] : "");

/** Pure write-permission decision (spec §11 conditions 2–4). */
export function writeDecision(hass, cfg) {
  // A setting whose decoding is not verified on hardware is never writable,
  // whatever the mode or tier; its note is the read-only reason.
  if (cfg.verified === false) return { editable: false, reason: cfg.note ? String(cfg.note) : REASONS.notVerified };
  // A setting the bridge never writes (e.g. communication settings over BLE).
  if (cfg.read_only === true) return { editable: false, reason: cfg.note ? String(cfg.note) : REASONS.readOnly };
  // A setting the bridge refuses for this BMS: per row, whatever the tiers.
  const unsupported = unsupportedReason(hass, cfg);
  if (unsupported !== null) return { editable: false, reason: unsupported };
  const mode = st(hass, cfg.mode_entity);
  if (missingReason(mode) !== null) return { editable: false, reason: REASONS.unknown };
  if (mode.state === "passive_listening") return { editable: false, reason: REASONS.passive };
  if (!WRITE_MODES.has(mode.state)) return { editable: false, reason: REASONS.unknown };

  const tier = binaryLabel(st(hass, cfg.tier_entity));
  if (tier === "UNKNOWN") return { editable: false, reason: REASONS.unknown };
  if (tier === "OFF") {
    return { editable: false, reason: cfg.tier === "safety" ? REASONS.safetyOff : REASONS.basicOff };
  }

  const ro = st(hass, cfg.readonly_entity);
  const pack = st(hass, cfg.pack_entity);
  if (ro?.state === "unavailable" || (cfg.pack_entity && missingReason(pack) !== null)) {
    return { editable: false, reason: REASONS.packNotCurrent };
  }
  const control = st(hass, cfg.control_entity);
  if (!cfg.control_entity || missingReason(control) === "Not received" || control.state === "unavailable") {
    return { editable: false, reason: REASONS.controlUnavailable };
  }
  // Spec §11 condition 4: the data needed must be current; a control whose
  // value is `unknown` gives no basis to edit from.
  if (missingReason(control) !== null) return { editable: false, reason: REASONS.controlUnknown };
  return { editable: true, reason: null };
}

function decimalsOf(state) {
  const frac = String(state).split(".")[1] ?? "";
  return Math.min(frac.length, 3);
}

/** Read-only value text: ON/OFF/UNKNOWN for binaries, number + unit, or "Not received". */
export function readonlyText(hass, cfg) {
  const s = st(hass, cfg.readonly_entity);
  const binary = ["binary_sensor", "switch"].includes(domainOf(cfg.readonly_entity));
  const reason = missingReason(s);
  const unit = cfg.unit ?? s?.attributes?.unit_of_measurement ?? "";
  if (reason !== null) {
    const what = reason === "Unavailable" ? "Unavailable" : "Not received";
    return { text: unit && !binary ? `${what} · ${unit}` : what, missing: true };
  }
  if (binary) return { text: binaryLabel(s), missing: false };
  const n = Number(s.state);
  if (!Number.isFinite(n)) return { text: String(s.state), missing: false };
  return { text: `${formatNumber(n, decimalsOf(s.state), hass)}${unit ? ` ${unit}` : ""}`, missing: false };
}

/** Validate a number against the control entity's min/max/step. */
export function validateNumber(raw, attrs = {}) {
  const value = typeof raw === "number" ? raw : Number(String(raw).trim().replace(",", "."));
  if (String(raw).trim() === "" || !Number.isFinite(value)) return { ok: false, error: "Enter a number" };
  const min = Number(attrs.min);
  const max = Number(attrs.max);
  if (Number.isFinite(min) && value < min) return { ok: false, error: `Value must be at least ${min}` };
  if (Number.isFinite(max) && value > max) return { ok: false, error: `Value must be at most ${max}` };
  const step = Number(attrs.step);
  if (Number.isFinite(step) && step > 0) {
    const base = Number.isFinite(min) ? min : 0;
    const k = (value - base) / step;
    if (Math.abs(k - Math.round(k)) > 1e-6) return { ok: false, error: `Value must be a multiple of ${step}` };
  }
  return { ok: true, value };
}

export class BbcSettingRow extends BbcElement {
  constructor() {
    super();
    this._draft = null;
    this._pending = null; // safety write awaiting confirmation
    this._status = null; // {kind: "sent"|"readback"|"error", text, ro}
    this._focusInput = false;
    this._readbackTimer = null;
    // Delegated listeners, attached once: renders patch the existing nodes
    // (base.js morph), so per-render listeners would pile up.
    const root = this.shadowRoot;
    root.addEventListener("click", (ev) => this._onRowClick(ev));
    root.addEventListener("input", (ev) => {
      if (ev.target?.tagName === "INPUT") this._draft = ev.target.value;
    });
    root.addEventListener("focusin", (ev) => {
      if (ev.target?.tagName === "INPUT") this._focusInput = true;
    });
    root.addEventListener("focusout", (ev) => {
      if (ev.target?.tagName === "INPUT") this._focusInput = false;
    });
    root.addEventListener("keydown", (ev) => {
      if (ev.target?.tagName === "INPUT" && ev.key === "Enter") this._request("apply");
    });
  }

  static get styles() {
    return `
:host { display: block; container-type: inline-size; }
.row { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 4px 16px; min-height: 40px; padding: 4px 0; }
.labels {
  display: flex; flex-direction: column; align-items: flex-start; gap: 1px;
  flex: 1 1 14em; min-width: 0; text-align: left;
  background: none; border: 0; padding: 4px 0; margin: 0; font: inherit; color: var(--bbc-text);
  cursor: pointer; border-radius: 4px; min-height: 44px; justify-content: center;
}
.label { color: var(--bbc-text); overflow-wrap: anywhere; }
.bms { color: var(--bbc-text-secondary); font-size: 0.85em; overflow-wrap: anywhere; }
.bms.unverified { font-style: italic; }
.value { display: flex; flex-direction: column; align-items: flex-end; gap: 2px; flex: 0 1 auto; min-width: 0; text-align: right; }
.ro { color: var(--bbc-text); font-weight: 500; }
.ro.missing { color: var(--bbc-text-secondary); font-weight: 400; }
.why, .status { color: var(--bbc-text-secondary); font-size: 0.8em; }
.status.error { color: var(--bbc-red); }
.status.noreadback { color: var(--bbc-text); font-weight: 600; }
.edit { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; justify-content: flex-end; }
input {
  width: 7em; min-height: 36px; padding: 4px 6px; font: inherit; color: var(--bbc-text);
  background: var(--bbc-surface); border: 1px solid var(--bbc-border); border-radius: 6px;
}
button.act {
  min-height: 36px; min-width: 44px; padding: 4px 10px; font: inherit; cursor: pointer;
  color: var(--bbc-text); background: var(--bbc-inset); border: 1px solid var(--bbc-border); border-radius: 6px;
}
button.act.confirm { border-color: var(--bbc-error); color: var(--bbc-red); font-weight: 600; }
button.act[disabled] { cursor: default; color: var(--bbc-text-secondary); }
@container (max-width: 420px) { .value { align-items: flex-start; text-align: left; flex-basis: 100%; } .edit { justify-content: flex-start; } }`;
  }

  normalizeConfig(config) {
    if (!config.readonly_entity && !config.control_entity) {
      throw new Error("bbc-setting-row: readonly_entity or control_entity is required");
    }
    const tier = config.tier === "safety" ? "safety" : "basic";
    return {
      ...config,
      label: config.label ?? config.source_key ?? config.readonly_entity,
      tier,
      mode_entity: config.mode_entity ?? DEFAULT_MODE_ENTITY,
      tier_entity:
        config.tier_entity ??
        (tier === "safety" ? config.safety_writes_entity : config.basic_writes_entity) ??
        `binary_sensor.jkbms2mqtt_${tier}_writes`,
    };
  }

  entityIds() {
    const c = this._config;
    return [c.readonly_entity, c.control_entity, c.mode_entity, c.tier_entity, c.pack_entity, c.support_entity].filter(Boolean);
  }

  renderHtml() {
    const c = this._config;
    const hass = this._hass;
    const decision = writeDecision(hass, c);
    const ro = readonlyText(hass, c);
    const ros = st(hass, c.readonly_entity);
    // Read-back = the read-only value changed; only a sent command is no proof.
    if (this._status?.kind === "sent" && missingReason(ros) === null && ros.state !== this._status.roState) {
      this._status = { kind: "readback", text: `Read back from BMS: ${ro.text}` };
      this._clearReadbackTimer();
    }
    if (!decision.editable) this._pending = null;

    const bms = c.bms_label
      ? `<span class="bms" data-bms-label>BMS: ${esc(c.bms_label)}</span>`
      : `<span class="bms unverified" data-bms-label>BMS label not verified</span>`;
    const labels = `<button type="button" class="labels" data-action="more-info"><span class="label">${esc(c.label)}</span>${bms}</button>`;

    let value;
    if (!decision.editable) {
      const why = rowReason(decision, c);
      value = `<span class="ro${ro.missing ? " missing" : ""}" data-readonly title="${esc(decision.reason)}">${esc(ro.text)}</span>${why ? `<span class="why" data-reason>${esc(why)}</span>` : ""}`;
    } else {
      value = `${this._editorHtml(ro)}`;
    }
    const status = this._status
      ? `<span class="status${this._status.kind === "error" || this._status.kind === "noreadback" ? ` ${this._status.kind}` : ""}" data-status-msg role="status">${esc(this._status.text)}</span>`
      : "";
    return `<div class="row" data-source-key="${esc(c.source_key ?? "")}">${labels}<div class="value">${value}${status}</div></div>`;
  }

  _editorHtml(ro) {
    const c = this._config;
    const control = st(this._hass, c.control_entity);
    const cur = `<span class="ro${ro.missing ? " missing" : ""}" data-readonly>${esc(ro.text)}</span>`;
    if (this._pending) {
      return `${cur}<span class="why">Safety setting: send ${esc(this._pending.display)}?</span><span class="edit"><button type="button" class="act confirm" data-action="confirm">Confirm write</button><button type="button" class="act" data-action="cancel">Cancel</button></span>`;
    }
    if (domainOf(c.control_entity) === "switch") {
      const state = binaryLabel(control);
      return `${cur}<span class="edit" data-editor="switch"><button type="button" class="act" data-action="on"${state === "ON" ? " disabled" : ""}>Turn on</button><button type="button" class="act" data-action="off"${state === "OFF" ? " disabled" : ""}>Turn off</button></span>`;
    }
    const a = control?.attributes ?? {};
    const attr = (k) => (a[k] !== undefined && a[k] !== null ? ` ${k}="${esc(a[k])}"` : "");
    const val = this._draft ?? (missingReason(control) === null ? control.state : "");
    const unit = c.unit ?? a.unit_of_measurement ?? "";
    return `${cur}<span class="edit" data-editor="number"><input type="number" inputmode="decimal" aria-label="${esc(c.label)}" value="${esc(val)}"${attr("min")}${attr("max")}${attr("step")}>${unit ? `<span class="secondary">${esc(unit)}</span>` : ""}<button type="button" class="act" data-action="apply">Apply</button></span>`;
  }

  _onRowClick(ev) {
    const path = typeof ev.composedPath === "function" ? ev.composedPath() : [ev.target];
    const el = path.find((n) => n?.getAttribute?.("data-action"));
    if (!el || el.disabled) return;
    const action = el.getAttribute("data-action");
    if (action === "more-info") fireMoreInfo(this, this._config.readonly_entity ?? this._config.control_entity);
    else if (el.classList?.contains("act")) this._request(action);
  }

  afterRender() {
    // The input survives a render (patched in place), so focus is kept as is;
    // only a newly created input gets the focus back. Never re-focus an
    // already focused input: focus() scrolls it into view on iOS.
    const input = this.shadowRoot.querySelector("input");
    if (!input) return;
    const focused = this.shadowRoot.activeElement === input;
    // A patched input keeps a value the user typed; when it is not being
    // edited, show the rendered value (draft or the control state) like a
    // freshly created input would.
    const shown = input.getAttribute("value") ?? "";
    if (!focused && input.value !== shown) input.value = shown;
    if (this._focusInput && !focused) input.focus();
  }

  _setStatus(status) {
    this._status = status;
    this._render();
  }

  /** Turn a UI action into at most one HA service call. */
  _request(action) {
    const c = this._config;
    if (action === "cancel") {
      this._pending = null;
      this._render();
      return;
    }
    if (action === "confirm") {
      const p = this._pending;
      this._pending = null;
      if (p) this._call(p);
      else this._render();
      return;
    }
    // Re-check permissions at the moment of the click, not at render time.
    if (!writeDecision(this._hass, c).editable) {
      this._render();
      return;
    }
    let call;
    if (action === "on" || action === "off") {
      call = { domain: "switch", service: action === "on" ? "turn_on" : "turn_off", data: { entity_id: c.control_entity }, display: action.toUpperCase() };
    } else if (action === "apply") {
      const input = this.shadowRoot.querySelector("input");
      const raw = input ? input.value : this._draft;
      const control = st(this._hass, c.control_entity);
      const v = validateNumber(raw, control?.attributes);
      if (!v.ok) {
        this._setStatus({ kind: "error", text: v.error });
        return;
      }
      const unit = c.unit ?? control?.attributes?.unit_of_measurement ?? "";
      call = { domain: "number", service: "set_value", data: { entity_id: c.control_entity, value: v.value }, display: `${v.value}${unit ? ` ${unit}` : ""}` };
    } else {
      return;
    }
    if (c.tier === "safety") {
      this._pending = call;
      this._render();
      return;
    }
    this._call(call);
  }

  async _call(call) {
    const ro = st(this._hass, this._config.readonly_entity);
    this._draft = null;
    this._clearReadbackTimer();
    const sent = { kind: "sent", text: "Sent · waiting for read-back from BMS", roState: ro?.state };
    this._setStatus(sent);
    try {
      await this._hass.callService(call.domain, call.service, call.data);
    } catch (err) {
      this._setStatus({ kind: "error", text: `Write failed: ${err?.message ?? err}` });
      return;
    }
    if (this._status !== sent) return; // already read back
    this._readbackTimer = rowTimers.setTimeout(() => {
      this._readbackTimer = null;
      if (this._status === sent) this._setStatus({ kind: "noreadback", text: NO_READBACK });
    }, READBACK_TIMEOUT_MS);
  }

  _clearReadbackTimer() {
    if (this._readbackTimer !== null) {
      rowTimers.clearTimeout(this._readbackTimer);
      this._readbackTimer = null;
    }
  }
}

/**
 * <bbc-note-row>: one small note line inside the native settings `entities`
 * card (3.1), so notes never become extra cards.
 * - `kind: writes`: the section-wide write note from mode + write tiers
 *   (`mode_entity`, `basic_writes_entity`, `safety_writes_entity`); empty
 *   when every tier is writable.
 * - `kind: text`: the fixed `text`; with `when_mode` only while the mode
 *   sensor has that state (e.g. "Not received from this source" notes in
 *   passive listening).
 */
export class BbcNoteRow extends BbcElement {
  static get styles() {
    return `
:host { display: block; }
.note { color: var(--bbc-text-secondary); font-size: 0.85em; line-height: 1.4; padding: 6px 0; overflow-wrap: anywhere; }
.note b { color: var(--bbc-text); font-weight: 600; }`;
  }

  normalizeConfig(config) {
    const kind = config.kind === "writes" ? "writes" : "text";
    if (kind === "text" && typeof config.text !== "string") throw new Error("bbc-note-row: text is required");
    return { ...config, kind, mode_entity: config.mode_entity ?? DEFAULT_MODE_ENTITY };
  }

  entityIds() {
    const c = this._config;
    return [c.mode_entity, c.basic_writes_entity, c.safety_writes_entity].filter(Boolean);
  }

  noteText() {
    const c = this._config;
    if (c.kind === "writes") return writesNote(this._hass, c);
    if (c.when_mode && st(this._hass, c.mode_entity)?.state !== c.when_mode) return null;
    return c.text;
  }

  renderHtml() {
    const t = this.noteText();
    this.style.display = t ? "" : "none";
    if (!t) return "";
    const c = this._config;
    const lead = c.lead ? `<b>${esc(c.lead)}</b> ` : "";
    return `<p class="note" data-note="${esc(c.kind)}">${lead}${esc(t)}</p>`;
  }

  getCardSize() {
    return 1;
  }
}
