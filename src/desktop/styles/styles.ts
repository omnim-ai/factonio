import { WATERMARK_MASK } from './watermark.generated'

// The idle/empty states that carry the watermark (fc2:watermark); nested calm lines inside the no-session rail do not.
const IDLE = ':is(.fc2-calm[data-empty="inbox"], .fc2-calm[data-empty="workstreams"], .fc2-rail-empty, .fc2-rail-list > .fc2-rail-calm:last-child):not(.fc2-rail-empty *)'

export const STYLES = `
/* ===================================================================================================
   v2 design system (prefix fc2-). Host theme tokens + color-mix only. Type scale 11/12/13/15/18, 24px
   targets, shape glyphs that survive forced colours. Each surface keeps its rules inside its own
   "fc2:<surface>" section.
   =================================================================================================== */

/* == fc2:base == */
.fc2-page, .fc2-beacon-wrap, .fc2-root {
  --fc2-t11: 11px; --fc2-t12: 12px; --fc2-t13: 13px; --fc2-t15: 15px; --fc2-t18: 18px;
  --fc2-r1: 4px; --fc2-r2: 6px; --fc2-r3: 10px;
  --fc2-ease: cubic-bezier(.23, 1, .32, 1); --fc2-dur: 160ms;
  --fc2-fg-0: var(--ui-text-primary); --fc2-fg-1: var(--ui-text-secondary); --fc2-fg-2: color-mix(in srgb, var(--ui-text-primary) 70%, transparent);
  --fc2-bg-1: var(--ui-bg-elevated, transparent); --fc2-bg-2: var(--ui-row-hover-background); --fc2-sel: var(--ui-row-active-background);
  --fc2-line: var(--ui-stroke-secondary); --fc2-line-2: var(--ui-stroke-primary); --fc2-focus: var(--ui-accent);
  --fc2-ok: var(--ui-success, var(--ui-green, var(--ui-text-secondary)));
  --fc2-bad: var(--dt-destructive);
  --fc2-warn: var(--ui-warning, var(--ui-yellow, color-mix(in srgb, var(--dt-destructive) 55%, var(--ui-success))));
  --fc2-info: var(--ui-info, var(--ui-accent));
  /* Small accent text: the raw host accent reads below 4.5:1 on light surfaces, so light mixes it toward the text
     colour; dark keeps the raw accent. Borders, fills and focus rings keep the raw tones above. */
  --fc2-accent-text: light-dark(color-mix(in srgb, var(--ui-accent, var(--fc2-fg-0)) 60%, var(--fc2-fg-0)), var(--ui-accent, var(--fc2-fg-0)));
  --fc2-info-text: var(--ui-info, var(--fc2-accent-text));
  --fc2-muted: var(--ui-text-secondary);
  --fc2-tone: var(--fc2-muted); --fc2-ink: var(--fc2-muted);
}
:is(.fc2-badge, .fc2-tone, .fc2-spine-step, .fc2-note)[data-tone="ok"] { --fc2-tone: var(--fc2-ok); --fc2-ink: var(--fc2-ok); }
:is(.fc2-badge, .fc2-tone, .fc2-spine-step, .fc2-note)[data-tone="bad"] { --fc2-tone: var(--fc2-bad); --fc2-ink: var(--fc2-bad); }
:is(.fc2-badge, .fc2-tone, .fc2-spine-step, .fc2-note)[data-tone="warn"] { --fc2-tone: var(--fc2-warn); --fc2-ink: var(--fc2-warn); }
:is(.fc2-badge, .fc2-tone, .fc2-spine-step, .fc2-note)[data-tone="info"] { --fc2-tone: var(--fc2-info); --fc2-ink: var(--fc2-info-text); }
:is(.fc2-badge, .fc2-tone, .fc2-spine-step, .fc2-note)[data-tone="muted"] { --fc2-tone: var(--fc2-muted); --fc2-ink: var(--fc2-muted); }
.fc2-tone, .fc2-spine-step { display: inline-flex; align-items: center; color: color-mix(in srgb, var(--fc2-ink) 82%, var(--fc2-fg-0)); }
.fc2-sr-only { position: absolute; width: 1px; height: 1px; margin: -1px; padding: 0; overflow: hidden; clip-path: inset(50%); white-space: nowrap; border: 0; }
.fc2-mono, .fc2-cmd code { font-family: var(--dt-font-mono, ui-monospace, monospace); font-size: var(--fc2-t12); font-variant-ligatures: none; }
.fc2-g { width: 11px; height: 11px; flex: none; fill: currentColor; overflow: visible; }
.fc2-g .fc2-g-s { fill: none; stroke: currentColor; stroke-width: 1.6; stroke-linecap: round; }
/* Shift the theme's info hue toward cyan, keeping the mark distinct from green success and neutral disclosures. */
.fc2-g[data-glyph="running"] { --fc2-running: color-mix(in oklch, var(--ui-info, LinkText) 60%, var(--fc2-ok)); color: color-mix(in srgb, var(--fc2-running) 80%, var(--fc2-fg-0)); }
.fc2-chev { width: 14px; height: 14px; flex: none; fill: none; stroke: currentColor; stroke-width: 1.5; stroke-linecap: round; stroke-linejoin: round; transition: transform var(--fc2-dur) var(--fc2-ease); }
[aria-expanded="true"] > .fc2-chev { transform: rotate(90deg); }
.fc2-badge { display: inline-flex; align-items: center; gap: 4px; height: 20px; padding: 0 6px; flex: none; border: 1px solid color-mix(in srgb, var(--fc2-tone) 40%, transparent); border-radius: var(--fc2-r1); background: color-mix(in srgb, var(--fc2-tone) 12%, transparent); color: color-mix(in srgb, var(--fc2-ink) 82%, var(--fc2-fg-0)); font-size: var(--fc2-t11); font-weight: 500; line-height: 16px; white-space: nowrap; }
.fc2-badge--md { height: 24px; padding: 0 8px; font-size: var(--fc2-t12); }
.fc2-spine { display: inline-flex; align-items: center; gap: 3px; flex: none; }
.fc2-btn { display: inline-flex; align-items: center; justify-content: center; gap: 6px; min-height: 28px; min-width: 28px; padding: 3px 10px; flex: none; border: 1px solid var(--fc2-line-2); border-radius: var(--fc2-r2); background: var(--fc2-bg-1); color: var(--fc2-fg-0); font: inherit; font-size: var(--fc2-t13); font-weight: 500; line-height: 20px; white-space: nowrap; cursor: pointer; user-select: none; transition: background-color var(--fc2-dur) var(--fc2-ease), border-color var(--fc2-dur) var(--fc2-ease); }
.fc2-btn:hover:not(:disabled) { background: var(--fc2-bg-2); }
.fc2-btn:is(:disabled, [aria-disabled="true"]) { opacity: .55; cursor: default; }
.fc2-btn--pri { background: var(--fc2-fg-0); border-color: var(--fc2-fg-0); color: var(--ui-bg-chrome, var(--ui-chat-surface-background)); }
.fc2-btn--pri:hover:not(:disabled) { background: var(--fc2-fg-0); opacity: .9; }
.fc2-btn--sm { min-height: 24px; min-width: 24px; padding: 1px 8px; font-size: var(--fc2-t12); line-height: 16px; }
.fc2-btn--ghost { border-color: transparent; background: none; }
:is(.fc2-btn, .fc2-tab, .fc2-seg-btn, .fc2-disc-btn, .fc2-beacon, .fc2-in):focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: 2px; }
.fc2-hold { position: relative; overflow: hidden; touch-action: none; }
.fc2-hold::before { content: ""; position: absolute; inset: 0; background: currentColor; opacity: .2; transform: scaleX(0); transform-origin: left; pointer-events: none; }
.fc2-hold[data-holding="true"]::before { transform: scaleX(1); transition: transform 1000ms linear; }
.fc2-field { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.fc2-label { font-size: var(--fc2-t12); font-weight: 500; line-height: 16px; color: var(--fc2-fg-1); }
.fc2-req { font-weight: 400; color: var(--fc2-fg-2); }
.fc2-in { min-height: 30px; max-width: 100%; padding: 4px 8px; border: 1px solid var(--fc2-line-2); border-radius: var(--fc2-r2); background: var(--ui-chat-surface-background); color: var(--fc2-fg-0); font: inherit; font-size: var(--fc2-t13); line-height: 20px; }
textarea.fc2-in { width: 100%; min-height: 64px; resize: vertical; }
.fc2-in[aria-invalid="true"] { border: 2px solid var(--fc2-bad); padding: 3px 7px; }
.fc2-help { font-size: var(--fc2-t12); line-height: 16px; color: var(--fc2-fg-2); }
.fc2-err { display: flex; align-items: center; gap: 4px; margin: 0; font-size: var(--fc2-t12); line-height: 16px; color: color-mix(in srgb, var(--fc2-bad) 72%, var(--fc2-fg-0)); }
.fc2-seg { display: inline-flex; gap: 2px; padding: 2px; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r2); background: var(--fc2-bg-1); }
.fc2-seg-btn { display: inline-flex; align-items: center; gap: 6px; min-height: 24px; min-width: 24px; padding: 0 8px; border: 0; border-radius: var(--fc2-r1); background: none; color: var(--fc2-fg-2); font: inherit; font-size: var(--fc2-t12); font-weight: 500; line-height: 16px; white-space: nowrap; cursor: pointer; }
.fc2-seg-btn:hover { color: var(--fc2-fg-0); }
.fc2-seg-btn[aria-pressed="true"] { background: var(--fc2-sel); color: var(--fc2-fg-0); }
.fc2-seg-n { font-variant-numeric: tabular-nums; color: var(--fc2-fg-2); }
.fc2-disc-btn { display: inline-flex; align-items: center; gap: 6px; min-height: 24px; padding: 0 4px; border: 0; border-radius: var(--fc2-r1); background: none; color: inherit; font: inherit; cursor: pointer; }
.fc2-disc-btn:hover { background: var(--fc2-bg-2); }
.fc2-disc-body { padding: 6px 0 0 20px; }
.fc2-state { padding: 32px 16px; text-align: center; color: var(--fc2-fg-1); font-size: var(--fc2-t13); }
.fc2-state[data-state="error"] .fc2-state-msg { color: color-mix(in srgb, var(--fc2-bad) 72%, var(--fc2-fg-0)); }
.fc2-state-msg { margin: 0 0 4px; font-weight: 500; }
.fc2-empty { color: var(--fc2-fg-1); }
.fc2-note { margin: 0 0 8px; padding: 6px 12px; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r2); background: var(--fc2-bg-2); color: var(--fc2-fg-1); font-size: var(--fc2-t12); line-height: 16px; }
.fc2-kv { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 4px 16px; margin: 0; }
.fc2-kv dt { color: var(--fc2-fg-2); }
.fc2-kv dd { margin: 0; min-width: 0; overflow-wrap: anywhere; }
.fc2-cmd { display: inline-flex; align-items: center; gap: 8px; max-width: 100%; padding: 2px 2px 2px 8px; border: 1px solid var(--fc2-line-2); border-radius: var(--fc2-r2); background: var(--ui-chat-surface-background); }
.fc2-cmd code { overflow-x: auto; white-space: nowrap; }
.fc2-act { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; min-width: 0; max-width: 100%; }
.fc2-act .fc2-btn { max-width: 100%; white-space: normal; text-align: left; }
.fc2-confirm { gap: 10px; padding: 10px 12px; border: 1px solid var(--fc2-line-2); border-radius: var(--fc2-r2); background: var(--fc2-bg-1); }
.fc2-act-row { display: flex; flex-wrap: wrap; gap: 8px; }
.fc2-act-consequence { margin: 0; color: var(--fc2-fg-0); overflow-wrap: anywhere; }
/* A countersign's review: its full target, then the untimed typed alternative under the hold. */
.fc2-act-target { display: flex; flex-direction: column; gap: 4px; margin: 0; font-size: var(--fc2-t12); line-height: 16px; }
.fc2-act-target > div { display: flex; flex-wrap: wrap; gap: 0 8px; }
.fc2-act-target dt { flex: 0 0 72px; color: var(--fc2-fg-2); }
.fc2-act-target dd { flex: 1 1 140px; min-width: 0; margin: 0; overflow-wrap: anywhere; }
.fc2-act-typed { min-width: 0; font-size: var(--fc2-t12); line-height: 16px; }
.fc2-act-typed-body { display: flex; flex-direction: column; align-items: flex-start; gap: 8px; padding-top: 6px; }
.fc2-confirm .fc2-field { align-self: stretch; }
.fc2-confirm .fc2-hold { -webkit-user-select: none; -webkit-touch-callout: none; }
/* A recorded decision in place of its offer; focusable by script only, when its own control held the focus. */
.fc2-receipt { border-radius: var(--fc2-r1); }
.fc2-receipt:focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: 2px; }
.fc2-receipt-line { margin: 0; font-size: var(--fc2-t12); line-height: 16px; color: var(--fc2-fg-1); overflow-wrap: anywhere; }
.fc2-receipt-line[data-tone="warn"] { color: var(--fc2-fg-0); font-weight: 500; }
.fc2-act-reason { margin: 0; font-size: var(--fc2-t12); line-height: 16px; color: var(--fc2-fg-1); }
/* One hover / press vocabulary: colour only, nothing moves. :not(:disabled) outranks the later per-row :hover. */
:is(.fc2-disc-btn, .fc2-seg-btn, .fc2-rws-toggle, .fc2-rws-menu-item, .fc2-led-main, .fc2-tab) { transition: background-color var(--fc2-dur) var(--fc2-ease), color var(--fc2-dur) var(--fc2-ease); }
.fc2-btn:active:not(:disabled) { background: var(--fc2-sel); }
.fc2-btn--pri:active:not(:disabled) { background: var(--fc2-fg-0); opacity: .82; }
:is(.fc2-pick, .fc2-unit-row, .fc2-urow, .fc2-sp-row, .fc2-item-head, .fc2-nav-row, .fc2-led-main, .fc2-rws-toggle, .fc2-disc-btn, .fc2-step, .fc2-rws-menu-item):active:not(:disabled) { background: var(--fc2-sel); }

/* == fc2:shell == */
.fc2-page { height: 100%; overflow: auto; scrollbar-gutter: stable; background: var(--ui-chat-surface-background); color: var(--fc2-fg-0); font-size: var(--fc2-t13); line-height: 1.45; }
.fc2-wrap { max-width: 1320px; margin: 0 auto; padding: 20px 28px 48px; container-type: inline-size; }
.fc2-page-head { margin-bottom: 14px; }
.fc2-title { margin: 0; font-size: var(--fc2-t18); font-weight: 600; line-height: 24px; letter-spacing: -.012em; }
.fc2-sub { margin: 2px 0 0; font-size: var(--fc2-t13); color: var(--fc2-fg-1); }
.fc2-tabs { display: flex; gap: 2px; margin-top: 12px; border-bottom: 1px solid var(--fc2-line); overflow-x: auto; }
.fc2-tab { position: relative; display: inline-flex; align-items: center; gap: 6px; min-height: 36px; padding: 0 10px; flex: none; border: 0; background: none; color: var(--fc2-fg-2); font: inherit; font-size: var(--fc2-t13); font-weight: 500; line-height: 20px; white-space: nowrap; cursor: pointer; }
.fc2-tab:hover { color: var(--fc2-fg-0); }
.fc2-tab[aria-selected="true"] { color: var(--fc2-fg-0); font-weight: 600; }
.fc2-tab[aria-selected="true"]::after { content: ""; position: absolute; left: 8px; right: 8px; bottom: 0; height: 2px; background: var(--fc2-fg-0); }
.fc2-tab:focus-visible { outline-offset: -2px; }
.fc2-tab-n { display: inline-flex; align-items: center; height: 18px; padding: 0 5px; border-radius: var(--fc2-r1); background: color-mix(in srgb, var(--fc2-warn) 16%, transparent); color: color-mix(in srgb, var(--fc2-warn) 60%, var(--fc2-fg-0)); font-size: var(--fc2-t11); font-variant-numeric: tabular-nums; }
.fc2-panel { padding-top: 4px; }
/* Ledger, Insights and Settings keep their 992 px measure on the shared left edge; the tab strip never moves. */
.fc2-panel:not([data-tab="work"], [data-tab="resources"]) { max-width: 992px; }
@container (max-width: 640px) { .fc2-wrap { padding: 16px 16px 40px; } }
@container (max-width: 680px) { .fc2-tab { padding: 0 6px; } }

/* == fc2:beacon == */
.fc2-beacon-wrap { display: inline-flex; align-items: center; }
.fc2-beacon { display: inline-flex; align-items: center; gap: 6px; min-height: 24px; padding: 0 8px; border: 1px solid transparent; border-radius: var(--fc2-r1); background: none; color: var(--fc2-fg-0); font: inherit; font-size: var(--fc2-t12); font-weight: 500; line-height: 16px; white-space: nowrap; font-variant-numeric: tabular-nums; cursor: pointer; transition: background-color var(--fc2-dur) var(--fc2-ease); }
.fc2-beacon:hover { background: var(--fc2-bg-2); }
.fc2-beacon[data-state="loading"], .fc2-beacon[data-state="unsupported"], .fc2-beacon-part[data-muted="true"] { color: var(--fc2-fg-2); }
.fc2-beacon[data-state="error"] { color: color-mix(in srgb, var(--fc2-warn) 60%, var(--fc2-fg-0)); }
.fc2-beacon-part { display: inline-flex; align-items: center; gap: 6px; }
.fc2-sep { color: var(--fc2-fg-2); }
.fc2-beacon[aria-expanded="true"] { background: var(--fc2-bg-2); }
.fc2-pop { position: fixed; right: 8px; bottom: 38px; z-index: 40; display: flex; flex-direction: column; width: min(420px, calc(100vw - 16px)); max-height: min(560px, calc(100vh - 120px)); overflow: auto; padding: 4px; border: 1px solid var(--fc2-line-2); border-radius: var(--fc2-r3); background: var(--ui-bg-elevated, var(--ui-chat-surface-background)); color: var(--fc2-fg-0); font-size: var(--fc2-t13); line-height: 20px; text-align: left; white-space: normal; box-shadow: 0 18px 48px light-dark(color-mix(in srgb, var(--ui-text-primary) 26%, transparent), color-mix(in srgb, var(--ui-bg-sidebar, var(--ui-bg-chrome)) 68%, transparent)); }
.fc2-pop:focus { outline: none; }
.fc2-pop-head { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 12px; padding: 8px; }
.fc2-pop-title { margin: 0; font-size: var(--fc2-t15); font-weight: 600; line-height: 20px; }
.fc2-pop-head .fc2-pop-sub { flex: 1 1 auto; }
.fc2-pop-h { margin: 0; padding: 10px 8px 2px; color: var(--fc2-fg-2); font-size: var(--fc2-t12); font-weight: 600; line-height: 16px; }
.fc2-pop-list { margin: 0; padding: 0; list-style: none; }
.fc2-pop-row { align-items: flex-start; }
.fc2-pop-text { display: flex; flex-direction: column; min-width: 0; flex: 1 1 auto; }
.fc2-pop-sub { color: var(--fc2-fg-2); font-size: var(--fc2-t12); line-height: 16px; overflow-wrap: anywhere; }
.fc2-pop-more { margin: 0; padding: 4px 8px 8px; }
/* A long served context (a block reason) stays two lines; the sidebar item has the full text. */
.fc2-pop-row .fc2-pop-sub { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; }
/* A popover title wraps to two lines instead of ending in an ellipsis. */
.fc2-pop-row .fc2-nav-title { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; white-space: normal; overflow-wrap: anywhere; }
.fc2-pop-row > .fc2-tone { margin-top: 5px; }
.fc2-pop-row > .fc2-spine { margin-top: 5px; }
.fc2-pop .fc2-state { padding: 16px 8px; }

/* == fc2:inbox == */
.fc2-view-head { margin: 8px 0 16px; }
.fc2-view-title { margin: 0; font-size: var(--fc2-t15); font-weight: 600; line-height: 20px; text-wrap: balance; }
.fc2-link { display: inline-flex; align-items: center; min-height: 24px; padding: 0; border: 0; background: none; color: var(--fc2-accent-text); font: inherit; font-weight: 500; text-align: left; text-decoration: underline; text-decoration-color: color-mix(in srgb, currentColor 40%, transparent); text-underline-offset: 3px; cursor: pointer; }
.fc2-link:hover { text-decoration-color: currentColor; }
.fc2-link:focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: 2px; border-radius: var(--fc2-r1); }
.fc2-chip { display: inline-flex; align-items: center; height: 20px; padding: 0 6px; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r1); background: var(--fc2-bg-1); color: var(--fc2-fg-1); font-size: var(--fc2-t11); line-height: 16px; white-space: nowrap; }
.fc2-chip-time { font-size: var(--fc2-t11); line-height: 20px; color: var(--fc2-fg-2); }
.fc2-sec { margin-top: 24px; }
.fc2-sec:first-child { margin-top: 0; }
.fc2-sec-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 8px; margin: 0 0 8px; font-size: var(--fc2-t13); font-weight: 600; line-height: 20px; }
.fc2-sec-head h3 { margin: 0; font-size: inherit; }
.fc2-sec-note { font-size: var(--fc2-t12); font-weight: 400; color: var(--fc2-fg-2); }
.fc2-calm { padding: 20px 16px; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); }
.fc2-calm-title { margin: 0 0 4px; font-size: var(--fc2-t13); font-weight: 600; color: var(--fc2-fg-0); }
.fc2-items { display: flex; flex-direction: column; gap: 8px; margin: 0; padding: 0; list-style: none; }
.fc2-item { padding: 4px; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); }
.fc2-item[data-needs="true"] { border-color: color-mix(in srgb, var(--fc2-warn) 35%, var(--fc2-line)); }
.fc2-item-main { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 0 16px; align-items: start; }
.fc2-item-head { display: flex; align-items: flex-start; gap: 10px; width: 100%; min-height: 32px; padding: 6px 8px; border: 0; border-radius: var(--fc2-r2); background: none; color: inherit; font: inherit; text-align: left; cursor: pointer; transition: background-color var(--fc2-dur) var(--fc2-ease); }
.fc2-item-head:hover { background: var(--fc2-bg-2); }
.fc2-item-head:focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: -2px; }
.fc2-item-head > .fc2-tone { margin-top: 4px; }
.fc2-item-head > .fc2-chev { margin-top: 3px; color: var(--fc2-fg-2); }
.fc2-item-text { flex: 1 1 auto; min-width: 0; }
.fc2-item-title { display: block; font-size: var(--fc2-t13); font-weight: 600; line-height: 20px; }
.fc2-item-sub, .fc2-item-ctx { display: block; font-size: var(--fc2-t13); line-height: 20px; color: var(--fc2-fg-1); text-wrap: pretty; }
.fc2-item-ctx { font-size: var(--fc2-t12); line-height: 16px; color: var(--fc2-fg-2); overflow-wrap: anywhere; }
.fc2-item-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; padding: 0 8px 6px 37px; }
.fc2-item-act { display: flex; flex-direction: column; align-items: flex-end; gap: 6px; max-width: 400px; padding: 6px 8px; }
.fc2-item-body { display: flex; flex-direction: column; gap: 12px; margin: 4px 4px 0; padding: 12px 8px 8px 33px; border-top: 1px solid var(--fc2-line); font-size: var(--fc2-t13); }
.fc2-item-context { margin: 0; color: var(--fc2-fg-1); text-wrap: pretty; overflow-wrap: anywhere; }
/* A rejection's review and round, over what failed. */
.fc2-item-review { display: block; color: var(--fc2-fg-1); font-weight: 600; overflow-wrap: anywhere; }
.fc2-links { display: flex; flex-wrap: wrap; gap: 4px 16px; }
/* The one filled action of a page detail: the first served action of the selected needs-you item. */
:is(.fc2-item-act, .fc2-acts)[data-emphasis="primary"] > .fc2-act:first-child:not(.fc2-confirm) .fc2-btn:is([data-action="run"], [data-action="hold"], [data-action="open-confirm"]) { background: var(--fc2-fg-0); border-color: var(--fc2-fg-0); color: var(--ui-bg-chrome, var(--ui-chat-surface-background)); }
:is(.fc2-item-act, .fc2-acts)[data-emphasis="primary"] > .fc2-act:first-child:not(.fc2-confirm) .fc2-btn:is([data-action="run"], [data-action="hold"], [data-action="open-confirm"]):hover:not(:disabled) { background: var(--fc2-fg-0); opacity: .9; }
:is(.fc2-item-act, .fc2-acts)[data-emphasis="primary"] .fc2-hold::before { opacity: .28; }
/* Why an item is maintenance, not a blocker: the served lane_reason. */
.fc2-lane-reason { display: flex; align-items: flex-start; gap: 8px; margin: 0; color: var(--fc2-fg-1); text-wrap: pretty; }
.fc2-lane-reason > .fc2-tone { margin-top: 4px; }
@container (max-width: 640px) {
  .fc2-item-main { grid-template-columns: minmax(0, 1fr); }
  .fc2-item-act { align-items: flex-start; max-width: none; padding-left: 37px; }
}

/* == fc2:intervention == The shared intervention card (Work tab detail, Inspector owner action block): every served
   text wraps in full at any width (no ellipsis, clamp or horizontal scroll); at most one filled button. */
.fc2-iv { display: flex; flex-direction: column; gap: 20px; min-width: 0; font-size: var(--fc2-t13); }
.fc2-iv :is(p, ul, ol, dl, h2, h3) { margin: 0; }
.fc2-iv :is(ul, ol) { padding: 0; list-style: none; }
.fc2-iv > * { max-width: 72ch; }
.fc2-iv-head { display: flex; flex-direction: column; gap: 4px; }
.fc2-iv-headline { font-size: var(--fc2-t15); font-weight: 600; line-height: 20px; text-wrap: balance; overflow-wrap: anywhere; }
.fc2-iv-meta { color: var(--fc2-fg-2); font-size: var(--fc2-t12); line-height: 16px; overflow-wrap: anywhere; text-wrap: pretty; }
.fc2-iv-lead { display: flex; flex-wrap: wrap; align-items: center; gap: 0 12px; color: var(--fc2-fg-1); font-size: var(--fc2-t12); line-height: 16px; }
.fc2-iv-lead .fc2-link { min-height: 24px; font-size: var(--fc2-t12); font-weight: 400; }
.fc2-iv-lead > span { display: inline-flex; align-items: center; min-height: 24px; }
.fc2-iv .fc2-link { min-width: 0; max-width: 100%; overflow-wrap: anywhere; }
.fc2-iv-sec { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.fc2-iv-text { color: var(--fc2-fg-0); text-wrap: pretty; overflow-wrap: anywhere; }
.fc2-iv-text strong { font-weight: 600; }
.fc2-iv-pre { white-space: pre-wrap; }
.fc2-iv-opts { display: flex; flex-direction: column; gap: 10px; }
.fc2-iv-opt { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.fc2-iv-opt-h { display: flex; flex-wrap: wrap; align-items: center; gap: 2px 8px; font-weight: 600; overflow-wrap: anywhere; }
.fc2-iv-rec { color: var(--fc2-fg-1); font-size: var(--fc2-t12); font-weight: 400; line-height: 16px; }
.fc2-iv-opt-c { color: var(--fc2-fg-1); text-wrap: pretty; overflow-wrap: anywhere; }
.fc2-iv-state { display: flex; align-items: flex-start; gap: 8px; color: var(--fc2-fg-0); font-weight: 500; overflow-wrap: anywhere; }
.fc2-iv-state > .fc2-tone { height: 20px; }
.fc2-iv-files { display: flex; flex-wrap: wrap; align-items: baseline; gap: 2px 12px; padding-left: 19px; color: var(--fc2-fg-1); }
/* A served file name: verbatim text, spaces kept, isolated from its neighbours; a format character shows as a marker. */
.fc2-iv-file { padding: 0 4px; border-radius: var(--fc2-r1); background: var(--fc2-bg-2); white-space: pre-wrap; overflow-wrap: anywhere; unicode-bidi: plaintext; }
.fc2-iv-mark { margin: 0 1px; padding: 0 3px; border: 1px solid var(--fc2-line-2); border-radius: var(--fc2-r1); color: var(--fc2-fg-1); font-size: var(--fc2-t11); unicode-bidi: isolate; }
.fc2-iv .fc2-kv { align-items: baseline; }
.fc2-iv .fc2-kv dd { overflow-wrap: anywhere; }
.fc2-iv-act { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; min-width: 0; }
/* One column, every button as wide as the widest (never wider than the card); a long label wraps inside its button. */
.fc2-iv-resp { display: grid; grid-template-columns: minmax(0, 1fr); gap: 8px; width: fit-content; max-width: 100%; min-width: 0; }
.fc2-iv-resp .fc2-btn { min-width: 0; white-space: normal; overflow-wrap: anywhere; text-wrap: balance; }
.fc2-iv-act > p { margin: 0; }
.fc2-iv-status:empty { display: none; }
.fc2-iv .fc2-item-act { align-items: flex-start; max-width: none; padding: 0; }
.fc2-iv .fc2-act .fc2-btn { white-space: normal; overflow-wrap: anywhere; }
.fc2-iv-more { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.fc2-iv-more .fc2-disc-btn { margin-left: -4px; color: var(--fc2-fg-1); font-size: var(--fc2-t12); font-weight: 500; }
.fc2-iv-more .fc2-disc-body:not([hidden]) { display: flex; flex-direction: column; gap: 8px; padding: 4px 0 10px 16px; }
.fc2-iv .fc2-state { padding: 4px 0; text-align: left; font-size: var(--fc2-t12); }
.fc2-iv .fc2-note { margin: 0; text-wrap: pretty; overflow-wrap: anywhere; }
/* The worker's own words: the report block with the UI font; in full up to 70% of the window height, then it scrolls. */
.fc2-report.fc2-report--prose { max-height: 70vh; font-family: inherit; font-size: var(--fc2-t13); line-height: 20px; }
.fc2-iv-rows { display: flex; flex-direction: column; gap: 8px; }
.fc2-iv-row { display: flex; flex-direction: column; gap: 2px; min-width: 0; overflow-wrap: anywhere; }
.fc2-iv-row > .fc2-help { margin: 0; }
.fc2-iv-prior { display: flex; flex-direction: column; gap: 6px; padding-left: 10px; border-left: 2px solid var(--fc2-line); }
.fc2-iv-prior > :is(.fc2-iv-opt-c, .fc2-help, .fc2-iv-row) { padding-left: 19px; }
.fc2-iv-prior > .fc2-link { align-self: flex-start; margin-left: 19px; }
.fc2-insp-act > .fc2-iv { align-self: stretch; }
.fc2-wa-work { display: flex; flex-direction: column; gap: 4px; color: var(--fc2-fg-1); text-wrap: pretty; overflow-wrap: anywhere; }
.fc2-wa-work:empty { display: none; }
.fc2-wa-work > [data-part="goal"] { color: var(--fc2-fg-0); }
.fc2-wa { display: flex; flex-direction: column; gap: 10px; min-width: 0; }
.fc2-wa-list { border-block: 1px solid var(--fc2-line); }
.fc2-wa-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; padding: 14px 0; }
.fc2-wa-row + .fc2-wa-row { border-top: 1px solid var(--fc2-line); }
.fc2-wa-copy { display: flex; flex: 1 1 200px; flex-direction: column; gap: 2px; min-width: 0; }
.fc2-wa-row .fc2-iv-rec { color: var(--fc2-accent-text); font-weight: 500; }
.fc2-wa-send { min-height: 36px; border-radius: 6px; }
.fc2-wa-row .fc2-wa-send { border-color: color-mix(in srgb, var(--ui-accent, var(--fc2-line-2)) 70%, var(--fc2-line)); color: var(--fc2-accent-text); }
.fc2-wa-icon { width: 14px; height: 14px; flex: none; fill: none; stroke: currentColor; stroke-width: 1.5; stroke-linejoin: round; }
.fc2-wa-busy:empty { display: none; }
.fc2-wa-end { display: flex; flex-direction: column; align-items: flex-start; gap: 10px; padding-top: 16px; border-top: 1px solid var(--fc2-line); overflow-wrap: anywhere; }
.fc2-wa-end strong { font-weight: 600; }
.fc2-wa-end:focus { outline: none; }
.fc2-wa-end:focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: 4px; }
@media (forced-colors: active) { .fc2-iv-prior, .fc2-iv-mark { border-color: CanvasText; } }

/* == fc2:workstreams == */
.fc2-filters { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; margin-bottom: 12px; }
.fc2-field--inline { flex-direction: row; align-items: center; gap: 8px; }
.fc2-spacer { margin-left: auto; }
.fc2-ws-list { display: flex; flex-direction: column; gap: 8px; }
.fc2-ws { padding: 4px; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); }
.fc2-ws-head { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; padding: 6px 8px; }
.fc2-ws-title { flex: 1 1 280px; min-width: 0; margin: 0; font-size: var(--fc2-t13); font-weight: 600; line-height: 20px; text-wrap: balance; }
.fc2-ws-title .fc2-link { color: var(--fc2-fg-0); font-weight: 600; text-decoration: none; }
.fc2-ws-title .fc2-link:hover { text-decoration: underline; }
.fc2-ws-meta { font-size: var(--fc2-t12); color: var(--fc2-fg-2); }
.fc2-ws-pad { margin: 0; padding: 0 8px 8px; }
.fc2-audit-link { color: var(--fc2-fg-2); font-weight: 400; }
.fc2-ws > .fc2-audit-link { margin: 0 8px 6px; }
.fc2-units { display: flex; flex-direction: column; margin: 0; padding: 0; list-style: none; }
.fc2-unit-row { position: relative; display: flex; align-items: center; gap: 10px; box-sizing: border-box; width: 100%; min-height: 32px; padding: 4px 8px; border-top: 1px solid var(--fc2-line); font-size: var(--fc2-t13); cursor: pointer; transition: background-color var(--fc2-dur) var(--fc2-ease); }
.fc2-unit-row:hover { background: var(--fc2-bg-2); }
.fc2-unit-title { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fc2-unit-state { flex: none; font-size: var(--fc2-t12); color: var(--fc2-fg-2); }
.fc2-ws .fc2-done, .fc2-sec .fc2-done { border-top: 1px solid var(--fc2-line); }
:is(.fc2-ws, .fc2-sec) .fc2-done .fc2-disc-btn { width: 100%; min-height: 28px; padding: 0 8px; color: var(--fc2-fg-2); font-size: var(--fc2-t12); font-weight: 600; }
:is(.fc2-ws, .fc2-sec) .fc2-done .fc2-disc-body { padding: 0; }
.fc2-more { align-self: center; margin-top: 4px; }

/* == fc2:work-deps == A Queued unit's served reason line, and the selected workstream's plan table (Unit dependencies). */
.fc2-unit-text { display: flex; flex: 1 1 auto; flex-direction: column; min-width: 0; }
/* A row with a reason line: spine, title and state share the first 20px line. */
.fc2-unit-row:has(.fc2-unit-reason) { align-items: flex-start; }
.fc2-unit-row:has(.fc2-unit-reason) > :is(.fc2-spine, .fc2-unit-state) { height: 20px; line-height: 20px; }
.fc2-unit-reason { display: block; font-size: var(--fc2-t12); line-height: 16px; color: var(--fc2-fg-2); white-space: normal; overflow-wrap: anywhere; }
/* A linked reference in a reason sentence: a 24px target on the sentence's own line height. */
.fc2-link.fc2-parent-ref { justify-content: center; min-width: 24px; margin: -5px 0; white-space: nowrap; }
/* The title button covers its whole row; a link in the reason sits above it. */
.fc2-unit-open { padding: 0; border: 0; background: none; color: inherit; font: inherit; line-height: 20px; text-align: left; cursor: pointer; }
.fc2-unit-open::after { content: ""; position: absolute; inset: 0; }
.fc2-unit-open:focus-visible { outline: none; }
.fc2-unit-open:focus-visible::after { outline: 2px solid var(--fc2-focus); outline-offset: -2px; }
.fc2-unit-row--link .fc2-parent-ref { position: relative; z-index: 1; }
/* The raw dark accent reads below 4.5:1 on the selected row, so dark mixes it toward the text colour there. */
.fc2-unit-row[data-current="true"] .fc2-parent-ref { color: light-dark(var(--fc2-accent-text), color-mix(in srgb, var(--fc2-accent-text) 60%, var(--fc2-fg-0))); }
.fc2-unit-ref { color: var(--fc2-fg-1); font-weight: 500; }
.fc2-deps { width: 100%; border-collapse: collapse; font-size: var(--fc2-t13); }
.fc2-deps th { padding: 4px 8px; font-size: var(--fc2-t12); font-weight: 500; line-height: 16px; color: var(--fc2-fg-2); text-align: left; white-space: nowrap; }
.fc2-deps td { padding: 4px 8px; border-top: 1px solid var(--fc2-line); line-height: 24px; vertical-align: top; }
.fc2-dep-row:focus { outline: 2px solid var(--fc2-focus); outline-offset: -2px; background: var(--fc2-sel); }
.fc2-dep-num, .fc2-dep-change, .fc2-dep-state { white-space: nowrap; }
.fc2-dep-num { color: var(--fc2-fg-1); font-variant-numeric: tabular-nums; }
.fc2-dep-change, .fc2-dep-state { font-size: var(--fc2-t12); color: var(--fc2-fg-2); }
.fc2-dep-title { width: 100%; min-width: 0; overflow-wrap: anywhere; }
.fc2-dep-lead { display: flex; align-items: center; gap: 10px; min-height: 24px; }
.fc2-dep-open { min-width: 24px; color: var(--fc2-fg-0); font-weight: 400; text-decoration: none; }
.fc2-dep-open:hover { text-decoration: underline; }
.fc2-dep-change > .fc2-link { min-width: 24px; }
.fc2-dep-plain { color: var(--fc2-fg-2); }
.fc2-dep-on { min-width: 104px; }
.fc2-dep-none { font-size: var(--fc2-t12); color: var(--fc2-fg-2); }
.fc2-dep-chips { display: flex; flex-wrap: wrap; gap: 4px; padding: 0; }
.fc2-dep-chip { min-width: 24px; min-height: 24px; padding: 0 6px; border: 1px solid var(--fc2-line-2); border-radius: var(--fc2-r1); background: var(--fc2-bg-1); color: var(--fc2-fg-0); font: inherit; font-size: var(--fc2-t12); line-height: 22px; font-variant-numeric: tabular-nums; cursor: pointer; }
.fc2-dep-chip:hover { background: var(--fc2-bg-2); }
.fc2-dep-chip:focus-visible, .fc2-dep-open:focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: 1px; }
.fc2-dep-outside { margin: 16px 0 4px; font-size: var(--fc2-t13); font-weight: 600; line-height: 20px; }
@media (forced-colors: active) {
  .fc2-dep-chip { border-color: CanvasText; }
  .fc2-dep-row:focus { outline-color: Highlight; }
}

/* == fc2:inspector == */
.fc2-bc { display: flex; flex-wrap: wrap; align-items: center; gap: 2px 6px; margin-bottom: 8px; font-size: var(--fc2-t12); line-height: 16px; color: var(--fc2-fg-2); }
.fc2-bc .fc2-link { font-weight: 400; }
.fc2-insp-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; margin-top: 6px; }
.fc2-insp-meta > .fc2-badge { flex: 0 1 auto; min-width: 0; height: auto; min-height: 20px; white-space: normal; }
.fc2-insp-meta > .fc2-rws-menu-wrap { margin-left: auto; }
.fc2-stepper { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); overflow: hidden; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); }
.fc2-step { position: relative; display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 2px 8px; align-content: start; align-items: center; min-height: 60px; padding: 10px 12px; border: 0; border-left: 1px solid var(--fc2-line); background: none; color: var(--fc2-fg-1); font: inherit; text-align: left; cursor: pointer; transition: background-color var(--fc2-dur) var(--fc2-ease); }
.fc2-step:first-child { border-left: 0; }
.fc2-step:hover { background: var(--fc2-bg-2); }
.fc2-step[aria-selected="true"] { background: var(--fc2-sel); color: var(--fc2-fg-0); }
.fc2-step[aria-selected="true"]::after { content: ""; position: absolute; left: 0; right: 0; bottom: 0; height: 2px; background: var(--fc2-fg-0); }
.fc2-step:focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: -2px; }
.fc2-step-name { font-size: var(--fc2-t12); font-weight: 500; line-height: 16px; }
.fc2-step-sub { grid-column: 2; min-height: 16px; font-size: var(--fc2-t11); line-height: 16px; color: var(--fc2-fg-2); }
.fc2-stage-panel { display: flex; flex-direction: column; gap: 12px; margin-top: 8px; padding: 16px; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); font-size: var(--fc2-t13); }
.fc2-stage-title { margin: 0; font-size: var(--fc2-t13); font-weight: 600; }
.fc2-acts { display: flex; flex-wrap: wrap; align-items: flex-start; gap: 8px; }
.fc2-checks, .fc2-rounds, .fc2-cards, .fc2-decisions { display: flex; flex-direction: column; gap: 6px; margin: 0; padding: 0; list-style: none; }
.fc2-check { display: grid; grid-template-columns: auto minmax(0, 1fr) auto auto; gap: 6px 12px; align-items: center; }
.fc2-check-name { display: inline-flex; flex-wrap: wrap; align-items: baseline; gap: 4px 8px; min-width: 0; }
.fc2-cells { display: flex; flex-wrap: wrap; gap: 4px 16px; }
.fc2-round { display: flex; flex-direction: column; gap: 6px; }
.fc2-round-head { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }
.fc2-round-name { font-weight: 600; }
.fc2-card { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; min-height: 28px; padding: 2px 8px; border-left: 2px solid var(--fc2-line); }
.fc2-card-status { min-width: 56px; font-size: var(--fc2-t12); color: var(--fc2-fg-2); }
.fc2-card-title { flex: 1 1 200px; min-width: 0; }
.fc2-cards :is(.fc2-card-status, .fc2-card-title).fc2-tone { gap: 6px; }
/* A card's or lane's stopped state: its words mixed to stay AA in light, its mark in the full state tone. */
.fc2-cards .fc2-tone:is([data-tone="warn"], [data-tone="bad"]) { color: color-mix(in srgb, var(--fc2-ink) 53%, var(--fc2-fg-0)); }
.fc2-cards .fc2-tone:is([data-tone="warn"], [data-tone="bad"]) > .fc2-g { color: color-mix(in srgb, var(--fc2-ink) 82%, var(--fc2-fg-0)); }
.fc2-timer { font-size: var(--fc2-t12); font-variant-numeric: tabular-nums; color: var(--fc2-fg-1); }
.fc2-timer[data-live="true"] { color: color-mix(in srgb, var(--fc2-info-text) 70%, var(--fc2-fg-0)); }
.fc2-recap { display: flex; align-items: center; gap: 8px; min-height: 32px; padding: 4px 12px; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); }
.fc2-recap-text { flex: 1 1 auto; min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; color: var(--fc2-fg-1); }
.fc2-decision { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; min-height: 28px; }
.fc2-decision-label { font-weight: 500; }
.fc2-decision-why { flex: 1 1 100%; color: var(--fc2-fg-1); }
/* The unit's action block, directly under its header, in the normal flow. */
.fc2-insp-act { display: flex; flex-direction: column; align-items: flex-start; gap: 8px; margin: 0 0 12px; font-size: var(--fc2-t13); }
.fc2-insp-act > p { margin: 0; text-wrap: pretty; }
.fc2-insp-act[data-lane="needs_you"] { padding: 12px 16px; border: 1px solid color-mix(in srgb, var(--fc2-warn) 35%, var(--fc2-line)); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); }
.fc2-insp-act .fc2-item-act { align-items: flex-start; max-width: none; padding: 0; }
.fc2-insp-calm { margin: 0 0 12px; color: var(--fc2-fg-2); font-size: var(--fc2-t12); line-height: 16px; }
.fc2-change-state { color: var(--fc2-fg-2); font-size: var(--fc2-t12); }
/* A Define / Design step panel: its title, then Cards, Arenas and the design decision. */
.fc2-stage-sub { margin: 0; color: var(--fc2-fg-2); font-size: var(--fc2-t12); font-weight: 600; line-height: 16px; }
.fc2-stage-group { display: flex; flex-direction: column; gap: 6px; }
.fc2-stage-group > p { margin: 0; }
/* A served cell (glyph, label, value): the sidebar Cell, also the Inspector Merge Gate cells. */
.fc2-cells .fc2-cell { font-size: var(--fc2-t13); line-height: 20px; color: var(--fc2-fg-1); }
/* The hold help sits tight under its button, and Type SHA instead beside the hold button, at every density. */
.fc2-act > .fc2-help { margin: 0; }
.fc2-act > .fc2-act-row { align-items: center; gap: 4px 12px; }
/* A unit's Specialist reviews: a compact state badge beside its sentence, toned reviewer rows, earlier rounds. */
.fc2-sr-state { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; margin: 0 0 8px; }
.fc2-sr-why { flex: 1 1 240px; min-width: 0; text-wrap: pretty; }
.fc2-sr-list { display: flex; flex-direction: column; gap: 14px; margin: 8px 0 0; padding: 0; list-style: none; }
.fc2-sr { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.fc2-sr .fc2-card-status.fc2-tone { gap: 6px; min-width: 96px; }
/* The served words keep 4.5:1 on their own background in both themes. */
.fc2-sr .fc2-card-status.fc2-tone, .fc2-sr-state .fc2-badge { color: color-mix(in srgb, var(--fc2-ink) 53%, var(--fc2-fg-0)); }
.fc2-sr-body { display: flex; flex-direction: column; gap: 4px; padding-left: 10px; }
.fc2-sr-body > p { margin: 0; text-wrap: pretty; }
.fc2-sr-reason { color: var(--fc2-fg-1); }
.fc2-sr-findings { display: flex; flex-direction: column; gap: 2px; margin: 0; padding-left: 18px; color: var(--fc2-fg-0); overflow-wrap: anywhere; }
.fc2-sr-round { display: flex; flex-direction: column; gap: 6px; margin-bottom: 12px; }
.fc2-sr-round > p { margin: 0; overflow-wrap: anywhere; }
.fc2-sr-earlier { margin-top: 12px; }
.fc2-sr-ctl { margin-left: auto; }
.fc2-sr-text { white-space: pre-wrap; overflow-wrap: anywhere; }
.fc2-sr-term { color: var(--fc2-fg-1); }
/* The governing round's exact pins, then what became of a rerun; a reviewer's earlier attempts under it. */
.fc2-sr-facts { display: flex; flex-direction: column; gap: 6px; margin: 0 0 8px; }
.fc2-sr-gov { display: flex; flex-wrap: wrap; align-items: baseline; gap: 2px 10px; margin: 0; }
.fc2-sr-gov-n { font-weight: 600; }
.fc2-sr-gov > code { overflow-wrap: anywhere; }
.fc2-sr-retries { margin-left: auto; }
.fc2-sr-notice { margin: 0 0 8px; border-radius: var(--fc2-r1); overflow-wrap: anywhere; }
.fc2-sr-notice[data-notice="conflict"] { color: color-mix(in srgb, var(--fc2-bad) 82%, var(--fc2-fg-0)); }
.fc2-sr-notice:focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: 2px; }
.fc2-sr-atts { display: flex; flex-direction: column; gap: 10px; margin: 0; padding: 2px 0 4px 10px; border-left: 2px solid var(--fc2-line); list-style: none; }
.fc2-sr-att { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.fc2-sr-att > p { margin: 0; overflow-wrap: anywhere; }
.fc2-sr-att-h { font-weight: 600; }
.fc2-sr-rerun { margin-top: 4px; }
.fc2-sr-rerun[data-state="disabled"] { flex-flow: row wrap; align-items: center; gap: 4px 10px; }
.fc2-sr-rerun.fc2-confirm { align-self: stretch; }
.fc2-sr-why-head { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 0 10px; }
.fc2-sr-why-head [data-over="true"] { color: var(--fc2-bad); }
.fc2-sr-acts { margin-top: 12px; }
.fc2-sr .fc2-chip, .fc2-sr-acts .fc2-btn { max-width: 100%; }
.fc2-sr .fc2-chip { overflow: hidden; text-overflow: ellipsis; }
.fc2-sr-acts .fc2-btn { white-space: normal; text-align: left; }
@container (max-width: 640px) {
  .fc2-sr .fc2-card-status.fc2-tone { min-width: 0; }
  .fc2-sr-facts > .fc2-kv { grid-template-columns: minmax(0, 1fr); gap: 0; }
  .fc2-sr-facts > .fc2-kv dd { margin-bottom: 6px; }
  .fc2-stepper { grid-auto-flow: row; }
  .fc2-step { border-left: 0; border-top: 1px solid var(--fc2-line); min-height: 44px; }
  .fc2-step:first-child { border-top: 0; }
  .fc2-four .fc2-stepper { display: grid; grid-auto-flow: row; grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .fc2-four .fc2-step:nth-child(2) { border-top: 0; }
  .fc2-four .fc2-step:nth-child(even) { border-left: 1px solid var(--fc2-line); }
  .fc2-check { grid-template-columns: auto minmax(0, 1fr); }
}
@media (forced-colors: active) {
  .fc2-step[aria-selected="true"] { outline: 2px solid Highlight; outline-offset: -2px; }
  .fc2-item, .fc2-ws, .fc2-stepper, .fc2-stage-panel, .fc2-recap, .fc2-insp-act[data-lane="needs_you"], .fc2-chip { border-color: CanvasText; }
}

/* == fc2:work == The Work tab: list (gates, workstreams) beside the selected gate or the Inspector from 1100 px. */
/* Work fills the page's height and each pane scrolls on its own; on a very short window the page scrolls instead. */
.fc2-wrap[data-tab="work"] { box-sizing: border-box; display: flex; flex-direction: column; height: 100%; padding-bottom: 0; }
.fc2-wrap[data-tab="work"] > .fc2-page-head { flex: none; margin-bottom: 0; }
.fc2-panel[data-tab="work"] { flex: 1 1 auto; min-height: 0; padding-top: 0; }
.fc2-work { display: grid; grid-template-columns: minmax(0, 1fr); grid-template-rows: minmax(0, 1fr); height: 100%; }
/* The padding holds the focus outline of whatever sits at a pane's edge, the margin the pane's own, outside its scrolled
   text; the scroll padding keeps both clear on reveal. */
.fc2-work-list, .fc2-work-detail { box-sizing: border-box; min-width: 0; margin: 2px -4px; padding: 12px 4px 30px; overflow: auto; overscroll-behavior: contain; scrollbar-width: thin; scroll-padding: 8px 0; }
:is(.fc2-work-list, .fc2-work-detail):focus { outline: none; }
:is(.fc2-work-list, .fc2-work-detail):focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: 0; }
@media (max-height: 500px) {
  .fc2-wrap[data-tab="work"] { height: auto; min-height: 100%; }
  .fc2-work { height: auto; }
  .fc2-work-list, .fc2-work-detail { overflow: visible; }
}
/* Nothing in Work moves by itself or eases; only a held confirmation fills (below). */
.fc2-work :is(*, *::before, *::after):not(.fc2-hold) { transition: none !important; animation: none !important; }
.fc2-work .fc2-hold { transition: none !important; }
.fc2-read-note { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 12px; overflow-wrap: anywhere; }
.fc2-read-note > .fc2-state-msg { margin: 0; }
.fc2-read-note[data-state="error"] > .fc2-state-msg { color: color-mix(in srgb, var(--fc2-bad) 72%, var(--fc2-fg-0)); }
.fc2-work-bar { margin-bottom: 4px; }
.fc2-work-bar > .fc2-field { flex: 1 1 140px; min-width: 0; }
.fc2-work-bar > .fc2-field > .fc2-label { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
.fc2-work-bar .fc2-in { width: 100%; min-width: 0; }
.fc2-work-list :is(.fc2-seg-btn, .fc2-disc-btn, .fc2-in):focus-visible { outline-offset: -2px; }
.fc2-work-find { flex: 1 0 100%; display: flex; flex-wrap: wrap; align-items: center; gap: 8px; min-width: 0; }
.fc2-work-find > .fc2-in { flex: 1 1 120px; width: auto; }
.fc2-work-find > .fc2-link { flex: none; min-height: 24px; }
.fc2-wgroup-head { margin: 12px 0 4px; padding: 0 8px; font-size: var(--fc2-t12); font-weight: 600; line-height: 20px; }
.fc2-wrows { margin: 0; padding: 0; list-style: none; }
.fc2-wrow { box-sizing: border-box; display: grid; grid-template-columns: 11px minmax(0, 1fr) auto; align-items: center; gap: 0 10px; width: 100%; min-height: 32px; padding: 6px 8px; border: 0; border-radius: var(--fc2-r2); background: none; color: inherit; font: inherit; text-align: left; cursor: pointer; }
.fc2-wrow:hover { background: var(--fc2-bg-2); }
.fc2-wrow:active { background: var(--fc2-sel); }
.fc2-wrow[aria-current="true"] { background: var(--fc2-sel); box-shadow: inset 3px 0 0 var(--fc2-focus); }
.fc2-wrow:focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: -2px; }
.fc2-wrow-title, .fc2-wrow-sub { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fc2-wrow-title { font-size: var(--fc2-t13); font-weight: 600; line-height: 20px; }
.fc2-wrow-sub { grid-column: 2; color: var(--fc2-fg-2); font-size: var(--fc2-t12); line-height: 17px; }
.fc2-wrow-n { color: var(--fc2-fg-2); font-size: var(--fc2-t12); font-variant-numeric: tabular-nums; line-height: 17px; text-align: right; }
.fc2-wrow[data-one="true"] { grid-template-columns: 11px minmax(0, 1fr) auto auto; padding-block: 4px; }
.fc2-wrow[data-one="true"] > .fc2-wrow-title { font-weight: 400; }
.fc2-wrow[data-one="true"] > .fc2-wrow-sub { grid-column: auto; }
.fc2-wrow[data-one="true"] > .fc2-wrow-n { grid-column: 4; }
.fc2-wfolds:not(:empty) { margin-top: 16px; padding-top: 8px; border-top: 1px solid var(--fc2-line); }
.fc2-wfold .fc2-disc-btn { box-sizing: border-box; width: 100%; min-height: 32px; padding: 0 8px; gap: 8px; text-align: left; }
.fc2-wfold .fc2-disc-body { padding: 0; }
.fc2-wfold-title { flex: 1 1 auto; font-weight: 600; }
.fc2-wfold-why { margin: 0; padding: 4px 8px; }
.fc2-work-list > .fc2-content > .fc2-calm { margin-top: 8px; }
.fc2-dr-head { margin: 0 0 8px; font-size: var(--fc2-t15); font-weight: 600; line-height: 22px; overflow-wrap: anywhere; }
.fc2-dr-counts { margin: 0 0 8px; font-size: var(--fc2-t13); font-weight: 600; line-height: 20px; overflow-wrap: anywhere; }
.fc2-work-done > .fc2-help { margin: 0 0 12px; max-width: 72ch; }
.fc2-work-done > .fc2-act-row { align-items: center; }
.fc2-dr { margin: 12px 0; padding: 0; list-style: none; }
.fc2-dr-row { display: flex; flex-direction: column; padding: 8px 0; border-top: 1px solid var(--fc2-line); overflow-wrap: anywhere; }
.fc2-dr-title { font-size: var(--fc2-t13); font-weight: 600; line-height: 20px; }
.fc2-dr-sub { color: var(--fc2-fg-2); font-size: var(--fc2-t12); line-height: 17px; }
/* The gaps and the margin hold the focus outline of its link, 4px, clear of the text around it. */
.fc2-dr-said { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 12px; margin-top: 4px; font-size: var(--fc2-t12); line-height: 20px; }
.fc2-work-list .fc2-state > * + * { margin-top: 8px; }
/* A missing workstream or unit offers its own way back. */
.fc2-work-detail:has(.fc2-inspector [data-empty="not-found"]) > .fc2-work-back { display: none !important; }
.fc2-asked { display: flex; flex-direction: column; gap: 12px; margin-bottom: 16px; }
.fc2-asked > .fc2-sec-head, .fc2-asked-head > .fc2-sec-head { margin: 0; }
.fc2-asked-head, .fc2-asked-jumps { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 14px; }
.fc2-asked-jumps > .fc2-link, .fc2-bc-up { min-height: 24px; }
.fc2-ask { border-radius: var(--fc2-r3); }
:is(.fc2-ask, .fc2-work-detail .fc2-wfold, .fc2-work-detail .fc2-sec):focus, .fc2-wunit:focus { outline: none; }
:is(.fc2-ask, .fc2-work-detail .fc2-wfold, .fc2-work-detail .fc2-sec):focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: 2px; }
.fc2-bc-up { gap: 4px; }
.fc2-wait { margin: 0 0 8px; color: var(--fc2-fg-1); overflow-wrap: anywhere; }
/* A Unit's row in its Workstream's detail: the title's button covers it, under its own links and chips. */
.fc2-wunits { margin: 0; padding: 0; list-style: none; }
.fc2-wunit { position: relative; display: grid; grid-template-columns: 11px minmax(0, 1fr) auto; align-items: start; gap: 0 10px; min-height: 32px; padding: 6px 8px; border-radius: var(--fc2-r2); }
.fc2-wunit > .fc2-tone { height: 20px; }
.fc2-wunit:has(> .fc2-wunit-text > .fc2-wunit-open):hover { background: var(--fc2-bg-2); }
.fc2-wunit:focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: -2px; }
.fc2-wunit-text { display: flex; flex-direction: column; align-items: flex-start; min-width: 0; }
.fc2-wunit-open, .fc2-wunit-plain { max-width: 100%; padding: 0; border: 0; background: none; color: inherit; font: inherit; font-size: var(--fc2-t13); font-weight: 600; line-height: 20px; text-align: left; overflow-wrap: anywhere; }
.fc2-wunit-open { cursor: pointer; }
.fc2-wunit-open::after { content: ""; position: absolute; inset: 0; border-radius: var(--fc2-r2); }
.fc2-wunit-open:focus-visible { outline: none; }
.fc2-wunit-open:focus-visible::after { outline: 2px solid var(--fc2-focus); outline-offset: -2px; }
.fc2-wunit-plain { font-weight: 400; }
.fc2-wunit-sub, .fc2-wunit-deps { color: var(--fc2-fg-2); font-size: var(--fc2-t12); line-height: 17px; overflow-wrap: anywhere; }
.fc2-wunit-deps { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 6px; margin-top: 2px; }
.fc2-wunit :is(a, .fc2-dep-chip, .fc2-wunit-change button) { position: relative; z-index: 1; }
.fc2-wunit-change .fc2-link { min-width: 24px; justify-content: flex-end; }
.fc2-wunits-done { margin-top: 8px; }
.fc2-wunits-done .fc2-disc-btn, .fc2-work-detail .fc2-wfold .fc2-disc-btn { box-sizing: border-box; width: 100%; min-height: 32px; padding: 0 8px; gap: 8px; text-align: left; }
.fc2-wunits-done .fc2-disc-body { padding: 0; }
.fc2-work-detail .fc2-wfold .fc2-disc-body { padding: 8px; }
.fc2-work-detail .fc2-disc-btn:focus-visible { outline-offset: -2px; }
.fc2-asked-unit { display: flex; flex-direction: column; gap: 8px; }
.fc2-asked-unit > .fc2-stage-sub { display: flex; flex-wrap: wrap; align-items: baseline; gap: 0 8px; margin: 0; }
.fc2-work-list > .fc2-audit-link { margin: 12px 8px 0; }
.fc2-work-list .fc2-filters { gap: 8px; }
.fc2-work-list .fc2-filters > .fc2-seg { flex-wrap: wrap; max-width: 100%; }
.fc2-work-list .fc2-seg-btn { flex: none; }
.fc2-work-list .fc2-filters > .fc2-in { flex: 1 1 140px; min-width: 0; }
/* In the narrow list column the card header wraps; its menu stays at the end of the last line. */
.fc2-work-list .fc2-ws-head > .fc2-rws-menu-wrap { margin-left: auto; }
.fc2-picks { display: flex; flex-direction: column; gap: 2px; margin: 0; padding: 4px; list-style: none; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); }
.fc2-picks[data-needs="true"] { border-color: color-mix(in srgb, var(--fc2-warn) 35%, var(--fc2-line)); }
.fc2-pick { display: flex; align-items: flex-start; gap: 10px; width: 100%; min-height: 32px; padding: 6px 8px; border: 0; border-radius: var(--fc2-r2); background: none; color: inherit; font: inherit; text-align: left; cursor: pointer; transition: background-color var(--fc2-dur) var(--fc2-ease); }
.fc2-pick:hover { background: var(--fc2-bg-2); }
.fc2-pick:focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: -2px; }
.fc2-pick[aria-current="true"] { background: var(--fc2-sel); }
.fc2-pick > .fc2-tone { margin-top: 4px; }
.fc2-pick-text { flex: 1 1 auto; min-width: 0; }
.fc2-pick-title { display: block; font-size: var(--fc2-t13); font-weight: 600; line-height: 20px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fc2-pick-sub { display: block; color: var(--fc2-fg-2); font-size: var(--fc2-t12); line-height: 16px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fc2-unit-row[data-current="true"], .fc2-ws[data-current="true"] > .fc2-ws-head { background: var(--fc2-sel); }
.fc2-ws[data-current="true"] > .fc2-ws-head { border-radius: var(--fc2-r2); }
.fc2-work-item { display: flex; flex-direction: column; gap: 12px; padding: 16px; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); }
.fc2-work-item[data-needs="true"] { border-color: color-mix(in srgb, var(--fc2-warn) 35%, var(--fc2-line)); }
.fc2-work-item .fc2-sub { margin: 4px 0 0; }
.fc2-work-item .fc2-item-context { margin: 0; }
.fc2-work-item .fc2-item-act { align-items: flex-start; max-width: none; padding: 0; }
.fc2-report { max-height: 420px; margin: 0; padding: 12px 16px; overflow: auto; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); color: var(--fc2-fg-0); font-family: var(--dt-font-mono, ui-monospace, monospace); font-size: var(--fc2-t12); line-height: 18px; white-space: pre-wrap; overflow-wrap: anywhere; }
.fc2-report:focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: 2px; }
@container (min-width: 1100px) {
  .fc2-work { grid-template-columns: minmax(320px, 400px) minmax(0, 1fr); gap: 28px; }
  .fc2-work-back { display: none; }
  .fc2-work [data-twice] { display: none; }
  .fc2-work-detail:has([data-empty="not-found"]) > .fc2-work-back { display: inline-flex; }
  /* The view and the Repository stay on one line at the top of the list, and whatever is revealed lands below them; a very
     short window, where the page scrolls, releases them. */
  @media not (max-height: 500px) {
    .fc2-work-list:has(> .fc2-work-bar) { padding-top: 0; }
    .fc2-work-list > .fc2-work-bar { position: sticky; top: 0; z-index: 1; flex-wrap: nowrap; margin: 0 -4px; padding: 12px 4px 8px; background: var(--ui-chat-surface-background); }
    .fc2-work-bar ~ *, .fc2-work-bar ~ * * { scroll-margin-top: 60px; }
    .fc2-work-list > .fc2-work-bar:has(> .fc2-work-find) { flex-wrap: wrap; }
    .fc2-work-bar:has(> .fc2-work-find) ~ *, .fc2-work-bar:has(> .fc2-work-find) ~ * * { scroll-margin-top: 100px; }
  }
}
@container (max-width: 1099.98px) {
  .fc2-work[data-picked="true"] > .fc2-work-list { display: none; }
  .fc2-work[data-picked="false"] > .fc2-work-detail { display: none; }
  .fc2-work[data-picked="false"] .fc2-wrow[aria-current="true"]:not(:hover) { background: none; box-shadow: none; }
  /* Stacked: the default selection has no detail on screen, so no row reads as current. */
  .fc2-work[data-picked="false"] :is(.fc2-pick[aria-current="true"], .fc2-unit-row[data-current="true"]):not(:hover) { background: none; }
}
@media (forced-colors: active) {
  .fc2-picks, .fc2-work-item, .fc2-report { border-color: CanvasText; }
  :is(.fc2-pick, .fc2-wrow)[aria-current="true"] { outline: 2px solid Highlight; outline-offset: -2px; }
}

/* == fc2:ledger == */
.fc2-led { display: flex; flex-direction: column; gap: 12px; }
.fc2-led-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 16px; }
.fc2-led-head .fc2-sub { flex: 1 1 320px; }
.fc2-led-h, .fc2-led-composer-title { margin: 0; font-size: var(--fc2-t15); font-weight: 600; line-height: 20px; }
.fc2-led-filters { display: flex; flex-direction: column; gap: 8px; }
.fc2-led-filters > .fc2-seg { align-self: flex-start; flex-wrap: wrap; }
.fc2-led-fields { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 8px 12px; }
.fc2-led-q { flex: 1 1 240px; }
.fc2-led-date { display: inline-flex; align-items: center; gap: 6px; }
.fc2-led-scope { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.fc2-led-list { border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); overflow: clip; }
.fc2-led-total { margin: 0; padding: 8px 12px; border-bottom: 1px solid var(--fc2-line); font-size: var(--fc2-t12); line-height: 16px; }
.fc2-led-day { position: sticky; top: 0; z-index: 1; margin: 0; padding: 6px 12px; border-bottom: 1px solid var(--fc2-line); background: var(--ui-chat-surface-background, var(--fc2-bg-1)); color: var(--fc2-fg-2); font-size: var(--fc2-t12); font-weight: 500; line-height: 16px; }
.fc2-led-rows { margin: 0; padding: 0; list-style: none; }
.fc2-led-row { border-bottom: 1px solid var(--fc2-line); }
.fc2-led-row[data-superseded="true"] .fc2-led-title { color: var(--fc2-fg-2); }
.fc2-led-row[data-flash="true"] { animation: fc2-led-flash 2.4s var(--fc2-ease); }
@keyframes fc2-led-flash { 0%, 40% { background: var(--fc2-sel); } 100% { background: transparent; } }
.fc2-led-main { display: grid; grid-template-columns: 44px minmax(0, 1fr) auto 96px minmax(0, 148px); gap: 10px; align-items: center; width: 100%; min-height: 36px; padding: 6px 12px; border: 0; background: none; color: inherit; font: inherit; font-size: var(--fc2-t13); text-align: left; cursor: pointer; }
.fc2-led-main:hover { background: var(--fc2-bg-2); }
.fc2-led-main:focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: -2px; }
.fc2-led-time, .fc2-led-actor, .fc2-led-repo { color: var(--fc2-fg-2); font-size: var(--fc2-t12); font-variant-numeric: tabular-nums; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fc2-led-title { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fc2-led-why { color: var(--fc2-fg-1); }
.fc2-led-badges { display: inline-flex; gap: 4px; }
.fc2-led-detail { display: flex; flex-direction: column; gap: 12px; padding: 8px 12px 14px 66px; font-size: var(--fc2-t13); }
.fc2-led-pager { display: flex; flex-wrap: wrap; align-items: center; justify-content: center; gap: 8px; padding: 10px 12px; }
.fc2-led-composer { display: flex; flex-direction: column; gap: 10px; padding: 12px 16px; border: 1px solid var(--fc2-line-2); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); }
.fc2-led-composer[data-mode="override"] { border-color: color-mix(in srgb, var(--fc2-warn) 55%, var(--fc2-line-2)); }
.fc2-led-guard { align-items: center; padding: 6px 8px; border: 1px solid color-mix(in srgb, var(--fc2-warn) 55%, var(--fc2-line-2)); border-radius: var(--fc2-r2); }
.fc2-led-guard-msg { flex: 1 1 auto; font-weight: 600; }
.fc2-led-guard [data-action="modal-discard"] { border-color: color-mix(in srgb, var(--fc2-bad) 55%, transparent); color: var(--fc2-bad); }
.fc2-led-target { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.fc2-led-kind, .fc2-led-ev { display: flex; flex-direction: column; gap: 6px; margin: 0; padding: 0; border: 0; min-width: 0; }
.fc2-led-kind { flex-direction: row; flex-wrap: wrap; gap: 6px 16px; }
.fc2-led-ev-row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 2fr) auto; gap: 6px; }
.fc2-led-ev[aria-invalid="true"] .fc2-in { border-color: var(--fc2-bad); }
.fc2-led-ev > .fc2-btn { align-self: flex-start; }
.fc2-led .fc2-check { display: inline-flex; align-items: center; gap: 6px; min-height: 24px; font-size: var(--fc2-t13); }
/* A flagged row's finding line: what is wrong in words, whether a correction closes it, and the way to act. */
.fc2-led-finding { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 12px; padding: 0 12px 8px 66px; }
.fc2-led-finding-text { flex: 1 1 280px; min-width: 0; margin: 0; color: var(--fc2-fg-1); font-size: var(--fc2-t12); line-height: 16px; text-wrap: pretty; }
/* The composer opened from a row sits in that row, on the title column. */
.fc2-led-row[data-composing="true"] { background: color-mix(in srgb, var(--fc2-bg-2) 62%, transparent); }
.fc2-led-row > .fc2-led-composer { max-width: 720px; margin: 0 12px 12px 66px; }
.fc2-led-draft { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 12px; }
.fc2-led-draft .fc2-help { flex: 1 1 260px; margin: 0; }
.fc2-led-draft .fc2-help .fc2-nav-link { display: inline; min-height: 0; }
.fc2-led-draft-status { display: flex; flex-wrap: wrap; align-items: center; gap: 2px 8px; margin: 0; color: var(--fc2-fg-1); font-size: var(--fc2-t12); line-height: 16px; }
.fc2-led-sources { display: flex; flex-wrap: wrap; align-items: center; gap: 0 12px; margin: 0; color: var(--fc2-fg-1); font-size: var(--fc2-t12); line-height: 20px; }
.fc2-led-sources > span { display: inline-flex; align-items: center; gap: 4px; }
.fc2-led-ev-row[data-drafted="true"] { row-gap: 2px; }
.fc2-led-prov { grid-column: 1 / -1; display: flex; flex-wrap: wrap; align-items: center; gap: 2px 6px; margin: 0 0 4px; padding-left: 8px; border-left: 2px solid color-mix(in srgb, var(--fc2-info) 55%, var(--fc2-line)); color: var(--fc2-fg-1); font-size: var(--fc2-t12); line-height: 20px; }
@media (forced-colors: active) { .fc2-led-prov { border-color: CanvasText; } }
.fc2-led-prov-h { font-weight: 600; color: var(--fc2-fg-0); }
.fc2-led-prov q { min-width: 0; color: var(--fc2-fg-0); overflow-wrap: anywhere; quotes: "\\201C" "\\201D"; }
.fc2-led-unv-group { display: flex; flex-direction: column; gap: 6px; }
.fc2-led-unv-group > :is(h4, p) { margin: 0; }
.fc2-led-unv { display: flex; flex-direction: column; gap: 4px; margin: 0; padding: 0; list-style: none; font-size: var(--fc2-t12); line-height: 16px; }
.fc2-led-unv-reason { color: var(--fc2-fg-2); }
.fc2-led-foot { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
.fc2-led-foot .fc2-help { margin: 0; }
@container (max-width: 720px) {
  .fc2-led-main { grid-template-columns: 44px minmax(0, 1fr) auto; }
  .fc2-led-actor, .fc2-led-repo { display: none; }
  .fc2-led-detail { padding-left: 12px; }
  .fc2-led-finding { padding-left: 12px; }
  .fc2-led-row > .fc2-led-composer { margin-left: 12px; }
  /* Narrow: the key keeps a readable width; its value takes the next line. */
  .fc2-led-ev-row { grid-template-columns: minmax(0, 1fr) auto; }
  .fc2-led-ev-row > .fc2-in:nth-of-type(2) { grid-column: 1 / -1; grid-row: 2; }
  .fc2-led-ev-row > .fc2-led-prov { grid-row: 3; }
}
@media (prefers-reduced-motion: reduce) { .fc2-led-row[data-flash="true"] { animation: none; background: var(--fc2-sel); } }
@media (forced-colors: active) { .fc2-led-row[data-flash="true"] { outline: 2px solid Highlight; outline-offset: -2px; } }

/* == fc2:insights == */
.fc2-ins { display: flex; flex-direction: column; gap: 16px; }
.fc2-ins-head { display: flex; flex-direction: column; gap: 2px; }
.fc2-ins-title { margin: 0; font-size: var(--fc2-t15); font-weight: 600; line-height: 20px; }
.fc2-ins-h { margin: 0; font-size: var(--fc2-t13); font-weight: 600; line-height: 20px; }
.fc2-ins-policy { margin: 0; font-size: var(--fc2-t13); color: var(--fc2-fg-1); }
.fc2-ins-policy .fc2-link { display: inline; min-height: 0; }
.fc2-ins-scope { display: flex; flex-direction: column; gap: 12px; padding: 16px; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); }
.fc2-ins-scope > .fc2-content { display: flex; flex-direction: column; gap: 16px; }
.fc2-ins-scope > .fc2-btn { align-self: flex-start; }
.fc2-ins-scope-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
.fc2-ins-scope-head .fc2-ins-h { flex: 1 1 auto; }
.fc2-ins-scope-head > .fc2-seg { flex-wrap: wrap; }
.fc2-ins-tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(176px, 100%), 1fr)); gap: 12px; }
.fc2-ins-tile { display: flex; flex-direction: column; gap: 4px; min-width: 0; padding: 12px 14px 10px; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); }
.fc2-ins-tile-h { margin: 0; color: var(--fc2-fg-1); font-size: var(--fc2-t12); font-weight: 500; line-height: 16px; }
.fc2-ins-val { margin: 0; font-size: var(--fc2-t18); font-weight: 600; line-height: 24px; letter-spacing: -.012em; font-variant-numeric: tabular-nums; }
.fc2-ins-delta, .fc2-ins-frac { margin: 0; font-size: var(--fc2-t11); line-height: 16px; font-variant-numeric: tabular-nums; }
.fc2-ins-spark { display: block; width: 100%; height: 52px; margin-top: auto; color: var(--fc2-fg-0); overflow: visible; }
.fc2-ins-base { stroke: var(--fc2-line); stroke-width: 1; vector-effect: non-scaling-stroke; }
.fc2-ins-line { fill: none; stroke: currentColor; stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; vector-effect: non-scaling-stroke; }
.fc2-ins-dot { fill: currentColor; }
.fc2-ins-sec { display: flex; flex-direction: column; align-items: flex-start; gap: 8px; }
.fc2-ins-sec > div { align-self: stretch; overflow-x: auto; }
.fc2-ins-sec > .fc2-btn { white-space: normal; text-align: left; }
.fc2-ins-table { width: 100%; border-collapse: collapse; font-size: var(--fc2-t12); line-height: 16px; }
.fc2-ins-table th, .fc2-ins-table td { padding: 6px 10px; border-bottom: 1px solid var(--fc2-line); text-align: left; white-space: nowrap; }
.fc2-ins-table thead th { color: var(--fc2-fg-2); font-weight: 500; }
.fc2-ins-table tbody th { font-weight: 500; }
.fc2-ins-table .fc2-num { text-align: right; font-variant-numeric: tabular-nums; }
@media (forced-colors: active) { .fc2-ins-tile, .fc2-ins-scope { border-color: CanvasText; } .fc2-ins-line { stroke: CanvasText; } .fc2-ins-dot { fill: CanvasText; } }
.fc2-ins-perf { display: flex; flex-direction: column; gap: 10px; min-width: 0; padding-top: 12px; border-top: 1px solid var(--fc2-line); }
.fc2-ins-pgroup { display: flex; flex-direction: column; min-width: 0; }
.fc2-ins-pgroup-head { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }
.fc2-ins-pgroup-head > .fc2-ins-h { flex: 1 1 auto; }
.fc2-ins-pgroup-head .fc2-in { max-width: 100%; }
.fc2-ins-legend { display: flex; flex-wrap: wrap; gap: 4px 14px; margin: 0; font-size: var(--fc2-t12); color: var(--fc2-fg-1); }
.fc2-ins-key { display: inline-flex; align-items: center; gap: 6px; }
.fc2-ins-key > svg { flex: none; overflow: visible; }
.fc2-ins-trace[data-trace="median"] { --fc2-ins-c: var(--fc2-fg-0); }
.fc2-ins-trace[data-trace="p90"] { --fc2-ins-c: color-mix(in srgb, var(--fc2-info) 70%, var(--fc2-fg-0)); }
.fc2-ins-p90 { --fc2-ins-c: color-mix(in srgb, var(--fc2-info-text) 70%, var(--fc2-fg-0)); }
.fc2-ins-period { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; margin: 0; }
.fc2-ins-detail { display: flex; flex-direction: column; gap: 10px; min-width: 0; margin: 0 0 10px; padding: 12px 14px; border: 1px solid var(--fc2-line); border-left: 3px solid var(--fc2-focus); border-radius: var(--fc2-r2); background: var(--fc2-bg-1); font-size: var(--fc2-t12); }
.fc2-ins-detail p { margin: 0; }
.fc2-ins-detail .fc2-btn { white-space: normal; text-align: left; }
.fc2-ins-dhead { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }
.fc2-ins-dhead > .fc2-ins-h { flex: 1 1 auto; min-width: 0; overflow-wrap: anywhere; }
.fc2-ins-dhead > .fc2-ins-h:focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: 2px; }
.fc2-ins-dstate { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }
.fc2-ins-dsum { font-size: var(--fc2-t13); font-weight: 600; font-variant-numeric: tabular-nums; }
.fc2-ins-dgroups { display: flex; flex-direction: column; gap: 14px; min-width: 0; overflow-x: auto; }
.fc2-ins-groups { table-layout: fixed; }
.fc2-ins-groups th:first-child { width: 46%; white-space: normal; overflow-wrap: anywhere; }
.fc2-ins-groups th:nth-child(2) { width: 12%; }
.fc2-ins-contrib { display: flex; flex-direction: column; gap: 6px; min-width: 0; }
.fc2-ins-pager { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }
.fc2-ins-clist { display: flex; flex-direction: column; margin: 0; padding: 0; list-style: none; }
.fc2-ins-crow { display: flex; flex-wrap: wrap; align-items: center; gap: 2px 10px; min-width: 0; padding: 4px 0; border-top: 1px solid var(--fc2-line); }
.fc2-ins-crow > .fc2-help { flex: 1 1 200px; min-width: 0; overflow-wrap: anywhere; }
.fc2-ins-crow > div { flex: 1 0 100%; min-width: 0; }
.fc2-ins-cbtn { display: inline-flex; align-items: center; gap: 8px 12px; min-width: 0; max-width: 100%; font-variant-numeric: tabular-nums; }
.fc2-ins-cbtn > .fc2-chev { color: var(--fc2-fg-2); }
.fc2-ins-cbtn > .fc2-mono { overflow-wrap: anywhere; }
.fc2-ins-cbody { display: flex; flex-direction: column; gap: 8px; min-width: 0; margin: 4px 0 6px 14px; padding: 4px 0 4px 12px; border-left: 2px solid var(--fc2-line); overflow-x: auto; }
.fc2-ins-cell { min-height: 0; padding: 0 4px; font-variant-numeric: tabular-nums; }
@container (max-width: 420px) {
  .fc2-ins-detail { padding: 8px; }
  .fc2-ins-groups { table-layout: auto; min-width: 280px; }
  .fc2-ins-groups th:first-child, .fc2-ins-groups th:nth-child(2) { width: auto; white-space: nowrap; }
  .fc2-ins-cbtn { flex-wrap: wrap; }
  .fc2-ins-cbody { margin-left: 0; padding-left: 8px; }
  .fc2-ins-cbody .fc2-kv { grid-template-columns: minmax(0, 1fr); gap: 0; }
  .fc2-ins-cbody .fc2-kv dd { margin-bottom: 6px; }
}
.fc2-ins-prow { display: grid; grid-template-columns: minmax(180px, 230px) minmax(0, 1fr); align-items: start; gap: 4px 16px; padding: 10px 0; border-top: 1px solid var(--fc2-line); }
.fc2-ins-pstat { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.fc2-ins-pstat > p { margin: 0; }
.fc2-ins-pval { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 10px; font-size: var(--fc2-t15); font-weight: 600; line-height: 20px; font-variant-numeric: tabular-nums; }
.fc2-ins-p90 { color: var(--fc2-ins-c); font-size: var(--fc2-t12); font-weight: 500; }
.fc2-ins-def { text-wrap: pretty; }
.fc2-ins-pplot { display: grid; grid-template-columns: 76px minmax(0, 1fr); column-gap: 6px; min-width: 0; }
.fc2-ins-pplot > .fc2-ins-none { grid-column: 1 / -1; }
.fc2-ins-pplot > .fc2-ins-axis { grid-column: 2; }
.fc2-ins-readout { grid-column: 2; height: 16px; margin: 2px 0 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; color: var(--fc2-fg-1); font-size: var(--fc2-t12); line-height: 16px; font-variant-numeric: tabular-nums; }
.fc2-ins-scale { position: relative; height: 72px; color: var(--fc2-fg-2); font-size: var(--fc2-t11); line-height: 14px; font-variant-numeric: tabular-nums; }
.fc2-ins-scale > span { position: absolute; right: 0; transform: translateY(-50%); white-space: nowrap; }
.fc2-ins-plot { display: block; width: 100%; height: 72px; overflow: visible; border-radius: var(--fc2-r1); }
.fc2-ins-plot:focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: 2px; }
.fc2-ins-trace { color: var(--fc2-ins-c); }
.fc2-ins-tline { fill: none; stroke: currentColor; stroke-width: 2; stroke-linejoin: round; vector-effect: non-scaling-stroke; }
.fc2-ins-trace[data-trace="p90"] .fc2-ins-tline { stroke-dasharray: 5 4; }
.fc2-ins-tdot { fill: none; stroke: currentColor; stroke-width: 6; stroke-linecap: round; vector-effect: non-scaling-stroke; }
.fc2-ins-trace[data-trace="p90"] .fc2-ins-tdot { stroke-width: 5; stroke-linecap: square; }
.fc2-ins-trace .fc2-ins-tdot[data-active] { stroke-width: 10; }
.fc2-ins-trace[data-trace="p90"] .fc2-ins-tdot[data-active] { stroke-width: 9; }
.fc2-ins-grid { stroke: var(--fc2-line); stroke-width: 1; stroke-dasharray: 2 4; vector-effect: non-scaling-stroke; }
.fc2-ins-gap { fill: none; stroke: var(--fc2-fg-2); stroke-width: 2; stroke-dasharray: 2 3; vector-effect: non-scaling-stroke; }
.fc2-ins-selband { fill: var(--fc2-sel); stroke: var(--fc2-focus); stroke-width: 1; vector-effect: non-scaling-stroke; }
.fc2-ins-hit { fill: transparent; cursor: pointer; }
.fc2-ins-hoverband { fill: var(--fc2-bg-2); }
.fc2-ins-axis { position: relative; height: 16px; margin-top: 2px; color: var(--fc2-fg-2); font-size: var(--fc2-t11); line-height: 16px; font-variant-numeric: tabular-nums; }
.fc2-ins-axis > span { position: absolute; top: 0; transform: translateX(-50%); white-space: nowrap; }
.fc2-ins-axis > span[data-edge="start"] { transform: none; }
.fc2-ins-axis > span[data-edge="end"] { transform: translateX(-100%); }
.fc2-ins-none { margin: 0; }
@container (max-width: 640px) { .fc2-ins-prow { grid-template-columns: minmax(0, 1fr); } }
@container (max-width: 420px) {
  .fc2-ins-axis > span:not([data-edge]), .fc2-ins-scale-u { display: none; }
  .fc2-ins-pplot { grid-template-columns: 40px minmax(0, 1fr); }
  .fc2-ins-readout { grid-column: 1 / -1; }
}
@media (forced-colors: active) { .fc2-ins-trace { color: CanvasText; } .fc2-ins-selband { fill: Highlight; } }

/* == fc2:repos == */
.fc2-repos-tab { display: flex; flex-direction: column; gap: 16px; padding-top: 12px; font-size: var(--fc2-t13); color: var(--fc2-fg-0); }
.fc2-repos-nav { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; }
.fc2-repos-tab .fc2-sub { margin: 0; }
.fc2-repos { display: flex; flex-direction: column; gap: 12px; }
.fc2-repos > .fc2-content { display: flex; flex-direction: column; gap: 12px; }
.fc2-repos-tab .fc2-link { display: inline; padding: 0; border: 0; background: none; color: var(--fc2-info-text); font: inherit; text-decoration: underline; text-underline-offset: 3px; cursor: pointer; }
.fc2-repos-tab .fc2-link:focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: 2px; }
:is(.fc2-repo, .fc2-repos-tab .fc2-card) { border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); }
.fc2-repo-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; padding: 12px 16px; border-bottom: 1px solid var(--fc2-line); }
.fc2-repo-id { flex: 1 1 220px; min-width: 0; }
.fc2-repo-t { margin: 0; font-size: var(--fc2-t15); font-weight: 600; line-height: 20px; overflow-wrap: anywhere; }
.fc2-repo-id .fc2-help { margin: 2px 0 0; }
.fc2-repo-trust { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 4px 8px; min-width: 0; }
.fc2-repo-acts { display: flex; flex-wrap: wrap; gap: 6px; }
.fc2-pol { display: grid; grid-template-columns: repeat(auto-fill, minmax(168px, 1fr)); gap: 12px 16px; margin: 0; padding: 12px 16px; }
.fc2-pol dt { font-size: var(--fc2-t12); line-height: 16px; color: var(--fc2-fg-2); }
.fc2-pol dd { margin: 2px 0 0; min-width: 0; }
.fc2-pol-v { display: inline-flex; flex-wrap: wrap; align-items: baseline; gap: 2px 6px; }
.fc2-pol-eff { font-weight: 500; overflow-wrap: anywhere; }
.fc2-pol-src { font-size: var(--fc2-t11); color: var(--fc2-fg-2); }
.fc2-pol-v[data-source="repo"] .fc2-pol-src { color: color-mix(in srgb, var(--fc2-info-text) 70%, var(--fc2-fg-0)); }
.fc2-repos-tab .fc2-drawer { display: flex; flex-direction: column; gap: 12px; margin: 0; padding: 12px 16px; border: 0; border-top: 1px solid var(--fc2-line); }
.fc2-repos-tab .fc2-drawer-head { display: flex; align-items: center; gap: 8px; }
.fc2-repos-tab .fc2-drawer-t { flex: 1; margin: 0; font-size: var(--fc2-t13); font-weight: 600; }
.fc2-repos-tab .fc2-drawer-sub { margin: 0 0 4px; font-size: var(--fc2-t12); font-weight: 500; color: var(--fc2-fg-1); }
.fc2-repos-tab .fc2-drawer .fc2-note { display: flex; align-items: center; gap: 6px; margin: 0; }
.fc2-repos-tab .fc2-note[data-tone="warn"] { border-color: color-mix(in srgb, var(--fc2-tone) 45%, transparent); background: color-mix(in srgb, var(--fc2-tone) 10%, transparent); color: var(--fc2-fg-0); }
.fc2-repos-tab .fc2-digests { display: flex; flex-wrap: wrap; gap: 0 12px; margin: 0; padding: 0; list-style: none; }
.fc2-repos-tab .fc2-cmds, .fc2-repos-tab .fc2-diff-l, .fc2-repos-tab .fc2-vp-adv, .fc2-repos-tab .fc2-vp-members, .fc2-repos-tab .fc2-doc { display: flex; flex-direction: column; gap: 4px; margin: 0; padding: 0; list-style: none; }
.fc2-repos-tab .fc2-diff { padding: 8px 12px; border: 1px solid var(--fc2-line-2); border-radius: var(--fc2-r2); background: var(--fc2-bg-2); }
.fc2-repos-tab .fc2-diff-h { margin: 0 0 6px; font-size: var(--fc2-t12); font-weight: 500; }
.fc2-repos-tab .fc2-diff-l li { display: flex; align-items: baseline; gap: 8px; }
.fc2-repos-tab .fc2-diff-sign { width: 12px; flex: none; font-weight: 600; text-align: center; }
.fc2-repos-tab .fc2-diff-l li[data-op="added"] .fc2-diff-sign { color: color-mix(in srgb, var(--fc2-ok) 80%, var(--fc2-fg-0)); }
.fc2-repos-tab .fc2-diff-l li[data-op="removed"] .fc2-diff-sign { color: color-mix(in srgb, var(--fc2-bad) 72%, var(--fc2-fg-0)); }
.fc2-repos-tab .fc2-drawer-acts { display: flex; flex-wrap: wrap; align-items: flex-start; gap: 12px 16px; }
.fc2-audit, .fc2-add-repo, .fc2-add-repo-body { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; }
.fc2-audit-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }
.fc2-audit .fc2-help, .fc2-add-repo-body .fc2-help { margin: 0; }
.fc2-add-repo-body { padding: 12px 16px; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); }
.fc2-repos-tab .fc2-form-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); gap: 12px 16px; margin: 0; padding: 0; border: 0; min-width: 0; }
.fc2-repos-tab .fc2-form-grid .fc2-in { width: 100%; }
.fc2-repos-tab .fc2-field[data-dirty="true"] .fc2-in { border-color: var(--fc2-info); }
.fc2-repos-tab .fc2-changed { font-weight: 600; color: var(--fc2-fg-0); }
.fc2-repos-tab .fc2-savebar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; padding: 8px 12px; border: 1px solid var(--fc2-line-2); border-radius: var(--fc2-r2); background: var(--fc2-bg-2); }
.fc2-repos-tab .fc2-savebar[data-guard="true"] { border-color: color-mix(in srgb, var(--fc2-warn) 55%, transparent); background: color-mix(in srgb, var(--fc2-warn) 10%, transparent); }
.fc2-repos-tab .fc2-savebar-t { flex: 1; min-width: 0; color: var(--fc2-fg-1); }
.fc2-repos-tab .fc2-savebar[data-guard="true"] .fc2-savebar-t { font-weight: 600; color: var(--fc2-fg-0); }
.fc2-policy, .fc2-policy > .fc2-content { display: flex; flex-direction: column; gap: 12px; }
.fc2-policy-lead { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
.fc2-policy-lead .fc2-sub { flex: 1; }
.fc2-repos-tab .fc2-card { display: flex; flex-direction: column; flex-wrap: nowrap; align-items: stretch; gap: 10px; padding: 12px 16px; }
.fc2-repos-tab .fc2-card-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.fc2-repos-tab .fc2-card-t { flex: 1; margin: 0; font-size: var(--fc2-t15); font-weight: 600; line-height: 20px; }
.fc2-repos-tab .fc2-card .fc2-pol { padding: 0; }
.fc2-repos-tab .fc2-tbl { width: 100%; border-collapse: collapse; font-size: var(--fc2-t13); }
.fc2-repos-tab .fc2-tbl :is(th, td) { padding: 6px 8px; border-bottom: 1px solid var(--fc2-line); text-align: left; vertical-align: top; }
.fc2-repos-tab .fc2-tbl thead th { font-size: var(--fc2-t12); font-weight: 500; color: var(--fc2-fg-2); }
.fc2-repos-tab .fc2-tbl tbody th { font-weight: 500; }
.fc2-repos-tab .fc2-vp { display: flex; flex-direction: column; gap: 8px; }
.fc2-repos-tab .fc2-vp .fc2-note { display: flex; align-items: center; gap: 6px; margin: 0; }
.fc2-repos-tab .fc2-vp-adv li { font-size: var(--fc2-t12); color: var(--fc2-fg-1); }
.fc2-repos-tab .fc2-vp-members li, .fc2-repos-tab .fc2-doc li { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; }
.fc2-repos-tab .fc2-doc-tally { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 0; }
.fc2-repos-tab .fc2-doc li { min-height: 24px; }
/* A card's Specialist reviewers drawer: reviewer rows, the inline form, the save confirmation. */
.fc2-rv-editor, .fc2-rv-set { display: flex; flex-direction: column; gap: 12px; margin: 0; padding: 0; border: 0; min-width: 0; }
.fc2-repos-tab .fc2-drawer :is(.fc2-help, .fc2-err) { margin: 0; }
.fc2-rv-list { display: flex; flex-direction: column; gap: 16px; margin: 0; padding: 0; list-style: none; }
.fc2-rv { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.fc2-rv-head { display: flex; flex-wrap: wrap; align-items: center; gap: 2px 10px; min-height: 24px; }
.fc2-rv-name { font-weight: 600; overflow-wrap: anywhere; }
.fc2-rv-role { color: var(--fc2-fg-1); }
.fc2-rv-acts { display: flex; flex-wrap: wrap; gap: 6px; margin-left: auto; }
.fc2-rv-brief { margin: 0; color: var(--fc2-fg-1); white-space: pre-wrap; overflow-wrap: anywhere; text-wrap: pretty; }
.fc2-rv-brief[data-clamp="true"] { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; }
.fc2-rv[data-draft="removed"] .fc2-rv-name { color: var(--fc2-fg-2); text-decoration: line-through; }
.fc2-rv-form { display: flex; flex-direction: column; gap: 12px; margin: 0; padding: 0; border: 0; min-width: 0; }
.fc2-rv-form .fc2-in { box-sizing: border-box; width: 100%; }
.fc2-rv-form textarea.fc2-in { min-height: 132px; }
.fc2-rv-pair { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(200px, 100%), 1fr)); gap: 12px 16px; }
.fc2-rv-id { min-height: 30px; display: flex; align-items: center; }
.fc2-repos-tab .fc2-drawer .fc2-rv-conflict { flex-wrap: wrap; gap: 6px 8px; padding: 8px 12px; }
.fc2-rv-conflict > p { flex: 1 1 100%; margin: 0; text-wrap: pretty; overflow-wrap: anywhere; }
.fc2-rv-remote { font-weight: 600; white-space: nowrap; color: color-mix(in srgb, var(--fc2-warn) 60%, var(--fc2-fg-0)); }
.fc2-rv-changes { display: flex; flex-direction: column; gap: 2px; flex: 1 1 100%; margin: 0; padding: 0; list-style: none; color: var(--fc2-fg-0); }
.fc2-repos-tab .fc2-savebar[data-guard="true"] > p { flex: 1 1 100%; margin: 0; text-wrap: pretty; }
@container (max-width: 640px) { .fc2-repo-head, .fc2-pol, .fc2-repos-tab .fc2-drawer { padding-left: 12px; padding-right: 12px; } }

/* == fc2:resources == The Resources board (one row of paired request lists per pool, stacked with repeated labels when
   narrow) and the Shared Resources editor. Facts and warnings stay in primary text; tones only mark edges. */
.fc2-res { padding-top: 12px; font-size: var(--fc2-t13); line-height: 20px; overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
.fc2-res--edit { max-width: 760px; padding: 4px 0; }
.fc2-res :is(p, ul, ol) { margin: 0; }
.fc2-res :is(.fc2-view-title, .fc2-res-h, .fc2-res-warn):focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: 2px; }
.fc2-res-bar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 10px; }
.fc2-res--edit > .fc2-res-bar { min-height: 28px; margin-bottom: 4px; }
.fc2-res-h { margin: 0; font-size: var(--fc2-t15); font-weight: 600; line-height: 20px; }
.fc2-res-line { color: var(--fc2-fg-0); }
.fc2-res-notice:not(:empty) { margin-top: 8px; font-weight: 600; }
.fc2-res :is(.fc2-res-board, .fc2-res-pairs, .fc2-res-rows) { border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); overflow: clip; }
:is(.fc2-res-head, .fc2-res-pool) { display: grid; grid-template-columns: 30% 25% minmax(0, 1fr); gap: 12px; padding: 14px 16px; }
.fc2-res-head { padding-block: 9px; background: var(--fc2-bg-2); font-weight: 600; }
:is(.fc2-res-head, .fc2-res-pool) + .fc2-res-pool, .fc2-res-pairs > li + li, .fc2-res-row + .fc2-res-row { border-top: 1px solid var(--fc2-line); }
.fc2-res-col { min-width: 0; }
.fc2-res-col :is(ul, ol), .fc2-res-warn-b > ul:not(.fc2-res-pairs) { padding-left: 19px; }
.fc2-res-col li + li { margin-top: 4px; }
.fc2-res-col .fc2-help { line-height: 20px; color: var(--fc2-fg-1); }
.fc2-res-label { display: none; margin-bottom: 2px; font-size: var(--fc2-t12); font-weight: 600; }
.fc2-res code { font: 600 var(--fc2-t13)/20px var(--dt-font-mono, ui-monospace, monospace); }
.fc2-res-meter { height: 5px; max-width: 180px; margin: 7px 0 5px; overflow: hidden; border-radius: var(--fc2-r1); background: var(--fc2-line-2); }
.fc2-res-meter > div { height: 100%; background: var(--fc2-focus); }
.fc2-res-warn { display: flex; align-items: flex-start; gap: 8px; margin: 12px 0; padding: 12px; border-left: 3px solid var(--fc2-warn); background: color-mix(in srgb, var(--fc2-warn) 8%, transparent); color: var(--fc2-fg-0); }
.fc2-res-warn > .fc2-g { margin-top: 4px; color: color-mix(in srgb, var(--fc2-warn) 60%, var(--fc2-fg-0)); }
.fc2-res-warn-b { flex: 1; min-width: 0; }
.fc2-res-warn .fc2-act-row, .fc2-res-warn-b > ul { margin-top: 8px; }
.fc2-res-edit { display: flex; flex-direction: column; gap: 12px; margin-top: 8px; }
.fc2-res-edit > .fc2-res-edit { margin-top: 0; }
.fc2-res-edit > .fc2-res-warn { margin: 0; }
.fc2-res-pairs { padding: 0; list-style: none; }
.fc2-res-pairs > li { display: flex; justify-content: space-between; gap: 12px; padding: 9px 16px; }
.fc2-res-pairs > li > span { flex: none; }
.fc2-res-pairs[data-empty="true"], .fc2-res-rows > .fc2-res-line { padding: 9px 16px; }
.fc2-res-row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(100px, 25%) auto; align-items: start; gap: 12px; padding: 14px 16px; }
.fc2-res-row .fc2-in { width: 100%; border-color: color-mix(in srgb, var(--fc2-fg-0) 55%, transparent); font-size: var(--fc2-t13); }
.fc2-res-row .fc2-in[aria-invalid="true"] { border-color: var(--fc2-bad); }
.fc2-res-row .fc2-in:read-only { opacity: .7; }
.fc2-res-row > .fc2-btn { margin-top: 21px; }
@container (max-width: 680px) {
  .fc2-res-head { display: none; }
  .fc2-res-head + .fc2-res-pool { border-top: 0; }
  .fc2-res-pool { grid-template-columns: minmax(0, 1fr); gap: 10px; padding: 12px; }
  .fc2-res-label { display: block; }
  .fc2-res-meter { max-width: none; }
  .fc2-res-row { grid-template-columns: minmax(0, 1fr) 90px; padding: 12px; }
  .fc2-res .fc2-btn { flex: 0 1 auto; white-space: normal; }
  .fc2-res-row > .fc2-btn { justify-self: start; margin-top: 0; }
}
@container (max-width: 240px) {
  .fc2-res-row { grid-template-columns: minmax(0, 1fr); }
  .fc2-res-pairs > li { flex-direction: column; gap: 0; padding-inline: 8px; }
}
@media (forced-colors: active) { .fc2-res :is(.fc2-res-board, .fc2-res-pairs, .fc2-res-rows, .fc2-res-warn, .fc2-res-meter) { border-color: CanvasText; } .fc2-res-meter { border: 1px solid; } .fc2-res-meter > div { background: CanvasText; } }

/* == fc2:settings == */
.fc2-settings { max-width: 640px; color: var(--fc2-fg-0); font-size: var(--fc2-t13); }
.fc2-settings .fc2-sub { margin: 0; font-size: var(--fc2-t13); line-height: 20px; color: var(--fc2-fg-1); }
.fc2-dt { container-type: inline-size; margin: 0 0 20px; border-block: 1px solid var(--fc2-line); line-height: 20px; overflow-wrap: anywhere; }
.fc2-dt .fc2-disc-btn { width: 100%; min-height: 40px; font-size: var(--fc2-t15); font-weight: 600; }
.fc2-dt .fc2-disc-body { padding: 4px 4px 12px; }
.fc2-dt-why, .fc2-dt-notice { margin: 0; }
.fc2-dt-notice { margin-top: 12px; font-weight: 600; }
.fc2-dt-p { margin: 6px 0; color: var(--fc2-fg-1); }
.fc2-dt-cmd { display: block; padding: 6px 9px; border-radius: var(--fc2-r1); background: var(--fc2-bg-2); }
:is(.fc2-dt-cmd, .fc2-dt dd) { font: var(--fc2-t12)/19px var(--dt-font-mono, ui-monospace, monospace); font-variant-ligatures: none; user-select: text; }
.fc2-dt-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin: 10px 0 0; }
.fc2-dt-row:empty { display: none; }
.fc2-dt-row .fc2-in { flex: 1 1 155px; min-width: 0; font-size: var(--fc2-t12); }
.fc2-dt-review { margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--fc2-line); }
.fc2-dt-q { margin: 0; font-size: var(--fc2-t15); font-weight: 600; line-height: 20px; }
.fc2-dt .fc2-kv { margin: 10px 0; }
.fc2-dt .fc2-kv dt { color: var(--fc2-fg-1); }
.fc2-dt-status { padding: 10px 12px; border-left: 3px solid var(--fc2-focus); border-radius: var(--fc2-r1); background: var(--fc2-bg-2); }
.fc2-dt-status[data-tone="warn"] { border-color: var(--fc2-warn); }
.fc2-dt-status:focus { outline: 2px solid var(--fc2-focus); outline-offset: 2px; }
.fc2-dt-status > :last-child { margin-bottom: 0; }
@container (max-width: 440px) { .fc2-dt .fc2-kv { display: block; } .fc2-dt .fc2-kv dt { margin-top: 5px; } .fc2-dt-label { width: 100%; } }
.fc2-settings a.fc2-btn, .fc2-repos-tab a.fc2-btn { text-decoration: none; }

/* == fc2:rail == */
.fc2-nav-link { display: inline-flex; align-items: center; gap: 4px; min-height: 24px; color: var(--fc2-accent-text); font-size: var(--fc2-t12); font-weight: 500; text-decoration: none; }
.fc2-nav-link:hover { text-decoration: underline; }
.fc2-nav-arrow { flex: none; font-size: var(--fc2-t12); line-height: 1; }
.fc2-nav-row { display: flex; align-items: center; gap: 8px; min-width: 0; min-height: 32px; padding: 4px 8px; border-radius: var(--fc2-r2); color: var(--fc2-fg-0); font-size: var(--fc2-t13); text-decoration: none; transition: background-color var(--fc2-dur) var(--fc2-ease); }
button.fc2-nav-row { width: 100%; border: 0; background: none; font: inherit; font-size: var(--fc2-t13); text-align: left; cursor: pointer; }
.fc2-nav-row:hover { background: var(--fc2-bg-2); }
.fc2-nav-row > .fc2-nav-arrow { margin-left: auto; color: var(--fc2-fg-2); }
.fc2-nav-title { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
:is(.fc2-rail, .fc2-pop, .fc2-yt) a.fc2-btn { text-decoration: none; align-self: flex-start; }
:is(.fc2-nav-link, .fc2-nav-row, .fc2-urow, .fc2-rws-toggle, .fc2-rws-menu-item):focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: -2px; }
.fc2-work .fc2-nav-link:focus-visible { outline-offset: 2px; }
/* The gutter is reserved, so opening or closing a block never moves the header controls when the rail starts or stops
   scrolling. */
.fc2-rail { height: 100%; overflow: auto; scrollbar-gutter: stable; color: var(--fc2-fg-0); font-size: var(--fc2-t13); line-height: 20px; }
/* Green only for passed or done: links and running timers are neutral in the rail (a host info colour
   still applies; the accent never stands in for it). */
.fc2-rail { --fc2-info: var(--ui-info, var(--fc2-fg-1)); --fc2-info-text: var(--fc2-info); }
/* Level shapes (owner-approved Workstream and Unit cards): neutral base-mix edges, rules, focus and head plate over
   paper (the sidebar background). Only a head carries a status fill; bodies and stage trays stay paper. */
.fc2-rail { --fc2-focus: var(--ui-base, var(--fc2-fg-0)); --fc2-edge: color-mix(in srgb, var(--ui-base, var(--fc2-fg-0)) 23%, transparent); --fc2-rail-bg: var(--ui-bg-sidebar, var(--ui-chat-surface-background)); }
.fc2-rail { --fc2-ws-edge: color-mix(in srgb, var(--ui-base, var(--fc2-fg-0)) 30%, var(--fc2-rail-bg)); --fc2-ws-head: color-mix(in srgb, var(--ui-base, var(--fc2-fg-0)) 8%, var(--fc2-rail-bg)); --fc2-ws-mark: color-mix(in srgb, var(--ui-base, var(--fc2-fg-0)) 65%, var(--fc2-rail-bg)); --fc2-hair: color-mix(in srgb, var(--ui-base, var(--fc2-fg-0)) 14%, transparent); }
/* Rail words in a served tone read at AA on the light and dark hosts: about half tone, half text. */
.fc2-rail .fc2-badge, .fc2-rail .fc2-seg-n[data-need="true"] { color: color-mix(in srgb, var(--fc2-tone) 53%, var(--fc2-fg-0)); }
.fc2-rail .fc2-seg-n[data-need="true"] { --fc2-tone: var(--fc2-warn); }
.fc2-rail .fc2-nav-link { text-decoration: underline; text-decoration-color: color-mix(in srgb, var(--ui-base, var(--fc2-fg-0)) 45%, transparent); text-underline-offset: 3px; }
.fc2-rail :is(.fc2-link, .fc2-nav-link) { color: var(--fc2-fg-0); }
.fc2-rail .fc2-timer[data-live="true"] { color: var(--fc2-fg-1); }
.fc2-rail-head { position: sticky; top: 0; z-index: 2; display: flex; flex-wrap: wrap; align-items: center; gap: 4px 6px; min-width: 0; padding: 6px 8px; border-bottom: 1px solid var(--fc2-line); background: var(--ui-bg-sidebar, var(--ui-chat-surface-background)); }
.fc2-rail-list { min-width: 0; padding: 7px 8px 24px; }
.fc2-rail-calm { margin: 0 0 8px; padding: 8px 12px; color: var(--fc2-fg-1); }
.fc2-rail-calm[data-note="needs"] { margin-bottom: 4px; padding: 2px 12px; font-size: var(--fc2-t12); line-height: 16px; }
.fc2-rail-more { margin: 4px 8px; }
.fc2-rail .fc2-state { padding: 24px 12px; }
/* Whatever a deliberate move brings to the top lands under the sticky bar, however tall it wraps. */
.fc2-rail-list * { scroll-margin-top: calc(var(--fc2-head-h, 0px) + 7px); }
/* The pending count and Next, at the end of the bar (on a line of its own where the bar has no room). */
.fc2-rail-pending { display: flex; align-items: center; gap: 8px; margin-left: auto; }
.fc2-rail-head:has(> .fc2-rail-pending) > .fc2-nav-link { margin-left: 0; }
.fc2-cue { display: inline-flex; align-items: center; gap: 4px; flex: none; color: color-mix(in srgb, var(--fc2-warn) 40%, var(--fc2-fg-0)); font-size: var(--fc2-t12); font-weight: 600; line-height: 16px; font-variant-numeric: tabular-nums; }
.fc2-cue > .fc2-g { width: 9px; height: 9px; }
.fc2-done .fc2-disc-btn > .fc2-cue { margin-left: auto; }
.fc2-rail-head > .fc2-nav-link { margin-left: auto; flex: none; }
.fc2-rail-scope { display: flex; min-width: 0; }
.fc2-rail-scope > .fc2-seg { border-color: transparent; background: none; }
.fc2-rail-scope .fc2-seg-btn { font-weight: 400; }
.fc2-rail .fc2-seg-btn:disabled { opacity: .55; cursor: default; }
.fc2-rail .fc2-seg-btn:disabled:hover { color: var(--fc2-fg-2); }
.fc2-seg-n[data-need="true"] { display: inline-flex; align-items: center; gap: 3px; color: color-mix(in srgb, var(--fc2-warn) 60%, var(--fc2-fg-0)); }
.fc2-rail-hint { flex: 1 0 100%; margin: 0; color: var(--fc2-fg-2); font-size: var(--fc2-t12); line-height: 16px; }
.fc2-rail-group { margin: 0; padding: 8px 8px 2px; color: var(--fc2-fg-2); font-size: var(--fc2-t12); font-weight: 600; line-height: 16px; list-style: none; }
/* Pending questions under what they are about: one amber row each (diamond, question, chevron), its review in place. */
.fc2-asks { gap: 0; margin: 2px 0 4px; border-block: 1px solid var(--fc2-hair); background: color-mix(in srgb, var(--fc2-warn) 6%, var(--fc2-rail-bg)); }
.fc2-u > .fc2-asks { margin: 3px 0 -2px; border-bottom: 0; border-radius: 0 0 5px 5px; }
.fc2-u[data-open="true"] > .fc2-asks { margin-bottom: 0; border-radius: 0; }
.fc2-asks > .fc2-item + .fc2-item { border-top: 1px solid var(--fc2-hair); }
.fc2-asks > .fc2-item > .fc2-item-main .fc2-item-title { color: color-mix(in srgb, var(--fc2-warn) 40%, var(--fc2-fg-0)); }
.fc2-shared { margin: 4px 0 2px 26px; }
/* Questions outside the workstreams on show: one card per workstream or repository, named like one. */
.fc2-outside { margin: 14px -4px 0; border: 1px solid var(--fc2-ws-edge); border-radius: var(--fc2-r3); overflow: clip; }
.fc2-outside-h { display: flex; flex-wrap: wrap; align-items: baseline; gap: 0 8px; margin: 0; padding: 6px 9px; font-size: var(--fc2-t13); font-weight: 600; line-height: 20px; overflow-wrap: anywhere; }
.fc2-outside-h > span { min-width: 0; }
.fc2-outside-note { color: var(--fc2-fg-1); font-size: var(--fc2-t12); font-weight: 400; line-height: 16px; }
.fc2-outside > .fc2-asks { margin: 0; border-bottom: 0; }
/* The shared inbox item, variant="rail": flat in its list; ActionControl density="compact". */
.fc2-item[data-variant="rail"] { min-width: 0; padding: 0; border: 0; border-radius: var(--fc2-r2); background: none; }
.fc2-item[data-variant="rail"] .fc2-item-main { grid-template-columns: minmax(0, 1fr); }
.fc2-item[data-variant="rail"] .fc2-item-head { gap: 8px; min-height: 28px; padding: 4px 8px; }
.fc2-item[data-variant="rail"] .fc2-item-head > .fc2-tone { margin-top: 5px; }
.fc2-item[data-variant="rail"] :is(.fc2-item-title, .fc2-item-sub, .fc2-item-context, .fc2-help, .fc2-err) { overflow-wrap: anywhere; }
.fc2-item[data-variant="rail"] .fc2-item-sub { font-size: var(--fc2-t12); line-height: 16px; color: var(--fc2-fg-2); }
.fc2-item-reason { margin: 0; padding: 0 8px 2px 27px; color: var(--fc2-fg-1); font-size: var(--fc2-t12); line-height: 16px; overflow-wrap: anywhere; }
.fc2-item[data-variant="rail"] .fc2-item-act { flex-direction: row; flex-wrap: wrap; align-items: flex-start; gap: 6px 8px; min-width: 0; max-width: none; padding: 2px 8px 6px 27px; }
.fc2-item[data-variant="rail"] .fc2-item-act > :is(.fc2-confirm, [data-confirmation="hold_or_sha"], [data-state="disabled"]) { flex: 1 1 100%; }
.fc2-item[data-variant="rail"] .fc2-item-body { gap: 10px; margin: 0; padding: 0 8px 6px 27px; border-top: 0; font-size: var(--fc2-t12); line-height: 16px; }
.fc2-item[data-variant="rail"] .fc2-item-context { margin: 0; }
.fc2-item[data-variant="rail"] .fc2-item-meta { padding: 0; }
.fc2-item[data-variant="rail"] .fc2-confirm { padding: 2px 0 4px; border: 0; background: none; }
/* An opened rail item: its intervention card (the row's head carries the headline in full), one step tighter. */
.fc2-item[data-variant="rail"] .fc2-iv { gap: 14px; font-size: var(--fc2-t12); line-height: 16px; }
.fc2-item[data-variant="rail"] .fc2-iv-opts { gap: 8px; }
.fc2-item[data-variant="rail"] .fc2-iv-resp { gap: 6px; }
/* An opened rail item's actions sit in its card, after the brief, aligned with it. */
.fc2-item[data-variant="rail"] .fc2-iv .fc2-item-act { padding: 0; }
/* A rejected round's owner choice: the effect, the equal outline pair (dismiss or undo, then Countersign), the handoff. */
.fc2-rej { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; min-width: 0; max-width: 100%; }
.fc2-rej > p { margin: 0; overflow-wrap: anywhere; }
.fc2-rej-status:empty { position: absolute; }  /* no gap, yet still a live region */
.fc2-rej-row { display: flex; flex-wrap: wrap; align-items: flex-start; gap: 6px 8px; min-width: 0; max-width: 100%; }
.fc2-rej-row .fc2-btn { max-width: 100%; white-space: normal; text-align: left; }
.fc2-rej .fc2-rej-row > :is(.fc2-item-act, .fc2-acts) { min-width: 0; max-width: 100%; margin: 0; padding: 0; }
.fc2-rej-na { margin: 0; }
.fc2-rej-hand { display: flex; flex-direction: column; align-items: stretch; gap: 8px; align-self: stretch; min-width: 0; margin-top: 4px; padding-top: 10px; border-top: 1px solid var(--fc2-line); }
.fc2-rej-hand > p { margin: 0; }
.fc2-rej-h { margin: 0; font-size: inherit; font-weight: 600; }
.fc2-rej-terms { margin: 0; padding-left: 12px; border-left: 2px solid var(--fc2-line-2); color: var(--fc2-fg-1); font: inherit; white-space: pre-wrap; overflow-wrap: anywhere; }
.fc2-rej-path { display: flex; flex-direction: column; gap: 4px; }
.fc2-rej-path textarea.fc2-in { width: 100%; font-family: var(--dt-font-mono, ui-monospace, monospace); font-size: var(--fc2-t12); overflow-wrap: anywhere; resize: vertical; }
.fc2-item[data-variant="rail"] .fc2-item-main > :is(.fc2-rej, .fc2-rej-na) { padding: 2px 8px 6px 27px; }
/* An open item reads as one block, as an open unit does: the same tint, nothing else. */
.fc2-asks > .fc2-item[data-variant="rail"][data-open="true"] { margin: 0; border-radius: 0; }
.fc2-item[data-variant="rail"][data-open="true"] { margin: 2px 0 6px; background: color-mix(in srgb, var(--fc2-bg-2) 62%, transparent); }
.fc2-item[data-variant="rail"] .fc2-iv-more .fc2-disc-body:not([hidden]) { padding: 2px 0 8px; }
.fc2-item[data-variant="rail"] .fc2-report--prose { padding: 8px 10px; font-size: var(--fc2-t12); line-height: 16px; }
.fc2-item[data-variant="rail"] .fc2-iv-state > .fc2-tone { height: 16px; }
.fc2-act[data-density="compact"] { gap: 4px; align-items: stretch; }
.fc2-act[data-density="compact"] > .fc2-btn { align-self: flex-start; }
.fc2-act[data-density="compact"] > .fc2-act-row { align-items: center; gap: 4px 12px; }
.fc2-act[data-density="compact"] .fc2-help { margin: 0; }
.fc2-act[data-density="compact"].fc2-confirm { gap: 8px; }
.fc2-act[data-density="compact"] :is(.fc2-in, textarea.fc2-in) { width: 100%; }
.fc2-act[data-density="compact"] textarea.fc2-in { min-height: 56px; }
.fc2-act-alt { align-self: flex-start; font-size: var(--fc2-t12); font-weight: 400; }
.fc2-rail .fc2-btn[aria-busy="true"] { cursor: progress; }
.fc2-handled { margin: 0 0 4px; padding: 0 4px; }
.fc2-handled .fc2-disc-btn { color: var(--fc2-fg-1); font-size: var(--fc2-t12); font-weight: 600; }
.fc2-handled .fc2-disc-body { padding: 2px 0 4px; }
.fc2-handled-list { gap: 2px; }
/* Maintenance · N: the Being handled disclosure, one step quieter. */
.fc2-handled[data-lane="maintenance"] .fc2-disc-btn { color: var(--fc2-fg-2); font-weight: 500; }
.fc2-item[data-lane="maintenance"] .fc2-item-title { font-weight: 500; color: var(--fc2-fg-1); }
/* A workstream card: a 10px outline spending 4px of the rail gutter (unit cards keep their width), 14px of clear rail
   between cards, then a head plate with a neutral start mark over a paper body. */
.fc2-rws { margin: 14px -4px 0; border: 1px solid var(--fc2-ws-edge); border-radius: var(--fc2-r3); }
.fc2-rws-cap { position: relative; padding: 5px 5px 7px 4px; border-radius: 9px 9px 0 0; background: var(--fc2-ws-head); }
.fc2-rws-cap:last-child { padding-block: 2px 5px; border-radius: 9px; }
.fc2-rws-cap::before { content: ""; position: absolute; left: 0; top: 8px; bottom: 8px; width: 4px; border-radius: 0 3px 3px 0; background: var(--fc2-ws-mark); }
/* The head carries the served status (never derived): needs_you amber, attention red, done a quiet green; light / dark. */
.fc2-rws[data-status="needs_you"] > .fc2-rws-cap { background: light-dark(color-mix(in srgb, var(--fc2-warn) 11%, var(--fc2-ws-head)), color-mix(in srgb, var(--fc2-warn) 14%, var(--fc2-ws-head))); }
.fc2-rws[data-status="attention"] > .fc2-rws-cap { background: light-dark(color-mix(in srgb, var(--fc2-bad) 6%, var(--fc2-ws-head)), color-mix(in srgb, var(--fc2-bad) 10%, var(--fc2-ws-head))); }
.fc2-rws[data-status="done"] > .fc2-rws-cap { background: light-dark(color-mix(in srgb, var(--fc2-ok) 5%, var(--fc2-ws-head)), color-mix(in srgb, var(--fc2-ok) 6%, var(--fc2-ws-head))); }
.fc2-rws-head { display: flex; align-items: flex-start; gap: 2px; }
.fc2-rws-title { flex: 1 1 auto; min-width: 0; margin: 0; font-size: 16px; }
.fc2-rws-toggle { display: flex; align-items: flex-start; gap: 6px; width: 100%; min-height: 28px; padding: 4px 4px 4px 6px; border: 0; border-radius: var(--fc2-r2); background: none; color: var(--fc2-fg-0); font: inherit; font-weight: 700; line-height: 21px; letter-spacing: -.25px; text-align: left; cursor: pointer; }
.fc2-rws-toggle:hover { background: var(--fc2-bg-2); }
.fc2-rws-toggle > .fc2-chev { margin-top: 4px; color: var(--fc2-fg-2); }
.fc2-rws-name { min-width: 0; overflow-wrap: anywhere; }
/* The served status · reason (a flat word, its tone glyph or a collapsed workstream's running mark in the gutter under
   the chevron) and Units x/y at the end, open or collapsed; a long reason wraps in its row. Words on a tinted head mix
   less tone than the rail's 53% so they stay AA (about 5.6:1 or more) over the amber, red and green plates. */
.fc2-rws-meta { position: relative; display: flex; flex-wrap: wrap; align-items: center; gap: 2px 6px; min-width: 0; min-height: 18px; padding: 0 5px 0 26px; color: var(--fc2-fg-1); font-size: var(--fc2-t12); line-height: 16px; font-variant-numeric: tabular-nums; }
.fc2-rws-meta > .fc2-badge { flex: 0 1 auto; min-width: 0; height: auto; padding: 0; border: 0; background: none; color: color-mix(in srgb, var(--fc2-tone) 40%, var(--fc2-fg-0)); font-size: inherit; font-weight: 600; white-space: normal; }
.fc2-rws-meta > .fc2-badge > .fc2-g { position: absolute; left: 7.5px; top: 2.5px; }
.fc2-rws-count { margin-left: auto; white-space: nowrap; }
.fc2-rws-count > b { color: var(--fc2-fg-0); font-weight: 600; }
.fc2-rws-menu-wrap { position: relative; display: flex; flex-direction: column; align-items: flex-end; flex: none; }
.fc2-rws-menu-wrap:has(> .fc2-rws-confirm) { flex: 1 1 100%; }
.fc2-rws-menu-btn { min-width: 28px; padding: 1px 4px; color: var(--fc2-fg-2); }
.fc2-rws-menu { position: absolute; top: 28px; right: 0; z-index: 5; display: flex; flex-direction: column; min-width: 200px; padding: 4px; border: 1px solid var(--fc2-line-2); border-radius: var(--fc2-r3); background: var(--ui-bg-elevated, var(--ui-chat-surface-background)); box-shadow: 0 4px 12px light-dark(color-mix(in srgb, var(--ui-text-primary) 14%, transparent), color-mix(in srgb, var(--ui-bg-sidebar, var(--ui-bg-chrome)) 42%, transparent)); }
.fc2-rws-menu-item { min-height: 28px; padding: 4px 8px; border: 0; border-radius: var(--fc2-r2); background: none; color: var(--fc2-fg-0); font: inherit; font-size: var(--fc2-t13); text-align: left; cursor: pointer; }
.fc2-rws-menu-item:hover { background: var(--fc2-bg-2); }
.fc2-rws-head:has(.fc2-rws-confirm) { flex-wrap: wrap; }
.fc2-rws-confirm { align-self: stretch; margin: 4px 0; font-size: var(--fc2-t12); line-height: 16px; }
.fc2-rws-sum { margin: 0; padding: 0 8px 4px 30px; color: var(--fc2-fg-2); font-size: var(--fc2-t12); line-height: 16px; }
.fc2-frame { display: flex; flex-wrap: wrap; gap: 0 6px; margin: 0; padding: 0 8px 4px 30px; list-style: none; color: var(--fc2-fg-2); font-size: var(--fc2-t12); line-height: 16px; }
.fc2-frame li + li::before { content: "\\2192"; margin-right: 6px; }
/* The paper body: unit cards 3px inside the outline (the gutter the card spent), the Decisions foot full width. */
.fc2-rws-body { padding: 3px 3px 6px; }
.fc2-rws-units { margin: 0; padding: 0; list-style: none; }
/* Done · N: the trailing group of served merged / closed units, a quiet disclosure under the rest. */
.fc2-rws-body .fc2-done { margin-top: 4px; }
.fc2-rws-body .fc2-done .fc2-disc-btn { width: 100%; min-height: 26px; padding: 0 7px; color: var(--fc2-fg-2); font-size: var(--fc2-t12); font-weight: 600; }
.fc2-rws-body .fc2-done .fc2-disc-body { padding: 0; }
.fc2-urow { display: flex; align-items: center; gap: 8px; width: 100%; min-width: 0; min-height: 32px; padding: 4px 8px; border: 0; border-radius: var(--fc2-r2); background: none; color: var(--fc2-fg-0); font: inherit; font-size: var(--fc2-t13); text-align: left; cursor: pointer; transition: background-color var(--fc2-dur) var(--fc2-ease); }
.fc2-urow:hover { background: var(--fc2-bg-2); }
.fc2-urow-title { flex: 1 1 auto; min-width: 0; overflow-wrap: anywhere; }
.fc2-urow-run { display: inline-flex; align-items: center; gap: 6px; flex: none; }
.fc2-urow-time { flex: none; color: var(--fc2-fg-2); font-size: var(--fc2-t12); font-variant-numeric: tabular-nums; }
/* Signal Spine (fc2 ROUND 2): a unit is a disclosure row (opens in place) with line 2 (its open-in-dashboard icon at
   the right) and its retry line under it. */
.fc2-rail { container: fc2rail / inline-size; }
.fc2-u { margin-top: 7px; padding: 2px 0; border: 1px solid var(--fc2-edge); border-radius: var(--fc2-r2); background: var(--fc2-rail-bg); }
/* A unit head (title row and line 2) carries its served activity (never its tone): needs_you amber (a pending
   question's hue), attention red, merged a quiet green; light / dark. The tray paints paper over the rest. */
.fc2-u[data-activity="needs_you"] { background: color-mix(in srgb, var(--fc2-warn) 8%, var(--fc2-rail-bg)); }
.fc2-u[data-activity="attention"] { background: light-dark(color-mix(in srgb, var(--fc2-bad) 5%, var(--fc2-rail-bg)), color-mix(in srgb, var(--fc2-bad) 8%, var(--fc2-rail-bg))); }
.fc2-u[data-activity="merged"] { background: light-dark(color-mix(in srgb, var(--fc2-ok) 4%, var(--fc2-rail-bg)), color-mix(in srgb, var(--fc2-ok) 5%, var(--fc2-rail-bg))); }
.fc2-urow-need { display: inline-flex; align-items: center; gap: 4px; flex: none; margin-top: 2px; color: color-mix(in srgb, var(--fc2-warn) 40%, var(--fc2-fg-0)); font-size: var(--fc2-t11); font-weight: 600; line-height: 16px; white-space: nowrap; }
.fc2-urow-need > .fc2-g { width: 9px; height: 9px; }
.fc2-urow { display: grid; grid-template-columns: 14px minmax(0, 1fr) auto; align-items: start; gap: 0 5px; padding: 2px 6px; min-height: 24px; font-weight: 600; }
.fc2-urow > .fc2-chev { margin-top: 3px; color: var(--fc2-fg-2); }
.fc2-urow-time { color: var(--fc2-fg-1); }
/* Line 2 on every unit, aligned under its title (outside the toggle): spine, served word, change, merge date. It wraps
   within the row; it is never cut. */
.fc2-urow-sub { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: start; gap: 0 2px; min-width: 0; min-height: 24px; padding: 0 2px 0 25px; color: var(--fc2-fg-1); font-size: var(--fc2-t11); line-height: 16px; }
.fc2-urow-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 0 6px; min-width: 0; min-height: 24px; }
.fc2-urow-meta > .fc2-spine { height: 16px; }
.fc2-urow-badge { min-width: 0; font-weight: 600; overflow-wrap: anywhere; }
.fc2-urow-badge[data-tone="ok"] { color: color-mix(in srgb, var(--fc2-ok) 53%, var(--fc2-fg-0)); }
.fc2-urow-badge[data-tone="bad"] { color: color-mix(in srgb, var(--fc2-bad) 53%, var(--fc2-fg-0)); }
.fc2-urow-badge[data-tone="warn"] { color: color-mix(in srgb, var(--fc2-warn) 53%, var(--fc2-fg-0)); }
.fc2-urow-pr { flex: 0 1 auto; min-width: 0; color: var(--fc2-fg-1); overflow-wrap: anywhere; }
.fc2-urow-meta > .fc2-link.fc2-urow-pr { justify-content: center; min-width: 24px; min-height: 24px; font-size: var(--fc2-t11); }
.fc2-urow-date { flex: none; font-variant-numeric: tabular-nums; }
/* A merged or done unit's checkmark leads its title. */
.fc2-urow-title > .fc2-spine-step { margin-right: 6px; vertical-align: -1px; }
.fc2-sp-row:focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: -2px; }
.fc2-u-body { display: grid; grid-template-columns: minmax(0, 1fr); gap: 2px; margin: 3px 0 -2px; padding: 2px 5px; border-top: 1px solid var(--fc2-edge); border-radius: 0 0 5px 5px; background: var(--fc2-rail-bg); }
.fc2-u-body .fc2-sp-row { grid-template-columns: 12px minmax(0, 1fr) 10px; gap: 0 4px; min-height: 24px; padding: 2px 0; font-size: var(--fc2-t11); letter-spacing: -.15px; }
.fc2-u-body .fc2-sp-row > .fc2-chev { width: 10px; height: 10px; margin-top: 5px; }
.fc2-u-body .fc2-sp-row[aria-expanded="true"] { background: none; box-shadow: none; }
.fc2-u-body .fc2-sp-row[aria-expanded="true"] .fc2-sp-name { color: var(--fc2-fg-0); font-weight: 600; }
.fc2-u-body .fc2-sp-state { font-size: inherit; }
.fc2-u-body .fc2-sp-stage[data-tone="pass"] .fc2-sp-state { color: color-mix(in srgb, var(--fc2-ok) 53%, var(--fc2-fg-0)); font-weight: 500; }
.fc2-u-body .fc2-sp-live:empty { display: none; }
/* A shut stage is one line: its cells and settled time show with its detail. */
.fc2-u-body .fc2-sp-row[aria-expanded="false"] > .fc2-sp-cells { display: none; }
.fc2-u-body :is(.fc2-sp-live, .fc2-sp-peek) { margin: 0 0 4px 16px; }
.fc2-u-body :is(.fc2-sp-cells, .fc2-sp-live, .fc2-sp-peek, .fc2-lanes, .fc2-ln, .fc2-ck, .fc2-sp-more, .fc2-facts, .fc2-nav-link, .fc2-pn, .fc2-ctx) { font-size: var(--fc2-t11); }
.fc2-u-need { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; margin: 0 2px; padding: 8px 10px; border: 1px solid color-mix(in srgb, var(--fc2-warn) 40%, transparent); border-radius: var(--fc2-r2); background: color-mix(in srgb, var(--fc2-warn) 8%, transparent); font-size: var(--fc2-t12); line-height: 16px; }
.fc2-u-need > p { margin: 0; }
.fc2-rws-body > .fc2-u-need { margin: 0 8px 6px 30px; }
/* The card's foot under a full-width hairline; its chevron flush with the unit rows' (6px + the button's 4px, as 3px +
   a unit's 1px outline + its row's 6px); rows at 16px. */
.fc2-rws-dec { margin: 6px -3px -6px; padding: 1px 3px 2px 6px; border-top: 1px solid var(--fc2-hair); font-size: var(--fc2-t12); }
.fc2-rws-dec .fc2-disc-btn { width: 100%; min-height: 26px; }
.fc2-rws-dec .fc2-disc-body { padding: 0 0 4px 14px; }
.fc2-rws-dec .fc2-decisions { margin: 0; padding: 0; list-style: none; }
/* Unit dependencies (served plan and reasons): the quiet Dependencies row under Define and Design, each card's lines
   under line 2 (before its tray), the dashed Planned · No card yet group, the Queued badge as its reason's control. */
.fc2-rws-deps { margin: 3px -3px 0; padding: 1px 3px 1px 6px; border-block: 1px solid var(--fc2-hair); font-size: var(--fc2-t12); }
.fc2-rws-deps .fc2-disc-btn { width: 100%; min-height: 26px; color: var(--fc2-fg-1); font-weight: 500; }
.fc2-rws-deps-n { color: var(--fc2-fg-1); font-weight: 400; white-space: pre; }
:is(.fc2-dep, .fc2-dep-planned) { color: var(--fc2-fg-1); font-size: var(--fc2-t12); line-height: 17px; text-wrap: pretty; }
:is(.fc2-dep, .fc2-dep-node) { display: flex; flex-direction: column; align-items: flex-start; min-width: 0; }
.fc2-dep { margin: 2px 7px 3px 25px; padding-top: 3px; border-top: 1px solid var(--fc2-hair); }
:is(.fc2-dep, .fc2-dep-node, .fc2-dep-planned) p { margin: 0; }
.fc2-dep-why { color: var(--fc2-fg-0); }
.fc2-dep-note { padding: 3px 0 1px; }
.fc2-dep-ref { max-width: 100%; padding: 3px 0; color: var(--fc2-fg-0); overflow-wrap: anywhere; }
.fc2-rail .fc2-link.fc2-dep-ref { min-width: 24px; min-height: 24px; font-weight: 400; text-decoration-color: var(--fc2-edge); }
.fc2-rail .fc2-link.fc2-dep-ref:hover { text-decoration-color: currentColor; }
.fc2-dep-planned { margin: 9px 0 1px; padding: 7px 7px 3px 25px; border-top: 1px dashed var(--fc2-edge); }
.fc2-dep-nodes { margin: 0; padding: 0; list-style: none; }
.fc2-dep-node { padding: 2px 0 4px; }
.fc2-dep-title { margin: 2px 0 1px; color: var(--fc2-fg-0); font-size: var(--fc2-t13); overflow-wrap: anywhere; }
/* A Queued badge with a served reason is its reason's control: the badge word, solidly underlined, 24 by 24 px. */
.fc2-rail .fc2-urow-meta > .fc2-link.fc2-urow-badge { justify-content: center; min-width: 24px; min-height: 24px; font-weight: 600; text-decoration-color: currentColor; text-underline-offset: 2px; }
.fc2-rail .fc2-urow-meta > .fc2-link.fc2-urow-badge:not([data-tone]) { color: inherit; }
.fc2-rws-units > .fc2-u[data-lit="true"] { background: color-mix(in srgb, var(--ui-base, var(--fc2-fg-0)) 7%, var(--fc2-rail-bg)); box-shadow: inset 3px 0 0 var(--fc2-ws-mark); }
@media (prefers-reduced-motion: no-preference) { .fc2-rws-units > .fc2-u[data-lit="true"] { animation: fc2-lit 1.2s var(--fc2-ease); } }
@keyframes fc2-lit { from { background: color-mix(in srgb, var(--ui-base, var(--fc2-fg-0)) 18%, var(--fc2-rail-bg)); } }
@media (forced-colors: active) { .fc2-rws-units > .fc2-u[data-lit="true"] { outline: 2px solid Highlight; } .fc2-rws-deps, .fc2-dep { border-color: CanvasText; } }
.fc2-sp { margin: 0; padding: 0; list-style: none; }
.fc2-sp-stage { position: relative; }
.fc2-sp--framing .fc2-sp-stage:not(:last-child)::before { content: ""; position: absolute; left: 10px; top: 23px; bottom: -5px; width: 1px; background: var(--fc2-line-2); }
.fc2-sp-row { display: grid; grid-template-columns: 11px minmax(0, 1fr) 14px; gap: 0 8px; align-items: start; width: 100%; min-height: 28px; padding: 4px 4px 4px 5px; border: 0; border-radius: var(--fc2-r2); background: none; color: var(--fc2-fg-0); font: inherit; font-size: var(--fc2-t13); text-align: left; cursor: pointer; transition: background-color var(--fc2-dur) var(--fc2-ease); }
.fc2-sp-row > .fc2-spine-step { height: 20px; }
.fc2-sp-row[aria-expanded="true"] { background: var(--fc2-bg-2); box-shadow: inset 0 0 0 1px var(--fc2-line); }
.fc2-sp-row:hover { background: var(--fc2-bg-2); }
.fc2-sp-row > .fc2-chev { margin-top: 3px; color: var(--fc2-fg-2); }
/* Title, served chips, then the state word at the end of the line; chips and the word wrap as whole items. */
.fc2-sp-name { display: flex; flex-wrap: wrap; align-items: center; gap: 0 6px; min-width: 0; font-weight: 500; line-height: 20px; }
.fc2-sp-name > span:first-child { min-width: 0; overflow-wrap: anywhere; }
.fc2-sp-state { margin-left: auto; color: var(--fc2-fg-0); font-size: var(--fc2-t12); font-weight: 500; white-space: nowrap; }
.fc2-sp-stage[data-tone="pass"] .fc2-sp-state, .fc2-sp-stage[data-tone="skipped"] .fc2-sp-state { color: var(--fc2-fg-1); font-weight: 400; }
.fc2-sp-stage[data-tone="hold"] .fc2-sp-state { font-weight: 600; }
.fc2-sp-stage[data-tone="fail"] .fc2-sp-state { color: color-mix(in srgb, var(--fc2-bad) 53%, var(--fc2-fg-0)); }
.fc2-sp-stage[data-tone="warn"] .fc2-sp-state { color: color-mix(in srgb, var(--fc2-warn) 53%, var(--fc2-fg-0)); }
.fc2-sp-stage:is([data-status="pending"], [data-status="skipped"]) .fc2-sp-name { color: var(--fc2-fg-1); font-weight: 400; }
/* A waiting stage (something served, nothing running) keeps full-strength text; only a stage with nothing yet mutes. */
.fc2-sp-stage[data-tone="hold"] .fc2-sp-name { color: var(--fc2-fg-0); font-weight: 500; }
.fc2-sp-stage[data-tone="idle"] .fc2-sp-state { color: var(--fc2-fg-1); font-weight: 400; }
.fc2-sp-time { margin-left: auto; font-size: var(--fc2-t12); font-variant-numeric: tabular-nums; color: var(--fc2-fg-1); }
.fc2-sp-cells { grid-column: 2 / -1; display: flex; flex-wrap: wrap; align-items: baseline; gap: 0 10px; min-width: 0; padding: 0 2px 2px 0; color: var(--fc2-fg-1); font-size: var(--fc2-t12); line-height: 18px; font-variant-numeric: tabular-nums; }
/* The Merge Gate evidence: label above its word, three columns; only a served ok cell's word is green. */
.fc2-sp-cells[data-stage="merge_gate"] { align-items: start; gap: 2px 12px; }
.fc2-sp-cells[data-stage="merge_gate"] > .fc2-cell { display: grid; grid-template-columns: auto minmax(0, auto); column-gap: 4px; align-items: center; max-width: 100%; white-space: normal; overflow-wrap: anywhere; }
.fc2-sp-cells[data-stage="merge_gate"] > .fc2-cell > span:not(.fc2-tone):not(.fc2-cell-v) { grid-row: 1; grid-column: 1 / -1; }
.fc2-sp-cells[data-stage="merge_gate"] > .fc2-cell > .fc2-tone { grid-row: 2; }
.fc2-sp-cells[data-stage="merge_gate"] > .fc2-cell > .fc2-cell-v { grid-row: 2; }
.fc2-sp-cells[data-stage="merge_gate"] > .fc2-cell[data-tone="ok"] > .fc2-cell-v { color: color-mix(in srgb, var(--fc2-ok) 53%, var(--fc2-fg-0)); }
.fc2-sp-cells:empty { display: none; }
.fc2-cell { display: inline-flex; align-items: center; gap: 4px; min-width: 0; white-space: nowrap; }
.fc2-cell-v { color: var(--fc2-fg-0); font-variant-numeric: tabular-nums; }
.fc2-sp-live, .fc2-sp-peek { min-width: 0; margin: 0 4px 4px 24px; }
.fc2-sp-peek { display: flex; flex-direction: column; align-items: stretch; gap: 6px; padding: 2px 0 6px; font-size: var(--fc2-t12); line-height: 16px; }
.fc2-sp-peek > :is(p, ul, ol) { margin: 0; }
.fc2-sp-more { margin: 0; color: var(--fc2-fg-1); font-size: var(--fc2-t12); line-height: 16px; }
.fc2-facts { display: flex; flex-wrap: wrap; align-items: center; gap: 0 6px; margin: 0; color: var(--fc2-fg-1); font-size: var(--fc2-t12); line-height: 20px; }
.fc2-facts > span + span::before { content: "\\00b7"; margin-right: 6px; color: var(--fc2-fg-2); }
/* CI evidence: the last successful observation (tabular UTC), historical facts (fg-1, no verdict colour) and the
   request / state lines, each on its own line; wraps instead of clipping at the 260px rail. */
.fc2-ci-time { margin: 0 0 6px; color: var(--fc2-fg-1); font-size: var(--fc2-t12); line-height: 16px; overflow-wrap: anywhere; }
.fc2-ci-time time { color: var(--fc2-fg-0); font-variant-numeric: tabular-nums; }
.fc2-ci-note { display: flex; flex-direction: column; gap: 2px; text-wrap: pretty; overflow-wrap: anywhere; }
.fc2-ci-last { color: var(--fc2-fg-1); }
.fc2-cell[data-tone="muted"] > .fc2-cell-v { color: var(--fc2-fg-1); white-space: normal; }
.fc2-u-body :is(.fc2-ci-time, .fc2-ci-note) { font-size: var(--fc2-t11); }
/* Lanes: one grid across every check group (glyph / name / word / end-aligned duration), so durations line up. */
.fc2-lanes { display: grid; grid-template-columns: 11px minmax(0, 1fr) fit-content(40%) max-content; gap: 0 6px; align-items: center; font-size: var(--fc2-t12); line-height: 16px; }
.fc2-lanes > .fc2-lanes-l { grid-column: 1 / -1; display: grid; grid-template-columns: subgrid; }
.fc2-lanes-l, .fc2-ck-list { min-width: 0; margin: 0; padding: 0; list-style: none; }
.fc2-ln { display: grid; grid-template-columns: 11px minmax(0, 1fr) auto auto; gap: 0 6px; align-items: center; min-height: 20px; font-size: var(--fc2-t12); line-height: 16px; }
.fc2-lanes .fc2-ln { grid-column: 1 / -1; grid-template-columns: subgrid; }
.fc2-ln-name { padding-block: 2px; overflow-wrap: anywhere; }
.fc2-ln-model { padding-block: 2px; font: 400 var(--fc2-t12)/16px var(--dt-font-mono, ui-monospace, monospace); overflow-wrap: anywhere; }
.fc2-ln-word { color: var(--fc2-fg-1); overflow-wrap: anywhere; }
.fc2-ln-word:is([data-tone="ok"], [data-tone="bad"], [data-tone="warn"]) { color: color-mix(in srgb, var(--fc2-tone, var(--fc2-fg-1)) 53%, var(--fc2-fg-0)); }
.fc2-ln-word[data-tone="ok"] { --fc2-tone: var(--fc2-ok); }
.fc2-ln-word[data-tone="bad"] { --fc2-tone: var(--fc2-bad); }
.fc2-ln-word[data-tone="warn"] { --fc2-tone: var(--fc2-warn); }
.fc2-ln-word[data-tone="info"] { color: var(--fc2-fg-0); font-weight: 600; }
.fc2-ln > .fc2-timer { justify-self: end; white-space: nowrap; }
.fc2-sp-peek .fc2-item-act { align-items: flex-start; max-width: none; padding: 0; }
.fc2-sp-peek .fc2-act > .fc2-help { color: var(--fc2-fg-1); }
.fc2-ck { display: grid; grid-template-columns: 11px minmax(0, 1fr) auto; gap: 0 6px; align-items: center; min-height: 20px; font-size: var(--fc2-t12); line-height: 16px; }
.fc2-ck > code { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fc2-ck > .fc2-ci-last { grid-row: 2; grid-column: 2 / -1; }
.fc2-ck-x { display: inline-flex; align-items: center; gap: 6px; color: var(--fc2-fg-1); font-variant-numeric: tabular-nums; }
.fc2-ck-x .fc2-link { min-height: 20px; font-size: var(--fc2-t12); }
.fc2-sp-peek .fc2-cmd { align-self: flex-start; }
.fc2-rws-need { display: flex; flex-wrap: wrap; align-items: center; gap: 2px 8px; margin: 0; padding: 0 8px 6px 30px; }
/* A need the inbox does not hold: one "Action in dashboard" line, never a second control. First child of the
   unit body. */
.fc2-u-pointer { display: flex; flex-wrap: wrap; align-items: center; gap: 0 6px; min-height: 24px; margin: 0 2px; padding: 0 8px; color: var(--fc2-fg-1); font-size: var(--fc2-t12); line-height: 16px; }
.fc2-u-pointer .fc2-link { min-height: 24px; font-size: var(--fc2-t12); }
.fc2-rws-body > .fc2-u-pointer { margin: 0 8px 2px 22px; }
.fc2-rws-live { padding: 0 8px 4px 30px; }
/* == fc2:rail-history == One home for a unit's round and retry counts (its head's third line), one row grammar for
   Build, Mechanical Verification and AI Verification (current rows, a quiet rerun line, earlier rounds under one
   hairline), Specialist reviews, and 24×24 open-in-dashboard icons that add no row. */
.fc2-dash-ic { display: inline-flex; align-items: center; justify-content: center; flex: none; width: 24px; height: 24px; min-width: 24px; min-height: 24px; padding: 0; border-radius: var(--fc2-r1); color: var(--fc2-fg-1); }
.fc2-dash-ic:hover, .fc2-dash-ic:focus-visible { color: var(--fc2-fg-0); background: var(--fc2-bg-2); }
.fc2-dash-ic:focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: -2px; }
.fc2-dash-ic[aria-current="page"] { color: var(--fc2-fg-0); }
.fc2-dash-svg { width: 11px; height: 11px; fill: none; stroke: currentColor; stroke-width: 1.45; stroke-linecap: round; stroke-linejoin: round; }
.fc2-sp-hd { display: flex; align-items: flex-start; gap: 2px; min-width: 0; }
.fc2-sp-hd > .fc2-sp-row { flex: 1 1 auto; min-width: 0; }
.fc2-sp-stage[data-open="false"] > .fc2-sp-hd > .fc2-dash-ic { visibility: hidden; }
.fc2-sp-stage[data-open="false"] > .fc2-sp-hd:is(:hover, :focus-within) > .fc2-dash-ic { visibility: visible; }
.fc2-rt { display: flex; flex-wrap: wrap; align-items: center; gap: 0 8px; min-height: 18px; margin: -2px 0 0; padding: 0 6px 3px 25px; color: var(--fc2-fg-1); font-size: var(--fc2-t11); line-height: 16px; }
.fc2-rt b { color: var(--fc2-fg-0); font-weight: 600; font-variant-numeric: tabular-nums; }
.fc2-rt-marks { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 3px 4px; min-height: 16px; }
.fc2-rt-marks .fc2-g { width: 10px; height: 10px; }
.fc2-u-body .fc2-lanes { grid-template-columns: 11px minmax(0, 1fr) max-content max-content; }
.fc2-u-body .fc2-lanes[data-timed="false"] { grid-template-columns: 11px minmax(0, 1fr) max-content; }
.fc2-u-body .fc2-ln-word { justify-self: end; text-align: right; font-variant-numeric: tabular-nums; }
.fc2-ln-end { display: inline-flex; flex-wrap: wrap; justify-content: flex-end; gap: 0 6px; justify-self: end; }
.fc2-ln-att { color: var(--fc2-fg-1); font-variant-numeric: tabular-nums; }
.fc2-sr-link { margin: 0; }
.fc2-u-body .fc2-ln-word[data-span="end"] { grid-column: 3 / -1; }
.fc2-ln-sub { grid-column: 2 / -1; display: flex; flex-wrap: wrap; align-items: center; gap: 0 5px; margin-top: -3px; padding-bottom: 3px; min-width: 0; color: var(--fc2-fg-1); line-height: 16px; }
/* The counts line: 16 px of an inner box whose sentence wraps to a second line when it does not fit; the compact form
   sits 32 px above that box's end, so it is in view exactly then (and above the clip when the sentence fits). */
.fc2-rc { grid-column: 2 / -1; display: block; min-width: 0; height: 16px; margin: -2px 0 3px; overflow: hidden; color: var(--fc2-fg-1); font-size: var(--fc2-t11); line-height: 16px; font-variant-numeric: tabular-nums; }
.fc2-rc-in { position: relative; display: flex; flex-wrap: wrap; }
.fc2-rc-in::before { content: ""; flex: 0 0 1px; height: 16px; }
.fc2-rc-in::after { content: attr(data-short); content: attr(data-short) / ""; position: absolute; top: calc(100% - 32px); left: 0; max-width: 100%; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.fc2-rc-full { flex: none; margin-left: -1px; white-space: nowrap; }
.fc2-stop { min-width: 0; color: var(--fc2-fg-1); line-height: 16px; overflow-wrap: anywhere; text-wrap: pretty; }
.fc2-ln > .fc2-stop { grid-column: 2 / -1; padding-bottom: 3px; }
.fc2-pasts { display: flex; flex-direction: column; flex: 1 1 100%; min-width: 0; margin: 0; padding: 0; list-style: none; }
.fc2-past { display: grid; grid-template-columns: 11px minmax(0, 1fr) max-content; gap: 0 8px; align-items: center; min-height: 20px; color: var(--fc2-fg-1); font-size: var(--fc2-t12); line-height: 16px; overflow-wrap: anywhere; }
.fc2-past-row { padding: 2px 8px; border-left: 2px solid var(--fc2-line); }
.fc2-was { display: inline-flex; align-items: center; gap: 3px; white-space: nowrap; font-variant-numeric: tabular-nums; }
:is(.fc2-was, .fc2-hc) .fc2-g { width: 9px; height: 9px; }
.fc2-ln-grp { grid-column: 1 / -1; padding-top: 1px; color: var(--fc2-fg-1); font-weight: 500; line-height: 17px; }
.fc2-ln-grp[data-tone="bad"] { color: color-mix(in srgb, var(--fc2-bad) 53%, var(--fc2-fg-0)); font-weight: 600; }
.fc2-fnd { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; overflow-wrap: anywhere; }
.fc2-ctx { display: flex; flex-wrap: wrap; align-items: center; gap: 0 4px; margin: 0; color: var(--fc2-fg-1); line-height: 16px; }
.fc2-pn { display: flex; flex-wrap: wrap; gap: 0 8px; margin: 0; color: var(--fc2-fg-1); line-height: 18px; }
.fc2-pn-cons { color: var(--fc2-fg-0); font-weight: 600; white-space: nowrap; }
.fc2-pn-cons:is([data-tone="ok"], [data-tone="bad"], [data-tone="warn"]) { color: color-mix(in srgb, var(--fc2-tone) 53%, var(--fc2-fg-0)); }
.fc2-pn-cons[data-tone="ok"] { --fc2-tone: var(--fc2-ok); }
.fc2-pn-cons[data-tone="bad"] { --fc2-tone: var(--fc2-bad); }
.fc2-pn-cons[data-tone="warn"] { --fc2-tone: var(--fc2-warn); }
.fc2-pn-note { flex: 1 1 100%; min-width: 0; overflow-wrap: anywhere; }
.fc2-hist { margin-top: 2px; padding-top: 4px; border-top: 1px solid var(--fc2-hair); }
.fc2-hist-more { margin: 0; color: var(--fc2-fg-1); line-height: 18px; }
.fc2-hist-t { width: 100%; border-collapse: collapse; color: var(--fc2-fg-1); font-size: var(--fc2-t11); line-height: 18px; font-variant-numeric: tabular-nums; }
.fc2-hist-t :is(th, td) { padding: 0 10px 0 0; font-weight: 400; text-align: left; vertical-align: top; }
.fc2-hist-t :is(th, td):last-child { padding-right: 0; }
.fc2-hist-t :is(th, td):first-child { width: 1%; white-space: nowrap; }
.fc2-hist-t thead th { font-weight: 500; white-space: nowrap; }
.fc2-hist-t tbody th { color: var(--fc2-fg-0); font-weight: 600; }
.fc2-hist-t[data-eq="true"] :is(th, td):nth-child(2) { width: 46%; }
.fc2-hist-t [data-kind="time"] { text-align: right; white-space: nowrap; }
.fc2-hist-t [data-kind="names"] { overflow-wrap: anywhere; }
.fc2-hc { display: inline-flex; align-items: center; gap: 4px; white-space: nowrap; }
@media (forced-colors: active) { .fc2-hist { border-color: CanvasText; } }
@container fc2rail (max-width: 299px) {
  .fc2-sp-cells { column-gap: 6px; }
  .fc2-sp-cells[data-stage="merge_gate"] { column-gap: 6px; font-size: var(--fc2-t11); }
}
@media (forced-colors: active) { :is(.fc2-u-need, .fc2-u, .fc2-u-body, .fc2-rws, .fc2-rws-dec) { border-color: CanvasText; } :is(.fc2-sp-stage:not(:last-child), .fc2-rws-cap)::before { background: CanvasText; } }
.fc2-rail-empty { display: flex; flex-direction: column; gap: 12px; margin: 8px; padding: 28px 16px; }
.fc2-rail-empty .fc2-help { margin: 4px 0 0; }

/* == fc2:rail-framing == Define and Design as a two-row Signal Spine (the unit stage-row geometry, reused). */
.fc2-sp--framing { padding: 0 0 0 6px; }
/* The chip follows the state word while it fits and drops to a second line when it does not; glyph, time and
   chevron stay on the first line either way. */
.fc2-sp--framing .fc2-sp-row { grid-template-columns: 11px minmax(0, 1fr) auto 14px; align-content: center; align-items: start; padding-block: 2px; }
.fc2-sp--framing .fc2-sp-row > .fc2-spine-step { height: 20px; }
/* The time column is as wide as its longest reading (23h 59m), so a tick never re-wraps the row. */
.fc2-sp--framing .fc2-sp-row > .fc2-sp-time { min-width: 7.5ch; line-height: 20px; text-align: right; }
.fc2-sp--framing .fc2-sp-row > .fc2-chev { margin-top: 3px; }
.fc2-sp--framing .fc2-sp-name { flex-wrap: wrap; gap: 0 6px; }
.fc2-sp-word { color: var(--fc2-fg-1); font-size: var(--fc2-t12); font-weight: 400; white-space: nowrap; }
.fc2-sp-word:is([data-tone="warn"], [data-tone="bad"]) { color: color-mix(in srgb, var(--fc2-tone) 53%, var(--fc2-fg-0)); font-weight: 500; }
.fc2-sp-word[data-tone="warn"] { --fc2-tone: var(--fc2-warn); }
.fc2-sp-word[data-tone="bad"] { --fc2-tone: var(--fc2-bad); }
/* Settled Define and Design: one line of two controls (label, then its glyph; a skipped step says so), the opened
   step's detail under the whole line. */
.fc2-sp--pair { display: flex; flex-wrap: wrap; gap: 0 12px; padding: 0 0 2px 3px; }
.fc2-sp--pair .fc2-sp-stage:not(:last-child)::before { content: none; }
.fc2-sp--pair .fc2-sp-row { display: inline-flex; align-items: center; gap: 5px; width: auto; min-height: 26px; padding: 3px 4px; font-size: var(--fc2-t12); line-height: 16px; }
.fc2-sp--pair .fc2-sp-row > .fc2-spine-step { order: 1; height: 16px; }
.fc2-sp--pair .fc2-sp-row > .fc2-sp-word { order: 2; }
.fc2-sp--pair .fc2-sp-name { display: inline; color: var(--fc2-fg-1); font-weight: 500; line-height: 16px; text-decoration: underline; text-decoration-color: var(--fc2-edge); text-underline-offset: 3px; }
.fc2-sp--pair .fc2-sp-row[aria-expanded="true"] { background: none; box-shadow: none; }
.fc2-sp--pair .fc2-sp-row[aria-expanded="true"] > .fc2-sp-name { color: var(--fc2-fg-0); text-decoration-color: currentColor; }
/* vendor · model: the full text stays in the chip's title. */
.fc2-chip-vendor { white-space: pre; }
/* Decisions: subordinate to the Define and Design rows and to the workstream chevron. */
.fc2-rws-dec .fc2-disc-btn { color: var(--fc2-fg-2); font-weight: 400; }

/* == fc2:watermark == Idle states (the empty Inbox and Workstreams, the no-session rail, an empty session list)
   carry the faint Factonio hand-and-orb: the generated logo mask painted in the theme foreground, framed by a
   drafting double hairline. No colour literal and no request: the mask is an inline data URI. */
${IDLE} {
  --fc2-wm: url("${WATERMARK_MASK}");
  position: relative; isolation: isolate; overflow: hidden; min-height: 128px;
  border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); outline: 1px dashed var(--fc2-line); outline-offset: -5px;
}
${IDLE}::after {
  content: ""; position: absolute; z-index: -1; right: 8px; bottom: 8px; width: 112px; height: 112px; pointer-events: none;
  background: color-mix(in srgb, var(--foreground, var(--ui-text-primary)) 10%, transparent);
  -webkit-mask-image: var(--fc2-wm); mask-image: var(--fc2-wm);
  -webkit-mask-size: contain; mask-size: contain; -webkit-mask-repeat: no-repeat; mask-repeat: no-repeat; -webkit-mask-position: center; mask-position: center;
}
@media (forced-colors: active) {
  ${IDLE}::after { display: none; }
}

/* == fc2:directives == */
.fc2-yt { display: flex; flex-direction: column; gap: 10px; max-width: 560px; padding: 12px 14px; border: 1px solid var(--fc2-line-2); border-radius: var(--fc2-r3); background: var(--ui-bg-elevated, var(--ui-chat-surface-background)); color: var(--fc2-fg-0); font-size: var(--fc2-t13); line-height: 20px; }
.fc2-question { min-width: 0; overflow-wrap: anywhere; }
.fc2-question .fc2-iv-opt { gap: 5px; align-items: flex-start; border-top: 1px solid var(--fc2-line-2); padding-top: 10px; }
.fc2-question .fc2-act { max-width: 100%; }
.fc2-question .fc2-confirm { width: 100%; }
.fc2-question .fc2-iv-rec { font-weight: 600; }
.fc2-question [role="status"]:focus { outline: 2px solid var(--fc2-focus); outline-offset: 2px; }
.fc2-yt-head { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 10px; }
.fc2-yt-h { margin: 0; font-size: var(--fc2-t15); font-weight: 600; line-height: 20px; }
.fc2-yt-step { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; overflow-wrap: anywhere; }
.fc2-yt-items { margin: 0; padding: 0; list-style: none; border-top: 1px solid var(--fc2-line); padding-top: 6px; }
.fc2-yt .fc2-state { padding: 8px 0 0; text-align: left; }

/* == fc2:pause == Pause and resume of a workstream: the confirmation and outcome boxes reuse .fc2-act.fc2-confirm.fc2-rws-confirm. */
.fc2-rws-confirm > .fc2-act-row { align-items: center; }
.fc2-rws-confirm > .fc2-kv { align-self: stretch; grid-template-columns: minmax(0, max-content) max-content; color: var(--fc2-fg-1); }
.fc2-rws-confirm > .fc2-kv dd { color: var(--fc2-fg-0); font-variant-numeric: tabular-nums; }
/* Lists inside an outcome or a result (out-of-date reasons, next steps). */
.fc2-pause-list { display: flex; flex-direction: column; gap: 2px; margin: 0; padding: 0 0 0 16px; color: var(--fc2-fg-1); overflow-wrap: anywhere; }
/* Dashboard: the pause and the resume result above the owner action block, the pause details below it. */
.fc2-pause { display: flex; flex-direction: column; gap: 12px; margin: 0 0 12px; padding: 12px 16px; border: 1px solid var(--fc2-line-2); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); font-size: var(--fc2-t13); }
.fc2-pause > p { margin: 0; text-wrap: pretty; }
/* Short helper lines break evenly, so no line ends in one stray word. */
.fc2-pause .fc2-help, .fc2-pause-reason { text-wrap: balance; }
/* The full review link closes the box; the rule keeps it from reading as part of the last group. */
.fc2-pause-foot { display: flex; padding-top: 10px; border-top: 1px solid var(--fc2-line); }
.fc2-pause-head { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }
.fc2-pause-head > .fc2-btn { margin-left: auto; }
.fc2-pause > .fc2-rws-confirm { margin: 0; font-size: var(--fc2-t13); line-height: 20px; }
/* The pause confirmation alone (nothing is paused yet): its own box is the frame. */
.fc2-pause[data-state="confirm"] { padding: 0; border: 0; background: none; }
.fc2-pause[data-state="confirm"] > .fc2-rws-confirm { padding: 12px 16px; border-radius: var(--fc2-r3); }
.fc2-pause-groups { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px 24px; }
.fc2-pause-groups > * { min-width: 0; }
.fc2-pause .fc2-card { align-items: baseline; }
.fc2-pause .fc2-card-title { flex: 1 1 160px; overflow-wrap: anywhere; }
.fc2-pause-reason { flex: 1 1 100%; color: var(--fc2-fg-1); font-size: var(--fc2-t12); line-height: 16px; }
/* A running card's branch and commit always sit on their own line under the title, at every width. */
.fc2-pause-ref { flex: 1 1 100%; overflow-wrap: anywhere; }
/* Dashboard header: Pause sits at the end of the line, beside the menu. */
.fc2-insp-meta > [data-action="pause"] { margin-left: auto; }
.fc2-insp-meta > [data-action="pause"] + .fc2-rws-menu-wrap { margin-left: 0; }
/* The unit page's one-line pointer to the pause summary: the existing .fc2-note with an inline link. */
.fc2-note[data-note="paused"] { margin: 0 0 12px; }
.fc2-note[data-note="paused"] .fc2-link { display: inline; min-height: 0; margin-left: 4px; }
@container (max-width: 640px) { .fc2-pause-groups { grid-template-columns: minmax(0, 1fr); } }
@media (forced-colors: active) { .fc2-pause { border-color: CanvasText; } }

/* == fc2:retry-limit == The Retry assessment step (a served retry_limit): its rail stage row (a recorded decision
   reads primary, never a status colour; a closed row's hidden dashboard icon takes no width and, from a 300 px rail,
   name and state keep one 24 px line, a state too long for it cut with an ellipsis; narrower, it wraps under the name), the closed Unit's 18 px head line
   and the opened row's blocks; the Inspector panel, History entry and the owner's decision rows (232 px buttons). */
.fc2-sp-stage[data-tone="said"] .fc2-sp-name, .fc2-sp-stage:is([data-tone="said"], [data-tone="live"]) .fc2-sp-state { color: var(--fc2-fg-0); font-weight: 500; }
.fc2-sp-stage[data-stage="retry_limit"] .fc2-sp-state { white-space: normal; text-align: right; overflow-wrap: anywhere; }
.fc2-sp-stage[data-stage="retry_limit"][data-open="false"] > .fc2-sp-hd:not(:hover, :focus-within) > .fc2-dash-ic { display: none; }
@container fc2rail (min-width: 300px) {
  .fc2-sp-stage[data-stage="retry_limit"][data-open="false"] .fc2-sp-name { flex-wrap: nowrap; column-gap: 2px; }
  .fc2-sp-stage[data-stage="retry_limit"][data-open="false"] .fc2-sp-name > span:first-child { flex: none; }
  .fc2-sp-stage[data-stage="retry_limit"][data-open="false"] .fc2-sp-state { min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
}
.fc2-sp-stage[data-stage="retry_limit"][data-tone="warn"] .fc2-sp-state, .fc2-rl[data-tone="warn"] .fc2-rl-w { color: color-mix(in srgb, var(--fc2-warn) 45%, var(--fc2-fg-0)); font-weight: 500; }
.fc2-rl[data-tone="fail"] .fc2-rl-w { color: color-mix(in srgb, var(--fc2-bad) 53%, var(--fc2-fg-0)); font-weight: 500; }
.fc2-rl-say, .fc2-rl-more { margin: 0; color: var(--fc2-fg-1); line-height: 16px; text-wrap: pretty; }
.fc2-rl { display: grid; grid-template-columns: 12px minmax(0, 1fr); gap: 0 5px; align-items: start; min-height: 18px; margin: 0; padding: 0 6px 2px; color: var(--fc2-fg-1); font-size: var(--fc2-t11); line-height: 16px; }
.fc2-rl > .fc2-spine-step { justify-self: center; height: 16px; }
.fc2-rl-l { min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.fc2-rl b { color: var(--fc2-fg-0); font-weight: 500; }
.fc2-rl-w { color: var(--fc2-fg-0); }
.fc2-rl[data-tone="idle"] .fc2-rl-w { color: var(--fc2-fg-1); }
.fc2-rl:is([data-tone="said"], [data-tone="live"]) .fc2-rl-w { font-weight: 500; }
.fc2-rl-b { display: flex; flex-direction: column; gap: 1px; min-width: 0; }
.fc2-rl-k { margin: 0; color: var(--fc2-fg-1); font-weight: 500; line-height: 17px; }
.fc2-rl-t { margin: 0; color: var(--fc2-fg-0); line-height: 16px; overflow-wrap: anywhere; text-wrap: pretty; }
:is(.fc2-rl-t, .fc2-rl-inv span)[data-clamp] { display: -webkit-box; -webkit-box-orient: vertical; overflow: hidden; }
:is(.fc2-rl-t, .fc2-rl-inv span)[data-clamp="2"] { -webkit-line-clamp: 2; }
.fc2-rl-t[data-clamp="3"] { -webkit-line-clamp: 3; }
.fc2-rl-t[data-clamp="6"] { -webkit-line-clamp: 6; }
.fc2-rl-inv { display: flex; flex-direction: column; gap: 3px; margin: 0; padding: 0; list-style: none; color: var(--fc2-fg-0); line-height: 16px; }
.fc2-rl-inv li { display: grid; grid-template-columns: 7px minmax(0, 1fr); gap: 0 4px; overflow-wrap: anywhere; }
.fc2-rl-inv li::before { content: "•"; color: var(--fc2-fg-1); }
.fc2-rl-inv b { font-weight: 600; }
.fc2-step[data-stage="retry_limit"] :is(.fc2-step-sub, .fc2-timer) { color: var(--fc2-fg-1); }
.fc2-ra-lead, .fc2-ra-text { margin: 0; max-width: 72ch; text-wrap: pretty; overflow-wrap: anywhere; }
.fc2-iv > .fc2-ra-decide-sec { max-width: none; gap: 8px; }
.fc2-ra-decide { display: flex; flex-direction: column; gap: 10px; min-width: 0; }
.fc2-ra-decide > .fc2-ra-act { display: grid; grid-template-columns: 232px minmax(0, 1fr); gap: 0 16px; align-items: start; }
.fc2-ra-act > .fc2-btn { width: 100%; }
.fc2-ra-cons { display: flex; flex-direction: column; gap: 2px; min-width: 0; padding-top: 4px; max-width: 66ch; }
.fc2-ra-cons > p { margin: 0; color: var(--fc2-fg-1); text-wrap: pretty; overflow-wrap: anywhere; }
.fc2-ra-cons .fc2-iv-rec { color: var(--fc2-fg-0); font-size: inherit; font-weight: 600; line-height: inherit; }
.fc2-ra-decide > .fc2-confirm { width: min(72ch, 100%); }
.fc2-ra-decide > .fc2-confirm > .fc2-field { align-self: stretch; }
.fc2-ra-decide > :is(.fc2-help, .fc2-err) { margin: 0; }
.fc2-iv > .fc2-ra-other { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; width: 100%; max-width: none; padding-top: 12px; border-top: 1px solid var(--fc2-line); }
.fc2-ra-inv { width: 100%; border-collapse: collapse; font-size: var(--fc2-t13); line-height: 20px; }
.fc2-ra-inv th { padding: 2px 20px 4px 0; border-bottom: 1px solid var(--fc2-line); color: var(--fc2-fg-1); font-size: var(--fc2-t12); font-weight: 500; text-align: left; white-space: nowrap; }
.fc2-ra-inv td { padding: 6px 20px 6px 0; border-bottom: 1px solid var(--fc2-line); vertical-align: top; overflow-wrap: anywhere; }
.fc2-ra-inv tr:last-child td { border-bottom: 0; }
.fc2-ra-inv :is(th, td):last-child { padding-right: 0; }
.fc2-ra-inv :is(th, td):first-child { width: 1%; white-space: nowrap; color: var(--fc2-fg-1); font-variant-numeric: tabular-nums; }
.fc2-ra-ids { display: flex; flex-direction: column; gap: 2px; margin: 0; padding-left: 22px; color: var(--fc2-fg-1); font-size: var(--fc2-t12); line-height: 18px; overflow-wrap: anywhere; }
.fc2-ra-outs { display: flex; flex-direction: column; gap: 8px; max-width: 72ch; margin: 0; padding: 0; list-style: none; }
.fc2-ra-outs li { display: flex; flex-direction: column; gap: 1px; }
.fc2-ra-outs b { font-weight: 600; }
.fc2-ra-outs span { color: var(--fc2-fg-1); text-wrap: pretty; }
.fc2-ra-entry .fc2-round-name { font-weight: 600; }
:is(.fc2-stage-panel[data-stage="retry_limit"], .fc2-ra-entry) .fc2-timer[data-live="true"] { color: var(--fc2-fg-0); }
@container (max-width: 640px) { .fc2-ra-decide > .fc2-ra-act { grid-template-columns: minmax(0, 1fr); } }
@media (forced-colors: active) { .fc2-iv > .fc2-ra-other, .fc2-ra-inv th, .fc2-ra-inv td { border-color: CanvasText; } }

/* == fc2:a11y == */
@media (forced-colors: active) {
  .fc2-page, .fc2-beacon-wrap, .fc2-root { --fc2-ok: CanvasText; --fc2-bad: CanvasText; --fc2-warn: CanvasText; --fc2-info: CanvasText; --fc2-muted: CanvasText; --fc2-focus: Highlight; }
  .fc2-badge, .fc2-seg, .fc2-note, .fc2-cmd, .fc2-confirm { border-color: CanvasText; background: Canvas; color: CanvasText; }
  .fc2-seg-btn[aria-pressed="true"], .fc2-tab[aria-selected="true"] { outline: 2px solid Highlight; outline-offset: -2px; }
  .fc2-hold::before { background: Highlight; }
  .fc2-btn:disabled { color: GrayText; border-color: GrayText; }
}
@media (prefers-reduced-motion: reduce) {
  :is(.fc2-page, .fc2-beacon-wrap, .fc2-root) *, :is(.fc2-page, .fc2-beacon-wrap, .fc2-root) *::before { transition-duration: 0ms !important; }
  .fc2-hold[data-holding="true"]::before { transition: transform 1000ms steps(4) !important; }
}
:root[data-renderer-animations-paused] :is(.fc2-page, .fc2-beacon-wrap, .fc2-root) :is(*, *::before) { transition-duration: 0ms !important; }
:root[data-renderer-animations-paused] .fc2-hold[data-holding="true"]::before { transition: transform 1000ms steps(4) !important; }
`
