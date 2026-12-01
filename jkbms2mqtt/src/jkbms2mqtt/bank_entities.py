"""The bank sensors' entity table (contract C3), standard library only.

Split from ``bank.py`` so the dashboard generator can name the bank entities
without importing the MQTT layer, and with it pydantic (issue #24). ``bank.py``
imports them from here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

Direction = Literal["charging", "discharging", "idle", "mixed"]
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
