"""Write executor — consumes MQTT ``/set`` commands, sends Modbus writes.

For each enqueued write the executor:

1. Verifies the write tier is enabled for the current settings, and that the
   target pack's data is current in the catalog (spec §11 condition 4, SET-04):
   a pack the bridge has not heard from recently is never written to.
2. Calls the encoder for the parameter — out-of-range values are rejected here
   and never touch the bus.
3. Calls ``client.write_registers`` (function 0x10) for a normal setting, at
   the byte-direct address from ``jk_settings.write_address`` — NOT the table's
   ``address`` field, which is a word index (issue #32). For the packed-bit
   booleans it read-modify-writes register 0x1114, trying function 0x06 and
   falling back to 0x10 on firmware that does not implement 0x06.
4. Echoes the new value to the parameter's state topic on success, or publishes
   a structured error to ``<bms_name>/error`` on failure.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from jkbms2mqtt.catalog import Freshness
from jkbms2mqtt.entities import PACKED_BIT_ENTITIES, WRITABLE_ENTITIES, PackedBitEntity
from jkbms2mqtt.protocol.jk_settings import (
    EncodeError,
    Encoding,
    WriteTier,
    encode_packed_bit_value,
    encode_value_to_words,
    write_address,
)

if TYPE_CHECKING:
    from jkbms2mqtt.catalog import Catalog
    from jkbms2mqtt.config import Settings
    from jkbms2mqtt.entities import WritableEntity
    from jkbms2mqtt.transport import ModbusClient
    from jkbms2mqtt.write_ledger import WriteLedger

logger = logging.getLogger(__name__)

PublishFn = Callable[[str, str], Awaitable[None]]

# Modbus exception 2. PB2A16S20P firmware 15.41 answers FC06 with this for the
# packed-bit register, while FC03 reads it fine and FC16 writes it — so a
# single-register write falls back to a one-register FC16 write.
ILLEGAL_DATA_ADDRESS = 2


@dataclass(frozen=True, slots=True)
class WriteRequest:
    """One pending write from an MQTT ``/set`` topic."""

    bms_name: str
    slave_addr: int
    object_id: str
    raw_payload: str


_BOOLEAN_PAYLOADS = {
    "on": True, "off": False, "true": True, "false": False, "1": True, "0": False,
}


def parse_boolean_payload(payload: str) -> bool:
    lowered = payload.strip().lower()
    if lowered not in _BOOLEAN_PAYLOADS:
        raise ValueError(f"not a boolean payload: {payload!r}")
    return _BOOLEAN_PAYLOADS[lowered]


def parse_numeric_payload(payload: str) -> float:
    value = float(payload.strip())
    if not math.isfinite(value):
        raise ValueError(f"not a finite number: {payload!r}")
    return value


def tier_enabled(settings: Settings, tier: WriteTier) -> bool:
    """The write-tier gate, shared by the Modbus executor and the BLE writes."""
    if tier is WriteTier.BASIC:
        return settings.enable_basic_writes
    return settings.enable_safety_writes


@dataclass
class WriteExecutor:
    """Drains a write queue; calls into pymodbus; publishes outcomes."""

    client: ModbusClient
    settings: Settings
    publish: PublishFn
    # Shared with the BmsRunners: lets a poll discard a capture that a write
    # has already superseded, instead of republishing it over the echo (#34).
    ledger: WriteLedger | None = None
    # The pack catalog: a write needs the target pack's data to be current.
    # Without one (unit tests of the encoding path) the check is skipped.
    catalog: Catalog | None = None
    monotonic: Callable[[], float] = time.monotonic

    async def run(self, queue: asyncio.Queue[WriteRequest]) -> None:
        """Main loop: consume queue until cancelled."""
        while True:
            req = await queue.get()
            try:
                await self._handle_one(req)
            except asyncio.CancelledError:  # pragma: no cover
                raise
            except Exception as exc:
                logger.exception("write_executor: unhandled error for %s", req.object_id)
                await self._publish_error(req, f"internal error: {exc}")
            finally:
                queue.task_done()

    async def _handle_one(self, req: WriteRequest) -> None:
        for w in WRITABLE_ENTITIES:
            if w.object_id == req.object_id:
                await self._handle_register(req, w)
                return
        for b in PACKED_BIT_ENTITIES:
            if b.object_id == req.object_id:
                await self._handle_packed_bit(req, b)
                return
        await self._publish_error(req, f"unknown parameter: {req.object_id}")

    async def _handle_register(self, req: WriteRequest, entity: WritableEntity) -> None:
        if not self._tier_enabled(entity.register.tier):
            await self._publish_error(
                req,
                f"write rejected: enable_{entity.register.tier.value}_writes is off; "
                f"enable it in the add-on configuration to modify this parameter",
            )
            return
        if not await self._pack_current(req):
            return

        try:
            value: float | bool
            if entity.register.encoding is Encoding.BOOL32:
                value = parse_boolean_payload(req.raw_payload)
            else:
                value = parse_numeric_payload(req.raw_payload)
        except ValueError as exc:
            await self._publish_error(req, str(exc))
            return

        try:
            words = encode_value_to_words(entity.register, value)
        except EncodeError as exc:
            await self._publish_error(req, str(exc))
            return

        response = await self._safe_write_registers(
            req, address=write_address(entity.register), values=words
        )
        if response is None:
            return  # error already published

        # Mark before echoing: an in-flight poll capture is already stale.
        if self.ledger is not None:
            self.ledger.mark(req.bms_name, req.object_id)

        from jkbms2mqtt.mqtt import _format

        if entity.register.encoding is Encoding.BOOL32:
            display = "ON" if value else "OFF"
        else:
            display = _format(value)
        await self.publish(f"{req.bms_name}/{entity.topic_suffix}", display)

    async def _handle_packed_bit(self, req: WriteRequest, entity: PackedBitEntity) -> None:
        if not self._tier_enabled(entity.bit.tier):
            await self._publish_error(
                req,
                f"write rejected: enable_{entity.bit.tier.value}_writes is off; "
                f"enable it in the add-on configuration to modify this parameter",
            )
            return
        if not await self._pack_current(req):
            return

        try:
            desired_on = parse_boolean_payload(req.raw_payload)
        except ValueError as exc:
            await self._publish_error(req, str(exc))
            return

        current = await self._safe_read_register(req, address=entity.bit.register)
        if current is None:
            return  # error already published

        try:
            new_value = encode_packed_bit_value(
                entity.bit, desired_on=desired_on, current_register_value=current
            )
        except EncodeError as exc:  # pragma: no cover - register read is always u16
            await self._publish_error(req, str(exc))
            return

        response = await self._safe_write_register(
            req, address=entity.bit.register, value=new_value
        )
        if response is None:
            return

        if self.ledger is not None:
            self.ledger.mark(req.bms_name, req.object_id)

        await self.publish(
            f"{req.bms_name}/{entity.topic_suffix}", "ON" if desired_on else "OFF"
        )

    # -- pymodbus wrappers that consolidate error handling -----------------------------

    async def _safe_write_registers(
        self, req: WriteRequest, *, address: int, values: list[int]
    ) -> Any | None:
        try:
            response = await self.client.write_registers(
                address=address, values=values, device_id=req.slave_addr
            )
        except (TimeoutError, ConnectionError) as exc:
            await self._publish_error(req, f"write failed: {exc}")
            return None
        if response.isError():
            await self._publish_error(req, f"BMS rejected write: {response}")
            return None
        return response

    async def _safe_write_register(
        self, req: WriteRequest, *, address: int, value: int
    ) -> Any | None:
        """Write one register (FC06), falling back to a one-register FC16 write.

        PB2A16S20P firmware 15.41 rejects FC06 against the packed-bit register
        with illegal-data-address, although FC03 reads that same register and
        FC16 writes it. Confirmed on hardware — see docs/HW_TESTBENCH.md.
        """
        try:
            response = await self.client.write_register(
                address=address, value=value, device_id=req.slave_addr
            )
        except (TimeoutError, ConnectionError) as exc:
            await self._publish_error(req, f"write failed: {exc}")
            return None
        if response.isError():
            if getattr(response, "exception_code", None) != ILLEGAL_DATA_ADDRESS:
                await self._publish_error(req, f"BMS rejected write: {response}")
                return None
            logger.info(
                "FC06 unsupported at %#06x; retrying as a one-register FC16 write",
                address,
            )
            return await self._safe_write_registers(req, address=address, values=[value])
        return response

    async def _safe_read_register(
        self, req: WriteRequest, *, address: int
    ) -> int | None:
        try:
            response = await self.client.read_holding_registers(
                address=address, count=1, device_id=req.slave_addr
            )
        except (TimeoutError, ConnectionError) as exc:
            await self._publish_error(req, f"read-modify-write read failed: {exc}")
            return None
        if response.isError():
            await self._publish_error(req, f"BMS rejected RMW read: {response}")
            return None
        return int(response.registers[0])

    async def _pack_current(self, req: WriteRequest) -> bool:
        """Spec §11 condition 4: refuse a write to a pack whose data is not current."""
        if self.catalog is None:
            return True
        pack = self.catalog.pack_at(req.slave_addr)
        if pack is None:
            await self._publish_error(
                req, f"write rejected: bus address {req.slave_addr} is not in the pack catalog"
            )
            return False
        freshness = self.catalog.freshness(pack.pack_id, self.monotonic())
        if freshness is not Freshness.CURRENT:
            await self._publish_error(
                req,
                f"write rejected: the data of {req.bms_name} is not current ({freshness.value}); "
                f"a setting is only written to a pack that is reporting",
            )
            return False
        return True

    def _tier_enabled(self, tier: WriteTier) -> bool:
        return tier_enabled(self.settings, tier)

    async def _publish_error(self, req: WriteRequest, message: str) -> None:
        logger.warning("write rejected: %s/%s: %s", req.bms_name, req.object_id, message)
        await self.publish(
            f"{req.bms_name}/error",
            json.dumps({"param": req.object_id, "reason": message}),
        )
