// Diagnostics only: record the HCI status the BLE controller returns for "LE Create Connection" and for the
// "LE Connection Complete" event. Bluedroid never logs these (btu_hcif.c:1767-1769 -> btm_ble.c:2103;
// btm_ble.c:1986-1998), and on hardware one of six links was refused with no visible reason. The wrappers only
// read the status byte and then call the original function unchanged (linker --wrap, see __init__.py).
#ifdef USE_ESP32

#include "diag.h"

#include <cstdint>

// NOLINTBEGIN(bugprone-reserved-identifier,cert-dcl37-c,cert-dcl51-cpp,readability-identifier-naming)
extern "C" {

void __real_btm_ble_create_ll_conn_complete(uint8_t status);
void __real_btm_ble_conn_complete(uint8_t *p, uint16_t evt_len, bool enhanced);

void __wrap_btm_ble_create_ll_conn_complete(uint8_t status) {
  if (status != 0)
    esphome::jk_ble_gateway::diag::event(esphome::jk_ble_gateway::diag::EV_HCI_CREATE_STATUS, status);
  __real_btm_ble_create_ll_conn_complete(status);
}

void __wrap_btm_ble_conn_complete(uint8_t *p, uint16_t evt_len, bool enhanced) {
  // First byte of the LE (Enhanced) Connection Complete event parameters is the status (btm_ble.c:1998)
  if (p != nullptr && p[0] != 0)
    esphome::jk_ble_gateway::diag::event(esphome::jk_ble_gateway::diag::EV_HCI_CONN_COMPLETE, p[0]);
  __real_btm_ble_conn_complete(p, evt_len, enhanced);
}

}  // extern "C"
// NOLINTEND(bugprone-reserved-identifier,cert-dcl37-c,cert-dcl51-cpp,readability-identifier-naming)

#endif  // USE_ESP32
