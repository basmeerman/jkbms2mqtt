// State → display text. Pure helpers, no DOM.
//
// Rule (spec §8, DATA-01, UI-02): unknown, unavailable or missing values are
// never rendered as 0, OFF or "healthy". They render as an em dash plus an
// explicit state text.

export const DASH = "—";

/** Injectable clock (tests replace `clock.now`). Milliseconds since epoch. */
export const clock = { now: () => Date.now() };

const MISSING_STATES = new Set(["unknown", "unavailable", "none", ""]);

/** Why a state object carries no usable value, or null when it has one. */
export function missingReason(stateObj) {
  if (!stateObj) return "Not received";
  const s = stateObj.state;
  if (s === undefined || s === null) return "Not received";
  if (s === "unavailable") return "Unavailable";
  if (MISSING_STATES.has(String(s).toLowerCase())) return "Unknown";
  return null;
}

export function isMissing(stateObj) {
  return missingReason(stateObj) !== null;
}

/** Numeric value of a state object, or null (never 0 for a missing value). */
export function numericValue(stateObj) {
  if (isMissing(stateObj)) return null;
  const n = Number(stateObj.state);
  return Number.isFinite(n) ? n : null;
}

/** Numeric value converted to millivolts based on the entity's own unit. */
export function milliVolts(stateObj) {
  const n = numericValue(stateObj);
  if (n === null) return null;
  const unit = stateObj.attributes?.unit_of_measurement;
  return unit === "mV" ? n : n * 1000;
}

/** Numeric value converted to volts based on the entity's own unit. */
export function volts(stateObj) {
  const n = numericValue(stateObj);
  if (n === null) return null;
  const unit = stateObj.attributes?.unit_of_measurement;
  return unit === "mV" ? n / 1000 : n;
}

/** BCP-47 locale + grouping derived from the HA profile settings. */
export function numberLocale(hass) {
  const loc = hass?.locale ?? {};
  const language = loc.language || hass?.language || "en";
  switch (loc.number_format) {
    case "comma_decimal":
      return { locale: "en-US", grouping: true };
    case "decimal_comma":
      return { locale: "de-DE", grouping: true };
    case "space_comma":
      return { locale: "fr-FR", grouping: true };
    case "none":
      return { locale: language, grouping: false };
    case "system":
      return { locale: undefined, grouping: true };
    default:
      return { locale: language, grouping: true };
  }
}

const formatterCache = new Map();

/** Locale-aware fixed-decimal number. `value` must be a finite number. */
export function formatNumber(value, decimals, hass) {
  const { locale, grouping } = numberLocale(hass);
  const key = `${locale}|${grouping}|${decimals}`;
  let f = formatterCache.get(key);
  if (!f) {
    try {
      f = new Intl.NumberFormat(locale, {
        minimumFractionDigits: decimals,
        maximumFractionDigits: decimals,
        useGrouping: grouping,
      });
    } catch {
      f = new Intl.NumberFormat("en", {
        minimumFractionDigits: decimals,
        maximumFractionDigits: decimals,
        useGrouping: grouping,
      });
    }
    formatterCache.set(key, f);
  }
  return f.format(value);
}

/**
 * Display model for a numeric value.
 * @returns {{text: string, unit: string, missing: boolean, reason: string|null, value: number|null}}
 */
export function displayNumber(value, { decimals = 1, unit = "", hass, reason = "Unknown" } = {}) {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return { text: DASH, unit, missing: true, reason, value: null };
  }
  return { text: formatNumber(value, decimals, hass), unit, missing: false, reason: null, value };
}

/** Display model for a numeric entity state. */
export function displayState(stateObj, { decimals = 1, unit, hass } = {}) {
  const u = unit ?? stateObj?.attributes?.unit_of_measurement ?? "";
  const reason = missingReason(stateObj);
  if (reason) return { text: DASH, unit: u, missing: true, reason, value: null };
  const n = Number(stateObj.state);
  if (!Number.isFinite(n)) {
    // Non-numeric but present (e.g. an enum or text sensor): show as is.
    return { text: String(stateObj.state), unit: "", missing: false, reason: null, value: null };
  }
  return displayNumber(n, { decimals, unit: u, hass });
}

/** ON / OFF / UNKNOWN for a binary entity. Missing is never OFF (UI-02). */
export function binaryLabel(stateObj) {
  if (isMissing(stateObj)) return "UNKNOWN";
  const s = String(stateObj.state).toLowerCase();
  if (s === "on") return "ON";
  if (s === "off") return "OFF";
  return "UNKNOWN";
}

/** Charging / Discharging / Idle for a current in A; null if unknown. */
export function direction(currentA, idleThresholdA = 0.5) {
  if (currentA === null || currentA === undefined || !Number.isFinite(currentA)) return null;
  if (currentA > idleThresholdA) return "Charging";
  if (currentA < -idleThresholdA) return "Discharging";
  return "Idle";
}

/** Parse a timestamp state (ISO) to ms, or null. */
export function parseTimestamp(value) {
  if (value === null || value === undefined) return null;
  if (MISSING_STATES.has(String(value).toLowerCase())) return null;
  const t = Date.parse(value);
  return Number.isFinite(t) ? t : null;
}

/** "2s ago", "5m ago", "3h ago", "2d ago". Future/zero → "just now". */
export function ageLabel(ms) {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return DASH;
  const s = Math.floor(ms / 1000);
  if (s <= 0) return "just now";
  if (s < 60) return `${s}s ago`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h}h ago`;
  return `${Math.floor(h / 24)}d ago`;
}

/**
 * Freshness bucket of a pack (CONTRACTS C1 Freshness). Availability from the
 * source wins: an unavailable pack is never "current", whatever its age.
 */
export function freshnessBucket({ ageMs, staleMs, notSeenMs, unavailable, never }) {
  if (never) return "never";
  if (ageMs !== null && ageMs > notSeenMs) return "not_seen";
  if (unavailable) return "offline";
  if (ageMs === null) return "unknown_age";
  if (ageMs > staleMs) return "stale";
  return "current";
}

export const FRESHNESS_LABEL = {
  current: "Reporting",
  stale: "Stale",
  offline: "No recent bus data",
  not_seen: "Not seen for a long time",
  unknown_age: "Data age unknown",
  never: "No data received",
};

/** Seconds → "3d 4h", "5h 12m", "42m", "17s". */
export function durationLabel(seconds) {
  if (seconds === null || !Number.isFinite(seconds) || seconds < 0) return DASH;
  const s = Math.floor(seconds);
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d > 0) return `${d}d ${h}h`;
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m`;
  return `${s}s`;
}

/** HTML-escape any text that ends up in a template. */
export function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

/** Markup for a display model: value + unit, or dash + reason. */
export function valueHtml(model, { cls = "" } = {}) {
  if (model.missing) {
    return `<span class="v missing ${cls}">${DASH}</span><span class="reason">${esc(model.reason)}</span>`;
  }
  const unit = model.unit ? `<span class="u"> ${esc(model.unit)}</span>` : "";
  return `<span class="v ${cls}">${esc(model.text)}</span>${unit}`;
}
