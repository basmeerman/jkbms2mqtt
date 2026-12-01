// Capacity history period (spec §5 "Historische capaciteitsontwikkeling",
// CAP-11): one shared selection 30 days / 90 days / 1 year / Lifetime,
// default Lifetime. Every capacity card on the page follows it through a tiny
// event bus on `window` (CustomEvent `bbc-capacity-period`); the choice is
// remembered per browser in localStorage (guarded: storage may be blocked).
// The period filters trend points and the period usage, never the headline
// estimate. Also: calendar-day helpers in the HA time zone (spec §5: longer
// usage windows use complete local calendar days with explicit dates).

import { BbcElement } from "./base.js";
import { esc } from "./format.js";

export const PERIODS = [
  { key: "30d", label: "30 days", days: 30 },
  { key: "90d", label: "90 days", days: 90 },
  { key: "1y", label: "1 year", days: 365 },
  { key: "lifetime", label: "Lifetime", days: null },
];
export const DEFAULT_PERIOD = "lifetime";
export const PERIOD_EVENT = "bbc-capacity-period";
export const STORAGE_KEY = "bbc-capacity-period";
export const DAY_MS = 86_400_000;

const BY_KEY = new Map(PERIODS.map((p) => [p.key, p]));

export function isPeriod(key) {
  return typeof key === "string" && BY_KEY.has(key);
}

export function periodInfo(key) {
  return BY_KEY.get(isPeriod(key) ? key : DEFAULT_PERIOD);
}

// The page's selection lives in memory: read once from localStorage, then
// changed only through `setPeriod` or a `storage` event, so every card on the
// page always agrees (another tab writing storage can never make cards drift
// apart). The bus keeps two copies of the module (upgrade with two resource
// URLs) in step.
let memory = null;
const win = globalThis.window;
win?.addEventListener?.(PERIOD_EVENT, (ev) => {
  if (isPeriod(ev?.detail?.period)) memory = ev.detail.period;
});
// Another tab changed the choice: switch every card on this page together.
win?.addEventListener?.("storage", (ev) => {
  if (ev?.key !== STORAGE_KEY || !isPeriod(ev.newValue) || ev.newValue === getPeriod()) return;
  memory = ev.newValue;
  win.dispatchEvent(new CustomEvent(PERIOD_EVENT, { detail: { period: ev.newValue } }));
});

function readStorage() {
  try {
    return globalThis.localStorage?.getItem(STORAGE_KEY) ?? null;
  } catch {
    return null;
  }
}

/** Current period key: the page's selection (initialised once from storage), else Lifetime. */
export function getPeriod() {
  if (memory === null) {
    const stored = readStorage();
    memory = isPeriod(stored) ? stored : DEFAULT_PERIOD;
  }
  return memory;
}

/** Select a period for every capacity card on the page. */
export function setPeriod(key, w = globalThis.window) {
  if (!isPeriod(key)) return false;
  memory = key;
  try {
    globalThis.localStorage?.setItem(STORAGE_KEY, key);
  } catch {
    // Private mode / blocked storage: the in-memory choice still applies.
  }
  w?.dispatchEvent(new CustomEvent(PERIOD_EVENT, { detail: { period: key } }));
  return true;
}

/** Subscribe to period changes; returns the unsubscribe function. */
export function onPeriodChange(handler, w = globalThis.window) {
  const listener = (ev) => {
    if (isPeriod(ev?.detail?.period)) handler(ev.detail.period);
  };
  w?.addEventListener(PERIOD_EVENT, listener);
  return () => w?.removeEventListener(PERIOD_EVENT, listener);
}

/** Test hook: forget the in-memory choice. */
export function resetPeriodMemory() {
  memory = null;
}

// ---- Calendar days in the HA time zone -----------------------------------

const partsCache = new Map();

function partsFormatter(tz) {
  const key = tz ?? "";
  let f = partsCache.get(key);
  if (!f) {
    try {
      f = new Intl.DateTimeFormat("en-US", {
        timeZone: tz,
        hourCycle: "h23",
        year: "numeric",
        month: "numeric",
        day: "numeric",
        hour: "numeric",
        minute: "numeric",
        second: "numeric",
      });
    } catch {
      f = partsFormatter("UTC"); // unknown zone name → UTC, never a crash
    }
    partsCache.set(key, f);
  }
  return f;
}

/** Wall-clock fields of `ms` in time zone `tz`. */
export function zonedParts(ms, tz) {
  const out = {};
  for (const p of partsFormatter(tz).formatToParts(new Date(ms))) {
    if (p.type !== "literal") out[p.type] = Number(p.value);
  }
  return out;
}

function offsetMs(ms, tz) {
  const p = zonedParts(ms, tz);
  const asUtc = Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second);
  return asUtc - Math.floor(ms / 1000) * 1000;
}

/** UTC ms of local midnight for the wall-clock date y-m-d (month 1-based, may overflow). */
export function zonedMidnight(year, month, day, tz) {
  const guess = Date.UTC(year, month - 1, day);
  const first = guess - offsetMs(guess, tz);
  return guess - offsetMs(first, tz); // second pass settles DST edges
}

/** Local midnight of the day containing `ms`, shifted by `addDays` calendar days. */
export function zonedDayStart(ms, tz, addDays = 0) {
  const p = zonedParts(ms, tz);
  return zonedMidnight(p.year, p.month, p.day + addDays, tz);
}

/**
 * Usage window for a period: complete local calendar days ending at the start
 * of today (today is not complete yet). Lifetime has no day window.
 */
export function usageWindow(key, now, tz) {
  const info = periodInfo(key);
  if (info.days === null) return { key: info.key, lifetime: true };
  const end = zonedDayStart(now, tz);
  const start = zonedDayStart(now, tz, -info.days);
  return { key: info.key, lifetime: false, start, end, period: "day", days: info.days };
}

/** Earliest point time a period keeps (null = keep everything). */
export function periodStart(key, now) {
  const info = periodInfo(key);
  return info.days === null ? null : now - info.days * DAY_MS;
}

// ---- Selector markup + standalone element --------------------------------

export function periodSelectorHtml(selected, { label = "Capacity history period" } = {}) {
  const buttons = PERIODS.map(
    (p) =>
      `<button type="button" class="pbtn${p.key === selected ? " active" : ""}" data-period="${p.key}" aria-pressed="${p.key === selected}">${esc(p.label)}</button>`,
  ).join("");
  return `<div class="period" role="group" aria-label="${esc(label)}">${buttons}</div>`;
}

/** Click delegation for `[data-period]` buttons inside a shadow root. */
export function onPeriodClick(ev) {
  const path = typeof ev.composedPath === "function" ? ev.composedPath() : [ev.target];
  const btn = path.find((n) => n?.getAttribute?.("data-period"));
  if (btn) setPeriod(btn.getAttribute("data-period"));
}

export const PERIOD_CSS = `
.period { display: flex; flex-wrap: wrap; gap: 6px; }
.pbtn {
  font: inherit; font-size: 0.9em; color: var(--bbc-text); background: var(--bbc-inset);
  border: 1px solid var(--bbc-border); border-radius: 8px; padding: 6px 12px;
  min-height: 44px; min-width: 44px; cursor: pointer;
}
.pbtn.active { border-color: var(--bbc-selection); font-weight: 600; box-shadow: inset 0 0 0 1px var(--bbc-selection); }
`;

/**
 * Mixin for elements that follow the shared period: subscribes while
 * connected and re-renders on change.
 */
export class PeriodFollower extends BbcElement {
  constructor() {
    super();
    this._unsubPeriod = null;
    this.shadowRoot.addEventListener("click", onPeriodClick);
  }

  get period() {
    return getPeriod();
  }

  connectedCallback() {
    super.connectedCallback();
    if (!this._unsubPeriod) this._unsubPeriod = onPeriodChange((key) => this.periodChanged(key));
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    if (this._unsubPeriod) {
      this._unsubPeriod();
      this._unsubPeriod = null;
    }
  }

  /** Override hook; default re-renders. */
  periodChanged() {
    if (this._config && this._hass) this._render();
  }
}

/** <bbc-capacity-period>: the shared selector as its own card. */
export class BbcCapacityPeriod extends PeriodFollower {
  static get styles() {
    return `${PERIOD_CSS}
.pcard { display: flex; flex-direction: column; gap: 8px; }
.pcard h3 { font-size: 1.05em; }
.note { font-size: 0.85em; }`;
  }

  renderHtml() {
    const title = this._config.title ?? "Capacity history";
    return `<section class="card pcard"><h3>${esc(title)}</h3>${periodSelectorHtml(this.period)}<p class="note secondary">Applies to every capacity trend and period usage on this page. The current estimate does not change with the period.</p></section>`;
  }

  getCardSize() {
    return 2;
  }

  getGridOptions() {
    return { columns: "full" };
  }
}
