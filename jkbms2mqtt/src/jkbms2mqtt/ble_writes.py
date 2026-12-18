"""Bluetooth setting writes: validate, sign, send, verify by readback.

The bridge owns every BLE write (OWNER_DECISIONS_V3 D4); the gateway only
executes a signed frame (CONTRACT_V2 §4). A ``/set`` command goes through:

1. **Gate**: the parameter is a writable catalog field (``jk_ble.writable_fields``;
   no non-setting action exists there), its tier is enabled, a command key is
   configured, the pack is current (catalog) with its link up, the pack uses the
   JK02_32S layout (the only write table ported), no other write is pending for
   it, writes are not blocked (see 6), the frame that shows the setting was read
   within ``READBACK_MAX_AGE_S``, and the BMS lists the command as supported.
2. **Validate** the value: type, range (``jk_ble.encode_write``).
3. **Build** the 20-byte JK command frame and **sign** it (``ble_ingest.command_message``);
   publish it non-retained. One pending write per pack; never retried.
4. **Ack**: ``dispatched`` means the gateway sent it to the BMS, not that the BMS
   applied it. ``rejected`` before dispatch -> FAILED. No ack within
   ``ACK_TIMEOUT_S`` -> UNKNOWN_OUTCOME (the gateway may have sent it).
5. **Verify** with the first frame of the setting's readback type that arrives
   after the dispatch (the gateway re-reads 500 ms after a write): the stored
   value equals the request -> VERIFIED, else FAILED. None within
   ``READBACK_TIMEOUT_S`` -> UNKNOWN_OUTCOME.
6. **Block** further writes to the pack after FAILED-without-readback or
   UNKNOWN_OUTCOME, and when a readback shows a setting changed outside the
   bridge (drift, e.g. the JK app): until the next fresh frame of that type.

Every step is logged and published as an audit entry (``<bms_name>/write_audit``)
and the outcome on ``<bms_name>/write_result``; rejections on
``<bms_name>/error`` as with serial / tcp. Nothing secret is in any of them.
The audit is not persisted in the store (owner decision 2026-12-17).

A write still pending when its MQTT session ends (broker reconnect, bridge
stop or crash) never vanishes silently (owner decision 2026-12-17, item 6):
every pending write sits in a ``PendingJournal`` from just before its command
is published until its outcome; the journal outlives the session (and, with a
file, the process). The next session's ``recover`` ends each entry left there
with an explicit UNKNOWN_OUTCOME — result, audit entry and log line like any
other outcome — and blocks writes to that pack until a fresh read of the
setting's frame type. The journal holds only the in-flight operation (no key,
no command frame) and is emptied as soon as an outcome is published.
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum, unique
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from jkbms2mqtt.ble_ingest import MAX_EXPIRY_AHEAD_S, command_message, command_topic
from jkbms2mqtt.catalog import Freshness
from jkbms2mqtt.protocol import jk_ble
from jkbms2mqtt.protocol.jk_ble import (
    FRAME_DEVICE_INFO,
    FRAME_SETTINGS,
    BleField,
    CommandError,
    Value,
    Variant,
)
from jkbms2mqtt.write_executor import parse_boolean_payload, parse_numeric_payload, tier_enabled

if TYPE_CHECKING:
    from jkbms2mqtt.ble_ingest import AckMessage
    from jkbms2mqtt.ble_source import BleBridge
    from jkbms2mqtt.catalog import Catalog
    from jkbms2mqtt.config import Settings

logger = logging.getLogger(__name__)

ACK_TIMEOUT_S: Final = 10.0
READBACK_TIMEOUT_S: Final = 30.0
# The gateway re-reads settings and device info at least every 60 s.
READBACK_MAX_AGE_S: Final = 120.0
# Seconds a command stays valid; the gateway refuses more than 60.
EXPIRY_S: Final = 30

PublishFn = Callable[[str, str, int, bool], Awaitable[None]]


@unique
class Outcome(str, Enum):
    VERIFIED = "VERIFIED"
    FAILED = "FAILED"
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"


@dataclass
class _Pending:
    operation_id: str
    address: int
    bms_name: str
    field: BleField
    requested: float | bool
    before: Value | None
    sent_at: float
    dispatched_at: float | None = None
    ack_reason: str = ""


SESSION_LOST_REASON: Final = (
    "the bridge's MQTT session ended while the write was pending (broker reconnect or "
    "bridge restart); the BMS may or may not have applied it"
)


@dataclass
class PendingJournal:
    """The writes in flight, kept across MQTT sessions and, with ``path``, restarts.

    One JSON object per operation id: address, pack, parameter, requested and
    previous value, wall time sent. Written atomically on every change; a
    missing or unreadable file is an empty journal (logged), never an error.
    """

    path: Path | None = None
    _entries: dict[str, dict[str, Any]] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise TypeError("not an object")
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("ble write: pending-write journal %s unreadable (%s); ignored",
                           self.path, exc)
            return
        self._entries = {str(k): v for k, v in data.items() if isinstance(v, dict)}

    def add(self, operation_id: str, entry: dict[str, Any]) -> None:
        self._entries[operation_id] = entry
        self._save()

    def remove(self, operation_id: str) -> None:
        if self._entries.pop(operation_id, None) is not None:
            self._save()

    def entries(self) -> list[tuple[str, dict[str, Any]]]:
        return list(self._entries.items())

    def _save(self) -> None:
        if self.path is None:
            return
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        try:
            tmp.write_text(json.dumps(self._entries, sort_keys=True), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            logger.warning("ble write: could not save the pending-write journal %s: %s",
                           self.path, exc)


def _readback_type(f: BleField) -> int:
    assert f.write is not None
    return FRAME_DEVICE_INFO if f.write.verify == "device_info" else FRAME_SETTINGS


def _matches(f: BleField, stored: Value | None, requested: float | bool) -> bool:
    if stored is None:
        return False
    if isinstance(requested, bool) or f.kind in ("bool", "flag"):
        return bool(stored) is bool(requested)
    assert f.write is not None
    tolerance = max(f.write.step, f.scale) / 2 + 1e-9
    return abs(float(stored) - float(requested)) <= tolerance


@dataclass
class BleWriteManager:
    settings: Settings
    bridge: BleBridge
    catalog: Catalog
    publish: PublishFn
    monotonic: Callable[[], float] = time.monotonic
    wall: Callable[[], float] = time.time
    new_id: Callable[[], str] = field(default=lambda: uuid.uuid4().hex)
    # Shared by every session of a bridge run (app.py), so a write a broker
    # reconnect cut off is reported by the next session.
    journal: PendingJournal = field(default_factory=PendingJournal)

    _pending: dict[int, _Pending] = field(default_factory=dict, init=False)
    # address -> (reason, frame type whose next fresh frame lifts it, blocked at)
    _blocked: dict[int, tuple[str, int, float]] = field(default_factory=dict, init=False)
    _counter: int = field(default=0, init=False)
    # Last readback per (address, frame type), for drift detection.
    _seen: dict[tuple[int, int], dict[str, Value]] = field(default_factory=dict, init=False)

    @property
    def _key(self) -> bytes:
        return bytes.fromhex(self.settings.ble_command_key.get_secret_value())

    def pending(self, address: int) -> str | None:
        p = self._pending.get(address)
        return None if p is None else p.operation_id

    def blocked(self, address: int) -> str | None:
        b = self._blocked.get(address)
        return None if b is None else b[0]

    # -- /set -------------------------------------------------------------------------------

    async def submit(self, bms_name: str, object_id: str, raw_payload: str) -> None:
        address = self.bridge.address_of(bms_name)
        if address is None:
            return
        fields = {f.key: f for f in jk_ble.writable_fields()}
        f = fields.get(object_id)
        if f is None or f.write is None:
            await self._error(bms_name, object_id, f"unknown parameter: {object_id}")
            return
        reason = self._gate(address, f)
        if reason is not None:
            await self._error(bms_name, object_id, f"write rejected: {reason}")
            return
        try:
            value: float | bool = (
                parse_boolean_payload(raw_payload) if f.kind in ("bool", "flag")
                else parse_numeric_payload(raw_payload)
            )
            frame = jk_ble.encode_write(f, value)
        except (ValueError, CommandError) as exc:
            await self._error(bms_name, object_id, str(exc))
            return
        readback = self.bridge.last_values(address, _readback_type(f))
        before = None if readback is None else readback.get(f.key)
        if _matches(f, before, value):
            await self._result(bms_name, f.key, operation_id=None, requested=value, before=before,
                               after=before, outcome=Outcome.VERIFIED,
                               reason="already set; nothing sent")
            return
        operation_id = self.new_id()
        self._counter = max(self._counter + 1, int(self.wall() * 1000))
        expires = int(self.wall()) + EXPIRY_S
        assert EXPIRY_S < MAX_EXPIRY_AHEAD_S
        message = command_message(key=self._key, command_id=operation_id, address=address,
                                  counter=self._counter, expires=expires, frame=frame)
        self._pending[address] = _Pending(operation_id, address, bms_name, f, value, before,
                                          sent_at=self.monotonic())
        # Journaled before the command leaves: if the session ends from here
        # on, the next one reports the write as UNKNOWN_OUTCOME (item 6).
        self.journal.add(operation_id, {"address": address, "bms_name": bms_name,
                                        "param": f.key, "requested": value, "before": before,
                                        "sent_ts": round(self.wall(), 3)})
        await self._audit(bms_name, {"event": "SENT", "operation_id": operation_id,
                                     "param": f.key, "requested": value, "before": before,
                                     "command": f"0x{f.write.command:02X}"})
        gateway = self.bridge.gateway_of(address)
        assert gateway is not None  # _gate: the link is up, so a gateway serves the pack
        await self.publish(command_topic(gateway, address), message, 1, False)

    def _gate(self, address: int, f: BleField) -> str | None:
        assert f.write is not None
        if not tier_enabled(self.settings, f.write.tier):
            return (f"enable_{f.write.tier.value}_writes is off; enable it in the add-on "
                    "configuration to modify this parameter")
        if not self.settings.ble_writes_possible:
            return "no bluetooth.command_key configured; writes over Bluetooth are off"
        pack = self.catalog.pack_at(address)
        if pack is None or self.catalog.freshness(pack.pack_id, self.monotonic()) is not Freshness.CURRENT:
            return "the pack's data is not current; a setting is only written to a pack that is reporting"
        if not self.bridge.link_up(address):
            return "the gateway or its BLE link to this pack is down"
        if self.bridge.variant(address) is not Variant.JK02_32S:
            return "writes are only supported for the JK02_32S frame layout"
        if address in self._pending:
            return "another write to this pack is still pending"
        if address in self._blocked:
            return self._blocked[address][0]
        frame_type = _readback_type(f)
        read_at = self.bridge.frame_time(address, frame_type)
        if read_at is None or self.monotonic() - read_at > READBACK_MAX_AGE_S:
            return "no fresh readback of this setting from the BMS yet"
        if not jk_ble.command_supported(self.bridge.supported_commands(address), f.write.command):
            return f"the BMS does not list command 0x{f.write.command:02X} as supported"
        return None

    # -- gateway feedback ---------------------------------------------------------------------

    async def on_ack(self, address: int, ack: AckMessage) -> None:
        p = self._pending.get(address)
        if p is None or p.operation_id != ack.command_id:
            logger.info("ble write: ack for an unknown command on address %d ignored", address)
            return
        await self._audit(p.bms_name, {"event": "ACK", "operation_id": p.operation_id,
                                       "status": "dispatched" if ack.dispatched else "rejected",
                                       "reason": ack.reason})
        if ack.dispatched:
            p.dispatched_at = self.monotonic()
            return
        if p.dispatched_at is None:
            # Refused before reaching the BMS. No retry: the next write needs a fresh read.
            await self._finish(p, None, Outcome.FAILED, f"gateway rejected: {ack.reason}",
                               block=True)
        else:
            p.ack_reason = ack.reason  # e.g. link_lost after dispatch: the readback decides

    async def on_readback(
        self, address: int, frame_type: int, values: Mapping[str, Value], now: float
    ) -> None:
        """A fresh settings / device-info frame: verify, detect drift, lift a block."""
        p = self._pending.get(address)
        explained: str | None = None
        if p is not None and _readback_type(p.field) == frame_type and p.dispatched_at is not None \
                and now > p.dispatched_at:
            explained = p.field.key
            after = values.get(p.field.key)
            ok = _matches(p.field, after, p.requested)
            await self._finish(p, after, Outcome.VERIFIED if ok else Outcome.FAILED,
                               "" if ok else "the BMS stored another value")
        drift = self._drift(address, frame_type, values, explained)
        block = self._blocked.get(address)
        if drift:
            reason = (f"settings changed outside the bridge ({', '.join(drift)}); writes "
                      "resume after the next fresh read")
            self._blocked[address] = (reason, frame_type, now)
            await self._audit(self.bridge.bms_name(address),
                              {"event": "EXTERNAL_CHANGE", "params": drift})
        elif block is not None and block[1] == frame_type and now > block[2]:
            del self._blocked[address]
            logger.info("ble write: %s writable again after a fresh read",
                        self.bridge.bms_name(address))

    def _drift(self, address: int, frame_type: int, values: Mapping[str, Value],
               explained: str | None) -> list[str]:
        previous = self._seen.get((address, frame_type))
        self._seen[(address, frame_type)] = dict(values)
        if previous is None:
            return []
        changed = []
        for f in jk_ble.writable_fields():
            if _readback_type(f) != frame_type or f.key == explained:
                continue
            if f.key in values and f.key in previous and values[f.key] != previous[f.key]:
                changed.append(f.key)
        return changed

    async def tick(self) -> None:
        """Time-outs: no ack, or no readback after a dispatch."""
        now = self.monotonic()
        for p in list(self._pending.values()):
            if p.dispatched_at is None and now - p.sent_at > ACK_TIMEOUT_S:
                await self._finish(p, None, Outcome.UNKNOWN_OUTCOME,
                                   "no acknowledgement from the gateway", block=True)
            elif p.dispatched_at is not None and now - p.dispatched_at > READBACK_TIMEOUT_S:
                reason = "no readback after the write"
                if p.ack_reason:
                    reason += f" (gateway: {p.ack_reason})"
                await self._finish(p, None, Outcome.UNKNOWN_OUTCOME, reason, block=True)

    # -- outputs ------------------------------------------------------------------------------

    async def _finish(self, p: _Pending, after: Value | None, outcome: Outcome, reason: str,
                      *, block: bool = False) -> None:
        del self._pending[p.address]
        if block:
            self._blocked[p.address] = (
                f"the last write ended {outcome.value}; writes resume after the next fresh read",
                _readback_type(p.field), self.monotonic(),
            )
        await self._result(p.bms_name, p.field.key, operation_id=p.operation_id,
                           requested=p.requested, before=p.before, after=after, outcome=outcome,
                           reason=reason)
        # Only once the outcome is out: a session that dies before still has it.
        self.journal.remove(p.operation_id)

    async def recover(self) -> None:
        """End every write an earlier session left pending as UNKNOWN_OUTCOME (item 6).

        Called once per session, after the packs are announced and before any
        command is accepted. Each such pack stays blocked until a fresh read of
        the setting's frame type; a parameter or pack the bridge no longer has
        is still reported, then dropped.
        """
        for operation_id, entry in self.journal.entries():
            param = str(entry.get("param", ""))
            address = entry.get("address")
            bms_name = str(entry.get("bms_name", ""))
            known = isinstance(address, int) and address in self.bridge.addresses
            if known:
                assert isinstance(address, int)
                bms_name = self.bridge.bms_name(address)
                fields = {f.key: f for f in jk_ble.writable_fields()}
                frame_type = _readback_type(fields[param]) if param in fields else FRAME_SETTINGS
                self._blocked[address] = (
                    f"the last write ended {Outcome.UNKNOWN_OUTCOME.value}; writes resume "
                    "after the next fresh read", frame_type, self.monotonic(),
                )
            if bms_name:
                await self._result(bms_name, param, operation_id=operation_id,
                                   requested=entry.get("requested"), before=entry.get("before"),
                                   after=None, outcome=Outcome.UNKNOWN_OUTCOME,
                                   reason=SESSION_LOST_REASON)
            else:
                logger.warning("ble write %s: %s %s", operation_id,
                               Outcome.UNKNOWN_OUTCOME.value, SESSION_LOST_REASON)
            self.journal.remove(operation_id)

    async def _result(self, bms_name: str, param: str, *, operation_id: str | None,
                      requested: object, before: object, after: Value | None,
                      outcome: Outcome, reason: str) -> None:
        entry: dict[str, Any] = {
            "operation_id": operation_id, "param": param, "requested": requested,
            "before": before, "after": after, "outcome": outcome.value, "reason": reason,
            "ts": round(self.wall(), 3),
        }
        log = logger.info if outcome is Outcome.VERIFIED else logger.warning
        log("ble write %s/%s: %s %s", bms_name, param, outcome.value, reason)
        await self._audit(bms_name, {"event": outcome.value, **entry})
        await self.publish(f"{bms_name}/write_result", json.dumps(entry), 1, False)

    async def _audit(self, bms_name: str, entry: dict[str, Any]) -> None:
        await self.publish(f"{bms_name}/write_audit", json.dumps(entry), 1, False)

    async def _error(self, bms_name: str, param: str, message: str) -> None:
        logger.warning("write rejected: %s/%s: %s", bms_name, param, message)
        await self.publish(f"{bms_name}/error", json.dumps({"param": param, "reason": message}),
                           1, False)
