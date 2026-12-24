#!/usr/bin/env python3
"""Write the committed Battery Bank dashboard sample (``out/battery_bank_compact.yaml``).

The generator itself is ``jkbms2mqtt.dashboard_bbc``; the add-on runs it from the
pack catalog when ``install_dashboard`` is on. This CLI renders the same dashboard
for a fixed set of bus addresses (packs ``p001…`` in address order), so CI can
check that the committed sample is in sync with the generator.

    python ha-dashboards/generate.py --bms-ids 1,2,3,4,5,6 --cells 16
    python ha-dashboards/generate.py --bms-ids 0,2,3 --cells 0=16,2=8,3=24
    python ha-dashboards/generate.py --bms-ids 0,2,3,4,5,6 --cells 16 --protocol bluetooth

With ``--protocol bluetooth`` the default output is ``out/battery_bank_compact.bluetooth.yaml``
(the dashboard the add-on writes when it runs on bluetooth).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from jkbms2mqtt import dashboard_bbc

HERE = Path(__file__).parent
# Highest bus address (jkbms2mqtt.config.MAX_BUS_ADDRESS; not imported: no pydantic here).
MAX_BUS_ADDRESS = 15


def parse_ids(raw: str) -> list[int]:
    ids = [int(p.strip()) for p in raw.split(",") if p.strip()]
    for i in ids:
        if not 0 <= i <= MAX_BUS_ADDRESS:
            raise SystemExit(f"bms id {i} out of range (0..{MAX_BUS_ADDRESS})")
    return ids


def parse_cells(raw: str, ids: list[int]) -> dict[int, int]:
    """``--cells 16`` (all) or ``--cells 1=16,3=8`` (per address, default 16)."""
    if "=" not in raw:
        return {n: int(raw) for n in ids}
    out = {n: 16 for n in ids}
    for part in raw.split(","):
        k, v = part.split("=")
        out[int(k.strip())] = int(v.strip())
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bms-ids", default="1,2,3,4,5,6",
                    help="comma-separated bus addresses (0..15), e.g. 0,2,3")
    ap.add_argument("--cells", default="16",
                    help="cells per pack: '16' or per address '1=16,3=8,7=24'")
    ap.add_argument("--protocol", default=dashboard_bbc.DEFAULT_PROTOCOL,
                    choices=dashboard_bbc.PROTOCOLS, help="the bridge protocol")
    ap.add_argument("--out", default=None,
                    help="Battery Bank dashboard (packs p001… in address order)")
    args = ap.parse_args()

    ids = parse_ids(args.bms_ids)
    default = HERE / "out" / dashboard_bbc.FILE_NAME
    if args.protocol == dashboard_bbc.BLUETOOTH:
        default = default.with_suffix(".bluetooth.yaml")
    out = Path(args.out) if args.out else default
    dashboard_bbc.write_bbc(out, dashboard_bbc.packs_from_ids(ids, parse_cells(args.cells, ids)),
                            protocol=args.protocol)
    print(f"wrote {out} ({len(ids)} packs)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
