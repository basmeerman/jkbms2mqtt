# Research: one BLE central holding 6+ JK-BMS connections — who does it, does it work?

Date of research: 2026-12-16. Read-only desk research (GitHub via `gh`, ESPHome docs, forums via web search/fetch). No device on the owner's network was contacted.
Labels: **CONFIRMED** = report includes uptime/heap/duration numbers; **CLAIMED** = "works" with no data; **FAILED/ABANDONED**; **UNVERIFIED** = my inference or a source I could not fully check.

---

## 1. Short answer

- **I found no report, with evidence, of one ESP32 (any variant) holding six persistent `jk_bms_ble` connections and staying stable.** The highest persistent counts on a single ESP32 are:
  - 3 (Olimex ESP32-POE over Ethernet, JK v19, published as an upstream example; CLAIMED)
  - 3 on an ESP32-S3 (CLAIMED)
  - 4 on an ESP32-S3 (ran, but stability was never reported)
  - 4 on a plain ESP32 (FAILED, panic within minutes)
  - 4 JK-PB on an ESP32-S3 with PSRAM running custom NimBLE firmware: technically held, but internal RAM ran out and the BMSes misbehaved, so the author abandoned 24/7 holding.
- **The closest match to the owner's goal is "6 JK v19 batteries on 2× ESP32-S3 (3 each), ESPHome, working great"** (Macrisu, 2025-08). It is CLAIMED only, with no heap or uptime data.
- **The maintainer (syssi) repeatedly advises against it:** "The setup gets unreliable on high load / multiple devices. I recommend one BMS per ESP… most of the problems are caused by using WiFi and BLE in parallel" (#750, 2025-06). Of 3 BLE clients on one ESP32 he said "Crashs are very likely" (#406). The upstream 3-pack example itself says 3 BMS "pushes the ESP32 to its limits. Using Ethernet instead of Wi-Fi is recommended."
- **Hosts with many BMSes work by polling or rotating, not by holding 6+ links.** Examples:
  - 10 BMS polled one after another from a Pi 1B with batmon (~90 s per round; CLAIMED).
  - 16 JBD BMS on a Pi 4 with 5 adapters. Any 8 always work; with more than 8, one random BMS is always missing.
  - Round-robin ESPHome packages that cycle 2–5 JK BMSes through one connection.
- **What works best, ranked by evidence:**
  1. 2–3 persistent links per ESP32, preferably on Ethernet, with entities trimmed.
  2. Sequential round-robin on one ESP. Reliable but slow: about 5 min per BMS at 6× 60 s turns.
  3. A Pi/HA host with batmon on a good USB adapter, or ESPHome proxies with 3 slots each. Flakier for JK specifically, and the BlueZ issues are well documented.
- **For the owner's new Waveshare ESP32-S3-ETH (PSRAM, Ethernet):** this is the best-suited single-board hardware in any report I found, and every documented knob points the right way (`use_psram`, `max_connections` up to 9, Wi-Fi off). But **6 persistent links is untested territory**: ESPHome's own docs recommend not exceeding 5 connection slots. Plan a measured trial with a fallback (see §5).

---

## 2. Findings table

| # | Who / where (date) | Central device | Software | # BMS, mode | BMS model / FW | Data scope | Reported stability | Verdict |
|---|---|---|---|---|---|---|---|---|
| 1 | syssi, [esphome-jk-bms#152](https://github.com/syssi/esphome-jk-bms/issues/152) (2022-08) | ESP32 | ESPHome+syssi | Q: 4+ | – | – | ESPHome then hard-limited ble_client to 3 ("use additional ESP32 boards") | limit (historic) |
| 2 | Manu0171discord et al., [#189](https://github.com/syssi/esphome-jk-bms/issues/189) (2022-10) | ESP32 | ESPHome+syssi | 2 persistent | JK02 | – | ESPHome 2022.9.3 regression (both BMS showed same values); fixed in later ESPHome | regression, fixed |
| 3 | klugev303 / syssi, [#406](https://github.com/syssi/esphome-jk-bms/issues/406) (2024-01) | ESP32 | ESPHome+syssi | 3 planned | JK-BD6A20S10P | – | syssi: 3 ble_clients "Crashs are very likely"; 3 UARTs "should be rock solid" | maintainer advice |
| 4 | octane321, [#437](https://github.com/syssi/esphome-jk-bms/issues/437) (2024-01) | ESP32 dev (no PSRAM); tried ARCELI ESP32-WROVER | ESPHome+syssi, MQTT | 2 persistent (goal 3) | JK (n/a) | "all relevant sensors" | Crash every 5–20 min, **~21 kB free heap**. A WROVER build gave **~60 kB free heap**, "rock solid over 8h", but the user couldn't reproduce the build settings | FAILED (WROOM); CONFIRMED-ish 8 h (WROVER, irreproducible) |
| 5 | DutchKillerbee, same thread [#437](https://github.com/syssi/esphome-jk-bms/issues/437) (2024-02) | Wemos S3-mini | ESPHome (heltec_balancer_ble) | 2 persistent, throttles 3 s/5 s | NEEY balancer (not JK) | – | >24 h constant data | CONFIRMED (24 h), not JK |
| 6 | octane321, [discussion #469](https://github.com/syssi/esphome-jk-bms/discussions/469) (2024-03) | ESP32 | ESPHome+syssi | 2 "kinda stable"; 3 "no chance" | JK | full sensors | Built a master ESP aggregating per-BMS ESPs over MQTT/CAN | FAILED at 3 |
| 7 | luckylinux / jogybaer0815, [#414](https://github.com/syssi/esphome-jk-bms/issues/414) (2024-01..03) | 5× ESP32 (1 per BMS) | ESPHome+syssi, MQTT | 5 BMS, 1 per ESP | JK | – | Wi-Fi/BLE interference; lowering `wifi: output_power: 8.5` helped; ESP placed on top of BMS | CLAIMED (1:1) |
| 8 | ecornwell01, [discussion #533](https://github.com/syssi/esphome-jk-bms/discussions/533) (2024-07) | ESP32 | ESPHome+syssi | 4 (6 planned) | **JK-PB2A16S20P** | – | Hit "ble_client supports a maximum of 3 entries"; switched to RS485 | ABANDONED BLE |
| 9 | peff74, [#622](https://github.com/syssi/esphome-jk-bms/issues/622) (2024-10..12) | WT32-ETH01 (**Ethernet LAN8720**, no PSRAM) | ESPHome+syssi, MQTT, web_server | 2 persistent | JK02_32S | full + 24 cell-resistance sensors | Several reboots/day. After trimming: **~100–114 kB free heap**. Stable once the 24 cell_resistance sensors were removed. Still crashed whenever MQTT was unreachable | FAILED full / CLAIMED stable trimmed |
| 10 | trung729, [#632](https://github.com/syssi/esphome-jk-bms/issues/632) / [#642](https://github.com/syssi/esphome-jk-bms/issues/642) (2024-12..2025-02) | **ESP32-S3** devkitc-1 (Wi-Fi) | ESPHome+syssi (v14-multiple) → later YamBMS | **4 persistent ble_clients** | JK (2× C8:47, 2× 98:DA MACs) | full incl. 16 cell resistances each | All 4 delivered data; the thread was about missing entities. No heap/uptime numbers; user moved to YamBMS | CLAIMED/partial |
| 11 | EasilyBoredEngineer, [#659](https://github.com/syssi/esphome-jk-bms/issues/659) (2025-01) | ESP32 (Wi-Fi) | ESPHome+syssi | 3 ble_clients (1 JK + 2 other ESPs) | JK | – | Out-of-memory crashes "minute by minute". After syssi's notification-unregister fix (commit 90c7a0f): "24 h…48 h no throttle, zero crashes", "5 days". Kappa71: **PB2A16S20P FW 15.38 disconnects exactly every 5 h** | CONFIRMED (5 days, 1 JK) |
| 12 | TheSmartGerman, [discussion #695](https://github.com/syssi/esphome-jk-bms/discussions/695) (2025-03) | ESP32 devkit (WROOM) | ESPHome+syssi | **4 persistent** | JK-PB | reduced (charge/discharge/balance) | Online "a few minutes", then panic `assert failed: tlsf_free` → reboot | FAILED |
| 13 | RaW79, [#750](https://github.com/syssi/esphome-jk-bms/issues/750) (2025-06) | **ESP32-S3** (Wi-Fi) | ESPHome+syssi, MQTT | 2 persistent | **JK-PB2A16S20P v19 + v15** | full | "not very reliable over some time and my ESP32-S3 is dropped". syssi: "recommend one BMS per ESP", Ethernet helps | FAILED (2 on S3/Wi-Fi) |
| 14 | pos-ei-don, [#789](https://github.com/syssi/esphome-jk-bms/issues/789) (2025-07..08) | ESP32 (Wi-Fi, api + web_server) | ESPHome+syssi | **4 simultaneous** (of ~5 BMS) | JK02_32S | full + alarm lambdas | BMS beeps every ~5 s, meaning a reconnect every ~5 s. syssi: "the 4 connection cannot be maintained properly". User considered hourly reads instead | FAILED |
| 15 | Macrisu, same thread [#789](https://github.com/syssi/esphome-jk-bms/issues/789#issuecomment) (2025-08-06) | **ESP32-S3** | ESPHome+syssi | 3 persistent | JK v19.05 | – | "ESP32 will not work well with 2 BMS's. ESP32 S3 is working well with 3 BMS from my tests." | CLAIMED |
| 16 | Macrisu, [batmon-ha#305](https://github.com/fl4p/batmon-ha/issues/305) (2025-07..08) | RPi 5 + 2 USB CSR8510 dongles → **2× ESP32-S3** | batmon-ha → ESPHome+syssi | 5 → **6 batteries over 2 ESP32-S3 (3 each)** | JK v19.05 | – | batmon on the Pi failed ("device not found"). "I've moved to esphome with 2 x esp32 s3 is working great for 6 batteries." | **CLAIMED, closest to owner's goal** |
| 17 | vejvik, [#856](https://github.com/syssi/esphome-jk-bms/issues/856) (2025-11) | **ESP32-S3-WROOM-2 N32R16V (16 MB PSRAM)** | ESPHome+syssi | 2, **rotating** (connect BMS0 20 s, disconnect, BMS1 20 s) | JK v15 | – | "working fine now"; stable only after switching to rotation | CLAIMED (rotation) |
| 18 | danielschramm, [#882](https://github.com/syssi/esphome-jk-bms/issues/882) + [PR #890](https://github.com/syssi/esphome-jk-bms/pull/890) → [`esp32-ble-v19-3pack-olimex-poe-example.yaml`](https://github.com/syssi/esphome-jk-bms/blob/main/esp32-ble-v19-3pack-olimex-poe-example.yaml) (2026-03..05) | **Olimex ESP32-POE(-ISO), Ethernet LAN8720**, no PSRAM | ESPHome+syssi, api | **3 persistent** + virtual aggregate device | JK v19.27 (Gobel) | very large (full + aggregates), `loop_task_stack_size: 32768` | "works against V19.27". The example header: "3 BMS … pushes the ESP32 to its limits. Using Ethernet … recommended." No heap/uptime published | CLAIMED (maintainer-merged) |
| 19 | ausloki, [discussion #1186](https://github.com/syssi/esphome-jk-bms/discussions/1186) (2026-12-15) | ESP32-P4 PoE (custom HW) | own project | max 3 | JK | – | "could only do a max 3 BMS's on the one device before i hit queuing issues" | limit at 3 |
| 20 | yermolaevgena-maker, same [#1186](https://github.com/syssi/esphome-jk-bms/discussions/1186) (2026-12-15) | Waveshare ESP32-S3-RS485-CAN (Wi-Fi) | ESPHome+syssi | 4, **carousel** (40 s slot each, 160 s cycle) | JK 8S (JK02_24S) | aggregate → Pylontech CAN | Not yet tested; reviewer warns that cycling every 40 s wastes the first seconds on device-info/settings frames | UNTESTED |
| 21 | davidkirberich, [esphome-jkbms-ble-round-robin](https://github.com/davidkirberich/esphome-jkbms-ble-round-robin) (2026-10) | ESP32 (IDF) | ESPHome package on top of syssi | 2–5, **one link at a time** (60–90 s turns) | JK | full | Written "for installations where concurrent BLE connections are unreliable". Sets `max_connections` = list length because "even disabled configured BLE clients consume reserved slots". Author: "not proof of … long-term stability" | CLAIMED (rotation) |
| 22 | svwhisper, [jk-ble-tunnel](https://github.com/svwhisper/jk-ble-tunnel) SESSION_NOTES (2026-08..12) | **ESP32-S3 with PSRAM**, custom ESP-IDF 5.2 + NimBLE | custom | **4 persistent** ("Node A… holding all four bank links") | **JK-PB2A16S20P FW 19.31** | cells + wire resistance → MQTT | Internal-RAM starvation: `imin` hit **23 bytes** with BLE armed. Fixed by moving the NimBLE heap to PSRAM → ifree ≈100 K, imin ≈95 K. But the BMS modules sleep their BLE ~25 s after the last command ("stay-awake latch… flaky per-session"). "Owner found the garage beeping and direct connections blocked". Suspects the hours-held links crash-looped the JK aux CPU. **Abandoned 24/7 hold → "ZERO links at idle", demand-only**, plus a nightly reboot | ABANDONED persistent (with numbers) |
| 23 | jdpmendes, [batmon-ha#370](https://github.com/fl4p/batmon-ha/issues/370) (2026-05) | RPi 4 onboard BT | batmon-ha (bleak), keep_alive | 3 persistent | JK v15 (jk_32s) | – | "After some hours, Batmon loses connection to at least one", only a Pi reboot recovers | FAILED (later fixed in batmon per maintainer) |
| 24 | rysiulg, same [#370](https://github.com/fl4p/batmon-ha/issues/370) (2026-06) | RPi 5 onboard BT | batmon-ha (bluek → bumble) | 4 persistent | JK 19.27 | – | bumble "stopped working after some time 2-3 hours". Maintainer later closed: "batmon side is done and shipped" | FAILED → fix claimed |
| 25 | kruisdraad / burtonrosenberger, [batmon-ha#261](https://github.com/fl4p/batmon-ha/issues/261) (2024-10..2025-01) | RPi/HA host | batmon-ha | 3 (keep_alive) / 4 (60 s polling, non-concurrent) | JK v15 | – | 3 "working fine", but a restart leaves a stale session: "JK-BMS only allows 1 connection at a time". 4 JK fine with sample period 60 s and no keep_alive | CLAIMED |
| 26 | Alexs-B-b, [batmon-ha#391](https://github.com/fl4p/batmon-ha/issues/391) (2026-07..08) | HA host onboard UART BT → 1 ESPHome proxy per BMS | batmon-ha | 2 | JK | 1 s sampling | Maintainer: "onboard UART controller being overloaded by two simultaneous BLE connections plus repeated scans". Even after moving to one proxy per BMS, "the program is hanging again" (Aug) | FAILED |
| 27 | ISanteiI, [batmon-ha#327](https://github.com/fl4p/batmon-ha/issues/327) (2025-10) | RPi 4b, 5 BT adapters | batmon-ha, keep_alive + concurrent | 16 | **JBD (not JK)** | – | "Any 8 BMSs always work… If there are more than 8, 1 or 2 will always be unavailable" | partial; limit ~8 on that setup |
| 28 | d_ferdi, [Victron community](https://community.victronenergy.com/t/jk-bms-mit-einem-linux-system-ueber-bluetooth-abrufen-hier-ist-eine-loesung-dafuer/60906) (2026-07) | Raspberry Pi 1B + BT adapter | batmon-based script via cron, MQTT | **10, sequential** (~90 s per round) | BMS (JK-related; not stated that all 10 are JK) | – | No stability numbers; "error messages can be ignored" | CLAIMED (polling) |
| 29 | Sage222, [BMS_BLE-HA#903](https://github.com/patman15/BMS_BLE-HA/issues/903) (2026-12) | ESP32-C5 ESPHome bluetooth_proxy | HA + BMS_BLE-HA | 4 persistent | HumsiENK (not JK) | – | Stuck at 3 until adding `CONFIG_BT_LE_MAX_CONNECTIONS: "4"` and `CONFIG_BT_ACL_CONNECTIONS: "4"` (NimBLE-based C5) | works at 4 (no long-term data) |
| 30 | akkudoktor.net forum ([thread](https://akkudoktor.net/t/jk-bms-esphome-jk-bms-home-assistant-dashboard/6480)), via search summary | ESP32 | ESPHome+syssi | 2 | JK | – | "2 JK stabil an einem ESP per BT"; others say "max. 3 BMS über Bluetooth" | CLAIMED (UNVERIFIED: read through search summaries, not the full thread) |
| 31 | bastelix-lab blog ([link](https://bastelix-lab.com/en/blog/jk-bms-dashboard-multi-bms)) (2026-04) | ESP32-S3 DevKitC N16R8 | ESPHome+syssi, MQTT | 2 persistent | JK-B2A8S20P-HC | dashboard | No numbers | CLAIMED |
| 32 | waldmaus, [akkudoktor](https://akkudoktor.net/t/jk-bms-pb2a16s20p-ble-zu-mqtt-esp32-pio/26307) / [GitHub](https://github.com/Waldmensch1/JK-PB2A16S20P_BLE_MQTT_ESP32_PIO) (2025-02) | ESP32 (PlatformIO) | custom | 1 per ESP | JK-PB2A16S20P | – | BMS drops BLE client after exactly 5 h; worked around with an hourly "info" request | 1:1 |

Not found or not verifiable:
- **Solar Assistant:** no data found.
- **dbus-serialbattery `jkbms_ble`:** only a 3-battery config example and generic "Bluetooth … still not stable on some systems" notes; no multi-JK BLE field reports found.
- **diysolarforum, tweakers, reddit:** searches returned nothing usable for 4+ JK on one BLE central.

---

## 3. Patterns: what limits people hit

1. **Connection slots, configured.** ESPHome used to hard-cap `ble_client` at 3. Since ESPHome PR [#7088](https://github.com/esphome/esphome/pull/7088) (2024-09) and [#8303](https://github.com/esphome/esphome/pull/8303) (2025-04), `esp32_ble: max_connections` is configurable on ESP-IDF from 1 to 9. It defaults to 3 and is auto-raised to the number of clients. [ESPHome docs](https://esphome.io/components/esp32_ble/): "Each connection slot consumes approximately 1KB of RAM… recommended not to exceed 5 connection slots… Total BLE instances (ADV/SCAN + connections) is limited to 10 on ESP32-C3/S3." The `ble_client` docs page still says "A maximum of three devices" (outdated). On NimBLE chips (C5/C6), extra sdkconfig was needed (#29 above).
2. **Heap, not slots, is the real wall on a WROOM.** Every failure report with numbers is about RAM: ~21 kB free → crash (#4), `tlsf_free` panic at 4 BMS (#12), OOM in `Scheduler::set_timeout` from `jk_bms_ble::publish_state_` (#11), internal-RAM minimum of 23 bytes on a 4-link S3 until the BLE heap moved to PSRAM (#22). syssi: "expensive BLE reconnects… this code path requires too much (dynamic) memory" (#659). Entity count matters: removing the 24 cell-resistance sensors fixed #9. Throttle does not reduce BLE traffic, since the BMS pushes a frame every 0.5 s regardless, so it only saves publish work (#750).
3. **Wi-Fi + BLE coexistence on one radio.** syssi: "most of the problems are caused by using WiFi and BLE in parallel" (#750, #437). Lowering Wi-Fi TX power helped in #7. The maintainer-merged 3-pack example and ESPHome's proxy docs both recommend Ethernet ("Ethernet-based proxies can generally handle 4 slots reliably").
4. **The JK BMS side.** The BMS allows **one BLE central at a time**: the phone app is locked out while it is held, and a stale session blocks reconnects after the host restarts (#25). PB-series reports:
   - disconnects every 5 h (FW 15.38, #11; 5 h also in #32)
   - BLE sleep/"latch" behaviour on FW 19.31, plus beeping, and a suspected aux-CPU crash-loop under 24/7 hold (#22)
   - every connection setup writes commands that the BMS acknowledges with a beep, so an unstable link turns into constant beeping (#14)

   Rotation schemes multiply these handshakes. 6 BMS at 60 s turns means ~1,440 connects per BMS per day.
5. **Linux/BlueZ hosts.** Onboard Pi controllers (Cypress UART) overload with 2–3 links plus scanning (#26, #23). `org.bluez.Error.InProgress` appears when connects race scans. Practical ceilings seen: ~8 links across 5 adapters (#27), ~3–4 per onboard controller. batmon now offers `bumble` (a dedicated adapter, "most reliable with many BMS") and `bluek`. I did **not** find a primary source for "BlueZ ~7 per adapter"; treat it as UNVERIFIED folklore (it is adapter firmware-dependent).
6. **ESPHome bluetooth_proxy path.** 3 slots by default, max 9 on ESP32 ("recommended not to exceed 5"). A stock proxy serves one API client, so HA and batmon can't share it (batmon README). BMS_BLE-HA keeps permanent connections by default and adds no limit of its own ([#602](https://github.com/patman15/BMS_BLE-HA/issues/602)). No report found of 6 JK through one proxy.

---

## 4. Options for the owner (6× JK-PB2A16S20P, HW V15A, FW V15.41)

| Option | Evidence for | Evidence against | Assessment |
|---|---|---|---|
| **A. One LOLIN D32 (WROOM, no PSRAM), 6 persistent** | none | #4, #12, #14 fail at 2–4 on WROOM; syssi "crashes very likely" at 3; the owner's own compile-based RAM budget is tight | **Not recommended.** No precedent above 3; failures with numbers at 4 |
| **B. One LOLIN D32, round-robin (1 link at a time)** | #17, #21 (rotation chosen *because* concurrent was unreliable); #28 (10 BMS sequential on a Pi) | Slow (6 × 60–90 s turns ≈ 6–9 min per BMS); many connects means many BMS beeps/handshakes; settings/device-info frames re-sent per connect | Works for monitoring-only, low refresh. Lowest RAM |
| **C. ESP32 with PSRAM (WROVER / S3-R8), 6 persistent** | #4 WROVER heap 21 → 60 kB; #22 S3+PSRAM got imin ≈95 K after moving the BLE heap to PSRAM; ESPHome `esp32_ble: use_psram` (~40 kB freed per docs); #15 S3 3 BMS "working well"; #10 S3 4 BMS ran | No report of 5–6 persistent on any ESP. #13 S3 failed with 2 on Wi-Fi. #22 abandoned persistent for BMS-side reasons | Plausible, unproven. See §5 |
| **D. Two ESP32-S3 (or two Ethernet boards), 3 BMS each** | #16 "2 x esp32 s3 working great for 6 batteries" (JK v19); #18 3-pack on Olimex Ethernet is a maintainer-merged example | Both CLAIMED only; 3 is already called "the limit" | **Best-evidenced way to get 6 persistent** |
| **E. Pi / HA host + batmon-ha** | #25 3–4 JK fine at 60 s polling; #28 10 sequential; #27 8 links across adapters (JBD) | #23, #24, #26 onboard-BT failures after hours with 2–4 JK; needs a good USB adapter (and `bumble` on a dedicated adapter); stale-session issue | Feasible with polling + a dedicated USB adapter; persistent 6 on one adapter unproven |
| **F. ESPHome bluetooth_proxies + HA integration (BMS_BLE-HA or batmon `ble_stack: esphome`)** | Proxy docs: 3 slots on Wi-Fi, 4 on Ethernet "reliably"; #29 got 4 (non-JK) | Need 2 proxies for 6 persistent; HA/batmon can't share one stock proxy; BMS_BLE-HA is read-only (fits a read-only design); #26 still hung | Equivalent to D but with the logic on the host |
| **G. Wired RS485 instead (for completeness)** | syssi: "3 different hardware UARTs… should be rock solid"; several users (#8, #882 iamvlanone) moved to RS485 | – | Out of scope for the BLE question, but it is where many multi-BMS users ended up |

---

## 5. Fit for ESP32-S3-ETH (Waveshare SKU 28771: ESP32-S3R8, 8 MB octal PSRAM, 16 MB flash, W5500 SPI Ethernet)

**What favours it (documented):**
- **PSRAM for the BT stack.** `esp32_ble: use_psram: true` moves Bluetooth stack buffers to PSRAM, "freeing approximately 40 kB" (ESPHome docs; requires the `psram:` component, octal mode for S3R8). The only numeric multi-link S3 report (#22) shows internal RAM was the killer: imin 23 B. Moving the BLE heap to PSRAM was what made 4 links survivable (ifree ≈100 K).
- **Slots.** `max_connections: 6` is within ESPHome's 1–9 range. The S3 cap of 10 BLE "instances" (ADV/SCAN + connections) leaves room for 6 links + scanning. It is above ESPHome's "≤5" recommendation, so this setup is past what ESPHome documents as safe.
- **Wi-Fi off.** This removes the coexistence factor syssi blames most (#750, #437). Ethernet-based setups are what the maintainer-merged 3-pack example (#18) and ESPHome's proxy docs recommend.
- **S3 track record.** It is the only variant with claims at 3 (#15) and 4 (#10), plus 6 across two boards (#16).

**Unknowns / risks:**
- **No one has reported 5–6 persistent `jk_bms_ble` links on any board, S3 included.** Six would be new territory.
- **W5500 is SPI-attached (interrupt + SPI driver on the CPU), not RMII like the LAN8720 boards in #9/#18.** I found no report of W5500 + `ble_client` stability. The only W5500+BLE data is Seeed XIAO-S3 W5500 boards: an early hardware batch had BLE/Wi-Fi coexistence RF problems, and active GATT was "unstable" until a board revision/INT-pin fix ([HA community](https://community.home-assistant.io/t/great-esp32-board-for-an-esphome-bluetooth-proxy/916767/22), [Seeed wiki](https://wiki.seeedstudio.com/esphome_xiao_w5500_ethernet_adapter/)). That is board-specific, but it means W5500 boards are not automatically equal to the Olimex/LAN8720 evidence. **Waveshare-specific behaviour: UNVERIFIED.**
- **BMS-side behaviour is independent of the ESP:**
  - 5-hour disconnects on PB FW 15.38 (#11)
  - single-central lock (no phone app while held)
  - beeps per connect

  The sleep/aux-CPU crash finding in #22 was on FW 19.31 with a custom client that did GATT keepalive reads. Whether FW V15.41 under the syssi client behaves the same is UNVERIFIED. syssi runs JK over BLE "for months" with 1 link, and stability on PB V15 with 1–2 links is reported in several threads.
- **Large entity counts.** The 3-pack example already needed `loop_task_stack_size: 32768` (#18). 6× the full JK02_32S entity set means more API traffic and heap churn.

**Suggested test plan** (derived from the evidence; not itself evidenced):
1. ESP-IDF framework, `psram:` (octal), `esp32_ble: use_psram: true, max_connections: 6`, `esp32_ble_tracker: scan_parameters: active: false`, no `wifi:`, `ethernet: type: W5500`, logger `WARN`, no `web_server`.
2. Trim entities hard: drop cell resistances (fixed #9), settings numbers/switches if read-only, and per-cell values if not needed. Keep `throttle` ≥5 s.
3. Add the `debug` component and track free internal heap (`heap_caps_get_free_size(MALLOC_CAP_INTERNAL)`), min free, largest block, uptime, and per-BMS `online_status` / reconnect counts. #659 shows reconnects are the expensive path, so watch heap at reconnect time, especially around the 5-h BMS drops.
4. Scale 3 → 4 → 5 → 6 links, each soaking 24–72 h. Pass criteria: no reboots, internal-heap minimum stays well above the reconnect cost, and no periodic BMS beeping (beeping means reconnect loops, #14).
5. **Fallback 1:** split into 2 groups of 3 on the same board, rotating group-wise (e.g. davidkirberich's round-robin pattern, extended to pairs/triples), keeping `max_connections` at 6 because disabled clients still reserve slots.
6. **Fallback 2 (best-evidenced):** a second ESP32 board, 3 BMS each (#16, #18).

---

## Sources (primary)
- syssi/esphome-jk-bms issues: [#152](https://github.com/syssi/esphome-jk-bms/issues/152), [#189](https://github.com/syssi/esphome-jk-bms/issues/189), [#406](https://github.com/syssi/esphome-jk-bms/issues/406), [#414](https://github.com/syssi/esphome-jk-bms/issues/414), [#437](https://github.com/syssi/esphome-jk-bms/issues/437), [#622](https://github.com/syssi/esphome-jk-bms/issues/622), [#632](https://github.com/syssi/esphome-jk-bms/issues/632), [#642](https://github.com/syssi/esphome-jk-bms/issues/642), [#659](https://github.com/syssi/esphome-jk-bms/issues/659), [#750](https://github.com/syssi/esphome-jk-bms/issues/750), [#789](https://github.com/syssi/esphome-jk-bms/issues/789), [#856](https://github.com/syssi/esphome-jk-bms/issues/856), [#882](https://github.com/syssi/esphome-jk-bms/issues/882), [PR #890](https://github.com/syssi/esphome-jk-bms/pull/890)
- syssi discussions: [#469](https://github.com/syssi/esphome-jk-bms/discussions/469), [#533](https://github.com/syssi/esphome-jk-bms/discussions/533), [#695](https://github.com/syssi/esphome-jk-bms/discussions/695), [#1186](https://github.com/syssi/esphome-jk-bms/discussions/1186)
- Example config: [esp32-ble-v19-3pack-olimex-poe-example.yaml](https://github.com/syssi/esphome-jk-bms/blob/main/esp32-ble-v19-3pack-olimex-poe-example.yaml), [esp32-ble-v14-example-multiple-devices.yaml](https://github.com/syssi/esphome-jk-bms/blob/main/esp32-ble-v14-example-multiple-devices.yaml)
- ESPHome: [esp32_ble](https://esphome.io/components/esp32_ble/), [ble_client](https://esphome.io/components/ble_client/), [bluetooth_proxy](https://esphome.io/components/bluetooth_proxy/), [PR #7088](https://github.com/esphome/esphome/pull/7088), [PR #8303](https://github.com/esphome/esphome/pull/8303)
- batmon-ha: [README](https://github.com/fl4p/batmon-ha), issues [#261](https://github.com/fl4p/batmon-ha/issues/261), [#305](https://github.com/fl4p/batmon-ha/issues/305), [#327](https://github.com/fl4p/batmon-ha/issues/327), [#370](https://github.com/fl4p/batmon-ha/issues/370), [#391](https://github.com/fl4p/batmon-ha/issues/391); [nimble-ble-proxy-esphome](https://github.com/fl4p/nimble-ble-proxy-esphome) (2 links without PSRAM, up to 4 with PSRAM)
- BMS_BLE-HA: [README](https://github.com/patman15/BMS_BLE-HA), [#602](https://github.com/patman15/BMS_BLE-HA/issues/602), [#881](https://github.com/patman15/BMS_BLE-HA/issues/881), [#903](https://github.com/patman15/BMS_BLE-HA/issues/903)
- Other: [davidkirberich/esphome-jkbms-ble-round-robin](https://github.com/davidkirberich/esphome-jkbms-ble-round-robin), [svwhisper/jk-ble-tunnel](https://github.com/svwhisper/jk-ble-tunnel) (SESSION_NOTES.md), [Victron community d_ferdi](https://community.victronenergy.com/t/jk-bms-mit-einem-linux-system-ueber-bluetooth-abrufen-hier-ist-eine-loesung-dafuer/60906), [Waldmensch1 PB BLE→MQTT](https://github.com/Waldmensch1/JK-PB2A16S20P_BLE_MQTT_ESP32_PIO), [bastelix-lab](https://bastelix-lab.com/en/blog/jk-bms-dashboard-multi-bms), [HA community W5500 proxy thread](https://community.home-assistant.io/t/great-esp32-board-for-an-esphome-bluetooth-proxy/916767/22)
