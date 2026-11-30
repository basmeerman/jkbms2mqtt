"""Which packs the bridge serves: remembered set and active bus scan.

With ``bms_ids: auto`` the packs are found rather than configured. The set is
remembered in ``/data`` so that a restart (a) generates the dashboard for every
pack straight away, before any traffic, and (b) does not lose a pack that
happens to be silent at that moment.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from pymodbus.exceptions import ModbusException

from jkbms2mqtt.config import MAX_BUS_ADDRESS
from jkbms2mqtt.protocol.jk_modbus import BASE_RT

if TYPE_CHECKING:
    from jkbms2mqtt.transport import ModbusClient

logger = logging.getLogger(__name__)

KNOWN_PACKS_PATH = Path("/data/known_packs.json")

# Active polling never addresses 0 (Modbus broadcast).
SCAN_ADDRESSES = tuple(range(1, MAX_BUS_ADDRESS + 1))


def load_known_packs(path: Path = KNOWN_PACKS_PATH) -> list[int]:
    """The remembered packs, or ``[]`` when there is no usable record."""
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        logger.warning("known packs: cannot read %s: %s", path, exc)
        return []
    ids = data.get("bms_ids") if isinstance(data, dict) else None
    if not isinstance(ids, list) or not all(
        isinstance(i, int) and 0 <= i <= MAX_BUS_ADDRESS for i in ids
    ):
        logger.warning("known packs: ignoring malformed %s", path)
        return []
    return sorted(set(ids))


def save_known_packs(ids: list[int], path: Path = KNOWN_PACKS_PATH) -> None:
    """Remember ``ids``; a write failure is logged, never raised."""
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps({"bms_ids": sorted(set(ids))}))
        tmp.replace(path)
    except OSError as exc:
        logger.warning("known packs: cannot write %s: %s", path, exc)


async def scan_bus(client: ModbusClient, addresses: tuple[int, ...] = SCAN_ADDRESSES) -> list[int]:
    """Addresses that answer a one-register read of the real-time block.

    For ``bms_ids: auto`` in active polling. Runs once at startup on a client
    with a short timeout and no retries; a pack that misses it is picked up at
    the next start (or list it in ``bms_ids``).
    """
    found: list[int] = []
    # pymodbus logs every unanswered request as an error, and after a few in a
    # row reconnects; for a scan of mostly absent addresses that is expected.
    pymodbus_log = logging.getLogger("pymodbus")
    level = pymodbus_log.level
    pymodbus_log.setLevel(logging.CRITICAL)
    try:
        await _scan(client, addresses, found)
    finally:
        pymodbus_log.setLevel(level)
    logger.info("scan: packs found at %s", found or "no address")
    return found


async def _scan(client: ModbusClient, addresses: tuple[int, ...], found: list[int]) -> None:
    for address in addresses:
        try:
            response = await client.read_holding_registers(
                address=BASE_RT, count=1, device_id=address
            )
        except (TimeoutError, ConnectionError, ModbusException) as exc:
            # pymodbus reports "no response" as ModbusIOException, and after
            # a few in a row closes the connection; its next request reconnects.
            logger.debug("scan: address %d: %s", address, exc)
            continue
        if response.isError():
            logger.debug("scan: address %d answered with an error: %s", address, response)
            continue
        found.append(address)
