import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { cleanup, fakeHass, mod, mount, text } from "./helpers.mjs";

const history = await mod("history.js");

const created = [];
function installHelpers() {
  created.length = 0;
  window.loadCardHelpers = async () => ({
    createCardElement(config) {
      const el = document.createElement("div");
      el.className = "fake-history-graph";
      el.config = config;
      created.push(el);
      return el;
    },
  });
}

afterEach(() => {
  cleanup();
  delete window.loadCardHelpers;
});

const cells = Array.from({ length: 10 }, (_, i) => `sensor.bms_0_cell_${i + 1}_voltage`);
const CONFIG = {
  title: "Current and voltage history",
  groups: [
    { title: "Current", entities: ["sensor.bms_0_total_current"] },
    { title: "Voltage", entities: ["sensor.bms_0_total_voltage"] },
    { title: "Cells", entities: cells },
  ],
};

const graphs = (el) => [...el.shadowRoot.querySelectorAll(".graphs > .fake-history-graph")].map((g) => g.config);

test("HIST-01/HIST-02: native history-graph cards, ≤ 8 entities each, Current and Voltage separate with equal hours", async () => {
  installHelpers();
  const hass = fakeHass({});
  const el = mount("bbc-history-card", CONFIG, hass);
  await el.settled();
  const cfgs = graphs(el);
  assert.deepEqual(cfgs.map((c) => c.title), ["Current", "Voltage", "Cells (part 1 of 2)", "Cells (part 2 of 2)"]);
  for (const c of cfgs) {
    assert.equal(c.type, "history-graph");
    assert.ok(c.entities.length <= 8, `${c.title}: ${c.entities.length} entities`);
    assert.equal(c.hours_to_show, 24, "default 24 hours");
  }
  assert.deepEqual(cfgs.flatMap((c) => c.entities).filter((e) => e.includes("cell")), cells, "no entity lost");
  const current = cfgs.find((c) => c.title === "Current");
  const voltage = cfgs.find((c) => c.title === "Voltage");
  assert.notDeepEqual(current.entities, voltage.entities);
  assert.equal(current.hours_to_show, voltage.hours_to_show);
  assert.ok(text(el).includes("Older data may come from hourly aggregated statistics."));
  assert.equal(el.shadowRoot.querySelector('[data-hours="24"]').getAttribute("aria-pressed"), "true");

  // hass is passed through to the native cards, also on later updates.
  for (const g of created) assert.equal(g.hass, hass);
  const next = hass.set({});
  el.hass = next;
  for (const g of created) assert.equal(g.hass, next);
});

test("window selector rebuilds every graph with the same hours_to_show", async () => {
  installHelpers();
  const el = mount("bbc-history-card", CONFIG, fakeHass({}));
  await el.settled();
  for (const [hours, label] of [[6, "6 hours"], [168, "7 days"]]) {
    const btn = el.shadowRoot.querySelector(`[data-hours="${hours}"]`);
    assert.equal(btn.textContent, label);
    btn.click();
    await el.settled();
    const cfgs = graphs(el);
    assert.equal(cfgs.length, 4);
    assert.deepEqual([...new Set(cfgs.map((c) => c.hours_to_show))], [hours]);
  }
  // Same window again or an unsupported one changes nothing.
  const n = el.renderCount;
  el.selectHours(168);
  el.selectHours(5);
  assert.equal(el.renderCount, n);
});

test("re-render (theme switch) keeps the native cards attached without rebuilding", async () => {
  installHelpers();
  let hass = fakeHass({}, { dark: false });
  const el = mount("bbc-history-card", CONFIG, hass);
  await el.settled();
  const before = created.length;
  hass = hass.set({}, { dark: true });
  el.hass = hass;
  assert.equal(el.getAttribute("data-mode"), "dark");
  assert.equal(graphs(el).length, 4);
  assert.equal(created.length, before);
});

test("fallback without loadCardHelpers: clear note, fixed 24 h, links to History", async () => {
  delete window.loadCardHelpers;
  const el = mount("bbc-history-card", CONFIG, fakeHass({}));
  await el.settled();
  assert.equal(el.hours, 24);
  assert.equal(el.shadowRoot.querySelector("[data-hours]"), null, "no selector in fallback");
  assert.ok(text(el).includes(history.FALLBACK_NOTE));
  const links = [...el.shadowRoot.querySelectorAll(".links a")].map((a) => a.getAttribute("href"));
  assert.equal(links[0], "/history?entity_id=sensor.bms_0_total_current");
  assert.equal(links.length, 4);
  el.selectHours(6);
  assert.equal(el.hours, 24);
});

test("fallback when the helpers fail or lack createCardElement", async () => {
  for (const loader of [async () => { throw new Error("boom"); }, async () => ({})]) {
    window.loadCardHelpers = loader;
    const el = mount("bbc-history-card", CONFIG, fakeHass({}));
    await el.settled();
    assert.ok(text(el).includes(history.FALLBACK_NOTE));
    cleanup();
  }
});

test("config validation", () => {
  const mk = () => document.createElement("bbc-history-card");
  assert.throws(() => mk().setConfig({}), /groups required/);
  assert.throws(() => mk().setConfig({ groups: [{ title: "x", entities: [] }] }), /no entities/);
  const groups = history.normalizeGroups([{ title: "Mixed", entities: ["sensor.a", { entity: "sensor.b" }, 3, null] }]);
  assert.deepEqual(groups, [{ title: "Mixed", entities: ["sensor.a", { entity: "sensor.b" }] }]);
  assert.deepEqual(history.historyGraphConfigs(groups, 6), [{ type: "history-graph", title: "Mixed", hours_to_show: 6, entities: ["sensor.a", { entity: "sensor.b" }] }]);
});
