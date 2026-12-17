// <bbc-history-card>: the pack detail history section (spec §6 "Historie met
// Victron als functionele referentie", HIST-01/HIST-02).
//
// One small selector `6 hours / 24 hours / 7 days` (default 24 hours) drives
// every graph of the section, so Current and Voltage always share the same
// window. The graphs themselves are Home Assistant's native `history-graph`
// cards, created through the documented card helpers
// (`window.loadCardHelpers()` → `createCardElement(config)`); the native cards
// fetch and draw the history, this element only passes `hass` through.
//
// Config: {type: custom:bbc-history-card, title, groups: [{title, entities: […]}]},
// optional `layout: column` (one graph per row, time axes aligned: the O12
// charge timeline) and `note` (a provenance line under the selector).
// A group with more than 8 entities (HA's documented history-graph limit) is
// split into numbered parts, never passed on oversized.
//
// Fallback (documented limitation): when `window.loadCardHelpers` is missing
// or fails, the selector is hidden and the window is fixed at 24 hours. The
// card then shows a note and, per group, a link to HA's History page for the
// same entities (the documented `/history?entity_id=…` route), so the data
// stays reachable without private frontend internals.

import { BbcElement } from "./base.js";
import { esc } from "./format.js";
import { PERIOD_CSS } from "./period.js";

export const HISTORY_WINDOWS = [
  { hours: 6, label: "6 hours" },
  { hours: 24, label: "24 hours" },
  { hours: 168, label: "7 days" },
];
export const DEFAULT_HOURS = 24;
export const MAX_ENTITIES = 8;
export const AGGREGATION_NOTE = "Older data may come from hourly aggregated statistics.";
export const FALLBACK_NOTE =
  "Home Assistant card helpers are not available, so the window is fixed at 24 hours. Open History to view these entities.";

function entityId(e) {
  return typeof e === "string" ? e : e?.entity;
}

/** Validate groups and split any group above the entity limit. */
export function normalizeGroups(groups) {
  if (!Array.isArray(groups) || !groups.length) throw new Error("bbc-history-card: groups required");
  const out = [];
  for (const g of groups) {
    const title = String(g?.title ?? "");
    const entities = (Array.isArray(g?.entities) ? g.entities : []).filter((e) => typeof entityId(e) === "string" && entityId(e));
    if (!entities.length) continue;
    const parts = Math.ceil(entities.length / MAX_ENTITIES);
    for (let i = 0; i < parts; i += 1) {
      out.push({
        title: parts > 1 ? `${title} (part ${i + 1} of ${parts})` : title,
        entities: entities.slice(i * MAX_ENTITIES, (i + 1) * MAX_ENTITIES),
      });
    }
  }
  if (!out.length) throw new Error("bbc-history-card: no entities");
  return out;
}

/** Native history-graph configs for a window; every graph gets the same hours. */
export function historyGraphConfigs(groups, hours) {
  return groups.map((g) => ({ type: "history-graph", title: g.title, hours_to_show: hours, entities: g.entities }));
}

export class BbcHistoryCard extends BbcElement {
  constructor() {
    super();
    this._hours = DEFAULT_HOURS;
    this._cards = [];
    this._cardsHours = null;
    this._helpers = null;
    this._fallback = false;
    this._build = null;
    this.shadowRoot.addEventListener("click", (ev) => {
      const path = typeof ev.composedPath === "function" ? ev.composedPath() : [ev.target];
      const btn = path.find((n) => n?.getAttribute?.("data-hours"));
      if (btn) this.selectHours(Number(btn.getAttribute("data-hours")));
    });
  }

  static get styles() {
    return `${PERIOD_CSS}
.hist { display: flex; flex-direction: column; gap: 10px; }
.graphs { display: grid; gap: 8px; grid-template-columns: repeat(auto-fit, minmax(min(100%, 340px), 1fr)); }
.graphs > * { min-width: 0; }
/* One column (charge timeline): every graph spans the full width, so the time
   axes of all graphs line up vertically. */
.graphs.one { grid-template-columns: minmax(0, 1fr); }
.note { font-size: 0.85em; }
.links { display: flex; flex-wrap: wrap; gap: 8px; }
.links a { color: var(--bbc-selection); min-height: 44px; display: inline-flex; align-items: center; }`;
  }

  normalizeConfig(config) {
    return { ...config, groups: normalizeGroups(config.groups) };
  }

  get hours() {
    return this._fallback ? DEFAULT_HOURS : this._hours;
  }

  get hass() {
    return super.hass;
  }

  set hass(hass) {
    super.hass = hass;
    for (const card of this._cards) card.hass = hass;
  }

  setConfig(config) {
    this._cards = [];
    this._cardsHours = null;
    super.setConfig(config);
  }

  selectHours(hours) {
    if (!HISTORY_WINDOWS.some((w) => w.hours === hours) || hours === this._hours || this._fallback) return;
    this._hours = hours;
    this._render();
  }

  renderHtml() {
    const title = this._config.title ?? "Current and voltage history";
    const selector = this._fallback
      ? ""
      : `<div class="period" role="group" aria-label="History window">${HISTORY_WINDOWS.map(
          (w) => `<button type="button" class="pbtn${w.hours === this._hours ? " active" : ""}" data-hours="${w.hours}" aria-pressed="${w.hours === this._hours}">${esc(w.label)}</button>`,
        ).join("")}</div>`;
    const fallback = this._fallback
      ? `<p class="note secondary" data-fallback="1">${esc(FALLBACK_NOTE)}</p><div class="links">${this._config.groups
          .map((g) => `<a href="/history?entity_id=${esc(g.entities.map(entityId).join(","))}">${esc(g.title || "History")}</a>`)
          .join("")}</div>`
      : "";
    const graphs = this._config.layout === "column" ? "graphs one" : "graphs";
    const note = this._config.note ? `<p class="note secondary" data-note>${esc(this._config.note)}</p>` : "";
    return `<section class="card hist"><h3 class="sect-h">${esc(title)}</h3>${selector}${note}${fallback}<div class="${graphs}" data-bbc-keep></div><p class="note secondary">${esc(AGGREGATION_NOTE)}</p></section>`;
  }

  afterRender() {
    const container = this.shadowRoot.querySelector(".graphs");
    if (this._fallback) {
      if (container.firstChild) container.replaceChildren();
      return;
    }
    if (this._cardsHours === this.hours && this._cards.length) {
      // `.graphs` is kept across renders (data-bbc-keep): the native graphs
      // stay attached, so a render never makes them reconnect, re-fetch
      // history and collapse to a loading height (iOS scroll jump, 3.2.1).
      const attached = container.childNodes.length === this._cards.length && this._cards.every((c, i) => container.childNodes[i] === c);
      if (!attached) container.replaceChildren(...this._cards);
      return;
    }
    this._build = this._buildCards(this.hours);
  }

  _loadHelpers() {
    if (!this._helpers) {
      const load = globalThis.window?.loadCardHelpers;
      this._helpers = typeof load === "function" ? Promise.resolve().then(() => load()) : Promise.reject(new Error("no card helpers"));
    }
    return this._helpers;
  }

  async _buildCards(hours) {
    let helpers;
    try {
      helpers = await this._loadHelpers();
      if (typeof helpers?.createCardElement !== "function") throw new Error("no createCardElement");
    } catch {
      this._fallback = true;
      this._cards = [];
      this._render();
      return;
    }
    if (hours !== this.hours) return; // a newer selection is already building
    const cards = [];
    for (const cfg of historyGraphConfigs(this._config.groups, hours)) {
      const card = await helpers.createCardElement(cfg);
      card.hass = this._hass;
      cards.push(card);
    }
    if (hours !== this.hours) return;
    this._cards = cards;
    this._cardsHours = hours;
    const container = this.shadowRoot.querySelector(".graphs");
    container.replaceChildren(...cards);
  }

  /** Resolves when the graphs for the current window are attached (tests). */
  async settled() {
    while (this._build) {
      const b = this._build;
      await b;
      if (b === this._build) break;
    }
  }

  getCardSize() {
    return 4 + 3 * Math.ceil((this._config?.groups?.length ?? 0) / 2);
  }

  getGridOptions() {
    return { columns: "full" };
  }
}
