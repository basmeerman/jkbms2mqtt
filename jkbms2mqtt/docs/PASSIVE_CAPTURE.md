# Passive capture runbook — listening to the JK master bus

Phases 1–3 of [`PASSIVE_LISTENING_DESIGN.md`](design/PASSIVE_LISTENING_DESIGN.md) ("spec"
below): configure the gateway as a silent tap, record raw bus traffic, and analyse
it offline. The add-on itself decodes this traffic since 2.6.0
(`topology: passive_listening`); use this runbook for a new installation or to
diagnose one.

Bank: JK master at bus address 0 (physical BMS 1), slaves 2–6, master → CAN →
Cerbo GX. Gateway: Waveshare RS485 TO POE ETH (B) on the master's RS485-2 port.

## 0. Safety — read first

* **In transparent mode, every byte any TCP client sends goes onto RS485**
  ([manual §4.5, Fig. 2][M]). The JK master owns this bus. A client that
  writes — including the jkbms2mqtt add-on in `active_polling` mode —
  collides with the master's polling and the Cerbo's data source.
  **Point the add-on at this gateway only in `passive_listening`** (2.6.0+).
  During a capture, stop it or point it elsewhere.
* `scripts/passive_capture.py` has no transmit path (enforced by unit tests;
  see its docstring). Use only it, not `nc`/telnet, which forward keystrokes.
* Never add a "wake-up" query if the capture is empty (spec §10). Empty means
  wrong gateway mode, baud, or wiring.

## Prior art — what we expect to see (unverified on this bus)

Every claim below is from another project's code or capture, pinned to a
commit. None is accepted for this bank until a capture of our bus confirms it;
the analyzer reports each one as a hypothesis with a hit count.

| Expectation | Source |
|---|---|
| 115200 8N1, half-duplex. RS485-1 = UART1 (always slave); master/slave bus = **UART2 / RS485-2**; both RS485-2 sockets are the same bus | [mr-manuel JKBMS-PB.md][MM] L12; [phinix][PX] L96, L133, L475, L552–556; [txubelaxu README][TX] |
| Master poll = 11-byte FC10: `[addr] 10 16 20 00 01 02 00 00 CRC` (status), `16 1E` (settings), `16 1C` (about — never sent by a real master) | [MM] L101–103, L144–148; [TX] `send_request_to_slave`; [PX] L105 |
| Reply = 300-byte `55 AA EB 90` payload, byte 4 = type (1 settings, 2 status, 3 about), byte 299 = `sum(bytes[0:299]) & 0xFF` | [MM] L640–652; [TX] sniffer.cpp L13–17, L870 |
| Followed by an 8-byte FC10 ACK `[addr] 10 16 xx 00 01 CRC` → 308 bytes; some adapters add `00` padding (310) | [PX] L106–107; [TX] L11; jean-luc `expectedLength = 308`; [MM] `_receive_data` |
| Responder = ACK's address byte; type 0x01 also has the address as u32 at byte 270 | [TX] L18, L873–876; [MM] `_verify_ack`, `DevAddr @270` |
| Master (addr 0) broadcasts its **own pack** status + settings unrequested, ACK address `00`; never its type 0x03 | [PX] L101–104; [TX] README L45 |
| No bank-aggregated values on RS485; aggregation is CAN-only | none of the five sources decodes any (*inferred*) |
| Cycle ≈ 4.4 s with 3 slaves, plus 0x1620 discovery probes to absent addresses (220 ms timeout) — other sources say 5 s or 15 s | [MM] L159–170; [PX] L98; jean-luc DOCS L60 |
| Type 0x02 values (LE): pack mV @150 u32, mA @158 i32, SoC @173 u8, cells @6+2n u16 | [MM] L405–468 |
| Possible non-UART noise between frames (~8 KB/s observed by one author) | [MM] L177–183 |

Consequences for this bank (*inferred*, to be checked): no type 0x03 device
info passively (model/firmware/serial must come from stored data), and
discovery probes to 1 and 7–15 every cycle.

How others listen:

* **txubelaxu `jk_rs485_sniffer`** (syssi PR #464, unmerged) — ESP32 on
  RS485-2. Mostly passive, **but transmits**: after 250 ms of silence it
  requests 0x161C device info from any node not heard from in an hour, can
  write settings, and takes over as master after 2 s without one
  ([TX] sniffer.cpp L579–640, L146–240). This is the "a sniffer can still
  send" case from spec §2.1.
* **jean-luc1203 jkbms-rs485-addon** `bms_broadcasting` — Node-RED; frames on
  the last valid poll, holds each 0x02 until the next 0x01 and stamps it with
  bytes 270–273. Works over a TCP gateway. No transmit found in listen mode
  (not every node audited).
* **mr-manuel dbus-serialbattery `jkbms_pb`** and **ciciban** — active
  masters; must not run beside a real master. Useful only for field layouts.

## 1. Gateway configuration

Source: Waveshare wiki [RS485 TO ETH (B)][W1] / [POE ETH (B)][W2] and the
[UART TO ETH (B) manual][M]. Items marked *inferred* are not stated in the
sources.

Reach the web UI at the device IP (factory 192.168.1.200; after a ~5 s reset
pin short 192.168.1.254). No login by default. Vircom (same switch, UDP 1092)
is needed for the *advanced* options.

| Setting | Value | Why |
|---|---|---|
| Work mode | TCP Server | Mac connects in |
| Local port | `502` | Standard Modbus port, kept by choice. **Same endpoint the add-on was configured for (`192.168.1.100:502`)** — the add-on must stay stopped or be re-pointed before it starts again (see §0) |
| Conversion protocol | **NONE** | "transparent" forwarding ([M] Table 4). Modbus TCP↔RTU mode only documents request/response and its *storage* feature re-polls the serial side by itself ([M] §7.2) |
| Baud / data / parity / stop | 115200 / 8 / N / 1 | three independent sources agree (see Prior art); the capture confirms |
| Data packet length | 1400 | max chunk |
| Data packet interval | 1–2 | idle gap before a chunk is sent; unit is ms (*inferred* from [M] §7.5) |
| Keep-alive time | 255 / off | network-side only, but keep the stream clean |
| Registration packet, send-MAC-on-connect | off | inject bytes into the TCP stream ([M] §8) |
| Vircom Advanced: storage Modbus | off | transmits on RS485 |
| Vircom Advanced: RS485 multi-host / conflict detection | off | schedules traffic onto RS485 and stops fan-out to all clients |
| "Configurable gateway" / periodic serial commands | off | transmits on RS485 ([W1]) |
| Restart for no data | off | undocumented timeout |

Up to 30 TCP clients each get the full serial stream when multi-host is off
([M] §5.2.3), so a later passive add-on and the Mac can listen together.

Electrical:

* RS485 enable is low unless the module transmits ([M] pin table), so a
  silent client keeps the driver in receive.
* The sources do not document termination or bias resistors. With the unit
  unpowered and unplugged, measure Ω between A and B. ~120 Ω means a built-in
  terminator: on an already terminated bus a third one drops the load to
  ~40 Ω (*inferred*), so tap with a short stub or remove it.
* Watch the gateway's TX LED during a capture. It must never light.

## 2. Capture

```sh
cd jkbms2mqtt
.venv/bin/python scripts/passive_capture.py --tcp 192.168.1.100:502 \
    --duration 600 --note "RS485-2 of master 0, all packs on, Cerbo running"
```

Output goes to `scripts/captures/passive/passive_<UTC>.jsonl` (gitignored).
Progress every 10 s shows bytes, chunks and `55AAEB90` headers, and `tx=0`.
Exit code 1 = nothing received.

Suggested runs:

1. **2 min** — is there any traffic at all?
2. **10 min steady state** — cadence and frame inventory.
3. **Open the JK app on one pack** during a run and note the time — what
   changes on the bus when a value is viewed or a setting is read.
4. **Restart the capture script** mid-run (`--reconnect` not needed) — proves
   stopping the listener does not disturb the master/Cerbo (spec §11).

## 3. Analyse

```sh
.venv/bin/python scripts/passive_analyze.py scripts/captures/passive/<file>.jsonl \
    --timeline 80 --json /tmp/report.json
```

The report answers, from the data only:

| Question | Report section |
|---|---|
| Who asks what? | `MODBUS RTU` requests: slave address, function, start register, quantity |
| How often per pack? | `cadence addr=N` |
| Which native frames and how long? | `JK NATIVE`: type byte histogram, distance to next header, checksum hypotheses scored per candidate length |
| Which pack does a native frame belong to? | `followed by ACK addr=…` (prior-art rule) vs `preceded by request addr=…`; `byte-270 != ACK` must be 0 |
| 308 or 310 bytes on the wire? | `padding before ACK` |
| Do values match the JK app per pack? | `status preview … UNVERIFIED` — compare voltage/current/SoC per address with the app |
| Is everything accounted for? | `unclassified` bytes; the timeline shows `??` bursts with their first bytes |

A checksum rule or attribution rule is only usable when it scores ~100 % on
real data. Record the outcome — which variants were seen, cadence, unknowns —
before any decoder work (spec phase 3 exit criterion).

[W1]: https://www.waveshare.com/wiki/RS485_TO_ETH_(B)
[W2]: https://www.waveshare.com/wiki/RS485_TO_POE_ETH_(B)
[M]: https://files.waveshare.com/upload/5/5f/Uart-to-eth-b-user-manual-en-v1.pdf

[MM]: https://github.com/mr-manuel/venus-os_dbus-serialbattery/blob/99833373ffcf442e61800805393c1118db093bdf/bms-docs/JKBMS-PB.md
[PX]: https://github.com/phinix-org/Multiple-JK-BMS-by-Modbus-RS485/blob/247d4f21513f42b1fb2d3227913ec43e960314e0/README.md
[TX]: https://github.com/txubelaxu/esphome-jk-bms/blob/10ce72518fcd543dd5e5f62a5b36fc895c26af9a/components/jk_rs485_sniffer/jk_rs485_sniffer.cpp
