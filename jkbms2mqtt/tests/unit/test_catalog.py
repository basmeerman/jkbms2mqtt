"""Tests for catalog.py — lasting pack identity, bindings, freshness (contract C1)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

import pytest

from jkbms2mqtt.catalog import (
    PASSIVE_SEED_CYCLE_S,
    Catalog,
    CatalogError,
    CatalogEvent,
    CatalogState,
    Freshness,
    PackRecord,
    PackSample,
    apply_command,
    build_manifest,
    nominal_of,
)
from jkbms2mqtt.config import Settings, Topology
from jkbms2mqtt.protocol.jk_modbus import RT_BLOCK_WORDS, JkRealtime, decode_realtime

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


@dataclass
class Clocks:
    mono: float = 1000.0
    utc: datetime = T0

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.utc += timedelta(seconds=seconds)


def live(cells: int = 16, nominal_ah: float = 314.0) -> JkRealtime:
    return replace(decode_realtime([0] * RT_BLOCK_WORDS), cell_count=cells, nominal_capacity_ah=nominal_ah)


def make(state: CatalogState | None = None, clocks: Clocks | None = None, **kw: object) -> tuple[Catalog, Clocks]:
    c = clocks or Clocks()
    cat = Catalog(state, monotonic=lambda: c.mono, utc=lambda: c.utc, **kw)  # type: ignore[arg-type]
    return cat, c


def sample_every(cat: Catalog, c: Clocks, address: int, interval: float, n: int) -> None:
    for _ in range(n):
        cat.on_sample(address, c.mono, c.utc, live())
        c.advance(interval)


class TestIdentity:
    def test_seed_creates_packs_in_ascending_address_order_once(self) -> None:
        """DISC-01/02: first start seeds known_packs + bms_ids; BMS_0 is p001, not renumbered."""
        cat, _ = make()
        events: list[CatalogEvent] = []
        cat.subscribe(events.append)
        cat.seed([6, 0, 3, 3])
        assert [(p.pack_id, p.bus_address, p.bms_name, p.name, p.role) for p in cat.packs()] == [
            ("p001", 0, "BMS_0", "BMS 0", "master"),
            ("p002", 3, "BMS_3", "BMS 3", "slave"),
            ("p003", 6, "BMS_6", "BMS 6", "slave"),
        ]
        assert events == [CatalogEvent.STRUCTURE]
        cat.seed([7])  # later starts never seed again
        assert len(cat.packs()) == 3
        assert cat.state().seeded

    def test_confirm_is_idempotent_and_ids_are_never_reused(self) -> None:
        cat, _ = make(bms_name_prefix="JK")
        events: list[CatalogEvent] = []
        cat.subscribe(events.append)
        first = cat.confirm(2)
        assert cat.confirm(2) == first
        assert events == [CatalogEvent.STRUCTURE]
        assert (first.pack_id, first.bms_name, first.name) == ("p001", "JK_2", "JK 2")
        replacement = cat.register_replacement(2)
        assert replacement.pack_id == "p002"
        assert cat.pack_at(2) == replacement
        assert cat.pack_at(9) is None

    def test_restored_state_continues_numbering(self) -> None:
        cat, _ = make()
        cat.seed([1, 2])
        again, _ = make(cat.state())
        assert again.confirm(5).pack_id == "p003"
        assert again.confirm(1).pack_id == "p001"

    def test_invalid_address_is_refused(self) -> None:
        cat, _ = make()
        with pytest.raises(CatalogError, match="0-15"):
            cat.confirm(16)

    def test_unknown_pack_is_refused(self) -> None:
        cat, _ = make()
        with pytest.raises(CatalogError, match="unknown pack"):
            cat.archive("p999")


class TestActions:
    def test_rename_keeps_identity_and_validates(self) -> None:
        """NAV-04 basis: a name change never changes pack_id or binding."""
        cat, _ = make()
        cat.seed([0])
        events: list[CatalogEvent] = []
        cat.subscribe(events.append)
        cat.rename("p001", "  Rack top ")
        cat.rename("p001", "Rack top")  # unchanged: no event
        assert cat.pack("p001").name == "Rack top"
        assert cat.pack("p001").bms_name == "BMS_0"
        assert events == [CatalogEvent.STRUCTURE]
        for bad in ("", "   ", "x" * 65):
            with pytest.raises(CatalogError):
                cat.rename("p001", bad)

    def test_archive_and_unarchive(self) -> None:
        """DISC-03: archiving keeps the pack and its binding; it only leaves the bank."""
        cat, _ = make()
        cat.seed([3])
        events: list[CatalogEvent] = []
        cat.subscribe(events.append)
        cat.archive("p001")
        cat.archive("p001")
        pack = cat.pack("p001")
        assert (pack.archived, pack.expected) == (True, False)
        assert cat.pack_at(3) == pack  # still bound: its frames stay its own
        cat.unarchive("p001")
        assert (cat.pack("p001").archived, cat.pack("p001").expected) == (False, True)
        assert events == [CatalogEvent.STRUCTURE, CatalogEvent.STRUCTURE]

    def test_register_replacement_archives_old_and_starts_new_identity(self) -> None:
        """DISC-04: a new physical pack on an old address gets a new history identity."""
        cat, c = make()
        cat.seed([4])
        c.advance(60)
        new = cat.register_replacement(4)
        old = cat.pack("p001")
        assert (old.archived, old.expected, old.bus_address) == (True, False, 4)
        assert (new.pack_id, new.bus_address, new.archived) == ("p002", 4, False)
        closed, opened = cat.bindings()
        assert closed.valid_to_utc == c.utc and closed.pack_id == "p001"
        assert opened.valid_to_utc is None and opened.reason == "replacement"

    def test_register_replacement_on_a_free_address(self) -> None:
        cat, _ = make()
        assert cat.register_replacement(9).pack_id == "p001"

    def test_migrate_keeps_pack_id(self) -> None:
        """DISC-04: an address change keeps the identity, with the binding history kept."""
        cat, c = make()
        cat.seed([1])
        c.advance(10)
        cat.migrate("p001", 7)
        pack = cat.pack("p001")
        assert (pack.bus_address, pack.bms_name) == (7, "BMS_7")
        assert cat.pack_at(1) is None
        assert [(b.bus_address, b.valid_to_utc is None, b.reason) for b in cat.bindings()] == [
            (1, False, "seeded"), (7, True, "migrated"),
        ]
        events: list[CatalogEvent] = []
        cat.subscribe(events.append)
        cat.migrate("p001", 7)  # already there
        assert events == []

    def test_migrate_onto_an_occupied_address_is_refused(self) -> None:
        """Never merge automatically: a pack the bridge created at the new address
        must be archived first."""
        cat, _ = make()
        cat.seed([1, 7])
        with pytest.raises(CatalogError, match="belongs to p002; archive it first"):
            cat.migrate("p001", 7)
        cat.archive("p002")
        cat.migrate("p001", 7)
        assert cat.pack_at(7) == cat.pack("p001")
        assert cat.pack("p002").bus_address == 7  # last binding, now closed

    def test_migrate_a_pack_without_open_binding(self) -> None:
        cat, _ = make()
        cat.seed([2])
        cat.register_replacement(2)  # p001 loses its binding
        cat.migrate("p001", 5)
        assert cat.pack_at(5) == cat.pack("p001")


class TestCommands:
    def test_every_action(self) -> None:
        cat, _ = make()
        cat.seed([1, 2])
        apply_command(cat, {"action": "rename", "pack_id": "p001", "name": "A"})
        apply_command(cat, {"action": "archive", "pack_id": "p002"})
        apply_command(cat, {"action": "unarchive", "pack_id": "p002"})
        apply_command(cat, {"action": "migrate", "pack_id": "p002", "bus_address": 9})
        apply_command(cat, {"action": "register_replacement", "bus_address": 1})
        assert [(p.pack_id, p.name, p.bus_address, p.archived) for p in cat.packs()] == [
            # Display order: address at creation (p003 replaced p001 at 1; p002 came from 2).
            ("p001", "A", 1, True), ("p003", "BMS 1", 1, False), ("p002", "BMS 2", 9, False),
        ]

    @pytest.mark.parametrize(
        ("command", "match"),
        [
            ([], "JSON object"),
            ({"action": "delete"}, "unknown action"),
            ({"action": "archive"}, "'pack_id' must be a string"),
            ({"action": "migrate", "pack_id": "p001", "bus_address": "3"}, "must be an integer"),
            ({"action": "register_replacement", "bus_address": True}, "must be an integer"),
        ],
    )
    def test_invalid_commands(self, command: object, match: str) -> None:
        cat, _ = make()
        cat.seed([1])
        with pytest.raises(CatalogError, match=match):
            apply_command(cat, command)


class TestCycleAndFreshness:
    def test_cycle_is_seeded_until_five_intervals(self) -> None:
        """DATA-01: T per pack, seed 4.84 s until measured."""
        cat, c = make()
        cat.seed([0])
        assert cat.cycle_s("p001") == PASSIVE_SEED_CYCLE_S
        sample_every(cat, c, 0, 5.0, 5)  # 4 intervals
        assert cat.cycle_s("p001") == PASSIVE_SEED_CYCLE_S
        sample_every(cat, c, 0, 5.0, 1)
        assert cat.cycle_s("p001") == 5.0

    def test_cycle_is_the_median_of_the_last_twenty(self) -> None:
        cat, c = make()
        cat.seed([0])
        sample_every(cat, c, 0, 100.0, 2)  # one outlier interval, then ...
        sample_every(cat, c, 0, 4.8, 25)
        assert cat.cycle_s("p001") == pytest.approx(4.8)

    def test_non_increasing_time_is_no_interval(self) -> None:
        cat, c = make()
        cat.seed([0])
        for _ in range(6):
            cat.on_sample(0, c.mono, c.utc, live())
        assert cat.cycle_s("p001") == PASSIVE_SEED_CYCLE_S

    def test_freshness_boundaries(self) -> None:
        """DATA-01: never → current → stale → not seen; a new frame makes it current."""
        cat, c = make(stale_after_s=15.0)
        cat.seed([0])
        assert cat.freshness("p001", c.mono) is Freshness.NEVER
        cat.on_sample(0, c.mono, c.utc, live())
        start = c.mono
        assert cat.freshness("p001", start + 15.0) is Freshness.CURRENT
        assert cat.freshness("p001", start + 15.1) is Freshness.STALE
        assert cat.not_seen_after_s("p001") == 300.0
        assert cat.freshness("p001", start + 300.0) is Freshness.STALE
        assert cat.freshness("p001", start + 300.1) is Freshness.NOT_SEEN
        assert cat.gap_limit_s("p001") == pytest.approx(3 * PASSIVE_SEED_CYCLE_S)

    def test_not_seen_scales_with_a_long_cycle(self) -> None:
        cat, c = make(source="active", seed_cycle_s=60.0, stale_after_s=15.0)
        cat.seed([1])
        assert cat.not_seen_after_s("p001") == 600.0
        # Active: at least three cycles, as a 60 s poll would otherwise never be current.
        assert cat.stale_after_s("p001") == 180.0
        cat.on_sample(1, c.mono, c.utc, live())
        assert cat.freshness("p001", c.mono + 179) is Freshness.CURRENT

    def test_seen_without_binding_is_ignored(self) -> None:
        cat, c = make()
        cat.seen(4, c.mono, c.utc)
        cat.on_sample(4, c.mono, c.utc, live())
        assert cat.packs() == ()

    def test_restored_last_seen_is_never_current(self) -> None:
        """CAP-06 / DATA-01: after a restart the old data is at best stale, until a new frame."""
        cat, c = make()
        cat.seed([0, 2, 3])
        cat.on_sample(0, c.mono, c.utc, live())
        c.advance(-3600)
        cat.seen(2, c.mono, c.utc)
        c.advance(3600)
        later = Clocks(mono=50.0, utc=c.utc + timedelta(seconds=5))
        again, _ = make(cat.state(), later)
        assert again.freshness("p001", later.mono) is Freshness.STALE
        assert again.freshness("p002", later.mono) is Freshness.NOT_SEEN
        assert again.freshness("p003", later.mono) is Freshness.NEVER
        again.seen(0, later.mono, later.utc)
        assert again.freshness("p001", later.mono) is Freshness.CURRENT

    def test_tick_reports_transitions_once(self) -> None:
        cat, c = make()
        cat.seed([0])
        events: list[CatalogEvent] = []
        unsubscribe = cat.subscribe(events.append)
        assert cat.tick(c.mono) is True  # first evaluation: NEVER
        assert cat.tick(c.mono) is False
        cat.on_sample(0, c.mono, c.utc, live())
        events.clear()
        assert cat.tick(c.mono) is True
        assert events == [CatalogEvent.FRESHNESS]
        unsubscribe()
        assert cat.tick(c.mono + 20) is True
        assert events == [CatalogEvent.FRESHNESS]


class TestSamplesAndNominal:
    def test_nominal_from_the_bms(self) -> None:
        """Decision B1: nominal Ah from the BMS, V = cells x 3.2 (spec §9 example)."""
        cat, c = make()
        cat.seed([0])
        assert cat.nominal("p001") is None
        cat.on_sample(0, c.mono, c.utc, live(cells=16, nominal_ah=314.0))
        nominal = cat.nominal("p001")
        assert nominal is not None
        assert (nominal.capacity_ah, nominal.voltage_v, nominal.energy_kwh, nominal.source) == (
            314.0, 51.2, 16.077, "bms",
        )

    def test_missing_nominal_is_none_never_equal_weight(self) -> None:
        record = PackRecord(pack_id="p001", name="x", created_utc=T0, sort_key=1, cell_count=16)
        assert nominal_of(record) is None
        assert nominal_of(replace(record, cell_count=None, nominal_capacity_ah=280.0)) is None

    def test_a_zero_reading_keeps_the_last_known_nominal(self) -> None:
        cat, c = make()
        cat.seed([0])
        cat.on_sample(0, c.mono, c.utc, live(cells=16, nominal_ah=280.0))
        events: list[CatalogEvent] = []
        cat.subscribe(events.append)
        cat.on_sample(0, c.mono + 5, c.utc, live(cells=0, nominal_ah=0.0))
        assert cat.record("p001").nominal_capacity_ah == 280.0
        assert events == []

    def test_samples_reach_the_sinks(self) -> None:
        cat, c = make()
        cat.seed([2])
        got: list[PackSample] = []
        remove = cat.add_sample_sink(got.append)
        reading = live()
        cat.on_sample(2, c.mono, c.utc, reading)
        assert got == [PackSample("p001", 2, c.mono, c.utc, reading, "passive", PASSIVE_SEED_CYCLE_S)]
        remove()
        cat.on_sample(2, c.mono + 5, c.utc, reading)
        assert len(got) == 1


class TestSerialIdentity:
    def test_first_serial_is_stored(self) -> None:
        cat, _ = make(source="active")
        cat.seed([1])
        cat.observe_serial(1, "  ")
        cat.observe_serial(9, "S1")
        assert cat.pack("p001").serial is None
        cat.observe_serial(1, " S1 ")
        assert cat.pack("p001").serial == "S1"
        events: list[CatalogEvent] = []
        cat.subscribe(events.append)
        cat.observe_serial(1, "S1")
        assert events == []

    def test_a_different_serial_is_a_conflict_that_stops_integration(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """DISC-04: never merge; log, expose in the manifest, stop energy for the binding."""
        cat, c = make(source="active")
        cat.seed([1])
        cat.observe_serial(1, "S1")
        got: list[PackSample] = []
        cat.add_sample_sink(got.append)
        with caplog.at_level(logging.WARNING):
            cat.observe_serial(1, "S2")
            cat.observe_serial(1, "S2")  # logged once
        assert caplog.text.count("reports serial 'S2'") == 1
        record = cat.record("p001")
        assert (record.identity_conflict, record.conflict_serial, record.serial) == (True, "S2", "S1")
        cat.on_sample(1, c.mono, c.utc, live())
        assert got == []
        assert cat.freshness("p001", c.mono) is Freshness.CURRENT  # still monitored
        manifest = build_manifest(cat, now=c.mono, topology="active_polling")
        assert manifest["packs"][0]["identity_conflict"] is True
        cat.observe_serial(1, "S3")
        assert cat.record("p001").conflict_serial == "S3"
        cat.observe_serial(1, "S1")  # the original is back
        assert cat.record("p001").identity_conflict is False
        cat.on_sample(1, c.mono + 5, c.utc, live())
        assert len(got) == 1

    def test_replacement_resolves_a_conflict(self) -> None:
        cat, _ = make(source="active")
        cat.seed([1])
        cat.observe_serial(1, "S1")
        cat.observe_serial(1, "S2")
        new = cat.register_replacement(1)
        cat.observe_serial(1, "S2")
        assert cat.pack(new.pack_id).serial == "S2"
        assert cat.record(new.pack_id).identity_conflict is False


class TestManifest:
    def test_contract_shape(self) -> None:
        """C1 manifest; DATA-01: unknown values are null, never 0."""
        cat, c = make()
        cat.seed([0, 2])
        cat.on_sample(0, c.mono, c.utc, live())
        manifest = build_manifest(cat, now=c.mono, topology="passive_listening")
        assert manifest["schema_version"] == 1
        assert manifest["generated_utc"] == "2026-12-01T12:00:00Z"
        assert manifest["topology"] == "passive_listening"
        assert manifest["stale_after_s"] == 15.0
        p0, p2 = manifest["packs"]
        assert p0 == {
            "pack_id": "p001", "name": "BMS 0", "bus_address": 0, "bms_name": "BMS_0",
            "role": "master", "expected": True, "archived": False, "freshness": "current",
            "last_seen_utc": "2026-12-01T12:00:00Z", "cycle_s": 4.84,
            "stale_after_s": 15.0, "not_seen_after_s": 300.0, "cell_count": 16,
            "nominal": {"capacity_ah": 314.0, "voltage_v": 51.2, "energy_kwh": 16.077, "source": "bms"},
            "serial": None, "identity_conflict": False,
        }
        assert (p2["freshness"], p2["last_seen_utc"], p2["nominal"], p2["cell_count"]) == (
            "never", None, None, None,
        )

    def test_for_settings(self) -> None:
        passive = Catalog.for_settings(
            Settings(topology=Topology.PASSIVE_LISTENING, stale_after_s=20.0, bms_name_prefix="JK"),
            monotonic=lambda: 0.0,
        )
        assert (passive.source, passive.prefix, passive.stale_after_setting, passive.seed_cycle_s) == (
            "passive", "JK", 20.0, PASSIVE_SEED_CYCLE_S,
        )
        active = Catalog.for_settings(Settings(poll_interval_s=7.0), monotonic=lambda: 0.0)
        assert (active.source, active.seed_cycle_s) == ("active", 7.0)
        assert active.now_utc().tzinfo is not None

    def test_state_round_trip_keeps_measured_cycle(self) -> None:
        """CAP-06: identity and T survive a restart (persisted through CatalogState)."""
        cat, c = make()
        cat.seed([0])
        sample_every(cat, c, 0, 4.9, 7)
        state = cat.state()
        assert state.packs[0].cycle_s == pytest.approx(4.9)
        again, _ = make(state)
        assert again.cycle_s("p001") == pytest.approx(4.9)
        assert again.last_seen_utc("p001") == state.packs[0].last_seen_utc
        assert again.packs() == cat.packs()
