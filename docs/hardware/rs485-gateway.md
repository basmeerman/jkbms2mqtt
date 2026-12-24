# RS485 gateway

Connects the RS485 bus of the packs to the network. It only passes bytes; the
[bridge](../../jkbms2mqtt/README.md) does the decoding.

**Used here:** Waveshare **RS485 TO POE ETH (B)**
([product page](https://www.waveshare.com/rs485-to-eth-b.htm?sku=23273), select the
PoE version; [wiki](https://www.waveshare.com/wiki/RS485_TO_POE_ETH_(B))).
According to Waveshare: PoE (IEEE 802.3af) or 6–36 V DC on the screw terminal, and
electrically isolated. The non-PoE **RS485 TO ETH (B)** has the same software, needs
9–24 V DC and is not isolated.

Another gateway works too if it has a transparent TCP server mode.

## Wiring

| Mode | BMS port |
|---|---|
| Active polling | UART1 (RS485-1) of the packs, daisy-chained |
| Passive listening | RS485-2 of the JK master |

Connect A to A, B to B and GND to GND. On the BMS RJ45 plug:

| RJ45 pin | Signal |
|---|---|
| 1, 8 | RS485 B |
| 2, 7 | RS485 A |
| 3, 6 | GND |
| 4, 5 | not connected |

![RJ45 plug with RS485 B, A and GND](wiring/jk_RJ45_cable_en.png)

*Image: phinix-org, Apache-2.0, see [attribution](wiring/README.md).*

Terminate the bus with 120 Ω at each end. On a bus that is already terminated, do
not add a third resistor. Whether the gateway has one built in is not documented:
measure between A and B with the gateway unpowered and disconnected.

## Settings

The factory address of the web page is `192.168.1.200`. There is no login by default,
so keep the gateway on a trusted network and never expose it to the internet.

| Setting | Value |
|---|---|
| Work Mode | TCP Server |
| Device Port | `502` |
| Baud Rate / Databits / Parity / Stopbits | `115200` / `8` / `None` / `1` |
| Flow control | `None` |
| Protocol | `None` (transparent, **not** Modbus TCP to RTU) |
| Enable Multi-host | `No` |
| No-Data-Restart | `Disable` |

These values run in passive listening on this project's own bank. Why each one:
[passive capture](../../jkbms2mqtt/docs/PASSIVE_CAPTURE.md#1-gateway-configuration).

Then set in the add-on: `protocol: tcp`, `gateway_host` and `gateway_port`.

> **With a JK master on the bus**, every byte sent to this gateway reaches the bus.
> Use `topology: passive_listening` only; the gateway's TX LED must never light.
