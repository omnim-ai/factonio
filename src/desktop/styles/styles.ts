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
.fc-repos-wrap { position: relative; max-width: 100%; border: 1px solid var(--ui-stroke-secondary); border-radius: 8px; background: var(--ui-bg-elevated); overflow: hidden; }
.fc-repos-scroll { overflow-x: auto; max-width: 100%; }
.fc-repos-wrap::after { content: ""; position: absolute; top: 0; right: 0; bottom: 0; width: 40px; pointer-events: none; border-radius: 0 8px 8px 0; background: linear-gradient(90deg, transparent, color-mix(in srgb, var(--ui-bg-elevated) 94%, transparent)); box-shadow: inset -1px 0 0 var(--ui-stroke-secondary); opacity: 0; transition: opacity 0.15s; }
.fc-repos-wrap[data-more="true"]::after { opacity: 1; }
.fc-repos { table-layout: fixed; min-width: 990px; }
.fc-repos tbody tr:last-child > td { border-bottom: 0; }
.fc-repos th { white-space: normal; line-height: 1.25; vertical-align: bottom; }
.fc-repos td { vertical-align: middle; }
.fc-repos tbody tr:hover > td { background: var(--ui-row-hover-background); }
.fc-col-repo { width: 15%; } .fc-col-branch { width: 110px; } .fc-col-gates { width: 13%; } .fc-col-design { width: 140px; } .fc-col-rigor { width: 96px; } .fc-col-rebuild { width: 144px; }
.fc-cell { display: flex; flex-wrap: wrap; align-items: center; gap: 3px 6px; min-width: 0; }
.fc-cell-sep { font-family: var(--dt-font-mono, ui-monospace, monospace); font-size: 11px; color: var(--ui-text-tertiary); }
.fc-gate { display: grid; grid-template-columns: max-content minmax(0, max-content); justify-content: start; align-items: center; gap: 2px 10px; min-width: 0; }
.fc-gate-k { font-size: 11px; color: var(--ui-text-secondary); }
.fc-gate-v { display: flex; align-items: center; min-width: 0; min-height: 18px; }
.fc-gate .fc-tag { height: 18px; }
.fc-inh { display: inline-flex; align-items: center; max-width: 100%; font-family: var(--dt-font-mono, ui-monospace, monospace); font-size: 11.5px; color: var(--ui-text-secondary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-pol:not([data-pol])::before { display: none; }
.fc-pol { display: inline-flex; align-items: center; gap: 5px; max-width: 100%; font-family: var(--dt-font-mono); font-size: 11.5px; color: var(--ui-text-secondary); white-space: nowrap; }
.fc-pol::before { content: ""; flex: none; width: 6px; height: 6px; box-sizing: border-box; border-radius: 999px; border: 1.25px solid color-mix(in srgb, var(--ui-text-secondary) 58%, transparent); }
.fc-pol[data-pol="ask"] { color: var(--ui-text-primary); font-weight: 600; }
.fc-pol[data-pol="ask"]::before { border-color: var(--ui-accent); background: var(--ui-accent); }
.fc-pol[data-field="gate_verify_on_ci"][data-src="set"] { color: var(--ui-text-primary); font-weight: 600; }
.fc-pol[data-field="gate_verify_on_ci"][data-src="set"]::before { border-color: var(--ui-accent); background: var(--ui-accent); }
.fc-pol[data-field="gate_verify_on_ci"][data-src="set"][data-pol="never"]::before { background: transparent; border-color: var(--ui-accent); }
.fc-pol[data-field="gate_verify_on_ci"][data-src="inherit"]::before { border-style: dashed; border-color: color-mix(in srgb, var(--ui-text-secondary) 75%, transparent); }
.fc-pol[data-field="gate_verify_on_ci"][data-src="inherit"][data-pol="never"]::before { background: transparent; border-color: color-mix(in srgb, var(--ui-text-secondary) 65%, transparent); }
.fc-num, .fc-act { text-align: right !important; }
.fc-repos .fc-act { text-align: left !important; }
.fc-trunc { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fc-repo-name { font-family: var(--dt-font-mono, ui-monospace, monospace); font-size: 11.5px; color: var(--ui-text-primary); }
.fc-repo-path { font-family: var(--dt-font-mono, ui-monospace, monospace); font-size: 10.5px; color: var(--ui-text-secondary); margin-top: 1px; }
.fc-repo-forge { font-size: 10.5px; color: var(--ui-text-secondary); margin-top: 1px; }
.fc-repo-panel-h .fc-repo-forge { margin: 0 0 0 6px; }
.fc-tag { display: inline-flex; align-items: center; gap: 4px; max-width: 100%; height: 20px; box-sizing: border-box; padding: 0 7px; border-radius: 999px; border: 1px solid transparent; font-family: var(--dt-font-mono, ui-monospace, monospace); font-size: 11px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; vertical-align: middle; }
.fc-tag[data-field="generated_rebuild_command"] { display: inline-block; line-height: 18px; }
.fc-tag--set { border-color: color-mix(in srgb, var(--ui-accent) 55%, transparent); background: color-mix(in srgb, var(--ui-accent) 15%, transparent); color: var(--ui-text-primary); font-weight: 600; }
.fc-repos tr[data-editing="true"] > td { background: var(--ui-row-active-background); border-bottom-color: transparent; }
.fc-repos tr[data-editing="true"] > td:first-child { box-shadow: inset 2px 0 0 var(--ui-accent); }
.fc-ed { display: flex; flex-direction: column; gap: 12px; margin: 0; padding: 12px 14px 14px 16px; border: 0; min-width: 0; box-sizing: border-box; }
.fc-ed-grid { display: flex; flex-direction: column; gap: 12px; border: 0; margin: 0; padding: 0; min-width: 0; }
.fc-ed-row { display: grid; gap: 12px 16px; min-width: 0; }
.fc-ed-row--4, .fc-ed-row--3 { grid-template-columns: minmax(0, 1.5fr) minmax(0, 1fr) minmax(0, 1fr) minmax(0, 0.75fr); }
.fc-ed-row--5 { grid-template-columns: minmax(0, 1.4fr) minmax(0, 0.9fr) minmax(0, 1.15fr) minmax(0, 0.9fr) minmax(0, 0.75fr); }
.fc-ed-row--1 { grid-template-columns: minmax(0, 1fr); }
@container (max-width: 640px) { .fc-ed-row--4, .fc-ed-row--3 { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@container (max-width: 640px) { .fc-ed-row--3 > .fc-field[data-field="default_rigor"] { grid-column: 1 / -1; } }
@container (max-width: 640px) { .fc-ed-row--5 { grid-template-columns: repeat(2, minmax(0, 1fr)); } .fc-ed-row--5 > .fc-field[data-field="default_branch"] { grid-column: 1 / -1; } }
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
  --fc-sb-run: var(--ui-info, var(--ui-accent));
  --fc-sb-run-text: color-mix(in srgb, var(--fc-sb-run) 70%, var(--ui-text-primary));
  --fc-sb-seg-track: color-mix(in srgb, var(--ui-text-primary) 16%, transparent);
  --fc-sb-settled: color-mix(in srgb, var(--fc-sb-warn) 44%, var(--ui-text-secondary));
  --fc-sb-settled-text: color-mix(in srgb, var(--fc-sb-warn) 38%, var(--ui-text-primary));
  --fc-mtx-dim: 0.24;
  container: fc-sb / inline-size;
  position: relative; height: 100%; min-width: 0; display: flex; flex-direction: column;
  color: var(--ui-text-primary); font-size: 12px; line-height: 1.4;
}
.fc-sb *, .fc-sb *::before, .fc-sb *::after { box-sizing: border-box; }
:where(.fc-sb button) { font: inherit; color: inherit; margin: 0; }
.fc-sb :focus-visible { outline: 2px solid var(--ui-accent); outline-offset: 1px; }
.fc-sb-ico { flex: none; display: block; }
.fc-sb-mono { font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; }

/* header: one compact bar with All / Active pills and Dashboard ↗ */
.fc-sb-head { flex: none; display: flex; align-items: center; justify-content: space-between; gap: 6px; min-width: 0; padding: 7px 10px; border-bottom: 1px solid var(--ui-stroke-tertiary); }
.fc-sb-btn { display: inline-flex; align-items: center; gap: 5px; height: 24px; padding: 0 8px; border: 1px solid var(--ui-stroke-secondary); border-radius: 6px; background: transparent; font-size: 11.5px; cursor: pointer; white-space: nowrap; }
.fc-sb-btn:hover { background: var(--ui-row-hover-background); }
.fc-sb-btn--warn { border-color: color-mix(in srgb, var(--fc-sb-warn) 55%, transparent); background: color-mix(in srgb, var(--fc-sb-warn) 12%, transparent); color: var(--fc-sb-warn-text); font-weight: 600; }
.fc-sb-btn--warn:hover { background: color-mix(in srgb, var(--fc-sb-warn) 20%, transparent); }
.fc-sb-filters { display: inline-flex; gap: 2px; min-width: 0; }
.fc-sb-pill { display: inline-flex; align-items: center; gap: 5px; height: 24px; padding: 0 8px; border: 0; border-radius: 6px; background: transparent; color: var(--ui-text-secondary) !important; font-size: 11.5px; cursor: pointer; white-space: nowrap; }
.fc-sb-pill:hover { background: var(--ui-row-hover-background); color: var(--ui-text-primary) !important; }
.fc-sb-pill[aria-pressed="true"] { background: var(--ui-row-active-background); color: var(--ui-text-primary) !important; font-weight: 600; }
.fc-sb-pill-n { font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 10.5px; font-weight: 400; color: var(--ui-text-tertiary); }
.fc-sb-hot { flex: none; width: 6px; height: 6px; border-radius: 999px; background: var(--fc-sb-warn, var(--fc-warn)); }
.fc-sb-dash { flex: none; height: 24px; padding: 0 7px; font-size: 11px; color: var(--ui-text-secondary) !important; }
.fc-sb-dash:hover { color: var(--ui-text-primary) !important; }
@container fc-sb (max-width: 270px) { .fc-sb-dash-l { display: none; } }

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
/* Flat workstreams: hairline dividers, no tints (attention lives on badges, dots and Git icons). */
.fc-sb-ws { position: relative; min-width: 0; border-bottom: 1px solid var(--ui-stroke-tertiary); }
.fc-sb-badge { flex: none; display: inline-flex; align-items: center; gap: 4px; font-size: 10px; line-height: 16px; padding: 0 5px; border-radius: 4px; background: var(--ui-row-active-background); color: var(--ui-text-secondary); white-space: nowrap; }
.fc-sb-badge[data-tone="ok"] { background: color-mix(in srgb, var(--ui-success) 16%, transparent); color: var(--fc-sb-success-text); }
.fc-sb-badge[data-tone="warn"] { background: color-mix(in srgb, var(--fc-sb-warn) 16%, transparent); color: var(--fc-sb-warn-text); }
.fc-sb-badge[data-tone="bad"] { background: color-mix(in srgb, var(--dt-destructive) 15%, transparent); color: var(--fc-sb-danger-text); }
.fc-sb-badge[data-tone="info"] { background: color-mix(in srgb, var(--fc-sb-run) 14%, transparent); color: color-mix(in srgb, var(--fc-sb-run) 70%, var(--ui-text-primary)); }
.fc-sb-badge[data-tone="run"] { background: color-mix(in srgb, var(--fc-sb-run) 14%, transparent); color: var(--fc-sb-run-text); }
.fc-sb-badge[data-tone="wait"] { background: color-mix(in srgb, var(--ui-text-tertiary) 13%, transparent); color: var(--ui-text-secondary); }
.fc-sb-badge[data-tone="muted"] { background: color-mix(in srgb, var(--fc-sb-warn) 9%, var(--ui-row-active-background)); color: var(--fc-sb-settled-text); box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--fc-sb-warn) 26%, var(--ui-stroke-secondary)); }
.fc-sb-ws-head { display: flex; align-items: flex-start; gap: 4px; min-width: 0; padding: 4px 8px 2px 4px; }
.fc-sb-ws[data-open="false"] > .fc-sb-ws-head { padding-bottom: 5px; }
.fc-sb-ws-toggle { flex: 1; min-width: 0; display: flex; flex-direction: column; align-items: stretch; gap: 5px; min-height: 26px; padding: 3px 4px; border: 0; border-radius: 6px; background: transparent; text-align: left; cursor: pointer; }
.fc-sb-ws-toggle:hover { background: var(--ui-row-hover-background); }
.fc-sb-chev { flex: none; color: var(--ui-text-tertiary); transition: transform 120ms ease; }
[aria-expanded="true"] > .fc-sb-chev, [aria-expanded="true"] .fc-sb-chev { transform: rotate(90deg); }
.fc-sb-ws-r1 { display: flex; align-items: center; gap: 6px; min-width: 0; min-height: 20px; }
.fc-sb-ws-label { flex: 1 1 auto; min-width: 0; font-size: 12.5px; font-weight: 600; letter-spacing: -0.01em; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-sb-ws-r1 > .fc-sb-mode, .fc-sb-ws-r1 > .fc-sb-badge { flex: none; }
/* Collapsed Row 2: indented to the title's left axis; progress (or framing copy), breakdown and quiet mode. */
.fc-sb-ws-r2 { display: flex; align-items: center; gap: 8px; min-width: 0; padding-left: 17px; }
.fc-sb-ws-prog { flex: none; display: inline-flex; align-items: center; gap: 6px; min-width: 0; }
.fc-sb-ws-segs { flex: none; display: inline-flex; align-items: center; gap: 2px; }
.fc-sb-ws-seg { flex: none; width: 12px; height: 4px; border-radius: 2px; background: var(--fc-sb-seg-track); }
.fc-sb-ws-seg[data-tone="ok"], .fc-sb-ws-seg[data-tone="bad"], .fc-sb-ws-seg[data-tone="warn"], .fc-sb-ws-seg[data-tone="run"] { background: var(--fc-tone); }
.fc-sb-ws-seg[data-tone="muted"] { background: var(--fc-sb-settled); }
.fc-sb-ws-seg[data-tone="wait"] { background: color-mix(in srgb, var(--ui-text-tertiary) 45%, transparent); }
.fc-sb-ws-bar-cont { flex: none; display: flex; width: 48px; height: 4px; overflow: hidden; border-radius: 2px; background: var(--fc-sb-seg-track); }
.fc-sb-ws-bar-fill { height: 100%; background: var(--ui-success); }
.fc-sb-ws-frac { font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 10.5px; color: var(--ui-text-secondary); white-space: nowrap; }
.fc-sb-ws-frac > b { font-weight: 600; color: var(--ui-text-primary); }
.fc-sb-ws-frac[data-all-done="true"] > b { color: var(--fc-sb-success-text); }
.fc-sb-ws-phase-note { flex: 1 1 auto; min-width: 0; font-size: 11px; font-weight: 400; color: var(--ui-text-secondary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-sb-ws-r2-right { flex: 0 1 auto; min-width: 0; overflow: hidden; margin-left: auto; display: inline-flex; align-items: center; gap: 11px; }
.fc-sb-ws-breakdown { flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; font-size: 10.5px; font-weight: 400; color: var(--ui-text-tertiary); white-space: nowrap; }
@container fc-sb (max-width: 370px) { .fc-sb-ws-breakdown { display: none; } }
.fc-sb-ws-r2-right:has(> .fc-sb-ws-dur) { flex-shrink: 0; }
.fc-sb-ws-dur { flex: none; font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 10.5px; color: var(--ui-text-secondary); white-space: nowrap; }
@container fc-sb (max-width: 285px) { .fc-sb-ws-seg { width: 9px; } .fc-sb-ws-unit-word { display: none; } }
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
.fc-sb-card-top { display: flex; flex-wrap: wrap; align-items: center; gap: 3px 5px; min-width: 0; }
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
.fc-sb-kind { font-family: var(--dt-font-sans); font-size: 10.5px; font-weight: 600; padding: 0 4px; margin-right: 4px; border-radius: 3px; background: color-mix(in srgb, currentColor 12%, transparent); }
.fc-sb-card-foot { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; min-width: 0; margin: 0; }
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
.fc-sb-drawer dd > .fc-sb-tag { flex: 0 1 auto; min-width: 0; white-space: normal; overflow-wrap: anywhere; }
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
.fc-spark { min-width: 0; display: grid; grid-template-rows: auto auto 56px 16px minmax(18px, auto); align-content: start; gap: 4px; padding: 10px 12px 9px; }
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
.fc-spark-legend { display: flex; flex-wrap: nowrap; align-items: center; gap: 2px 10px; min-width: 0; overflow: hidden; white-space: nowrap; font-size: 10.5px; color: var(--ui-text-secondary); }
.fc-spark-legend i { display: inline-block; width: 12px; height: 0; margin-right: 4px; vertical-align: middle; border-top: 2px solid var(--ui-accent); }
.fc-spark-legend i[data-s="warn"] { border-top-color: var(--fc-warn); }
.fc-spark-legend i[data-s="2"] { border-top: 1.5px dashed color-mix(in srgb, var(--ui-text-primary) 50%, var(--ui-text-secondary)); }
.fc-spark-hint { color: var(--ui-text-tertiary); }
.fc-spark-read { min-height: 18px; display: flex; flex-wrap: wrap; align-items: center; gap: 2px 6px; font-size: 11px; color: var(--ui-text-secondary); font-variant-numeric: tabular-nums; }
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
.fc-vp-scope { margin: 0; font-size: 11.5px; color: var(--ui-text-secondary); }
.fc-src-label { border-bottom: 1px dotted var(--ui-text-tertiary); cursor: help; }
.fc-vp-src { margin-left: auto; font-size: 11px; color: var(--ui-text-secondary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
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

/* Workstream modes, /arena strip, 12-phase trail, harness badge: host tokens, transparent, currentColor and color-mix only. */
.fc-sb-mode { flex: none; display: inline-flex; align-items: center; gap: 3px; height: 16px; padding: 0 5px 0 4px; border: 1px solid transparent; border-radius: 4px; font-family: var(--dt-font-mono); font-size: 10px; font-weight: 500; line-height: 1; white-space: nowrap; color: var(--ui-text-secondary); background: var(--ui-row-active-background); }
.fc-sb-mode[data-mode="perf"] { color: var(--fc-info-text); background: color-mix(in srgb, var(--ui-accent) 14%, transparent); }
.fc-sb-mode[data-mode="investigate"] { color: var(--fc-info-text); background: transparent; border: 1px dashed color-mix(in srgb, var(--ui-accent) 55%, transparent); }
/* Quiet borderless mode label of the Workstream header: the status badge owns the badge channel. */
.fc-sb-mode.fc-sb-mode--quiet, .fc-sb-mode.fc-sb-mode--quiet[data-mode] { height: auto; padding: 0; border: 0; background: transparent; color: var(--ui-text-tertiary); }
.fc-sb-mode.fc-sb-mode--quiet[data-mode="investigate"] { color: var(--ui-text-secondary); }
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
.fc-harness[data-state="absent"] { border-color: var(--ui-stroke-tertiary); color: var(--ui-text-tertiary); }
.fc-harness-chev { flex: none; font-family: var(--dt-font-sans); font-size: 11px; line-height: 1; }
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
.fc-dh-row[data-importance="attention"]::before, .fc-dh-row[data-human="true"]::before { content: ""; position: absolute; left: 0; top: 0; bottom: 0; width: 3px; background: var(--dt-destructive); }
.fc-dh-row[data-accent="warn"]::before { background: var(--fc-warn); }
.fc-dh-row[data-human="true"]::before { background: var(--ui-accent); }
.fc-dh-row[data-importance="attention"] .fc-dh-title { font-weight: 600; }
.fc-dh-row[data-importance="routine"] .fc-dh-title { font-weight: 400; color: var(--ui-text-secondary); }
.fc-dh-row[data-superseded="true"] .fc-dh-title { color: var(--ui-text-secondary); text-decoration: line-through; text-decoration-color: var(--ui-text-tertiary); }
.fc-dh-row[data-flash="true"] { background: color-mix(in srgb, var(--ui-accent) 13%, transparent); }
.fc-dh-row[aria-expanded="true"] > .fc-dh-main { background: var(--ui-row-active-background); }
.fc-dh-time { font-family: var(--dt-font-mono); font-size: 11.5px; color: var(--ui-text-primary); font-variant-numeric: tabular-nums; padding-top: 1px; }
.fc-dh-time small { display: block; font-family: var(--dt-font-sans); font-size: 10.5px; color: var(--ui-text-tertiary); }
.fc-dh-phase { display: inline-block; width: 78px; box-sizing: border-box; height: 20px; line-height: 18px; padding: 0 6px; border-radius: 4px; font-family: var(--dt-font-mono); font-size: 10.5px; text-align: center; color: var(--ui-text-secondary); background: var(--ui-row-hover-background); border: 1px solid var(--ui-stroke-tertiary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fc-dh-phase[data-phase="escape"], .fc-dh-phase[data-phase="watchdog"] { color: var(--ui-text-primary); border-color: var(--ui-stroke-secondary); }
.fc-dh-body { min-width: 0; }
.fc-dh-title { margin: 0; font-size: 13px; font-weight: 500; color: var(--ui-text-primary); line-height: 20px; }
.fc-dh-actor-sep { display: inline-block; width: 1px; height: 12px; margin-left: 8px; vertical-align: -1px; background: var(--ui-stroke-secondary); }
.fc-dh-actor { display: inline-flex; align-items: center; gap: 3px; margin-left: 6px; font-weight: 400; font-size: 11.5px; color: var(--ui-text-tertiary); text-decoration: none; }
.fc-dh-actor[data-actor="human"] { color: var(--fc-info-text); font-weight: 600; }
.fc-ic { padding: 0 4px; border-radius: 4px; background: color-mix(in srgb, var(--ui-text-tertiary) 14%, transparent); font-family: var(--dt-font-mono); font-size: 0.92em; overflow-wrap: anywhere; }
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
.fc-dh-insp { margin: 0 14px 12px; border: 1px solid var(--ui-stroke-secondary); border-radius: 7px; background: var(--ui-bg-elevated); overflow: hidden; cursor: auto; }
.fc-dh-insp-tabs { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; padding: 6px 8px; border-bottom: 1px solid var(--ui-stroke-tertiary); }
.fc-dh-kv { display: grid; grid-template-columns: 152px minmax(0, 1fr); margin: 0; font-size: 12px; }
.fc-dh-kv dt, .fc-dh-kv dd { margin: 0; padding: 5px 10px; border-bottom: 1px solid var(--ui-stroke-tertiary); }
.fc-dh-kv dt { color: var(--ui-text-secondary); font-family: var(--dt-font-mono); font-size: 11px; }
.fc-dh-kv dd { font-family: var(--dt-font-mono); font-size: 11.5px; overflow-wrap: anywhere; }
.fc-dh-kv .fc-dh-kv-sep { border-top: 1px solid var(--ui-stroke-secondary); }
.fc-dh-json { margin: 0; padding: 10px; font-family: var(--dt-font-mono); font-size: 11.5px; white-space: pre-wrap; overflow-wrap: anywhere; max-height: 260px; overflow: auto; }
.fc-dh-skel { display: grid; grid-template-columns: 52px 78px minmax(0, 1fr); gap: 12px; padding: 14px; border-bottom: 1px solid var(--ui-stroke-tertiary); }
.fc-dh-skel span { display: block; height: 10px; border-radius: 4px; background: color-mix(in srgb, var(--ui-text-secondary) 18%, transparent); animation: fc-sb-pulse 1.6s ease-in-out infinite; }
.fc-dh-skel div { display: flex; flex-direction: column; gap: 8px; }
.fc-dh-more { display: flex; justify-content: center; padding: 10px; }

.fc-m-scrim { position: fixed; inset: 0; z-index: 50; display: flex; align-items: center; justify-content: center; padding: 16px; background: light-dark(color-mix(in srgb, var(--ui-text-primary) 42%, transparent), color-mix(in srgb, var(--ui-bg-sidebar, var(--ui-bg-chrome)) 74%, transparent)); }
.fc-m { width: min(620px, 100%); max-height: calc(100vh - 32px); display: flex; flex-direction: column; border: 1px solid var(--ui-stroke-primary, var(--ui-stroke-secondary)); border-radius: 10px; background: var(--ui-bg-elevated); color: var(--ui-text-primary); font-size: 13px; line-height: 1.45; text-align: left; box-shadow: 0 18px 48px light-dark(color-mix(in srgb, var(--ui-text-primary) 26%, transparent), color-mix(in srgb, var(--ui-bg-sidebar, var(--ui-bg-chrome)) 68%, transparent)), 0 4px 12px light-dark(color-mix(in srgb, var(--ui-text-primary) 14%, transparent), color-mix(in srgb, var(--ui-bg-sidebar, var(--ui-bg-chrome)) 42%, transparent)); outline: none; }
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
.fc-md h1 { font-size: 16px; line-height: 1.3; margin: 0 0 6px; }
.fc-md h2 { font-size: 13px; margin: 14px 0 4px; }
.fc-md h3 { font-size: 12.5px; margin: 12px 0 4px; }
.fc-md h4 { font-size: 12px; margin: 10px 0 4px; color: var(--ui-text-secondary); }
.fc-md > :first-child { margin-top: 0; }
.fc-md p { margin: 0 0 10px; }
.fc-md ul, .fc-md ol { margin: 0 0 10px; padding-left: 20px; }
.fc-md code { font-family: var(--dt-font-mono); font-size: 0.92em; padding: 1px 3px; margin: 0; border-radius: 4px; background: var(--ui-row-hover-background); overflow-wrap: normal; -webkit-box-decoration-break: clone; box-decoration-break: clone; }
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
.fc-act-btns { display: flex; flex-wrap: nowrap; align-items: center; justify-content: space-between; gap: 8px; }
.fc-act-btns .fc-harness { flex: 0 1 auto; min-width: 22px; margin: 0; }
.fc-act-btns .fc-harness-k { display: none; }
.fc-act-btns .fc-harness-t { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.fc-act-btns .fc-btn { flex: none; }
.fc-act-btns .fc-btn { height: 24px; }
.fc-repos tr[data-audit="true"] > td { background: var(--ui-row-active-background); border-bottom-color: transparent; }
.fc-repos tr[data-audit="true"] > td:first-child { box-shadow: inset 2px 0 0 var(--ui-accent); }
.fc-repo-panel { margin-top: 10px; min-width: 0; max-width: 100%; box-sizing: border-box; border: 1px solid var(--ui-stroke-secondary); border-left: 2px solid var(--ui-accent); border-radius: 8px; background: var(--ui-bg-elevated); white-space: normal; overflow-wrap: anywhere; }
.fc-repo-panel-h { display: flex; flex-wrap: wrap; align-items: baseline; gap: 2px 8px; min-width: 0; padding: 0; font-size: 12px; }
.fc-repo-panel-k { font-weight: 600; color: var(--ui-text-secondary); }
.fc-repo-panel-t { min-width: 0; font-family: var(--dt-font-mono); color: var(--ui-text-primary); }
.fc-au { padding: 12px 14px 12px 16px; display: grid; gap: 10px; }
.fc-au-h { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 8px; font-size: 12px; }
.fc-au-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; }
.fc-au-grid section { border: 1px solid var(--ui-stroke-tertiary); border-radius: 6px; padding: 8px 10px; background: var(--ui-chat-surface-background); min-width: 0; }
.fc-au-grid section.fc-au-full { grid-column: 1 / -1; }
.fc-au-grid h4 { margin: 0 0 4px; font-size: 11px; font-weight: 600; color: var(--ui-text-secondary); text-transform: uppercase; letter-spacing: 0.04em; }
.fc-au-grid ul { margin: 0; padding-left: 16px; font-size: 12px; overflow-wrap: anywhere; }
.fc-au-grid li { margin: 2px 0; }
.fc-au-pass { display: flex; flex-wrap: wrap; align-items: center; gap: 2px 0; margin: 0; font-size: 11.5px; color: var(--fc-ok-text); }
.fc-au-pass-i { display: inline-flex; align-items: center; gap: 4px; white-space: pre; }
.fc-au-cmd { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 6px; max-width: 100%; vertical-align: middle; }
.fc-au-cmd code { padding: 1px 5px; border-radius: 4px; border: 1px solid var(--ui-stroke-tertiary); background: var(--ui-bg-elevated); overflow-wrap: anywhere; }
.fc-au-cmd .fc-btn--s { height: 20px; padding: 0 6px; font-size: 11px; }

.fc-sb-panel { container-type: inline-size; }
.fc-sb-reeval { flex: none; height: 20px; padding: 0 6px; font-size: 10.5px; color: var(--ui-text-primary); }
.fc-sb-reeval:disabled { cursor: default; opacity: 0.7; }
.fc-sb-reeval .fc-spin { width: 9px; height: 9px; margin-right: 0; }
/* One shared Re-evaluate rule for both strips: always text-labelled, Re-check in panes <= 380px (never icon-only). */
.fc-sb-reeval-s { display: none; }
@container fc-sb (max-width: 380px) { .fc-sb-reeval-l { display: none; } .fc-sb-reeval-s { display: inline; } }
.fc-sb-strip-acts > .fc-sb-reeval { margin-left: auto; }
.fc-sb-strip-msg { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; font-size: 10.5px; color: var(--ui-text-secondary); }
.fc-sb-strip-msg[data-tone="ok"] { color: var(--fc-ok-text); }
.fc-sb-strip-msg[data-tone="bad"] { color: var(--fc-bad-text); }
.fc-sb-linkbtn { border: 0; padding: 0; background: transparent; color: var(--fc-info-text) !important; cursor: pointer; font: inherit; text-decoration: underline; text-underline-offset: 2px; }
.fc-sb-pub { height: 22px; font-size: 11px; }
.fc-sb-appr { margin: 0 8px 6px; padding: 6px 7px; display: grid; gap: 6px; border: 1px solid color-mix(in srgb, var(--fc-warn) 38%, var(--ui-stroke-tertiary)); border-radius: 6px; background: color-mix(in srgb, var(--fc-warn) 6%, transparent); font-size: 11px; }
.fc-sb-appr[data-state="approved"], .fc-sb-appr[data-state="revising"] { border-color: var(--ui-stroke-tertiary); background: transparent; }
.fc-sb-appr-top { display: flex; align-items: center; gap: 4px; }
.fc-sb-appr-a, .fc-sb-confirm-a { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; min-width: 0; overflow-wrap: anywhere; }
.fc-sb-appr .fc-banner { padding: 6px 8px; font-size: 11px; }
.fc-sb-confirm { display: grid; gap: 6px; padding: 7px; border-radius: 6px; border: 1px solid color-mix(in srgb, var(--ui-accent) 35%, var(--ui-stroke-tertiary)); background: color-mix(in srgb, var(--ui-accent) 6%, transparent); }
.fc-sb-confirm label { display: grid; gap: 3px; font-size: 11px; color: var(--ui-text-secondary); }
.fc-sb-confirm textarea.fc-input { font-size: 11.5px; }
.fc-sb-confirm-note { display: flex; align-items: flex-start; gap: 4px; font-size: 10.5px; color: var(--ui-text-secondary); overflow-wrap: anywhere; }
.fc-sb-confirm-note svg { flex: none; margin-top: 2px; }
/* Owner Countersign (DESIGN.md: the inline confirm form and the settled record in the check drawer): host tokens only; every row wraps at any width. */
.fc-sb-cs { display: flex; flex-direction: column; gap: 6px; min-width: 0; margin-top: 4px; }
.fc-sb-cs-bar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 6px 8px; min-width: 0; padding-top: 6px; border-top: 1px solid var(--ui-stroke-tertiary); }
.fc-sb-cs-hint { min-width: 0; font-size: 10.5px; color: var(--ui-text-secondary); overflow-wrap: anywhere; }
.fc-sb-cs-facts { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; min-width: 0; overflow-wrap: anywhere; font-size: 10.5px; color: var(--ui-text-secondary); }
.fc-sb-cs-fact { display: inline-flex; align-items: center; gap: 4px; min-width: 0; }
.fc-sb-cs code { font-family: var(--dt-font-mono); font-size: 0.94em; font-variant-numeric: tabular-nums; }
.fc-sb-cs-fact > code { min-width: 0; color: var(--ui-text-primary); font-weight: 600; overflow-wrap: anywhere; }
.fc-sb-confirm label.fc-sb-cs-field { font-weight: 500; color: var(--ui-text-primary); }
.fc-sb-confirm label.fc-chk { display: flex; gap: 6px; font-size: 11px; font-weight: 400; color: var(--ui-text-secondary); }
.fc-sb-cs-record { display: flex; flex-direction: column; gap: 5px; min-width: 0; margin-top: 4px; padding-top: 6px; border-top: 1px solid var(--ui-stroke-tertiary); }
.fc-sb-cs-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 4px 8px; min-width: 0; overflow-wrap: anywhere; }
.fc-sb-cs-title { display: inline-flex; align-items: center; gap: 4px; font-size: 11px; font-weight: 600; color: var(--fc-sb-settled-text); }
.fc-sb-cs-title .fc-sb-i { color: var(--fc-sb-settled-text); }
.fc-sb-cs-actor { min-width: 0; font-size: 10.5px; color: var(--ui-text-secondary); }
.fc-sb-cs-why { margin: 0; min-width: 0; font-size: 11.5px; line-height: 1.45; color: var(--ui-text-primary); white-space: pre-wrap; overflow-wrap: anywhere; }
.fc-sb-cs-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; min-width: 0; overflow-wrap: anywhere; font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 10.5px; color: var(--ui-text-secondary); }
.fc-sb-cs-meta code { color: var(--ui-text-primary); }
.fc-sb-cs-landed { color: var(--fc-sb-settled-text); }
.fc-sb-callout[data-tone="muted"] { color: color-mix(in srgb, var(--ui-text-primary) 82%, var(--ui-text-secondary)); border-color: color-mix(in srgb, var(--fc-sb-settled) 38%, transparent); background: color-mix(in srgb, var(--fc-sb-settled) 9%, transparent); }
.fc-sb .fc-sb-btn:disabled { opacity: 0.6; cursor: default; }

@container (max-width: 760px) {
  .fc-dh-main { grid-template-columns: 44px minmax(0, 1fr) auto; }
  .fc-dh-main .fc-dh-phase { grid-column: 2; grid-row: 1; width: auto; justify-self: start; }
  .fc-dh-main .fc-dh-body { grid-column: 2; grid-row: 2; }
  .fc-dh-main .fc-dh-end { grid-column: 3; grid-row: 1 / span 2; }
  .fc-dh-fold { grid-template-columns: 44px auto minmax(0, 1fr) auto; }
  .fc-dh-fold .fc-dh-phase { width: auto; }
  .fc-dh-chain { margin-left: 70px; }
  .fc-dh .fc-trail-sel .fc-input { max-width: 160px; }
}
@container (max-width: 640px) {
  .fc-dh-chain { margin-left: 14px; }
  .fc-dh-fold { grid-template-columns: auto auto minmax(0, 1fr); }
  .fc-dh-fold-x { display: none; }
  .fc-dh-kv { grid-template-columns: minmax(0, 1fr); }
  .fc-dh-kv dt { border-bottom: 0; padding-bottom: 0; }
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
.fc-route-sep { flex: none; align-self: center; width: 1px; height: 14px; background: var(--ui-stroke-secondary); }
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
.fc-confirm { padding: 8px 10px; border-radius: 7px; border: 1px solid var(--ui-stroke-secondary); background: var(--ui-chat-surface-background); color: var(--ui-text-primary); }
.fc-confirm[data-tone="warn"] { border-color: color-mix(in srgb, var(--fc-warn) 50%, transparent); background: color-mix(in srgb, var(--fc-warn) 10%, transparent); }
.fc-hd-attr { display: flex; align-items: center; gap: 6px; margin: 0; font-size: 11.5px; color: var(--ui-text-secondary); }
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
/* Sidebar Signal Spine (DESIGN.md: .fc-sb-frame*, .fc-sb-unit*, .fc-vf*, .fc-sb-detail*, .fc-sb-hist*, .fc-sb-hrow): host tokens, transparent, currentColor and color-mix only. */
.fc-sb { --fc-sb-accent-text: color-mix(in srgb, var(--ui-accent) 70%, var(--ui-text-primary)); }
.fc-sb-i { flex: none; width: 10px; height: 10px; fill: none; stroke: currentColor; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; }
.fc-sb-i--ok { color: var(--ui-success); }
.fc-sb-i--bad { color: var(--dt-destructive); }
.fc-sb-i--sup { width: 9px; height: 9px; stroke-width: 1.5; color: var(--ui-text-tertiary); }
@keyframes fc-sb-rot { to { transform: rotate(360deg); } }
.fc-sb-ws-head > .fc-sb-ws-archive { margin-left: 0; margin-top: 2px; color: var(--ui-text-tertiary); }
/* Archive reveals on hover / focus (still Tab-reachable), while its confirmation is open, and always on touch. */
.fc-sb-ws-head > .fc-sb-ws-archive[aria-expanded="false"] { width: 0; padding: 0; margin-left: -4px; opacity: 0; overflow: hidden; transition: opacity 120ms ease; }
.fc-sb-ws:hover > .fc-sb-ws-head > .fc-sb-ws-archive, .fc-sb-ws:focus-within > .fc-sb-ws-head > .fc-sb-ws-archive { width: 22px; margin-left: 0; opacity: 1; }
@media (hover: none) { .fc-sb-ws-head > .fc-sb-ws-archive[aria-expanded="false"] { width: 22px; margin-left: 0; opacity: 1; } }
.fc-sb-ws-head > .fc-sb-ws-archive:hover, .fc-sb-ws-head > .fc-sb-ws-archive[aria-expanded="true"] { color: var(--ui-text-primary); }
.fc-sb-ws-archive-confirm { margin: 0 8px 6px 23px; min-width: 0; border-color: color-mix(in srgb, var(--dt-destructive) 35%, transparent); background: color-mix(in srgb, var(--dt-destructive) 6%, var(--ui-bg-elevated, transparent)); }
.fc-sb-ws-archive-confirm .fc-sb-confirm-q { margin: 0; font-size: 11.5px; overflow-wrap: anywhere; }
.fc-sb-ws-archive-confirm [data-action="archive-ws-confirm"] { border-color: color-mix(in srgb, var(--dt-destructive) 55%, transparent); background: color-mix(in srgb, var(--dt-destructive) 10%, transparent); color: var(--fc-sb-danger-text); }
.fc-sb-ws-archive-confirm [data-action="archive-ws-confirm"]:hover:not(:disabled) { background: color-mix(in srgb, var(--dt-destructive) 18%, transparent); }
svg.fc-sb-i[data-icon="merge"] { width: 12px; height: 12px; stroke-width: 1.3; }
.fc-sb-ws-body { display: flex; flex-direction: column; gap: 5px; padding: 0 8px 10px 10px; min-width: 0; }

/* Signal Spine (DESIGN.md sidebar addendum): one tone variable per semantic state. */
.fc-sb [data-tone="ok"] { --fc-tone: var(--ui-success); }
.fc-sb [data-tone="bad"] { --fc-tone: var(--dt-destructive); }
.fc-sb [data-tone="warn"] { --fc-tone: var(--fc-sb-warn); }
.fc-sb [data-tone="run"] { --fc-tone: var(--fc-sb-run); }
.fc-sb [data-tone="wait"] { --fc-tone: var(--ui-text-tertiary); }
.fc-sb [data-tone="muted"] { --fc-tone: var(--fc-sb-settled); }
/* The running cue: a 3x3 micro-LED Raster Scan lit row by row in a serpentine order (1 2 3 6 5 4 7 8 9). */
.fc-mtx { display: inline-grid; grid-template-columns: repeat(3, 2.2px); grid-template-rows: repeat(3, 2.2px); gap: 1.3px; width: 9.2px; height: 9.2px; flex: none; color: var(--fc-tone, var(--fc-sb-run)); }
.fc-mtx > i { display: block; width: 2.2px; height: 2.2px; border-radius: 0.65px; background: currentColor; animation: fc-mtx-scan 1.62s ease-out infinite; }
.fc-mtx > i:nth-child(1) { animation-delay: 0s; }
.fc-mtx > i:nth-child(2) { animation-delay: 0.14s; }
.fc-mtx > i:nth-child(3) { animation-delay: 0.28s; }
.fc-mtx > i:nth-child(6) { animation-delay: 0.42s; }
.fc-mtx > i:nth-child(5) { animation-delay: 0.56s; }
.fc-mtx > i:nth-child(4) { animation-delay: 0.70s; }
.fc-mtx > i:nth-child(7) { animation-delay: 0.84s; }
.fc-mtx > i:nth-child(8) { animation-delay: 0.98s; }
.fc-mtx > i:nth-child(9) { animation-delay: 1.12s; }
@keyframes fc-mtx-scan { 0% { opacity: 1; } 24% { opacity: 0.5; } 46%, 100% { opacity: var(--fc-mtx-dim, 0.24); } }
.fc-sb-git { flex: none; width: 13px; height: 13px; color: var(--fc-tone, var(--ui-text-tertiary)); }

/* shared framing: Option A Unified Inline Ledger (flat hairline rows; the Arena merged into one ledger card) */
.fc-sb-frame { display: flex; flex-direction: column; gap: 5px; min-width: 0; }
.fc-sb-step { display: inline-flex; align-items: center; gap: 5px; white-space: nowrap; }
.fc-sb-sdot, .fc-sb-detail-dot { flex: none; width: 6.5px; height: 6.5px; border-radius: 999px; background: var(--fc-tone, var(--ui-text-tertiary)); }
[data-tone="wait"] > .fc-sb-sdot { background: transparent; box-shadow: inset 0 0 0 1.5px var(--ui-text-tertiary); }
.fc-sb-frame-acts { padding: 0; }
.fc-sb-frame-acts .fc-sb-appr { margin: 0; }
.fc-sb-callout:has(> .fc-sb-callout-acts) { flex-wrap: wrap; }
.fc-sb-callout-acts { flex: 1 0 100%; padding-left: 18px; }
.fc-sb-ledger { min-width: 0; overflow: hidden; border: 1px solid var(--ui-stroke-secondary); border-radius: 7px; background: var(--ui-bg-card, transparent); }
.fc-sb-ledger[data-tone="bad"] { border-color: color-mix(in srgb, var(--dt-destructive) 42%, var(--ui-stroke-secondary)); }
.fc-sb-ledger[data-tone="warn"] { border-color: color-mix(in srgb, var(--fc-sb-warn) 44%, var(--ui-stroke-secondary)); }
.fc-sb-ledger-head { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 6px; min-width: 0; padding: 4px 6px 4px 8px; border-bottom: 1px solid var(--ui-stroke-tertiary); background: var(--ui-bg-elevated, transparent); }
.fc-sb-ledger-head > .fc-sb-step { min-width: 0; }
.fc-sb-ledger-title { min-width: 0; overflow: hidden; text-overflow: ellipsis; font-size: 11px; font-weight: 600; color: var(--ui-text-primary); white-space: nowrap; }
.fc-sb-lpill { flex: none; font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 10px; line-height: 16px; padding: 0 5px; border-radius: 4px; white-space: nowrap; background: color-mix(in srgb, var(--fc-tone, var(--ui-text-primary)) 14%, transparent); color: var(--ui-text-secondary); }
.fc-sb-lpill[data-tone="run"] { color: var(--fc-sb-run-text); }
.fc-sb-lpill[data-tone="ok"] { color: var(--fc-sb-success-text); }
.fc-sb-lpill[data-tone="warn"] { color: var(--fc-sb-warn-text); }
.fc-sb-lpill[data-tone="bad"] { color: var(--fc-sb-danger-text); }
/* the header's quiet ghost action (Re-check / Open report): always a text label, never icon-only */
.fc-sb .fc-sb-btn.fc-sb-ghost { flex: none; margin-left: auto; height: 20px; gap: 4px; padding: 0 6px; border-color: transparent; border-radius: 4px; background: transparent; color: var(--ui-text-secondary); font-size: 10.5px; }
.fc-sb .fc-sb-btn.fc-sb-ghost:hover:not(:disabled) { border-color: var(--ui-stroke-secondary); background: var(--ui-row-hover-background); color: var(--ui-text-primary); }
.fc-sb-ledger > .fc-sb-strip-msg { padding: 3px 8px; border-bottom: 1px solid var(--ui-stroke-tertiary); }
.fc-sb-lg-item { position: relative; min-width: 0; }
.fc-sb-lg-item + .fc-sb-lg-item { border-top: 1px solid var(--ui-stroke-tertiary); }
.fc-sb-lg-item[data-role="judge"] { border-top: 1px dashed var(--ui-stroke-primary, var(--ui-stroke-secondary)); }
.fc-sb-lg-row { position: relative; width: 100%; display: flex; align-items: center; gap: 6px; min-width: 0; min-height: 28px; padding: 4px 8px; border: 0; background: transparent; color: var(--ui-text-primary); font-size: 11.5px; text-align: left; }
button.fc-sb-lg-row { cursor: pointer; }
button.fc-sb-lg-row:hover { background: var(--ui-row-hover-background); }
.fc-sb-lg-row[aria-expanded="true"] { background: color-mix(in srgb, var(--ui-text-primary) 6%, transparent); }
.fc-sb-lg-row[data-tone="bad"] { background: color-mix(in srgb, var(--dt-destructive) 7%, transparent); }
.fc-sb-lg-name { flex: none; font-weight: 600; white-space: nowrap; }
.fc-sb-lg-name[data-mono="true"] { font-family: var(--dt-font-mono); font-size: 11px; }
.fc-sb-lg-role { flex: none; padding: 0 4px; border: 1px dashed var(--ui-stroke-primary, var(--ui-stroke-secondary)); border-radius: 3px; font-family: var(--dt-font-mono); font-size: 9.5px; line-height: 14px; color: var(--ui-text-secondary); }
.fc-sb-lg-same { flex: none; display: inline-flex; color: var(--fc-sb-warn-text); }
.fc-sb-lg-model { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-family: var(--dt-font-mono); font-size: 10.5px; color: var(--ui-text-secondary); }
.fc-sb-lg-row > .fc-sb-dur { flex: none; margin-left: auto; color: var(--ui-text-secondary); }
.fc-sb-lg-row > .fc-sb-dur[data-note="true"] { font-family: var(--dt-font-sans); }
.fc-sb-lg-row[data-tone="bad"] > .fc-sb-dur { color: var(--fc-sb-danger-text); font-weight: 600; }
.fc-sb-lg-row[data-tone="warn"] > .fc-sb-dur[data-note="true"] { color: var(--fc-sb-warn-text); font-weight: 600; }
.fc-sb-lg-item > .fc-sb-drawer { margin: 0; padding: 6px 9px 7px; grid-template-columns: minmax(46px, max-content) minmax(0, 1fr); background: var(--ui-bg-elevated, transparent); }
.fc-sb-lg-item > .fc-sb-drawer dt { white-space: nowrap; }
@container fc-sb (max-width: 275px) {
  .fc-sb-lg-model { display: none; }
  .fc-sb-lg-item > .fc-sb-drawer dt { font-size: 10.5px; }
}

/* units: folded 1-line rows and the expanded unit card */
.fc-sb-unit { min-width: 0; border: 1px solid transparent; border-radius: 8px; background: transparent; }
.fc-sb-unit[data-open="true"] { border-color: var(--ui-stroke-secondary); background: var(--ui-bg-elevated, transparent); }
.fc-sb-unit-head { width: 100%; display: flex; align-items: center; gap: 6px; min-width: 0; min-height: 28px; padding: 4px 6px; border: 0; border-radius: 7px; background: transparent; text-align: left; cursor: pointer; }
.fc-sb-unit-head:hover { background: var(--ui-row-hover-background); }
.fc-sb-unit-main { flex: 1 1 auto; min-width: 0; display: flex; align-items: center; gap: 6px; }
.fc-sb-unit-refrow { flex: 0 1 auto; min-width: 0; order: -1; max-width: 50%; display: inline-flex; align-items: center; gap: 5px; }
.fc-sb-unit-ref { min-width: 0; font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 11px; font-weight: 600; color: var(--ui-text-primary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-sb-unit-ref.fc-sb-branch { font-weight: 500; }
.fc-sb-unit-title { flex: 1 1 0; min-width: 0; font-size: 11.5px; font-weight: 600; line-height: 1.35; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-sb-unit[data-open="false"] .fc-sb-unit-title { color: var(--ui-text-secondary); font-weight: 400; }
.fc-sb-unit-head > .fc-sb-badge { margin-left: auto; }
.fc-sb-unit-body { display: flex; flex-direction: column; gap: 8px; padding: 0 8px 8px; min-width: 0; }
@container fc-sb (max-width: 380px) {
  .fc-sb-unit[data-open="true"] .fc-sb-unit-head { align-items: flex-start; }
  .fc-sb-unit[data-open="true"] .fc-sb-unit-main { flex-direction: column; align-items: stretch; gap: 2px; }
  .fc-sb-unit[data-open="true"] .fc-sb-unit-refrow { order: 0; max-width: 100%; }
  .fc-sb-unit[data-open="true"] .fc-sb-unit-title { flex: none; white-space: normal; overflow-wrap: anywhere; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
  .fc-sb-unit[data-open="true"] .fc-sb-chev { margin-top: 3px; }
}

/* the spine: a static 1px hairline rail with one dot per stage (no glow, no pulse rings); rail and dots
   share one geometry so every dot centre sits on the rail centre (every stage is a 1px-bordered card) */
.fc-vf { --vf-pad: 16px; --vf-stage-bw: 1px; --vf-rail-x: 5.5px; --vf-rail-w: 1px; --vf-dot: 7px; --vf-node: 13px; --vf-head-h: 28px; position: relative; display: flex; flex-direction: column; gap: 5px; min-width: 0; padding-left: var(--vf-pad); font-family: var(--dt-font-sans); }
.fc-vf::before { content: ""; position: absolute; left: calc(var(--vf-rail-x) - var(--vf-rail-w) / 2); top: 14px; bottom: 14px; width: var(--vf-rail-w); border-radius: 1px; background: color-mix(in srgb, var(--ui-text-primary) 28%, transparent); }
.fc-vf-stage { position: relative; min-width: 0; }
.fc-vf-stage::before { content: ""; position: absolute; left: calc(var(--vf-rail-x) - var(--vf-pad) - var(--vf-stage-bw) - var(--vf-dot) / 2); top: 13px; width: var(--vf-dot); height: var(--vf-dot); box-sizing: border-box; border-radius: 999px; border: 1.5px solid var(--fc-tone, var(--ui-text-tertiary)); background: var(--fc-tone, var(--ui-bg-elevated, var(--ui-bg-sidebar))); transform: translateY(-50%); }
.fc-vf-checks::before, .fc-vf-verify::before { top: calc(var(--vf-head-h) / 2); }
.fc-vf-stage[data-tone="wait"]::before { background: var(--ui-bg-elevated, var(--ui-bg-sidebar)); }
.fc-vf-stage[data-tone="muted"]::before { border-color: var(--fc-sb-settled); background: var(--fc-sb-settled); }
/* a running stage swaps its dot for the Raster Scan node, whose opaque knockout breaks the rail around it */
.fc-vf-stage[data-running="true"]::before { display: none; }
.fc-vf-node { position: absolute; left: calc(var(--vf-rail-x) - var(--vf-pad) - var(--vf-stage-bw) - var(--vf-node) / 2); top: 13px; width: var(--vf-node); height: var(--vf-node); border-radius: 3px; background: var(--ui-bg-elevated, var(--ui-bg-sidebar)); display: grid; place-items: center; transform: translateY(-50%); pointer-events: none; z-index: 2; }
.fc-vf-checks > .fc-vf-node, .fc-vf-verify > .fc-vf-node { top: calc(var(--vf-head-h) / 2); }
.fc-vf-stage { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 6px; padding: 0 6px 0 0; border: var(--vf-stage-bw) solid var(--ui-stroke-secondary); border-radius: 6px; background: var(--ui-bg-card, transparent); }
.fc-vf-stage[data-tone="wait"]:not(.fc-vf-checks):not(.fc-vf-verify) { border-style: dashed; border-color: color-mix(in srgb, var(--ui-text-primary) 24%, transparent); background: transparent; }
.fc-vf-stage[data-running="true"] { border-color: color-mix(in srgb, var(--fc-tone, var(--fc-sb-run)) 36%, var(--ui-stroke-secondary)); }
.fc-vf-stage:hover { border-color: var(--ui-stroke-primary, var(--ui-stroke-secondary)); }
.fc-vf-btn { flex: 1 1 auto; min-width: 0; display: flex; align-items: center; gap: 6px; min-height: 26px; padding: 4px 0 4px 8px; border: 0; border-radius: 6px; background: transparent; text-align: left; cursor: pointer; }
.fc-vf-stage:has(> .fc-vf-btn[aria-pressed="true"]) { background: color-mix(in srgb, var(--ui-text-primary) 5.5%, var(--ui-bg-card)); border-color: color-mix(in srgb, var(--fc-tone, var(--ui-text-primary)) 55%, var(--ui-stroke-primary, var(--ui-stroke-secondary))); border-left-color: var(--fc-tone, var(--ui-text-primary)); }
.fc-vf-l { flex: none; font-size: 11.5px; font-weight: 600; color: var(--ui-text-primary); white-space: nowrap; }
.fc-vf-meta { flex: none; font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 10.5px; color: var(--ui-text-tertiary); white-space: nowrap; }
.fc-vf-sub { flex: 0 1 auto; min-width: 0; margin-left: auto; font-family: var(--dt-font-mono); font-size: 10.5px; color: var(--ui-text-tertiary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-vf-retry { flex: none; margin-left: auto; display: inline-flex; align-items: center; height: 18px; padding: 0 6px; border: 1px solid color-mix(in srgb, var(--fc-sb-warn) 30%, transparent); border-radius: 999px; background: color-mix(in srgb, var(--fc-sb-warn) 12%, transparent); color: var(--fc-sb-warn-text) !important; font-family: var(--dt-font-mono); font-size: 10.5px; font-weight: 500; white-space: nowrap; cursor: pointer; }
.fc-vf-retry:hover, .fc-vf-retry[aria-pressed="true"] { background: color-mix(in srgb, var(--fc-sb-warn) 20%, transparent); }
.fc-vf-retry[data-state="muted"] { border-color: var(--ui-stroke-secondary); background: transparent; color: var(--ui-text-secondary) !important; }
.fc-vf-stage[data-node="gate"] .fc-sb-git { margin-right: -1px; }
/* AI checks held by a blocked Mechanical Verification: the AI Verification dot tinted by why they wait */
.fc-vf[data-held="fail"] .fc-vf-verify::before { border-color: color-mix(in srgb, var(--dt-destructive) 65%, transparent); }
.fc-vf[data-held="pending"] .fc-vf-verify::before { border-color: color-mix(in srgb, var(--fc-sb-warn) 70%, transparent); }

.fc-sb-i[data-icon="ring"] path { stroke-dasharray: 2 1.7; }

/* Mechanical Verification: a header + status pill over a 3-column Harness · Formal · CI check group grid */
.fc-vf-checks { flex-direction: column; flex-wrap: nowrap; align-items: stretch; gap: 0; padding: 0; }
.fc-vf-checks > .fc-vf-btn { width: 100%; min-height: var(--vf-head-h); padding: 5px 8px; flex-wrap: wrap; row-gap: 3px; }
.fc-vf-ck-pill { flex: none; margin-left: auto; display: inline-flex; align-items: center; gap: 3px; height: 17px; padding: 0 6px; border-radius: 999px; font-size: 10px; font-weight: 600; white-space: nowrap; border: 1px solid color-mix(in srgb, var(--fc-tone, var(--ui-text-secondary)) 34%, transparent); background: color-mix(in srgb, var(--fc-tone, var(--ui-text-secondary)) 12%, transparent); color: color-mix(in srgb, var(--fc-tone, var(--ui-text-secondary)) 70%, var(--ui-text-primary)); }
.fc-vf-ck-pill[data-tone="muted"] { border-color: color-mix(in srgb, var(--fc-sb-settled) 34%, transparent); background: color-mix(in srgb, var(--fc-sb-settled) 12%, transparent); color: var(--fc-sb-settled-text); }
.fc-vf-ck-pill .fc-sb-i { width: 10px; height: 10px; }
.fc-vf-ck-grid { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); min-width: 0; border-top: 1px solid var(--ui-stroke-tertiary); border-radius: 0 0 5px 5px; overflow: hidden; }
.fc-vf-ck { position: relative; min-width: 0; display: flex; flex-direction: column; gap: 1px; padding: 5px 7px 6px; font-size: 10.5px; }
.fc-vf-ck + .fc-vf-ck { border-left: 1px solid var(--ui-stroke-tertiary); }
.fc-vf-ck-k { display: flex; align-items: center; gap: 4px; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-vf-ck .fc-sb-i { width: 10px; height: 10px; }
.fc-vf-ck .t { font-size: 10px; font-weight: 500; color: var(--ui-text-secondary); overflow: hidden; text-overflow: ellipsis; }
.fc-vf-ck > .v { padding-left: 14px; font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-weight: 600; color: var(--ui-text-primary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-vf-ck[data-state="pass"] .fc-sb-i, .fc-vf-ck[data-state="fast"] .fc-sb-i { color: var(--ui-success); }
.fc-vf-ck[data-state="fail"] { background: color-mix(in srgb, var(--dt-destructive) 8%, transparent); }
.fc-vf-ck[data-state="fail"] .fc-sb-i { color: var(--dt-destructive); }
.fc-vf-ck[data-state="fail"] .t, .fc-vf-ck[data-state="fail"] > .v { color: var(--fc-sb-danger-text); font-weight: 600; }
.fc-vf-ck[data-state="pending"] { background: color-mix(in srgb, var(--fc-sb-run) 7%, transparent); }
.fc-vf-ck[data-state="pending"] .fc-sb-i, .fc-vf-ck[data-state="pending"] > .v { color: var(--fc-sb-accent-text); }
.fc-vf-ck[data-state="skipped"] .fc-sb-i, .fc-vf-ck[data-state="skipped"] > .v { color: var(--ui-text-tertiary); font-weight: 500; }
.fc-vf-ck[data-state="running"] { background: color-mix(in srgb, var(--fc-sb-run) 7%, transparent); }
.fc-vf-ck[data-state="running"] .fc-sb-i, .fc-vf-ck[data-state="running"] > .v { color: var(--fc-sb-accent-text); }
.fc-vf-ck[data-state="queued"] .fc-sb-i, .fc-vf-ck[data-state="queued"] > .v { color: var(--ui-text-tertiary); font-weight: 500; }
.fc-vf-ck[data-state="running"] .fc-mtx, .fc-vf-ck[data-state="pending"] .fc-mtx { color: var(--fc-sb-run); }
.fc-vf-ck-dur { padding-left: 14px; font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 9.5px; color: var(--ui-text-secondary); white-space: nowrap; }
.fc-vf-ck[data-state="fail"] .fc-vf-ck-dur { color: var(--fc-sb-danger-text); font-weight: 600; }
/* slow-running: a calm amber wash on the running check group, never on finished or queued ones */
.fc-vf-ck[data-slow="true"] { background: color-mix(in srgb, var(--fc-sb-warn) 8%, transparent); }
.fc-vf-ck[data-slow="true"] .fc-sb-i, .fc-vf-ck[data-slow="true"] .fc-vf-ck-dur { color: var(--fc-sb-warn-text); font-weight: 600; }
.fc-vf-ck[data-slow="true"] .t { color: var(--ui-text-primary); }
.fc-vf-ck[data-slow="true"] .fc-mtx, .fc-vf-checks[data-slow="true"] .fc-vf-ck[data-state="running"] .fc-mtx, .fc-vf-checks[data-slow="true"] .fc-vf-ck[data-state="pending"] .fc-mtx { color: var(--fc-sb-warn); }
.fc-sb .fc-vf-checks[data-slow="true"] { --fc-tone: var(--fc-sb-warn); }
.fc-sb .fc-vf-checks[data-slow="true"] .fc-vf-ck-pill { --fc-tone: var(--fc-sb-run); }
.fc-vf-checks[data-slow="true"] .fc-vf-meta { color: var(--fc-sb-warn-text); font-weight: 600; }
/* AI Verification: the Mechanical Verification anatomy, a header + combined pill over a 2-column Code | Behavior grid */
.fc-vf-verify { flex-direction: column; flex-wrap: nowrap; align-items: stretch; gap: 0; padding: 0; }
.fc-vf-head { width: 100%; display: flex; flex-wrap: wrap; align-items: center; gap: 6px; row-gap: 3px; min-width: 0; min-height: var(--vf-head-h); padding: 5px 8px; box-sizing: border-box; }
.fc-vf-vf-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); min-width: 0; border-top: 1px solid var(--ui-stroke-tertiary); border-radius: 0 0 5px 5px; overflow: hidden; }
.fc-vf-cell { position: relative; min-width: 0; display: flex; flex-direction: column; gap: 1px; padding: 5px 7px 6px; border: 0; border-radius: 0; background: transparent; font-size: 10.5px; text-align: left; cursor: pointer; }
.fc-vf-cell + .fc-vf-cell { border-left: 1px solid var(--ui-stroke-tertiary); }
.fc-vf-cell-k { display: flex; align-items: center; gap: 4px; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-vf-cell .fc-sb-i { flex: none; width: 10px; height: 10px; color: var(--ui-text-tertiary); }
.fc-vf-cell .t { font-size: 10px; font-weight: 500; color: var(--ui-text-secondary); overflow: hidden; text-overflow: ellipsis; }
.fc-vf-cell-m { min-width: 0; padding-left: 14px; display: flex; flex-wrap: wrap; align-items: baseline; gap: 1px 6px; font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 10.5px; color: var(--ui-text-secondary); overflow-wrap: anywhere; }
.fc-vf-cell-m > .v { font-weight: 600; color: var(--ui-text-primary); }
.fc-vf-cell-dur { white-space: nowrap; color: var(--ui-text-secondary); }
/* AI Verification lab rows: one model · mark · timer lane per row at every width (both Rigors) */
.fc-vf-cell-m[data-lanes="true"] { padding-left: 0; width: 100%; flex-direction: column; flex-wrap: nowrap; align-items: stretch; gap: 2px; font-size: 10px; }
.fc-vf-mark { display: flex; align-items: baseline; gap: 4px; min-width: 0; white-space: nowrap; }
.fc-vf-mark-v { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.fc-vf-mark b { flex: none; font-weight: 700; color: var(--fc-tone, var(--ui-text-secondary)); }
.fc-vf-mark[data-tone="muted"] b { color: var(--fc-sb-settled-text); }
.fc-vf-mark > .fc-vf-cell-dur { flex: none; margin-left: auto; }
.fc-vf-cell[data-tone="ok"] .fc-sb-i { color: var(--ui-success); }
.fc-vf-cell[data-tone="run"] { background: color-mix(in srgb, var(--fc-sb-run) 7%, transparent); }
.fc-vf-cell[data-tone="run"] .fc-sb-i, .fc-vf-cell[data-tone="run"] .v { color: var(--fc-sb-accent-text); }
.fc-vf-cell[data-tone="bad"] { background: color-mix(in srgb, var(--dt-destructive) 8%, transparent); }
.fc-vf-cell[data-tone="bad"] .fc-sb-i { color: var(--dt-destructive); }
.fc-vf-cell[data-tone="bad"] .t, .fc-vf-cell[data-tone="bad"] .v { color: var(--fc-sb-danger-text); font-weight: 600; }
.fc-vf-cell[data-tone="warn"] { background: color-mix(in srgb, var(--fc-sb-warn) 8%, transparent); }
.fc-vf-cell[data-tone="warn"] .fc-sb-i, .fc-vf-cell[data-tone="warn"] .v { color: var(--fc-sb-warn-text); font-weight: 600; }
.fc-vf-cell[data-tone="warn"] .t { color: var(--ui-text-primary); }
.fc-vf-cell[data-tone="wait"] .v { color: var(--ui-text-tertiary); font-weight: 500; }
.fc-vf-cell[data-tone="muted"] { background: color-mix(in srgb, var(--fc-sb-settled) 9%, transparent); }
.fc-vf-cell[data-tone="muted"] .fc-sb-i, .fc-vf-cell[data-tone="muted"] .v { color: var(--fc-sb-settled-text); }
.fc-vf-cell:hover { background: var(--ui-row-hover-background); }
.fc-vf-cell:focus-visible { outline: 2px solid var(--ui-accent); outline-offset: -2px; }
.fc-vf-cell[aria-pressed="true"] { background: color-mix(in srgb, var(--fc-tone, var(--ui-text-primary)) 11%, var(--ui-bg-card, transparent)); box-shadow: inset 0 -2px 0 var(--fc-tone, var(--ui-text-primary)); }
.fc-vf-verify:has(.fc-vf-cell[aria-pressed="true"]) { border-color: color-mix(in srgb, var(--fc-tone, var(--ui-text-primary)) 55%, var(--ui-stroke-primary, var(--ui-stroke-secondary))); }
@container fc-sb (max-width: 300px) {
  .fc-vf-checks .fc-vf-meta { font-size: 10px; }
}
@container fc-sb (max-width: 265px) {
  .fc-vf-ck-k { margin-right: auto; }
  .fc-vf-ck-dur { padding-left: 0; }
  .fc-vf-ck-grid { grid-template-columns: minmax(0, 1fr); }
  .fc-vf-ck { flex-direction: row; align-items: center; justify-content: space-between; gap: 6px; padding: 4px 8px; }
  .fc-vf-ck + .fc-vf-ck { border-left: 0; border-top: 1px solid var(--ui-stroke-tertiary); }
  .fc-vf-ck > .v { padding-left: 0; }
  .fc-vf-vf-grid { grid-template-columns: minmax(0, 1fr); }
  .fc-vf-cell { flex-direction: row; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 2px 8px; padding: 4px 8px; }
  .fc-vf-cell + .fc-vf-cell { border-left: 0; border-top: 1px solid var(--ui-stroke-tertiary); }
  .fc-vf-cell-k { margin-right: auto; }
  .fc-vf-cell-m { padding-left: 0; justify-content: flex-end; }
  .fc-vf-cell-m[data-lanes="true"] { flex: 1 0 100%; justify-content: flex-start; }
}
/* the Mechanical Verification breakdown inside its detail popover */
.fc-vf-ck-detail { display: flex; flex-direction: column; gap: 5px; min-width: 0; }
.fc-vf-ck-rows { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.fc-vf-ck-row { display: flex; flex-direction: column; gap: 3px; min-width: 0; padding: 2px 0; }
.fc-vf-ck-row + .fc-vf-ck-row { border-top: 1px solid var(--ui-stroke-tertiary); padding-top: 5px; }
.fc-vf-ck-row-btn { width: 100%; display: flex; align-items: center; gap: 5px; min-width: 0; min-height: 22px; padding: 1px 2px; border: 0; border-radius: 4px; background: transparent; font-size: 11px; text-align: left; cursor: pointer; }
.fc-vf-ck-row-btn:hover { background: var(--ui-row-hover-background); }
/* Name, Slow cue and value wrap as a group: on a narrow pane the timing reflows to a second line, never squeezing the check group name. */
.fc-vf-ck-row-main { flex: 1 1 auto; min-width: 0; display: flex; flex-wrap: wrap; align-items: center; column-gap: 5px; row-gap: 2px; }
.fc-vf-ck-row-name { flex: 0 0 auto; max-width: 100%; font-weight: 600; color: var(--ui-text-primary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-vf-ck-row-val { flex: none; margin-left: auto; font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 10px; color: var(--ui-text-secondary); white-space: nowrap; }
.fc-vf-ck-row-sub { margin: 0; padding-left: 17px; font-size: 10.5px; line-height: 1.35; color: var(--ui-text-secondary); overflow-wrap: anywhere; }
.fc-vf-ck-row[data-state="pass"] .fc-sb-i, .fc-vf-ck-row[data-state="fast"] .fc-sb-i { color: var(--ui-success); }
.fc-vf-ck-row[data-state="fail"] .fc-sb-i { color: var(--dt-destructive); }
.fc-vf-ck-row[data-state="fail"] .fc-vf-ck-row-val { color: var(--fc-sb-danger-text); font-weight: 600; }
.fc-vf-ck-row[data-state="pending"] .fc-sb-i, .fc-vf-ck-row[data-state="pending"] .fc-vf-ck-row-val { color: var(--fc-sb-accent-text); font-weight: 600; }
.fc-vf-ck-row[data-state="skipped"] .fc-sb-i, .fc-vf-ck-row[data-state="queued"] .fc-sb-i { color: var(--ui-text-tertiary); }
.fc-vf-ck-row[data-state="running"] .fc-sb-i, .fc-vf-ck-row[data-state="running"] .fc-vf-ck-row-val { color: var(--fc-sb-accent-text); font-weight: 600; }
.fc-vf-ck-row .fc-vf-ck-dur { padding-left: 0; font-size: 10px; }
.fc-vf-ck-sep { color: var(--ui-text-tertiary); }
.fc-vf-ck-row[data-slow="true"] > .fc-vf-ck-row-btn { background: color-mix(in srgb, var(--fc-sb-warn) 8%, transparent); }
.fc-vf-ck-row[data-slow="true"] .fc-sb-i, .fc-vf-ck-row[data-slow="true"] .fc-vf-ck-dur { color: var(--fc-sb-warn-text); font-weight: 600; }
.fc-vf-slow-cue { flex: none; display: inline-flex; align-items: center; height: 15px; padding: 0 5px; border-radius: 999px; font-size: 9.5px; font-weight: 600; background: color-mix(in srgb, var(--fc-sb-warn) 20%, transparent); color: var(--fc-sb-warn-text); white-space: nowrap; }
/* per-hook breakdown: a compact, read-only, scrollable list beneath the check group rows */
.fc-vf-hooks-sec { display: flex; flex-direction: column; gap: 3px; min-width: 0; padding: 6px 0 3px; border-top: 1px solid var(--ui-stroke-tertiary); }
.fc-vf-hooks-h { margin: 0; font-size: 9.5px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--ui-text-tertiary); }
.fc-vf-hooks { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 1px; min-width: 0; max-height: 180px; overflow-y: auto; scrollbar-width: thin; }
.fc-vf-hook { display: flex; align-items: center; gap: 6px; min-width: 0; min-height: 20px; padding: 1px 4px; border-radius: 4px; }
.fc-vf-hook:hover { background: var(--ui-row-hover-background); }
.fc-vf-hook .fc-sb-i { flex: none; width: 10px; height: 10px; color: var(--ui-text-tertiary); }
.fc-vf-hook-name { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-family: var(--dt-font-mono); font-size: 10.5px; color: var(--ui-text-secondary); }
.fc-vf-hook-dur { flex: none; margin-left: auto; font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 10px; color: var(--ui-text-secondary); white-space: nowrap; }
.fc-vf-hook[data-state="pending"] .fc-vf-hook-name { color: var(--ui-text-tertiary); }
.fc-vf-hook[data-state="running"] .fc-vf-hook-name, .fc-vf-hook[data-state="fail"] .fc-vf-hook-name { color: var(--ui-text-primary); }
.fc-vf-hook[data-state="running"] .fc-sb-i, .fc-vf-hook[data-state="running"] .fc-vf-hook-dur { color: color-mix(in srgb, var(--fc-sb-run) 70%, var(--ui-text-primary)); }
.fc-vf-hook[data-state="pass"] .fc-sb-i { color: var(--ui-success); }
.fc-vf-hook[data-state="fail"] .fc-sb-i, .fc-vf-hook[data-state="fail"] .fc-vf-hook-dur { color: var(--fc-sb-danger-text); font-weight: 600; }
.fc-vf-hook[data-slow="true"] { background: color-mix(in srgb, var(--fc-sb-warn) 9%, transparent); }
.fc-vf-hook[data-slow="true"] .fc-sb-i, .fc-vf-hook[data-slow="true"] .fc-vf-hook-dur { color: var(--fc-sb-warn-text); font-weight: 600; }
.fc-vf-ck-held { margin-left: 17px; }
/* calm callouts inside a detail popover: borderless with a 2px left accent (red, amber when warn) */
.fc-sb-detail .fc-sb-callout { border: 0; border-left: 2px solid var(--dt-destructive); border-radius: 0 4px 4px 0; padding: 4px 7px; }
.fc-sb-detail .fc-sb-callout[data-tone="warn"] { border-left-color: var(--fc-sb-warn); }
.fc-sb-detail .fc-sb-callout[data-tone="muted"] { border-left-color: var(--fc-sb-settled); }
.fc-vf-why { margin: 0; font-size: 11px; line-height: 1.4; color: var(--ui-text-secondary); overflow-wrap: anywhere; }
.fc-vf-why b { font-weight: 600; color: var(--ui-text-primary); }
/* Merge Gate card: the Mechanical Verification check-group anatomy (header + pill over a CI | Reviews | Branch grid) */
.fc-vf-gate::before { top: calc(var(--vf-head-h) / 2); }
.fc-vf-gate .fc-vf-ck > .v { white-space: normal; overflow-wrap: anywhere; }
@container fc-sb (min-width: 266px) { .fc-vf-ck-grid[data-cols="2"] { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
/* gate cell / row states: none + unchecked (neutral); amber outdated (an earlier head), unknown (forge unreachable), warn (needs a human) */
.fc-vf-ck[data-state="none"] .fc-sb-i, .fc-vf-ck[data-state="none"] > .v, .fc-vf-ck[data-state="unchecked"] .fc-sb-i, .fc-vf-ck[data-state="unchecked"] > .v { color: var(--ui-text-tertiary); font-weight: 500; }
.fc-vf-ck[data-state="outdated"], .fc-vf-ck[data-state="unknown"], .fc-vf-ck[data-state="warn"] { background: color-mix(in srgb, var(--fc-sb-warn) 8%, transparent); }
.fc-vf-ck[data-state="outdated"] .fc-sb-i, .fc-vf-ck[data-state="outdated"] > .v,
.fc-vf-ck[data-state="unknown"] .fc-sb-i, .fc-vf-ck[data-state="unknown"] > .v,
.fc-vf-ck[data-state="warn"] .fc-sb-i, .fc-vf-ck[data-state="warn"] > .v { color: var(--fc-sb-warn-text); font-weight: 600; }
.fc-vf-ck-row[data-state="none"] .fc-sb-i, .fc-vf-ck-row[data-state="unchecked"] .fc-sb-i { color: var(--ui-text-tertiary); }
.fc-vf-ck-row[data-state="outdated"] .fc-sb-i, .fc-vf-ck-row[data-state="outdated"] .fc-vf-ck-row-val,
.fc-vf-ck-row[data-state="unknown"] .fc-sb-i, .fc-vf-ck-row[data-state="unknown"] .fc-vf-ck-row-val,
.fc-vf-ck-row[data-state="warn"] .fc-sb-i, .fc-vf-ck-row[data-state="warn"] .fc-vf-ck-row-val { color: var(--fc-sb-warn-text); font-weight: 600; }
.fc-vf-ck-row[data-state="pass"] .fc-vf-ck-row-val { color: var(--fc-sb-success-text); }
/* the CI check list inside the expanded CI row: the hook-row anatomy */
.fc-vf-ck-row > .fc-vf-ci-checks { margin-left: 13px; }
.fc-vf-hook[data-state="queued"] .fc-vf-hook-name, .fc-vf-hook[data-state="skipped"] .fc-vf-hook-name { color: var(--ui-text-tertiary); }
.fc-vf-hook-opt { flex: none; font-size: 10px; color: var(--ui-text-tertiary); }
/* AI checks held for CI: one row under the Code | Behavior grid that jumps to the Merge Gate (the one home of CI) */
.fc-vf-hold { width: 100%; display: flex; align-items: center; gap: 5px; min-width: 0; min-height: 24px; padding: 3px 8px; border: 0; border-top: 1px solid var(--ui-stroke-tertiary); border-radius: 0 0 5px 5px; background: color-mix(in srgb, var(--fc-sb-warn) 8%, transparent); color: var(--fc-sb-warn-text) !important; font-size: 10.5px; font-weight: 600; text-align: left; cursor: pointer; }
.fc-vf-hold[data-tone="bad"] { background: color-mix(in srgb, var(--dt-destructive) 8%, transparent); color: var(--fc-sb-danger-text) !important; }
.fc-vf-hold:hover { background: color-mix(in srgb, var(--fc-sb-warn) 15%, transparent); }
.fc-vf-hold[data-tone="bad"]:hover { background: color-mix(in srgb, var(--dt-destructive) 14%, transparent); }
.fc-vf-hold:focus-visible { outline: 2px solid var(--ui-accent); outline-offset: -2px; }
.fc-vf-hold .fc-sb-i { width: 10px; height: 10px; }
.fc-vf-hold-t { flex: 1 1 auto; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-vf-hold-go { flex: none; font-weight: 500; color: var(--ui-text-secondary); white-space: nowrap; }
.fc-vf-hold .fc-sb-chev { width: 10px; height: 10px; }
.fc-vf-verify:has(.fc-vf-hold) .fc-vf-vf-grid { border-radius: 0; }
/* freshness + Refresh in the Merge Gate detail footer; both swap labels in one grid cell so Checking… / Refreshing… never shift layout */
.fc-sb-detail-fresh { flex: none; font-size: 10.5px; color: var(--ui-text-tertiary); white-space: nowrap; font-variant-numeric: tabular-nums; }
.fc-sb-detail-fresh[data-tone="warn"] { color: var(--fc-sb-warn-text); font-weight: 600; }
.fc-sb-btn.fc-sb-refresh { height: 22px; min-width: 88px; justify-content: center; padding: 0 7px; font-size: 11px; color: var(--ui-text-secondary); }
.fc-sb-swap { display: inline-grid; }
.fc-sb-swap > span { grid-area: 1 / 1; }
.fc-sb-refresh-l > span { text-align: center; }
.fc-sb-swap > [aria-hidden="true"] { visibility: hidden; }
.fc-sb-btn.fc-sb-refresh:hover:not(:disabled) { color: var(--ui-text-primary); }
.fc-sb-btn.fc-sb-refresh:focus-visible { outline: 2px solid var(--ui-accent); outline-offset: 1px; }
.fc-sb .fc-sb-btn.fc-sb-refresh:disabled { opacity: 1; cursor: default; background: transparent; color: var(--ui-text-tertiary); border-style: dashed; }
.fc-sb-btn.fc-sb-refresh[aria-busy="true"] .fc-sb-ico { animation: fc-sb-rot 1s linear infinite; }
@media (prefers-reduced-motion: reduce) { .fc-sb-btn.fc-sb-refresh[aria-busy="true"] .fc-sb-ico { animation: none; } }

/* the one contextual detail popover, inline beneath its spine stage: an upward caret, an inset accent bar */
.fc-sb-detail { --fc-detail-edge: color-mix(in srgb, var(--fc-tone, var(--ui-stroke-primary, var(--ui-stroke-secondary))) 45%, var(--ui-stroke-primary, var(--ui-stroke-secondary))); position: relative; overflow: visible; margin-left: 16px; min-width: 0; display: flex; flex-direction: column; gap: 6px; padding: 7px 8px 7px 11px; border: 1px solid var(--fc-detail-edge); border-radius: 6px; --fc-detail-bg: linear-gradient(var(--ui-bg-card, transparent), var(--ui-bg-card, transparent)), var(--ui-bg-elevated, var(--ui-bg-sidebar)); background: var(--fc-detail-bg); font-size: 11.5px; }
.fc-vf > .fc-sb-detail { margin: 5px 0 1px; margin-left: 0; }
.fc-sb-detail[data-tone="wait"] { --fc-detail-edge: var(--ui-stroke-primary, var(--ui-stroke-secondary)); }
.fc-sb-detail::before { content: ""; position: absolute; left: 0; top: 4px; bottom: 4px; width: 2.5px; border-radius: 2px; background: transparent; }
.fc-sb-detail[data-tone="bad"]::before, .fc-sb-detail[data-tone="warn"]::before, .fc-sb-detail[data-tone="run"]::before, .fc-sb-detail[data-tone="ok"]::before { background: var(--fc-tone); }
.fc-sb-detail[data-tone="muted"]::before { background: var(--fc-sb-settled); }
.fc-sb-detail::after { content: ""; position: absolute; top: -5px; left: 20px; width: 8px; height: 8px; box-sizing: border-box; transform: rotate(45deg); background: var(--fc-detail-bg); border-left: 1px solid var(--fc-detail-edge); border-top: 1px solid var(--fc-detail-edge); clip-path: polygon(0 0, 100% 0, 100% 25%, 25% 100%, 0 100%); pointer-events: none; }
.fc-sb-detail[data-stage="code"]::after { left: calc(25% - 4px); }
.fc-sb-detail[data-stage="behavior"]::after { left: calc(75% - 4px); }
@container fc-sb (max-width: 265px) {
  .fc-sb-detail[data-stage="code"]::after, .fc-sb-detail[data-stage="behavior"]::after { left: 20px; }
}
.fc-sb-detail-h { display: flex; align-items: center; gap: 6px; min-width: 0; }
.fc-sb-detail-t { flex: 1; min-width: 0; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-sb-detail-h > .fc-sb-iconbtn { width: 20px; height: 20px; color: var(--ui-text-tertiary); }
.fc-sb-detail-b { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.fc-sb-detail-b > .fc-sb-card { padding: 4px 0; border-radius: 0; background: transparent; }
.fc-sb-detail-b > .fc-sb-card + .fc-sb-card { border-top: 1px solid var(--ui-stroke-tertiary); padding-top: 6px; }
.fc-sb-detail-b > .fc-sb-card[data-open="true"] { box-shadow: none; }
.fc-sb-detail-b > .fc-sb-hist .fc-sb-hist-list { margin-left: 4px; }
.fc-sb-detail-note { margin: 0; color: var(--ui-text-secondary); overflow-wrap: anywhere; }
.fc-sb-detail-f { display: flex; flex-wrap: wrap; align-items: center; justify-content: flex-end; gap: 4px 8px; min-width: 0; overflow-wrap: anywhere; }
.fc-sb-detail-f > .fc-sb-pr { margin-right: auto; }
.fc-sb-detail-sha { flex: none; font-size: 10.5px; color: var(--ui-text-tertiary); white-space: nowrap; }
.fc-sb-detail-sha code { font-family: var(--dt-font-mono); font-size: 10.5px; color: var(--ui-text-secondary); }
/* the flat inline panel footer: one hairline, no nested box */
.fc-sb-panel-foot { display: flex; flex-direction: column; gap: 4px; min-width: 0; margin-top: 2px; padding-top: 6px; border: 0; border-top: 1px solid var(--ui-stroke-tertiary); font-size: 11px; color: var(--ui-text-secondary); }
.fc-sb-panel-foot-row { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 4px 6px; min-width: 0; }
.fc-sb-panel-foot-l { flex: 1 1 auto; min-width: 0; display: inline-flex; align-items: center; gap: 5px; color: var(--ui-text-secondary); }
.fc-sb-panel-foot-l[data-tone="warn"], .fc-sb-panel-foot-l[data-tone="reject"] { color: var(--fc-sb-warn-text); font-weight: 600; }
.fc-sb-panel-foot-sum { min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.fc-sb-panel-foot-acts { flex: none; display: inline-flex; flex-wrap: wrap; align-items: center; gap: 4px; min-width: 0; }
.fc-sb-panel-foot-acts > .fc-sb-btn { height: 22px; font-size: 11px; }
.fc-sb-fulllog { font-size: 11px; text-decoration: none; }
.fc-sb-quote-above { color: var(--ui-text-tertiary); }
.fc-sb-spot-ph { flex: none; font-size: 10.5px; color: var(--ui-text-tertiary); }

/* spotlight cards and the publish CTA */
.fc-sb-dot[data-status="running"] { background: transparent; box-shadow: none; border: 1.5px solid var(--ui-accent); border-right-color: transparent; animation: fc-sb-rot 0.8s linear infinite; }
.fc-sb-dot[data-status="running"][data-calm="true"] { animation: none; border: 0; background: var(--fc-sb-run); box-shadow: none; }
.fc-sb-dot[data-status="superseded"] { background: transparent; box-shadow: inset 0 0 0 1.3px var(--ui-text-tertiary); }
.fc-sb-tag[data-tone="run"] { background: color-mix(in srgb, var(--ui-accent) 14%, transparent); color: var(--fc-sb-accent-text); }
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
  .fc-sb .fc-sb-dot[data-status="running"] { animation: none; border-right-color: var(--ui-accent); border-style: dotted; }
  .fc-sb .fc-sb-chev { transition: none; }
  .fc-sb .fc-mtx > i { animation: none; opacity: 0.85; }
}
/* Shared primary CTA (DESIGN.md): solid accent fill + on-accent text when enabled; muted neutral (no accent tint) when disabled. Last in the sheet so it outranks descendant .fc-btn colour resets. */
.fc-btn.fc-btn--primary { background: var(--ui-accent); border-color: var(--ui-accent); color: var(--ui-on-accent, var(--ui-bg-chrome)); font-weight: 600; }
.fc-btn.fc-btn--primary:hover:not(:disabled) { background: color-mix(in srgb, var(--ui-accent) 88%, var(--ui-base, var(--ui-text-primary))); border-color: color-mix(in srgb, var(--ui-accent) 88%, var(--ui-base, var(--ui-text-primary))); }
.fc-btn.fc-btn--primary:active:not(:disabled) { background: color-mix(in srgb, var(--ui-accent) 78%, var(--ui-bg-chrome)); }
.fc-btn.fc-btn--primary:disabled { opacity: 1; cursor: default; background: color-mix(in srgb, var(--ui-text-primary) 7%, transparent); border-color: color-mix(in srgb, var(--ui-text-primary) 16%, transparent); color: var(--ui-text-tertiary); }
/* Sidebar primary CTA (Publish PR): the same solid accent fill / accent-free disabled state as .fc-btn--primary. */
.fc-sb .fc-sb-btn.fc-sb-btn--primary { background: var(--ui-accent); border-color: var(--ui-accent); color: var(--ui-on-accent, var(--ui-bg-chrome)); font-weight: 600; }
.fc-sb .fc-sb-btn.fc-sb-btn--primary:hover:not(:disabled) { background: color-mix(in srgb, var(--ui-accent) 88%, var(--ui-base, var(--ui-text-primary))); border-color: color-mix(in srgb, var(--ui-accent) 88%, var(--ui-base, var(--ui-text-primary))); }
.fc-sb .fc-sb-btn.fc-sb-btn--primary:active:not(:disabled) { background: color-mix(in srgb, var(--ui-accent) 78%, var(--ui-bg-chrome)); }
.fc-sb .fc-sb-btn.fc-sb-btn--primary:disabled { opacity: 1; cursor: default; background: color-mix(in srgb, var(--ui-text-primary) 7%, transparent); border-color: color-mix(in srgb, var(--ui-text-primary) 16%, transparent); color: var(--ui-text-tertiary); }
/* Unit 5 (DESIGN.md Overview, Settings, Modals): host tokens, transparent, currentColor and color-mix only. */
.fc-dur-sec { max-width: 680px; }
.fc-dur-head { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 4px 12px; margin-bottom: 10px; }
.fc-dur-head h2 { margin: 0; }
.fc-sec-meta { font-size: 11.5px; color: var(--ui-text-secondary); font-variant-numeric: tabular-nums; }
.fc-durations th:first-child, .fc-durations td:first-child { width: 36%; }
.fc-link { display: inline-flex; align-items: baseline; gap: 2px; border: 0; background: transparent; padding: 0; margin: 0; font: inherit; font-weight: 600; color: var(--fc-info-text); cursor: pointer; text-decoration: underline; text-decoration-color: color-mix(in srgb, currentColor 40%, transparent); text-underline-offset: 2px; }
.fc-link:hover { text-decoration-color: currentColor; }
.fc-link:focus-visible { outline: 2px solid var(--ui-accent); outline-offset: 1px; border-radius: 2px; }
.fc-ext-cue { margin-left: 3px; font-size: 0.95em; }
.fc-link .fc-ext-cue { margin-left: 1px; }
.fc-sha { display: inline-flex; align-items: stretch; height: 22px; box-sizing: border-box; max-width: 100%; border: 1px solid var(--ui-stroke-secondary); border-radius: 6px; overflow: hidden; background: var(--ui-chat-surface-background); }
.fc-sha code { display: inline-flex; align-items: center; padding: 0 8px; font-family: var(--dt-font-mono); font-size: 11.5px; color: var(--ui-text-primary); }
.fc-sha-copy { display: inline-flex; align-items: center; gap: 4px; margin: 0; padding: 0 8px; border: 0; border-left: 1px solid var(--ui-stroke-secondary); border-radius: 0; background: transparent; color: var(--ui-text-secondary); font: inherit; font-size: 11px; cursor: pointer; }
.fc-sha-copy:hover { background: var(--ui-row-hover-background); color: var(--ui-text-primary); }
.fc-sha-copy:focus-visible { outline: 2px solid var(--ui-accent); outline-offset: -2px; }
.fc-sha-copy[data-tone="ok"] { color: var(--fc-ok-text); }
.fc-m-shield span { text-wrap: pretty; }
/* Opt-in summaries (factonio_summary): Settings Off pill, attention-only collapsed subtitles, plain-English callouts, raw diagnostics, human workstream names. Host tokens only. */
.fc-model-off { display: inline-flex; align-items: center; gap: 5px; height: 20px; padding: 0 7px; border-radius: 999px; border: 1px dashed var(--ui-stroke-secondary); color: var(--ui-text-secondary); font-family: var(--dt-font-sans); font-size: 11px; line-height: 1; white-space: nowrap; }
.fc-sb-attn-sub { margin: 0 8px 6px 22px; padding: 1px 0 1px 8px; font-family: var(--dt-font-sans); font-size: 11px; line-height: 1.35; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; cursor: pointer; border-left: 2px solid color-mix(in srgb, var(--dt-destructive) 58%, transparent); color: var(--fc-sb-danger-text); }
.fc-sb-attn-sub[data-tone="warn"] { border-left-color: color-mix(in srgb, var(--fc-sb-warn) 65%, transparent); color: var(--fc-sb-warn-text); }
.fc-sb-attn-sub:hover { background: var(--ui-row-hover-background); border-radius: 0 4px 4px 0; }
.fc-sb-unit > .fc-sb-attn-sub { margin: 0 6px 5px 22px; }
.fc-sb-co-head { font-weight: 600; color: var(--ui-text-primary); }
.fc-sb-co-detail { font-weight: 400; color: var(--ui-text-secondary); }
.fc-sb-raw { width: 100%; margin-top: 2px; padding-top: 5px; border-top: 1px dashed var(--ui-stroke-tertiary); }
.fc-sb-raw-sum { list-style: none; display: inline-flex; align-items: center; gap: 5px; padding: 2px 4px; margin-left: -4px; border-radius: 4px; font-size: 11px; font-weight: 500; color: var(--ui-text-secondary); cursor: pointer; }
.fc-sb-raw-sum::-webkit-details-marker { display: none; }
.fc-sb-raw-sum:hover { background: var(--ui-row-hover-background); color: var(--ui-text-primary); }
.fc-sb-raw-sum:focus-visible { outline: 2px solid var(--ui-accent); outline-offset: 1px; }
.fc-sb-raw[open] > .fc-sb-raw-sum .fc-sb-chev { transform: rotate(90deg); }
.fc-sb-raw-dl { margin: 5px 0 0; padding: 6px 8px; border-radius: 5px; background: var(--ui-row-hover-background); display: flex; flex-direction: column; gap: 6px; }
.fc-sb-raw-dl > dt { font-size: 10px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em; color: var(--ui-text-tertiary); }
.fc-sb-raw-dl > dd { margin: 1px 0 0; font-family: var(--dt-font-mono); font-size: 10.5px; line-height: 1.4; color: var(--ui-text-secondary); overflow-wrap: anywhere; white-space: pre-wrap; }
.fc-chip[data-ev="workstream"][data-human-name="true"] { font-family: var(--dt-font-sans); color: var(--ui-text-primary); max-width: 280px; }
.fc-chip[data-human-name="true"] > .fc-chip-k { flex: none; }
.fc-chip-t { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

/* ===================================================================================================
   v2 design system (prefix fc2-). Host theme tokens + color-mix only. Type scale 11/12/13/15/18, 24px
   targets, shape glyphs that survive forced colours. Each surface appends only inside its own
   "fc2:<surface>" section so parallel Units touch disjoint hunks; v1 (fc-) rules above stay until cutover.
   =================================================================================================== */

/* == fc2:base == */
.fc2-page, .fc2-beacon-wrap, .fc2-root {
  --fc2-t11: 11px; --fc2-t12: 12px; --fc2-t13: 13px; --fc2-t15: 15px; --fc2-t18: 18px;
  --fc2-r1: 4px; --fc2-r2: 6px; --fc2-r3: 10px;
  --fc2-ease: cubic-bezier(.23, 1, .32, 1); --fc2-dur: 160ms;
  --fc2-fg-0: var(--ui-text-primary); --fc2-fg-1: var(--ui-text-secondary); --fc2-fg-2: var(--ui-text-tertiary);
  --fc2-bg-1: var(--ui-bg-elevated, transparent); --fc2-bg-2: var(--ui-row-hover-background); --fc2-sel: var(--ui-row-active-background);
  --fc2-line: var(--ui-stroke-secondary); --fc2-line-2: var(--ui-stroke-primary); --fc2-focus: var(--ui-accent);
  --fc2-ok: var(--ui-success);
  --fc2-bad: var(--dt-destructive);
  --fc2-warn: var(--ui-warning, var(--ui-yellow, color-mix(in srgb, var(--dt-destructive) 55%, var(--ui-success))));
  --fc2-info: var(--ui-info, var(--ui-accent));
  --fc2-muted: var(--ui-text-secondary);
  --fc2-tone: var(--fc2-muted);
}
:is(.fc2-badge, .fc2-tone, .fc2-spine-step, .fc2-note)[data-tone="ok"] { --fc2-tone: var(--fc2-ok); }
:is(.fc2-badge, .fc2-tone, .fc2-spine-step, .fc2-note)[data-tone="bad"] { --fc2-tone: var(--fc2-bad); }
:is(.fc2-badge, .fc2-tone, .fc2-spine-step, .fc2-note)[data-tone="warn"] { --fc2-tone: var(--fc2-warn); }
:is(.fc2-badge, .fc2-tone, .fc2-spine-step, .fc2-note)[data-tone="info"] { --fc2-tone: var(--fc2-info); }
:is(.fc2-badge, .fc2-tone, .fc2-spine-step, .fc2-note)[data-tone="muted"] { --fc2-tone: var(--fc2-muted); }
.fc2-tone, .fc2-spine-step { display: inline-flex; align-items: center; color: color-mix(in srgb, var(--fc2-tone) 82%, var(--fc2-fg-0)); }
.fc2-sr-only { position: absolute; width: 1px; height: 1px; margin: -1px; padding: 0; overflow: hidden; clip-path: inset(50%); white-space: nowrap; border: 0; }
.fc2-mono, .fc2-cmd code { font-family: var(--dt-font-mono, ui-monospace, monospace); font-size: var(--fc2-t12); font-variant-ligatures: none; }
.fc2-g { width: 11px; height: 11px; flex: none; fill: currentColor; overflow: visible; }
.fc2-g .fc2-g-s { fill: none; stroke: currentColor; stroke-width: 1.6; stroke-linecap: round; }
.fc2-rs rect { opacity: .25; animation: fc2-rs 1.26s linear infinite; }
.fc2-rs rect:nth-child(2) { animation-delay: .14s; } .fc2-rs rect:nth-child(3) { animation-delay: .28s; } .fc2-rs rect:nth-child(4) { animation-delay: .42s; }
.fc2-rs rect:nth-child(5) { animation-delay: .56s; } .fc2-rs rect:nth-child(6) { animation-delay: .7s; } .fc2-rs rect:nth-child(7) { animation-delay: .84s; }
.fc2-rs rect:nth-child(8) { animation-delay: .98s; } .fc2-rs rect:nth-child(9) { animation-delay: 1.12s; }
@keyframes fc2-rs { 0% { opacity: 1; } 35%, 100% { opacity: .25; } }
.fc2-chev { width: 14px; height: 14px; flex: none; fill: none; stroke: currentColor; stroke-width: 1.5; stroke-linecap: round; stroke-linejoin: round; transition: transform var(--fc2-dur) var(--fc2-ease); }
[aria-expanded="true"] > .fc2-chev { transform: rotate(90deg); }
.fc2-badge { display: inline-flex; align-items: center; gap: 4px; height: 20px; padding: 0 6px; flex: none; border: 1px solid color-mix(in srgb, var(--fc2-tone) 40%, transparent); border-radius: var(--fc2-r1); background: color-mix(in srgb, var(--fc2-tone) 12%, transparent); color: color-mix(in srgb, var(--fc2-tone) 82%, var(--fc2-fg-0)); font-size: var(--fc2-t11); font-weight: 500; line-height: 16px; white-space: nowrap; }
.fc2-badge--md { height: 24px; padding: 0 8px; font-size: var(--fc2-t12); }
.fc2-spine { display: inline-flex; align-items: center; gap: 3px; flex: none; }
.fc2-btn { display: inline-flex; align-items: center; justify-content: center; gap: 6px; min-height: 28px; min-width: 28px; padding: 3px 10px; flex: none; border: 1px solid var(--fc2-line-2); border-radius: var(--fc2-r2); background: var(--fc2-bg-1); color: var(--fc2-fg-0); font: inherit; font-size: var(--fc2-t13); font-weight: 500; line-height: 20px; white-space: nowrap; cursor: pointer; user-select: none; transition: background-color var(--fc2-dur) var(--fc2-ease), border-color var(--fc2-dur) var(--fc2-ease); }
.fc2-btn:hover:not(:disabled) { background: var(--fc2-bg-2); }
.fc2-btn:disabled { opacity: .55; cursor: default; }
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
.fc2-act { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; min-width: 0; }
.fc2-confirm { gap: 10px; padding: 10px 12px; border: 1px solid var(--fc2-line-2); border-radius: var(--fc2-r2); background: var(--fc2-bg-1); }
.fc2-act-row { display: flex; flex-wrap: wrap; gap: 8px; }
.fc2-act-consequence { margin: 0; color: var(--fc2-fg-0); }
.fc2-act-reason { margin: 0; font-size: var(--fc2-t12); line-height: 16px; color: var(--fc2-fg-1); }

/* == fc2:shell == */
.fc2-wrap { max-width: 1048px; margin: 0 auto; padding: 20px 28px 48px; container-type: inline-size; }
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
@container (max-width: 640px) { .fc2-wrap { padding: 16px 16px 40px; } }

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
.fc2-pop .fc2-state { padding: 16px 8px; }

/* == fc2:inbox == */
.fc2-view-head { margin: 8px 0 16px; }
.fc2-view-title { margin: 0; font-size: var(--fc2-t15); font-weight: 600; line-height: 20px; text-wrap: balance; }
.fc2-link { display: inline-flex; align-items: center; min-height: 24px; padding: 0; border: 0; background: none; color: var(--ui-accent, var(--fc2-fg-0)); font: inherit; font-weight: 500; text-align: left; text-decoration: underline; text-decoration-color: color-mix(in srgb, currentColor 40%, transparent); text-underline-offset: 3px; cursor: pointer; }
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
.fc2-item-ctx { font-size: var(--fc2-t12); line-height: 16px; color: var(--fc2-fg-2); }
.fc2-item-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; padding: 0 8px 6px 37px; }
.fc2-item-act { display: flex; flex-direction: column; align-items: flex-end; gap: 6px; max-width: 400px; padding: 6px 8px; }
.fc2-item-body { display: flex; flex-direction: column; gap: 12px; margin: 4px 4px 0; padding: 12px 8px 8px 33px; border-top: 1px solid var(--fc2-line); font-size: var(--fc2-t13); }
.fc2-item-context { margin: 0; color: var(--fc2-fg-1); text-wrap: pretty; }
.fc2-reply { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
.fc2-reply > p { margin: 0; }
.fc2-links { display: flex; flex-wrap: wrap; gap: 4px 16px; }
@container (max-width: 640px) {
  .fc2-item-main { grid-template-columns: minmax(0, 1fr); }
  .fc2-item-act { align-items: flex-start; max-width: none; padding-left: 37px; }
}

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
.fc2-units { display: flex; flex-direction: column; margin: 0; padding: 0; list-style: none; }
.fc2-unit-row { display: flex; align-items: center; gap: 10px; width: 100%; min-height: 32px; padding: 4px 8px; border: 0; border-top: 1px solid var(--fc2-line); background: none; color: inherit; font: inherit; font-size: var(--fc2-t13); text-align: left; cursor: pointer; transition: background-color var(--fc2-dur) var(--fc2-ease); }
.fc2-unit-row:hover { background: var(--fc2-bg-2); }
.fc2-unit-row:focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: -2px; }
.fc2-unit-title { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fc2-unit-state { flex: none; font-size: var(--fc2-t12); color: var(--fc2-fg-2); }
.fc2-more { align-self: center; margin-top: 4px; }

/* == fc2:inspector == */
.fc2-bc { display: flex; flex-wrap: wrap; align-items: center; gap: 2px 6px; margin-bottom: 8px; font-size: var(--fc2-t12); line-height: 16px; color: var(--fc2-fg-2); }
.fc2-bc .fc2-link { font-weight: 400; }
.fc2-insp-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; margin-top: 6px; }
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
.fc2-cells { display: flex; flex-wrap: wrap; gap: 6px; }
.fc2-round { display: flex; flex-direction: column; gap: 6px; }
.fc2-round-head { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }
.fc2-round-name { font-weight: 600; }
.fc2-card { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; min-height: 28px; padding: 2px 8px; border-left: 2px solid var(--fc2-line); }
.fc2-card-status { min-width: 56px; font-size: var(--fc2-t12); color: var(--fc2-fg-2); }
.fc2-card-title { flex: 1 1 200px; min-width: 0; }
.fc2-timer { font-size: var(--fc2-t12); font-variant-numeric: tabular-nums; color: var(--fc2-fg-1); }
.fc2-timer[data-live="true"] { color: color-mix(in srgb, var(--fc2-info) 70%, var(--fc2-fg-0)); }
.fc2-recap { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; padding: 12px 16px; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); }
.fc2-recap-text { flex: 1 1 240px; min-width: 0; color: var(--fc2-fg-1); }
.fc2-decision { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; min-height: 28px; }
.fc2-decision-label { font-weight: 500; }
.fc2-decision-why { flex: 1 1 100%; color: var(--fc2-fg-1); }
.fc2-actbar { position: sticky; bottom: 0; z-index: 3; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px 16px; margin-top: 24px; padding: 10px 16px; border: 1px solid var(--fc2-line-2); border-radius: var(--fc2-r3) var(--fc2-r3) 0 0; background: var(--ui-chat-surface-background, var(--fc2-bg-2)); box-shadow: 0 -4px 12px color-mix(in srgb, var(--fc2-fg-0) 8%, transparent); }
.fc2-actbar-text { flex: 1 1 240px; min-width: 0; margin: 0; font-size: var(--fc2-t13); text-wrap: pretty; }
@container (max-width: 640px) {
  .fc2-stepper { grid-auto-flow: row; }
  .fc2-step { border-left: 0; border-top: 1px solid var(--fc2-line); min-height: 44px; }
  .fc2-step:first-child { border-top: 0; }
  .fc2-check { grid-template-columns: auto minmax(0, 1fr); }
}
@media (forced-colors: active) {
  .fc2-step[aria-selected="true"] { outline: 2px solid Highlight; outline-offset: -2px; }
  .fc2-item, .fc2-ws, .fc2-stepper, .fc2-stage-panel, .fc2-recap, .fc2-actbar, .fc2-chip { border-color: CanvasText; }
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
@container (max-width: 720px) {
  .fc2-led-main { grid-template-columns: 44px minmax(0, 1fr) auto; }
  .fc2-led-actor, .fc2-led-repo { display: none; }
  .fc2-led-detail { padding-left: 12px; }
}
@media (prefers-reduced-motion: reduce) { .fc2-led-row[data-flash="true"] { animation: none; background: var(--fc2-sel); } }
@media (forced-colors: active) { .fc2-led-row[data-flash="true"] { outline: 2px solid Highlight; outline-offset: -2px; } }

/* == fc2:insights == */
.fc2-ins { display: flex; flex-direction: column; gap: 16px; }
.fc2-ins-head { display: flex; flex-direction: column; gap: 2px; }
.fc2-ins-title { margin: 0; font-size: var(--fc2-t15); font-weight: 600; line-height: 20px; }
.fc2-ins-h { margin: 0; font-size: var(--fc2-t13); font-weight: 600; line-height: 20px; }
.fc2-ins-routing { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 16px; padding: 12px 16px; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); }
.fc2-ins-routing .fc2-content, .fc2-ins-routing .fc2-state { padding: 0; text-align: left; }
.fc2-ins-routing-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 16px; font-size: var(--fc2-t13); }
.fc2-ins-routing-row > span { display: inline-flex; align-items: center; gap: 6px; }
.fc2-ins-scope { display: flex; flex-direction: column; gap: 12px; padding: 16px; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); }
.fc2-ins-scope > .fc2-content { display: flex; flex-direction: column; gap: 16px; }
.fc2-ins-scope-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
.fc2-ins-scope-head .fc2-ins-h { flex: 1 1 auto; }
.fc2-ins-tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; }
.fc2-ins-tile { display: flex; flex-direction: column; gap: 4px; min-width: 0; padding: 12px 14px 10px; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); }
.fc2-ins-tile-h { margin: 0; color: var(--fc2-fg-1); font-size: var(--fc2-t12); font-weight: 500; line-height: 16px; }
.fc2-ins-val { margin: 0; font-size: var(--fc2-t18); font-weight: 600; line-height: 24px; letter-spacing: -.012em; font-variant-numeric: tabular-nums; }
.fc2-ins-delta, .fc2-ins-frac { margin: 0; font-size: var(--fc2-t11); line-height: 16px; font-variant-numeric: tabular-nums; }
.fc2-ins-spark { display: block; width: 100%; height: 52px; margin-top: 4px; color: var(--fc2-fg-0); overflow: visible; }
.fc2-ins-base { stroke: var(--fc2-line); stroke-width: 1; vector-effect: non-scaling-stroke; }
.fc2-ins-line { fill: none; stroke: currentColor; stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; vector-effect: non-scaling-stroke; }
.fc2-ins-dot { fill: currentColor; }
.fc2-ins-sec { display: flex; flex-direction: column; align-items: flex-start; gap: 8px; }
.fc2-ins-sec > div { align-self: stretch; overflow-x: auto; }
.fc2-ins-table { width: 100%; border-collapse: collapse; font-size: var(--fc2-t12); line-height: 16px; }
.fc2-ins-table th, .fc2-ins-table td { padding: 6px 10px; border-bottom: 1px solid var(--fc2-line); text-align: left; white-space: nowrap; }
.fc2-ins-table thead th { color: var(--fc2-fg-2); font-weight: 500; }
.fc2-ins-table tbody th { font-weight: 500; }
.fc2-ins-table .fc2-num { text-align: right; font-variant-numeric: tabular-nums; }
@media (forced-colors: active) { .fc2-ins-tile, .fc2-ins-routing, .fc2-ins-scope { border-color: CanvasText; } .fc2-ins-line { stroke: CanvasText; } .fc2-ins-dot { fill: CanvasText; } }

/* == fc2:repos == */
.fc2-repos-tab { display: flex; flex-direction: column; gap: 16px; padding-top: 12px; font-size: var(--fc2-t13); color: var(--fc2-fg-0); }
.fc2-repos-nav { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; }
.fc2-repos-tab .fc2-sub { margin: 0; }
.fc2-repos { display: flex; flex-direction: column; gap: 12px; }
.fc2-repos > .fc2-content { display: flex; flex-direction: column; gap: 12px; }
.fc2-repos-tab .fc2-link { display: inline; padding: 0; border: 0; background: none; color: var(--fc2-info); font: inherit; text-decoration: underline; text-underline-offset: 3px; cursor: pointer; }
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
.fc2-pol-v[data-source="repo"] .fc2-pol-src { color: color-mix(in srgb, var(--fc2-info) 70%, var(--fc2-fg-0)); }
.fc2-repos-tab .fc2-drawer { display: flex; flex-direction: column; gap: 12px; margin: 0; padding: 12px 16px; border: 0; border-top: 1px solid var(--fc2-line); }
.fc2-repos-tab .fc2-drawer-head { display: flex; align-items: center; gap: 8px; }
.fc2-repos-tab .fc2-drawer-t { flex: 1; margin: 0; font-size: var(--fc2-t13); font-weight: 600; }
.fc2-repos-tab .fc2-drawer-sub { margin: 0 0 4px; font-size: var(--fc2-t12); font-weight: 500; color: var(--fc2-fg-1); }
.fc2-repos-tab .fc2-drawer .fc2-note { display: flex; align-items: center; gap: 6px; margin: 0; }
.fc2-repos-tab .fc2-note[data-tone="warn"] { border-color: color-mix(in srgb, var(--fc2-tone) 45%, transparent); background: color-mix(in srgb, var(--fc2-tone) 10%, transparent); color: var(--fc2-fg-0); }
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
.fc2-policy > .fc2-content { display: flex; flex-direction: column; gap: 12px; }
.fc2-policy-lead { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
.fc2-policy-lead .fc2-sub { flex: 1; }
.fc2-repos-tab .fc2-card { display: flex; flex-direction: column; gap: 10px; padding: 12px 16px; }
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
@container (max-width: 640px) { .fc2-repo-head, .fc2-pol, .fc2-repos-tab .fc2-drawer { padding-left: 12px; padding-right: 12px; } }

/* == fc2:settings == */
.fc2-settings { max-width: 640px; color: var(--fc2-fg-0); font-size: var(--fc2-t13); }
.fc2-settings-card { display: flex; flex-direction: column; align-items: flex-start; gap: 10px; padding: 16px; border: 1px solid var(--fc2-line); border-radius: var(--fc2-r3); background: var(--fc2-bg-1); }
.fc2-settings .fc2-card-t { margin: 0; font-size: var(--fc2-t15); font-weight: 600; line-height: 20px; }
.fc2-settings .fc2-sub { margin: 0; font-size: var(--fc2-t13); line-height: 20px; color: var(--fc2-fg-1); }
.fc2-settings a.fc2-btn, .fc2-repos-tab a.fc2-btn { text-decoration: none; }

/* == fc2:rail == */
.fc2-nav-link { display: inline-flex; align-items: center; gap: 4px; min-height: 24px; color: var(--ui-accent); font-size: var(--fc2-t12); font-weight: 500; text-decoration: none; }
.fc2-nav-link:hover { text-decoration: underline; }
.fc2-nav-arrow { width: 12px; height: 12px; flex: none; fill: none; stroke: currentColor; stroke-width: 1.5; stroke-linecap: round; stroke-linejoin: round; }
.fc2-nav-row { display: flex; align-items: center; gap: 8px; min-width: 0; min-height: 32px; padding: 4px 8px; border-radius: var(--fc2-r2); color: var(--fc2-fg-0); font-size: var(--fc2-t13); text-decoration: none; transition: background-color var(--fc2-dur) var(--fc2-ease); }
.fc2-nav-row:hover { background: var(--fc2-bg-2); }
.fc2-nav-row > .fc2-nav-arrow { margin-left: auto; color: var(--fc2-fg-2); }
.fc2-nav-title { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
:is(.fc2-rail, .fc2-pop, .fc2-yt) a.fc2-btn { text-decoration: none; align-self: flex-start; }
:is(.fc2-nav-link, .fc2-nav-row, .fc2-urow, .fc2-rws-toggle, .fc2-rws-fold, .fc2-rws-menu-item):focus-visible { outline: 2px solid var(--fc2-focus); outline-offset: -2px; }
.fc2-rail { height: 100%; overflow: auto; color: var(--fc2-fg-0); font-size: var(--fc2-t13); line-height: 20px; }
.fc2-rail-head { position: sticky; top: 0; z-index: 2; display: flex; flex-direction: column; gap: 8px; padding: 10px 12px; border-bottom: 1px solid var(--fc2-line); background: var(--ui-bg-sidebar, var(--ui-chat-surface-background)); }
.fc2-rail-title { display: flex; align-items: center; gap: 6px; min-width: 0; }
.fc2-rail-h { margin: 0; font-size: var(--fc2-t15); font-weight: 600; line-height: 20px; }
.fc2-rail-session { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--fc2-fg-2); font-size: var(--fc2-t12); }
.fc2-rail-all { flex: none; }
.fc2-rail-body { display: grid; grid-template-columns: minmax(0, 1fr); }
.fc2-rail[data-wide="true"] .fc2-rail-body { grid-template-columns: minmax(0, 264px) minmax(0, 1fr); }
.fc2-rail-list { min-width: 0; padding: 8px 4px 24px; }
.fc2-rail-calm { margin: 0 4px 8px; padding: 8px 12px; color: var(--fc2-fg-1); }
.fc2-rail-more { margin: 4px 12px; }
.fc2-rail .fc2-state { padding: 24px 12px; }
.fc2-needs { margin: 0 4px 8px; padding: 4px; border: 1px solid color-mix(in srgb, var(--fc2-warn) 40%, transparent); border-radius: var(--fc2-r3); background: color-mix(in srgb, var(--fc2-warn) 8%, transparent); }
.fc2-needs-h { margin: 0; padding: 4px 8px 2px; color: color-mix(in srgb, var(--fc2-warn) 72%, var(--fc2-fg-0)); font-size: var(--fc2-t12); font-weight: 600; line-height: 16px; }
.fc2-needs-list { margin: 0; padding: 0; list-style: none; }
.fc2-needs-more { padding: 2px 8px; }
.fc2-rws { padding: 2px 0; }
.fc2-rws + .fc2-rws { margin-top: 4px; padding-top: 6px; border-top: 1px solid var(--fc2-line); }
.fc2-rws-head { display: flex; align-items: flex-start; gap: 2px; padding: 0 4px; }
.fc2-rws-title { flex: 1 1 auto; min-width: 0; margin: 0; font-size: var(--fc2-t13); }
.fc2-rws-toggle { display: flex; align-items: flex-start; gap: 6px; width: 100%; min-height: 28px; padding: 4px; border: 0; border-radius: var(--fc2-r2); background: none; color: var(--fc2-fg-0); font: inherit; font-weight: 600; line-height: 20px; text-align: left; cursor: pointer; }
.fc2-rws-toggle:hover { background: var(--fc2-bg-2); }
.fc2-rws-toggle > .fc2-chev { margin-top: 3px; color: var(--fc2-fg-2); }
.fc2-rws-name { min-width: 0; overflow-wrap: anywhere; }
.fc2-rws-menu-wrap { position: relative; display: flex; flex-direction: column; align-items: flex-end; flex: none; }
.fc2-rws-menu-wrap:has(> .fc2-rws-confirm) { flex: 1 1 100%; }
.fc2-rws-menu-btn { min-width: 28px; padding: 1px 4px; color: var(--fc2-fg-2); }
.fc2-rws-menu { position: absolute; top: 28px; right: 0; z-index: 5; display: flex; flex-direction: column; min-width: 200px; padding: 4px; border: 1px solid var(--fc2-line-2); border-radius: var(--fc2-r3); background: var(--ui-bg-elevated, var(--ui-chat-surface-background)); box-shadow: 0 4px 12px light-dark(color-mix(in srgb, var(--ui-text-primary) 14%, transparent), color-mix(in srgb, var(--ui-bg-sidebar, var(--ui-bg-chrome)) 42%, transparent)); }
.fc2-rws-menu-item { min-height: 28px; padding: 4px 8px; border: 0; border-radius: var(--fc2-r2); background: none; color: var(--fc2-fg-0); font: inherit; font-size: var(--fc2-t13); text-align: left; cursor: pointer; }
.fc2-rws-menu-item:hover { background: var(--fc2-bg-2); }
.fc2-rws-head:has(.fc2-rws-confirm) { flex-wrap: wrap; }
.fc2-rws-confirm { align-self: stretch; margin: 4px 0; font-size: var(--fc2-t12); line-height: 16px; }
.fc2-rws-sum { margin: 0; padding: 0 8px 4px 34px; color: var(--fc2-fg-2); font-size: var(--fc2-t12); line-height: 16px; }
.fc2-frame { display: flex; flex-wrap: wrap; gap: 0 6px; margin: 0; padding: 0 8px 4px 34px; list-style: none; color: var(--fc2-fg-2); font-size: var(--fc2-t12); line-height: 16px; }
.fc2-frame li + li::before { content: "\\2192"; margin-right: 6px; }
.fc2-rws-fold { display: flex; align-items: center; gap: 6px; width: calc(100% - 8px); min-height: 28px; margin: 0 4px; padding: 4px 8px; border: 0; border-radius: var(--fc2-r2); background: none; color: var(--fc2-fg-2); font: inherit; font-size: var(--fc2-t12); text-align: left; cursor: pointer; }
.fc2-rws-fold:hover { background: var(--fc2-bg-2); }
.fc2-rws-units { margin: 0; padding: 0 4px; list-style: none; }
.fc2-urow { display: flex; align-items: center; gap: 8px; width: 100%; min-width: 0; min-height: 32px; padding: 4px 8px; border: 0; border-radius: var(--fc2-r2); background: none; color: var(--fc2-fg-0); font: inherit; font-size: var(--fc2-t13); text-align: left; cursor: pointer; transition: background-color var(--fc2-dur) var(--fc2-ease); }
.fc2-urow:hover { background: var(--fc2-bg-2); }
.fc2-urow[aria-current="true"] { background: var(--fc2-sel); }
.fc2-urow-title { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fc2-urow-run { display: inline-flex; align-items: center; gap: 6px; flex: none; }
.fc2-urow-time, .fc2-urow-muted { flex: none; color: var(--fc2-fg-2); font-size: var(--fc2-t12); font-variant-numeric: tabular-nums; }
.fc2-rd { position: sticky; top: 0; display: flex; flex-direction: column; gap: 12px; min-width: 0; padding: 12px 16px; border-left: 1px solid var(--fc2-line); }
.fc2-rd-head { display: flex; flex-direction: column; gap: 2px; }
.fc2-rd-ws { margin: 0; color: var(--fc2-fg-2); font-size: var(--fc2-t12); line-height: 16px; }
.fc2-rd-title { margin: 0; font-size: var(--fc2-t15); font-weight: 600; line-height: 20px; overflow-wrap: anywhere; }
.fc2-rd-stages { margin: 0; padding: 0; list-style: none; }
.fc2-rd-stages li { display: flex; align-items: center; gap: 8px; min-height: 28px; border-bottom: 1px solid var(--fc2-line); }
.fc2-rd-stages li:last-child { border-bottom: 0; }
.fc2-rd-label { flex: 1 1 auto; min-width: 0; }
.fc2-rd-time { flex: none; color: var(--fc2-fg-2); font-size: var(--fc2-t12); font-variant-numeric: tabular-nums; }
.fc2-rail-empty { display: flex; flex-direction: column; gap: 12px; padding: 28px 16px; }
.fc2-rail-empty .fc2-help { margin: 4px 0 0; }

/* == fc2:directives == */
.fc2-yt { display: flex; flex-direction: column; gap: 10px; max-width: 560px; padding: 12px 14px; border: 1px solid var(--fc2-line-2); border-radius: var(--fc2-r3); background: var(--ui-bg-elevated, var(--ui-chat-surface-background)); color: var(--fc2-fg-0); font-size: var(--fc2-t13); line-height: 20px; }
.fc2-yt-head { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 10px; }
.fc2-yt-h { margin: 0; font-size: var(--fc2-t15); font-weight: 600; line-height: 20px; }
.fc2-yt-step { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; overflow-wrap: anywhere; }
.fc2-yt-items { margin: 0; padding: 0; list-style: none; border-top: 1px solid var(--fc2-line); padding-top: 6px; }
.fc2-yt .fc2-state { padding: 8px 0 0; text-align: left; }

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
  .fc2-rs rect { animation: none; opacity: .3; }
  .fc2-rs rect:nth-child(odd) { opacity: 1; }
  .fc2-hold[data-holding="true"]::before { transition: transform 1000ms steps(4) !important; }
}
`
