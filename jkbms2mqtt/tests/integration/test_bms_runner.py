"""End-to-end BmsRunner tests against a fake pymodbus client.

A real pymodbus.server would tie us to the library's internals; instead we
use a small fake client that returns canned register data. This still
exercises every code path in BmsRunner — the contract is the
read_holding_registers signature, which is pymodbus' own public API.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest

from jkbms2mqtt.bms_runner import (
    BASE_INFO,
    BLOCK_A_COUNT,
    BLOCK_B_COUNT,
    BLOCK_B_OFFSET,
    BLOCK_C_COUNT,
    BLOCK_C_OFFSET,
    BmsRunner,
)
from jkbms2mqtt.catalog import Catalog, Freshness, PackSample
from jkbms2mqtt.config import Settings, Transport
from jkbms2mqtt.protocol.jk_modbus import BASE_RT, INFO_BLOCK_WORDS
from jkbms2mqtt.protocol.jk_settings import (
    PACKED_BIT_REGISTER,
    SETTINGS_BLOCK_BASE,
    SETTINGS_BLOCK_CHUNKS,
    SETTINGS_BLOCK_WORDS,
)

# -- Fake client + helpers --------------------------------------------------------------


@dataclass
class FakeResponse:
    registers: list[int] = field(default_factory=list)
    error: bool = False

    def isError(self) -> bool:
        return self.error


@dataclass
class FakeClient:
    """Returns canned responses keyed on (slave_id, address) → list of regs."""

    map: dict[tuple[int, int], FakeResponse] = field(default_factory=dict)
    # If a key is not found, behaviour is controlled by:
    miss: Any = None  # FakeResponse, Exception, or None

    calls: list[tuple[int, int, int]] = field(default_factory=list)

    async def read_holding_registers(
        self, *, address: int, count: int, device_id: int
    ) -> Any:
        self.calls.append((device_id, address, count))
        key = (device_id, address)
        if key in self.map:
            r = self.map[key]
            return FakeResponse(
                registers=list(r.registers)[:count]
                + [0] * max(0, count - len(r.registers)),
                error=r.error,
            )
        if isinstance(self.miss, Exception):
            raise self.miss
        if isinstance(self.miss, FakeResponse):
            return self.miss
        return FakeResponse(error=True)


@dataclass
class PublishCapture:
    log: list[tuple[str, str, int, bool]] = field(default_factory=list)

    async def __call__(self, topic: str, payload: str, qos: int, retain: bool) -> None:
        self.log.append((topic, payload, qos, retain))


def _settings(**overrides: Any) -> Settings:
    base = {
        "transport": Transport.TCP_GATEWAY,
        "gateway_host": "x.x.x.x",
        "gateway_port": 502,
        "poll_interval_s": 1.0,
    }
    base.update(overrides)
    return Settings(**base)


def _block_a_for_pack_at(*, voltage_v: float, soc: int, cell_count: int = 16) -> list[int]:
    """Build a 120-register block A with cells, total V, total I, SoC etc."""
    regs = [0] * BLOCK_A_COUNT
    # Cell-present bitmap: cells 1..cell_count.
    mask = (1 << cell_count) - 1
    regs[0x20] = (mask >> 16) & 0xFFFF
    regs[0x21] = mask & 0xFFFF
    # Cell voltages: all at 3300 mV.
    for i in range(cell_count):
        regs[i] = 3300
    # MOSFET temp 25.0 °C
    regs[0x45] = 250
    # Total voltage (mV)
    mv = int(round(voltage_v * 1000))
    regs[0x48] = (mv >> 16) & 0xFFFF
    regs[0x49] = mv & 0xFFFF
    # Total current 0
    regs[0x4C] = 0
    regs[0x4D] = 0
    # Probe 1 / 2 temps 24.0 / 24.5
    regs[0x4E] = 240
    regs[0x4F] = 245
    # Balance state + SoC: balance=0, SoC=soc
    regs[0x53] = soc
    # Charge|discharge enabled
    regs[0x60] = (1 << 8) | 1
    return regs


def _info_block(*, model: str = "JK-PB2A16S15P", sw: str = "SW1209HE") -> list[int]:
    """Pack model/hw/sw/serial into an INFO block."""
    regs = [0] * INFO_BLOCK_WORDS

    def _pack(off: int, text: str, length_bytes: int) -> None:
        encoded = text.encode("ascii")[:length_bytes].ljust(length_bytes, b"\x00")
        for i in range(length_bytes // 2):
            regs[off + i] = (encoded[2 * i] << 8) | encoded[2 * i + 1]

    _pack(0x00, model, 16)
    _pack(0x08, "HW10A20H", 8)
    _pack(0x0C, sw, 8)
    _pack(0x28, "JK202401012345", 16)
    return regs


# -- Tests --------------------------------------------------------------------------


async def test_first_cycle_publishes_discovery_state_and_static_info() -> None:
    client = FakeClient(
        map={
            (1, BASE_RT): FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=75)),
            (1, BASE_RT + BLOCK_B_OFFSET): FakeResponse(registers=[0] * BLOCK_B_COUNT),
            (1, BASE_RT + BLOCK_C_OFFSET): FakeResponse(registers=[0] * BLOCK_C_COUNT),
            (1, BASE_INFO): FakeResponse(registers=_info_block()),
        }
    )
    pub = PublishCapture()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    await runner.announce_discovery()
    await runner._poll_once()

    topics = [t for t, _, _, _ in pub.log]
    # Discovery topic shape: homeassistant/sensor/BMS_1_device_<obj>/config
    assert any("BMS_1_device_total_voltage/config" in t for t in topics)
    # State
    assert ("BMS_1/Total_Voltage_V", "53.000", 0, False) in pub.log
    assert ("BMS_1/SOC_percentage", "75", 0, False) in pub.log
    # Static info
    assert ("BMS_1/bms", "JK-PB2A16S15P", 0, True) in pub.log


async def test_six_bms_each_publishes_independently() -> None:
    """Closes the 'only BMS_5 works' bug: 6 BMSes → 6 distinct device topics."""
    client = FakeClient(
        map={
            (sid, BASE_RT): FakeResponse(
                registers=_block_a_for_pack_at(voltage_v=53.0 + sid * 0.01, soc=70 + sid)
            )
            for sid in range(1, 7)
        }
    )
    # Block B / C / INFO miss → graceful (defaults to error response)
    pub = PublishCapture()
    runners = [
        BmsRunner(
            client=client,  # type: ignore[arg-type]
            settings=_settings(),
            slave_addr=sid,
            bms_name=f"BMS_{sid}",
            publish=pub,
        )
        for sid in range(1, 7)
    ]
    for r in runners:
        await r._poll_once()

    topics = {t for t, _, _, _ in pub.log}
    # Each BMS has its own Total_Voltage_V publish.
    for sid in range(1, 7):
        assert f"BMS_{sid}/Total_Voltage_V" in topics


async def test_block_b_failure_does_not_block_publish() -> None:
    client = FakeClient(
        map={
            (1, BASE_RT): FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50)),
            # Block B + C miss → FakeResponse(error=True)
        },
        miss=FakeResponse(error=True),
    )
    pub = PublishCapture()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    await runner._poll_once()
    assert any(t == "BMS_1/Total_Voltage_V" for t, _, _, _ in pub.log)


async def test_block_a_failure_skips_publish() -> None:
    client = FakeClient(map={}, miss=FakeResponse(error=True))
    pub = PublishCapture()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    await runner._poll_once()
    # Nothing published from state — but no crash either.
    state_topics = [t for t, _, q, _ in pub.log if q == 0]
    assert not any(t == "BMS_1/Total_Voltage_V" for t in state_topics)


async def test_block_a_connection_error_caught() -> None:
    client = FakeClient(map={}, miss=ConnectionError("dropped"))
    pub = PublishCapture()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    await runner._poll_once()
    # Connection error during block A → poll returns silently.


async def test_block_b_connection_error_does_not_crash() -> None:
    """Block B failure must not abort the cycle."""
    # Use a custom client that fails only on block B address.
    @dataclass
    class _Client:
        called: list[tuple[int, int]] = field(default_factory=list)

        async def read_holding_registers(
            self, *, address: int, count: int, device_id: int
        ) -> Any:
            self.called.append((device_id, address))
            if address == BASE_RT:
                return FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50))
            if address == BASE_RT + BLOCK_B_OFFSET:
                raise ConnectionError("block B dropped")
            if address == BASE_RT + BLOCK_C_OFFSET:
                return FakeResponse(registers=[0] * BLOCK_C_COUNT)
            return FakeResponse(error=True)

    client = _Client()
    pub = PublishCapture()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    await runner._poll_once()
    assert any(t == "BMS_1/Total_Voltage_V" for t, _, _, _ in pub.log)


async def test_block_c_connection_error_does_not_crash() -> None:
    @dataclass
    class _Client:
        async def read_holding_registers(
            self, *, address: int, count: int, device_id: int
        ) -> Any:
            if address == BASE_RT:
                return FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50))
            if address == BASE_RT + BLOCK_C_OFFSET:
                raise ConnectionError("block C dropped")
            return FakeResponse(registers=[0] * 50)

    runner = BmsRunner(
        client=_Client(),  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=PublishCapture(),
    )
    await runner._poll_once()


async def test_static_info_read_error_does_not_block_state() -> None:
    @dataclass
    class _Client:
        async def read_holding_registers(
            self, *, address: int, count: int, device_id: int
        ) -> Any:
            if address == BASE_INFO:
                raise TimeoutError("info read slow")
            if address == BASE_RT:
                return FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50))
            return FakeResponse(registers=[0] * count)

    pub = PublishCapture()
    runner = BmsRunner(
        client=_Client(),  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    await runner._poll_once()
    # State published; static info did not crash.
    assert any(t == "BMS_1/Total_Voltage_V" for t, _, _, _ in pub.log)
    # No 'bms' static-info topic published.
    assert not any(t == "BMS_1/bms" for t, _, _, _ in pub.log)


async def test_static_info_modbus_error_skipped() -> None:
    @dataclass
    class _Client:
        async def read_holding_registers(
            self, *, address: int, count: int, device_id: int
        ) -> Any:
            if address == BASE_INFO:
                return FakeResponse(error=True)
            if address == BASE_RT:
                return FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50))
            return FakeResponse(registers=[0] * count)

    pub = PublishCapture()
    runner = BmsRunner(
        client=_Client(),  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    await runner._poll_once()
    assert not any(t == "BMS_1/bms" for t, _, _, _ in pub.log)


async def test_static_info_published_only_once() -> None:
    client = FakeClient(
        map={
            (1, BASE_RT): FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50)),
            (1, BASE_INFO): FakeResponse(registers=_info_block()),
        }
    )
    pub = PublishCapture()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    await runner._poll_once()
    await runner._poll_once()
    bms_topic_count = sum(1 for t, _, _, _ in pub.log if t == "BMS_1/bms")
    assert bms_topic_count == 1


async def test_announce_discovery_idempotent() -> None:
    client = FakeClient(map={})
    pub = PublishCapture()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    await runner.announce_discovery()
    first_count = len(pub.log)
    await runner.announce_discovery()
    assert len(pub.log) == first_count  # second call is a no-op


async def test_cell_count_change_republishes_discovery() -> None:
    """If the BMS reports a different cell count, discovery is re-emitted."""
    # First poll: 8 cells. Second poll: 16 cells.
    client = FakeClient(
        map={
            (1, BASE_RT): FakeResponse(
                registers=_block_a_for_pack_at(voltage_v=26.0, soc=50, cell_count=8)
            ),
        }
    )
    pub = PublishCapture()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    await runner.announce_discovery()  # initial: cell_count=16 default
    # Snapshot count of discovery topics so we can detect re-announce.
    discovery_count_before = sum(
        1 for t, _, _, r in pub.log if r and t.endswith("/config")
    )
    await runner._poll_once()  # detects cell_count=8 → re-announces
    discovery_count_after = sum(
        1 for t, _, _, r in pub.log if r and t.endswith("/config")
    )
    assert discovery_count_after > discovery_count_before


# -- last_seen -------------------------------------------------------------------------


async def test_successful_poll_publishes_retained_last_seen() -> None:
    client = FakeClient(
        map={
            (1, BASE_RT): FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50)),
        }
    )
    pub = PublishCapture()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
        clock=lambda: datetime(2026, 9, 15, 10, 21, 7, tzinfo=UTC),
    )
    await runner._poll_once()
    assert ("BMS_1/Last_seen", "2026-09-15T10:21:07+00:00", 1, True) in pub.log
    # Published after the live state it vouches for.
    topics = [t for t, _, _, _ in pub.log]
    assert topics.index("BMS_1/Last_seen") > topics.index("BMS_1/Total_Voltage_V")


async def test_default_clock_is_timezone_aware_utc() -> None:
    client = FakeClient(
        map={
            (1, BASE_RT): FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50)),
        }
    )
    pub = PublishCapture()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    before = datetime.now(UTC).replace(microsecond=0)
    await runner._poll_once()
    payload = next(p for t, p, _, _ in pub.log if t == "BMS_1/Last_seen")
    stamp = datetime.fromisoformat(payload)
    assert stamp.utcoffset() is not None
    assert before <= stamp <= datetime.now(UTC)


@pytest.mark.parametrize(
    "miss", [FakeResponse(error=True), ConnectionError("dropped"), TimeoutError("slow")]
)
async def test_failed_poll_does_not_publish_last_seen(miss: Any) -> None:
    pub = PublishCapture()
    runner = BmsRunner(
        client=FakeClient(map={}, miss=miss),  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    await runner._poll_once()
    assert not any(t == "BMS_1/Last_seen" for t, _, _, _ in pub.log)


async def test_silent_pack_through_the_real_transport_is_a_logged_miss(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """pymodbus raises ModbusIOException for a pack that never answers. Before
    the transport translated it, it escaped _poll_once and restarted the
    session of every pack."""
    from pymodbus.exceptions import ModbusIOException

    from jkbms2mqtt.transport import FrameGapClient

    inner = FakeClient(map={}, miss=ModbusIOException("No response received after 3 retries"))
    pub = PublishCapture()
    runner = BmsRunner(
        client=FrameGapClient(inner, min_gap_s=0.0),  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=4,
        bms_name="BMS_4",
        publish=pub,
    )
    await runner._poll_once()
    assert "BMS 4: block A read failed" in caplog.text
    assert pub.log == []


# -- poll_loop -------------------------------------------------------------------------


async def test_poll_loop_runs_then_cancels() -> None:
    """The poll_loop must publish at least once and cleanly accept cancellation."""
    client = FakeClient(
        map={
            (1, BASE_RT): FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50)),
        }
    )
    pub = PublishCapture()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(poll_interval_s=1.0),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    task = asyncio.create_task(runner.poll_loop())
    for _ in range(100):
        if any(t == "BMS_1/Total_Voltage_V" for t, _, _, _ in pub.log):
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert any(t == "BMS_1/Total_Voltage_V" for t, _, _, _ in pub.log)


# -- Settings readback -----------------------------------------------------------------


def _settings_block_with(
    *, max_charge_a: float = 40.0, smart_sleep_v: float = 3.5
) -> list[int]:
    """Build a settings block with a couple of recognisable values set."""
    regs = [0] * SETTINGS_BLOCK_WORDS
    # max_charge_current at 0x1016, U32_MILLI (value × 1000).
    val = int(round(max_charge_a * 1000))
    off = 0x1016 - SETTINGS_BLOCK_BASE
    regs[off] = (val >> 16) & 0xFFFF
    regs[off + 1] = val & 0xFFFF
    # smart_sleep_voltage at 0x1000, U32_MILLI.
    val = int(round(smart_sleep_v * 1000))
    off = 0x1000 - SETTINGS_BLOCK_BASE
    regs[off] = (val >> 16) & 0xFFFF
    regs[off + 1] = val & 0xFFFF
    return regs


def _settings_chunk_map(slave: int, block: list[int]) -> dict[tuple[int, int], FakeResponse]:
    """Slice a full settings block into FakeResponses keyed by chunk address."""
    out: dict[tuple[int, int], FakeResponse] = {}
    for chunk_addr, chunk_count in SETTINGS_BLOCK_CHUNKS:
        off = chunk_addr - SETTINGS_BLOCK_BASE
        out[(slave, chunk_addr)] = FakeResponse(registers=block[off : off + chunk_count])
    return out


async def test_settings_block_state_published() -> None:
    block = _settings_block_with(max_charge_a=40.0, smart_sleep_v=3.5)
    client = FakeClient(
        map={
            (1, BASE_RT): FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50)),
            (1, PACKED_BIT_REGISTER): FakeResponse(registers=[0x0040]),  # smart_sleep on
            **_settings_chunk_map(1, block),
        }
    )
    pub = PublishCapture()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    await runner._poll_once()

    by_topic = {t: p for t, p, _, _ in pub.log}
    # Settings state is published whether or not the tier is enabled.
    # U32_MILLI → 3 decimals
    assert by_topic.get("BMS_1/control/max_charge_current") == "40.000"
    assert by_topic.get("BMS_1/control/smart_sleep_voltage") == "3.500"
    # Packed bits are unverified — not published without debug flag.
    assert "BMS_1/control/smart_sleep_switch" not in by_topic


def _settings_client_for_guard() -> FakeClient:
    block = _settings_block_with(max_charge_a=40.0, smart_sleep_v=3.5)
    return FakeClient(
        map={
            (1, BASE_RT): FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50)),
            (1, PACKED_BIT_REGISTER): FakeResponse(registers=[0x0040]),
            **_settings_chunk_map(1, block),
        }
    )


async def test_write_ledger_suppresses_a_superseded_settings_capture() -> None:
    """A capture older than a successful write must not publish over its echo.

    This is the #34 flip: the executor echoes the new value, then the poll
    republishes the value it read moments earlier and Home Assistant appears
    to revert. Only the written parameter is dropped.
    """
    from jkbms2mqtt.write_ledger import WriteLedger

    pub = PublishCapture()
    # A clock far in the future, so the mark is later than any real capture.
    ledger = WriteLedger(clock=lambda: 1e18)
    ledger.mark("BMS_1", "max_charge_current")
    runner = BmsRunner(
        client=_settings_client_for_guard(),  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
        ledger=ledger,
    )
    await runner._poll_once()

    by_topic = {t: p for t, p, _, _ in pub.log}
    assert "BMS_1/control/max_charge_current" not in by_topic
    # Untouched parameters are unaffected — the guard is per-parameter.
    assert by_topic.get("BMS_1/control/smart_sleep_voltage") == "3.500"


async def test_write_ledger_keeps_a_capture_taken_after_the_write() -> None:
    """The guard must not hide a real reading, or failed writes become invisible."""
    from jkbms2mqtt.write_ledger import WriteLedger

    pub = PublishCapture()
    ledger = WriteLedger(clock=lambda: 0.0)   # every mark predates any capture
    ledger.mark("BMS_1", "max_charge_current")
    runner = BmsRunner(
        client=_settings_client_for_guard(),  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
        ledger=ledger,
    )
    await runner._poll_once()

    by_topic = {t: p for t, p, _, _ in pub.log}
    assert by_topic.get("BMS_1/control/max_charge_current") == "40.000"


def _control_topics(pub: PublishCapture) -> list[str]:
    return [t for t, _, _, _ in pub.log if t.startswith("BMS_1/control/")]


async def test_retained_settings_are_published_only_when_they_change() -> None:
    """Settings are re-read every cycle but almost never change."""
    client = _settings_client_for_guard()
    pub = PublishCapture()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(), slave_addr=1, bms_name="BMS_1", publish=pub,
    )
    await runner._poll_once()
    assert "BMS_1/control/max_charge_current" in _control_topics(pub)

    pub.log.clear()
    await runner._poll_once()
    assert _control_topics(pub) == []

    # Non-retained telemetry and the freshness heartbeat must keep publishing:
    # the broker holds nothing for them, so filtering would strand Home
    # Assistant after a restart.
    topics = [t for t, _, _, _ in pub.log]
    assert "BMS_1/Total_Voltage_V" in topics
    assert "BMS_1/Last_seen" in topics


async def test_a_changed_setting_is_republished() -> None:
    client = _settings_client_for_guard()
    pub = PublishCapture()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(), slave_addr=1, bms_name="BMS_1", publish=pub,
    )
    await runner._poll_once()
    pub.log.clear()

    client.map.update(_settings_chunk_map(1, _settings_block_with(max_charge_a=50.0)))
    await runner._poll_once()

    by_topic = {t: p for t, p, _, _ in pub.log}
    assert by_topic.get("BMS_1/control/max_charge_current") == "50.000"
    # The parameter that did not move stays quiet.
    assert "BMS_1/control/smart_sleep_voltage" not in by_topic


async def test_force_full_republish_resends_retained_state() -> None:
    """A new MQTT session may face a broker that lost its retained set."""
    client = _settings_client_for_guard()
    pub = PublishCapture()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(), slave_addr=1, bms_name="BMS_1", publish=pub,
    )
    await runner._poll_once()
    pub.log.clear()

    runner.force_full_republish()
    await runner._poll_once()
    assert "BMS_1/control/max_charge_current" in _control_topics(pub)


async def test_resend_all_reannounces_discovery_and_retained_state() -> None:
    """What the bridge does when Home Assistant announces it has restarted."""
    client = _settings_client_for_guard()
    pub = PublishCapture()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(), slave_addr=1, bms_name="BMS_1", publish=pub,
    )
    await runner.announce_discovery()
    await runner._poll_once()
    pub.log.clear()

    await runner.resend_all()
    assert any("/config" in t for t, _, _, _ in pub.log), "discovery not re-announced"

    pub.log.clear()
    await runner._poll_once()
    assert "BMS_1/control/max_charge_current" in _control_topics(pub)


async def test_a_failed_publish_is_not_remembered() -> None:
    """Never record a value the broker may not have received."""

    @dataclass
    class FlakyPublish:
        log: list[tuple[str, str, int, bool]] = field(default_factory=list)
        fail: bool = True

        async def __call__(self, topic: str, payload: str, qos: int, retain: bool) -> None:
            if self.fail and topic.startswith("BMS_1/control/"):
                raise RuntimeError("broker gone")
            self.log.append((topic, payload, qos, retain))

    client = _settings_client_for_guard()
    pub = FlakyPublish()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(), slave_addr=1, bms_name="BMS_1", publish=pub,
    )
    with pytest.raises(RuntimeError, match="broker gone"):
        await runner._poll_once()

    pub.fail = False
    pub.log.clear()
    await runner._poll_once()
    assert any(t.startswith("BMS_1/control/") for t, _, _, _ in pub.log)


def _settings_chunk_addrs() -> tuple[int, ...]:
    return tuple(addr for addr, _ in SETTINGS_BLOCK_CHUNKS)


async def test_settings_block_modbus_error_skipped(caplog: pytest.LogCaptureFixture) -> None:
    @dataclass
    class _Client:
        async def read_holding_registers(
            self, *, address: int, count: int, device_id: int
        ) -> Any:
            if address == BASE_RT:
                return FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50))
            if address in _settings_chunk_addrs():
                return FakeResponse(error=True)
            return FakeResponse(registers=[0] * count)

    pub = PublishCapture()
    runner = BmsRunner(
        client=_Client(),  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    with caplog.at_level("WARNING"):
        await runner._poll_once()
    # State (block A) still publishes; settings topic does not.
    assert not any(
        t == "BMS_1/control/max_charge_current" for t, _, _, _ in pub.log
    )
    # First-time failure surfaces at WARNING so the user can see it.
    assert any("settings readback failed" in rec.message for rec in caplog.records)


async def test_settings_block_timeout_skipped() -> None:
    @dataclass
    class _Client:
        async def read_holding_registers(
            self, *, address: int, count: int, device_id: int
        ) -> Any:
            if address == BASE_RT:
                return FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50))
            if address in _settings_chunk_addrs():
                raise TimeoutError("settings slow")
            return FakeResponse(registers=[0] * count)

    runner = BmsRunner(
        client=_Client(),  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=PublishCapture(),
    )
    await runner._poll_once()


async def test_one_settings_chunk_failure_still_publishes_other_chunk() -> None:
    """Per-register skip-on-partial-failure when reading multiple chunks.

    The verified register table fits in a single chunk under the 125-register
    Modbus ceiling, but the runner still supports multi-chunk reads. Simulate
    a multi-chunk scenario by patching ``SETTINGS_BLOCK_CHUNKS`` for this test.
    """
    import jkbms2mqtt.bms_runner as runner_mod
    block = [0] * SETTINGS_BLOCK_WORDS
    btv_addr = 0x100A  # balance_trigger_voltage at its verified address
    raw = int(round(0.005 * 1000))  # 5 mV → matches U32_MILLI scaling
    off = btv_addr - SETTINGS_BLOCK_BASE
    block[off] = (raw >> 16) & 0xFFFF
    block[off + 1] = raw & 0xFFFF

    first_chunk_addr = 0x1000
    second_chunk_addr = 0x1020
    fake_chunks = (
        (first_chunk_addr, 0x20),  # covers balance_trigger_voltage @ 0x100A
        (second_chunk_addr, 0x24),
    )

    @dataclass
    class _Client:
        async def read_holding_registers(
            self, *, address: int, count: int, device_id: int
        ) -> Any:
            if address == BASE_RT:
                return FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50))
            if address == first_chunk_addr:
                off = first_chunk_addr - SETTINGS_BLOCK_BASE
                return FakeResponse(registers=block[off : off + count])
            if address == second_chunk_addr:
                return FakeResponse(error=True)
            return FakeResponse(registers=[0] * count)

    pub = PublishCapture()
    runner = BmsRunner(
        client=_Client(),  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    import unittest.mock
    with unittest.mock.patch.object(runner_mod, "SETTINGS_BLOCK_CHUNKS", fake_chunks):
        await runner._poll_once()
    by_topic = {t: p for t, p, _, _ in pub.log}
    assert by_topic.get("BMS_1/control/balance_trigger_voltage") == "0.005"


async def test_settings_first_log_only_emits_once(caplog: pytest.LogCaptureFixture) -> None:
    """The introductory INFO line should fire once per BMS, not every cycle."""
    block = _settings_block_with()
    client = FakeClient(
        map={
            (1, BASE_RT): FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50)),
            (1, PACKED_BIT_REGISTER): FakeResponse(registers=[0x0000]),
            **_settings_chunk_map(1, block),
        }
    )
    pub = PublishCapture()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    with caplog.at_level("INFO"):
        await runner._poll_once()
        await runner._poll_once()
    info_lines = [r for r in caplog.records if "settings readback OK" in r.message]
    assert len(info_lines) == 1


async def test_settings_failure_log_only_once_per_bms(caplog: pytest.LogCaptureFixture) -> None:
    """A persistent settings failure should emit one WARNING, not one per cycle."""
    @dataclass
    class _Client:
        async def read_holding_registers(
            self, *, address: int, count: int, device_id: int
        ) -> Any:
            if address == BASE_RT:
                return FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50))
            if address in _settings_chunk_addrs():
                return FakeResponse(error=True)
            return FakeResponse(registers=[0] * count)

    runner = BmsRunner(
        client=_Client(),  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=PublishCapture(),
    )
    with caplog.at_level("WARNING"):
        await runner._poll_once()
        await runner._poll_once()
        await runner._poll_once()
    warn_lines = [r for r in caplog.records if "settings readback failed" in r.message]
    assert len(warn_lines) == 1


async def test_packed_bit_register_read_failure_skipped() -> None:
    block = _settings_block_with(max_charge_a=50.0)

    @dataclass
    class _Client:
        async def read_holding_registers(
            self, *, address: int, count: int, device_id: int
        ) -> Any:
            if address == BASE_RT:
                return FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50))
            if address in _settings_chunk_addrs():
                off = address - SETTINGS_BLOCK_BASE
                return FakeResponse(registers=block[off : off + count])
            if address == PACKED_BIT_REGISTER:
                raise ConnectionError("packed bit lost")
            return FakeResponse(registers=[0] * count)

    pub = PublishCapture()
    runner = BmsRunner(
        client=_Client(),  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    await runner._poll_once()
    # Numeric settings still publish; packed bits skipped silently.
    assert any(
        t == "BMS_1/control/max_charge_current" for t, _, _, _ in pub.log
    )
    assert not any(
        t == "BMS_1/control/smart_sleep_switch" for t, _, _, _ in pub.log
    )


async def test_packed_bit_register_modbus_error_skipped() -> None:
    block = _settings_block_with(max_charge_a=50.0)

    @dataclass
    class _Client:
        async def read_holding_registers(
            self, *, address: int, count: int, device_id: int
        ) -> Any:
            if address == BASE_RT:
                return FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50))
            if address in _settings_chunk_addrs():
                off = address - SETTINGS_BLOCK_BASE
                return FakeResponse(registers=block[off : off + count])
            if address == PACKED_BIT_REGISTER:
                return FakeResponse(error=True)
            return FakeResponse(registers=[0] * count)

    pub = PublishCapture()
    runner = BmsRunner(
        client=_Client(),  # type: ignore[arg-type]
        settings=_settings(),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    await runner._poll_once()
    assert not any(
        t == "BMS_1/control/smart_sleep_switch" for t, _, _, _ in pub.log
    )


async def test_poll_loop_keeps_running_on_block_a_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ConnectionError during a poll must not exit the loop."""
    client = FakeClient(map={}, miss=ConnectionError("dropped"))
    pub = PublishCapture()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(poll_interval_s=1.0),
        slave_addr=1,
        bms_name="BMS_1",
        publish=pub,
    )
    real_sleep = asyncio.sleep

    async def fast_sleep(d: float) -> None:
        if d >= 0.5:
            await real_sleep(0)
        else:
            await real_sleep(d)

    monkeypatch.setattr("jkbms2mqtt.bms_runner.asyncio.sleep", fast_sleep)

    task = asyncio.create_task(runner.poll_loop())
    await real_sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# -- Catalog and availability from freshness (decision B2) ------------------------------


@dataclass
class Mono:
    now: float = 100.0

    def __call__(self) -> float:
        return self.now


def _good_client(addr: int = 1) -> FakeClient:
    return FakeClient(
        map={
            (addr, BASE_RT): FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=60)),
            (addr, BASE_INFO): FakeResponse(registers=_info_block()),
        }
    )


def _catalog_runner(
    client: FakeClient, mono: Mono, **settings: Any
) -> tuple[BmsRunner, Catalog, PublishCapture]:
    s = _settings(**settings)
    catalog = Catalog.for_settings(s, monotonic=mono, utc=lambda: datetime(2026, 12, 1, tzinfo=UTC))
    pub = PublishCapture()
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=s, slave_addr=1, bms_name="BMS_1", publish=pub, catalog=catalog, monotonic=mono,
    )
    return runner, catalog, pub


def _availability(pub: PublishCapture) -> list[str]:
    return [p for t, p, _, _ in pub.log if t == "BMS_1/availability"]


async def test_active_availability_follows_freshness() -> None:
    """B2 / DATA-01: offline until a good read, online while current, offline when stale
    (which also makes the pack's controls unavailable: they list this topic)."""
    mono = Mono()
    runner, catalog, pub = _catalog_runner(_good_client(), mono, stale_after_s=15.0)
    await runner.announce_discovery()
    assert _availability(pub) == ["offline"]
    await runner._poll_once()
    assert _availability(pub) == ["offline", "online"]
    (pack,) = catalog.packs()
    assert catalog.freshness(pack.pack_id, mono.now) is Freshness.CURRENT
    mono.now += 15.0
    await runner.check_freshness()
    assert _availability(pub)[-1] == "online"
    mono.now += 0.1
    await runner.check_freshness()
    await runner.check_freshness()
    assert _availability(pub) == ["offline", "online", "offline"]
    await runner._poll_once()
    assert _availability(pub)[-1] == "online"


async def test_failed_reads_keep_a_pack_offline() -> None:
    mono = Mono()
    runner, catalog, pub = _catalog_runner(FakeClient(miss=TimeoutError("no answer")), mono)
    await runner.announce_discovery()
    await runner._poll_once()
    await runner.check_freshness()
    assert _availability(pub) == ["offline"]
    assert catalog.packs() == ()  # a pack is created by its first good block-A read


async def test_resend_all_repeats_the_current_availability() -> None:
    mono = Mono()
    runner, _, pub = _catalog_runner(_good_client(), mono)
    await runner.announce_discovery()
    await runner._poll_once()
    pub.log.clear()
    await runner.resend_all()
    assert _availability(pub) == ["online"]


async def test_active_stale_limit_covers_a_long_poll_interval() -> None:
    """A 60 s poll would never be current against a 15 s limit: active uses >= 3 cycles."""
    mono = Mono()
    runner, catalog, pub = _catalog_runner(_good_client(), mono, poll_interval_s=60.0)
    await runner._poll_once()
    mono.now += 59.0
    await runner.check_freshness()
    assert _availability(pub) == ["online"]
    (pack,) = catalog.packs()
    assert catalog.stale_after_s(pack.pack_id) == 180.0


async def test_reads_feed_the_catalog() -> None:
    """Serial (identity evidence), samples with source 'active', measured cycle."""
    mono = Mono()
    runner, catalog, _ = _catalog_runner(_good_client(), mono)
    samples: list[PackSample] = []
    catalog.add_sample_sink(samples.append)
    for _ in range(7):
        await runner._poll_once()
        mono.now += 6.0
    (pack,) = catalog.packs()
    assert (pack.bus_address, pack.bms_name, pack.serial) == (1, "BMS_1", "JK202401012345")
    assert len(samples) == 7 and {s.source for s in samples} == {"active"}
    assert catalog.cycle_s(pack.pack_id) == 6.0


async def test_runner_without_catalog_uses_a_private_one() -> None:
    pub = PublishCapture()
    runner = BmsRunner(
        client=_good_client(),  # type: ignore[arg-type]
        settings=_settings(), slave_addr=1, bms_name="BMS_1", publish=pub,
    )
    await runner._poll_once()
    assert ("BMS_1/availability", "online", 1, True) in pub.log


async def test_settings_reads_reach_the_settings_hook() -> None:
    """The bank's balance switch is the setting (contract C3), read by active polling too."""
    block = _settings_block_with()
    off = 0x103C - SETTINGS_BLOCK_BASE  # balance_switch, BOOL32
    block[off + 1] = 1
    client = FakeClient(map={
        (1, BASE_RT): FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50)),
        **_settings_chunk_map(1, block),
    })
    seen: list[tuple[int, dict[str, float | bool]]] = []
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(), slave_addr=1, bms_name="BMS_1", publish=PublishCapture(),
        on_settings=lambda address, values: seen.append(
            (address, {r.name: v for r, v in values.items()})),
    )
    await runner._poll_once()
    ((address, values),) = seen
    assert address == 1
    assert values["balance_switch"] is True


async def test_no_settings_read_no_settings_hook() -> None:
    client = FakeClient(map={
        (1, BASE_RT): FakeResponse(registers=_block_a_for_pack_at(voltage_v=53.0, soc=50)),
    })
    seen: list[int] = []
    runner = BmsRunner(
        client=client,  # type: ignore[arg-type]
        settings=_settings(), slave_addr=1, bms_name="BMS_1", publish=PublishCapture(),
        on_settings=lambda address, _values: seen.append(address),
    )
    await runner._poll_once()
    assert seen == []
