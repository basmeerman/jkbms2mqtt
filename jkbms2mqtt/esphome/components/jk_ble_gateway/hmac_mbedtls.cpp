#include "jk_ble_gateway.h"

#ifdef USE_ESP32

#include <esp_random.h>
#include <mbedtls/md.h>
#include <mbedtls/pkcs5.h>
#include <mbedtls/sha256.h>
#include <cstring>

namespace esphome::jk_ble_gateway {

void hmac_sha256(const uint8_t *key, size_t key_len, const uint8_t *msg, size_t msg_len, uint8_t out[32]) {
  const mbedtls_md_info_t *info = mbedtls_md_info_from_type(MBEDTLS_MD_SHA256);
  if (info == nullptr || mbedtls_md_hmac(info, key, key_len, msg, msg_len, out) != 0) {
    // Fail closed: random bytes cannot be predicted by a sender (a fixed value such as all zeros could be)
    esp_fill_random(out, 32);
  }
}

// Admin password hash. mbedtls_pkcs5_pbkdf2_hmac_ext (mbedtls 3.x in ESP-IDF 5.5, MBEDTLS_PKCS5_C is enabled in
// components/mbedtls/port/include/mbedtls/esp_config.h) keeps one HMAC context for all iterations and uses the
// SHA hardware; config_core.h has the reference implementation that the host tests check against RFC 7914.
bool pbkdf2_sha256(const uint8_t *pw, size_t pw_len, const uint8_t *salt, size_t salt_len, uint32_t iterations,
                   uint8_t *out, size_t out_len) {
  return mbedtls_pkcs5_pbkdf2_hmac_ext(MBEDTLS_MD_SHA256, pw, pw_len, salt, salt_len, iterations,
                                       static_cast<uint32_t>(out_len), out) == 0;
}

void sha256(const uint8_t *data, size_t len, uint8_t out[32]) {
  if (mbedtls_sha256(data, len, out, 0) != 0)
    memset(out, 0, 32);
}

}  // namespace esphome::jk_ble_gateway

#endif  // USE_ESP32
