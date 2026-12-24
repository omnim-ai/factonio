// The Factonio page of the Hermes Dashboard (hidden tab `/factonio`): `/factonio?probe=<id>` reviews one disposable
// decision-host probe in the owner's signed-in Dashboard tab. Every request goes through the host SDK's
// `authedFetch`, which attaches the tab's own host sign-in; this page never reads, stores or sends a credential.
// A choice is recorded once. Only a complete view of this probe showing the receipt, or the server's own refusal,
// settles a submission: after a lost, ambiguous or malformed answer every choice stays locked and the only control
// re-reads without resending. A choice this browser cannot prepare (no strong request ID) is never sent, so it reads
// "Not sent" and every choice stays open.
// `/factonio?rejection=<item id>&version=<version>` reviews the owner's dismissal of one rejected round, or its undo,
// under the same rules: exactly the linked version is confirmable, and an old link never acts on a newer round.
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

  const ITEM = /^(review|specialist)_rejection-[0-9a-f]{16}$/, BINDING = /^[A-Za-z0-9_-]{1,128}$/;
  const PLUGIN = "/api/plugins/factonio";
  // What this page calls each choice: its title, its last button, what is recorded and what a refusal leaves standing.
  const WORDS = {
    dismiss: { title: "Review rejection", confirm: "Confirm dismissal", what: "dismissal was recorded",
      kept: "This round still needs a decision.",
      done: "See Being handled to undo." },
    undo: { title: "Undo dismissal", confirm: "Confirm undo", what: "dismissal was undone",
      kept: "The dismissal was not undone.",
      done: "Dismissal undone. This round is back in Needs you." },
  };
  const KINDS = { dismiss: "dismiss_rejection", undo: "undo_rejection_dismissal" };
  const LANES = { needs_you: "Needs you", handled: "Being handled", maintenance: "Maintenance" };

  // The item's confirmable choice, null when it has none, undefined when the answer cannot be trusted.
  function choiceOf(item, itemId) {
    if (!item || typeof item !== "object" || item.id !== itemId || !text(item.sentence)
        || !Object.hasOwn(LANES, item.lane)) return undefined;
    const c = item.rejection_choice;
    if (c === null || c === undefined) return null;
    const a = c.action, p = a && a.pins;
    const known = p && Object.hasOwn(KINDS, p.choice) && a.kind === KINDS[p.choice];
    if (!text(c.terms) || !known || !text(a.consequence_label) || !text(p.workstream) || !BINDING.test(p.version)
        || !BINDING.test(p.intent) || a.enabled !== true || a.endpoint !== `/v2/inbox/${itemId}/rejection`) return undefined;
    return { terms: c.terms, effect: a.consequence_label, pins: p, words: WORDS[p.choice] };
  }

  // Why `/status` lets nothing be confirmed here, or null: this Factonio must advertise the feature and this Dashboard
  // must take the owner's input. A served choice alone proves neither. Throws when `/status` says nothing of the input.
  function blockedBy(status) {
    if (!Array.isArray(status.capabilities) || !status.capabilities.includes("rejection_dismissal")) {
      return "Dismissal is unavailable: this Factonio does not offer it. Nothing can be confirmed here. Update Factonio, then reload.";
    }
    return status.decision_support.dashboard.owner_input === true ? null
      : "Owner confirmation is unavailable here. Use a supported, signed-in Hermes Dashboard.";
  }

  function mountRejection(root, itemId, version, send) {
    const title = el("h1", "Review rejection"), terms = el("pre"), effect = el("p"), buttons = el("div");
    const status = el("p", "Loading review\u2026"), alert = el("p");
    title.tabIndex = -1;
    title.style.fontSize = "1.25rem";
    title.style.fontWeight = "600";
    terms.style.whiteSpace = "pre-wrap";
    terms.style.overflowWrap = "anywhere";
    terms.style.font = "inherit";
    effect.id = "factonio-rejection-effect";
    buttons.className = "flex flex-wrap gap-2";
    status.setAttribute("role", "status");
    alert.setAttribute("role", "alert");
    root.replaceChildren(title, terms, effect, buttons, status, alert);
    const say = (message) => { status.textContent = message; alert.textContent = ""; };
    const fail = (message) => { status.textContent = ""; alert.textContent = message; };
    // Replaces the controls; keyboard focus on a removed one goes to the title, never to the page's top.
    function controls(...next) {
      const held = buttons.contains(document.activeElement);
      buttons.replaceChildren(...next);
      if (held) title.focus();
    }
    let busy = false, open = null;  // `open`: the shown choice until it is sent or cancelled
    const close = () => { open = null; effect.textContent = ""; controls(); };
    async function read(path) {
      const res = await send(PLUGIN + path);
      return { res, body: await res.json().catch(() => null) };
    }
    // The item as the server serves it now: {gone} | {item, choice} | {why} when it could not be read.
    async function current() {
      try {
        const { res, body } = await read(`/v2/inbox/${itemId}`);
        if (res.status === 404 && body && body.detail && body.detail.code === "not_found") return { gone: true };
        if (!res.ok) return { why: problem(res, body) };
        const item = body && body.item, choice = choiceOf(item, itemId);
        return choice === undefined ? { why: "The answer could not be read." } : { item, choice };
      } catch (e) { return { why: "The request did not complete." }; }
    }
    const where = (item) => `${LANES[item.lane]}. ${item.lane_reason || item.sentence}`;
    async function load() {
      if (busy) return;
      busy = true;
      close();
      terms.textContent = "";
      say("Loading review\u2026");
      const now = await current();
      let blocked = null, unread = now.why;
      if (now.choice && now.choice.pins.version === version) {
        try {
          const { res, body } = await read("/status");
          if (res.ok && body) blocked = blockedBy(body);
          else unread = "Owner confirmation support could not be read.";
        } catch (e) { unread = "Owner confirmation support could not be read."; }
      }
      busy = false;
      if (unread) {
        controls(button("Check again", load));
        fail(`Could not load the review: ${unread}`);
      } else if (now.gone) say("This review is no longer available. Return to Inbox.");
      else if (!now.choice) say(`This round cannot be dismissed or restored now. ${where(now.item)}`);
      else if (now.choice.pins.version !== version) {
        say("This round changed. Nothing recorded. Open the current review from Inbox.");
      } else show(now.choice, blocked);
    }
    function show(choice, blocked) {
      title.textContent = choice.words.title;
      terms.textContent = choice.terms;
      effect.textContent = choice.effect;
      if (blocked !== null) {
        say(blocked);
        return;
      }
      open = choice;
      const confirm = button(choice.words.confirm, () => submit(choice));
      confirm.setAttribute("aria-describedby", effect.id);
      controls(button("Cancel", cancel), confirm);
      say("Nothing changes until you confirm.");
      title.focus();
    }
    function cancel() {
      if (busy || !open) return;
      close();
      say("Cancelled. No decision made.");  // this page's action only: another tab may have decided meanwhile
      title.focus();
    }
    async function submit(choice) {
      if (busy || open !== choice) return;
      let key = null;
      try { key = globalThis.crypto.randomUUID(); } catch (e) { /* only a secure context has one */ }
      if (typeof key !== "string" || !UUID.test(key)) {
        fail("Not sent. This browser could not prepare the confirmation: open this page over https or localhost.");
        return;
      }
      busy = true;
      open = null;
      for (const b of buttons.querySelectorAll("button")) b.disabled = true;
      buttons.lastElementChild.textContent = "Saving\u2026";
      root.setAttribute("aria-busy", "true");
      say("Saving\u2026");
      let res = null, body = null;
      try {
        res = await send(`${PLUGIN}/v2/inbox/${itemId}/rejection`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ workstream: choice.pins.workstream, choice: choice.pins.choice, version: choice.pins.version,
            intent: choice.pins.intent, confirmed: true, idempotency_key: key }),
        });
        body = await res.json().catch(() => null);
      } catch (e) { res = null; }
      const recorded = Boolean(res && res.ok && body && body.ok === true && text(body.decision_id)
                               && body.choice === choice.pins.choice);
      const refused = Boolean(res && res.status >= 400 && res.status < 500 && body && body.detail && body.detail.code);
      const now = recorded || refused ? await current() : null;
      busy = false;
      root.removeAttribute("aria-busy");
      close();
      if (refused) {  // the round may have been decided elsewhere, so only a matching read says what stands
        const stands = Boolean(now.choice) && now.choice.pins.version === choice.pins.version;
        fail(`Not recorded. ${problem(res, body)} ${stands ? choice.words.kept : "Open the current review from Inbox."}`);
      }
      else if (recorded && now.item && settled(choice, now)) {
        say(choice.pins.choice === "undo" ? choice.words.done : `${where(now.item)} ${now.item.sentence} ${choice.words.done}`);
      } else if (recorded) {
        unsure("Recorded, but the current state could not be confirmed. Check again without resending.");
      } else unsure(`Could not verify whether ${choice.words.what}. Check again without resending.`);
      title.focus();
    }
    // The item now offers the opposite choice: the readback of exactly this transition.
    const settled = (choice, now) => Boolean(now.choice) && now.choice.pins.choice !== choice.pins.choice;
    function unsure(message) {
      controls(button("Check again", recheck));
      fail(message);
    }
    // After an uncertain answer: reads only, and says only what the server serves now.
    async function recheck() {
      if (busy) return;
      busy = true;
      for (const b of buttons.querySelectorAll("button")) b.disabled = true;
      say("Checking\u2026");
      const now = await current();
      busy = false;
      if (now.why) {
        unsure(`Still unknown: ${now.why} Check again without resending.`);
        return;
      }
      controls();
      say(now.gone ? "This review is no longer available. Return to Inbox."
        : `Current status: ${where(now.item)} Open a fresh review from Inbox for another decision.`);
    }
    if (!ITEM.test(itemId || "") || !BINDING.test(version || "")) {
      say("Invalid review link. Open the review from Inbox.");
      return;
    }
    root.addEventListener("keydown", (e) => { if (e.key === "Escape") cancel(); });
    load();
  }

  function FactonioPage() {
    const { React, hooks } = SDK;
    const ref = hooks.useRef(null);
    hooks.useEffect(() => {
      const query = new URLSearchParams(window.location.search);
      if (query.has("rejection")) mountRejection(ref.current, query.get("rejection"), query.get("version"), SDK.authedFetch);
      else mount(ref.current, query.get("probe"), SDK.authedFetch);
    }, []);
    return React.createElement("main", { ref, className: "flex max-w-xl flex-col gap-3 p-4" });
  }

  plugins.register("factonio", FactonioPage);
})();
