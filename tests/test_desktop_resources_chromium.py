"""The Resources tab and the Shared Resources editor in headless Chromium: the shipped bundle under the host's real React
reconciler, on the capture harness's `resources-*` scenes. Real key presses and clicks; `window.__harnessRequests` is the
request log. The refresh schedule's timing and every draft rule are unit-tested in `src/desktop/test/v2-resources.test.tsx`."""

from __future__ import annotations

import json
import time
import unittest
from typing import Any

from tests.test_desktop_rail_chromium import _probe

BOARD, EDITOR = "tab=resources", "tab=settings&section=policy"
READ_JS = r"""(() => {
  const res = document.querySelector('.fc2-res'), a = document.activeElement, q = s => [...res.querySelectorAll(s)];
  const puts = window.__harnessRequests.filter(r => r.method === 'PUT').map(r => r.body);
  return { text: res.innerText, states: q('[data-state]').map(e => e.dataset.state), alerts: q('[role=alert]').map(e => e.innerText),
    status: q('[role=status]').map(e => e.textContent).join(' ').trim(), inputs: q('input').map(e => e.value), readonly: q('input').map(e => e.readOnly),
    invalid: q('[aria-invalid=true]').map(e => [e.ariaLabel, e.getAttribute('aria-describedby').split(' ').map(i => document.getElementById(i)?.textContent).join(' | ')]),
    actions: Object.fromEntries(q('[data-action]').map(e => [e.dataset.action, !e.disabled && e.ariaDisabled !== 'true'])),
    pools: q('.fc2-res-pairs > li').map(e => e.innerText.replace(/\s+/g, ' ')), removed: q('[data-state=removed] li').map(e => e.innerText),
    focus: a.dataset.action ?? a.ariaLabel ?? a.id, ring: a.matches(':focus-visible') ? getComputedStyle(a).outlineWidth : null, tab: document.querySelector('[role=tab][aria-selected=true]').innerText,
    puts, reads: window.__harnessRequests.filter(r => r.path === '/v2/resources' && r.method === 'GET').length };
})()"""
# Every visible text of the surface against its composited background, plus clipped boxes and small targets.
FIT_JS = r"""(() => {
  const res = document.querySelector('.fc2-res'), edge = res.getBoundingClientRect();
  const nums = css => { const [r, g, b, a = 1] = css.match(/[-+\d.]+(?:e[-+]?\d+)?/gi).map(Number), k = css.startsWith('rgb') ? 255 : 1; return [r / k, g / k, b / k, a]; };
  const paint = (css, under) => { const [r, g, b, a] = nums(css); return [r, g, b].map((v, i) => a * v + (1 - a) * under[i]); };
  const lum = c => c.map(v => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4).reduce((n, v, i) => n + v * [0.2126, 0.7152, 0.0722][i], 0);
  const faded = e => { for (let p = e; p; p = p.parentElement) if (getComputedStyle(p).opacity !== '1') return true; return false; };
  const texts = [...res.querySelectorAll('*')].filter(e => e.checkVisibility() && !e.closest('.fc2-sr-only') && !faded(e) && [...e.childNodes].some(n => n.nodeType === 3 && n.data.trim()));
  const low = texts.map(e => { const layers = []; for (let p = e; p; p = p.parentElement) layers.unshift(getComputedStyle(p).backgroundColor);
    const bg = layers.reduce((u, c) => paint(c, u), [1, 1, 1]), x = lum(paint(getComputedStyle(e).color, bg)), y = lum(bg);
    return [e.innerText.slice(0, 40), (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05)]; }).filter(([, r]) => r < 4.5);
  const boxes = [...res.querySelectorAll('*')].filter(e => e.checkVisibility() && !e.closest('.fc2-sr-only'));
  return { texts: texts.length, low, small: [...res.querySelectorAll('button, input')].filter(e => e.getBoundingClientRect().height < 24 || e.getBoundingClientRect().width < 24).length,
    clipped: boxes.filter(e => e.getBoundingClientRect().right > edge.right + 0.5 || (e.tagName !== 'INPUT' && e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).display !== 'inline')).map(e => e.className || e.tagName),
    columns: getComputedStyle(res.querySelector('.fc2-res-pool, .fc2-res-row')).gridTemplateColumns.split(' ').length, scheme: getComputedStyle(document.documentElement).colorScheme };
})()"""
# Each pool row as drawn: tops of Name, Capacity and Remove, per-field room and need for its text, and whether the label (one
# line) and any error can be seen once scrolled to.
ROWS_JS = r"""(() => {
  const seen = e => { e.scrollIntoView({ block: 'center' }); const r = e.getBoundingClientRect(); return document.elementFromPoint(r.left + 2, r.top + r.height / 2) === e && document.elementFromPoint(r.right - 2, r.top + r.height / 2) === e; };
  const need = e => { const c = document.createElement('canvas').getContext('2d'); c.font = getComputedStyle(e).font; return c.measureText(e.value).width; };
  const room = e => { const c = getComputedStyle(e); return e.getBoundingClientRect().width - ['paddingLeft', 'paddingRight', 'borderLeftWidth', 'borderRightWidth'].reduce((n, k) => n + parseFloat(c[k]), 0); };
  return [...document.querySelectorAll('.fc2-res-row')].map(row => ({ tops: [...row.children].map(e => e.getBoundingClientRect().top - row.getBoundingClientRect().top),
    fields: [...row.querySelectorAll('.fc2-field')].map(f => { const input = f.querySelector('input'), label = f.querySelector('label'), error = f.querySelector('.fc2-err');
      return { value: input.value, room: room(input), need: need(input), label: seen(label) && label.offsetHeight <= 16, error: error && seen(error) }; }) }));
})()"""
# Answers `/v2/resources` reads from `window.__list` (a rejection when null), leaving writes to the scene.
HOST_JS = """window.__list = {list}; window.__fcRestFault = (path) => path !== '/v2/resources' || window.__harnessRequests.at(-1).method === 'PUT' ? undefined
  : window.__list ? Promise.resolve(window.__list) : Promise.reject({{ status: 503, body: {{ detail: {{ code: 'store_unavailable', message: 'Store down.' }} }} }});"""

# Accepts every `/v2/resources` write after `{ms}` ms; reads keep the fault installed before.
WRITE_JS = """window.__reads = window.__fcRestFault; window.__fcRestFault = (path) => {{
  const last = window.__harnessRequests.at(-1);
  if (path !== '/v2/resources' || last.method !== 'PUT') return window.__reads(path);
  const {{ confirmed, revision, resources }} = last.body;
  return new Promise(done => setTimeout(() => done({{ confirmed, revision, resources, preview: confirmed ? null : 'proof' }}), {ms}));
}}; 0"""

def _list(**pools: int) -> str:
    rows = [{"name": n, "capacity": c, "in_use": 0, "holders": [], "waiting": []} for n, c in sorted(pools.items())]
    revision = "r:" + ",".join(f"{r['name']}={r['capacity']}" for r in rows)  # as the demo server names a list
    return json.dumps({"revision": revision, "can_edit": True, "name_hint": "N", "capacity_hint": "C", "resources": rows})


# Wait for the effect of one action. Focus can stay outside the surface when reopening Settings.
EDIT = "s.actions['review-pools'] && s.focus === 'Name, pool 1'"
REVIEW = "s.actions['confirm-pools']"
CONFLICT = "s?.actions['keep-draft']"
INVALID_NAME = "s.invalid[0]?.[0] === 'Name, pool 3' && s.focus === 'Name, pool 3'"
STALE = "s?.states.includes('stale')"


class _Session:
    """One page driven like a user."""

    def __init__(self, page: Any, base: str) -> None:
        self.page, self.base = page, base

    def open(self, query: str, width: int = 1060, height: int = 1100, host_nav: bool = False) -> dict[str, Any]:
        self.page.send("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})
        self.page.goto(f"{self.base}/__harness/dashboard.html?{query}")
        if not host_nav:  # measure the page itself, without the mock host's own navigation column
            self.page.evaluate("document.head.insertAdjacentHTML('beforeend', '<style>.hd-nav{display:none!important}</style>')")
        if "resources-legacy" in query:
            return self.until("s?.states.includes('unsupported')")
        if query.startswith(EDITOR):
            return self.until("s?.tab === 'Settings' && s.actions['edit-pools']")
        return self.until("s?.tab === 'Resources' && s.states.includes('content')")

    def until(self, ready: str) -> dict[str, Any]:
        """Poll only observations; return the very snapshot that met the condition."""
        end = time.monotonic() + 8
        probe = f"(s => [!!({ready}), s])(document.querySelector('.fc2-res') ? {READ_JS} : null)"
        while True:
            done, state = self.page.evaluate(probe)
            if done:
                return state or {}
            if time.monotonic() >= end:
                raise AssertionError(f"Timed out waiting for {ready}: {state}")
            time.sleep(0.02)

    def read(self, ms: int) -> dict[str, Any]:
        """A fixed observation window, e.g. to catch an unintended second activation."""
        self.page.settle(ms)
        return dict(self.page.evaluate(READ_JS))

    def click(self, action: str, ready: str) -> dict[str, Any]:
        self.page.evaluate(f"document.querySelector('.fc2-page [data-action={action}]').click()")
        return self.until(ready)

    def remove(self) -> None:
        count = self.page.evaluate("document.querySelectorAll('.fc2-res-row').length")
        self.click("remove-pool", f"s.inputs.length === {2 * (count - 1)}")

    def mouse(self, x: float, y: float, count: int = 1) -> None:
        """One real left click at a point; `count` 2 is the second click of a double-click."""
        for kind in ("mousePressed", "mouseReleased"):
            self.page.send("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "left", "clickCount": count})

    def section(self, value: str, ready: str) -> dict[str, Any]:
        """Leave for the list (no resource surface), or wait for the fresh policy reading."""
        button = f"document.querySelector('.fc2-seg-btn[data-value={value}]')"
        self.page.evaluate(f"{button}.focus()")
        self.page.press("Enter", 0)
        return self.until(f"{button}.ariaPressed === 'true' && ({ready})")

    def watch_key(self, key: str) -> dict[str, Any]:
        """Watch for unintended writes after a key press, including a delayed reply."""
        self.page.press(key, 60)
        return self.read(400)

    def type(self, text: str) -> None:
        """Replace the focused input's text."""
        self.page.evaluate("document.activeElement.select()")
        self.page.send("Input.insertText", {"text": text})

    def focus(self, label: str) -> None:
        self.page.evaluate(f"document.querySelector('.fc2-res [aria-label={json.dumps(label)}]').focus()")


def _board(s: _Session) -> dict[str, Any]:
    out = {"live": s.open(f"{BOARD}&scene=resources-live")}
    out["legacy"] = s.open(f"{BOARD}&scene=resources-legacy")
    out["legacy-settings"] = s.open(f"{EDITOR}&scene=resources-legacy")
    s.open(f"{BOARD}&scene=resources-stale")
    out["stale"] = s.click("refresh-resources", STALE)
    s.page.evaluate("document.querySelector('.fc2-res [data-action=retry]').focus()")
    s.page.press("Enter", 0)
    out["recovered"] = s.until("s.status === 'Resources refreshed.' && s.focus === 'refresh-resources'")
    # Leave by keyboard (Settings opens its Repositories section, no resource surface), wait past a poll, come back.
    s.page.evaluate("document.querySelector('[role=tab][aria-selected=true]').focus(); 0")
    s.page.press("ArrowRight", 0)
    s.until("s === null && document.querySelector('[role=tab][aria-selected=true]').innerText === 'Settings'")
    count = "[document.querySelector('[role=tab][aria-selected=true]').innerText, window.__harnessRequests.filter(r => r.path === '/v2/resources').length]"
    out["left"] = s.page.evaluate(count)
    s.page.settle(6_000)
    out["away"] = s.page.evaluate(count)
    s.page.press("ArrowLeft", 0)
    out["back"] = s.until(f"s?.tab === 'Resources' && s.states.includes('content') && s.reads > {out['left'][1]}")
    out["polled"] = s.read(5_500)
    return out


def _edit(s: _Session) -> dict[str, Any]:
    out = {"start": s.open(f"{EDITOR}&scene=resources-editor")}
    out["open"] = s.click("edit-pools", EDIT)
    out["added"] = s.click("add-pool", "s.focus === 'Name, pool 3'")
    s.type("Linux")
    s.page.press("Tab", 0)
    s.until("s.focus === 'Capacity, pool 3'")
    s.type("8")
    out["enter"] = s.watch_key("Enter")
    out["invalid"] = s.click("review-pools", INVALID_NAME)
    s.type("linux")
    s.focus("Capacity, pool 1")
    s.type("6.5")
    out["inexact"] = s.click("review-pools", "s.invalid[0]?.[0] === 'Capacity, pool 1' && s.focus === 'Capacity, pool 1'")
    s.type("6")
    s.focus("Remove pool 2")
    s.page.press("Enter", 0)
    out["removed"] = s.until("s.inputs.length === 4 && s.focus === 'Name, pool 2'")
    out["review"] = s.click("review-pools", "s.actions['confirm-pools'] && s.focus === 'fc2-res-review-h'")
    out["review-enter"] = s.watch_key("Enter")
    s.page.press("Tab", 0)
    s.until("s.focus === 'back-to-edit'")
    s.page.press("Enter", 0)
    out["back"] = s.until(EDIT)
    out["again"] = s.click("review-pools", REVIEW)
    s.page.evaluate("for (let i = 0; i < 3; i++) document.querySelector('.fc2-res [data-action=confirm-pools]').click()")
    out["saved"] = s.read(500)  # all three activations have had time to write
    s.click("edit-pools", EDIT)
    for _ in range(2):
        s.remove()
    out["clear"] = s.click("review-pools", REVIEW)
    out["cancelled"] = s.click("cancel-pools", "s.focus === 'edit-pools'")
    return out


def _safety(s: _Session) -> dict[str, Any]:
    out: dict[str, Any] = {}
    s.open(f"{EDITOR}&scene=resources-policy-error")
    s.click("edit-pools", EDIT)
    s.type("chrome")
    out["review"] = s.click("review-pools", REVIEW)
    s.page.evaluate("document.querySelector('.fc2-res [data-action=confirm-pools]').focus()")
    out["policy-failed"] = s.click("recheck-doctor", "s.actions.retry && s.focus === 'retry'")
    s.page.press("Enter", 0)
    out["policy-back"] = s.until("s.actions['review-pools'] && s.status.includes('Host list unchanged')")
    s.open(f"{EDITOR}&scene=resources-policy-error")
    s.click("edit-pools", EDIT)
    s.click("review-pools", REVIEW)
    out["policy-event"] = s.read(5_000)
    # The next scheduled read fails under an open review; Retry then finds another host list.
    s.open(f"{EDITOR}&scene=resources-editor")
    s.page.evaluate(HOST_JS.format(list=_list(browser=4, gpu=2)))
    s.click("edit-pools", EDIT)
    s.type("chrome")
    s.page.evaluate("document.querySelector('.fc2-res [data-action=review-pools]').click(); window.__list = null")
    out["reviewed"] = s.until(REVIEW)
    out["read-failed"] = s.read(6_000)
    s.page.evaluate(f"window.__list = {_list(browser=4, gpu=2, macos=1)}")
    out["conflict"] = s.click("retry", CONFLICT)
    out["kept"] = s.click("keep-draft", "s.actions['review-pools'] && s.focus === 'review-pools'")
    return out


def _draft(s: _Session, pools: int, removed: int, width: int = 1060) -> None:
    """Open the editor on `pools` pools of one slot each and drop the first `removed` of them from the draft."""
    s.open(f"{EDITOR}&scene=resources-editor", width, 2000)
    s.page.evaluate(HOST_JS.format(list=_list(**{f"p{i}": 1 for i in range(pools)})))
    s.section("list", "s === null")
    s.section("policy", f"s?.actions['edit-pools'] && s.pools.length === {pools} && s.pools[0] === 'p0 1 slot'")
    s.click("edit-pools", "s.actions['review-pools']")
    for _ in range(removed):
        s.remove()


def _double_click(s: _Session, delay: int, below: int, then: str) -> dict[str, Any]:
    """Double-click Review replacement `below` px under its top edge, one of three pools removed, then activate Confirm."""
    _draft(s, 3, 1)
    s.page.evaluate(WRITE_JS.format(ms=delay))
    left, top = s.page.evaluate("(({ left, top }) => [left, top])(document.querySelector('.fc2-res [data-action=review-pools]').getBoundingClientRect())")
    x, y = left + 20, top + below
    s.mouse(x, y)
    s.page.settle(120)
    under = s.page.evaluate(f"document.elementFromPoint({x}, {y}).closest('[data-action]')?.dataset.action")
    s.mouse(x, y, 2)
    out = {"under": under, "double": s.read(600)}
    if then == "click":
        s.mouse(x, y)
        out["then"] = s.read(400)
    else:
        s.page.evaluate("document.querySelector('.fc2-res [data-action=confirm-pools]')?.focus()")
        out["then"] = s.watch_key(then)
    return out


BOXES_JS = "[...document.querySelectorAll('.fc2-res [data-action={}]')].map(e => e.getBoundingClientRect()).map(r => [r.left, r.top, r.right, r.bottom])"
UNDER_JS = "document.elementFromPoint({}, {}).closest('[data-action]')"
# (pressed control, width, pools, removed, the control its first click puts under the pointer, how that one is then used)
SWAPS = (
    ("review-pools", 1060, 3, 1, "cancel-pools", "click"), ("review-pools", 360, 3, 2, "cancel-pools", "Enter"),
    ("back-to-edit", 1060, 3, 1, "cancel-pools", "Space"), ("back-to-edit", 360, 2, 1, "cancel-pools", "click"),
    ("back-to-edit", 360, 3, 1, "remove-pool", "click"), ("back-to-edit", 360, 4, 0, "remove-pool", "Enter"),
    ("back-to-edit", 1060, 3, 1, "add-pool", "click"),
    ("keep-draft", 1060, 1, 0, "cancel-pools", "Enter"), ("keep-draft", 360, 1, 0, "cancel-pools", "click"),
    ("keep-draft", 360, 3, 0, "remove-pool", "Space"),
)


def _swap(s: _Session, press: str, width: int, pools: int, removed: int, target: str, then: str) -> dict[str, Any]:
    """Double-click `press` where its first click puts `target`, then use `target` by a separate click or a key."""
    _draft(s, pools, removed, width)
    s.focus("Capacity, pool 1")
    s.type("7")
    s.page.evaluate(WRITE_JS.format(ms=20))

    def reach(capacity: int) -> None:
        if press == "back-to-edit":
            s.click("review-pools", REVIEW)
        if press == "keep-draft":  # the host list gains (then changes) pool z; reopening the section reads it
            s.page.evaluate(f"window.__list = {_list(**{f'p{i}': 1 for i in range(pools)}, z=capacity)}; 0")
            s.section("list", "s === null")
            s.section("policy", CONFLICT)

    # Rehearse the first click to learn where the two controls overlap, then return to the same layout.
    reach(1)
    (before,) = s.page.evaluate(BOXES_JS.format(press))
    s.click(press, REVIEW if press == "review-pools" else "s.actions['review-pools']")
    shared = [[max(before[0], b[0]), max(before[1], b[1]), min(before[2], b[2]), min(before[3], b[3])] for b in s.page.evaluate(BOXES_JS.format(target))]
    left, top, right, bottom = max(shared, key=lambda b: min(b[2] - b[0], b[3] - b[1]))
    if press == "review-pools":
        s.click("back-to-edit", "s.actions['review-pools']")
    reach(2)
    x, y = (left + right) / 2, (top + bottom) / 2
    out: dict[str, Any] = {"pressed": s.page.evaluate(UNDER_JS.format(x, y) + "?.dataset.action")}
    s.mouse(x, y)
    s.page.settle(120)
    out["under"] = s.page.evaluate(UNDER_JS.format(x, y) + "?.dataset.action")
    s.mouse(x, y, 2)
    out["double"] = s.read(600)
    if then == "click":
        s.mouse(x, y)
        out["then"] = s.read(400)
    else:
        s.page.evaluate(UNDER_JS.format(x, y) + "?.focus()")
        out["then"] = s.watch_key(then)
    return out


def _swaps(s: _Session) -> dict[str, Any]:
    return {case: _swap(s, *case) for case in SWAPS}


DOUBLE_CLICKS = ((20, 24, "click"), (60, 24, "Enter"), (60, 24, "Space"), (20, 4, "Enter"))


def _after(s: _Session) -> dict[str, Any]:
    out: dict[str, Any] = {case: _double_click(s, *case) for case in DOUBLE_CLICKS}
    # Leave while the save runs and come back after its answer.
    s.open(f"{EDITOR}&scene=resources-editor")
    s.click("edit-pools", EDIT)
    s.remove()
    s.click("review-pools", REVIEW)
    s.page.evaluate("document.querySelector('.fc2-res [data-action=confirm-pools]').click()")
    s.section("list", "s === null")
    s.page.settle(600)  # let the answer arrive off-page
    out["returned"] = s.section("policy", "s?.status === 'Host pools saved.' && s.pools[0] === 'gpu 2 slots'")
    out["returned-focus"] = s.page.evaluate("document.activeElement.dataset.value")
    # Stay in the section, but move to a control outside the surface while the preview, then the save, runs.
    s.page.evaluate(HOST_JS.format(list=_list(gpu=2)))
    s.page.evaluate(WRITE_JS.format(ms=300))
    s.click("edit-pools", "s.actions['review-pools']")
    for step in ("review-pools", "confirm-pools"):
        s.page.evaluate(f"document.querySelector('.fc2-res [data-action={step}]').focus()")
        s.page.press("Enter", 60)
        s.page.evaluate("document.querySelector('.fc2-page [data-action=recheck-doctor]').focus()")
        out[f"moved {step}"] = s.read(600)
    s.page.evaluate(HOST_JS.format(list="null"))
    s.section("list", "s === null")
    out["failed"] = s.section("policy", STALE)
    s.page.evaluate(f"window.__list = {_list(other=9)}")
    out["retried"] = s.click("retry", "s.status === 'Resources refreshed.' && s.pools[0] === 'other 9 slots'")
    return out


def _fit(s: _Session) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for theme in ("dark", "light"):
        for width in (360, 1060):
            s.open(f"{BOARD}&scene=resources-stale&theme={theme}", width)
            s.click("refresh-resources", STALE)
            out[f"board {theme} {width}"] = s.page.evaluate(FIT_JS)
            s.open(f"{EDITOR}&scene=resources-editor&theme={theme}", width)
            s.click("edit-pools", EDIT)
            s.click("add-pool", "s.focus === 'Name, pool 3'")
            s.type("a" * 60)
            s.focus("Capacity, pool 3")
            s.type("8")
            s.click("review-pools", INVALID_NAME)
            out[f"editor {theme} {width}"] = s.page.evaluate(FIT_JS)
    return out


def _shell(s: _Session) -> dict[str, Any]:
    """The editor beside the host's own navigation column: rename a pool, add one, and have the added name refused."""
    out: dict[str, Any] = {}
    for theme in ("dark", "light"):
        for width in (360, 390, 480):
            s.open(f"{EDITOR}&scene=resources-editor&theme={theme}", width, 1000, host_nav=True)
            nav = s.page.evaluate("document.querySelector('.hd-nav').offsetWidth")
            s.click("edit-pools", EDIT)
            s.focus("Name, pool 1")
            s.type("chromium")
            s.click("add-pool", "s.focus === 'Name, pool 3'")
            s.type("Linux")
            s.focus("Capacity, pool 3")
            s.type("8")
            read = s.click("review-pools", INVALID_NAME)
            out[f"{theme} {width}"] = {"nav": nav, "read": read, "fit": s.page.evaluate(FIT_JS), "rows": s.page.evaluate(ROWS_JS)}
            # The same names in the conflict panel, the narrowest place the host list is shown.
            s.page.evaluate(HOST_JS.format(list=_list(browser=4, gpu=2, macos=1)))
            s.section("list", "s === null")
            s.section("policy", CONFLICT)
            out[f"{theme} {width}"]["listed"] = s.page.evaluate("[...document.querySelectorAll('.fc2-res-pairs code')].map(e => [e.textContent, e.getClientRects().length, e.offsetHeight])")
            out[f"{theme} {width}"]["conflict"] = s.page.evaluate(FIT_JS)["clipped"]
    return out


class _Chromium(unittest.TestCase):
    out: dict[str, Any]

    @classmethod
    def drive(cls, journey: Any) -> None:
        cls.out = _probe("real", lambda _mod, page, base: journey(_Session(page, base)))


class TestResourcesBoardInChromium(_Chromium):
    @classmethod
    def setUpClass(cls) -> None:
        cls.drive(_board)

    def test_the_live_board_shows_usage_holders_and_the_ordered_queue(self):
        live = self.out["live"]
        self.assertEqual((live["tab"], live["alerts"], live["puts"]), ("Resources", [], []))
        order = ["browser", "2 of 4 slots in use", "3 slots \u00b7 Waiting for capacity", "1 slot \u00b7 Waiting behind earlier requests", "gpu", "2 of 2 slots in use",
                 "linux", "2 slots \u00b7 Ready to claim slots", "macos", "0 of 1 slot in use \u00b7 Idle"]
        at = [live["text"].index(part) for part in order]
        self.assertEqual(at, sorted(at))

    def test_an_older_server_is_named_and_never_asked_for_resources(self):
        for name in ("legacy", "legacy-settings"):
            with self.subTest(route=name):
                got = self.out[name]
                self.assertEqual((got["states"], got["reads"]), (["unsupported"], 0))
                self.assertIn("Update Factonio", got["text"])

    def test_a_failed_refresh_keeps_a_stale_reading_until_retry_succeeds(self):
        stale, back = self.out["stale"], self.out["recovered"]
        self.assertTrue(stale["alerts"][0].startswith("Stale reading."), stale["alerts"])
        self.assertIn("2 of 4 slots in use", stale["text"])
        self.assertEqual((back["alerts"], back["status"], back["focus"]), ([], "Resources refreshed.", "refresh-resources"))
        self.assertIn("2 of 4 slots in use", back["text"])

    def test_only_a_visible_resource_surface_polls(self):
        left, away = self.out["left"], self.out["away"]
        self.assertEqual((left[0], away), ("Settings", left))
        self.assertEqual((self.out["back"]["tab"], self.out["back"]["ring"], self.out["back"]["reads"]), ("Resources", "2px", left[1] + 1))
        self.assertEqual(self.out["polled"]["reads"], left[1] + 2)


class TestSharedResourcesEditorInChromium(_Chromium):
    @classmethod
    def setUpClass(cls) -> None:
        cls.drive(_edit)

    def test_fields_are_named_by_row_and_a_refusal_is_focused_and_described(self):
        out = self.out
        self.assertEqual((out["open"]["focus"], out["added"]["focus"]), ("Name, pool 1", "Name, pool 3"))
        self.assertEqual(out["enter"]["puts"], [])
        invalid = out["invalid"]
        self.assertEqual((invalid["focus"], [label for label, _ in invalid["invalid"]], invalid["inputs"][-2:]), ("Name, pool 3", ["Name, pool 3"], ["Linux", "8"]))
        self.assertRegex(invalid["invalid"][0][1], r"^Name: .+ \| Name is invalid\. ")
        self.assertEqual((out["inexact"]["focus"], out["inexact"]["inputs"][1], len(out["inexact"]["puts"])), ("Capacity, pool 1", "6.5", 1))

    def test_review_lists_the_whole_replacement_and_only_confirm_saves_it_once(self):
        out, terms = self.out, [{"name": "browser", "capacity": 6}, {"name": "linux", "capacity": 8}]
        self.assertEqual((out["removed"]["focus"], out["removed"]["inputs"]), ("Name, pool 2", ["browser", "6", "linux", "8"]))
        review = out["review"]
        self.assertEqual((review["focus"], review["pools"], review["removed"]), ("fc2-res-review-h", ["browser 6 slots", "linux 8 slots"], ["gpu (2 slots)"]))
        self.assertEqual([p["confirmed"] for p in out["review-enter"]["puts"]], [False, False])
        self.assertEqual((out["back"]["inputs"], out["back"]["focus"]), (["browser", "6", "linux", "8"], "Name, pool 1"))
        puts = out["saved"]["puts"]
        self.assertEqual([p["confirmed"] for p in puts], [False, False, False, True])
        self.assertEqual((puts[-1]["resources"], puts[-1]["revision"], bool(puts[-1]["preview"])), (terms, "r:browser=4,gpu=2", True))
        self.assertEqual((out["saved"]["status"], out["saved"]["pools"], out["saved"]["focus"]), ("Host pools saved.", ["browser 6 slots", "linux 8 slots"], "edit-pools"))
        self.assertGreater(out["saved"]["reads"], out["again"]["reads"])

    def test_clearing_every_pool_is_spelled_out_and_cancel_changes_nothing(self):
        clear, cancelled = self.out["clear"], self.out["cancelled"]
        self.assertIn("This will clear all pools on this host.", clear["text"])
        self.assertEqual(clear["removed"], ["browser (6 slots)", "linux (8 slots)"])
        self.assertEqual((cancelled["pools"], cancelled["inputs"], cancelled["focus"]), (["browser 6 slots", "linux 8 slots"], [], "edit-pools"))
        self.assertEqual([p["confirmed"] for p in cancelled["puts"]].count(True), 1)


class TestDraftSafetyInChromium(_Chromium):
    @classmethod
    def setUpClass(cls) -> None:
        cls.drive(_safety)

    def test_a_policy_failure_keeps_the_input_and_retires_the_review_for_good(self):
        out = self.out
        self.assertIn("confirm-pools", out["review"]["actions"])
        failed, back = out["policy-failed"], out["policy-back"]
        self.assertEqual((failed["inputs"], failed["actions"].get("confirm-pools"), failed["actions"]["review-pools"]), (["chrome", "4", "gpu", "2"], None, False))
        self.assertTrue(failed["alerts"][0].startswith("Could not refresh factory policy."), failed["alerts"])
        self.assertEqual(failed["focus"], "retry")  # the focused Confirm went away
        self.assertEqual((back["alerts"], back["inputs"], back["actions"].get("confirm-pools"), back["actions"]["review-pools"]), ([], failed["inputs"], None, True))
        self.assertEqual((back["status"], [p["confirmed"] for p in back["puts"]]), ("Host list unchanged. Review your draft again.", [False]))
        self.assertTrue(out["policy-event"]["alerts"][0].startswith("Could not refresh factory policy."))

    def test_a_new_host_pool_is_shown_and_must_be_reconciled_explicitly(self):
        failed, conflict, kept = self.out["read-failed"], self.out["conflict"], self.out["kept"]
        self.assertIn("confirm-pools", self.out["reviewed"]["actions"])
        self.assertEqual((failed["actions"].get("confirm-pools"), failed["alerts"][0].split(" Draft")[0]), (None, "Could not refresh resources. Store down."))
        self.assertEqual((conflict["inputs"][0], conflict["actions"]["review-pools"], conflict["pools"]), ("chrome", False, ["browser 4 slots", "gpu 2 slots", "macos 1 slot"]))
        self.assertIn("macos added (1 slot)", conflict["alerts"][0])
        self.assertEqual((kept["alerts"], kept["inputs"], kept["actions"]["review-pools"], kept["focus"]), ([], conflict["inputs"], True, "review-pools"))
        self.assertEqual(kept["puts"], conflict["puts"])


class TestReviewGestureAndSavedNoticeInChromium(_Chromium):
    @classmethod
    def setUpClass(cls) -> None:
        cls.drive(_after)

    def test_a_double_click_on_review_never_confirms_and_a_separate_activation_does_once(self):
        kept = [{"name": "p1", "capacity": 1}, {"name": "p2", "capacity": 1}]
        for case in DOUBLE_CLICKS:
            with self.subTest(case):
                got = self.out[case]
                if case[1] == 24:
                    self.assertEqual(got["under"], "confirm-pools")  # else the second click proves nothing
                double, then = got["double"], got["then"]
                self.assertEqual(([p["confirmed"] for p in double["puts"]], double["removed"]), ([False], ["p0 (1 slot)"]))
                self.assertIn("confirm-pools", double["actions"])
                self.assertEqual([(p["confirmed"], p["resources"]) for p in then["puts"]], [(False, kept), (True, kept)])
                self.assertEqual(then["puts"][1]["preview"], "proof")

    def test_a_save_that_ends_elsewhere_is_reported_without_taking_focus(self):
        got = self.out["returned"]
        self.assertEqual((got["status"], got["pools"], self.out["returned-focus"]), ("Host pools saved.", ["gpu 2 slots"], "policy"))

    def test_a_reply_never_takes_focus_from_a_control_outside_the_surface(self):
        review, saved = self.out["moved review-pools"], self.out["moved confirm-pools"]
        self.assertIn("confirm-pools", review["actions"])
        self.assertEqual((saved["status"], review["focus"], saved["focus"]), ("Host pools saved.", "recheck-doctor", "recheck-doctor"))

    def test_the_saved_notice_gives_way_to_later_readings(self):
        failed, retried = self.out["failed"], self.out["retried"]
        self.assertEqual((failed["states"], failed["status"]), (["stale"], ""))
        self.assertEqual((retried["status"], retried["pools"]), ("Resources refreshed.", ["other 9 slots"]))


class TestDoubleClickKeepsTheDraftInChromium(_Chromium):
    @classmethod
    def setUpClass(cls) -> None:
        cls.drive(_swaps)

    def test_a_double_click_never_reaches_the_control_that_appears_and_a_separate_activation_does(self):
        for case in SWAPS:
            with self.subTest(case):
                press, _width, pools, removed, target, _then = case
                got, double, then = self.out[case], self.out[case]["double"], self.out[case]["then"]
                self.assertEqual((got["pressed"], got["under"]), (press, target))  # else the second click proves nothing
                names = [f"p{i}" for i in range(removed, pools)]
                draft = [text for name in names for text in (name, "7" if name == names[0] else "1")]
                if press == "review-pools":
                    self.assertEqual((double["pools"], double["removed"]), ([f"{n} {'7 slots' if n == names[0] else '1 slot'}" for n in names], [f"p{i} (1 slot)" for i in range(removed)]))
                    self.assertIn("confirm-pools", double["actions"])
                else:
                    self.assertEqual((double["inputs"], double["actions"].get("review-pools")), (draft, True))
                if press == "keep-draft":
                    self.assertTrue(double["status"].startswith("Draft kept."), double["status"])
                if target == "cancel-pools":
                    self.assertEqual((then["inputs"], list(then["actions"])), ([], ["edit-pools"]))
                else:
                    self.assertEqual(len(then["inputs"]), len(draft) + (2 if target == "add-pool" else -2))
                self.assertNotIn(True, [p["confirmed"] for p in then["puts"]])


class TestResourcesFitInChromium(_Chromium):
    @classmethod
    def setUpClass(cls) -> None:
        cls.drive(_fit)

    def test_text_contrast_targets_and_wrapping_at_both_widths_in_both_themes(self):
        for name, got in self.out.items():
            surface, theme, width = name.split()
            with self.subTest(name):
                self.assertEqual((got["scheme"], got["low"], got["small"], got["clipped"]), (theme, [], 0, []))
                self.assertGreater(got["texts"], 8)
                self.assertEqual(got["columns"], {("board", "360"): 1, ("board", "1060"): 3, ("editor", "360"): 2, ("editor", "1060"): 3}[(surface, width)])


class TestEditorBesideTheHostNavigationInChromium(_Chromium):
    @classmethod
    def setUpClass(cls) -> None:
        cls.drive(_shell)

    def test_names_stay_readable_and_fields_stack_only_when_two_do_not_fit(self):
        for name, got in self.out.items():
            theme, width = name.split()
            with self.subTest(name):
                fit, rows = got["fit"], got["rows"]
                self.assertEqual((got["nav"], fit["scheme"], fit["low"], fit["small"], fit["clipped"]), (172, theme, [], 0, []))
                self.assertEqual((got["read"]["inputs"], got["read"]["focus"]), (["chromium", "4", "gpu", "2", "Linux", "8"], "Name, pool 3"))
                for row in rows:
                    top, capacity, remove = row["tops"]
                    self.assertGreater(remove, capacity)
                    (self.assertEqual if width == "480" else self.assertLess)(top, capacity)
                    for field in row["fields"]:
                        self.assertGreaterEqual(field["room"], field["need"], field)
                        self.assertTrue(field["label"], field)
                self.assertEqual([[f["error"] for f in row["fields"]] for row in rows], [[None, None], [None, None], [True, None]])
                self.assertEqual((got["listed"], got["conflict"]), ([["browser", 1, 20], ["gpu", 1, 20], ["macos", 1, 20]], []))


if __name__ == "__main__":
    unittest.main()
