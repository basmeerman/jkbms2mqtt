"""Passive listening: turn the JK master's bus traffic into MQTT state.

The listener consumes bytes (``passive_source``), frames them
(``protocol.jk_native``) and publishes through the same discovery and state
builders as active polling, so a pack looks identical in Home Assistant
whichever mode fed it. It has no path to the bus: it never holds a Modbus
client and never writes to its byte source.

Per pack (bus address):

- **Confirmation.** A pack is created after two valid status frames, so one
  stray frame cannot invent a device. Packs listed in ``bms_ids``, or known
  from an earlier run, are confirmed from the start.
- **Freshness.** Every valid frame refreshes the pack; after
  ``stale_after_s`` without one its availability topic goes ``offline``,
  leaving the other packs untouched.
- **Fields the bus does not carry** stay unknown: device info (the master
  never requests it) and temperature probes 3-5 (beyond the frame).
- **Catalog.** Every confirmed pack is also confirmed in the ``Catalog``,
  every frame refreshes its last-seen time there and every status frame is a
  sample (cycle time T, nominal reference, energy hook). Forgetting a pack
  (``FORGET_AFTER_S``) only shrinks the transport set; the catalog keeps it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from jkbms2mqtt.catalog import Catalog
from jkbms2mqtt.mqtt import (
    build_discovery_messages,
    pack_availability_topic,
    render,
    state_message_last_seen,
    state_messages_from_live,
    state_messages_from_settings,
    unknown_state_messages,
)
from jkbms2mqtt.protocol.jk_modbus import (
    MAX_CELLS,
    RT_FIELDS_BEYOND_NATIVE_FRAME,
    decode_realtime,
)
from jkbms2mqtt.protocol.jk_native import (
    TYPE_SETTINGS,
    TYPE_STATUS,
    NativeFrame,
    NativeFramer,
    settings_values,
    status_registers,
)

if TYPE_CHECKING:
    from jkbms2mqtt.config import Settings
    from jkbms2mqtt.protocol.jk_settings import RegisterDef

logger = logging.getLogger(__name__)

PublishFn = Callable[[str, str, int, bool], Awaitable[None]]
"""``(topic, payload, qos, retain) -> None``."""

PacksChangedFn = Callable[[list[int]], None]

# Status frames needed before an unlisted address becomes a pack.
CONFIRM_FRAMES = 2
# With bms_ids auto, a found pack that stays silent this long is forgotten:
# dropped from the remembered set and the dashboard, so a removed pack does
# not hold the bank totals unavailable forever. Heard again, it comes back.
# The catalog never forgets: this affects the transport set only.
FORGET_AFTER_S = 3600.0

REJECTION = (
    "write rejected: this bridge runs in passive_listening and never transmits "
    "to the BMS; change settings in the JK app or on the master"
)


@dataclass
class _Pack:
    address: int
    bms_name: str
    confirmed: bool = False
    status_frames: int = 0
    cell_count: int = MAX_CELLS
    last_frame: float | None = None
    online: bool | None = None
    retained: dict[str, str] = field(default_factory=dict)


@dataclass
class PassiveListener:
    settings: Settings
    publish: PublishFn
    monotonic: Callable[[], float]
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    # Packs remembered from an earlier run (auto mode only).
    known: list[int] = field(default_factory=list)
    on_packs_changed: PacksChangedFn | None = None
    framer: NativeFramer = field(default_factory=NativeFramer)
    # Mark expected packs offline until their first frame. True for the first
    # session after the add-on starts; a reconnect within a run keeps the
    # packs as they were rather than blinking every pack unavailable.
    start_offline: bool = True
    # The lasting pack catalog; a private in-memory one when not given.
    catalog: Catalog | None = None
    # Every decoded settings frame, by bus address (the bank's balance switch).
    on_settings: Callable[[int, Mapping[RegisterDef, float | bool]], None] | None = None
    # The byte stream restarted: energy integration must not bridge it.
    on_reconnect: Callable[[], None] | None = None

    _packs: dict[int, _Pack] = field(default_factory=dict, init=False)
    _ignored: set[int] = field(default_factory=set, init=False)
    _started_at: float = field(default=0.0, init=False)
    _catalog: Catalog = field(init=False)

    def __post_init__(self) -> None:
        self._catalog = self.catalog or Catalog.for_settings(
            self.settings, monotonic=self.monotonic, utc=self.clock
        )

    # -- lifecycle -------------------------------------------------------------

    @property
    def expected(self) -> list[int]:
        """Packs expected before any traffic: listed, or remembered (auto)."""
        return sorted(self.settings.bms_ids or self.known)

    async def start(self) -> None:
        """Announce the expected packs, as unavailable until a frame arrives.

        Their retained availability may still say ``online`` from the last run;
        a pack that died meanwhile must not show its old values as current.
        """
        self._started_at = self.monotonic()
        for address in self.expected:
            pack = self._pack(address)
            pack.confirmed = True
            self._catalog.confirm(address, defer=False)
            await self._announce(pack)
            if self.start_offline:
                await self.publish(pack_availability_topic(pack.bms_name), "offline", 1, True)
                pack.online = False

    def reset_stream(self) -> None:
        """The byte stream restarted (reconnect): drop any partial frame."""
        self.framer.reset()
        if self.on_reconnect is not None:
            self.on_reconnect()

    @property
    def packs(self) -> list[int]:
        """Confirmed packs, by address."""
        return sorted(a for a, p in self._packs.items() if p.confirmed)

    def bms_name(self, address: int) -> str:
        return f"{self.settings.bms_name_prefix}_{address}"

    def address_of(self, bms_name: str) -> int | None:
        for address, pack in self._packs.items():
            if pack.confirmed and pack.bms_name == bms_name:
                return address
        return None

    # -- input -----------------------------------------------------------------

    async def feed(self, data: bytes) -> None:
        for frame in self.framer.feed(data):
            await self._handle(frame)

    async def _handle(self, frame: NativeFrame) -> None:
        address = frame.address
        if self.settings.bms_ids and address not in self.settings.bms_ids:
            if address not in self._ignored:
                self._ignored.add(address)
                logger.info("passive: ignoring address %d, not in bms_ids", address)
            return
        pack = self._pack(address)
        now = pack.last_frame = self.monotonic()
        if frame.frame_type == TYPE_STATUS:
            pack.status_frames += 1
        if not pack.confirmed:
            if pack.status_frames < CONFIRM_FRAMES:
                return
            pack.confirmed = True
            self._catalog.confirm(address)
            logger.info("passive: found pack at bus address %d (%s)", address, pack.bms_name)
            await self._announce(pack)
            if self.on_packs_changed is not None:
                self.on_packs_changed(self.packs)
        utc = self.clock()
        if frame.frame_type == TYPE_STATUS:
            await self._publish_status(pack, frame, now, utc)
        else:
            self._catalog.seen(address, now, utc)
            if frame.frame_type == TYPE_SETTINGS:
                await self._publish_settings(pack, frame)
        # Device-info frames (0x03) are never requested by a real master; their
        # layout is unverified, so they are not decoded.

    async def _publish_status(
        self, pack: _Pack, frame: NativeFrame, now: float, utc: datetime
    ) -> None:
        live = decode_realtime(status_registers(frame.data))
        self._catalog.on_sample(pack.address, now, utc, live)
        if live.cell_count and live.cell_count != pack.cell_count:
            pack.cell_count = live.cell_count
            await self._announce(pack)
        for topic, payload in state_messages_from_live(
            live,
            pack.bms_name,
            debug_unverified=self.settings.debug_unverified_fields,
            skip_fields=RT_FIELDS_BEYOND_NATIVE_FRAME,
        ):
            await self.publish(topic, payload, 0, False)
        topic, payload = state_message_last_seen(pack.bms_name, utc)
        await self.publish(topic, payload, 1, True)
        await self._set_online(pack, True)

    async def _publish_settings(self, pack: _Pack, frame: NativeFrame) -> None:
        values = settings_values(frame.data)
        if self.on_settings is not None:
            self.on_settings(pack.address, values)
        for topic, payload in state_messages_from_settings(
            register_values=values,
            packed_values={},
            bms_name=pack.bms_name,
            debug_unverified=self.settings.debug_unverified_fields,
        ):
            if pack.retained.get(topic) != payload:
                await self.publish(topic, payload, 0, True)
                pack.retained[topic] = payload

    # -- freshness -------------------------------------------------------------

    async def check_stale(self) -> None:
        """Mark every confirmed pack without a recent frame as offline.

        With ``bms_ids: auto``, a pack silent for ``FORGET_AFTER_S`` is also
        forgotten. A listed pack never is: the list is the user's statement.
        """
        now = self.monotonic()
        forgotten = False
        # Forget only while the bus demonstrably works: some pack is current.
        # A gateway or bus outage silences every pack at once and must not
        # wipe the remembered set and the dashboard.
        bus_alive = any(
            p.confirmed and p.last_frame is not None
            and now - p.last_frame <= self.settings.stale_after_s
            for p in self._packs.values()
        )
        for pack in self._packs.values():
            if not pack.confirmed:
                continue
            since = pack.last_frame if pack.last_frame is not None else self._started_at
            if now - since > self.settings.stale_after_s:
                await self._set_online(pack, False)
            if bus_alive and not self.settings.bms_ids and now - since > FORGET_AFTER_S:
                pack.confirmed = False
                pack.status_frames = 0
                forgotten = True
                logger.warning(
                    "passive: %s silent for %.0f min; forgotten (it returns when heard "
                    "again; clean_orphaned_discovery removes its entities)",
                    pack.bms_name, FORGET_AFTER_S / 60,
                )
        if forgotten and self.on_packs_changed is not None:
            self.on_packs_changed(self.packs)

    async def _set_online(self, pack: _Pack, online: bool) -> None:
        if pack.online is online:
            return
        await self.publish(
            pack_availability_topic(pack.bms_name), "online" if online else "offline", 1, True
        )
        if not online:
            logger.warning(
                "passive: %s sent nothing for %.0f s; marked unavailable",
                pack.bms_name, self.settings.stale_after_s,
            )
        elif pack.online is False and pack.last_frame is not None:
            logger.info("passive: %s is reporting", pack.bms_name)
        pack.online = online

    # -- Home Assistant ----------------------------------------------------------

    async def resend_all(self) -> None:
        """Home Assistant restarted: say everything again, retained state included."""
        for pack in self._packs.values():
            if not pack.confirmed:
                continue
            pack.retained.clear()
            await self._announce(pack)
            if pack.online is not None:
                await self.publish(
                    pack_availability_topic(pack.bms_name),
                    "online" if pack.online else "offline", 1, True,
                )

    async def reject_write(self, bms_name: str, suffix: str) -> None:
        """Answer a ``/set`` command: passive listening never writes."""
        object_id = suffix.removeprefix("control/").removesuffix("/set")
        logger.warning("passive: %s %s", bms_name, REJECTION)
        await self.publish(
            f"{bms_name}/error", json.dumps({"param": object_id, "reason": REJECTION}), 1, False
        )

    # -- helpers -----------------------------------------------------------------

    def _pack(self, address: int) -> _Pack:
        pack = self._packs.get(address)
        if pack is None:
            pack = _Pack(address=address, bms_name=self.bms_name(address))
            self._packs[address] = pack
        return pack

    async def _announce(self, pack: _Pack) -> None:
        for message in build_discovery_messages(
            settings=self.settings, bms_name=pack.bms_name, cell_count=pack.cell_count
        ):
            topic, payload = render(message)
            await self.publish(topic, payload.decode(), 1, True)
        for state_topic, none in unknown_state_messages(
            pack.bms_name, live_fields=RT_FIELDS_BEYOND_NATIVE_FRAME
        ):
            await self.publish(state_topic, none, 1, True)


# -- byte pump ------------------------------------------------------------------------

INITIAL_BACKOFF_S = 1.0
MAX_BACKOFF_S = 30.0


async def pump(
    listener: PassiveListener,
    source: Callable[[], AsyncIterator[bytes]],
    *,
    sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Feed the listener from ``source`` forever, reconnecting with backoff.

    A reconnect only reopens the receive path; it never sends anything to the
    bus, and it drops any frame that was cut in half.
    """
    backoff = INITIAL_BACKOFF_S
    while True:
        try:
            async for data in source():
                backoff = INITIAL_BACKOFF_S
                await listener.feed(data)
        except (OSError, ConnectionError, TimeoutError) as exc:
            logger.warning(
                "passive: bus connection lost (%s: %s); reconnecting in %.0f s",
                type(exc).__name__, exc, backoff,
            )
        else:
            logger.warning("passive: bus source ended; reconnecting in %.0f s", backoff)
        listener.reset_stream()
        await sleeper(backoff)
        backoff = min(backoff * 2, MAX_BACKOFF_S)
