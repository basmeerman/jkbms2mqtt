// ESPHome's mdns component announces the compile-time node name (mdns_esp32.cpp register_esp32()), which is the same
// on every board with this firmware. Renaming afterwards is too late: a board already on the network sees the clash and
// renames itself (espressif/mdns mdns_receive.c mangle_name(): "x" -> "x-2"). So the two calls that set the name are
// wrapped at link time (linker --wrap, see __init__.py) and get this gateway's own name instead.
#ifdef USE_ESP32

#include "mdns_wrap.h"

#include <esp_err.h>

namespace esphome::jk_ble_gateway {

static const char *s_name = nullptr;

void set_mdns_name(const char *name) { s_name = name; }

}  // namespace esphome::jk_ble_gateway

// NOLINTBEGIN(bugprone-reserved-identifier,cert-dcl37-c,cert-dcl51-cpp,readability-identifier-naming)
extern "C" {

esp_err_t __real_mdns_hostname_set(const char *hostname);
esp_err_t __real_mdns_instance_name_set(const char *instance_name);

esp_err_t __wrap_mdns_hostname_set(const char *hostname) {
  const char *name = esphome::jk_ble_gateway::s_name;
  return __real_mdns_hostname_set(name != nullptr ? name : hostname);
}

esp_err_t __wrap_mdns_instance_name_set(const char *instance_name) {
  const char *name = esphome::jk_ble_gateway::s_name;
  return __real_mdns_instance_name_set(name != nullptr ? name : instance_name);
}

}  // extern "C"
// NOLINTEND(bugprone-reserved-identifier,cert-dcl37-c,cert-dcl51-cpp,readability-identifier-naming)

#endif  // USE_ESP32
