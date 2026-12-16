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
"$CXX" -std=c++17 -Wall -Wextra -Werror $SAN -g "$HERE/test_core.cpp" -o "$OUT/test_core"
"$OUT/test_core"
"$CXX" -std=c++17 -Wall -Wextra -Werror $SAN -g "$HERE/test_contract_vectors.cpp" -o "$OUT/test_contract_vectors"
"$OUT/test_contract_vectors"
node "$HERE/test_page.cjs"
