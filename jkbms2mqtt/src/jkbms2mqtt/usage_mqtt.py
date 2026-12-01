"""Usage and capacity on MQTT (contract C8), per pack and for the bank.

Per pack, on its ``BMS_<addr>`` device (entity ids ``sensor.bms_<addr>_<object id>``):
lifetime ``charged_energy`` / ``discharged_energy`` (kWh) and ``charged_capacity`` /
``discharged_capacity`` (Ah) — retained, ``total_increasing``, the checkpointed counters, at most
once a minute; ``usage_24h`` — not retained, once a minute, with attributes; and
``capacity_estimate`` — retained, on change, with bounded attributes.

On the bridge device: ``bank_charged_energy``, ``bank_discharged_energy``, ``bank_usage_24h``
and ``bank_capacity_estimate`` (entity ids ``sensor.jkbms2mqtt_bank_<x>``).

These entities follow the bridge's availability only: a lifetime counter or an old capacity
result stays valid while its pack is offline (spec §8). A pack's entities are published while
it holds a bus binding; ``UsagePublisher`` is rebuilt per MQTT session.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final

from jkbms2mqtt.catalog import Catalog
from jkbms2mqtt.energy import EnergyTotals
from jkbms2mqtt.entities import BRIDGE_DEVICE_ID
from jkbms2mqtt.mqtt import (
    BRIDGE_AVAILABILITY_TOPIC,
    PAYLOAD_NONE,
    DiscoveryMessage,
    bridge_device_info,
    pack_device_info,
    render,
)
from jkbms2mqtt.usage import UsagePipeline

PublishFn = Callable[[str, str, int, bool], Awaitable[None]]
"""``(topic, payload, qos, retain) -> None``."""

BANK_TOPIC_PREFIX: Final = "jkbms2mqtt/bank"


@dataclass(frozen=True, slots=True)
class UsageEntity:
    object_id: str
    name: str
    unit: str
    device_class: str | None
    state_class: str | None
    decimals: int
    attributes: bool
    icon: str | None = None


PACK_USAGE_ENTITIES: Final[tuple[UsageEntity, ...]] = (
    UsageEntity("charged_energy", "Charged energy", "kWh", "energy", "total_increasing", 3, False),
    UsageEntity("discharged_energy", "Discharged energy", "kWh", "energy", "total_increasing", 3,
                False),
    UsageEntity("charged_capacity", "Charged capacity", "Ah", None, "total_increasing", 2, False,
                "mdi:battery-arrow-up"),
    UsageEntity("discharged_capacity", "Discharged capacity", "Ah", None, "total_increasing", 2,
                False, "mdi:battery-arrow-down"),
    # A rolling window, not a meter: energy without a state class keeps no statistics.
    UsageEntity("usage_24h", "Usage 24h", "kWh", "energy", None, 3, True, "mdi:history"),
    UsageEntity("capacity_estimate", "Capacity estimate", "kWh", "energy_storage", None, 2, True,
                "mdi:battery-heart-variant"),
)

BANK_USAGE_ENTITIES: Final[tuple[UsageEntity, ...]] = (
    UsageEntity("bank_charged_energy", "Bank charged energy", "kWh", "energy", "total_increasing",
                3, False),
    UsageEntity("bank_discharged_energy", "Bank discharged energy", "kWh", "energy",
                "total_increasing", 3, False),
    UsageEntity("bank_usage_24h", "Bank usage 24h", "kWh", "energy", None, 3, True, "mdi:history"),
    UsageEntity("bank_capacity_estimate", "Bank capacity estimate", "kWh", "energy_storage", None,
                2, True, "mdi:battery-heart-variant"),
)


def pack_topic(bms_name: str, object_id: str) -> str:
    return f"{bms_name}/{object_id}"


def bank_topic(object_id: str) -> str:
    return f"{BANK_TOPIC_PREFIX}/{object_id}"


def _discovery(entity: UsageEntity, *, unique_id: str, state_topic: str, device: dict[str, Any],
               discovery_prefix: str) -> DiscoveryMessage:
    payload: dict[str, Any] = {
        "name": entity.name,
        "state_topic": state_topic,
        "unique_id": unique_id,
        "device": device,
        "availability_topic": BRIDGE_AVAILABILITY_TOPIC,
        "unit_of_measurement": entity.unit,
        "suggested_display_precision": entity.decimals,
    }
    if entity.attributes:
        payload["json_attributes_topic"] = f"{state_topic}/attributes"
    if entity.device_class is not None:
        payload["device_class"] = entity.device_class
    if entity.state_class is not None:
        payload["state_class"] = entity.state_class
    if entity.icon is not None:
        payload["icon"] = entity.icon
    return DiscoveryMessage(topic=f"{discovery_prefix}/sensor/{unique_id}/config", payload=payload)


def pack_usage_discovery(bms_name: str, *, discovery_prefix: str) -> list[DiscoveryMessage]:
    return [
        _discovery(e, unique_id=f"{bms_name}_device_{e.object_id}",
                   state_topic=pack_topic(bms_name, e.object_id),
                   device=pack_device_info(bms_name), discovery_prefix=discovery_prefix)
        for e in PACK_USAGE_ENTITIES
    ]


def bank_usage_discovery(*, discovery_prefix: str) -> list[DiscoveryMessage]:
    return [
        _discovery(e, unique_id=f"{BRIDGE_DEVICE_ID}_{e.object_id}", state_topic=bank_topic(e.object_id),
                   device=bridge_device_info(), discovery_prefix=discovery_prefix)
        for e in BANK_USAGE_ENTITIES
    ]


def _value(value: float | None, decimals: int) -> str:
    return PAYLOAD_NONE if value is None else f"{value:.{decimals}f}"


def _attrs(attrs: dict[str, Any]) -> str:
    return json.dumps(attrs, separators=(",", ":"), ensure_ascii=False)


def counter_messages(prefix: str, totals: EnergyTotals, *, capacity: bool) -> list[tuple[str, str]]:
    """``(topic, payload)`` of the lifetime counters below ``prefix``."""
    out = [
        (f"{prefix}charged_energy", _value(totals.charged_kwh, 3)),
        (f"{prefix}discharged_energy", _value(totals.discharged_kwh, 3)),
    ]
    if capacity:
        out += [
            (f"{prefix}charged_capacity", _value(totals.charged_ah, 2)),
            (f"{prefix}discharged_capacity", _value(totals.discharged_ah, 2)),
        ]
    return out


@dataclass
class UsagePublisher:
    """Keeps the broker in step with the usage pipeline for one MQTT session.

    ``flush`` is called every second; it publishes the counters and the 24 h usage once per
    UTC minute, and a capacity estimate whenever its payload changed.
    """

    pipeline: UsagePipeline
    catalog: Catalog
    publish: PublishFn
    discovery_prefix: str

    _announced: set[str] = field(default_factory=set, init=False)
    _bank_announced: bool = field(default=False, init=False)
    _minute: datetime | None = field(default=None, init=False)
    _version: int | None = field(default=None, init=False)
    _retained: dict[str, str] = field(default_factory=dict, init=False)

    def resend_all(self) -> None:
        self._announced.clear()
        self._bank_announced = False
        self._minute = None
        self._version = None
        self._retained.clear()

    def bound_packs(self) -> list[tuple[str, str]]:
        """``(pack_id, bms_name)`` of every pack that holds a bus binding."""
        out = []
        for pack in self.catalog.packs():
            bound = self.catalog.pack_at(pack.bus_address)
            if bound is not None and bound.pack_id == pack.pack_id:
                out.append((pack.pack_id, pack.bms_name))
        return out

    async def _retain(self, topic: str, payload: str) -> None:
        if self._retained.get(topic) != payload:
            await self.publish(topic, payload, 1, True)
            self._retained[topic] = payload

    async def flush(self) -> None:
        packs = self.bound_packs()
        for _, bms_name in packs:
            if bms_name not in self._announced:
                for message in pack_usage_discovery(bms_name, discovery_prefix=self.discovery_prefix):
                    topic, payload = render(message)
                    await self.publish(topic, payload.decode(), 1, True)
                self._announced.add(bms_name)
        if not self._bank_announced:
            for message in bank_usage_discovery(discovery_prefix=self.discovery_prefix):
                topic, payload = render(message)
                await self.publish(topic, payload.decode(), 1, True)
            self._bank_announced = True

        now = self.catalog.now_utc()
        minute = now.replace(second=0, microsecond=0)
        new_minute = minute != self._minute
        if new_minute:
            self._minute = minute
            await self._publish_usage(packs, now)
        if new_minute or self.pipeline.version != self._version:
            self._version = self.pipeline.version
            await self._publish_capacity(packs)

    async def _publish_usage(self, packs: list[tuple[str, str]], now: datetime) -> None:
        for pack_id, bms_name in packs:
            totals = self.pipeline.counters(pack_id)
            if totals is not None:
                for topic, payload in counter_messages(f"{bms_name}/", totals, capacity=True):
                    await self._retain(topic, payload)
            usage = self.pipeline.usage_24h(pack_id, now)
            topic = pack_topic(bms_name, "usage_24h")
            await self.publish(topic, _value(usage.discharged_kwh, 3), 0, False)
            await self.publish(f"{topic}/attributes", _attrs(usage.attributes()), 0, False)
        for topic, payload in counter_messages(f"{BANK_TOPIC_PREFIX}/bank_", self.pipeline.bank_persisted,
                                               capacity=False):
            await self._retain(topic, payload)
        bank = self.pipeline.bank_usage_24h(now)
        topic = bank_topic("bank_usage_24h")
        await self.publish(topic, _value(bank.discharged_kwh, 3), 0, False)
        await self.publish(f"{topic}/attributes", _attrs(bank.attributes()), 0, False)

    async def _publish_capacity(self, packs: list[tuple[str, str]]) -> None:
        for pack_id, bms_name in packs:
            state, attrs = self.pipeline.pack_capacity(pack_id)
            topic = pack_topic(bms_name, "capacity_estimate")
            await self._retain(f"{topic}/attributes", _attrs(attrs))
            await self._retain(topic, _value(state, 2))
        state, attrs = self.pipeline.bank_capacity()
        topic = bank_topic("bank_capacity_estimate")
        await self._retain(f"{topic}/attributes", _attrs(attrs))
        await self._retain(topic, _value(state, 2))
