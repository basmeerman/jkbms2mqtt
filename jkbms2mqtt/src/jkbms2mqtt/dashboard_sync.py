"""Keep the Battery Bank dashboard in step with the pack catalog (contract C6).

Pure parts, tested without I/O:

- ``dashboard_packs`` maps the catalog onto the generator's ``DashboardPack``s (archived
  packs included: the generator leaves them out of the views, in ``sort_key`` order);
- ``Debouncer`` turns a burst of catalog ``STRUCTURE`` events (a bus scan confirming six
  packs, a replacement closing one binding and opening another) into one regeneration;
- ``DashboardSync`` regenerates only when the packs the generator sees changed.

``app.py`` drives them from a once-a-second loop; ``dashboard_bbc.install_bbc`` writes the
file atomically and skips an unchanged one.

Protocol switch (owner decision 2026-12-17, item 4): ``DashboardSync.protocol`` is the
bridge's ``connection.protocol``. Changing it restarts the add-on, whose first ``sync``
renders the dashboard for the new protocol; the text differs, so the file is rewritten
(previous one kept as ``.prev``): bluetooth-only cards and rows appear or disappear in one
step, never as fake zeros. Retained BLE-only states stay on the broker; no dashboard of
another protocol refers to them.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from jkbms2mqtt.catalog import Catalog, CatalogEvent, nominal_of
from jkbms2mqtt.dashboard_bbc import DEFAULT_PROTOCOL, DashboardNominal, DashboardPack, install_bbc

# Quiet time after the last structure change before the dashboard is rewritten.
REGEN_DEBOUNCE_S = 5.0
# Upper bound on the wait while changes keep arriving.
REGEN_MAX_DELAY_S = 60.0


def dashboard_packs(catalog: Catalog) -> list[DashboardPack]:
    """Every catalog pack as the generator needs it, in catalog order."""
    out: list[DashboardPack] = []
    for pack in catalog.packs():
        record = catalog.record(pack.pack_id)
        nominal = nominal_of(record)
        out.append(DashboardPack(
            pack_id=pack.pack_id,
            name=pack.name,
            bus_address=pack.bus_address,
            bms_name=pack.bms_name,
            role=pack.role,
            archived=pack.archived,
            expected=pack.expected,
            sort_key=pack.sort_key,
            cell_count=record.cell_count,
            # The backend's effective limits, as in the catalog manifest; whole
            # seconds (rounded up) so a jittering T rarely changes the file.
            stale_after_s=math.ceil(catalog.stale_after_s(pack.pack_id)),
            not_seen_after_s=math.ceil(catalog.not_seen_after_s(pack.pack_id)),
            nominal=None if nominal is None else DashboardNominal(
                capacity_ah=nominal.capacity_ah,
                voltage_v=nominal.voltage_v,
                energy_kwh=nominal.energy_kwh,
                source=nominal.source,
            ),
        ))
    return out


@dataclass
class Debouncer:
    """Trailing-edge debounce with a maximum delay; ``clock`` is injectable."""

    clock: Callable[[], float]
    quiet_s: float = REGEN_DEBOUNCE_S
    max_delay_s: float = REGEN_MAX_DELAY_S
    _first: float | None = field(default=None, init=False)
    _last: float | None = field(default=None, init=False)

    def poke(self) -> None:
        now = self.clock()
        if self._first is None:
            self._first = now
        self._last = now

    def due(self) -> bool:
        """True once per burst: ``quiet_s`` after its last poke, or ``max_delay_s`` after its first."""
        if self._first is None or self._last is None:
            return False
        now = self.clock()
        if now - self._last < self.quiet_s and now - self._first < self.max_delay_s:
            return False
        self._first = self._last = None
        return True


def _install(config_dir: Path, packs: Sequence[DashboardPack], *, stale_after_s: int,
             protocol: str = DEFAULT_PROTOCOL) -> Path:
    return install_bbc(config_dir, packs, stale_after_s=stale_after_s, protocol=protocol)


@dataclass
class DashboardSync:
    """Regenerates the dashboard after catalog structure changes, debounced."""

    catalog: Catalog
    config_dir: Path
    debouncer: Debouncer
    stale_after_s: int = 15
    # The bridge's protocol: the dashboard shows what it reads (dashboard_bbc).
    protocol: str = DEFAULT_PROTOCOL
    install: Callable[..., object] = _install
    _written: list[DashboardPack] | None = field(default=None, init=False)

    def attach(self) -> Callable[[], None]:
        return self.catalog.subscribe(self.on_event)

    def on_event(self, event: CatalogEvent) -> None:
        if event is CatalogEvent.STRUCTURE:
            self.debouncer.poke()

    def sync(self) -> bool:
        """Write now if the generator's input changed; True when it did."""
        packs = dashboard_packs(self.catalog)
        if packs == self._written:
            return False
        self.install(self.config_dir, packs, stale_after_s=self.stale_after_s,
                     protocol=self.protocol)
        self._written = packs
        return True

    def step(self) -> bool:
        """Called periodically: regenerate when a debounced burst has settled."""
        return self.sync() if self.debouncer.due() else False
