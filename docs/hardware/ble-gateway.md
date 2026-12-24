# Bluetooth gateway hardware

One board per group of up to five packs. Firmware and setup:
[`jk-ble-gateway/`](../../jk-ble-gateway/README.md).

![Closed gateway in its printed case](case/ble-gateway-case-closed.jpg)

## Board

Waveshare **ESP32-S3-ETH with PoE**, listed as ESP32-S3-POE-ETH, SKU **28771**
([product page](https://www.waveshare.com/esp32-s3-eth.htm?sku=28771),
[documentation](https://docs.waveshare.com/ESP32-S3-ETH)).

- One network cable carries data and power (IEEE 802.3af). USB-C power works too.
- The firmware uses Ethernet only, no Wi-Fi.
- Place it within Bluetooth range of the packs. A metal cabinet weakens the signal;
  an external antenna is possible, see the
  [setup guide](../../jk-ble-gateway/GATEWAY_SETUP.md).

## Case

| Part | Quantity | Size |
|---|---|---|
| 3D-printed body and cover | 1 each | Body 76 × 70 × 26.4 mm including mounting ear; cover 76 × 42 × 7 mm |
| Brass threaded insert | 4 | M3, 5 mm long, 4.2 mm outer diameter |
| Countersunk screw | 4 | M3 × 16 |

| File | Use |
|---|---|
| [`ble-gateway-case-body.stl`](case/ble-gateway-case-body.stl) | Body, with break-away support in the openings |
| [`ble-gateway-case-cover.stl`](case/ble-gateway-case-cover.stl) | Cover |
| [`ble-gateway-case.3mf`](case/ble-gateway-case.3mf) | Both parts as a slicer project for an Anycubic Kobra S1: PCTG, 0.4 mm nozzle, 0.2 mm layers, no slicer support |

For another printer, slice the STL files with your own profile.

The case is an adaptation of the
[customizable waterproof electronics case by pb-tec](https://www.printables.com/model/72839-customizable-parametric-stable-and-waterproof-elec),
with the side openings cut in Tinkercad. License of the case files:
**CC BY-NC-SA 4.0**, so credit pb-tec and no commercial use
([details](case/LICENSE.md)). With the openings for Ethernet and USB-C, this version
is **not** waterproof.

1. Remove the break-away support from the openings.
2. Press the four brass inserts into the corners of the body with a soldering iron.
3. Put the board in with the Ethernet and USB-C ports in the openings.
4. Close the cover with the four screws.

The USB-C port stays reachable for flashing.

| | |
|---|---|
| ![Board in the open case](case/ble-gateway-case-open-angle.jpg) | ![Open case from above](case/ble-gateway-case-open-top.jpg) |
| ![Ethernet and USB-C openings](case/ble-gateway-case-ethernet-usb.jpg) | ![Closed case](case/ble-gateway-case-closed.jpg) |
