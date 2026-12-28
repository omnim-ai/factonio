"""Give the Chromium test the real dispatch snapshot first, even on a fast renderer."""

import unittest
from unittest import mock

from tests import test_desktop_countersign_chromium as sign

# Queue one actual sample from inside the sign scene's dispatch. All subsequent reads
# are live. Independently witness the status on screen before the original promise resolves.
DISPATCH_FIRST = r"""(() => {
  const read = () => (%s);
  if (new URLSearchParams(location.search).has('refuse')) return read();
  if (!window.orderProbe) {
    const probe = window.orderProbe = {}, answer = window.__fcV2Scene;
    window.__fcV2Scene = (path, ...args) => {
      if (path !== '/countersign' || probe.dispatch) return answer(path, ...args);
      probe.dispatch = read();
      const response = answer(path, ...args);
      const observer = new MutationObserver(() => {
        const line = document.querySelector('.fc2-asks [data-kind="countersign"] [data-part="progress"]');
        if (line?.checkVisibility() && !probe.pending) probe.pending = [read().posts, line.innerText];
      });
      observer.observe(document.body, {subtree: true, childList: true, characterData: true});
      response.then(() => observer.disconnect(), () => observer.disconnect());
      return response;
    };
  }
  const p = window.orderProbe;
  if (p.dispatch && !p.delivered) { p.delivered = true; return p.dispatch; }
  return {...read(), order: [p.dispatch?.posts, p.dispatch?.hint, p.pending, p.delivered]};
})()"""


class TestDispatchOrder(unittest.TestCase):
    def test_first_post_can_precede_render(self) -> None:
        case = sign.TestCountersignInChromium
        suite = unittest.TestSuite([
            case('test_the_receipt_replaces_every_offer_and_takes_the_focus_until_fresh_reads_retire_the_item'),
            case('test_only_a_full_hold_sends_and_letting_go_keeps_the_reason'),
        ])
        with mock.patch.object(sign, 'STATE', DISPATCH_FIRST % sign.STATE):
            result = suite.run(unittest.TestResult())
        self.assertFalse(result.errors or result.skipped, result.errors or result.skipped)
        self.assertEqual(result.testsRun, 2)
        posts, hint, pending, delivered = case.got['settled']['order']
        self.assertEqual((posts, pending, delivered), (1, [1, 'Sending…'], True))
        if not result.wasSuccessful():
            details = ''.join(trace for _, trace in result.failures)
            self.fail(f'dispatch={hint!r}, pending={pending}, receipt={case.got["recorded"]["text"]!r}, '
                      f'settled posts={case.got["settled"]["posts"]}\n{details}')
