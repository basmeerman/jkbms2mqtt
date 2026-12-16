# CONTRACT_V2 test vectors — signed commands (§4)

Shared by the bridge (`tests/unit/test_ble_ingest.py::test_contract_test_vectors`, which
parses this file) and the gateway's C++ verifier test. The HMAC values were computed by the
bridge (`jkbms2mqtt.ble_ingest.sign`) and checked independently with
`openssl dgst -sha256 -mac HMAC -macopt hexkey:<key>`.

## Rules (both sides, byte-exact)

- Message: a JSON object with exactly the keys `v`, `command_id`, `address`, `counter`,
  `expires`, `frame`, `hmac`; no other key, no key twice.
- `v` = `2`. `command_id` matches `[A-Za-z0-9_-]{1,64}`. `address` 0–15 (= topic address).
  `counter` ≥ 1, strictly increasing per gateway. `expires` = Unix seconds, accepted when
  `now < expires <= now + 60` and `expires - 60 >= gateway boot time`.
- `frame`: the 20-byte JK command frame as **lowercase** hex (40 characters):
  `aa5590eb <cmd> <len> <value: 4 bytes little endian> <9 zero bytes> <sum8 of bytes 0..18>`
  (syssi `jk_bms_ble.cpp:911-918`, `command_queue.h:53-58` @ `aeb83c2`).
- Canonical string: `v|command_id|address|counter|expires|frame` — integers in decimal
  without leading zeros or spaces, `frame` exactly as in the message (lowercase hex), ASCII.
- Key: the 32 bytes of the 64-hex-character `command_key` (hex-decoded, **not** the ASCII text).
- `hmac` = HMAC-SHA256(key, canonical string), **lowercase** hex (64 characters).

## Key

```
key_hex = 000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f
```

(A test key only. Real keys come from `openssl rand -hex 32`.)

## Vectors

### V1 — cell request charge voltage 3.455 V (command 0x09, x1000, length 4)

```
canonical = 2|op-0001|3|1765900000123|1765900030|aa5590eb09047f0d000000000000000000000013
hmac      = 495ace0b59a02a7115bfa426bcb60f3eae675969e627c21510aec61faf505bc9
message   = {"v":2,"command_id":"op-0001","address":3,"counter":1765900000123,"expires":1765900030,"frame":"aa5590eb09047f0d000000000000000000000013","hmac":"495ace0b59a02a7115bfa426bcb60f3eae675969e627c21510aec61faf505bc9"}
```

### V2 — charging switch off (command 0x1D, 0/1, length 4)

```
canonical = 2|0123456789abcdef0123456789abcdef|0|1765900000124|1765900031|aa5590eb1d04000000000000000000000000009b
hmac      = 30a03606d8873bd1356b275464817728bbb11707484deabf5a29b3114bdfa5a9
message   = {"v":2,"command_id":"0123456789abcdef0123456789abcdef","address":0,"counter":1765900000124,"expires":1765900031,"frame":"aa5590eb1d04000000000000000000000000009b","hmac":"30a03606d8873bd1356b275464817728bbb11707484deabf5a29b3114bdfa5a9"}
```

### V3 — discharge UTP −10 °C (command 0x3A, int8 as int32 two's complement, length 1)

```
canonical = 2|op_neg-10|15|1765900000125|1765900032|aa5590eb3a01f6ffffff000000000000000000a8
hmac      = b4b0260d91be2106eeb3ec2a2638667bef8f9562e37e06636f95f0b9e8822642
message   = {"v":2,"command_id":"op_neg-10","address":15,"counter":1765900000125,"expires":1765900032,"frame":"aa5590eb3a01f6ffffff000000000000000000a8","hmac":"b4b0260d91be2106eeb3ec2a2638667bef8f9562e37e06636f95f0b9e8822642"}
```

## Negative cases (the verifier must reject)

| Change to V1 | Expected |
|---|---|
| any hex digit of `hmac` flipped | bad HMAC |
| `hmac` in uppercase | bad HMAC format (hex is lowercase) |
| `frame` in uppercase (HMAC recomputed over the uppercase text) | rejected: `frame` must be lowercase |
| extra key `"x":1` | unexpected key |
| `counter` not above the last accepted | replayed counter |
| `expires` > now + 60, or <= now | expired / expiry too far |
| frame byte 4 = `0x9d` (factory reset), checksum fixed, re-signed | denied command |
| frame byte 4 = `0x96` (read request) | reserved command |
