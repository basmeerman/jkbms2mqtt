// Shared base for all bbc-* custom elements: shadow DOM, theme mode,
// re-render only on relevant change, and one shared 1 s ticker for age labels.

import { ageLabel, clock, freshnessBucket } from "./format.js";
import { onNavClick } from "./nav.js";
import { BASE_CSS, applyMode } from "./tokens.js";

const TICK_MS = 1000;

/**
 * One page-wide ticker instead of an interval per element: connected elements
 * register; only those whose last render contains ticking content
 * (`[data-ts]`) are ticked. The interval exists only while elements are
 * registered. `timers` is injectable for tests.
 */
export const ticker = {
  timers: {
    setInterval: (fn, ms) => globalThis.setInterval(fn, ms),
    clearInterval: (id) => globalThis.clearInterval(id),
  },
  members: new Set(),
  handle: null,
  add(el) {
    this.members.add(el);
    if (this.handle === null && typeof globalThis.setInterval === "function") {
      this.handle = this.timers.setInterval(() => this.tickAll(), TICK_MS);
      this.handle?.unref?.(); // Node test runs only; a browser returns a number
    }
  },
  remove(el) {
    this.members.delete(el);
    if (!this.members.size && this.handle !== null) {
      this.timers.clearInterval(this.handle);
      this.handle = null;
    }
  },
  /** Tick every registered element that shows ticking content. */
  tickAll() {
    for (const el of [...this.members]) if (el.hasTickingContent()) el.tick();
  },
};

export class BbcElement extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = null;
    this._hass = null;
    this._seen = new Map(); // entity id → state object last rendered
    this._localeKey = "";
    this._ticking = false;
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
    // Unique ids: a card listing one id twice (e.g. the mode sensor once per
    // pack) would otherwise never match `_seen` and re-render on every update.
    const ids = [...new Set(this.entityIds())];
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
    // Patch the live tree instead of replacing it (3.2.1): a wholesale
    // `innerHTML` swap on every data update detached every node — including
    // the <style> — and made iOS WebKit lose the scroll position.
    const tpl = document.createElement("template");
    tpl.innerHTML = `<style>${BASE_CSS}${this.constructor.styles}</style>${this.renderHtml()}`;
    morphChildren(this.shadowRoot, tpl.content);
    this.renderCount += 1;
    this._ticking = this.shadowRoot.querySelector("[data-ts]") !== null;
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
    ticker.add(this);
  }

  disconnectedCallback() {
    ticker.remove(this);
  }

  /** True when the last render holds age labels that must keep ticking. */
  hasTickingContent() {
    return this._ticking;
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

/**
 * Make the children of `live` equal to the children of `next` (a parsed
 * template fragment) while keeping every live node whose position, node type
 * and tag still match: only changed text and attributes are written, and only
 * subtrees whose shape changed are replaced. Unchanged markup therefore
 * causes no DOM mutation at all, so the page never re-lays out (or loses its
 * scroll position) on a data update that does not change what is shown.
 *
 * An element marked `data-bbc-keep` owns its children (e.g. the native
 * history graphs): only its attributes are patched, never its content.
 */
export function morphChildren(live, next) {
  const want = [...next.childNodes];
  let cur = live.firstChild;
  for (const node of want) {
    if (cur && sameShape(cur, node)) {
      patchNode(cur, node);
      cur = cur.nextSibling;
    } else if (cur) {
      const after = cur.nextSibling;
      live.replaceChild(node, cur);
      cur = after;
    } else {
      live.appendChild(node);
    }
  }
  while (cur) {
    const after = cur.nextSibling;
    live.removeChild(cur);
    cur = after;
  }
}

function sameShape(a, b) {
  if (a.nodeType !== b.nodeType) return false;
  if (a.nodeType !== 1) return true;
  return a.namespaceURI === b.namespaceURI && a.localName === b.localName;
}

function patchNode(cur, node) {
  if (cur.nodeType !== 1) {
    if (cur.nodeValue !== node.nodeValue) cur.nodeValue = node.nodeValue;
    return;
  }
  for (const { name } of [...cur.attributes]) {
    if (!node.hasAttribute(name)) cur.removeAttribute(name);
  }
  for (const { name, value } of [...node.attributes]) {
    if (cur.getAttribute(name) !== value) cur.setAttribute(name, value);
  }
  if (cur.hasAttribute("data-bbc-keep")) return;
  morphChildren(cur, node);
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
