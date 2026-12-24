/* JK BLE gateway page: decodes raw JK frames in the browser with window.JK_FIELD_TABLE.
 * Served from flash by the jk_ble_gateway component as /gateway.js. Also loadable in Node for tests
 * (module.exports). Read-only: the page only GETs /frames.json and /scan.
 *
 * Field table format (shared with the bridge, do not change):
 *   {version:1, groups:[{name, rows:[{key, label, app_label, frame, offset, type, scale, unit, variant, len?, bit?}]}]}
 *   type: u8|i8|u16|i16|u32|i32|str|hex (little endian), offset: bytes from frame start,
 *   variant: 24S|32S|both, len: for str/hex, bit: bit index (0 = LSB) for single-bit flags.
 */
(function (root) {
  'use strict';

  var SIZES = { u8: 1, i8: 1, u16: 2, i16: 2, u32: 4, i32: 4 };

  function hexToBytes(hex) {
    if (typeof hex !== 'string' || hex.length % 2) return null;
    var out = new Uint8Array(hex.length / 2);
    for (var i = 0; i < out.length; i++) {
      var v = parseInt(hex.substr(i * 2, 2), 16);
      if (isNaN(v)) return null;
      out[i] = v;
    }
    return out;
  }

  function readInt(b, off, type) {
    var n = SIZES[type];
    if (!n || off < 0 || off + n > b.length) return null;
    var v = 0;
    for (var i = n - 1; i >= 0; i--) v = v * 256 + b[off + i];
    if (type.charAt(0) === 'i') {
      var lim = Math.pow(2, 8 * n - 1);
      if (v >= lim) v -= 2 * lim;
    }
    return v;
  }

  function decimalsFor(scale) {
    if (!scale || scale >= 1) return 0;
    return Math.min(6, Math.ceil(-Math.log10(scale) - 1e-9));
  }

  // Returns the display text of one field, or null if the frame does not contain it
  function decodeField(row, b) {
    if (!b) return null;
    var off = row.offset;
    if (row.type === 'str') {
      var len = row.len || 16;
      if (off + len > b.length) return null;
      var s = '';
      for (var i = 0; i < len; i++) {
        var c = b[off + i];
        if (c === 0) break;
        s += c >= 0x20 && c < 0x7f ? String.fromCharCode(c) : '?';
      }
      return s;
    }
    if (row.type === 'hex') {
      var hl = row.len || 1;
      if (off + hl > b.length) return null;
      var h = '';
      for (var j = 0; j < hl; j++) h += (b[off + j] < 16 ? '0' : '') + b[off + j].toString(16);
      return h;
    }
    var v = readInt(b, off, row.type);
    if (v === null) return null;
    if (typeof row.bit === 'number') return (Math.floor(v / Math.pow(2, row.bit)) % 2) ? 'on' : 'off';
    var scale = typeof row.scale === 'number' ? row.scale : 1;
    var text = (v * scale).toFixed(decimalsFor(scale));
    return row.unit ? text + ' ' + row.unit : text;
  }

  // 24S/32S cell-info layout: an explicit per-link variant from the YAML wins; otherwise the software version in the
  // device-info frame decides like syssi jk02_protocol_version_for_software() (jk_bms_ble.cpp:1999-2004: major >= 11
  // -> JK02_32S), which is what selects the 16/32-byte shift in decode_jk02_cell_info_() (cpp:1059-1064, 1167).
  function variantOf(link, frames) {
    if (link.variant === '24S' || link.variant === '32S') return link.variant;
    var dev = frames[3];
    if (!dev) return null;
    var sw = decodeField({ type: 'str', offset: 30, len: 8 }, dev); // software version, cpp:2113-2116
    var major = parseInt(sw, 10);
    if (!major) return null;
    return major >= 11 ? '32S' : '24S';
  }

  // Merges rows that share a key (one per variant) into one display row, keeping the table order
  function buildModel(table) {
    var groups = [];
    ((table && table.groups) || []).forEach(function (g) {
      var rows = [];
      var byKey = {};
      (g.rows || []).forEach(function (r) {
        var m = byKey[r.key];
        if (!m) {
          m = { key: r.key, label: r.label, app_label: r.app_label, defs: {} };
          byKey[r.key] = m;
          rows.push(m);
        }
        m.defs[r.variant || 'both'] = r;
      });
      groups.push({ name: g.name, rows: rows });
    });
    return groups;
  }

  function cellText(mrow, frames, variant) {
    var def = (variant && mrow.defs[variant]) || mrow.defs.both;
    if (!def) return variant ? '' : '?';
    var b = frames[def.frame];
    if (!b) return '…';
    var t = decodeField(def, b);
    return t === null ? '' : t;
  }

  function fmtAge(ms) {
    if (typeof ms !== 'number') return '-';
    if (ms < 10000) return (ms / 1000).toFixed(1) + 's';
    if (ms < 120000) return Math.round(ms / 1000) + 's';
    return Math.round(ms / 60000) + 'm';
  }

  // Decodes the hex frames of one /frames.json link entry
  function framesOf(link) {
    var out = {};
    var f = link.frames || {};
    for (var t in f) {
      if (Object.prototype.hasOwnProperty.call(f, t)) {
        var b = hexToBytes(f[t].hex);
        if (b && b.length >= 300) out[t] = b;
      }
    }
    return out;
  }

  // Table view: fixed structure, only cell text changes. opts.setTimeout lets tests drive the highlight timer.
  function createView(doc, container, table, opts) {
    opts = opts || {};
    var later = opts.setTimeout || (typeof setTimeout !== 'undefined' ? setTimeout : function () {});
    var model = buildModel(table);
    var signature = null;
    var cells = {}; // key -> [td per link]
    var head = {}; // name -> [td per link]
    var stats = { writes: 0, builds: 0 };
    var lastState = [];

    function el(tag, cls, text) {
      var e = doc.createElement(tag);
      if (cls) e.className = cls;
      if (text !== undefined) e.textContent = text;
      return e;
    }

    function build(links) {
      stats.builds++;
      while (container.firstChild) container.removeChild(container.firstChild);
      cells = {};
      head = {};
      lastState = [];
      var t = el('table', 'grid');
      var thead = el('thead');
      [['bms', 'BMS'], ['mac', 'MAC'], ['state', 'Link'], ['age', 'Age c/s/d'], ['variant', 'Layout']].forEach(
        function (h) {
          var tr = el('tr', 'h-' + h[0]);
          tr.appendChild(el('th', 'lbl', h[1]));
          head[h[0]] = links.map(function () {
            var td = el(h[0] === 'bms' ? 'th' : 'td', 'v');
            tr.appendChild(td);
            return td;
          });
          thead.appendChild(tr);
        });
      t.appendChild(thead);
      var tbody = el('tbody');
      model.forEach(function (g) {
        var gr = el('tr', 'grp');
        var gh = el('th', 'grp', g.name);
        gh.colSpan = links.length + 1;
        gr.appendChild(gh);
        tbody.appendChild(gr);
        g.rows.forEach(function (r) {
          var tr = el('tr');
          var th = el('th', 'lbl', r.label);
          if (r.app_label) th.title = 'JK app: ' + r.app_label;
          tr.appendChild(th);
          cells[r.key] = links.map(function () {
            var td = el('td', 'v', '');
            tr.appendChild(td);
            return td;
          });
          tbody.appendChild(tr);
        });
      });
      t.appendChild(tbody);
      container.appendChild(t);
    }

    function set(td, text) {
      if (td.textContent === text) return false;
      td.textContent = text;
      stats.writes++;
      td.classList.add('chg');
      later(function () { td.classList.remove('chg'); }, 900);
      return true;
    }

    function update(data) {
      var links = (data && data.links) || [];
      var sig = links.map(function (l) { return l.address + '/' + l.mac_suffix; }).join(',');
      if (sig !== signature) {
        build(links);
        signature = sig;
      }
      links.forEach(function (l, i) {
        var frames = framesOf(l);
        var variant = variantOf(l, frames);
        var f = l.frames || {};
        set(head.bms[i], 'BMS ' + l.address);
        set(head.mac[i], l.configured === false ? 'no MAC' : '..:' + l.mac_suffix);
        set(head.state[i], l.state + (typeof l.rssi === 'number' ? ' ' + l.rssi + 'dBm' : ''));
        if (lastState[i] !== l.state) {
          if (lastState[i]) head.state[i].classList.remove('st-' + lastState[i]);
          head.state[i].classList.add('st-' + l.state);
          lastState[i] = l.state;
        }
        set(head.age[i], [2, 1, 3].map(function (k) { return f[k] ? fmtAge(f[k].age_ms) : '-'; }).join(' / '));
        set(head.variant[i], (variant || '?') + (l.variant === 'auto' ? ' (auto)' : ''));
        model.forEach(function (g) {
          g.rows.forEach(function (r) { set(cells[r.key][i], cellText(r, frames, variant)); });
        });
      });
      return stats;
    }

    return { update: update, stats: stats, cells: function () { return cells; } };
  }

  var api = {
    hexToBytes: hexToBytes,
    readInt: readInt,
    decodeField: decodeField,
    variantOf: variantOf,
    buildModel: buildModel,
    cellText: cellText,
    framesOf: framesOf,
    fmtAge: fmtAge,
    createView: createView
  };

  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  root.JKGW = api;

  // Browser bootstrap
  if (typeof document !== 'undefined' && typeof window !== 'undefined' && document.getElementById('grid')) {
    var view = createView(document, document.getElementById('grid'), window.JK_FIELD_TABLE);
    var status = document.getElementById('status');
    var busy = false;
    var poll = function () {
      if (busy) return;
      busy = true;
      fetch('/frames.json', { cache: 'no-store' })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          view.update(d);
          status.textContent = d.gateway_id + ' · up ' + fmtAge(d.uptime_ms) + ' · ' +
            new Date().toLocaleTimeString();
          status.className = 'ok';
        })
        .catch(function (e) {
          status.textContent = 'gateway unreachable (' + e + ')';
          status.className = 'err';
        })
        .then(function () { busy = false; });
    };
    poll();
    setInterval(poll, 2000);

    var scanBtn = document.getElementById('scanbtn');
    var scanOut = document.getElementById('scan');
    scanBtn.addEventListener('click', function () {
      fetch('/scan', { cache: 'no-store' }).then(function (r) { return r.json(); }).then(function (d) {
        while (scanOut.firstChild) scanOut.removeChild(scanOut.firstChild);
        var t = document.createElement('table');
        var hdr = document.createElement('tr');
        ['Name', 'MAC', 'RSSI', 'Seen', 'Configured as'].forEach(function (h) {
          var th = document.createElement('th');
          th.textContent = h;
          hdr.appendChild(th);
        });
        t.appendChild(hdr);
        (d.devices || []).sort(function (a, b) { return b.rssi - a.rssi; }).forEach(function (x) {
          var tr = document.createElement('tr');
          [x.name || '(no name)', x.mac, x.rssi + ' dBm', fmtAge(x.age_ms) + ' ago',
            x.configured_address >= 0 ? 'BMS ' + x.configured_address : '-'].forEach(function (v) {
            var td = document.createElement('td');
            td.textContent = v;
            tr.appendChild(td);
          });
          t.appendChild(tr);
        });
        scanOut.appendChild(t);
      });
    });
  }
})(typeof window !== 'undefined' ? window : globalThis);
