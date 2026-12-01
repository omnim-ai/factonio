export const STYLES = `
.fc-page { height: 100%; overflow: auto; background: var(--ui-chat-surface-background); color: var(--ui-text-primary); font-size: 13px; line-height: 1.45; }
.fc-wrap { max-width: 1040px; margin: 0 auto; padding: 20px 24px 48px; }
.fc-head { display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between; gap: 8px 12px; border-bottom: 1px solid var(--ui-stroke-secondary); margin-bottom: 14px; }
.fc-head-t { padding-bottom: 12px; min-width: 0; }
.fc-title { font-size: 18px; font-weight: 600; margin: 0; }
.fc-sub { color: var(--ui-text-secondary); font-size: 12px; margin: 2px 0 0; }
.fc-ranges { display: inline-flex; gap: 4px; }
.fc-btn { border: 1px solid var(--ui-stroke-secondary); background: transparent; color: var(--ui-text-primary); border-radius: 6px; padding: 4px 10px; font-size: 12px; cursor: pointer; }
.fc-btn[data-active="true"] { background: var(--ui-row-active-background); border-color: var(--ui-accent); font-weight: 600; }
.fc-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 10px; margin-bottom: 20px; }
.fc-card { border: 1px solid var(--ui-stroke-secondary); border-radius: 8px; padding: 12px 14px; background: var(--ui-bg-elevated, transparent); }
.fc-k { font-size: 11px; color: var(--ui-text-secondary); text-transform: uppercase; letter-spacing: 0.04em; }
.fc-v { font-size: 20px; font-weight: 600; margin-top: 4px; font-variant-numeric: tabular-nums; }
.fc-hint { font-size: 11px; color: var(--ui-text-secondary); margin-top: 2px; }
.fc-sec { margin-top: 22px; }
.fc-sec h2 { font-size: 13px; font-weight: 600; margin: 0 0 10px; color: var(--ui-text-primary); }
.fc-table { width: 100%; border-collapse: collapse; font-size: 12px; font-variant-numeric: tabular-nums; }
.fc-table th, .fc-table td { text-align: left; padding: 7px 10px; border-bottom: 1px solid var(--ui-stroke-tertiary, var(--ui-stroke-secondary)); }
.fc-table th { color: var(--ui-text-secondary); font-weight: 500; }
.fc-mono { font-family: var(--dt-font-mono, ui-monospace, monospace); font-size: 11px; }
.fc-warn { border: 1px solid color-mix(in srgb, var(--ui-warning, var(--ui-yellow, color-mix(in srgb, var(--dt-destructive) 55%, var(--ui-success)))) 45%, transparent); background: color-mix(in srgb, var(--ui-warning, var(--ui-yellow, color-mix(in srgb, var(--dt-destructive) 55%, var(--ui-success)))) 9%, transparent); border-radius: 8px; padding: 10px 12px; margin-bottom: 16px; font-size: 12px; }
.fc-pill { display: inline-flex; align-items: center; gap: 6px; border: 0; background: transparent; color: var(--ui-text-secondary); font-size: 11px; padding: 2px 6px; border-radius: 4px; cursor: pointer; font-variant-numeric: tabular-nums; }
.fc-pill:hover { background: var(--ui-row-hover-background); color: var(--ui-text-primary); }
.fc-dot { width: 7px; height: 7px; border-radius: 999px; display: inline-block; }
.fc-dot-green { background: var(--ui-success); }
.fc-dot-amber { background: var(--ui-warning, var(--ui-yellow, color-mix(in srgb, var(--dt-destructive) 55%, var(--ui-success)))); }
.fc-dot-red { background: var(--dt-destructive); }
.fc-dot-muted { background: var(--ui-text-tertiary); }
.fc-badge { font-size: 10px; padding: 1px 6px; border-radius: 999px; border: 1px solid var(--ui-stroke-secondary); color: var(--ui-text-secondary); }
.fc-step { border: 1px solid var(--ui-stroke-secondary); border-radius: 8px; padding: 10px 12px; margin: 8px 0; display: flex; flex-direction: column; gap: 8px; font-size: 12px; }
.fc-step-cmd { background: var(--ui-bg-elevated, color-mix(in srgb, var(--ui-text-secondary) 8%, transparent)); padding: 6px 8px; border-radius: 5px; font-family: var(--dt-font-mono, ui-monospace, monospace); font-size: 11px; white-space: pre-wrap; overflow-wrap: anywhere; }
.fc-step-actions { display: flex; gap: 8px; align-items: center; }
.fc-sec-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 10px; }
.fc-sec-head h2 { margin: 0; }
.fc-settings { padding: 4px 0 24px; color: var(--ui-text-primary); font-size: 13px; line-height: 1.45; }
.fc-settings-note { border: 1px solid var(--ui-stroke-secondary); border-radius: 8px; padding: 10px 12px; margin-bottom: 14px; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; font-size: 12px; color: var(--ui-text-secondary); }
.fc-settings-err { color: var(--ui-text-secondary); font-size: 12px; margin-bottom: 10px; }
/* Registered Repositories editor (.fc-repos*, .fc-tag*, .fc-ed*): host theme tokens, transparent, currentColor and color-mix only. */
.fc-repos-sec { container-type: inline-size; }
.fc-sec-sub { margin: 2px 0 0; font-size: 11.5px; color: var(--ui-text-secondary); }
.fc-legend { display: inline-flex; align-items: center; gap: 6px; font-size: 11px; color: var(--ui-text-secondary); }
.fc-btn:hover:not(:disabled) { background: var(--ui-row-hover-background); }
.fc-btn:disabled { opacity: 0.5; cursor: default; }
.fc-btn:focus-visible, .fc-input:focus-visible { outline: 2px solid var(--ui-accent); outline-offset: 1px; }
.fc-repos-wrap { overflow-x: auto; max-width: 100%; border: 1px solid var(--ui-stroke-secondary); border-radius: 8px; background: var(--ui-bg-elevated); }
.fc-repos { table-layout: fixed; min-width: 720px; }
.fc-repos tbody tr:last-child > td { border-bottom: 0; }
.fc-repos th { white-space: normal; line-height: 1.25; vertical-align: bottom; }
.fc-repos td { vertical-align: middle; }
.fc-repos tbody tr:not(.fc-repo-ed):hover > td { background: var(--ui-row-hover-background); }
.fc-col-repo { width: 22%; } .fc-col-branch { width: 9%; } .fc-col-gates { width: 21%; } .fc-col-design { width: 15%; } .fc-col-rigor { width: 10%; } .fc-col-act { width: 23%; }
.fc-cell { display: flex; flex-wrap: wrap; align-items: center; gap: 3px 8px; min-width: 0; }
.fc-pol-k { font-family: var(--dt-font-sans); font-weight: 400; color: var(--ui-text-secondary); }
.fc-pol:not([data-pol])::before { display: none; }
.fc-tag--off { border: 1px solid var(--ui-stroke-secondary); color: var(--ui-text-tertiary); background: transparent; }
.fc-pol { display: inline-flex; align-items: center; gap: 5px; max-width: 100%; font-family: var(--dt-font-mono); font-size: 11.5px; color: var(--ui-text-secondary); white-space: nowrap; }
.fc-pol::before { content: ""; flex: none; width: 6px; height: 6px; box-sizing: border-box; border-radius: 999px; border: 1.25px solid color-mix(in srgb, var(--ui-text-secondary) 58%, transparent); }
.fc-pol[data-pol="ask"] { color: var(--ui-text-primary); font-weight: 600; }
.fc-pol[data-pol="ask"]::before { border-color: var(--ui-accent); background: var(--ui-accent); }
.fc-pol[data-field="gate_verify_on_ci"][data-src="set"] { color: var(--ui-text-primary); font-weight: 600; }
.fc-pol[data-field="gate_verify_on_ci"][data-src="set"]::before { border-color: var(--ui-accent); background: var(--ui-accent); }
.fc-pol[data-field="gate_verify_on_ci"][data-src="set"][data-pol="never"]::before { background: transparent; border-color: var(--ui-accent); }
.fc-pol[data-field="gate_verify_on_ci"][data-src="inherit"]::before { border-style: dashed; border-color: color-mix(in srgb, var(--ui-text-secondary) 75%, transparent); }
.fc-pol[data-field="gate_verify_on_ci"][data-src="inherit"][data-pol="never"]::before { background: transparent; border-color: color-mix(in srgb, var(--ui-text-secondary) 65%, transparent); }
.fc-th-sub { display: block; font-weight: 400; font-size: 10.5px; color: var(--ui-text-secondary); }
.fc-num, .fc-act { text-align: right !important; }
.fc-trunc { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fc-repo-name { font-family: var(--dt-font-mono, ui-monospace, monospace); font-size: 11.5px; color: var(--ui-text-primary); }
.fc-repo-path { font-family: var(--dt-font-mono, ui-monospace, monospace); font-size: 10.5px; color: var(--ui-text-secondary); margin-top: 1px; }
.fc-tag { display: inline-flex; align-items: center; gap: 4px; max-width: 100%; height: 20px; box-sizing: border-box; padding: 0 7px; border-radius: 999px; border: 1px solid transparent; font-family: var(--dt-font-mono, ui-monospace, monospace); font-size: 11px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; vertical-align: middle; }
.fc-tag--inherit { border: 1px dashed color-mix(in srgb, var(--ui-text-secondary) 48%, transparent); background: color-mix(in srgb, var(--ui-chat-surface-background) 65%, transparent); color: var(--ui-text-secondary); }
.fc-tag--inherit .fc-tag-src { font-family: inherit; color: var(--ui-text-secondary); opacity: 0.85; }
.fc-tag--set { border-color: color-mix(in srgb, var(--ui-accent) 55%, transparent); background: color-mix(in srgb, var(--ui-accent) 15%, transparent); color: var(--ui-text-primary); font-weight: 600; }
.fc-repos tr[data-editing="true"] > td { background: var(--ui-row-active-background); border-bottom-color: transparent; }
.fc-repos tr[data-editing="true"] > td:first-child { box-shadow: inset 2px 0 0 var(--ui-accent); }
.fc-repos tr[data-editing="true"] .fc-tag--inherit { background: var(--ui-chat-surface-background); }
.fc-repo-ed > td { padding: 0; }
.fc-ed { display: flex; flex-direction: column; gap: 12px; margin: 0; padding: 2px 14px 14px 16px; border: 0; min-width: 0; position: sticky; left: 0; max-width: 100cqi; box-sizing: border-box; }
.fc-ed-id { display: flex; flex-wrap: wrap; gap: 4px 14px; font-size: 11px; color: var(--ui-text-secondary); }
.fc-ed-id .fc-mono { color: var(--ui-text-primary); }
.fc-ed-id .fc-ed-h { font-size: 12.5px; font-weight: 600; color: var(--ui-text-primary); }
.fc-ed-grid { display: flex; flex-direction: column; gap: 12px; border: 0; margin: 0; padding: 0; min-width: 0; }
.fc-ed-row { display: grid; gap: 12px 16px; min-width: 0; }
.fc-ed-row--4 { grid-template-columns: repeat(4, minmax(0, 1fr)); }
.fc-ed-row--3 { grid-template-columns: repeat(3, minmax(0, 1fr)); }
@container (max-width: 640px) { .fc-ed-row--4, .fc-ed-row--3 { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@container (max-width: 640px) { .fc-ed-row--3 > .fc-field[data-field="default_rigor"] { grid-column: 1 / -1; } }
.fc-ed-msg--dirty { color: var(--fc-warn-text); }
.fc-field { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.fc-field label { font-size: 11.5px; font-weight: 500; color: var(--ui-text-primary); }
.fc-input { height: 28px; box-sizing: border-box; width: 100%; padding: 0 8px; border: 1px solid color-mix(in srgb, var(--ui-text-secondary) 32%, var(--ui-stroke-secondary)); border-radius: 6px; background: var(--ui-chat-surface-background); color: var(--ui-text-primary); font: inherit; font-size: 12px; }
select.fc-input { padding: 0 22px 0 8px; }
.fc-input.fc-mono { font-family: var(--dt-font-mono, ui-monospace, monospace); font-size: 11.5px; }
.fc-input:focus-visible { border-color: var(--ui-accent); }
.fc-input:disabled { opacity: 0.68; cursor: default; }
.fc-input[aria-invalid="true"] { border-color: var(--dt-destructive); box-shadow: 0 0 0 1px color-mix(in srgb, var(--dt-destructive) 35%, transparent); }
.fc-field-hint { font-size: 11px; color: var(--ui-text-secondary); }
.fc-field-err, .fc-ed-msg--err { font-size: 11px; color: color-mix(in srgb, var(--dt-destructive) 80%, var(--ui-text-primary)); }
.fc-ed-foot { display: flex; flex-wrap: wrap; align-items: center; justify-content: flex-end; gap: 8px; padding-top: 12px; border-top: 1px solid var(--ui-stroke-tertiary); }
.fc-ed-msg { flex: 1 1 280px; min-width: 0; font-size: 11.5px; color: var(--ui-text-secondary); }
.fc-alert { display: flex; align-items: flex-start; gap: 7px; padding: 7px 10px; border-radius: 6px; font-size: 12px; border: 1px solid color-mix(in srgb, var(--dt-destructive) 45%, transparent); background: color-mix(in srgb, var(--dt-destructive) 11%, transparent); color: color-mix(in srgb, var(--dt-destructive) 82%, var(--ui-text-primary)); }
.fc-sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
.fc-alert svg { flex: none; margin-top: 2px; }
.fc-spin { display: inline-block; width: 10px; height: 10px; margin-right: 6px; border: 1.5px solid currentColor; border-right-color: transparent; border-radius: 999px; vertical-align: -1px; animation: fc-spin .8s linear infinite; }
@keyframes fc-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .fc-spin { animation: none; border-right-color: currentColor; opacity: .6; } }
/* Factonio sidebar tab (.fc-sb-*): host theme tokens + translucent color-mix tints only. */
.fc-sb {
  --fc-sb-warn: var(--fc-warn);
  --fc-sb-danger-text: color-mix(in srgb, var(--dt-destructive) 72%, var(--ui-text-primary));
  --fc-sb-warn-text: color-mix(in srgb, var(--fc-sb-warn) 48%, var(--ui-text-primary));
  --fc-sb-success-text: color-mix(in srgb, var(--ui-success) 78%, var(--ui-text-primary));
  position: relative; height: 100%; min-width: 0; display: flex; flex-direction: column;
  color: var(--ui-text-primary); font-size: 12px; line-height: 1.4;
}
.fc-sb *, .fc-sb *::before, .fc-sb *::after { box-sizing: border-box; }
:where(.fc-sb button) { font: inherit; color: inherit; margin: 0; }
.fc-sb :focus-visible { outline: 2px solid var(--ui-accent); outline-offset: 1px; }
.fc-sb-ico { flex: none; display: block; }
.fc-sb-mono { font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; }

/* header + controls */
.fc-sb-head { flex: none; display: flex; flex-direction: column; gap: 7px; padding: 10px 12px 9px; border-bottom: 1px solid var(--ui-stroke-tertiary); }
.fc-sb-titlebar { display: flex; align-items: center; gap: 6px; min-height: 24px; }
.fc-sb-title { margin: 0; font-size: 13px; font-weight: 600; }
.fc-sb-spacer { flex: 1; }
.fc-sb-btn { display: inline-flex; align-items: center; gap: 5px; height: 24px; padding: 0 8px; border: 1px solid var(--ui-stroke-secondary); border-radius: 6px; background: transparent; font-size: 11.5px; cursor: pointer; white-space: nowrap; }
.fc-sb-btn:hover { background: var(--ui-row-hover-background); }
.fc-sb-btn--primary { border-color: color-mix(in srgb, var(--ui-accent) 55%, transparent); background: color-mix(in srgb, var(--ui-accent) 14%, transparent); font-weight: 600; }
.fc-sb-btn--primary:hover { background: color-mix(in srgb, var(--ui-accent) 22%, transparent); }
.fc-sb-btn--warn { border-color: color-mix(in srgb, var(--fc-sb-warn) 55%, transparent); background: color-mix(in srgb, var(--fc-sb-warn) 12%, transparent); color: var(--fc-sb-warn-text); font-weight: 600; }
.fc-sb-btn--warn:hover { background: color-mix(in srgb, var(--fc-sb-warn) 20%, transparent); }
.fc-sb-seg { display: flex; gap: 2px; padding: 2px; border-radius: 7px; background: var(--ui-row-hover-background); border: 1px solid var(--ui-stroke-tertiary); }
.fc-sb-seg button { flex: 1 1 0; min-width: 0; height: 22px; padding: 0 4px; border: 0; border-radius: 5px; background: transparent; color: var(--ui-text-secondary); font-size: 11.5px; cursor: pointer; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-sb-seg button:hover { color: var(--ui-text-primary); }
.fc-sb-seg button[aria-pressed="true"] { background: var(--ui-bg-elevated); color: var(--ui-text-primary); font-weight: 600; box-shadow: 0 0 0 1px var(--ui-stroke-secondary); }
.fc-sb-seg--fit button { flex: 1 1 auto; font-size: 11px; }
.fc-sb-row2 { display: flex; align-items: center; gap: 6px; min-width: 0; }
.fc-sb-row2 > .fc-sb-seg { flex: 1 1 auto; min-width: 0; }
.fc-sb-sel { flex: 0 0 96px; width: 96px; min-width: 0; height: 28px; padding: 0 4px 0 6px; border: 1px solid var(--ui-stroke-tertiary); border-radius: 7px; background: var(--ui-row-hover-background); color: var(--ui-text-primary); font: inherit; font-size: 11.5px; cursor: pointer; }
.fc-sb-stats { display: grid; grid-template-columns: minmax(0, 0.78fr) minmax(0, 0.92fr) minmax(0, 1.52fr) minmax(0, 0.78fr); gap: 3px; }
.fc-sb-stat { min-width: 0; display: flex; flex-direction: column; align-items: flex-start; gap: 1px; padding: 4px 5px 4px 6px; border: 1px solid var(--ui-stroke-tertiary); border-radius: 6px; background: transparent; text-align: left; cursor: pointer; }
.fc-sb-stat:hover { background: var(--ui-row-hover-background); }
.fc-sb-stat[aria-pressed="true"] { border-color: color-mix(in srgb, var(--ui-accent) 60%, transparent); background: color-mix(in srgb, var(--ui-accent) 11%, transparent); }
.fc-sb-stat-n { font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 14px; font-weight: 600; line-height: 1.15; }
.fc-sb-stat-l { max-width: 100%; font-size: 10px; color: var(--ui-text-secondary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-sb-stat[data-hot="true"] .fc-sb-stat-n { color: var(--fc-sb-warn-text); }
.fc-sb-stat[data-hot="true"] { border-color: color-mix(in srgb, var(--fc-sb-warn) 45%, transparent); }

/* loading line + banner */
.fc-sb-progress { flex: none; height: 2px; overflow: hidden; background: transparent; }
.fc-sb-progress::after { content: ""; display: block; width: 35%; height: 100%; background: var(--ui-accent); animation: fc-sb-slide 1.1s ease-in-out infinite; }
@keyframes fc-sb-slide { from { transform: translateX(-100%); } to { transform: translateX(290%); } }
.fc-sb-banner { flex: none; display: flex; gap: 6px; align-items: flex-start; margin: 8px 8px 0; padding: 6px 8px; border-radius: 6px; font-size: 11px; color: var(--fc-sb-warn-text); border: 1px solid color-mix(in srgb, var(--fc-sb-warn) 40%, transparent); background: color-mix(in srgb, var(--fc-sb-warn) 10%, transparent); }
.fc-sb-banner .fc-sb-ico { margin-top: 1px; }

/* scroll body */
.fc-sb-body { flex: 1; min-height: 0; overflow-y: auto; overflow-x: hidden; padding: 2px 0 16px; display: flex; flex-direction: column; gap: 0; scrollbar-width: thin; scrollbar-color: var(--ui-stroke-secondary) transparent; }
.fc-sb-body::-webkit-scrollbar { width: 5px; }
.fc-sb-body::-webkit-scrollbar-track { background: transparent; }
.fc-sb-body::-webkit-scrollbar-thumb { background: var(--ui-stroke-secondary); border-radius: 999px; }

/* workstream */
/* Flat workstreams: hairline dividers + tints instead of nested box borders. */
.fc-sb-ws { min-width: 0; border-bottom: 1px solid var(--ui-stroke-tertiary); }
.fc-sb-ws[data-state="attention"] { background: color-mix(in srgb, var(--fc-sb-warn) 4%, transparent); box-shadow: inset 2px 0 0 color-mix(in srgb, var(--fc-sb-warn) 70%, transparent); }
.fc-sb-ws[data-human="true"] { box-shadow: inset 2px 0 0 var(--ui-accent); }
.fc-sb-badge { flex: none; font-size: 10px; line-height: 16px; padding: 0 5px; border-radius: 4px; background: var(--ui-row-active-background); color: var(--ui-text-secondary); white-space: nowrap; }
.fc-sb-badge[data-tone="ok"] { background: color-mix(in srgb, var(--ui-success) 16%, transparent); color: var(--fc-sb-success-text); }
.fc-sb-badge[data-tone="warn"] { background: color-mix(in srgb, var(--fc-sb-warn) 16%, transparent); color: var(--fc-sb-warn-text); }
.fc-sb-badge[data-tone="bad"] { background: color-mix(in srgb, var(--dt-destructive) 15%, transparent); color: var(--fc-sb-danger-text); }
.fc-sb-badge[data-tone="info"] { background: color-mix(in srgb, var(--ui-accent) 14%, transparent); color: color-mix(in srgb, var(--ui-accent) 70%, var(--ui-text-primary)); }
.fc-sb-ws-head { display: flex; align-items: center; gap: 4px; padding: 4px 8px 4px 4px; }
.fc-sb-ws-toggle { flex: 1; min-width: 0; display: flex; align-items: center; gap: 5px; padding: 4px; border: 0; border-radius: 5px; background: transparent; text-align: left; cursor: pointer; }
.fc-sb-ws-toggle:hover { background: var(--ui-row-hover-background); }
.fc-sb-chev { flex: none; color: var(--ui-text-tertiary); transition: transform 120ms ease; }
[aria-expanded="true"] > .fc-sb-chev, [aria-expanded="true"] .fc-sb-chev { transform: rotate(90deg); }
.fc-sb-ws-text { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.fc-sb-ws-label { font-size: 12px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-sb-ws-meta { display: flex; align-items: center; gap: 4px; min-width: 0; font-size: 10.5px; color: var(--ui-text-secondary); white-space: nowrap; overflow: hidden; }
.fc-sb-ws-meta > span { flex: none; }
.fc-sb-ws-meta > .fc-sb-ws-repo { flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.fc-sb-ws-meta .fc-sb-mono { font-size: 10.5px; }
.fc-sb-attn-text { color: var(--fc-sb-danger-text); font-weight: 600; }
.fc-sb-tone-done { color: var(--fc-sb-success-text); }
.fc-sb-tone-running { color: var(--ui-accent); }
.fc-sb-tone-queued { color: var(--fc-sb-warn-text); }
.fc-sb-tone-attention { color: var(--fc-sb-danger-text); }
.fc-sb-tone-pending, .fc-sb-tone-skipped { color: var(--ui-text-secondary); }

@keyframes fc-sb-pulse { 50% { opacity: 0.4; } }

/* card */
.fc-sb-card { min-width: 0; display: flex; flex-direction: column; gap: 5px; padding: 7px 8px 6px; border: 0; border-radius: 6px; background: transparent; cursor: pointer; }
.fc-sb-card:hover { background: var(--ui-row-hover-background); }
.fc-sb-card[data-attn="bad"] { background: color-mix(in srgb, var(--dt-destructive) 8%, transparent); }
.fc-sb-card[data-human="true"] { background: color-mix(in srgb, var(--ui-accent) 9%, transparent); }
.fc-sb-card[data-open="true"] { background: var(--ui-bg-elevated); box-shadow: 0 0 0 1px color-mix(in srgb, var(--ui-accent) 45%, var(--ui-stroke-secondary)); cursor: default; }
.fc-sb-card-top { display: flex; align-items: center; gap: 5px; min-width: 0; }
.fc-sb-dot { flex: none; width: 7px; height: 7px; border-radius: 999px; background: var(--ui-text-tertiary); }
.fc-sb-dot[data-status="running"] { background: var(--ui-accent); box-shadow: 0 0 0 3px color-mix(in srgb, var(--ui-accent) 22%, transparent); animation: fc-sb-pulse 1.6s ease-in-out infinite; }
.fc-sb-dot[data-status="blocked"], .fc-sb-dot[data-status="reject"] { background: var(--dt-destructive); }
.fc-sb-dot[data-status="needs_input"] { background: var(--fc-sb-warn); box-shadow: 0 0 0 3px color-mix(in srgb, var(--fc-sb-warn) 22%, transparent); }
.fc-sb-dot[data-status="triage"], .fc-sb-dot[data-status="ready"], .fc-sb-dot[data-status="todo"], .fc-sb-dot[data-status="review"] { background: var(--fc-sb-warn); }
.fc-sb-dot[data-status="done"] { background: var(--ui-success); }
.fc-sb-tag { flex: none; font-family: var(--dt-font-mono); font-size: 10px; line-height: 16px; padding: 0 5px; border-radius: 4px; white-space: nowrap; background: var(--ui-row-active-background); color: var(--ui-text-secondary); }
.fc-sb-tag[data-tone="pass"] { background: color-mix(in srgb, var(--ui-success) 16%, transparent); color: var(--fc-sb-success-text); }
.fc-sb-tag[data-tone="reject"] { background: color-mix(in srgb, var(--dt-destructive) 16%, transparent); color: var(--fc-sb-danger-text); }
.fc-sb-tag[data-tone="warn"] { background: color-mix(in srgb, var(--fc-sb-warn) 16%, transparent); color: var(--fc-sb-warn-text); }
.fc-sb-dur { margin-left: auto; flex: none; font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 10.5px; color: var(--ui-text-secondary); }
.fc-sb-card-title { margin: 0; font-size: 12px; font-weight: 500; line-height: 1.35; overflow-wrap: anywhere; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.fc-sb-card[data-open="true"] .fc-sb-card-title { -webkit-line-clamp: unset; display: block; }
.fc-sb-callout { display: flex; gap: 6px; align-items: flex-start; padding: 5px 7px; border-radius: 5px; font-size: 11px; line-height: 1.35; color: var(--fc-sb-danger-text); border: 1px solid color-mix(in srgb, var(--dt-destructive) 38%, transparent); background: color-mix(in srgb, var(--dt-destructive) 11%, transparent); }
.fc-sb-callout[data-tone="warn"] { color: var(--fc-sb-warn-text); border-color: color-mix(in srgb, var(--fc-sb-warn) 42%, transparent); background: color-mix(in srgb, var(--fc-sb-warn) 11%, transparent); }
.fc-sb-callout .fc-sb-ico { margin-top: 2px; }
.fc-sb-callout-body { min-width: 0; overflow-wrap: anywhere; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
.fc-sb-card[data-open="true"] .fc-sb-callout-body { -webkit-line-clamp: unset; display: block; }
.fc-sb-kind { font-family: var(--dt-font-mono); font-size: 9.5px; font-weight: 600; letter-spacing: 0.02em; text-transform: uppercase; padding: 0 4px; margin-right: 4px; border-radius: 3px; background: color-mix(in srgb, currentColor 12%, transparent); }
.fc-sb-card-foot { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; min-width: 0; margin: 0 -3px; }
.fc-sb-card-foot > .fc-sb-btn { height: 22px; font-size: 11px; }
.fc-sb-pr { display: inline-flex; align-items: center; gap: 3px; height: 20px; padding: 0 5px; border-radius: 4px; border: 1px solid var(--ui-stroke-secondary); font-family: var(--dt-font-mono); font-size: 10.5px; color: var(--ui-text-primary); text-decoration: none; white-space: nowrap; min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.fc-sb-pr:hover { background: var(--ui-row-hover-background); border-color: var(--ui-accent); }
.fc-sb-idbtn { display: inline-flex; align-items: center; gap: 3px; height: 20px; padding: 0 5px; border: 1px solid var(--ui-stroke-secondary); border-radius: 4px; background: transparent; font-size: 10.5px; color: var(--ui-text-secondary) !important; cursor: pointer; white-space: nowrap; }
.fc-sb-idbtn:hover { background: var(--ui-row-hover-background); color: var(--ui-text-primary) !important; }
.fc-sb-iconbtn { margin-left: auto; flex: none; display: inline-flex; align-items: center; justify-content: center; width: 22px; height: 22px; border: 0; border-radius: 4px; background: transparent; cursor: pointer; }
.fc-sb-iconbtn:hover { background: var(--ui-row-hover-background); }
.fc-sb-drawer { margin: 2px 0 0; padding: 6px 0 2px; border-top: 1px solid var(--ui-stroke-tertiary); display: grid; grid-template-columns: 58px minmax(0, 1fr); gap: 4px 8px; font-size: 11px; cursor: auto; }
.fc-sb-drawer dt { color: var(--ui-text-secondary); }
.fc-sb-drawer dd { margin: 0; min-width: 0; overflow-wrap: anywhere; display: flex; flex-wrap: wrap; align-items: center; gap: 4px; }
.fc-sb-drawer .fc-sb-full { grid-column: 1 / -1; }
.fc-sb-summary { padding: 6px 7px; border-radius: 5px; background: var(--ui-row-hover-background); color: var(--ui-text-primary); line-height: 1.4; }
.fc-sb-chip { font-family: var(--dt-font-mono); font-size: 10px; line-height: 16px; padding: 0 5px; border-radius: 4px; border: 1px solid var(--ui-stroke-secondary); color: var(--ui-text-secondary); }

/* empty + skeleton */
.fc-sb-empty { margin: 28px 10px; display: flex; flex-direction: column; align-items: center; gap: 6px; text-align: center; color: var(--ui-text-secondary); font-size: 11.5px; }
.fc-sb-empty-ico { width: 32px; height: 32px; border-radius: 999px; display: grid; place-items: center; background: var(--ui-row-active-background); color: var(--ui-text-secondary); margin-bottom: 2px; }
.fc-sb-empty h3 { margin: 0; font-size: 13px; font-weight: 600; color: var(--ui-text-primary); }
.fc-sb-empty p { margin: 0 0 6px; max-width: 220px; }
.fc-sb-skel { border: 1px solid var(--ui-stroke-secondary); border-radius: 8px; padding: 10px; display: flex; flex-direction: column; gap: 7px; }
.fc-sb-skel span { display: block; height: 8px; border-radius: 4px; background: color-mix(in srgb, var(--ui-text-secondary) 22%, transparent); animation: fc-sb-pulse 1.6s ease-in-out infinite; }
.fc-sb-sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
@media (prefers-reduced-motion: reduce) {
  .fc-sb *, .fc-sb *::after { animation: none !important; transition: none !important; }
}
/* Decision Trail — dashboard (.fc-trail*): host theme tokens, transparent, currentColor and color-mix only. */
.fc-trail {
  --fc-trail-warn: var(--ui-warning, var(--ui-yellow, color-mix(in srgb, var(--dt-destructive) 55%, var(--ui-success))));
  --fc-trail-ok-text: color-mix(in srgb, var(--ui-success) 78%, var(--ui-text-primary));
  --fc-trail-bad-text: color-mix(in srgb, var(--dt-destructive) 72%, var(--ui-text-primary));
  --fc-trail-warn-text: color-mix(in srgb, var(--fc-trail-warn) 52%, var(--ui-text-primary));
  --fc-trail-info-text: color-mix(in srgb, var(--ui-accent) 70%, var(--ui-text-primary));
}
.fc-trail-head-l { min-width: 0; }

.fc-trail-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 8px 10px; margin-bottom: 8px; border: 1px solid var(--ui-stroke-secondary); border-radius: 8px; background: var(--ui-bg-elevated); }
.fc-trail-bar[data-disabled="true"] { opacity: 0.58; }
.fc-trail-sel { display: inline-flex; align-items: center; gap: 6px; min-width: 0; }
.fc-trail-sel label { font-size: 11px; color: var(--ui-text-secondary); white-space: nowrap; }
.fc-trail-sel .fc-input { width: auto; min-width: 140px; max-width: 240px; padding-right: 4px; }
.fc-trail-sel .fc-input[data-set="true"] { border-color: color-mix(in srgb, var(--ui-accent) 60%, transparent); }
.fc-trail-phases button:disabled, .fc-trail-sel .fc-input:disabled { opacity: 0.55; cursor: default; }

.fc-trail-phase { display: inline-flex; align-items: center; height: 18px; padding: 0 6px; border-radius: 4px; font-family: var(--dt-font-mono); font-size: 10.5px; background: var(--ui-row-active-background); color: var(--ui-text-secondary); white-space: nowrap; }
.fc-trail-phase[data-phase="escape"], .fc-trail-phase[data-phase="watchdog"] { box-shadow: inset 0 0 0 1px var(--ui-stroke-secondary); color: var(--ui-text-primary); }

.fc-trail-pill { display: inline-flex; align-items: center; gap: 4px; max-width: 100%; height: 20px; box-sizing: border-box; padding: 0 7px; border-radius: 999px; border: 1px solid var(--ui-stroke-secondary); background: transparent; font-family: var(--dt-font-mono); font-size: 11px; color: var(--ui-text-secondary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; text-decoration: none; }
.fc-trail-pill .fc-trail-k { font-family: var(--dt-font-sans); color: var(--ui-text-tertiary); }
.fc-trail-pill[data-tone="ok"] { border-color: color-mix(in srgb, var(--ui-success) 40%, transparent); color: var(--fc-trail-ok-text); }
.fc-trail-pill[data-tone="bad"] { border-color: color-mix(in srgb, var(--dt-destructive) 45%, transparent); color: var(--fc-trail-bad-text); }
a.fc-trail-pill:hover, button.fc-trail-pill:hover { background: var(--ui-row-hover-background); border-color: var(--ui-accent); color: var(--ui-text-primary); }
button.fc-trail-pill { font: inherit; font-family: var(--dt-font-mono); font-size: 11px; cursor: pointer; }
.fc-trail :focus-visible { outline: 2px solid var(--ui-accent); outline-offset: 1px; }

.fc-trail-state { display: flex; flex-direction: column; align-items: center; gap: 6px; padding: 32px 16px 34px; border: 1px dashed var(--ui-stroke-secondary); border-radius: 8px; text-align: center; color: var(--ui-text-secondary); font-size: 12px; }
.fc-trail-state h3 { margin: 0; font-size: 13px; font-weight: 600; color: var(--ui-text-primary); }
.fc-trail-state p { margin: 0; max-width: 46ch; line-height: 1.5; }
.fc-trail-state-ico { width: 32px; height: 32px; border-radius: 999px; display: grid; place-items: center; background: var(--ui-row-active-background); color: var(--ui-text-secondary); margin-bottom: 2px; }
.fc-trail-state .fc-step-cmd { margin: 6px 0 2px; color: var(--ui-text-primary); }
.fc-trail-state .fc-btn { margin-top: 6px; }
.fc-trail-active { display: flex; flex-wrap: wrap; justify-content: center; gap: 4px; }
.fc-trail-alert { align-items: center; padding: 9px 10px 9px 12px; }
.fc-trail-alert .fc-trail-alert-body { flex: 1; min-width: 0; }
.fc-trail-alert .fc-trail-alert-body b { color: var(--ui-text-primary); }
.fc-trail-alert .fc-btn { flex: none; display: inline-flex; align-items: center; gap: 5px; color: var(--ui-text-primary); }
.fc-trail-sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
@media (prefers-reduced-motion: reduce) {
  .fc-trail * { animation: none !important; transition: none !important; }
}

/* Decision Trail — sidebar (.fc-sb-trail*): inside .fc-sb, reuses --fc-sb-* tone tokens. */
.fc-sb-trail { display: flex; flex-direction: column; gap: 5px; }
.fc-sb-trail-toggle { width: 100%; display: flex; align-items: center; gap: 6px; height: 26px; padding: 0 7px; border: 1px dashed var(--ui-stroke-secondary); border-radius: 6px; background: transparent; color: var(--ui-text-secondary) !important; font-size: 11px; cursor: pointer; text-align: left; min-width: 0; }
.fc-sb-trail-toggle:hover { background: var(--ui-row-hover-background); color: var(--ui-text-primary) !important; }
.fc-sb-trail-toggle .fc-sb-trail-phases { flex: 1; min-width: 0; opacity: 0.82; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; font-family: var(--dt-font-mono); font-size: 10px; }
.fc-sb-trail-toggle .fc-sb-trail-flag { flex: none; display: inline-flex; align-items: center; gap: 3px; font-size: 10.5px; font-weight: 600; color: var(--fc-sb-danger-text); }
.fc-sb-trail-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; border: 1px solid var(--ui-stroke-tertiary); border-radius: 6px; overflow: hidden; }
.fc-sb-trail-item { min-width: 0; display: flex; flex-direction: column; gap: 3px; padding: 6px 7px; border-bottom: 1px solid var(--ui-stroke-tertiary); }
.fc-sb-trail-item:last-child { border-bottom: 0; }
.fc-sb-trail-item[data-superseded="true"] { background: color-mix(in srgb, var(--ui-text-tertiary) 6%, transparent); }
.fc-sb-trail-item[data-superseded="true"] .fc-sb-trail-title { color: var(--ui-text-secondary); text-decoration: line-through; text-decoration-color: var(--ui-text-tertiary); }
.fc-sb-trail-top { display: flex; flex-wrap: wrap; align-items: center; gap: 3px 4px; min-width: 0; }
.fc-sb-trail-time { margin-left: auto; flex: none; font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 10px; color: var(--ui-text-secondary); }
.fc-sb-trail-title { margin: 0; font-size: 11.5px; font-weight: 500; line-height: 1.35; overflow-wrap: anywhere; }
.fc-sb-trail-why { margin: 0; font-size: 11px; line-height: 1.4; color: var(--ui-text-secondary); overflow-wrap: anywhere; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.fc-sb-trail-ev { display: flex; flex-wrap: wrap; gap: 3px; min-width: 0; }
.fc-sb-trail-ev .fc-sb-chip { max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fc-sb-trail-ev .fc-sb-chip[data-tone="ok"] { color: var(--fc-sb-success-text); border-color: color-mix(in srgb, var(--ui-success) 40%, transparent); }
.fc-sb-trail-ev .fc-sb-chip[data-tone="bad"] { color: var(--fc-sb-danger-text); border-color: color-mix(in srgb, var(--dt-destructive) 45%, transparent); }
.fc-sb-tag[data-tone="info"] { background: color-mix(in srgb, var(--ui-accent) 14%, transparent); color: color-mix(in srgb, var(--ui-accent) 70%, var(--ui-text-primary)); }
.fc-sb-trail-sup { flex: none; font-size: 10px; line-height: 16px; padding: 0 4px; border-radius: 4px; border: 1px dashed var(--ui-stroke-secondary); color: var(--ui-text-secondary); white-space: nowrap; }
.fc-sb-trail-more { display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 5px 7px; font-size: 10.5px; color: var(--ui-text-secondary); background: var(--ui-row-hover-background); }
.fc-sb-trail-more button { border: 0; background: transparent; padding: 0; color: var(--ui-accent) !important; font-size: 10.5px; cursor: pointer; white-space: nowrap; }
.fc-sb-trail-more button:hover { text-decoration: underline; }
.fc-sb-drawer .fc-sb-trail-dt { margin-top: 3px; padding-top: 5px; border-top: 1px dashed var(--ui-stroke-tertiary); }
.fc-sb-drawer .fc-sb-trail-dd { display: block; }
.fc-sb-drawer .fc-sb-trail-dd .fc-sb-trail-list { margin-top: 1px; }
.fc-sb-trail-none { color: var(--ui-text-tertiary); font-style: italic; font-size: 11px; }

/* v0.2.0 polish — verification panels, rigor, trends (.fc-kpi*, .fc-trend*, .fc-spark*, .fc-vp*, .fc-sb-panel*, .fc-sb-vendor*): host tokens, transparent, currentColor and color-mix only. */
.fc-page, .fc-settings, .fc-sb {
  --fc-warn: var(--ui-warning, var(--ui-yellow, color-mix(in srgb, var(--dt-destructive) 55%, var(--ui-success))));
  --fc-ok-text: color-mix(in srgb, var(--ui-success) 78%, var(--ui-text-primary));
  --fc-bad-text: color-mix(in srgb, var(--dt-destructive) 72%, var(--ui-text-primary));
  --fc-warn-text: color-mix(in srgb, var(--fc-warn) 52%, var(--ui-text-primary));
  --fc-info-text: color-mix(in srgb, var(--ui-accent) 70%, var(--ui-text-primary));
}
.fc-wrap { container-type: inline-size; }
.fc-grid--6 { grid-template-columns: repeat(3, minmax(0, 1fr)); }
@container (max-width: 700px) { .fc-grid--6 { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@container (max-width: 420px) { .fc-grid--6 { grid-template-columns: minmax(0, 1fr); } }
.fc-kpi-vp { display: flex; flex-direction: column; min-width: 0; }
.fc-kpi-vp[data-flag="disagree"] { border-color: color-mix(in srgb, var(--fc-warn) 55%, var(--ui-stroke-secondary)); }
.fc-kpi-row { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 4px 8px; }
.fc-kpi-unit { font-size: 12px; font-weight: 400; color: var(--ui-text-secondary); margin-left: 4px; }
.fc-kpi-flag { display: inline-flex; align-items: center; gap: 4px; height: 20px; padding: 0 7px; border-radius: 999px; font-size: 11px; font-weight: 600; white-space: nowrap; color: var(--fc-warn-text); background: color-mix(in srgb, var(--fc-warn) 17%, transparent); border: 1px solid color-mix(in srgb, var(--fc-warn) 45%, transparent); }
.fc-kpi-bar { display: flex; gap: 2px; height: 4px; margin-top: 8px; border-radius: 2px; overflow: hidden; }
.fc-kpi-bar > span { min-width: 3px; border-radius: 2px; background: var(--ui-stroke-secondary); }
.fc-kpi-bar > [data-tone="ok"] { background: var(--ui-success); }
.fc-kpi-bar > [data-tone="bad"] { background: var(--dt-destructive); }
.fc-kpi-bar > [data-tone="warn"] { background: var(--fc-warn); }
.fc-kpi-bar > [data-tone="pending"] { background: repeating-linear-gradient(135deg, var(--ui-text-secondary) 0 2px, transparent 2px 4px); opacity: .6; }
.fc-kpi-break { display: flex; flex-wrap: wrap; gap: 2px 8px; margin-top: 5px; font-size: 11px; color: var(--ui-text-secondary); font-variant-numeric: tabular-nums; }
.fc-kpi-break b { font-weight: 600; color: var(--ui-text-primary); }
.fc-kpi-break [data-tone="ok"] b { color: var(--fc-ok-text); }
.fc-kpi-break [data-tone="bad"] b { color: var(--fc-bad-text); }
.fc-kpi-break [data-tone="warn"] b { color: var(--fc-warn-text); }

.fc-trend { margin: -4px 0 20px; }
.fc-trend-head { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 6px 12px; margin-bottom: 8px; }
.fc-trend-head h2 { margin: 0; font-size: 13px; font-weight: 600; }
.fc-trend-srcs { display: flex; flex-wrap: wrap; gap: 4px; }
.fc-trend-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
@container (max-width: 700px) { .fc-trend-grid { grid-template-columns: minmax(0, 1fr); } }
.fc-trend[data-stale="true"] .fc-trend-grid { opacity: 0.62; }
.fc-trend > .fc-alert { margin-bottom: 8px; }
.fc-spark { min-width: 0; display: flex; flex-direction: column; gap: 4px; padding: 10px 12px 9px; }
.fc-spark-top { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; min-width: 0; }
.fc-spark-v { font-size: 18px; font-weight: 600; font-variant-numeric: tabular-nums; line-height: 1.2; }
.fc-spark-v small { font-size: 11px; font-weight: 400; color: var(--ui-text-secondary); margin-left: 6px; }
.fc-spark-delta { display: inline-flex; align-items: center; gap: 3px; font-family: var(--dt-font-mono); font-size: 11px; font-weight: 600; white-space: nowrap; color: var(--ui-text-secondary); }
.fc-spark-delta[data-tone="ok"] { color: var(--fc-ok-text); }
.fc-spark-delta[data-tone="bad"] { color: var(--fc-bad-text); }
.fc-spark-plot { position: relative; display: block; border-radius: 4px; cursor: crosshair; touch-action: none; }
.fc-spark-plot:focus-visible { outline: 2px solid var(--ui-accent); outline-offset: 2px; }
.fc-spark-svg { display: block; width: 100%; height: 56px; overflow: visible; }
.fc-spark-base { stroke: var(--ui-stroke-tertiary); stroke-width: 1; vector-effect: non-scaling-stroke; }
.fc-spark-line { fill: none; stroke: var(--ui-accent); stroke-width: 1.75; stroke-linejoin: round; stroke-linecap: round; vector-effect: non-scaling-stroke; }
.fc-spark-line--2 { stroke: color-mix(in srgb, var(--ui-text-primary) 50%, var(--ui-text-secondary)); stroke-width: 1.4; stroke-dasharray: 3 3; }
.fc-spark[data-metric="escape"] .fc-spark-line { stroke: var(--fc-warn); }
.fc-spark-area { fill: color-mix(in srgb, var(--fc-warn) 14%, transparent); stroke: none; }
.fc-spark-end { fill: var(--ui-bg-elevated); stroke: currentColor; stroke-width: 1.5; vector-effect: non-scaling-stroke; }
.fc-spark-cursor { stroke: var(--ui-stroke-primary, var(--ui-stroke-secondary)); stroke-width: 1; vector-effect: non-scaling-stroke; }
.fc-spark-hot { fill: currentColor; stroke: var(--ui-bg-elevated); stroke-width: 2; vector-effect: non-scaling-stroke; }
.fc-spark-legend { display: flex; flex-wrap: wrap; gap: 2px 10px; font-size: 10.5px; color: var(--ui-text-secondary); }
.fc-spark-legend i { display: inline-block; width: 12px; height: 0; margin-right: 4px; vertical-align: middle; border-top: 2px solid var(--ui-accent); }
.fc-spark-legend i[data-s="2"] { border-top: 1.5px dashed color-mix(in srgb, var(--ui-text-primary) 50%, var(--ui-text-secondary)); }
.fc-spark-read { margin-top: auto; min-height: 18px; display: flex; flex-wrap: wrap; align-items: center; gap: 2px 6px; font-size: 11px; color: var(--ui-text-secondary); font-variant-numeric: tabular-nums; }
.fc-spark-read b { font-family: var(--dt-font-mono); font-weight: 600; color: var(--ui-text-primary); }
.fc-spark-read .fc-trail-pill { height: 18px; font-size: 10.5px; padding: 0 6px; }
.fc-trend-skel { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
@container (max-width: 700px) { .fc-trend-skel { grid-template-columns: minmax(0, 1fr); } }
.fc-trend-skel > div { height: 132px; box-sizing: border-box; display: flex; flex-direction: column; gap: 8px; }
.fc-trend-skel span { display: block; height: 8px; border-radius: 4px; background: color-mix(in srgb, var(--ui-text-secondary) 20%, transparent); animation: fc-sb-pulse 1.6s ease-in-out infinite; }
.fc-trend-skel span.fc-skel-plot { height: 56px; margin-top: auto; background: color-mix(in srgb, var(--ui-text-secondary) 10%, transparent); }
.fc-trend-cmd { font-family: var(--dt-font-mono); font-size: 11px; padding: 2px 7px; border-radius: 5px; background: var(--ui-row-active-background); color: var(--ui-text-primary); }

.fc-vp { margin-bottom: 10px; padding: 10px 12px; display: flex; flex-direction: column; gap: 8px; }
.fc-vp-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 8px; min-width: 0; }
.fc-vp-title { font-size: 12px; font-weight: 600; margin-right: 2px; }
.fc-vp-lbl { font-size: 11px; color: var(--ui-text-secondary); }
.fc-vp-src { margin-left: auto; font-family: var(--dt-font-mono); font-size: 10.5px; color: var(--ui-text-secondary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
.fc-rigor { font-weight: 600; }
.fc-rigor[data-rigor="standard"] { border-color: var(--ui-stroke-primary, var(--ui-stroke-secondary)); color: var(--ui-text-primary); }
.fc-rigor[data-rigor="high"] { border-color: color-mix(in srgb, var(--ui-accent) 55%, transparent); background: color-mix(in srgb, var(--ui-accent) 15%, transparent); color: var(--fc-info-text); }
.fc-ready { display: inline-flex; align-items: center; gap: 4px; height: 20px; padding: 0 8px 0 6px; border-radius: 999px; font-size: 11px; font-weight: 600; white-space: nowrap; }
.fc-ready[data-tone="ok"] { color: var(--fc-ok-text); background: color-mix(in srgb, var(--ui-success) 15%, transparent); }
.fc-ready[data-tone="warn"] { color: var(--fc-warn-text); background: color-mix(in srgb, var(--fc-warn) 17%, transparent); }
.fc-ready[data-tone="muted"] { color: var(--ui-text-secondary); background: var(--ui-row-active-background); }
.fc-vp-members { list-style: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; gap: 6px; }
.fc-vp-member { display: inline-flex; align-items: center; gap: 6px; min-width: 0; max-width: 100%; height: 26px; box-sizing: border-box; padding: 0 4px 0 8px; border: 1px solid var(--ui-stroke-tertiary); border-radius: 6px; background: var(--ui-chat-surface-background); }
.fc-vp-member .fc-mono { color: var(--ui-text-primary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
.fc-vp-idx { font-family: var(--dt-font-mono); font-size: 10px; color: var(--ui-text-secondary); }
.fc-vendor { flex: none; display: inline-flex; align-items: center; gap: 3px; height: 18px; padding: 0 6px; border-radius: 4px; font-family: var(--dt-font-mono); font-size: 10.5px; color: var(--ui-text-secondary); background: var(--ui-row-active-background); white-space: nowrap; }
.fc-vendor[data-dup="true"] { color: var(--fc-warn-text); background: color-mix(in srgb, var(--fc-warn) 17%, transparent); }
.fc-vp-warn { display: flex; align-items: flex-start; gap: 7px; padding: 7px 10px; border-radius: 6px; font-size: 12px; color: var(--fc-warn-text); border: 1px solid color-mix(in srgb, var(--fc-warn) 45%, transparent); background: color-mix(in srgb, var(--fc-warn) 10%, transparent); }
.fc-vp-warn svg { flex: none; margin-top: 2px; }
.fc-vp-warn ul { margin: 3px 0 0; padding-left: 16px; color: var(--ui-text-secondary); font-size: 11.5px; }
.fc-vp-empty { margin: 0; font-size: 11.5px; color: var(--ui-text-secondary); }
.fc-vp-skel { height: 8px; width: 60%; border-radius: 4px; background: color-mix(in srgb, var(--ui-text-secondary) 20%, transparent); animation: fc-sb-pulse 1.6s ease-in-out infinite; }

.fc-tag--set[data-rigor="high"] svg { flex: none; }

.fc-sb-dot[data-status="inconclusive"] { background: var(--fc-warn); }
.fc-sb-card[data-attn="warn"] { background: color-mix(in srgb, var(--fc-warn) 9%, transparent); }
.fc-sb-vendor { flex: none; display: inline-flex; align-items: center; gap: 3px; max-width: 100%; font-family: var(--dt-font-mono); font-size: 10px; line-height: 16px; padding: 0 5px; border-radius: 4px; border: 1px solid var(--ui-stroke-secondary); color: var(--ui-text-secondary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-sb-vendor[data-verdict="pass"] { color: var(--fc-ok-text); }
.fc-sb-vendor[data-verdict="reject"] { color: var(--fc-bad-text); border-color: color-mix(in srgb, var(--dt-destructive) 40%, var(--ui-stroke-secondary)); }
.fc-sb-vendor[data-verdict="inconclusive"] { color: var(--fc-warn-text); }
.fc-sb-lane { color: var(--ui-text-secondary); font-family: var(--dt-font-mono); font-size: 10.5px; }
.fc-sb-panel { margin: 0; padding: 0; display: flex; flex-direction: column; min-width: 0; border-radius: 6px; background: color-mix(in srgb, var(--ui-text-secondary) 5%, transparent); }
.fc-sb-panel[data-tone="reject"] { background: color-mix(in srgb, var(--dt-destructive) 7%, transparent); }
.fc-sb-strip-bar { width: 100%; min-width: 0; display: flex; align-items: center; gap: 5px; min-height: 28px; padding: 3px 6px; border: 0; border-radius: 6px; background: transparent; text-align: left; cursor: pointer; }
.fc-sb-strip-bar:hover { background: var(--ui-row-hover-background); }
.fc-sb-strip-k { flex: none; display: inline-flex; align-items: center; gap: 4px; font-size: 10px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em; color: var(--ui-text-tertiary); }
.fc-sb-strip-sum { flex: 1 1 auto; min-width: 0; font-size: 11px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-sb-strip-body { display: flex; flex-direction: column; gap: 6px; min-width: 0; padding: 0 7px 7px; }
.fc-sb-strip-acts { display: flex; align-items: center; gap: 6px; min-width: 0; }
.fc-sb-vendors { display: flex; flex-wrap: wrap; gap: 3px; min-width: 0; }
.fc-sb-callout[data-kind="disagree"] .fc-sb-callout-body { -webkit-line-clamp: 4; }
.fc-sb-callout[data-kind="disagree"] .fc-sb-callout-body q { color: var(--ui-text-primary); }
@media (prefers-reduced-motion: reduce) {
  .fc-trend-skel span, .fc-vp-skel { animation: none !important; }
}

/* v0.4.0 Wave 5 — workstream modes, /arena strip, 12-phase trail, harness badge: host tokens, transparent, currentColor and color-mix only. */
.fc-sb-ws-labelrow { display: flex; align-items: center; gap: 5px; min-width: 0; container-type: inline-size; }
.fc-sb-ws-labelrow > .fc-sb-ws-label { flex: 0 1 auto; min-width: 0; }
.fc-sb-mode { flex: none; display: inline-flex; align-items: center; gap: 3px; height: 16px; padding: 0 5px 0 4px; border: 1px solid transparent; border-radius: 4px; font-family: var(--dt-font-mono); font-size: 10px; font-weight: 500; line-height: 1; white-space: nowrap; color: var(--ui-text-secondary); background: var(--ui-row-active-background); }
.fc-sb-mode[data-mode="perf"] { color: var(--fc-info-text); background: color-mix(in srgb, var(--ui-accent) 14%, transparent); }
.fc-sb-mode[data-mode="investigate"] { color: var(--fc-info-text); background: transparent; border: 1px dashed color-mix(in srgb, var(--ui-accent) 55%, transparent); }
.fc-sb-mode-ro { color: var(--ui-text-secondary); }
@container (max-width: 230px) { .fc-sb-mode-ro { display: none; } }
.fc-sb-report { display: inline-flex; align-items: center; gap: 3px; font-weight: 500; }
.fc-sb-report[data-ready="true"] { color: var(--fc-sb-success-text); }
.fc-sb-report[data-ready="false"] { color: var(--ui-text-secondary); }
.fc-sb-arena { container-type: inline-size; }
.fc-sb-arena-target { flex: none; font-family: var(--dt-font-mono); font-size: 10px; line-height: 14px; padding: 0 4px; border-radius: 4px; border: 1px solid var(--ui-stroke-primary, var(--ui-stroke-secondary)); color: var(--ui-text-primary); }
.fc-sb-vendor[data-run="ready"] { color: var(--fc-ok-text); }
.fc-sb-vendor[data-run="running"] { color: var(--fc-info-text); }
.fc-sb-vendor[data-run="no-artifact"] { color: var(--fc-warn-text); border-color: color-mix(in srgb, var(--fc-warn) 40%, var(--ui-stroke-secondary)); }
.fc-sb-vendor[data-run="failed"] { color: var(--fc-bad-text); border-color: color-mix(in srgb, var(--dt-destructive) 40%, var(--ui-stroke-secondary)); }
.fc-sb-vendor[data-role="judge"] { border-style: dashed; }
.fc-sb-vendor[data-role="judge"][data-cross="true"] { border-color: color-mix(in srgb, var(--ui-accent) 50%, transparent); }
.fc-sb-vendor[data-role="judge"][data-cross="false"] { color: var(--fc-warn-text); background: color-mix(in srgb, var(--fc-warn) 14%, transparent); }
.fc-sb-arena-tag { flex: 0 1 auto; min-width: 0; color: var(--fc-info-text); border-color: color-mix(in srgb, var(--ui-accent) 45%, transparent); }
/* Blocked arena callout: same 48% foreground mix as the amber callouts, so it stays legible in dark themes. */
.fc-sb-arena .fc-sb-callout[data-kind="blocked"] { color: color-mix(in srgb, var(--dt-destructive) 48%, var(--ui-text-primary)); }
/* Drawer Arena row: id, target and status wrap instead of crowding at 280px / 344px. */
.fc-sb-drawer dd[data-field="arena"] { flex-wrap: wrap; row-gap: 3px; }
.fc-sb-drawer dd[data-field="arena"] .fc-sb-mono { min-width: 0; overflow-wrap: anywhere; }
.fc-trail-pill[data-tone="warn"] { border-color: color-mix(in srgb, var(--fc-trail-warn) 50%, transparent); color: var(--fc-trail-warn-text); }
.fc-trail-pill[data-tone="info"] { border-color: color-mix(in srgb, var(--ui-accent) 45%, transparent); color: var(--fc-trail-info-text); }
.fc-sb-trail-ev .fc-sb-chip[data-tone="warn"] { color: var(--fc-sb-warn-text); border-color: color-mix(in srgb, var(--fc-sb-warn) 45%, transparent); }
.fc-sb-trail-ev .fc-sb-chip[data-tone="muted"] { color: var(--ui-text-secondary); border-style: dashed; }
.fc-sb-trail-ev .fc-sb-chip[data-tone="info"] { color: var(--fc-info-text); border-color: color-mix(in srgb, var(--ui-accent) 45%, transparent); }
@container (max-width: 640px) {
  .fc-trail-sel { flex: 1 1 220px; }
  .fc-trail-sel .fc-input { flex: 1; min-width: 0; max-width: none; }
}
.fc-harness { display: flex; width: fit-content; align-items: center; gap: 4px; max-width: 100%; height: 18px; margin-top: 4px; padding: 0 6px 0 5px; border-radius: 999px; border: 1px solid var(--ui-stroke-secondary); font-family: var(--dt-font-mono); font-size: 10.5px; color: var(--ui-text-secondary); white-space: nowrap; overflow: hidden; box-sizing: border-box; }
.fc-harness .fc-sb-ico { flex: none; }
.fc-harness-k { flex: none; font-family: var(--dt-font-sans); color: var(--ui-text-tertiary); }
.fc-harness-t { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.fc-harness[data-state="ok"] .fc-sb-ico { color: var(--fc-ok-text); }
.fc-harness[data-state="error"] { color: var(--fc-warn-text); border-color: color-mix(in srgb, var(--fc-warn) 50%, transparent); background: color-mix(in srgb, var(--fc-warn) 12%, transparent); font-weight: 600; }
.fc-harness[data-state="error"] .fc-harness-k { color: inherit; font-weight: 400; }
.fc-harness[data-state="absent"] { border-style: dashed; border-color: color-mix(in srgb, var(--ui-text-secondary) 38%, transparent); color: var(--ui-text-tertiary); }
/* Decision History + control plane (DESIGN.md d_889fc8b89d65: .fc-dh*, .fc-m*, .fc-au*, .fc-md, .fc-sb-appr*, .fc-sb-reeval): host tokens, transparent, currentColor and color-mix only. */
.fc-spacer { flex: 1 1 auto; }
.fc-dh .fc-btn, .fc-m .fc-btn, .fc-au .fc-btn, .fc-act-btns .fc-btn { display: inline-flex; align-items: center; gap: 6px; }
.fc-btn--s { height: 24px; padding: 0 8px; font-size: 11.5px; }
textarea.fc-input { height: auto; padding: 6px 8px; resize: vertical; line-height: 1.45; }
.fc-chip { display: inline-flex; align-items: center; gap: 4px; max-width: 100%; height: 20px; box-sizing: border-box; padding: 0 7px; border-radius: 5px; border: 1px solid var(--ui-stroke-tertiary); background: transparent; font-size: 11px; color: var(--ui-text-secondary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; text-decoration: none; font-variant-numeric: tabular-nums; }
.fc-chip code, .fc-chip b { font-family: var(--dt-font-mono); color: var(--ui-text-primary); }
.fc-chip .fc-chip-k { color: var(--ui-text-tertiary); }
.fc-chip[data-ev] { font-family: var(--dt-font-mono); }
.fc-chip[data-ev] .fc-chip-k { font-family: var(--dt-font-sans); }
.fc-chip[data-tone="ok"] { color: var(--fc-ok-text); border-color: transparent; background: color-mix(in srgb, var(--ui-success) 14%, transparent); }
.fc-chip[data-tone="bad"] { color: var(--fc-bad-text); border-color: transparent; background: color-mix(in srgb, var(--dt-destructive) 14%, transparent); }
.fc-chip[data-tone="warn"] { color: var(--fc-warn-text); border-color: transparent; background: color-mix(in srgb, var(--fc-warn) 16%, transparent); }
.fc-chip[data-tone="info"] { color: var(--fc-info-text); border-color: transparent; background: color-mix(in srgb, var(--ui-accent) 14%, transparent); }
.fc-dh-mode { margin-left: 1px; padding-left: 5px; border-left: 1px solid var(--ui-stroke-secondary); color: var(--fc-info-text); font-family: var(--dt-font-sans); }
.fc-chip--muted { border-style: dashed; color: var(--ui-text-tertiary); }
.fc-chip[data-tone="muted"] { border-style: dashed; color: var(--ui-text-secondary); }
a.fc-chip, button.fc-chip { cursor: pointer; font: inherit; font-family: var(--dt-font-mono); font-size: 11px; }
a.fc-chip:hover, button.fc-chip:hover { border-color: var(--ui-stroke-primary, var(--ui-stroke-secondary)); color: var(--ui-text-primary); }
.fc-seg { display: inline-flex; padding: 2px; gap: 2px; border-radius: 7px; border: 1px solid var(--ui-stroke-tertiary); background: var(--ui-row-hover-background); }
.fc-seg button { display: inline-flex; align-items: center; gap: 6px; height: 24px; padding: 0 10px; border: 0; border-radius: 5px; background: transparent; color: var(--ui-text-secondary); font: inherit; font-size: 12px; cursor: pointer; white-space: nowrap; }
.fc-seg button:hover:not(:disabled) { color: var(--ui-text-primary); }
.fc-seg button:disabled { opacity: 0.55; cursor: default; }
.fc-seg button[aria-pressed="true"] { background: var(--ui-chat-surface-background); color: var(--ui-text-primary); font-weight: 600; box-shadow: 0 0 0 1px var(--ui-stroke-secondary); }
.fc-count { min-width: 16px; height: 16px; box-sizing: border-box; padding: 0 4px; border-radius: 8px; font-size: 10px; line-height: 16px; text-align: center; font-weight: 700; font-family: var(--dt-font-mono); background: color-mix(in srgb, var(--fc-warn) 22%, transparent); color: var(--fc-warn-text); }
.fc-chk { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--ui-text-secondary); cursor: pointer; white-space: nowrap; }
.fc-chk input { accent-color: var(--ui-accent); margin: 0; }
.fc-chk--wrap { align-items: flex-start; white-space: normal; line-height: 1.45; }
.fc-chk--wrap input { margin-top: 2px; }
.fc-chk code, .fc-m code, .fc-au code, .fc-sb-confirm code, .fc-sb-appr code { font-family: var(--dt-font-mono); font-size: 0.92em; }
.fc-banner { display: flex; gap: 8px; align-items: flex-start; padding: 8px 10px; border-radius: 7px; font-size: 12px; }
.fc-banner > svg { flex: none; margin-top: 2px; }
.fc-banner[data-tone="bad"] { background: color-mix(in srgb, var(--dt-destructive) 11%, transparent); border: 1px solid color-mix(in srgb, var(--dt-destructive) 35%, transparent); color: var(--fc-bad-text); }
.fc-banner[data-tone="warn"] { background: color-mix(in srgb, var(--fc-warn) 10%, transparent); border: 1px solid color-mix(in srgb, var(--fc-warn) 35%, transparent); color: var(--fc-warn-text); }
.fc-banner[data-tone="ok"] { background: color-mix(in srgb, var(--ui-success) 10%, transparent); border: 1px solid color-mix(in srgb, var(--ui-success) 32%, transparent); color: var(--fc-ok-text); }
.fc-banner[data-tone="info"] { background: color-mix(in srgb, var(--ui-accent) 9%, transparent); border: 1px solid color-mix(in srgb, var(--ui-accent) 30%, transparent); color: var(--fc-info-text); }
.fc-banner b { font-weight: 600; }
.fc-banner-body { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.fc-banner-detail { display: block; margin-top: 4px; font-family: var(--dt-font-mono, ui-monospace, monospace); font-size: 11px; opacity: .9; }

.fc-dh .fc-sec-head { align-items: flex-end; }
.fc-dh-status { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.fc-dh-status .fc-btn { height: 28px; }
.fc-dh-audit { margin-bottom: 8px; border: 1px solid color-mix(in srgb, var(--fc-warn) 38%, transparent); background: color-mix(in srgb, var(--fc-warn) 7%, transparent); border-radius: 8px; }
.fc-dh-audit-head { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; width: 100%; padding: 8px 12px; border: 0; background: transparent; text-align: left; cursor: pointer; color: var(--fc-warn-text); font: inherit; font-size: 12px; }
.fc-dh-audit-head b { color: var(--ui-text-primary); font-weight: 600; }
.fc-dh-audit-cats { display: inline-flex; flex-wrap: wrap; gap: 4px; }
.fc-dh-audit-chev { margin-left: auto; transform: rotate(0deg); transition: transform 120ms ease; }
.fc-dh-audit-head[aria-expanded="true"] .fc-dh-audit-chev { transform: rotate(90deg); }
.fc-dh-audit-list { list-style: none; margin: 0; padding: 0 12px 10px; display: grid; gap: 6px; }
.fc-dh-audit-item { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; gap: 4px 10px; align-items: center; padding: 8px 10px; border-radius: 6px; background: var(--ui-chat-surface-background); border: 1px solid var(--ui-stroke-tertiary); }
.fc-dh-audit-item > .fc-chip { min-width: 58px; justify-content: center; }
.fc-dh-audit-item p { margin: 0; font-size: 12px; color: var(--ui-text-primary); overflow-wrap: anywhere; }
.fc-dh-audit-item small { display: block; color: var(--ui-text-tertiary); font-size: 11px; }
.fc-dh-bar { display: grid; gap: 8px; flex-wrap: nowrap; }
.fc-dh-row1, .fc-dh-row2 { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; min-width: 0; }
.fc-dh-search { position: relative; flex: 1 1 220px; min-width: 160px; display: flex; align-items: center; }
.fc-dh-search > svg { position: absolute; left: 8px; color: var(--ui-text-tertiary); pointer-events: none; }
.fc-dh-search .fc-input { width: 100%; padding-left: 26px; padding-right: 26px; }
.fc-dh-search button { position: absolute; right: 3px; width: 22px; height: 22px; border: 0; border-radius: 4px; background: transparent; color: var(--ui-text-tertiary); cursor: pointer; display: inline-flex; align-items: center; justify-content: center; }
.fc-dh-search button:hover { color: var(--ui-text-primary); background: var(--ui-row-hover-background); }
.fc-dh .fc-trail-sel .fc-input { min-width: 0; max-width: 220px; }
.fc-dh-meta { margin-left: auto; font-size: 11px; color: var(--ui-text-secondary); font-variant-numeric: tabular-nums; white-space: nowrap; }
/* No nested scroll box: the Decisions tab owns the page, so the ledger scrolls with it (supersedes d_889fc8b89d65). */
.fc-dh-scroll { border: 1px solid var(--ui-stroke-secondary); border-radius: 8px; background: var(--ui-bg-elevated); }
.fc-dh-scroll > .fc-dh-dayblock:first-child .fc-dh-day { border-radius: 8px 8px 0 0; }
.fc-dh-scroll > .fc-trail-state { border: 0; }
.fc-dh-day { position: sticky; top: 0; z-index: 2; display: flex; justify-content: space-between; padding: 5px 14px; font-size: 11px; font-weight: 600; letter-spacing: 0.03em; color: var(--ui-text-secondary); background: var(--ui-bg-elevated); border-bottom: 1px solid var(--ui-stroke-tertiary); }
.fc-dh-day span:last-child { font-weight: 400; color: var(--ui-text-tertiary); }
.fc-dh-list { list-style: none; margin: 0; padding: 0; }
.fc-dh-row { position: relative; border-bottom: 1px solid var(--ui-stroke-tertiary); scroll-margin: 40px; transition: background-color 160ms ease; }
.fc-dh-main { display: grid; grid-template-columns: 52px 78px minmax(0, 1fr) auto; gap: 2px 12px; align-items: start; padding: 10px 14px; cursor: pointer; }
.fc-dh-main:hover { background: var(--ui-row-hover-background); }
.fc-dh-row[data-tier="1"]::before, .fc-dh-row[data-human="true"]::before { content: ""; position: absolute; left: 0; top: 0; bottom: 0; width: 3px; background: var(--dt-destructive); }
.fc-dh-row[data-accent="warn"]::before { background: var(--fc-warn); }
.fc-dh-row[data-human="true"]::before { background: var(--ui-accent); }
.fc-dh-row[data-tier="1"] .fc-dh-title { font-weight: 600; }
.fc-dh-row[data-tier="3"] .fc-dh-title { font-weight: 400; color: var(--ui-text-secondary); }
.fc-dh-row[data-superseded="true"] .fc-dh-title { color: var(--ui-text-secondary); text-decoration: line-through; text-decoration-color: var(--ui-text-tertiary); }
.fc-dh-row[data-flash="true"] { background: color-mix(in srgb, var(--ui-accent) 13%, transparent); }
.fc-dh-row[aria-expanded="true"] > .fc-dh-main { background: var(--ui-row-active-background); }
.fc-dh-time { font-family: var(--dt-font-mono); font-size: 11.5px; color: var(--ui-text-primary); font-variant-numeric: tabular-nums; padding-top: 1px; }
.fc-dh-time small { display: block; font-family: var(--dt-font-sans); font-size: 10.5px; color: var(--ui-text-tertiary); }
.fc-dh-phase { display: inline-block; width: 78px; box-sizing: border-box; height: 20px; line-height: 18px; padding: 0 6px; border-radius: 4px; font-family: var(--dt-font-mono); font-size: 10.5px; text-align: center; color: var(--ui-text-secondary); background: var(--ui-row-hover-background); border: 1px solid var(--ui-stroke-tertiary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fc-dh-phase[data-phase="escape"], .fc-dh-phase[data-phase="watchdog"] { color: var(--ui-text-primary); border-color: var(--ui-stroke-secondary); }
.fc-dh-body { min-width: 0; }
.fc-dh-title { margin: 0; font-size: 13px; font-weight: 500; color: var(--ui-text-primary); line-height: 20px; }
.fc-dh-actor { display: inline-flex; align-items: center; gap: 3px; margin-left: 6px; font-weight: 400; font-size: 11.5px; color: var(--ui-text-tertiary); text-decoration: none; }
.fc-dh-actor[data-actor="human"] { color: var(--fc-info-text); font-weight: 600; }
.fc-dh-why { margin: 1px 0 0; font-size: 12px; color: var(--ui-text-secondary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fc-dh-row[aria-expanded="true"] .fc-dh-why { white-space: normal; }
.fc-dh-ev { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 6px; min-width: 0; }
.fc-dh-end { display: flex; align-items: center; gap: 6px; }
.fc-dh-result { font-family: var(--dt-font-mono); font-weight: 600; }
.fc-dh-chev { width: 22px; height: 22px; border: 0; padding: 0; background: transparent; border-radius: 4px; display: inline-flex; align-items: center; justify-content: center; cursor: pointer; color: var(--ui-text-tertiary); }
.fc-dh-chev:hover { background: var(--ui-row-hover-background); color: var(--ui-text-primary); }
.fc-dh-chev svg { transition: transform 120ms ease; }
.fc-dh-row[aria-expanded="true"] .fc-dh-chev svg { transform: rotate(90deg); }
.fc-dh-chain { margin: -2px 14px 10px 168px; }
.fc-dh-chain-btn { display: inline-flex; align-items: center; gap: 6px; height: 22px; padding: 0 8px; border-radius: 5px; border: 1px dashed color-mix(in srgb, var(--ui-accent) 45%, var(--ui-stroke-primary, var(--ui-stroke-secondary))); background: transparent; color: var(--fc-info-text); font: inherit; font-size: 11.5px; cursor: pointer; }
.fc-dh-chain-btn:hover { background: color-mix(in srgb, var(--ui-accent) 10%, transparent); }
.fc-dh-chain-list { list-style: none; margin: 6px 0 0; padding: 0 0 0 12px; border-left: 2px solid var(--ui-stroke-secondary); display: grid; gap: 6px; }
.fc-dh-chain-item { font-size: 12px; color: var(--ui-text-secondary); overflow-wrap: anywhere; }
.fc-dh-chain-item s { text-decoration-color: var(--ui-text-tertiary); }
.fc-dh-chain-why, .fc-dh-chain-fix { display: block; }
.fc-dh-chain-why { color: var(--ui-text-tertiary); }
.fc-dh-arrow { color: var(--fc-info-text); font-family: var(--dt-font-mono); }
.fc-dh-foldwrap { border-bottom: 1px solid var(--ui-stroke-tertiary); }
.fc-dh-fold { display: grid; grid-template-columns: 52px 78px minmax(0, 1fr) auto; gap: 0 12px; align-items: center; width: 100%; padding: 6px 14px; border: 0; background: color-mix(in srgb, var(--ui-text-tertiary) 5%, transparent); color: var(--ui-text-secondary); font: inherit; font-size: 11.5px; text-align: left; cursor: pointer; }
.fc-dh-fold:hover { color: var(--ui-text-primary); background: var(--ui-row-hover-background); }
.fc-dh-fold-ico { display: inline-flex; justify-content: flex-end; color: var(--ui-text-tertiary); }
.fc-dh-fold-chev { transition: transform 120ms ease; }
.fc-dh-fold[aria-expanded="true"] .fc-dh-fold-chev { transform: rotate(90deg); }
.fc-dh-fold .fc-dh-phase { height: 18px; line-height: 16px; font-size: 10px; }
.fc-dh-fold-l { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fc-dh-fold b { font-weight: 600; color: var(--ui-text-primary); }
.fc-dh-fold .fc-mono { font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; }
.fc-dh-fold-x { color: var(--fc-info-text); }
.fc-dh-foldrows { border-top: 1px solid var(--ui-stroke-tertiary); background: color-mix(in srgb, var(--ui-text-tertiary) 3%, transparent); box-shadow: inset 3px 0 0 var(--ui-stroke-primary, var(--ui-stroke-secondary)); }
.fc-dh-foldrows > .fc-dh-row:last-child { border-bottom: 0; }
.fc-dh-insp { margin: 0 14px 12px 168px; border: 1px solid var(--ui-stroke-secondary); border-radius: 7px; background: var(--ui-bg-elevated); overflow: hidden; cursor: auto; }
.fc-dh-insp-tabs { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; padding: 6px 8px; border-bottom: 1px solid var(--ui-stroke-tertiary); }
.fc-dh-kv { display: grid; grid-template-columns: 152px minmax(0, 1fr); margin: 0; font-size: 12px; }
.fc-dh-kv dt, .fc-dh-kv dd { margin: 0; padding: 5px 10px; border-bottom: 1px solid var(--ui-stroke-tertiary); }
.fc-dh-kv dt { color: var(--ui-text-secondary); font-family: var(--dt-font-mono); font-size: 11px; }
.fc-dh-kv dd { font-family: var(--dt-font-mono); font-size: 11.5px; overflow-wrap: anywhere; }
.fc-dh-kv dd.fc-dh-prose { font-family: var(--dt-font-sans); font-size: 12px; }
.fc-dh-json { margin: 0; padding: 10px; font-family: var(--dt-font-mono); font-size: 11.5px; white-space: pre-wrap; overflow-wrap: anywhere; max-height: 260px; overflow: auto; }
.fc-dh-skel { display: grid; grid-template-columns: 52px 78px minmax(0, 1fr); gap: 12px; padding: 14px; border-bottom: 1px solid var(--ui-stroke-tertiary); }
.fc-dh-skel span { display: block; height: 10px; border-radius: 4px; background: color-mix(in srgb, var(--ui-text-secondary) 18%, transparent); animation: fc-sb-pulse 1.6s ease-in-out infinite; }
.fc-dh-skel div { display: flex; flex-direction: column; gap: 8px; }
.fc-dh-more { display: flex; justify-content: center; padding: 10px; }

.fc-m-scrim { position: fixed; inset: 0; z-index: 50; display: flex; align-items: center; justify-content: center; padding: 16px; background: color-mix(in srgb, var(--ui-bg-chrome, var(--ui-chat-surface-background)) 72%, transparent); }
.fc-m { width: min(620px, 100%); max-height: calc(100vh - 32px); display: flex; flex-direction: column; border: 1px solid var(--ui-stroke-primary, var(--ui-stroke-secondary)); border-radius: 10px; background: var(--ui-bg-elevated); color: var(--ui-text-primary); font-size: 13px; line-height: 1.45; text-align: left; box-shadow: 0 18px 48px color-mix(in srgb, var(--ui-bg-chrome, var(--ui-chat-surface-background)) 60%, transparent); outline: none; }
.fc-m[data-size="wide"] { width: min(780px, 100%); }
.fc-m-h { display: flex; align-items: flex-start; gap: 10px; padding: 14px 16px 10px; border-bottom: 1px solid var(--ui-stroke-tertiary); }
.fc-m-ht { flex: 1; min-width: 0; }
.fc-m-h h2 { margin: 0; font-size: 15px; font-weight: 600; }
.fc-m-h p { margin: 2px 0 0; font-size: 12px; color: var(--ui-text-secondary); }
.fc-m-guard { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
.fc-m-x { width: 28px; height: 28px; flex: none; border: 0; border-radius: 6px; background: transparent; color: var(--ui-text-secondary); cursor: pointer; display: inline-flex; align-items: center; justify-content: center; }
.fc-m-x:hover:not(:disabled) { background: var(--ui-row-hover-background); color: var(--ui-text-primary); }
.fc-m-b { padding: 14px 16px; overflow: auto; display: grid; gap: 12px; }
.fc-m-f { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; padding: 10px 16px 14px; border-top: 1px solid var(--ui-stroke-tertiary); }
.fc-m-f .fc-btn { height: 28px; }
.fc-m-form { display: grid; gap: 12px; }
.fc-m-grid2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
@media (max-width: 520px) { .fc-m-grid2 { grid-template-columns: minmax(0, 1fr); } }
.fc-m-facts { display: grid; grid-template-columns: 120px minmax(0, 1fr); gap: 6px 12px; margin: 0; padding: 10px 12px; border: 1px solid var(--ui-stroke-tertiary); border-radius: 7px; background: var(--ui-chat-surface-background); font-size: 12px; }
.fc-m-facts dt { color: var(--ui-text-secondary); }
.fc-m-facts dd { margin: 0; min-width: 0; overflow-wrap: anywhere; display: flex; flex-wrap: wrap; gap: 4px; align-items: center; }
.fc-m-quote { margin: 0; padding: 8px 10px; border-left: 3px solid var(--ui-stroke-primary, var(--ui-stroke-secondary)); background: var(--ui-chat-surface-background); border-radius: 0 6px 6px 0; font-size: 12px; color: var(--ui-text-secondary); overflow-wrap: anywhere; }
.fc-m-quote b { color: var(--ui-text-primary); font-weight: 600; }
.fc-m-note { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 6px; font-size: 11.5px; color: var(--ui-text-secondary); }
.fc-m-shield { display: flex; gap: 6px; align-items: flex-start; margin: 0; font-size: 12px; color: var(--ui-text-primary); }
.fc-m-shield svg { flex: none; margin-top: 3px; color: var(--fc-info-text); }
.fc-m-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.fc-m-report { display: grid; gap: 10px; }
.fc-m-skel { display: grid; gap: 10px; }
.fc-m-skel span { display: block; height: 10px; border-radius: 4px; background: color-mix(in srgb, var(--ui-text-secondary) 18%, transparent); animation: fc-sb-pulse 1.6s ease-in-out infinite; }
.fc-md { font-size: 13px; line-height: 1.6; color: var(--ui-text-primary); overflow-wrap: anywhere; }
.fc-md h1 { font-size: 18px; margin: 0 0 8px; }
.fc-md h2 { font-size: 15px; margin: 18px 0 6px; }
.fc-md h3 { font-size: 13.5px; margin: 14px 0 4px; }
.fc-md h4 { font-size: 12.5px; margin: 12px 0 4px; color: var(--ui-text-secondary); }
.fc-md > :first-child { margin-top: 0; }
.fc-md p { margin: 0 0 10px; }
.fc-md ul, .fc-md ol { margin: 0 0 10px; padding-left: 20px; }
.fc-md code { font-family: var(--dt-font-mono); font-size: 0.92em; padding: 1px 4px; border-radius: 4px; background: var(--ui-row-hover-background); }
.fc-md pre { margin: 0 0 10px; padding: 10px; border-radius: 6px; background: var(--ui-chat-surface-background); border: 1px solid var(--ui-stroke-tertiary); overflow: auto; white-space: pre; }
.fc-md pre code { padding: 0; background: transparent; }
.fc-md blockquote { margin: 0 0 10px; padding: 4px 12px; border-left: 3px solid var(--ui-stroke-primary, var(--ui-stroke-secondary)); color: var(--ui-text-secondary); }
.fc-md blockquote p { margin: 0; }
.fc-md a { color: var(--fc-info-text); }
.fc-md hr { border: 0; border-top: 1px solid var(--ui-stroke-secondary); margin: 14px 0; }
.fc-md-table { overflow-x: auto; margin: 0 0 10px; }
.fc-md table { border-collapse: collapse; font-size: 12px; }
.fc-md th, .fc-md td { border: 1px solid var(--ui-stroke-secondary); padding: 4px 8px; text-align: left; vertical-align: top; }
.fc-md th { background: var(--ui-row-hover-background); }

.fc-repos td.fc-act { overflow: visible; }
.fc-act-btns { display: flex; flex-wrap: nowrap; align-items: center; justify-content: flex-end; gap: 4px; }
.fc-act-btns .fc-harness { flex: 0 1 auto; min-width: 22px; margin: 0; }
.fc-act-btns .fc-harness-k { display: none; }
.fc-act-btns .fc-harness-t { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.fc-act-btns .fc-btn { flex: none; }
.fc-act-btns .fc-btn { height: 24px; }
.fc-repos tr[data-audit="true"] > td { background: var(--ui-row-active-background); border-bottom-color: transparent; }
.fc-repos tr[data-audit="true"] > td:first-child { box-shadow: inset 2px 0 0 var(--ui-accent); }
.fc-repos tr.fc-au-row:hover > td { background: var(--ui-bg-elevated); }
.fc-au-row > td { padding: 0; white-space: normal; background: var(--ui-bg-elevated); box-shadow: inset 2px 0 0 var(--ui-accent); }
.fc-au { padding: 12px 14px; display: grid; gap: 10px; }
.fc-au-h { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 8px; font-size: 12px; }
.fc-au-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; }
.fc-au-grid section { border: 1px solid var(--ui-stroke-tertiary); border-radius: 6px; padding: 8px 10px; background: var(--ui-chat-surface-background); min-width: 0; }
.fc-au-grid section.fc-au-full { grid-column: 1 / -1; }
.fc-au-grid h4 { margin: 0 0 4px; font-size: 11px; font-weight: 600; color: var(--ui-text-secondary); text-transform: uppercase; letter-spacing: 0.04em; }
.fc-au-grid ul { margin: 0; padding-left: 16px; font-size: 12px; overflow-wrap: anywhere; }
.fc-au-grid li { margin: 2px 0; }
.fc-au-none { margin: 0; font-size: 12px; color: var(--ui-text-tertiary); }

.fc-sb-panel { container-type: inline-size; }
.fc-sb-reeval { flex: none; height: 20px; padding: 0 6px; font-size: 10.5px; color: var(--ui-text-primary); }
.fc-sb-reeval:disabled { cursor: default; opacity: 0.7; }
.fc-sb-reeval .fc-spin { width: 9px; height: 9px; margin-right: 0; }
/* One shared Re-evaluate rule for both strips: labelled at 280–344px panes, icon-only (aria-label kept) below 240px. */
@container (max-width: 240px) { .fc-sb-reeval-l { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; } }
.fc-sb-strip-acts > .fc-sb-reeval { margin-left: auto; }
.fc-sb-strip-msg { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; font-size: 10.5px; color: var(--ui-text-secondary); }
.fc-sb-strip-msg[data-tone="ok"] { color: var(--fc-ok-text); }
.fc-sb-strip-msg[data-tone="bad"] { color: var(--fc-bad-text); }
.fc-sb-linkbtn { border: 0; padding: 0; background: transparent; color: var(--fc-info-text) !important; cursor: pointer; font: inherit; text-decoration: underline; text-underline-offset: 2px; }
.fc-sb-report-btn { height: 16px; padding: 0 4px 0 3px; border: 1px solid color-mix(in srgb, var(--ui-success) 55%, transparent); border-radius: 4px; background: color-mix(in srgb, var(--ui-success) 9%, transparent); font: inherit; font-size: 10.5px; cursor: pointer; }
.fc-sb-report-btn:hover { background: color-mix(in srgb, var(--ui-success) 18%, transparent); border-color: var(--ui-success); }
.fc-sb-pub { height: 22px; font-size: 11px; }
.fc-sb-appr { margin: 0 8px 6px; padding: 6px 7px; display: grid; gap: 6px; border: 1px solid color-mix(in srgb, var(--fc-warn) 38%, var(--ui-stroke-tertiary)); border-radius: 6px; background: color-mix(in srgb, var(--fc-warn) 6%, transparent); font-size: 11px; }
.fc-sb-appr[data-state="approved"], .fc-sb-appr[data-state="revising"] { border-color: var(--ui-stroke-tertiary); background: transparent; }
.fc-sb-appr-top { display: flex; align-items: center; gap: 4px; }
.fc-sb-appr-a, .fc-sb-confirm-a { display: flex; flex-wrap: wrap; gap: 6px; }
.fc-sb-appr .fc-banner { padding: 6px 8px; font-size: 11px; }
.fc-sb-confirm { display: grid; gap: 6px; padding: 7px; border-radius: 6px; border: 1px solid color-mix(in srgb, var(--ui-accent) 35%, var(--ui-stroke-tertiary)); background: color-mix(in srgb, var(--ui-accent) 6%, transparent); }
.fc-sb-confirm label { display: grid; gap: 3px; font-size: 11px; color: var(--ui-text-secondary); }
.fc-sb-confirm textarea.fc-input { font-size: 11.5px; }
.fc-sb-confirm-note { display: flex; align-items: flex-start; gap: 4px; font-size: 10.5px; color: var(--ui-text-secondary); overflow-wrap: anywhere; }
.fc-sb-confirm-note svg { flex: none; margin-top: 2px; }
.fc-sb .fc-sb-btn:disabled { opacity: 0.6; cursor: default; }

@container (max-width: 760px) {
  .fc-dh-main { grid-template-columns: 44px minmax(0, 1fr) auto; }
  .fc-dh-main .fc-dh-phase { grid-column: 2; grid-row: 1; width: auto; justify-self: start; }
  .fc-dh-main .fc-dh-body { grid-column: 2; grid-row: 2; }
  .fc-dh-main .fc-dh-end { grid-column: 3; grid-row: 1 / span 2; }
  .fc-dh-fold { grid-template-columns: 44px auto minmax(0, 1fr) auto; }
  .fc-dh-fold .fc-dh-phase { width: auto; }
  .fc-dh-chain, .fc-dh-insp { margin-left: 70px; }
  .fc-dh .fc-trail-sel .fc-input { max-width: 160px; }
}
@container (max-width: 640px) {
  .fc-dh-chain, .fc-dh-insp { margin-left: 14px; }
  .fc-dh-fold { grid-template-columns: auto auto minmax(0, 1fr); }
  .fc-dh-fold-x { display: none; }
  .fc-dh-kv { grid-template-columns: minmax(0, 1fr); }
  .fc-dh-kv dt { border-bottom: 0; padding-bottom: 0; }
  .fc-dh-meta { margin-left: 0; }
  .fc-dh .fc-seg button { padding: 0 8px; }
}
@media (prefers-reduced-motion: reduce) {
  .fc-dh *, .fc-dh-row, .fc-m *, .fc-sb-appr * { transition: none !important; }
  .fc-dh-skel span, .fc-m-skel span { animation: none !important; }
}
/* Desktop UI IA (DESIGN.md d_ee55c3f65eba: .fc-tab*, .fc-gov*, .fc-route*, .fc-pillx, .fc-disc*, .fc-confirm, .fc-au-note): host tokens, transparent, currentColor and color-mix only. */
.fc-tabs { display: flex; gap: 2px; margin-bottom: -1px; }
.fc-tab { position: relative; height: 34px; padding: 0 12px; border: 0; border-bottom: 2px solid transparent; background: transparent; color: var(--ui-text-secondary); font: inherit; font-size: 12.5px; font-weight: 500; cursor: pointer; display: inline-flex; align-items: center; gap: 6px; white-space: nowrap; }
.fc-tab:hover { color: var(--ui-text-primary); }
.fc-tab[aria-selected="true"] { color: var(--ui-text-primary); font-weight: 600; border-bottom-color: var(--ui-accent); }
.fc-tab:focus-visible { outline: 2px solid var(--ui-accent); outline-offset: -2px; border-radius: 4px 4px 0 0; }
.fc-tab-n { font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 10px; line-height: 16px; padding: 0 5px; border-radius: 999px; background: color-mix(in srgb, var(--fc-warn) 18%, transparent); color: var(--fc-warn-text); }
.fc-tabpanel { min-width: 0; }
.fc-tabpanel > .fc-sec:first-child { margin-top: 4px; }
.fc-gov { display: flex; flex-direction: column; gap: 6px; margin: 0 0 14px; }
.fc-gov-row { display: flex; align-items: center; gap: 8px; min-height: 34px; box-sizing: border-box; padding: 4px 6px 4px 10px; border-radius: 7px; border: 1px solid color-mix(in srgb, var(--fc-warn) 42%, transparent); background: color-mix(in srgb, var(--fc-warn) 9%, transparent); font-size: 12px; color: var(--fc-warn-text); }
.fc-gov-row > svg { flex: none; }
.fc-gov-msg { flex: 1; min-width: 0; display: flex; flex-wrap: wrap; align-items: center; gap: 4px 6px; }
.fc-gov-msg b { flex: none; color: var(--ui-text-primary); font-weight: 600; }
.fc-gov-msg .fc-trunc { flex: 1 1 12em; min-width: 0; }
.fc-gov-chip { flex: none; font-family: var(--dt-font-mono); font-size: 10.5px; line-height: 18px; padding: 0 6px; border-radius: 999px; background: color-mix(in srgb, var(--fc-warn) 16%, transparent); color: var(--fc-warn-text); white-space: nowrap; }
.fc-gov-chip[data-tone="bad"] { background: color-mix(in srgb, var(--dt-destructive) 15%, transparent); color: var(--fc-bad-text); }
.fc-gov-row .fc-btn { flex: none; display: inline-flex; align-items: center; gap: 5px; color: var(--ui-text-primary); white-space: nowrap; }
.fc-settings .fc-gov-row { min-height: 32px; padding-right: 10px; }
.fc-tabhead { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px 12px; margin: 4px 0 12px; }
.fc-tabhead h2 { margin: 0; font-size: 13px; font-weight: 600; }
.fc-route { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; min-height: 36px; box-sizing: border-box; padding: 5px 8px 5px 12px; border: 1px solid var(--ui-stroke-secondary); border-radius: 8px; background: var(--ui-bg-elevated); font-size: 12px; margin-bottom: 12px; }
.fc-route-k { color: var(--ui-text-secondary); }
.fc-route-title { color: var(--ui-text-primary); font-weight: 500; }
.fc-route b.fc-mono { font-size: 11.5px; font-weight: 600; }
.fc-route-sep { width: 1px; height: 14px; background: var(--ui-stroke-secondary); }
.fc-route-acts { margin-left: auto; display: flex; flex-wrap: wrap; gap: 4px; }
.fc-btn--ghost { border-color: transparent; color: var(--ui-text-secondary); display: inline-flex; align-items: center; gap: 5px; }
.fc-btn--ghost:hover:not(:disabled) { color: var(--ui-text-primary); }
.fc-pillx { display: inline-flex; align-items: center; gap: 5px; height: 20px; box-sizing: border-box; padding: 0 8px; border-radius: 999px; border: 1px solid var(--ui-stroke-secondary); font-size: 11px; white-space: nowrap; font-variant-numeric: tabular-nums; color: var(--ui-text-secondary); }
.fc-pillx::before { content: ""; width: 6px; height: 6px; border-radius: 999px; background: var(--ui-text-tertiary); }
.fc-pillx[data-tone="ok"] { border-color: color-mix(in srgb, var(--ui-success) 45%, transparent); color: var(--fc-ok-text); }
.fc-pillx[data-tone="ok"]::before { background: var(--ui-success); }
.fc-pillx[data-tone="warn"] { border-color: color-mix(in srgb, var(--fc-warn) 50%, transparent); color: var(--fc-warn-text); }
.fc-pillx[data-tone="warn"]::before { background: var(--fc-warn); }
.fc-tbox { border: 1px solid var(--ui-stroke-secondary); border-radius: 8px; background: var(--ui-bg-elevated); overflow-x: auto; }
.fc-tbox .fc-table tbody tr:last-child > td { border-bottom: 0; }
.fc-ph { display: inline-block; padding: 0 6px; border-radius: 4px; font-family: var(--dt-font-mono); font-size: 10.5px; line-height: 18px; color: var(--ui-text-secondary); background: var(--ui-row-active-background); }
.fc-dh-main .fc-dh-phase, .fc-dh-fold .fc-dh-phase { text-align: center; }
button.fc-chip { background: transparent; }
button.fc-harness { margin: 0; height: 22px; padding: 0 8px 0 6px; background: transparent; font-family: var(--dt-font-mono); font-size: 10.5px; cursor: pointer; }
button.fc-harness:hover:not(:disabled), button.fc-harness[aria-expanded="true"] { border-color: var(--ui-accent); color: var(--ui-text-primary); background: var(--ui-row-hover-background); }
button.fc-harness:focus-visible { outline: 2px solid var(--ui-accent); outline-offset: 1px; }
button.fc-harness:disabled { cursor: default; opacity: 0.7; }
button.fc-harness .fc-spin { width: 9px; height: 9px; margin-right: 0; }
.fc-au-note { margin: 0; padding-top: 8px; border-top: 1px solid var(--ui-stroke-tertiary); font-size: 11px; color: var(--ui-text-tertiary); }
.fc-au-note code { font-family: var(--dt-font-mono); font-size: 11px; color: var(--ui-text-primary); }
.fc-disc { border: 1px solid var(--ui-stroke-secondary); border-radius: 8px; }
.fc-disc > summary { list-style: none; display: flex; align-items: center; gap: 6px; padding: 7px 10px; font-size: 12px; font-weight: 500; cursor: pointer; border-radius: 8px; }
.fc-disc > summary::-webkit-details-marker { display: none; }
.fc-disc > summary:hover { background: var(--ui-row-hover-background); }
.fc-disc > summary:focus-visible { outline: 2px solid var(--ui-accent); outline-offset: 1px; }
.fc-disc-chev { color: var(--ui-text-tertiary); transition: transform 120ms ease; }
.fc-disc[open] > summary .fc-disc-chev { transform: rotate(90deg); }
.fc-disc-n { margin-left: auto; font-weight: 400; font-size: 11px; color: var(--ui-text-secondary); }
.fc-disc-body { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px 12px; padding: 4px 10px 10px; }
.fc-disc-body .fc-full { grid-column: 1 / -1; }
@media (max-width: 480px) { .fc-disc-body { grid-template-columns: minmax(0, 1fr); } }
.fc-confirm { padding: 8px 10px; border-radius: 7px; background: var(--ui-row-hover-background); color: var(--ui-text-primary); }
.fc-settings { display: flex; flex-direction: column; gap: 14px; max-width: 760px; }
.fc-settings > .fc-vp { margin-bottom: 0; }
.fc-aux-note { margin: 0; font-size: 12px; color: var(--ui-text-secondary); }
.fc-aux-note strong { color: var(--ui-text-primary); font-weight: 600; }
.fc-models { border: 1px solid var(--ui-stroke-secondary); border-radius: 8px; border-collapse: separate; border-spacing: 0; background: var(--ui-bg-elevated); }
.fc-models tbody tr:last-child > td { border-bottom: 0; }
.fc-models td[data-unset="true"] { color: var(--ui-text-secondary); }
.fc-models-src { color: var(--ui-text-secondary); }
.fc-models-src[data-custom="true"] { color: var(--ui-text-primary); }
.fc-alert-body { flex: 1; min-width: 0; }
@media (prefers-reduced-motion: reduce) {
  .fc-disc-chev { transition: none !important; }
}
/* Sidebar IA v2 (DESIGN.md: .fc-sb-prs/-prchip, .fc-sb-frame*, .fc-sb-unit*, .fc-vf*, .fc-sb-hist*, .fc-sb-hrow): host tokens, transparent, currentColor and color-mix only. */
.fc-sb { --fc-sb-accent-text: color-mix(in srgb, var(--ui-accent) 70%, var(--ui-text-primary)); }
.fc-sb-i { flex: none; width: 10px; height: 10px; fill: none; stroke: currentColor; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; }
.fc-sb-i--ok { color: var(--ui-success); }
.fc-sb-i--bad { color: var(--dt-destructive); }
.fc-sb-i--sup { width: 9px; height: 9px; stroke-width: 1.5; color: var(--ui-text-tertiary); }
.fc-sb-spin { flex: none; display: inline-block; width: 9px; height: 9px; border: 1.5px solid var(--ui-accent); border-right-color: transparent; border-radius: 999px; animation: fc-sb-rot 0.8s linear infinite; }
.fc-sb-rdot { flex: none; width: 7px; height: 7px; border-radius: 999px; background: var(--ui-accent); box-shadow: 0 0 0 2px color-mix(in srgb, var(--ui-accent) 22%, transparent); animation: none; }
.fc-sb-adot { flex: none; width: 7px; height: 7px; border-radius: 999px; background: var(--fc-sb-warn); box-shadow: 0 0 0 3px color-mix(in srgb, var(--fc-sb-warn) 22%, transparent); }
.fc-sb-idot { flex: none; width: 7px; height: 7px; border-radius: 999px; background: var(--ui-accent); box-shadow: 0 0 0 3px color-mix(in srgb, var(--ui-accent) 22%, transparent); }
@keyframes fc-sb-rot { to { transform: rotate(360deg); } }
.fc-sb-sep { flex: none; color: var(--ui-text-tertiary); }
.fc-sb-ws[data-state="attention"] { background: color-mix(in srgb, var(--dt-destructive) 3%, transparent); box-shadow: inset 2px 0 0 color-mix(in srgb, var(--dt-destructive) 65%, transparent); }
.fc-sb-ws[data-human="true"] { box-shadow: inset 2px 0 0 var(--ui-accent); }
.fc-sb-ws-head { padding: 4px 8px 2px 4px; }
.fc-sb-ws-meta { text-overflow: ellipsis; }
.fc-sb-ws-head > .fc-sb-report-btn { flex: none; }
.fc-sb-ws-head > .fc-sb-ws-archive { margin-left: 0; color: var(--ui-text-tertiary); }
.fc-sb-ws-head > .fc-sb-ws-archive:hover, .fc-sb-ws-head > .fc-sb-ws-archive[aria-expanded="true"] { color: var(--ui-text-primary); }
.fc-sb-ws-archive-confirm { margin: 0 8px 6px 23px; min-width: 0; }
.fc-sb-ws-archive-confirm .fc-sb-confirm-q { margin: 0; font-size: 11.5px; overflow-wrap: anywhere; }
.fc-sb-prs { display: flex; flex-wrap: wrap; gap: 3px; padding: 0 10px 6px 23px; min-width: 0; }
.fc-sb-prchip { display: inline-flex; align-items: center; gap: 3px; height: 18px; padding: 0 5px; border-radius: 9px; border: 1px solid var(--ui-stroke-secondary); font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 10px; color: var(--ui-text-primary); text-decoration: none; white-space: nowrap; }
.fc-sb-prchip:hover { background: var(--ui-row-hover-background); border-color: var(--ui-accent); }
.fc-sb-prchip[data-state="merged"] { border-color: color-mix(in srgb, var(--ui-success) 45%, transparent); color: var(--fc-sb-success-text); }
.fc-sb-prchip[data-state="running"] { border-color: color-mix(in srgb, var(--ui-accent) 55%, transparent); background: color-mix(in srgb, var(--ui-accent) 9%, transparent); }
.fc-sb-prchip[data-state="reject"] { border-color: color-mix(in srgb, var(--dt-destructive) 50%, transparent); background: color-mix(in srgb, var(--dt-destructive) 9%, transparent); color: var(--fc-sb-danger-text); }
.fc-sb-prchip .fc-sb-spin { width: 8px; height: 8px; }
.fc-sb-prchip .fc-sb-i { width: 9px; height: 9px; }
svg.fc-sb-i[data-icon="merge"] { width: 12px; height: 12px; stroke-width: 1.3; }
.fc-sb-ws-body { display: flex; flex-direction: column; gap: 6px; padding: 0 8px 10px 10px; min-width: 0; }

/* shared framing strip */
.fc-sb-frame { min-width: 0; border-radius: 6px; background: var(--ui-row-hover-background); }
.fc-sb-frame-toggle { width: 100%; display: flex; align-items: center; gap: 6px; min-height: 26px; padding: 3px 7px; border: 0; border-radius: 6px; background: transparent; text-align: left; cursor: pointer; min-width: 0; }
.fc-sb-frame-toggle:hover { background: var(--ui-row-active-background); }
.fc-sb-frame-k { flex: none; font-size: 9.5px; font-weight: 600; letter-spacing: 0.05em; text-transform: uppercase; color: var(--ui-text-tertiary); }
.fc-sb-frame-steps { flex: 1; min-width: 0; display: flex; align-items: center; gap: 4px; white-space: nowrap; overflow: hidden; }
.fc-sb-step { display: inline-flex; align-items: center; gap: 3px; min-width: 0; font-size: 11px; font-weight: 500; }
.fc-sb-step[data-state="done"] { color: var(--ui-text-primary); }
.fc-sb-step[data-state="done"] .fc-sb-i { color: var(--ui-success); }
.fc-sb-step[data-state="skipped"], .fc-sb-step[data-state="queued"] { color: var(--ui-text-secondary); font-weight: 400; }
.fc-sb-step[data-state="skipped"] em { font-style: normal; font-size: 10px; color: var(--ui-text-tertiary); }
.fc-sb-step[data-state="awaiting"] { color: var(--fc-sb-warn-text); font-weight: 600; }
.fc-sb-step[data-state="running"] { color: var(--fc-sb-accent-text); }
.fc-sb-step[data-state="attention"] { color: var(--fc-sb-danger-text); font-weight: 600; }
.fc-sb-linkwrap { flex: 0 1 22px; min-width: 10px; display: flex; }
.fc-sb-link { width: 100%; height: 8px; display: block; }
.fc-sb-link path { fill: none; stroke: var(--ui-text-tertiary); stroke-width: 1.2; }
.fc-sb-link .h { fill: var(--ui-text-tertiary); stroke: none; }
.fc-sb-frame-acts { padding: 0 7px 7px; }
.fc-sb-frame-acts .fc-sb-appr { margin: 0; }
.fc-sb-frame-cards { display: flex; flex-direction: column; gap: 2px; padding: 0 3px 4px; }
.fc-sb-units-h { display: flex; align-items: center; gap: 6px; margin: 4px 0 -1px; font-size: 9.5px; font-weight: 600; letter-spacing: 0.05em; text-transform: uppercase; color: var(--ui-text-tertiary); white-space: nowrap; }
.fc-sb-units-h::after { content: ""; flex: 1; height: 1px; background: var(--ui-stroke-tertiary); }

/* delivery unit lane */
.fc-sb-unit { min-width: 0; border: 1px solid var(--ui-stroke-tertiary); border-radius: 8px; background: transparent; }
/* --fc-sb-unit-bg: the opaque unit surface behind the flow chart's Retry pill. */
.fc-sb-unit[data-state="attention"] { --fc-sb-unit-bg: color-mix(in srgb, var(--dt-destructive) 5%, var(--ui-bg-sidebar, transparent)); border-color: color-mix(in srgb, var(--dt-destructive) 40%, transparent); background: color-mix(in srgb, var(--dt-destructive) 5%, transparent); }
.fc-sb-unit[data-state="needs_input"] { --fc-sb-unit-bg: color-mix(in srgb, var(--fc-sb-warn) 5%, var(--ui-bg-sidebar, transparent)); border-color: color-mix(in srgb, var(--fc-sb-warn) 42%, transparent); background: color-mix(in srgb, var(--fc-sb-warn) 5%, transparent); }
.fc-sb-unit[data-state="human"] { --fc-sb-unit-bg: color-mix(in srgb, var(--ui-accent) 5%, var(--ui-bg-sidebar, transparent)); border-color: color-mix(in srgb, var(--ui-accent) 45%, transparent); background: color-mix(in srgb, var(--ui-accent) 5%, transparent); }
.fc-sb-unit[data-state="merged"], .fc-sb-unit[data-state="done"] { border-color: transparent; }
.fc-sb-unit[data-state="merged"][data-open="true"], .fc-sb-unit[data-state="done"][data-open="true"] { border-color: var(--ui-stroke-tertiary); }
.fc-sb-unit-head { width: 100%; display: flex; align-items: center; gap: 5px; min-height: 28px; padding: 4px 6px; border: 0; border-radius: 7px; background: transparent; text-align: left; cursor: pointer; min-width: 0; }
.fc-sb-unit-head:hover { background: var(--ui-row-hover-background); }
.fc-sb-unit-ico { flex: none; display: inline-flex; align-items: center; }
.fc-sb-unit-ico:empty { display: none; }
.fc-sb-unit-refwrap { flex: 0 1 auto; min-width: 0; max-width: 38%; display: flex; }
.fc-sb-unit-ref { flex: none; font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 10.5px; font-weight: 600; }
.fc-sb-branch { flex: 0 1 auto; min-width: 0; max-width: 38%; font-family: var(--dt-font-mono); font-size: 10px; line-height: 16px; padding: 0 5px; border-radius: 4px; border: 1px dashed var(--ui-stroke-primary, var(--ui-stroke-secondary)); color: var(--ui-text-primary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-sb-unit-refwrap > .fc-sb-branch { max-width: 100%; }
.fc-sb-unit-title { flex: 1 1 0; min-width: 0; font-size: 11.5px; font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-sb-unit[data-open="false"] .fc-sb-unit-title { color: var(--ui-text-secondary); font-weight: 400; }
.fc-sb-unit-body { display: flex; flex-direction: column; gap: 6px; padding: 0 6px 6px; min-width: 0; container: fc-unit / inline-size; }

/* UnitPipeline (.fc-vf): vertical Delivery Unit chart. Rows: 1 Build · 2 link · 3 Automated Checks ·
   4 fork · 5 Code Check | Behavior Check · 6 join · 7 Merge Gate / Publish / Merged. Column 1 (10px) exists
   only with a Retry rail; every stage sits in the last column. Capped at 420px on wide panes. */
.fc-vf { --vf-edge: color-mix(in srgb, var(--ui-text-secondary) 46%, var(--ui-stroke-primary, var(--ui-stroke-secondary))); display: grid; grid-template-columns: minmax(0, 1fr); min-width: 0; max-width: 420px; padding-top: 2px; font-family: var(--dt-font-sans); }
.fc-vf[data-retry] { grid-template-columns: 10px minmax(0, 1fr); column-gap: 3px; }
.fc-vf > .fc-vf-node, .fc-vf > .fc-vf-link, .fc-vf > .fc-vf-checks, .fc-vf > .fc-vf-fork, .fc-vf > .fc-vf-ai, .fc-vf > .fc-vf-join { grid-column: -2 / -1; min-width: 0; }
.fc-vf > [data-node="build"] { grid-row: 1; }
.fc-vf > .fc-vf-link { grid-row: 2; }
.fc-vf > .fc-vf-checks { grid-row: 3; }
.fc-vf > .fc-vf-fork { grid-row: 4; }
.fc-vf > .fc-vf-ai { grid-row: 5; }
.fc-vf > .fc-vf-join { grid-row: 6; }
.fc-vf > [data-node="gate"] { grid-row: 7; }
.fc-vf-node { display: flex; align-items: center; justify-content: center; gap: 5px; min-width: 0; min-height: 26px; padding: 3px 8px; box-sizing: border-box; border: 1px solid var(--ui-stroke-secondary); border-radius: 6px; color: var(--ui-text-secondary); font-size: 11.5px; line-height: 1.25; }
.fc-vf-l { display: inline-flex; align-items: center; gap: 4px; min-width: 0; font-weight: 600; color: var(--ui-text-primary); white-space: nowrap; }
.fc-vf-sub { font-size: 10px; line-height: 1.25; color: var(--ui-text-secondary); white-space: nowrap; }
.fc-vf-node .fc-sb-i { width: 12px; height: 12px; stroke-width: 1.6; }
.fc-sb-i[data-icon="ring"] path { stroke-dasharray: 2 1.7; }
.fc-vf-node[data-state="done"] { color: var(--ui-success); background: color-mix(in srgb, var(--ui-success) 10%, transparent); border-color: color-mix(in srgb, var(--ui-success) 40%, transparent); }
.fc-vf-node[data-state="running"] { color: var(--ui-accent); background: color-mix(in srgb, var(--ui-accent) 13%, transparent); border-color: color-mix(in srgb, var(--ui-accent) 55%, transparent); }
.fc-vf-node[data-state="running"] .fc-vf-sub { color: var(--fc-sb-accent-text); }
.fc-vf-node[data-state="attention"] { color: var(--dt-destructive); background: color-mix(in srgb, var(--dt-destructive) 12%, transparent); border-color: var(--dt-destructive); }
.fc-vf-node[data-state="attention"] .fc-vf-sub { color: var(--fc-sb-danger-text); font-weight: 600; }
.fc-vf-node[data-state="needs_input"] { color: var(--fc-sb-warn); background: color-mix(in srgb, var(--fc-sb-warn) 12%, transparent); border-color: var(--fc-sb-warn); }
.fc-vf-node[data-state="needs_input"] .fc-vf-sub { color: var(--fc-sb-warn-text); font-weight: 600; }
.fc-vf-node[data-state="queued"] .fc-vf-l, .fc-vf-node[data-state="pending"] .fc-vf-l { color: var(--ui-text-secondary); font-weight: 500; }
.fc-vf-node[data-state="pending"] { border-style: dashed; border-color: color-mix(in srgb, var(--ui-text-secondary) 45%, var(--ui-stroke-secondary)); }
.fc-vf-node[data-state="held"] { border-style: dashed; border-color: color-mix(in srgb, var(--ui-text-tertiary) 60%, transparent); background: transparent; }
.fc-vf-node[data-state="held"] .fc-vf-l { color: var(--ui-text-secondary); font-weight: 500; }
.fc-vf-node[data-state="fast"] { color: var(--ui-success); background: color-mix(in srgb, var(--ui-success) 8%, transparent); border-color: color-mix(in srgb, var(--ui-success) 40%, transparent); }
.fc-vf-node[data-state="fast"] .fc-vf-sub { color: var(--fc-sb-success-text); font-weight: 600; }
.fc-vf-node[data-state="ready"] { color: var(--ui-accent); background: color-mix(in srgb, var(--ui-accent) 16%, transparent); border-color: var(--ui-accent); }
.fc-vf-node[data-state="ready"] .fc-vf-sub { color: var(--fc-sb-accent-text); font-weight: 600; }
.fc-vf-node[data-state="merged"] { color: var(--ui-success); background: color-mix(in srgb, var(--ui-success) 16%, transparent); border-color: color-mix(in srgb, var(--ui-success) 55%, transparent); }
.fc-vf-node[data-node="gate"] .fc-vf-sub::before { content: "· "; }
.fc-vf-ai { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; }
.fc-vf-ai > .fc-vf-node { flex-direction: column; gap: 1px; min-height: 36px; padding: 3px 4px; text-align: center; }
.fc-vf-ai .fc-sb-i { width: 10px; height: 10px; }
.fc-vf-link, .fc-vf-fork, .fc-vf-join { position: relative; }
.fc-vf-link { height: 12px; }
.fc-vf[data-retry] > .fc-vf-link { height: 24px; }
.fc-vf-link::before, .fc-vf-fork::before, .fc-vf-join::after { content: ""; position: absolute; left: calc(50% - .625px); width: 1.25px; background: var(--vf-edge); }
.fc-vf-link::before { top: 0; bottom: 4px; }
.fc-vf-head { position: absolute; bottom: 0; width: 0; height: 0; border-left: 3px solid transparent; border-right: 3px solid transparent; border-top: 4px solid var(--vf-edge); transform: translateX(-50%); }
.fc-vf-link > .fc-vf-head, .fc-vf-join > .fc-vf-head { left: 50%; }
.fc-vf-fork { height: 16px; }
.fc-vf-fork::before { top: 0; height: 6px; }
.fc-vf-bar { position: absolute; left: calc(25% - 1.5px); right: calc(25% - 1.5px); border: 1.25px solid var(--vf-edge); }
.fc-vf-fork > .fc-vf-bar { top: 6px; bottom: 4px; border-bottom: 0; border-radius: 5px 5px 0 0; }
.fc-vf-fork > .fc-vf-head:nth-of-type(2) { left: calc(25% - 1.5px); }
.fc-vf-fork > .fc-vf-head:nth-of-type(3) { left: calc(75% + 1.5px); }
.fc-vf-join { height: 16px; }
.fc-vf-join > .fc-vf-bar { top: 0; height: 6px; border-top: 0; border-radius: 0 0 5px 5px; }
.fc-vf-join::after { top: 6px; bottom: 4px; }
.fc-vf[data-held="fail"] > .fc-vf-fork { --vf-edge: color-mix(in srgb, var(--dt-destructive) 65%, transparent); }
.fc-vf[data-held="pending"] > .fc-vf-fork { --vf-edge: color-mix(in srgb, var(--fc-sb-warn) 70%, transparent); }
.fc-vf[data-held] > .fc-vf-fork .fc-vf-head, .fc-vf[data-held] > .fc-vf-join .fc-vf-head { display: none; }
.fc-vf[data-held] > .fc-vf-fork > .fc-vf-bar, .fc-vf[data-held] > .fc-vf-join > .fc-vf-bar { border-style: dashed; }
.fc-vf[data-held] > .fc-vf-fork::before, .fc-vf[data-held] > .fc-vf-join::after { width: 0; border-left: 1.25px dashed var(--vf-edge); background: none; }
.fc-vf[data-held] > .fc-vf-join { --vf-edge: color-mix(in srgb, var(--ui-text-tertiary) 55%, transparent); }
.fc-vf-checks { --ck-c: var(--ui-success); display: grid; gap: 4px; padding: 5px 8px 6px; border: 1px solid color-mix(in srgb, var(--ui-success) 35%, var(--ui-stroke-tertiary)); border-radius: 7px; }
.fc-vf-checks[data-status="fail"] { --ck-c: var(--dt-destructive); border-color: color-mix(in srgb, var(--dt-destructive) 50%, transparent); background: color-mix(in srgb, var(--dt-destructive) 6%, transparent); }
.fc-vf-checks[data-status="pending"] { --ck-c: var(--fc-sb-warn); border-color: color-mix(in srgb, var(--fc-sb-warn) 52%, transparent); background: color-mix(in srgb, var(--fc-sb-warn) 6%, transparent); }
.fc-vf-checks[data-status="skipped"] { --ck-c: var(--ui-text-secondary); border-style: dashed; border-color: color-mix(in srgb, var(--ui-text-secondary) 42%, var(--ui-stroke-secondary)); }
.fc-vf-ck-head { display: flex; align-items: center; gap: 5px; min-width: 0; min-height: 20px; }
.fc-vf-ck-ico { flex: none; width: 13px; height: 13px; color: var(--ck-c); fill: none; stroke: currentColor; stroke-width: 1.5; stroke-linecap: round; stroke-linejoin: round; }
.fc-vf-ck-k { min-width: 0; font-size: 11.5px; font-weight: 600; line-height: 1.35; white-space: nowrap; }
.fc-vf-ck-word { flex: none; margin-left: auto; display: inline-flex; align-items: center; gap: 3px; font-size: 10.5px; font-weight: 600; white-space: nowrap; color: var(--ui-text-secondary); }
.fc-vf-checks[data-status="pass"] .fc-vf-ck-word { color: var(--fc-sb-success-text); }
.fc-vf-checks[data-status="fail"] .fc-vf-ck-word { color: var(--fc-sb-danger-text); }
.fc-vf-checks[data-status="pending"] .fc-vf-ck-word { color: var(--fc-sb-warn-text); }
.fc-vf-ck-word .fc-sb-i { width: 10px; height: 10px; }
.fc-vf-ck-list { list-style: none; margin: 0; padding: 4px 0 0; display: grid; gap: 1px; border-top: 1px solid var(--ui-stroke-tertiary); }
.fc-vf-ck { display: flex; align-items: center; gap: 6px; min-width: 0; height: 19px; font-size: 11px; box-sizing: border-box; }
.fc-vf-ck > .fc-sb-i { width: 11px; height: 11px; }
.fc-vf-ck > .t { flex: 1 1 auto; min-width: 0; white-space: nowrap; color: var(--ui-text-primary); }
.fc-vf-ck > .v { flex: none; font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 10.5px; color: var(--ui-text-secondary); white-space: nowrap; }
.fc-vf-ck[data-state="pass"] > .fc-sb-i, .fc-vf-ck[data-state="fast"] > .fc-sb-i { color: var(--ui-success); }
.fc-vf-ck[data-state="fail"] > .fc-sb-i { color: var(--dt-destructive); }
.fc-vf-ck[data-state="fail"] > .t, .fc-vf-ck[data-state="fail"] > .v { color: var(--fc-sb-danger-text); font-weight: 600; }
.fc-vf-ck[data-state="pending"] > .fc-sb-i, .fc-vf-ck[data-state="pending"] > .t, .fc-vf-ck[data-state="pending"] > .v { color: var(--fc-sb-warn-text); font-weight: 600; }
.fc-vf-ck[data-state="skipped"] > .fc-sb-i, .fc-vf-ck[data-state="skipped"] > .t { color: var(--ui-text-secondary); }
.fc-vf-why { margin: 0; padding-top: 4px; border-top: 1px solid var(--ui-stroke-tertiary); font-size: 10.5px; line-height: 1.4; color: var(--ui-text-secondary); overflow-wrap: anywhere; }
.fc-vf-why b { font-weight: 600; color: var(--ui-text-primary); }
.fc-vf-checks[data-status="fail"] .fc-vf-why b { color: var(--fc-sb-danger-text); }
.fc-vf-checks[data-status="pending"] .fc-vf-why b { color: var(--fc-sb-warn-text); }
.fc-vf-rail { grid-column: 1; position: relative; pointer-events: none; }
.fc-vf-rail[data-from="checks"] { grid-row: 1 / 3; }
.fc-vf-rail[data-from="verify"] { grid-row: 1 / 5; }
.fc-vf-rail > svg { position: absolute; top: 13px; left: 1px; width: calc(100% - 1px); overflow: visible; }
.fc-vf-rail[data-from="checks"] > svg { height: calc(100% - 13px + 15px); }
.fc-vf-rail[data-from="verify"] > svg { height: calc(100% - 13px + 18px); }
.fc-vf-rail path { fill: none; stroke-width: 1.3; vector-effect: non-scaling-stroke; }
.fc-vf-rail > .fc-vf-rhead { position: absolute; top: 9.5px; right: -3px; width: 0; height: 0; border-top: 3.5px solid transparent; border-bottom: 3.5px solid transparent; border-left: 5px solid var(--rail-c); }
.fc-vf-pill { grid-column: 1 / -1; grid-row: 2; justify-self: start; align-self: center; position: relative; z-index: 1; display: inline-flex; align-items: center; gap: 3px; height: 16px; padding: 0 6px 0 4px; box-sizing: border-box; border: 1px solid; border-radius: 999px; font-size: 9.5px; font-weight: 600; white-space: nowrap; }
.fc-vf-pill .fc-sb-i { width: 9px; height: 9px; stroke-width: 1.5; }
.fc-vf[data-retry="active"] { --rail-c: var(--fc-sb-warn); }
.fc-vf[data-retry="active"] .fc-vf-rail path { stroke: var(--rail-c); stroke-dasharray: 4 4; animation: fc-vf-up 1.2s linear infinite; }
.fc-vf[data-retry="active"] .fc-vf-pill { color: var(--fc-sb-warn-text); border-color: color-mix(in srgb, var(--fc-sb-warn) 60%, transparent); background: color-mix(in srgb, var(--fc-sb-warn) 16%, var(--fc-sb-unit-bg, var(--ui-bg-sidebar, transparent))); }
.fc-vf[data-retry="muted"] { --rail-c: var(--ui-stroke-primary, var(--ui-stroke-secondary)); }
.fc-vf[data-retry="muted"] .fc-vf-rail path { stroke: var(--rail-c); }
.fc-vf[data-retry="muted"] .fc-vf-pill { color: var(--ui-text-secondary); border-color: var(--ui-stroke-secondary); background: var(--fc-sb-unit-bg, var(--ui-bg-sidebar, transparent)); }
@keyframes fc-vf-up { to { stroke-dashoffset: 16; } }
.fc-vf-spin { flex: none; display: inline-block; width: 10px; height: 10px; box-sizing: border-box; border: 1.5px solid currentColor; border-right-color: transparent; border-radius: 50%; animation: fc-sb-rot 0.9s linear infinite; }
@container fc-unit (min-width: 400px) {
  .fc-vf-ck-list { display: flex; gap: 6px; padding-top: 5px; }
  .fc-vf-ck > .t { flex: none; }
  .fc-vf-ck > .v { margin-left: auto; padding-left: 4px; }
  .fc-vf-ck { flex: 1 1 auto; height: 22px; padding: 0 7px; gap: 5px; border: 1px solid var(--ui-stroke-secondary); border-radius: 5px; }
  .fc-vf-ck[data-state="pass"], .fc-vf-ck[data-state="fast"] { border-color: color-mix(in srgb, var(--ui-success) 40%, transparent); }
  .fc-vf-ck[data-state="fail"] { border-color: var(--dt-destructive); background: color-mix(in srgb, var(--dt-destructive) 12%, transparent); }
  .fc-vf-ck[data-state="pending"] { border-style: dashed; border-color: var(--fc-sb-warn); background: color-mix(in srgb, var(--fc-sb-warn) 10%, transparent); }
  .fc-vf-ck[data-state="skipped"] { border-style: dashed; border-color: color-mix(in srgb, var(--ui-text-secondary) 48%, var(--ui-stroke-secondary)); }
}
.fc-sb-unit[data-state="merged"] .fc-vf, .fc-sb-unit[data-state="done"] .fc-vf { opacity: 0.82; }

/* spotlight cards, publish CTA, fix-round pill */
.fc-sb-spot { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.fc-sb-dot[data-status="running"] { background: transparent; box-shadow: none; border: 1.5px solid var(--ui-accent); border-right-color: transparent; animation: fc-sb-rot 0.8s linear infinite; }
.fc-sb-dot[data-status="running"][data-calm="true"], .fc-sb-unit[data-open="true"] .fc-sb-spot .fc-sb-dot[data-status="running"] { animation: none; border: 0; background: var(--ui-accent); box-shadow: 0 0 0 2px color-mix(in srgb, var(--ui-accent) 22%, transparent); }
.fc-sb-dot[data-status="superseded"] { background: transparent; box-shadow: inset 0 0 0 1.3px var(--ui-text-tertiary); }
.fc-sb-tag[data-tone="run"] { background: color-mix(in srgb, var(--ui-accent) 14%, transparent); color: var(--fc-sb-accent-text); }
.fc-sb .fc-sb-pub { border-color: var(--ui-accent); background: var(--ui-accent); color: var(--ui-bg-elevated, var(--ui-bg-sidebar)); font-weight: 600; }
.fc-sb .fc-sb-pub:hover { background: color-mix(in srgb, var(--ui-accent) 86%, var(--ui-text-primary)); }
.fc-sb-pub-note { flex: 0 1 auto; min-width: 0; margin-left: auto; font-family: var(--dt-font-mono); font-size: 10px; color: color-mix(in srgb, var(--ui-text-secondary) 72%, var(--ui-text-primary)); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

/* round history */
.fc-sb-hist { min-width: 0; }
.fc-sb-hist-toggle { width: 100%; display: flex; align-items: center; gap: 6px; height: 24px; padding: 0 6px; border: 0; border-radius: 5px; background: transparent; color: var(--ui-text-secondary) !important; font-size: 11px; cursor: pointer; text-align: left; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-sb-hist-toggle:hover { background: var(--ui-row-hover-background); color: var(--ui-text-primary) !important; }
.fc-sb-hist-list { display: flex; flex-direction: column; gap: 4px; padding: 2px 0 2px 8px; margin-left: 9px; border-left: 1px solid var(--ui-stroke-tertiary); min-width: 0; }
.fc-sb-rgroup { min-width: 0; }
.fc-sb-rgroup h4 { margin: 0 0 1px; font-size: 9.5px; font-weight: 600; letter-spacing: 0.05em; text-transform: uppercase; color: var(--ui-text-tertiary); }
.fc-sb-rgroup ol { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 1px; min-width: 0; }
.fc-sb-hrow { min-width: 0; }
.fc-sb-hrow-btn { width: 100%; display: flex; align-items: center; gap: 5px; min-width: 0; height: 20px; padding: 0 4px; border: 0; border-radius: 4px; background: transparent; font-size: 11px; text-align: left; cursor: pointer; }
.fc-sb-hrow-btn:hover { background: var(--ui-row-hover-background); }
.fc-sb-hrow .fc-sb-k { flex: none; min-width: 48px; font-family: var(--dt-font-mono); font-size: 9.5px; color: var(--ui-text-secondary); }
.fc-sb-hrow .t { flex: 1; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; color: var(--ui-text-secondary); }
.fc-sb-hrow[data-superseded="true"] .t { text-decoration: line-through; text-decoration-color: color-mix(in srgb, var(--ui-text-tertiary) 70%, transparent); color: var(--ui-text-tertiary); }
.fc-sb-hrow[data-superseded="true"] .fc-sb-tag { opacity: 0.7; }
.fc-sb-hrow .fc-sb-dur { font-size: 10px; }
.fc-sb-hcard { min-width: 0; }

/* reduced motion: static fallbacks for every sidebar animation */
@media (prefers-reduced-motion: reduce) {
  .fc-sb .fc-sb-spin { animation: none; border-right-color: var(--ui-accent); border-style: dotted; }
  .fc-sb .fc-vf-spin { animation: none; border-right-color: currentColor; border-style: dotted; }
  .fc-sb .fc-vf[data-retry="active"] .fc-vf-rail path { animation: none; }
  .fc-sb .fc-sb-dot[data-status="running"] { animation: none; border-right-color: var(--ui-accent); border-style: dotted; }
  .fc-sb .fc-sb-chev { transition: none; }
}
/* Shared primary CTA (DESIGN.md): solid accent fill + on-accent text when enabled; muted neutral (no accent tint) when disabled. Last in the sheet so it outranks descendant .fc-btn colour resets. */
.fc-btn.fc-btn--primary { background: var(--ui-accent); border-color: var(--ui-accent); color: var(--ui-on-accent, var(--ui-bg-chrome)); font-weight: 600; }
.fc-btn.fc-btn--primary:hover:not(:disabled) { background: color-mix(in srgb, var(--ui-accent) 88%, var(--ui-base, var(--ui-text-primary))); border-color: color-mix(in srgb, var(--ui-accent) 88%, var(--ui-base, var(--ui-text-primary))); }
.fc-btn.fc-btn--primary:active:not(:disabled) { background: color-mix(in srgb, var(--ui-accent) 78%, var(--ui-bg-chrome)); }
.fc-btn.fc-btn--primary:disabled { opacity: 1; cursor: default; background: color-mix(in srgb, var(--ui-text-primary) 7%, transparent); border-color: color-mix(in srgb, var(--ui-text-primary) 16%, transparent); color: var(--ui-text-tertiary); }
`
