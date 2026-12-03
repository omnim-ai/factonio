"""In-process tests for tools/check_repo_integrity.py manifest, skill-frontmatter and entrypoint checks."""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PLUGIN_ROOT = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(PLUGIN_ROOT / "tools"))
try:
    import check_repo_integrity as integrity
finally:
    sys.path.pop(0)

VALID_MANIFEST = (
    "name: factonio\nlabel: Factonio\nversion: 1.0.0\nmanifest_version: 1\n"
    "description: d\nlicense: MIT\nprovides_tools:\n  - factonio_start\n"
)


class _TmpRepo(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        patcher = mock.patch.object(integrity, "REPO_ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, rel: str, text: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path


class TestCheckPluginManifest(_TmpRepo):
    def run_check(self) -> list[str]:
        errors: list[str] = []
        integrity.check_plugin_manifest(errors)
        return errors

    def test_valid_manifest_passes(self) -> None:
        self.write("plugin.yaml", VALID_MANIFEST)
        self.assertEqual(self.run_check(), [])

    def test_missing_manifest_is_reported(self) -> None:
        self.assertEqual(self.run_check(), ["Missing plugin.yaml"])

    def test_non_mapping_manifest_is_rejected(self) -> None:
        for text in ("- a\n- b\n", "just a string\n", ""):
            with self.subTest(text=text):
                self.write("plugin.yaml", text)
                self.assertEqual(self.run_check(), ["plugin.yaml did not parse as a YAML mapping"])

    def test_missing_and_empty_required_fields_are_each_reported(self) -> None:
        self.write("plugin.yaml", "name: factonio\nlabel: ''\nprovides_tools: []\n")
        errors = self.run_check()
        for key in ("label", "version", "manifest_version", "description", "license", "provides_tools"):
            self.assertIn(f"plugin.yaml missing required field: {key}", errors)
        self.assertNotIn("plugin.yaml missing required field: name", errors)
        self.assertEqual(len(errors), 6)

    def test_wrong_name_is_rejected(self) -> None:
        self.write("plugin.yaml", VALID_MANIFEST.replace("name: factonio", "name: other"))
        self.assertEqual(self.run_check(), ["plugin.yaml name must be 'factonio', got 'other'"])

    def test_missing_name_reports_field_and_mismatch(self) -> None:
        self.write("plugin.yaml", VALID_MANIFEST.replace("name: factonio\n", ""))
        self.assertEqual(self.run_check(), [
            "plugin.yaml missing required field: name",
            "plugin.yaml name must be 'factonio', got None",
        ])


class TestCheckHookParity(_TmpRepo):
    def run_check(self, hooks_yaml: str, init_src: str) -> list[str]:
        self.write("plugin.yaml", VALID_MANIFEST + hooks_yaml)
        self.write("__init__.py", init_src)
        errors: list[str] = []
        integrity.check_hook_parity(errors)
        return errors

    def test_exact_parity_passes(self) -> None:
        src = 'def register(ctx):\n    ctx.register_hook("a", f)\n    ctx.register_hook("b", g)\n'
        self.assertEqual(self.run_check("provides_hooks:\n  - b\n  - a\n", src), [])

    def test_mismatched_hooks_are_rejected(self) -> None:
        errors = self.run_check("provides_hooks:\n  - a\n  - c\n", 'ctx.register_hook("a", f)\nctx.register_hook("b", g)\n')
        self.assertEqual(errors, ["plugin.yaml provides_hooks ['a', 'c'] != hooks registered in __init__.py ['a', 'b']"])

    def test_duplicates_dynamic_names_and_bad_shapes_are_rejected(self) -> None:
        errors = self.run_check("provides_hooks:\n  - a\n  - a\n", 'ctx.register_hook("a", f)\nctx.register_hook(n, g)\n')
        self.assertIn("plugin.yaml provides_hooks has duplicates: ['a', 'a']", errors)
        self.assertIn("__init__.py registers a hook with a non-literal name; use a string literal", errors)
        for bad in ("", "provides_hooks: a\n", "provides_hooks:\n  - 1\n"):
            with self.subTest(bad=bad):
                self.assertEqual(self.run_check(bad, ""), ["plugin.yaml provides_hooks must be a list of hook names"])

    def test_missing_manifest_is_left_to_manifest_check(self) -> None:
        errors: list[str] = []
        integrity.check_hook_parity(errors)
        self.assertEqual(errors, [])


class TestCheckDashboardManifest(_TmpRepo):
    def run_check(self, version: str) -> list[str]:
        self.write("plugin.yaml", VALID_MANIFEST)
        self.write("dashboard/manifest.json", '{"name": "factonio", "version": "%s"}' % version)
        self.write("dashboard/plugin_api.py", "")
        errors: list[str] = []
        integrity.check_dashboard_manifest(errors)
        return errors

    def test_version_must_match_plugin_yaml(self) -> None:
        self.assertEqual(self.run_check("1.0.0"), [])
        self.assertEqual(self.run_check("0.9.9"),
                         ["dashboard/manifest.json version '0.9.9' != plugin.yaml version '1.0.0'"])

    def test_live_release_versions_agree(self) -> None:
        import json

        dashboard = json.loads((PLUGIN_ROOT / "dashboard" / "manifest.json").read_text(encoding="utf-8"))
        plugin = integrity.safe_load((PLUGIN_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
        self.assertEqual((plugin["version"], dashboard["version"]), ("0.4.1", "0.4.1"))


class TestCheckSkillFile(_TmpRepo):
    def run_check(self, text: str | None, expected: str = "build") -> list[str]:
        path = self.root / "skills" / "build" / "SKILL.md"
        if text is not None:
            self.write("skills/build/SKILL.md", text)
        errors: list[str] = []
        integrity._check_skill_file(path, expected, errors)
        return errors

    def test_valid_frontmatter_passes(self) -> None:
        self.assertEqual(self.run_check("---\nname: build\ndescription: Use when building.\n---\n# Body\n"), [])

    def test_missing_file_is_reported(self) -> None:
        self.assertEqual(self.run_check(None), ["Missing skill file: skills/build/SKILL.md"])

    def test_missing_and_unterminated_frontmatter_are_rejected(self) -> None:
        self.assertEqual(self.run_check("# no frontmatter\n"), ["skills/build/SKILL.md missing YAML frontmatter"])
        self.assertEqual(self.run_check("---\nname: build\n"), ["skills/build/SKILL.md has unterminated YAML frontmatter"])

    def test_non_mapping_frontmatter_is_rejected(self) -> None:
        self.assertEqual(self.run_check("---\n- name\n---\n"), ["skills/build/SKILL.md frontmatter is not a mapping"])

    def test_empty_frontmatter_reports_name_and_description(self) -> None:
        self.assertEqual(self.run_check("---\n---\n"), [
            "skills/build/SKILL.md frontmatter name=None != 'build'",
            "skills/build/SKILL.md frontmatter missing description",
        ])

    def test_name_mismatch_and_blank_description_are_rejected(self) -> None:
        self.assertEqual(self.run_check("---\nname: define\ndescription: '   '\n---\n"), [
            "skills/build/SKILL.md frontmatter name='define' != 'build'",
            "skills/build/SKILL.md frontmatter missing description",
        ])


class TestCheckMarkdownLinks(_TmpRepo):
    def test_threat_model_links_are_checked(self) -> None:
        self.write("SECURITY.md", "[model](THREAT_MODEL.md)\n")
        self.write("THREAT_MODEL.md", "[ok](SECURITY.md) [gone](missing/file.py)\n")
        errors: list[str] = []
        integrity.check_markdown_links(errors)
        self.assertEqual(errors, ["Broken local link in THREAT_MODEL.md: 'missing/file.py'"])


class TestMain(unittest.TestCase):
    def run_main(self, root: Path) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(integrity, "REPO_ROOT", root), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = integrity.main()
        return code, out.getvalue(), err.getvalue()

    def test_real_repository_passes_with_exit_zero(self) -> None:
        code, out, err = self.run_main(PLUGIN_ROOT)
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(out.startswith("OK: plugin manifest, hook parity,"))

    def test_broken_repository_reports_every_error_with_exit_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = self.run_main(Path(tmp).resolve())
        self.assertEqual((code, out), (1, ""))
        self.assertIn("ERROR: Missing plugin.yaml\n", err)
        self.assertIn("ERROR: Missing dashboard/manifest.json\n", err)
        self.assertIn("ERROR: Missing skill file: skills/build/SKILL.md\n", err)
        self.assertIn("ERROR: Missing template: templates/python_architecture_invariants.py\n", err)


if __name__ == "__main__":
    unittest.main()
