// 3.2.1: data updates patch the existing DOM instead of rebuilding it. A
// wholesale `shadowRoot.innerHTML` swap on every hass update made the Home
// Assistant iPhone app (WebKit) jump the page scroll position.

import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { S, cleanup, fakeHass, mod, mount, packConfig, packStates } from "./helpers.mjs";

const { morphChildren } = await mod("base.js");

afterEach(() => {
  cleanup();
  delete window.loadCardHelpers;
});

/** Every node in a shadow root, in document order. */
function allNodes(root) {
  const out = [];
  const walk = (n) => {
    for (const c of n.childNodes) {
      out.push(c);
      walk(c);
    }
  };
  walk(root);
  return out;
}

function frag(html) {
  const t = document.createElement("template");
  t.innerHTML = html;
  return t.content;
}

test("morphChildren: same shape keeps every node, patches only text and attributes", () => {
  const host = document.createElement("div");
  host.innerHTML = `<p class="a" data-x="1">one <b>two</b></p><span>keep</span>`;
  const [p, span] = host.children;
  const b = p.querySelector("b");
  morphChildren(host, frag(`<p class="a b" data-y="2">one <b>three</b></p><span>keep</span>`));
  assert.equal(host.children[0], p);
  assert.equal(host.children[1], span);
  assert.equal(p.querySelector("b"), b);
  assert.equal(p.getAttribute("class"), "a b");
  assert.equal(p.hasAttribute("data-x"), false, "removed attribute");
  assert.equal(p.getAttribute("data-y"), "2");
  assert.equal(b.textContent, "three");
});

test("morphChildren: changed tag is replaced, extra nodes removed, new nodes appended", () => {
  const host = document.createElement("div");
  host.innerHTML = `<p>a</p><span>b</span><i>c</i>`;
  const p = host.children[0];
  morphChildren(host, frag(`<p>a</p><div>b</div>`));
  assert.equal(host.innerHTML, `<p>a</p><div>b</div>`);
  assert.equal(host.children[0], p);
  morphChildren(host, frag(`<p>a</p><div>b</div><em>new</em>`));
  assert.equal(host.innerHTML, `<p>a</p><div>b</div><em>new</em>`);
});

test("morphChildren: a data-bbc-keep element keeps its foreign children", () => {
  const host = document.createElement("div");
  host.innerHTML = `<div class="graphs" data-bbc-keep></div>`;
  const native = document.createElement("section");
  host.firstChild.appendChild(native);
  morphChildren(host, frag(`<div class="graphs wide" data-bbc-keep></div>`));
  assert.equal(host.firstChild.firstChild, native);
  assert.equal(host.firstChild.getAttribute("class"), "graphs wide");
});

test("pack card: a live data update keeps <style> and every node, only the changed text moves", () => {
  const pack = packConfig(0);
  let hass = fakeHass(packStates(pack));
  const el = mount("bbc-pack-card", { pack }, hass);
  const style = el.shadowRoot.querySelector("style");
  const before = allNodes(el.shadowRoot).filter((n) => n.nodeType === 1);
  const n = el.renderCount;

  hass = hass.set({ [pack.entities.current]: S("-12.5", { unit_of_measurement: "A" }) });
  el.hass = hass;
  assert.equal(el.renderCount, n + 1, "own entity changed → render pass");
  assert.equal(el.shadowRoot.querySelector("style"), style, "style element not re-created");
  const after = allNodes(el.shadowRoot).filter((n) => n.nodeType === 1);
  assert.equal(after.length, before.length);
  after.forEach((node, i) => assert.equal(node, before[i], `element ${i} (${node.tagName}) identity kept`));
  assert.match(el.shadowRoot.textContent, /-12\.5/);
});

test("bank card: a re-render with unchanged output mutates nothing", async () => {
  const pack = packConfig(0);
  let hass = fakeHass(packStates(pack));
  const el = mount("bbc-bank-card", { bank: {}, packs: [pack] }, hass);
  const records = [];
  const obs = new MutationObserver((r) => records.push(...r));
  obs.observe(el.shadowRoot, { subtree: true, childList: true, characterData: true, attributes: true });
  // Same values in new state objects (what HA sends on a last_updated-only change).
  const same = {};
  for (const [k, v] of Object.entries(packStates(pack))) same[k] = { ...v };
  const n = el.renderCount;
  hass = hass.set(same);
  el.hass = hass;
  assert.equal(el.renderCount, n + 1, "render pass happened");
  await new Promise((r) => setTimeout(r, 0));
  obs.disconnect();
  assert.equal(records.length, 0, `no DOM mutation, got ${records.map((r) => r.type).join(",")}`);
});

test("history card: native graphs are not reconnected or rebuilt on hass updates and re-renders", async () => {
  const created = [];
  let connects = 0;
  class FakeGraph extends HTMLElement {
    connectedCallback() {
      connects += 1;
    }
  }
  if (!customElements.get("fake-graph-321")) customElements.define("fake-graph-321", FakeGraph);
  window.loadCardHelpers = async () => ({
    createCardElement(config) {
      const g = document.createElement("fake-graph-321");
      g.config = config;
      created.push(g);
      return g;
    },
  });
  let hass = fakeHass({}, { dark: false });
  const el = mount("bbc-history-card", { groups: [{ title: "Current", entities: ["sensor.bms_0_total_current"] }] }, hass);
  await el.settled();
  assert.equal(created.length, 1);
  assert.equal(connects, 1);
  const graphs = el.shadowRoot.querySelector(".graphs");

  for (let i = 0; i < 5; i += 1) {
    hass = hass.set({ "sensor.bms_0_total_current": S(String(i)) });
    el.hass = hass;
  }
  hass = hass.set({}, { dark: true }); // forces a full render pass
  el.hass = hass;
  await el.settled();
  assert.equal(connects, 1, "graph never detached / re-attached");
  assert.equal(created.length, 1, "graph never rebuilt");
  assert.equal(el.shadowRoot.querySelector(".graphs"), graphs, "graph container kept");
  assert.equal(created[0].hass, hass, "hass still passed through");
});

test("setting row: listeners are not duplicated by re-renders and a focused input keeps focus without re-focus", () => {
  const MODE = "sensor.jkbms2mqtt_mode";
  const BASIC = "binary_sensor.jkbms2mqtt_basic_writes";
  const RO = "sensor.bms_0_x";
  const CTRL = "number.bms_0_x_control";
  const cfg = { readonly_entity: RO, control_entity: CTRL, tier: "basic", label: "X", mode_entity: MODE, basic_writes_entity: BASIC };
  const st = (v) => ({
    [MODE]: S("active_polling"),
    [BASIC]: S("on"),
    [RO]: S(v, { unit_of_measurement: "V" }),
    [CTRL]: S(v, { unit_of_measurement: "V", min: 1, max: 5, step: 0.01 }),
  });
  let hass = fakeHass(st("3.00"));
  const calls = hass.calls; // the fake's service log (shared with the first set() only)
  const el = mount("bbc-setting-row", cfg, hass);
  const input = el.shadowRoot.querySelector("input");
  input.focus();
  let focusCalls = 0;
  const orig = input.focus;
  input.focus = function () {
    focusCalls += 1;
    return orig.apply(this, arguments);
  };
  input.value = "3.10";
  input.dispatchEvent(new Event("input", { bubbles: true }));
  for (const v of ["3.01", "3.02", "3.03"]) {
    hass = hass.set({ [RO]: S(v, { unit_of_measurement: "V" }) });
    el.hass = hass;
  }
  assert.equal(el.shadowRoot.querySelector("input"), input, "input node kept");
  assert.equal(input.value, "3.10", "typed value kept");
  assert.equal(focusCalls, 0, "focused input is never re-focused (iOS scrolls on focus())");
  el.shadowRoot.querySelector('[data-action="apply"]').click();
  assert.equal(calls.length, 1, "one click → one service call");
  assert.equal(calls[0].data.value, 3.1);
});

test("setting row: an input that is not being edited shows the new control value", () => {
  const MODE = "sensor.jkbms2mqtt_mode";
  const BASIC = "binary_sensor.jkbms2mqtt_basic_writes";
  const CTRL = "number.bms_0_y_control";
  const cfg = { readonly_entity: "sensor.bms_0_y", control_entity: CTRL, tier: "basic", label: "Y", mode_entity: MODE, basic_writes_entity: BASIC };
  let hass = fakeHass({ [MODE]: S("active_polling"), [BASIC]: S("on"), [CTRL]: S("2.00", { min: 1, max: 5, step: 0.01 }) });
  const el = mount("bbc-setting-row", cfg, hass);
  const input = el.shadowRoot.querySelector("input");
  input.value = "4.00"; // stale, not focused, no draft
  hass = hass.set({ [CTRL]: S("2.50", { min: 1, max: 5, step: 0.01 }) });
  el.hass = hass;
  assert.equal(el.shadowRoot.querySelector("input"), input);
  assert.equal(input.value, "2.50");
});
