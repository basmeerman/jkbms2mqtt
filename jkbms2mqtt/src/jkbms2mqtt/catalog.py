"""Pack catalog: lasting pack identity, bus bindings and freshness (contract C1).

The transport set (which packs get discovery, ``FORGET_AFTER_S``) may drop a
silent pack; the catalog never does. A pack gets an opaque ``pack_id``
(``p001``, ``p002``, …) when it is first confirmed, keeps it for life, and is
tied to a bus address by a *binding* with a validity interval. A bus address is
no proof of physical identity (spec §8), so a new pack on an old address only
gets a new identity through an explicit action (``register_replacement``), and
an address change keeps the identity through ``migrate``.

Installation order (spec §2): a pack's default ``sort_key`` is its bus address
at creation (the master, address 0, first). On a fresh install the packs heard
within the first ``discovery_window_s`` (≈ two native bus cycles in passive
listening) are created together, ``pack_id`` ascending with the address, so the
order never depends on which pack's frame happened to arrive first.

``bms_name`` follows the current ``bms_name_prefix``: an open binding made under
another prefix is closed and re-opened under the new name at start (same
``pack_id``). With an explicit address list (``restrict_expected``) a pack
whose address is not listed is *not expected*: not archived, history kept,
out of the bank totals.

Pure: no I/O, clocks injected. ``store.py`` persists ``CatalogState``; the
MQTT glue is in ``catalog_mqtt.py``.
"""

from __future__ import annotations

import logging
import statistics
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import Enum, unique
from typing import TYPE_CHECKING, Any, Literal

from jkbms2mqtt.config import MAX_BUS_ADDRESS

if TYPE_CHECKING:
    from jkbms2mqtt.config import Settings
    from jkbms2mqtt.protocol.jk_modbus import JkRealtime

logger = logging.getLogger(__name__)

MANIFEST_SCHEMA_VERSION = 1

# Cycle time T of a JK master's native bus, measured on a six-pack bank on
# 2026-11-30: median 4.84 s (4.74-4.94 s), the same for every pack (PLAN §2).
PASSIVE_SEED_CYCLE_S = 4.84
# T is the median of this many recent intervals ...
CYCLE_WINDOW = 20
# ... once at least this many exist; until then the seed is used.
CYCLE_MIN_INTERVALS = 5
# "Not seen for a long time" after max(NOT_SEEN_MIN_S, NOT_SEEN_CYCLES · T).
NOT_SEEN_MIN_S = 300.0
NOT_SEEN_CYCLES = 10
# Energy integration treats a sample spacing above GAP_CYCLES · T as a gap.
GAP_CYCLES = 3
# Active polling: a pack is stale after this many cycles without a good
# read, or after stale_after_s, whichever is longer (see stale_after_s()).
ACTIVE_STALE_CYCLES = 3
# LFP nominal cell voltage (decision B1).
LFP_NOMINAL_CELL_V = 3.2
# A fresh install creates the packs heard within this many cycles together,
# in ascending address order (passive listening; see the module docstring).
DISCOVERY_WINDOW_CYCLES = 2
MAX_NAME_LEN = 64

Role = Literal["master", "slave"]
Source = Literal["passive", "active", "bluetooth"]


@unique
class Freshness(str, Enum):
    CURRENT = "current"     # data newer than stale_after
    STALE = "stale"         # older than stale_after, younger than not_seen_after
    NOT_SEEN = "not_seen"   # older than max(300 s, 10·T)  (UI: "Not seen for a long time")
    NEVER = "never"


@unique
class CatalogEvent(str, Enum):
    """What changed, for ``Catalog.subscribe`` callbacks."""

    STRUCTURE = "structure"   # identity, binding, name, archive, nominal, serial: persist
    FRESHNESS = "freshness"   # a pack's freshness changed (seen by ``tick``)


class CatalogError(ValueError):
    """An action the catalog refuses; the message is meant for the log."""


@dataclass(frozen=True)
class Pack:
    pack_id: str            # "p001", … allocated once, never reused
    name: str               # display name, default f"{prefix} {bus_address}"
    bus_address: int        # current (or last) binding's address
    bms_name: str           # f"{prefix}_{bus_address}" — MQTT/HA naming of that binding
    role: Role              # master ⇔ bus_address == 0
    expected: bool          # counts in bank totals / denominators
    archived: bool          # removed from the active bank, history kept
    created_utc: datetime
    serial: str | None      # evidence only (active polling)
    sort_key: int           # stable display order


@dataclass(frozen=True)
class Nominal:
    """Nominal reference of a pack, as configured in its BMS (decision B1)."""

    capacity_ah: float
    voltage_v: float
    energy_kwh: float
    source: str = "bms"


# -- persisted state ----------------------------------------------------------------


@dataclass(frozen=True)
class PackRecord:
    """Everything the store keeps about one pack."""

    pack_id: str
    name: str
    created_utc: datetime
    sort_key: int
    expected: bool = True
    archived: bool = False
    serial: str | None = None
    identity_conflict: bool = False
    conflict_serial: str | None = None
    cell_count: int | None = None
    nominal_capacity_ah: float | None = None
    last_seen_utc: datetime | None = None
    cycle_s: float | None = None


@dataclass(frozen=True)
class Binding:
    """Pack ``pack_id`` answers at ``bus_address`` from ``valid_from_utc`` until ``valid_to_utc``."""

    binding_id: int
    pack_id: str
    bus_address: int
    bms_name: str
    valid_from_utc: datetime
    valid_to_utc: datetime | None
    reason: str


@dataclass(frozen=True)
class CatalogState:
    packs: tuple[PackRecord, ...] = ()
    bindings: tuple[Binding, ...] = ()
    next_pack_number: int = 1
    seeded: bool = False


@dataclass(frozen=True)
class PackSample:
    """One good real-time reading, handed to sample sinks (energy integration)."""

    pack_id: str
    address: int
    t_mono: float
    t_utc: datetime
    live: JkRealtime
    source: Source
    cycle_s: float


SampleSink = Callable[[PackSample], None]
Subscriber = Callable[[CatalogEvent], None]


@dataclass
class _Runtime:
    """Per-pack, in-process only."""

    last_seen_mono: float | None = None
    # False for a time restored from the store: data of an earlier process is
    # never current (a restart is a gap), at best stale.
    seen_this_process: bool = False
    last_sample_mono: float | None = None
    intervals: deque[float] = field(default_factory=lambda: deque(maxlen=CYCLE_WINDOW))
    freshness: Freshness | None = None


def nominal_of(record: PackRecord) -> Nominal | None:
    """BMS-configured nominal capacity and LFP voltage; ``None`` when either is unknown."""
    if not record.nominal_capacity_ah or not record.cell_count:
        return None
    voltage = record.cell_count * LFP_NOMINAL_CELL_V
    return Nominal(
        capacity_ah=record.nominal_capacity_ah,
        voltage_v=round(voltage, 3),
        energy_kwh=round(record.nominal_capacity_ah * voltage / 1000, 3),
    )


def _iso(when: datetime | None) -> str | None:
    if when is None:
        return None
    return when.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class Catalog:
    """The lasting set of packs; see the module docstring."""

    def __init__(
        self,
        state: CatalogState | None = None,
        *,
        source: Source = "passive",
        bms_name_prefix: str = "BMS",
        stale_after_s: float = 15.0,
        seed_cycle_s: float = PASSIVE_SEED_CYCLE_S,
        monotonic: Callable[[], float],
        utc: Callable[[], datetime] = lambda: datetime.now(UTC),
        min_next_pack_number: int = 1,
        discovery_window_s: float = 0.0,
    ) -> None:
        state = state or CatalogState()
        self.source: Source = source
        self.prefix = bms_name_prefix
        self.stale_after_setting = stale_after_s
        self.seed_cycle_s = seed_cycle_s
        self._monotonic = monotonic
        self._utc = utc
        self._records: dict[str, PackRecord] = {p.pack_id: p for p in state.packs}
        self._bindings: list[Binding] = list(state.bindings)
        # Never below a number allocated before: ``min_next_pack_number`` comes from
        # outside the restorable database, so restoring an older snapshot cannot
        # hand out a pack_id again (``highwater.py``).
        self._next_number = max(
            [state.next_pack_number, min_next_pack_number,
             *(_number(p) + 1 for p in self._records)]
        )
        self._discovery_window_s = discovery_window_s
        self._deferred: dict[int, float] = {}
        self._window_end: float | None = None
        self._configured: frozenset[int] | None = None
        self._seeded = state.seeded
        self._runtime: dict[str, _Runtime] = {}
        self._subscribers: list[Subscriber] = []
        self._sinks: list[SampleSink] = []
        now_mono, now_utc = monotonic(), utc()
        for record in self._records.values():
            runtime = self._rt(record.pack_id)
            if record.last_seen_utc is not None:
                age = max(0.0, (now_utc - record.last_seen_utc).total_seconds())
                runtime.last_seen_mono = now_mono - age
        self._follow_prefix()

    @classmethod
    def for_settings(
        cls,
        settings: Settings,
        state: CatalogState | None = None,
        *,
        monotonic: Callable[[], float],
        utc: Callable[[], datetime] = lambda: datetime.now(UTC),
        min_next_pack_number: int = 1,
    ) -> Catalog:
        passive = settings.passive
        if settings.bluetooth:
            # Pushed frames like passive listening, at the gateway's own rate.
            return cls(
                state,
                source="bluetooth",
                bms_name_prefix=settings.bms_name_prefix,
                stale_after_s=settings.ble_frame_stale_s,
                seed_cycle_s=PASSIVE_SEED_CYCLE_S,
                monotonic=monotonic,
                utc=utc,
                min_next_pack_number=min_next_pack_number,
            )
        return cls(
            state,
            source="passive" if passive else "active",
            bms_name_prefix=settings.bms_name_prefix,
            stale_after_s=settings.stale_after_s,
            seed_cycle_s=PASSIVE_SEED_CYCLE_S if passive else settings.poll_interval_s,
            monotonic=monotonic,
            utc=utc,
            min_next_pack_number=min_next_pack_number,
            # Active polling reads the packs in ascending address order anyway.
            discovery_window_s=DISCOVERY_WINDOW_CYCLES * PASSIVE_SEED_CYCLE_S if passive else 0.0,
        )

    # -- reading ---------------------------------------------------------------------

    def state(self) -> CatalogState:
        """Everything to persist, with the live last-seen time and cycle folded in."""
        packs = []
        for record in self._sorted_records():
            packs.append(replace(record, cycle_s=self.cycle_s(record.pack_id)))
        return CatalogState(
            packs=tuple(packs),
            bindings=tuple(self._bindings),
            next_pack_number=self._next_number,
            seeded=self._seeded,
        )

    def packs(self) -> tuple[Pack, ...]:
        """Every pack ever known, archived included, in display order."""
        return tuple(self._pack(r) for r in self._sorted_records())

    def pack(self, pack_id: str) -> Pack:
        return self._pack(self._record(pack_id))

    def record(self, pack_id: str) -> PackRecord:
        return self._record(pack_id)

    def pack_at(self, address: int) -> Pack | None:
        """The pack currently bound to ``address``, if any."""
        binding = self._open_binding_at(address)
        return None if binding is None else self.pack(binding.pack_id)

    def bindings(self) -> tuple[Binding, ...]:
        return tuple(self._bindings)

    def nominal(self, pack_id: str) -> Nominal | None:
        return nominal_of(self._record(pack_id))

    def cycle_s(self, pack_id: str) -> float:
        """T: median of the recent intervals between good readings, else the seed."""
        runtime = self._rt(pack_id)
        if len(runtime.intervals) >= CYCLE_MIN_INTERVALS:
            return statistics.median(runtime.intervals)
        stored = self._record(pack_id).cycle_s
        return stored if stored else self.seed_cycle_s

    def stale_after_s(self, pack_id: str) -> float:
        """Age at which a pack's data stops being current.

        Passive listening and bluetooth: the configured setting. Active polling:
        at least ``ACTIVE_STALE_CYCLES`` cycles, because the poll interval
        (up to 60 s) may exceed the passive-only ``stale_after_s``.
        """
        if self.source != "active":
            return self.stale_after_setting
        return max(self.stale_after_setting, ACTIVE_STALE_CYCLES * self.cycle_s(pack_id))

    def not_seen_after_s(self, pack_id: str) -> float:
        return max(NOT_SEEN_MIN_S, NOT_SEEN_CYCLES * self.cycle_s(pack_id))

    def gap_limit_s(self, pack_id: str) -> float:
        """Largest sample spacing energy integration may bridge (3·T)."""
        return GAP_CYCLES * self.cycle_s(pack_id)

    def freshness(self, pack_id: str, now: float) -> Freshness:
        """Freshness of a pack's data at monotonic time ``now``."""
        runtime = self._rt(pack_id)
        if runtime.last_seen_mono is None:
            return Freshness.NEVER
        age = now - runtime.last_seen_mono
        if age > self.not_seen_after_s(pack_id):
            return Freshness.NOT_SEEN
        if runtime.seen_this_process and age <= self.stale_after_s(pack_id):
            return Freshness.CURRENT
        return Freshness.STALE

    def now_utc(self) -> datetime:
        return self._utc()

    def now_mono(self) -> float:
        return self._monotonic()

    def last_seen_utc(self, pack_id: str) -> datetime | None:
        return self._record(pack_id).last_seen_utc

    # -- subscriptions -----------------------------------------------------------------

    def subscribe(self, callback: Subscriber) -> Callable[[], None]:
        """Call ``callback`` on every change; returns the unsubscribe function."""
        self._subscribers.append(callback)
        return lambda: self._subscribers.remove(callback)

    def add_sample_sink(self, sink: SampleSink) -> Callable[[], None]:
        """Hand every good reading to ``sink`` (the energy integrator's hook)."""
        self._sinks.append(sink)
        return lambda: self._sinks.remove(sink)

    def _notify(self, event: CatalogEvent) -> None:
        for callback in list(self._subscribers):
            callback(event)

    def raise_next_number(self, number: int) -> bool:
        """Allocate no pack number below ``number`` from now on; True when it rose.

        For numbers learned after construction (retained counters of a pack
        allocated after the restored snapshot, ``highwater.py``). Not a structural
        change: the caller records the mark, the periodic save the catalog.
        """
        if number <= self._next_number:
            return False
        logger.info("catalog: next pack number raised from %d to %d", self._next_number, number)
        self._next_number = number
        return True

    # -- input from the bus ------------------------------------------------------------

    def seed(self, addresses: Iterable[int]) -> None:
        """First start of 3.0: every remembered / listed address becomes a pack."""
        if self._seeded:
            return
        for address in sorted(set(addresses)):
            self._ensure_bound(address, reason="seeded")
        self._seeded = True
        self._notify(CatalogEvent.STRUCTURE)

    def confirm(self, address: int, *, defer: bool = True) -> Pack | None:
        """``address`` is confirmed as a pack: its bound pack, created if new.

        ``None`` while a fresh install's discovery window holds the creation
        back (module docstring); its readings are ignored until then. A pack
        known before any traffic (``defer=False``: listed or remembered) is
        created at once.
        """
        if defer and self._defer(address):
            return None
        pack_id, created = self._ensure_bound(address, reason="discovered")
        if created:
            logger.info("catalog: new pack %s at bus address %d", pack_id, address)
            self._notify(CatalogEvent.STRUCTURE)
        return self.pack(pack_id)

    def _defer(self, address: int) -> bool:
        """True while ``address`` waits for the end of the discovery window."""
        if self._open_binding_at(address) is not None:
            return False
        if self._discovery_window_s <= 0 or self._records:
            return False
        _check_address(address)
        now = self._monotonic()
        if self._window_end is None:
            self._window_end = now + self._discovery_window_s
        self._deferred.setdefault(address, now)
        return not self._settle_discovery(now)

    def _settle_discovery(self, now: float) -> bool:
        """At the end of the window: create the packs heard, ascending address."""
        if self._window_end is None or now < self._window_end:
            return False
        addresses, self._deferred, self._window_end = sorted(self._deferred), {}, None
        for address in addresses:
            pack_id = self._create(address, reason="discovered")
            logger.info("catalog: new pack %s at bus address %d", pack_id, address)
        self._notify(CatalogEvent.STRUCTURE)
        return True

    def read_failed(self, address: int) -> None:
        """Active polling: a read of ``address`` failed.

        The next interval between good readings spans the failed attempt, so
        it is no cycle time: T stays the interval between *consecutive*
        successful polls and cannot grow while reads fail (which would widen
        stale and the 3·T gap limit).
        """
        binding = self._open_binding_at(address)
        if binding is not None:
            self._rt(binding.pack_id).last_sample_mono = None

    def restrict_expected(self, addresses: Iterable[int]) -> None:
        """Only packs bound to ``addresses`` are expected (an explicit ``bms_ids``).

        Others become not expected — not archived, history kept — and become
        expected again when their address is listed again.
        """
        self._configured = frozenset(addresses)
        changed = False
        for pack_id, record in list(self._records.items()):
            want = self._expected_value(pack_id, archived=record.archived)
            if record.expected != want:
                self._records[pack_id] = replace(record, expected=want)
                logger.info("catalog: %s %s", pack_id,
                            "expected again" if want else "not expected: its address is not in bms_ids")
                changed = True
        if changed:
            self._notify(CatalogEvent.STRUCTURE)

    def _expected_value(self, pack_id: str, *, archived: bool) -> bool:
        if archived:
            return False
        if self._configured is None:
            return True
        binding = self._open_binding_of(pack_id)
        return binding is not None and binding.bus_address in self._configured

    def _follow_prefix(self) -> None:
        """Re-open every binding named under another ``bms_name_prefix`` (same pack_id)."""
        now = self._utc()
        for binding in list(self._bindings):
            name = f"{self.prefix}_{binding.bus_address}"
            if binding.valid_to_utc is None and binding.bms_name != name:
                self._close(binding, now)
                self._bind(binding.pack_id, binding.bus_address, now, reason="prefix")
                logger.info("catalog: %s is now %s (bms_name_prefix changed)", binding.pack_id, name)

    def seen(self, address: int, t_mono: float, t_utc: datetime) -> None:
        """Any valid frame / read from ``address``: refreshes its last-seen time."""
        self._settle_discovery(t_mono)
        binding = self._open_binding_at(address)
        if binding is None:
            return
        runtime = self._rt(binding.pack_id)
        runtime.last_seen_mono = t_mono
        runtime.seen_this_process = True
        record = self._records[binding.pack_id]
        self._records[binding.pack_id] = replace(record, last_seen_utc=t_utc)

    def on_sample(self, address: int, t_mono: float, t_utc: datetime, live: JkRealtime) -> None:
        """A good real-time reading from ``address``.

        Updates last-seen, the cycle time T and the nominal reference, then
        hands the reading to the sample sinks — unless the binding has an
        identity conflict, which stops energy integration for it.
        """
        self._settle_discovery(t_mono)
        binding = self._open_binding_at(address)
        if binding is None:
            logger.debug("catalog: sample from unbound address %d ignored", address)
            return
        pack_id = binding.pack_id
        runtime = self._rt(pack_id)
        if runtime.last_sample_mono is not None and t_mono > runtime.last_sample_mono:
            runtime.intervals.append(t_mono - runtime.last_sample_mono)
        runtime.last_sample_mono = t_mono
        self.seen(address, t_mono, t_utc)
        record = self._records[pack_id]
        cell_count = live.cell_count or record.cell_count
        nominal_ah = live.nominal_capacity_ah or record.nominal_capacity_ah
        if (cell_count, nominal_ah) != (record.cell_count, record.nominal_capacity_ah):
            self._records[pack_id] = replace(
                record, cell_count=cell_count, nominal_capacity_ah=nominal_ah
            )
            self._notify(CatalogEvent.STRUCTURE)
        if self._records[pack_id].identity_conflict:
            return
        sample = PackSample(
            pack_id=pack_id, address=address, t_mono=t_mono, t_utc=t_utc, live=live,
            source=self.source, cycle_s=self.cycle_s(pack_id),
        )
        for sink in list(self._sinks):
            sink(sample)

    def observe_serial(self, address: int, serial: str) -> None:
        """A serial number read by active polling: identity evidence, never merged.

        The first serial is stored. A different one on the same binding is an
        identity conflict: logged, shown in the manifest, and energy is no
        longer integrated for the binding until the user acts
        (``register_replacement`` or ``migrate``). Reading the stored serial
        again clears the conflict.
        """
        serial = serial.strip()
        binding = self._open_binding_at(address)
        if not serial or binding is None:
            return
        record = self._records[binding.pack_id]
        if record.serial is None:
            self._records[record.pack_id] = replace(record, serial=serial)
        elif serial == record.serial:
            if not record.identity_conflict:
                return
            logger.info("catalog: %s reports its own serial again; conflict cleared", record.pack_id)
            self._records[record.pack_id] = replace(
                record, identity_conflict=False, conflict_serial=None
            )
        else:
            if record.identity_conflict and record.conflict_serial == serial:
                return
            logger.warning(
                "catalog: bus address %d reports serial %r, but %s has serial %r. "
                "Energy is no longer counted for it. If the pack was replaced, "
                "register the replacement; if it moved, migrate it",
                address, serial, record.pack_id, record.serial,
            )
            self._records[record.pack_id] = replace(
                record, identity_conflict=True, conflict_serial=serial
            )
        self._notify(CatalogEvent.STRUCTURE)

    def tick(self, now: float) -> bool:
        """Re-evaluate freshness; notify (and return True) when any pack changed."""
        self._settle_discovery(now)
        changed = False
        for pack_id in self._records:
            runtime = self._rt(pack_id)
            freshness = self.freshness(pack_id, now)
            if freshness is not runtime.freshness:
                runtime.freshness = freshness
                changed = True
        if changed:
            self._notify(CatalogEvent.FRESHNESS)
        return changed

    # -- user actions (B4) ---------------------------------------------------------------

    def rename(self, pack_id: str, name: str) -> None:
        name = name.strip()
        if not name or len(name) > MAX_NAME_LEN:
            raise CatalogError(f"a pack name must be 1-{MAX_NAME_LEN} characters")
        record = self._record(pack_id)
        if record.name != name:
            self._records[pack_id] = replace(record, name=name)
            self._notify(CatalogEvent.STRUCTURE)

    def archive(self, pack_id: str) -> None:
        """Take a pack out of the active bank; its history and binding stay."""
        self._set_archived(pack_id, archived=True)

    def unarchive(self, pack_id: str) -> None:
        self._set_archived(pack_id, archived=False)

    def register_replacement(self, bus_address: int) -> Pack:
        """A new physical pack at ``bus_address``: archive the old, start a new identity."""
        _check_address(bus_address)
        now = self._utc()
        old = self._open_binding_at(bus_address)
        if old is not None:
            self._close(old, now)
            self._records[old.pack_id] = replace(
                self._records[old.pack_id], archived=True, expected=False
            )
        pack_id = self._create(bus_address, reason="replacement")
        logger.info(
            "catalog: %s registered as replacement at bus address %d%s",
            pack_id, bus_address, "" if old is None else f" (archived {old.pack_id})",
        )
        self._notify(CatalogEvent.STRUCTURE)
        return self.pack(pack_id)

    def migrate(self, pack_id: str, new_address: int) -> None:
        """The same physical pack now answers at ``new_address``.

        Refused while another, not archived, pack is bound there: archive that
        one first (the bridge creates a pack for an address it hears, so a
        moved pack usually shows up as a new one before it is migrated).
        """
        _check_address(new_address)
        record = self._record(pack_id)
        current = self._open_binding_of(pack_id)
        if current is not None and current.bus_address == new_address:
            return
        occupant = self._open_binding_at(new_address)
        if occupant is not None and not self._records[occupant.pack_id].archived:
            raise CatalogError(
                f"bus address {new_address} belongs to {occupant.pack_id}; archive it first"
            )
        now = self._utc()
        if occupant is not None:
            self._close(occupant, now)
        if current is not None:
            self._close(current, now)
        self._bind(record.pack_id, new_address, now, reason="migrated")
        self._records[pack_id] = replace(
            self._records[pack_id],
            expected=self._expected_value(pack_id, archived=self._records[pack_id].archived),
        )
        logger.info("catalog: %s migrated to bus address %d", pack_id, new_address)
        self._notify(CatalogEvent.STRUCTURE)

    # -- helpers --------------------------------------------------------------------------

    def _set_archived(self, pack_id: str, *, archived: bool) -> None:
        record = self._record(pack_id)
        if record.archived is archived:
            return
        self._records[pack_id] = replace(
            record, archived=archived, expected=self._expected_value(pack_id, archived=archived)
        )
        logger.info("catalog: %s %s", pack_id, "archived" if archived else "unarchived")
        self._notify(CatalogEvent.STRUCTURE)

    def _record(self, pack_id: str) -> PackRecord:
        try:
            return self._records[pack_id]
        except KeyError:
            raise CatalogError(f"unknown pack {pack_id!r}") from None

    def _rt(self, pack_id: str) -> _Runtime:
        return self._runtime.setdefault(pack_id, _Runtime())

    def _sorted_records(self) -> list[PackRecord]:
        return sorted(self._records.values(), key=lambda r: (r.sort_key, r.pack_id))

    def _open_binding_at(self, address: int) -> Binding | None:
        for b in self._bindings:
            if b.bus_address == address and b.valid_to_utc is None:
                return b
        return None

    def _open_binding_of(self, pack_id: str) -> Binding | None:
        for b in self._bindings:
            if b.pack_id == pack_id and b.valid_to_utc is None:
                return b
        return None

    def _last_binding_of(self, pack_id: str) -> Binding:
        return max(
            (b for b in self._bindings if b.pack_id == pack_id),
            key=lambda b: (b.valid_to_utc is None, b.binding_id),
        )

    def _ensure_bound(self, address: int, *, reason: str) -> tuple[str, bool]:
        _check_address(address)
        binding = self._open_binding_at(address)
        if binding is not None:
            return binding.pack_id, False
        return self._create(address, reason=reason), True

    def _create(self, address: int, *, reason: str) -> str:
        number = self._next_number
        self._next_number += 1
        pack_id = f"p{number:03d}"
        now = self._utc()
        # Default display order: bus address at creation, the master first (spec §2).
        self._records[pack_id] = PackRecord(
            pack_id=pack_id, name=f"{self.prefix} {address}", created_utc=now, sort_key=address,
            expected=self._configured is None or address in self._configured,
        )
        self._bind(pack_id, address, now, reason=reason)
        return pack_id

    def _bind(self, pack_id: str, address: int, now: datetime, *, reason: str) -> None:
        self._bindings.append(
            Binding(
                binding_id=max((b.binding_id for b in self._bindings), default=0) + 1,
                pack_id=pack_id, bus_address=address, bms_name=f"{self.prefix}_{address}",
                valid_from_utc=now, valid_to_utc=None, reason=reason,
            )
        )

    def _close(self, binding: Binding, now: datetime) -> None:
        index = self._bindings.index(binding)
        self._bindings[index] = replace(binding, valid_to_utc=now)

    def _pack(self, record: PackRecord) -> Pack:
        binding = self._last_binding_of(record.pack_id)
        return Pack(
            pack_id=record.pack_id,
            name=record.name,
            bus_address=binding.bus_address,
            bms_name=binding.bms_name,
            role="master" if binding.bus_address == 0 else "slave",
            expected=record.expected,
            archived=record.archived,
            created_utc=record.created_utc,
            serial=record.serial,
            sort_key=record.sort_key,
        )


def _number(pack_id: str) -> int:
    return int(pack_id.removeprefix("p"))


def _check_address(address: int) -> None:
    if not 0 <= address <= MAX_BUS_ADDRESS:
        raise CatalogError(f"bus address must be 0-{MAX_BUS_ADDRESS}, got {address}")


# -- manifest -----------------------------------------------------------------------------


def build_manifest(catalog: Catalog, *, now: float, topology: str) -> dict[str, Any]:
    """The retained ``jkbms2mqtt/catalog`` document (contract C1).

    Beyond the contract, each pack carries its effective ``stale_after_s``
    and ``not_seen_after_s`` (they depend on T, which is per pack).
    """
    packs: list[dict[str, Any]] = []
    for pack in catalog.packs():
        record = catalog.record(pack.pack_id)
        nominal = catalog.nominal(pack.pack_id)
        packs.append({
            "pack_id": pack.pack_id,
            "name": pack.name,
            "bus_address": pack.bus_address,
            "bms_name": pack.bms_name,
            "role": pack.role,
            "expected": pack.expected,
            "archived": pack.archived,
            "freshness": catalog.freshness(pack.pack_id, now).value,
            "last_seen_utc": _iso(record.last_seen_utc),
            "cycle_s": round(catalog.cycle_s(pack.pack_id), 2),
            "stale_after_s": round(catalog.stale_after_s(pack.pack_id), 2),
            "not_seen_after_s": round(catalog.not_seen_after_s(pack.pack_id), 2),
            "cell_count": record.cell_count,
            "nominal": None if nominal is None else {
                "capacity_ah": nominal.capacity_ah,
                "voltage_v": nominal.voltage_v,
                "energy_kwh": nominal.energy_kwh,
                "source": nominal.source,
            },
            "serial": pack.serial,
            "identity_conflict": record.identity_conflict,
        })
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "generated_utc": _iso(catalog.now_utc()),
        "topology": topology,
        "stale_after_s": catalog.stale_after_setting,
        "packs": packs,
    }


# -- commands -------------------------------------------------------------------------------


ACTIONS = ("rename", "archive", "unarchive", "register_replacement", "migrate")


def apply_command(catalog: Catalog, command: object) -> None:
    """Carry out one ``jkbms2mqtt/catalog/set`` command; ``CatalogError`` when invalid.

    ``{"action": "rename", "pack_id": "p001", "name": "Rack top"}``,
    ``{"action": "archive" | "unarchive", "pack_id": "p001"}``,
    ``{"action": "register_replacement", "bus_address": 3}``,
    ``{"action": "migrate", "pack_id": "p001", "bus_address": 7}``.
    """
    if not isinstance(command, dict):
        raise CatalogError("a catalog command must be a JSON object")
    action = command.get("action")
    if action == "rename":
        catalog.rename(_str(command, "pack_id"), _str(command, "name"))
    elif action == "archive":
        catalog.archive(_str(command, "pack_id"))
    elif action == "unarchive":
        catalog.unarchive(_str(command, "pack_id"))
    elif action == "register_replacement":
        catalog.register_replacement(_int(command, "bus_address"))
    elif action == "migrate":
        catalog.migrate(_str(command, "pack_id"), _int(command, "bus_address"))
    else:
        raise CatalogError(f"unknown action {action!r}; expected one of {', '.join(ACTIONS)}")


def _str(command: dict[Any, Any], key: str) -> str:
    value = command.get(key)
    if not isinstance(value, str):
        raise CatalogError(f"{key!r} must be a string")
    return value


def _int(command: dict[Any, Any], key: str) -> int:
    value = command.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise CatalogError(f"{key!r} must be an integer")
    return value
