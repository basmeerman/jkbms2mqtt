#!/bin/sh
# Host tests for the jk_ble_gateway component (no hardware). See README.md.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
OUT=$(mktemp -d)
trap 'rm -rf "$OUT"' EXIT
CXX=${CXX:-c++}
SAN="-fsanitize=address,undefined"
# Sanitizers are optional (some CI compilers lack them)
if ! echo 'int main(){}' | "$CXX" -x c++ $SAN - -o "$OUT/probe" 2>/dev/null; then SAN=""; fi
for t in test_core test_contract_vectors test_config; do
  "$CXX" -std=c++17 -Wall -Wextra -Werror $SAN -g "$HERE/$t.cpp" -o "$OUT/$t"
  "$OUT/$t"
done
for t in test_page test_admin; do
  if [ -f "$HERE/$t.cjs" ]; then node "$HERE/$t.cjs"; fi
done
