"""The Insights preview scenes (`dashboard.html?tab=insights&scene=insights-<name>`) rendered by the host's real React
reconciler in headless Chromium: each state is visible through the real `InsightsView`, and the harness request log
(`window.__harnessRequests`) shows which `/v2/insights` requests the page sent. The capture tool's QA overflow report
reads every Insights scene clean."""

from __future__ import annotations

import importlib.util
import json
import unittest
from typing import Any

from tests._env import PLUGIN_ROOT

# The rendered Insights state, every row's served `data-state`, the `/v2/insights` requests sent and the visible text.
STATE_JS = """(() => {
  const ins = document.querySelector('.fc2-ins');
  return { state: ins?.querySelector('[data-state]')?.dataset.state ?? null, alert: ins?.querySelector('[role=alert]')?.innerText ?? null,
    rows: Object.fromEntries([...document.querySelectorAll('.fc2-ins-prow')].map(r => [r.dataset.metric, r.dataset.state])),
    none: [...document.querySelectorAll('[data-field=none]')].map(n => n.innerText), notes: [...document.querySelectorAll('[data-field=perf-note], [data-field=state]')].map(n => n.innerText),
    stale: ins?.querySelector('.fc2-content > .fc2-note')?.innerText ?? null, plots: document.querySelectorAll('.fc2-ins-prow').length,
    retry: !!document.querySelector('[data-action=retry]'), back: !!document.querySelector('[data-action=zoom-back]'),
    title: document.querySelector('#fc2-ins-scope-h')?.innerText ?? null, phase: document.querySelector('.fc2-ins select[name=phase]')?.value ?? null, sent: window.__harnessRequests.map(r => r.path).filter(p => p.startsWith('/v2/insights')) };
})()"""
# Picks the `select[name=<name>]` option `<value>` the way a user does (a native `change` event React listens to).
SELECT_JS = """(() => {{ const s = document.querySelector('.fc2-ins select[name={name}]');
  Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(s, {value}); s.dispatchEvent(new Event('change', {{ bubbles: true }})) }})()"""
# Fails every hourly (`day=`) Insights request with a retryable 503, then selects the first plotted period.
FAIL_HOURLY_JS = """window.__fcV2Scene = (route, query = '') => route === '/v2/insights' && new URLSearchParams(query).get('day')
  ? Promise.reject({ status: 503, body: { detail: { code: 'store_unavailable', message: 'Hourly data unavailable' } } }) : undefined;
document.querySelector('.fc2-ins-hit').dispatchEvent(new MouseEvent('click', { bubbles: true }))"""
RANGE_JS = "[...document.querySelectorAll('.fc2-ins button')].find(b => b.innerText.trim() === {label}).click()"
# The inline comparison: its heading and served text, the focused control and the detail requests sent.
DETAIL_JS = """(() => {
  const d = document.querySelector('.fc2-ins-detail'), q = (s) => d?.querySelector(s)?.innerText ?? null;
  return { metric: d?.dataset.metric ?? null, head: q('h5'), summary: q('[data-field=detail-summary]'), page: q('[data-field=page]'),
    rows: d ? d.querySelectorAll('.fc2-ins-crow').length : 0, hook: q('.fc2-ins-groups[data-by=hook] tbody th'), unlinked: q('[data-field=unlinked]'),
    open: q('.fc2-ins-cbody'), stale: q('[data-state=stale]'), unsupported: q('[data-field=detail-unsupported]'),
    bands: document.querySelectorAll('.fc2-ins-selband').length, focus: document.activeElement?.getAttribute('aria-label') ?? document.activeElement?.id ?? null,
    sent: window.__harnessRequests.map(r => r.path).filter(p => p.startsWith('/v2/insights')) };
})()"""
# Selects the newest point of `metric` from the keyboard (focus its plot, then End).
KEY_JS = """(() => {{ const s = document.querySelector('.fc2-ins-prow[data-metric={metric}] .fc2-ins-plot'); s.focus();
  s.dispatchEvent(new KeyboardEvent('keydown', {{ key: {key}, bubbles: true }})) }})()"""
HIT_JS = "[...document.querySelectorAll('.fc2-ins-prow[data-metric={metric}] .fc2-ins-hit')].at({i}).dispatchEvent(new MouseEvent('click', {{ bubbles: true }}))"
ESC_JS = "document.querySelector('.fc2-ins-detail').dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))"
TABLE_JS = """[...document.querySelectorAll('[data-action=inspect][aria-label^="Compare Mechanical wall time"]')].at(-1).click()"""
# Holds the first detail read until `window.__release()` (then it answers as served), so it settles after a newer selection.
LATE_JS = """window.__held = []; window.__release = () => window.__held.splice(0).forEach(f => f());
window.__fcV2Scene = (route, query = '') => {
  if (route !== '/v2/insights/detail' || window.__heldOnce) return undefined;
  window.__heldOnce = true;
  return import('/__harness/mock-data.js').then(m => new Promise(resolve => window.__held.push(() => resolve(m.v2InsightsDetail(query)))));
};"""
# Each plot's readout line against its row: the line's box, the plot's, its x axis's and the row's, the text, the slider's
# `aria-valuetext` / `aria-valuenow` and the readout's period index.
READOUT_JS = """(() => Object.fromEntries({metrics}.map(m => {{
  const row = document.querySelector(`.fc2-ins-prow[data-metric=${{m}}]`), box = (s) => {{ const r = row.querySelector(s).getBoundingClientRect();
    return {{ top: r.top, bottom: r.bottom, left: r.left, right: r.right, height: r.height }} }}, line = row.querySelector('.fc2-ins-readout'), svg = row.querySelector('.fc2-ins-plot');
  return [m, {{ line: box('.fc2-ins-readout'), plot: box('.fc2-ins-plot'), axis: box('.fc2-ins-axis'), row: box('.fc2-ins-pplot'), text: line.innerText,
    title: line.title, index: line.dataset.index ?? null, valuetext: svg.getAttribute('aria-valuetext'), selected: svg.getAttribute('aria-valuenow') }}];
}})))()"""
# The viewport center of `metric`'s hit area `i` (scrolled into view), for a real pointer move.
HIT_AT_JS = """(() => {{ const h = document.querySelectorAll('.fc2-ins-prow[data-metric={metric}] .fc2-ins-hit')[{i}]; h.scrollIntoView({{ block: 'center' }});
  const r = h.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()"""
# Hourly token, duration and call plots: the units whose readouts are longest.
GEOMETRY_METRICS = ("output_tokens_per_call", "run_seconds", "calls_per_run")
GEOMETRY_WIDTHS = (375, 420, 660, 1440)


def _key(metric: str, key: str = "End") -> str:
    return KEY_JS.format(metric=metric, key=json.dumps(key))


def _hit(metric: str, i: int) -> str:
    return HIT_JS.format(metric=metric, i=i)


def _click(action: str) -> str:
    return f"document.querySelector('.fc2-ins [data-action={action}]').click()"


def _pick(name: str, value: str) -> str:
    return SELECT_JS.format(name=name, value=json.dumps(value))


def _range(label: str) -> str:
    return RANGE_JS.format(label=json.dumps(label))


def _media() -> Any:
    spec = importlib.util.spec_from_file_location("capture_readme_media_focus", PLUGIN_ROOT / "tools" / "capture_readme_media_focus.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _readout_geometry(page: Any, base: str, width: int) -> dict[str, Any]:
    """At viewport `width`: an hourly view's selected period readouts, then each plot's readout under a real pointer."""
    page.send("Emulation.setDeviceMetricsOverride", {"width": width, "height": 1100, "deviceScaleFactor": 1, "mobile": False})
    page.goto(f"{base}/__harness/dashboard.html?tab=insights")
    page.settle(300)
    for js in (_hit("run_seconds", 15), _click("view-hourly"), _hit("run_seconds", 12)):
        page.evaluate(js)
        page.settle(300)
    probe = READOUT_JS.format(metrics=json.dumps(list(GEOMETRY_METRICS)))
    selected, hovered = page.evaluate(probe), {}
    for metric in GEOMETRY_METRICS:
        x, y = page.evaluate(HIT_AT_JS.format(metric=metric, i=3))
        page.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
        page.settle(150)
        hovered[metric] = page.evaluate(probe)[metric]
    page.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 0, "y": 0})
    page.send("Emulation.clearDeviceMetricsOverride")
    return {"selected": selected, "hovered": hovered}


def _run_scenes() -> dict[str, Any]:
    mod = _media()
    try:
        chrome = mod.media.find_chrome()
    except FileNotFoundError as exc:
        raise unittest.SkipTest(str(exc)) from exc
    httpd, base = mod.media._start_capture_server(mod.media.harness_handler("real"))
    out: dict[str, Any] = {}
    try:
        page = mod.CdpPipe(chrome, 1440, 1600)
        try:
            page.open_page()

            def visit(scene: str, *acts: str, probe: str = STATE_JS) -> list[dict[str, Any]]:
                page.goto(f"{base}/__harness/dashboard.html?tab=insights" + (f"&scene={scene}" if scene else ""))
                page.settle(300)
                steps = [page.evaluate(probe)]
                for js in acts:
                    page.evaluate(js)
                    page.settle(300)
                    steps.append(page.evaluate(probe))
                return steps

            out["default"] = visit("", _range("7 days"), _pick("repo", "platform-web"), _pick("phase", "build"))
            out["legacy"] = visit("insights-legacy", _range("All time"))
            out["loading"] = visit("insights-loading")
            out["empty"] = visit("insights-empty")
            out["calls-unavailable"] = visit("insights-calls-unavailable")
            out["error"] = visit("insights-error", "document.querySelector('[data-action=retry]').click()")
            out["refresh-error"] = visit("insights-refresh-error")
            out["zoom-error"] = visit("", _range("7 days"), _pick("phase", "build"), FAIL_HOURLY_JS,
                                      "document.querySelector('[data-action=view-hourly]').click()", "document.querySelector('[data-action=zoom-back]')?.click()")
            out["inspect"] = visit("", _key("output_tokens_per_call"), _click("detail-next"), _click("detail-prev"), _click("open-contributor"), ESC_JS, probe=DETAIL_JS)
            out["hook"] = visit("", _hit("mechanical_seconds", -1), _click("open-contributor"), probe=DETAIL_JS)
            out["table"] = visit("", _click("toggle-perf-table"), TABLE_JS, _click("clear-selection"), probe=DETAIL_JS)
            out["late"] = visit("", LATE_JS, _hit("output_tokens_per_call", -2), _hit("output_tokens_per_call", -1), "window.__release()", probe=DETAIL_JS)
            out["stale"] = visit("insights-stale", _key("output_tokens_per_call"), "window.__release()", probe=DETAIL_JS)
            out["plots-only"] = visit("insights-plots-only", _key("output_tokens_per_call"), probe=DETAIL_JS)
            out["geometry"] = {w: _readout_geometry(page, base, w) for w in GEOMETRY_WIDTHS}
        finally:
            page.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
    out["qa"] = mod.media.qa_overflow(chrome, mod.media.INSIGHTS_QA["dashboard"])
    return out


class TestInsightsScenesInChromium(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.runs = _run_scenes()

    def test_each_range_repository_or_worker_filter_change_sends_exactly_one_new_summary_request(self):
        sent = [s["sent"] for s in self.runs["default"]]
        self.assertEqual(sent[0], ["/v2/insights?range=30d&performance=1"])
        self.assertEqual([b[len(a):] for a, b in zip(sent, sent[1:], strict=False)], [["/v2/insights?range=7d&performance=1"],
            ["/v2/insights?range=7d&repo=platform-web&performance=1"], ["/v2/insights?range=7d&repo=platform-web&performance=1&phase=build"]])
        self.assertEqual({s["state"] for s in self.runs["default"]}, {"content"})

    def test_an_older_backend_shows_legacy_insights_with_a_notice_and_never_requests_performance(self):
        first, after = self.runs["legacy"]
        self.assertEqual((first["state"], first["rows"]), ("content", {}))
        self.assertEqual(first["notes"][0], "This Factonio backend doesn't provide performance metrics yet; update it to see Performance.")
        self.assertEqual(after["sent"], ["/v2/insights?range=30d", "/v2/insights?range=all"])

    def test_a_pending_performance_request_shows_loading(self):
        (run,) = self.runs["loading"]
        self.assertEqual((run["state"], run["sent"]), ("loading", ["/v2/insights?range=30d&performance=1"]))

    def test_a_range_without_samples_shows_every_series_empty(self):
        (run,) = self.runs["empty"]
        self.assertEqual(run["state"], "content")
        self.assertEqual(set(run["rows"].values()), {"empty"})
        self.assertEqual(set(run["none"]), {"No measured samples in this range."})

    def test_unavailable_call_data_leaves_the_other_series_usable(self):
        (run,) = self.runs["calls-unavailable"]
        self.assertEqual(run["rows"], {"run_seconds": "ok", "step_seconds": "partial", "call_seconds": "unavailable", "output_tokens_per_call": "unavailable",
                                       "calls_per_run": "unavailable", "mechanical_seconds": "ok", "formal_seconds": "ok"})
        self.assertEqual(run["none"], ["Unavailable: these measurements could not be read."] * 3)
        self.assertIn("Partial: some samples lack this measurement and are left out.", run["notes"])

    def test_a_retryable_server_error_is_shown_with_retry_which_recovers(self):
        failed, retried = self.runs["error"]
        self.assertEqual((failed["state"], failed["alert"], failed["retry"]), ("error", "The Insights store is temporarily unavailable; retry.", True))
        self.assertEqual((retried["state"], retried["retry"]), ("content", False))
        self.assertEqual(retried["sent"], ["/v2/insights?range=30d&performance=1"] * 2)

    def test_a_failed_live_refresh_of_the_same_scope_keeps_the_plots_with_the_stale_content_note(self):
        (run,) = self.runs["refresh-error"]
        self.assertEqual((run["state"], run["alert"], run["retry"]), ("content", None, False))
        self.assertEqual(run["stale"], "Live updates paused · retrying")
        self.assertEqual(run["plots"], 7)
        self.assertEqual(run["sent"], ["/v2/insights?range=30d&performance=1"] * 2)

    def test_back_survives_a_failed_hourly_request_and_restores_the_window_and_filters_without_retrying_the_day(self):
        *_, failed, back = self.runs["zoom-error"]
        day = failed["sent"][-1]
        self.assertRegex(day, r"^/v2/insights\?range=24h&performance=1&day=\d{4}-\d{2}-\d{2}&phase=build$")
        self.assertEqual((failed["state"], failed["alert"], failed["retry"], failed["back"], failed["plots"]), ("error", "Hourly data unavailable", True, True, 0))
        self.assertRegex(failed["title"], r"^\d{4}-\d{2}-\d{2} · hourly · All repositories$")
        self.assertEqual((back["state"], back["back"], back["title"], back["phase"]), ("content", False, "Last 7 days · All repositories", "build"))
        self.assertIn("/v2/insights?range=7d&performance=1&phase=build", failed["sent"])
        self.assertEqual(back["sent"][: len(failed["sent"])], failed["sent"])
        self.assertEqual([p for p in back["sent"] if "day=" in p], [day])

    def test_a_keyboard_selection_opens_the_comparison_with_every_page_one_contributor_in_place_and_escape_restores_focus(self):
        _, opened, second, first, contributor, closed = self.runs["inspect"]
        newest = opened["sent"][-1]
        self.assertRegex(newest, r"^/v2/insights/detail\?range=30d&snapshot=[^&]+&metric=output_tokens_per_call&start_ms=\d+$")
        self.assertEqual((opened["metric"], opened["bands"], opened["rows"], opened["page"]), ("output_tokens_per_call", 7, 20, "Contributing Cards 1–20 of 26 · highest first"))
        self.assertEqual((second["sent"][-1], second["rows"], second["page"]), (f"{newest}&cursor=c20", 6, "Contributing Cards 21–26 of 26 · highest first"))
        self.assertEqual((first["rows"], first["summary"]), (20, opened["summary"]))
        self.assertRegex(contributor["sent"][-1], rf"^{newest.replace('?', '[?]')}&key=k[0-9a-f]+$")
        self.assertRegex(contributor["open"], r"Throughput\s+\d+(\.\d)? output tokens per measured second")
        self.assertEqual((closed["metric"], closed["bands"], closed["focus"]), (None, 0, "Output tokens per call per period"))
        self.assertEqual(len([p for p in closed["sent"] if p.startswith("/v2/insights?")]), 1)

    def test_a_pointer_selection_on_verification_names_the_slow_check_and_a_receipt_lists_each_check_time(self):
        _, opened, receipt = self.runs["hook"]
        self.assertEqual((opened["metric"], opened["hook"]), ("mechanical_seconds", "property-tests · property_test"))
        self.assertIn("property-tests", receipt["open"])
        self.assertIn("publish-merge-formal", receipt["open"])

    def test_a_table_median_opens_the_comparison_focusing_its_heading_and_close_focuses_that_cell(self):
        _, _, opened, closed = self.runs["table"]
        self.assertEqual((opened["metric"], opened["focus"]), ("mechanical_seconds", "fc2-ins-detail-mechanical_seconds"))
        self.assertEqual(closed["metric"], None)
        self.assertRegex(closed["focus"], r"^Compare Mechanical wall time, \d{4}-\d{2}-\d{2}$")

    def test_a_late_reply_for_an_older_selection_never_replaces_the_newer_one(self):
        *_, held, released = self.runs["late"]
        self.assertEqual(held["head"], released["head"])
        self.assertEqual((released["rows"], released["page"]), (20, "Contributing Cards 1–20 of 26 · highest first"))
        self.assertEqual(len([p for p in released["sent"] if p.startswith("/v2/insights/detail")]), 2)

    def test_a_stale_snapshot_refetches_the_summary_once_and_restarts_at_page_one_of_the_new_snapshot(self):
        _, stale, refreshed = self.runs["stale"]
        self.assertEqual((stale["rows"], stale["stale"] is not None), (0, True))
        self.assertEqual([p for p in stale["sent"] if p.startswith("/v2/insights?")], ["/v2/insights?range=30d&performance=1"] * 2)
        summaries = [p for p in refreshed["sent"] if p.startswith("/v2/insights?")]
        self.assertEqual(summaries, ["/v2/insights?range=30d&performance=1"] * 2)
        self.assertRegex(refreshed["sent"][-1], r"snapshot=[^&]+\.2&metric=output_tokens_per_call&start_ms=\d+$")
        self.assertEqual((refreshed["stale"], refreshed["rows"]), (None, 20))

    def test_without_detail_support_a_selection_marks_the_period_and_reads_no_detail(self):
        _, run = self.runs["plots-only"]
        self.assertEqual((run["bands"], run["unsupported"]), (7, "Comparing the samples of a period needs a newer Factonio backend."))
        self.assertEqual([p for p in run["sent"] if "detail" in p], [])

    def test_each_hourly_readout_is_one_line_below_its_x_axis_inside_its_row_at_every_width_for_hover_and_selection(self):
        for width, run in self.runs["geometry"].items():
            for mode, rows in (("selected", run["selected"]), ("hovered", run["hovered"])):
                for metric, r in rows.items():
                    with self.subTest(width=width, mode=mode, metric=metric):
                        line, plot, axis, box = r["line"], r["plot"], r["axis"], r["row"]
                        self.assertEqual(r["index"], "12" if mode == "selected" else "3")
                        self.assertRegex(r["text"], r"^\d{4}-\d{2}-\d{2} \d{2}:00–\d{2}:00 UTC: ")
                        self.assertEqual((r["title"], r["selected"]), (r["text"], "12"))
                        if mode == "selected":
                            self.assertEqual(r["text"], r["valuetext"])
                        self.assertEqual(line["height"], 16)
                        self.assertGreaterEqual(line["top"], max(axis["bottom"], plot["bottom"]))
                        self.assertLessEqual(line["bottom"], box["bottom"])
                        self.assertGreaterEqual(line["left"], box["left"])
                        self.assertLessEqual(line["right"], box["right"])

    def test_every_insights_scene_reads_clean_in_the_qa_overflow_report(self):
        self.assertEqual(self.runs["qa"], {name: "" for name, *_ in _media().media.INSIGHTS_QA["dashboard"]})


if __name__ == "__main__":
    unittest.main()
