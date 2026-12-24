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

# C++: runtime settings (config_core.h)
c++ -std=c++17 -Wall -Wextra -Werror -fsanitize=address,undefined \
  jkbms2mqtt/esphome/components/jk_ble_gateway/tests/test_config.cpp -o /tmp/jkgw_test_config
/tmp/jkgw_test_config

# C++: the shared contract test vectors
c++ -std=c++17 -Wall -Wextra -Werror -fsanitize=address,undefined \
  jkbms2mqtt/esphome/components/jk_ble_gateway/tests/test_contract_vectors.cpp -o /tmp/jkgw_test_vectors
/tmp/jkgw_test_vectors

# JavaScript (Node >= 18): field-table format, browser decoder, 24S/32S selection,
# in-place table update without rebuilds or rewrites of unchanged cells
node jkbms2mqtt/esphome/components/jk_ble_gateway/tests/test_page.cjs
# Setup/admin page helpers
node jkbms2mqtt/esphome/components/jk_ble_gateway/tests/test_admin.cjs
```

What is covered:

| File | Tests |
|---|---|
| `test_core.cpp` | `gateway_core.h` (the component's logic without ESPHome): sum8 and 20-byte read requests, acknowledgement detection, reassembly of split / joined / 320-byte / corrupt frames, password zeroing on the real JK02_32S device-info example from syssi (cpp:2083-2095), change detection ignoring counter/uptime, reference SHA-256/HMAC against FIPS 180 and RFC 4231 vectors, signed-command acceptance and every rejection reason, backoff bounds, frame age |
| `test_config.cpp` | `config_core.h`: NVS record encode/decode round trip, CRC-32 (every single-bit flip detected), version/magic/truncation/validation refusals, field rules (gateway id, host, port, links, MACs), key parsing and fingerprint, PBKDF2-HMAC-SHA256 against RFC 7914 §11 vectors, admin password set/verify, settings form parsing (URL decoding, keep/clear MQTT password, link list edits), cookie / Origin / Host (DNS rebinding) checks, login rate limiter, sessions (CSRF, idle and max age, LRU, logout), mDNS name |
| `test_contract_vectors.cpp` | The vectors of [`CONTRACT_V2_TEST_VECTORS.md`](../../../CONTRACT_V2_TEST_VECTORS.md), shared with the add-on's tests |
| `test_page.cjs` | `web/gateway.js` with `web/field_table.sample.js` in a fake DOM |
| `test_admin.cjs` | `web/admin.js` helpers: password and link checks, MAC normalisation, settings body (same fields as `apply_form`), scan choices, error texts |
| `sha256_ref.h` | Host-only HMAC-SHA256 used by the tests; the firmware uses mbedtls (`hmac_mbedtls.cpp`) |

The ESPHome glue (`jk_ble_gateway.cpp`, `gateway_config.cpp`, `web_admin.cpp`: BLE, MQTT, NVS, HTTP, OTA) is only
compile-tested; see
`GATEWAY_SETUP.md` for the hardware checks.
