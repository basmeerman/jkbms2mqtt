"""Usage and capacity on MQTT (contract C8), per pack identity and for the bank.

Per pack, on the pack *identity's* device (``usage_entities`` module docstring: unique id
``jkbms2mqtt_<pack_id>_<object id>``, state topic ``jkbms2mqtt/pack/<pack_id>/<object id>``,
entity id ``sensor.jkbms2mqtt_<pack_id>_<object id>``): lifetime ``charged_energy`` /
``discharged_energy`` (kWh) and ``charged_capacity`` / ``discharged_capacity`` (Ah) — retained,
``total_increasing``, the checkpointed counters, at most once a minute; ``usage_24h`` — not
retained, once a minute, with attributes; and ``capacity_estimate`` — retained, on change, with
bounded attributes. Keyed by ``pack_id``, a migrated pack keeps its counters and a replacement
starts its own: Home Assistant never sees one meter jump between two physical packs.

On the bridge device: ``bank_charged_energy``, ``bank_discharged_energy``, ``bank_usage_24h``
and ``bank_capacity_estimate`` (entity ids ``sensor.jkbms2mqtt_bank_<x>``).

These entities follow the bridge's availability only: a lifetime counter or an old capacity
result stays valid while its pack is offline (spec §8). Every pack that is expected or archived
is published; a pack that is merely *not expected* (its address left an explicit ``bms_ids``)
is not announced again. ``UsagePublisher`` is rebuilt per MQTT session.

A counter is never published below its high-water mark (``highwater.py``), and every value
published raises the mark, which is saved outside the restorable database. When the stored
usage could not be read no counter is published at all.

Earlier 3.0 development builds published these sensors per bus address
(``<bms_name>_device_<object id>``, state ``<bms_name>/<object id>``). Each session clears
those retained discovery configs and states for every binding the catalog knows, closed ones
included, so no address-keyed copy survives a migration or replacement.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final

from jkbms2mqtt.catalog import Catalog, Pack
from jkbms2mqtt.entities import BRIDGE_DEVICE_ID
from jkbms2mqtt.highwater import COUNTER_FIELDS, HighWater, totals_values
from jkbms2mqtt.mqtt import (
    BRIDGE_AVAILABILITY_TOPIC,
    PAYLOAD_NONE,
    DiscoveryMessage,
    bridge_device_info,
    render,
)
from jkbms2mqtt.usage import UsagePipeline
from jkbms2mqtt.usage_entities import (
    BANK_USAGE_ENTITIES,
    PACK_USAGE_ENTITIES,
    UsageEntity,
    pack_device_identifier,
    pack_entity_id,
    pack_state_topic,
    pack_unique_id,
)

PublishFn = Callable[[str, str, int, bool], Awaitable[None]]
"""``(topic, payload, qos, retain) -> None``."""

BANK_TOPIC_PREFIX: Final = "jkbms2mqtt/bank"
# Retained state topics of the address-keyed development builds (see the module docstring).
_LEGACY_RETAINED: Final = ("charged_energy", "discharged_energy", "charged_capacity",
                           "discharged_capacity", "capacity_estimate", "capacity_estimate/attributes")
_DECIMALS: Final = {e.object_id: e.decimals for e in PACK_USAGE_ENTITIES}


def bank_topic(object_id: str) -> str:
    return f"{BANK_TOPIC_PREFIX}/{object_id}"


def _discovery(entity: UsageEntity, *, unique_id: str, state_topic: str, device: dict[str, Any],
               discovery_prefix: str, default_entity_id: str | None = None) -> DiscoveryMessage:
    payload: dict[str, Any] = {
        "name": entity.name,
        "state_topic": state_topic,
        "unique_id": unique_id,
        "device": device,
        "availability_topic": BRIDGE_AVAILABILITY_TOPIC,
        "unit_of_measurement": entity.unit,
        "suggested_display_precision": entity.decimals,
    }
    if default_entity_id is not None:
        payload["default_entity_id"] = default_entity_id
    if entity.attributes:
        payload["json_attributes_topic"] = f"{state_topic}/attributes"
    if entity.device_class is not None:
        payload["device_class"] = entity.device_class
    if entity.state_class is not None:
        payload["state_class"] = entity.state_class
    if entity.icon is not None:
        payload["icon"] = entity.icon
    return DiscoveryMessage(topic=f"{discovery_prefix}/sensor/{unique_id}/config", payload=payload)


def pack_identity_device(pack_id: str, name: str) -> dict[str, Any]:
    """The HA device of one pack identity, named after the pack's display name."""
    return {
        "identifiers": [pack_device_identifier(pack_id)],
        "name": name,
        "manufacturer": "jkbms2mqtt",
        "model": "Battery pack (lasting identity)",
        "via_device": BRIDGE_DEVICE_ID,
    }


def pack_usage_discovery(pack_id: str, name: str, *, discovery_prefix: str) -> list[DiscoveryMessage]:
    device = pack_identity_device(pack_id, name)
    return [
        _discovery(e, unique_id=pack_unique_id(pack_id, e.object_id),
                   state_topic=pack_state_topic(pack_id, e.object_id), device=device,
                   discovery_prefix=discovery_prefix,
                   default_entity_id=pack_entity_id(pack_id, e.object_id))
        for e in PACK_USAGE_ENTITIES
    ]


def legacy_removals(bms_name: str, *, discovery_prefix: str) -> list[tuple[str, str]]:
    """``(topic, "")`` clearing the address-keyed copies of one binding (module docstring)."""
    out = [(f"{discovery_prefix}/sensor/{bms_name}_device_{e.object_id}/config", "")
           for e in PACK_USAGE_ENTITIES]
    out += [(f"{bms_name}/{suffix}", "") for suffix in _LEGACY_RETAINED]
    return out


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


def _floored(values: dict[str, float], marks: dict[str, float]) -> dict[str, float]:
    return {f: max(v, marks.get(f, v)) for f, v in values.items()}


async def _save_in_thread(marks: HighWater) -> None:
    await asyncio.to_thread(marks.save)


@dataclass
class UsagePublisher:
    """Keeps the broker in step with the usage pipeline for one MQTT session.

    ``flush`` is called every second; it publishes the counters and the 24 h usage once per
    UTC minute, and a capacity estimate whenever its payload changed. A coalesced
    configuration change is settled by the process-wide ``app.usage_loop``, not here: it
    must settle during a broker outage too.
    """

    pipeline: UsagePipeline
    catalog: Catalog
    publish: PublishFn
    discovery_prefix: str
    high_water: HighWater = field(default_factory=HighWater)
    save_high_water: Callable[[HighWater], Awaitable[None]] = _save_in_thread

    _announced: dict[str, str] = field(default_factory=dict, init=False)   # pack_id -> name
    _legacy_cleared: set[str] = field(default_factory=set, init=False)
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

    def published_packs(self) -> list[Pack]:
        """Expected and archived packs, in display order; not the merely not-expected ones."""
        return [p for p in self.catalog.packs() if p.expected or p.archived]

    async def _retain(self, topic: str, payload: str) -> None:
        if self._retained.get(topic) != payload:
            await self.publish(topic, payload, 1, True)
            self._retained[topic] = payload

    async def _clear_legacy(self) -> None:
        for binding in self.catalog.bindings():
            if binding.bms_name in self._legacy_cleared:
                continue
            for topic, payload in legacy_removals(binding.bms_name, discovery_prefix=self.discovery_prefix):
                await self.publish(topic, payload, 1, True)
            self._legacy_cleared.add(binding.bms_name)

    async def flush(self) -> None:
        await self._clear_legacy()
        packs = self.published_packs()
        for pack in packs:
            if self._announced.get(pack.pack_id) != pack.name:
                for message in pack_usage_discovery(pack.pack_id, pack.name,
                                                    discovery_prefix=self.discovery_prefix):
                    topic, payload = render(message)
                    await self.publish(topic, payload.decode(), 1, True)
                self._announced[pack.pack_id] = pack.name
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

    async def _publish_counters(self, packs: list[Pack]) -> None:
        marks = self.high_water
        for pack in packs:
            totals = self.pipeline.counters(pack.pack_id)
            if totals is None:
                continue
            mark = marks.packs.get(pack.pack_id)
            values = _floored(totals_values(totals), {} if mark is None else mark.values)
            for object_id, name in COUNTER_FIELDS.items():
                await self._retain(pack_state_topic(pack.pack_id, object_id),
                                   _value(values[name], _DECIMALS[object_id]))
            marks.observe_pack(pack.pack_id, values,
                               checkpoint_utc=self.pipeline.checkpoint_utc(pack.pack_id),
                               monitoring_start_utc=self.pipeline.monitoring_since(pack.pack_id))
        bank = self.pipeline.bank_counters()
        if bank is not None:
            values = _floored(totals_values(bank, ("charged_kwh", "discharged_kwh")), marks.bank)
            await self._retain(bank_topic("bank_charged_energy"), _value(values["charged_kwh"], 3))
            await self._retain(bank_topic("bank_discharged_energy"), _value(values["discharged_kwh"], 3))
            marks.observe_bank(values)
        if marks.dirty:
            await self.save_high_water(marks)

    async def _publish_usage(self, packs: list[Pack], now: datetime) -> None:
        await self._publish_counters(packs)
        for pack in packs:
            usage = self.pipeline.usage_24h(pack.pack_id, now)
            topic = pack_state_topic(pack.pack_id, "usage_24h")
            await self.publish(topic, _value(usage.discharged_kwh, 3), 0, False)
            await self.publish(f"{topic}/attributes", _attrs(usage.attributes()), 0, False)
        bank = self.pipeline.bank_usage_24h(now)
        topic = bank_topic("bank_usage_24h")
        await self.publish(topic, _value(bank.discharged_kwh, 3), 0, False)
        await self.publish(f"{topic}/attributes", _attrs(bank.attributes()), 0, False)

    async def _publish_capacity(self, packs: list[Pack]) -> None:
        for pack in packs:
            state, attrs = self.pipeline.pack_capacity(pack.pack_id)
            topic = pack_state_topic(pack.pack_id, "capacity_estimate")
            await self._retain(f"{topic}/attributes", _attrs(attrs))
            await self._retain(topic, _value(state, 2))
        state, attrs = self.pipeline.bank_capacity()
        topic = bank_topic("bank_capacity_estimate")
        await self._retain(f"{topic}/attributes", _attrs(attrs))
        await self._retain(topic, _value(state, 2))
