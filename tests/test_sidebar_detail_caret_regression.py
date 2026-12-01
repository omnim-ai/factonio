"""Regression tests for Sidebar Calm Spine v2 inline detail popover caret.

Guards against:
1. Translucent `background: inherit` diamond bleed / unmasked `border-top` on `.fc-sb-detail::after`
   when `--ui-bg-card` is semi-transparent (Hermes Desktop dark & light themes).
2. Caret tip colliding with the stage pill/tile above `.fc-sb-detail` (clearance < 2.5px).
3. Missing `pointer-events: none` on the decorative `.fc-sb-detail::after` caret.
4. Regression of host-token-only CSS or stage/narrow caret horizontal alignment.
"""

from __future__ import annotations

import math
import re
import unittest

from tests.test_desktop_sidebar_ia_v2 import _container, _ia_css, _rule


def _px(decl: str, prop: str) -> float:
    m = re.search(rf"(?:^|[;\s]){re.escape(prop)}\s*:\s*(-?\d+(?:\.\d+)?)px", decl)
    if not m:
        raise AssertionError(f"missing pixel property {prop!r} in {decl!r}")
    return float(m.group(1))


def _margin_top_px(decl: str) -> float:
    m = re.search(r"(?:^|[;\s])margin-top\s*:\s*(-?\d+(?:\.\d+)?)px", decl)
    if m:
        return float(m.group(1))
    m = re.search(r"(?:^|[;\s])margin\s*:\s*(-?\d+(?:\.\d+)?)px", decl)
    if m:
        return float(m.group(1))
    raise AssertionError(f"missing margin-top / margin in {decl!r}")


class TestSidebarDetailCaretRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.css = _ia_css()

    def test_detail_and_caret_composite_opaque_token_surface_without_background_inherit(self):
        detail = _rule(self.css, ".fc-sb-detail")
        caret = _rule(self.css, ".fc-sb-detail::after")
        # Translucent `background: inherit` caused border-top bleed and a bisected lower diamond.
        self.assertNotRegex(caret, r"\bbackground\s*:\s*inherit\b")
        # Both `.fc-sb-detail` and `.fc-sb-detail::after` must composite `--ui-bg-card` over an
        # opaque host fallback (`--ui-bg-elevated` / `--ui-bg-sidebar`), inline or via custom prop.
        self.assertIn("linear-gradient(var(--ui-bg-card", detail)
        self.assertRegex(detail, r"--ui-bg-elevated\b")
        self.assertRegex(detail, r"--ui-bg-sidebar\b")
        uses_shared_var = re.search(r"(--fc-[\w-]+)\s*:\s*linear-gradient\(var\(--ui-bg-card", detail)
        if uses_shared_var:
            var_name = uses_shared_var.group(1)
            self.assertIn(f"var({var_name})", detail)
            self.assertIn(f"var({var_name})", caret)
        else:
            self.assertIn("linear-gradient(var(--ui-bg-card", caret)
            self.assertRegex(caret, r"--ui-bg-elevated\b")

    def test_detail_caret_has_pointer_events_none(self):
        caret = _rule(self.css, ".fc-sb-detail::after")
        self.assertRegex(caret, r"\bpointer-events\s*:\s*none\b")

    def test_detail_caret_has_breathing_room_below_preceding_stage(self):
        vf = _rule(self.css, ".fc-vf")
        inline_detail = _rule(self.css, ".fc-vf > .fc-sb-detail")
        caret = _rule(self.css, ".fc-sb-detail::after")
        gap_px = _px(vf, "gap") + _margin_top_px(inline_detail)
        width_px = _px(caret, "width")
        height_px = _px(caret, "height")
        top_px = _px(caret, "top")
        # Padding box starts 1px below `.fc-sb-detail`'s outer top border (`border: 1px solid`).
        center_y = 1.0 + top_px + height_px / 2.0
        half_diag = math.hypot(width_px, height_px) / 2.0
        protrusion_above_border_box = half_diag - center_y
        clearance_px = gap_px - protrusion_above_border_box
        self.assertGreaterEqual(
            clearance_px,
            2.5,
            f"caret tip too close to preceding stage: clearance={clearance_px:.2f}px "
            f"(gap={gap_px:.1f}px, protrusion={protrusion_above_border_box:.2f}px)",
        )

    def test_detail_caret_keeps_token_only_css_and_stage_alignment(self):
        caret = _rule(self.css, ".fc-sb-detail::after")
        self.assertIn("left: 20px", caret)
        self.assertIn("transform: rotate(45deg)", caret)
        self.assertIn("border-left: 1px solid", caret)
        self.assertIn("border-top: 1px solid", caret)
        self.assertIn("left: 22%", _rule(self.css, '.fc-sb-detail[data-stage="code"]::after'))
        self.assertIn("left: 72%", _rule(self.css, '.fc-sb-detail[data-stage="behavior"]::after'))
        narrow = _container(self.css, "@container fc-sb (max-width: 270px) {\n  .fc-sb-detail")
        self.assertIn("left: 20px", _rule(narrow, '.fc-sb-detail[data-stage="code"]::after'))
        self.assertIn("left: 20px", _rule(narrow, '.fc-sb-detail[data-stage="behavior"]::after'))
        self.assertNotRegex(self.css, r"#[0-9a-fA-F]{3,8}\b")
        self.assertNotRegex(self.css, r"\b(rgb|rgba|hsl|hsla)\(")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
