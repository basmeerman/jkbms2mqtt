#!/usr/bin/env python3
"""Carry a pack's Home Assistant history over to its new bus address.

jkbms2mqtt names a pack after its bus address (``BMS_<address>``). When a pack
moves — the original slave 1 becoming a JK master at address 0 — the bridge
publishes it as a new device, ``BMS_0``, with new entities. This script keeps
the history: it renames every entity of the old device to the id the new one
will claim (``sensor.bms_1_total_voltage`` -> ``sensor.bms_0_total_voltage``).
Home Assistant moves recorded history and statistics along with a rename.

Then, with ``clean_orphaned_discovery`` on, the add-on removes the old
device's discovery, Home Assistant drops those (renamed) entities, and the new
device's entities take the freed ids — continuing the same history.

Order matters:

1. Stop the add-on.
2. Dry run, then ``--apply`` this script.
3. Configure the add-on: ``topology: passive_listening``,
   ``bms_ids: "0,2,3,4,5,6"``, ``clean_orphaned_discovery: true``. Start it.
4. Check the history of one entity, e.g. ``sensor.bms_0_total_voltage``.
5. Only now give the ``BMS_0`` device its area. A new entity in a device that
   already has an area gets the area in its id (issue #29).

Usage (from a checkout; imports only the entity table):

    pip install websockets
    export PYTHONPATH="$PWD/jkbms2mqtt/src"
    export HA_URL="http://homeassistant.local:8123"
    export HA_TOKEN="<long-lived access token>"   # Profile -> Security
    python jkbms2mqtt/scripts/migrate_bms_address.py --from 1 --to 0          # dry run
    python jkbms2mqtt/scripts/migrate_bms_address.py --from 1 --to 0 --apply  # renames

The script also lists dashboard cards that reference the old ids; it does not
edit them. Automations and scripts are not searched: use Settings ->
Automations & scenes and search for ``bms_1_``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rename_entities import _connect, ha_slugify, target_object_ids

_UNIQUE_ID = re.compile(r"^(?P<bms>.+)_device_(?P<object_id>.+)$")


def plan_moves(
    entries: list[dict], *, old_bms: str, new_bms: str
) -> tuple[list[tuple[str, str]], list[str]]:
    """``(renames, conflicts)`` for moving ``old_bms``'s entities to ``new_bms``'s ids.

    Entities are matched by unique id (``<old_bms>_device_<object_id>``), never
    by their current id, which may carry an area prefix. A target id that is
    already taken — the new device was registered before this ran — is a
    conflict: renaming onto it is impossible, and those entities would start
    without history.
    """
    targets = target_object_ids()
    taken = {e["entity_id"] for e in entries}
    renames: list[tuple[str, str]] = []
    conflicts: list[str] = []
    for entry in entries:
        match = _UNIQUE_ID.match(entry.get("unique_id") or "")
        if not match or match["bms"] != old_bms or match["object_id"] not in targets:
            continue
        domain = entry["entity_id"].split(".", 1)[0]
        _, slug = targets[match["object_id"]]
        new_id = f"{domain}.{ha_slugify(new_bms)}_{slug}"
        if new_id in taken:
            conflicts.append(new_id)
            continue
        renames.append((entry["entity_id"], new_id))
    return renames, conflicts


def find_references(config: object, old_bms: str) -> list[str]:
    """Entity ids of ``old_bms`` that a dashboard configuration mentions."""
    prefix = re.escape(ha_slugify(old_bms))
    pattern = re.compile(rf"\b(?:sensor|binary_sensor|number|switch)\.{prefix}_[a-z0-9_]+")
    return sorted(set(pattern.findall(json.dumps(config))))


async def run(  # pragma: no cover - operator tooling
    old: int, new: int, apply: bool, prefix: str
) -> int:
    url = os.environ["HA_URL"].rstrip("/").replace("http", "ws", 1) + "/api/websocket"
    old_bms, new_bms = f"{prefix}_{old}", f"{prefix}_{new}"

    async with _connect(url) as ws:
        await ws.recv()
        await ws.send(json.dumps({"type": "auth", "access_token": os.environ["HA_TOKEN"]}))
        auth = json.loads(await ws.recv())
        if auth.get("type") != "auth_ok":
            sys.exit(f"authentication failed: {auth}")
        next_id = 1

        async def call(payload: dict) -> dict:
            nonlocal next_id
            payload["id"] = next_id
            next_id += 1
            await ws.send(json.dumps(payload))
            while True:
                reply = json.loads(await ws.recv())
                if reply.get("id") == payload["id"] and reply.get("type") == "result":
                    return reply

        registry = await call({"type": "config/entity_registry/list"})
        renames, conflicts = plan_moves(registry["result"], old_bms=old_bms, new_bms=new_bms)

        dashboards = await call({"type": "lovelace/dashboards/list"})
        for url_path in [None, *(d["url_path"] for d in dashboards.get("result") or [])]:
            reply = await call({"type": "lovelace/config", "url_path": url_path})
            refs = find_references(reply.get("result"), old_bms) if reply.get("success") else []
            if refs:
                print(f"dashboard {url_path or '(default)'} still uses {len(refs)} {old_bms} ids, "
                      f"e.g. {refs[0]} — update them to {new_bms}")

        if conflicts:
            print(f"{len(conflicts)} target ids already exist, e.g. {conflicts[0]}.")
            print(f"{new_bms} was registered before this migration. Stop the add-on, delete the "
                  f"{new_bms} device in Home Assistant, restart Home Assistant, and run again.")
            return 1
        if not renames:
            print(f"Nothing to move: no entity of {old_bms} found.")
            return 0
        print(f"{len(renames)} entities of {old_bms} to move to {new_bms}'s ids")
        if not apply:
            for old_id, new_id in renames:
                print(f"  {old_id} -> {new_id}")
            print("\nRe-run with --apply to perform these renames.")
            return 0
        failed = 0
        for old_id, new_id in renames:
            reply = await call({"type": "config/entity_registry/update",
                                "entity_id": old_id, "new_entity_id": new_id})
            ok = reply.get("success")
            failed += 0 if ok else 1
            detail = "" if ok else f": {reply.get('error')}"
            print(f"  {'OK  ' if ok else 'FAIL'} {old_id} -> {new_id}{detail}")
        print(f"\n{len(renames) - failed} renamed, {failed} failed. Next: steps 3-5 of the docstring.")
        return 1 if failed else 0


def main() -> int:  # pragma: no cover - operator tooling
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--from", dest="old", type=int, required=True, help="old bus address, e.g. 1")
    parser.add_argument("--to", dest="new", type=int, required=True, help="new bus address, e.g. 0")
    parser.add_argument("--prefix", default="BMS", help="bms_name_prefix (default BMS)")
    parser.add_argument("--apply", action="store_true", help="perform the renames")
    args = parser.parse_args()
    for var in ("HA_URL", "HA_TOKEN"):
        if var not in os.environ:
            sys.exit(f"{var} is not set; see the docstring for usage")
    return asyncio.run(run(args.old, args.new, args.apply, args.prefix))


if __name__ == "__main__":  # pragma: no cover - operator tooling
    raise SystemExit(main())
