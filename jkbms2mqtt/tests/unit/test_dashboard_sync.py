"""Tests for dashboard_sync.py — the catalog drives the Battery Bank Compact dashboard (C1, C6).

Each test names the spec v1.3 §13 acceptance id it proves.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from jkbms2mqtt import dashboard_bbc as bbc
from jkbms2mqtt.bank_mqtt import LiveTracker
from jkbms2mqtt.catalog import Catalog, CatalogEvent, CatalogState, Freshness
from jkbms2mqtt.dashboard_bbc import DashboardNominal
from jkbms2mqtt.dashboard_sync import (
    REGEN_DEBOUNCE_S,
    REGEN_MAX_DELAY_S,
    DashboardSync,
    Debouncer,
    dashboard_packs,
)
from jkbms2mqtt.protocol.jk_modbus import RT_BLOCK_WORDS, decode_realtime

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


@dataclass
class Clock:
    now: float = 100.0

    def __call__(self) -> float:
        return self.now


def catalog(state: CatalogState | None = None) -> Catalog:
    return Catalog(state, monotonic=lambda: 0.0, utc=lambda: T0)


def seeded(*addresses: int) -> Catalog:
    cat = catalog()
    cat.seed(addresses)
    return cat


# -- Catalog -> DashboardPack ---------------------------------------------------------------


def test_mapping_bms_0_and_order() -> None:
    """DISC-02: BMS_0 maps to bus address 0 / BMS_0 / master, p001 first in catalog order."""
    packs = dashboard_packs(seeded(3, 0, 6))
    assert [(p.pack_id, p.bus_address, p.bms_name, p.name, p.role, p.sort_key) for p in packs] == [
        ("p001", 0, "BMS_0", "BMS 0", "master", 0),
        ("p002", 3, "BMS_3", "BMS 3", "slave", 3),
        ("p003", 6, "BMS_6", "BMS 6", "slave", 6),
    ]
    # No reading yet: cell count and nominal unknown, never a silent default (C1 B1).
    assert all(p.cell_count is None and p.nominal is None for p in packs)
    assert all(p.expected and not p.archived for p in packs)


def test_mapping_cell_count_and_nominal_from_the_record() -> None:
    """C1 B1: cell count from the record, nominal via ``nominal_of`` (cells × 3.2 V)."""
    cat = seeded(0, 2)
    live = replace(decode_realtime([0] * RT_BLOCK_WORDS), cell_count=8, nominal_capacity_ah=280.0)
    cat.on_sample(2, 0.0, T0, live)
    by_id = {p.pack_id: p for p in dashboard_packs(cat)}
    assert by_id["p002"].cell_count == 8
    assert by_id["p002"].nominal == DashboardNominal(
        capacity_ah=280.0, voltage_v=25.6, energy_kwh=7.168, source="bms")
    assert by_id["p001"].nominal is None


def test_mapping_per_pack_freshness_limits_from_the_catalog() -> None:
    """C1/C5: each pack carries the backend's effective stale / not-seen limits (as in the
    manifest), not the generator defaults, so the UI and the backend agree."""
    passive = dashboard_packs(seeded(0))[0]
    assert (passive.stale_after_s, passive.not_seen_after_s) == (15, 300)
    # Active polling with a 40.2 s cycle: stale after 3·T, not seen after 10·T (rounded up).
    active = Catalog(None, source="active", seed_cycle_s=40.2, monotonic=lambda: 0.0, utc=lambda: T0)
    active.seed([0])
    pack = dashboard_packs(active)[0]
    assert (pack.stale_after_s, pack.not_seen_after_s) == (121, 402)
    assert bbc.pack_config(pack)["not_seen_after_s"] == 402


def test_mapping_order_by_sort_key_and_archived_kept_for_the_generator() -> None:
    """NAV-02 / DISC-03: archived packs are mapped (flagged) and left out by the generator;
    order follows sort_key, not the address."""
    state = seeded(0, 2, 4).state()
    records = {r.pack_id: r for r in state.packs}
    records["p001"] = replace(records["p001"], sort_key=9, name="Rack A")
    records["p002"] = replace(records["p002"], archived=True, expected=False)
    cat = catalog(replace(state, packs=tuple(records.values())))
    packs = dashboard_packs(cat)
    assert [p.pack_id for p in packs] == ["p002", "p003", "p001"]
    assert [(p.archived, p.expected) for p in packs] == [(True, False), (False, True), (False, True)]
    assert packs[-1].name == "Rack A"
    views = bbc.build_bbc(packs)["views"]
    assert [v["path"] for v in views[3:]] == ["pack-p003", "pack-p001"]


def test_mapping_replacement_keeps_both_identities() -> None:
    """DISC-04: a replacement on the same address is a new pack; the old one is archived."""
    cat = seeded(0)
    cat.register_replacement(0)
    packs = dashboard_packs(cat)
    assert [(p.pack_id, p.bus_address, p.archived) for p in packs] == [("p001", 0, True), ("p002", 0, False)]
    assert [p.route for p in bbc.active_packs(packs)] == ["/battery-bank-compact/pack-p002"]


# -- Debounce -----------------------------------------------------------------------------


def test_debounce_waits_for_quiet_time() -> None:
    clock = Clock()
    d = Debouncer(clock=clock)
    assert not d.due()                      # nothing pending
    d.poke()
    clock.now += REGEN_DEBOUNCE_S - 0.1
    assert not d.due()
    d.poke()                                # a burst keeps restarting the quiet time
    clock.now += REGEN_DEBOUNCE_S - 0.1
    assert not d.due()
    clock.now += 0.1
    assert d.due()
    assert not d.due()                      # once per burst
    clock.now += 100
    assert not d.due()


def test_debounce_max_delay_under_a_continuous_burst() -> None:
    clock = Clock()
    d = Debouncer(clock=clock, quiet_s=5.0, max_delay_s=12.0)
    fired = []
    for _ in range(10):
        d.poke()
        clock.now += 4.0
        fired.append(d.due())
    # Never 5 s quiet, but the first poke is 12 s old after the third step.
    assert fired[:3] == [False, False, True]
    assert REGEN_MAX_DELAY_S > REGEN_DEBOUNCE_S


# -- Sync ---------------------------------------------------------------------------------


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[Path, list[Any], int]] = []
        self.protocols: list[str] = []

    def __call__(self, config_dir: Path, packs: list[Any], *, stale_after_s: int,
                 protocol: str = "serial") -> None:
        self.protocols.append(protocol)
        self.calls.append((config_dir, packs, stale_after_s))


def make_sync(cat: Catalog, clock: Clock, tmp: Path = Path("/cfg")) -> tuple[DashboardSync, Recorder]:
    rec = Recorder()
    sync = DashboardSync(catalog=cat, config_dir=tmp, debouncer=Debouncer(clock=clock),
                         stale_after_s=20, install=rec)
    sync.attach()
    return sync, rec


def test_sync_regenerates_after_debounced_structure_change() -> None:
    """DISC-01: a newly confirmed pack appears without manual YAML, once the burst settled."""
    clock = Clock()
    cat = seeded(0)
    sync, rec = make_sync(cat, clock)
    assert sync.sync() is True              # start: always written once
    assert sync.sync() is False             # same packs: nothing to do
    assert [p.pack_id for p in rec.calls[0][1]] == ["p001"] and rec.calls[0][2] == 20

    for address in (2, 3, 4):               # a scan confirms three packs in a row
        cat.confirm(address)
        clock.now += 1.0
    assert sync.step() is False             # still settling
    clock.now += REGEN_DEBOUNCE_S
    assert sync.step() is True
    assert [p.bus_address for p in rec.calls[-1][1]] == [0, 2, 3, 4]
    assert len(rec.calls) == 2
    clock.now += 60
    assert sync.step() is False


def test_sync_ignores_freshness_and_unchanged_structure() -> None:
    clock = Clock()
    cat = seeded(0)
    sync, rec = make_sync(cat, clock)
    sync.sync()
    sync.on_event(CatalogEvent.FRESHNESS)
    clock.now += 60
    assert sync.step() is False
    # A structure event that changes nothing the generator sees writes nothing.
    sync.on_event(CatalogEvent.STRUCTURE)
    clock.now += 60
    assert sync.step() is False
    assert len(rec.calls) == 1
    cat.archive("p001")
    clock.now += 60
    assert sync.step() is True and rec.calls[-1][1][0].archived


def test_sync_writes_the_real_file(tmp_path: Path) -> None:
    """C6: the default installer writes battery_bank_compact.yaml under <config>/jkbms2mqtt."""
    cat = seeded(0, 5)
    sync = DashboardSync(catalog=cat, config_dir=tmp_path, debouncer=Debouncer(clock=Clock()),
                         stale_after_s=30)
    assert sync.sync() is True
    tree = yaml.safe_load((tmp_path / "jkbms2mqtt" / bbc.FILE_NAME).read_text())
    assert [v["path"] for v in tree["views"]] == ["bank", "overview", "capacity", "pack-p001", "pack-p002"]
    assert "sensor.bms_0_state_of_charge" in str(tree)
    pack_card = tree["views"][3]["cards"][0]["cards"][0]
    # The catalog's effective per-pack limits win over the sync's default.
    assert pack_card["pack"]["stale_after_s"] == 15
    assert pack_card["pack"]["not_seen_after_s"] == 300


def test_detach_stops_listening() -> None:
    clock = Clock()
    cat = seeded(0)
    rec = Recorder()
    sync = DashboardSync(catalog=cat, config_dir=Path("/cfg"), debouncer=Debouncer(clock=clock), install=rec)
    detach = sync.attach()
    detach()
    cat.confirm(1)
    clock.now += 60
    assert sync.step() is False
    assert rec.calls == []


# -- Dynamic packs: added / configured out / stops reporting (3.2) ----------------------------


def _file_sync(cat: Catalog, clock: Clock, tmp: Path) -> DashboardSync:
    """A sync writing the real file, as the add-on's ``_battery_bank_compact`` does."""
    sync = DashboardSync(catalog=cat, config_dir=tmp, debouncer=Debouncer(clock=clock), stale_after_s=15)
    sync.attach()
    return sync


def _shown(tmp: Path) -> dict[str, list[str]]:
    """Pack ids per place on the written dashboard: tabs, bank rows, overview and capacity cards."""
    tree = yaml.safe_load((tmp / "jkbms2mqtt" / bbc.FILE_NAME).read_text())
    bank, overview, capacity = (v["cards"][0]["cards"] for v in tree["views"][:3])
    return {
        "tabs": [v["path"].removeprefix("pack-") for v in tree["views"][3:]],
        "bank": [p["pack_id"] for p in bank[0]["packs"]],
        "overview": [p["pack_id"] for p in overview[0]["packs"]],
        "capacity": [c["pack"]["pack_id"] for c in capacity if "pack" in c],
    }


def _everywhere(*pack_ids: str) -> dict[str, list[str]]:
    return {k: list(pack_ids) for k in ("tabs", "bank", "overview", "capacity")}


def _restart(cat: Catalog, *, bms_ids: list[int]) -> Catalog:
    """A new process on the saved catalog with an explicit bms_ids, as ``app.open_catalog``."""
    new = catalog(cat.state())
    new.seed(bms_ids)                       # no-op: seeding happens once (C1)
    new.restrict_expected(bms_ids)
    return new


def test_dynamic_pack_added_auto(tmp_path: Path) -> None:
    """DISC-01: with bms_ids auto a newly confirmed address becomes p003 and, once the burst
    settled, gets a tab, a bank row, an overview and a capacity card; the bank expects it."""
    clock = Clock()
    cat = seeded(1, 2)
    sync = _file_sync(cat, clock, tmp_path)
    assert sync.sync() is True
    assert _shown(tmp_path) == _everywhere("p001", "p002")

    cat.confirm(5)
    assert sync.step() is False             # debounced
    clock.now += REGEN_DEBOUNCE_S
    assert sync.step() is True
    assert _shown(tmp_path) == _everywhere("p001", "p002", "p003")
    assert LiveTracker(cat).summary(0.0).packs_expected == 3


def test_dynamic_pack_added_to_explicit_bms_ids(tmp_path: Path) -> None:
    """An address added to an explicit bms_ids after the first start is not seeded again; it
    becomes a pack (expected) on its first confirmation and the dashboard follows."""
    clock = Clock()
    cat = _restart(seeded(1, 2), bms_ids=[1, 2, 3])
    assert [p.pack_id for p in cat.packs()] == ["p001", "p002"]
    sync = _file_sync(cat, clock, tmp_path)
    sync.sync()
    pack = cat.confirm(3, defer=False)
    assert pack is not None and pack.expected
    clock.now += REGEN_DEBOUNCE_S
    assert sync.step() is True
    assert _shown(tmp_path) == _everywhere("p001", "p002", "p003")


def test_dynamic_pack_configured_out_leaves_and_comes_back(tmp_path: Path) -> None:
    """3.2: a pack whose address is taken out of an explicit bms_ids leaves the dashboard (tab,
    bank row, cards) and the bank's expected count at the next start; the catalog keeps it
    (not archived, same pack_id), and listing the address again brings it back."""
    clock = Clock()
    first = seeded(1, 2, 3)
    _file_sync(first, clock, tmp_path).sync()
    assert _shown(tmp_path) == _everywhere("p001", "p002", "p003")

    cat = _restart(first, bms_ids=[1, 3])
    sync = _file_sync(cat, clock, tmp_path)
    assert sync.sync() is True              # the start always writes once
    assert _shown(tmp_path) == _everywhere("p001", "p003")
    assert LiveTracker(cat).summary(0.0).packs_expected == 2
    kept = cat.pack("p002")
    assert (kept.expected, kept.archived, kept.bus_address) == (False, False, 2)

    cat.restrict_expected([1, 2, 3])       # listed again (a restart does the same)
    clock.now += REGEN_DEBOUNCE_S
    assert sync.step() is True
    assert _shown(tmp_path) == _everywhere("p001", "p002", "p003")


def test_dynamic_pack_stops_reporting_stays(tmp_path: Path) -> None:
    """Spec §8 / DATA-02: a pack that stops reporting stays on the dashboard (the cards show it
    not current) and in the bank's expected count; the catalog never forgets it, and freshness
    changes never rewrite the file. Only an explicit archive (B4) takes it off."""
    clock = Clock()
    cat = seeded(1, 2)
    sync = _file_sync(cat, clock, tmp_path)
    sync.sync()
    live = decode_realtime([0] * RT_BLOCK_WORDS)
    for address in (1, 2):
        cat.seen(address, 0.0, T0)
        cat.on_sample(address, 0.0, T0, live)
    for t in (10.0, 400.0, 7200.0):         # only BMS_1 keeps reporting
        cat.seen(1, t, T0)
        cat.tick(t)
        clock.now += 60
        assert sync.step() is False
    assert cat.freshness("p002", 7200.0) is Freshness.NOT_SEEN
    assert _shown(tmp_path) == _everywhere("p001", "p002")
    summary = LiveTracker(cat).summary(7200.0)
    assert (summary.packs_current, summary.packs_expected) == (1, 2)

    cat.archive("p002")
    clock.now += REGEN_DEBOUNCE_S
    assert sync.step() is True
    assert _shown(tmp_path) == _everywhere("p001")
