"""The shipped `dashboard/review.js` in headless Chromium against a scripted Dashboard host, for `test_decision_host`:
what the page registers, requests and shows, with no server and no sign-in. A missing browser fails, never skips."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any, Optional

from tests._env import PLUGIN_ROOT
from tests.test_desktop_rail_chromium import _focus_module

# The public plugin SDK, whose `authedFetch` answers from the script. The page has no other way out: the content policy
# blocks and reports any request made without the SDK. Timers, animation frames and idle
# callbacks run on a virtual clock, so a late resend still shows.
HOST_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src file: 'unsafe-inline'"></head><body><script>
const seen = { registered: [], requests: [], outside: [], errors: [] }, components = [], timers = new Map();
let answers = [], clock = 0, timer = 0;
const realTimeout = window.setTimeout.bind(window), tick = () => new Promise((done) => realTimeout(done, 0));
const later = (repeat) => (fn, ms = 0, ...args) => {
  timers.set(++timer, { at: clock + Math.max(1, ms), every: repeat ? Math.max(1, ms) : 0, fn, args });
  return timer;
};
window.setTimeout = later(false);
window.setInterval = later(true);
window.requestAnimationFrame = (fn) => window.setTimeout(() => fn(clock), 16);
window.requestIdleCallback = (fn) => window.setTimeout(() => fn({ didTimeout: false, timeRemaining: () => 0 }), 1);
window.clearTimeout = window.clearInterval = window.cancelAnimationFrame = window.cancelIdleCallback = (id) => { timers.delete(id); };
addEventListener("error", (e) => seen.errors.push(String(e.message)));
addEventListener("unhandledrejection", (e) => seen.errors.push(String(e.reason)));
document.addEventListener("securitypolicyviolation", (e) => seen.outside.push(`${e.effectiveDirective} ${e.blockedURI}`));
window.__HERMES_PLUGIN_SDK__ = {
  React: { createElement: (type, props) => ({ type, props }) },
  hooks: { useRef: (value) => ({ current: value }), useEffect: (fn) => { window.__effects.push(fn); } },
  authedFetch: async (url, init = {}) => {
    seen.requests.push({ method: (init.method || "GET").toUpperCase(), url: String(url),
      headers: Object.fromEntries(new Headers(init.headers)), body: init.body ? JSON.parse(init.body) : null });
    if (!answers.length) throw new Error("the host has no answer for this request");
    const { status, body } = answers.shift();
    return { ok: status >= 200 && status < 300, status, json: async () => body, text: async () => JSON.stringify(body) };
  },
};
window.__effects = [];
window.__HERMES_PLUGINS__ = { register: (name, component) => { seen.registered.push(name); components.push(component); } };
async function settle() {
  await tick();
  for (let n = 0; n < 50 && timers.size; n++) {
    const [id, due] = [...timers].reduce((a, b) => (b[1].at < a[1].at ? b : a));
    clock = due.at;
    if (due.every) due.at += due.every; else timers.delete(id);
    due.fn(...due.args);
    await tick();
  }
  await tick();
}
const shown = (root) => ({ status: [...root.querySelectorAll("[role=status]")].map((s) => s.textContent),
  buttons: [...root.querySelectorAll("button")].map((b) => ({ label: b.textContent, disabled: b.disabled })) });
async function drive(script, label) {
  answers = script;
  try {
    for (const component of components) {
      const page = component(), root = document.createElement(page.type);
      page.props.ref.current = root;
      document.body.append(root);
      for (const effect of window.__effects.splice(0)) effect();
    }
    await settle();
    seen.ready = shown(document.body);
    if (label !== null) {
      [...document.querySelectorAll("button")].find((b) => b.textContent === label && !b.disabled).click();
      await settle();
    }
  } catch (e) { seen.errors.push(String(e)); }
  return { ...seen, settled: shown(document.body) };
}
</script><script src="REVIEW_JS"></script><script>window.__ready = true;</script></body></html>"""


def drive_review_pages(cases: list[tuple[str, list[tuple[int, Any]], Optional[str]]]) -> list[dict[str, Any]]:
    """What the page did for each ``(probe id, the host's (status, body) answers in order, label to click once)``, each
    in its own tab of one browser: ``registered`` names, SDK ``requests``, attempts ``outside`` it, ``errors``, and
    the ``ready`` and ``settled`` status and buttons."""
    mod = _focus_module()
    chrome = mod.media.find_chrome()
    with tempfile.TemporaryDirectory() as tmp:
        host = Path(tmp) / "host.html"
        host.write_text(HOST_PAGE.replace("REVIEW_JS", (PLUGIN_ROOT / "dashboard" / "review.js").as_uri()), encoding="utf-8")
        browser = mod.CdpPipe(chrome, 480, 800)
        try:
            results = []
            for probe_id, answers, label in cases:
                browser.open_page()
                browser.goto(f"{host.as_uri()}?probe={probe_id}")
                script = json.dumps([{"status": status, "body": body} for status, body in answers])
                results.append(dict(browser.evaluate(f"drive({script}, {json.dumps(label)})")))
            return results
        finally:
            browser.close()
