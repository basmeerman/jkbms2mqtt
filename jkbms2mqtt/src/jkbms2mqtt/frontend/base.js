// Shared base for all bbc-* custom elements: shadow DOM, theme mode,
// re-render only on relevant change, and a 1 s ticker for age labels.

import { ageLabel, clock, freshnessBucket } from "./format.js";
import { onNavClick } from "./nav.js";
import { BASE_CSS, applyMode } from "./tokens.js";

const TICK_MS = 1000;

export class BbcElement extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = null;
    this._hass = null;
    this._seen = new Map(); // entity id → state object last rendered
    this._localeKey = "";
    this._timer = null;
    /** Number of full renders, exposed for tests (re-render discipline). */
    this.renderCount = 0;
    this.shadowRoot.addEventListener("click", onNavClick);
    this.shadowRoot.addEventListener("click", (ev) => this._onMoreInfoClick(ev));
  }

  /** Extra CSS of the concrete element. */
  static get styles() {
    return "";
  }

  /** Override: validate and normalise the config. Throw on invalid config. */
  normalizeConfig(config) {
    return config;
  }

  /** Override: every entity id whose state affects the rendering. */
  entityIds() {
    return [];
  }

  /** Override: markup for the current config + hass. */
  renderHtml() {
    return "";
  }

  setConfig(config) {
    if (!config || typeof config !== "object") throw new Error("Invalid configuration");
    this._config = this.normalizeConfig(config);
    this._seen = new Map();
    if (this._hass) this._render();
  }

  get hass() {
    return this._hass;
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._config) return;
    const modeChanged = applyMode(this, hass);
    const loc = hass?.locale ?? {};
    const localeKey = `${loc.language ?? hass?.language ?? ""}|${loc.number_format ?? ""}`;
    const localeChanged = localeKey !== this._localeKey;
    this._localeKey = localeKey;
    if (modeChanged || localeChanged || this._entitiesChanged(hass) || this.renderCount === 0) {
      this._render();
    }
  }

  _entitiesChanged(hass) {
    const ids = this.entityIds();
    let changed = ids.length !== this._seen.size;
    const next = new Map();
    for (const id of ids) {
      const s = hass?.states?.[id];
      next.set(id, s);
      if (!changed && this._seen.get(id) !== s) changed = true;
    }
    if (changed) this._seen = next;
    return changed;
  }

  _render() {
    if (!this._config) return;
    applyMode(this, this._hass);
    for (const id of this.entityIds()) this._seen.set(id, this._hass?.states?.[id]);
    this.shadowRoot.innerHTML = `<style>${BASE_CSS}${this.constructor.styles}</style>${this.renderHtml()}`;
    this.renderCount += 1;
    this.afterRender();
  }

  /** Tiles marked `data-more-info` open HA's native More info dialog. */
  _onMoreInfoClick(ev) {
    const path = typeof ev.composedPath === "function" ? ev.composedPath() : [ev.target];
    const el = path.find((n) => n?.getAttribute?.("data-more-info"));
    if (!el) return;
    fireMoreInfo(this, el.getAttribute("data-more-info"));
  }

  /** Override hook: attach listeners after a render. */
  afterRender() {}

  connectedCallback() {
    if (this._timer === null && typeof setInterval === "function") {
      this._timer = setInterval(() => this.tick(), TICK_MS);
    }
  }

  disconnectedCallback() {
    if (this._timer !== null) {
      clearInterval(this._timer);
      this._timer = null;
    }
  }

  /**
   * Update age labels without new data (spec §8). If an element's freshness
   * bucket crossed a threshold, do a full render so labels and dimming match.
   */
  tick() {
    const now = clock.now();
    let rerender = false;
    for (const el of this.shadowRoot.querySelectorAll("[data-ts]")) {
      const ts = Number(el.getAttribute("data-ts"));
      if (!Number.isFinite(ts)) continue;
      el.textContent = ageLabel(now - ts);
      const bucket = el.getAttribute("data-bucket");
      if (bucket !== null && bucketOf(el, now) !== bucket) rerender = true;
    }
    if (rerender) this._render();
  }

  getCardSize() {
    return 3;
  }
}

/** Ask HA to open More info for an entity (documented `hass-more-info` event). */
export function fireMoreInfo(node, entityId) {
  if (!entityId) return;
  node.dispatchEvent(
    new CustomEvent("hass-more-info", { detail: { entityId }, bubbles: true, composed: true }),
  );
}

/** Recompute the freshness bucket an age element was rendered with. */
function bucketOf(el, now) {
  return freshnessBucket({
    ageMs: now - Number(el.getAttribute("data-ts")),
    staleMs: Number(el.getAttribute("data-stale-ms")),
    notSeenMs: Number(el.getAttribute("data-notseen-ms")),
    unavailable: el.getAttribute("data-unavailable") === "1",
    never: false,
  });
}

/** Define a custom element once (safe against double-loading the module). */
export function define(name, cls) {
  if (!customElements.get(name)) customElements.define(name, cls);
}
