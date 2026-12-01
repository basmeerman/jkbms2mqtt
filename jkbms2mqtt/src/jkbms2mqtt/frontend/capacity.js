// <bbc-capacity-card> — placeholder for phase 1. Shows the nominal reference
// (from the catalog manifest, passed in by the generator) and the BMS-reported
// capacity fields, and states "No valid run yet": there is no estimator yet,
// so no capacity estimate (and never a default 100 %) is shown (CAP-04).
// The full capacity card (estimates, trend, usage) replaces this later.

import { BbcElement } from "./base.js";
import { displayNumber, displayState, esc, valueHtml } from "./format.js";
import { PACK_CSS, normalizePack } from "./pack.js";
import { navWrap } from "./nav.js";

const SOURCE_TEXT = { bms: "BMS", installation_config: "installation config" };

export function renderCapacity(hass, pack, { navigate = true } = {}) {
  const st = (id) => (id ? hass?.states?.[id] : undefined);
  const n = pack.nominal ?? {};
  const kwh = displayNumber(n.energy_kwh ?? null, { decimals: 2, unit: "kWh", hass, reason: "Not received" });
  const ah = displayNumber(n.capacity_ah ?? null, { decimals: 0, unit: "Ah", hass, reason: "Not received" });
  const source = n.source ? (SOURCE_TEXT[n.source] ?? n.source) : null;
  const e = pack.entities;
  const card = `
<article class="card cap" data-pack-id="${esc(pack.pack_id)}">
  <header class="head"><h3 class="name">${esc(pack.name)}</h3><span class="secondary">Capacity</span></header>
  <div class="tiles">
    <div class="tile" data-key="estimate"><span class="lbl">Estimated capacity</span><span class="val"><span class="v missing">No valid run yet</span></span></div>
    <div class="tile" data-key="nominal"><span class="lbl">Nominal capacity</span><span class="val">${valueHtml(kwh, { cls: "cyan" })}</span><span class="secondary">${ah.missing ? "" : `${esc(ah.text)} Ah`}${source ? ` · source: ${esc(source)}` : ""}</span></div>
    <div class="tile" data-key="bms_nominal"><span class="lbl">BMS nominal capacity</span><span class="val">${valueHtml(displayState(st(e.nominal_ah), { decimals: 0, unit: "Ah", hass }))}</span></div>
    <div class="tile" data-key="remaining"><span class="lbl">Remaining capacity</span><span class="val">${valueHtml(displayState(st(e.remaining_ah), { decimals: 1, unit: "Ah", hass }))}</span></div>
    <div class="tile" data-key="cycles"><span class="lbl">BMS cycles</span><span class="val">${valueHtml(displayState(st(e.cycles), { decimals: 0, unit: "", hass }), { cls: "cyan" })}</span></div>
  </div>
  <p class="secondary">Estimate based on DC energy and BMS SoC. No valid run yet.</p>
</article>`;
  return navWrap(card, pack.route, null, navigate);
}

export class BbcCapacityCard extends BbcElement {
  static get styles() {
    return `${PACK_CSS}
.cap { display: flex; flex-direction: column; gap: 12px; container-type: inline-size; container-name: pack; }`;
  }

  normalizeConfig(config) {
    return { ...config, pack: normalizePack(config.pack), navigate: config.navigate !== false };
  }

  entityIds() {
    const e = this._config.pack.entities;
    return [e.nominal_ah, e.remaining_ah, e.cycles].filter(Boolean);
  }

  renderHtml() {
    return renderCapacity(this._hass, this._config.pack, { navigate: this._config.navigate });
  }

  getCardSize() {
    return 4;
  }
}
