"""The usage and capacity sensors' entity table (contract C8), standard library only.

Split from ``usage_mqtt.py`` so the dashboard generator and ``dashboards/check_entities.py``
can name these entities without importing the MQTT layer, and with it pydantic (issue #24).
``usage_mqtt.py`` publishes exactly these definitions.

Home Assistant derives the entity id from the device name and ``name``: on a pack device
``BMS_0``, ``Capacity estimate`` becomes ``sensor.bms_0_capacity_estimate``; on the bridge
device ``jkbms2mqtt``, ``Bank capacity estimate`` becomes
``sensor.jkbms2mqtt_bank_capacity_estimate``.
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
