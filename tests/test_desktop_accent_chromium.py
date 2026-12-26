"""Contrast of accent-derived text in the shipped Desktop UI, using the real React capture host."""

from __future__ import annotations

import unittest
from typing import Any

from tests.test_desktop_rail_chromium import _probe

# Witnesses prevent a missing scene, lost accent or empty enumeration from passing.
SCENES = {
    "": {"Land change", "UI-v2 Wave 2: thin desktop UI", "Type SHA instead", "1 audit finding"},
    "&tab=work&item=land_change-3f9a1c2b7d4e5f60": {"Open in the Inspector", "Archive workstream…"},
    "&tab=work&scene=work-active": {"Collect readings", "Next"},
    "&scene=dependencies": {"#571", "In progress"},
    "&tab=settings": {"Factory policy"},
    "&tab=insights": {"Factory policy"},
}

# Discover text by its foreground's response to a temporary host accent, not by class or exact green.
# Measure only after restoring the host. Composite the actual translucent sRGB layers from outside in.
MEASURE = r"""(() => {
  const root = document.documentElement;
  if (getComputedStyle(root).colorScheme !== 'light') throw Error('expected light host');
  const elements = [...document.querySelectorAll(':is(.fc2-page,.fc2-root,.fc2-beacon-wrap) *')].filter(e =>
    e.checkVisibility({opacityProperty: true, visibilityProperty: true}) && !e.closest('.fc2-sr-only') &&
    [...e.childNodes].some(n => n.nodeType === Node.TEXT_NODE && n.data.trim()));
  const colors = elements.map(e => getComputedStyle(e).color);
  const saved = root.style.cssText;
  let accent;
  try {
    root.style.setProperty('--ui-accent', '#c027ed');
    accent = elements.filter((e,i) => getComputedStyle(e).color !== colors[i]);
  } finally { root.style.cssText = saved; }
  function paint(css, under) {
    if (!/^(rgba?\(|color\(srgb )/.test(css)) throw Error('unsupported paint: ' + css);
    const [r,g,b,a = 1] = css.match(/[-+\d.]+(?:e[-+]?\d+)?/gi).map(Number);
    const scale = css.startsWith('rgb') ? 255 : 1;
    return [r,g,b].map((v,i) => a * v / scale + (1-a) * under[i]);
  }
  function luminance(rgb) {
    const [r,g,b] = rgb.map(v => v <= 0.04045 ? v/12.92 : ((v+0.055)/1.055)**2.4);
    return 0.2126*r + 0.7152*g + 0.0722*b;
  }
  return accent.map(e => {
    const layers = [];
    for (let p = e; p; p = p.parentElement) layers.unshift(getComputedStyle(p).backgroundColor);
    const bg = layers.reduce((under, css) => paint(css, under), [1,1,1]);
    const ink = getComputedStyle(e).color;
    const l1 = luminance(paint(ink, bg)), l2 = luminance(bg);
    const label = [...e.childNodes].filter(n => n.nodeType === Node.TEXT_NODE).map(n => n.data).join('').trim();
    return [label, (Math.max(l1,l2)+0.05)/(Math.min(l1,l2)+0.05), ink];
  });
})()"""


def _scenes(_media: Any, page: Any, base: str) -> dict[str, Any]:
    results = {}
    for query in SCENES:
        page.goto(f"{base}/__harness/dashboard.html?theme=light{query}")
        page.settle(400)
        results[query] = page.evaluate(MEASURE)
    return results


class TestAccentTextInChromium(unittest.TestCase):
    def test_light_accent_text_meets_aa(self):
        results = _probe("real", _scenes)
        for query, required in SCENES.items():
            rows = results[query]
            with self.subTest(scene=query or "Inspector"):
                self.assertFalse(required - {label for label, _, _ in rows}, rows)
            for label, ratio, color in rows:
                with self.subTest(scene=query or "Inspector", text=label, color=color):
                    self.assertGreaterEqual(ratio, 4.5, f"{label}: {ratio:.3f}:1 on its light background")


if __name__ == "__main__":
    unittest.main()
