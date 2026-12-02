---
name: design
description: "Use inside a Factonio Phase 1b Design Kanban Card to produce UI/UX design specifications, static HTML previews, and screenshots via interactive Claude Design (/design) or pure-Hermes prototyping. Do not use for writing production code or opening pull requests."
license: MIT
---

# Factonio Design Phase (Phase 1b)

Produce an approved, binding UI/UX design specification (`DESIGN.md`), static HTML previews, and rendered screenshots before Build writes UI code.

## When to Use

- Preloaded on `[design]` Kanban Cards running under the `factonio` worker profile when a Workstream touches user-facing UI.
- Supports two execution modes set by the Card's `Design provider` field: `claude-design` (interactive Claude Code `/design` in a PTY) and `hermes` (pure-Hermes HTML/CSS prototyping with browser verification).
- Do not use to edit Repository production code, commit changes, or open pull requests.
- Full PTY hooks and commands, the `.design-brief.md` and `DESIGN.md` templates, the Drift & Slop Self-Audit checklist, the completion payload, and a worked example live in [references/design-reference.md](references/design-reference.md) (`skill_view(name="factonio:design", file_path="references/design-reference.md")`).

## Information Barrier

- Read only the target Repository files, `spec.md`, and the Design Brief on this Card.
- Never search for, open, or reference any `holdout/` directory. Keeping Holdouts out of Design and Build preserves independent Behavior Check.

## Core Principles

- **Code holds facts (target Repository first):** discover and obey the Repository's own design system, tokens, shared components, nearby screens, and conventions; fall back to the universal defaults below only where the Repository is silent. Cite Repository paths instead of copying raw values.
- **Flow before screens:** no layout, styling, or HTML until the user path is locked.
- **Reuse before invention:** extend what exists; compose anything new from shared primitives.
- **Restraint over decoration:** every element earns its place; nothing is added to "look rich".

## Procedure

### 1. Ground, Lock Flow, and Write Brief

1. Read `spec.md`, the existing UI files, tokens/CSS variables, shared components, and one nearby screen showing the same kind of object. Note hard platform constraints (no build step, public SDK only, theme variables, viewport widths, light/dark).
2. **Flow-First Gate:** before any screen, lock a plain-text `Flow` in `DESIGN.md`:
   - **Job:** "I want to … so that …" in the user's words.
   - **Who acts:** named role + how they discover they need to act.
   - **One home per entity:** details and main actions live together; other surfaces show a summary and link there.
   - **Text path:** `PLACE (entry) → what's shown → [Action] → where it leads / what changes`; no dead ends, no controls that do nothing.
   - **Shaping decisions:** 1–3 forks that change the flow, each with its chosen answer. No silent product guesses: if the Repository + `spec.md` cannot resolve one, mark it open and `kanban_block(kind="needs_input", ...)` with one focused question and a recommended option.
   - **Left out:** what was deliberately omitted.
   - Write `"Flow unchanged"` only when user paths do not change (e.g. a spacing or token fix).
3. **Reuse-First Component Decision Tree:** state what the content is first, then record for every touched UI piece the first step that fits:
   1. **Use as-is** an existing component or pattern.
   2. **Extend** the closest one when its limit is accidental.
   3. **Extract into shared** when a hand-built copy already exists (act at the 2nd copy).
   4. **Compose new in feature** from shared primitives; keep product nouns out of generic primitives.
   5. **Respect deliberate limits** the Repository's design rules state; never work around them.
   - **Stop Conditions:** no raw hardcoded colors/radii/spacing/fonts when Repository tokens exist; no local tweaked copies of shared components; no wrapper boxes solely for padding, borders, or shadows.
4. **Universal Interaction, Layout & Copy Rules:**
   - **Action emphasis:** at most one primary action visible per screen (and per open dialog); equal-importance supporting actions get equal emphasis; zero do-nothing controls.
   - **Click destination grammar:** new place → page; inspect a list item → detail or side panel (no Save/Create); short task ending in Save/Create → dialog; pick one option → dropdown/menu that applies immediately; expand/toggle → inline. Confirm only destructive or high-impact irreversible actions, naming the real consequence.
   - **Layout stability & spacing:** hover controls or state changes never shift neighbors; the gap between groups is visibly larger than the gap within a group; use the Repository's spacing scale.
   - **Saving model:** whole form → one Save; independent sections → save per section; instant toggles → save on change; never a Save per field.
   - **Typography & copy:** weight marks hierarchy only where size does not; keep a **Feature Word List** (one word per concept across screens, buttons, empty states, messages); minimum useful copy, never narrate the UI.
5. **Anti-Slop Guardrails** (unless the Repository's design system explicitly asks for them): no decorative pills/tags/badges or unrequested counters; no dividers where whitespace already separates, no bordered boxes only to group; no extra metadata, icons, or stacked shades to look rich; no italic emphasis, code-style path breadcrumbs, or numbered section headings (`01 / Overview`); no placeholder (`Lorem ipsum`) or repeated fixture names in previews.
6. **Brief propagation:** write `<design_dir>/.design-brief.md` embedding target screens, real data shapes, platform constraints, the locked Flow, Repository token/component paths, component decision constraints, interaction/copy rules, anti-slop guardrails, files not to touch, and "do not commit", so both providers enforce them.
7. **Binding `DESIGN.md` sections:** `Flow`, `Feature Word List`, `Component Decision Path`, `State Matrix` (`loading/pending`, `empty/no-results`, `error/validation`, `hover`, `focus-visible`, `active/pressed`, `selected/current`, `disabled/read-only`, `post-success`; `N/A` only with a concrete reason), `Acceptance Criteria -> Behavior Map` (testable by Build and both checks), and `Non-Goals`.

### 2. Run the Configured Design Provider

#### `claude-design` Provider (Interactive Claude Code `/design`)

Headless `claude -p` never designs, so drive an interactive Session in a PTY (exact hooks JSON and commands are in the reference):

1. Write `<design_dir>/.claude-hooks.json` (Stop/Notification → `<design_dir>/.claude-events`) and launch `claude --effort medium` (never `high`) with `background=true, pty=true`.
2. Drive prompts with `process_manage`, sending `"\r"` as a separate write: accept folder trust, then run `/design consent`. On a 403 or `/design-login` prompt, never guess credentials; `kanban_block(kind="needs_input", ...)` and exit cleanly.
3. Submit `/design Follow the brief in <design_dir>/.design-brief.md exactly. ...`, supervise via the events file with `kanban_heartbeat`, and escalate product ambiguity via `needs_input`.
4. Export `DESIGN.md`, previews, and assets into `<design_dir>`; capture the `claude.ai/artifact/<id>` URL.
5. Verify the transcript under `~/.claude/projects/` contains `<command-name>/design</command-name>` and `"entrypoint":"cli"`, then send `/exit` and confirm the process ended.

#### `hermes` Provider (Pure-Hermes Prototyping)

1. Author `<design_dir>/DESIGN.md` with every binding section from §1, plus layout hierarchy, typography, spacing, and tokens mapped to the Repository's theme variables.
2. Author self-contained static HTML previews (for example `<design_dir>/preview.html`) with realistic sample data, every State Matrix state, and light/dark toggles when applicable.

### 2b. Arena Judge Mode (Multi-Variant HTML Switcher)

When the Card is an `/arena` Design judge (`role=judge`, `target=design`):

1. Read every candidate design directory listed on the Card, still strictly without `holdout/` access.
2. Hand-graft canonical `<design_dir>/DESIGN.md` from the strongest candidate material, ending with `## Arena Synthesis`.
3. Emit ONE self-contained zero-build static `<design_dir>/preview.html` multi-variant switcher: pure HTML/CSS with inline vanilla JS, host theme tokens, and no external CDN, assets, or build step. It lets the reviewer toggle Candidate A / Candidate B / ... / Synthesis (labeled by slot and vendor) and a side-by-side comparison in a single view.
4. Verify every switcher state in `browser_exec` + `vision_analyze` (§3) and list `preview.html` in `preview_files`.

### 3. Verify Rendered Output

1. Render each preview in `browser_exec` at **desktop and narrow** widths, save PNGs into `<design_dir>/` (e.g. `preview-desktop.png`, `preview-narrow.png`), and inspect them with `vision_analyze`.
2. **Pre-Completion Drift & Slop Self-Audit:** judge the rendered screenshots, not the HTML source; a state counts as checked only when it was rendered. Check every State Matrix row, action emphasis, layout stability, clipping/contrast, Feature Word List consistency, and the anti-slop list. Keep screenshot observations separate from CSS hypotheses. Any failure → revise and re-render before `kanban_complete`.
3. Confirm `DESIGN.md` has every binding section and names each preview, screenshot, and token path.
4. Confirm `git status` in `<repo_path>` is clean (zero uncommitted edits left in the Repository).

### 3b. Frozen Visual Baselines and Formal Invariants

- **Approved previews become frozen baselines.** When the Repository declares a `visual_diff` hook in `.factonio/harness.json`, name in `DESIGN.md` which screenshots become its `baseline_paths` (`frozen_baseline: true`). Later Phases never regenerate them (`--update-snapshots`, `-u`, `UPDATE_SNAPSHOTS=1`) or loosen thresholds; `harness check` flags that as Gate Loosening. Changing a baseline needs a new Design round.
- **Formal specs:** when a design fixes a state machine a `formal_spec` hook models, record its `covers` globs and `bounds` in `DESIGN.md`; whoever re-proves the model sets `sync_commit`.

### 4. Complete the Card

Call `kanban_complete` with a concise `summary` and `metadata`: `phase: "design"`, `provider_used`, `design_dir`, `design_doc`, `artifact_url` (or null), `preview_files`, `screenshots` (desktop + narrow), `self_audit` (checked / not-checked states), and `approval_policy`. The full schema is in the reference.

## Error Handling

- **Claude CLI missing or unauthenticated in `claude-design` mode:** never fake artifacts; block with `needs_input` naming the prerequisite or recommending `design_provider: hermes`.
- **Interactive Session stalls (>15 min, no log progress):** send one lone `"\r"`; if still idle, exit, Retry once, then escalate via `needs_input`.
- **Unresolved shaping decision:** block with `needs_input` (one question + recommended option); never guess.
- **Rendered preview fails the self-audit:** revise before `kanban_complete`; never hand off unverified mockups.
