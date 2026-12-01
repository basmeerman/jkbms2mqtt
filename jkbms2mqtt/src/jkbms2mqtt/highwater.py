"""Published high-water marks that survive a database restore (PLAN §8, contract C2).

Restoring ``/data/bbc.sqlite3`` from an older snapshot (or from nothing) would
move a ``total_increasing`` lifetime counter backwards in Home Assistant — HA
reads that as a meter reset — and could hand out a ``pack_id`` a second time.
Both are prevented by remembering what the bridge has already published,
*outside* the restorable database:

* ``/config/bbc_highwater.json`` (the add-on's ``addon_config``), rewritten
  atomically and durably (temporary file, flush + ``fsync``, ``os.replace``,
  ``fsync`` of the directory) whenever a published counter or the highest
  allocated pack number grows; and
* the retained MQTT state topics of the counters, read back at the start of
  every session (``learn``), which also covers a ``/config`` restored with the
  database. A retained ``jkbms2mqtt/pack/p<NNN>/...`` counter also proves that
  ``p<NNN>`` was allocated: ``learn`` raises ``max_pack_number`` and the caller
  raises the catalog's next number (``Catalog.raise_next_number``).

Marks of a ``pack_id`` the catalog did not know when they were read
(``forget_unknown``) belong to a pack allocated after the restored snapshot; they
are dropped and never learned again in this process, so they can never floor
the counters of a pack the catalog creates later.

Per pack the four lifetime counters (kWh and Ah, charged and discharged) are
kept with the checkpoint and monitoring start they belonged to; for the bank
its two kWh counters. ``UsagePipeline.apply_high_water`` raises restored
counters that fell short and records the shortfall; ``UsagePublisher`` never
publishes below a mark. ``Catalog`` allocates pack numbers above
``max_pack_number``.

A missing, empty or unreadable file is an empty mark set (logged), never an error:
the retained counters read back at the start of every session cover it.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from jkbms2mqtt.energy import EnergyTotals

logger = logging.getLogger(__name__)

HIGH_WATER_PATH: Final = Path("/config/bbc_highwater.json")
FORMAT_VERSION: Final = 1
PACK_TOPIC_PREFIX: Final = "jkbms2mqtt/pack/"
BANK_TOPIC_PREFIX: Final = "jkbms2mqtt/bank/"
# Published counter object id -> EnergyTotals field.
COUNTER_FIELDS: Final[dict[str, str]] = {
    "charged_energy": "charged_kwh",
    "discharged_energy": "discharged_kwh",
    "charged_capacity": "charged_ah",
    "discharged_capacity": "discharged_ah",
}
ENERGY_FIELDS: Final = tuple(COUNTER_FIELDS.values())
_PACK_ID: Final = re.compile(r"p(\d+)")


def pack_number(pack_id: str) -> int | None:
    """``p007`` -> 7; ``None`` for anything that is not an allocated pack id."""
    match = _PACK_ID.fullmatch(pack_id)
    return None if match is None else int(match.group(1))


@dataclass
class PackMark:
    """The highest published lifetime counters of one pack."""

    values: dict[str, float] = field(default_factory=dict)       # EnergyTotals field -> value
    checkpoint_utc: datetime | None = None
    monitoring_start_utc: datetime | None = None

    def totals(self) -> EnergyTotals:
        return EnergyTotals(**{f: self.values.get(f, 0.0) for f in ENERGY_FIELDS})


def _dt(text: object) -> datetime | None:
    return datetime.fromisoformat(text) if isinstance(text, str) else None


def _iso(when: datetime | None) -> str | None:
    return None if when is None else when.isoformat()


@dataclass
class HighWater:
    """See the module docstring. ``path`` ``None``: in memory only."""

    path: Path | None = None
    packs: dict[str, PackMark] = field(default_factory=dict)
    bank: dict[str, float] = field(default_factory=dict)          # charged_kwh / discharged_kwh
    max_pack_number: int = 0
    dirty: bool = field(default=False, compare=False)
    _write_failed: bool = field(default=False, compare=False, repr=False)
    # Pack ids whose marks were dropped as unknown to the catalog (``forget_unknown``).
    _ignored: set[str] = field(default_factory=set, compare=False, repr=False)

    # -- persistence --------------------------------------------------------------------

    @classmethod
    def load(cls, path: Path | None = HIGH_WATER_PATH) -> HighWater:
        mark = cls(path=path)
        if path is None or not path.exists():
            return mark
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            for pack_id, entry in data.get("packs", {}).items():
                mark.packs[str(pack_id)] = PackMark(
                    values={f: float(entry["values"][f]) for f in ENERGY_FIELDS if f in entry["values"]},
                    checkpoint_utc=_dt(entry.get("checkpoint_utc")),
                    monitoring_start_utc=_dt(entry.get("monitoring_start_utc")),
                )
            mark.bank = {str(k): float(v) for k, v in data.get("bank", {}).items()}
            numbers = [n for n in map(pack_number, mark.packs) if n is not None]
            mark.max_pack_number = max([int(data.get("max_pack_number", 0)), *numbers])
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            logger.warning("high-water: cannot read %s (%s); starting without marks", path, exc)
            return cls(path=path)
        return mark

    def to_json(self) -> dict[str, Any]:
        return {
            "version": FORMAT_VERSION,
            "max_pack_number": self.max_pack_number,
            "bank": dict(sorted(self.bank.items())),
            "packs": {
                pack_id: {
                    "values": dict(sorted(m.values.items())),
                    "checkpoint_utc": _iso(m.checkpoint_utc),
                    "monitoring_start_utc": _iso(m.monitoring_start_utc),
                }
                for pack_id, m in sorted(self.packs.items())
            },
        }

    def save(self) -> bool:
        """Write the marks atomically when they changed; False when not written."""
        if not self.dirty or self.path is None:
            return False
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tmp.open("w", encoding="utf-8") as handle:
                handle.write(json.dumps(self.to_json(), separators=(",", ":")))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
            _fsync_dir(self.path.parent)
        except OSError as exc:
            # Once per process at warning level: it is retried every minute.
            level = logging.DEBUG if self._write_failed else logging.WARNING
            logger.log(level, "high-water: cannot write %s: %s", self.path, exc)
            self._write_failed = True
            return False
        self.dirty = False
        self._write_failed = False
        return True

    # -- observing ----------------------------------------------------------------------

    def observe_pack(self, pack_id: str, values: dict[str, float], *,
                     checkpoint_utc: datetime | None = None,
                     monitoring_start_utc: datetime | None = None) -> None:
        """Published ``values`` (EnergyTotals field -> value) of ``pack_id``: keep the maxima."""
        mark = self.packs.setdefault(pack_id, PackMark())
        for name, value in values.items():
            if value > mark.values.get(name, float("-inf")):
                mark.values[name] = value
                self.dirty = True
                if checkpoint_utc is not None:
                    mark.checkpoint_utc = checkpoint_utc
        if mark.monitoring_start_utc is None and monitoring_start_utc is not None:
            mark.monitoring_start_utc = monitoring_start_utc
            self.dirty = True

    def observe_bank(self, values: dict[str, float]) -> None:
        for name, value in values.items():
            if value > self.bank.get(name, float("-inf")):
                self.bank[name] = value
                self.dirty = True

    def observe_pack_number(self, number: int) -> None:
        """``number`` was allocated (``p<number>``)."""
        if number > self.max_pack_number:
            self.max_pack_number = number
            self.dirty = True

    def forget_unknown(self, known: set[str]) -> list[str]:
        """Drop the marks of pack ids not in ``known`` (the catalog's), for good.

        Such a pack was allocated after the restored snapshot: its number stays
        reserved (``max_pack_number``), and its counters must never floor a pack
        the catalog creates later. Returns the dropped ids.
        """
        dropped = sorted(p for p in self.packs if p not in known)
        for pack_id in dropped:
            number = pack_number(pack_id)
            if number is not None:
                self.observe_pack_number(number)
            del self.packs[pack_id]
            self._ignored.add(pack_id)
            self.dirty = True
        return dropped

    def learn(self, topic: str, payload: str) -> bool:
        """A retained counter state replayed by the broker; True when it was one of ours.

        ``jkbms2mqtt/pack/<pack_id>/<counter>`` and ``jkbms2mqtt/bank/bank_<kWh counter>``.
        A pack counter also raises ``max_pack_number``; one of a pack id dropped by
        ``forget_unknown`` raises only that.
        """
        try:
            value = float(payload)
        except ValueError:
            return False
        if topic.startswith(PACK_TOPIC_PREFIX):
            pack_id, _, object_id = topic.removeprefix(PACK_TOPIC_PREFIX).partition("/")
            name = COUNTER_FIELDS.get(object_id)
            if name is None or not pack_id:
                return False
            number = pack_number(pack_id)
            if number is not None:
                self.observe_pack_number(number)
            if pack_id not in self._ignored:
                self.observe_pack(pack_id, {name: value})
            return True
        object_id = topic.removeprefix(BANK_TOPIC_PREFIX).removeprefix("bank_")
        name = COUNTER_FIELDS.get(object_id)
        if not topic.startswith(BANK_TOPIC_PREFIX) or name not in ("charged_kwh", "discharged_kwh"):
            return False
        assert name is not None
        self.observe_bank({name: value})
        return True


def _fsync_dir(directory: Path) -> None:
    """Make the ``os.replace`` itself durable (POSIX: fsync the directory)."""
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def totals_values(totals: EnergyTotals, fields: tuple[str, ...] = ENERGY_FIELDS) -> dict[str, float]:
    return {f: float(getattr(totals, f)) for f in fields}
