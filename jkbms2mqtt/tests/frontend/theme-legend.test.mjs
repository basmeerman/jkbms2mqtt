import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { cleanup, fakeHass, mod, mount, text } from "./helpers.mjs";

afterEach(cleanup);

const tokens = await mod("tokens.js");

// WCAG 2.x relative luminance / contrast ratio.
const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
const lin = (c) => {
  const s = c / 255;
  return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
};
const lum = (hex) => {
  const [r, g, b] = rgb(hex).map(lin);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const contrast = (a, b) => {
  const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
};
const mix = (fg, bg, p) =>
  "#" + rgb(fg).map((v, i) => Math.round(v * p + rgb(bg)[i] * (1 - p)).toString(16).padStart(2, "0")).join("");

// HA default palettes (card surface, primary text, secondary text).
const PALETTES = {
  light: { card: "#ffffff", text: "#212121", secondary: "#727272" },
  dark: { card: "#1c1c1c", text: "#e1e1e1", secondary: "#9b9b9b" },
};

for (const [mode, p] of Object.entries(PALETTES)) {
  const inset = mix(p.text, p.card, tokens.INSET_MIX);
  for (const [surfaceName, surface] of [["card", p.card], ["inset", inset]]) {
    test(`VIS-03/SET-08: ${mode} text tokens ≥ 4.5:1 on ${surfaceName} ${surface}`, () => {
      assert.ok(contrast(p.text, surface) >= 4.5, "primary text");
      assert.ok(contrast(p.secondary, surface) >= 4.5, `secondary text ${contrast(p.secondary, surface).toFixed(2)}`);
      for (const [name, hex] of Object.entries(tokens.ACCENTS[mode])) {
        const c = contrast(hex, surface);
        assert.ok(c >= 4.5, `${mode} ${name} ${hex} on ${surface}: ${c.toFixed(2)}`);
      }
    });
  }
}

test("tokens map to HA theme variables with fallbacks (spec §7 table)", () => {
  const css = tokens.TOKENS_CSS;
  for (const [token, haVar] of [
    ["--bbc-background", "--primary-background-color"],
    ["--bbc-surface", "--ha-card-background"],
    ["--bbc-text", "--primary-text-color"],
    ["--bbc-text-secondary", "--secondary-text-color"],
    ["--bbc-border", "--divider-color"],
    ["--bbc-radius", "--ha-card-border-radius"],
    ["--bbc-selection", "--primary-color"],
    ["--bbc-warning", "--warning-color"],
    ["--bbc-error", "--error-color"],
  ]) {
    assert.match(css, new RegExp(`${token}: [^;]*var\\(${haVar}`), token);
  }
  assert.match(css, /--bbc-inset:/);
  // The dark block contains exactly the dark accent values.
  for (const hex of Object.values(tokens.ACCENTS.dark)) assert.match(css, new RegExp(`data-mode="dark"[^}]*${hex}`));
});

const legend = await mod("legend.js");

test("VIS-07: every variant shows its Color legend with the exact item texts", () => {
  for (const variant of ["bank", "overview", "capacity", "pack"]) {
    const el = mount("bbc-legend-card", { variant }, fakeHass({}));
    const t = text(el);
    assert.match(t, /Legend/);
    assert.match(t, /Color legend/);
    const items = legend.colorLegend(variant);
    assert.ok(items.length > 0);
    assert.equal(el.shadowRoot.querySelectorAll(".colors li").length, items.length);
    for (const [label, explanation] of items) {
      assert.ok(t.includes(label), `${variant}: ${label}`);
      assert.ok(t.includes(explanation), `${variant}: ${explanation}`);
    }
    for (const [label] of legend.COLOR_LEGEND.filter((i) => !items.some(([l]) => l === i[0]))) {
      assert.ok(!t.includes(label), `${variant}: ${label} does not apply`);
    }
    assert.doesNotMatch(t, /\bMIN\b|\bMAX\b/);
  }
  // Cell items + note only where a cell grid is shown.
  const has = (v, l) => legend.colorLegend(v).some(([x]) => x === l);
  for (const v of ["overview", "pack"]) assert.ok(has(v, "Lowest cell · blue border") && has(v, "Highest cell · red border"));
  for (const v of ["bank", "capacity"]) assert.ok(!has(v, "Lowest cell · blue border"));
  assert.match(text(mount("bbc-legend-card", { variant: "pack" }, fakeHass({}))), /Blue and red cell borders mark the lowest and highest/);
  assert.doesNotMatch(text(mount("bbc-legend-card", { variant: "bank" }, fakeHass({}))), /cell borders/);
  // The spec §7 items, the direction colour and the 3.1 accepted-run colour.
  assert.equal(legend.COLOR_LEGEND.length, 12);
});

test("bank legend explains SoC weighting; capacity has the full Field legend; pack the status semantics", () => {
  assert.ok(text(mount("bbc-legend-card", { variant: "bank" }, fakeHass({}))).includes(
    "Pack SoC weighted by nominal energy. Equal-size packs contribute equally.",
  ));
  const cap = text(mount("bbc-legend-card", { variant: "capacity" }, fakeHass({})));
  assert.match(cap, /Field legend/);
  assert.ok(cap.includes("Median of up to three valid run estimates based on DC energy and BMS SoC."));
  assert.equal(legend.FIELD_LEGEND.length, 38);
  const pack = text(mount("bbc-legend-card", { variant: "pack" }, fakeHass({})));
  for (const term of ["Charge ON/OFF", "Discharge ON/OFF", "Balance ON/OFF", "Wire resistance"]) assert.ok(pack.includes(term));
  assert.throws(() => document.createElement("bbc-legend-card").setConfig({ variant: "nope" }));
});
