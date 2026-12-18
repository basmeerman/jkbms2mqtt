# RAM budget: Waveshare ESP32-S3-ETH (PoE, SKU 28771), ESPHome + 6x `jk_bms_ble` (JK02_32S)

Date: 2026-12-16. Compile only: nothing was flashed and no network device was contacted (dummy secrets, broker `mqtt.invalid`).

Evidence labels, the same as in the WROOM report:
- **[M]**: measured from a compile.
- **[S]**: pinned source or sdkconfig, with file:line.
- **[D]**: documentation, with URL.
- **[R]**: user report.
- **[E]**: my estimate, with the reasoning.

Companion report for the WROOM-32E: `esp_memory_budget.md`.

## 0. Setup

- **Toolchain:** ESPHome 2026.11.3, ESP-IDF 5.5.6, external component `syssi/esphome-jk-bms@aeb83c24`.
- **Board settings:** `esp32-s3-devkitc-1`, `flash_size: 16MB`, `psram: {mode: octal, speed: 80MHz}`, `esp32_ble: {max_connections: 6, use_psram: true}`. There is no `wifi:`.
- **W5500 pins** from the Waveshare wiki, "ETH_DHCP" section, table "Network port control pin description" (https://waveshare.com/wiki/ESP32-S3-ETH), identical to the ESPHome Ethernet docs example "Waveshare ESP32-S3-ETH PoE" (https://esphome.io/components/ethernet/) [D]:

  | Signal | GPIO |
  |---|---|
  | MISO | 12 |
  | MOSI | 11 |
  | SCLK | 13 |
  | CS | 14 |
  | RST | 9 |
  | INT | 10 |

- **Entity set:** the full syssi V15 set, 166 per BMS: 83 sensors, 42 numbers, 14 switches, 2 selects, 14 text sensors, 11 binary sensors. That is **996 entities for 6 BMS**. Buttons, texts and passwords are dropped.
- **Custom page:** I wrote a minimal local component, `local_components/bms_page`, on `web_server_base`.
  - `GET /` serves a ~300 B HTML table page from flash.
  - `GET /bms.json` walks every entity (`App.get_sensors()`, numbers, switches, selects, text and binary sensors) and **streams** the result with `httpd_resp_send_chunk` through a 512 B stack buffer, so the response is never held whole in RAM.
  - It compiled and linked [M]. It has not been run.
- **Why stream:** ESPHome's own `AsyncResponseStream` appends the whole response to one `std::string` (`web_server_idf/web_server_idf.h:93-94`) [S]. For about 1,000 values that would be a 20–30 KB contiguous internal allocation per request.

## 1. Measured static memory [M]

**S3 static region:** `dram0_0_seg = 0x3FC88000 … 0x3FCDB700` = **341,760 B** (`build/esp-idf/esp_system/ld/memory.ld:67`) [S]. On the S3, IRAM `.text` that does not fit the 16 KB IRAM bank shares this unified SRAM.

| Variant | Contents | Static D/IRAM used (.data+.bss+.text) | "RAM:" | Flash image | Internal heap at boot* |
|---|---|---|---|---|---|
| S1 | 6 BMS full, API | 147,203 (15,736+73,104+58,203) | 43.1% | 1,022,739 | **311,384 B (304.1 KiB)** |
| S2 | S1 + MQTT | 194,235 (15,824+119,768+58,483) | 56.8% | 1,232,751 | 264,376 B (258.2 KiB) |
| S3 | S1 + debug + stock `web_server` | 147,739 | 43.2% | 1,082,299 | 310,888 B |
| S4b | 8 BMS full, API, max_conn 8 | 165,299 | 48.4% | 1,058,735 | 293,288 B |
| S4 | 9 BMS full, API, max_conn 9 | 174,347 | 51.0% | 1,076,263 | 284,240 B, but **BLE misconfigured, see §4** |
| **T2 = S-TARGET** | **6 BMS full, MQTT, custom streaming page, debug, no API, `BT_CTRL_BLE_MAX_ACT=10`** | **194,619** | **56.9%** | 1,210,351 | **264,032 B (257.8 KiB)** |
| T1 | S-TARGET with stock `web_server` instead of the custom page | 194,739 | 57.0% | 1,223,243 | 263,912 B |
| T3 | S-TARGET + native API (custom page) | 194,827 | 57.0% | 1,265,263 | 263,824 B |
| T4 | S-TARGET + native API (stock web_server) | 195,043 | 57.1% | 1,277,079 | 263,608 B |
| T5 | T2 + `CONFIG_BT_ALLOCATION_FROM_SPIRAM_FIRST=y` | 194,619 | 56.9% | 1,210,539 | 264,032 B |
| T6 | T5 + `CONFIG_SPIRAM_USE_MALLOC=y`, `SPIRAM_MALLOC_ALWAYSINTERNAL=1024`, `SPIRAM_MALLOC_RESERVE_INTERNAL=49152`, `SPIRAM_TRY_ALLOCATE_WIFI_LWIP=y` | 194,619 | 56.9% | 1,210,823 | 264,032 B |

\* **Internal heap at boot** = `(0x3FCF0000 − _heap_start)` + the 32 KB DRAM bank `0x3FCF0000–0x3FCF8000`.
- `_heap_start` comes from `nm firmware.elf` [M].
- The bank is present because `CONFIG_ESP32S3_DATA_CACHE_32KB=y` [M sdkconfig].
- Region list: `heap/port/esp32s3/memory_layout.c:86-97`. The ROM stack area below `0x3FCF0000` is recycled after startup (`:95`). Trace memory reserve is 0 [S].
- The 16 KB IRAM-only bank (`0x40374000`) is fully used by code (static IRAM 16,384/16,384) [M].

**All variants link, with 147–167 KB of static region left. Flash is no constraint:** 1.0–1.3 MB used of the 7.75 MB app slot [M].

**Static cost of MQTT at 996 entities: +47,032 B** (S2 − S1 measured; T2 has 93.4 KB of entity and component objects) [M]:

| Object type | Count | Bytes |
|---|---|---|
| `MQTTSensorComponent` | 503 | 22,132 |
| `MQTTNumberComponent` | 252 | 9,072 |
| `MQTTTextSensor` | 84 | 3,024 |
| `MQTTSwitchComponent` | 84 | 3,024 |
| `MQTTBinarySensorComponent` | 66 | 2,376 |
| `MQTTClientComponent` | 1 | 1,288 |

**Static per additional BMS (full set):** about 9.0 KB (S4b − S1 = 18,096 B for 2 BMS) [M].

**Static `.bss`/`.data` is always internal on ESP32-S3.** ESPHome's `__pstorage` objects are plain static arrays, not `EXT_RAM_BSS_ATTR`, so PSRAM cannot hold entity objects [S: generated `main.cpp`].

## 2. PSRAM: what can and cannot use it

**Total PSRAM:** 8 MB octal [D: Waveshare "Features": "built-in 8 MB PSRAM and 16 MB Flash"].

**ESPHome's `psram:` sets `CONFIG_SPIRAM_USE_CAPS_ALLOC`, not `CONFIG_SPIRAM_USE_MALLOC`** (`esphome/components/psram/__init__.py:236-238`; sdkconfig `# CONFIG_SPIRAM_USE_MALLOC is not set` [M]). As a result, plain `malloc`/`new`/`std::string`/`std::vector` **stay internal**. Only explicit `heap_caps_*` and ESPHome `RAMAllocator` users reach PSRAM. `RAMAllocator` defaults to "external, fall back to internal" (`esphome/core/helpers.h:2400-2419`) [S].

**Goes to PSRAM by default [S]:**
- The ESPHome BLE event pool (`EventPool` → `RAMAllocator`, `esphome/core/event_pool.h`), up to 87 × 84 B.
- MQTT backend event and queue pools (`mqtt/mqtt_backend_esp32.h` uses `RAMAllocator`).
- API rx/tx buffers (`api/api_buffer.cpp`).
- Some `web_server_idf` buffers.

**Stays internal [S]:**
- All static objects (entities, components, the 8 KB loop stack).
- BT controller memory. The S3 controller allocates with `MALLOC_CAP_INTERNAL|MALLOC_CAP_DMA` (`bt/controller/esp32c3/bt.c:139`; the S3 sources this controller, `bt/controller/esp32s3/Kconfig.in:1`).
- W5500 SPI DMA transfers.
- esp-mqtt buffers and task stack, `std::vector` subscriptions, text sensor strings, lwIP pbufs.
- FreeRTOS stacks. ESPHome sets `CONFIG_FREERTOS_TASK_CREATE_ALLOW_EXT_MEM`, but each task must opt in (`psram/__init__.py:110-122`).

**`esp32_ble: use_psram: true` on S3 only sets `CONFIG_BT_BLE_DYNAMIC_ENV_MEMORY`** [M sdkconfig].
- ESPHome adds `CONFIG_BT_ALLOCATION_FROM_SPIRAM_FIRST` only for the classic ESP32 (`esp32_ble/__init__.py:622-630`, comment "only available on ESP32").
- But the IDF 5.5.6 Kconfig has **no variant restriction** (`bt/host/bluedroid/Kconfig.in:1456-1461`), and T5 with it set compiled and linked on S3 [M].
- Without it, `use_psram` on S3 only **moves Bluedroid's env tables from `.bss` to internal heap**, which saves no internal RAM. This is my reading of the source; the runtime effect is not verified.
- To actually move Bluedroid to PSRAM, add:
  ```yaml
  sdkconfig_options:
    CONFIG_BT_ALLOCATION_FROM_SPIRAM_FIRST: "y"
  ```
  Optionally also `CONFIG_BT_BLUEDROID_TASK_STACK_IN_EXT_MEM` (`Kconfig.in:1463`).

**PSRAM free (estimate) [E]:**

| Variant | PSRAM used | PSRAM free |
|---|---|---|
| T2 | ~20–40 KB | **≈ 8,150 KB** |
| T5 | +30–45 KB | about 8.1 MB |
| T6 | +another 20–40 KB | about 8.1 MB |

PSRAM is effectively unlimited for this workload. **Internal SRAM is the only budget that matters.**

## 3. Runtime internal-heap model (KB, LOW / EXP / HIGH cost)

| Item | LOW / EXP / HIGH | Basis |
|---|---|---|
| IDF/FreeRTOS tasks (esp_timer 3.5, event 2.3, IPC, idle ×2, timer 2, tcpip 3, mDNS 4) | 18 / 20 / 22 | sdkconfig stack sizes [S]; sum [E] |
| **W5500 SPI Ethernet** instead of Wi-Fi: RX task stack, SPI and DMA transaction buffers, in-flight frames. The W5500 itself has 32 KB of on-chip packet buffer. | 6 / 9 / 14 | ESPHome uses `ETH_MAC_DEFAULT_CONFIG()` and `ETH_W5500_DEFAULT_CONFIG()` (`ethernet/ethernet_component_esp32.cpp:256,277`) [S]. IDF: "If using the default config ETH_MAC_DEFAULT_CONFIG then the task stack size is 4 KB" [D: https://docs.espressif.com/projects/esp-idf/en/v5.5/esp32/api-guides/performance/ram-usage.html]. Rest [E]. **About 30 KB less than Wi-Fi** (WROOM report row 2). |
| lwIP | 3 / 6 / 12 | [E]. `TCP_SND_BUF 5760` [S] |
| BT controller + Bluedroid, all internal (T1–T4) | 45 / 55 / 70 | `BT_CTRL_BLE_MAX_ACT=10` × 828 B = 8.3 KB (`bt/controller/esp32c3/Kconfig.in:14-22`) [S]. BTU 8 KB + BTC 3 KB stacks [S]. Bluedroid env now on heap (`DYNAMIC_ENV_MEMORY=y`) [M]. Total [E]. |
| Same with `BT_ALLOCATION_FROM_SPIRAM_FIRST` (T5/T6) | 25 / 33 / 45 | Bluedroid heap → PSRAM; controller and task stacks stay internal. ESPHome docs say about 40 kB moves on ESP32 [D: https://esphome.io/components/esp32_ble/]. [E] |
| Per active GATT link ×6 | 2 / 3.5 / 6 each (1 / 2 / 3.5 with SPIRAM_FIRST) | [E]; see the WROOM report §3 row 5 and syssi #622 [R] |
| BLE event payload copies > 44 B (the pool itself is in PSRAM) | 0.5 / 1 / 2 | `esp32_ble/ble_event.h:71,272` [S] |
| `jk_bms_ble` frame buffer ×6 | 0.35 / 0.6 / 0.7 each | `jk_bms_ble.cpp:994-995` [S] |
| Text sensor strings (84) | 0.05 / 0.07 / 0.12 each | [E] |
| **MQTT with 996 entities**: esp-mqtt task 6 KB and 2 × 1 KB buffers, plus **348 command subscriptions** (42 numbers + 14 switches + 2 selects × 6) at `sizeof(MQTTSubscription)=24` (probe) in one `std::vector` (≈8.4 KB, up to 12 KB contiguous after growth). Plus the QoS1 SUBSCRIBE outbox, which ESPHome paces with `can_subscribe()` (`mqtt/mqtt_client.cpp:600-603`). | 18 / 24 / 35 | `mqtt_config.h:34-48` [S]; `MQTTSubscription` size [M probe]; [E] |
| Native API (1 Noise client) with buffers in PSRAM | 3 / 5 / 9 | `api_buffer.cpp` `RAMAllocator` [S]; [E] |
| Custom streaming page: httpd task 4,512 B (`web_server_idf.cpp:163`), session, 512 B chunk on the stack | 5 / 6 / 8 | [S]+[E] |
| Stock `web_server`: httpd plus SSE pushing ~1,000 entity states per browser | 8 / 15 / 30 | [R] syssi #622 (page load dips heap); [E] |

## 4. BLE connection limits on ESP32-S3: two traps found [S+M]

1. **`max_connections: 9` silently breaks BLE on S3.**
   - ESPHome sets `CONFIG_BT_ACL_CONNECTIONS = max_connections + 1` (`esp32_ble/__init__.py:534`) = 10.
   - Bluedroid's range on ESP32-C3/S3 is **1–9** (`bt/host/bluedroid/Kconfig.in:1437`).
   - The S4 build logs "user value 10 on the int symbol BT_ACL_CONNECTIONS … ignored due to being outside the active range ([1, 9]) -- falling back on defaults". The final sdkconfig has **`CONFIG_BT_ACL_CONNECTIONS=4`**, i.e. **3 usable links** [M].
   - IDF help: the S3 supports 10 instances including ADV and SCAN, so "up to 9 devices if ADV or SCAN uses only one", and fewer with both (`Kconfig.in:1443-1445`) [S].
   - **Usable maximum in ESPHome on S3: `max_connections: 8`** (S4b: ACL=9, builds clean) [M].
2. **The controller activity limit is not raised by ESPHome.**
   - `CONFIG_BT_CTRL_BLE_MAX_ACT` defaults to **6** and counts "connections, scan, sync and adv", 828 B each (`bt/controller/esp32c3/Kconfig.in:14-22`) [S].
   - ESPHome only sets the ESP32-only `BTDM_CTRL_BLE_MAX_CONN` (`esp32_ble/__init__.py:539`). S1 and S4b both ended with `BT_CTRL_BLE_MAX_ACT=6` [M].
   - With the tracker scanning, that leaves **5 simultaneous links, not 6**.
   - **Fix:** `esp32: framework: sdkconfig_options: CONFIG_BT_CTRL_BLE_MAX_ACT: "10"`. This was applied in T1–T6 and verified in their sdkconfig [M].

**W5500 with BLE:**
- The ESPHome Ethernet docs state no BLE limitation for SPI Ethernet [D].
- W5500 options: `clock_speed` defaults to 26.67 MHz; polling mode is possible with IDF ≥ 5.1.4. Here `interrupt_pin` GPIO10 is used [D].
- One 2024 report of a crash loop with W5500 PoE + BLE proxy on a classic ESP32 also running audio (https://github.com/esphome/issues/issues/6217) [R]. I did not find an S3 report.
- With Wi-Fi off, BLE has the 2.4 GHz radio to itself. On the WROOM, Wi-Fi/BLE coexistence was a stability factor (syssi #437, #414) [R]. This is a major non-RAM gain.

## 5. Summary: free internal heap per variant

Columns run pessimistic / expected / optimistic. The cost columns are runtime LOW / EXP / HIGH. The model is `scratchpad/tools/budget_s3.py`. "Debug free" on S3 ≈ this internal figure, because there is no separate IRAM-only heap left. PSRAM is shown separately by the debug `psram` sensor.

| Variant | Internal heap at boot, KiB [M+S] | Runtime cost LOW / EXP / HIGH [S/D/R/E] | **Free internal, KiB (pess. / exp. / opt.)** | Verdict |
|---|---|---|---|---|
| S1 6 BMS full, API | 304.1 | 94 / 126 / 179 | **125 / 178 / 210** | fits comfortably |
| S2 S1 + MQTT | 258.2 | 112 / 150 / 214 | **44 / 108 / 146** | fits |
| S3 S1 + debug + stock web | 303.6 | 102 / 141 / 209 | **94 / 162 / 202** | fits comfortably |
| S4b 8 BMS full, API | 286.4 | 100 / 138 / 198 | **89 / 149 / 186** | fits comfortably (8 is the S3 maximum) |
| **T2 S-TARGET: MQTT + custom page** | **257.8** | 114 / 151 / 213 | **45 / 106 / 144** | **fits; comfortable on EXPECTED** |
| T1 S-TARGET with stock web_server | 257.7 | 117 / 160 / 235 | **22 / 97 / 141** | fits; spikes while a browser is open |
| T3 S-TARGET + API (custom page) | 257.6 | 117 / 156 / 222 | **35 / 101 / 141** | fits |
| T4 S-TARGET + API (stock web) | 257.4 | 120 / 165 / 244 | **13 / 92 / 138** | fits on EXPECTED; tight only if every HIGH coincides |
| **T5 S-TARGET + `BT_ALLOCATION_FROM_SPIRAM_FIRST`** | 257.8 | 88 / 120 / 173 | **85 / 137 / 170** | **recommended** |
| T6 T5 + `SPIRAM_USE_MALLOC` (>1 KB to PSRAM, lwIP to PSRAM) | 257.8 | ~78 / ~106 / ~153 | **~105 / ~152 / ~180** | most headroom; PSRAM latency and DMA caveats [E] |

**Largest free block [E]:**
- The main internal heap region is contiguous, from `_heap_start` (0x3FCB78A0 in T2) to 0x3FCF0000 = **231 KB**, plus a separate 32 KB bank.
- Most runtime allocations happen at boot. The expected largest block after steady state is **~60–90 KB** for T2/T3 and ~40–70 KB for T1/T4 while the stock web page is open.
- For comparison, the WROOM's main region was only 20–40 KB after static in V4.

**Margins (same as the WROOM report) [E]:**

| Metric | Threshold |
|---|---|
| Steady-state internal free | ≥ 40 KB |
| `min_free` after a 24 h soak incl. OTA, MQTT reconnect, forced 6-link BLE reconnect and page load | ≥ 25 KB |
| Largest block | ≥ 16 KB |
| Internal free, in addition | ≥ 20 KB at all times, because the BT controller and W5500 SPI DMA need internal DMA-capable memory, and PSRAM cannot serve them [S bt.c:139] |

### Verdict for S-TARGET

**S-TARGET (T2: 6 BMS, all 996 fields, MQTT on, custom one-table page, W5500, PSRAM): fits, expected about 106 KiB of internal heap free.**
- Pessimistic is 45 KiB, still ≥ 40 KB.
- Expected largest block is about 60–90 KB. PSRAM is about 8 MB free.
- That is about 4× the expected headroom of the WROOM's best "all fields" case (26 KB, which could not take MQTT at all).

With `CONFIG_BT_ALLOCATION_FROM_SPIRAM_FIRST: "y"` (T5), expected free rises to about **137 KiB** (pessimistic 85).

**Adding the native API next to MQTT (T3) costs about 5 KB more** (expected 101 KiB), so it is affordable.

**The stock `web_server` (T1/T4) also fits on EXPECTED.** I still recommend the custom streaming page:
- Its pessimistic case is better (45 vs 22 KiB).
- It avoids SSE spikes with about 1,000 entities.
- It avoids whole-response buffering in `AsyncResponseStream`.
- It shows one read-only table, not controls.

**Required configuration items (not RAM, but blocking for 6 links) [S+M]:**

```yaml
esp32:
  board: esp32-s3-devkitc-1
  flash_size: 16MB
  framework:
    type: esp-idf
    sdkconfig_options:
      CONFIG_BT_CTRL_BLE_MAX_ACT: "10"                 # default 6 = 5 links + scan
      CONFIG_BT_ALLOCATION_FROM_SPIRAM_FIRST: "y"      # optional, +~30 KB internal headroom (runtime unverified)
psram: {mode: octal, speed: 80MHz}
esp32_ble: {max_connections: 8, use_psram: true}       # 6 gave only 5 links on hardware; never 9 on S3 (silently falls back to 3 links); 8 is the max
ethernet: {type: W5500, clk_pin: GPIO13, mosi_pin: GPIO11, miso_pin: GPIO12, cs_pin: GPIO14, interrupt_pin: GPIO10, reset_pin: GPIO9}
```

### Knobs (S3-specific), with estimated savings in internal RAM

1. **`CONFIG_BT_ALLOCATION_FROM_SPIRAM_FIRST`**: −20 to −30 KB [E]. Compiles [M]; runtime unverified.
2. **`CONFIG_SPIRAM_USE_MALLOC`** with a low `ALWAYSINTERNAL`: about −10 to −20 KB. It moves the MQTT subscription vector, lwIP and large `std::string`s [E].
   - Keep `SPIRAM_MALLOC_RESERVE_INTERNAL` ≥ 32–48 KB for DMA.
   - PSRAM is slower and not DMA-capable for every peripheral, so validate on hardware.
3. **Custom streaming page instead of stock `web_server`**: −7 to −22 KB at peak [E].
4. **MQTT command subscriptions:** the 348 command topics exist only for writable entities. Declaring numbers, switches and selects `internal: true` does not remove the MQTT objects (WROOM report, measured [M]). Only removing them from YAML (or using the API action design) cuts the ~47 KB static and ~10 KB subscriptions [M/E].
5. **Debug, log level and mDNS:** same as the WROOM report. mDNS off saves about 6–8 KB [E].

## 6. Hardware measurements to confirm (when the board arrives)

Use the T2 (or T5) build. The `debug` sensors `free`, `block`, `min_free` and `psram` are already in the YAML. Add a one-shot lambda: `heap_caps_get_free_size(MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT)`, `heap_caps_get_free_size(MALLOC_CAP_DMA)`, `heap_caps_get_largest_free_block(MALLOC_CAP_DMA)` and `heap_caps_print_heap_info(MALLOC_CAP_INTERNAL)`.

Then:
1. Boot with Ethernet up and no links. Validate heap at boot ≈ 264,032 B minus the system/Ethernet/BT base.
2. Enable links 1→6 one by one (`ble_client: auto_connect: false` plus the per-client switches). Record the per-link delta (expected 2–3.5 KB internal).
3. Verify all 6 connect concurrently while the tracker scans. This proves `BLE_MAX_ACT=10`.
4. Let MQTT connect and all 348 subscriptions complete. Record `min_free` and the largest block.
5. Poll `/bms.json` at 1 Hz for 10 min; open the stock page in T1 for comparison.
6. Run OTA, an MQTT broker restart and a forced 6-link drop and reconnect.
7. Soak for 24–72 h. Pass = the §5 margins, a flat `min_free` trend, and no resets.

## Artefacts

- **YAMLs:** `/private/tmp/claude-501/-Users-basmeerman-Downloads-jkbms2mqtt/793ed914-5c4d-4ae1-adac-f239a2b310c3/scratchpad/esp-mem/cfg-s3/{s1,s2,s3,s1b,s4,s4b,t1..t6}.yaml`. `s1b` is S1 with `max_connections: 9`: same static as S1, but it is affected by the ACL fallback.
- **Logs:** `/private/tmp/claude-501/-Users-basmeerman-Downloads-jkbms2mqtt/793ed914-5c4d-4ae1-adac-f239a2b310c3/scratchpad/esp-mem/{s*,t*}.log`.
- **Builds:** `/private/tmp/claude-501/-Users-basmeerman-Downloads-jkbms2mqtt/793ed914-5c4d-4ae1-adac-f239a2b310c3/scratchpad/esp-mem/cfg-s3/.esphome/build/<name>/`.
- **Custom page component:** `/private/tmp/claude-501/-Users-basmeerman-Downloads-jkbms2mqtt/793ed914-5c4d-4ae1-adac-f239a2b310c3/scratchpad/esp-mem/local_components/bms_page/` (`__init__.py`, `bms_page.h`).
- **Scripts:** `/private/tmp/claude-501/-Users-basmeerman-Downloads-jkbms2mqtt/793ed914-5c4d-4ae1-adac-f239a2b310c3/scratchpad/tools/gen_s3.py`, `budget_s3.py`, `pstorage.py`, `sizeof_probe.py`.

## Addendum 2026-12-17: generic firmware with setup/admin web app (`jk-ble-gateway-s3-eth.yaml` 1.1.0)

Compile only (ESPHome 2026.11.3, ESP-IDF 5.5.6), nothing flashed [M]:

| Build | "RAM:" static | Flash image |
|---|---|---|
| Gateway before (MACs/key in YAML, mDNS off, native OTA) | 98,931 B (28.9 %) | 1,022,939 B |
| Generic firmware: NVS settings, admin app, web OTA, mDNS on, native OTA removed | 102,915 B (30.1 %) | 1,124,995 B |

+3,984 B static internal RAM: gateway object 3,344 B (sessions, edit buffer, OTA state), settings store 520 B
(`nm` on the ELF), mDNS. The page assets (admin.html/js, table) are `.rodata` in flash. Runtime additions: 2 KB POST
buffer in PSRAM; the httpd header buffer grows on demand up to `CONFIG_HTTPD_MAX_REQ_HDR_LEN=2048`; the mDNS task
(~4 KB stack, §3 row "IDF/FreeRTOS tasks") is back since mDNS is on. Not measured at runtime.

## Hardware result 2026-12-17 (owner's Waveshare ESP32-S3-ETH, six JK BMS)

- `max_connections: 6` (ACL 7, `BT_CTRL_BLE_MAX_ACT=10`): five links connected; the sixth (whichever was last)
  failed immediately, GATTC open status `0x85`, disconnect reason `0x100`, repeated on every retry [M, `/diag.json`].
- `max_connections: 8` (ACL 9): all six connected within ~30 s and stayed connected; internal heap ~218 KB free,
  minimum ~206 KB [M]. The root cause of the missing slot was not pinned down further.
- `/frames.json` overflowed the fixed 4,512-byte httpd stack (`web_server_idf.cpp:163`) once frames were stored:
  `panic` reset on the first request. Fixed by moving the JSON handler buffers to PSRAM; stack high-water mark after
  the fix is 452 B [M]. Still a thin margin.

### Sixth link: radio capacity, not configuration (2026-12-18, fw 1.1.5-1.1.8)

- With max_connections 8, BLE_MAX_ACT 10, 50-100 ms intervals (negotiated 100 ms) and a 9 % scan duty cycle, the
  controller still refuses the sixth LE Create Connection with HCI status 0x0D "Connection Rejected due to Limited
  Resources" (captured by wrapping btm_ble_create_ll_conn_complete) [M]. The one boot where all six connected was
  not reproducible.
- With `CONFIG_BT_CTRL_CE_LENGTH_TYPE_SD` the controller accepts the sixth link, but within ~25 s two links drop
  with reason 0x08 (supervision timeout) and the sixth is refused again [M]: the radio cannot serve six streaming JK
  links. ORIGINAL (default) is kept: it refuses the sixth and keeps five links stable.
- Similar: esphome/esphome#22859 (ESP32-C3, 0x0D on the third link, maintainer: "We are at the limit of what the
  radio can do"). Practical limit on this board with six JK BMS: five persistent links.
