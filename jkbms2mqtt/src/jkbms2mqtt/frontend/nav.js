// Navigation adapter (spec §2, NAV-03). A real <a href> is the primary
// mechanism (works with keyboard, middle-click, "open in new tab"); a plain
// left click is turned into an in-app navigation the documented way HA
// frontend listens for: history.pushState + a `location-changed` event.

import { esc } from "./format.js";

/** Only same-origin, absolute-path routes are accepted as card targets. */
export function safeRoute(route) {
  if (typeof route !== "string") return null;
  if (!route.startsWith("/") || route.startsWith("//")) return null;
  return route;
}

export function navigate(href, win = globalThis.window) {
  win.history.pushState(null, "", href);
  win.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
}

/** Click handler for `a.nav` elements inside a shadow root. */
export function onNavClick(ev) {
  if (ev.defaultPrevented || ev.button !== 0) return;
  if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
  const path = typeof ev.composedPath === "function" ? ev.composedPath() : [ev.target];
  const anchor = path.find((el) => el?.tagName === "A" && el.classList?.contains("nav"));
  if (!anchor) return;
  const href = anchor.getAttribute("href");
  if (!safeRoute(href)) return;
  ev.preventDefault();
  navigate(href);
}

/** Wrap inner markup in a navigation link when navigation is enabled. */
export function navWrap(innerHtml, route, label, enabled = true) {
  const href = enabled ? safeRoute(route) : null;
  if (!href) return innerHtml;
  const aria = label ? ` aria-label="${esc(label)}"` : "";
  return `<a class="nav" href="${esc(href)}"${aria}>${innerHtml}</a>`;
}
