"""Characterization pin of the README capture harness scene routing (`/__harness/mock-data.js`), in headless Chromium.

Seven scene families answer `/status` and `/v2/*` reads: `dependencies` (sidebar), `work-deps` (dashboard), `cards`,
`verify`, `retry`, `retry-limit` and `interventions`. Every scene, including the schema-excluded `verify-legacy` and
`retry-limit-unknown`, is read two ways with the page clock fixed before any module evaluates:

- `direct`: the exported scene constructor's `answer(route, query)` in a freshly evaluated module;
- `composed`: `v2Fixture(path)` on the scene's own booted page (the scene answer, then the page's base answer, then the
  default rail and `/v2` fixtures), the boundary `bootPlugin`'s `ctx.rest` serves.

Each read covers list scopes (absent, session, global), status presence (blank too), every listed detail and inbox item,
misses and fallthrough, the optional inbox, taxonomy and trail routes, repeat reads, and the Retry decision and
intervention re-check state transitions with a fresh instance afterwards. The `*SceneFixtures()` entries and
representative page request traces at `window.__ready` are pinned too. Every answer is fingerprinted from a canonical
serialization that keeps missing (`<undefined>`) and `null` fields apart and marks promise outcomes; the expectations in
`capture_scene_routing.json` were recorded on the unmodified harness and are frozen.

Regenerate only on an intended fixture change: write `json.dumps(_fingerprints(), indent=1, sort_keys=True)` plus a
newline to that file.
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path
from typing import Any

from tests.test_desktop_rail_chromium import _probe

EXPECTED = Path(__file__).with_name("capture_scene_routing.json")
FIXED_NOW_MS = 1797681600000  # 2026-12-19T12:00:00Z
EMPTY_GLOBAL_LIST = "value ws=global:0"

SCENES: dict[str, tuple[str, ...]] = {
    "dependencies": ("dependencies", "dependencies-open", "dependencies-no-plan", "dependencies-stress", "dependencies-legacy",
                     "dependencies-ids"),
    "work-deps": ("dependencies", "dependencies-no-plan", "dependencies-stress", "dependencies-legacy", "dependencies-stacked",
                  "dependencies-stacked-no-plan"),
    "cards": ("cards",),
    "verify": tuple(f"verify-{n}" for n in ("pending", "running", "pass", "disagreement", "failure", "missing", "plain", "blocked",
                                             "stale", "fastpath", "legacy", "local")),
    "retry": tuple(f"retry-{n}" for n in ("1", "2", "3", "4", "5", "6", "7", "all", "fallback", "reruns")),
    "retry-limit": tuple(f"retry-limit-{n}" for n in ("all", "owner", "running", "not-started", "disabled", "unknown", "decide")),
    "interventions": ("decision", "recovery", "recovery-cleared", "long", "missing", "answer"),
}
# The page each family's scenes boot on (`retry-limit` and `interventions` serve both).
PAGES = {"dependencies": ("sidebar",), "work-deps": ("dashboard",), "cards": ("sidebar",), "verify": ("sidebar",),
         "retry": ("sidebar",), "retry-limit": ("sidebar", "dashboard"), "interventions": ("sidebar", "dashboard")}
CHECKS = ("not_checked", "present", "unavailable")  # the recovery re-check states (`&check=`)
TRACED = {("sidebar", "dependencies"), ("dashboard", "dependencies"), ("sidebar", "cards"), ("sidebar", "verify-pass"),
          ("sidebar", "retry-all"), ("sidebar", "retry-limit-all"), ("dashboard", "retry-limit-owner"), ("sidebar", "decision"),
          ("dashboard", "decision")}

# Installed before every document: a constant clock (`Date.now()`, `new Date()`) and the request log copied the moment
# the page sets `window.__ready` (the settled point of a trace).
CLOCK_JS = r"""(() => {
  const T = __NOW__, D = Date;
  function FixedDate(...a) { if (!new.target) return new D(T).toString(); return a.length ? new D(...a) : new D(T); }
  FixedDate.prototype = D.prototype; FixedDate.now = () => T; FixedDate.parse = D.parse; FixedDate.UTC = D.UTC;
  globalThis.Date = FixedDate;
  let ready;
  Object.defineProperty(window, '__ready', { configurable: true, get: () => ready, set(v) {
    ready = v; if (v === true) window.__routingTrace = JSON.parse(JSON.stringify(window.__harnessRequests ?? [])); } });
})()""".replace("__NOW__", str(FIXED_NOW_MS))

# `window.__routing(mode, args)` -> `{case id: "<kind>[ <shape>] <sha256/12>"}`.
ROUTING_JS = r"""window.__routing = async (mode, args) => {
  const m = await import(mode === 'direct' ? `/__harness/mock-data.js?routing=${args.fresh}` : '/__harness/mock-data.js');
  const canon = v => v === undefined ? '"<undefined>"' : typeof v === 'function' ? '"<function>"'
    : typeof v === 'number' && !Number.isFinite(v) ? `"<${v}>"` : v === null || typeof v !== 'object' ? JSON.stringify(v)
    : Array.isArray(v) ? `[${v.map(canon).join(',')}]` : `{${Object.keys(v).map(k => `${JSON.stringify(k)}:${canon(v[k])}`).join(',')}}`;
  const hex = async s => [...new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(s)))].slice(0, 6)
    .map(b => b.toString(16).padStart(2, '0')).join('');
  const shape = v => !v || typeof v !== 'object' ? '' : Array.isArray(v.workstreams) ? ` ws=${v.scope}:${v.workstreams.length}`
    : Array.isArray(v.items) ? ` items=${v.scope ?? '-'}:${v.items.length}` : Array.isArray(v.units) ? ` units=${v.units.length}` : '';
  const out = {};
  const put = async (id, kind, v) => { let k = id; for (let n = 2; k in out; n++) k = `${id} #${n}`; out[k] = `${kind}${shape(v)} ${await hex(canon(v))}`; };
  /** One read: its value, a resolved / rejected / still pending promise, or undefined. */
  const rec = async (prefix, ask, route, query) => {
    const id = `${prefix} ${route}${query ? `?${query}` : ''}`;
    let v = ask(route, query), kind = v === undefined ? 'undefined' : 'value';
    if (v && typeof v.then === 'function') {
      const timeout = new Promise(r => setTimeout(() => r({ pending: true }), 50));
      const got = await Promise.race([v.then(value => ({ value }), error => ({ error })), timeout]);
      kind = got.pending ? 'pending' : 'error' in got ? `rejected ${got.error?.status}` : 'resolved';
      v = got.pending ? null : 'error' in got ? got.error : got.value;
    }
    await put(id, kind, v);
    return kind === 'value' || kind === 'resolved' ? v : undefined;
  };
  const LIST = ['', 'scope=session', 'scope=global', `scope=session&session_id=${m.RAIL_SESSION}`, 'cursor=c1&limit=20&scope=session',
    'status=', 'status=in_progress', 'scope=session&status=', 'scope=global&status=done'];
  const INBOX = ['', 'scope=session', 'scope=global', `scope=session&session_id=${m.RAIL_SESSION}`, 'status='];
  const MISSES = ['/v2/workstreams/', '/v2/workstreams/not-a-workstream', '/v2/inbox/not-an-item', '/v2/unknown', '/v2/events', '/v2/refresh',
    '/v2/repos', '/workstreams/not-a-workstream/done'];
  const listed = async (prefix, ask, query = 'scope=session') => ((await rec(prefix, ask, '/v2/workstreams', query))?.workstreams ?? []).map(w => w.workstream);
  /** Every stateless read, then all of them again (`<prefix> repeat`); returns the listed Workstreams and inbox items. */
  const sweep = async (prefix, ask) => {
    const ids = new Set(), items = new Set();
    for (const pass of [prefix, `${prefix} repeat`]) {
      for (const q of LIST) for (const w of (await rec(pass, ask, '/v2/workstreams', q))?.workstreams ?? []) ids.add(w.workstream);
      for (const q of INBOX) for (const i of (await rec(pass, ask, '/v2/inbox', q))?.items ?? []) items.add(i.id);
      await rec(pass, ask, '/v2/meta/taxonomy', '');
      await rec(pass, ask, '/status', '');
      const [ws = 'not-a-workstream'] = ids;
      for (const q of ['', `workstream=${ws}`, `workstream=${ws}&unit=pr%3A1`, `workstream=${ws}&preset=human&limit=5`]) await rec(pass, ask, '/v2/trail', q);
      for (const w of ids) await rec(pass, ask, `/v2/workstreams/${w}`, '');
      for (const [suffix, q] of [['', 'scope=session'], ['/extra', '']]) await rec(pass, ask, `/v2/workstreams/${ws}${suffix}`, q);
      for (const i of items) await rec(pass, ask, `/v2/inbox/${encodeURIComponent(i)}`, '');
      for (const p of MISSES) await rec(pass, ask, p, '');
    }
    return { ids: [...ids], items: [...items] };
  };
  /** The reads a transition changes: the session list and inbox, taxonomy, `/status` and every detail. */
  const reads = async (prefix, ask, ids, items) => {
    for (const w of await listed(prefix, ask)) ids.add(w);
    for (const i of (await rec(prefix, ask, '/v2/inbox', 'scope=session'))?.items ?? []) items.add(i.id);
    await rec(prefix, ask, '/v2/meta/taxonomy', '');
    await rec(prefix, ask, '/status', '');
    for (const w of ids) await rec(prefix, ask, `/v2/workstreams/${w}`, '');
    for (const i of items) await rec(prefix, ask, `/v2/inbox/${encodeURIComponent(i)}`, '');
  };
  /** Answer the recommendation, then try a different answer. The overview tests stale terms. */
  const transition = async (prefix, ask, family, seen) => {
    const ids = new Set(seen.ids), items = new Set(seen.items);
    const retry = family === 'retry-limit' || prefix.includes('interventions:answer/');
    const item = retry && ask('/v2/inbox', 'scope=session').items.find(i => i.kind === 'decision' || i.kind === 'reply_blocked');
    const act = retry ? ['/v2/decide'] : [...items].map(i => `/v2/inbox/${i}/recheck`);
    const recommended = item && item.intervention.options.find(o => o.recommended).id;
    await reads(`${prefix} before`, ask, ids, items);
    for (const step of ['after', 'again']) {
      if (retry) {
        const pins = item && item.actions.find(a => (a.pins.option === recommended) === (step === 'after')).pins;
        const body = { ...pins, confirmed: true, note: 'Follow the assessment.' };
        if (prefix.includes('retry-limit-all/')) body.digest = '0'.repeat(64);
        (window.__harnessRequests ??= []).push({ method: 'POST', path: act[0], body });
      }
      for (const p of act) await rec(`${prefix} act`, ask, p, '');
      await reads(`${prefix} ${step}`, ask, ids, items);
    }
  };
  if (mode === 'composed') {
    const ask = (route, query) => m.v2Fixture(query ? `${route}?${query}` : route);
    const seen = await sweep(args.prefix, ask);
    if (args.family === 'retry-limit' || args.family === 'interventions') await transition(args.prefix, ask, args.family, seen);
    return { cases: out, trace: window.__routingTrace ?? null, now: [Date.now(), new Date().getTime()] };
  }
  const make = {
    dependencies: n => [[n, m.dependenciesScene(n)]], 'work-deps': n => [[n, m.workDepsScene(n)]], cards: n => [[n, m.cardsScene(n)]],
    verify: n => [[n, m.verifyScene(n)]], retry: n => [[n, m.retryScene(n)]],
    'retry-limit': n => ['sidebar', 'dashboard'].map(p => [`${n}/${p}`, m.retryLimitScene(n, p)]),
    interventions: n => ['sidebar', 'dashboard'].flatMap(s => (n === 'recovery' ? args.checks : [args.checks[0]]).map(c => [`${n}/${s}/${c}`, m.interventionScene(n, s, c)])),
  };
  for (const [family, names] of Object.entries(args.scenes)) {
    for (const miss of [null, '', 'nope', `${names[0]}-nope`]) for (const [id, scene] of make[family](miss)) await put(`direct ${family}:${id} :scene`, scene === undefined ? 'undefined' : 'value', scene);
    for (const name of names) for (const [id, scene] of make[family](name)) {
      const prefix = `direct ${family}:${id}`, ask = (route, query) => scene.answer(route, query);
      await put(`${prefix} :scene`, 'value', scene);
      const seen = await sweep(prefix, ask);
      if (family !== 'retry-limit' && family !== 'interventions') continue;
      await transition(prefix, ask, family, seen);
      const [[, fresh]] = make[family](name).filter(([i]) => i === id);
      await listed(`${prefix} fresh`, (route, query) => fresh.answer(route, query));
    }
  }
  const all = [...m.verifySceneFixtures(), ...m.interventionSceneFixtures(), ...m.cardsSceneFixtures(), ...m.retrySceneFixtures(),
    ...m.retryLimitSceneFixtures(), ...m.dependenciesSceneFixtures(), ...m.workDepsSceneFixtures()];
  for (const [key, [model, payload]] of all) await rec('fixtures', () => (payload && typeof payload.then === 'function' ? payload : [model, payload]), key, '');
  return { cases: out, fixtures: all.length, distinct: new Set(all.map(e => e[0])).size, now: [Date.now(), new Date().getTime()] };
};"""


def _navigate_plain(page: Any, url: str) -> None:
    """Load a document that sets no `window.__ready` (the bare mock-data module)."""
    page.send("Page.navigate", {"url": url})
    for _ in range(300):
        if page.evaluate(f"location.href === {json.dumps(url)} && document.readyState === 'complete'"):
            return
        page.settle(20)
    raise TimeoutError(url)


def _run(mod: Any, page: Any, base: str) -> dict[str, Any]:
    page.send("Page.enable")
    page.send("Page.addScriptToEvaluateOnNewDocument", {"source": CLOCK_JS})
    out: dict[str, Any] = {"composed": {}, "traces": {}, "now": set()}
    for family, names in SCENES.items():
        for surface in PAGES[family]:
            for name in names:
                for check in CHECKS if name == "recovery" else (None,):
                    page.goto(f"{base}/__harness/{surface}.html?scene={name}" + (f"&check={check}" if check else ""))
                    page.evaluate(ROUTING_JS)
                    prefix = f"composed {family}:{name}/{surface}" + (f"/{check}" if check else "")
                    got = page.evaluate(f"window.__routing('composed', {json.dumps({'prefix': prefix, 'family': family})})")
                    out["composed"].update(got["cases"])
                    out["now"].add(tuple(got["now"]))
                    if (surface, name) in TRACED and check in (None, "not_checked"):
                        out["traces"][f"{surface} {name}"] = got["trace"]
    direct = []
    for fresh in ("a", "b"):  # two fresh module evaluations, a page load apart
        _navigate_plain(page, f"{base}/__harness/mock-data.js")
        page.evaluate(ROUTING_JS)
        direct.append(page.evaluate(f"window.__routing('direct', {json.dumps({'fresh': fresh, 'scenes': SCENES, 'checks': CHECKS})})"))
        out["now"].add(tuple(direct[-1]["now"]))
    out["direct"] = direct
    return out


def _trace_rows(trace: list[dict[str, Any]]) -> list[str]:
    return [f"{r['at']} {r['method']} {r['path']} {json.dumps(r['body'], sort_keys=True)}" for r in trace]


# A derived read and the read it is stored against (the first matching rule): kept in the expectations only when it
# answers differently, so an unchanged answer stays pinned through its base and a new difference shows up as a case.
DERIVED = tuple((re.compile(p), r) for p, r in (
    (r" repeat ", " "),  # the second pass of every stateless read
    (r"^(direct retry-limit:\S+)/dashboard (?!:scene$)", r"\1/sidebar "),  # `page` only changes the returned `page`
    (r" (?:after|again) ", " before "),  # a read after a transition
    (r"(/v2/(?:workstreams|inbox))\?scope=session&session_id=\w+$", r"\1?scope=session"),
    (r"/v2/workstreams\?cursor=c1&limit=20&scope=session$", "/v2/workstreams?scope=session"),
    (r"/v2/workstreams\?(?:status=in_progress|scope=session&status=|scope=global&status=done)$", "/v2/workstreams?status="),
    (r"/v2/inbox\?status=$", "/v2/inbox"),
    (r"(/v2/workstreams/[^/?]+)\?scope=session$", r"\1"),
    (r"/v2/trail\?.+$", "/v2/trail"),
    (r" (?:/v2/workstreams/|/v2/workstreams/[^/?]+/extra|/v2/inbox/not-an-item|/v2/unknown|/v2/events|/v2/refresh|/v2/repos"
     r"|/workstreams/not-a-workstream/done)$", " /v2/workstreams/not-a-workstream"),
))


def _derived(key: str) -> str | None:
    """The case `key` is stored against, or None when it is always stored."""
    for pattern, repl in DERIVED:
        if pattern.search(key):
            return pattern.sub(repl, key, count=1)
    return None


def _fingerprints(runs: dict[str, Any] | None = None) -> dict[str, Any]:
    """The stored expectations: `{group: {read: "<kind>[ <shape>] <sha256/12>"}}` (a derived read only when it differs
    from its base read), a page trace one row per request."""
    runs = runs if runs is not None else _probe("shim", _run)
    out: dict[str, Any] = {f"trace {page}": _trace_rows(trace) for page, trace in runs["traces"].items()}
    cases = {**runs["direct"][0]["cases"], **runs["composed"]}
    for key, value in cases.items():
        if (base := _derived(key)) is None or cases.get(base) != value:
            split = re.fullmatch(r"(.*?) ([/:].*)", key)
            assert split is not None, key
            out.setdefault(split[1], {})[split[2]] = value
    return out


def _flat(groups: dict[str, Any]) -> dict[str, str]:
    return {f"{g} {k}": v for g, reads in groups.items() if isinstance(reads, dict) for k, v in reads.items()}


class TestCaptureSceneRouting(unittest.TestCase):
    runs: dict[str, Any]
    cases: dict[str, str]
    got: dict[str, Any]
    expected: dict[str, Any]

    @classmethod
    def setUpClass(cls) -> None:
        cls.runs = _probe("shim", _run)
        cls.cases = {**cls.runs["direct"][0]["cases"], **cls.runs["composed"]}
        cls.got = _fingerprints(cls.runs)
        cls.expected = json.loads(EXPECTED.read_text(encoding="utf-8"))

    def test_every_case_matches_the_unmodified_harness(self):
        got, expected = _flat(self.got), _flat(self.expected)
        self.assertGreater(len(expected), 2500)
        missing, extra = sorted(set(expected) - set(got)), sorted(set(got) - set(expected))
        changed = sorted(k for k in set(expected) & set(got) if expected[k] != got[k])
        detail = [f"{k}: expected {expected[k]!r}, got {got[k]!r}" for k in changed[:25]]
        self.assertEqual((missing[:25], extra[:25], len(changed)), ([], [], 0), "\n".join(detail))

    def test_representative_page_traces_match_at_the_settled_point(self):
        traces = {k: v for k, v in self.got.items() if k.startswith("trace ")}
        self.assertEqual(set(traces), {f"trace {p} {n}" for p, n in TRACED})
        self.assertTrue(all(traces.values()))
        self.assertEqual(traces, {k: v for k, v in self.expected.items() if k.startswith("trace ")})

    def test_repeat_reads_and_the_dashboard_retry_limit_scene_answer_like_their_stored_read(self):
        derived = {k: b for k in self.cases if (b := _derived(k)) is not None and (" repeat " in k or "/dashboard " in k and k.startswith("direct "))}
        self.assertGreater(len(derived), 2000)
        for key, base in derived.items():
            with self.subTest(case=key):
                self.assertEqual(self.cases[key], self.cases[base])

    def test_the_clock_is_fixed_before_module_evaluation_and_fresh_modules_agree(self):
        self.assertEqual(self.runs["now"], {(FIXED_NOW_MS, FIXED_NOW_MS)})
        first, second = self.runs["direct"]
        self.assertEqual(first["cases"], second["cases"])

    def test_the_seven_families_cover_every_scene_and_the_out_of_schema_variants(self):
        for family, names in SCENES.items():
            for name in names:
                with self.subTest(family=family, scene=name):
                    self.assertTrue([k for k in self.cases if k.startswith(f"direct {family}:{name}")])
                    self.assertTrue([k for k in self.cases if k.startswith(f"composed {family}:{name}/")])
        for variant in ("direct verify:verify-legacy /v2/workstreams?scope=session", "direct retry-limit:retry-limit-unknown/sidebar /v2/workstreams?scope=session"):
            self.assertTrue(self.cases[variant].startswith("value ws=session:1 "), variant)

    def test_fixture_entries_are_pinned_without_collisions(self):
        first = self.runs["direct"][0]
        self.assertEqual((first["fixtures"], first["distinct"]), (208, 208))
        fixtures = {k: v for k, v in self.cases.items() if k.startswith("fixtures ")}
        self.assertEqual(len(fixtures), 208)
        self.assertEqual([k for k, v in fixtures.items() if v.startswith(("undefined", "rejected", "pending"))], [])

    def test_a_status_query_answers_the_empty_global_list_in_every_family(self):
        for family, names in SCENES.items():
            for name in names:
                prefix = f"direct {family}:{name}" + {"retry-limit": "/sidebar", "interventions": "/sidebar/not_checked"}.get(family, "")
                for q in ("status=", "status=in_progress", "scope=session&status=", "scope=global&status=done"):
                    with self.subTest(family=family, scene=name, query=q):
                        self.assertTrue(self.cases[f"{prefix} /v2/workstreams?{q}"].startswith(EMPTY_GLOBAL_LIST + " "))

    def test_misses_stay_undefined_directly_and_fall_through_when_composed(self):
        for family, names in SCENES.items():
            for name in names:
                prefix = f"direct {family}:{name}" + {"retry-limit": "/sidebar", "interventions": "/sidebar/not_checked"}.get(family, "")
                with self.subTest(family=family, scene=name):
                    self.assertEqual(self.cases[f"{prefix} /v2/workstreams/not-a-workstream"].split()[0], "undefined")
                    self.assertEqual(self.cases[f"{prefix} /v2/unknown"].split()[0], "undefined")
        # Composed, the default `/v2/refresh` answers every scene, which never does.
        refresh = {v for k, v in self.cases.items() if k.startswith("composed ") and k.endswith(" /v2/refresh")}
        self.assertEqual(len(refresh), 1, refresh)
        self.assertTrue(next(iter(refresh)).startswith("value "))

    def test_answer_changes_the_list_and_inbox_once_and_a_different_answer_is_refused(self):
        for name in SCENES["retry-limit"]:
            prefix = f"direct retry-limit:{name}/sidebar"
            with self.subTest(scene=name):
                accepted = name in ("retry-limit-owner", "retry-limit-decide", "retry-limit-disabled")
                self.assertEqual(self.cases[f"{prefix} act /v2/decide"].split()[:-1], ["value"] if accepted else ["rejected", "409"])
                self.assertEqual(self.cases[f"{prefix} act /v2/decide #2"].split()[:-1], ["rejected", "409"])
                self.assertEqual(self.cases[f"{prefix} fresh /v2/workstreams?scope=session"], self.cases[f"{prefix} before /v2/workstreams?scope=session"])
                for path in ("workstreams", "inbox"):
                    before, after, again = (self.cases[f"{prefix} {step} /v2/{path}?scope=session"] for step in ("before", "after", "again"))
                    self.assertEqual(after != before, accepted)
                    self.assertEqual(again, after)


DRAFT_JS = r"""(async () => {
  const settle = () => new Promise(r => setTimeout(r, 120));
  const one = (selector) => document.querySelector(selector);
  const press = async (selector) => { one(selector).click(); await settle(); };
  const box = one('textarea[aria-label="Host chat composer"]');
  if (!box) return null;
  const before = box.value;
  if (!one('[data-action="draft-response"]')) {  // the sidebar folds the question's item
    [...document.querySelectorAll('[data-action="toggle-item"]')].find(b => b.textContent.includes('greeting name')).click();
    await settle();
  }
  await press('[data-action="draft-response"]');
  const drafted = box.value;
  box.value += ' Edited by hand.';
  if (!one('[data-kind="decide"]')) {
    [...document.querySelectorAll('[data-action="toggle-item"]')].find(b => b.textContent.includes('Greet people by name')).click();
    await settle();
  }
  await press('[data-kind="decide"] [data-action="open-confirm"]');
  const asked = one('[data-kind="decide"] textarea') !== null;
  await press('[data-kind="decide"] [data-action="cancel"]');
  return { before, drafted, asked, kept: box.isConnected && box.value === `${drafted} Edited by hand.`,
    closed: one('[data-kind="decide"] textarea') === null, posts: (window.__harnessRequests ?? []).filter(r => r.path === '/v2/decide').length };
})()"""


class TestDirectGatesComposer(unittest.TestCase):
    def test_a_typed_reply_draft_survives_cancelling_the_promise_change_and_only_that_scene_has_a_composer(self):
        def run(mod: Any, page: Any, base: str) -> dict[str, Any]:
            out = {}
            for name, query in (("dashboard", "&tab=work&ws=omnim-ai-factonio-greeting-rework"), ("sidebar", "&pane=320")):
                page.goto(f"{base}/__harness/{name}.html?scene=direct-gates{query}")
                out[name] = page.evaluate(DRAFT_JS)
                page.goto(f"{base}/__harness/{name}.html?scene=decision")
                out[f"{name} other"] = page.evaluate(DRAFT_JS)
            return out

        got = _probe("real", run)
        for name in ("dashboard", "sidebar"):
            with self.subTest(page=name):
                self.assertIsNone(got[f"{name} other"])
                drafted = got[name].pop("drafted")
                self.assertTrue(drafted.strip())
                self.assertEqual(got[name], {"before": "", "asked": True, "kept": True, "closed": True, "posts": 0})


if __name__ == "__main__":
    unittest.main()
