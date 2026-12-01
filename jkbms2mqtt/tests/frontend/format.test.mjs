import assert from "node:assert/strict";
import { test } from "node:test";
import { NOW, S, cleanup, fakeHass, mod, mount, packConfig, packStates, text } from "./helpers.mjs";

const f = await mod("format.js");

test("DATA-01: unknown / unavailable / missing never become a number", () => {
  for (const s of [S("unknown"), S("unavailable"), undefined, S("")]) {
    assert.equal(f.numericValue(s), null);
    const m = f.displayState(s, { decimals: 1, unit: "A" });
    assert.equal(m.text, "—");
    assert.equal(m.missing, true);
    assert.notEqual(m.text, "0");
  }
  assert.equal(f.missingReason(undefined), "Not received");
  assert.equal(f.missingReason(S("unavailable")), "Unavailable");
  assert.equal(f.missingReason(S("unknown")), "Unknown");
  assert.equal(f.numericValue(S("0")), 0, "a real 0 stays 0");
});

test("UI-02: binary unknown/unavailable/missing is UNKNOWN, never OFF", () => {
  assert.equal(f.binaryLabel(S("on")), "ON");
  assert.equal(f.binaryLabel(S("off")), "OFF");
  assert.equal(f.binaryLabel(S("unknown")), "UNKNOWN");
  assert.equal(f.binaryLabel(S("unavailable")), "UNKNOWN");
  assert.equal(f.binaryLabel(undefined), "UNKNOWN");
});

test("numbers are locale-aware via hass.locale", () => {
  const nl = fakeHass({}, { language: "nl" });
  const en = fakeHass({}, { language: "en" });
  assert.equal(f.formatNumber(53.279, 3, nl), "53,279");
  assert.equal(f.formatNumber(53.279, 3, en), "53.279");
  assert.equal(f.formatNumber(1234.5, 1, fakeHass({}, { language: "en", number_format: "decimal_comma" })), "1.234,5");
  assert.equal(f.formatNumber(1234.5, 1, fakeHass({}, { language: "en", number_format: "none" })), "1234.5");
});

test("cell delta in V is shown in mV based on the entity's own unit", () => {
  assert.equal(f.milliVolts(S("0.028", { unit_of_measurement: "V" })), 28);
  assert.equal(f.milliVolts(S("28", { unit_of_measurement: "mV" })), 28);
  assert.equal(f.milliVolts(S("unknown", { unit_of_measurement: "V" })), null);
});

test("age labels", () => {
  assert.equal(f.ageLabel(2000), "2s ago");
  assert.equal(f.ageLabel(5 * 60000 + 1), "5m ago");
  assert.equal(f.ageLabel(3 * 3600000), "3h ago");
  assert.equal(f.ageLabel(null), "—");
});

test("§8: age labels tick without new data, and freshness changes re-render", () => {
  const pack = { ...packConfig(1), not_seen_after_s: 60 };
  const e = pack.entities;
  const hass = fakeHass(packStates(pack));
  const el = mount("bbc-pack-card", { pack }, hass);
  try {
    assert.match(text(el), /Reporting · 2s ago/);
    const renders = el.renderCount;

    f.clock.now = () => NOW + 5000; // 7 s old: still current
    el.tick();
    assert.match(text(el), /Reporting · 7s ago/);
    assert.equal(el.renderCount, renders, "only the age text changed");

    // The backend takes the entities unavailable when the pack stops being current.
    el.hass = hass.set({ [e.soc]: S("unavailable"), [e.voltage]: S("unavailable"), [e.current]: S("unavailable") });
    assert.match(text(el), /Stale · 7s ago/);
    assert.ok(el.shadowRoot.querySelector("article.stale"), "old values are dimmed");
    const r2 = el.renderCount;

    f.clock.now = () => NOW + 70000; // 72 s old: past this pack's not_seen_after_s (60 s)
    el.tick();
    assert.equal(el.renderCount, r2 + 1, "bucket crossed → full render");
    assert.match(text(el), /Not seen for a long time · 1m ago/);
  } finally {
    f.clock.now = () => NOW;
    cleanup();
  }
});

test("freshness: an unavailable pack is never 'Reporting'", () => {
  const pack = packConfig(2);
  const e = pack.entities;
  const off = { [e.soc]: S("unavailable"), [e.voltage]: S("unavailable"), [e.current]: S("unavailable") };
  // Passive listening: the spec wording for a silent pack.
  const hass = fakeHass(packStates(pack, { ...off, "sensor.jkbms2mqtt_mode": S("passive_listening") }));
  const el = mount("bbc-pack-card", { pack }, hass);
  assert.match(text(el), /No recent bus data · 2s ago/);
  assert.doesNotMatch(text(el), /Reporting|offline/i);
  // Active polling says "Stale"; only an unavailable bridge is "offline".
  el.hass = hass.set({ "sensor.jkbms2mqtt_mode": S("active_polling") });
  assert.match(text(el), /Stale · 2s ago/);
  el.hass = hass.set({ "sensor.jkbms2mqtt_mode": S("unavailable") });
  assert.match(text(el), /Bridge offline · 2s ago/);
  cleanup();
});
