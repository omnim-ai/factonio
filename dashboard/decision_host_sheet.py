"""The signed-in review page of a disposable decision-host probe (static page, no probe data inside).

The page reads the probe through ``GET /v2/decision-host/probes/{id}`` and records a choice through ``POST
.../choices`` with that choice's served ``intent``, same-origin in the owner's signed-in browser. A submission whose
answer is lost or ambiguous keeps every choice locked and offers only a read-only recheck until a read shows the
receipt. It renders every server value as text (never HTML), and its own policy allows only this one script,
same-origin fetches and no framing, navigation or forms.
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
  // A submission whose answer was lost or ambiguous may still commit after any number of open reads: it keeps every
  // choice locked until a read shows the probe's receipt. Only the server's own refusal proves nothing was recorded.
  let pending = null;
  function button(label, onClick) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = label;
    b.addEventListener("click", onClick);
    return b;
  }
  function unsure(last) {
    $("recheck").replaceChildren(button("Check again", recheck));
    say(`Outcome unknown: ${pending.why} Your ${pending.choice} choice may still be recorded, so no choice is ` +
        `offered until a check shows the receipt. ${last} Check again only reads the probe; nothing is resent.`);
  }
  function render(p) {
    if (p.receipt) pending = null;
    $("question").textContent = p.question;
    $("effect").textContent = p.effect;
    $("meta").textContent = `Probe ${p.id} · ${p.state} · expires ${p.expires_at} · terms ${p.terms_digest.slice(0, 12)}`;
    $("recheck").replaceChildren();
    const box = $("choices");
    box.replaceChildren();
    for (const c of p.choices) {
      const b = button(c.label, () => choose(p, c));
      b.disabled = pending !== null;
      box.append(b);
    }
    if (p.receipt) {
      say(`Recorded: ${p.receipt.choice} (receipt ${p.receipt.id}) via ${p.receipt.surface}. ` +
          `Session notice: ${p.continuation}.`);
    } else if (pending) {
      unsure(`Last check: ${p.state}, no receipt yet.`);
    } else {
      say(p.state === "open" ? "Choose once." : `This probe is ${p.state}; nothing can be recorded.`);
    }
  }
  async function load() {
    if (!api) { say("This is not a probe link."); return null; }
    let why = "the probe could not be read.";
    try {
      const res = await fetch(api + "?surface=dashboard", { credentials: "same-origin" });
      const body = await res.json().catch(() => null);
      if (res.ok && body) { render(body.request); return body.request; }
      why = problem(res, body);
    } catch (e) { /* the read itself failed */ }
    if (pending) unsure(`The check failed: ${why}`); else say(`Could not load this probe: ${why}`);
    return null;
  }
  async function recheck() {
    for (const b of $("recheck").querySelectorAll("button")) b.disabled = true;
    say("Checking…");
    await load();
  }
  async function choose(p, c) {
    for (const b of $("choices").querySelectorAll("button")) b.disabled = true;
    say("Recording…");
    pending = { choice: c.id, why: "the request did not complete." };
    let res = null, body = null;
    try {
      res = await fetch(api + "/choices?surface=dashboard", {
        method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ version: p.version, choice: c.id, inputs: {}, idempotency_key: crypto.randomUUID(),
                               intent: c.intent }),
      });
      body = await res.json().catch(() => null);
    } catch (e) { res = null; }
    if (res && res.ok && body) { pending = null; render(body.request); return; }
    const refused = res !== null && res.status >= 400 && res.status < 500
                    && Boolean(body && body.detail && body.detail.code);
    if (!refused) {
      if (res) pending.why = problem(res, body);
      await load();
      return;
    }
    pending = null;
    const why = problem(res, body);
    const now = await load();
    if (!now) say(`Not recorded: ${why} Reload to review the probe.`);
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
<div id="choices"></div><div id="recheck"></div><p id="status" role="status" aria-live="polite"></p>
</main><script>{SHEET_SCRIPT}</script></body></html>
"""
