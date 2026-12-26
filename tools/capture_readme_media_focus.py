#!/usr/bin/env python3
"""Native keyboard-focus probe of the real `desktop/plugin.js` in headless Chromium (QA, not a README capture).

Drives the capture harness only with the browser's own key events (CDP `Input.dispatchKeyEvent` over
`--remote-debugging-pipe`: native Tab order, Enter / Space button activation, Escape) under the zero-dependency React
shim, the host's real React reconciler (`--react real`, after `bun install`), or both, and prints a JSON report:

* `journeys`: the open Unit's keyboard-only verification flow at a narrow (320px) and a wide (560px) pane: Tab to the
  AI Verification stage, Enter, Space, Space (never refocused), a data refresh plus live-clock re-renders with the
  focus still visible on it, Tab to its open-in-dashboard icon, then Escape back to the stage row.
* `controls`: a fixed fixture of the focus outcomes a reconciler decides: a re-rendered control keeps focus (also with
  changed props or a keyed sibling inserted before it); a removed, re-keyed or re-parented control, or a deliberate
  blur, leaves it on `BODY`; an effect's intentional move wins; a disabled control and a focused node outside the
  mount keep it. Setup focuses each start control with `focus()`; a real Enter then decides. Both renderers must agree
  with the expected table.

Usage:
    python3 tools/capture_readme_media_focus.py --react both --out build/focus-probe.json
Exit status 0 only if every journey step and control passes in every requested renderer.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

_TOOLS_DIR = str(Path(__file__).resolve().parent)
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

import capture_readme_media as media  # noqa: E402  (sibling module, path set above)
from capture_readme_media_shims import BOOT_SNIPPET  # noqa: E402

PANES = (320, 560)
# AI Verification waiting (pending) and running with a ticking live clock: both closed by default (not fail / warn).
JOURNEY_SCENES = ("verify-pending", "verify-running")
# key -> (DOM key, code, virtual key code, text)
KEYS: dict[str, tuple[str, str, int, str]] = {
    "Tab": ("Tab", "Tab", 9, ""),
    "Enter": ("Enter", "Enter", 13, "\r"),
    "Space": (" ", "Space", 32, " "),
    "Escape": ("Escape", "Escape", 27, ""),
    "ArrowLeft": ("ArrowLeft", "ArrowLeft", 37, ""),
    "ArrowRight": ("ArrowRight", "ArrowRight", 39, ""),
}

CONTROLS_HTML = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>Factonio focus controls</title>{BOOT_SNIPPET}</head>
<body>
  <div id="mount"></div>
  <button type="button" id="outside">outside</button>
  <script type="module">
    import {{ __mount, useEffect, useRef, useState }} from 'react';
    import {{ jsx, jsxs }} from 'react/jsx-runtime';
    const btn = (id, onClick, extra = {{}}, key) => jsx('button', {{ id, type: 'button', onClick, children: id, ...extra }}, key);
    function Stay() {{ const [n, set] = useState(0); return btn('stay', () => set(n + 1), {{ 'data-n': String(n) }}); }}
    function Swapped() {{ const [s, set] = useState(false); return s ? btn('swapped-after', () => {{}}) : btn('swapped', () => set(true)); }}
    function Inserted() {{ const [xs, set] = useState(['b']); return jsx('div', {{ children: xs.map(x => btn(`inserted-${{x}}`, () => set(['a', ...xs]), {{}}, x)) }}); }}
    function Removed() {{ const [gone, set] = useState(false); return jsxs('div', {{ children: [gone ? null : btn('removed', () => set(true)), btn('removed-next', () => {{}})] }}); }}
    function Rekeyed() {{ const [k, set] = useState(0); return jsx('div', {{ children: [btn('rekeyed', () => set(k + 1), {{}}, `k${{k}}`)] }}); }}
    function Reparented() {{ const [alt, set] = useState(false); return jsx(alt ? 'section' : 'div', {{ children: btn('reparented', () => set(true)) }}); }}
    function Blurred() {{ const [n, set] = useState(0); return btn('blurred', (e) => {{ e.currentTarget.blur(); set(n + 1); }}); }}
    function Moved() {{
      const [go, set] = useState(false);
      const dst = useRef(null);
      useEffect(() => {{ if (go) dst.current?.focus(); }}, [go]);
      return jsxs('div', {{ children: [btn('moved', () => set(true)), btn('moved-dst', () => {{}}, {{ ref: dst }})] }});
    }}
    function Disabled() {{ const [off, set] = useState(false); return btn('disabled', () => set(true), {{ disabled: off }}); }}
    const CASES = [Stay, Swapped, Inserted, Removed, Rekeyed, Reparented, Blurred, Moved, Disabled];
    __mount(document.getElementById('mount'), () => jsx('div', {{ children: CASES.map(C => jsx(C, {{}}, C.name)) }}));
    window.__ready = true;
  </script>
</body>
</html>
"""

# case -> (control focused before a real Enter, expected focus after it); `BODY` is no focused control.
CONTROL_CASES: dict[str, tuple[str, str]] = {
    "re-rendered": ("stay", "stay"),
    "props-changed": ("swapped", "swapped-after"),
    "keyed-sibling-inserted": ("inserted-b", "inserted-b"),
    "removed": ("removed", "BODY"),
    "re-keyed": ("rekeyed", "BODY"),
    "re-parented": ("reparented", "BODY"),
    "deliberate-blur": ("blurred", "BODY"),
    "effect-moves-focus": ("moved", "moved-dst"),
    # Chromium's focus fixup drops the focus of a control that becomes disabled (observed under real React too).
    "disabled": ("disabled", "BODY"),
}
# Plain re-renders (no key press) must leave the focus where it is, inside or outside the mount.
RERENDER_CASES: dict[str, str] = {"rerender-inside": "stay", "rerender-outside": "outside"}

FOCUS_JS = r"""(() => {
  const a = document.activeElement;
  const peek = document.querySelector('.fc2-sp-peek');
  const out = { tag: a ? a.tagName : null, id: a && a.id ? a.id : null, action: a?.dataset?.action ?? null,
    stage: a?.dataset?.stage ?? null, expanded: a?.getAttribute?.('aria-expanded') ?? null,
    label: a && a !== document.body ? (a.getAttribute('aria-label') || a.textContent.trim()).slice(0, 80) : null,
    focus_visible: a && a !== document.body ? a.matches(':focus-visible') : false,
    outline: a && a !== document.body ? `${getComputedStyle(a).outlineStyle} ${getComputedStyle(a).outlineWidth}` : null,
    same_node: window.__fcProbeNode === a, peek: peek ? peek.dataset.stage : null, rest_calls: (window.__fcRestLog || []).length };
  window.__fcProbeNode = a;
  return out;
})()"""

SETTLE_JS = "new Promise(r => setTimeout(r, {ms}))"
REFRESH_JS = r"""(async () => {
  window.__fcMock.__version = (window.__fcMock.__version || 0) + 1;
  (await import('react')).__rerender();
  await new Promise(r => setTimeout(r, 400));
})()"""


# Puts the DevTools pipe ends on fds 3 / 4 and execs the browser: no shell, so no shell's descriptor syntax (Ubuntu's
# dash rejects multi-digit redirects like `3<&10`). argv: read fd, write fd, browser argv...
_EXEC_ON_FDS_3_4 = "import os, sys; r, w = int(sys.argv[1]), int(sys.argv[2]); os.dup2(r, 3); os.dup2(w, 4); os.close(r); os.close(w); os.execv(sys.argv[3], sys.argv[3:])"


class CdpPipe:
    """A headless Chromium driven over `--remote-debugging-pipe` (NUL-delimited CDP JSON on fds 3 / 4)."""

    def __init__(self, chrome: str, width: int, height: int) -> None:
        self._profile = tempfile.mkdtemp(prefix="factonio-focus-")
        cmd_r, cmd_w = os.pipe()
        res_r, res_w = os.pipe()
        # Chrome reads commands on fd 3 and writes results on fd 4; lift the child's ends above both first.
        child_r, child_w = (fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 10) for fd in (cmd_r, res_w))
        for fd in (cmd_r, res_w):
            os.close(fd)
        args = [chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--remote-debugging-pipe", "--no-first-run",
                "--no-default-browser-check", f"--user-data-dir={self._profile}", f"--window-size={width},{height}", "about:blank"]
        # The browser's stderr goes to a file (never a pipe it could fill) so a startup failure can be reported.
        self._stderr = tempfile.TemporaryFile()
        try:
            # Its own session: the browser and every helper it forks share one process group this probe owns.
            self._proc = subprocess.Popen([sys.executable, "-c", _EXEC_ON_FDS_3_4, str(child_r), str(child_w), *args],
                                          pass_fds=(child_r, child_w), stdout=subprocess.DEVNULL, stderr=self._stderr,
                                          start_new_session=True)
        except BaseException:
            for fd in (child_r, child_w, cmd_w, res_r):
                os.close(fd)
            self._stderr.close()
            shutil.rmtree(self._profile)
            raise
        os.close(child_r)
        os.close(child_w)
        self._out, self._in = cmd_w, res_r
        self._buf = b""
        self._next = 0
        self.session: str | None = None

    def _closed(self) -> RuntimeError:
        """The pipe closed under us: say how the browser ended and what it printed (the actionable startup error)."""
        try:
            code: int | str | None = self._proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            code = "still running"
        self._stderr.seek(0)
        tail = self._stderr.read()[-2000:].decode(errors="replace").strip()
        return RuntimeError(f"Chromium closed the DevTools pipe (exit status {code}): {tail or 'no stderr output'}")

    def send(self, method: str, params: dict[str, Any] | None = None, *, page: bool = True) -> dict[str, Any]:
        self._next += 1
        msg: dict[str, Any] = {"id": self._next, "method": method, "params": params or {}}
        if page and self.session:
            msg["sessionId"] = self.session
        try:
            os.write(self._out, json.dumps(msg).encode() + b"\0")
        except BrokenPipeError:
            raise self._closed() from None
        while True:
            reply = self._read()
            if reply.get("id") == self._next:
                if "error" in reply:
                    raise RuntimeError(f"{method}: {reply['error']}")
                return dict(reply.get("result", {}))

    def _read(self) -> dict[str, Any]:
        while b"\0" not in self._buf:
            chunk = os.read(self._in, 1 << 16)
            if not chunk:
                raise self._closed()
            self._buf += chunk
        raw, self._buf = self._buf.split(b"\0", 1)
        return dict(json.loads(raw))

    def open_page(self) -> None:
        target = self.send("Target.createTarget", {"url": "about:blank"}, page=False)["targetId"]
        self.session = self.send("Target.attachToTarget", {"targetId": target, "flatten": True}, page=False)["sessionId"]
        self.send("Emulation.setFocusEmulationEnabled", {"enabled": True})

    def evaluate(self, expr: str) -> Any:
        res = self.send("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        if "exceptionDetails" in res:
            raise RuntimeError(f"page script failed: {res['exceptionDetails']}")
        return res.get("result", {}).get("value")

    def goto(self, url: str, timeout_s: float = 30.0) -> None:
        self.send("Page.navigate", {"url": url})
        deadline = time.monotonic() + timeout_s
        while not self.evaluate("window.__ready === true"):
            if time.monotonic() > deadline:
                raise TimeoutError(f"{url} never set window.__ready")
            time.sleep(0.1)

    def press(self, name: str, settle_ms: int = 150) -> None:
        key, code, vk, text = KEYS[name]
        base = {"key": key, "code": code, "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk}
        down = {**base, "type": "keyDown", "text": text, "unmodifiedText": text} if text else {**base, "type": "rawKeyDown"}
        self.send("Input.dispatchKeyEvent", down)
        self.send("Input.dispatchKeyEvent", {**base, "type": "keyUp"})
        self.settle(settle_ms)

    def settle(self, ms: int) -> None:
        self.evaluate(SETTLE_JS.format(ms=ms))

    def focus(self) -> dict[str, Any]:
        return dict(self.evaluate(FOCUS_JS))

    def close(self) -> None:
        """Stop the browser's whole process group, then delete the profile; idempotent, so a raised error can be retried.

        Chromium's helpers (zygote, renderer, network service) outlive the browser process and keep writing the
        profile, so the group must be empty before the profile is removed. A group that survives SIGKILL raises and
        keeps the profile rather than deleting it under a live writer."""
        for fd in (self._out, self._in):
            if fd >= 0:
                os.close(fd)
        self._out = self._in = -1
        _stop_group(self._proc)
        self._stderr.close()
        if os.path.lexists(self._profile):
            shutil.rmtree(self._profile)


# Seconds a signalled process group may take to exit before escalating (SIGTERM) or giving up (SIGKILL).
GROUP_EXIT_TIMEOUT_S = 10.0


def _group_gone(pgid: int, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return True
        if time.monotonic() > deadline:
            return False
        time.sleep(0.02)


def _stop_group(proc: subprocess.Popen[bytes]) -> None:
    """SIGTERM, then SIGKILL, the process group `proc` leads (its pid); reap `proc`; raise if any member survives."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=GROUP_EXIT_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            continue
        if _group_gone(proc.pid, GROUP_EXIT_TIMEOUT_S):
            return
    raise RuntimeError(f"Chromium process group {proc.pid} outlived SIGKILL; its profile is kept")


Check = Callable[[dict[str, Any]], bool]


def _is_stage(f: dict[str, Any]) -> bool:
    return f["action"] == "stage" and f["stage"] == "ai_verification"


def _is_detail_link(f: dict[str, Any]) -> bool:
    """The open AI Verification stage's own control past its row: its open-in-dashboard icon."""
    return f["tag"] == "A" and f["peek"] == "ai_verification" and str(f["label"]).startswith("Open AI Verification in dashboard")


def _visible(f: dict[str, Any]) -> bool:
    style, _, width = str(f["outline"]).partition(" ")
    return bool(f["focus_visible"]) and style == "solid" and float(width.removesuffix("px") or 0) >= 2


def _tab_until(page: CdpPipe, want: Check, limit: int) -> tuple[int, dict[str, Any]]:
    for n in range(1, limit + 1):
        page.press("Tab", settle_ms=40)
        f = page.focus()
        if want(f):
            return n, f
    return limit, page.focus()


def run_journey(page: CdpPipe, base: str, scene: str, pane: int) -> list[dict[str, Any]]:
    """The keyboard-only verification flow; one row per step with its observed focus and verdict."""
    page.goto(f"{base}/__harness/sidebar.html?scene={scene}&pane={pane}")
    page.focus()
    steps: list[dict[str, Any]] = []

    def record(step: str, f: dict[str, Any], ok: bool, **extra: Any) -> None:
        steps.append({"step": step, "ok": ok, "focus": f, **extra})

    tabs, f = _tab_until(page, _is_stage, 120)
    record("Tab to AI Verification", f, _is_stage(f) and _visible(f), tabs=tabs, initially_open=f["expanded"])
    # A featured (already open) stage takes a second Enter: the first closes it, both on the same focused row.
    presses = 0
    while presses < 2:
        presses += 1
        page.press("Enter")
        f = page.focus()
        if not _is_stage(f) or f["expanded"] == "true":
            break
    record("Enter opens AI Verification", f, _is_stage(f) and f["expanded"] == "true" and f["peek"] == "ai_verification" and _visible(f),
           presses=presses)
    for step, expanded in (("Space closes AI Verification", "false"), ("Space reopens AI Verification", "true")):
        page.press("Space")
        f = page.focus()
        record(step, f, _is_stage(f) and f["expanded"] == expanded and _visible(f))
    calls = f["rest_calls"]
    page.settle(2300)
    page.evaluate(REFRESH_JS)
    f = page.focus()
    record("Focus stays visible through live ticks and a data refresh", f,
           _is_stage(f) and f["expanded"] == "true" and _visible(f) and f["rest_calls"] > calls, refetched=f["rest_calls"] - calls)
    tabs, f = _tab_until(page, _is_detail_link, 40)
    record("Tab to Open AI Verification in dashboard", f, _is_detail_link(f) and _visible(f), tabs=tabs)
    page.press("Escape")
    f = page.focus()
    record("Escape returns to the AI Verification stage", f, _is_stage(f) and f["expanded"] == "false" and f["peek"] is None and _visible(f))
    return steps


def _focused_id(page: CdpPipe) -> str:
    return str(page.evaluate("document.activeElement && document.activeElement !== document.body ? document.activeElement.id : 'BODY'"))


def run_controls(page: CdpPipe, base: str) -> dict[str, dict[str, Any]]:
    """Each control case's observed focus after a real Enter (or a plain re-render) against its expected focus."""
    page.goto(f"{base}/__harness/focus-controls.html")
    out: dict[str, dict[str, Any]] = {}
    for case, (start, expected) in CONTROL_CASES.items():
        page.evaluate(f"document.getElementById({json.dumps(start)}).focus()")
        page.press("Enter")
        got = _focused_id(page)
        out[case] = {"start": start, "expected": expected, "observed": got, "ok": got == expected}
    for case, start in RERENDER_CASES.items():
        page.evaluate(f"document.getElementById({json.dumps(start)}).focus()")
        page.evaluate("(async () => { (await import('react')).__rerender(); await new Promise(r => setTimeout(r, 100)); })()")
        got = _focused_id(page)
        out[case] = {"start": start, "expected": start, "observed": got, "ok": got == start}
    return out


# The open Unit's measured layout at the current pane width: the rail's border box, AI Verification's row and detail
# (one column: the detail under its row), its lanes, the Unit's focus order and anything clipped or scrolling sideways.
GEOMETRY_JS = r"""(() => {
  const box = (el) => { if (!el) return null; const r = el.getBoundingClientRect(); return { x: r.left, y: r.top, w: r.width, h: r.height, r: r.right, b: r.bottom }; };
  const rail = document.querySelector('.fc2-rail');
  const body = document.querySelector('.fc2-u-body');
  const peek = body?.querySelector('.fc2-sp-peek[data-stage="ai_verification"]') ?? null;
  const row = body?.querySelector('[data-action="stage"][data-stage="ai_verification"]') ?? null;
  const edge = rail.getBoundingClientRect();
  const clipped = [...rail.querySelectorAll('button, a, .fc2-ln, .fc2-urow-sub, .fc2-sp-cells, .fc2-cell')].filter(el => {
    const r = el.getBoundingClientRect();
    return r.width > 0 && (r.left < edge.left - 0.5 || r.right > edge.right + 0.5);
  }).map(el => el.dataset.action || el.className);
  const order = [...(body?.closest('.fc2-u')?.querySelectorAll('button:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])') ?? [])]
    .map(el => el.dataset.action === 'stage' ? `stage:${el.dataset.stage}` : el.dataset.action || (el.closest('.fc2-sp-peek') ? 'detail-link' : 'link'));
  return { rail: box(rail), rail_client: rail.clientWidth, scroll_x: rail.scrollWidth > rail.clientWidth + 1, scroll_y: rail.scrollHeight > rail.clientHeight,
    wide: rail.dataset.wide ?? null, layout: body?.dataset.layout ?? null, row: box(row), peek: box(peek),
    expanded: row?.getAttribute('aria-expanded') ?? null, peek_in_row: !!peek?.closest('.fc2-sp-stage'), lanes: box(peek?.querySelector('.fc2-lanes')),
    lane_rows: peek ? peek.querySelectorAll('.fc2-ln').length : 0, theme: document.documentElement.dataset.theme ?? 'dark', clipped, order,
    gate_cells: [...(body?.querySelectorAll('[data-stage="merge_gate"] .fc2-cell') ?? [])].map(el => ({ text: el.textContent.trim(), box: box(el),
      overflow: el.scrollWidth > el.clientWidth + 0.5 })) };
})()"""


def run_geometry(page: CdpPipe, base: str, theme: str, viewport: tuple[int, int], panes: tuple[int, ...],
                 scene: str = "verify-pending") -> list[dict[str, Any]]:
    """The open Unit with AI Verification open, measured at each pane width in turn (one page, live resizes)."""
    page.send("Emulation.setDeviceMetricsOverride", {"width": viewport[0], "height": viewport[1], "deviceScaleFactor": 1, "mobile": False})
    page.goto(f"{base}/__harness/sidebar.html?scene={scene}&theme={theme}")
    rows: list[dict[str, Any]] = []
    for pane in panes:
        page.evaluate(f"document.documentElement.style.setProperty('--hd-pane-w', '{pane}px')")
        page.settle(150)
        if page.evaluate("document.querySelector('[data-action=\"stage\"][data-stage=\"ai_verification\"]').getAttribute('aria-expanded')") != "true":
            page.evaluate("document.querySelector('[data-action=\"stage\"][data-stage=\"ai_verification\"]').click()")
            page.settle(150)
        rows.append({"pane": pane, "viewport": list(viewport), **page.evaluate(GEOMETRY_JS)})
    return rows


# Every AI Verification lane timer (`[lane id, text, data-live]`) in the folded live strip or the open detail.
TIMERS_JS = r"""((where) => {
  const root = document.querySelector(where === 'open' ? '.fc2-sp-peek[data-stage="ai_verification"]' : 'li[data-stage="ai_verification"] .fc2-sp-live');
  return root ? [...root.querySelectorAll('.fc2-ln')].map(ln => { const t = ln.querySelector('.fc2-timer'); return [ln.dataset.id, t?.textContent ?? null, t?.dataset.live ?? null]; }) : null;
})"""


def run_clocks(page: CdpPipe, base: str, pane: int, wait_ms: int = 2200) -> dict[str, list[list[Any]]]:
    """`verify-stale`'s lane timers folded then open, each read before and after `wait_ms` of real ticking."""
    page.goto(f"{base}/__harness/sidebar.html?scene=verify-stale&pane={pane}")
    row = "document.querySelector('[data-action=\"stage\"][data-stage=\"ai_verification\"]')"
    out: dict[str, list[list[Any]]] = {}
    for where in ("folded", "open"):
        if (page.evaluate(f"{row}.getAttribute('aria-expanded')") == "true") != (where == "open"):
            page.evaluate(f"{row}.click()")
            page.settle(150)
        out[f"{where}@0"] = page.evaluate(f"{TIMERS_JS}({json.dumps(where)})")
        page.settle(wait_ms)
        out[f"{where}@{wait_ms}"] = page.evaluate(f"{TIMERS_JS}({json.dumps(where)})")
    return out


# The whole rail with every stage detail open: rendered strings (text, `title`, `aria-label`) holding a retired word,
# each Unit's visible running marks (`[unit key, served state, count]`) and the overflow link's text.
SWEEP_JS = r"""(async () => {
  document.documentElement.setAttribute('data-live-motion', '');
  // The shim renderer rebuilds the DOM on each render: query the rail afresh after every click.
  for (let i = 0; i < 40; i++) {
    const shut = document.querySelector('.fc2-rail [data-action="stage"][aria-expanded="false"]');
    if (!shut) break;
    shut.click();
    await new Promise(r => setTimeout(r, 60));
  }
  const rail = document.querySelector('.fc2-rail');
  const said = [rail.innerText, ...[...rail.querySelectorAll('[title], [aria-label]')].flatMap(el => [el.getAttribute('title'), el.getAttribute('aria-label')])];
  const shown = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  return { banned: said.filter(t => t && /Failed|Consensus Reject|Review rejection/.test(t)), more: rail.querySelector('.fc2-rail-more')?.textContent.trim() ?? null,
    animated: [...document.querySelectorAll('[data-glyph="running"]')].filter(g => g.getAnimations({subtree: true}).length).length,
    units: [...rail.querySelectorAll('li.fc2-u')].map(u => [u.dataset.unit, u.dataset.state, [...u.querySelectorAll('[data-glyph="running"]')].filter(shown).length]) };
})()"""


def run_sweep(page: CdpPipe, base: str, scene: str, pane: int) -> dict[str, Any]:
    """`SWEEP_JS` over the sidebar `scene` (empty: the default sidebar) at `pane` px."""
    page.goto(f"{base}/__harness/sidebar.html?pane={pane}" + (f"&scene={scene}" if scene else ""))
    return {"scene": scene, "pane": pane, **page.evaluate(SWEEP_JS)}


# The rail held to `height` px: each `Next` press (one more than there are questions) with what it opened, where it
# landed, what holds focus and how many Unit spines are open; then the open review's `Show unit`, and a close.
PENDING_JS = r"""(async (height) => {
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const q = s => document.querySelector(s);
  const box = el => { const r = el.getBoundingClientRect(); return { top: r.top, bottom: r.bottom, height: r.height }; };
  const ids = s => [...document.querySelectorAll(s)].map(e => e.closest('[data-id]').dataset.id);
  const read = () => { const rail = q('.fc2-rail'), at = document.activeElement;
    return { open: ids('.fc2-asks [data-action="toggle-item"][aria-expanded="true"]'), focus: at?.closest('[data-id]')?.dataset.id ?? null, action: at?.dataset.action ?? null,
      units: document.querySelectorAll('[data-action="toggle-unit"][aria-expanded="true"]').length, scroll: rail.scrollTop, max: rail.scrollHeight - rail.clientHeight, wide: rail.scrollWidth - rail.clientWidth,
      box: box(at), rail: box(rail), head: box(q('.fc2-rail-head')), hash: location.hash }; };
  q('.fc2-rail').style.height = `${height}px`;
  await wait(150);
  const rows = ids('.fc2-asks [data-action="toggle-item"]');
  const first = read();
  const visits = [];
  for (let i = 0; i <= rows.length; i++) { q('[data-action="next-pending"]').click(); await wait(200); visits.push(read()); }
  const again = q('.fc2-asks [data-open="true"] [data-action="show-unit"]');
  if (again) { again.click(); await wait(300); }
  const shown = again ? read() : null;
  q('.fc2-asks [data-action="toggle-item"][aria-expanded="true"]').click();
  await wait(200);
  return { rows, first, visits, shown, closed: read() };
})"""


def run_pending(page: CdpPipe, base: str, scene: str, pane: int, height: int, theme: str = "dark") -> dict[str, Any]:
    """`PENDING_JS` over the sidebar `scene` (empty: the default sidebar) at `pane` px wide and `height` px tall."""
    page.goto(f"{base}/__harness/sidebar.html?pane={pane}&theme={theme}" + (f"&scene={scene}" if scene else ""))
    return {"scene": scene, "pane": pane, "height": height, **page.evaluate(f"{PENDING_JS}({height})")}


# With the rail scrolled partway and the first question's row focused, the next polls serve `window.__late`: a new
# question listed first and every Unit failing. The focus, scroll offset and open details before and after.
LATE_WORK_JS = r"""(async (height) => {
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const rail = () => document.querySelector('.fc2-rail');
  const read = () => ({ focus: document.activeElement?.closest('[data-id]')?.dataset.id ?? null, top: document.activeElement?.getBoundingClientRect().top ?? null, scroll: rail().scrollTop,
    open: document.querySelectorAll('.fc2-rail [aria-expanded="true"]:not([data-action="toggle-ws"], .fc2-rws-dec *)').length,
    rows: document.querySelectorAll('.fc2-asks > li').length, failing: document.querySelectorAll('.fc2-u[data-activity="attention"]').length });
  const base = window.__fcV2Scene;
  const mock = await import('/__harness/mock-data.js');
  let late = false;
  window.__fcV2Scene = (route, query) => {
    const served = base(route, query) ?? (query.includes('scope=session') ? { '/v2/inbox': mock.RAIL_INBOX, '/v2/workstreams': mock.RAIL_WORKSTREAMS }[route] : undefined);
    if (!late || !query.includes('scope=session')) return served;
    if (route === '/v2/inbox') return { ...served, items: [{ ...served.items[0], id: 'late', title: 'A late question', unit_key: 'pr:355' }, ...served.items] };
    if (route === '/v2/workstreams') return { ...served, workstreams: served.workstreams.map(w => ({ ...w, status: 'attention', units: w.units.map(u => ({ ...u, state: 'attention', need: null, spine: ['pass', 'fail', 'pending', 'pending'] })) })) };
    return served;
  };
  rail().style.height = `${height}px`;
  document.querySelector('.fc2-asks [data-action="toggle-item"]').focus({ preventScroll: true });
  rail().scrollTop = 120;
  await wait(150);
  const before = read();
  late = true;
  window.__fcMock.__version++;
  (await import('react')).__rerender();
  await wait(400);
  return { before, after: read() };
})"""


def run_late_work(page: CdpPipe, base: str, pane: int, height: int) -> dict[str, Any]:
    """`LATE_WORK_JS` over the default sidebar."""
    page.goto(f"{base}/__harness/sidebar.html?pane={pane}")
    return dict(page.evaluate(f"{LATE_WORK_JS}({height})"))


# Counts each Escape keydown that reaches the document unhandled (neither stopped nor prevented): the host's share.
HOST_ESCAPES_JS = r"""(() => { window.__fcHostEsc = 0;
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !e.defaultPrevented) window.__fcHostEsc++; }); })()"""
# The open units and workstreams (other levels Escape must leave alone) and the host's Escape count.
LEVELS_JS = r"""({ units: document.querySelectorAll('[data-action="toggle-unit"][aria-expanded="true"]').length,
  workstreams: document.querySelectorAll('[data-action="toggle-ws"][aria-expanded="true"]').length,
  host: window.__fcHostEsc })"""


def run_stage_escape(page: CdpPipe, base: str, scene: str, pane: int) -> dict[str, dict[str, Any]]:
    """Real Escape on the open AI Verification stage: from its own row, then from its detail's link, then once more on
    the closed row; each step's focus and the open levels / host Escape count around it."""
    page.goto(f"{base}/__harness/sidebar.html?scene={scene}&pane={pane}")
    page.evaluate(HOST_ESCAPES_JS)
    _tab_until(page, _is_stage, 120)

    def opened() -> None:
        for _ in range(2):
            if page.focus()["expanded"] == "true":
                return
            page.press("Enter")

    def escape() -> dict[str, Any]:
        was, before = page.focus(), page.evaluate(LEVELS_JS)
        page.press("Escape")
        return {"was": was, "focus": page.focus(), "before": before, "after": page.evaluate(LEVELS_JS)}

    opened()
    out = {"row": escape()}
    opened()
    _tab_until(page, _is_detail_link, 40)
    out["detail"] = escape()
    out["closed"] = escape()
    return out


# The focused control's box against the rail's visible part (under the sticky bar) and its position among the list's
# tabbable controls, once a full re-render settled.
RAIL_TAB_JS = r"""(async () => {
  const at = () => document.activeElement;
  if (!at()?.closest('.fc2-rail-list')) return null;
  (await import('react')).__rerender();
  await new Promise(r => setTimeout(r, 60));
  const tabbable = [...document.querySelectorAll('.fc2-rail-list :is(a[href], button, input, select, textarea, summary, [tabindex])')]
    .filter(e => e.tabIndex >= 0 && !e.disabled && e.getClientRects().length > 0);
  const r = at().getBoundingClientRect(), rail = document.querySelector('.fc2-rail').getBoundingClientRect(), style = getComputedStyle(at());
  return { label: (at().getAttribute('aria-label') ?? at().textContent).trim().slice(0, 60), action: at().dataset.action ?? null, inside: !!at().closest('.fc2-rail-list'), top: r.top, bottom: r.bottom,
    index: tabbable.indexOf(at()), count: tabbable.length,
    head: document.querySelector('.fc2-rail-head').getBoundingClientRect().bottom, end: rail.bottom, outline: `${style.outlineStyle} ${style.outlineWidth}` };
})()"""


class RailTabError(RuntimeError):
    """`run_rail_tab` never saw one whole, uninterrupted Tab pass through the rail's list."""


def run_rail_tab(page: CdpPipe, base: str, pane: int, height: int, limit: int = 90) -> list[dict[str, Any]]:
    """The default sidebar in a `height` px viewport with its first question open, Tab-traversed once from the bar through
    the list: one `RAIL_TAB_JS` row per control, from its first in order to the first Tab out after its last one.

    Raises `RailTabError` when `limit` Tabs never enter or never leave the list, a Tab skips or repeats one of its
    controls, or focus leaves early or drops to the page: such rows would not describe one traversal."""
    page.send("Emulation.setDeviceMetricsOverride", {"width": 1200, "height": height, "deviceScaleFactor": 1, "mobile": False})
    try:
        page.goto(f"{base}/__harness/sidebar.html?pane={pane}")
        page.evaluate("document.querySelector('[data-action=\"next-pending\"]').click()")
        page.settle(150)
        page.evaluate("document.querySelector('[data-action=\"next-pending\"]').focus()")
        rows: list[dict[str, Any]] = []
        for n in range(1, limit + 1):
            page.press("Tab", settle_ms=40)
            row = page.evaluate(RAIL_TAB_JS)
            done = len(rows)
            if row is None:
                if not rows:
                    continue
                if page.focus()["tag"] in (None, "BODY", "HTML"):
                    raise RailTabError(f"Tab {n}: focus dropped to the page after {done} controls")
                if done != rows[-1]["count"]:
                    raise RailTabError(f"Tab {n} left the list after {done} of its {rows[-1]['count']} controls")
                return rows
            if row["index"] != done or not row["inside"]:
                raise RailTabError(f"Tab {n}: expected control {done}, focus went to {row['index']} of {row['count']} ({row['label']!r}), settled inside the list: {row['inside']}")
            rows.append(row)
        raise RailTabError(f"{limit} Tabs never left the list ({len(rows)} controls traversed)" if rows else f"{limit} Tabs never entered the list")
    finally:
        page.send("Emulation.clearDeviceMetricsOverride")


def probe(react: str, chrome: str) -> dict[str, Any]:
    """One renderer's journeys (per pane) and controls."""
    routes = media.harness_handler(react).routes

    class ProbeHandler(media.HarnessHandler):
        pass

    ProbeHandler.routes = {**routes, "/__harness/focus-controls.html": ("text/html; charset=utf-8", CONTROLS_HTML)}

    httpd, base = media._start_capture_server(ProbeHandler)
    page = CdpPipe(chrome, 1200, 1600)
    try:
        version = page.send("Browser.getVersion", page=False).get("product")
        page.open_page()
        journeys = {f"{scene}@{pane}": run_journey(page, base, scene, pane) for scene in JOURNEY_SCENES for pane in PANES}
        controls = run_controls(page, base)
    finally:
        page.close()
        httpd.shutdown()
        httpd.server_close()
    ok = all(s["ok"] for steps in journeys.values() for s in steps) and all(c["ok"] for c in controls.values())
    return {"browser": version, "journeys": journeys, "controls": controls, "pass": ok}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Native keyboard-focus probe of desktop/plugin.js in headless Chromium.")
    parser.add_argument("--react", choices=("shim", "real", "both"), default="both", help="Renderer(s) to probe (default: both).")
    parser.add_argument("--out", type=Path, default=None, help="Also write the JSON report here.")
    args = parser.parse_args(argv)
    try:
        chrome = media.find_chrome()
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    modes = ("shim", "real") if args.react == "both" else (args.react,)
    report: dict[str, Any] = {"scenes": list(JOURNEY_SCENES), "panes": list(PANES), "renderers": {m: probe(m, chrome) for m in modes}}
    report["pass"] = all(r["pass"] for r in report["renderers"].values())
    text = json.dumps(report, indent=2)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
