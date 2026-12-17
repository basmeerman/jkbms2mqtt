// Node tests for web/admin.js (setup / admin page helpers). Run: node test_admin.cjs
'use strict';
const assert = require('assert');
const path = require('path');
const fs = require('fs');
const vm = require('vm');

// Load admin.js as the browser does (plain script; the repo package.json is "type": "module")
const sandbox = {};
vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, '../../../web/admin.js'), 'utf8'), sandbox);
const a = sandbox.JKGW_ADMIN;

// Password rules mirror config_core.h check_new_password
assert.strictEqual(a.checkPassword('short'), 'password_too_short');
assert.strictEqual(a.checkPassword('123456789'), 'password_too_short');
assert.strictEqual(a.checkPassword('1234567890'), null);
assert.strictEqual(a.checkPassword('1234567890', '1234567890'), null);
assert.strictEqual(a.checkPassword('1234567890', '1234567891'), 'password_mismatch');
assert.strictEqual(a.checkPassword('x'.repeat(65)), 'password_too_long');
assert.strictEqual(a.checkPassword('abcdefghij\n'), 'password_chars');

// MAC normalisation (config_core.h parse_mac accepts the same three forms)
assert.strictEqual(a.normalizeMac('c8:47:8c:11:22:33'), 'C8:47:8C:11:22:33');
assert.strictEqual(a.normalizeMac('C8-47-8C-11-22-33'), 'C8:47:8C:11:22:33');
assert.strictEqual(a.normalizeMac(' c8478c112233 '), 'C8:47:8C:11:22:33');
assert.strictEqual(a.normalizeMac(''), '');
assert.strictEqual(a.normalizeMac('00:00:00:00:00:00'), '');
assert.strictEqual(a.normalizeMac('C8:47-8C:11:22:33'), null);
assert.strictEqual(a.normalizeMac('C8:47:8C:11:22'), null);
assert.strictEqual(a.normalizeMac('zz:47:8C:11:22:33'), null);

// Link list rules mirror config_core.h check_link_list
const L = (address, mac, variant) => ({ address, mac, variant });
assert.strictEqual(a.checkLinks([L(0, ''), L(2, 'c8478c112233'), L(15, '', '32S')], 6), null);
assert.strictEqual(a.checkLinks([L(0, ''), L(0, '')], 6), 'link_address_duplicate');
assert.strictEqual(a.checkLinks([L(16, '')], 6), 'link_address_range');
assert.strictEqual(a.checkLinks([L(-1, '')], 6), 'link_address_range');
assert.strictEqual(a.checkLinks([L('', '')], 6), 'link_address_range');
assert.strictEqual(a.checkLinks([L(1, 'nope')], 6), 'link_mac');
assert.strictEqual(a.checkLinks([L(1, 'c8478c112233'), L(2, 'C8:47:8C:11:22:33')], 6), 'link_mac_duplicate');
assert.strictEqual(a.checkLinks([L(1, '', '16S')], 6), 'link_variant');
assert.strictEqual(a.checkLinks([L(0, ''), L(1, ''), L(2, '')], 2), 'too_many_links');

// Settings body: exactly the fields config_core.h apply_form reads, URL-encoded
const body = a.configBody({
  gateway_id: 'garage-gw', mqtt_host: 'broker.lan', mqtt_port: 1883, mqtt_user: 'u x', mqtt_password: 'a&b=c',
  mqtt_password_clear: false, frame_interval: 5, protect_page: true,
  links: [L(0, 'c8478c112233', '24S'), L(9, '', 'auto')]
});
const p = new URLSearchParams(body);
assert.strictEqual(p.get('gateway_id'), 'garage-gw');
assert.strictEqual(p.get('mqtt_user'), 'u x');
assert.strictEqual(p.get('mqtt_password'), 'a&b=c');
assert.strictEqual(p.get('mqtt_password_clear'), null);
assert.strictEqual(p.get('protect_page'), '1');
assert.strictEqual(p.get('link_count'), '2');
assert.strictEqual(p.get('link0_mac'), 'C8:47:8C:11:22:33');
assert.strictEqual(p.get('link0_variant'), '24S');
assert.strictEqual(p.get('link1_addr'), '9');
assert.strictEqual(p.get('link1_mac'), '');
assert.ok(!body.includes(' '), 'spaces are percent-encoded');
// Empty password = keep the stored one (field omitted); clear flag sent explicitly
const keep = new URLSearchParams(a.configBody({ gateway_id: 'g', mqtt_host: '', mqtt_port: 1883, mqtt_user: '',
  mqtt_password: '', mqtt_password_clear: true, frame_interval: 5, protect_page: false, links: [] }));
assert.strictEqual(keep.get('mqtt_password'), null);
assert.strictEqual(keep.get('mqtt_password_clear'), '1');
assert.strictEqual(keep.get('protect_page'), '0');
assert.strictEqual(keep.get('link_count'), '0');

// Add-link helper
assert.strictEqual(a.nextFreeAddress([L(0), L(1), L(3)]), 2);
assert.strictEqual(a.nextFreeAddress([]), 0);
assert.strictEqual(a.nextFreeAddress(Array.from({ length: 16 }, (_, i) => L(i))), -1);

// Scan choices: strongest first, MACs normalised, MACs used by other rows marked
const devs = [{ name: 'JK_A', mac: 'c8:47:8c:00:00:01', rssi: -80 }, { name: '', mac: 'C8:47:8C:00:00:02', rssi: -60 }];
const ch = a.scanChoices(devs, [L(0, 'C8:47:8C:00:00:01'), L(2, '')], 1);
assert.strictEqual(ch[0].mac, 'C8:47:8C:00:00:02');
assert.ok(ch[0].label.includes('(no name)') && ch[0].label.includes('-60 dBm'));
assert.strictEqual(ch[1].taken, true);
assert.strictEqual(a.scanChoices(devs, [L(0, 'C8:47:8C:00:00:01')], 0)[1].taken, false);  // own row is not "in use"

// Every error code the firmware can return for the admin endpoints has a message
const codes = ['password_too_short', 'password_too_long', 'bad_password', 'locked', 'login_or_csrf', 'link_mac',
  'link_address_duplicate', 'mqtt_host_chars', 'gateway_id_chars', 'bad_key', 'image_invalid', 'not_an_app_image'];
codes.forEach((c) => assert.ok(!a.describe(c).startsWith('Error:'), c));
assert.strictEqual(a.describe('something_new'), 'Error: something_new');

console.log('admin page tests passed');
