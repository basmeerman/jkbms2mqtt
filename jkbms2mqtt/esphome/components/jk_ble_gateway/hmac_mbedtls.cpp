#include "jk_ble_gateway.h"

#ifdef USE_ESP32

#include <esp_random.h>
#include <mbedtls/md.h>
#include <cstring>

namespace esphome::jk_ble_gateway {

void hmac_sha256(const uint8_t *key, size_t key_len, const uint8_t *msg, size_t msg_len, uint8_t out[32]) {
  const mbedtls_md_info_t *info = mbedtls_md_info_from_type(MBEDTLS_MD_SHA256);
  if (info == nullptr || mbedtls_md_hmac(info, key, key_len, msg, msg_len, out) != 0) {
    // Fail closed: random bytes cannot be predicted by a sender (a fixed value such as all zeros could be)
    esp_fill_random(out, 32);
  }
}

}  // namespace esphome::jk_ble_gateway

#endif  // USE_ESP32
