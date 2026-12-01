"""Battery Bank Compact end to end: bus bytes → catalog → sinks → store → MQTT.

The recorded bank (master 0 + slaves 2–6, one status and one settings frame per pack every
≈ 4.84 s, ≈ 48 A discharge each) is replayed through the real ``PassiveListener``, with the
catalog, the ``UsagePipeline`` and ``LiveTracker`` wired exactly as ``app.run`` wires them and a
real SQLite store in a temporary directory. A synthetic deep discharge drives the capacity
pipeline to a first accepted run.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import fmean
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from jkbms2mqtt.app import Pipelines, SessionOutputs, open_catalog, session_outputs, start_pipelines
from jkbms2mqtt.catalog import Catalog, PackSample
from jkbms2mqtt.config import Settings, Topology
from jkbms2mqtt.passive_listener import PassiveListener
from jkbms2mqtt.protocol.jk_modbus import RT_BLOCK_WORDS, JkRealtime, decode_realtime
from jkbms2mqtt.store import Store, StorePaths, StoreWriter
from tests.passive_replay import BANK_ADDRESSES, STEADY, load_chunks

AMS = ZoneInfo("Europe/Amsterdam")
USAGE_24H_ATTRS = {"charged_kwh", "discharged_kwh", "charged_ah", "discharged_ah", "coverage",
                   "gap_s", "window_start_utc", "window_end_utc"}
CAPACITY_ATTRS = {"profile", "status", "accepted_runs", "max_runs", "result_range_kwh",
                  "last_result_utc", "nominal_kwh", "nominal_ah", "nominal_source", "pct_of_nominal",
                  "monitoring_since_utc", "first_valid", "lifetime_change_pct",
                  "lifetime_change_provisional", "lifetime_accepted_runs", "efc_since_monitoring",
                  "segment", "runs", "runs_truncated", "annual"}
BANK_CAPACITY_ATTRS = {"profile", "status", "availability", "subtotal_kwh", "subtotal_nominal_kwh",
                       "subtotal_label", "result_date_range", "trend", "segments",
                       "monitoring_since_utc", "first_valid", "lifetime_change_pct",
                       "lifetime_change_provisional", "lifetime_accepted_runs",
                       "efc_since_monitoring", "nominal_kwh", "ratio_pct"}


@dataclass
class Recorder:
    messages: list[tuple[str, str, int, bool]] = field(default_factory=list)

    async def __call__(self, topic: str, payload: str, qos: int, retain: bool) -> None:
        self.messages.append((topic, payload, qos, retain))

    def last(self, topic: str) -> tuple[str, bool]:
        return next((p, r) for t, p, _, r in reversed(self.messages) if t == topic)

    def json(self, topic: str) -> Any:
        return json.loads(self.last(topic)[0])


@dataclass
class Bridge:
    """One add-on process: catalog, store, sinks and one passive MQTT session."""

    paths: StorePaths
    settings: Settings
    now: list[float] = field(default_factory=lambda: [0.0])
    rec: Recorder = field(default_factory=Recorder)
    samples: dict[str, list[tuple[float, float]]] = field(default_factory=dict)

    catalog: Catalog = field(init=False)
    writer: StoreWriter = field(init=False)
    pipelines: Pipelines = field(init=False)
    listener: PassiveListener = field(init=False)
    outputs: SessionOutputs = field(init=False)
    _next_flush: float = field(default=0.0, init=False)

    def utc(self) -> datetime:
        return datetime.fromtimestamp(self.now[0], UTC)

    async def start(self, t0: float) -> None:
        self.now[0] = t0
        catalog, writer = open_catalog(
            self.settings, open_store=lambda: Store.open(self.paths, now=self.utc()), known=[],
            monotonic=lambda: self.now[0], utc=self.utc,
        )
        assert writer is not None
        self.catalog, self.writer = catalog, writer
        self.pipelines = await start_pipelines(self.settings, catalog, writer, tz=AMS, now=self.utc())
        catalog.add_sample_sink(self._sample)
        self.listener = PassiveListener(
            settings=self.settings, publish=self.rec, monotonic=lambda: self.now[0], clock=self.utc,
            catalog=catalog, on_settings=self.pipelines.tracker.on_settings,
            on_reconnect=self.pipelines.usage.new_source,
        )
        self.outputs = session_outputs(self.settings, catalog, self.pipelines, self.rec,
                                       monotonic=lambda: self.now[0])
        await self.listener.start()

    def _sample(self, sample: PackSample) -> None:
        self.samples.setdefault(sample.pack_id, []).append((sample.t_mono, sample.live.total_current_a))

    async def feed(self, chunks: Sequence[tuple[float, bytes]]) -> None:
        for t, data in chunks:
            self.now[0] = t
            await self.listener.feed(data)
            if t >= self._next_flush:
                # As app._catalog_loop: freshness (and the discovery window) every second;
                # as app.usage_loop: a coalesced configuration change settles.
                self.catalog.tick(t)
                self.pipelines.usage.tick()
                await self.outputs.flush()
                self._next_flush = t + 1.0

    async def stop(self) -> None:
        self.pipelines.close()
        await asyncio.to_thread(self.writer.close)


def _paths(tmp: Path) -> StorePaths:
    return StorePaths(live=tmp / "bbc.sqlite3", data_snapshot=tmp / "bbc.snapshot.sqlite3",
                      config_snapshot=tmp / "config" / "bbc.snapshot.sqlite3")


def _passive() -> Settings:
    return Settings(topology=Topology.PASSIVE_LISTENING)


def _db(paths: StorePaths) -> sqlite3.Connection:
    return sqlite3.connect(paths.live)


def _counters(paths: StorePaths) -> dict[str, tuple[float, float, float, float]]:
    with _db(paths) as conn:
        return {r[0]: (r[1], r[2], r[3], r[4]) for r in conn.execute(
            "SELECT pack_id, discharged_ah, charged_ah, covered_s, gap_s FROM counters")}


@pytest.fixture(scope="module")
def steady() -> list[tuple[float, bytes]]:
    return load_chunks(STEADY)


async def test_replay_end_to_end(tmp_path: Path, steady: list[tuple[float, bytes]]) -> None:
    """CAP-01/02, DATA-02/03 and C3/C8 on the recorded bank, through the real listener."""
    paths = _paths(tmp_path)
    bridge = Bridge(paths, _passive())
    await bridge.start(steady[0][0])
    await bridge.feed(steady)
    await bridge.outputs.flush()
    rec, catalog = bridge.rec, bridge.catalog
    packs = {p.bus_address: p for p in catalog.packs()}
    assert sorted(packs) == list(BANK_ADDRESSES)

    # Bank sensors (C3): complete 6/6, published not retained.
    count, retained = rec.last("jkbms2mqtt/bank/bank_packs_current")
    assert (count, retained) == ("6", False)
    assert rec.json("jkbms2mqtt/bank/bank_packs_current/attributes") == {"expected": 6}
    assert rec.json("jkbms2mqtt/bank/bank_state_of_charge/attributes")["subtotal_packs"] == "6/6"
    for sensor in ("bank_state_of_charge", "bank_current", "bank_voltage", "bank_nominal_energy",
                   "bank_max_cell_delta", "bank_max_temperature", "bank_direction"):
        assert rec.last(f"jkbms2mqtt/bank/{sensor}")[0] != "None", sensor
    assert rec.json("jkbms2mqtt/bank/bank_voltage/attributes")["source"] == "median_of_packs"
    assert rec.last("jkbms2mqtt/bank/bank_direction")[0] == "discharging"
    assert float(rec.last("jkbms2mqtt/bank/bank_nominal_energy")[0]) == pytest.approx(6 * 16.077, abs=0.01)
    assert any(t == "homeassistant/sensor/jkbms2mqtt_bridge_bank_current/config"
               for t, _, _, r in rec.messages if r)

    # A fresh install: pack ids and display order follow the bus address (master first),
    # not the order the first frames arrived in.
    assert [(p.pack_id, p.bus_address, p.sort_key) for p in catalog.packs()] == [
        (f"p{i:03d}", a, a) for i, a in enumerate(BANK_ADDRESSES, start=1)]
    # ... and one configuration segment with all six packs (no churn while discovering).
    (segment,) = bridge.pipelines.usage.segments()
    assert len(segment.members) == 6
    # Usage sensors (C8) on each pack identity's device and on the bridge.
    master = packs[0].pack_id
    base = f"jkbms2mqtt/pack/{master}"
    config = json.loads(rec.last(f"homeassistant/sensor/jkbms2mqtt_{master}_discharged_energy/config")[0])
    assert (config["state_class"], config["unit_of_measurement"], config["device_class"]) == (
        "total_increasing", "kWh", "energy")
    assert config["device"]["name"] == "BMS 0"
    assert config["default_entity_id"] == f"sensor.jkbms2mqtt_{master}_discharged_energy"
    assert config["availability_topic"] == "jkbms2mqtt/availability"
    usage = rec.json(f"{base}/usage_24h/attributes")
    assert set(usage) == USAGE_24H_ATTRS
    assert usage["coverage"] >= 0.99
    assert rec.last(f"{base}/usage_24h")[1] is False
    value, retained = rec.last(f"{base}/discharged_capacity")
    assert retained and float(value) > 0
    cap = rec.json(f"{base}/capacity_estimate/attributes")
    assert set(cap) == CAPACITY_ATTRS
    assert (cap["status"], cap["accepted_runs"], cap["max_runs"]) == ("No valid run yet", 0, 3)
    assert cap["nominal_kwh"] == 16.077 and cap["nominal_source"] == "bms"
    assert rec.last(f"{base}/capacity_estimate") == ("None", True)   # no fictitious 100 % (CAP-04)
    assert len(rec.last(f"{base}/capacity_estimate/attributes")[0]) < 12_000
    bank_cap = rec.json("jkbms2mqtt/bank/bank_capacity_estimate/attributes")
    assert set(bank_cap) == BANK_CAPACITY_ATTRS
    assert (bank_cap["status"], bank_cap["availability"]) == ("Incomplete", "0/6")
    assert set(rec.json("jkbms2mqtt/bank/bank_usage_24h/attributes")) == USAGE_24H_ATTRS

    await bridge.stop()

    # Lasting integrals: discharged Ah ≈ mean current × duration per pack (≤ 1 %), no gaps.
    counters = _counters(paths)
    assert set(counters) == {p.pack_id for p in packs.values()}
    for pack_id, rows in bridge.samples.items():
        duration = rows[-1][0] - rows[0][0]
        expected_ah = -fmean(i for _, i in rows) * duration / 3600
        discharged, charged, covered, gap = counters[pack_id]
        assert discharged == pytest.approx(expected_ah, rel=0.01)
        assert charged == 0.0 and gap == 0.0
        assert covered == pytest.approx(duration, abs=1e-3)   # coverage 100 %
    with _db(paths) as conn:
        minutes = conn.execute("SELECT pack_id, sum(discharged_ah) FROM minute_agg GROUP BY pack_id")
        for pack_id, total in minutes:
            assert total == pytest.approx(counters[pack_id][0])
        days = conn.execute("SELECT pack_id, day, tz, discharged_ah FROM day_agg").fetchall()
        assert {(d, tz) for _, d, tz, _ in days} == {("2026-11-30", "Europe/Amsterdam")}
        for pack_id, _, _, total in days:
            assert total == pytest.approx(counters[pack_id][0])
        (months,) = conn.execute("SELECT count(*) FROM month_agg WHERE month = '2026-11'").fetchone()
        assert months == 6
        reasons = [r[0] for r in conn.execute("SELECT reason FROM config_segments ORDER BY 1")]
    # A fresh install (bms_ids auto, nothing remembered) creates its packs together after the
    # discovery window, and nominals learned refine the segment: one segment, no churn (CAP-13).
    assert reasons == ["start"]


async def test_restart_in_the_middle_is_a_gap_never_counted_twice(
    tmp_path: Path, steady: list[tuple[float, bytes]]
) -> None:
    """CAP-02 / CAP-06: a restart is a recorded gap; nothing is integrated twice."""
    whole = Bridge(_paths(tmp_path / "whole"), _passive())
    await whole.start(steady[0][0])
    await whole.feed(steady)
    await whole.stop()
    reference = _counters(whole.paths)

    paths = _paths(tmp_path / "restart")
    half = len(steady) // 2
    first = Bridge(paths, _passive())
    await first.start(steady[0][0])
    await first.feed(steady[:half])
    await first.stop()
    second = Bridge(paths, _passive())
    await second.start(steady[half][0])
    await second.feed(steady[half:])
    await second.stop()
    restarted = _counters(paths)

    assert set(restarted) == set(reference)
    with _db(paths) as conn:
        gaps = conn.execute(
            "SELECT pack_id, start_utc, end_utc FROM gaps WHERE reason = 'restart'").fetchall()
    assert {g[0] for g in gaps} == set(reference)
    for pack_id, (discharged, _, covered, gap) in restarted.items():
        ref_discharged, _, ref_covered, _ = reference[pack_id]
        (start, end) = next((s, e) for p, s, e in gaps if p == pack_id)
        gap_s = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()
        assert 0 < gap_s < 30 and gap == pytest.approx(gap_s)
        # The restarted total misses exactly the unrecorded gap, never more, never twice.
        assert covered == pytest.approx(ref_covered - gap_s, abs=0.5)
        assert discharged < ref_discharged
        assert discharged == pytest.approx(ref_discharged * covered / ref_covered, rel=0.01)


# -- synthetic deep discharge (CAP-03) ----------------------------------------------------------


def _live(*, soc: int, current: float, voltage: float = 50.4) -> JkRealtime:
    base = decode_realtime([0] * RT_BLOCK_WORDS)
    return dataclasses.replace(
        base, soc_percentage=soc, total_current_a=current, total_voltage_v=voltage,
        nominal_capacity_ah=314.0, cell_count=16, probe_1_temp_c=12.0,
    )


def _discharge(drop_to: int, *, start: int = 95) -> list[tuple[int, float]]:
    """``(soc, current)`` every 5 s: 4000 intervals at -45 A / 50.4 V (exactly 12.60 kWh) from
    ``start`` down to ``drop_to`` %, then a recharge at +45 A until SoC is 3 points up."""
    n = 4000
    span = start - drop_to
    out = [(start - -(-span * k // n), -45.0) for k in range(n + 1)]
    charged_ah = 0.0
    while True:
        charged_ah += 45.0 * 5 / 3600
        soc = drop_to + int(charged_ah / 3.14)
        out.append((soc, 45.0))
        if soc >= drop_to + 3:
            return out


@dataclass
class Synthetic:
    """A one-pack bridge fed directly through ``Catalog.on_sample`` (address 1)."""

    paths: StorePaths
    settings: Settings
    t0: datetime = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)
    t: float = 0.0
    rec: Recorder = field(default_factory=Recorder)

    async def start(self) -> None:
        catalog, writer = open_catalog(
            self.settings, open_store=lambda: Store.open(self.paths, now=self.utc()), known=[1],
            monotonic=lambda: self.t, utc=self.utc,
        )
        assert writer is not None
        self.catalog, self.writer = catalog, writer
        self.pipelines = await start_pipelines(self.settings, catalog, writer, tz=AMS, now=self.utc())
        self.outputs = session_outputs(self.settings, catalog, self.pipelines, self.rec,
                                       monotonic=lambda: self.t)

    def utc(self) -> datetime:
        return self.t0 + timedelta(seconds=self.t)

    def feed(self, points: Sequence[tuple[int, float]]) -> None:
        for soc, current in points:
            self.t += 5.0
            self.catalog.on_sample(1, self.t, self.utc(), _live(soc=soc, current=current))

    async def stop(self) -> None:
        self.pipelines.close()
        await asyncio.to_thread(self.writer.close)


async def test_deep_discharge_gives_a_provisional_estimate(tmp_path: Path) -> None:
    """CAP-03: 12.60 kWh over 80 points → 15.75 kWh, 98.0 % of 16.077 kWh, Provisional · 1/3."""
    bridge = Synthetic(_paths(tmp_path), _passive())
    await bridge.start()
    bridge.feed(_discharge(15))
    await bridge.outputs.flush()
    (pack,) = bridge.catalog.packs()
    (run,) = bridge.pipelines.usage.runs(pack.pack_id)
    assert run.result.accepted and run.result.reason is None
    assert (run.result.soc_start_pct, run.result.soc_end_pct) == (95, 15)
    assert run.result.net_discharged_kwh == pytest.approx(12.60)
    assert run.result.est_full_kwh == pytest.approx(15.75)

    state, retained = bridge.rec.last(f"jkbms2mqtt/pack/{pack.pack_id}/capacity_estimate")
    assert (state, retained) == ("15.75", True)
    attrs = bridge.rec.json(f"jkbms2mqtt/pack/{pack.pack_id}/capacity_estimate/attributes")
    assert attrs["status"] == "Provisional · 1/3"
    assert attrs["pct_of_nominal"] == 98.0
    assert (attrs["accepted_runs"], attrs["lifetime_accepted_runs"]) == (1, 1)
    assert attrs["result_range_kwh"] == [15.75, 15.75]
    assert attrs["first_valid"]["kwh"] == 15.75
    assert attrs["lifetime_change_pct"] == 0.0 and attrs["lifetime_change_provisional"] is True
    assert attrs["efc_since_monitoring"] == pytest.approx(250 / 314, abs=0.01)
    (listed,) = attrs["runs"]
    assert listed["accepted"] and listed["net_kwh"] == 12.6 and listed["current_mean_a"] == -45.0
    assert listed["temp_min_c"] == 12.0 and listed["segment"] == attrs["segment"]["id"]
    assert attrs["annual"][0]["label"] == "Insufficient results"
    bank, _ = bridge.rec.last("jkbms2mqtt/bank/bank_capacity_estimate")
    bank_attrs = bridge.rec.json("jkbms2mqtt/bank/bank_capacity_estimate/attributes")
    assert bank == "15.75"
    assert (bank_attrs["status"], bank_attrs["availability"]) == ("Provisional", "1/1")
    assert bank_attrs["trend"][0]["kwh"] == 15.75
    await bridge.stop()

    with _db(bridge.paths) as conn:
        rows = conn.execute("SELECT status, profile, estimate_kwh, segment_id FROM runs").fetchall()
    assert rows == [("accepted", "soc_dc_estimate_v1", pytest.approx(15.75), 1)]

    # The result and its identity survive a restart (CAP-06 / CAP-14).
    again = Synthetic(bridge.paths, _passive(), t=bridge.t)
    await again.start()
    estimate = again.pipelines.usage.pack_estimate(pack.pack_id)
    assert estimate.status_label == "Provisional · 1/3" and estimate.estimate_kwh == pytest.approx(15.75)
    await again.stop()


async def test_configured_profile_is_its_own_series(tmp_path: Path) -> None:
    """Non-default run criteria get their own profile id and configuration segment; their
    results never mix into the default profile's estimate."""
    paths = _paths(tmp_path)
    custom = Settings(topology=Topology.PASSIVE_LISTENING, capacity_start_soc_min=95,
                      capacity_end_soc_max=40, capacity_min_drop_pp=50)
    bridge = Synthetic(paths, custom)
    await bridge.start()
    assert bridge.pipelines.usage.profile.profile_id == "soc_dc_estimate_v1[s95,e40,d50]"
    bridge.feed(_discharge(40))
    (pack,) = bridge.catalog.packs()
    (run,) = bridge.pipelines.usage.runs(pack.pack_id)
    assert run.result.accepted and run.result.profile_id == "soc_dc_estimate_v1[s95,e40,d50]"
    assert run.result.est_full_kwh == pytest.approx(12.60 / 0.55)
    await bridge.stop()

    default = Synthetic(paths, _passive(), t=bridge.t)
    await default.start()
    usage = default.pipelines.usage
    first, second = usage.segments()
    assert first.profile_id == "soc_dc_estimate_v1[s95,e40,d50]" and first.end_utc is not None
    assert second.profile_id == "soc_dc_estimate_v1" and second.end_utc is None
    assert usage.pack_estimate(pack.pack_id).status_label == "No valid run yet"
    await default.stop()
    with _db(paths) as conn:
        reasons = [r[0] for r in conn.execute("SELECT reason FROM config_segments ORDER BY 1")]
    assert reasons == ["profile", "start"]
