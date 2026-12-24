# Research: RCVTime/RFVTime RS485 address, and the JK BLE settings password

Read-only research, 2026-12-15. Repo read at worktree HEAD `5ef12acc` (`jkbms2mqtt/`).
Evidence levels used: **HW-capture** (owner's hardware dump in repo), **HW-ext** (third party states it was checked on a device), **impl** (working implementation in code), **spec** (JK PDF only), **assumption**.

Pinned external sources:
- syssi/esphome-jk-bms @ `aeb83c249c54bd10434fc01a78d9753d385c9d04` (2026-12-14)
- thebitrock/jkbms @ `c71a2f97a1c0aa58c11ecc2b75d77a30e891a122` (checked on JK-PB2A16S20P **hw 19A / fw V19.30**, not V15)
- phinix-org/Multiple-JK-BMS-by-Modbus-RS485 @ `247d4f21513f42b1fb2d3227913ec43e960314e0`
- jean-luc1203/jkbms-rs485-addon @ `2555c3f8432566d87f1fafd2e7f22c5804af5476`
- fl4p/batmon-ha @ `8698afe5bbbca4a4d90bd336ca1603fb536e8191`; Louisvdw/dbus-serialbattery @ `c226cc114df402464d463390e8dda9b785397ffe`

---

## Question 1: RCVTime / RFVTime and the 0x1400 info block addressing

### Conclusion

- **The wire address of RCVTime/RFVTime is `0x1504`, not `0x1482`.** The firmware addresses the 0x1400 block by byte, so wire address = 0x1400 + spec byte 0x104.
  - **HW-capture (V15.41, BMS 1)**: in `BMS_1_sweep.txt`, a read at 0x1478 returns the bytes at byte offset 0x78. The same rule holds for the settings block (read at 0x1078).
  - **HW-ext (V19.30)**: thebitrock states the 0x1504 address explicitly.
  - **impl**: phinix and jean-luc1203 both use 0x1504.
  - **Independent check (impl)**: the syssi BLE device-info offsets follow `BLE byte = 6 + (wire − 0x1400)`. That rule lines up with every string and counter in our own capture.
- **`0x1482` is the word-index reading (0x1400 + 0x104/2), and nothing supports it.** On this firmware, 0x1482 holds bytes 2–3 of the "User data 2" string. On BMS 1 that is `0x2D42` ("-B", from the HW-capture). It would decode as a believable 4.5 h / 6.6 h, so it is a trap: it looks valid but is wrong. A write to 0x1482 would damage that string. The "register 0x1482 under byte-offset convention" line in OWNER_DECISIONS_V3.md:92 mixes up the two conventions and should be corrected.
- **Byte order.** The high byte of register 0x1504 is **RCVTime** and the low byte is **RFVTime**. The general rule is that the lower byte address is the high byte of the register.
  - **HW-capture**: our RT capture shows the same pattern at 0x1268, where the high byte is TempSensorAbsent and the low byte is Heating.
  - **HW-ext**: thebitrock documents the rule, and says 0x1504 is "High byte: RCV time".
  - **impl**: phinix sets RCV as `x*10*0x0100 + RFV`; jean-luc1203 reads RCV from response byte 3 and RFV from byte 4; syssi BLE puts RCV at data[266] and RFV at data[267].
- **Scale is 0.1 h, raw UINT8.**
  - **spec**: V1.1 lists the unit as 0.1H.
  - **impl**: syssi BLE uses ×0.1 and a write factor of 10. jean-luc1203 and phinix also use ×0.1.
  - The owner's app shows RCV 1.0 h and RFV 6.0 h, so 0x1504 should read **`0x0A3C`**. This is an **assumption** until we read it on hardware: no capture in the repo covers byte 0x104. INFO_A/INFO_B stop at byte 0xEF.
- **READ (recommended).** Use FC03 start `0x14E4`, count `18` (bytes 0xE4–0x107). This one request covers the triggers, trigger values, DataStoredPeriod, RCV/RFV and 0x1506. The minimum is FC03 `0x1504`, count 1 (jean-luc1203 does exactly this).
  - Read rules (**HW-ext**, V19.30): even start address, at most 123 registers (not 125), and the whole request must stay inside the window 0x1400–0x1523.
  - **HW-capture**: this fits our sweep. A read at 0x14E0 for 48 registers (to 0x153F) got exception 02, while 120-register reads worked.
- **WRITE.** Use **FC16 (0x10), one register at 0x1504**, value `(rcv_raw << 8) | rfv_raw`. Read-modify-write it so the other byte is kept.
  - **FC06 does not work.** Our HW bench got exception 02 on V15.41 (docs/HW_TESTBENCH.md:117–122), and thebitrock got exception 01 on V19.30.
  - jean-luc1203 writes with FC06, but only in a manual "ESSAIS" (trial) group. Treat that as untested code, not as evidence.
  - phinix uses `use_write_multiple: true` (FC16) (**impl**).
  - thebitrock (V19.30) reports that the low byte (RFV) is **ignored** on write and that the RFV timer was removed in V19.10. Whether V15.41 stores the RFV byte is **unknown**, so it needs a hardware test.
  - **BLE alternative (impl)**: command 0xB3 for RCV time and 0xB4 for RFV time, factor 10, checked by reading the device info back.
  - **Range**: thebitrock gives 1–250 ×0.1 h (V19.30). The V15 range has not been verified.
- **Never write 0x1506.** Its low byte is the emergency-start duration, and per thebitrock (V19.30) **a write also starts an emergency start**. syssi BLE data[269] is the same byte. The spec only calls it "RVD", so the spec is not enough to rely on here.

#### Other D6 info-block fields under the byte rule

| Field (spec byte) | Wire addr / regs | Encoding | Evidence |
|---|---|---|---|
| ODDRunTime (0x20) | 0x1420 ×2 | u32, high word first | **HW-capture**: 0x00BD0AEC = 12,389,100 s, close to RT runtime 12,389,276 s in the same sweep. **HW-ext**, **impl** (syssi BLE 38) |
| PWROnTimes (0x24) | 0x1424 ×2 | u32 | **HW-capture**: 9. **HW-ext**, **impl** (BLE 42) |
| UART1MPRTOLNbr / CANMPRTOLNbr (0xB2) | 0x14B2 ×1 | high = UART1 proto, low = CAN proto | **HW-capture**: 0x0000 (not checked against the app). **HW-ext** (written over BLE 0xC0). **impl** (phinix 0x14B2; BLE 184/185) |
| UART2MPRTOLNbr (0xD4) | 0x14D4 high byte | low byte = start of enable bitmap | **HW-capture**: 0x01FF (protocol 1). thebitrock: **not writable over Modbus** (exception 02), although the spec says RW |
| LCDBuzzerTrigger / DRY1Trigger (0xE4) | 0x14E4 ×1 | high = buzzer, low = DRY1 | **HW-capture**: 0x0908. **HW-ext**, **impl** (phinix, BLE 234/235) |
| DRY2Trigger / UARTMPTLVer (0xE6) | 0x14E6 ×1 | high = DRY2 (RW), low = version (R) | **HW-capture**: 0x0001. **HW-ext** |
| LCDBuzzerTriggerVal / ReleaseVal (0xE8/0xEC) | 0x14E8, 0x14EC ×2 | s32 | **HW-capture**: 100 / 95. **HW-ext** |
| DRY1/DRY2 Trigger/Release (0xF0–0xFC) | 0x14F0, 0x14F4, 0x14F8, 0x14FC ×2 | s32 | **HW-ext**, **impl** (BLE 246–261), **spec**. Not captured by us |
| DataStoredPeriod (0x100) | 0x1500 ×2 | s32, s | **impl** (phinix 0x1500 U_DWORD FC16), **HW-ext** (5–864000 s). Not captured |
| RCVTime / RFVTime (0x104) | 0x1504 ×1 | high RCV, low RFV, 0.1 h | see above. Not captured |
| CANMPTLVer / RVD (0x106) | 0x1506 ×1 | high = CAN lib version, low = emergency duration | **HW-ext**, **impl** (BLE 268/269). **Never write it.** |
| Packed bits (settings block byte 0x114) | 0x1114 ×1 | u16 bitfield | **HW-capture**: 0x3200 (BMS_1.txt:62–64), FC16 writes verified on the HW bench. thebitrock: bit 9 = charging float mode; 0x3200 has bit 9 set, which matches the owner's "Float Mode ON" (a consistency check, not proof of the other bits) |
| (also in the block) Device password 0x1438, Settings password 0x1470 | 16 B ASCII each | plaintext | **HW-capture** (BMS_1 sweep), **impl** (syssi BLE 62/118). See Q2 |

Static-info fields already decoded: model 0x1400, HW 0x1410, SW 0x1418 and serial 0x1450. These are word indices 0x00/0x08/0x0C/0x28 inside a bulk read that starts at 0x1400. They are consistent with the byte rule (`jk_modbus.py:107–113`).

### Evidence

| Source | Location | What it shows |
|---|---|---|
| Owner HW capture | `scripts/captures/BMS_1_sweep.txt:140–158` | INFO_A (0x1400 ×120) and INFO_B (0x1478 ×60). INFO_B begins with the bytes at offset 0x78 (`344d 5872…`), so start = base + byte. **The dump labels are base + word index, not wire addresses.** For example, the row labelled "0x1438" is wire 0x1470. |
| same | `:185` | 0x14E0 ×48 gives exception 02, because the request runs past the end of the window. |
| same | `:152,154,155` | Bytes 0xB0–0xEF: 0xB2 = 0x0000, 0xD4 = 0x01FF, 0xE4 = 0x0908, 0xE6 = 0x0001, 0xE8 = 100, 0xEC = 95 |
| Owner HW bench | `docs/HW_TESTBENCH.md:117–122` | FC06 is refused (exception 2). All writes go through FC16. |
| Repo code | `src/jkbms2mqtt/protocol/jk_settings.py:195–225`; `jk_modbus.py:104`; `bms_runner.py:319` | Write rule `base + 2*(word − base)`. Info is read as 0x1400 ×0x50, i.e. bytes 0–0x9F, which **includes both passwords**. |
| JK spec V1.1 | `docs/specifications/BMS.RS485.Modbus.V1.1.pdf` (pdftotext, info table) | RCVTime/RFVTime UINT8 at 0x0104 with 0.1H. CANMPTLVer/RVD at 0x0106. Bytes 0x28–0xB1 are undocumented. |
| thebitrock | `docs/modbus-rtu.md:32–34, 46–63, 74, 131–137` | Byte addressing ✔. Windows 0x1400–0x1523. Even start address, ≤123 registers, one window per request. U8+U8 lower address = high byte. FC10 only, one field per request. |
| thebitrock | `docs/register-map.md:292–295, 304–310, 313–327` | Full 0x14xx map. 0x1504 high = RCV, low = RFV, range 1–250, low byte ignored on V19.30. A 0x1506 write arms emergency start. 0x14D4 is not writable. "This block returns the passcodes in plain text". |
| phinix | `include/full/numbers/07_JK-1500_00-04_number.yaml:35,40,73,76,95` | 0x1500 U_DWORD, 0x1504 U_WORD, FC16 (`use_write_multiple`), RCV = high byte. |
| jean-luc1203 | `rootfs/etc/node-red/flows.json`, nodes `ce56d9aa4f301ff2` (FC03 0x1504 ×1), `17b476dc9eef161f` (byte3 = RCV, byte4 = RFV, ×0.1), `d068a58bd17264ea` (FC06 0x1504) | The read matches. The write is FC06, in a manual "ESSAIS" test group, so it is unverified. |
| syssi BLE | `components/jk_bms_ble/jk_bms_ble.cpp:2094, 2273–2278` | Device-info data[266] = RCV time, [267] = RFV time, ×0.1 h. Example frame `0x0A 0x50` decodes as 1.0 h / 8.0 h. |
| syssi BLE | `components/jk_bms_ble/number/__init__.py:234–235` | RCV-time write command 0xB3, RFV-time 0xB4, factor 10.0, verified by device-info readback. |
| Repo doc | `docs/FIELD_MATRIX.md:141–153` | Labels phinix 0x14B2/0x1504 as "treats spec byte as reg" and gives a spec byte of 0x164/0x208. **That label is wrong.** phinix uses byte addressing, the same rule this repo uses. The generator `scripts/build_field_matrix.py` needs fixing. |

### Open points / what needs a hardware capture

1. On a V15.41 pack, read FC03 `0x14E4` ×18 (this is read-only and safe). Expect 0x1504 = `0x0A3C` if the app still shows 1.0 h / 6.0 h. Run it on all six packs.
2. On V15.41, check whether an FC16 write to 0x1504 stores the **low byte (RFV)**. On V19.30 it does not. Write the same value first, then +1 step, then restore.
3. Confirm the V15 write range for RCV/RFV time and whether exception 03 comes back outside it.
4. Never test writes on 0x1506, 0x14D4, or the string fields.

---

## Question 2: JK BLE settings password

### Conclusion

- **(a) Mechanism**
  - **There is no BLE authentication in the JK02/JK02_32S protocol as implemented.** There is no pairing and no PIN. Write frames (`AA 55 90 EB <cmd> <len> <payload> <cnt> 00 00 <sum8>`) are accepted without any password.
    - **HW-ext**: syssi measured this on JK-B1A8S10P hw19H/sw19.25 and on PB V19.27; thebitrock found it on PB hw19A/V19.30 for all reads and writes; syssi #139 (2022) says the same.
    - **impl**: syssi, batmon-ha and dbus-serialbattery all write without sending any password.
  - **Two passwords exist, and both are only stored fields.**
    - The *device password* (BLE cmd 0x9C, factory default `1234`) is at device-info bytes 62–77, which is RS485 **0x1438**.
    - The *settings password* (BLE cmd 0xA0, factory default `123456`) is at device-info bytes 118–133, which is RS485 **0x1470**.
    - The JK app reads the settings password from the 0x03 device-info frame and compares it **in the app** (the UI) before it allows changes (**impl/HW-ext**, syssi docs).
    - While the settings password is still `123456`, the BMS raises alarm bit 19, "Modify password in time" (the red LED).
  - **Both passwords are sent in plaintext**: in every BLE device-info frame (cmd 0x97 → frame 0x03), and in any FC03 read of 0x1400 that covers bytes 0x38–0x47 or 0x70–0x7F.
    - **HW-capture**: our own BMS_1 dumps contain both.
  - **Firmware caveats.**
    - **V15 has not been verified.** One V15.33 PB user (syssi #682) said HA writes stopped after the password was changed, but nobody captured it.
    - One JK_B2A8S20P user with the newer app 5.10.1 (#1100) reports that writes are ignored until a replayable 4-byte `0x6C` frame is sent. syssi says 0x6C sets the clock and merged clock sync (#1103). The reporter disagrees, so this is **unresolved**.
    - For the owner's V15.41 pack, "no password needed" is **impl/HW-ext on other firmware plus an assumption for V15.41**. One hardware test settles it.
- **(b) Security implications**
  - **Anyone within BLE range can change settings or switch the MOSFETs** without a password. The JK password protects nothing at the protocol level.
    - Mitigation (syssi #139): keep the ESP connected all the time, because the BMS stops advertising while a client is connected. This hides the pack but does not secure it. A stronger fix is to disable the BMS BLE module in hardware.
  - Both passwords can be read by anyone on BLE or RS485, so they are not secrets from a local attacker. They must still **never be published**, because they may be reused elsewhere and the owner's rule forbids it.
  - **Finding: this public repo (`basmeerman/jkbms2mqtt`, PUBLIC) already contains BMS 1's 12-character settings password in plaintext.**
    - The files are `jkbms2mqtt/scripts/captures/BMS_1.txt` and `BMS_1_sweep.txt`, bytes 0x70–0x7F (dump rows labelled 0x1438/0x1478). The device password is there too, at factory `1234`.
    - It is in 2 commits of history.
    - `scripts/captures/README.md` wrongly says "Files contain no secrets".
    - Fix: redact those bytes in the fixtures and tests, then **rotate the settings password**. Rotating is cheaper and more reliable than rewriting history.
  - The bridge reads 0x1400 ×0x50 today, so both passwords pass through bridge memory. Make sure no raw info-block dump is ever logged or published. Better, split the read so it never fetches bytes 0x28–0x8F (see below).
- **(c) Recommended bridge design**
  1. **The ESP does not need the BMS password.** ESPHome `jk_bms_ble` has no way to send one, and on the evidence none is required. **Do not configure** the `device_password`/`settings_password` `text` entities (or any passcode text_sensor) in the ESPHome YAML. They would publish the passwords as HA entities or MQTT states.
  2. **The bridge is the gate, not the JK password.** Writes are off by default (`ble_management_enabled: false`). Keep the existing BASIC/SAFETY tiers. Critical operations (MOSFETs, emergency 0x1506, protocols, passwords) stay disabled. Each write is serialized per pack, uses an expected-old-value check, is read back after writing, and is audited.
  3. **Make the ESP command path private, because otherwise the ESP becomes a bypass.**
     - Mark the `jk_bms_ble` number/switch/select entities `internal: true`, or leave them out. Give the bridge a command interface instead, for example an MQTT `on_message` on one topic.
     - Use a dedicated MQTT user for the ESP. Set broker ACLs so that only the bridge user can publish to the command topic.
     - Set an ESPHome API encryption key and an OTA password. Do not enable `web_server`.
     - Put all secrets in a `secrets.yaml` that is not committed.
  4. **Optional bridge-side confirmation secret.** If the owner wants the app's "enter password" experience, add an add-on option of type `password` (for example `management_pin`). Check it only inside the bridge or UI for critical-tier operations, never store it in MQTT or HA state, and never send it to the BMS.
  5. **Only if a V15.41 test shows writes being blocked** (the #1100 behaviour): provision the 4-byte unlock value only through ESPHome `!secret` (compiled into the firmware), never through retained MQTT.
  6. **RS485 info read.** Replace the single 0x1400 ×80 read with 0x1400 ×20 (identity and counters), 0x1450 ×8 (serial) and 0x14B2 ×43 (D6 fields). This way the bridge never fetches the password bytes.

### Evidence

| Source | Location | What it shows |
|---|---|---|
| syssi docs | `docs/protocol-design-ble.md:20–35, 47–50, 73–88` | Frame format with no auth field. 0x9C device password: "no Bluetooth pairing PIN and protects neither the connection nor writes". 0xA0 settings password: "the JK app … compares it … itself; the BMS accepts writes without it". Measured on hw19H/sw19.25 and PB V19.27. |
| syssi code | `components/jk_bms_ble/jk_bms_ble.cpp:2140–2142, 2157, 2166–2170` | Device-info bytes 62–77 (device password), 97 (passcode) and 118–133 (settings password) are decoded from plaintext. The comment says "the BMS itself doesn't check it". |
| syssi code | `components/jk_bms_ble/text/__init__.py:46–49`; `jk_bms_ble.cpp:770–790` | Password text entities write 0xA0/0x9C. `write_register`/`send_command` never send a password. |
| syssi issue #139 | github.com/syssi/esphome-jk-bms/issues/139 | "No password required to control the BMS". A constant connection stops advertising. |
| syssi #682 / PR #1157 | issues/682, PR 1157 (merged 2026-11-27) | V15.33 user report, not captured. The PR says "The BMS accepts writes without the password" (tested on B1A8S10P, not V15). |
| syssi #1100 / PR #1103 | issues/1100, PR 1103 | Counter-report: writes are gated by a 0x6C 4-byte replayable value (JK_B2A8S20P, app 5.10.1). syssi treats 0x6C as clock set. Unresolved. |
| thebitrock | `docs/bluetooth-jk02.md:20`; `docs/register-map.md:293–295, 305, 309` | "No pairing and no PIN. All tests (reads and writes) ran without … any password" (V19.30). Passcodes are in 0x1438 and 0x1470 in plaintext. |
| batmon-ha | `bmslib/models/jikong.py:58, 161–162` | Builds write frames with no auth. Warns "JK usually does not use a pairing PIN". |
| dbus-serialbattery | `etc/dbus-serialbattery/bms/jkbms_brn.py:381, 602–609` | Writes with no password. Its comment "auth-mechanism?" is a guess. |
| Owner HW capture | `scripts/captures/BMS_1_sweep.txt:146–148`; `BMS_1.txt:~74–78` | Plaintext device and settings passwords at bytes 0x38 and 0x70 in a public repo. |
| Owner decisions | `jk-ble-gateway/design/OWNER_DECISIONS_V3.md:27, 54, 177` (feature branch) | Passwords must never be MQTT-retained or HA entities. Password operations are not ordinary toggles. |

### Open points / what needs a hardware capture

1. **On V15.41 with a non-default settings password** (the owner's packs have one), use the ESP BLE to write one benign BASIC setting, read it back, then restore it. Do not send any 0x6C or password frame first. This settles whether V15.41 checks a password. Also capture the JK app with an Android btsnoop while it changes a setting, to see whether the app sends a 0x6C or similar frame.
2. Confirm that a permanently connected ESP stops advertising on V15A, so a phone or attacker cannot connect at the same time.
3. Redact the passwords in the repo captures and rotate the BMS 1 settings password. Check packs 2–6 the same way if any dumps of them were ever published.
