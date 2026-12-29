/* Native window chrome bridge (only active inside the DAYBOOK WebView host).
   Reports the active theme's masthead colours to the Python DWM titlebar. */
(() => {
  "use strict";
  if (!window.__DAYBOOK_DESKTOP_BRIDGE__) window.__DAYBOOK_DESKTOP_BRIDGE__ = true;
  else return;

  let last = "";
  function palette() {
    const style = getComputedStyle(document.documentElement);
    const read = name => style.getPropertyValue(name).trim();
    const theme = document.documentElement.dataset.theme || "rhine";
    const bg = read("--masthead-bg");
    const text = read("--masthead-ink");
    let border = read("--line");
    if (theme === "blue") border = read("--accent-strong") || border;
    return { theme, bg, text, border };
  }
  function report() {
    const api = window.pywebview && window.pywebview.api;
    if (!api || typeof api.set_titlebar_theme !== "function") return false;
    const p = palette();
    if (!p.bg || !p.text || !p.border) return false;
    const key = p.theme + "|" + p.bg + "|" + p.text + "|" + p.border;
    if (key === last) return true;
    last = key;
    try {
      Promise.resolve(api.set_titlebar_theme(p.theme, p.bg, p.text, p.border)).catch(() => { last = ""; });
    } catch (_) { last = ""; }
    return true;
  }
  window.addEventListener("notice-theme", () => { last = ""; report(); });
  window.addEventListener("pywebviewready", () => { last = ""; report(); });
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => { last = ""; report(); }, { once: true });
  } else {
    report();
  }
  // pywebview may expose its JS API after this script runs. Keep trying briefly.
  let tries = 0;
  const timer = setInterval(() => {
    if (report() || ++tries > 40) clearInterval(timer);
  }, 500);
})();
