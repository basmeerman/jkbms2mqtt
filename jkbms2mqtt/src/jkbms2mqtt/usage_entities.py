"""The usage and capacity sensors' entity table (contract C8), standard library only.

Split from ``usage_mqtt.py`` so the dashboard generator and ``ha-dashboards/check_entities.py``
can name these entities without importing the MQTT layer, and with it pydantic (issue #24).
``usage_mqtt.py`` publishes exactly these definitions.

Per pack these sensors belong to the pack's lasting *identity* (``pack_id``), not to its bus
address: a pack that migrates keeps its lifetime counters, a replacement on the same address
starts its own (spec §8). Each pack identity is an HA device (identifiers
``jkbms2mqtt_pack_<pack_id>``, named after the pack's display name) and every sensor has

* unique id ``jkbms2mqtt_<pack_id>_<object_id>``,
* state topic ``jkbms2mqtt/pack/<pack_id>/<object_id>``,
* entity id ``sensor.jkbms2mqtt_<pack_id>_<object_id>``, given to Home Assistant as the
  discovery option ``default_entity_id``. HA uses it when it first registers the entity;
  afterwards the entity registry keeps the id, so renaming the pack (the device name) never
  changes it. ``default_entity_id`` is read by HA's MQTT ``_init_entity_registry`` since
  2025.10 (home-assistant/core ``homeassistant/components/mqtt/entity.py`` at tag 2025.10.1,
  commit 013346ceadf0fd5586b18224a08e60f1b4b85cdb, and on ``dev`` at
  5a62213f1add4a2f3565221cc10b4ee47cdf516c); the add-on requires HA 2025.10.1.

On the bridge device ``jkbms2mqtt`` HA derives the id from device name and ``name``:
``Bank capacity estimate`` becomes ``sensor.jkbms2mqtt_bank_capacity_estimate``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final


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


PACK_TOPIC_PREFIX: Final = "jkbms2mqtt/pack"


def pack_unique_id(pack_id: str, object_id: str) -> str:
    return f"jkbms2mqtt_{pack_id}_{object_id}"


def pack_entity_id(pack_id: str, object_id: str) -> str:
    """The entity id of a pack identity's usage/capacity sensor (``default_entity_id``)."""
    return f"sensor.{pack_unique_id(pack_id, object_id)}"


def pack_state_topic(pack_id: str, object_id: str) -> str:
    return f"{PACK_TOPIC_PREFIX}/{pack_id}/{object_id}"


def pack_device_identifier(pack_id: str) -> str:
    return f"jkbms2mqtt_pack_{pack_id}"
