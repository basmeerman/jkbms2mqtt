# RAM budget: ESP32-WROOM-32E (LOLIN D32, no PSRAM), ESPHome + 6x `jk_bms_ble` (JK02_32S)

Date: 2026-12-16. No hardware was used and no device or 192.168.x.x address was contacted (dummy secrets, broker `mqtt.invalid`).

**Evidence labels** used on every number:
- **[M]**: measured from a compile in this session.
- **[S]**: read from pinned source or sdkconfig (file and line given).
- **[D]**: vendor or ESPHome documentation (URL given).
- **[R]**: reported by users (issue link given).
- **[E]**: my estimate. The reasoning is given.

## 0. Toolchain and method

- ESPHome **2026.11.3** (pip, Python 3.13 venv), ESP-IDF **5.5.6**, GCC xtensa esp-14.2.0_20260121. Board `lolin_d32`, framework **esp-idf**. All repo YAMLs and syssi's examples use esp-idf, so Arduino was not compiled.
- External component: `github://syssi/esphome-jk-bms@aeb83c249c54bd10434fc01a78d9753d385c9d04`.
- **BLE host**: Bluedroid. ESPHome 2026.11.3 `esp32_ble` has no NimBLE option on ESP32. It sets `CONFIG_BT_BLUEDROID_ENABLED` (`esphome/components/esp32_ble/__init__.py:505`), `CONFIG_BT_ACL_CONNECTIONS = max_connections+1` (`:534`) and `CONFIG_BTDM_CTRL_BLE_MAX_CONN = max_connections` (`:539`) [S]. The 6-client build got `CONFIG_BT_ACL_CONNECTIONS=7` and `CONFIG_BTDM_CTRL_BLE_MAX_CONN=6` [M, sdkconfig].
- Static sizes come from `esp_idf_size` on the link map. Per-type object sizes come from the ELF `__pstorage` symbols: ESPHome 2026 places every component and entity object in static `.bss` (`alignas(T) static unsigned char x__pstorage[sizeof(T)]` in `main.cpp`), so **entity cost is now static DRAM, not heap**. A few `sizeof()` values were probed by compiling with the build's own flags.
- Variant YAMLs are generated from the repo YAMLs and the syssi V15 example. "Full" means sensor 83, number 42, switch 14, select 2, text_sensor 14 and binary_sensor 11, which is **166 entities per BMS and 996 for six**. Buttons, texts and passwords are dropped, as is the `ble_client` switch.

## 1. Measured static memory (compile, not flashed)

`dram0_0_seg` is the only region that `.data` and `.bss` can live in. It is **124,580 B** (`org 0x3FFB0000+0xdb5c, len 0x2c200-0xdb5c`, `build/esp-idf/esp_system/ld/memory.ld:70`) [S]. Overflowing it fails the link.

| Variant | Contents | Static DRAM (.data+.bss) | "RAM:" line | IRAM | Flash (image) | Result |
|---|---|---|---|---|---|---|
| V1 | 1 BMS, repo 1-client YAML (15 entities), MQTT, max_conn 3 | 70,372 (22,324+47,888+160) | 56.5% | 107,175 (81.8%) | 1,244,499 | links [M] |
| V2 | 6 BMS, repo six-client YAML (72 entities, internal), MQTT + 6x publish_json | 82,260 (22,324+59,776+160) | 66.0% | 107,175 | 1,239,591 | links [M] |
| V3 | V2 with MQTT removed, `api:` + encryption key, entities not internal | 75,988 (22,340+53,488+160) | 61.0% | 106,979 | 1,172,011 | links [M] |
| V10 | 6 BMS, telemetry only (sensor+binary+text = 108/BMS, 648 total), API | 95,716 | 76.8% | 106,979 | 1,218,811 | links [M] |
| **V4** | **6 BMS, full 166/BMS (996), API, no MQTT** | **120,708** (22,340+98,208+160) | **96.9%** (3,872 B left) | 106,979 | 1,275,299 | links, **at the wall** [M] |
| V8 | V4 + `debug` (free/block/loop_time) | 120,876 | 97.0% | 106,979 | 1,278,355 | links [M] |
| V6 | V4 + stock `web_server` | 120,988 | 97.1% | 107,019 | 1,331,627 | links [M] |
| **V5** | **V4 + MQTT** | n/a | n/a | n/a | n/a | **LINK FAILS: `dram0_0_seg` overflowed by 42,544 B** [M] |
| V7 | V4 with MQTT instead of API | n/a | n/a | n/a | n/a | **LINK FAILS: overflowed by 42,368 B** [M] |
| V9 | V10 (648 telemetry entities) with MQTT instead of API | n/a | n/a | n/a | n/a | **LINK FAILS: overflowed by 3,456 B** [M] |

Flash is never the problem: the largest image is 72.6% of the 1.75 MB app slot, and OTA works [M]. IRAM is constant at about 107 KB of 128 KB [M].

### Static cost per object [M]

From the ELF `__pstorage` symbols. Add about 4 B per entity for `App` registry arrays (`esphome::App` is 5,280 B in V4).

| Object | Bytes each |
|---|---|
| `sensor::Sensor` | 28 |
| `binary_sensor::BinarySensor` | 32 |
| `text_sensor::TextSensor` | 44 |
| `jk_bms_ble::JkNumber` | 72 |
| `jk_bms_ble::JkSwitch` | 44 |
| `JkSelect` | 52 |
| `JkPresetSelect` | 64 |
| `jk_bms_ble::JkBmsBle` | 1,032 per BMS (also `sizeof` probe) |
| `ble_client::BLEClient` | 112 per BMS |
| `MQTTSensorComponent` | +44 per entity |
| `MQTTTextSensor`, `MQTTBinarySensorComponent` | +36 per entity |
| `mqtt::MQTTClientComponent` | 1,288 |
| `logger::Logger` | ~1,440 |
| `esphome::loop_task_stack` | 8,192 (static) |

Observations from these numbers:
- Bluedroid static `.bss` (`libbt.a`) grows from 11,389 to 12,101 B when ACL connections go from 4 to 7. That is about **240 B per extra ACL slot** [M].
- The **numbers, switches and selects of six BMSes cost 24,992 B static** (V4 − V10) [M].
- **MQTT costs about 46.6 B static per entity** (V5 overflow + V4 remainder = 46,416 B for 996 entities) [M]. ESPHome creates an `MQTT*Component` for every entity, **including `internal: true` ones**: V2 has 48 `MQTTSensorComponent` for 48 internal sensors [M].
- MQTT vs API at 72 entities: +6.3 KB static (V2 − V3) [M].

**Hard conclusion [M]:** "all fields × 6 BMS + MQTT" cannot be built for a non-PSRAM ESP32 with ESPHome 2026.11.3. Even telemetry-only × 6 + MQTT misses by 3.4 KB. Full × 6 with API links, but leaves 3.9 KB of the static region. Any further component (custom page code with static buffers, more entities, `debug`) goes straight against the link wall.

## 2. Heap at boot (before runtime allocations)

The byte-addressable heap is all DRAM `0x3FFAE000–0x40000000` (335,872 B) minus the reserved regions below. I derived it from IDF 5.5.6 source, so it should be confirmed on hardware with `heap_caps_print_heap_info()`.

| Reserved region | Bytes | Source |
|---|---|---|
| `rom_data` | 1,760 | `heap/port/esp32/memory_layout.c:154` [S] |
| BT controller `.data` (`0x3ffae6e0–0x3ffaff10`) | 6,192 | `bt/include/esp32/include/esp_bt.h:24-25` [S] |
| BT exchange memory (`0x3ffb0000–0x3ffb6388`) | 25,480 | `esp_bt.h:26-50`; reserved at `bt/controller/esp32/bt.c:456` [S] |
| BT `.bss` | 6,688 | same files [S] |
| BT misc | 52 | same files [S] |
| ROM PRO and APP data | 2,160 | `memory_layout.c:149-151` [S] |
| App static `.data+.bss` (`dram_data`) | per variant | `memory_layout.c:175` [S] |
| **Given back**: ESPHome calls `esp_bt_controller_mem_release(ESP_BT_MODE_CLASSIC_BT)` | +15,448 (BR/EDR exchange memory `0x3ffb2730–0x3ffb6388`) | `esphome/components/esp32_ble/ble.cpp:331` [S] |

This gives **heap at boot ≈ 308,988 B − static DRAM** [S+M]. I rate it ±8 KB [E], because the BT gaps `0x3ffb6388–0x3ffb8000` and `0x3ffb9a20–0x3ffbdb28` are treated as heap: IDF does not reserve them.

There is also about **24 KB of IRAM-only heap** (`MALLOC_CAP_32BIT`, words only, not usable for strings, buffers or stacks). It is excluded above. **Note:** the ESPHome `debug` `free` sensor uses `heap_caps_get_free_size(MALLOC_CAP_INTERNAL)` (`components/debug/debug_esp32.cpp:298-302`). That includes this IRAM heap (`memory_layout.c:54`), so on hardware **debug "free" will read about 24 KB higher than the usable byte heap** [S].

## 3. Runtime allocations (cannot be measured without hardware)

All values are KB. LOW / EXPECTED / HIGH are cost estimates.

| # | Item | LOW / EXP / HIGH | Basis |
|---|---|---|---|
| 1 | IDF/FreeRTOS tasks on heap: esp_timer 3.5, event 2.3, IPC 2×1, idle 2×1.5, FreeRTOS timer 2, tcpip 3, mDNS 4 (plus TCBs). ESPHome's loop stack is static (already counted). | 18 / 20 / 22 | Stack sizes from sdkconfig (`CONFIG_ESP_TIMER_TASK_STACK_SIZE=3584`, `..._EVENT_TASK_STACK_SIZE=2304`, `CONFIG_LWIP_TCPIP_TASK_STACK_SIZE=3072`, `CONFIG_MDNS_TASK_STACK_SIZE=4096`, …) [S]; sum [E] |
| 2 | Wi-Fi STA driver | 30 / 40 / 55 | **Static RX 10 × 1,600 B = 16 KB allocated at `esp_wifi_init`** [D: IDF Wi-Fi guide "Wi-Fi Buffer Configure", https://docs.espressif.com/projects/esp-idf/en/v5.5/esp32/api-guides/wifi.html]. sdkconfig: `STATIC_RX_BUFFER_NUM=10`, `DYNAMIC_RX=32`, `DYNAMIC_TX=32`, AMPDU RX/TX on, BA window 6 [S]. ESPHome does not apply its "high-performance Wi-Fi" profile here (`wifi/__init__.py:1036+`, only when a component asks for it) [S]. The theoretical dynamic peak (IDF formula p = b_rx·m_rx + b_tx·m_tx) is about 100 KB, but it is not reached in practice. Wi-Fi task, management and supplicant memory: [E]. Same doc's table, ESP32 Wi-Fi only: available heap is 144.5 KB with the "Default" config and 185.2 KB with "Minimum" [D]. |
| 3 | lwIP (PCBs, pbufs, sockets, DHCP/DNS) | 3 / 6 / 12 | `CONFIG_LWIP_TCP_SND_BUF_DEFAULT=5760`, `LWIP_MAX_SOCKETS=10` [S]; [E] |
| 4 | BT controller + Bluedroid host (not per link): controller task 3.5 KB (`esp_system/include/esp_task.h:40`), BTU 8 KB, BTC 3 KB (`CONFIG_BT_BTU_TASK_STACK_SIZE=8192`, `CONFIG_BT_BTC_TASK_STACK_SIZE=3072`), controller "1 KB … per connection" × 6 (`bt/controller/esp32/Kconfig.in:17-24`), Bluedroid queues and pools | 40 / 50 / 65 | [S] for the pieces. ESPHome docs: `use_psram` (moves Bluedroid allocations to PSRAM) "frees approximately 40 kB" [D: https://esphome.io/components/esp32_ble/]. Total [E]. |
| 5 | Per **active** GATT client link: Bluedroid per-link control blocks and GATTC service cache, ESPHome `BLEClient` service/characteristic objects, ACL/notification buffers in flight | 2 / 3.5 / 6 per link (**12 / 21 / 36 for 6**) | ESPHome: "Each connection slot consumes approximately 1KB of RAM … recommended not to exceed 5 connection slots" [D, esp32_ble page]; that is only the slot, already in row 4. [R]: syssi #622 shows about 14 KB more free when one of two clients (with its entities) was removed. [E] |
| 6 | ESPHome BLE event pool. It grows to peak and is reused: ≤ 87 × 84 B (`MAX_BLE_QUEUE_SIZE=88`, `esp32_ble/ble.h:35`; `sizeof(BLEEvent)=84` [M probe]). Plus heap copies of GATTC payloads > 44 B (`ble_event.h:71,272`). | 2 / 4 / 8 | [S]+[M]+[E] |
| 7 | `jk_bms_ble` per instance: frame buffer `std::vector<uint8_t>` (`jk_bms_ble.h:706`), "never grows beyond 300 bytes plus one notification and keeps its capacity" (`jk_bms_ble.cpp:994-995`), plus the command queue | 0.35 / 0.6 / 0.7 per BMS | [S] |
| 8 | Text sensor state strings (std::string on heap): 3 (V1), 18 (V2/V3), 84 (V4/V6/V10) | 0.05 / 0.07 / 0.12 each | [E]. Entity objects themselves are static (section 1). |
| 9a | MQTT (esp-mqtt): task stack 6 KB, in and out buffers 1 KB each, client, outbox, socket; plus ESPHome `publish_json` transients | 9 / 11 / 15 | `MQTT_TASK_STACK (6*1024)` and `MQTT_BUFFER_SIZE_BYTE 1024` in `mqtt/esp-mqtt/lib/include/mqtt_config.h:34-48` [S]. ESPHome does not set larger buffers and creates no extra task without `idf_send_async` (`mqtt_backend_esp32.cpp:82-90`) [S]. |
| 9b | Native API, 1 Noise client (bridge): `APINoiseFrameHelper` 96 B, `APIConnection` 48 B [M probe], 2 noise-c cipher states, a transient handshake state, rx buffer (≤ largest received message, max 32 KiB, `api_frame_helper.h:31`), batch buffer ≤ 1,390 B (`api_connection.h:728`), deferred batch at 8 B per queued state (`api_deferred_batch.h:20-27`), TCP send queue ≤ 5,760 B. Initial entity sync is chunked at 34 items (`api_connection.h:48`, `api_connection.cpp:437-443`), so 996 entities do not need one large block. `MAX_API_CONNECTIONS=5` by default [M defines.h]. | 4 / 7 / 12 (×2 if HA also connects) | [S]+[E] |
| 10 | Custom read-only page (`web_server_base` + handler, HTML in flash): httpd task stack 4,512 B (`web_server_idf/web_server_idf.cpp:163`), session/socket, response chunks. HIGH = `/bms.json` built as one std::string (6 × about 170 fields ≈ 15–20 KB **contiguous**). | 6 / 8 / 25 | [S]+[E] |
| 10b | Stock `web_server` (V6): the same httpd plus an SSE stream that pushes all ~1,000 entity states per client | 8 / 15 / 30 | [R] syssi #622: opening the web page visibly dips the heap. [E] |

**Calibration check [R]:** the model was checked against https://github.com/syssi/esphome-jk-bms/issues/622 (ESPHome 2024.10, esp-idf, Ethernet LAN8720 instead of Wi-Fi, MQTT, `debug`):
- 1 BLE client, no jk entities: **132 KB free, largest block ~90 KB**.
- 1 client with entities: 114 KB / 64 KB.
- 2 clients (subset of entities): 102 KB / 60 KB, then 97 KB / 55 KB after adding 24 sensors, with reboots.

The model's V1-like case gives about 101 KB of byte heap, plus 24 KB IRAM heap, so about 125 KB "debug free". That is within about 5% of the 132 KB anchor.

Also https://github.com/syssi/esphome-jk-bms/issues/437 (2024-01): 2 BMS, many sensors and MQTT on a non-PSRAM ESP32, about **20 KB free heap, crashes every 5–20 min**.

## 4. Summary: available heap per variant

Free heap = heap at boot − runtime. The cost columns are runtime totals. The free columns run **pessimistic / expected / optimistic**: pessimistic subtracts the HIGH costs, optimistic subtracts the LOW costs. This is byte-addressable DRAM only; debug "free" will show about 24 KB more.

| Variant | Static DRAM [M] | Heap at boot, KB [S+M] | Runtime cost LOW / EXP / HIGH, KB [S/D/R/E] | **Free heap, KB (pess. / exp. / opt.)** | Verdict |
|---|---|---|---|---|---|
| V1 1 BMS, 15 ent, MQTT | 70,372 | 233.0 | 102 / 132 / 181 | **52 / 101 / 132** | fits comfortably |
| V2 6 BMS, 72 ent, MQTT | 82,260 | 221.4 | 117 / 157 / 219 | **2 / 65 / 104** | fits, moderate margin |
| V3 6 BMS, 72 ent, API | 75,988 | 227.5 | 112 / 153 / 216 | **11 / 75 / 116** | fits (best 6-BMS option measured) |
| V10 6 BMS, 648 telemetry ent, API | 95,716 | 208.3 | 115 / 157 / 224 | **−16 / 51 / 93** | tight |
| **V4 6 BMS, 996 ent, API** | 120,708 | 183.9 | 115 / 157 / 224 | **−40 / 26 / 69** | **unlikely to be stable**; 3.9 KB from the link wall |
| V4 + custom page | ~121,000 | 183.6 | 121 / 165 / 249 | **−66 / 18 / 62** | unlikely |
| V6 V4 + stock web_server | 120,988 | 183.6 | 123 / 172 / 254 | **−71 / 11 / 60** | unlikely |
| V5 V4 + MQTT / V7 full + MQTT only | overflow +42.5 KB | n/a | n/a | **does not link** [M] | impossible |
| V9 telemetry + MQTT | overflow +3.5 KB | n/a | n/a | **does not link** [M] | impossible as built |

The calculator is in `scratchpad/tools/budget.py`. The pessimistic column stacks every HIGH at once, which is deliberately unlikely. EXPECTED is the planning number.

## 5. Margin needed for stable operation

No vendor document gives a single "minimum free heap" number. The IDF Wi-Fi guide only warns that running out of heap causes undefined behaviour [D, wifi.html "Wi-Fi Buffer Usage"]. Transient needs on top of steady state, from source [S] and estimate [E]:
- **OTA:** 1,040 B receive buffer (`esphome/ota/ota_esphome.h:306`), plus a TCP window of up to 5,760 B, plus esp_ota and flash ops. Roughly 8–10 KB [E].
- **API (re)connect:** Noise handshake state plus 2 cipher states, socket and PCB, about 3–5 KB [E]. Initial sync is chunked, so no large block is needed [S].
- **Wi-Fi bursts:** each dynamic RX/TX buffer is about 1.6 KB **contiguous**, up to 32 + 32 in flight [D].
- **BLE reconnect storm:** if all 6 links drop together (BMS reboot, RF), GATT caches, service objects and discovery are re-allocated. That is about 6 × 2–4 KB plus event-pool peaks [E].
- MQTT is TCP only, with no TLS (a TLS handshake would need about 30–40 KB more and is out of scope).

**Recommended acceptance thresholds** [E, anchored on the reports in section 3]:

| Metric | Threshold |
|---|---|
| Steady-state `free` (byte heap) | **≥ 40 KB**, which is about ≥ 64 KB on debug "free" |
| `min_free` (low watermark since boot) after 24 h incl. 1 OTA, 1 bridge reconnect and a forced 6-link reconnect | **≥ 25 KB** |
| `block` (largest free block) | **≥ 16 KB**, never trending down |

The syssi #622 data shows that ~100 KB free / 60 KB block can still crash when the heap trends down. The trend and `min_free` matter more than one snapshot [R].

By these thresholds: V1, V2 and V3 pass on EXPECTED. V10 is borderline. V4, V4 + page and V6 fail on EXPECTED.

## 6. Verdict and the knobs that help most

### Verdict

- **6 BMS on one WROOM without PSRAM:** feasible only with a **trimmed entity set and the native API (no MQTT)**, i.e. V3 or a little larger. Expected about 75 KB free.
- **"All fields" (V4):** links but is expected to leave about 26 KB of byte heap, below the margin. Its static region is full (3.9 KB left), so a custom page with any static buffers may not even link.
- **All fields + MQTT:** impossible (link overflow of 42.5 KB, measured).

### Knobs, ranked by measured or estimated saving

1. **Drop MQTT, use the API** (option A of the design). Static −6.3 KB at 72 entities, −46.4 KB at 996 entities [M]; runtime about −4 KB [S/E]. **Required** for anything above about 600 entities.
2. **Trim entities.** All costs are static, measured per type (section 1), plus about 4 B registry each:
   - All numbers, switches and selects: −25.0 KB [M].
   - `cell_resistance_1..24` × 6 (144 sensors): about −4.6 KB.
   - Cell voltage and resistance 17–24 on 16S packs (96 sensors): about −3.1 KB.
   - Text sensors: 44 B static + about 50–120 B heap each, so they are the costliest read-only entities.
   - `internal: true` saves **no** RAM: objects still exist, and with MQTT the MQTT component is still created [M]. It only cuts API traffic.
3. **Disable mDNS** (`mdns: disabled: true`; the bridge connects by IP): mDNS task 4 KB stack + data, plus 2 KB static (`libespressif__mdns.a` .bss 2,006 B [M]). About −6 to −8 KB [S/E].
4. **Cap API clients** (`api: max_connections: 2`, default 5 [M]). This bounds the worst case at about 7 KB per extra client [E].
5. **Wi-Fi buffers** via `sdkconfig_options`:
   - `CONFIG_ESP_WIFI_STATIC_RX_BUFFER_NUM: 6` saves 6.4 KB permanently [D, IDF Wi-Fi guide: "10 to 6 … save 6400 bytes"; do not go below 6 with AMPDU].
   - `CONFIG_ESP_WIFI_DYNAMIC_RX_BUFFER_NUM` / `DYNAMIC_TX_BUFFER_NUM: 16` caps bursts (peak −25 KB each in the worst case) at some throughput cost [D/E].
6. **`CONFIG_BT_BLE_DYNAMIC_ENV_MEMORY: y`** moves part of Bluedroid's ~12 KB static `.bss` to heap. IDF says this "does not necessarily reduce the peak memory usage" [D: https://docs.espressif.com/projects/esp-idf/en/v5.5/esp32/api-guides/performance/ram-usage.html]. It is only useful to get past the **link** wall (e.g. V9's 3.5 KB) [E].
7. **`esp_bt_controller_mem_release(ESP_BT_MODE_CLASSIC_BT)`**: **already done by ESPHome** (`esp32_ble/ble.cpp:331`), +15.4 KB already included above [S]. No further gain.
8. **NimBLE vs Bluedroid:** **not available** in ESPHome's `esp32_ble` on ESP32 (Bluedroid only, [S]). Espressif says NimBLE needs less heap [D: https://docs.espressif.com/projects/esp-idf/en/v5.5.6/esp32/api-guides/ble/overview.html]. User measurements range from 8.5 KB less to 6–7 KB *more* heap, depending on config [R: https://esp32.com/viewtopic.php?p=114383, https://esp32.com/viewtopic.php?p=127978]. Not worth a custom stack.
9. **Log level:** already `WARN`; BT logs are already off (`disable_bt_logs` defaults to true, `esp32_ble/__init__.py:377`). `logger: level: NONE` or `baud_rate: 0` saves about 1–3 KB [E].
10. **`throttle`** does not reduce RAM: the BMS pushes frames at 2 Hz regardless [R: syssi #750 maintainer comment]. It only reduces CPU and API traffic.
11. **`max_connections: 6`** exactly (not 9). Each spare slot costs 1 KB [D Kconfig].
12. **Architecture fallbacks** (largest effect):
    - An ESP32 with PSRAM plus `esp32_ble: use_psram: true` frees about 40 kB [D], and Wi-Fi/lwIP can use PSRAM (`CONFIG_SPIRAM_TRY_ALLOCATE_WIFI_LWIP`, set by ESPHome, `wifi/__init__.py:1034`).
    - Or **two WROOMs with 3 BMS each**: about −3 links (−10 KB) and half the entities per node [E].
    - Note: Bluedroid static `.bss` cannot go to PSRAM; entity objects stay static.

### Non-RAM risk (not budgeted)

Six links on one radio shared with Wi-Fi. ESPHome docs recommend ≤ 5 slots [D]. Controller scheduling refusals ("Rejected: Resources") were reported on C3 with fast connection intervals (https://github.com/esphome/esphome/issues/22859), and Wi-Fi/BLE coexistence instability was reported by the syssi maintainer (#437, #414) [R].

## 7. What must be measured on hardware

Use the V8 build (V4 + `debug`), or V3 + `debug` first.

```yaml
debug:
  update_interval: 10s
sensor:
  - platform: debug
    free: {name: heap free}           # MALLOC_CAP_INTERNAL: includes ~24 KB IRAM-only heap
    block: {name: heap max block}
    min_free: {name: heap min free}   # low watermark since boot
    fragmentation: {name: heap frag}
    loop_time: {name: loop time}
```

Add a one-shot lambda at boot and after step 6: `heap_caps_print_heap_info(MALLOC_CAP_8BIT)` and `heap_caps_get_free_size(MALLOC_CAP_8BIT)`. This separates the byte heap from IRAM and validates section 2's boot figure (expected heap at boot ≈ 308,988 − static, ±8 KB).

Procedure (set `ble_client: auto_connect: false` on all 6, enable them one by one):
1. Boot with Wi-Fi up and no links. Record free, block and min_free. This validates rows 1–4.
2. Enable link 1. Wait 60 s (settings + device-info frames received). Record. Repeat for links 2→6. **The per-link delta validates row 5 (expected 3.5 KB/link).**
3. Connect the bridge via aioesphomeapi with the key. Record the steady state and the transient during initial entity sync.
4. Load the custom page and poll `/bms.json` every 2 s for 5 min. Record block and min_free.
5. Run an OTA (with jk links suspended or not). Record min_free.
6. Force all 6 links to drop together (BMS BLE off or out of range), then reconnect. Record min_free.
7. Soak for 24–72 h. Log free, block and min_free trends and reset reasons (`debug` text sensor). **Pass criteria are in section 5.**

## Reproduction artefacts (scratchpad)

- Variant YAMLs: `/private/tmp/claude-501/-Users-basmeerman-Downloads-jkbms2mqtt/793ed914-5c4d-4ae1-adac-f239a2b310c3/scratchpad/esp-mem/cfg/v1.yaml … v10.yaml`, dummy `secrets.yaml`.
- Logs: `.../scratchpad/esp-mem/v*.log`; builds in `.../esp-mem/cfg/.esphome/build/<name>/build/` (`*.map`, `firmware.elf`, `sdkconfig.<name>`).
- Scripts: `.../scratchpad/tools/gen.py` (variants), `pstorage.py` (static objects by type), `sizeof_probe.py` (`sizeof` via xtensa compiler), `budget.py` (table).
