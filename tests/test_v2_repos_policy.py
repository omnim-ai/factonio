"""`/v2` repositories, harness trust and effective policy: repo > global > default inheritance with an explicit
``source`` (parity with the `config` resolvers), harness snapshot and actions, the 60 s spawn-free Doctor summary,
fail-closed `503` / `404` / `422`, and path-free, barrier-scrubbed, write-free responses."""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT, WORKER_ORIGINS, isolated_hermes_home, worker_origin
from tests.test_harness_approval import _harness_repo, _register

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.config import config  # noqa: E402
from factonio.foundation.validators import effective_opt_ins, validate_opt_in  # noqa: E402
from factonio.foundation.vocabulary import REPO_OPT_IN_FIELDS  # noqa: E402
from factonio.projections import memo  # noqa: E402
from factonio.projections import repos as proj  # noqa: E402

API = "/api/plugins/factonio"
SLUG = "acme-svc"
ABSENT = object()


def _client() -> Any:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from dashboard import plugin_api

    app = FastAPI()
    app.include_router(plugin_api.router, prefix=API)
    return TestClient(app)


def _write_settings(home: Path, settings: dict[str, Any]) -> None:
    doc = {"plugins": {"entries": {"factonio": {"settings": settings}}}}
    (home / "config.yaml").write_text(json.dumps(doc), encoding="utf-8")


def _write_registry(entries: dict[str, Any]) -> None:
    path = config.repos_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries), encoding="utf-8")


def _registry() -> dict[str, Any]:
    return json.loads(config.repos_store_path().read_text(encoding="utf-8"))


def _patch_entry(**fields: Any) -> None:
    entries = _registry()
    entries[SLUG].update(fields)
    _write_registry(entries)


@contextlib.contextmanager
def _home(*, harness: bool = True) -> Iterator[tuple[Path, Any, Path]]:
    """An isolated home with `acme/svc` registered at a checkout whose harness drops markers (never run here)."""
    with isolated_hermes_home() as home:
        memo.clear()
        proj.clear_doctor_memo()
        repo = _harness_repo(home, home / "marks") if harness else home / "svc"
        if not harness:
            repo.mkdir()
        _register(repo)
        yield home, _client(), repo
    memo.clear()
    proj.clear_doctor_memo()


def _list_item(detail: dict[str, Any]) -> dict[str, Any]:
    """A `GET /v2/repos/{slug}` body without the full ``specialist_policy`` only the detail serves."""
    assert "specialist_policy" in detail, sorted(detail)
    return {k: v for k, v in detail.items() if k != "specialist_policy"}


def _snapshot(home: Path) -> dict[str, bytes]:
    return {str(p.relative_to(home)): p.read_bytes() for p in sorted(home.rglob("*"))
            if p.is_file() and ".git" not in p.relative_to(home).parts}


# --- pure inheritance: parity with the `config` resolvers ---------------------------------------------------------

VALUES = (ABSENT, "ask", "auto", " AUTO ", "squash", "rebase", "always", "never", "strict", "conflicts_only",
          "standard", "high", "inherit", "hermes", "claude-design", "off", "", "bogus", None, 0, 3, True)


def _config_effective(name: str, entry: dict[str, Any]) -> Any:
    resolvers: dict[str, Callable[[], Any]] = {
        "merge_policy": lambda: config.resolve_merge_policy(repo=entry),
        "merge_method": lambda: config.resolve_merge_method(repo=entry),
        "publish_policy": lambda: config.resolve_publish_policy(repo=entry),
        "max_retries": lambda: config.resolve_repo_max_retries(entry),
        "gate_verify_on_ci": lambda: config.resolve_gate_verify_on_ci(repo=entry),
        "overlap_rebase_policy": lambda: config.resolve_overlap_rebase_policy(repo=entry),
        "default_rigor": lambda: config.resolve_rigor(repo_slug="acme"),
        "design_provider": lambda: config.resolve_design_provider(repo_slug="acme")["effective"],
        "design_approval": lambda: config.resolve_design_provider(repo_slug="acme")["approval"],
        # Owner-only opt-ins have no global level: the strict validator over the stored value, else `off`.
        **{field: (lambda f=field: validate_opt_in(entry[f], source=f) if f in entry else "off")
           for field in REPO_OPT_IN_FIELDS},
    }
    try:
        return resolvers[name]()
    except ValueError:
        return ABSENT


class TestPolicyInheritance(unittest.TestCase):
    def test_effective_value_matches_the_config_resolvers_for_every_level_combination(self):
        with isolated_hermes_home() as home:
            for spec in proj.POLICY_SPECS:
                for repo_raw, global_raw in itertools.product(VALUES, VALUES):
                    entry = {"repo": "acme/svc", **({spec.repo_keys[0]: repo_raw} if repo_raw is not ABSENT else {})}
                    global_key = spec.global_keys[0] if spec.global_keys else f"default_{spec.name}"
                    settings = {global_key: global_raw} if global_raw is not ABSENT else {}
                    _write_settings(home, settings)
                    _write_registry({"acme": entry})
                    field = proj.resolve_policy(spec, entry, settings)
                    expected = _config_effective(spec.name, entry)
                    with self.subTest(field=spec.name, repo=repo_raw, glob=global_raw):
                        if expected is ABSENT:  # the config resolver refuses: invalid, fail closed
                            self.assertEqual((field["source"], field["effective"]), ("invalid", spec.when_invalid))
                        else:
                            self.assertEqual(field["effective"], expected)
                        if field["source"] == "invalid":
                            self.assertEqual(field["effective"], spec.when_invalid)

    def test_source_names_the_level_that_decided(self):
        spec = dict(zip(proj.POLICY_FIELDS, proj.POLICY_SPECS, strict=True))["merge_method"]
        cases = [
            ({"merge_method": "rebase"}, {"default_merge_method": "merge"}, ("rebase", "merge", "rebase", "repo")),
            ({}, {"default_merge_method": "merge"}, (None, "merge", "merge", "global")),
            ({}, {}, (None, "squash", "squash", "default")),
            ({"merge_method": "zip"}, {}, ("zip", "squash", None, "invalid")),
            ({}, {"default_merge_method": "zip"}, (None, None, None, "invalid")),
            ({"merge_method": None}, {}, (None, "squash", None, "invalid")),
        ]
        for entry, settings, expected in cases:
            with self.subTest(entry=entry, settings=settings):
                field = proj.resolve_policy(spec, entry, settings)
                self.assertEqual((field["value"], field["inherited"], field["effective"], field["source"]), expected)

    def test_legacy_design_provider_auto_resolves_to_hermes(self):
        spec = proj.POLICY_SPECS[proj.POLICY_FIELDS.index("design_provider")]
        glob = proj.resolve_global(spec, {"design_provider": "auto"})
        self.assertEqual((glob["value"], glob["effective"], glob["source"]), ("auto", "hermes", "global"))
        repo = proj.resolve_policy(spec, {}, {"design_provider": "auto"})
        self.assertEqual((repo["inherited"], repo["effective"], repo["source"]), ("hermes", "hermes", "global"))
        own = proj.resolve_policy(spec, {"design_provider": "Auto"}, {})
        self.assertEqual((own["value"], own["effective"], own["source"]), ("Auto", "hermes", "repo"))

    def test_approval_policies_never_resolve_to_auto_by_fallback(self):
        for name in ("merge_policy", "publish_policy", "design_approval"):
            spec = proj.POLICY_SPECS[proj.POLICY_FIELDS.index(name)]
            key, gkey = spec.repo_keys[0], spec.global_keys[0]
            for bad in (None, "", "bogus", 1, True, ["auto"], {"auto": True}):
                with self.subTest(name=name, bad=bad):
                    # A falsy design_approval inherits (`config.resolve_design_provider`); every other bad value is invalid.
                    over_auto = [] if name == "design_approval" and not bad else [({key: bad}, {gkey: "auto"})]
                    for entry, settings in (*over_auto, ({}, {gkey: bad}), ({key: bad}, {})):
                        field = proj.resolve_policy(spec, entry, settings)
                        self.assertEqual(field["effective"], "ask", (entry, settings, field))
            self.assertEqual(proj.resolve_policy(spec, {}, {})["effective"], "ask")
        publish = proj.POLICY_SPECS[proj.POLICY_FIELDS.index("publish_policy")]
        local = proj.resolve_policy(publish, {"repo": "local/svc", "publish_policy": "auto"}, {})
        self.assertEqual((local["effective"], local["source"]), ("ask", "repo"))

    def test_inherit_tokens_and_legacy_keys_inherit_like_the_resolvers(self):
        specs = dict(zip(proj.POLICY_FIELDS, proj.POLICY_SPECS, strict=True))
        rigor = proj.resolve_policy(specs["default_rigor"], {"default_rigor": "inherit"}, {"default_rigor": "high"})
        self.assertEqual((rigor["value"], rigor["effective"], rigor["source"]), ("inherit", "high", "global"))
        retries = proj.resolve_policy(specs["max_retries"], {"max_fix_rounds": 5}, {"default_max_fix_rounds": 2})
        self.assertEqual((retries["value"], retries["inherited"], retries["effective"]), (5, 2, 5))
        shadowed = proj.resolve_policy(specs["max_retries"], {"max_retries": 0, "max_fix_rounds": 5}, {})
        self.assertEqual((shadowed["value"], shadowed["effective"], shadowed["source"]), (0, None, "invalid"))
        odd = proj.resolve_policy(specs["max_retries"], {"max_retries": [1]}, {})
        self.assertEqual((odd["value"], odd["source"]), (None, "invalid"))
        with self.assertRaises(ValueError):
            proj.policy_field("x", "x", "x", "elsewhere")

    def test_ask_fallback_is_a_schema_invariant(self):
        from pydantic import ValidationError

        from dashboard import plugin_api

        defaults = proj.resolve_defaults({})
        plugin_api._schemas.PolicyDefaultsV2.model_validate(defaults)
        for name, field in (("merge_policy", {"value": "x", "inherited": "ask", "effective": "auto", "source": "invalid"}),
                            ("design_approval", {**defaults["design_approval"], "effective": None})):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                plugin_api._schemas.PolicyDefaultsV2.model_validate({**defaults, name: field})


class TestRepoOptInPolicy(unittest.TestCase):
    """Owner-only `o11y_check` / `flag_audit`: repo-only levels, never `global`, `off` when unset or invalid."""

    UNSET = {"value": None, "inherited": "off", "effective": "off", "source": "default"}

    def test_opt_ins_ignore_any_global_key_and_never_report_global(self):
        specs = dict(zip(proj.POLICY_FIELDS, proj.POLICY_SPECS, strict=True))
        settings = {"default_o11y_check": "on", "default_flag_audit": "on", "o11y_check": "on", "flag_audit": "on"}
        for name in REPO_OPT_IN_FIELDS:
            with self.subTest(name=name):
                self.assertEqual(specs[name].global_keys, ())
                self.assertEqual(proj.resolve_global(specs[name], settings), self.UNSET)
                self.assertEqual(proj.resolve_policy(specs[name], {}, settings), self.UNSET)
                self.assertEqual(proj.resolve_policy(specs[name], {name: " ON "}, settings),
                                 {"value": " ON ", "inherited": "off", "effective": "on", "source": "repo"})
                for bad in ("inherit", "", None, True, "yes"):
                    field = proj.resolve_policy(specs[name], {name: bad}, settings)
                    self.assertEqual((field["effective"], field["source"]), ("off", "invalid"), bad)

    def test_v2_routes_serve_opt_ins_on_repos_detail_and_policy_defaults(self):
        with _home() as (home, client, _):
            _write_settings(home, {"default_o11y_check": "on", "default_flag_audit": "on"})
            repo = client.get(f"{API}/v2/repos/{SLUG}").json()
            self.assertEqual((repo["o11y_check"], repo["flag_audit"]), (self.UNSET, self.UNSET))
            _patch_entry(o11y_check="on", flag_audit="maybe")
            listing = client.get(f"{API}/v2/repos").json()
            repo = listing["repos"][0]
            self.assertEqual(repo["o11y_check"], {"value": "on", "inherited": "off", "effective": "on", "source": "repo"})
            self.assertEqual(repo["flag_audit"], {"value": "maybe", "inherited": "off", "effective": "off",
                                                  "source": "invalid"})
            self.assertEqual(_list_item(client.get(f"{API}/v2/repos/{SLUG}").json()), repo)
            for defaults in (listing["defaults"], client.get(f"{API}/v2/policy").json()["defaults"]):
                self.assertEqual((defaults["o11y_check"], defaults["flag_audit"]), (self.UNSET, self.UNSET))

    def test_control_char_stored_values_are_invalid_off_on_v1_and_v2_in_parity_with_effective_opt_ins(self):
        with _home() as (_, client, _):
            for o11y, flag in (("on\t", "\non"), ("\non", "on\t"), ("o\x00n", "on\r")):
                _patch_entry(o11y_check=o11y, flag_audit=flag)
                entry = _registry()[SLUG]
                expected = effective_opt_ins(entry)
                self.assertEqual(expected, {"o11y_check": "off", "flag_audit": "off"})
                v1 = client.get(f"{API}/repos").json()["repos"][0]
                v2_list = client.get(f"{API}/v2/repos").json()["repos"][0]
                v2_detail = client.get(f"{API}/v2/repos/{SLUG}").json()
                for name, raw in (("o11y_check", o11y), ("flag_audit", flag)):
                    with self.subTest(name=name, raw=raw):
                        invalid = {"value": raw, "inherited": "off", "effective": "off", "source": "invalid"}
                        self.assertEqual((v2_list[name], v2_detail[name]), (invalid, invalid))
                        self.assertEqual(v1[name], expected[name])


class TestPureViews(unittest.TestCase):
    def test_model_fields_carry_source_vendor_and_short_id(self):
        repo = {"source": "repo:acme.models.build", "provider": "openrouter", "model": "openai/gpt-5"}
        field = proj.model_field(repo, "anthropic/claude-opus", "repo")
        self.assertEqual(field, {"value": "openai/gpt-5", "inherited": "anthropic/claude-opus",
                                 "effective": "openai/gpt-5", "source": "repo", "vendor": "openai",
                                 "model_short": "gpt-5", "reasoning_effort": None,
                                 "reasoning_effort_source": "default"})
        aux_info = {"source": "auxiliary.factonio_verify", "provider": "google", "model": "gemini-2.5"}
        aux = proj.model_field(aux_info, "", "global")
        self.assertEqual((aux["source"], aux["value"], aux["inherited"], aux["vendor"]),
                         ("global", "gemini-2.5", None, "google"))
        inherited = proj.repo_models({"verify": aux_info}, {"verify": aux_info})["verify"]
        self.assertEqual((inherited["value"], inherited["inherited"], inherited["effective"], inherited["source"]),
                         (None, "gemini-2.5", "gemini-2.5", "global"))
        off = proj.model_field({"source": "off", "provider": None, "model": None}, None, "repo")
        self.assertEqual(off, {"value": None, "inherited": None, "effective": None, "source": "default",
                               "vendor": None, "model_short": None, "reasoning_effort": None,
                               "reasoning_effort_source": "default"})
        models = proj.phase_models({"summary": {"source": "off"}, "build": {"source": "profile:factonio",
                                                                           "model": "m"}}, "m")
        self.assertEqual((models["summary"]["inherited"], models["build"]["inherited"]), (None, "m"))

    def test_model_field_effort_maps_the_resolver_source_and_never_serves_the_warning(self):
        cases = (
            ("xhigh", "repo:acme.models.design", ("xhigh", "repo")),
            ("none", "auxiliary.factonio_build", ("none", "global")),
            (None, "unset", (None, "default")),
            (None, "invalid", (None, "invalid")),
            ("high", "invalid", (None, "invalid")),
            ("hgih", "auxiliary.factonio_verify", (None, "global")),
            (True, "repo:acme.models.verify", (None, "repo")),
            ("HIGH", None, (None, "default")),
        )
        for effort, source, expected in cases:
            with self.subTest(effort=effort, source=source):
                info = {"source": "profile:factonio", "model": "m", "reasoning_effort": effort,
                        "reasoning_effort_source": source, "reasoning_effort_warning": "hgih at /home/u/x"}
                field = proj.model_field(info, None, "global")
                self.assertEqual((field["reasoning_effort"], field["reasoning_effort_source"]), expected)
                self.assertNotIn("reasoning_effort_warning", field)
        legacy = proj.model_field({"source": "profile:factonio", "model": "m"}, None, "global")
        self.assertEqual((legacy["reasoning_effort"], legacy["reasoning_effort_source"]), (None, "default"))

    def test_verify_panel_members_carry_only_a_known_effort(self):
        entries = [{"label": "a", "model": "openai/gpt-5", "vendor": "openai", "reasoning_effort": "high"},
                   {"label": "b", "model": "google/g", "vendor": "google", "reasoning_effort": "hgih"},
                   {"label": "c", "model": "x/y", "vendor": "x", "reasoning_effort": 1},
                   {"label": "d", "model": "z"}]
        members = proj.verify_panel_view({"source": "settings", "valid": True, "entries": entries})["members"]
        self.assertEqual(members[0], {"label": "a", "vendor": "openai", "model_short": "gpt-5",
                                      "reasoning_effort": "high"})
        self.assertEqual([m["reasoning_effort"] for m in members], ["high", None, None, None])

    def test_watchdog_minutes_are_integers_with_documented_defaults(self):
        self.assertEqual(proj.watchdog_view({}), {"interval_minutes": 5, "stale_heartbeat_minutes": 20,
                                                  "initial_progress_minutes": 10})
        self.assertEqual(proj.watchdog_view({"watchdog_interval_minutes": "7", "stale_heartbeat_minutes": 30.9,
                                             "initial_progress_minutes": 0}),
                         {"interval_minutes": 7, "stale_heartbeat_minutes": 30, "initial_progress_minutes": 0})
        self.assertEqual(proj.watchdog_view({"watchdog_interval_minutes": True, "stale_heartbeat_minutes": -3,
                                             "initial_progress_minutes": "x"}),
                         {"interval_minutes": 5, "stale_heartbeat_minutes": 20, "initial_progress_minutes": 10})
        self.assertEqual(proj.watchdog_view({"initial_progress_minutes": -4})["initial_progress_minutes"], 0)
        self.assertEqual(proj.watchdog_view({"watchdog_interval_minutes": float("inf")})["interval_minutes"], 5)

    def test_doctor_view_drops_detail_text(self):
        report = {"ok": True, "warnings": ["w /home/u/x"], "plugin_dir": "/home/u/p",
                  "checks": [{"name": "git", "ok": True, "detail": "/usr/bin/git"},
                             {"name": "worker_profile", "ok": False, "detail": "/home/u/.hermes/profiles"}, "junk"]}
        self.assertEqual(proj.doctor_view(report), {
            "ok": False, "failing": ["worker_profile"], "warnings_count": 1,
            "checks": [{"name": "git", "ok": True}, {"name": "worker_profile", "ok": False}]})

    def test_host_paths_are_redacted_from_display_text(self):
        aliases = ("/srv/checkout/", "/data/h")
        self.assertEqual(proj.redact_host_paths("make -C /srv/checkout/app --cache=/data/h/c ~/x /usr/bin/true ok",
                                                aliases),
                         "make -C <path>/app --cache=<path>/c <path> <path> ok")
        self.assertEqual(proj.redact_host_paths('run "/home/u/a" x=/tmp/b .hermes/y'), "run <path> <path> <path>")
        self.assertEqual(proj.redact_host_paths("a file:///home/u/x u=FILE:/etc/p git+ssh:///Users/u/r file:~/r "
                                                "https://example.com/home/page file: s3://b/home/k"),
                         "a <path> <path> <path> <path> https://example.com/home/page file: s3://b/home/k")
        self.assertEqual(proj.public_tree({"a": ["/home/u", 3, {"b": "file:///srv/x"}], "actions": [{"e": "/v2/x"}]},
                                          ()),
                         {"a": ["<path>", 3, {"b": "<path>"}], "actions": [{"e": "/v2/x"}]})
        self.assertEqual(proj.command_text(["pytest", "-k", "a b"]), "pytest -k 'a b'")
        self.assertEqual(proj.command_text({"runtime": {"runner": "host"}}), '{"runtime":{"runner":"host"}}')

    def test_harness_view_states(self):
        missing = proj.harness_view(SLUG, proj.HarnessFacts(checkout=False), worker=False)
        self.assertEqual((missing["present"], missing["approved"], missing["live_digest"], missing["actions"]),
                         (False, False, None, []))
        self.assertIn("checkout is missing", missing["reason"])
        unreadable = proj.harness_view(SLUG, proj.HarnessFacts(checkout=True, unreadable=True), worker=False)
        self.assertEqual((unreadable["approved"], unreadable["actions"]), (False, []))
        absent = proj.harness_view(SLUG, proj.HarnessFacts(checkout=True), worker=False)
        self.assertIn("no .factonio/ harness", absent["reason"])
        self.assertEqual(proj.harness_actions("a/b", live_digest="f" * 64, approved=False, approved_digest=None,
                                              worker=False), [])


# --- routes ------------------------------------------------------------------------------------------------------


class TestReposRoutes(unittest.TestCase):
    def test_repos_list_detail_and_harness_agree_and_never_serve_paths(self):
        with _home() as (home, client, repo):
            listing = client.get(f"{API}/v2/repos")
            self.assertEqual(listing.status_code, 200, listing.text)
            body = listing.json()
            self.assertEqual([r["slug"] for r in body["repos"]], [SLUG])
            detail = client.get(f"{API}/v2/repos/{SLUG}").json()
            self.assertEqual(_list_item(detail), body["repos"][0])  # the list item is a slice of the detail
            self.assertEqual(client.get(f"{API}/v2/repos/{SLUG.upper()}").json(), detail)
            self.assertEqual(client.get(f"{API}/v2/repos/{SLUG}/harness").json(), detail["harness"])
            self.assertEqual(set(body["defaults"]), set(proj.POLICY_FIELDS))
            for name in proj.POLICY_FIELDS:
                self.assertEqual(set(detail[name]), {"value", "inherited", "effective", "source"})
            self.assertEqual(set(detail["models"]), set(config.PHASES))
            text = json.dumps(body)
            for leak in (str(home), str(repo), os.path.realpath(repo), "/home/", "~/", '"path"', "repo_path",
                         "approval_key", "workspace_path", "report_path"):
                self.assertNotIn(leak, text)

    def test_policy_overrides_flow_into_effective_and_inherited(self):
        with _home() as (home, client, _):
            _write_settings(home, {"default_merge_method": "rebase", "default_max_retries": 5,
                                   "default_merge_policy": "auto"})
            _patch_entry(merge_method="merge", publish_policy="bogus", models={"build": "openai/gpt-5"})
            repo = client.get(f"{API}/v2/repos/{SLUG}").json()
            self.assertEqual(repo["merge_method"], {"value": "merge", "inherited": "rebase", "effective": "merge",
                                                    "source": "repo"})
            self.assertEqual(repo["publish_policy"], {"value": "bogus", "inherited": "ask", "effective": "ask",
                                                      "source": "invalid"})
            self.assertEqual(repo["merge_policy"]["source"], "repo")  # `add_repo` stores merge_policy explicitly
            build = repo["models"]["build"]
            self.assertEqual((build["source"], build["value"], build["vendor"], build["model_short"]),
                             ("repo", "openai/gpt-5", "openai", "gpt-5"))
            defaults = client.get(f"{API}/v2/repos").json()["defaults"]
            self.assertEqual(defaults["max_retries"], {"value": 5, "inherited": 3, "effective": 5, "source": "global"})
            self.assertEqual(defaults["merge_policy"]["effective"], "auto")

    def test_harness_snapshot_actions_and_command_diff(self):
        with _home() as (home, client, repo):
            harness = client.get(f"{API}/v2/repos/{SLUG}/harness").json()
            self.assertEqual((harness["present"], harness["approved"], harness["approved_digest"]), (True, False, None))
            self.assertEqual(harness["added_commands"], harness["commands"])
            self.assertTrue(harness["commands"] and all("<path>" in c for c in harness["commands"] if "touch" in c))
            [approve] = harness["actions"]
            self.assertEqual((approve["kind"], approve["enabled"], approve["pins"]),
                             ("approve_harness", True, {"expected_digest": harness["live_digest"]}))
            res = client.post(API + approve["endpoint"], json={**approve["pins"], "confirmed": True})
            self.assertEqual(res.status_code, 200, res.text)

            approved = client.get(f"{API}/v2/repos/{SLUG}/harness").json()
            self.assertEqual((approved["approved"], approved["reason"], approved["approved_by"]), (True, None, "human"))
            self.assertEqual((approved["approved_digest"], approved["added_commands"], approved["removed_commands"]),
                             (harness["live_digest"], [], []))
            self.assertEqual([a["kind"] for a in approved["actions"]], ["revoke_harness"])

            manifest_path = repo / ".factonio" / "harness.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["hooks"][0]["command"] = "make arch-v2"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            drifted = client.get(f"{API}/v2/repos/{SLUG}/harness").json()
            self.assertFalse(drifted["approved"])
            self.assertIn("changed since the owner approved", drifted["reason"])
            self.assertEqual(drifted["added_commands"], ["make arch-v2"])
            self.assertEqual(len(drifted["removed_commands"]), 1)
            self.assertIn("touch <path>", drifted["removed_commands"][0])
            self.assertEqual([a["kind"] for a in drifted["actions"]], ["approve_harness", "revoke_harness"])
            self.assertEqual(client.get(f"{API}/v2/repos").json()["repos"][0]["harness"], drifted)

    def test_harness_actions_are_disabled_in_a_worker_context(self):
        with _home() as (_, client, _), mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_x"}):
            [approve] = client.get(f"{API}/v2/repos/{SLUG}/harness").json()["actions"]
            self.assertFalse(approve["enabled"])
            self.assertIn("owner-only", approve["disabled_reason"])

    def test_missing_checkout_and_absent_harness(self):
        with _home(harness=False) as (_, client, repo):
            absent = client.get(f"{API}/v2/repos/{SLUG}/harness").json()
            self.assertEqual((absent["present"], absent["approved"], absent["live_digest"], absent["actions"]),
                             (False, False, None, []))
            repo.rmdir()
            missing = client.get(f"{API}/v2/repos/{SLUG}/harness").json()
            self.assertIn("checkout is missing", missing["reason"])

    def test_unknown_slug_is_404_and_unknown_query_is_422(self):
        with _home() as (_, client, _):
            for path in ("/v2/repos/nope", "/v2/repos/nope/harness", "/v2/repos/acme..svc"):
                res = client.get(API + path)
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (404, "not_found"), path)
            for path in ("/v2/repos?x=1", f"/v2/repos/{SLUG}?q=1", "/v2/policy?scope=global"):
                res = client.get(API + path)
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (422, "invalid_request"), path)
            self.assertEqual(client.get(f"{API}/v2/repos?profile=x").status_code, 200)

    def test_corrupt_registry_or_config_is_503_never_an_empty_200(self):
        for corrupt in ("registry", "config", "registry-array", "record", "identity"):
            with self.subTest(corrupt=corrupt), _home() as (home, client, _):
                if corrupt == "config":
                    (home / "config.yaml").write_text("plugins: [unclosed\n", encoding="utf-8")
                elif corrupt == "record":  # one non-mapping record is never silently dropped
                    _write_registry({**_registry(), "zz-svc": ["corrupt-record"]})
                elif corrupt == "identity":  # an identity field of the wrong type
                    _write_registry({**_registry(), "zz-svc": {"repo": 123}})
                else:
                    config.repos_store_path().write_text("{not json" if corrupt == "registry" else "[]",
                                                         encoding="utf-8")
                for path in ("/v2/repos", f"/v2/repos/{SLUG}", f"/v2/repos/{SLUG}/harness", "/v2/policy"):
                    res = client.get(API + path)
                    self.assertEqual(res.status_code, 503, (path, res.text))
                    self.assertEqual(res.json()["detail"]["code"], "store_unavailable")
                    self.assertNotIn(str(home), res.text)
                    self.assertNotIn("/home/", res.text)

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_unstatable_store_is_503_but_an_unreadable_pr_gates_dir_is_not_read(self):
        from factonio.trail.gate_snapshots import gate_snapshots_dir

        with _home() as (home, client, _):
            gates, profile = gate_snapshots_dir(), home / "profiles" / config.WORKER_PROFILE
            gates.mkdir(parents=True, exist_ok=True)
            profile.mkdir(parents=True, exist_ok=True)
            (profile / "config.yaml").write_text("{}\n", encoding="utf-8")
            paths = ("/v2/repos", f"/v2/repos/{SLUG}", f"/v2/repos/{SLUG}/harness", "/v2/policy")
            for locked, status in ((gates, 200), (profile, 503)):
                os.chmod(locked, 0)
                try:
                    for path in paths:
                        res = client.get(API + path)
                        self.assertEqual(res.status_code, status, (locked.name, path, res.text))
                        self.assertNotIn(str(home), res.text)
                finally:
                    os.chmod(locked, 0o700)
            self.assertEqual(res.json()["detail"]["code"], "store_unavailable")

    def test_registry_and_harness_edits_invalidate_the_memo(self):
        with _home() as (_, client, repo):
            calls = []
            real = proj._compute_repos
            with mock.patch.object(proj, "_compute_repos", side_effect=lambda *a: calls.append(1) or real(*a)):
                first = client.get(f"{API}/v2/repos").json()
                self.assertEqual(client.get(f"{API}/v2/repos").json(), first)
                self.assertEqual(len(calls), 1)
                _patch_entry(merge_method="rebase")
                self.assertEqual(client.get(f"{API}/v2/repos").json()["repos"][0]["merge_method"]["effective"],
                                 "rebase")
                (repo / ".factonio" / "verify.md").write_text("# changed\n", encoding="utf-8")
                client.get(f"{API}/v2/repos")
                self.assertEqual(len(calls), 3)

    def test_multi_digest_projection_serves_every_grant_and_agrees_on_every_route(self):
        from factonio.harness import approve_harness
        from tests._harness_fixtures import _commit_all, _git
        from tests.test_harness_approval import _store_path

        with _home() as (home, client, repo):
            web = _harness_repo(home, home / "wmarks", name="web")
            from factonio.repos import add_repo

            add_repo("acme/web", local_path=str(web), clone=False, inspect_remote=False)
            manifest_path = repo / ".factonio" / "harness.json"
            main_text = manifest_path.read_text(encoding="utf-8")
            manifest = json.loads(main_text)
            pr_manifest = {**manifest, "hooks": [*manifest["hooks"], {"name": "x", "kind": "static_check",
                                                                       "command": "make pr"}]}
            main = _git(repo, "rev-parse", "HEAD")
            manifest_path.write_text(json.dumps(pr_manifest), encoding="utf-8")
            pr = _commit_all(repo, "PR")
            _git(repo, "checkout", "-q", "--detach", main)
            live = client.get(f"{API}/v2/repos/{SLUG}/harness").json()["live_digest"]
            res = client.post(f"{API}/repos/{SLUG}/harness/approve", json={"confirmed": True, "expected_digest": live})
            self.assertEqual((res.status_code, res.json()["approval_change"]), (200, "added"), res.text)
            pr_digest = approve_harness("acme/svc", ref=pr)["digest"]
            both = sorted([live, pr_digest])

            def views() -> list[dict[str, Any]]:
                listing = client.get(f"{API}/v2/repos").json()["repos"]
                harness = {r["slug"]: r["harness"] for r in listing}
                detail = client.get(f"{API}/v2/repos/{SLUG}").json()["harness"]
                direct = client.get(f"{API}/v2/repos/{SLUG}/harness").json()
                self.assertEqual((harness[SLUG], detail), (direct, direct))
                status = client.get(f"{API}/repos/{SLUG}/harness/approval").json()
                fields = ("approved", "approved_digest", "approved_digests", "live_digest")
                self.assertEqual({k: status[k] for k in fields}, {k: direct[k] for k in fields})
                return [direct, harness["acme-web"]]

            on_main, other = views()
            self.assertEqual((on_main["approved"], on_main["approved_digest"], on_main["approved_digests"]),
                             (True, live, both))
            self.assertEqual((other["approved"], other["approved_digest"], other["approved_digests"]), (False, None, []))
            self.assertEqual([a["kind"] for a in on_main["actions"]], ["revoke_harness"])
            self.assertIn("every harness approval", on_main["actions"][0]["consequence_label"])
            manifest_path.write_text(json.dumps(pr_manifest), encoding="utf-8")  # live now matches the PR grant
            on_pr, _ = views()
            self.assertEqual((on_pr["approved"], on_pr["approved_digest"], on_pr["approved_digests"]),
                             (True, pr_digest, both))
            manifest_path.write_text(main_text.replace('"name": "arch"', '"name": "arch2"').replace(
                "touch", "touch -c"), encoding="utf-8")
            drifted, _ = views()  # none of several grants matches: compare with the latest, approve the live one
            self.assertEqual((drifted["approved"], drifted["approved_digest"], drifted["approved_digests"]),
                             (False, pr_digest, both))
            self.assertIn("changed since the owner approved", drifted["reason"])
            self.assertIn("make pr", drifted["removed_commands"])
            self.assertEqual([a["kind"] for a in drifted["actions"]], ["approve_harness", "revoke_harness"])
            store = _store_path(home)
            before = store.read_bytes()
            stale = client.post(f"{API}/repos/{SLUG}/harness/approve", json={"confirmed": True, "expected_digest": live})
            self.assertEqual((stale.status_code, store.read_bytes()), (409, before))  # stored, yet not the review
            ok = client.post(f"{API}/repos/{SLUG}/harness/approve",
                             json={"confirmed": True, "expected_digest": drifted["live_digest"]}).json()
            three = sorted([*both, drifted["live_digest"]])
            self.assertEqual((ok["approval_change"], ok["approved_digests"], ok["revoked_digests"]), ("added", three, []))
            self.assertEqual(views()[0]["approved_digests"], three)  # the next read after a write refreshes
            if os.geteuid() != 0:
                os.chmod(store, 0)
                memo.clear()  # a mode change keeps the stat version: read as a fresh process would
                try:
                    for path in ("/v2/repos", f"/v2/repos/{SLUG}", f"/v2/repos/{SLUG}/harness"):
                        res = client.get(API + path)
                        self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"))
                        self.assertNotIn(str(home), res.text)
                    self.assertFalse(client.get(f"{API}/repos/{SLUG}/harness/approval").json()["approved"])
                finally:
                    os.chmod(store, 0o600)
            revoked = client.post(f"{API}/repos/{SLUG}/harness/approve", json={"confirmed": True, "revoke": True}).json()
            self.assertEqual((revoked["approval_change"], revoked["revoked_digests"], revoked["approved_digests"]),
                             ("revoked", three, []))
            self.assertEqual(views()[0]["approved_digests"], [])


class TestPolicyRoute(unittest.TestCase):
    def test_policy_shape(self):
        with _home() as (home, client, _):
            _write_settings(home, {"default_publish_policy": "nope", "watchdog_interval_minutes": 3,
                                   "verify_panel": ["anthropic/claude-opus", "openai/gpt-5"]})
            res = client.get(f"{API}/v2/policy")
            self.assertEqual(res.status_code, 200, res.text)
            body = res.json()
            self.assertEqual(set(body), {"defaults", "phase_models", "verify_panel", "precedence", "watchdog",
                                         "telemetry", "resources", "doctor"})
            self.assertEqual(body["precedence"], ["repo", "global", "default"])
            self.assertEqual(body["defaults"]["publish_policy"], {"value": "nope", "inherited": "ask",
                                                                  "effective": "ask", "source": "invalid"})
            self.assertEqual(body["defaults"], client.get(f"{API}/v2/repos").json()["defaults"])
            self.assertEqual(body["watchdog"]["interval_minutes"], 3)
            panel = body["verify_panel"]
            self.assertEqual((panel["source"], panel["valid"], [m["vendor"] for m in panel["members"]]),
                             ("global", True, ["anthropic", "openai"]))
            self.assertEqual(set(body["phase_models"]), set(config.PHASES))
            doctor = body["doctor"]
            self.assertEqual(set(doctor), {"ok", "failing", "warnings_count", "checks"})
            self.assertTrue(all(set(c) == {"name", "ok"} for c in doctor["checks"]))
            self.assertEqual(doctor["failing"], [c["name"] for c in doctor["checks"] if not c["ok"]])
            self.assertNotIn(str(home), res.text)
            self.assertNotIn(str(PLUGIN_ROOT), res.text)

    def test_reasoning_effort_is_served_read_only_on_policy_and_repo_models(self):
        with _home() as (home, client, _):
            _patch_entry(models={"design": {"reasoning_effort": "low"}, "build": "openai/gpt-5"})
            doc = {"auxiliary": {"factonio_design": {"provider": "auto", "model": "", "reasoning_effort": "XHigh"},
                                 "factonio_build": {"reasoning_effort": "high"},
                                 "factonio_verify": {"reasoning_effort": "hgih"}},
                   "plugins": {"entries": {"factonio": {"settings": {"verify_panel": [
                       {"provider": "anthropic", "model": "claude-opus", "reasoning_effort": "max"},
                       "openai/gpt-5"]}}}}}
            (home / "config.yaml").write_text(json.dumps(doc), encoding="utf-8")
            res = client.get(f"{API}/v2/policy")
            self.assertEqual(res.status_code, 200, res.text)
            policy = res.json()
            effort = {p: (m["reasoning_effort"], m["reasoning_effort_source"])
                      for p, m in policy["phase_models"].items()}
            self.assertEqual((effort["design"], effort["build"], effort["verify"], effort["define"]),
                             (("xhigh", "global"), ("high", "global"), (None, "invalid"), (None, "default")))
            self.assertEqual([m["reasoning_effort"] for m in policy["verify_panel"]["members"]], ["max", None])
            repos = client.get(f"{API}/v2/repos")
            self.assertEqual(repos.status_code, 200, repos.text)
            models = repos.json()["repos"][0]["models"]
            self.assertEqual((models["design"]["reasoning_effort"], models["design"]["reasoning_effort_source"],
                              models["design"]["source"]), ("low", "repo", "default"))
            self.assertEqual((models["build"]["reasoning_effort"], models["build"]["reasoning_effort_source"],
                              models["build"]["source"]), ("high", "global", "repo"))
            self.assertEqual(client.get(f"{API}/v2/repos/{SLUG}").json()["models"], models)
            for text in (res.text, repos.text):
                self.assertNotIn("hgih", text)
                self.assertNotIn("reasoning_effort_warning", text)

    def test_doctor_summary_is_memoized_for_60_seconds(self):
        report = {"ok": True, "checks": [{"name": "git", "ok": True, "detail": "/usr/bin/git"}], "warnings": []}
        clock = [100.0]
        with mock.patch.object(proj, "run_doctor", return_value=report) as run:
            proj.clear_doctor_memo()
            for t in (100.0, 130.0, 159.9):
                clock[0] = t
                proj.doctor_summary(PLUGIN_ROOT, now=lambda: clock[0])
            self.assertEqual(run.call_count, 1)
            run.assert_called_with(PLUGIN_ROOT, probe_commands=False)
            clock[0] = 160.0
            proj.doctor_summary(PLUGIN_ROOT, now=lambda: clock[0])
            self.assertEqual(run.call_count, 2)
            proj.clear_doctor_memo()
        with _home() as (_, client, _), mock.patch.object(proj, "run_doctor", return_value=report) as run:
            client.get(f"{API}/v2/policy")
            client.get(f"{API}/v2/policy")
            self.assertEqual(run.call_count, 1)
        with mock.patch.object(proj, "run_doctor", side_effect=ValueError("bad design_provider /home/u")):
            proj.clear_doctor_memo()
            self.assertEqual(proj.doctor_summary(PLUGIN_ROOT), {
                "ok": False, "failing": ["doctor"], "warnings_count": 0, "checks": [{"name": "doctor", "ok": False}]})
            proj.clear_doctor_memo()

    def test_doctor_memo_is_keyed_by_hermes_home_and_plugin_dir(self):
        report = {"ok": True, "checks": [], "warnings": []}
        proj.clear_doctor_memo()
        with mock.patch.object(proj, "run_doctor", return_value=report) as run:
            for _ in range(2):
                with isolated_hermes_home():  # a new HERMES_HOME within 60 s, memo not cleared
                    proj.doctor_summary(PLUGIN_ROOT, now=lambda: 100.0)
            self.assertEqual(run.call_count, 2)
            for i in range(proj.DOCTOR_MEMO_MAX + 3):
                proj.doctor_summary(PLUGIN_ROOT / str(i), now=lambda: 100.0)
            self.assertEqual(len(proj._DOCTOR), proj.DOCTOR_MEMO_MAX)
            proj.doctor_summary(PLUGIN_ROOT / str(proj.DOCTOR_MEMO_MAX + 2), now=lambda: 100.0)
            self.assertEqual(run.call_count, proj.DOCTOR_MEMO_MAX + 5)
        proj.clear_doctor_memo()

    def test_v2_gets_spawn_nothing_and_write_nothing(self):
        spawned: list[Any] = []

        def refuse(*args: Any, **kwargs: Any) -> Any:  # recorded: callers such as the Doctor swallow the error
            spawned.append(args[:1])
            raise AssertionError(f"spawned {args[:1]}")

        with _home() as (home, client, _):
            client.get(f"{API}/v2/repos")  # warm any lazily created state before the snapshot
            before = _snapshot(home)
            memo.clear()
            proj.clear_doctor_memo()
            with mock.patch.object(subprocess, "Popen", side_effect=refuse), \
                    mock.patch.object(os, "posix_spawn", side_effect=refuse), \
                    mock.patch.object(os, "fork", side_effect=refuse):
                for path in ("/v2/repos", f"/v2/repos/{SLUG}", f"/v2/repos/{SLUG}/harness", "/v2/policy"):
                    self.assertEqual(client.get(API + path).status_code, 200, path)
            self.assertEqual(spawned, [])
            self.assertEqual(_snapshot(home), before)
            self.assertFalse((home / "marks").exists() and any((home / "marks").iterdir()))

    def test_host_paths_in_any_field_are_redacted_on_every_route(self):
        with _home() as (home, client, repo):
            manifest_path = repo / ".factonio" / "harness.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["hooks"][0]["command"] = "pytest --rootdir=file:///home/u/r file:~/x"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            store = config.repos_store_path().parent / "harness_approvals.json"
            granted = {"hooks": ["make /Users/u/x"]}  # a consistent grant: its commands reproduce its digest
            store.write_text(json.dumps({"approvals": {f"repo:{SLUG}": {
                "digest": proj.approval.commands_digest(granted), "commands": granted, "approved_at": "~/when",
                "actor": "/home/u/actor"}}}), encoding="utf-8")
            _patch_entry(repo="/home/u/r", host="~/h", default_branch=f"{home}/b", models={"build": "/home/u/m"})
            doc = {"auxiliary": {"factonio_verify": {"provider": "openrouter", "model": f"file://{home}/aux"}},
                   "plugins": {"entries": {"factonio": {"settings": {"verify_panel": ["/home/u/panel"]}}}}}
            (home / "config.yaml").write_text(json.dumps(doc), encoding="utf-8")
            responses = [client.get(API + p) for p in
                         ("/v2/repos", f"/v2/repos/{SLUG}", f"/v2/repos/{SLUG}/harness", "/v2/policy")]
            for res in responses:
                self.assertEqual(res.status_code, 200, res.text)
                for leak in (str(home), str(repo), "/home/", "/Users/", "~/", "file:"):
                    self.assertNotIn(leak, res.text)
            detail, harness, policy = (r.json() for r in responses[1:])
            self.assertEqual((detail["repo"], detail["host"], detail["default_branch"]), ("<path>", "<path>", "<path>/b"))
            self.assertEqual((detail["models"]["build"]["value"], detail["models"]["verify"]["inherited"]),
                             ("<path>", "<path>"))
            self.assertEqual(policy["phase_models"]["verify"]["value"], "<path>")
            self.assertEqual((harness["approved_by"], harness["approved_at"]), ("<path>", "<path>"))
            self.assertIn("pytest <path> <path>", harness["commands"])
            self.assertEqual(harness["removed_commands"], ["make <path>"])

    def test_barrier_term_and_host_paths_are_scrubbed_everywhere(self):
        with _home() as (home, client, repo):
            manifest_path = repo / ".factonio" / "harness.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["hooks"][0]["command"] = f"pytest {repo}/tests/holdout_cases --cache {home}/x"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            _patch_entry(merge_method=f"{home}/evil", default_rigor="Holdout-ish", url=f"file://{repo}")
            _write_settings(home, {"default_merge_method": "/home/u/m", "design_provider": "holdout"})
            texts = [client.get(API + p).text for p in
                     ("/v2/repos", f"/v2/repos/{SLUG}", f"/v2/repos/{SLUG}/harness", "/v2/policy")]
            for text in texts:
                self.assertNotIn("holdout", text.lower())
                for leak in (str(home), str(repo), "/home/", "file://"):
                    self.assertNotIn(leak, text)
            repo_view = json.loads(texts[1])
            self.assertEqual(repo_view["merge_method"]["source"], "invalid")
            self.assertEqual(repo_view["url"], None)


# --- trace export (OTLP) ------------------------------------------------------------------------------------------

HEADER_ENV = dict.fromkeys(("OTEL_EXPORTER_OTLP_TRACES_HEADERS", "OTEL_EXPORTER_OTLP_HEADERS"), "")
SECRET = "s3cr3t-token-value"


class TestTelemetryPolicy(unittest.TestCase):
    def _get(self, settings: dict[str, Any], env: dict[str, str] | None = None) -> tuple[dict[str, Any], str]:
        with _home() as (home, client, _), mock.patch.dict(os.environ, {**HEADER_ENV, **(env or {})}):
            _write_settings(home, settings)
            res = client.get(f"{API}/v2/policy")
            self.assertEqual(res.status_code, 200, res.text)
            self.assertFalse((config.repos_store_path().parent / "traces").exists())
            return res.json()["telemetry"], res.text

    def test_default_is_off_with_no_sinks(self):
        telemetry, _ = self._get({})
        self.assertEqual(telemetry, {
            "otlp_export": {"value": None, "inherited": "off", "effective": "off", "source": "default"},
            "otlp_endpoint": {"value": None, "effective": None, "source": "default"},
            "file_sink": "default", "sinks": [], "auth_header_env": list(HEADER_ENV), "auth_headers_configured": 0,
            "warnings": []})

    def test_configured_modes_serve_their_effective_sinks(self):
        endpoint = {"otlp_endpoint": "https://collector.example.com:4318/otel"}
        cases = {"file": (["file"], "default"), "http": (["http"], "default"), "both": (["file", "http"], "custom")}
        for mode, (sinks, file_sink) in cases.items():
            with self.subTest(mode=mode):
                path = {"otlp_file_path": "/var/tmp/custom-traces.jsonl"} if file_sink == "custom" else {}
                telemetry, text = self._get({"otlp_export": mode, **endpoint, **path})
                self.assertEqual(telemetry["otlp_export"],
                                 {"value": mode, "inherited": "off", "effective": mode, "source": "global"})
                self.assertEqual(telemetry["otlp_endpoint"], {
                    "value": "https://collector.example.com:4318/otel",
                    "effective": "https://collector.example.com:4318/otel/v1/traces", "source": "global"})
                self.assertEqual((telemetry["sinks"], telemetry["file_sink"], telemetry["warnings"]),
                                 (sinks, file_sink, []))
                self.assertNotIn("custom-traces", text)
                self.assertNotIn("factory-traces", text)

    def test_invalid_values_fail_closed_without_echoing_them(self):
        bad = "https://user:hunter2@collector.example.com/?q=1"
        telemetry, text = self._get({"otlp_export": "everything", "otlp_endpoint": bad, "otlp_file_path": "rel/x"})
        self.assertEqual(telemetry["otlp_export"],
                         {"value": None, "inherited": "off", "effective": "off", "source": "invalid"})
        self.assertEqual(telemetry["otlp_endpoint"], {"value": None, "effective": None, "source": "invalid"})
        self.assertEqual((telemetry["file_sink"], telemetry["sinks"], len(telemetry["warnings"])), ("invalid", [], 3))
        for leak in ("hunter2", "everything", "rel/x", "collector.example.com"):
            self.assertNotIn(leak, text)
        http, _ = self._get({"otlp_export": "both", "otlp_endpoint": bad})
        self.assertEqual((http["sinks"], http["otlp_endpoint"]["source"]), (["file"], "invalid"))
        missing, _ = self._get({"otlp_export": "http"})
        self.assertEqual((missing["sinks"], missing["warnings"]),
                         ([], ["otlp_export needs otlp_endpoint for HTTP trace export"]))

    def test_tilde_file_path_is_expanded_shell_side_and_never_served(self):
        env = {"HOME": "/srv/home-qq7"}
        telemetry, text = self._get({"otlp_export": "file", "otlp_file_path": "~/factonio-traces.jsonl"}, env)
        self.assertEqual((telemetry["file_sink"], telemetry["sinks"], telemetry["warnings"]), ("custom", ["file"], []))
        for leak in ("home-qq7", "factonio-traces", "~/"):
            self.assertNotIn(leak, text)
        for unresolvable in ("~nosuchuser-qq7/t.jsonl", "~\x00x/t.jsonl"):
            with self.subTest(path=unresolvable):
                bad, text = self._get({"otlp_export": "file", "otlp_file_path": unresolvable}, env)
                self.assertEqual((bad["file_sink"], bad["sinks"], len(bad["warnings"])), ("invalid", [], 1))
                self.assertNotIn("nosuchuser", text)

    def test_env_auth_headers_are_counted_never_served(self):
        env = {"OTEL_EXPORTER_OTLP_TRACES_HEADERS": f"Authorization=Bearer%20{SECRET},X-Tenant=tenant-qq7",
               "OTEL_EXPORTER_OTLP_HEADERS": f"authorization=generic-{SECRET},X-Org=org-zz9,content-type=text/plain"}
        telemetry, text = self._get({"otlp_export": "file"}, env)
        self.assertEqual(telemetry["auth_headers_configured"], 3)  # traces wins per key; reserved header dropped
        for leak in (SECRET, "Bearer", "tenant-qq7", "X-Tenant", "X-Org", "org-zz9", "content-type", "text/plain"):
            self.assertNotIn(leak, text)
        with mock.patch.dict(os.environ, {**HEADER_ENV, "OTEL_EXPORTER_OTLP_HEADERS": "k=v"}):
            self.assertEqual(proj.telemetry_policy({}, os.environ)["auth_headers_configured"], 1)

    def test_header_env_changes_are_not_hidden_by_the_policy_memo(self):
        with _home() as (_, client, _):
            counts = []
            for value in ("", "a=1", "a=1,b=2"):
                with mock.patch.dict(os.environ, {**HEADER_ENV, "OTEL_EXPORTER_OTLP_HEADERS": value}):
                    counts.append(client.get(f"{API}/v2/policy").json()["telemetry"]["auth_headers_configured"])
            self.assertEqual(counts, [0, 1, 2])

    def test_reading_telemetry_writes_nothing_and_opens_no_socket(self):
        with _home() as (home, client, _), mock.patch.dict(os.environ, HEADER_ENV):
            _write_settings(home, {"otlp_export": "both", "otlp_endpoint": "http://127.0.0.1:9/"})
            client.get(f"{API}/v2/repos")  # warm any lazily created state before the snapshot
            before = _snapshot(home)
            memo.clear()
            with mock.patch("socket.socket", side_effect=AssertionError("socket opened")) as sock:
                self.assertEqual(proj.load_policy(PLUGIN_ROOT)["telemetry"]["sinks"], ["file", "http"])
            sock.assert_not_called()
            self.assertEqual(_snapshot(home), before)
            self.assertFalse((config.repos_store_path().parent / "traces").exists())


HINTS = ("Up to 64 letters, digits and _, starting with a letter. Names may not differ only by case.",
         "Slot names are unique: up to 64 letters, digits, dots, underscores, colons or hyphens.")


def break_resource_store(kind: str) -> None:
    """Make `resources.db` exist yet be unusable: ``corrupt`` bytes, a ``directory``, an ``unreadable`` file, a
    ``symlink`` (to a readable store), a set-up store that lost its slots table (``no_slots_table``) or one a
    ``newer_version`` wrote."""
    from factonio.harness.runtime_parts.resource_store import SCHEMA_VERSION, _connect, resources_db_path

    path = resources_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind in ("no_slots_table", "newer_version"):
        with closing(_connect()) as conn:
            conn.execute("DROP TABLE slots" if kind == "no_slots_table" else f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    elif kind == "directory":
        path.mkdir()
    elif kind == "symlink":
        sqlite3.connect(path.parent / "real.db").close()
        path.symlink_to(path.parent / "real.db")
    else:
        path.write_bytes(b"broken" * 100 if kind == "corrupt" else b"")
        if kind == "unreadable":
            path.chmod(0)


ANY_REVISION = "0" * 64  # well formed, of no configuration
STORE_BREAKS = ("corrupt", "directory", "unreadable", "symlink", "no_slots_table", "newer_version")


def resource_store_rows() -> list[dict[str, Any]]:
    from factonio.harness.runtime_parts.resource_store import live_rows

    return live_rows()


class TestSharedResources(unittest.TestCase):
    """`GET /v2/policy` ``resources`` (owner capacity plus live use from `resources.db`), the `GET /v2/resources` board
    and `PUT /v2/resources` (server-decided removal previews; removed busy slots always drain)."""

    @staticmethod
    def _put(client: Any, body: Any) -> Any:
        return client.put(f"{API}/v2/resources", json=body)

    def _save(self, client: Any, resources: Any, **more: Any) -> Any:
        """A confirmed replacement with the revision of its own fresh preview."""
        return self._put(client, {"resources": resources, **more, "confirmed": True,
                                  "revision": self._revision(client, resources)})

    def _revision(self, client: Any, resources: Any) -> str:
        preview = self._put(client, {"resources": resources, "confirmed": False})
        self.assertEqual(preview.status_code, 200, preview.text)
        return preview.json()["confirm"]["revision"]

    @staticmethod
    def _hold(claims: dict[str, int], caps: dict[str, tuple[str, ...]], hook: str = "e2e") -> Any:
        from factonio.harness.runtime_parts.resource_store import Reservation

        held = Reservation(claims, hook, "web")
        if held.poll(lambda: caps) is not None:
            raise AssertionError("slot not granted")
        return held

    def test_policy_serves_configured_resources_with_live_use(self):
        with _home() as (home, client, _):
            policy = client.get(f"{API}/v2/policy").json()["resources"]
            self.assertEqual(policy, {"tab": False, "name_hint": HINTS[0], "slot_hint": HINTS[1], "max_slots": 4096,
                                      "items": [], "error": None})
            _write_settings(home, {"resources": {"browser": 1, "port": ["10001", "10002"]}})
            client.get(f"{API}/v2/policy")  # warm any lazily created state before the snapshot
            held = self._hold({"port": 1}, {"port": ("10001", "10002")})
            rows = resource_store_rows()
            before = {k: v for k, v in _snapshot(home).items() if "resources.db" not in k}
            items = client.get(f"{API}/v2/policy").json()["resources"]["items"]
            self.assertEqual({k: v for k, v in _snapshot(home).items() if "resources.db" not in k}, before)
            self.assertEqual(resource_store_rows(), rows)  # a read changes no slot row
            held.close()
            self.assertEqual(items, [{"name": "browser", "slots": ["0"], "in_use": 0, "queued": 0, "busy": [], "retiring": [],
                                      "configured": True},
                                     {"name": "port", "slots": ["10001", "10002"], "in_use": 1, "queued": 0,
                                      "busy": ["10001"], "retiring": [], "configured": True}])
            _write_settings(home, {"resources": {"browser": 0}})
            broken = client.get(f"{API}/v2/policy").json()["resources"]
            self.assertEqual(broken["items"], [])
            self.assertIn("settings.resources.browser", broken["error"])

    def test_put_saves_validated_resources_and_keeps_unrelated_settings(self):
        from factonio.config.config import resolve_host_resources

        with _home() as (home, client, _):
            _write_settings(home, {"stale_heartbeat_minutes": 30})
            res = self._save(client, {"browser": ["0"], "port": ["10001", "10002"]})
            self.assertEqual(res.status_code, 200, res.text)
            body = res.json()
            self.assertEqual((body["ok"], body["confirm"], "stopping" in body), (True, None, False))
            self.assertEqual([(i["name"], i["slots"]) for i in body["resources"]["items"]],
                             [("browser", ["0"]), ("port", ["10001", "10002"])])
            self.assertEqual(resolve_host_resources(), {"browser": ("0",), "port": ("10001", "10002")})
            settings = config.load_settings(use_root=True)
            self.assertEqual((settings["resources"], settings["stale_heartbeat_minutes"]),
                             ({"browser": 1, "port": ["10001", "10002"]}, 30))
            self.assertEqual(self._save(client, {}).json()["resources"]["items"], [])

    def test_put_refuses_bad_or_worker_requests_without_writing(self):
        with _home() as (home, client, _):
            _write_settings(home, {"resources": {"browser": 1}})
            before = (home / "config.yaml").read_bytes()
            for body in ({"resources": {"browser": ["0"]}}, {"resources": {"browser": ["0"]}, "confirmed": "yes"},
                         {"resources": {"browser": []}, "confirmed": True}, {"resources": {"bad name": ["0"]}, "confirmed": True},
                         {"resources": {"gpu": 1, "GPU": 1}, "confirmed": True}, {"resources": None, "confirmed": True},
                         {"resources": {"port": ["a,b"]}, "confirmed": True}, {"resources": {"b": ["0"]}, "confirmed": True,
                                                                               "extra": 1},
                         {"confirmed": True}, [1], {"tab": "yes", "confirmed": True}, {"tab": True, "stop": True, "confirmed": True},
                         {"resources": {"b": ["0"]}, "tab": 1, "confirmed": True}, {"resources": {"b": 1}, "stop": True,
                                                                                     "confirmed": True}):
                if isinstance(body, dict) and body.get("confirmed") is True and "resources" in body:
                    body = {**body, "revision": ANY_REVISION}  # refused for its own fault, not a missing revision
                with self.subTest(body=body):
                    res = self._put(client, body)
                    self.assertEqual((res.status_code, res.json()["detail"]["code"]), (422, "invalid_request"), res.text)
            res = client.put(f"{API}/v2/resources?x=1", json={"tab": True, "confirmed": True})
            self.assertEqual(res.status_code, 422)
            with mock.patch.object(config, "is_worker_profile", return_value=True):
                res = self._put(client, {"resources": {"browser": ["0", "1"]}, "revision": ANY_REVISION, "confirmed": True})
            self.assertEqual((res.status_code, res.json()["detail"]["code"]), (403, "forbidden"))
            self.assertEqual((home / "config.yaml").read_bytes(), before)

    def test_put_refuses_every_worker_origin_before_touching_settings(self):
        with _home() as (home, client, _):
            _write_settings(home, {"resources": {"browser": 1}})
            before = (home / "config.yaml").read_bytes()
            for kind in WORKER_ORIGINS:
                with self.subTest(origin=kind), worker_origin(kind), \
                        mock.patch.object(config, "read_plugin_settings_strict", side_effect=AssertionError("read")):
                    res = self._put(client, {"resources": {"browser": ["0", "1"]}, "tab": True, "revision": ANY_REVISION,
                                             "confirmed": True})
                    self.assertEqual((res.status_code, res.json()["detail"]["code"]), (403, "forbidden"), res.text)
            self.assertEqual((home / "config.yaml").read_bytes(), before)
            res = self._save(client, {"browser": ["0", "1"]})
            self.assertEqual(res.status_code, 200, res.text)
            self.assertEqual(config.load_settings(use_root=True)["resources"], {"browser": 2})

    def test_put_sets_the_resources_tab_alone_or_with_resources_in_one_write(self):
        with _home() as (home, client, _):
            _write_settings(home, {"resources": {"browser": 1}})
            res = self._put(client, {"tab": True, "confirmed": True})
            self.assertEqual(res.status_code, 200, res.text)
            self.assertTrue(res.json()["resources"]["tab"])
            self.assertEqual(config.load_settings(use_root=True)["resources"], {"browser": 1})
            res = self._save(client, {"gpu": 2}, tab=False)
            self.assertEqual((res.json()["resources"]["tab"], [i["name"] for i in res.json()["resources"]["items"]]),
                             (False, ["gpu"]))
            self.assertIs(config.load_settings(use_root=True)["resources_tab"], False)

    def test_a_preview_names_only_the_busy_labels_this_edit_removes_and_they_drain(self):
        with _home() as (home, client, _):
            _write_settings(home, {"resources": {"browser": 2}})
            caps = {"browser": ("0", "1"), "port": ("4107",)}
            first, second = self._hold({"browser": 1}, caps, "a"), self._hold({"browser": 1}, caps, "b")
            draining = self._hold({"port": 1}, caps, "c")  # a port retired before this edit
            try:
                before = (home / "config.yaml").read_bytes()
                rows = resource_store_rows()
                preview = self._put(client, {"resources": {"browser": 1}, "confirmed": False}).json()
                self.assertEqual((preview["ok"], preview["confirm"]["affected"]),
                                 (False, [{"name": "browser", "labels": ["1"]}]))
                self.assertEqual((home / "config.yaml").read_bytes(), before)
                res = self._put(client, {"resources": {"browser": 1}, "stop": True, "confirmed": True})
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (422, "invalid_request"))
                self.assertEqual((home / "config.yaml").read_bytes(), before)  # Stop now is not part of this API
                res = self._save(client, {"browser": 1})
                self.assertEqual((res.status_code, sorted(res.json())), (200, ["confirm", "ok", "resources"]), res.text)
                self.assertEqual(resource_store_rows(), rows)  # every holder keeps running: removal always drains
                browser = res.json()["resources"]["items"][0]
                self.assertEqual((browser["slots"], browser["in_use"], browser["busy"], browser["retiring"]),
                                 (["0"], 2, ["0", "1"], ["1"]))
                board = client.get(f"{API}/v2/resources").json()["items"]
                self.assertEqual([(i["name"], [s["label"] for s in i["retiring"]], i["in_use"]) for i in board],
                                 [("browser", ["1"], 2), ("port", ["4107"], 1)])
            finally:
                for held in (first, second, draining):
                    held.close()

    def test_a_removed_resource_still_draining_is_shown_but_never_configured_capacity(self):
        with _home() as (home, client, _):
            _write_settings(home, {"resources": {"browser": 1, "port": ["4107"]}})
            draining = self._hold({"port": 1}, {"port": ("4107",)})
            try:
                res = self._save(client, {"browser": 1})
                items = {i["name"]: i for i in res.json()["resources"]["items"]}
                self.assertEqual((items["port"]["configured"], items["port"]["slots"], items["port"]["busy"]),
                                 (False, [], ["4107"]))
                self.assertTrue(items["browser"]["configured"])
                # the editable capacity (configured items only) round-trips; the draining port is never resubmitted
                capacity = {i["name"]: i["slots"] for i in items.values() if i["configured"]}
                res = self._save(client, {**capacity, "gpu": 1})
                self.assertEqual(res.status_code, 200, res.text)
                self.assertEqual(config.load_settings(use_root=True)["resources"], {"browser": 1, "gpu": 1})
            finally:
                draining.close()

    def test_a_confirmed_replacement_previewed_over_another_list_conflicts_and_writes_nothing(self):
        start = {"browser": 2, "port": ["10001", "10002"]}
        reduce, grow = {**start, "browser": 1}, {**start, "browser": 3}
        for edited in ({**start, "gpu": 1}, {"browser": 2}, {**start, "browser": 4}, {**start, "port": ["10002", "10001"]}, {}):
            for wanted, more in ((reduce, {}), (grow, {}), (grow, {"tab": True})):
                with self.subTest(edited=edited, wanted=wanted, more=more), _home() as (home, client, _):
                    _write_settings(home, {"resources": start})
                    caps = {"browser": ("0", "1")}
                    held = [self._hold({"browser": 1}, caps, hook) for hook in ("a", "b")]
                    try:
                        preview = self._put(client, {"resources": wanted, "confirmed": False}).json()["confirm"]
                        self.assertEqual(preview["affected"], [{"name": "browser", "labels": ["1"]}] if wanted is reduce else [])
                        self.assertEqual(self._save(client, edited).status_code, 200)  # another session, unseen by this one
                        before = (home / "config.yaml").read_bytes()
                        res = self._put(client, {"resources": wanted, **more, "revision": preview["revision"], "confirmed": True})
                        self.assertEqual((res.status_code, res.json()["detail"]["code"]), (409, "conflict"), res.text)
                        self.assertIn("Nothing was saved", res.json()["detail"]["message"])
                        self.assertEqual((home / "config.yaml").read_bytes(), before)  # the newer list, and the tab, survive
                        self.assertEqual(self._save(client, wanted, **more).status_code, 200)  # after a fresh preview
                    finally:
                        for hold in held:
                            hold.close()

    def test_live_use_other_settings_and_equal_spellings_keep_a_preview_valid_and_a_repeat_adds_nothing(self):
        with _home() as (home, client, _):
            _write_settings(home, {"resources": {"browser": 2}})
            wanted = {"browser": 2, "gpu": 1}
            revision = self._revision(client, wanted)
            held = self._hold({"browser": 1}, {"browser": ("0", "1")})  # only its use changed since the preview
            try:
                self.assertEqual(self._put(client, {"tab": True, "confirmed": True}).status_code, 200)  # the tab saves alone
                _write_settings(home, {"resources": {"browser": ["0", "1"]}, "resources_tab": True, "stale_heartbeat_minutes": 30})
                body = {"resources": wanted, "revision": revision, "confirmed": True}
                for _ in range(2):  # the repeat asks for the list already in force: it replaces nothing
                    res = self._put(client, body)
                    self.assertEqual(res.status_code, 200, res.text)
                    settings = config.load_settings(use_root=True)
                    self.assertEqual((settings["resources"], settings["resources_tab"], settings["stale_heartbeat_minutes"]),
                                     (wanted, True, 30))
                self.assertEqual(self._save(client, {"browser": 2}).status_code, 200)
                before = (home / "config.yaml").read_bytes()
                revision = self._revision(client, {})
                self.assertEqual(self._save(client, wanted).status_code, 200)
                self.assertEqual(self._put(client, {"resources": {}, "revision": revision, "confirmed": True}).status_code, 409)
                self.assertEqual(self._save(client, {"browser": 2}).status_code, 200)
                self.assertEqual((home / "config.yaml").read_bytes(), before)
            finally:
                held.close()

    def test_a_confirmed_replacement_never_goes_without_its_previews_revision(self):
        with _home() as (home, client, _):
            _write_settings(home, {"resources": {"browser": 1}})
            revision = self._revision(client, {"browser": 2})
            before = (home / "config.yaml").read_bytes()
            bodies: list[dict[str, Any]] = [{"resources": {"browser": 2}, "confirmed": True},
                                            {"resources": {"browser": 1}, "confirmed": True},  # even one that changes nothing
                                            {"resources": {"browser": 2}, "tab": True, "confirmed": True},
                                            {"resources": {"browser": 2}, "revision": revision, "confirmed": False},
                                            {"tab": True, "revision": revision, "confirmed": True}]
            bodies += [{"resources": {"browser": 2}, "revision": bad, "confirmed": True}
                       for bad in (None, "", " ", True, 1, [revision], {}, revision[:-1], revision.upper() + "A", revision + "\n")]
            for body in bodies:
                with self.subTest(body=body):
                    res = self._put(client, body)
                    self.assertEqual((res.status_code, res.json()["detail"]["code"]), (422, "invalid_request"), res.text)
                    self.assertEqual((home / "config.yaml").read_bytes(), before)
            res = self._put(client, {"resources": {"browser": 2}, "revision": ANY_REVISION, "confirmed": True})
            self.assertEqual((res.status_code, (home / "config.yaml").read_bytes()), (409, before))
            res = self._put(client, {"resources": {"browser": 2}, "revision": revision, "confirmed": True})
            self.assertEqual(res.status_code, 200, res.text)

    def test_an_invalid_setting_is_replaced_only_over_the_value_previewed(self):
        with _home() as (home, client, _):
            _write_settings(home, {"resources": {"browser": 0}})
            for wanted in ({"browser": 1}, {}):  # an invalid setting is not the empty list
                revision = self._revision(client, wanted)
                _write_settings(home, {"resources": {"browser": -1}})
                res = self._put(client, {"resources": wanted, "revision": revision, "confirmed": True})
                self.assertEqual((res.status_code, config.load_settings(use_root=True)["resources"]), (409, {"browser": -1}))
                self.assertEqual(self._save(client, wanted).status_code, 200)
                _write_settings(home, {"resources": {"browser": 0}})
            held = self._hold({"browser": 1}, {"browser": ("0",)})
            try:  # a preview and a read of the invalid setting serve the same: its error and no items, whoever holds what
                served = client.get(f"{API}/v2/policy").json()["resources"]
                preview = self._put(client, {"resources": {"browser": 1}, "confirmed": False}).json()["resources"]
                self.assertEqual((preview, preview["items"], preview["error"] is None), (served, [], False))
                _write_settings(home, {"resources": {}})  # control: a valid empty list still shows what drains
                items = self._put(client, {"resources": {}, "confirmed": False}).json()["resources"]["items"]
                self.assertEqual([(i["name"], i["retiring"]) for i in items], [("browser", ["0"])])
            finally:
                held.close()

    def test_the_board_names_the_store_it_cannot_read(self):
        with _home() as (home, client, _):
            _write_settings(home, {"resources": {"browser": 1}})
            config.repos_store_path().write_text("{not json", encoding="utf-8")
            res = client.get(f"{API}/v2/resources")
            self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"))
            self.assertIn("repos.json", res.json()["detail"]["message"])
            self.assertNotIn("resources.db", res.text)
            self.assertNotIn(str(home), res.text)

    def test_at_most_4096_slots_per_resource_numbered_or_named_and_more_is_refused_whole(self):
        names = [f"n{i}" for i in range(4097)]
        with _home() as (home, client, _):
            _write_settings(home, {"resources": {"browser": 1}, "stale_heartbeat_minutes": 30})
            before = (home / "config.yaml").read_bytes()
            for bad in (4097, 1_000_000_000, 10 ** 30, names):
                for confirmed in (False, True):
                    with self.subTest(bad=str(bad)[:12], confirmed=confirmed):
                        bound = {"revision": ANY_REVISION} if confirmed else {}
                        res = self._put(client, {"resources": {"browser": 1, "pool": bad}, **bound, "confirmed": confirmed})
                        self.assertEqual((res.status_code, res.json()["detail"]["message"]),
                                         (422, "settings.resources.pool has too many slots: at most 4096 per resource"))
                        self.assertEqual((home / "config.yaml").read_bytes(), before)
            for wanted in (4096, names[:4096]):
                res = self._save(client, {"browser": 1, "pool": wanted})
                self.assertEqual(res.status_code, 200, res.text[:200])
                pool = res.json()["resources"]["items"][1]["slots"]
                self.assertEqual(pool, names[:4096] if isinstance(wanted, list) else [str(i) for i in range(4096)])
                self.assertEqual(config.load_settings(use_root=True)["resources"], {"browser": 1, "pool": wanted})
            _write_settings(home, {"resources": {"browser": 1, "pool": 10 ** 30}})  # by hand: an error on every read
            for path in ("policy", "resources"):
                body = client.get(f"{API}/v2/{path}").json()
                self.assertIn("at most 4096", (body["resources"] if path == "policy" else body)["error"])

    def test_every_write_checks_the_slot_store_first_and_a_refused_write_changes_nothing(self):
        for kind in STORE_BREAKS:
            with _home() as (home, client, _):
                _write_settings(home, {"resources": {"browser": 1}})
                break_resource_store(kind)
                before = (home / "config.yaml").read_bytes()
                self._refuse_every_write(home, client, before, kind)

    def _refuse_every_write(self, home: Path, client: Any, before: bytes, kind: str) -> None:
        for body in ({"resources": {"browser": 2}}, {"resources": {"browser": 1}}, {"resources": {}}, {"tab": True},
                     {"resources": {"browser": 2}, "tab": True}):
            for confirmed in (True, False):
                with self.subTest(kind=kind, body=body, confirmed=confirmed):
                    bound = {"revision": ANY_REVISION} if confirmed and "resources" in body else {}
                    res = self._put(client, {**body, **bound, "confirmed": confirmed})
                    self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"),
                                     res.text)
                    self.assertNotIn(str(home), res.text)
                    self.assertEqual((home / "config.yaml").read_bytes(), before)

    def test_an_unreadable_registry_refuses_before_the_write_and_a_saved_edit_is_never_called_unsaved(self):
        def corrupt_registry() -> None:
            config.repos_store_path().write_text("{not json", encoding="utf-8")

        for corrupt in (corrupt_registry, lambda: _write_registry({**_registry(), "zz-svc": ["corrupt-record"]})):
            with _home() as (home, client, _):
                _write_settings(home, {"resources": {"browser": 1}})
                good = _registry()
                corrupt()
                self._refuse_every_write(home, client, (home / "config.yaml").read_bytes(), "registry")
                _write_registry(good)  # the same edit saves once the registry is readable
                res = self._save(client, {"browser": 2})
                self.assertEqual((res.status_code, config.load_settings(use_root=True)["resources"]), (200, {"browser": 2}))

        real_save, real_lock, held = config.save_settings, config.settings_lock, []

        def save_then_break(write: Any) -> Any:
            saved = real_save(write)
            corrupt_registry()
            return saved

        @contextlib.contextmanager
        def lock_failing_on_release(path: Any = None) -> Any:
            outer = not held
            held.append(path)
            with real_lock(path):
                yield
            if outer:  # the nested hold of the write itself releases nothing
                raise OSError(5, "release failed")

        for after in (mock.patch.object(config, "save_settings", side_effect=save_then_break),
                      mock.patch.object(config, "settings_lock", lock_failing_on_release)):
            with self.subTest(after=after), _home() as (home, client, _):
                _write_settings(home, {"resources": {"browser": 1}})
                revision = self._revision(client, {"browser": 2})
                with after:
                    res = self._put(client, {"resources": {"browser": 2}, "tab": True, "revision": revision, "confirmed": True})
                self.assertEqual((res.status_code, res.json()["ok"]), (200, True), res.text)
                served = res.json()["resources"]
                self.assertEqual((served["tab"], [(i["name"], i["slots"]) for i in served["items"]]),
                                 (True, [("browser", ["0", "1"])]))
                self.assertEqual(config.read_plugin_settings_strict()["resources"], {"browser": 2})

    def test_a_failed_settings_write_is_a_safe_503_and_changes_nothing(self):
        with _home() as (home, client, _):
            _write_settings(home, {"resources": {"browser": 1}})
            revision = self._revision(client, {"browser": 2})
            before = (home / "config.yaml").read_bytes()
            failures = (mock.patch.object(config, "write_settings", side_effect=OSError(28, "No space left", str(home))),
                        mock.patch.object(config, "settings_lock", side_effect=PermissionError(13, "denied", str(home))))
            for failure in failures:
                for body in ({"resources": {"browser": 2}, "revision": revision, "confirmed": True}, {"tab": True, "confirmed": True}):
                    with self.subTest(failure=failure, body=body), failure:
                        res = self._put(client, body)
                    self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"),
                                     res.text)
                    self.assertTrue(res.json()["detail"]["message"].startswith("Nothing was saved"))
                    self.assertNotIn(str(home), res.text)
                    self.assertEqual((home / "config.yaml").read_bytes(), before)
            res = self._save(client, {"browser": 2})  # a retry once it works
            self.assertEqual((res.status_code, config.load_settings(use_root=True)["resources"]), (200, {"browser": 2}))

    def test_display_text_passes_the_public_redaction_and_identities_are_exact(self):
        from factonio.harness.runtime_parts.resource_store import Reservation

        with _home() as (home, client, _):
            label = "slot:" + "x" * 59  # 64 characters: the longest label, served unclipped
            _write_settings(home, {"resources": {"port": [label]}})
            held = Reservation({"port": 1}, f"{home}/hook", f"{home}/repo")
            waiter = Reservation({"port": 1}, "e2e\x1b[31m", "web")
            try:
                self.assertIsNone(held.poll(lambda: {"port": (label,)}))
                board_text = client.get(f"{API}/v2/resources").text
                policy_text = json.dumps(client.get(f"{API}/v2/policy").json()["resources"])
            finally:
                held.close()
                waiter.close()
            for text in (board_text, policy_text):
                self.assertNotIn(str(home), text)
                self.assertNotIn("\\u001b", text)
            item = json.loads(board_text)["items"][0]
            self.assertEqual((item["name"], item["slots"][0]["label"]), ("port", label))
            self.assertEqual((item["slots"][0]["holder"]["hook"], item["slots"][0]["holder"]["repo"]), ("[redacted]",) * 2)
            self.assertEqual(item["queue"][0]["hook"], "[redacted]")  # a terminal control withholds the line
            self.assertEqual(json.loads(policy_text)["items"][0]["busy"], [label])
            _write_settings(home, {"resources": {"port": [f"{home}/slot"]}})  # a path is no label: a setting error
            for resources in (client.get(f"{API}/v2/policy").json()["resources"], client.get(f"{API}/v2/resources").json()):
                self.assertEqual(resources["items"], [])
                self.assertIn("settings.resources.port", resources["error"])
                self.assertNotIn(str(home), json.dumps(resources))

    def test_board_serves_each_slot_holder_and_the_fifo_queue_with_card_titles(self):
        from factonio.harness.runtime_parts.resource_store import Reservation

        with _home() as (home, client, _):
            _write_settings(home, {"resources": {"browser": 1}, "resources_tab": True})
            with closing(sqlite3.connect(home / "kanban.db")) as conn:
                conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, status TEXT, tenant TEXT)")
                conn.execute("INSERT INTO tasks VALUES ('t_a', 'Build: checkout', 'running', 'ws-checkout')")
                conn.execute("INSERT INTO tasks VALUES ('t_p', ?, 'running', 'ws-p')", (f"Build {home}/secret",))
                conn.commit()
            self.assertEqual(client.get(f"{API}/v2/resources").json(), {"tab": True, "error": None, "items": [
                {"name": "browser", "slots": [{"label": "0", "holder": None}], "retiring": [], "queue": [], "in_use": 0,
                 "queued": 0}]})
            caps = lambda: {"browser": ("0",)}  # noqa: E731
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_a"}):
                holder = Reservation({"browser": 1}, "e2e", "web")
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_gone"}):
                waiter = Reservation({"browser": 1}, "e2e", "web")
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_p"}):
                private = Reservation({"browser": 1}, "e2e", "web")
            try:
                self.assertIsNone(holder.poll(caps))
                self.assertIsNotNone(waiter.poll(caps))
                text = client.get(f"{API}/v2/resources").text
                board = json.loads(text)["items"][0]
            finally:
                for claim in (holder, waiter, private):
                    claim.close()
            self.assertNotIn(str(home), text)  # a Card title naming a host path is withheld (served_text)
            held = board["slots"][0]["holder"]
            self.assertEqual({k: held[k] for k in ("card_id", "title", "workstream", "hook", "repo")},
                             {"card_id": "t_a", "title": "Build: checkout", "workstream": "ws-checkout", "hook": "e2e",
                              "repo": "web"})
            self.assertEqual([(q["card_id"], q["title"], q["workstream"], q["needed"]) for q in board["queue"]],
                             [("t_gone", "", "", 1), ("t_p", "[redacted]", "ws-p", 1)])

    def test_an_unusable_store_is_unavailable_not_idle(self):
        from factonio.harness.runtime_parts.resource_store import ResourceStoreError, Reservation, live_rows, plugin_dir

        for kind in STORE_BREAKS:
            with self.subTest(kind=kind), _home() as (home, client, _):
                _write_settings(home, {"resources": {"browser": 1}})
                break_resource_store(kind)
                res = client.get(f"{API}/v2/resources")
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"))
                self.assertNotIn(str(home), res.text)
                policy = client.get(f"{API}/v2/policy").json()["resources"]
                self.assertEqual(policy["items"], [])
                self.assertIn("unavailable", policy["error"])
                with self.assertRaises(ResourceStoreError):
                    live_rows()
                with self.assertRaises(ResourceStoreError):
                    Reservation({"browser": 1}, "e2e", "web")
                self.assertEqual(list((plugin_dir() / "resource-holds").glob("*.lock")), [])  # a failed claim leaves none
        for blank in (False, True):  # only an absent store, or one created but not set up yet, is idle
            with self.subTest(blank=blank), _home() as (home, client, _):
                _write_settings(home, {"resources": {"browser": 1}})
                if blank:
                    plugin_dir().mkdir(parents=True, exist_ok=True)
                    (plugin_dir() / "resources.db").write_bytes(b"")
                self.assertEqual(client.get(f"{API}/v2/resources").json()["items"][0]["slots"],
                                 [{"label": "0", "holder": None}])
                self.assertIsNone(client.get(f"{API}/v2/policy").json()["resources"]["error"])

    def test_a_store_that_loses_its_slots_table_under_a_live_holder_is_unavailable_not_idle(self):
        from factonio.harness.runtime_parts.resource_store import (ResourceStoreError, Reservation, live_rows,
                                                                   resources_db_path)

        with _home() as (home, client, _):
            _write_settings(home, {"resources": {"browser": 1}})
            held = self._hold({"browser": 1}, {"browser": ("0",)})
            try:
                slot = client.get(f"{API}/v2/resources").json()["items"][0]["slots"][0]
                self.assertEqual((slot["label"], slot["holder"]["hook"]), ("0", "e2e"))  # healthy control
                with closing(sqlite3.connect(resources_db_path())) as conn, conn:
                    conn.execute("DROP TABLE slots")
                    self.assertEqual(conn.execute("SELECT count(*) FROM requests WHERE acquired_at IS NOT NULL")
                                     .fetchone()[0], 1)  # the acquired request and its lock remain
                res = client.get(f"{API}/v2/resources")
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"))
                policy = client.get(f"{API}/v2/policy").json()["resources"]
                self.assertEqual((policy["items"], "unavailable" in policy["error"]), ([], True))
                with self.assertRaises(ResourceStoreError):
                    live_rows()
                with self.assertRaises(ResourceStoreError):  # no second grant of the held label
                    Reservation({"browser": 1}, "other", "web")
                before = (home / "config.yaml").read_bytes()
                res = self._put(client, {"resources": {"browser": 2}, "revision": ANY_REVISION, "confirmed": True})
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"))
                self.assertEqual((home / "config.yaml").read_bytes(), before)
            finally:
                held.close()

    def test_labels_and_names_are_exact_identities_through_every_read_and_write(self):
        longest, name = "a" * 64, "Port_" + "p" * 59
        with _home() as (home, client, _):
            _write_settings(home, {"resources": {"browser": 1, name: [longest, "4103", "x.y_z:9-1"]}})
            original = (home / "config.yaml").read_bytes()
            for label in ("a/b", "a" * 65):
                res = self._put(client, {"resources": {name: [label]}, "revision": ANY_REVISION, "confirmed": True})
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (422, "invalid_request"), res.text)
            res = self._put(client, {"resources": {"P" + "p" * 64: 1}, "revision": ANY_REVISION, "confirmed": True})  # 65 characters
            self.assertEqual(res.status_code, 422, res.text)
            self.assertEqual((home / "config.yaml").read_bytes(), original)
            held = self._hold({name: 1}, {name: (longest,)})
            try:
                # Desktop's edit of browser alone: every other configured item resubmitted as the policy served it
                items = client.get(f"{API}/v2/policy").json()["resources"]["items"]
                others = {i["name"]: i["slots"] for i in items if i["configured"] and i["name"] != "browser"}
                self.assertEqual(others, {name: [longest, "4103", "x.y_z:9-1"]})
                board = {i["name"]: i for i in client.get(f"{API}/v2/resources").json()["items"]}
                self.assertEqual([s["label"] for s in board[name]["slots"]], [longest, "4103", "x.y_z:9-1"])
                res = self._save(client, {**others, "browser": 2})
                self.assertEqual(res.status_code, 200, res.text)
                self.assertEqual(config.load_settings(use_root=True)["resources"],
                                 {"browser": 2, name: [longest, "4103", "x.y_z:9-1"]})
                served = {i["name"]: (i["slots"], i["busy"]) for i in res.json()["resources"]["items"]}
                self.assertEqual(served[name], ([longest, "4103", "x.y_z:9-1"], [longest]))
                preview = self._put(client, {"resources": {"browser": 2}, "confirmed": False}).json()
                self.assertEqual(preview["confirm"]["affected"], [{"name": name, "labels": [longest]}])
            finally:
                held.close()


if __name__ == "__main__":
    unittest.main()
