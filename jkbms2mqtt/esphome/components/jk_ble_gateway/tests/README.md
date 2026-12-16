# jk_ble_gateway host tests

No ESP32 or BMS needed. Run from the repository root:

```sh
jkbms2mqtt/esphome/components/jk_ble_gateway/tests/run_tests.sh
```

or step by step:

```sh
# C++ (clang or g++, C++17): frame reassembly, checksum, password zeroing,
# HMAC verify / expiry / counter / deny list, reconnect backoff
c++ -std=c++17 -Wall -Wextra -Werror -fsanitize=address,undefined \
  jkbms2mqtt/esphome/components/jk_ble_gateway/tests/test_core.cpp -o /tmp/jkgw_test_core
/tmp/jkgw_test_core

# JavaScript (Node >= 18): field-table format, browser decoder, 24S/32S selection,
# in-place table update without rebuilds or rewrites of unchanged cells
node jkbms2mqtt/esphome/components/jk_ble_gateway/tests/test_page.cjs
```

What is covered:

| File | Tests |
|---|---|
| `test_core.cpp` | `gateway_core.h` (the component's logic without ESPHome): sum8 and 20-byte read requests, acknowledgement detection, reassembly of split / joined / 320-byte / corrupt frames, password zeroing on the real JK02_32S device-info example from syssi (cpp:2083-2095), change detection ignoring counter/uptime, reference SHA-256/HMAC against FIPS 180 and RFC 4231 vectors, signed-command acceptance and every rejection reason, backoff bounds |
| `test_page.cjs` | `web/gateway.js` with `web/field_table.sample.js` in a fake DOM |
| `sha256_ref.h` | Host-only HMAC-SHA256 used by the tests; the firmware uses mbedtls (`hmac_mbedtls.cpp`) |

The ESPHome glue (`jk_ble_gateway.cpp`: BLE, MQTT, HTTP) is only compile-tested; see
`GATEWAY_SETUP.md` for the hardware checks.
