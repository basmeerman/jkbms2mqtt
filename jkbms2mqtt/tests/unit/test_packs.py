"""Tests for packs.py — remembered pack set and the active-mode bus scan."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pytest
from pymodbus.exceptions import ModbusIOException

from jkbms2mqtt.packs import SCAN_ADDRESSES, load_known_packs, save_known_packs, scan_bus
from jkbms2mqtt.protocol.jk_modbus import BASE_RT


class TestKnownPacks:
    def test_round_trip(self, tmp_path: Path) -> None:
        path = tmp_path / "known_packs.json"
        save_known_packs([6, 0, 2, 2], path)
        assert load_known_packs(path) == [0, 2, 6]
        assert not path.with_suffix(".tmp").exists()

    def test_missing_file_is_empty(self, tmp_path: Path) -> None:
        assert load_known_packs(tmp_path / "nope.json") == []

    @pytest.mark.parametrize(
        "content",
        ["not json", json.dumps([1, 2]), json.dumps({"bms_ids": "1"}),
         json.dumps({"bms_ids": [1, 99]}), json.dumps({"bms_ids": [1, "2"]})],
    )
    def test_malformed_record_is_ignored(
        self, tmp_path: Path, content: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        path = tmp_path / "known_packs.json"
        path.write_text(content)
        assert load_known_packs(path) == []
        assert "known packs" in caplog.text

    def test_write_failure_is_logged(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        save_known_packs([1], tmp_path / "missing-dir" / "known_packs.json")
        assert "cannot write" in caplog.text


@dataclass
class _Response:
    error: bool = False

    def isError(self) -> bool:
        return self.error


class FakeClient:
    def __init__(self) -> None:
        self.asked: list[tuple[int, int, int]] = []

    async def read_holding_registers(self, *, address: int, count: int, device_id: int) -> _Response:
        self.asked.append((address, count, device_id))
        if device_id in (2, 4):
            return _Response()
        if device_id == 3:
            return _Response(error=True)
        if device_id == 5:
            raise ModbusIOException("No response received after 0 retries")
        if device_id == 6:
            raise ConnectionError("closed")
        raise TimeoutError


class TestScan:
    async def test_finds_answering_addresses_and_survives_every_failure(self) -> None:
        client = FakeClient()
        assert await scan_bus(client, (2, 3, 4, 5, 6, 7)) == [2, 4]  # type: ignore[arg-type]
        assert client.asked[0] == (BASE_RT, 1, 2)

    def test_scan_never_includes_the_broadcast_address(self) -> None:
        assert 0 not in SCAN_ADDRESSES
        assert tuple(range(1, 16)) == SCAN_ADDRESSES
