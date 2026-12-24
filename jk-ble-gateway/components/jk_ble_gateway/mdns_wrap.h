#pragma once
// The name this gateway announces over mDNS, see mdns_wrap.cpp.

namespace esphome::jk_ble_gateway {

// `name` must stay valid; call before the mdns component's setup().
void set_mdns_name(const char *name);

}  // namespace esphome::jk_ble_gateway
