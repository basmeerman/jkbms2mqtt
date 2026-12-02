"""One-time migration of the add-on options from flat (2.5.x) to grouped (2.6.0).

After the upgrade the Supervisor still stores the user's flat options
(``gateway_host``, ``mqtt_host``, …), but it writes ``/data/options.json``
from options *validated against the new schema*, which drops unknown keys —
so that file holds only the new groups, filled with defaults. (Supervisor
``apps/options.py``, ``AppOptions.__call__``: unknown keys are logged and
skipped; ``apps/app.py``, ``write_options``.)

The user's values are still readable through ``GET /addons/self/info``, whose
``options`` are the defaults merged with everything stored, unknown keys
included (Supervisor ``api/apps.py``, ``info_data``). This module reads them
there, moves them into their groups, saves the result with ``POST
/addons/self/options`` (as bashio's ``bashio::app.options`` does, bashio
``lib/apps.sh`` at 77665f10), and hands the migrated options to this first
start. The add-on already has ``hassio_api: true``.

Supervisor at 3c77d367 for every reference above.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.request
from collections.abc import Callable
from typing import Any

from jkbms2mqtt.config import LEGACY_KEYS, LEGACY_TOPOLOGY, OPTION_GROUPS, RETIRED_OPTIONS

logger = logging.getLogger(__name__)

SUPERVISOR_OPTIONS_URL = "http://supervisor/addons/self/options"
SUPERVISOR_INFO_URL = "http://supervisor/addons/self/info"

# The Supervisor can be busy right after boot; try for about 15 s.
FETCH_ATTEMPTS = 5
FETCH_DELAY_S = 3.0


class OptionsUnavailable(Exception):
    """The stored options could not be read, so a migration cannot be ruled out.

    ``/data/options.json`` may then hold only defaults where the user's 2.5.x
    values belong; the caller decides whether it is safe to start.
    """


def migrated_options(raw: dict[str, Any]) -> dict[str, Any] | None:
    """The grouped options to save, or None when there is nothing to migrate.

    Starts from the groups as they are (Home Assistant's defaults on the first
    start), overlays every flat key that is still present, and drops the flat
    keys. Values keep their stored form; only the renamed ``topology`` value
    is translated. ``RETIRED_OPTIONS`` (flat or grouped) are not carried over.
    """
    legacy = {k: v for k, v in raw.items() if k in LEGACY_KEYS}
    if not legacy:
        return None
    out: dict[str, Any] = {}
    for group, options in OPTION_GROUPS.items():
        current = raw.get(group)
        values: dict[str, Any] = (
            {k: v for k, v in current.items() if k not in RETIRED_OPTIONS}
            if isinstance(current, dict) else {}
        )
        for option, field in options.items():
            if field in legacy:
                values[option] = legacy[field]
        out[group] = values
    bus = out["bus"]
    if bus.get("topology") in LEGACY_TOPOLOGY:
        bus["topology"] = LEGACY_TOPOLOGY[bus["topology"]]
    return out


Opener = Callable[[urllib.request.Request], Any]


def _open(opener: Opener | None) -> Opener:
    return opener or (lambda r: urllib.request.urlopen(r, timeout=10))


def fetch_options(token: str, opener: Opener | None = None) -> dict[str, Any] | None:
    """The add-on's stored options, unknown keys included; None on failure."""
    request = urllib.request.Request(
        SUPERVISOR_INFO_URL, headers={"Authorization": f"Bearer {token}"}
    )
    try:
        with _open(opener)(request) as response:
            body = json.loads(response.read())
    except Exception as exc:
        logger.warning("options migration: could not read the stored options: %s", exc)
        return None
    data = body.get("data") if isinstance(body, dict) else None
    options = data.get("options") if isinstance(data, dict) else None
    return options if isinstance(options, dict) else None


def save_options(options: dict[str, Any], token: str, opener: Opener | None = None) -> bool:
    """Store ``options`` as the add-on's configuration. Never raises."""
    request = urllib.request.Request(
        SUPERVISOR_OPTIONS_URL,
        data=json.dumps({"options": options}).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _open(opener)(request) as response:
            ok = 200 <= int(response.status) < 300
    except Exception as exc:
        logger.warning("options migration: could not save the grouped options: %s", exc)
        return False
    if not ok:
        logger.warning("options migration: Supervisor answered HTTP %s", response.status)
    return ok


def migrate(
    token: str | None,
    opener: Opener | None = None,
    sleeper: Callable[[float], None] = time.sleep,
) -> dict[str, Any] | None:
    """Migrate flat options if any are stored.

    Returns the grouped options this start must use — the user's own values —
    or None when there is nothing to migrate (or no Supervisor to ask), in
    which case ``/data/options.json`` is current. Raises ``OptionsUnavailable``
    when the Supervisor cannot be read after ``FETCH_ATTEMPTS`` tries.
    """
    if not token:
        return None
    stored = None
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        stored = fetch_options(token, opener)
        if stored is not None:
            break
        if attempt < FETCH_ATTEMPTS:
            sleeper(FETCH_DELAY_S)
    if stored is None:
        raise OptionsUnavailable("the Supervisor did not return the add-on's options")
    options = migrated_options(stored)
    if options is None:
        return None
    moved = sorted(k for k in stored if k in LEGACY_KEYS)
    if save_options(options, token, opener):
        logger.info("options migration: moved %s into option groups", ", ".join(moved))
    else:
        logger.warning(
            "options migration: using the migrated options for this start only; "
            "open the add-on Configuration tab and save once to keep them"
        )
    return options
