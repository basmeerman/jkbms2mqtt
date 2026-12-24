// Minimal YAML reader for the committed generator output
// (ha-dashboards/out/battery_bank_compact.yaml, written by PyYAML `yaml.dump`):
// block mappings, indentless block sequences, plain / single-quoted /
// double-quoted scalars wrapped over several lines, `|` literals, `[]`/`{}`.
// Test-only: the dev tooling has no YAML dependency and the add-on needs none.

const KEY = /^((?:[^\s'"#:][^:]*?)|'(?:[^']|'')*'|"(?:[^"\\]|\\.)*"):(?: (.*)|)$/;

function scalar(raw) {
  const t = raw.trim();
  if (t.startsWith("'")) return t.slice(1, -1).replace(/''/g, "'");
  if (t.startsWith('"')) return JSON.parse(t);
  if (t === "null" || t === "~" || t === "") return null;
  if (t === "true") return true;
  if (t === "false") return false;
  if (t === "[]") return [];
  if (t === "{}") return {};
  if (/^-?\d+$/.test(t)) return Number(t);
  if (/^-?\d+\.\d+$/.test(t)) return Number(t);
  return t;
}

function unquoteKey(k) {
  return k.startsWith("'") || k.startsWith('"') ? scalar(k) : k;
}

export function parseYaml(text) {
  const lines = [];
  for (const raw of text.split("\n")) {
    if (/^\s*(#.*)?$/.test(raw)) {
      lines.push({ indent: -1, text: "", raw });
      continue;
    }
    const indent = raw.length - raw.trimStart().length;
    lines.push({ indent, text: raw.slice(indent), raw });
  }
  let i = 0;
  const skipBlank = () => {
    while (i < lines.length && lines[i].indent === -1) i += 1;
  };
  const cur = () => {
    skipBlank();
    return lines[i];
  };
  const isSeq = (l) => l && (l.text === "-" || l.text.startsWith("- "));

  /** A scalar that may continue on following lines indented deeper than `parentIndent`. */
  function readScalar(first, parentIndent) {
    let s = first;
    i += 1;
    const quoted = s.startsWith("'") || s.startsWith('"');
    const closed = () => quoted && s.length > 1 && s.trimEnd().endsWith(s[0]) && !s.trimEnd().endsWith(`\\${s[0]}`);
    while (true) {
      if (quoted && closed()) break;
      skipBlank();
      const l = lines[i];
      if (!l || l.indent <= parentIndent) break;
      s += ` ${l.text}`;
      i += 1;
    }
    return scalar(s);
  }

  function readLiteral(header, parentIndent) {
    i += 1;
    const body = [];
    while (i < lines.length && (lines[i].indent === -1 || lines[i].indent > parentIndent)) {
      body.push(lines[i].raw);
      i += 1;
    }
    while (body.length && !body[body.length - 1].trim()) body.pop();
    const pad = Math.min(...body.filter((b) => b.trim()).map((b) => b.length - b.trimStart().length));
    const out = body.map((b) => b.slice(pad)).join("\n");
    return header.startsWith("|-") ? out : `${out}\n`;
  }

  function parseNode(indent) {
    const l = cur();
    if (!l || l.indent < indent) return null;
    return isSeq(l) ? parseSeq(l.indent) : parseMap(l.indent);
  }

  function valueAfterKey(rest, keyIndent) {
    if (rest === undefined || rest === "") {
      const n = cur();
      if (!n) return null;
      if (n.indent > keyIndent) return parseNode(n.indent);
      if (n.indent === keyIndent && isSeq(n)) return parseSeq(keyIndent);
      return null;
    }
    if (rest.startsWith("|")) return readLiteral(rest, keyIndent);
    return readScalar(rest, keyIndent);
  }

  function parseMap(indent) {
    const out = {};
    while (true) {
      const l = cur();
      if (!l || l.indent !== indent || isSeq(l)) break;
      const m = KEY.exec(l.text);
      if (!m) throw new Error(`yaml-lite: cannot parse line: ${l.raw}`);
      const key = unquoteKey(m[1]);
      if (m[2] === undefined || m[2] === "") {
        i += 1;
        out[key] = valueAfterKey("", indent);
      } else {
        out[key] = valueAfterKey(m[2], indent);
      }
    }
    return out;
  }

  function parseSeq(indent) {
    const out = [];
    while (true) {
      const l = cur();
      if (!l || l.indent !== indent || !isSeq(l)) break;
      const rest = l.text === "-" ? "" : l.text.slice(2);
      if (rest === "") {
        i += 1;
        out.push(parseNode(indent + 1));
      } else if (KEY.test(rest)) {
        // "- key: value": a mapping whose keys sit at indent + 2.
        l.indent = indent + 2;
        l.text = rest;
        out.push(parseMap(indent + 2));
      } else {
        out.push(readScalar(rest, indent));
      }
    }
    return out;
  }

  const doc = parseNode(0);
  if (cur()) throw new Error(`yaml-lite: trailing content: ${cur().raw}`);
  return doc;
}
