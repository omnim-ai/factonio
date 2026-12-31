// The Factonio page of the Hermes Dashboard (hidden tab `/factonio`): `/factonio?probe=<id>` reviews one disposable
// decision-host probe in the owner's signed-in Dashboard tab. Every request goes through the host SDK's
// `authedFetch`, which attaches the tab's own host sign-in; this page never reads, stores or sends a credential.
// A choice is recorded once. Only a complete view of this probe showing the receipt, or the server's own refusal,
// settles a submission: after a lost, ambiguous or malformed answer every choice stays locked and the only control
// re-reads without resending. A choice this browser cannot prepare (no strong request ID) is never sent, so it reads
// "Not sent" and every choice stays open.
(() => {
  "use strict";
  const SDK = window.__HERMES_PLUGIN_SDK__;
  const plugins = window.__HERMES_PLUGINS__;
  if (!SDK || !plugins || typeof SDK.authedFetch !== "function") return;
  const PROBE = /^d_[0-9a-f]{12}$/;
  const text = (v) => typeof v === "string" && v.trim() !== "";
  // What both reviews build their page from.
  const el = (tag, value) => {
    const node = document.createElement(tag);
    if (value) node.textContent = value;
    return node;
  };
  function button(label, onClick) {
    const b = el("button", label);
    b.type = "button";
    b.className = "rounded border px-3 py-2";
    b.addEventListener("click", onClick);
    return b;
  }
  const problem = (res, body) => (body && body.detail && body.detail.message) || `Request failed (${res.status}).`;
  // A probe view this page can show for `probeId`: every rendered field present, a receipt exactly when decided.
  function usable(p, probeId) {
    if (!p || typeof p !== "object" || p.id !== probeId || !Array.isArray(p.choices)) return false;
    if (![p.state, p.question, p.effect, p.expires_at, p.terms_digest, p.version, p.continuation].every(text)) {
      return false;
    }
    if (!p.choices.every((c) => c && text(c.id) && text(c.label) && text(c.intent))) return false;
    const r = p.receipt;
    if (r === null) return p.state !== "decided";
    return Boolean(r) && p.state === "decided" && p.choices.length === 0 && PROBE.test(r.id) && text(r.choice)
      && text(r.surface);
  }
  const API = "/api/plugins/factonio/v2/decision-host/probes/";
  const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
  // The submission body with a fresh random request ID, or null when this browser cannot make a strong one
  // (`crypto.randomUUID` exists only in secure contexts: https or localhost).
  function prepare(p, c) {
    let key;
    try { key = globalThis.crypto.randomUUID(); } catch (e) { return null; }
    if (typeof key !== "string" || !UUID.test(key)) return null;
    return JSON.stringify({ version: p.version, choice: c.id, inputs: {}, idempotency_key: key, intent: c.intent });
  }

  function mount(root, probeId, send) {
    const question = el("p", "Loading\u2026"), effect = el("p"), meta = el("p"), choices = el("div");
    const recheckBox = el("div"), status = el("p");
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    meta.className = "text-sm text-muted-foreground";
    choices.className = recheckBox.className = "flex flex-wrap gap-2";
    const title = el("h1", "Decision probe");
    title.style.fontSize = "1.25rem";
    title.style.fontWeight = "600";
    root.replaceChildren(title, question, effect, meta, choices, recheckBox, status);
    const say = (text) => { status.textContent = text; };
    if (!PROBE.test(probeId || "")) {
      question.textContent = "";
      say("This is not a probe link. Open /factonio?probe=<probe id> in your signed-in Dashboard tab.");
      return;
    }
    const api = API + probeId;
    // An unsettled submission: `committed` when the server accepted it (2xx) but its receipt was not shown yet.
    let pending = null;
    function unsure(last) {
      recheckBox.replaceChildren(button("Check again", recheck));
      say(pending.committed
        ? `Recorded: the server accepted your ${pending.choice} choice, but its receipt could not be read yet. ` +
          `${last} Check again only reads the probe; nothing is resent.`
        : `Outcome unknown: ${pending.why} Your ${pending.choice} choice may still be recorded, so no choice is ` +
          `offered until a check shows the receipt. ${last} Check again only reads the probe; nothing is resent.`);
    }
    // Shows a usable view of this probe; false (pending kept) when the view is not usable or could not be shown.
    function show(p) {
      if (!usable(p, probeId)) return false;
      try { render(p); } catch (e) { return false; }
      return true;
    }
    function render(p) {
      question.textContent = p.question;
      effect.textContent = p.effect;
      meta.textContent = [`Probe ${p.id}`, p.state, `expires ${p.expires_at}`, `terms ${p.terms_digest.slice(0, 12)}`]
        .join(" \u00b7 ");
      recheckBox.replaceChildren();
      choices.replaceChildren();
      for (const c of p.choices) {
        const b = button(c.label, () => choose(p, c));
        b.disabled = pending !== null;
        choices.append(b);
      }
      if (p.receipt) {
        say(`Recorded: ${p.receipt.choice} (receipt ${p.receipt.id}) via ${p.receipt.surface}. ` +
            `Session notice: ${p.continuation}.`);
        pending = null;
      } else if (pending) {
        unsure(`Last check: ${p.state}, no receipt yet.`);
      } else {
        say(p.state !== "open" ? `This probe is ${p.state}; nothing can be recorded.`
          : p.reserved ? "This Desktop test's only attempt is reserved; no choice is recorded. This page only reads it."
          : p.desktop_test ? "Only Hermes Desktop can answer this test: Settings > Plugins > Factonio." : "Choose once.");
      }
    }
    async function load() {
      let why = "the probe could not be read.";
      try {
        const res = await send(api + "?surface=dashboard");
        const body = await res.json().catch(() => null);
        if (res.ok && show(body && body.request)) return body.request;
        if (!res.ok) why = problem(res, body);
      } catch (e) { /* the read itself failed */ }
      if (pending) unsure(`The check failed: ${why}`); else say(`Could not load this probe: ${why}`);
      return null;
    }
    async function recheck() {
      for (const b of recheckBox.querySelectorAll("button")) b.disabled = true;
      say("Checking\u2026");
      await load();
    }
    async function choose(p, c) {
      const submission = prepare(p, c);
      if (submission === null) {
        say(`Not sent: this browser could not prepare your ${c.id} choice (it could not create a secure request ` +
            "ID). Nothing was sent or recorded. Open this page in a Dashboard tab served over https or localhost, " +
            "then choose again.");
        return;
      }
      for (const b of choices.querySelectorAll("button")) b.disabled = true;
      say("Recording\u2026");
      pending = { choice: c.id, why: "the request did not complete.", committed: false };
      let res = null, body = null;
      try {
        res = await send(api + "/choices?surface=dashboard", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: submission,
        });
        body = await res.json().catch(() => null);
      } catch (e) { res = null; }
      // An accepted answer settles only as this choice's receipt; otherwise the read below reconciles it.
      const mine = res && res.ok && body && body.request && body.request.receipt;
      if (mine && body.request.receipt.choice === c.id && show(body.request)) return;
      const refused = res !== null && res.status >= 400 && res.status < 500
                      && Boolean(body && body.detail && body.detail.code);
      if (!refused) {
        if (res && res.ok) pending.committed = true;
        else if (res) pending.why = problem(res, body);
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
  }

  function FactonioPage() {
    const { React, hooks } = SDK;
    const ref = hooks.useRef(null);
    hooks.useEffect(() => {
      const query = new URLSearchParams(window.location.search);
      mount(ref.current, query.get("probe"), SDK.authedFetch);
    }, []);
    return React.createElement("main", { ref, className: "flex max-w-xl flex-col gap-3 p-4" });
  }

  plugins.register("factonio", FactonioPage);
})();
