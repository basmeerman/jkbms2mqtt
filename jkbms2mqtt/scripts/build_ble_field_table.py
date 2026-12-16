#!/usr/bin/env python3
"""Write the ESP web page's field table and the BLE field matrix from the catalog.

    PYTHONPATH=src python scripts/build_ble_field_table.py

Outputs ``esphome/web/field_table.js`` and ``esphome/BLE_FIELD_MATRIX.md``
(relative to the add-on folder). ``tests/unit/test_ble_field_docs.py`` fails
when the committed files differ from the catalog.
"""

from __future__ import annotations

from pathlib import Path

from jkbms2mqtt.ble_field_docs import render_field_table_js, render_matrix_md

ADDON = Path(__file__).resolve().parents[1]
FIELD_TABLE = ADDON / "esphome" / "web" / "field_table.js"
MATRIX = ADDON / "esphome" / "BLE_FIELD_MATRIX.md"


def main() -> None:
    FIELD_TABLE.parent.mkdir(parents=True, exist_ok=True)
    FIELD_TABLE.write_text(render_field_table_js(), encoding="utf-8")
    MATRIX.write_text(render_matrix_md(), encoding="utf-8")
    print(f"wrote {FIELD_TABLE.relative_to(ADDON)} and {MATRIX.relative_to(ADDON)}")


if __name__ == "__main__":
    main()
