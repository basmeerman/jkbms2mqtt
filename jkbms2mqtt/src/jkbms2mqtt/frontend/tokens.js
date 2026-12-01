// Theme token layer (spec §7). Every surface and text colour is a --bbc-*
// token that maps to the active Home Assistant theme variables, with
// fallbacks equal to HA's default light theme. Accent colours have a light and
// a dark variant; which one applies is decided by `hass.themes.darkMode`
// (never by `prefers-color-scheme`, VIS-02) and set as `data-mode` on :host.

/** Share of text colour mixed into the card surface for inset tiles. */
export const INSET_MIX = 0.03;

/**
 * Accent families. Light variants are darkened so small value text keeps
 * ≥ 4.5:1 on a white card; dark variants are lightened for a #1c1c1c card.
 * Reference hues (spec §7): amber #ffc107, blue #42a5f5, green #4caf50,
 * orange #ff9800, purple #ab47bc, cyan #00bcd4, red #ef5350.
 */
export const ACCENTS = {
  light: {
    amber: "#956000",
    blue: "#1269a5",
    green: "#237b40",
    orange: "#a34f00",
    purple: "#85449e",
    cyan: "#087783",
    red: "#b72c38",
  },
  dark: {
    amber: "#ffca66",
    blue: "#69b9ff",
    green: "#79cf89",
    orange: "#ffb366",
    purple: "#d5a0ef",
    cyan: "#66d5df",
    red: "#ff818a",
  },
};

function accentBlock(mode) {
  return Object.entries(ACCENTS[mode])
    .map(([name, value]) => `--bbc-${name}: ${value};`)
    .join(" ");
}

/** Read the HA dark-mode flag; anything but an explicit `true` is light. */
export function isDarkMode(hass) {
  return hass?.themes?.darkMode === true;
}

/** Apply the mode attribute on a host element. Returns true when it changed. */
export function applyMode(host, hass) {
  const mode = isDarkMode(hass) ? "dark" : "light";
  if (host.getAttribute("data-mode") === mode) return false;
  host.setAttribute("data-mode", mode);
  return true;
}

export const TOKENS_CSS = `
:host {
  --bbc-background: var(--primary-background-color, #fafafa);
  --bbc-surface: var(--ha-card-background, var(--card-background-color, #ffffff));
  --bbc-text: var(--primary-text-color, #212121);
  --bbc-text-secondary: var(--secondary-text-color, #727272);
  --bbc-border: var(--ha-card-border-color, var(--divider-color, rgba(0, 0, 0, 0.12)));
  --bbc-inset: color-mix(in srgb, var(--bbc-text) ${INSET_MIX * 100}%, var(--bbc-surface));
  --bbc-radius: var(--ha-card-border-radius, 12px);
  --bbc-selection: var(--primary-color, #03a9f4);
  --bbc-warning: var(--warning-color, #ffa600);
  --bbc-error: var(--error-color, #db4437);
  /* Heading scale (3.1): one section heading size on every tab, equal to the
     native card title (so the native "BMS settings and details" card matches),
     and one subsection size. */
  --bbc-h-section: var(--ha-card-header-font-size, 24px);
  --bbc-h-sub: 1.1em;
  ${accentBlock("light")}
  display: block;
  color: var(--bbc-text);
  font-variant-numeric: tabular-nums;
}
:host([data-mode="dark"]) { ${accentBlock("dark")} }
`;

/** Shared component styles: every text element gets an explicit token colour. */
export const BASE_CSS = `
${TOKENS_CSS}
*, *::before, *::after { box-sizing: border-box; }
h1, h2, h3, h4, p, dt, dd, th, td, span, div, a, button, li { color: inherit; }
h2, h3, h4 { margin: 0; font-weight: 600; color: var(--bbc-text); }
p { margin: 0; }
.sect-h { font-size: var(--bbc-h-section); font-weight: 400; line-height: 1.25; letter-spacing: -0.012em; color: var(--bbc-text); }
.sub-h { font-size: var(--bbc-h-sub); font-weight: 600; color: var(--bbc-text); }
.card {
  background: var(--bbc-surface);
  color: var(--bbc-text);
  border: 1px solid var(--bbc-border);
  border-radius: var(--bbc-radius);
  padding: 16px;
}
.secondary, .reason, .lbl { color: var(--bbc-text-secondary); }
.reason { font-size: 0.8em; margin-left: 0.35em; }
.v { font-weight: 600; }
.v.missing { color: var(--bbc-text-secondary); }
.u { font-weight: 500; }
.amber { color: var(--bbc-amber); }
.blue { color: var(--bbc-blue); }
.green { color: var(--bbc-green); }
.orange { color: var(--bbc-orange); }
.purple { color: var(--bbc-purple); }
.cyan { color: var(--bbc-cyan); }
.red { color: var(--bbc-red); }
a.nav {
  display: block;
  color: inherit;
  text-decoration: none;
  border-radius: var(--bbc-radius);
  min-height: 44px;
}
a.nav:hover .card { border-color: var(--bbc-selection); }
a.nav:focus-visible, button:focus-visible, input:focus-visible {
  outline: 2px solid var(--bbc-selection);
  outline-offset: 2px;
}
/* Badges wrap (VIS-04): a long alarm list may never push a phone-width card
   wider than the screen. */
.badge {
  display: inline-block;
  max-width: 100%;
  min-width: 0;
  padding: 2px 8px;
  border: 1px solid var(--bbc-border);
  border-radius: 6px;
  font-size: 0.8em;
  line-height: 1.4;
  white-space: normal;
  overflow-wrap: anywhere;
  color: var(--bbc-text);
  background: var(--bbc-inset);
}
.badge.on { color: var(--bbc-green); border-color: var(--bbc-green); }
.badge.off, .badge.unknown { color: var(--bbc-text-secondary); }
.badge.unknown { border-style: dashed; }
.badge.alarm { color: var(--bbc-red); border-color: var(--bbc-error); font-weight: 600; }
/* A pack that is not current: the last value stays readable, grey and labelled "stale". */
.badge.stale { color: var(--bbc-text-secondary); border-color: var(--bbc-border); border-style: dashed; font-weight: 400; }
/* Old values stay visible but dimmed via the secondary colour (no opacity,
   which would break the 4.5:1 contrast floor). */
.stale .v { color: var(--bbc-text-secondary); }
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { transition: none !important; animation: none !important; }
}
`;
