/* JK BLE gateway setup / admin page. Served from flash by the jk_ble_gateway component as /admin.js (page: /setup
 * and /admin). Talks only to the gateway's own /api/* endpoints (see components/jk_ble_gateway/web_admin.cpp).
 * Also loadable in Node for tests (window.JKGW_ADMIN / module.exports): the pure helpers below carry the logic, the DOM part only wires
 * them up. POST bodies are form-encoded text sent as Content-Type text/plain with the session's X-CSRF-Token.
 * Nothing here writes BMS settings: BMS writes stay with the bridge (signed MQTT commands).
 */
(function (root) {
  'use strict';

  var PW_MIN = 10;
  var PW_MAX = 64;
  var VARIANTS = ['auto', '24S', '32S'];

  var ERRORS = {
    password_too_short: 'The password needs at least 10 characters.',
    password_too_long: 'The password may have at most 64 characters.',
    password_chars: 'The password contains a control character.',
    password_mismatch: 'The two passwords differ.',
    bad_password: 'Wrong password.',
    locked: 'Too many wrong passwords: wait a moment and try again.',
    already_set: 'The admin password is already set: log in instead.',
    setup_required: 'Set the admin password first.',
    login_or_csrf: 'Your session expired: reload the page and log in again.',
    login_required: 'Please log in.',
    origin: 'Request refused (foreign origin).',
    host_not_allowed: 'Open this page by IP address or as <gateway_id>.local.',
    gateway_id_length: 'Gateway id: 1 to 32 characters.',
    gateway_id_chars: 'Gateway id: only a-z, 0-9 and "-".',
    gateway_id_dash: 'Gateway id: must not start or end with "-".',
    mqtt_host_length: 'Broker host: at most 63 characters.',
    mqtt_host_chars: 'Broker host: a host name or IPv4 address, without "mqtt://" or port.',
    mqtt_port: 'MQTT port: 1 to 65535.',
    mqtt_user_length: 'MQTT username: at most 64 characters.',
    mqtt_user_chars: 'MQTT username: printable ASCII only.',
    mqtt_password_length: 'MQTT password: at most 64 characters.',
    mqtt_password_chars: 'MQTT password: printable ASCII only.',
    frame_interval: 'Cell-info interval: 1 to 3600 s.',
    too_many_links: 'Too many links for this firmware.',
    link_address_range: 'Bus address: 0 to 15.',
    link_address_duplicate: 'Each bus address may appear only once.',
    link_mac: 'MAC: six hex pairs, e.g. C8:47:8C:12:34:56.',
    link_mac_duplicate: 'The same MAC is used for two links.',
    link_variant: 'Cell layout: auto, 24S or 32S.',
    bad_key: 'Key: 64 hex characters (32 bytes), not all zero.',
    nvs_write: 'Saving failed (flash error).',
    nvs_erase: 'Factory reset failed (flash error).',
    confirm: 'Type RESET to confirm.',
    body_too_large: 'Request too large.',
    not_an_app_image: 'That is not an ESP32 firmware image (use firmware.ota.bin).',
    image_too_large: 'The image does not fit the OTA slot.',
    image_invalid: 'The gateway rejected the image (corrupt or for another chip).',
    incomplete: 'The upload was interrupted.'
  };

  function describe(code) {
    if (!code) return 'Unknown error.';
    return ERRORS[code] || ('Error: ' + code);
  }

  // Admin password check before sending (the gateway checks again)
  function checkPassword(pw, repeat) {
    if (typeof pw !== 'string' || pw.length < PW_MIN) return 'password_too_short';
    if (pw.length > PW_MAX) return 'password_too_long';
    if (/[\u0000-\u001f\u007f]/.test(pw)) return 'password_chars';
    if (repeat !== undefined && pw !== repeat) return 'password_mismatch';
    return null;
  }

  // "c8478c112233", "C8-47-8C-11-22-33", "c8:47:8c:11:22:33" -> "C8:47:8C:11:22:33"; "" -> ""; invalid -> null
  function normalizeMac(s) {
    s = String(s || '').trim();
    if (s === '') return '';
    var hex;
    if (/^[0-9a-fA-F]{12}$/.test(s)) hex = s;
    else if (/^[0-9a-fA-F]{2}([:-])[0-9a-fA-F]{2}(\1[0-9a-fA-F]{2}){4}$/.test(s)) hex = s.replace(/[:-]/g, '');
    else return null;
    hex = hex.toUpperCase();
    if (/^0{12}$/.test(hex)) return '';
    return hex.match(/../g).join(':');
  }

  // Link rows [{address, mac, variant}] -> error code or null (mirrors config_core.h check_link_list)
  function checkLinks(links, maxLinks) {
    if (links.length > maxLinks) return 'too_many_links';
    var seenA = {}, seenM = {};
    for (var i = 0; i < links.length; i++) {
      var l = links[i];
      var a = Number(l.address);
      if (!(String(l.address).match(/^\d+$/)) || a < 0 || a > 15) return 'link_address_range';
      if (seenA[a]) return 'link_address_duplicate';
      seenA[a] = true;
      var m = normalizeMac(l.mac);
      if (m === null) return 'link_mac';
      if (m) {
        if (seenM[m]) return 'link_mac_duplicate';
        seenM[m] = true;
      }
      if (VARIANTS.indexOf(l.variant || 'auto') < 0) return 'link_variant';
    }
    return null;
  }

  function encode(pairs) {
    return pairs.map(function (p) { return encodeURIComponent(p[0]) + '=' + encodeURIComponent(p[1]); }).join('&');
  }

  // Settings form -> POST /api/config body. An empty MQTT password keeps the stored one.
  function configBody(c) {
    var p = [
      ['gateway_id', c.gateway_id], ['mqtt_host', c.mqtt_host], ['mqtt_port', String(c.mqtt_port)],
      ['mqtt_user', c.mqtt_user], ['frame_interval', String(c.frame_interval)],
      ['protect_page', c.protect_page ? '1' : '0']
    ];
    if (c.mqtt_password) p.push(['mqtt_password', c.mqtt_password]);
    if (c.mqtt_password_clear) p.push(['mqtt_password_clear', '1']);
    p.push(['link_count', String(c.links.length)]);
    c.links.forEach(function (l, i) {
      p.push(['link' + i + '_addr', String(l.address)]);
      p.push(['link' + i + '_mac', normalizeMac(l.mac) || '']);
      p.push(['link' + i + '_variant', l.variant || 'auto']);
    });
    return encode(p);
  }

  // Lowest bus address 0..15 not used yet (for "Add link"), or -1
  function nextFreeAddress(links) {
    var used = {};
    links.forEach(function (l) { used[Number(l.address)] = true; });
    for (var a = 0; a <= 15; a++) if (!used[a]) return a;
    return -1;
  }

  // Scan list -> choices for a link row: strongest first, each with its label and whether another row uses it
  function scanChoices(devices, links, rowIndex) {
    var taken = {};
    links.forEach(function (l, i) { var m = normalizeMac(l.mac); if (m && i !== rowIndex) taken[m] = true; });
    return (devices || []).slice().sort(function (a, b) { return b.rssi - a.rssi; }).map(function (d) {
      var mac = normalizeMac(d.mac) || d.mac;
      return { mac: mac, label: (d.name || '(no name)') + '  ' + mac + '  ' + d.rssi + ' dBm' + (taken[mac] ? '  (in use)' : ''),
        taken: !!taken[mac] };
    });
  }

  var api = {
    describe: describe, checkPassword: checkPassword, normalizeMac: normalizeMac, checkLinks: checkLinks,
    configBody: configBody, encode: encode, nextFreeAddress: nextFreeAddress, scanChoices: scanChoices
  };
  root.JKGW_ADMIN = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (typeof document === 'undefined') return;

  // ------------------------------------------------------------------------------------------------------------
  // Browser part
  // ------------------------------------------------------------------------------------------------------------

  var $ = function (id) { return document.getElementById(id); };
  var state = { csrf: '', maxLinks: 6, links: [], scan: [] };

  function show(id, on) { $(id).classList.toggle('hidden', !on); }
  function msg(id, text, cls) { var e = $(id); e.textContent = text || ''; e.className = 'msg ' + (cls || ''); }

  function request(method, url, body, type) {
    var opts = { method: method, credentials: 'same-origin', cache: 'no-store', headers: {} };
    if (method === 'POST') {
      opts.headers['Content-Type'] = type || 'text/plain';
      opts.headers['X-CSRF-Token'] = state.csrf;
      opts.body = body === undefined ? '' : body;
    }
    return fetch(url, opts).then(function (r) {
      return r.json().catch(function () { return { ok: false, error: 'http_' + r.status }; })
        .then(function (j) { j.status = r.status; return j; });
    });
  }

  function linkRow(l, i) {
    var tr = document.createElement('tr');
    var addr = document.createElement('input');
    addr.type = 'number'; addr.min = 0; addr.max = 15; addr.value = l.address;
    addr.addEventListener('input', function () { state.links[i].address = addr.value; });
    var mac = document.createElement('input');
    mac.type = 'text'; mac.value = l.mac || ''; mac.placeholder = 'off'; mac.className = 'mono';
    mac.addEventListener('input', function () { state.links[i].mac = mac.value; });
    var pick = document.createElement('select');
    var o0 = document.createElement('option'); o0.value = ''; o0.textContent = state.scan.length ? 'choose...' : '(refresh scan)';
    pick.appendChild(o0);
    scanChoices(state.scan, state.links, i).forEach(function (c) {
      var o = document.createElement('option'); o.value = c.mac; o.textContent = c.label; pick.appendChild(o);
    });
    pick.addEventListener('change', function () {
      if (pick.value) { mac.value = pick.value; state.links[i].mac = pick.value; }
    });
    var variant = document.createElement('select');
    VARIANTS.forEach(function (v) { var o = document.createElement('option'); o.value = v; o.textContent = v; variant.appendChild(o); });
    variant.value = l.variant || 'auto';
    variant.addEventListener('change', function () { state.links[i].variant = variant.value; });
    var del = document.createElement('button');
    del.type = 'button'; del.textContent = 'Remove';
    del.addEventListener('click', function () { state.links.splice(i, 1); renderLinks(); });
    [addr, mac, pick, variant, del].forEach(function (el) { var td = document.createElement('td'); td.appendChild(el); tr.appendChild(td); });
    return tr;
  }

  function renderLinks() {
    var tb = $('links');
    while (tb.firstChild) tb.removeChild(tb.firstChild);
    state.links.forEach(function (l, i) { tb.appendChild(linkRow(l, i)); });
    $('link-add').disabled = state.links.length >= state.maxLinks;
  }

  function loadConfig() {
    return request('GET', '/api/config').then(function (c) {
      if (c.status !== 200) { boot(); return; }
      $('c-host').value = c.mqtt_host; $('c-port').value = c.mqtt_port; $('c-user').value = c.mqtt_user;
      $('c-pass').value = ''; $('c-pass-clear').checked = false;
      $('c-pass-state').textContent = c.mqtt_password_set ? 'set (leave empty to keep it)' : 'not set';
      $('c-gw').value = c.gateway_id; $('c-fi').value = c.frame_interval; $('c-protect').checked = c.protect_page;
      state.maxLinks = c.max_links;
      state.links = c.links.map(function (l) { return { address: l.address, mac: l.mac, variant: l.variant }; });
      renderLinks();
      $('k-state').textContent = c.key_set ? 'set, fingerprint ' + c.key_fingerprint : 'NOT SET (the gateway refuses all commands)';
      var r = c.running || {};
      $('m-info').textContent = 'running: ' + r.gateway_id + ' | ' + r.fw + ' | ESPHome ' + r.esphome + ' | slot ' + r.partition +
        ' | up ' + Math.round((r.uptime_ms || 0) / 60000) + ' min | internal heap ' + r.heap_internal_free + ' B';
    });
  }

  function enterAdmin(setupMode) {
    show('v-setup', false); show('v-login', false); show('v-admin', true); show('setup-banner', !!setupMode);
    loadConfig();
    scan();
  }

  function scan() {
    $('scan-state').textContent = 'scanning list...';
    return fetch('/scan', { cache: 'no-store', credentials: 'same-origin' }).then(function (r) { return r.json(); })
      .then(function (d) { state.scan = d.devices || []; $('scan-state').textContent = state.scan.length + ' JK device(s) seen'; renderLinks(); })
      .catch(function () { $('scan-state').textContent = 'scan list unavailable'; });
  }

  function boot() {
    request('GET', '/api/state').then(function (s) {
      $('hdr').textContent = s.gateway_id ? s.gateway_id + ' (' + s.fw + ')' : '';
      state.csrf = s.csrf || '';
      if (s.setup_required) { show('v-setup', true); show('v-login', false); show('v-admin', false); return; }
      if (!s.logged_in) { show('v-login', true); show('v-setup', false); show('v-admin', false); return; }
      enterAdmin(!s.provisioned);
    }).catch(function () { msg('l-msg', 'Gateway not reachable.', 'err'); show('v-login', true); });
  }

  function waitForReboot(target) {
    var tries = 0;
    var poll = function () {
      tries++;
      fetch('/api/state', { cache: 'no-store' }).then(function (r) { if (r.ok) location.href = target || '/admin'; else throw 0; })
        .catch(function () { if (tries < 90) setTimeout(poll, 2000); });
    };
    setTimeout(poll, 4000);
  }

  function wire() {
    $('s-go').addEventListener('click', function () {
      var e = checkPassword($('s-pw').value, $('s-pw2').value);
      if (e) { msg('s-msg', describe(e), 'err'); return; }
      msg('s-msg', 'Saving...');
      request('POST', '/api/setup', encode([['password', $('s-pw').value]])).then(function (r) {
        if (!r.ok) { msg('s-msg', describe(r.error), 'err'); return; }
        $('s-pw').value = ''; $('s-pw2').value = ''; state.csrf = r.csrf; enterAdmin(true);
      });
    });
    var login = function () {
      msg('l-msg', 'Checking...');
      request('POST', '/api/login', encode([['password', $('l-pw').value]])).then(function (r) {
        $('l-pw').value = '';
        if (!r.ok) {
          msg('l-msg', describe(r.error) + (r.retry_ms ? ' (' + Math.ceil(r.retry_ms / 1000) + ' s)' : ''), 'err');
          return;
        }
        state.csrf = r.csrf; msg('l-msg', ''); boot();
      });
    };
    $('l-go').addEventListener('click', login);
    $('l-pw').addEventListener('keydown', function (ev) { if (ev.key === 'Enter') login(); });
    $('link-add').addEventListener('click', function () {
      var a = nextFreeAddress(state.links);
      if (a < 0 || state.links.length >= state.maxLinks) return;
      state.links.push({ address: a, mac: '', variant: 'auto' }); renderLinks();
    });
    $('scan-go').addEventListener('click', scan);
    $('c-save').addEventListener('click', function () {
      var e = checkLinks(state.links, state.maxLinks);
      if (e) { msg('c-msg', describe(e), 'err'); return; }
      var body = configBody({
        gateway_id: $('c-gw').value.trim(), mqtt_host: $('c-host').value.trim(), mqtt_port: $('c-port').value,
        mqtt_user: $('c-user').value, mqtt_password: $('c-pass').value, mqtt_password_clear: $('c-pass-clear').checked,
        frame_interval: $('c-fi').value, protect_page: $('c-protect').checked, links: state.links
      });
      msg('c-msg', 'Saving...');
      request('POST', '/api/config', body).then(function (r) {
        if (!r.ok) { msg('c-msg', describe(r.error), 'err'); return; }
        msg('c-msg', 'Saved. Reboot to apply the settings.', 'ok'); loadConfig();
      });
    });
    var reboot = function (id) {
      return function () {
        request('POST', '/api/reboot').then(function (r) {
          if (!r.ok) { msg(id, describe(r.error), 'err'); return; }
          msg(id, 'Rebooting... the page reloads when the gateway is back.', 'warn'); waitForReboot('/admin');
        });
      };
    };
    $('c-reboot').addEventListener('click', reboot('c-msg'));
    $('m-reboot').addEventListener('click', reboot('m-msg'));
    $('k-gen').addEventListener('click', function () {
      if ($('k-state').textContent.indexOf('set,') === 0 &&
          !confirm('Replace the command key? The add-on must get the new key, otherwise BMS writes are refused.')) return;
      request('POST', '/api/key/generate').then(function (r) {
        if (!r.ok) { msg('k-msg', describe(r.error), 'err'); return; }
        $('k-val').value = r.key; show('k-show', true);
        $('k-state').textContent = 'set, fingerprint ' + r.fingerprint;
        msg('k-msg', 'New key active. Copy it into the add-on now; it is not shown again.', 'warn');
      });
    });
    $('k-copy').addEventListener('click', function () {
      $('k-val').select();
      if (navigator.clipboard) navigator.clipboard.writeText($('k-val').value).catch(function () {});
      else document.execCommand('copy');
    });
    $('k-set').addEventListener('click', function () {
      var k = $('k-in').value.trim();
      if (!/^[0-9a-fA-F]{64}$/.test(k) || /^0+$/.test(k)) { msg('k-msg', describe('bad_key'), 'err'); return; }
      request('POST', '/api/key/set', encode([['key', k]])).then(function (r) {
        $('k-in').value = '';
        if (!r.ok) { msg('k-msg', describe(r.error), 'err'); return; }
        show('k-show', false); $('k-val').value = '';
        $('k-state').textContent = 'set, fingerprint ' + r.fingerprint; msg('k-msg', 'Key stored and active.', 'ok');
      });
    });
    $('p-go').addEventListener('click', function () {
      var e = checkPassword($('p-new').value, $('p-new2').value);
      if (e) { msg('p-msg', describe(e), 'err'); return; }
      request('POST', '/api/password', encode([['current_password', $('p-cur').value], ['new_password', $('p-new').value]]))
        .then(function (r) {
          ['p-cur', 'p-new', 'p-new2'].forEach(function (id) { $(id).value = ''; });
          if (!r.ok) { msg('p-msg', describe(r.error), 'err'); return; }
          state.csrf = r.csrf; msg('p-msg', 'Password changed; other sessions were logged out.', 'ok');
        });
    });
    $('o-go').addEventListener('click', function () {
      var f = $('o-file').files[0];
      if (!f) { msg('o-msg', 'Choose firmware.ota.bin first.', 'err'); return; }
      var xhr = new XMLHttpRequest();
      xhr.open('POST', '/api/ota');
      xhr.setRequestHeader('Content-Type', 'application/octet-stream');
      xhr.setRequestHeader('X-CSRF-Token', state.csrf);
      xhr.upload.onprogress = function (ev) {
        if (ev.lengthComputable) msg('o-msg', 'Uploading ' + Math.round(100 * ev.loaded / ev.total) + ' %...');
      };
      xhr.onload = function () {
        var r = {};
        try { r = JSON.parse(xhr.responseText); } catch (e) { r = { ok: false, error: 'http_' + xhr.status }; }
        if (!r.ok) { msg('o-msg', describe(r.error), 'err'); return; }
        msg('o-msg', 'Firmware accepted, rebooting...', 'ok'); waitForReboot('/admin');
      };
      xhr.onerror = function () { msg('o-msg', 'Upload failed (connection).', 'err'); };
      xhr.send(f);
    });
    $('m-logout').addEventListener('click', function () {
      request('POST', '/api/logout').then(function () { state.csrf = ''; boot(); });
    });
    $('m-reset').addEventListener('click', function () {
      if ($('m-confirm').value !== 'RESET') { msg('m-msg', describe('confirm'), 'err'); return; }
      request('POST', '/api/factory-reset', encode([['confirm', 'RESET']])).then(function (r) {
        if (!r.ok) { msg('m-msg', describe(r.error), 'err'); return; }
        msg('m-msg', 'Settings erased, rebooting into setup mode...', 'warn'); waitForReboot('/setup');
      });
    });
  }

  wire();
  boot();
})(this);
