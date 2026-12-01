"""The bank sensors live: latest reading per pack in, bank figures on MQTT out (contract C3).

- ``LiveTracker`` (one per process) is a catalog sample sink keeping the latest decoded status
  block of every pack, plus the ``balance_switch`` setting from the settings frame / read
  (``on_settings``). With the catalog's freshness and nominal energy it yields one
  ``bank.PackSnapshot`` per catalog pack.
- ``BankPublisher`` (one per MQTT session) announces the bank sensors' discovery once and
  publishes their state at most once per ``BANK_PUBLISH_INTERVAL_S``, not retained.

Both topologies feed the tracker identically; passive listening skips the probes a native
status frame does not carry.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field

from jkbms2mqtt.bank import (
    BankSummary,
    PackSnapshot,
    RateLimiter,
    aggregate,
    bank_discovery_messages,
    bank_state_messages,
    snapshot_from_live,
)
from jkbms2mqtt.catalog import Catalog, PackSample
from jkbms2mqtt.mqtt import render
from jkbms2mqtt.protocol.jk_modbus import JkRealtime
from jkbms2mqtt.protocol.jk_settings import RegisterDef

PublishFn = Callable[[str, str, int, bool], Awaitable[None]]
"""``(topic, payload, qos, retain) -> None``."""

SettingsHook = Callable[[int, Mapping[RegisterDef, float | bool]], None]
"""``(bus address, decoded settings)``: called by the listener / runners on every settings read."""

BALANCE_SWITCH = "balance_switch"


class LiveTracker:
    """Latest reading and balance switch per pack (see the module docstring)."""

    def __init__(self, catalog: Catalog, *, missing_fields: frozenset[str] = frozenset()) -> None:
        self.catalog = catalog
        self.missing_fields = missing_fields
        self._live: dict[str, JkRealtime] = {}
        self._balance: dict[str, bool] = {}

    def attach(self) -> Callable[[], None]:
        return self.catalog.add_sample_sink(self.on_sample)

    def on_sample(self, sample: PackSample) -> None:
        self._live[sample.pack_id] = sample.live

    def on_settings(self, address: int, values: Mapping[RegisterDef, float | bool]) -> None:
        pack = self.catalog.pack_at(address)
        if pack is None:
            return
        for register, value in values.items():
            if register.name == BALANCE_SWITCH:
                self._balance[pack.pack_id] = bool(value)

    def snapshots(self, now: float) -> list[PackSnapshot]:
        out = []
        for pack in self.catalog.packs():
            nominal = self.catalog.nominal(pack.pack_id)
            out.append(snapshot_from_live(
                pack_id=pack.pack_id,
                name=pack.name,
                expected=pack.expected,
                freshness=self.catalog.freshness(pack.pack_id, now),
                live=self._live.get(pack.pack_id),
                nominal_kwh=None if nominal is None else nominal.energy_kwh,
                balance_switch=self._balance.get(pack.pack_id),
                missing_fields=self.missing_fields,
            ))
        return out

    def summary(self, now: float) -> BankSummary:
        return aggregate(self.snapshots(now))


@dataclass
class BankPublisher:
    """Bank sensors for one MQTT session (contract C3)."""

    tracker: LiveTracker
    publish: PublishFn
    discovery_prefix: str
    monotonic: Callable[[], float] = time.monotonic

    _announced: bool = field(default=False, init=False)
    limiter: RateLimiter = field(init=False)

    def __post_init__(self) -> None:
        self.limiter = RateLimiter(clock=self.monotonic)

    def resend_all(self) -> None:
        """Home Assistant restarted: discovery again, and the state right away."""
        self._announced = False
        self.limiter = RateLimiter(clock=self.monotonic)

    async def flush(self) -> None:
        if not self._announced:
            for message in bank_discovery_messages(discovery_prefix=self.discovery_prefix):
                topic, config = render(message)
                await self.publish(topic, config.decode(), 1, True)
            self._announced = True
        if not self.limiter.allow():
            return
        for topic, payload in bank_state_messages(self.tracker.summary(self.monotonic())):
            await self.publish(topic, payload, 0, False)
