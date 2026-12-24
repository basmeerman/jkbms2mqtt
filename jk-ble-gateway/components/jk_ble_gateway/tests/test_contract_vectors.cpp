// Cross-check: the gateway verifier must accept the bridge's signed test vectors
// (jk-ble-gateway/CONTRACT_V2_TEST_VECTORS.md, produced by jkbms2mqtt.ble_ingest.sign).
#include "../gateway_core.h"
#include "sha256_ref.h"

#include <cstdio>
#include <cstring>

using namespace jkgw;

static const uint8_t KEY[32] = {0,  1,  2,  3,  4,  5,  6,  7,  8,  9,  10, 11, 12, 13, 14, 15,
                                16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31};

struct Vector {
  const char *name;
  const char *canonical;
  const char *message;
};

static const Vector VECTORS[] = {
    {"V1", "2|op-0001|3|1765900000123|1765900030|aa5590eb09047f0d000000000000000000000013",
     R"({"v":2,"command_id":"op-0001","address":3,"counter":1765900000123,"expires":1765900030,"frame":"aa5590eb09047f0d000000000000000000000013","hmac":"495ace0b59a02a7115bfa426bcb60f3eae675969e627c21510aec61faf505bc9"})"},
    {"V2", "2|0123456789abcdef0123456789abcdef|0|1765900000124|1765900031|aa5590eb1d04000000000000000000000000009b",
     R"({"v":2,"command_id":"0123456789abcdef0123456789abcdef","address":0,"counter":1765900000124,"expires":1765900031,"frame":"aa5590eb1d04000000000000000000000000009b","hmac":"30a03606d8873bd1356b275464817728bbb11707484deabf5a29b3114bdfa5a9"})"},
    {"V3", "2|op_neg-10|15|1765900000125|1765900032|aa5590eb3a01f6ffffff000000000000000000a8",
     R"({"v":2,"command_id":"op_neg-10","address":15,"counter":1765900000125,"expires":1765900032,"frame":"aa5590eb3a01f6ffffff000000000000000000a8","hmac":"b4b0260d91be2106eeb3ec2a2638667bef8f9562e37e06636f95f0b9e8822642"})"},
};

int main() {
  int failures = 0;
  for (const auto &vec : VECTORS) {
    CommandMessage m;
    const char *perr = parse_command(vec.message, strlen(vec.message), m);
    if (perr != nullptr) {
      std::printf("FAIL %s parse: %s\n", vec.name, perr);
      failures++;
      continue;
    }
    char canon[160];
    size_t clen = canonical_string(m, canon, sizeof(canon));
    if (clen != strlen(vec.canonical) || std::memcmp(canon, vec.canonical, clen) != 0) {
      std::printf("FAIL %s canonical mismatch: %.*s\n", vec.name, (int) clen, canon);
      failures++;
    }
    VerifyContext ctx;
    ctx.key = KEY;
    ctx.key_len = sizeof(KEY);
    ctx.hmac = &sha256ref::hmac;
    ctx.topic_address = (int) m.address;
    ctx.link_configured = true;
    ctx.link_connected = true;
    ctx.now_unix = m.expires - 10;
    ctx.boot_unix = 0;
    ctx.last_counter = 0;
    const char *verr = verify_command(m, ctx);
    if (verr != nullptr) {
      std::printf("FAIL %s verify: %s\n", vec.name, verr);
      failures++;
    }
  }
  std::printf("contract vectors: %d failures\n", failures);
  return failures == 0 ? 0 : 1;
}
