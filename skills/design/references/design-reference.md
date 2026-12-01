# Design Phase Reference (`factonio:design`)

Long-form companion to `skills/design/SKILL.md`. The skill holds the binding rules; this file holds templates, exact commands, the full self-audit checklist, the completion schema, and a worked example. Everything here is Repository-agnostic: always discover and obey the target Repository's own design system, tokens, components, and nearby screens first, and use these defaults only where the Repository is silent.

## Information Barrier Reminder

Design reads only the target Repository, `spec.md`, and the Design Brief on the Card. Never search for, open, or reference any `holdout/` directory, and never paste hidden-scenario content into `DESIGN.md`, `.design-brief.md`, previews, or completion metadata.

## `claude-design` PTY Procedure (Mode A)

Headless `claude -p` only manages `/design` access and never designs, so drive an interactive Claude Code Session inside a PTY.

1. Create `<design_dir>/.claude-hooks.json` so turn completion and prompts write to `<design_dir>/.claude-events`:
   ```json
   {
     "hooks": {
       "Stop": [{"hooks": [{"type": "command", "command": "echo stop >> \"<design_dir>/.claude-events\""}]}],
       "Notification": [{"hooks": [{"type": "command", "command": "echo notify >> \"<design_dir>/.claude-events\""}]}]
     }
   }
   ```
2. Launch Claude Code with `--effort medium` (never `high`, which multiplies round latency):
   ```text
   terminal(
     command="cd <repo_path> && claude --model claude-opus-5-5 --effort medium --settings <design_dir>/.claude-hooks.json --dangerously-skip-permissions",
     background=true,
     pty=true
   )
   ```
3. Step through prompts with `process_manage`, reading the log before each input and always sending `"\r"` as a separate write after typed text:
   - **Folder trust dialog:** send `"\u001b[B"` then `"\r"` if prompted.
   - **Design consent:** send `"/design consent"` then `"\r"`, and wait for access granted.
   - **Login required (403 or `/design-login`):** never guess credentials or ask for OAuth codes in chat. Call `kanban_block(kind="needs_input", reason="Claude Design requires interactive /design-login on this host; complete login and unblock.")` and exit cleanly.
4. Submit the design turn: send `"/design Follow the brief in <design_dir>/.design-brief.md exactly. Export DESIGN.md and self-contained static HTML previews into <design_dir>."` then `"\r"`.
5. Supervise via the events file: `: > <design_dir>/.claude-events` before each turn, wait up to 390s for non-empty output, call `kanban_heartbeat` on each wait, and inspect `process_manage(action="log")` on wake. Answer routine permission/read prompts; escalate product ambiguity via `kanban_block(kind="needs_input", reason=...)`.
6. Pull or export the design artifacts (`DESIGN.md`, static HTML previews, assets) into `<design_dir>` and capture the `claude.ai/artifact/<id>` URL.
7. Verify proof before accepting: the Session transcript under `~/.claude/projects/` contains `<command-name>/design</command-name>` and `"entrypoint":"cli"`.
8. Exit cleanly: send `"/exit"` then `"\r"` and poll until the process exits. Never leave a background Claude Session running.
9. Whatever the provider returns, `DESIGN.md` must still carry every binding section below; fill the gaps yourself before §3.

## `.design-brief.md` Template

```markdown
# Design Brief: <feature>

Do not commit this file or any file under <design_dir>. Do not edit repository files.

## Target screens
- <screen / surface and where it lives in the Repository>

## Real data shapes
- <entity: fields, typical lengths, empty / large cases, taken from the Repository or spec.md>

## Platform constraints
- <build step, SDK surface, theme variables, light/dark, viewport widths (desktop + narrow)>

## Locked Flow
<paste the Flow section from DESIGN.md: Job, Who acts, One home per entity, Text path, Shaping decisions, Left out>

## Repository design system (cite paths, do not copy raw values)
- Tokens: <path to tokens / CSS variables>
- Shared components: <paths>
- Nearby screen to match: <path>

## Component decision constraints
- Walk: use as-is -> extend -> extract into shared (2nd copy) -> compose new in feature -> respect deliberate limits.
- Stop: no raw colors/radii/spacing/fonts when tokens exist; no local tweaked copies; no wrapper boxes for padding/borders/shadows.

## Interaction, layout and copy rules
- At most one primary action visible per screen / open dialog; no do-nothing controls.
- Click destination grammar; confirm only destructive or high-impact irreversible actions.
- No layout shift on hover/state change; gap between groups > gap within groups; Repository spacing scale.
- Saving model: <whole form / per section / save on change>.
- Feature Word List: <concept -> word>.

## Anti-slop guardrails
- No decorative pills/badges or unrequested counters, redundant dividers or grouping boxes, extra metadata/icons/shades, italics, code-style breadcrumbs, numbered headings, Lorem ipsum, or repeated fixture names.

## Files not to touch
- <paths>
```

## Binding `DESIGN.md` Template

```markdown
# <Feature> Design

## Flow
- Job: I want to <goal> so that <outcome>.
- Who acts: <role>; discovers the need via <signal>.
- One home per entity: <entity> lives at <place>; <other surfaces> show a summary and link there.
- Text path:
  - <PLACE (entry)> → <what's shown> → [<Action>] → <where it leads / what changes>
- Shaping decisions:
  1. <fork> → <chosen answer> (or OPEN: <question>, recommended: <option>)
- Left out: <omitted element and why nobody would miss it>
(Or: "Flow unchanged" with one line on why user paths do not change.)

## Feature Word List
| Concept | Word used everywhere | Never say |
| --- | --- | --- |

## Component Decision Path
| UI piece | Content it shows | Decision (use as-is / extend / extract into shared / compose new in feature / respect deliberate limit) | Repository path |
| --- | --- | --- | --- |

## Layout, Typography and Tokens
- Hierarchy, spacing scale and token paths (cited, not copied).

## State Matrix
| State | Where | Rendered in preview | Notes / N/A reason |
| --- | --- | --- | --- |
| loading/pending | | | |
| empty/no-results | | | |
| error/validation | | | |
| hover | | | |
| focus-visible | | | |
| active/pressed | | | |
| selected/current | | | |
| disabled/read-only | | | |
| post-success | | | |

## Acceptance Criteria -> Behavior Map
| Acceptance criterion | Observable behavior | How to check (Build / Code Check / Behavior Check) |
| --- | --- | --- |

## Previews and Screenshots
- <preview.html>, <preview-desktop.png>, <preview-narrow.png>; frozen `visual_diff` baselines if any.

## Non-Goals
- <explicitly out of scope>
```

Mark a State Matrix row `N/A` only with a concrete reason (for example "list is never empty: created with one row"). An empty reason is a failed audit.

## Pre-Completion Drift & Slop Self-Audit Checklist

Run this against rendered **desktop and narrow** screenshots inspected with `vision_analyze`, never against HTML source alone. **Rendered = checked:** a state counts as checked only when you saw it rendered; a neighbouring state, the code, or a description does not count. List every not-checked state with the example it would need.

Record two separate lists so evidence and guesses never mix:
- **Screenshot observations:** what the image shows (element, state, viewport, actual vs expected).
- **CSS hypotheses:** suspected causes in the preview source, marked as hypotheses.

Checks:
1. **Flow:** walking the Text path in the previews reaches every destination; no dead ends; every control does something; summaries link to the entity's one home.
2. **State Matrix:** each of the 9 rows is rendered or has a concrete `N/A` reason.
3. **Action emphasis:** at most one primary action visible per screen / open dialog; supporting actions share equal emphasis.
4. **Click destinations:** pages, panels, dialogs, menus and inline toggles follow the destination grammar; confirmations only guard destructive or irreversible actions and name the consequence.
5. **Layout stability:** hover and state changes do not shift neighbours; between-group gaps are visibly larger than within-group gaps; nothing clips or overflows at narrow width.
6. **Tokens and components:** colors, radii, spacing and fonts come from the Repository's tokens; no local copies of shared components; no wrapper boxes for padding/borders/shadows.
7. **Copy:** one word per concept per the Feature Word List; no UI narration; no internal jargon or ids in user-facing text.
8. **Anti-slop:** no decorative pills/badges, unrequested counters, redundant dividers or grouping boxes, extra metadata/icons/shades, italics, code-style breadcrumbs, numbered headings, Lorem ipsum, or repeated fixture names.
9. **Contrast and themes:** legible in every theme the Repository supports.

Any failed check → revise the preview, re-render both viewports, and re-run the checklist before `kanban_complete`.

## `kanban_complete` Metadata Schema

```json
{
  "phase": "design",
  "provider_used": "claude-design",
  "design_dir": "<absolute path to design/>",
  "design_doc": "<absolute path to design/DESIGN.md>",
  "artifact_url": "https://claude.ai/artifact/<id-or-null>",
  "preview_files": ["<absolute path to design/preview.html>"],
  "screenshots": [
    "<absolute path to design/preview-desktop.png>",
    "<absolute path to design/preview-narrow.png>"
  ],
  "self_audit": {
    "viewports": ["desktop", "narrow"],
    "states_checked": ["loading/pending", "empty/no-results", "error/validation"],
    "states_not_checked": [],
    "na_states": {"post-success": "<concrete reason>"},
    "revisions": 1
  },
  "open_shaping_decisions": [],
  "approval_policy": "ask"
}
```

## Error Handling (Long Form)

- **Claude CLI missing or unauthenticated (`claude-design`):** never substitute fake artifacts. Block with `needs_input` naming the missing prerequisite, or recommend switching `design_provider` to `hermes`.
- **Interactive Session stalls (>15 minutes, no log progress):** send one lone `"\r"` to flush an unsubmitted prompt; if still idle, exit cleanly, Retry once, and escalate via `needs_input` if it stalls again.
- **Shaping decision cannot be resolved from the Repository + `spec.md`:** mark it `OPEN` in `DESIGN.md` and block with `needs_input` carrying one focused question and a recommended option. Do not design both branches silently.
- **Repository design system conflicts with a universal default:** the Repository wins; note the deviation under `Component Decision Path` or `Non-Goals`.
- **No Repository design system at all:** use the universal defaults, keep tokens as named CSS variables in the preview, and record them in `DESIGN.md` so Build can introduce them deliberately.
- **Self-audit fails:** revise and re-render; never hand off unverified mockups.
- **Repository left dirty:** design artifacts live only under `<design_dir>`; restore any accidental Repository edits before completing.

## Worked Example (Repository-Agnostic)

```text
Card: [design] Add archive action to the project list (provider: hermes, approval: ask)

1. Ground: read spec.md, the project list screen, the Repository's tokens file and its shared
   list-row and menu components; note light/dark themes and a 360px narrow width.
2. Flow:
   Job: I want to archive finished projects so that my list shows only active work.
   Who acts: project owner; notices finished projects cluttering the list.
   One home per entity: the project detail page holds archive/restore; the list row
   only offers archive from its overflow menu.
   Text path: Projects list → active projects → [Archive] (row menu) → row leaves the
   list, a "Project archived" notice offers [Undo] → Archived filter shows it.
   Shaping decisions: 1. Confirm before archive? No: it is reversible via Undo.
   Left out: bulk archive (no request for it).
3. Component Decision Path: row = use as-is; overflow menu = extend (accepts one more
   item); notice = use as-is; Archived filter = compose new in feature from the shared
   segmented control.
4. Brief: write <design_dir>/.design-brief.md with the Flow, token/component paths,
   rules, and guardrails.
5. Previews: preview.html renders default, hover, focus-visible, menu open, post-success
   notice, empty Archived filter, and error (archive failed) states with real-looking names.
6. Verify: render desktop + narrow in browser_exec, inspect with vision_analyze, run the
   self-audit; fix the notice overlapping the last row at narrow width; re-render.
7. Complete: kanban_complete with design_dir, preview_files, both screenshots, and
   self_audit listing every checked state.
```
