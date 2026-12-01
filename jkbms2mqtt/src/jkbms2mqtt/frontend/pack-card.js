// <bbc-pack-card> and <bbc-overview-card>: both use the shared renderer in
// pack.js, so Overview and the top of a pack detail page cannot drift apart.

import { BbcElement } from "./base.js";
import { PACK_CSS, normalizePack, packEntityIds, renderPackCard } from "./pack.js";

export class BbcPackCard extends BbcElement {
  static get styles() {
    return PACK_CSS;
  }

  normalizeConfig(config) {
    return { ...config, pack: normalizePack(config.pack), navigate: config.navigate !== false };
  }

  entityIds() {
    return packEntityIds(this._config.pack);
  }

  renderHtml() {
    return renderPackCard(this._hass, this._config.pack, { navigate: this._config.navigate });
  }

  getCardSize() {
    return 6 + Math.ceil(this._config?.pack?.entities?.cells?.length / 8 || 0);
  }

  getGridOptions() {
    return { columns: 12, min_columns: 6 };
  }
}

export class BbcOverviewCard extends BbcElement {
  static get styles() {
    return `${PACK_CSS}
.overview { container-type: inline-size; }
.grid { display: grid; grid-template-columns: minmax(0, 1fr); gap: 16px; }
@container (min-width: 900px) { .grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
.empty { color: var(--bbc-text-secondary); }`;
  }

  normalizeConfig(config) {
    const packs = Array.isArray(config.packs) ? config.packs.map(normalizePack) : [];
    return { ...config, packs };
  }

  entityIds() {
    return this._config.packs.flatMap(packEntityIds);
  }

  renderHtml() {
    const packs = this._config.packs;
    if (packs.length === 0) {
      return `<div class="card empty">No packs discovered yet. Packs appear here after the bridge has confirmed them.</div>`;
    }
    const cards = packs.map((p) => renderPackCard(this._hass, p, { navigate: true })).join("");
    return `<div class="overview"><div class="grid">${cards}</div></div>`;
  }

  getCardSize() {
    return Math.max(1, (this._config?.packs?.length ?? 0) * 8);
  }

  getGridOptions() {
    return { columns: "full" };
  }
}
