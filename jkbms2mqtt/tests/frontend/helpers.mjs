// Shared test setup: a happy-dom global DOM, the module under test, and a
// small fake `hass` object shaped like Home Assistant's (states, locale,
// themes, callService).

import { GlobalRegistrator } from "@happy-dom/global-registrator";

if (!globalThis.happyDOM) GlobalRegistrator.register({ url: "http://ha.local:8123/battery-bank-compact/bank" });

export const FRONTEND = new URL("../../src/jkbms2mqtt/frontend/", import.meta.url);
export const mod = (name) => import(new URL(name, FRONTEND).href);

// Load the entry once so every element is registered.
await mod("battery-bank-compact.js");

export const NOW = Date.parse("2026-12-01T12:00:00Z");
const fmt = await mod("format.js");
fmt.clock.now = () => NOW;
export const clock = fmt.clock;

/** A state object as HA delivers it. */
export function S(state, attributes = {}) {
  return { state: String(state), attributes, last_updated: new Date(NOW).toISOString() };
}

/** Fake hass. `states` may be mutated through `set()`, which returns a NEW hass like HA does. */
export function fakeHass(states = {}, { dark = false, language = "en", number_format = "language", time_zone = "Europe/Amsterdam", ws } = {}) {
  const calls = [];
  const wsCalls = [];
  const hass = {
    states: { ...states },
    locale: { language, number_format },
    language,
    config: { time_zone },
    themes: { darkMode: dark },
    calls,
    wsCalls,
    callService(domain, service, data) {
      calls.push({ domain, service, data });
      return Promise.resolve();
    },
    /** `ws(msg)` returns the result or throws; without it every call fails. */
    callWS(msg) {
      wsCalls.push(msg);
      try {
        return ws ? Promise.resolve(ws(msg)) : Promise.reject(new Error("unknown_command"));
      } catch (err) {
        return Promise.reject(err);
      }
    },
    /** New hass with some states replaced (new object refs only for those). */
    set(patch, opts = {}) {
      const next = fakeHass({ ...this.states, ...patch }, {
        dark: opts.dark ?? this.themes.darkMode,
        language: this.locale.language,
        number_format: this.locale.number_format,
        time_zone: this.config.time_zone,
        ws,
      });
      next.calls = calls;
      next.callService = this.callService;
      next.wsCalls = wsCalls;
      next.callWS = this.callWS;
      return next;
    },
  };
  return hass;
}

/** Pack config as the generator emits it (contract C5), for BMS_<addr>. */
export function packConfig(addr, { cells = 16, probes = 2, pack_id, role } = {}) {
  const p = `bms_${addr}`;
  return {
    pack_id: pack_id ?? `p00${addr + 1}`,
    name: `BMS ${addr}`,
    role: role ?? (addr === 0 ? "master" : "slave"),
    bus_address: addr,
    route: `/battery-bank-compact/pack-${pack_id ?? `p00${addr + 1}`}`,
    cell_count: cells,
    entities: {
      availability: null,
      soc: `sensor.${p}_state_of_charge`,
      voltage: `sensor.${p}_total_voltage`,
      current: `sensor.${p}_total_current`,
      balance_current: `sensor.${p}_balance_current`,
      cell_delta: `sensor.${p}_cell_voltage_delta`,
      cell_min: `sensor.${p}_minimum_cell_voltage`,
      cell_max: `sensor.${p}_maximum_cell_voltage`,
      cell_min_no: `sensor.${p}_lowest_cell_number`,
      cell_max_no: `sensor.${p}_highest_cell_number`,
      cycles: `sensor.${p}_cycle_count`,
      remaining_ah: `sensor.${p}_remaining_capacity`,
      nominal_ah: `sensor.${p}_nominal_capacity`,
      last_seen: `sensor.${p}_last_seen`,
      charge: `binary_sensor.${p}_switch_charge`,
      discharge: `binary_sensor.${p}_switch_discharge`,
      balance: `binary_sensor.${p}_balance_switch`,
      balancing: `binary_sensor.${p}_switch_balance`,
      alarm: `binary_sensor.${p}_alarm`,
      alarms_text: `sensor.${p}_alarms`,
      mos_temp: `sensor.${p}_mos_temp`,
      probes: Array.from({ length: probes }, (_, i) => `sensor.${p}_temp_${i + 1}`),
      cells: Array.from({ length: cells }, (_, i) => `sensor.${p}_cell_${i + 1}_voltage`),
      wire_resistance: [],
    },
  };
}

/** Healthy, current states for a pack config. */
export function packStates(pack, overrides = {}) {
  const e = pack.entities;
  const s = {
    [e.soc]: S(79, { unit_of_measurement: "%" }),
    [e.voltage]: S("53.279", { unit_of_measurement: "V" }),
    [e.current]: S("-11.2", { unit_of_measurement: "A" }),
    [e.balance_current]: S("0.000", { unit_of_measurement: "A" }),
    [e.cell_delta]: S("0.004", { unit_of_measurement: "V" }),
    [e.cell_min]: S("3.330", { unit_of_measurement: "V" }),
    [e.cell_max]: S("3.332", { unit_of_measurement: "V" }),
    [e.cell_min_no]: S("1"),
    [e.cell_max_no]: S("3"),
    [e.cycles]: S(12),
    [e.remaining_ah]: S("248.1", { unit_of_measurement: "Ah" }),
    [e.nominal_ah]: S("314", { unit_of_measurement: "Ah" }),
    [e.last_seen]: S(new Date(NOW - 2000).toISOString(), { device_class: "timestamp" }),
    [e.charge]: S("on"),
    [e.discharge]: S("on"),
    [e.balance]: S("on"),
    [e.balancing]: S("off"),
    [e.alarm]: S("off"),
    [e.alarms_text]: S(""),
    [e.mos_temp]: S("27.4", { unit_of_measurement: "°C" }),
  };
  e.probes.forEach((id, i) => {
    s[id] = S((24.4 + i).toFixed(1), { unit_of_measurement: "°C" });
  });
  e.cells.forEach((id, i) => {
    s[id] = S((3.33 + (i % 3) * 0.001).toFixed(3), { unit_of_measurement: "V" });
  });
  return { ...s, ...overrides };
}

/** Create, configure and attach an element; returns it. */
export function mount(tag, config, hass) {
  const el = document.createElement(tag);
  el.setConfig(config);
  document.body.appendChild(el);
  if (hass) el.hass = hass;
  return el;
}

/** Visible text of an element's shadow root (style elements excluded). */
export function text(el) {
  return [...el.shadowRoot.children]
    .filter((c) => c.tagName !== "STYLE")
    .map((c) => c.textContent)
    .join(" ")
    .replace(/\s+/g, " ")
    .trim();
}

export function cleanup() {
  for (const el of [...document.body.children]) el.remove();
}
