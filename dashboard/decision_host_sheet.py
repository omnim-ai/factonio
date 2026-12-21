"""The signed-in review page of a disposable decision-host probe (static page, no probe data inside).

The page reads the probe through ``GET /v2/decision-host/probes/{id}`` and records a choice through ``POST
.../choices`` with that choice's served ``intent``, same-origin in the owner's signed-in browser. It renders every
server value as text (never HTML), and its own policy allows only this one script, same-origin fetches and no
framing, navigation or forms.
"""

from __future__ import annotations

import base64
import hashlib

SHEET_SCRIPT = r"""(() => {
  const m = location.pathname.match(/\/v2\/decision-host\/probes\/(d_[0-9a-f]{12})$/);
  const api = m ? location.pathname : null;
  const $ = (id) => document.getElementById(id);
  const say = (text) => { $("status").textContent = text; };
  const problem = (res, body) => (body && body.detail && body.detail.message) || `Request failed (${res.status}).`;
  function render(p) {
    $("question").textContent = p.question;
    $("effect").textContent = p.effect;
    $("meta").textContent = `Probe ${p.id} · ${p.state} · expires ${p.expires_at} · terms ${p.terms_digest.slice(0, 12)}`;
    const box = $("choices");
    box.replaceChildren();
    for (const c of p.choices) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = c.label;
      b.addEventListener("click", () => choose(p, c));
      box.append(b);
    }
    if (p.receipt) {
      say(`Recorded: ${p.receipt.choice} (receipt ${p.receipt.id}) via ${p.receipt.surface}. ` +
          `Session notice: ${p.continuation}.`);
    } else {
      say(p.state === "open" ? "Choose once." : `This probe is ${p.state}; nothing can be recorded.`);
    }
  }
  async function load() {
    if (!api) { say("This is not a probe link."); return null; }
    const res = await fetch(api + "?surface=dashboard", { credentials: "same-origin" });
    const body = await res.json().catch(() => null);
    if (!res.ok || !body) { say(problem(res, body)); return null; }
    render(body.request);
    return body.request;
  }
  async function choose(p, c) {
    for (const b of $("choices").querySelectorAll("button")) b.disabled = true;
    say("Recording…");
    let res = null, body = null;
    try {
      res = await fetch(api + "/choices?surface=dashboard", {
        method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ version: p.version, choice: c.id, inputs: {}, idempotency_key: crypto.randomUUID(),
                               intent: c.intent }),
      });
      body = await res.json().catch(() => null);
    } catch (e) { res = null; }
    if (res && res.ok && body) { render(body.request); return; }
    const why = res ? problem(res, body) : "the request did not complete.";
    // The choice may have been recorded before the answer was lost: show the probe as it is now.
    const now = await load().catch(() => null);
    if (!now) say(`Outcome unknown: ${why} Reload to check whether your choice was recorded.`);
    else if (!now.receipt) {
      say(`Not recorded: ${why} ` + (now.choices.length ? "Review the probe and choose again."
                                                         : `This probe is ${now.state}; nothing can be recorded.`));
    }
  }
  load().catch(() => say("Could not load this probe."));
})();"""

_HASH = base64.b64encode(hashlib.sha256(SHEET_SCRIPT.encode("utf-8")).digest()).decode("ascii")
SHEET_POLICY = ("default-src 'none'; " f"script-src 'sha256-{_HASH}'; style-src 'unsafe-inline'; connect-src 'self'; "
                "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
SHEET_HEADERS = {"Content-Security-Policy": SHEET_POLICY, "X-Content-Type-Options": "nosniff",
                 "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
SHEET_HTML = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Factonio decision probe</title>
<style>body{{font:16px/1.45 system-ui,sans-serif;margin:0;padding:16px;max-width:480px}}
button{{font:inherit;min-height:44px;min-width:120px;margin:8px 8px 0 0}}#meta{{color:#555;font-size:13px}}</style>
</head><body><main>
<h1>Decision probe</h1><p id="question">Loading…</p><p id="effect"></p><p id="meta"></p>
<div id="choices"></div><p id="status" role="status" aria-live="polite"></p>
</main><script>{SHEET_SCRIPT}</script></body></html>
"""
