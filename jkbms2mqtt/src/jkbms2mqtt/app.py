"""Orchestrator for the two operating modes.

**Active polling** ties the pymodbus client, the BmsRunners, MQTT and the
WriteExecutor together: one ``BmsRunner`` per pack and one inbound MQTT
subscription each, a single ``WriteExecutor`` draining the shared write queue,
all sharing one ``pymodbus`` client.

**Passive listening** has no Modbus client at all. A ``PassiveListener`` is fed
from a receive-only byte source; ``/set`` commands are answered with a
rejection and never reach a bus.

Both modes share one ``Catalog`` for the life of the process, persisted in
the SQLite ``Store`` and published on MQTT by a ``CatalogPublisher`` per
session. Two more process-wide catalog sample sinks feed Battery Bank:
a ``LiveTracker`` (bank sensors, published by a ``BankPublisher`` per session)
and the ``UsagePipeline`` (energy, capacity runs; published by a
``UsagePublisher`` per session). Every session is a new energy source, so the
integration never bridges a reconnect.

With the store open, the process also runs the hourly Home Assistant statistics
export (``ha_statistics.export_loop``, only with a ``SUPERVISOR_TOKEN``) and owns
one ``ImportController`` (history import), whose MQTT side every session
announces and subscribes in both topologies. Day / month totals and the import use
the one time zone ``run`` resolves.

Process-wide background tasks (store loop, usage loop, statistics export,
dashboard) never end on an unexpected error: ``store_loop`` survives a failing
store call, the others run under ``keep_running`` (log, back off, start again;
the back-off starts over after a healthy run). Published lifetime counters and
allocated pack numbers are remembered outside the restorable database
(``highwater.py``) and read back from the broker at the start of every session.

Every session ends — cleanly, on an error or cancelled — by publishing retained
``offline`` for its packs and the bridge (``offline_on_exit``): a clean
DISCONNECT discards the will, which would otherwise leave them ``online``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sqlite3
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from aiomqtt import Client as MqttClient
from aiomqtt import Will

from jkbms2mqtt import __version__
from jkbms2mqtt.bank_mqtt import BankPublisher, LiveTracker
from jkbms2mqtt.ble_ingest import TOPIC_PREFIX as BLE_TOPIC_PREFIX
from jkbms2mqtt.ble_ingest import topic_filters
from jkbms2mqtt.ble_source import BleBridge
from jkbms2mqtt.ble_writes import BleWriteManager, PendingJournal
from jkbms2mqtt.bms_runner import BmsRunner
from jkbms2mqtt.capacity import profile_for
from jkbms2mqtt.catalog import Catalog, CatalogEvent
from jkbms2mqtt.catalog_mqtt import CATALOG_SET_TOPIC, CatalogPublisher
from jkbms2mqtt.config import Settings, load_settings
from jkbms2mqtt.dashboard_bbc import note_legacy_files
from jkbms2mqtt.dashboard_sync import DashboardSync, Debouncer
from jkbms2mqtt.entities import writable_by_command_topic_suffix
from jkbms2mqtt.frontend_install import install_frontend
from jkbms2mqtt.ha_statistics import export_loop
from jkbms2mqtt.highwater import BANK_TOPIC_PREFIX, PACK_TOPIC_PREFIX, HighWater
from jkbms2mqtt.import_mqtt import IMPORT_SET_TOPIC, ImportController
from jkbms2mqtt.mqtt import (
    BRIDGE_AVAILABILITY_TOPIC,
    bridge_discovery_messages,
    mode_state_message,
    orphan_removals,
    pack_availability_topic,
    render,
    tier_state_messages,
)
from jkbms2mqtt.options_migration import OptionsUnavailable, migrate
from jkbms2mqtt.packs import load_known_packs, save_known_packs, scan_bus
from jkbms2mqtt.passive_listener import PassiveListener, pump
from jkbms2mqtt.passive_source import chunks_for
from jkbms2mqtt.protocol.jk_modbus import RT_FIELDS_BEYOND_NATIVE_FRAME
from jkbms2mqtt.store import Store, StoreError, StoreWriter, save_job
from jkbms2mqtt.transport import ModbusClient, build_client, connect_with_backoff
from jkbms2mqtt.usage import RestoredUsage, UsagePipeline, default_time_zone, load_restored
from jkbms2mqtt.usage_mqtt import UsagePublisher
from jkbms2mqtt.write_executor import WriteExecutor, WriteRequest
from jkbms2mqtt.write_ledger import WriteLedger

logger = logging.getLogger(__name__)

# Home Assistant's config dir, mounted into the add-on via the
# `homeassistant_config` map in config.yaml.
HA_CONFIG_DIR = Path("/homeassistant")
# The add-on's persistent storage (frontend install state lives here).
DATA_DIR = Path("/data")
# How often the Battery Bank dashboard checks for a settled catalog change.
DASHBOARD_CHECK_S = 1.0
# Bluetooth writes in flight, across MQTT sessions and restarts (ble_writes, item 6).
BLE_PENDING_WRITES_FILE = "ble_pending_writes.json"


def configure_logging(settings: Settings) -> None:
    """Set up root logging.

    ``force=True`` is essential — it overrides any handler that ``aiomqtt`` or
    ``pymodbus`` may have attached before we got here. Without it the
    ``basicConfig`` call is a no-op once those libraries have touched the root
    logger, and DEBUG output disappears even when the user asks for it.
    """
    logging.basicConfig(
        level=getattr(logging, settings.log_level.value.upper()),
        format=(
            '{"ts":"%(asctime)s","level":"%(levelname)s",'
            '"module":"%(name)s","msg":%(message)r}'
        ),
        force=True,
    )
    if settings.recording_enabled:
        # Route pymodbus' transaction-level hex dumps to our log pipeline.
        logging.getLogger("pymodbus").setLevel(logging.DEBUG)


# How long to keep reading retained discovery configs. MQTT has no
# end-of-retained marker, so this is a settle window: collection stops once
# nothing new has arrived for this long.
DISCOVERY_SETTLE_S = 2.0


# The catalog is written on every change, and with its last-seen times this often.
CATALOG_SAVE_S = 60.0
# How often to check whether the daily snapshot to /config is due.
SNAPSHOT_CHECK_S = 3600.0
# Background tasks: back-off after an unexpected error, doubling up to the maximum.
TASK_INITIAL_BACKOFF_S = 5.0
TASK_MAX_BACKOFF_S = 300.0
# A background task that ran at least this long was healthy: its back-off starts over.
TASK_HEALTHY_S = 600.0
# How often the usage pipeline settles a coalesced configuration change (``usage_loop``).
USAGE_TICK_S = 1.0
# Clean end of a session: at most this long to mark the bridge and its packs offline.
OFFLINE_PUBLISH_TIMEOUT_S = 2.0
# Catalog changes within this long open one configuration segment (pack discovery,
# nominals learned): a fresh install starts with one segment, not one per pack.
SEGMENT_COALESCE_S = 30.0


def open_catalog(
    settings: Settings,
    *,
    open_store: Callable[[], Store],
    known: list[int],
    monotonic: Callable[[], float] = time.monotonic,
    utc: Callable[[], datetime] = lambda: datetime.now(UTC),
    high_water: HighWater | None = None,
) -> tuple[Catalog, StoreWriter | None]:
    """The process's catalog, loaded from the store, seeded on first start.

    A store that cannot be opened is logged and the bridge runs on with an
    in-memory catalog: monitoring matters more than the history.

    Pack numbers are allocated above the highest one in ``high_water`` (which
    survives a restore of an older snapshot) and every allocation is recorded
    there. With an explicit ``bms_ids`` (both topologies) the packs at other
    addresses are not expected (``Catalog.restrict_expected``): they leave the
    bank totals and the Battery Bank dashboard, and stay in the catalog.
    """
    marks = high_water or HighWater()
    writer: StoreWriter | None = None
    state = None
    try:
        store = open_store()
    except (StoreError, OSError, sqlite3.Error) as exc:
        logger.error("store: cannot open the database (%s); the pack catalog is not saved", exc)
    else:
        writer = StoreWriter(store)
        state = store.load_catalog()
    catalog = Catalog.for_settings(
        settings, state, monotonic=monotonic, utc=utc,
        min_next_pack_number=marks.max_pack_number + 1,
    )
    # Marks of packs the restored catalog does not know: their numbers stay
    # reserved (before seeding allocates any), their counters must never floor
    # a pack created later.
    marks.forget_unknown({p.pack_id for p in catalog.packs()})
    catalog.raise_next_number(marks.max_pack_number + 1)
    catalog.seed([*known, *settings.bms_ids])
    if settings.bms_ids:
        catalog.restrict_expected(settings.bms_ids)
    attach_high_water(catalog, marks)
    if writer is not None:
        attach_store(catalog, writer)
    return catalog, writer


def attach_high_water(catalog: Catalog, marks: HighWater) -> None:
    """Record the highest allocated pack number outside the database, now and on change."""

    def record(event: CatalogEvent = CatalogEvent.STRUCTURE) -> None:
        if event is CatalogEvent.STRUCTURE:
            marks.observe_pack_number(catalog.state().next_pack_number - 1)
            marks.save()

    catalog.subscribe(record)
    record()


def adopt_learned_marks(catalog: Catalog, pipelines: Pipelines) -> None:
    """After the retained counters were read back (``HighWater.learn``): drop the
    marks of pack ids the catalog does not know (allocated after the restored
    snapshot), allocate above every number seen, and raise restored counters."""
    marks = pipelines.high_water
    marks.forget_unknown({p.pack_id for p in catalog.packs()})
    catalog.raise_next_number(marks.max_pack_number + 1)
    pipelines.usage.apply_high_water(marks)


def attach_store(catalog: Catalog, writer: StoreWriter) -> None:
    """Save the catalog on every structural change, and once now."""

    def save(event: CatalogEvent = CatalogEvent.STRUCTURE) -> None:
        if event is CatalogEvent.STRUCTURE:
            state = catalog.state()
            writer.submit(save_job(state))

    catalog.subscribe(save)
    save()


@dataclass
class Pipelines:
    """The process-wide sample sinks behind the bank and usage sensors, and the
    history import (``None`` without a usable store)."""

    usage: UsagePipeline
    tracker: LiveTracker
    imports: ImportController | None = None
    high_water: HighWater = field(default_factory=HighWater)

    def close(self) -> None:
        """Clean stop: checkpoint every open minute."""
        self.usage.close()
        self.usage.detach()


async def start_pipelines(
    settings: Settings,
    catalog: Catalog,
    writer: StoreWriter | None,
    *,
    tz: ZoneInfo,
    now: datetime,
    high_water: HighWater | None = None,
) -> Pipelines:
    """Restore the usage state and attach the sinks to the catalog.

    When the stored usage cannot be read (or there is no store) the pipeline
    runs without it and publishes no lifetime counters: writing fresh counters
    over unread ones would lose the lifetime totals, and publishing them would
    move a ``total_increasing`` sensor back to 0. Restored counters below the
    published high-water marks are raised to them.
    """
    marks = high_water or HighWater()
    restored: RestoredUsage | None = None
    submit = None if writer is None else writer.submit
    if writer is not None:
        try:
            restored = await writer.run(load_restored(now))
        except (sqlite3.Error, OSError, ValueError, KeyError, TypeError) as exc:
            logger.error(
                "usage: cannot read the stored usage (%s: %s); energy and capacity are not "
                "saved this run", type(exc).__name__, exc,
            )
            submit = None
    missing = RT_FIELDS_BEYOND_NATIVE_FRAME if settings.passive else frozenset()
    profile = profile_for(
        settings.capacity_start_soc_min, settings.capacity_end_soc_max, settings.capacity_min_drop_pp
    )
    usage = UsagePipeline(
        catalog, profile=profile, tz=tz, restored=restored, submit=submit, missing_fields=missing,
        counters_known=submit is not None, segment_coalesce_s=SEGMENT_COALESCE_S,
    )
    usage.apply_high_water(marks)
    usage.attach()
    tracker = LiveTracker(catalog, missing_fields=missing)
    tracker.attach()
    imports = None
    if writer is not None and submit is not None:
        # Same time zone as the live day / month totals; publishes through the session
        # that is current (``session_outputs`` binds it).
        imports = ImportController(
            catalog=catalog, writer=writer, publish=_unpublished, tz=tz,
            discovery_prefix=settings.discovery_prefix, on_runs=usage.add_runs,
        )
    return Pipelines(usage=usage, tracker=tracker, imports=imports, high_water=marks)


async def _unpublished(topic: str, payload: str, qos: int = 0, retain: bool = False) -> None:
    """Before the first session: the report goes out when a session announces it."""


def start_statistics_export(
    writer: StoreWriter | None, token: str | None
) -> asyncio.Task[None] | None:
    """The hourly statistics export, once per process: needs the store and the
    Supervisor token (``homeassistant_api``). ``export_loop`` never raises."""
    if writer is None or not token:
        logger.info("statistics: export to Home Assistant off (no store or no SUPERVISOR_TOKEN)")
        return None
    return asyncio.create_task(keep_running("statistics export", lambda: export_loop(writer, token=token)))


async def keep_running(
    name: str,
    body: Callable[[], Awaitable[None]],
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    initial_s: float = TASK_INITIAL_BACKOFF_S,
    max_s: float = TASK_MAX_BACKOFF_S,
    healthy_s: float = TASK_HEALTHY_S,
    monotonic: Callable[[], float] = time.monotonic,
) -> None:
    """Run a process-wide background task for good: an unexpected error (or an
    unexpected return) is logged and the task starts again after a back-off.
    Nothing supervises these tasks, so without this one error would end them
    silently for the rest of the process. A run that lasted at least
    ``healthy_s`` resets the back-off: a rare failure days apart starts again
    after ``initial_s``, not after the maximum."""
    backoff = initial_s
    while True:
        started = monotonic()
        try:
            await body()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            error: Exception | None = exc
        else:
            error = None
        if monotonic() - started >= healthy_s:
            backoff = initial_s
        if error is not None:
            logger.error("%s: unexpected error; restarting in %.0f s", name, backoff, exc_info=error)
        else:
            logger.warning("%s: ended unexpectedly; restarting in %.0f s", name, backoff)
        await sleep(backoff)
        backoff = min(backoff * 2, max_s)


@dataclass
class SessionOutputs:
    """Bank and usage sensors of one MQTT session."""

    bank: BankPublisher
    usage: UsagePublisher
    imports: ImportController | None = None

    async def flush(self) -> None:
        await self.bank.flush()
        await self.usage.flush()

    def resend_all(self) -> None:
        self.bank.resend_all()
        self.usage.resend_all()

    async def announce_imports(self) -> None:
        """History import entities and report: on connect and on Home Assistant's birth."""
        if self.imports is not None:
            await self.imports.publish_discovery()
            await self.imports.publish_report()

    def handle_command(self, topic: str, payload: str) -> bool:
        """``jkbms2mqtt/import/set``: True when ``topic`` was this session's to handle."""
        if topic != IMPORT_SET_TOPIC:
            return False
        if self.imports is None:
            logger.warning("import: command ignored: the store is not available")
        else:
            self.imports.submit(payload)
        return True


def session_outputs(
    settings: Settings,
    catalog: Catalog,
    pipelines: Pipelines,
    publish: Callable[[str, str, int, bool], Awaitable[None]],
    *,
    monotonic: Callable[[], float] = time.monotonic,
) -> SessionOutputs:
    """A new session: a new energy source, and the sensors announced afresh."""
    pipelines.usage.new_source()
    if pipelines.imports is not None:
        pipelines.imports.publish = publish
    return SessionOutputs(
        bank=BankPublisher(
            tracker=pipelines.tracker, publish=publish,
            discovery_prefix=settings.discovery_prefix, monotonic=monotonic,
        ),
        usage=UsagePublisher(
            pipeline=pipelines.usage, catalog=catalog, publish=publish,
            discovery_prefix=settings.discovery_prefix, high_water=pipelines.high_water,
        ),
        imports=pipelines.imports,
    )


def offline_messages(bms_names: Iterable[str]) -> list[tuple[str, str]]:
    """Retained ``offline`` for every pack's availability topic, then the bridge's."""
    topics = [pack_availability_topic(name) for name in dict.fromkeys(bms_names)]
    return [(topic, "offline") for topic in (*topics, BRIDGE_AVAILABILITY_TOPIC)]


async def publish_offline(
    publish: Callable[[str, str, int, bool], Awaitable[None]],
    bms_names: Iterable[str],
    *,
    timeout_s: float = OFFLINE_PUBLISH_TIMEOUT_S,
) -> bool:
    """Mark the packs and the bridge offline (retained); False when that failed.

    The broker publishes the bridge's will only when the connection drops: a clean
    DISCONNECT discards it, so without this a stopped add-on leaves every
    availability topic retained ``online``. Bounded by ``timeout_s`` and never
    raising, so neither a slow nor a dead broker can hold up a shutdown.
    """
    try:
        async with asyncio.timeout(timeout_s):
            for topic, payload in offline_messages(bms_names):
                await publish(topic, payload, 1, True)
    except TimeoutError:
        logger.warning("mqtt: could not mark the bridge offline within %.0f s", timeout_s)
        return False
    except Exception as exc:
        logger.warning("mqtt: could not mark the bridge offline (%s: %s)", type(exc).__name__, exc)
        return False
    return True


@dataclass
class OfflineNotice:
    """What ``offline_on_exit`` marks offline: the session sets ``bms_names`` once its
    packs are known (the bridge itself always)."""

    bms_names: Callable[[], Iterable[str]] = lambda: ()


@asynccontextmanager
async def offline_on_exit(
    publish: Callable[[str, str, int, bool], Awaitable[None]],
    *,
    timeout_s: float = OFFLINE_PUBLISH_TIMEOUT_S,
) -> AsyncIterator[OfflineNotice]:
    """Around a session, inside its still-open client: on every exit — normal, an
    error, a cancellation — publish retained ``offline`` for its packs and the
    bridge (``publish_offline``) before the client disconnects."""
    notice = OfflineNotice()
    try:
        yield notice
    finally:
        await publish_offline(publish, notice.bms_names(), timeout_s=timeout_s)


async def store_loop(
    catalog: Catalog,
    writer: StoreWriter,
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    utc: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    """Periodic catalog save (last-seen, T) and the daily /config snapshot.

    A failing store call (disk full, a locked or damaged file) is logged and the
    loop goes on after a back-off (doubling, at most ``TASK_MAX_BACKOFF_S``): one
    error must not stop every later save for the rest of the process.
    """
    since_snapshot = SNAPSHOT_CHECK_S
    backoff = TASK_INITIAL_BACKOFF_S
    while True:
        try:
            if since_snapshot >= SNAPSHOT_CHECK_S:
                since_snapshot = 0.0
                await writer.run(lambda store: store.maybe_daily_snapshot(utc()))
            await sleep(CATALOG_SAVE_S)
            since_snapshot += CATALOG_SAVE_S
            state = catalog.state()
            await writer.run(save_job(state))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("store: periodic save failed (%s: %s); retrying in %.0f s",
                         type(exc).__name__, exc, backoff)
            await sleep(backoff)
            backoff = min(backoff * 2, TASK_MAX_BACKOFF_S)
        else:
            backoff = TASK_INITIAL_BACKOFF_S


async def usage_loop(
    usage: UsagePipeline, *, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
) -> None:
    """Every second, process-wide: settle a coalesced configuration change.

    Independent of MQTT (``UsagePublisher.flush`` only runs while a session is
    up), so a segment opened during a broker outage still settles on time.
    """
    while True:
        usage.tick()
        await sleep(USAGE_TICK_S)


async def _catalog_loop(  # pragma: no cover - top-level glue
    catalog: Catalog,
    publisher: CatalogPublisher,
    check: Callable[[], Awaitable[None]],
    outputs: SessionOutputs,
) -> None:
    """Every second: availability checks, freshness transitions, manifest,
    bank sensors (rate-limited) and usage / capacity sensors (per minute)."""
    while True:
        await publisher.flush()
        await outputs.flush()
        await asyncio.sleep(STALE_CHECK_S)
        await check()
        catalog.tick(time.monotonic())


def _catalog_publisher(  # pragma: no cover - MQTT glue
    settings: Settings, catalog: Catalog, publish: Callable[[str, str, int, bool], Awaitable[None]]
) -> CatalogPublisher:
    publisher = CatalogPublisher(
        catalog=catalog,
        publish=publish,
        discovery_prefix=settings.discovery_prefix,
        topology=settings.mode,
        monotonic=time.monotonic,
    )
    publisher.attach()
    return publisher


def is_ha_birth(topic: str, payload: str, status_topic: str) -> bool:
    """True when *topic*/*payload* is Home Assistant announcing it has started.

    HA publishes ``online`` to its birth topic (``homeassistant/status`` by
    default) on start, and ``offline`` as its will. Only the birth interests
    us: it means HA has just resubscribed and may be missing state, so the
    bridge re-announces everything. An empty ``status_topic`` disables this.
    """
    if not status_topic:
        return False
    return topic == status_topic and payload.strip().lower() == "online"


async def _clean_orphaned_discovery(  # pragma: no cover - MQTT glue
    mqtt: MqttClient, settings: Settings, keep: list[int]
) -> None:
    """Clear retained discovery configs of packs no longer in ``bms_ids``.

    Called before the command-topic subscriptions on purpose: ``mqtt.messages``
    is one shared queue, so draining it here while ``/set`` topics were already
    subscribed could swallow a user's write. Until we subscribe to them, no
    command can arrive.

    Which topics get cleared is decided by ``mqtt.orphan_removals`` — pure and
    unit-tested. This function only does the broker conversation.
    """
    wildcard = f"{settings.discovery_prefix}/+/+/config"
    await mqtt.subscribe(wildcard, qos=0)
    seen: list[str] = []
    messages = aiter(mqtt.messages)
    try:
        while True:
            message = await asyncio.wait_for(anext(messages), DISCOVERY_SETTLE_S)
            # An already-cleared config replays as an empty payload; skip it.
            if message.retain and message.payload:
                seen.append(str(message.topic))
    except TimeoutError:
        pass
    finally:
        await mqtt.unsubscribe(wildcard)

    removals = orphan_removals(seen, settings=settings, keep=keep)
    for removal in removals:
        topic, payload = render(removal)
        await mqtt.publish(topic, payload=payload, qos=1, retain=True)
        logger.info("cleared orphaned discovery config: %s", topic)
    logger.info(
        "orphaned-discovery cleanup: %d retained config(s) on the broker, %d cleared",
        len(seen),
        len(removals),
    )
    if removals:
        # Let Home Assistant drop those entities before new discovery may claim
        # their ids (moving a pack to a new address relies on this).
        await asyncio.sleep(DISCOVERY_SETTLE_S)


async def _learn_retained_counters(  # pragma: no cover - MQTT glue
    mqtt: MqttClient, catalog: Catalog, pipelines: Pipelines
) -> None:
    """Read the retained lifetime counters back into the high-water marks, and
    the pack numbers they prove into the catalog (``adopt_learned_marks``).

    Like ``_clean_orphaned_discovery``: before any command subscription, so
    draining the shared message queue cannot swallow a command. What a topic
    means is decided by ``HighWater.learn`` (pure, unit-tested).
    """
    topics = (f"{PACK_TOPIC_PREFIX}+/+", f"{BANK_TOPIC_PREFIX}+")
    for topic in topics:
        await mqtt.subscribe(topic, qos=0)
    learned = 0
    messages = aiter(mqtt.messages)
    try:
        while True:
            message = await asyncio.wait_for(anext(messages), DISCOVERY_SETTLE_S)
            if message.retain and message.payload:
                payload = bytes(message.payload).decode(errors="replace")
                learned += pipelines.high_water.learn(str(message.topic), payload)
    except TimeoutError:
        pass
    finally:
        for topic in topics:
            await mqtt.unsubscribe(topic)
    logger.info("high-water: %d retained counter state(s) read back", learned)
    adopt_learned_marks(catalog, pipelines)
    await asyncio.to_thread(pipelines.high_water.save)


# A dropped broker connection ends the session; aiomqtt does not reconnect on
# its own, so `run` rebuilds it with this backoff (#35).
MQTT_INITIAL_BACKOFF_S = 1.0
MQTT_MAX_BACKOFF_S = 30.0


def _mqtt_client(settings: Settings) -> MqttClient:  # pragma: no cover - MQTT glue
    will = Will(topic=BRIDGE_AVAILABILITY_TOPIC, payload=b"offline", qos=1, retain=True)
    return MqttClient(
        hostname=settings.mqtt_host,
        port=settings.mqtt_port,
        username=settings.mqtt_user or None,
        password=settings.mqtt_password or None,
        will=will,
    )


async def _announce_bridge(  # pragma: no cover - MQTT glue
    mqtt: MqttClient, settings: Settings
) -> None:
    """Bridge LWT, write tiers, mode, and the bridge device's discovery.

    The write tiers back the bridge's tier sensors and gate the availability
    of every control, so they go out before any discovery that references
    them.
    """
    await mqtt.publish(BRIDGE_AVAILABILITY_TOPIC, b"online", qos=1, retain=True)
    for topic, payload in (*tier_state_messages(settings), mode_state_message(settings)):
        await mqtt.publish(topic, payload=payload, qos=1, retain=True)
    for message in bridge_discovery_messages(discovery_prefix=settings.discovery_prefix):
        config_topic, config_payload = render(message)
        await mqtt.publish(config_topic, payload=config_payload, qos=1, retain=True)


def _retained_publish(  # pragma: no cover - MQTT glue
    mqtt: MqttClient,
) -> Callable[[str, str, int, bool], Awaitable[None]]:
    async def publish(topic: str, payload: str, qos: int, retain: bool) -> None:
        await mqtt.publish(topic, payload=payload, qos=qos, retain=retain)

    return publish


async def _supervise(  # pragma: no cover - top-level glue
    tasks: list[asyncio.Task[None]], shutdown_event: asyncio.Event
) -> None:
    """Wait for shutdown or for a task to fall over, whichever comes first.

    Waiting on shutdown alone let a task that raised die unnoticed — its
    exception sat unretrieved until the shutdown gather swallowed it, and that
    pack silently stopped updating (#35).
    """
    waiter = asyncio.create_task(shutdown_event.wait())
    try:
        done, _ = await asyncio.wait([*tasks, waiter], return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (*tasks, waiter):
            task.cancel()
        await asyncio.gather(*tasks, waiter, return_exceptions=True)

    for task in done:
        if task is waiter or task.cancelled():
            continue
        exc = task.exception()
        if exc is not None:
            raise exc
        raise RuntimeError("a bridge task exited unexpectedly")


async def _run_session(  # pragma: no cover - top-level glue
    settings: Settings,
    client: ModbusClient,
    ledger: WriteLedger,
    shutdown_event: asyncio.Event,
    ids: list[int],
    *,
    catalog: Catalog,
    pipelines: Pipelines,
) -> None:
    """One MQTT connection's lifetime: publish, subscribe, poll until it ends.

    Returns normally only when shutdown was requested. Any other exit — the
    broker dropping, a poll task raising — propagates, so the caller can
    rebuild the session rather than limping on with dead tasks.

    The runners are constructed here on purpose: a reconnect therefore
    re-announces discovery and republishes every state topic, because a broker
    that restarted may have lost its retained set.
    """
    async with _mqtt_client(settings) as mqtt, offline_on_exit(_retained_publish(mqtt)) as notice:
        await _announce_bridge(mqtt, settings)

        async def publish(topic: str, payload: str, qos: int = 0, retain: bool = False) -> None:
            await mqtt.publish(topic, payload=payload, qos=qos, retain=retain)

        async def publish_write_output(topic: str, payload: str) -> None:
            await publish(topic, payload, qos=1, retain=False)

        # Per-BMS runners
        runners = [
            BmsRunner(
                client=client,
                settings=settings,
                slave_addr=sid,
                bms_name=f"{settings.bms_name_prefix}_{sid}",
                publish=publish,
                ledger=ledger,
                catalog=catalog,
                on_settings=pipelines.tracker.on_settings,
            )
            for sid in ids
        ]
        bms_by_name = {r.bms_name: r for r in runners}
        notice.bms_names = lambda: [r.bms_name for r in runners]

        # A new session means a possibly-new broker: re-send every retained
        # value rather than trusting a retained set that may not have survived.
        # Runners are built per session so their caches are already empty; this
        # states the guarantee rather than relying on where they are created.
        for r in runners:
            r.force_full_republish()

        # Single write queue, single executor task
        write_queue: asyncio.Queue[WriteRequest] = asyncio.Queue()
        executor = WriteExecutor(
            client=client, settings=settings, publish=publish_write_output,
            ledger=ledger, catalog=catalog,
        )

        # Opt-in: clear retained discovery configs of packs that are no longer
        # configured. Must happen before the /set subscriptions below — see the
        # helper's docstring.
        if settings.clean_orphaned_discovery:
            if settings.bms_ids:
                await _clean_orphaned_discovery(mqtt, settings, ids)
            else:
                # One scan is no proof a pack is gone: a pack that missed it
                # would lose its device, area and names in Home Assistant.
                logger.info(
                    "orphaned-discovery cleanup skipped: bms_ids is auto. List the "
                    "packs in bms_ids to remove the entities of others"
                )

        await _learn_retained_counters(mqtt, catalog, pipelines)

        # Always subscribe to every /set topic. The write executor enforces tier
        # gating and publishes a structured error to <bms>/error if a user posts
        # to a parameter whose tier is disabled by config — so the user gets
        # immediate, visible feedback instead of a silent drop.
        lookup = writable_by_command_topic_suffix()
        for r in runners:
            for suffix in lookup:
                await mqtt.subscribe(f"{r.bms_name}/{suffix}", qos=1)

        # HA's birth message. Its retained state can outlive a Home Assistant
        # restart, but not a broker that lost it — and the bridge cannot tell
        # the difference from here, so it re-sends everything when HA says it
        # is back.
        if settings.ha_status_topic:
            await mqtt.subscribe(settings.ha_status_topic, qos=1)
        await mqtt.subscribe(CATALOG_SET_TOPIC, qos=1)
        await mqtt.subscribe(IMPORT_SET_TOPIC, qos=1)
        publisher = _catalog_publisher(settings, catalog, publish)
        outputs = session_outputs(settings, catalog, pipelines, publish)
        await outputs.announce_imports()

        async def check_runners() -> None:
            for r in runners:
                await r.check_freshness()

        tasks: list[asyncio.Task[None]] = [
            asyncio.create_task(r.poll_loop()) for r in runners
        ]
        tasks.append(asyncio.create_task(executor.run(write_queue)))
        tasks.append(asyncio.create_task(_catalog_loop(catalog, publisher, check_runners, outputs)))

        async def dispatch() -> None:
            lookup = writable_by_command_topic_suffix()
            async for message in mqtt.messages:
                topic = str(message.topic)
                payload = bytes(message.payload).decode(errors="replace")
                if is_ha_birth(topic, payload, settings.ha_status_topic):
                    logger.info(
                        "Home Assistant is online — re-announcing discovery and "
                        "re-sending all retained state"
                    )
                    for r in runners:
                        await r.resend_all()
                    publisher.resend_all()
                    outputs.resend_all()
                    await outputs.announce_imports()
                    continue
                if topic == CATALOG_SET_TOPIC:
                    publisher.handle_command(payload)
                    continue
                if outputs.handle_command(topic, payload):
                    continue
                bms_name, _, suffix = topic.partition("/")
                runner = bms_by_name.get(bms_name)
                if runner is None:
                    continue
                entity = lookup.get(suffix)
                if entity is None:
                    continue
                await write_queue.put(
                    WriteRequest(
                        bms_name=bms_name,
                        slave_addr=runner.slave_addr,
                        object_id=entity.object_id,
                        raw_payload=payload,
                    )
                )

        tasks.append(asyncio.create_task(dispatch()))
        try:
            await _supervise(tasks, shutdown_event)
        finally:
            publisher.detach()


# Passive listening: how often packs are checked for staleness.
STALE_CHECK_S = 1.0
# Active polling with bms_ids auto: wait between scans while nothing answers.
RESCAN_S = 30.0
SCAN_TIMEOUT_S = 0.5


async def _run_passive_session(  # pragma: no cover - top-level glue
    settings: Settings,
    shutdown_event: asyncio.Event,
    catalog: Catalog,
    pipelines: Pipelines,
    *,
    first: bool,
) -> None:
    """One MQTT connection's lifetime in passive listening.

    The listener — and its connection to the bus — is rebuilt per session,
    like the runners of active polling, so a reconnect re-announces
    everything.
    """
    async with _mqtt_client(settings) as mqtt, offline_on_exit(_retained_publish(mqtt)) as notice:
        await _announce_bridge(mqtt, settings)

        async def publish(topic: str, payload: str, qos: int = 0, retain: bool = False) -> None:
            await mqtt.publish(topic, payload=payload, qos=qos, retain=retain)

        def packs_changed(ids: list[int]) -> None:
            if not ids:
                return  # never shrink to nothing; see PassiveListener.check_stale
            if settings.auto_discover:
                save_known_packs(ids)

        listener = PassiveListener(
            settings=settings,
            publish=publish,
            monotonic=time.monotonic,
            known=[] if settings.bms_ids else load_known_packs(),
            on_packs_changed=packs_changed,
            start_offline=first,
            catalog=catalog,
            on_settings=pipelines.tracker.on_settings,
            on_reconnect=pipelines.usage.new_source,
        )
        notice.bms_names = lambda: [listener.bms_name(a) for a in listener.packs]

        # Before any pack is announced: a pack that moved to a new address
        # must give up its old ids first, so the new device can take them.
        if settings.clean_orphaned_discovery:
            if listener.expected:
                await _clean_orphaned_discovery(mqtt, settings, listener.expected)
            else:
                logger.info(
                    "orphaned-discovery cleanup skipped: no pack known yet. It runs "
                    "on the next start, or list the packs in bms_ids"
                )
        await _learn_retained_counters(mqtt, catalog, pipelines)
        await listener.start()

        # Every /set topic of every pack, so a write attempt is answered with a
        # rejection instead of silence.
        await mqtt.subscribe("+/control/+/set", qos=1)
        if settings.ha_status_topic:
            await mqtt.subscribe(settings.ha_status_topic, qos=1)
        await mqtt.subscribe(CATALOG_SET_TOPIC, qos=1)
        await mqtt.subscribe(IMPORT_SET_TOPIC, qos=1)
        publisher = _catalog_publisher(settings, catalog, publish)
        outputs = session_outputs(settings, catalog, pipelines, publish)
        await outputs.announce_imports()

        async def dispatch() -> None:
            async for message in mqtt.messages:
                topic = str(message.topic)
                payload = bytes(message.payload).decode(errors="replace")
                if is_ha_birth(topic, payload, settings.ha_status_topic):
                    logger.info("Home Assistant is online — re-announcing everything")
                    await listener.resend_all()
                    publisher.resend_all()
                    outputs.resend_all()
                    await outputs.announce_imports()
                    continue
                if topic == CATALOG_SET_TOPIC:
                    publisher.handle_command(payload)
                    continue
                if outputs.handle_command(topic, payload):
                    continue
                bms_name, _, suffix = topic.partition("/")
                if listener.address_of(bms_name) is not None:
                    await listener.reject_write(bms_name, suffix)

        tasks = [
            asyncio.create_task(pump(listener, lambda: chunks_for(settings))),
            asyncio.create_task(
                _catalog_loop(catalog, publisher, listener.check_stale, outputs)
            ),
            asyncio.create_task(dispatch()),
        ]
        try:
            await _supervise(tasks, shutdown_event)
        finally:
            publisher.detach()


async def handle_ble_message(
    bridge: BleBridge, writes: BleWriteManager, topic: str, payload: bytes, *, retained: bool
) -> bool:
    """Route one message of a bluetooth session: gateway topics to the bridge,
    ``<bms_name>/control/<name>/set`` to the write manager. True when handled.

    A retained ``/set`` is ignored: a command must be issued now, not replayed.
    """
    if topic.startswith(f"{BLE_TOPIC_PREFIX}/"):
        await bridge.handle(topic, payload, retained=retained)
        return True
    bms_name, _, suffix = topic.partition("/")
    if (bridge.address_of(bms_name) is None or not suffix.startswith("control/")
            or not suffix.endswith("/set")):
        return False
    if retained:
        logger.warning("ble write: retained command on %s ignored", topic)
        return True
    object_id = suffix.removeprefix("control/").removesuffix("/set")
    await writes.submit(bms_name, object_id, payload.decode(errors="replace"))
    return True


async def _run_ble_session(  # pragma: no cover - top-level glue
    settings: Settings,
    shutdown_event: asyncio.Event,
    catalog: Catalog,
    pipelines: Pipelines,
    *,
    first: bool,
    journal: PendingJournal,
) -> None:
    """One MQTT connection's lifetime with protocol bluetooth (CONTRACT_V2).

    Like passive listening, every pack is rebuilt per session so a reconnect
    re-announces everything; the gateway's frames arrive on the same broker.
    ``journal`` outlives the session: a write it cut off is reported
    UNKNOWN_OUTCOME by the next one.
    """
    async with _mqtt_client(settings) as mqtt, offline_on_exit(_retained_publish(mqtt)) as notice:
        await _announce_bridge(mqtt, settings)

        async def publish(topic: str, payload: str, qos: int = 0, retain: bool = False) -> None:
            await mqtt.publish(topic, payload=payload, qos=qos, retain=retain)

        bridge = BleBridge(
            settings=settings, publish=publish, monotonic=time.monotonic, catalog=catalog,
            on_settings=pipelines.tracker.on_settings, start_offline=first,
        )
        writes = BleWriteManager(settings=settings, bridge=bridge, catalog=catalog,
                                 publish=publish, journal=journal)
        bridge.on_readback = writes.on_readback
        bridge.on_ack = writes.on_ack
        notice.bms_names = lambda: [bridge.bms_name(a) for a in bridge.addresses]
        pipelines.usage.new_source()

        if settings.clean_orphaned_discovery:
            await _clean_orphaned_discovery(mqtt, settings, bridge.addresses)
        await _learn_retained_counters(mqtt, catalog, pipelines)
        await bridge.start()
        # Writes an earlier session left pending end UNKNOWN_OUTCOME now (item 6).
        await writes.recover()

        for gateway in bridge.gateways:
            for topic in topic_filters(gateway):
                await mqtt.subscribe(topic, qos=1)
        await mqtt.subscribe("+/control/+/set", qos=1)
        if settings.ha_status_topic:
            await mqtt.subscribe(settings.ha_status_topic, qos=1)
        await mqtt.subscribe(CATALOG_SET_TOPIC, qos=1)
        await mqtt.subscribe(IMPORT_SET_TOPIC, qos=1)
        publisher = _catalog_publisher(settings, catalog, publish)
        outputs = session_outputs(settings, catalog, pipelines, publish)
        await outputs.announce_imports()

        async def dispatch() -> None:
            async for message in mqtt.messages:
                topic = str(message.topic)
                raw = bytes(message.payload)
                payload = raw.decode(errors="replace")
                if is_ha_birth(topic, payload, settings.ha_status_topic):
                    logger.info("Home Assistant is online — re-announcing everything")
                    await bridge.resend_all()
                    publisher.resend_all()
                    outputs.resend_all()
                    await outputs.announce_imports()
                    continue
                if topic == CATALOG_SET_TOPIC:
                    publisher.handle_command(payload)
                    continue
                if outputs.handle_command(topic, payload):
                    continue
                await handle_ble_message(bridge, writes, topic, raw, retained=message.retain)

        async def check() -> None:
            await bridge.check_stale()
            await writes.tick()

        tasks = [
            asyncio.create_task(_catalog_loop(catalog, publisher, check, outputs)),
            asyncio.create_task(dispatch()),
        ]
        try:
            await _supervise(tasks, shutdown_event)
        finally:
            publisher.detach()


async def _resolve_active_ids(  # pragma: no cover - top-level glue
    settings: Settings, shutdown_event: asyncio.Event
) -> list[int]:
    """The packs to poll: ``bms_ids``, or a bus scan when it is ``auto``."""
    if settings.bms_ids:
        return list(settings.bms_ids)
    while not shutdown_event.is_set():
        scanner = build_client(settings, timeout_s=SCAN_TIMEOUT_S, retries=0)
        try:
            await connect_with_backoff(scanner)
            found = await scan_bus(scanner)
        finally:
            scanner.close()
        if found:
            return found
        logger.warning("scan: no pack answered; scanning again in %.0f s", RESCAN_S)
        try:
            await asyncio.wait_for(shutdown_event.wait(), timeout=RESCAN_S)
        except TimeoutError:
            pass
    return []


async def _run_with_backoff(  # pragma: no cover - top-level glue
    session: Callable[[], Awaitable[None]], shutdown_event: asyncio.Event
) -> None:
    """Run sessions until shutdown, rebuilding each one that ends (#35)."""
    backoff = MQTT_INITIAL_BACKOFF_S
    while not shutdown_event.is_set():
        try:
            await session()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "bridge session ended (%s: %s) — restarting in %.1fs",
                type(exc).__name__, exc, backoff,
            )
            try:
                await asyncio.wait_for(shutdown_event.wait(), timeout=backoff)
            except TimeoutError:
                pass  # backoff elapsed; go round again
            backoff = min(backoff * 2, MQTT_MAX_BACKOFF_S)
        else:
            backoff = MQTT_INITIAL_BACKOFF_S


async def run(settings: Settings) -> None:  # pragma: no cover - top-level glue
    """Run the bridge until SIGTERM / SIGINT, rebuilding the session as needed."""
    configure_logging(settings)

    loop = asyncio.get_event_loop()
    shutdown_event = asyncio.Event()
    loop.add_signal_handler(signal.SIGTERM, shutdown_event.set)
    loop.add_signal_handler(signal.SIGINT, shutdown_event.set)

    high_water = HighWater.load()
    catalog, writer = open_catalog(
        settings,
        open_store=lambda: Store.open(now=datetime.now(UTC)),
        known=load_known_packs(),
        high_water=high_water,
    )
    # The one time-zone resolution: live day / month totals and the history import.
    tz = await asyncio.to_thread(default_time_zone)
    pipelines = await start_pipelines(
        settings, catalog, writer, tz=tz, now=datetime.now(UTC), high_water=high_water
    )
    store_task = None if writer is None else asyncio.create_task(store_loop(catalog, writer))
    usage_task = asyncio.create_task(keep_running("usage", lambda: usage_loop(pipelines.usage)))
    stats_task = start_statistics_export(writer, os.environ.get("SUPERVISOR_TOKEN"))
    bbc_task = (
        asyncio.create_task(
            keep_running("battery bank compact", lambda: _battery_bank_compact(settings, catalog))
        )
        if settings.install_dashboard else None
    )
    try:
        await _run_mode(settings, shutdown_event, catalog, pipelines)
    finally:
        for task in (bbc_task, stats_task, usage_task):
            if task is not None:
                task.cancel()
        pipelines.close()
        if store_task is not None and writer is not None:
            store_task.cancel()
            state = catalog.state()
            writer.submit(save_job(state))
            await asyncio.to_thread(writer.close)


async def _run_mode(  # pragma: no cover - top-level glue
    settings: Settings, shutdown_event: asyncio.Event, catalog: Catalog, pipelines: Pipelines
) -> None:
    if settings.bluetooth:
        logger.info(
            "mode: bluetooth — frames from BLE gateway(s) %s; nothing is read over RS485",
            "; ".join(f"{gateway} (packs {', '.join(map(str, addresses))})"
                      for gateway, addresses in settings.ble_gateways.items()),
        )
        sessions = 0
        journal = PendingJournal(DATA_DIR / BLE_PENDING_WRITES_FILE)

        async def ble_session() -> None:
            nonlocal sessions
            sessions += 1
            await _run_ble_session(
                settings, shutdown_event, catalog, pipelines, first=sessions == 1,
                journal=journal,
            )

        await _run_with_backoff(ble_session, shutdown_event)
        return
    if settings.passive:
        logger.info("mode: passive_listening — receive only, nothing is ever transmitted")
        sessions = 0

        async def session() -> None:
            nonlocal sessions
            sessions += 1
            await _run_passive_session(
                settings, shutdown_event, catalog, pipelines, first=sessions == 1
            )

        await _run_with_backoff(session, shutdown_event)
        return

    logger.info("mode: active_polling")
    ids = await _resolve_active_ids(settings, shutdown_event)
    if not ids:
        return

    client = build_client(settings)
    await connect_with_backoff(client)

    # Outlives the MQTT session: a reconnect must not forget which parameters
    # were written, or the first poll afterwards could republish a stale one.
    ledger = WriteLedger()
    try:
        await _run_with_backoff(
            lambda: _run_session(
                settings, client, ledger, shutdown_event, ids, catalog=catalog, pipelines=pipelines
            ),
            shutdown_event,
        )
    finally:
        client.close()


def _sync_bbc(sync: DashboardSync, *, force: bool = False) -> None:  # pragma: no cover - add-on glue
    """One (debounced) Battery Bank regeneration; failures are logged, never fatal."""
    try:
        written = sync.sync() if force else sync.step()
    except OSError as exc:
        logger.warning("battery bank compact: could not write the dashboard: %s", exc)
        return
    except Exception:
        # Never let an unexpected generator error end the background task: the
        # next catalog change retries.
        logger.exception("battery bank compact: dashboard generation failed")
        return
    if written:
        logger.info(
            "battery bank compact: dashboard %s is up to date with the pack catalog",
            sync.config_dir / "jkbms2mqtt" / "battery_bank_compact.yaml",
        )


async def _battery_bank_compact(  # pragma: no cover - add-on glue
    settings: Settings, catalog: Catalog, config_dir: Path = HA_CONFIG_DIR
) -> None:
    """Battery Bank: install the frontend module once, then keep the
    dashboard in step with the catalog (regenerated on structure changes,
    debounced). Runs beside the bridge, so a slow Home Assistant API never
    delays monitoring; ``install_frontend`` logs and never raises.
    """
    sync = DashboardSync(
        catalog=catalog, config_dir=config_dir, debouncer=Debouncer(clock=time.monotonic),
        protocol=settings.protocol.value,
        stale_after_s=round(
            settings.ble_frame_stale_s if settings.bluetooth else settings.stale_after_s
        ),
    )
    detach = sync.attach()
    try:
        note_legacy_files(config_dir)
        _sync_bbc(sync, force=True)
        await install_frontend(config_dir, DATA_DIR, __version__)
        while True:
            await asyncio.sleep(DASHBOARD_CHECK_S)
            _sync_bbc(sync)
    finally:
        detach()


def main() -> None:  # pragma: no cover - entrypoint
    logging.basicConfig(level=logging.INFO, force=True)
    # Before anything reads the options: a first start after upgrading from
    # 2.5.x must use the user's own values, which /data/options.json lacks.
    try:
        migrated = migrate(os.environ.get("SUPERVISOR_TOKEN"))
    except OptionsUnavailable as exc:
        settings = load_settings()
        if settings == Settings():
            # Exactly the shipped defaults: possibly an upgraded install whose
            # own values the Supervisor would not hand over. Starting would
            # point at the default gateway and broker; refuse instead.
            logger.error(
                "cannot start: %s, and /data/options.json holds only defaults. "
                "Restart the add-on; if this persists, open its Configuration "
                "tab, check the values and save.", exc,
            )
            raise SystemExit(1) from exc
        logger.warning("options migration not checked (%s); using /data/options.json", exc)
        migrated = None
    settings = load_settings(options=migrated)
    configure_logging(settings)
    asyncio.run(run(settings))
