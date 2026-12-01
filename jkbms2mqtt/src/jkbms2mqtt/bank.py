"""Bank aggregation (Battery Bank Compact spec v1.3 §9, contract C3) — pure.

Turns one ``PackSnapshot`` per catalog pack into a ``BankSummary`` and renders
that as Home Assistant sensors on the bridge device. No I/O: the caller feeds
snapshots, publishes the returned ``(topic, payload)`` pairs and supplies the
clock of the ``RateLimiter``.

Rules (spec §9, acceptance DATA-02 / DATA-03):

- Only packs that are *expected* and whose data is *current* contribute.
- A complete bank figure needs every expected pack to contribute to that
  figure. Otherwise the figure is ``None`` and a ``Subtotal`` over the packs
  that did contribute carries ``n_contributing / n_expected``: an offline
  pack never silently leaves the denominator.
- Completeness is decided per figure (spec §8): a pack whose SoC is unknown
  still contributes its current.
- Bank SoC = ``sum(SoC_i * E_i) / sum(E_i)`` with ``E_i`` the nominal energy;
  a pack without a nominal energy makes the weighted SoC unknown (never an
  equal weighting by stealth).
- Current sign: + = charging, - = discharging. The current is a plain sum; the
  idle threshold only decides the ``direction`` text.
- The nominal bank energy is configuration metadata, so it counts every
  expected pack, current or not.
"""

from __future__ import annotations

import json
import statistics
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import Enum, unique
from typing import Any, Final, Literal

from jkbms2mqtt.entities import BRIDGE_DEVICE_ID
from jkbms2mqtt.mqtt import (
    BRIDGE_AVAILABILITY_TOPIC,
    PAYLOAD_NONE,
    DiscoveryMessage,
    bridge_device_info,
)
from jkbms2mqtt.protocol.jk_modbus import JkRealtime


@unique
class PackFreshness(str, Enum):
    """Freshness of a pack's data.

    Same values as ``catalog.Freshness`` (contract C1), which is built in
    parallel; to be unified with it once both land.
    """

    CURRENT = "current"
    STALE = "stale"
    NOT_SEEN = "not_seen"
    NEVER = "never"


Direction = Literal["charging", "discharging", "idle", "mixed"]
VoltageSource = Literal["bus_sensor", "median_of_packs"]

DEFAULT_IDLE_THRESHOLD_A: Final = 0.5
# Nominal LFP cell voltage (decision B1).
LFP_NOMINAL_CELL_V: Final = 3.2


@dataclass(frozen=True, slots=True)
class PackSnapshot:
    """What the bank needs from one pack. ``None`` = not known."""

    pack_id: str
    name: str
    expected: bool
    freshness: PackFreshness
    soc_pct: float | None
    current_a: float | None
    voltage_v: float | None
    cell_delta_mv: float | None
    max_probe_temp_c: float | None   # external probes only, never the MOSFET
    nominal_kwh: float | None
    charge_on: bool | None           # charge MOSFET state
    discharge_on: bool | None        # discharge MOSFET state
    balance_on: bool | None          # balance *switch* setting, not balancing activity
    alarm_active: bool | None


@dataclass(frozen=True, slots=True)
class Subtotal:
    """A figure over the packs that contributed, with its coverage."""

    value: float | int | str | None
    n_contributing: int
    n_expected: int
    pack_id: str | None = None
    pack_name: str | None = None

    @property
    def packs(self) -> str:
        """Coverage as shown to the user, e.g. ``5/6``."""
        return f"{self.n_contributing}/{self.n_expected}"


@dataclass(frozen=True, slots=True)
class BankSummary:
    """Complete bank figures (``None`` unless every expected pack contributed),
    each with the subtotal over the packs that did."""

    soc_pct: float | None
    current_a: float | None
    voltage_v: float | None
    voltage_source: VoltageSource | None
    soc_spread_pp: float | None
    max_cell_delta_mv: float | None
    max_cell_delta_pack_id: str | None
    max_cell_delta_pack_name: str | None
    max_temp_c: float | None
    max_temp_pack_id: str | None
    max_temp_pack_name: str | None
    nominal_kwh: float | None
    packs_current: int
    packs_expected: int
    alarm_packs: int | None
    direction: Direction | None

    soc_subtotal: Subtotal
    current_subtotal: Subtotal
    voltage_subtotal: Subtotal          # always the median of contributing packs
    soc_spread_subtotal: Subtotal
    max_cell_delta_subtotal: Subtotal
    max_temp_subtotal: Subtotal
    nominal_subtotal: Subtotal
    alarm_subtotal: Subtotal
    direction_subtotal: Subtotal


# -- Snapshot from a decoded status block --------------------------------------------

_PROBE_FIELDS: Final = (
    "probe_1_temp_c", "probe_2_temp_c", "probe_3_temp_c", "probe_4_temp_c", "probe_5_temp_c",
)


def nominal_energy_kwh(nominal_ah: float | None, cell_count: int | None) -> float | None:
    """``nominal Ah x cell_count x 3.2 V / 1000`` (decision B1), ``None`` if unknown.

    Catalog (C1) owns the persisted nominal; this helper is the same formula
    for callers that only hold a live block.
    """
    if not nominal_ah or not cell_count or nominal_ah <= 0 or cell_count <= 0:
        return None
    return nominal_ah * cell_count * LFP_NOMINAL_CELL_V / 1000.0


def max_probe_temp(live: JkRealtime, missing_fields: frozenset[str] = frozenset()) -> float | None:
    """Highest external probe temperature, or ``None`` if no probe has a value.

    The MOSFET sensor is never included. Probes named in ``missing_fields``
    (the source did not carry them, e.g. ``RT_FIELDS_BEYOND_NATIVE_FRAME`` in
    passive listening) are skipped. An unconnected probe reads exactly 0.0
    (``scripts/captures/BMS_1_sweep.txt``: probes 3-5 = 0.0 on a pack with two
    probes), and the BMS exposes no verified "probe present" flag, so an exact
    0.0 is treated as "no reading" rather than shown as 0 °C.
    """
    temps = [
        float(getattr(live, f)) for f in _PROBE_FIELDS
        if f not in missing_fields and getattr(live, f) != 0.0
    ]
    return max(temps) if temps else None


def snapshot_from_live(
    *,
    pack_id: str,
    name: str,
    expected: bool,
    freshness: PackFreshness,
    live: JkRealtime | None,
    nominal_kwh: float | None,
    balance_switch: bool | None,
    missing_fields: frozenset[str] = frozenset(),
) -> PackSnapshot:
    """Build a ``PackSnapshot`` from the latest decoded status block.

    ``live`` is ``None`` when no status block was ever received.
    ``balance_switch`` is the ``balance_switch`` setting (settings frame /
    settings read), ``None`` if not received: Balance means the switch, not
    balancing activity (spec §4). Charge/Discharge are the MOSFET states from
    the status block. ``nominal_kwh`` comes from the catalog (C1).
    """
    if live is None:
        return PackSnapshot(
            pack_id=pack_id, name=name, expected=expected, freshness=freshness,
            soc_pct=None, current_a=None, voltage_v=None, cell_delta_mv=None,
            max_probe_temp_c=None, nominal_kwh=nominal_kwh, charge_on=None,
            discharge_on=None, balance_on=balance_switch, alarm_active=None,
        )
    return PackSnapshot(
        pack_id=pack_id,
        name=name,
        expected=expected,
        freshness=freshness,
        soc_pct=float(live.soc_percentage),
        current_a=live.total_current_a,
        voltage_v=live.total_voltage_v,
        # Without present cells the decoder falls back to a register value we
        # cannot attribute to cells; a delta over no cells is unknown.
        cell_delta_mv=round(live.cell_voltage_delta_v * 1000.0, 3) if live.cell_count else None,
        max_probe_temp_c=max_probe_temp(live, missing_fields),
        nominal_kwh=nominal_kwh,
        charge_on=live.charge_enabled,
        discharge_on=live.discharge_enabled,
        balance_on=balance_switch,
        alarm_active=live.alarm_bits != 0,
    )


# -- Aggregation -------------------------------------------------------------------


def _direction(currents: Sequence[float], idle_threshold_a: float) -> Direction | None:
    if not currents:
        return None
    charging = any(c > idle_threshold_a for c in currents)
    discharging = any(c < -idle_threshold_a for c in currents)
    if charging and discharging:
        return "mixed"
    net = sum(currents)
    if net > idle_threshold_a:
        return "charging"
    if net < -idle_threshold_a:
        return "discharging"
    return "idle"


def _argmax(pairs: Sequence[tuple[PackSnapshot, float]]) -> tuple[PackSnapshot, float] | None:
    """The pack with the highest value; the first one on a tie (input order)."""
    best: tuple[PackSnapshot, float] | None = None
    for pair in pairs:
        if best is None or pair[1] > best[1]:
            best = pair
    return best


def _values(packs: Sequence[PackSnapshot], getter: Callable[[PackSnapshot], float | None]
            ) -> list[tuple[PackSnapshot, float]]:
    out: list[tuple[PackSnapshot, float]] = []
    for p in packs:
        v = getter(p)
        if v is not None:
            out.append((p, v))
    return out


def aggregate(
    packs: Iterable[PackSnapshot],
    *,
    bus_voltage_v: float | None = None,
    idle_threshold_a: float = DEFAULT_IDLE_THRESHOLD_A,
) -> BankSummary:
    """Bank figures per spec §9 (see the module docstring for the rules)."""
    expected = [p for p in packs if p.expected]
    m = len(expected)
    contributing = [p for p in expected if p.freshness is PackFreshness.CURRENT]

    def complete(n: int) -> bool:
        return m > 0 and n == m

    def sub(value: float | int | str | None, n: int,
            pack: PackSnapshot | None = None) -> Subtotal:
        return Subtotal(
            value=value, n_contributing=n, n_expected=m,
            pack_id=pack.pack_id if pack else None,
            pack_name=pack.name if pack else None,
        )

    # State of charge, weighted by nominal energy.
    soc_pairs: list[tuple[float, float]] = []
    for p in contributing:
        if p.soc_pct is not None and p.nominal_kwh is not None and p.nominal_kwh > 0:
            soc_pairs.append((p.soc_pct, p.nominal_kwh))
    weight = sum(w for _, w in soc_pairs)
    soc_sub = sum(s * w for s, w in soc_pairs) / weight if soc_pairs else None
    soc_subtotal = sub(soc_sub, len(soc_pairs))

    # Current: plain sum, sign + = charging.
    currents = _values(contributing, lambda p: p.current_a)
    current_sub = sum(v for _, v in currents) if currents else None
    current_subtotal = sub(current_sub, len(currents))

    # Voltage: explicit bus sensor, else the median of pack voltages.
    voltages = _values(contributing, lambda p: p.voltage_v)
    median_v = statistics.median(v for _, v in voltages) if voltages else None
    voltage_subtotal = sub(median_v, len(voltages))
    voltage_v: float | None
    voltage_source: VoltageSource | None
    if bus_voltage_v is not None:
        voltage_v, voltage_source = bus_voltage_v, "bus_sensor"
    elif complete(len(voltages)):
        voltage_v, voltage_source = median_v, "median_of_packs"
    else:
        voltage_v, voltage_source = None, None

    # SoC spread: highest minus lowest pack SoC, in percentage points.
    socs = _values(contributing, lambda p: p.soc_pct)
    spread_sub = (max(v for _, v in socs) - min(v for _, v in socs)) if socs else None
    spread_subtotal = sub(spread_sub, len(socs))

    # Largest in-pack cell delta, and highest external probe temperature.
    deltas = _values(contributing, lambda p: p.cell_delta_mv)
    best_delta = _argmax(deltas)
    delta_subtotal = sub(best_delta[1] if best_delta else None, len(deltas),
                         best_delta[0] if best_delta else None)
    temps = _values(contributing, lambda p: p.max_probe_temp_c)
    best_temp = _argmax(temps)
    temp_subtotal = sub(best_temp[1] if best_temp else None, len(temps),
                        best_temp[0] if best_temp else None)

    # Nominal energy: metadata, so every expected pack counts, current or not.
    nominals = _values(expected, lambda p: p.nominal_kwh)
    nominal_subtotal = sub(sum(v for _, v in nominals) if nominals else None, len(nominals))

    # Packs with an active BMS alarm.
    alarms = [p.alarm_active for p in contributing if p.alarm_active is not None]
    alarm_subtotal = sub(sum(1 for a in alarms if a) if alarms else None, len(alarms))

    direction = _direction([v for _, v in currents], idle_threshold_a)
    direction_subtotal = sub(direction, len(currents))

    def total(s: Subtotal) -> Any:
        return s.value if complete(s.n_contributing) else None

    delta_done = complete(delta_subtotal.n_contributing)
    temp_done = complete(temp_subtotal.n_contributing)
    return BankSummary(
        soc_pct=total(soc_subtotal),
        current_a=total(current_subtotal),
        voltage_v=voltage_v,
        voltage_source=voltage_source,
        soc_spread_pp=total(spread_subtotal),
        max_cell_delta_mv=total(delta_subtotal),
        max_cell_delta_pack_id=delta_subtotal.pack_id if delta_done else None,
        max_cell_delta_pack_name=delta_subtotal.pack_name if delta_done else None,
        max_temp_c=total(temp_subtotal),
        max_temp_pack_id=temp_subtotal.pack_id if temp_done else None,
        max_temp_pack_name=temp_subtotal.pack_name if temp_done else None,
        nominal_kwh=total(nominal_subtotal),
        packs_current=len(contributing),
        packs_expected=m,
        alarm_packs=total(alarm_subtotal),
        direction=total(direction_subtotal),
        soc_subtotal=soc_subtotal,
        current_subtotal=current_subtotal,
        voltage_subtotal=voltage_subtotal,
        soc_spread_subtotal=spread_subtotal,
        max_cell_delta_subtotal=delta_subtotal,
        max_temp_subtotal=temp_subtotal,
        nominal_subtotal=nominal_subtotal,
        alarm_subtotal=alarm_subtotal,
        direction_subtotal=direction_subtotal,
    )


# -- Home Assistant entities on the bridge device ---------------------------------------

BANK_TOPIC_PREFIX: Final = "jkbms2mqtt/bank"
DIRECTIONS: Final[tuple[Direction, ...]] = ("charging", "discharging", "idle", "mixed")


@dataclass(frozen=True, slots=True)
class BankEntity:
    """One bank sensor. ``name`` is chosen so HA derives the entity id
    ``sensor.jkbms2mqtt_<object_id>`` from the bridge device name."""

    object_id: str
    name: str
    unit: str | None
    device_class: str | None
    state_class: str | None
    decimals: int | None
    icon: str | None = None


BANK_ENTITIES: Final[tuple[BankEntity, ...]] = (
    BankEntity("bank_state_of_charge", "Bank state of charge", "%", "battery", "measurement", 1),
    BankEntity("bank_current", "Bank current", "A", "current", "measurement", 2),
    BankEntity("bank_voltage", "Bank voltage", "V", "voltage", "measurement", 2),
    BankEntity("bank_soc_spread", "Bank SoC spread", "pp", None, "measurement", 0,
               "mdi:arrow-expand-vertical"),
    BankEntity("bank_max_cell_delta", "Bank max cell delta", "mV", "voltage", "measurement", 0),
    BankEntity("bank_max_temperature", "Bank max temperature", "°C", "temperature",
               "measurement", 1),
    # Nominal reference, not a measurement: no state_class, so HA keeps no statistics.
    BankEntity("bank_nominal_energy", "Bank nominal energy", "kWh", "energy_storage", None, 2),
    BankEntity("bank_packs_current", "Bank packs current", None, None, "measurement", 0,
               "mdi:battery-sync"),
    BankEntity("bank_alarm_packs", "Bank alarm packs", None, None, "measurement", 0,
               "mdi:battery-alert"),
    BankEntity("bank_direction", "Bank direction", None, "enum", None, None,
               "mdi:swap-vertical"),
)


def bank_state_topic(object_id: str) -> str:
    return f"{BANK_TOPIC_PREFIX}/{object_id}"


def bank_attributes_topic(object_id: str) -> str:
    return f"{BANK_TOPIC_PREFIX}/{object_id}/attributes"


def _unique_id(object_id: str) -> str:
    return f"{BRIDGE_DEVICE_ID}_{object_id}"


def bank_discovery_messages(*, discovery_prefix: str) -> list[DiscoveryMessage]:
    """Retained discovery configs for the bank sensors (bridge device)."""
    out: list[DiscoveryMessage] = []
    for e in BANK_ENTITIES:
        payload: dict[str, Any] = {
            "name": e.name,
            "state_topic": bank_state_topic(e.object_id),
            "json_attributes_topic": bank_attributes_topic(e.object_id),
            "unique_id": _unique_id(e.object_id),
            "device": bridge_device_info(),
            "availability_topic": BRIDGE_AVAILABILITY_TOPIC,
        }
        if e.unit is not None:
            payload["unit_of_measurement"] = e.unit
        if e.device_class is not None:
            payload["device_class"] = e.device_class
        if e.device_class == "enum":
            payload["options"] = list(DIRECTIONS)
        if e.state_class is not None:
            payload["state_class"] = e.state_class
        if e.decimals is not None:
            payload["suggested_display_precision"] = e.decimals
        if e.icon is not None:
            payload["icon"] = e.icon
        out.append(DiscoveryMessage(
            topic=f"{discovery_prefix}/sensor/{_unique_id(e.object_id)}/config",
            payload=payload,
        ))
    return out


def _payload(value: float | int | str | None, decimals: int | None) -> str:
    """State payload; unknown is ``None``, which HA turns into ``unknown``."""
    if value is None:
        return PAYLOAD_NONE
    if isinstance(value, str):
        return value
    if isinstance(value, int) or decimals is None:
        return str(value)
    return f"{value:.{decimals}f}"


def _sub_attrs(s: Subtotal) -> dict[str, Any]:
    return {"subtotal": s.value, "subtotal_packs": s.packs}


def bank_state_messages(summary: BankSummary) -> list[tuple[str, str]]:
    """``(topic, payload)`` for every bank sensor and its JSON attributes.

    Not retained (contract C3): a restarted Home Assistant shows ``unknown``
    until the next publish, never a stale bank figure.
    """
    s = summary
    rows: dict[str, tuple[float | int | str | None, dict[str, Any]]] = {
        "bank_state_of_charge": (s.soc_pct, _sub_attrs(s.soc_subtotal)),
        "bank_current": (s.current_a, _sub_attrs(s.current_subtotal)),
        "bank_voltage": (s.voltage_v, {"source": s.voltage_source,
                                       **_sub_attrs(s.voltage_subtotal)}),
        "bank_soc_spread": (s.soc_spread_pp, _sub_attrs(s.soc_spread_subtotal)),
        "bank_max_cell_delta": (s.max_cell_delta_mv, {
            "pack_id": s.max_cell_delta_pack_id, "pack_name": s.max_cell_delta_pack_name,
            **_sub_attrs(s.max_cell_delta_subtotal),
            "subtotal_pack_id": s.max_cell_delta_subtotal.pack_id,
            "subtotal_pack_name": s.max_cell_delta_subtotal.pack_name,
        }),
        "bank_max_temperature": (s.max_temp_c, {
            "pack_id": s.max_temp_pack_id, "pack_name": s.max_temp_pack_name,
            **_sub_attrs(s.max_temp_subtotal),
            "subtotal_pack_id": s.max_temp_subtotal.pack_id,
            "subtotal_pack_name": s.max_temp_subtotal.pack_name,
        }),
        "bank_nominal_energy": (s.nominal_kwh, _sub_attrs(s.nominal_subtotal)),
        "bank_packs_current": (s.packs_current, {"expected": s.packs_expected}),
        "bank_alarm_packs": (s.alarm_packs, _sub_attrs(s.alarm_subtotal)),
        "bank_direction": (s.direction, _sub_attrs(s.direction_subtotal)),
    }
    out: list[tuple[str, str]] = []
    for e in BANK_ENTITIES:
        value, attrs = rows[e.object_id]
        out.append((bank_state_topic(e.object_id), _payload(value, e.decimals)))
        out.append((bank_attributes_topic(e.object_id),
                    json.dumps(attrs, separators=(",", ":"), ensure_ascii=False)))
    return out


# -- Rate limiting ----------------------------------------------------------------

BANK_PUBLISH_INTERVAL_S: Final = 5.0


class RateLimiter:
    """Allows at most one event per ``min_interval_s`` on an injectable clock.

    ``allow()`` returns True and records the time when the interval since the
    last allowed event has passed (or none was allowed yet).
    """

    def __init__(self, min_interval_s: float = BANK_PUBLISH_INTERVAL_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._interval = min_interval_s
        self._clock = clock
        self._last: float | None = None

    def allow(self) -> bool:
        now = self._clock()
        if self._last is not None and now - self._last < self._interval:
            return False
        self._last = now
        return True
