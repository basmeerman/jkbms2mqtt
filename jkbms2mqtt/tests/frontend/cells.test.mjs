import assert from "node:assert/strict";
import { test } from "node:test";
import { S, cleanup, fakeHass, mod, mount, packConfig, packStates, text } from "./helpers.mjs";

const c = await mod("cells.js");

test("DATA-04: MIN/MAX with ties mark every extreme cell", () => {
  const a = c.analyzeCells([3.33, 3.328, 3.332, 3.328, 3.332, 3.33]);
  assert.deepEqual(a.minIdx, [1, 3]);
  assert.deepEqual(a.maxIdx, [2, 4]);
  assert.equal(a.deltaMv, 4);
  assert.equal(a.allEqual, false);
});

test("DATA-04: a missing cell is not counted as 0 V", () => {
  const a = c.analyzeCells([3.33, null, 3.32, undefined, 3.34]);
  assert.equal(a.validCount, 3);
  assert.equal(a.missingCount, 2);
  assert.equal(a.min, 3.32, "min is not 0");
  assert.deepEqual(a.minIdx, [2]);
  assert.ok(Math.abs(a.avg - 3.33) < 1e-9, "avg over valid cells only");
});

test("DATA-04: all valid values equal → no colour and no marker text", () => {
  const a = c.analyzeCells([3.33, 3.33, 3.33, null]);
  assert.equal(a.allEqual, true);
  assert.deepEqual(a.minIdx, []);
  assert.deepEqual(a.maxIdx, []);
  const hass = fakeHass({
    "sensor.a": S("3.330", { unit_of_measurement: "V" }),
    "sensor.b": S("3.330", { unit_of_measurement: "V" }),
  });
  const html = c.renderCellGrid(hass, ["sensor.a", "sensor.b"]);
  assert.match(html, /All cells 3\.330 V/);
  assert.doesNotMatch(html, /class="cell (min|max)"/);
  assert.doesNotMatch(html, /MIN|MAX|lowest|highest/);
});

test("grid columns: 16 → 2×8 wide / 4×4 narrow; other counts scale", () => {
  assert.deepEqual(c.gridColumns(16), { wide: 8, narrow: 4 });
  assert.deepEqual(c.gridColumns(8), { wide: 4, narrow: 4 });
  assert.deepEqual(c.gridColumns(24), { wide: 8, narrow: 4 });
  assert.deepEqual(c.gridColumns(4), { wide: 4, narrow: 4 });
});

for (const n of [8, 16, 24]) {
  test(`DATA-04: ${n} cells render with source numbering; lowest blue / highest red without MIN/MAX text`, () => {
    const pack = packConfig(3, { cells: n });
    const e = pack.entities;
    const over = {};
    e.cells.forEach((id, i) => {
      over[id] = S((3.3 + i * 0.001).toFixed(3), { unit_of_measurement: "V" });
    });
    over[e.cells[n - 1]] = S("unavailable"); // highest cell missing
    const el = mount("bbc-pack-card", { pack, navigate: false }, fakeHass(packStates(pack, over)));
    const cells = el.shadowRoot.querySelectorAll(".cell[data-cell]");
    assert.equal(cells.length, n);
    assert.equal(cells[0].getAttribute("data-cell"), "1");
    assert.ok(cells[0].classList.contains("min"));
    // 3.1: colour only on screen; the role is in aria-label / title.
    assert.doesNotMatch(cells[0].textContent, /MIN|MAX/);
    assert.equal(cells[0].textContent, "013.300");
    assert.match(cells[0].getAttribute("aria-label"), /lowest$/);
    assert.match(cells[0].getAttribute("title"), /lowest/);
    // Missing last cell: rendered as a dash, never as 0 V and never highest.
    const last = cells[n - 1];
    assert.ok(last.classList.contains("missing"));
    assert.match(last.textContent, /—/);
    assert.doesNotMatch(last.textContent, /0\.000|MAX/);
    assert.ok(cells[n - 2].classList.contains("max"), "the highest *valid* cell is marked");
    assert.match(cells[n - 2].getAttribute("aria-label"), /highest$/);
    assert.equal(cells[1].getAttribute("aria-label"), null, "plain cells carry no role");
    assert.doesNotMatch(el.shadowRoot.querySelector(".cells").textContent, /MIN|MAX/);
    assert.match(text(el), new RegExp(`1 of ${n} cells not received`));
    cleanup();
  });
}

test("3.1: lowest cell has a blue border, highest a red border", () => {
  const css = c.CELLS_CSS;
  assert.match(css, /\.cell\.min \{ border: 2px solid var\(--bbc-blue\); \}/);
  assert.match(css, /\.cell\.max \{ border: 2px solid var\(--bbc-red\); \}/);
  assert.doesNotMatch(css, /--bbc-green/);
});
