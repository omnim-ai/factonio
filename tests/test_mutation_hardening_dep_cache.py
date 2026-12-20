"""Mutation-hardening tests for the `dep_cache` pure core: `validators.validate_dep_cache` and friends,
`registries` Stack Pack default trees and toolkit entries and `harness.dep_policy` (plan, key, entry verdict, eviction, receipt).
Also the `harness.schema` hook ``flake_runs`` validation.

Each case pins one boundary or operator a mutant would flip; behavior-level coverage lives in `test_dep_cache.py`.
"""

from __future__ import annotations

import dataclasses
import sys
import unittest
from typing import Any
from collections import deque
from unittest import mock

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation import registries, validators as v
from factonio.foundation.ports import StackDepTree, StackToolkitEntry
from factonio.foundation.registries import (
    STACK_PACK_REGISTRY, pack_dep_trees, token_stack_ids, validate_stack_pack,
)
from factonio.harness import dep_policy as dp
from factonio.harness import schema as hs
from factonio.harness.schema import dep_cache_tree_errors, normalize_setup_receipt, validate_manifest

GIB = 1024 ** 3


def tree(installer: tuple[str, ...] | list[str] = ("npm", "ci"), d: str = "node_modules", **extra: object) -> dict:
    return {"installer": list(installer), "dir": d, "lockfiles": ["package-lock.json"], **extra}


class TestValidateDepCache(unittest.TestCase):
    def test_argv_bounds_and_tokens(self) -> None:
        self.assertEqual(v.validate_dep_argv(["a"] * 8, "f"), ["a"] * 8)
        self.assertEqual(v.validate_dep_argv(["php", "-r", "echo PHP_VERSION;"], "f"), ["php", "-r", "echo PHP_VERSION;"])
        for bad in ([], ["a"] * 9, "npm ci", [""], [" "], ["a\x00"], [1], ["\ud800"], ["cat", "holdout/s.txt"],
                    ["node", "--version\n"], ["a\tb"], ["a\x1b[0m"], ["a\x7f"], ["a\u2028"]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                v.validate_dep_argv(bad, "f")

    def test_dir_denylist_matches_whole_segments(self) -> None:
        for name in v.NON_RELOCATABLE_DEP_DIRS:
            for d in (name, f"app/{name}", f"{name}/x"):
                with self.subTest(d=d), self.assertRaises(ValueError):
                    v.validate_dep_dir(d)
        for ok in ("vendor", "bundle", "node_modules", "app/vendor", "deps2", "my_build", "vendor/bundler"):
            self.assertEqual(v.validate_dep_dir(ok), ok)
        # case-folded: a case-insensitive volume (APFS) reads `.GIT` as `.git` and `.VENV` as `.venv`
        for bad in ("", ".git", "a/.factonio", "../x", "/abs", "a//b", "a/", 7, ".GIT", "a/.Factonio", ".VENV",
                    "App/Vendor/Bundle"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                v.validate_dep_dir(bad)

    def test_tree_shape(self) -> None:
        self.assertEqual(v.validate_dep_tree(tree()), {**tree(), "probes": []})
        self.assertEqual(v.validate_dep_tree(tree(probes=[["node", "-v"]] * 3))["probes"], [["node", "-v"]] * 3)
        bad = [{"dir": "node_modules", "lockfiles": ["a"]}, {**tree(), "extra": 1}, tree(lockfiles=[]),
               tree(lockfiles=["a"] * 2), tree(lockfiles=[f"l{i}" for i in range(9)]), tree(probes=[["a"]] * 4),
               tree(probes="node -v"), tree(lockfiles=[".git/x"]), ["installer"]]
        for item in bad:
            with self.subTest(item=item), self.assertRaises(ValueError):
                v.validate_dep_tree(item)
        self.assertEqual(len(v.validate_dep_tree(tree(lockfiles=[f"l{i}" for i in range(8)]))["lockfiles"]), 8)

    def test_cache_bounds_defaults_and_trees(self) -> None:
        self.assertIsNone(v.validate_dep_cache(None))
        self.assertEqual(v.validate_dep_cache({}), {"max_entries": 6, "max_bytes": 20 * GIB})
        self.assertEqual(v.validate_dep_cache({"trees": []}), {"max_entries": 6, "max_bytes": 20 * GIB, "trees": []})
        for key, low, high in (("max_entries", 1, 64), ("max_bytes", GIB, 1024 * GIB)):
            for ok in (low, high):
                self.assertEqual(v.validate_dep_cache({key: ok})[key], ok)
            for bad in (low - 1, high + 1, True, float(low), "6", None):
                with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                    v.validate_dep_cache({key: bad})
        for bad in ([], "x", {"trees": None}, {"other": 1}, {"trees": [tree(d=f"d{i}") for i in range(9)]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                v.validate_dep_cache(bad)
        self.assertEqual(len(v.validate_dep_cache({"trees": [tree(d=f"d{i}") for i in range(8)]})["trees"]), 8)

    def test_overlapping_dirs_are_refused_but_name_prefixes_are_not(self) -> None:
        for a, b in (("x", "x"), ("x", "x/y"), ("x/y", "x")):
            with self.subTest(a=a, b=b), self.assertRaises(ValueError):
                v.validate_dep_cache({"trees": [tree(d=a), tree(["yarn"], d=b)]})
        self.assertEqual(len(v.validate_dep_cache({"trees": [tree(d="x"), tree(["yarn"], d="xy")]})["trees"]), 2)
        for a, b, want in (("x", "x", True), ("x", "x/y", True), ("x/y", "x", True), ("x", "xy", False),
                           ("xy", "x", False), ("a/x", "x", False)):
            self.assertIs(dp.dirs_overlap(a, b), want, (a, b))
        self.assertEqual(dp.MAX_DEP_TREES, v.MAX_DEP_TREES)


class TestStackPackDepTrees(unittest.TestCase):
    def test_pack_trees_validate(self) -> None:
        js = STACK_PACK_REGISTRY.get("js_ts")
        npm = StackDepTree(("npm", "ci"), "node_modules", ("package-lock.json",))
        bad = [[npm, npm], [StackDepTree(("npm", "ci"), "dist2", ("a",))], [tree()],
               [StackDepTree(["npm"], "node_modules", ("a",))], [StackDepTree(("npm",), "node_modules", ["a"])],
               [StackDepTree(("npm",), "node_modules", ())],
               [StackDepTree(("npm",), "node_modules", ("a",), ["node"])],
               [StackDepTree(("npm",), "node_modules", ("a",), (" ",))]]
        for trees in bad:
            with self.subTest(trees=trees), self.assertRaises(ValueError):
                validate_stack_pack(dataclasses.replace(js, dep_cache=tuple(trees)))
        with self.assertRaises(ValueError):
            validate_stack_pack(dataclasses.replace(js, dep_cache=[npm]))
        self.assertIs(validate_stack_pack(js), js)

    def test_defaults_per_pack_and_merge(self) -> None:
        self.assertEqual([t.installer for t in STACK_PACK_REGISTRY.get("js_ts").dep_cache],
                         [("npm", "ci"), ("yarn", "install", "--frozen-lockfile"), ("yarn", "install", "--immutable"),
                          ("bun", "install", "--frozen-lockfile")])
        self.assertEqual(STACK_PACK_REGISTRY.get("php").dep_cache,
                         (StackDepTree(("composer", "install"), "vendor", ("composer.lock", "composer.json"),
                                       ("php", "-r", "echo PHP_VERSION;")),))
        self.assertEqual(STACK_PACK_REGISTRY.get("go").dep_cache,
                         (StackDepTree(("go", "mod", "vendor"), "vendor", ("go.sum", "go.mod"),
                                       ("go", "env", "GOVERSION")),))
        self.assertEqual(STACK_PACK_REGISTRY.get("go").regenerable_dirs, ("vendor",))
        others = {pid for pid, p in STACK_PACK_REGISTRY.items() if p.dep_cache}
        self.assertEqual(others, {"go", "js_ts", "php"})
        # no pack caches a virtualenv or a `uv` / `pnpm` tree (both embed absolute checkout or store paths)
        every = [t for _, p in STACK_PACK_REGISTRY.items() for t in p.dep_cache]
        self.assertEqual([t for t in every if t.installer[0] in ("uv", "pnpm", "pip", "poetry", "pdm")], [])
        for t in every:
            self.assertEqual(v.validate_dep_dir(t.dir), t.dir)
        merged = pack_dep_trees(["php", "js_ts", "php"])
        self.assertEqual([t["installer"][0] for t in merged], ["composer", "npm", "yarn", "yarn", "bun"])
        self.assertEqual(merged[0], {"installer": ["composer", "install"], "dir": "vendor",
                                     "lockfiles": ["composer.lock", "composer.json"], "probes": [["php", "-r", "echo PHP_VERSION;"]]})
        self.assertEqual(pack_dep_trees(["generic"]), [])
        self.assertEqual([(t["installer"], t["dir"]) for t in pack_dep_trees(["go", "php"])],
                         [(["go", "mod", "vendor"], "vendor"), (["composer", "install"], "vendor")])
        self.assertEqual([t["probes"] for t in pack_dep_trees(["js_ts"])][-1], [["bun", "--version"]])
        self.assertEqual(token_stack_ids(["node", "php"]), ["js_ts", "php"])
        self.assertEqual(token_stack_ids([]), ["generic"])
        self.assertEqual(token_stack_ids(["generic"]), ["generic"])


class TestStackPackToolkit(unittest.TestCase):
    def test_validate_stack_pack_toolkit_fails_closed(self):
        pack = STACK_PACK_REGISTRY.get("jvm")
        ok = (StackToolkitEntry("ruff", "static_check", "lint-x"), StackToolkitEntry("ruff", "code_health", None), StackToolkitEntry("a.b_c-9", "formal_spec", None),
              StackToolkitEntry("x" * 64, "custom", None), StackToolkitEntry("mypy", "static_check", None))
        item = dataclasses.replace(pack, toolkit=ok)
        self.assertIs(validate_stack_pack(item), item)
        for kind in ("o11y_check", "flag_audit"):  # both Phase 2 kinds are delivered, no longer reserved
            delivered = dataclasses.replace(pack, toolkit=(StackToolkitEntry("ruff", kind, None),))
            self.assertIs(validate_stack_pack(delivered), delivered)
        what = "^stack pack 'jvm' toolkit "
        with mock.patch.object(registries, "RESERVED_HOOK_KINDS", frozenset({"flag_audit"})):  # a future reserved kind
            with self.assertRaisesRegex(ValueError, what + "kind must be a non-reserved hook kind$"):
                validate_stack_pack(dataclasses.replace(pack, toolkit=(StackToolkitEntry("ruff", "flag_audit", None),)))
        tools: tuple[Any, ...] = (1, None, "", "Ruff", "-x", "x" * 65, "é")
        kinds: tuple[Any, ...] = (1, None, "lint", "invariant")
        hooks: tuple[Any, ...] = (1, False, "", "Lint", "a_b")
        cases: list[tuple[Any, str]] = [
            (list(ok), "must be a tuple of StackToolkitEntry records$"),
            ((ok[0], ("ruff", "custom", None)), "must be a tuple of StackToolkitEntry records$"),
            *(((StackToolkitEntry(t, "custom", None),), r"tool must match \[a-z0-9\]") for t in tools),
            *(((StackToolkitEntry("ruff", k, None),), "kind must be a non-reserved hook kind$")
              for k in kinds),
            *(((StackToolkitEntry("ruff", "custom", h),), r"hook must be null or match \[a-z\]") for h in hooks),
            ((StackToolkitEntry("ruff", "custom", "x"), StackToolkitEntry("mypy", "static_check", "x")), "repeats a hook name$"),
            ((StackToolkitEntry("ruff", "custom", None), StackToolkitEntry("ruff", "custom", "x")), r"repeats a \(tool, kind\) pair$"),
        ]
        for toolkit, message in cases:
            with self.subTest(toolkit=toolkit), self.assertRaisesRegex(ValueError, what + message):
                validate_stack_pack(dataclasses.replace(pack, toolkit=toolkit))


class TestPlanAndKey(unittest.TestCase):
    STEPS = [{"cwd": ".", "argv": ["npm", "ci", "--ignore-scripts"]}, {"cwd": "web", "argv": ["yarn", "install"]}]

    def test_prunes_and_unpruned_trees(self) -> None:
        self.assertTrue(dp.prunes("node_modules", ["node_modules"]))
        self.assertTrue(dp.prunes("web/node_modules", ["node_modules"]))
        self.assertTrue(dp.prunes("var/cache", ["var/cache"]))
        self.assertTrue(dp.prunes("var/cache/x", ["var/cache"]))
        self.assertFalse(dp.prunes("web/var/cache", ["var/cache"]))
        self.assertFalse(dp.prunes("var/cachex", ["var/cache"]))
        self.assertFalse(dp.prunes("node_modulesx", ["node_modules"]))
        self.assertFalse(dp.prunes("x", []))
        self.assertEqual((dp.tree_rel(".", "a"), dp.tree_rel("web", "a")), ("a", "web/a"))
        cfg = {"trees": [tree(["yarn", "install"]), tree(["pnpm"], d="vendor")]}
        self.assertEqual(dp.unpruned_trees(cfg, self.STEPS, ["node_modules"]), ["vendor"])
        self.assertEqual(dp.unpruned_trees(cfg, self.STEPS, ["web/node_modules", "vendor"]), [])
        self.assertEqual(dp.unpruned_trees(None, self.STEPS, []), [])
        self.assertEqual(dp.unpruned_trees({}, self.STEPS, []), [])

    def test_effective_trees(self) -> None:
        plan = dp.Plan(0, ".", "node_modules", "node_modules", ("package-lock.json",), ())
        self.assertEqual(dp.effective_trees(None, [tree()], self.STEPS, ["node_modules"]), [])
        self.assertEqual(dp.effective_trees({}, [tree(), tree(["bun"])], self.STEPS, ["node_modules"]), [plan])
        self.assertEqual(dp.effective_trees({"trees": []}, [tree()], self.STEPS, ["node_modules"]), [])
        self.assertEqual(dp.effective_trees({}, [tree()], self.STEPS, []), [])
        declared = {"trees": [tree(["yarn", "install"], probes=[["node", "-v"]])]}
        self.assertEqual(dp.effective_trees(declared, [], self.STEPS, ["node_modules"]),
                         [dp.Plan(1, "web", "node_modules", "web/node_modules", ("package-lock.json",),
                                  (("node", "-v"),))])
        ambiguous = [({"trees": [tree(["bun"])]}, []), ({}, [tree(["npm"]), tree(["npm", "ci"], d="x/node_modules")]),
                     ({"trees": [tree(["npm"])]}, []), ({"trees": [tree(["npm"]), tree(["yarn"], d="nm")]}, [])]
        steps = [*self.STEPS, {"cwd": ".", "argv": ["npm", "test"]}]
        self.assertEqual(dp.effective_trees({"trees": [tree(["npm"])]}, [], steps, ["node_modules"]),
                         dp.Bypass("ambiguous_step"))
        for cfg, packs in ambiguous[:2]:
            with self.subTest(cfg=cfg, packs=packs):
                self.assertEqual(dp.effective_trees(cfg, packs, self.STEPS, ["node_modules"]),
                                 dp.Bypass("ambiguous_step"))
        nested = {"trees": [tree(["npm"]), tree(["yarn"], d="node_modules/x")]}
        self.assertEqual(dp.effective_trees(nested, [], [{"cwd": ".", "argv": ["npm"]}, {"cwd": ".", "argv": ["yarn"]}],
                                            ["node_modules"]), dp.Bypass("ambiguous_step"))
        sibling = {"trees": [tree(["npm"]), tree(["yarn"], d="node_modules2")]}
        out = dp.effective_trees(sibling, [], [{"cwd": ".", "argv": ["yarn"]}, {"cwd": ".", "argv": ["npm"]}],
                                 ["node_modules", "node_modules2"])
        self.assertEqual([p.step for p in out], [0, 1])

    def test_go_and_php_vendor_defaults_plan_alone_but_overlap_together(self) -> None:
        packs = pack_dep_trees(["go", "php"])
        go, composer = {"cwd": ".", "argv": ["go", "mod", "vendor"]}, {"cwd": ".", "argv": ["composer", "install"]}
        self.assertEqual(dp.effective_trees({}, packs, [go], ["vendor"]),
                         [dp.Plan(0, ".", "vendor", "vendor", ("go.sum", "go.mod"), (("go", "env", "GOVERSION"),))])
        self.assertEqual(dp.effective_trees({}, packs, [go, composer], ["vendor"]), dp.Bypass("ambiguous_step"))
        self.assertEqual(dp.effective_trees({}, packs, [composer, go], ["vendor"]), dp.Bypass("ambiguous_step"))
        self.assertEqual(dp.effective_trees({}, packs, [go], []), [])  # never cached unless `vendor` is pruned

    def test_snapshot_key_and_env_digest(self) -> None:
        base = {k: k for k in dp.KEY_FIELDS}
        key = dp.snapshot_key(base)
        self.assertEqual(len(key), 64)
        self.assertEqual(dp.snapshot_key({**base, "extra": 1}), key)
        for field in dp.KEY_FIELDS:
            self.assertNotEqual(dp.snapshot_key({**base, field: "other"}), key, field)
            with self.assertRaises(KeyError):
                dp.snapshot_key({k: x for k, x in base.items() if k != field})
        env = {"PATH": "/bin", "NPM_CONFIG_CACHE": "/c/slot-0"}
        npm = {"NPM_CONFIG_CACHE": "{cache_dir}/npm"}
        self.assertEqual(dp.env_digest(env, npm), dp.env_digest({**env, "NPM_CONFIG_CACHE": "/c/slot-3"}, npm))
        self.assertNotEqual(dp.env_digest(env, npm), dp.env_digest(env, {"NPM_CONFIG_CACHE": "{cache_dir}/other"}))
        self.assertNotEqual(dp.env_digest(env, npm), dp.env_digest(env, {}))
        self.assertNotEqual(dp.env_digest(env, {}), dp.env_digest({**env, "PATH": "/usr/bin"}, {}))
        self.assertEqual(dp.digest(None), dp.digest(None))

    def test_plan_and_bypass_are_immutable(self) -> None:
        for value, field in ((dp.Bypass("x"), "reason"), (dp.Plan(0, ".", "a", "a", (), ()), "step")):
            with self.assertRaises(dataclasses.FrozenInstanceError):
                setattr(value, field, "y")


class TestEntryVerdict(unittest.TestCase):
    def test_kinds(self) -> None:
        self.assertIsNone(dp.entry_verdict("dir", "a", None, "node_modules"))
        self.assertIsNone(dp.entry_verdict("file", "a/b", None, "node_modules"))
        for kind in ("special", "fifo", ""):
            self.assertEqual(dp.entry_verdict(kind, "a", None, "node_modules"), "special_file")
        for rel in ("", "/a", "../a", "..", ".", "a/../b", "a//b", "a\x00", "./a", 3):
            self.assertEqual(dp.entry_verdict("file", rel, None, "node_modules"), "special_file", rel)
        self.assertEqual(dp.entry_verdict("file", "a", None, "../x"), "special_file")
        self.assertEqual(dp.entry_verdict("symlink", "a", "b", "."), "special_file")

    def test_symlink_targets(self) -> None:
        ok = (("../pkg/index.js", ".bin/tool"), ("pkg", "a"), ("../..", "a/b"), ("..", "a"), ("../../web", "a/b"),
              (".", "a"), ("./pkg", "a"), ("../../x", "a/b"))
        for target, rel in ok:
            self.assertIsNone(dp.entry_verdict("symlink", rel, target, "node_modules"), (target, rel))
        bad = (("/etc", "a"), ("", "a"), (None, "a"), ("a\x00", "a"), ("../../../x", "a/b"), ("../..", "a"),
               ("../../.git/config", "a/b"), ("../../.factonio", "a/b"), ("pkg/../../x", "a"), ("x/../y", "a"),
               ("../.git", "a"), (3, "a"), ("../../.GIT/config", "a/b"), ("../../.Factonio/harness.json", "a/b"),
               ("../.Git", "a"))
        for target, rel in bad:
            self.assertEqual(dp.entry_verdict("symlink", rel, target, "node_modules"), "unsafe_symlink",
                             (target, rel))
        self.assertIsNone(dp.entry_verdict("symlink", "a", "../../x", "web/node_modules"))
        self.assertEqual(dp.entry_verdict("symlink", "a", "../../../x", "web/node_modules"), "unsafe_symlink")
        self.assertEqual(dp.entry_verdict("symlink", "a", "../.git2/../.git", "node_modules"), "unsafe_symlink")
        self.assertIsNone(dp.entry_verdict("symlink", "a", "../.gitignore", "node_modules"))


class TestSymlinkChainVerdict(unittest.TestCase):
    def test_chains_through_other_links(self) -> None:
        ok = ({}, {"@scope/pkg": "../../packages/pkg", ".bin/cli": "../@scope/pkg/bin.js"},
              {"a/b": "../..", "a/c": "b/sub"}, {"up": "..", "x": "up/.gitignore"}, {"a": "./b/", "b": "c"},
              {"a": ".", "x": "a/a/a/pkg"}, {f"l{i}": f"l{i + 1}" for i in range(40)},
              {"UP/x": "../pkg", "up": "safe", "y": "UP/x/z"})
        for links in ok:
            self.assertIsNone(dp.symlink_chain_verdict(links, "node_modules"), links)
        bad = ({"up": "..", "x": "up/.git"}, {"up": "..", "x": "up/.factonio/harness.json"},
               {"UP": "..", "x": "up/.GIT"}, {"up": "..", "x": "UP/.Factonio"}, {"a/b": "../..", "a/c": "b/.factonio/h"},
               {"a/b": "../..", "c": "a/b", "x": "c/node_modules/c/.git"}, {"a": "a"}, {"a": "b", "b": "a"},
               {"a": "x", "A": "y"}, {"up": "..", "esc": "up/.."}, {"a": "/etc"}, {"ok": "pkg", "a": "../.git"},
               {f"l{i}": f"l{i + 1}" for i in range(41)}, {"up": "safe", "UP/x": "../..", "danger": "UP/x/.git"})
        for links in bad:
            self.assertEqual(dp.symlink_chain_verdict(links, "node_modules"), "unsafe_symlink", links)
        self.assertEqual(dp.symlink_chain_verdict({"a/../b": "x"}, "node_modules"), "special_file")
        self.assertEqual(dp.symlink_chain_verdict({}, "../x"), "special_file")
        self.assertIsNone(dp.symlink_chain_verdict({"up": "../..", "x": "up/web/node_modules/y"}, "web/node_modules"))
        self.assertEqual(dp.symlink_chain_verdict({"up": "../..", "x": "up/.git"}, "web/node_modules"),
                         "unsafe_symlink")
        self.assertEqual(dp.MAX_SYMLINK_HOPS, 40)
        # every validated link keeps its own `..` run inside the checkout; the resolver still refuses to climb out
        self.assertTrue(dp._chain_unsafe([], deque([".."]), {}, False))
        self.assertFalse(dp._chain_unsafe(["a"], deque([".."]), {}, True))

    def test_a_dot_root_or_link_fails_closed(self) -> None:
        for links in ({"a": "a"}, {"a": "b", "b": "a"}, {"up": ".", "x": "up/.git"}, {"a": "pkg"}):
            self.assertEqual(dp.symlink_chain_verdict(links, "."), "special_file", links)
        self.assertEqual(dp.symlink_chain_verdict({".": "pkg"}, "node_modules"), "special_file")


class TestEvictionAndReceipt(unittest.TestCase):
    def entries(self, *rows: tuple[str, float, int]) -> list[dict]:
        return [{"key": k, "last_used": t, "bytes": b} for k, t, b in rows]

    def test_eviction_plan(self) -> None:
        rows = self.entries(("a", 1, 10), ("b", 2, 10), ("c", 3, 10))
        self.assertEqual(dp.eviction_plan(rows, set(), 3, 30, 9), [])
        self.assertEqual(dp.eviction_plan(rows, set(), 2, 30, 9), ["a"])
        self.assertEqual(dp.eviction_plan(rows, set(), 3, 29, 9), ["a"])
        self.assertEqual(dp.eviction_plan(rows, set(), 1, 30, 9), ["a", "b"])
        self.assertEqual(dp.eviction_plan(rows, {"a"}, 2, 30, 9), ["b"])
        self.assertEqual(dp.eviction_plan(rows, {"a", "b", "c"}, 1, 1, 9), [])
        self.assertEqual(dp.eviction_plan(rows, set(), 3, 10, 9), ["a", "b"])
        future = self.entries(("a", 50, 10), ("b", 2, 10))
        self.assertEqual(dp.eviction_plan(future, set(), 1, 99, 9), ["b"])
        self.assertEqual(dp.eviction_plan(future, set(), 1, 99, 1), ["a"])  # both clamp to now: ties by key
        self.assertEqual(dp.eviction_plan(self.entries(("b", 1, 10), ("a", 1, 10)), set(), 1, 99, 9), ["a"])

    def test_normalize_receipt(self) -> None:
        self.assertEqual(dp.normalize_dep_cache_receipt(None), dp.DISABLED_RECEIPT)
        self.assertEqual(dp.normalize_dep_cache_receipt({"status": "nope"}), dp.DISABLED_RECEIPT)
        self.assertEqual(dp.normalize_dep_cache_receipt([("status", "hit")]), dp.DISABLED_RECEIPT)
        full = {"status": "fallback", "reason": "cow_failed", "trees": 8, "hydrated": 3, "sealed": 9}
        self.assertEqual(dp.normalize_dep_cache_receipt(full),
                         {"status": "fallback", "reason": "cow_failed", "trees": 8, "hydrated": 3, "sealed": 0})
        self.assertEqual(dp.normalize_dep_cache_receipt({**full, "sealed": 5})["sealed"], 5)
        self.assertEqual(dp.normalize_dep_cache_receipt({**full, "sealed": 6})["sealed"], 5)
        self.assertEqual(dp.normalize_dep_cache_receipt({**full, "trees": 9})["trees"], 0)
        self.assertEqual(dp.normalize_dep_cache_receipt({**full, "trees": True})["trees"], 0)
        self.assertEqual(dp.normalize_dep_cache_receipt({**full, "trees": -1})["trees"], 0)
        self.assertEqual(dp.normalize_dep_cache_receipt({**full, "hydrated": 9})["hydrated"], 0)
        self.assertEqual(dp.normalize_dep_cache_receipt({**full, "trees": 2, "hydrated": 3})["hydrated"], 2)
        for status in ("hit", "miss_sealed", "disabled"):
            self.assertIsNone(dp.normalize_dep_cache_receipt({**full, "status": status})["reason"])
        for status in ("miss_not_cacheable", "bypassed", "fallback"):
            self.assertEqual(dp.normalize_dep_cache_receipt({**full, "status": status})["reason"], "cow_failed")
        self.assertIsNone(dp.normalize_dep_cache_receipt({**full, "reason": "/home/x"})["reason"])
        once = dp.normalize_dep_cache_receipt(full)
        self.assertEqual(dp.normalize_dep_cache_receipt(once), once)

    def test_summaries(self) -> None:
        self.assertEqual(dp.summarize_outcomes([], 0)["status"], "disabled")
        self.assertEqual(dp.summarize_outcomes([], 2), {**dp.DISABLED_RECEIPT, "status": "bypassed", "trees": 2})
        order = [("hit", None), ("miss_sealed", None), ("miss_not_cacheable", "baked_path"),
                 ("bypassed", "lock_busy"), ("fallback", "entry_corrupt")]
        for upto in range(1, len(order) + 1):
            rec = dp.summarize_outcomes(order[:upto], 8)
            self.assertEqual((rec["status"], rec["reason"]), order[upto - 1])
            self.assertEqual((rec["hydrated"], rec["sealed"]), (1, int(upto > 1)))
        self.assertEqual(dp.summarize_outcomes([("bypassed", None), ("bypassed", "probe_failed")], 2)["reason"],
                         "probe_failed")
        self.assertEqual(dp.bypass_receipt("store_unusable", 3),
                         {"status": "bypassed", "reason": "store_unusable", "trees": 3, "hydrated": 0, "sealed": 0})

    def test_setup_receipt_carries_the_field(self) -> None:
        hit = {"status": "hit", "trees": 1, "hydrated": 1}
        ran = normalize_setup_receipt({"ran": True, "ok": True, "status": "pass", "exit_code": 0, "timed_out": False,
                                       "dep_cache": hit})
        self.assertEqual(ran["dep_cache"], {"status": "hit", "reason": None, "trees": 1, "hydrated": 1, "sealed": 0})
        self.assertEqual(normalize_setup_receipt({"ran": False, "dep_cache": hit})["dep_cache"], dp.DISABLED_RECEIPT)


class TestManifestTreeErrors(unittest.TestCase):
    def manifest(self, **fields: object) -> dict:
        return {"schema_version": 3, "stack": ["node"], "setup_steps": [{"cwd": "web", "argv": ["npm", "ci"]}],
                **fields}

    def test_trees_must_be_pruned_below_their_step(self) -> None:
        self.assertEqual(dep_cache_tree_errors(self.manifest(dep_cache={"trees": [tree()]})), [])
        self.assertEqual(dep_cache_tree_errors(self.manifest(dep_cache={"trees": [tree(d="libs")]})),
                         ["harness.json dep_cache tree 'web/libs' is not pruned by the effective regenerable_dirs"])
        self.assertEqual(dep_cache_tree_errors(self.manifest(dep_cache={"trees": [tree(d="libs")]},
                                                             regenerable_dirs=["web/libs"])), [])
        self.assertEqual(dep_cache_tree_errors(self.manifest(dep_cache={"trees": [tree(d="libs")]}, stack=[],
                                                             regenerable_dirs=["libs"])), [])
        self.assertEqual(dep_cache_tree_errors(self.manifest(dep_cache={})), [])
        self.assertEqual(dep_cache_tree_errors(self.manifest(dep_cache=None)), [])
        self.assertEqual(dep_cache_tree_errors(self.manifest(dep_cache={"trees": [tree(d="libs")]}, stack=["python"])),
                         ["harness.json dep_cache tree 'web/libs' is not pruned by the effective regenerable_dirs"])
        self.assertEqual(dep_cache_tree_errors(self.manifest(dep_cache={"trees": [tree(d="vendor")]},
                                                             stack=["php"])), [])

    def test_go_vendor_tree_needs_no_manifest_regenerable_dirs_but_virtualenvs_stay_refused(self) -> None:
        go = {"schema_version": 3, "stack": ["go"], "setup_steps": [{"cwd": ".", "argv": ["go", "mod", "vendor"]}]}
        vendor = {"installer": ["go", "mod", "vendor"], "dir": "vendor", "lockfiles": ["go.sum", "go.mod"]}
        self.assertEqual(dep_cache_tree_errors({**go, "dep_cache": {"trees": [vendor]}}), [])
        self.assertEqual(dep_cache_tree_errors({**go, "stack": [], "dep_cache": {"trees": [vendor]}}),
                         ["harness.json dep_cache tree 'vendor' is not pruned by the effective regenerable_dirs"])
        for d in (".venv", ".VENV", "venv", "sub/.venv", "__pypackages__"):
            with self.subTest(d=d):
                errors = validate_manifest({**go, "dep_cache": {"trees": [{**vendor, "dir": d}]}})
                self.assertTrue(any("names a non-relocatable dependency tree" in e for e in errors), errors)

    def test_validation_reports_shape_errors_before_tree_errors(self) -> None:
        base = {"schema_version": 3, "phases": {k: [] for k in ("launch", "doctor", "drive", "evidence", "cleanup")},
                "feature_map": []}
        for dep_cache, needle in (({"trees": [tree(d=".venv")]}, "non-relocatable"),
                                  ({"trees": [tree(d="libs")]}, "not pruned"), ({"max_entries": 0}, "max_entries")):
            errors = validate_manifest({**base, "dep_cache": dep_cache, "setup_steps": [{"cwd": ".", "argv": ["npm"]}]})
            self.assertTrue(any(needle in e for e in errors), errors)
        self.assertFalse(any("dep_cache" in e for e in validate_manifest({**base, "dep_cache": None})))
        v2 = validate_manifest({**base, "schema_version": 2, "dep_cache": None})
        self.assertTrue(any("dep_cache" in e and "schema_version 3" in e for e in v2), v2)


class TestFlakeRunsSchema(unittest.TestCase):
    """`schema` hook ``flake_runs``: a real int in ``[2, 5]``, only on `property_test` / `custom`, schema-v3 only."""

    HOOK = {"name": "t", "kind": "custom", "command": "x"}

    def test_constants(self) -> None:
        self.assertEqual((hs.MIN_FLAKE_RUNS, hs.MAX_FLAKE_RUNS), (2, 5))
        self.assertEqual(hs.FLAKE_RUN_KINDS, ("property_test", "custom"))
        self.assertEqual(hs.FLAKE_META_KEYS, ("flake_runs",))
        self.assertEqual(hs.HOOK_META_KEYS[-1], "flake_runs")
        self.assertIn("flake_runs", hs.HOOK_KEYS)
        self.assertEqual(hs.META_OWNERS["flake_runs"], ("property_test", "custom"))
        self.assertIn("flake_runs", hs.EXPLICIT_NULL_META)

    def test_valid_flake_runs_bounds_and_types(self) -> None:
        for good in (2, 3, 4, 5):
            self.assertIs(hs.valid_flake_runs(good), True, good)
        for bad in (None, True, False, 0, 1, 6, -2, 2.0, 3.0, "3", [3]):
            with self.subTest(bad=bad):
                self.assertIs(hs.valid_flake_runs(bad), False)

    def test_meta_is_kept_only_when_declared(self) -> None:
        self.assertEqual(hs.validate_flake_runs_meta({}, "L"), {})
        self.assertEqual(hs.validate_flake_runs_meta({"flake_runs": 2}, "L"), {"flake_runs": 2})
        self.assertEqual(hs.validate_flake_runs_meta({"flake_runs": 5, "max_diff": 1}, "L"), {"flake_runs": 5})
        for bad in (None, True, 1, 6, 2.5, "2"):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as ctx:
                hs.validate_flake_runs_meta({"flake_runs": bad}, "L")
            self.assertEqual(str(ctx.exception), f"L.flake_runs must be an integer from 2 to 5; got {bad!r}")

    def test_validate_hooks(self) -> None:
        self.assertEqual(hs.validate_hooks([self.HOOK]), [{**self.HOOK, "optional": False}])
        for kind in hs.FLAKE_RUN_KINDS:
            for n in (2, 5):
                hook = {**self.HOOK, "kind": kind, "flake_runs": n}
                self.assertEqual(hs.validate_hooks([hook]), [{**hook, "optional": False}])
        for bad in (None, False, 1, 6, 3.0, "3"):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as ctx:
                hs.validate_hooks([{**self.HOOK, "flake_runs": bad}])
            self.assertEqual(str(ctx.exception),
                             f"hooks[0] (t).flake_runs must be an integer from 2 to 5; got {bad!r}")
        for kind in ("static_check", "architecture", "mutation", "code_health", "visual_diff"):
            with self.subTest(kind=kind), self.assertRaises(ValueError) as ctx:
                hs.validate_hooks([{**self.HOOK, "kind": kind, "flake_runs": 3}])
            self.assertEqual(str(ctx.exception), "hooks[0] (t).flake_runs is only allowed on `property_test` / "
                                                 f"`custom` hooks; got kind {kind!r}")

    def test_flake_runs_is_schema_v3_only(self) -> None:
        hint = f"requires a schema_version 3 harness.json ({hs.MIGRATE_HINT})"
        hooks = [self.HOOK, {**self.HOOK, "name": "f", "flake_runs": 3},
                 {**self.HOOK, "name": "n", "flake_runs": None}]
        self.assertEqual(hs.hook_report_version_errors({"schema_version": 2}, hooks, "L"),
                         [f"L[1].flake_runs {hint}", f"L[2].flake_runs {hint}"])
        both = {**self.HOOK, "report": {}, "exclusive": True, "flake_runs": 2}
        self.assertEqual(hs.hook_report_version_errors(None, [both]),
                         [f"hooks[0].{key} {hint}" for key in ("report", "exclusive", "flake_runs")])
        for version in (3, 4):
            self.assertEqual(hs.hook_report_version_errors({"schema_version": version}, hooks[:2]), [])
        base = {"phases": {k: [] for k in ("launch", "doctor", "drive", "evidence", "cleanup")}, "feature_map": []}
        self.assertEqual(validate_manifest({**base, "schema_version": 3, "hooks": hooks[:2]}), [])
        self.assertEqual(validate_manifest({**base, "schema_version": 2, "hooks": hooks[:2]}, allow_legacy_v2=True),
                         [f"harness.json hooks[1].flake_runs {hint}"])
        with self.assertRaises(ValueError):
            hs.migrate_manifest({**base, "schema_version": 2, "hooks": hooks[:2]})


class TestJourneyHookRulesHardening(unittest.TestCase):
    """`journey_perf` hook rules: schema-v4 only (an int ``4``, never ``3``) and one owner per journey id."""

    def test_journey_contracts_need_exactly_schema_version_4(self) -> None:
        from tests.test_journey_contracts import hook

        want = "hooks[0].report parser 'journey_perf' requires a schema_version 4 harness.json"
        self.assertNotIn(want, hs.hook_report_version_errors({"schema_version": 4}, [hook()]))
        for version in (3, "4", None):
            with self.subTest(version=version):
                self.assertIn(want, hs.hook_report_version_errors({"schema_version": version}, [hook()]))

    def test_each_journey_id_has_one_owner_hook(self) -> None:
        from tests.test_journey_contracts import hook, journey, report

        first = hook("first", report=report(journey(id="a"), journey(id="b"), path="build/a.json"))
        self.assertEqual([h["name"] for h in hs.validate_hooks([first])], ["first"])
        clash = hook("second", report=report(journey(id="b"), path="build/b.json"))
        with self.assertRaisesRegex(ValueError, "^hooks 'first' and 'second' both declare journey 'b'$"):
            hs.validate_hooks([first, clash])


class TestBatchScheduleSchemaHardening(unittest.TestCase):
    """Schema-v5 ``batch`` rules in the `harness.schema` facade: exact errors and the subset / dense switch."""

    @staticmethod
    def _hook(name: str, *batch: int) -> dict[str, Any]:
        return {"name": name, "kind": "custom", "command": "x", **({"batch": batch[0]} if batch else {})}

    def test_full_plans_are_dense_and_subsets_only_complete(self) -> None:
        gapped = [self._hook("a", 1), self._hook("b", 3)]
        self.assertEqual([h["batch"] for h in hs.validate_hooks([self._hook("b", 2), self._hook("a", 1)])], [2, 1])
        with self.assertRaisesRegex(ValueError, "^hook batches must be numbered 1..N without gaps"):
            hs.validate_hooks(gapped)
        self.assertEqual([h["batch"] for h in hs.validate_hooks(gapped, subset=True)], [1, 3])
        for subset in (False, True):
            with self.subTest(subset=subset), self.assertRaisesRegex(ValueError, "^partial batch schedule"):
                hs.validate_hooks([self._hook("a", 1), self._hook("b")], subset=subset)
        self.assertEqual(len(hs.validate_hooks([self._hook("a"), self._hook("b")])), 2)

    def test_v5_key_version_errors_are_exact(self) -> None:
        hooks = [self._hook("a", 1), {**self._hook("b"), "resources": {"browser": 1}}, "x"]
        self.assertEqual(hs.v5_key_version_errors(5, hooks, "L"), [])  # all or none: `batch_partition_error`
        for version in (3, 4, None, "5", 5.0, True):
            with self.subTest(version=version):
                self.assertEqual(hs.v5_key_version_errors(version, hooks, "L"),
                                 ["L[0].batch requires a schema_version 5 harness.json",
                                  "L[1].resources requires a schema_version 5 harness.json"])
        self.assertEqual(hs.hook_report_version_errors({"schema_version": 5}, hooks[:1]), [])
        self.assertTrue(hs.is_v4_plus_version(5) and hs.is_v4_plus_version(4))
        self.assertFalse(any(hs.is_v4_plus_version(v) for v in (3, 6, True, 4.0, "4")))

    def test_hooks_by_name_keeps_the_first_named_declaration(self) -> None:
        first, dup, unnamed = {"name": " lint ", "batch": 1}, {"name": "lint", "batch": 2}, {"name": None}
        self.assertEqual(hs.hooks_by_name([first, "junk", unnamed, {"name": " "}, dup, {"name": "db"}]),
                         {"lint": first, "db": {"name": "db"}})
        self.assertEqual(hs.hooks_by_name([]), {})

    def test_v5_batches_are_all_or_none_and_migrate_unchanged(self) -> None:
        base = {"schema_version": 5, "phases": {k: [] for k in hs.PHASE_KEYS}, "feature_map": []}
        self.assertEqual(validate_manifest({**base, "hooks": [self._hook("a", 1)]}), [])
        self.assertEqual(validate_manifest({**base, "hooks": [self._hook("a"), self._hook("b")]}), [])
        self.assertEqual(validate_manifest({**base, "hooks": []}), [])
        self.assertEqual(validate_manifest(base), [])
        self.assertEqual(validate_manifest({**base, "schema_version": 4}), [])
        self.assertEqual(validate_manifest({**base, "hooks": [self._hook("a", 1), self._hook("b")]}),
                         ["harness.json hooks invalid: partial batch schedule: hook(s) 'b' declare no `batch`; once "
                          "any hook declares `batch`, every hook must"])
        v5 = {**base, "hooks": [self._hook("a", 1)]}
        self.assertEqual(hs.migrate_manifest(v5), v5)
        self.assertEqual(hs.migrate_manifest({**base, "schema_version": 3})["schema_version"], 4)
        with self.assertRaisesRegex(ValueError, "declares `batch` more than once"):
            hs.validate_hooks('[{"name": "a", "kind": "custom", "command": "x", "batch": 1, "batch": 1}]')


if __name__ == "__main__":
    unittest.main()
