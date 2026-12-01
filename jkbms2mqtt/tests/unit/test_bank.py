"""Tests for bank.py — spec §9 bank aggregation (acceptance DATA-02, DATA-03)."""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime
from typing import Any

import pytest

from jkbms2mqtt.bank import (
    BANK_ENTITIES,
    DIRECTIONS,
    PackSnapshot,
    RateLimiter,
    aggregate,
    bank_attributes_topic,
    bank_discovery_messages,
    bank_state_messages,
    bank_state_topic,
    max_probe_temp,
    snapshot_from_live,
)
from jkbms2mqtt.catalog import Freshness, PackRecord, nominal_of
from jkbms2mqtt.mqtt import BRIDGE_AVAILABILITY_TOPIC, PAYLOAD_NONE
from jkbms2mqtt.protocol.jk_modbus import (
    RT_BLOCK_WORDS,
    RT_FIELDS_BEYOND_NATIVE_FRAME,
    JkRealtime,
    decode_realtime,
)
from jkbms2mqtt.protocol.jk_native import (
    TYPE_SETTINGS,
    TYPE_STATUS,
    NativeFramer,
    settings_values,
    status_registers,
)
from tests.passive_replay import BANK_ADDRESSES, SMOKE, STEADY, load_chunks

C = Freshness.CURRENT
E16 = 314 * 51.2 / 1000  # 16.0768 kWh, spec §9 example


def pack(pack_id: str = "p001", **kw: Any) -> PackSnapshot:
    base: dict[str, Any] = {
        "pack_id": pack_id, "name": f"BMS {pack_id}", "expected": True, "freshness": C,
        "soc_pct": 50.0, "current_a": 0.0, "voltage_v": 53.0, "cell_delta_mv": 5.0,
        "max_probe_temp_c": 20.0, "nominal_kwh": E16, "charge_on": True,
        "discharge_on": True, "balance_on": True, "alarm_active": False,
    }
    base.update(kw)
    return PackSnapshot(**base)


# -- §9 formulas --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("socs", "nominals", "expected"),
    [
        # Six equal packs: weighted SoC is the plain mean.
        ([40, 50, 60, 70, 80, 90], [E16] * 6, 65.0),
        # 400 Ah weighs twice a 200 Ah pack at equal voltage.
        ([30, 90], [400 * 51.2 / 1000, 200 * 51.2 / 1000], 50.0),
        ([100, 0], [10.0, 30.0], 25.0),
    ],
)
def test_weighted_soc(socs: list[int], nominals: list[float], expected: float) -> None:
    """DATA-03: bank SoC = sum(SoC_i * E_i) / sum(E_i)."""
    packs = [pack(f"p{i}", soc_pct=float(s), nominal_kwh=n)
             for i, (s, n) in enumerate(zip(socs, nominals, strict=True))]
    s = aggregate(packs)
    assert s.soc_pct == pytest.approx(expected)
    assert s.soc_subtotal.packs == f"{len(socs)}/{len(socs)}"


def test_nominal_energy_sum_matches_spec_example() -> None:
    """DATA-03: six 314 Ah x 51.2 V packs = 96.4608 kWh."""
    s = aggregate([pack(f"p{i}") for i in range(6)])
    assert s.nominal_kwh == pytest.approx(96.4608)


def _nominal_kwh(ah: float, cells: int) -> float | None:
    """The bank takes each pack's nominal energy from the catalog (contract C1)."""
    nominal = nominal_of(PackRecord(pack_id="p", name="n", created_utc=datetime.now(UTC),
                                    sort_key=1, cell_count=cells, nominal_capacity_ah=ah))
    return None if nominal is None else nominal.energy_kwh


def test_offline_pack_stays_in_denominator() -> None:
    """DATA-02 / DISC-03: an offline expected pack makes totals unknown, subtotal 5/6."""
    packs = [pack(f"p{i}", current_a=-10.0, soc_pct=60.0) for i in range(5)]
    packs.append(pack("p5", freshness=Freshness.STALE, current_a=-99.0, soc_pct=1.0))
    s = aggregate(packs)
    assert s.packs_current == 5
    assert s.packs_expected == 6
    for value in (s.soc_pct, s.current_a, s.voltage_v, s.voltage_source, s.soc_spread_pp,
                  s.max_cell_delta_mv, s.max_cell_delta_pack_id, s.max_temp_c,
                  s.max_temp_pack_name, s.alarm_packs, s.direction):
        assert value is None
    assert s.current_subtotal.value == pytest.approx(-50.0)
    assert s.current_subtotal.packs == "5/6"
    assert s.soc_subtotal.value == pytest.approx(60.0)
    assert s.soc_subtotal.packs == "5/6"
    assert s.direction_subtotal.value == "discharging"
    # Nominal energy is metadata: the offline pack still counts.
    assert s.nominal_kwh == pytest.approx(6 * E16)


@pytest.mark.parametrize("freshness", [Freshness.STALE, Freshness.NOT_SEEN,
                                       Freshness.NEVER])
def test_only_current_packs_contribute(freshness: Freshness) -> None:
    """DATA-01: stale data never counts as current."""
    s = aggregate([pack("a"), pack("b", freshness=freshness)])
    assert s.packs_current == 1
    assert s.current_a is None


def test_not_expected_pack_is_ignored() -> None:
    s = aggregate([pack("a", current_a=5.0), pack("b", expected=False, current_a=100.0,
                                                   freshness=Freshness.NEVER)])
    assert s.current_a == 5.0
    assert s.packs_expected == 1
    assert s.current_subtotal.packs == "1/1"


def test_missing_nominal_makes_weighted_soc_unknown() -> None:
    """DATA-03: missing nominal metadata gives no silent equal weighting."""
    s = aggregate([pack("a", soc_pct=20.0), pack("b", soc_pct=80.0, nominal_kwh=None)])
    assert s.soc_pct is None
    assert s.nominal_kwh is None
    assert s.soc_subtotal.value == 20.0
    assert s.soc_subtotal.packs == "1/2"
    assert s.nominal_subtotal.packs == "1/2"
    # The plain statistics are unaffected by the weighting metadata.
    assert s.soc_spread_pp == 60.0
    assert s.current_a == 0.0


def test_zero_nominal_is_not_a_weight() -> None:
    s = aggregate([pack("a", nominal_kwh=0.0)])
    assert s.soc_pct is None
    assert s.soc_subtotal.value is None


def test_unknown_soc_completeness_is_per_figure() -> None:
    """Spec §8: completeness per quantity — current stays complete."""
    s = aggregate([pack("a", soc_pct=None, current_a=3.0), pack("b", current_a=4.0)])
    assert s.soc_pct is None
    assert s.soc_spread_pp is None
    assert s.current_a == 7.0


@pytest.mark.parametrize(
    ("currents", "direction", "total"),
    [
        ([10.0, 12.0], "charging", 22.0),
        ([-10.0, -12.0], "discharging", -22.0),
        ([0.2, -0.1], "idle", 0.1),
        # Opposite directions are named even when the net is ~0.
        ([20.0, -20.0], "mixed", 0.0),
        ([30.0, -5.0, 0.0], "mixed", 25.0),
        # Below-threshold noise in both directions is not "mixed".
        ([0.3, -0.3, 0.4], "idle", 0.4),
        # Individually idle packs can still sum past the threshold.
        ([0.4, 0.4, 0.4], "charging", 1.2),
        ([-0.4, -0.4], "discharging", -0.8),
    ],
)
def test_direction_and_sign(currents: list[float], direction: str, total: float) -> None:
    """DATA-03: + = charging; idle threshold only affects the direction text."""
    s = aggregate([pack(f"p{i}", current_a=c) for i, c in enumerate(currents)])
    assert s.direction == direction
    assert s.current_a == pytest.approx(total)


def test_idle_threshold_never_touches_the_sum() -> None:
    s = aggregate([pack("a", current_a=0.3)], idle_threshold_a=0.5)
    assert s.direction == "idle"
    assert s.current_a == 0.3
    assert aggregate([pack("a", current_a=0.3)], idle_threshold_a=0.1).direction == "charging"


def test_voltage_median_and_bus_sensor() -> None:
    packs = [pack("a", voltage_v=53.0), pack("b", voltage_v=53.4), pack("c", voltage_v=60.0)]
    s = aggregate(packs)
    assert (s.voltage_v, s.voltage_source) == (53.4, "median_of_packs")
    s = aggregate(packs, bus_voltage_v=53.2)
    assert (s.voltage_v, s.voltage_source) == (53.2, "bus_sensor")
    assert s.voltage_subtotal.value == 53.4
    # An explicit bus sensor stays valid while a pack is offline.
    off = [*packs, pack("d", freshness=Freshness.STALE)]
    assert aggregate(off, bus_voltage_v=53.2).voltage_v == 53.2
    assert aggregate(off).voltage_v is None


def test_spread_max_delta_and_max_temp_name_the_pack() -> None:
    s = aggregate([
        pack("a", soc_pct=40.0, cell_delta_mv=4.0, max_probe_temp_c=21.0),
        pack("b", soc_pct=55.0, cell_delta_mv=12.0, max_probe_temp_c=19.5),
        pack("c", soc_pct=47.0, cell_delta_mv=12.0, max_probe_temp_c=None),
    ])
    assert s.soc_spread_pp == 15.0
    # Largest in-pack delta; first pack wins a tie.
    assert (s.max_cell_delta_mv, s.max_cell_delta_pack_id, s.max_cell_delta_pack_name) == (
        12.0, "b", "BMS b")
    # c has no probe reading: the max is only a subtotal 2/3.
    assert s.max_temp_c is None
    assert (s.max_temp_subtotal.value, s.max_temp_subtotal.pack_id,
            s.max_temp_subtotal.packs) == (21.0, "a", "2/3")


def test_alarm_packs() -> None:
    s = aggregate([pack("a", alarm_active=True), pack("b"), pack("c", alarm_active=True)])
    assert s.alarm_packs == 2
    assert aggregate([pack("a")]).alarm_packs == 0
    # Unknown alarm data never reads as "no alarms".
    s = aggregate([pack("a"), pack("b", alarm_active=None)])
    assert s.alarm_packs is None
    assert s.alarm_subtotal.value == 0
    assert s.alarm_subtotal.packs == "1/2"


def test_empty_bank_is_unknown_not_zero() -> None:
    """DATA-01: no expected packs gives unknown figures, not zeros."""
    s = aggregate([])
    assert (s.soc_pct, s.current_a, s.nominal_kwh, s.alarm_packs, s.direction, s.voltage_v) == (
        None, None, None, None, None, None)
    assert (s.packs_current, s.packs_expected) == (0, 0)
    assert s.current_subtotal.packs == "0/0"
    assert s.current_subtotal.pack_id is None


# -- Snapshot from a decoded block ------------------------------------------------


def _live(**kw: Any) -> JkRealtime:
    base = decode_realtime([0] * RT_BLOCK_WORDS)
    return dataclasses.replace(base, **kw)


def test_snapshot_from_live_maps_fields() -> None:
    live = _live(soc_percentage=77, total_current_a=-12.5, total_voltage_v=52.9,
                 cell_count=16, cell_voltage_delta_v=0.007, mos_temp_c=60.0,
                 probe_1_temp_c=21.5, probe_2_temp_c=23.0, charge_enabled=True,
                 discharge_enabled=False, alarm_bits=0x10)
    s = snapshot_from_live(pack_id="p001", name="BMS 0", expected=True, freshness=C, live=live,
                           nominal_kwh=E16, balance_switch=True)
    assert (s.soc_pct, s.current_a, s.voltage_v) == (77.0, -12.5, 52.9)
    assert s.cell_delta_mv == 7.0
    assert s.max_probe_temp_c == 23.0  # MOSFET (60 °C) excluded
    assert (s.charge_on, s.discharge_on, s.balance_on, s.alarm_active) == (True, False, True, True)
    assert s.nominal_kwh == E16


def test_snapshot_without_live_is_all_unknown() -> None:
    s = snapshot_from_live(pack_id="p002", name="BMS 2", expected=True,
                           freshness=Freshness.NEVER, live=None, nominal_kwh=None,
                           balance_switch=None)
    assert all(getattr(s, f) is None for f in (
        "soc_pct", "current_a", "voltage_v", "cell_delta_mv", "max_probe_temp_c",
        "nominal_kwh", "charge_on", "discharge_on", "balance_on", "alarm_active"))


def test_snapshot_without_cells_has_no_delta() -> None:
    s = snapshot_from_live(pack_id="p", name="n", expected=True, freshness=C,
                           live=_live(cell_count=0, cell_voltage_delta_v=0.05),
                           nominal_kwh=None, balance_switch=None)
    assert s.cell_delta_mv is None
    assert s.alarm_active is False


def test_missing_probe_is_never_zero() -> None:
    """Spec §4: an unconnected (0.0) or not-carried probe is not 0 °C."""
    assert max_probe_temp(_live()) is None
    live = _live(probe_1_temp_c=-3.0, probe_3_temp_c=35.0)
    assert max_probe_temp(live) == 35.0
    assert max_probe_temp(live, RT_FIELDS_BEYOND_NATIVE_FRAME) == -3.0


# -- MQTT --------------------------------------------------------------------------


def test_discovery_on_bridge_device() -> None:
    msgs = bank_discovery_messages(discovery_prefix="homeassistant")
    assert [m.payload["unique_id"] for m in msgs if m.payload] == [
        f"jkbms2mqtt_bridge_{e.object_id}" for e in BANK_ENTITIES]
    by_id = {m.payload["unique_id"]: m for m in msgs if m.payload}
    soc = by_id["jkbms2mqtt_bridge_bank_state_of_charge"]
    assert soc.topic == "homeassistant/sensor/jkbms2mqtt_bridge_bank_state_of_charge/config"
    assert soc.payload is not None
    assert soc.payload["device"]["identifiers"] == ["jkbms2mqtt_bridge"]
    assert soc.payload["availability_topic"] == BRIDGE_AVAILABILITY_TOPIC
    assert soc.payload["unit_of_measurement"] == "%"
    assert soc.payload["json_attributes_topic"] == bank_attributes_topic("bank_state_of_charge")
    direction = by_id["jkbms2mqtt_bridge_bank_direction"].payload
    assert direction is not None
    assert direction["options"] == list(DIRECTIONS)
    assert "unit_of_measurement" not in direction
    assert "suggested_display_precision" not in direction
    assert "state_class" not in by_id["jkbms2mqtt_bridge_bank_nominal_energy"].payload  # type: ignore[operator]
    # Entity names slug to the contracted ids sensor.jkbms2mqtt_<object_id>.
    for e in BANK_ENTITIES:
        assert e.name.lower().replace(" ", "_") == e.object_id
    # No DC power in any bank entity (UI-01).
    assert not any(e.unit in {"W", "kW"} for e in BANK_ENTITIES)


def _messages(summary: Any) -> dict[str, str]:
    return dict(bank_state_messages(summary))


def test_state_messages_complete_bank() -> None:
    s = aggregate([pack("a", current_a=10.0, soc_pct=60.0, alarm_active=True),
                   pack("b", current_a=12.25, soc_pct=70.0, cell_delta_mv=9.0)])
    m = _messages(s)
    assert m[bank_state_topic("bank_state_of_charge")] == "65.0"
    assert m[bank_state_topic("bank_current")] == "22.25"
    assert m[bank_state_topic("bank_voltage")] == "53.00"
    assert m[bank_state_topic("bank_soc_spread")] == "10"
    assert m[bank_state_topic("bank_max_cell_delta")] == "9"
    assert m[bank_state_topic("bank_packs_current")] == "2"
    assert m[bank_state_topic("bank_alarm_packs")] == "1"
    assert m[bank_state_topic("bank_direction")] == "charging"
    attrs = json.loads(m[bank_attributes_topic("bank_max_cell_delta")])
    assert attrs["pack_id"] == "b"
    assert attrs["pack_name"] == "BMS b"
    assert attrs["subtotal_packs"] == "2/2"
    assert json.loads(m[bank_attributes_topic("bank_voltage")])["source"] == "median_of_packs"
    assert json.loads(m[bank_attributes_topic("bank_packs_current")]) == {"expected": 2}
    assert len(m) == 2 * len(BANK_ENTITIES)


def test_state_messages_unknown_is_none_with_subtotal() -> None:
    """DATA-02: incomplete totals publish None plus an explicit subtotal."""
    s = aggregate([pack("a", current_a=-4.0), pack("b", freshness=Freshness.STALE)])
    m = _messages(s)
    for e in BANK_ENTITIES:
        if e.object_id not in {"bank_packs_current", "bank_nominal_energy"}:
            assert m[bank_state_topic(e.object_id)] == PAYLOAD_NONE, e.object_id
    attrs = json.loads(m[bank_attributes_topic("bank_current")])
    assert attrs == {"subtotal": -4.0, "subtotal_packs": "1/2"}
    temp = json.loads(m[bank_attributes_topic("bank_max_temperature")])
    assert temp["pack_id"] is None
    assert temp["subtotal_pack_id"] == "a"


# -- Rate limiter -------------------------------------------------------------------


def test_rate_limiter_at_most_once_per_interval() -> None:
    now = [100.0]
    limiter = RateLimiter(5.0, clock=lambda: now[0])
    assert limiter.allow()
    now[0] = 104.9
    assert not limiter.allow()
    now[0] = 105.0
    assert limiter.allow()
    now[0] = 106.0
    assert not limiter.allow()
    assert RateLimiter().allow()  # default clock


# -- Replay of the recorded bank -------------------------------------------------


def _latest_per_pack(path: Any) -> tuple[dict[int, JkRealtime], dict[int, bool]]:
    framer = NativeFramer()
    live: dict[int, JkRealtime] = {}
    balance: dict[int, bool] = {}
    for _, chunk in load_chunks(path):
        for frame in framer.feed(chunk):
            if frame.frame_type == TYPE_STATUS:
                live[frame.address] = decode_realtime(status_registers(frame.data))
            elif frame.frame_type == TYPE_SETTINGS:
                values = settings_values(frame.data)
                balance[frame.address] = next(
                    bool(v) for r, v in values.items() if r.name == "balance_switch")
    return live, balance


@pytest.mark.parametrize("path", [SMOKE, STEADY], ids=["smoke", "steady"])
def test_replay_gives_a_complete_plausible_bank(path: Any) -> None:
    """DATA-02/03 on the recorded bank: 6/6 packs, current = sum of pack currents."""
    live, balance = _latest_per_pack(path)
    assert sorted(live) == list(BANK_ADDRESSES)
    snaps = [
        snapshot_from_live(
            pack_id=f"p{i + 1:03d}", name=f"BMS {addr}", expected=True, freshness=C,
            live=live[addr],
            nominal_kwh=_nominal_kwh(live[addr].nominal_capacity_ah, live[addr].cell_count),
            balance_switch=balance.get(addr),
            missing_fields=RT_FIELDS_BEYOND_NATIVE_FRAME,
        )
        for i, addr in enumerate(BANK_ADDRESSES)
    ]
    s = aggregate(snaps)
    assert (s.packs_current, s.packs_expected) == (6, 6)
    assert s.current_a == pytest.approx(sum(live[a].total_current_a for a in BANK_ADDRESSES))
    assert s.nominal_kwh == pytest.approx(6 * E16, abs=0.01)  # 314 Ah, 16S on every pack
    socs = [live[a].soc_percentage for a in BANK_ADDRESSES]
    assert s.soc_pct == pytest.approx(sum(socs) / 6)  # equal packs: plain mean
    assert s.soc_spread_pp == max(socs) - min(socs)
    assert s.voltage_source == "median_of_packs"
    assert s.voltage_v is not None
    assert 40.0 < s.voltage_v < 60.0
    assert s.max_cell_delta_mv is not None
    assert 0 < s.max_cell_delta_mv < 100
    assert s.max_temp_c is not None
    assert -10 < s.max_temp_c < 60
    assert s.alarm_packs is not None
    assert s.direction in DIRECTIONS
    assert all(snap.balance_on is not None for snap in snaps)
    assert all(sub.packs == "6/6" for sub in (s.soc_subtotal, s.current_subtotal,
                                               s.max_temp_subtotal, s.nominal_subtotal))
    m = _messages(s)
    assert PAYLOAD_NONE not in {m[bank_state_topic(e.object_id)] for e in BANK_ENTITIES}
