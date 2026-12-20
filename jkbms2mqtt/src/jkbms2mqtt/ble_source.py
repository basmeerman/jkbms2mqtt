"""Bluetooth protocol: raw JK BLE frames from the ESP gateway into MQTT state.

The gateway forwards each checksum-valid frame unchanged (CONTRACT_V2); this
module validates the message (``ble_ingest``), decodes the frame
(``protocol.jk_ble``) and publishes through the same builders as serial / tcp,
so a pack is the same device with the same entities whichever protocol feeds it:

- **cell info (0x02)**: one fresh frame is one sample — ``Catalog.on_sample``
  (bank, usage, capacity) and the live entities. Fields the frame does not carry
  (an unconnected probe, probes 3-5 on JK02_24S) stay unknown, never 0.
- **settings (0x01)**: the settings readback — read-only twins and tier-gated
  controls exactly as today, plus the BLE-only settings.
- **device info (0x03)**: identity (model, versions, serial -> catalog identity
  check), the JK02 variant (software major >= 11 -> JK02_32S, cpp:1999-2004),
  the supported-commands bitmask and the BLE-only device-info settings.
- **link / health / status**: diagnostics of the pack and of the bridge device.

Until a pack's device info has given its variant, its cell-info and settings
frames are not decoded (the layout depends on it). A pack without a fresh
cell-info frame for ``frame_stale_s`` goes unavailable, as does every pack when
its gateway is offline or its link is down.

**Gateways.** One ESP holds a limited number of BLE links, so a bank may be
served by several (``Settings.ble_gateways``). At any time a pack is served by
one gateway, its *owner*: only the owner's frames, link state and acks are used,
so two gateways can never give a pack two samples. A pack's owner is the
gateway that delivers its frames; another gateway (one allowed for that pack)
takes over only once the owner can no longer be serving it: the owner is
offline, its link to the pack is not connected, or it sent no frame of the pack
for ``frame_stale_s``. A retained link message alone claims nothing (a gateway
keeps the retained link of an address it no longer serves). With the fixed
form of ``gateway_id`` each pack is allowed on one gateway only.

Ordering and freshness are checked per gateway (each ESP has its own
``boot_id`` / ``seq`` and clock); a gateway going offline takes only the packs
it serves offline. Which gateway serves a pack is its diagnostic
``<bms_name>/ble_gateway``; nothing else of the pack depends on it. With one
gateway its own diagnostics keep the single-gateway topics and ids.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from jkbms2mqtt.ble_entities import (
    ble_discovery_messages,
    gateway_discovery_messages,
    gateway_health_payload,
    gateway_health_topic,
    gateway_message,
    gateway_status_topic,
    link_state_messages,
    link_unknown_messages,
    new_fields,
    read_time_message,
    state_messages,
    unknown_messages,
    unsupported_messages,
)
from jkbms2mqtt.ble_ingest import (
    BleIngestError,
    GatewayStream,
    Topic,
    parse_ack,
    parse_frame,
    parse_health,
    parse_link,
    parse_status,
    parse_topic,
)
from jkbms2mqtt.catalog import Catalog
from jkbms2mqtt.entities import LIVE_SENSORS
from jkbms2mqtt.mqtt import (
    PAYLOAD_NONE,
    build_discovery_messages,
    pack_availability_topic,
    render,
    state_message_last_seen,
    state_messages_from_live,
    state_messages_from_settings,
    state_messages_from_static,
    unknown_state_messages,
)
from jkbms2mqtt.protocol import jk_ble
from jkbms2mqtt.protocol.jk_ble import (
    FRAME_CELL_INFO,
    FRAME_DEVICE_INFO,
    FRAME_SETTINGS,
    Value,
    Variant,
)
from jkbms2mqtt.protocol.jk_modbus import ALARM_NAMES, MAX_CELLS, JkRealtime, JkStaticInfo
from jkbms2mqtt.protocol.jk_settings import (
    PackedBitDef,
    RegisterDef,
    find_packed_bit,
    find_register,
)

if TYPE_CHECKING:
    from jkbms2mqtt.ble_ingest import AckMessage, LinkMessage
    from jkbms2mqtt.config import Settings

logger = logging.getLogger(__name__)

PublishFn = Callable[[str, str, int, bool], Awaitable[None]]
# (address, frame type, decoded values, bridge monotonic time)
ReadbackFn = Callable[[int, int, Mapping[str, Value], float], Awaitable[None]]
AckFn = Callable[[int, "AckMessage"], Awaitable[None]]

_PROBES = ("probe_1_temp", "probe_2_temp", "probe_3_temp", "probe_4_temp", "probe_5_temp")


@dataclass
class _Pack:
    address: int
    bms_name: str
    variant: Variant | None = None
    supported_commands: str | None = None
    cell_count: int = MAX_CELLS
    last_cell_info: float | None = None
    online: bool | None = None
    # The gateway that serves the pack now (``BleBridge._claim``) and when it last
    # delivered a frame of it; None until one has (fixed: from the start).
    gateway: str | None = None
    gateway_frame_at: float | None = None
    retained: dict[str, str] = field(default_factory=dict)
    frames: dict[int, dict[str, Value]] = field(default_factory=dict)
    frame_time: dict[int, float] = field(default_factory=dict)


def live_from_values(values: Mapping[str, Value], variant: Variant) -> tuple[JkRealtime, frozenset[str]]:
    """A ``JkRealtime`` from a decoded cell-info frame, and the ``JkRealtime``
    fields it does not carry (published as unknown, not as 0).

    Cells: those set in the enabled-cells bitmask (the rule the RS485 decoder
    applies to the same struct, ``jk_modbus.decode_realtime``); with an empty
    bitmask, those with a voltage (cpp:1114). Statistics as ``decode_realtime``.
    """
    cells_max = 32 if variant is Variant.JK02_32S else 24
    mask = int(values.get("enabled_cells_bitmask", 0))
    present = [n for n in range(1, cells_max + 1) if mask & (1 << (n - 1))]
    if not present:
        present = [n for n in range(1, cells_max + 1)
                   if float(values.get(f"cell_{n}_voltage", 0.0)) > 0]
    cells = [float(values.get(f"cell_{n}_voltage", 0.0)) for n in present]
    resistances = [float(values.get(f"cell_{n}_resistance", 0.0)) for n in present]
    if cells:
        maximum, minimum = max(cells), min(cells)
        stats = (sum(cells) / len(cells), maximum - minimum, maximum, minimum,
                 cells.index(maximum) + 1, cells.index(minimum) + 1)
    else:
        stats = (0.0, 0.0, 0.0, 0.0, 0, 0)
    missing = {f"{p}_c" for p in _PROBES if p not in values}
    if "mos_temp" not in values:
        missing.add("mos_temp_c")
    voltage = float(values.get("total_voltage", 0.0))
    current = float(values.get("total_current", 0.0))
    alarm_bits = int(values.get("alarm_bits", 0))
    alarms = tuple(name for i, name in enumerate(ALARM_NAMES) if alarm_bits & (1 << i))

    def temp(key: str) -> float:
        return float(values.get(key, 0.0))

    live = JkRealtime(
        cell_voltages_v=tuple(cells), cell_resistances_ohm=tuple(resistances),
        cell_voltage_avg_v=stats[0], cell_voltage_delta_v=stats[1],
        cell_voltage_max_v=stats[2], cell_voltage_min_v=stats[3],
        cell_voltage_max_number=int(stats[4]), cell_voltage_min_number=int(stats[5]),
        cell_count=len(cells),
        total_voltage_v=voltage, total_current_a=current, total_power_w=voltage * current,
        mos_temp_c=temp("mos_temp"), probe_1_temp_c=temp("probe_1_temp"),
        probe_2_temp_c=temp("probe_2_temp"), probe_3_temp_c=temp("probe_3_temp"),
        probe_4_temp_c=temp("probe_4_temp"), probe_5_temp_c=temp("probe_5_temp"),
        balance_current_a=float(values.get("balance_current", 0.0)),
        balance_active=int(values.get("balancer_status_id", 0)) != 0,
        soc_percentage=int(values.get("soc_percentage", 0)),
        soh_percentage=int(values.get("soh_percentage", 0)),
        remaining_capacity_ah=float(values.get("remaining_capacity_ah", 0.0)),
        nominal_capacity_ah=float(values.get("nominal_capacity_ah", 0.0)),
        cycle_count=int(values.get("cycle_count", 0)),
        total_cycle_capacity_ah=float(values.get("total_cycle_capacity_ah", 0.0)),
        runtime_s=int(values.get("total_runtime", 0)),
        charge_enabled=bool(values.get("switch_charge", False)),
        discharge_enabled=bool(values.get("switch_discharge", False)),
        heating_active=bool(values.get("heating", False)),
        heating_current_a=float(values.get("heating_current", 0.0)),
        alarm_bits=alarm_bits, alarms=alarms, alarms_csv=",".join(alarms),
    )
    return live, frozenset(missing)


def settings_from_values(
    values: Mapping[str, Value],
) -> tuple[dict[RegisterDef, float | bool], dict[PackedBitDef, bool]]:
    """The RS485 setting definitions a decoded settings frame gives values for."""
    registers: dict[RegisterDef, float | bool] = {}
    bits: dict[PackedBitDef, bool] = {}
    for f in jk_ble.FIELDS:
        if f.existing is None or f.key not in values:
            continue
        source, name = f.existing.split(":", 1)
        value = values[f.key]
        if source == "setting":
            reg = find_register(name)
            assert reg is not None
            registers[reg] = bool(value) if f.kind == "bool" else float(value)
        elif source == "bit":
            bit = find_packed_bit(name)
            assert bit is not None
            bits[bit] = bool(value)
    return registers, bits


def static_from_values(values: Mapping[str, Value]) -> JkStaticInfo:
    return JkStaticInfo(
        model=str(values.get("bms_model", "")), hw_version=str(values.get("hw_version", "")),
        sw_version=str(values.get("sw_version", "")),
        serial_number=str(values.get("serial_number", "")),
    )


@dataclass
class BleBridge:
    """All packs of all gateways; fed with every message of the gateways' topics."""

    settings: Settings
    publish: PublishFn
    monotonic: Callable[[], float]
    catalog: Catalog
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    on_settings: Callable[[int, Mapping[RegisterDef, float | bool]], None] | None = None
    on_readback: ReadbackFn | None = None
    on_ack: AckFn | None = None
    start_offline: bool = True

    rejected: Counter[str] = field(default_factory=Counter, init=False)
    _gateways: dict[str, tuple[int, ...]] = field(init=False)
    _candidates: dict[int, list[str]] = field(default_factory=dict, init=False)
    _links: dict[tuple[str, int], LinkMessage] = field(default_factory=dict, init=False)
    _gateway_online: dict[str, bool | None] = field(init=False)
    _packs: dict[int, _Pack] = field(default_factory=dict, init=False)
    _streams: dict[str, GatewayStream] = field(init=False)
    _started_at: float = field(default=0.0, init=False)

    def __post_init__(self) -> None:
        self._gateways = self.settings.ble_gateways
        self._streams = {
            gateway: GatewayStream(frame_stale_s=self.settings.ble_frame_stale_s,
                                   monotonic=self.monotonic)
            for gateway in self._gateways
        }
        self._gateway_online = dict.fromkeys(self._gateways)
        for gateway, addresses in self._gateways.items():
            for address in addresses:
                self._candidates.setdefault(address, []).append(gateway)
        for address in sorted(self._candidates):
            pack = _Pack(address, f"{self.settings.bms_name_prefix}_{address}")
            if len(self._candidates[address]) == 1:
                pack.gateway = self._candidates[address][0]
            self._packs[address] = pack

    # -- queries ----------------------------------------------------------------------

    @property
    def addresses(self) -> list[int]:
        return sorted(self._packs)

    @property
    def gateways(self) -> list[str]:
        """The gateways' node names, as configured."""
        return list(self._gateways)

    def gateway_of(self, address: int) -> str | None:
        """The node name of the gateway that serves the pack at ``address``; None
        while no gateway has delivered a frame of it."""
        return self._packs[address].gateway

    def gateway_online(self, gateway_id: str) -> bool | None:
        """The gateway's last status; None before its first."""
        return self._gateway_online[gateway_id]

    def bms_name(self, address: int) -> str:
        return self._packs[address].bms_name

    def address_of(self, bms_name: str) -> int | None:
        for pack in self._packs.values():
            if pack.bms_name == bms_name:
                return pack.address
        return None

    def variant(self, address: int) -> Variant | None:
        return self._packs[address].variant

    def supported_commands(self, address: int) -> str | None:
        return self._packs[address].supported_commands

    def last_values(self, address: int, frame_type: int) -> Mapping[str, Value] | None:
        return self._packs[address].frames.get(frame_type)

    def frame_time(self, address: int, frame_type: int) -> float | None:
        return self._packs[address].frame_time.get(frame_type)

    def link_up(self, address: int) -> bool:
        """The pack's gateway is known, not offline, and its link to the pack is
        not reported down."""
        gateway = self._packs[address].gateway
        if gateway is None or self._gateway_online[gateway] is False:
            return False
        link = self._links.get((gateway, address))
        return link is None or link.state == "connected"

    def _entity_key(self, gateway_id: str) -> str | None:
        """How a gateway's diagnostics are keyed: None (the single-gateway ids) for one."""
        return None if len(self._gateways) == 1 else gateway_id

    async def _announce_gateways(self) -> None:
        for gateway in self._gateways:
            for message in gateway_discovery_messages(
                discovery_prefix=self.settings.discovery_prefix, gateway_id=self._entity_key(gateway)
            ):
                topic, payload = render(message)
                await self.publish(topic, payload.decode(), 1, True)

    # -- lifecycle --------------------------------------------------------------------

    async def start(self) -> None:
        """Announce every configured pack, unavailable until its first fresh frame.
        A pack with one allowed gateway shows it at once.

        Retained values another protocol left behind (device info, packed bits,
        BLE-only fields of an earlier run) are reset to unknown until a frame
        brings them.
        """
        self._started_at = self.monotonic()
        await self._announce_gateways()
        for pack in self._packs.values():
            self.catalog.confirm(pack.address, defer=False)
            await self._announce(pack)
            for topic, none in unknown_state_messages(pack.bms_name, live_fields=frozenset()):
                await self.publish(topic, none, 1, True)
            for topic, none in unknown_messages(pack.bms_name, [f.key for f in new_fields()]):
                await self.publish(topic, none, 1, True)
            for topic, none in link_unknown_messages(pack.bms_name):
                await self.publish(topic, none, 1, True)
            if pack.gateway is not None:
                await self._retain(pack, *gateway_message(pack.bms_name, pack.gateway))
            if self.start_offline:
                await self._set_online(pack, False)

    async def _announce(self, pack: _Pack) -> None:
        messages = [
            *build_discovery_messages(settings=self.settings, bms_name=pack.bms_name,
                                      cell_count=pack.cell_count),
            *ble_discovery_messages(pack.bms_name, discovery_prefix=self.settings.discovery_prefix),
        ]
        for message in messages:
            topic, payload = render(message)
            await self.publish(topic, payload.decode(), 1, True)

    async def resend_all(self) -> None:
        """Home Assistant restarted: discovery and retained state again."""
        await self._announce_gateways()
        for pack in self._packs.values():
            await self._announce(pack)
            for topic, value in pack.retained.items():
                await self.publish(topic, value, 1, True)
            if pack.online is not None:
                await self.publish(pack_availability_topic(pack.bms_name),
                                   "online" if pack.online else "offline", 1, True)

    # -- input --------------------------------------------------------------------------

    async def handle(self, topic: str, payload: bytes, *, retained: bool) -> None:
        """One message of the gateway's topics. Invalid input is counted and
        logged (once per reason), never used."""
        try:
            parsed = parse_topic(topic, gateways=self._gateways)
            await self._dispatch(parsed, payload, retained)
        except BleIngestError as exc:
            reason = str(exc)
            if not self.rejected[reason]:
                logger.warning("ble: message on %s refused: %s", topic, reason)
            self.rejected[reason] += 1

    async def _dispatch(self, topic: Topic, payload: bytes, retained: bool) -> None:
        gateway = topic.gateway_id
        if topic.kind == "status":
            await self._on_status(gateway, parse_status(payload))
            return
        if topic.kind == "health":
            health = parse_health(payload, retained=retained)
            self._streams[gateway].accept_health(health)
            await self.publish(gateway_health_topic(self._entity_key(gateway)),
                               gateway_health_payload(health.values), 0, False)
            return
        assert topic.address is not None
        pack = self._packs[topic.address]
        if topic.kind == "link":
            await self._on_link(pack, gateway, parse_link(payload))
        elif topic.kind == "ack":
            ack = parse_ack(payload, retained=retained)
            if gateway != pack.gateway:
                raise BleIngestError("ack from a gateway that does not serve this pack")
            if self.on_ack is not None:
                await self.on_ack(pack.address, ack)
        else:
            message = parse_frame(payload, retained=retained)
            age = self._streams[gateway].accept_frame(message)
            await self._claim(pack, gateway)
            await self._on_frame(pack, message.frame_type, message.frame, age)

    async def _on_status(self, gateway: str, online: bool) -> None:
        await self.publish(gateway_status_topic(self._entity_key(gateway)),
                           "online" if online else "offline", 1, True)
        if self._gateway_online[gateway] is not False and not online:
            logger.warning("ble: gateway %s is offline", gateway)
            for pack in self._packs.values():
                if pack.gateway == gateway:
                    await self._set_online(pack, False)
        self._gateway_online[gateway] = online

    async def _on_link(self, pack: _Pack, gateway: str, link: LinkMessage) -> None:
        """Every gateway's link state is kept; only the owner's is published."""
        self._links[(gateway, pack.address)] = link
        if gateway == pack.gateway:
            await self._publish_link(pack, link)

    async def _publish_link(self, pack: _Pack, link: LinkMessage) -> None:
        for topic, value in link_state_messages(pack.bms_name, link.state, link.rssi,
                                                link.reconnects):
            await self._retain(pack, topic, value)
        if link.state != "connected":
            await self._set_online(pack, False)

    def _owner_gone(self, pack: _Pack) -> bool:
        """The pack's owner can no longer be serving it: another gateway may take over."""
        owner = pack.gateway
        if owner is None or self._gateway_online[owner] is False:
            return True
        link = self._links.get((owner, pack.address))
        if link is not None and link.state != "connected":
            return True
        since = pack.gateway_frame_at
        return since is None or self.monotonic() - since > self.settings.ble_frame_stale_s

    async def _claim(self, pack: _Pack, gateway: str) -> None:
        """A frame of ``pack`` from ``gateway``: its owner, or the new owner when
        the old one is gone; otherwise refused."""
        if gateway != pack.gateway:
            if not self._owner_gone(pack):
                raise BleIngestError("pack is served by another gateway")
            if pack.gateway is not None:
                logger.warning("ble: %s moved from gateway %s to %s",
                               pack.bms_name, pack.gateway, gateway)
            else:
                logger.info("ble: %s is served by gateway %s", pack.bms_name, gateway)
            pack.gateway = gateway
            link = self._links.get((gateway, pack.address))
            if link is not None:
                await self._publish_link(pack, link)
        pack.gateway_frame_at = self.monotonic()
        await self._retain(pack, *gateway_message(pack.bms_name, gateway))

    async def _on_frame(self, pack: _Pack, frame_type: int, frame: bytes,
                        age: float | None = 0.0) -> None:
        """``age``: seconds since the gateway read the frame (None: unknown, before the
        gateway's clock is learnt). Settings and device info may be re-published from
        the gateway's cache: their read time, not the arrival, decides freshness, so a
        cached frame never verifies a write nor lifts a write block."""
        now = self.monotonic()
        read_at = None if age is None else now - age
        if frame_type == FRAME_DEVICE_INFO:
            await self._on_device_info(pack, frame, now, read_at)
            return
        if pack.variant is None:
            raise BleIngestError("frame before device info (variant unknown)")
        values = jk_ble.decode(frame, pack.variant)
        pack.frames[frame_type] = values
        if frame_type == FRAME_CELL_INFO:
            pack.frame_time[frame_type] = now
            await self._on_cell_info(pack, values, now)
        else:
            await self._on_settings(pack, values, now, read_at)

    async def _on_device_info(self, pack: _Pack, frame: bytes, now: float,
                              read_at: float | None) -> None:
        probe = jk_ble.decode(frame, Variant.JK02_24S)
        variant = jk_ble.variant_for_software(str(probe.get("sw_version", "")))
        if variant is None:
            raise BleIngestError("device info without a usable software version")
        if variant is not pack.variant:
            logger.info("ble: %s uses the %s frame layout", pack.bms_name, variant.name)
        pack.variant = variant
        values = jk_ble.decode(frame, variant)
        pack.frames[FRAME_DEVICE_INFO] = values
        supported = values.get("supported_commands")
        pack.supported_commands = str(supported) if supported is not None else None
        self.catalog.seen(pack.address, now, self.clock())
        info = static_from_values(values)
        self.catalog.observe_serial(pack.address, info.serial_number)
        for topic, payload in state_messages_from_static(info, pack.bms_name):
            await self._retain(pack, topic, payload)
        for topic, payload, _ in state_messages(values, pack.bms_name, FRAME_DEVICE_INFO):
            await self._retain(pack, topic, payload)
        for topic, payload in unsupported_messages(pack.bms_name, variant, pack.supported_commands):
            await self._retain(pack, topic, payload)
        await self._read_at(pack, FRAME_DEVICE_INFO, values, read_at)

    async def _on_cell_info(self, pack: _Pack, values: Mapping[str, Value], now: float) -> None:
        utc = self.clock()
        assert pack.variant is not None
        live, missing = live_from_values(values, pack.variant)
        pack.last_cell_info = now
        # One fresh frame, one sample.
        self.catalog.on_sample(pack.address, now, utc, live)
        if live.cell_count and live.cell_count != pack.cell_count:
            pack.cell_count = live.cell_count
            await self._announce(pack)
        for topic, payload in state_messages_from_live(
            live, pack.bms_name, debug_unverified=self.settings.debug_unverified_fields,
            skip_fields=missing,
        ):
            await self.publish(topic, payload, 0, False)
        for e in LIVE_SENSORS:
            topic = f"{pack.bms_name}/{e.topic_suffix}"
            if e.source_field in missing:  # e.g. an unconnected probe: unknown, not 0
                await self._retain(pack, topic, PAYLOAD_NONE)
            else:
                pack.retained.pop(topic, None)
        for topic, payload, retain in state_messages(values, pack.bms_name, FRAME_CELL_INFO):
            await self.publish(topic, payload, 0, retain)
        topic, payload = state_message_last_seen(pack.bms_name, utc)
        await self.publish(topic, payload, 1, True)
        await self._set_online(pack, self.link_up(pack.address))

    async def _on_settings(self, pack: _Pack, values: Mapping[str, Value], now: float,
                           read_at: float | None) -> None:
        self.catalog.seen(pack.address, now, self.clock())
        registers, bits = settings_from_values(values)
        if self.on_settings is not None:
            self.on_settings(pack.address, registers)
        for topic, payload in state_messages_from_settings(
            register_values=registers, packed_values=bits, bms_name=pack.bms_name,
            debug_unverified=self.settings.debug_unverified_fields,
        ):
            await self._retain(pack, topic, payload)
        for topic, payload, _ in state_messages(values, pack.bms_name, FRAME_SETTINGS):
            await self._retain(pack, topic, payload)
        await self._read_at(pack, FRAME_SETTINGS, values, read_at)

    async def _read_at(self, pack: _Pack, frame_type: int, values: Mapping[str, Value],
                       read_at: float | None) -> None:
        """Record when the BMS was last read for this frame type and hand the readback on.
        Unknown age (first frames after a bridge start): neither, so a cached frame is
        never taken for a fresh read."""
        if read_at is None or read_at < pack.frame_time.get(frame_type, float("-inf")):
            return
        pack.frame_time[frame_type] = read_at
        utc = self.clock() - timedelta(seconds=self.monotonic() - read_at)
        await self._retain(pack, *read_time_message(pack.bms_name, frame_type, utc))
        if self.on_readback is not None:
            await self.on_readback(pack.address, frame_type, values, read_at)

    async def _retain(self, pack: _Pack, topic: str, payload: str) -> None:
        if pack.retained.get(topic) != payload:
            await self.publish(topic, payload, 1, True)
            pack.retained[topic] = payload

    # -- freshness ----------------------------------------------------------------------

    async def check_stale(self) -> None:
        """Unavailable: a pack without a fresh cell-info frame for ``frame_stale_s``."""
        now = self.monotonic()
        for pack in self._packs.values():
            since = pack.last_cell_info if pack.last_cell_info is not None else self._started_at
            if now - since > self.settings.ble_frame_stale_s:
                await self._set_online(pack, False)

    async def _set_online(self, pack: _Pack, online: bool) -> None:
        if pack.online is online:
            return
        await self.publish(pack_availability_topic(pack.bms_name),
                           "online" if online else "offline", 1, True)
        if not online and pack.online:
            logger.warning("ble: %s has no fresh data; marked unavailable", pack.bms_name)
        pack.online = online
