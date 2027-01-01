"""Review questions in real Chromium. Exercise both scopes, the required note, confirmation, focus,
refusals and slow reads. Holds still protect landing, not answers to owner questions.
"""

from __future__ import annotations

import json
import time
import unittest
from typing import Any

from tests.test_desktop_rail_chromium import _probe

POSTS = "window.__harnessRequests.filter(r => r.method === 'POST' && r.path === '/v2/decide').map(r => r.body)"
STATE = """(() => { const card = document.querySelector('.fc2-asks .fc2-question'), line = card?.querySelector('[data-part=progress]'); return {
  posts: %s.length, items: document.querySelectorAll('.fc2-asks .fc2-item').length, text: card?.innerText ?? '',
  why: card?.querySelector('textarea')?.value ?? null, focus: document.activeElement.matches('.fc2-question [role=status]'),
  offers: document.querySelectorAll('.fc2-question :is([data-action=confirm], [data-action=open-confirm])').length,
  count: document.querySelector('.fc2-beacon')?.innerText.replace(/\\s+/g, ' ') ?? null,
  answered: window.__answered ?? null, progress: line?.checkVisibility({ visibilityProperty: true, opacityProperty: true }) ? line.innerText : null }; })()""" % POSTS
ANSWERED = """(() => { const answer = window.__fcV2Scene, done = () => { window.__answered++; }; window.__answered = 0;
  window.__fcV2Scene = (path, ...rest) => { const served = answer(path, ...rest); if (path === '/v2/decide') served.then(done, done); return served; }; })()"""
OVERFLOW = """(() => { const rail = document.querySelector('.fc2-rail'), edge = rail.getBoundingClientRect().right;
  return [rail.scrollWidth - rail.clientWidth, [...rail.querySelectorAll('.fc2-act, .fc2-act *')].filter(e => e.getBoundingClientRect().right > edge
    || (e.clientWidth > 0 && e.scrollWidth > e.clientWidth + 1)).map(e => e.dataset.action || e.className || e.tagName)]; })()"""
OPEN = '[data-action=open-confirm]'
CONFIRM = '[data-action=confirm]'
SCOPES = ('0418', '0419')


class _Hand:
    def __init__(self, page: Any) -> None:
        self.page = page

    def mouse(self, kind: str, at: list[float]) -> None:
        self.page.send("Input.dispatchMouseEvent", {"type": kind, "x": at[0], "y": at[1], "button": "left", "clickCount": 1})

    def at(self, selector: str) -> list[float]:
        return list(self.page.evaluate(f"""(async () => {{ const selector = {json.dumps('.fc2-asks ' + selector)};
          for (let i=0; i<100; i++) {{ const e = document.querySelector(selector); if (e) {{ e.scrollIntoView({{ block: 'center' }});
            const b = e.getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]; }} await new Promise(r=>setTimeout(r, 30)); }}
          throw Error(selector + ': ' + document.body.innerText); }})()"""))

    def click(self, selector: str) -> None:
        at = self.at(selector)
        self.mouse('mousePressed', at)
        self.mouse('mouseReleased', at)
        time.sleep(0.1)

    def review(self, suffix: str = '0418') -> None:
        self.click(f'[data-id="decision-{suffix.zfill(16)}"] [data-action=toggle-item]')
        self.click(OPEN)

    def write(self, text: str) -> None:
        self.page.send('Input.insertText', {'text': text})

    def until(self, expr: str, seconds: float = 8) -> dict[str, Any]:
        end = time.monotonic() + seconds
        while True:
            state = dict(self.page.evaluate(STATE))
            if time.monotonic() > end or self.page.evaluate(f"(s => {expr})({json.dumps(state)})"):
                return state
            time.sleep(0.05)


def _run(mod: Any, page: Any, base: str) -> dict[Any, Any]:
    out: dict[Any, Any] = {}
    hand = _Hand(page)
    url = f'{base}/__harness/sidebar.html?scene=sign&pane=320'
    page.goto(url)
    page.evaluate(ANSWERED)
    out['start'] = page.evaluate(STATE)
    hand.review()
    hand.write('Fine for now.')
    hand.click('[data-action=cancel]')
    hand.click(OPEN)
    out['draft'] = page.evaluate(STATE)
    hand.click(CONFIRM)
    # The request can be logged before React renders progress. Observe both before the answer.
    out['sending'] = hand.until("s.answered > 0 || s.posts === 1 && s.progress === 'Sending…'")
    out['recorded'] = hand.until("s.text.includes('Answer recorded: Accept review.')")
    out['settled'] = hand.until('s.items === 1')
    out['body'] = page.evaluate(POSTS)
    page.goto(url + '&refuse=1')
    hand.review()
    hand.write('Fine for now.')
    out['typed'] = page.evaluate(STATE)
    hand.click(CONFIRM)
    out['refused'] = hand.until("s.text.includes('Nothing was recorded')")
    if out['refused']['why'] is None:
        hand.click(OPEN)
        out['refused'] = page.evaluate(STATE)
    return out


class TestCountersignInChromium(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.got = _probe('real', _run)

    def test_only_confirm_sends_and_cancel_keeps_the_reason(self) -> None:
        s = self.got['start']
        self.assertEqual((s['posts'], s['items'], s['count']), (0, 2, '2 need you · nothing running'))
        s = self.got['draft']
        self.assertEqual((s['posts'], s['why']), (0, 'Fine for now.'))
        self.assertIn('Round 2\nCode Check · Rejected:', s['text'])
        self.assertIn('Behavior Check · Inconclusive:', s['text'])
        self.assertNotRegex(s['text'], '[0-9a-f]{40}')
        s = self.got['sending']
        self.assertEqual((s['posts'], s['answered'], s['progress']), (1, 0, 'Sending…'))
        self.assertIn('Sending…', s['text'])
        self.assertEqual(self.got['body'], [dict(stream='ws-sign', question='e_000000000418', digest='0418'.zfill(64),
                                                 option='accept_review', note='Fine for now.', confirmed=True)])

    def test_the_receipt_replaces_every_offer_and_takes_the_focus_until_fresh_reads_retire_the_item(self) -> None:
        s = self.got['recorded']
        self.assertIn('Answer recorded: Accept review.', s['text'])
        self.assertEqual((s['items'], s['offers'], s['focus'], s['count']), (2, 0, True, '1 needs you · nothing running'))
        s = self.got['settled']
        self.assertEqual((s['items'], s['offers'], s['posts'], s['count']), (1, 0, 1, '1 needs you · nothing running'))

    def test_typing_waits_for_confirm_and_a_refusal_keeps_the_question_and_the_reason(self) -> None:
        self.assertEqual(self.got['typed']['posts'], 0)
        s = self.got['refused']
        self.assertIn('Change #418 moved to a new head while you were reviewing. Nothing was recorded.', s['text'])
        self.assertEqual((s['posts'], s['items'], s['why'], s['count']), (1, 2, 'Fine for now.', '2 need you · nothing running'))


class TestCorrectedReasonInChromium(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        def run(mod: Any, page: Any, base: str) -> dict[Any, Any]:
            out = {}
            hand = _Hand(page)
            for suffix in SCOPES:
                for pane, theme in ((260, 'light'), (320, 'dark'), (560, 'light')):
                    page.goto(f'{base}/__harness/sidebar.html?scene=sign&pane={pane}&theme={theme}')
                    hand.review(suffix)
                    out[suffix, pane, 'overflow'] = page.evaluate(OVERFLOW)
                    hand.click(CONFIRM)
                    blank = page.evaluate(STATE)
                    hand.write('Accepted.')
                    typed = hand.until("s.why === 'Accepted.' && !s.text.includes('Note is required.')")
                    at = hand.at(CONFIRM)
                    hand.mouse('mousePressed', at)
                    time.sleep(0.2)
                    moved = hand.at(CONFIRM)
                    hand.mouse('mouseReleased', at)
                    hand.until('s.posts === 1')
                    out[suffix, pane] = blank, typed, at, moved, page.evaluate(POSTS)
            return out
        cls.got = _probe('real', run)

    def test_the_open_review_never_overflows_the_sidebar(self) -> None:
        for suffix in SCOPES:
            for pane in (260, 320, 560):
                self.assertEqual(self.got[suffix, pane, 'overflow'], [0, []])

    def test_the_corrected_reason_clears_the_error_and_the_button_stays_under_the_pointer_and_sends_once(self) -> None:
        for suffix in SCOPES:
            for pane in (260, 320, 560):
                with self.subTest(suffix=suffix, pane=pane):
                    blank, typed, at, moved, sent = self.got[suffix, pane]
                    self.assertIn('Note is required.', blank['text'])
                    self.assertNotIn('Note is required.', typed['text'])
                    self.assertEqual((blank['posts'], typed['posts'], typed['why'], moved), (0, 0, 'Accepted.', at))
                    self.assertEqual([(b['note'], b['question']) for b in sent], [('Accepted.', 'e_' + suffix.zfill(12))])


class TestFailedFormFocusInChromium(unittest.TestCase):
    def test_a_failed_write_leaves_focus_where_the_owner_went_and_a_missing_reason_takes_it_at_once(self) -> None:
        def run(mod: Any, page: Any, base: str) -> dict[Any, Any]:
            hand, out = _Hand(page), {}
            for where in ('stayed', 'moved', 'canceled'):
                page.goto(f'{base}/__harness/sidebar.html?scene=sign&pane=320&refuse=1')
                hand.review()
                hand.click(CONFIRM)
                out['blank'] = page.evaluate('document.activeElement.name')
                hand.write('first')
                hand.click(CONFIRM)
                if where == 'canceled':
                    hand.click('[data-action=cancel]')
                if where != 'stayed':
                    page.evaluate("document.querySelector('[data-action=next-pending]').focus()")
                s = hand.until("s.text.includes('Nothing was recorded')")
                out[where] = [page.evaluate('document.activeElement.dataset.action || document.activeElement.dataset.part'), s]
            return out
        got = _probe('real', run)
        self.assertEqual(got['blank'], 'note')
        for where in ('moved', 'canceled', 'stayed'):
            focus, state = got[where]
            self.assertIn('Nothing was recorded', state['text'])
            self.assertEqual(focus, 'question-result' if where == 'stayed' else 'next-pending')


class TestHoldInChromium(unittest.TestCase):
    """The live hold control is now on Land. A navigation or a pending read still cancels it."""
    def test_navigation_cancels_the_hold_and_only_a_whole_new_hold_sends(self) -> None:
        self.check_hold(False)

    def test_invalidated_reads_cancel_the_hold_and_only_a_whole_new_one_after_they_answer_sends(self) -> None:
        self.check_hold(True)

    def check_hold(self, invalidate: bool) -> None:
        def run(mod: Any, page: Any, base: str) -> dict[Any, Any]:
            hand = _Hand(page)
            page.goto(f'{base}/__harness/sidebar.html?scene=cards&pane=320')
            page.evaluate("location.hash = '#/one'; history.pushState(null, '', '#/two')")
            hand.click('[data-id^="land_change"] [data-action=toggle-item]')
            hold = '[data-action=hold]'
            state = """[document.querySelector('.fc2-asks [data-action=hold]').dataset.holding,
              document.querySelector('.fc2-asks [data-part=hold-hint]').innerText,
              window.__harnessRequests.filter(r=>r.path==='/land-change' && r.method==='POST').length]"""
            if invalidate:
                page.evaluate("""import('@hermes/plugin-sdk').then(sdk => { const serve = window.__fcV2Scene;
                  window.__refresh = () => { window.__fcV2Scene = (p, ...args) => { const v = serve(p, ...args);
                    // The harness also looks up item details synchronously in the global list.
                    return p !== '/v2/inbox' || !args[0].includes('scope=session') || v === undefined ? v
                      : (window.__done = new Promise(resolve => setTimeout(()=>resolve(v),2500))); };
                    void sdk.useQueryClient().invalidateQueries({queryKey:['factonio','v2','inbox']}); }; })""")
            for step in ([0] if invalidate else [-1, 1, 0]):
                at = hand.at(hold)
                page.evaluate("document.querySelector('.fc2-asks [data-action=hold]').focus()")
                if step == 1:
                    page.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': ' ', 'code': 'Space', 'windowsVirtualKeyCode': 32})
                else:
                    hand.mouse('mousePressed', at)
                time.sleep(0.15)
                self.assertEqual(page.evaluate(state), ['true', 'Holding. Release to cancel.', 0])
                if invalidate:
                    page.evaluate('window.__refresh()')
                elif step:
                    nav = page.send('Page.getNavigationHistory', {})
                    page.send('Page.navigateToHistoryEntry', {'entryId': nav['entries'][nav['currentIndex'] + step]['id']})
                else:
                    page.evaluate("history.pushState(null, '', '#/three')")
                time.sleep(1.2)
                self.assertEqual(page.evaluate(state), ['false', 'Canceled. Nothing was sent.', 0])
                if step == 1:
                    page.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': ' ', 'code': 'Space', 'windowsVirtualKeyCode': 32})
                else:
                    hand.mouse('mouseReleased', at)
                if invalidate:
                    hand.click(hold)
                    self.assertEqual(page.evaluate(state), ['false', 'Review refreshing. Hold again.', 0])
                    page.evaluate('window.__done')
                    time.sleep(0.2)
            at = hand.at(hold)
            hand.mouse('mousePressed', at)
            time.sleep(1.3)
            hand.mouse('mouseReleased', at)
            return {'sent': page.evaluate("window.__harnessRequests.filter(r=>r.path==='/land-change' && r.method==='POST').map(r=>r.body.change_id)")}
        self.assertEqual(_probe('real', run)['sent'], [521])
