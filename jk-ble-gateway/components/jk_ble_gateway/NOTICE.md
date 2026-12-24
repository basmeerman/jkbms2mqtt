# Attribution

Parts of this component are adapted from **syssi/esphome-jk-bms**
(https://github.com/syssi/esphome-jk-bms), Copyright Sebastian Muszynski and contributors,
licensed under the Apache License 2.0 (http://www.apache.org/licenses/LICENSE-2.0),
pinned at commit `aeb83c249c54bd10434fc01a78d9753d385c9d04`:

- `gateway_core.h`: frame reassembly (`FrameAssembler`, from `JkBmsBle::assemble()` and
  `decode_frame_buffer_()`, `components/jk_bms_ble/jk_bms_ble.cpp:964-1012`), the sum8 checksum
  (`crc()`, cpp:448-456), command frame layout (`build_frame()`, cpp:911-919) and acknowledgement
  detection (`find_acknowledgement()`, cpp:896-905). Changes: fixed-size buffer instead of
  `std::vector`, continued scanning after a complete frame, buffer wiping, no ESPHome types.
- `jk_ble_gateway.cpp`: GATT handling for service 0xFFE0 / characteristic 0xFFE1 and the notify-handle
  quirk of the new BLE module (cpp:614-717), command pacing values (`command_queue.h:35-39`).
- `web/field_table.sample.js` and `gateway.js`: byte offsets and the 24S/32S variant rule.

All protocol constants are cited with file and line at the pinned commit next to their use.
