// Factonio Desktop UI — strictly public @hermes/plugin-sdk surfaces only.
// Registers:
//  - /factonio page (ROUTES_AREA + SIDEBAR_NAV_AREA + PALETTE_AREA)
//  - Factonio tab in the right sidebar (PANES_AREA, hideable, docked as a tab
//    beside Files; `enforce` re-homes existing installs on boot/reload)
//    + 'Show Factonio Sidebar' palette command
//  - Running/blocked card count pill (STATUSBAR_AREAS.right)
//  - ::your-turn manual step card (TRANSCRIPT_DIRECTIVE_AREA)
//  - Settings → Plugins → Factonio landing page (ctx.registerSettingsPage);
//    Hermes Desktop folds plugin.yaml config_schema underneath as "Agent settings"

import {
  ROUTES_AREA,
  SIDEBAR_NAV_AREA,
  PALETTE_AREA,
  PANES_AREA,
  STATUSBAR_AREAS,
  TRANSCRIPT_DIRECTIVE_AREA,
  EmptyState,
  host,
  useQuery,
  useQueryClient,
  useValue
} from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'
import { useEffect, useMemo, useRef, useState } from 'react'
import type { PluginContext } from '@hermes/plugin-sdk'
import type { ElementType, ReactNode } from 'react'
import type { Handler, Wire } from './types/wire'

const ROUTE_PATH = '/factonio'
// Contribution-scoped pane id (`<pluginId>:<paneId>`) used by host.revealPane / host.paneVisibility.
const PANE_ID = 'factonio:pane'
const CARDS_POLL_MS = 15000

// Factonio phase models live in Hermes Auxiliary Models (Settings → Model →
// Auxiliary) under the `factonio_<phase>` aux task keys.
const PHASE_ORDER = ['define', 'design', 'implement', 'verify', 'watchdog']

function auxModelRoute(phase: Wire) {
  return `/settings?tab=config:model&aux=factonio_${phase}`
}

// Display-only phase glossary: wire slugs stay `implement` / `verify-diff` / `verify-blackbox`.
const PHASE_DISPLAY: Readonly<Record<string, string>> = { implement: 'build', 'verify-diff': 'code check', 'verify-blackbox': 'behavior check' }
function phaseDisplayLabel(phase: Wire) {
  const s = typeof phase === 'string' ? phase : ''
  return Object.hasOwn(PHASE_DISPLAY, s) ? PHASE_DISPLAY[s] : s
}

const DEFAULT_AUX_MODEL_ROUTE = auxModelRoute('define')
// Hermes `pluginSettingsHref('factonio')`: Settings → Plugins → Factonio.
const PLUGIN_SETTINGS_ROUTE = '/settings?tab=plugins&plugin=factonio'
const PAGE_TABS = ['overview', 'decisions', 'repositories']
const PAGE_TAB_LABELS: Readonly<Record<string, string>> = { overview: 'Overview', decisions: 'Decisions', repositories: 'Repositories' }

// `?tab=` wins when it names a known tab; otherwise `?tenant=` opens Decisions, else Overview.
function resolvePageTab(tabParam: Wire, tenantParam: Wire) {
  const t = typeof tabParam === 'string' ? tabParam.trim().toLowerCase() : ''
  if (PAGE_TABS.includes(t)) return t
  return typeof tenantParam === 'string' && tenantParam.trim() ? 'decisions' : 'overview'
}

function formatPhaseModelLabel(info: Wire) {
  const i = info || {}
  return i.provider && i.model ? `${i.provider}/${i.model}` : (i.model || '(profile default)')
}

// Standard sources: unset, profile:*, or the phase's own auxiliary.factonio_<phase> slot.
function isStandardModelSource(phase: Wire, source: Wire) {
  const s = typeof source === 'string' ? source.trim() : ''
  return !s || s === 'unset' || s.startsWith('profile:') || s === `auxiliary.factonio_${phase}`
}

function hasCustomModelSource(models: Wire) {
  const map = models && typeof models === 'object' ? models : {}
  return PHASE_ORDER.some(phase => !isStandardModelSource(phase, map[phase]?.source))
}

// Vendor pill for one verify-panel member: null when the label already names the vendor.
function panelMemberVendorPill(entry: Wire, duplicateVendors: Wire) {
  const vendor = entry?.vendor ? String(entry.vendor) : ''
  if (!vendor) return { text: 'unknown', warn: true }
  if ((Array.isArray(duplicateVendors) ? duplicateVendors : []).includes(vendor)) return { text: `${vendor} · dup`, warn: true }
  const label = String(entry?.label ?? '').toLowerCase()
  if (label.startsWith(`${vendor.toLowerCase()}/`)) return null
  return { text: vendor, warn: false }
}

const STYLES = `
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
.fc-step-cmd { background: var(--ui-bg-elevated, color-mix(in srgb, var(--ui-text-secondary) 8%, transparent)); padding: 6px 8px; border-radius: 5px; font-family: var(--dt-font-mono, ui-monospace, monospace); font-size: 11px; overflow-x: auto; }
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
.fc-btn--primary { border-color: color-mix(in srgb, var(--ui-accent) 55%, transparent); background: color-mix(in srgb, var(--ui-accent) 14%, transparent); font-weight: 600; }
.fc-btn--primary:hover:not(:disabled) { background: color-mix(in srgb, var(--ui-accent) 22%, transparent); }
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
.fc-kpi-bar > [data-tone="pending"] { background: repeating-linear-gradient(90deg, var(--ui-accent) 0 3px, transparent 3px 5px); }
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
.fc-btn--primary:disabled { opacity: 1; background: color-mix(in srgb, var(--ui-accent) 10%, var(--ui-bg-elevated)); border-color: color-mix(in srgb, var(--ui-accent) 32%, transparent); color: var(--ui-text-secondary); }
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
.fc-dh-audit-chev { margin-left: auto; transform: rotate(90deg); transition: transform 160ms ease; }
.fc-dh-audit-head[aria-expanded="true"] .fc-dh-audit-chev { transform: rotate(-90deg); }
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
.fc-dh-chev svg { transition: transform 160ms ease; }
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
.fc-dh-fold-chev { transition: transform 160ms ease; }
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
.fc-gov-msg { flex: 1; min-width: 0; display: flex; align-items: center; gap: 6px; white-space: nowrap; overflow: hidden; }
.fc-gov-msg b { flex: none; color: var(--ui-text-primary); font-weight: 600; }
.fc-gov-msg .fc-trunc { min-width: 0; }
.fc-gov-chip { flex: none; font-family: var(--dt-font-mono); font-size: 10.5px; line-height: 18px; padding: 0 6px; border-radius: 999px; background: color-mix(in srgb, var(--fc-warn) 16%, transparent); color: var(--fc-warn-text); }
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
.fc-disc-chev { color: var(--ui-text-tertiary); transition: transform 160ms ease; }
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
`

function fmtDur(seconds: Wire) {
  if (seconds == null || Number.isNaN(seconds)) return '—'
  const s = Math.round(seconds)
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m ${s % 60}s`
  return `${Math.floor(m / 60)}h ${m % 60}m`
}

function fmtPct(ratio: Wire) {
  if (ratio == null || Number.isNaN(ratio)) return '—'
  return `${Math.round(ratio * 100)}%`
}

function PhaseModelsTable({ models }: { models: Wire }) {
  const map = models || {}
  const showSource = hasCustomModelSource(map)
  return jsxs('table', {
    className: 'fc-table fc-models',
    'data-source-col': String(showSource),
    children: [
      jsx('thead', {
        children: jsxs('tr', {
          children: [
            jsx('th', { key: 'p', children: 'Phase' }),
            jsx('th', { key: 'm', children: 'Provider / Model' }),
            showSource ? jsx('th', { key: 's', children: 'Source' }) : null,
            jsx('th', { key: 'c', children: jsx('span', { className: 'fc-sr', children: 'Configure' }) })
          ]
        })
      }),
      jsx('tbody', {
        children: PHASE_ORDER.map(phase => {
          const info = map[phase] || {}
          const custom = !isStandardModelSource(phase, info.source)
          return jsxs('tr', {
            key: phase,
            children: [
              jsx('td', { key: 'p', className: 'fc-mono', children: phaseDisplayLabel(phase) }),
              jsx('td', {
                key: 'm',
                className: 'fc-mono',
                'data-unset': info.model ? undefined : 'true',
                title: info.source || 'profile default',
                children: formatPhaseModelLabel(info)
              }),
              showSource
                ? jsx('td', { key: 's', className: 'fc-mono fc-models-src', 'data-custom': String(custom), children: info.source || '—' })
                : null,
              jsx('td', {
                key: 'c',
                className: 'fc-act',
                children: jsx('button', {
                  type: 'button',
                  className: 'fc-btn fc-btn--s',
                  title: `Configure the ${phaseDisplayLabel(phase)} phase model in Auxiliary Models`,
                  'aria-label': `Configure ${phaseDisplayLabel(phase)} model`,
                  onClick: () => host.navigate(auxModelRoute(phase)),
                  children: 'Configure'
                })
              })
            ]
          })
        })
      })
    ]
  })
}

function AuxModelsNote() {
  return jsxs('p', {
    className: 'fc-aux-note',
    children: [
      'Each phase uses an auxiliary model slot. Change models in ',
      jsx('strong', { children: 'Auxiliary Models' }),
      ' (Settings → Model → Auxiliary); Factonio reads them here.'
    ]
  })
}

// Compact, non-blocking status for the /models query.
function ModelsQueryStatus({ query }: { query: Wire }) {
  const queryClient = useQueryClient()
  if (query?.isError) {
    return jsxs('div', {
      className: 'fc-alert',
      role: 'alert',
      children: [
        jsx(AlertIcon, {}),
        jsx('span', { className: 'fc-alert-body', children: 'Could not load resolved phase models; showing defaults. Configuration links still work.' }),
        jsx('button', { type: 'button', className: 'fc-btn fc-btn--s', 'data-action': 'retry-models', onClick: () => retryQuery(query, queryClient, MODELS_QUERY_KEY), children: 'Retry' })
      ]
    })
  }
  if (query?.isLoading) {
    return jsx('div', { className: 'fc-settings-err', children: 'Loading resolved phase models…' })
  }
  return null
}

// One-line amber governance row (shared by GovernanceAlertBar and the Settings page).
function GovRow({ kind, title, message, chips, action }: { kind: Wire; title: Wire; message: Wire; chips: Wire; action: Wire }) {
  return jsxs('div', {
    className: 'fc-gov-row',
    'data-kind': kind,
    role: 'status',
    children: [
      jsx(Icon, { key: 'i', name: 'attention', size: 13 }),
      jsxs('span', {
        key: 'm',
        className: 'fc-gov-msg',
        children: [
          jsx('b', { key: 'b', children: title }),
          ...(chips || []),
          message ? jsx('span', { key: 't', className: 'fc-trunc', title: message, children: message }) : null
        ]
      }),
      action || null
    ]
  })
}

const MODELS_QUERY_KEY = ['factonio', 'models']

function FactonioSettingsPage({ ctx }: { ctx: PluginContext }) {
  const modelsQ = useQuery({
    queryKey: MODELS_QUERY_KEY,
    queryFn: () => ctx.rest<Wire>('/models'),
    refetchInterval: 30000
  })
  const models = modelsQ.data?.models || {}
  const warn = modelsQ.data?.cross_model_warning

  return jsxs('div', {
    className: 'fc-settings',
    children: [
      jsx(AuxModelsNote, { key: 'note' }),
      warn ? jsx(GovRow, { key: 'warn', kind: 'model', title: 'Same vendor', message: String(warn) }) : null,
      jsx(ModelsQueryStatus, { key: 'status', query: modelsQ }),
      jsx(VerifyPanelStatus, { key: 'vp', query: modelsQ }),
      jsx(PhaseModelsTable, { key: 'models', models })
    ]
  })
}

// ---------------------------------------------------------------------------
// Registered Repositories editor (approved Phase 1b design: design/DESIGN.md).
// GET /repos feeds the table; PATCH /repos/{slug} saves only changed fields.
// ---------------------------------------------------------------------------

const MERGE_POLICY_OPTIONS = ['auto', 'ask']
const PUBLISH_POLICY_OPTIONS = ['auto', 'ask']
const POLICY_TITLES: Readonly<Record<string, Readonly<Record<string, string>>>> = {
  merge_policy: { ask: 'ask: waits for your approval to merge', auto: 'auto: merges automatically' },
  publish_policy: { ask: 'ask: waits for your approval to publish', auto: 'auto: publishes automatically' }
}
const DESIGN_PROVIDER_OPTIONS = ['auto', 'claude-design', 'hermes', 'off']
const DESIGN_APPROVAL_OPTIONS = ['ask', 'auto']
const RIGOR_OPTIONS = [['standard', 'Standard'], ['high', 'High (multi-vendor panel)']]
const RIGOR_HINT: Readonly<Record<string, string>> = {
  standard: 'Single cross-model code check + behavior check.',
  high: 'Multi-vendor panel: needs ≥2 verify models from distinct vendor families; fails closed on disagreement.'
}
const REPO_FIELD_ORDER = ['default_branch', 'merge_policy', 'publish_policy', 'max_fix_rounds', 'design_provider', 'design_approval', 'default_rigor', 'gate_verify_on_ci']
const REPO_FIELD_LABELS: Readonly<Record<string, string>> = {
  default_branch: 'default branch', merge_policy: 'merge policy', publish_policy: 'publish policy', max_fix_rounds: 'max retries',
  design_provider: 'design provider', design_approval: 'design approval', default_rigor: 'rigor', gate_verify_on_ci: 'CI pre-gate'
}
const CI_PREGATE_TITLES: Readonly<Record<string, string>> = {
  auto: 'auto: high-rigor PRs wait for GitHub CI',
  always: 'always: every PR waits for GitHub CI',
  never: 'never: automated checks run locally only'
}
const REPOS_QUERY_KEY = ['factonio', 'repos']
const REPO_COLS = 6

const plural = (n: Wire, one: Wire, many: Wire) => `${n} ${n === 1 ? one : many}`
const controlChars = (s: Wire) => [...s].some(ch => ch.charCodeAt(0) < 32 || ch.charCodeAt(0) === 127)

// Pure client-side validator (mirrors repos.py `_validate_default_branch` /
// `_validate_max_fix_rounds`). Returns `{ field: message }`; empty when valid.
function validateRepoDraft(draft: Wire) {
  const d = draft || {}
  const errors: Record<string, Wire> = {}
  const branch = String(d.default_branch ?? '').trim()
  if (!branch) errors.default_branch = 'Branch is required.'
  else if (/\s/.test(branch)) errors.default_branch = 'Branch can’t contain spaces.'
  else if (branch.includes('..')) errors.default_branch = 'Branch can’t contain “..”.'
  else if (branch.startsWith('-')) errors.default_branch = 'Branch can’t start with “-”.'
  else if (controlChars(branch)) errors.default_branch = 'Branch has invalid characters.'

  const roundsErr = validateRounds(d.max_fix_rounds)
  if (roundsErr) errors.max_fix_rounds = roundsErr
  return errors
}

// Max fix rounds must be a canonical base-10 integer in [1, Number.MAX_SAFE_INTEGER]
// so `Number(...)` in the PATCH body is exact (no silent rounding / Infinity -> null).
const ROUNDS_WHOLE_MSG = 'Must be a whole number, 1 or more.'
const ROUNDS_RANGE_MSG = `Must be ${Number.MAX_SAFE_INTEGER} or less.`
function validateRounds(rounds: Wire) {
  let big
  if (typeof rounds === 'number') {
    if (!Number.isInteger(rounds) || rounds < 1) return ROUNDS_WHOLE_MSG
    if (!Number.isSafeInteger(rounds)) return ROUNDS_RANGE_MSG
    return null
  }
  if (typeof rounds !== 'string') return ROUNDS_WHOLE_MSG
  const t = rounds.trim()
  if (!/^[0-9]+$/.test(t)) return ROUNDS_WHOLE_MSG
  try { big = BigInt(t) } catch { return ROUNDS_WHOLE_MSG }
  if (big < 1n) return ROUNDS_WHOLE_MSG
  if (big > BigInt(Number.MAX_SAFE_INTEGER)) return ROUNDS_RANGE_MSG
  return null
}

const isPolicy = (v: Wire) => v === 'auto' || v === 'ask'

// Older backends omit `publish_policy`: inherit the global default (auto when that is
// omitted too). An explicit null / invalid value means the server could not resolve a
// valid policy, so it resolves to '' (unknown) and is never presented as auto.
function resolvePublishPolicy(repo: Wire, defaults: Wire) {
  const own = repo?.publish_policy
  if (own !== undefined) return isPolicy(own) ? own : ''
  const global = defaults?.publish_policy
  if (global === undefined) return 'auto'
  return isPolicy(global) ? global : ''
}

function seedRepoDraft(repo: Wire, defaults: Wire): Record<string, Wire> {
  return {
    default_branch: String(repo.default_branch ?? ''),
    merge_policy: String(repo.merge_policy ?? 'auto'),
    publish_policy: resolvePublishPolicy(repo, defaults),
    max_fix_rounds: repo.max_fix_rounds == null ? '' : String(repo.max_fix_rounds),
    design_provider: repo.design_provider ? String(repo.design_provider) : '',
    design_approval: repo.design_approval ? String(repo.design_approval) : '',
    default_rigor: repo.default_rigor ? String(repo.default_rigor) : '',
    gate_verify_on_ci: repo.gate_verify_on_ci ? String(repo.gate_verify_on_ci) : ''
  }
}

// Normalized draft values used for change detection (trimmed text, '' overrides -> null,
// safe-integer rounds compared numerically so '007' equals 7).
function normalizeRepoDraft(d: Wire): Record<string, Wire> {
  const rounds = String(d.max_fix_rounds ?? '').trim()
  const n = /^[0-9]+$/.test(rounds) ? Number(rounds) : NaN
  return {
    default_branch: String(d.default_branch ?? '').trim(),
    merge_policy: String(d.merge_policy ?? ''),
    publish_policy: String(d.publish_policy ?? ''),
    max_fix_rounds: Number.isSafeInteger(n) ? String(n) : rounds,
    design_provider: d.design_provider || null,
    design_approval: d.design_approval || null,
    default_rigor: d.default_rigor || null,
    gate_verify_on_ci: d.gate_verify_on_ci || null
  }
}

// The PATCH body: only fields present in `edits` (the fields the user explicitly
// changed) whose normalized value differs from the current live `repo`. Fields the
// user never touched are never sent, so background refreshes are not reverted; an
// explicit choice equal to an older value is still sent once `repo` has moved on.
function repoDraftChanges(edits: Wire, repo: Wire, defaults: Wire) {
  const own = edits || {}
  const next = normalizeRepoDraft({ ...seedRepoDraft(repo || {}, defaults), ...own })
  const base = normalizeRepoDraft(seedRepoDraft(repo || {}, defaults))
  const body: Record<string, Wire> = {}
  for (const k of REPO_FIELD_ORDER) {
    if (!Object.prototype.hasOwnProperty.call(own, k) || next[k] === base[k]) continue
    body[k] = k === 'max_fix_rounds' ? Number(next[k]) : next[k]
  }
  return body
}

// ctx.rest rejects with an Error whose message carries "<status>: <body>" (possibly
// behind an IPC prefix). Returns { status, detail } or { status: null } for network errors.
function describeSaveError(err: Wire) {
  const e = err && typeof err === 'object' ? err : {}
  let status = Number(e.statusCode ?? e.status ?? e.response?.status)
  let body = e.body ?? e.data ?? e.response?.data
  const msg = String(e.message ?? err ?? '')
  const m = /(?:^|[^0-9])([1-5][0-9]{2}):\s?([\s\S]*)$/.exec(msg)
  if (!(status >= 100) && m) status = Number(m[1])
  if (body == null && m) body = m[2]
  if (!(status >= 100)) return { status: null, detail: '' }
  let detail = body
  if (typeof detail === 'string') {
    const t = detail.trim()
    try { detail = JSON.parse(t) } catch { detail = t }
  }
  // FastAPI nests structured refusals ({detail: {error, ...}}); unwrap up to two levels.
  for (let i = 0; i < 2 && detail && typeof detail === 'object' && !Array.isArray(detail); i++) detail = detail.detail ?? detail.error ?? detail.message ?? ''
  if (Array.isArray(detail)) detail = detail.map(x => (x && typeof x === 'object' ? x.msg || JSON.stringify(x) : String(x))).join('; ')
  detail = String(detail ?? '').trim()
  return { status, detail: detail || `HTTP ${status}` }
}

function providerHint(draft: Wire, repo: Wire, defaults: Wire, autoResolved: Wire) {
  const globalProvider = defaults?.design_provider || 'auto'
  const target = draft.design_provider || globalProvider
  const mono = (v: Wire) => jsx('span', { className: 'fc-mono', children: v })
  if (target === 'off') return 'Design phase is skipped.'
  if (draft.design_provider && draft.design_provider !== 'auto') {
    return ['Resolves to ', mono(draft.design_provider), ' (overrides global ', mono(globalProvider), ').']
  }
  if (target === 'auto') {
    const resolved = repo.effective_design_provider === 'auto' && repo.resolved_design_provider
      ? repo.resolved_design_provider
      : autoResolved
    if (resolved) return ['Currently resolves to ', mono(resolved), '.']
    return 'Picks a provider automatically at run time.'
  }
  return ['Currently resolves to ', mono(target), '.']
}

function rigorHint(draft: Wire, defaults: Wire) {
  const effective = draft.default_rigor || defaults?.default_rigor || 'standard'
  const base = RIGOR_HINT[effective] || `Rigor ${effective}.`
  return draft.default_rigor ? base : `${base} (inherited)`
}

// Live CI pre-gate hint from the draft and the effective Rigor (the `auto` policy depends on it).
function ciPreGateHint(draft: Wire, repo: Wire, defaults: Wire) {
  const own = CI_PREGATE_OPTIONS.includes(draft.gate_verify_on_ci) ? draft.gate_verify_on_ci : null
  const effective = own || resolveGateVerifyOnCi({}, defaults).effective
  const rigor = draft.default_rigor || defaults?.default_rigor || 'standard'
  let base
  if (effective === 'auto') {
    base = rigor === 'high'
      ? 'High-rigor PRs wait for GitHub CI before AI checks run — this repository is high rigor, so its PRs wait.'
      : 'High-rigor PRs wait for GitHub CI before AI checks run; this repository is standard, so automated checks run locally.'
  } else if (effective === 'always') base = 'Every PR waits for GitHub CI before AI checks run.'
  else if (effective === 'never') base = 'Automated checks run locally only; GitHub CI is checked at the Merge Gate.'
  else return 'The global CI pre-gate setting is invalid; pick a policy for this repository.'
  return `${base} Local branches always skip remote CI.${own ? '' : ' (inherited)'}`
}

// Clearable CI pre-gate: solid accent dot for an override (hollow ring for `never`), dashed ring when
// inherited; an unknown effective value fails closed to `—` with no dot.
// Older backends never send the CI pre-gate keys: render nothing rather than an unknown policy.
const hasCiPreGate = (repo: Wire, defaults: Wire) => ['gate_verify_on_ci', 'effective_gate_verify_on_ci'].some(k => Object.hasOwn(plainObj(repo), k)) || Object.hasOwn(plainObj(defaults), 'gate_verify_on_ci')
function CiPreGatePill({ repo, defaults }: { repo: Wire; defaults: Wire }) {
  if (!hasCiPreGate(repo, defaults)) return null
  const c = resolveGateVerifyOnCi(repo, defaults)
  const v = c.effective
  return jsxs('span', {
    className: 'fc-pol',
    'data-field': 'gate_verify_on_ci',
    'data-src': c.inherited ? 'inherit' : 'set',
    'data-pol': v ?? undefined,
    title: `CI pre-gate ${v ? CI_PREGATE_TITLES[v] : 'unknown'}${c.inherited ? ' (inherited)' : ' (repository override)'}`,
    children: [jsx('span', { key: 'k', className: 'fc-pol-k', children: 'CI' }), ' ', v ?? '—', c.inherited ? jsx('span', { key: 'sr', className: 'fc-sr', children: ' (inherited)' }) : null]
  })
}

function DesignTag({ value, effective, resolved }: { value: Wire; effective: Wire; resolved: Wire }) {
  if (value) {
    return jsx('span', { className: 'fc-tag fc-tag--set', title: 'Repository override', children: String(value) })
  }
  return jsxs('span', {
    className: 'fc-tag fc-tag--inherit',
    title: resolved ? `Inherited from global default; resolves to ${resolved}` : 'Inherited from global default',
    children: [String(effective ?? '—'), jsx('span', { key: 'sr', className: 'fc-sr', children: ' (inherited)' })]
  })
}

function PanelGlyph({ size = 11 }) {
  return jsx(Icon, { name: 'panel', size })
}

function RigorTag({ value, effective }: { value: Wire; effective: Wire }) {
  if (!value) return jsx(DesignTag, { value: null, effective })
  const high = value === 'high'
  return jsxs('span', {
    className: 'fc-tag fc-tag--set',
    'data-rigor': String(value),
    title: high ? 'Repository override · multi-vendor panel' : 'Repository override',
    children: [high ? jsx(PanelGlyph, { key: 'g' }) : null, String(value)]
  })
}

// Policies are non-clearable per-repo values, so they render as plain text with a
// dot (ask) / ring (auto) instead of the inherited/override `.fc-tag` badges; an
// unknown value fails closed to `—` with no dot.
function PolicyPill({ field, label, value }: { field: Wire; label: Wire; value: Wire }) {
  const v = value == null || value === '' ? null : String(value)
  return jsxs('span', {
    className: 'fc-pol',
    'data-field': field,
    'data-pol': v ?? undefined,
    title: (v && POLICY_TITLES[field]?.[v]) || `${field.replace('_', ' ')}: ${v ?? 'unknown'}`,
    children: [jsx('span', { key: 'k', className: 'fc-pol-k', children: label }), ' ', v ?? '—']
  })
}

// Read-only `.factonio/` harness badge from GET /repos `harness`; null (render nothing) when an older
// backend omits it. A malformed manifest is checked first so it never reads as healthy.
const HARNESS_ICON: Readonly<Record<string, string>> = { ok: 'shieldOk', error: 'attention', absent: 'shield' }
function summarizeHarnessBadge(h: Wire) {
  if (!h || typeof h !== 'object' || Array.isArray(h)) return null
  const n = (v: Wire) => (Number.isSafeInteger(v) && v >= 0 ? v : 0)
  const one = (title: Wire, sr: Wire) => ({ title: title.join('\n'), sr })
  if (h.has_manifest_error === true) {
    return {
      state: 'error', key: 'harness', text: 'error',
      ...one(['Harness manifest error', '.factonio/harness.json is malformed or uses an unsupported schema_version.', 'Hook counts are not trusted until it is fixed.', 'Run: hermes factonio harness check'],
        'Harness manifest error: .factonio/harness.json is malformed or uses an unsupported schema_version; run hermes factonio harness check.')
    }
  }
  if (h.present === true && (h.mode === 'verify_md_only' || h.mode === 'markdown_only')) {
    return { state: 'ok', key: 'harness', text: 'md only', ...one(['Harness · markdown only', '.factonio/verify.md present, no harness.json hooks'], 'Harness markdown only: verify.md present, no hooks declared.') }
  }
  if (h.present === true) {
    const req = n(h.required_hooks)
    const opt = n(h.optional_hooks)
    const frozen = n(h.frozen_visual_hooks)
    const mode = typeof h.mode === 'string' && /^[a-z_]{1,24}$/.test(h.mode) ? h.mode : 'unknown'
    const text = plural(req + opt, 'hook', 'hooks') + (frozen > 0 ? ` · ${frozen} frozen` : '')
    return {
      state: 'ok', key: 'harness', text,
      ...one([
        `Harness · ${mode} mode`,
        `${req} required + ${opt} optional hooks`,
        `${n(h.invariant_hooks)} invariant · ${n(h.visual_diff_hooks)} visual_diff (${plural(frozen, 'frozen baseline', 'frozen baselines')})`,
        'Read from .factonio/harness.json'
      ], `Harness ${mode} mode: ${req} required and ${opt} optional hooks, ${n(h.invariant_hooks)} invariant, ${n(h.visual_diff_hooks)} visual diff, ${frozen} frozen.`)
    }
  }
  return { state: 'absent', key: null, text: 'no harness', ...one(['No .factonio/ harness in this repository.', 'Verification falls back to repository defaults.'], 'No harness: verification falls back to repository defaults.') }
}

function HarnessBadge({ harness, label, audit, auditId, onAudit }: { harness: Wire; label: Wire; audit: Wire; auditId: Wire; onAudit: Handler }) {
  const b = summarizeHarnessBadge(harness)
  const busy = audit?.status === 'busy'
  const common = {
    type: 'button',
    'data-action': 'audit-repo',
    'data-active': audit ? 'true' : undefined,
    'aria-expanded': String(!!audit),
    'aria-controls': audit ? auditId : undefined,
    'aria-label': `Audit harness for ${label}`,
    disabled: busy,
    onClick: onAudit
  }
  // Older backends omit `harness`: keep an explicit Audit button.
  if (!b) {
    return jsxs('button', {
      ...common,
      className: 'fc-btn fc-btn--s',
      title: 'Audit .factonio/ against the checkout (read-only)',
      children: [busy ? jsx('span', { key: 's', className: 'fc-spin', 'aria-hidden': 'true' }) : jsx(Icon, { key: 'i', name: 'search', size: 11 }), 'Audit']
    })
  }
  return jsxs('button', {
    ...common,
    className: 'fc-harness',
    'data-state': b.state,
    title: `${b.title}\nClick to audit (read-only).`,
    children: [
      busy ? jsx('span', { key: 's', className: 'fc-spin', 'aria-hidden': 'true' }) : jsx(Icon, { key: 'i', name: HARNESS_ICON[b.state], size: 11 }),
      b.key ? jsx('span', { key: 'k', className: 'fc-harness-k', 'aria-hidden': 'true', children: b.key }) : null,
      jsx('span', { key: 't', className: 'fc-harness-t', 'aria-hidden': 'true', children: b.text }),
      jsx('span', { key: 'sr', className: 'fc-sr', children: b.sr })
    ]
  })
}

function RepoRow({ repo: r, defaults, editing, busy, editorId, onEdit, buttonRef, audit, auditId, onAudit }: { repo: Wire; defaults: Wire; editing: Wire; busy: Wire; editorId: Wire; onEdit: Handler; buttonRef: Wire; audit: Wire; auditId: Wire; onAudit: Handler }) {
  const label = r.repo || r.slug
  const provider = r.effective_design_provider ?? defaults?.design_provider
  const rounds = r.max_fix_rounds
  return jsxs('tr', {
    'data-slug': r.slug,
    'data-editing': editing ? 'true' : undefined,
    'data-audit': audit ? 'true' : undefined,
    children: [
      jsxs('td', {
        key: 'repo',
        children: [
          jsx('span', { className: 'fc-trunc fc-repo-name', title: label, children: label }),
          jsx('span', { className: 'fc-trunc fc-repo-path', title: r.path || '', children: r.path || '—' })
        ]
      }),
      jsx('td', { key: 'branch', children: jsx('span', { className: 'fc-trunc fc-mono', title: r.default_branch || '', children: r.default_branch || '—' }) }),
      jsx('td', {
        key: 'gates',
        'data-field': 'gates',
        children: jsxs('div', {
          className: 'fc-cell',
          children: [
            jsx(PolicyPill, { key: 'm', field: 'merge_policy', label: 'merge', value: r.merge_policy }),
            jsx(PolicyPill, { key: 'p', field: 'publish_policy', label: 'publish', value: resolvePublishPolicy(r, defaults) }),
            jsx('span', { key: 'r', className: 'fc-pol fc-pol--n', 'data-field': 'max_fix_rounds', title: 'Max retries', children: rounds == null ? '— retries' : plural(rounds, 'retry', 'retries') }),
            jsx(CiPreGatePill, { key: 'c', repo: r, defaults })
          ]
        })
      }),
      jsx('td', {
        key: 'design',
        'data-field': 'design',
        children: provider === 'off'
          ? jsx('span', { className: 'fc-tag fc-tag--off', 'data-field': 'design_provider', title: r.design_provider ? 'Design phase skipped (repository override)' : 'Design phase skipped (inherited)', children: 'off' })
          : jsxs('div', {
              className: 'fc-cell',
              children: [
                jsx('span', { key: 'p', 'data-field': 'design_provider', children: jsx(DesignTag, { value: r.design_provider, effective: provider, resolved: r.resolved_design_provider }) }),
                jsx('span', { key: 'a', 'data-field': 'design_approval', children: jsx(DesignTag, { value: r.design_approval, effective: r.effective_design_approval ?? defaults?.design_approval }) })
              ]
            })
      }),
      jsx('td', {
        key: 'rigor',
        'data-field': 'default_rigor',
        children: jsx(RigorTag, { value: r.default_rigor, effective: r.effective_default_rigor ?? defaults?.default_rigor ?? 'standard' })
      }),
      jsx('td', {
        key: 'act',
        className: 'fc-act',
        children: jsxs('div', {
          className: 'fc-act-btns',
          children: [
            jsx(HarnessBadge, { key: 'h', harness: r.harness, label, audit, auditId, onAudit }),
            jsx('button', {
              key: 'e',
              type: 'button',
              className: 'fc-btn fc-btn--s',
              ref: buttonRef,
              'data-action': 'edit-repo',
              'data-active': editing ? 'true' : undefined,
              'aria-expanded': String(!!editing),
              'aria-controls': editing ? editorId : undefined,
              'aria-label': `Edit ${label}`,
              disabled: busy,
              onClick: onEdit,
              children: editing ? 'Close' : 'Edit'
            })
          ]
        })
      })
    ]
  })
}

function AlertIcon() {
  return jsxs('svg', {
    width: 13,
    height: 13,
    viewBox: '0 0 16 16',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 1.6,
    'aria-hidden': 'true',
    focusable: 'false',
    children: [
      jsx('circle', { cx: 8, cy: 8, r: 6.5 }),
      jsx('path', { d: 'M8 4.5v4M8 11v.01', strokeLinecap: 'round' })
    ]
  })
}

function RepoEditor({ ctx, repo, defaults, autoResolved, reposQ, editorId, saving, setSaving, onClose, onSaved }: { ctx: PluginContext; repo: Wire; defaults: Wire; autoResolved: Wire; reposQ: Wire; editorId: Wire; saving: Wire; setSaving: Handler; onClose: Handler; onSaved: Handler }) {
  const queryClient = useQueryClient()
  // Explicit per-field edits: { [field]: userValue } only for fields the user changed.
  // Untouched fields always show the live (possibly refreshed) repo value and are never
  // PATCHed; edited fields keep the user's value across background refreshes.
  const [edits, setEdits] = useState<Record<string, Wire>>({})
  const live = seedRepoDraft(repo, defaults)
  const draft: Record<string, Wire> = { ...live, ...edits }
  const [errors, setErrors] = useState<Record<string, Wire>>({})
  const [apiError, setApiError] = useState<Wire>(null)
  const branchRef = useRef<Wire>(null)
  const roundsRef = useRef<Wire>(null)

  // Focus moves to the Default branch input when the editor opens.
  useEffect(() => {
    branchRef.current?.focus?.()
  }, [])

  const changes = repoDraftChanges(edits, repo, defaults)
  const count = Object.keys(changes).length
  const errorCount = Object.keys(errors).length
  const fid = (name: Wire) => `${editorId}-${name}`

  const setField = (name: Wire, value: Wire) => {
    setEdits(prev => {
      const next: Record<string, Wire> = { ...prev }
      // Choosing the current live value drops the edit (field tracks live again).
      if (value === live[name]) delete next[name]
      else next[name] = value
      return next
    })
    // Live re-validation only for fields already flagged (each rule is per-field).
    setErrors(prev => {
      if (!prev[name]) return prev
      const fresh = validateRepoDraft({ default_branch: 'main', max_fix_rounds: 1, [name]: value })[name]
      const next: Record<string, Wire> = { ...prev }
      if (fresh) next[name] = fresh
      else delete next[name]
      return next
    })
  }

  const cancel = () => {
    if (saving) return
    onClose()
  }

  const submit = async (e: Wire) => {
    e?.preventDefault?.()
    if (saving) return
    const found = validateRepoDraft(draft)
    if (Object.keys(found).length) {
      setErrors(found)
      setApiError(null)
      if (found.default_branch) branchRef.current?.focus?.()
      else if (found.max_fix_rounds) roundsRef.current?.focus?.()
      return
    }
    setErrors({})
    if (!count) return
    setApiError(null)
    setSaving(true)
    try {
      await ctx.rest<Wire>('/repos/' + encodeURIComponent(repo.slug), { method: 'PATCH', body: changes })
    } catch (err) {
      setApiError(describeSaveError(err))
      setSaving(false)
      return
    }
    try {
      if (typeof queryClient?.invalidateQueries === 'function') queryClient.invalidateQueries({ queryKey: REPOS_QUERY_KEY })
      else reposQ?.refetch?.()
    } catch { /* refresh is best-effort; the 30s poll catches up */ }
    host.notify({ kind: 'info', message: 'Saved settings for ' + (repo.repo || repo.slug) })
    onSaved()
  }

  const field = ({ name, label, hint, control }: { name: Wire; label: Wire; hint: Wire; control: Wire }) => {
    const err = errors[name]
    const describedBy = err ? fid(`${name}-e`) : fid(`${name}-h`)
    return jsxs('div', {
      key: name,
      className: 'fc-field',
      'data-field': name,
      children: [
        jsx('label', { htmlFor: fid(name), children: label }),
        control({
          id: fid(name),
          name,
          'aria-invalid': err ? 'true' : undefined,
          'aria-describedby': describedBy,
          value: draft[name],
          onChange: (ev: Wire) => setField(name, ev?.target?.value ?? '')
        }),
        err
          ? jsx('span', { className: 'fc-field-err', id: fid(`${name}-e`), children: err })
          : (Array.isArray(hint) ? jsxs : jsx)('span', { className: 'fc-field-hint', id: fid(`${name}-h`), children: hint })
      ]
    })
  }
  // `unknownLabel` adds a disabled '' option only while the value is '' so real DOM
  // <select> shows it instead of falling back to the first option (selectedIndex 0).
  const select = (options: Wire, inheritLabel?: Wire, unknownLabel?: Wire) => (props: Wire) => jsx('select', {
    ...props,
    className: 'fc-input',
    children: [
      inheritLabel ? jsx('option', { key: '__inherit', value: '', children: inheritLabel }) : null,
      unknownLabel && props.value === '' ? jsx('option', { key: '__unknown', value: '', disabled: true, children: unknownLabel }) : null,
      ...[...new Set([...options, ...(props.value && !options.includes(props.value) ? [props.value] : [])])]
        .map(o => jsx('option', { key: o, value: o, children: o }))
    ]
  })

  let msg: ReactNode = ''
  let msgClass = 'fc-ed-msg'
  if (saving) msg = `Saving ${plural(count, 'change', 'changes')}…`
  else if (apiError) {
    msg = jsxs('div', {
      className: 'fc-alert',
      role: 'alert',
      children: [
        jsx(AlertIcon, {}),
        apiError.status
          ? jsxs('span', { children: [jsx('b', { children: `Couldn’t save (${apiError.status}).` }), ` ${apiError.detail} Your changes are still here.`] })
          : jsxs('span', { children: [jsx('b', { children: 'Couldn’t save.' }), ' Network error. Your changes are still here.'] })
      ]
    })
  } else if (errorCount) {
    msg = `Fix ${plural(errorCount, 'field', 'fields')} to save.`
    msgClass = 'fc-ed-msg fc-ed-msg--err'
  } else if (count) {
    msg = `${plural(count, 'unsaved change', 'unsaved changes')} · ${Object.keys(changes).map(k => REPO_FIELD_LABELS[k] || k).join(', ')}`
    msgClass = 'fc-ed-msg fc-ed-msg--dirty'
  }

  const label = repo.repo || repo.slug
  const ciField = hasCiPreGate(repo, defaults)
  return jsx('tr', {
    className: 'fc-repo-ed',
    'data-editing': 'true',
    'data-slug': repo.slug,
    children: jsx('td', {
      colSpan: REPO_COLS,
      children: jsxs('form', {
        className: 'fc-ed',
        id: editorId,
        'aria-label': `Edit settings for ${label}`,
        'aria-busy': saving ? 'true' : undefined,
        noValidate: true,
        onSubmit: submit,
        onKeyDown: (e: Wire) => {
          if (e?.key === 'Escape' && !saving) {
            e.preventDefault?.()
            e.stopPropagation?.()
            cancel()
          }
        },
        children: [
          jsxs('div', {
            className: 'fc-ed-id',
            children: [
              jsx('b', { key: 'h', className: 'fc-ed-h', children: `Editing ${label}` }),
              jsx('span', { key: 'p', className: 'fc-mono', title: repo.path || '', children: repo.path || '—' })
            ]
          }),
          jsxs('fieldset', {
            className: 'fc-ed-grid',
            disabled: saving,
            children: [jsxs('div', { key: 'r1', className: 'fc-ed-row fc-ed-row--4', 'data-row': 'policy', children: [
              field({
                name: 'default_branch',
                label: 'Default branch',
                hint: 'No spaces, “..”, or leading “-”.',
                control: (props: Wire) => jsx('input', { ...props, ref: branchRef, className: 'fc-input fc-mono', type: 'text', spellCheck: false, autoComplete: 'off' })
              }),
              field({
                name: 'merge_policy',
                label: 'Merge policy',
                hint: 'auto merges when checks pass; ask waits for you.',
                control: select(MERGE_POLICY_OPTIONS)
              }),
              field({
                name: 'publish_policy',
                label: 'Publish policy',
                hint: 'auto pushes and opens a PR once verified; ask keeps work local until you approve.',
                control: select(PUBLISH_POLICY_OPTIONS, null, 'unknown — pick one')
              }),
              field({
                name: 'max_fix_rounds',
                label: 'Max retries',
                hint: 'Retries before a Unit needs you (whole number, 1 or more).',
                control: (props: Wire) => jsx('input', { ...props, ref: roundsRef, className: 'fc-input', type: 'number', min: 1, step: 1, inputMode: 'numeric' })
              })
            ] }), jsxs('div', { key: 'r2', className: `fc-ed-row fc-ed-row--${ciField ? 4 : 3}`, 'data-row': 'verify', children: [
              field({
                name: 'design_provider',
                label: 'Design provider',
                hint: providerHint(draft, repo, defaults, autoResolved),
                control: select(DESIGN_PROVIDER_OPTIONS, `Inherit (${defaults?.design_provider || 'auto'})`)
              }),
              field({
                name: 'design_approval',
                label: 'Design approval',
                hint: 'ask pauses for your approval before build.',
                control: select(DESIGN_APPROVAL_OPTIONS, `Inherit (${defaults?.design_approval || 'ask'})`)
              }),
              field({
                name: 'default_rigor',
                label: 'Rigor',
                hint: rigorHint(draft, defaults),
                control: (props: Wire) => jsx('select', {
                  ...props,
                  className: 'fc-input',
                  children: [
                    jsx('option', { key: '__inherit', value: '', children: `Inherit (${defaults?.default_rigor || 'standard'})` }),
                    ...RIGOR_OPTIONS.map(([v, l]) => jsx('option', { key: v, value: v, children: l })),
                    props.value && !RIGOR_OPTIONS.some(([v]) => v === props.value)
                      ? jsx('option', { key: props.value, value: props.value, children: props.value })
                      : null
                  ]
                })
              }),
              ciField ? field({
                name: 'gate_verify_on_ci',
                label: 'CI pre-gate',
                hint: ciPreGateHint(draft, repo, defaults),
                control: select(CI_PREGATE_OPTIONS, `Inherit (${resolveGateVerifyOnCi({}, defaults).effective || 'unknown'})`)
              }) : null
            ] })]
          }),
          jsxs('div', {
            className: 'fc-ed-foot',
            children: [
              jsx('div', { className: msgClass, 'aria-live': 'polite', children: msg }),
              jsx('button', { type: 'button', className: 'fc-btn', 'data-action': 'cancel-edit', disabled: saving, onClick: cancel, children: 'Cancel' }),
              jsx('button', {
                type: 'button',
                className: 'fc-btn',
                'data-action': 'reset-edit',
                disabled: saving || (count === 0 && errorCount === 0),
                onClick: () => { setEdits({}); setErrors({}); setApiError(null) },
                children: 'Reset'
              }),
              jsxs('button', {
                type: 'submit',
                className: 'fc-btn fc-btn--primary',
                'data-action': 'save-repo',
                disabled: saving || count === 0,
                children: saving
                  ? [jsx('span', { key: 'spin', className: 'fc-spin', 'aria-hidden': 'true' }), 'Saving…']
                  : [apiError ? 'Retry save' : 'Save changes']
              })
            ]
          })
        ]
      })
    })
  })
}

function ReposSection({ ctx, reposQ }: { ctx: PluginContext; reposQ: Wire }) {
  const repos = Array.isArray(reposQ?.data?.repos) ? reposQ.data.repos : []
  const defaults = reposQ?.data?.defaults || {}
  const [editing, setEditing] = useState<Wire>(null)
  const [saving, setSaving] = useState(false)
  const [audits, setAudits] = useState<Record<string, Wire>>({})
  const editButtons = useRef<Record<string, Wire>>({})
  const focusAfterClose = useRef<Wire>(null)
  const auditSeq = useRef<Record<string, Wire>>({})
  const queryClient = useQueryClient()

  // Cancel / save returns focus to the row's Edit button once it is re-enabled.
  useEffect(() => {
    const slug = focusAfterClose.current
    if (!slug) return
    focusAfterClose.current = null
    editButtons.current[slug]?.focus?.()
  })

  if (repos.length === 0) {
    return jsxs('div', {
      className: 'fc-sec',
      children: [
        jsx('h2', { children: 'Registered repositories' }),
        jsx(EmptyState, {
          title: 'No repositories registered',
          description: 'Run `hermes factonio add owner/repo` or ask in chat to register a GitHub repo.'
        })
      ]
    })
  }

  const close = (slug: Wire) => {
    focusAfterClose.current = slug
    setSaving(false)
    setEditing(null)
  }
  // On-demand read-only harness audit (POST /repos/{slug}/harness/audit); one drawer per repo.
  const runAudit = async (r: Wire) => {
    const n = (auditSeq.current[r.slug] || 0) + 1
    auditSeq.current[r.slug] = n
    setAudits(cur => ({ ...cur, [r.slug]: { status: 'busy' } }))
    let next
    try {
      const result = await ctx.rest<Wire>('/repos/' + encodeURIComponent(r.slug) + '/harness/audit', { method: 'POST', body: {} })
      next = { status: 'done', result }
      invalidateKeys(queryClient, [REPOS_QUERY_KEY, ['factonio', 'trail']])
    } catch (err) {
      next = { status: 'error', error: describeSaveError(err) }
    }
    if (auditSeq.current[r.slug] === n) setAudits(cur => (cur[r.slug] ? { ...cur, [r.slug]: next } : cur))
  }
  const closeAudit = (slug: Wire) => {
    auditSeq.current[slug] = (auditSeq.current[slug] || 0) + 1
    setAudits(cur => {
      const next: Record<string, Wire> = { ...cur }
      delete next[slug]
      return next
    })
  }
  const auditIdFor = (slug: Wire) => `fc-repo-au-${domSafe(slug)}`
  const editorIdFor = (slug: Wire) => `fc-repo-ed-${domSafe(slug)}`
  const editingSlug = repos.some((r: Wire) => r.slug === editing) ? editing : null
  // `auto` resolves the same for every repo (a host capability probe), so any
  // repo currently on `auto` tells us what inheriting/choosing `auto` resolves to.
  const autoResolved = repos.find((r: Wire) => r.effective_design_provider === 'auto' && r.resolved_design_provider)?.resolved_design_provider || null

  const rows = []
  for (const r of repos) {
    const open = editingSlug === r.slug
    const audit = audits[r.slug] || null
    rows.push(jsx(RepoRow, {
      key: `row:${r.slug}`,
      repo: r,
      defaults,
      editing: open,
      busy: saving,
      audit,
      auditId: auditIdFor(r.slug),
      onAudit: () => (audit && audit.status !== 'busy' ? closeAudit(r.slug) : audit ? null : runAudit(r)),
      editorId: editorIdFor(r.slug),
      buttonRef: (el: Wire) => { editButtons.current[r.slug] = el },
      onEdit: () => {
        if (saving) return
        if (open) close(r.slug)
        else setEditing(r.slug)
      }
    }))
    if (open) {
      rows.push(jsx(RepoEditor, {
        key: `ed:${r.slug}`,
        ctx,
        repo: r,
        defaults,
        autoResolved,
        reposQ,
        editorId: editorIdFor(r.slug),
        saving,
        setSaving,
        onClose: () => close(r.slug),
        onSaved: () => close(r.slug)
      }))
    }
    if (audit) {
      rows.push(jsx(AuditDrawer, { key: `au:${r.slug}`, repo: r, audit, id: auditIdFor(r.slug), onRun: () => runAudit(r), onClose: () => closeAudit(r.slug) }))
    }
  }

  const col = (c: Wire) => jsx('col', { key: c, className: c })
  const mono = (v: Wire) => jsx('b', { className: 'fc-mono', children: v })
  const roundsDefault = defaults.max_fix_rounds
  return jsxs('div', {
    className: 'fc-sec fc-repos-sec',
    children: [
      jsxs('div', {
        className: 'fc-sec-head',
        children: [
          jsxs('div', {
            children: [
              jsx('h2', { children: 'Registered repositories' }),
              jsxs('p', {
                className: 'fc-sec-sub',
                'data-field': 'defaults',
                children: [
                  'Global defaults: merge ', mono(defaults.merge_policy || 'auto'),
                  ' · publish ', mono(resolvePublishPolicy({}, defaults) || 'unknown'),
                  ' · ', roundsDefault == null ? 'default retries' : plural(roundsDefault, 'retry', 'retries'),
                  ' · design ', mono(`${defaults.design_provider || 'auto'} (${defaults.design_approval || 'ask'})`),
                  ' · rigor ', mono(defaults.default_rigor || 'standard'),
                  ...(hasCiPreGate({}, defaults) ? [' · CI pre-gate ', mono(resolveGateVerifyOnCi({}, defaults).effective || 'unknown')] : [])
                ]
              })
            ]
          }),
          jsxs('span', {
            className: 'fc-legend',
            children: [
              jsx('span', { key: 's', className: 'fc-tag fc-tag--set', children: 'override' }),
              jsx('span', { key: 'i', className: 'fc-tag fc-tag--inherit', children: 'inherited' })
            ]
          })
        ]
      }),
      jsx('div', {
        className: 'fc-repos-wrap',
        children: jsxs('table', {
          className: 'fc-table fc-repos',
          children: [
            jsxs('colgroup', {
              children: ['fc-col-repo', 'fc-col-branch', 'fc-col-gates', 'fc-col-design', 'fc-col-rigor', 'fc-col-act'].map(col)
            }),
            jsx('thead', {
              children: jsxs('tr', {
                children: [
                  jsx('th', { key: 'r', scope: 'col', children: 'Repository' }),
                  jsx('th', { key: 'b', scope: 'col', children: 'Branch' }),
                  jsxs('th', { key: 'g', scope: 'col', title: 'Merge policy · publish policy · max retries · CI pre-gate', children: ['PR gates', jsx('span', { key: 's', className: 'fc-th-sub', children: 'merge · publish · retries · CI' })] }),
                  jsx('th', { key: 'd', scope: 'col', title: 'Design provider · design approval', children: 'Design' }),
                  jsx('th', { key: 'g2', scope: 'col', children: 'Rigor' }),
                  jsx('th', { key: 'a', scope: 'col', className: 'fc-act', children: 'Harness & actions' })
                ]
              })
            }),
            jsx('tbody', { children: rows })
          ]
        })
      })
    ]
  })
}

// ---------------------------------------------------------------------------
// Decision Trail (approved Phase 1b design: design/DESIGN.md). GET /trail feeds
// both the /factonio TrailSection and the sidebar strips / card drawers through
// one shared query key; filtering happens client-side.
// ---------------------------------------------------------------------------

const TRAIL_LIMIT = 200
const TRAIL_QUERY_KEY = ['factonio', 'trail', TRAIL_LIMIT]
const TRAIL_PHASE_ORDER = ['define', 'design', 'implement', 'verify', 'publish', 'gate', 'merge', 'intake', 'harness', 'eval', 'escape', 'watchdog']
// Phase filter runs (delivery | Wave 5 | safety), separated in the bar.
const TRAIL_PHASE_GROUPS = [['define', 'design', 'implement', 'verify', 'publish', 'gate', 'merge'], ['intake', 'harness', 'eval'], ['escape', 'watchdog']]
const TRAIL_TONE: Readonly<Record<string, string>> = {
  merged: 'ok', pass: 'ok', approved: 'ok', ready: 'ok', published: 'ok',
  synthesized: 'ok', verified_fix: 'ok', decided: 'ok', clean: 'ok',
  fail: 'bad', reject: 'bad', stalled: 'bad', dead_worker: 'bad', blocked: 'bad', refused: 'bad', error: 'bad',
  stop_the_line: 'bad', fix_incomplete: 'bad', no_winner: 'bad', proof_failed: 'bad', product_regression: 'bad',
  inconclusive: 'warn', pending: 'warn', pivot: 'warn', escape: 'warn',
  flaky: 'warn', not_reproduced: 'warn', tie: 'warn', harness_gap: 'warn', doc_drift: 'warn',
  spawned: 'info', recorded: 'info', queued: 'info',
  actionable: 'info', no_action: 'info', superseded: 'info', abandoned: 'warn', archived: 'info'
}
const TRAIL_SB_TONE: Readonly<Record<string, string>> = { ok: 'pass', bad: 'reject', warn: 'warn', info: 'info' }
const TRAIL_ACTOR_ICON = { orchestrator: 'dash', worker: 'running', watchdog: 'queued', human: 'person', eval: 'split' }
const TRAIL_KNOWN_EVIDENCE = new Set(['pr_number', 'head_sha', 'patch_id', 'tests_passed', 'tests_failed', 'escaped_from', 'side_effect_age_s', 'worker_pid', 'card_id', 'branch', 'base_branch', 'draft'])
const GH_SLUG = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/

const resultTone = (r: Wire) => TRAIL_TONE[String(r || '').toLowerCase()] || null

// Decision History titles for the common codes (DESIGN.md); everything else is humanized.
const DECISION_TITLES: Readonly<Record<string, string>> = {
  pr_gate: 'PR gate check', bootstrap_verify: 'Bootstrap verify', merge_pr: 'PR merged', publish_pr: 'Publish PR',
  start_workstream: 'Start workstream', approve_design: 'Design approved', request_design_revision: 'Design revision requested',
  verify_diff_verdict: 'Code check verdict', verify_blackbox_verdict: 'Behavior check verdict', verify_panel_consensus: 'Panel consensus', escape_detected: 'Escape detected',
  harness_audit: 'Harness audit', spawn_verify: 'Spawn verification', spawn_implement: 'Spawn build',
  arena_synthesis: 'Arena synthesis', gate_policy_change: 'Gate policy change', override_gate: 'Human gate override',
  close_pr: 'PR closed', archive_workstream: 'Workstream archived',
  deterministic_verify: 'Automated checks'
}
// "pr_merged" -> "PR merged"
function humanDecision(code: Wire) {
  if (Object.hasOwn(DECISION_TITLES, String(code))) return DECISION_TITLES[code]
  const s = String(code || '').replace(/_/g, ' ').trim()
  return (s.charAt(0).toUpperCase() + s.slice(1)).replace(/\b(pr|Pr)\b/g, 'PR')
}

// trail.db stores microsecond ISO timestamps; Date.parse needs milliseconds.
function trailMs(ts: Wire) {
  const ms = Date.parse(String(ts || '').replace(/(\.\d{3})\d+/, '$1'))
  return Number.isNaN(ms) ? null : ms
}
function fmtTrailClock(ts: Wire) {
  const ms = trailMs(ts)
  return ms == null ? '—' : new Date(ms).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false })
}
function fmtTrailWhen(ts: Wire) {
  const ms = trailMs(ts)
  if (ms == null) return String(ts || '—')
  return `${new Date(ms).toLocaleDateString([], { month: 'short', day: 'numeric' })} · ${fmtTrailClock(ts)}`
}
function fmtAgo(ts: Wire, now = Date.now()) {
  const ms = trailMs(ts)
  if (ms == null) return ''
  const m = Math.round((now - ms) / 60000)
  if (m < 1) return 'just now'
  if (m < 60) return `${m}m ago`
  if (m < 1440) return `${Math.floor(m / 60)}h ${m % 60}m ago`
  return `${Math.floor(m / 1440)}d ago`
}
function fmtIdle(seconds: Wire) {
  const s = Math.max(0, Math.round(Number(seconds) || 0))
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.round(s / 60)}m`
  return `${Math.floor(s / 3600)}h ${Math.round((s % 3600) / 60)}m`
}
const shortId = (id: Wire) => String(id || '').slice(0, 10)

// Newest first; ties keep the API order (already newest-first by ts, rowid).
function trailDecisions(data: Wire) {
  const list = Array.isArray(data?.decisions) ? data.decisions.filter((d: Wire) => d && typeof d === 'object' && d.id) : []
  return list.map((d: Wire, i: Wire) => [d, i]).sort((a: Wire, b: Wire) => (trailMs(b[0].ts) ?? 0) - (trailMs(a[0].ts) ?? 0) || a[1] - b[1]).map((x: Wire) => x[0])
}

// GitHub owner/repo for a decision's repo_slug: registered repo mapping first,
// then a literal "owner/repo" slug. Anything else gets no PR link.
function trailGithubRepo(slug: Wire, ghBySlug: Wire) {
  const s = String(slug || '')
  const mapped = ghBySlug?.[s]
  if (mapped && GH_SLUG.test(mapped)) return mapped
  return GH_SLUG.test(s) ? s : null
}

// Information barrier, client side: drop anything that mentions holdout scenarios. Text is
// NFKC-folded and stripped of ANSI escapes and control/format characters first, so fullwidth,
// zero-width or escape-split spellings cannot slip past the match. Fails closed on nesting.
const HOLDOUT_RE = /holdout/i
const ANSI_RE = /\x1b\[[0-9;?]*[ -/]*[@-~]/g
const barrierText = (s: Wire) => String(s).normalize('NFKC').replace(ANSI_RE, '').replace(/[\p{Cc}\p{Cf}]/gu, '')
function mentionsHoldout(v: Wire, depth = 0): boolean {
  if (v == null || typeof v === 'boolean') return false
  if (typeof v === 'string' || typeof v === 'number' || typeof v === 'bigint') return HOLDOUT_RE.test(barrierText(v))
  if (depth > 6) return true
  if (Array.isArray(v)) return v.some(x => mentionsHoldout(x, depth + 1))
  if (typeof v === 'object') return Object.entries(v).some(([k, x]) => mentionsHoldout(k, depth + 1) || mentionsHoldout(x, depth + 1))
  return false
}
const safeEvidence = (e: Wire) => Object.fromEntries(Object.entries(e).filter(([k, v]) => !mentionsHoldout(k) && !mentionsHoldout(v)))
const barrierStr = (v: Wire) => (typeof v === 'string' && v.trim() && !mentionsHoldout(v) ? v : null)
// Basename only: a report path is never rendered with its directory.
function safeBasename(p: Wire) {
  const s = barrierStr(p)
  if (!s) return null
  return barrierStr(s.split(/[\\/]/).filter(Boolean).pop() || '')
}

const evidenceList = (v: Wire) => (Array.isArray(v) ? v.filter(x => x != null && x !== '') : [])
const evidenceCount = (v: Wire) => (Array.isArray(v) ? evidenceList(v).length : Number.isSafeInteger(v) && v > 0 ? v : 0)
const isArenaDecision = (d: Wire, e: Wire) => /(^|_)arena(_|$)/.test(String(d?.decision || '')) || (e.arena_id != null && e.arena_id !== '')
const isIntakeDecision = (d: Wire) => /^issue_intake/.test(String(d?.decision || ''))

// Wave 5 structured pills (start_workstream, arena, issue intake, skill eval). Marks handled keys in `used`.
function wave5Pills(d: Wire, e: Wire, gh: Wire, used: Wire) {
  const out: Wire[] = []
  const has = (k: Wire) => e[k] != null && e[k] !== ''
  const add = (key: Wire, pill: Wire, keys = [key]) => {
    keys.forEach(k => used.add(k))
    out.push({ key, title: `${key} ${Array.isArray(e[key]) ? e[key].join(', ') : e[key]}`, ...pill })
  }
  const short = (v: Wire) => String(v).slice(0, 32)
  if (d?.decision === 'start_workstream') {
    used.add('kind'); used.add('read_only')
    if (has('kind') && typeof e.kind === 'string') add('kind', { label: 'mode', text: short(e.kind), tone: 'info' })
    if (e.read_only === true) add('read_only', { text: 'read-only', tone: 'warn' })
  }
  if (isArenaDecision(d, e)) {
    if (has('arena_id') && typeof e.arena_id !== 'object') add('arena_id', { label: 'arena', text: short(e.arena_id) })
    if (has('target') && typeof e.target !== 'object') add('target', { label: 'target', text: short(e.target) })
    if (Array.isArray(e.candidates) && e.candidates.length) {
      const vendors = e.candidates.map((c: Wire) => (c && typeof c === 'object' ? c.vendor : c)).filter((v: Wire) => typeof v === 'string' && v)
      const text = vendors.length && vendors.length <= 3 && vendors.length === e.candidates.length ? vendors.join(' · ') : String(e.candidates.length)
      add('candidates', { label: 'candidates', text: short(text), title: `candidates ${vendors.join(', ') || e.candidates.length}` })
    }
    if (has('judge_vendor') && typeof e.judge_vendor !== 'object') add('judge_vendor', { label: 'judge', text: short(e.judge_vendor) })
  }
  if (isIntakeDecision(d)) {
    if (has('issue_number')) {
      const n = Number(e.issue_number)
      const repo = gh || (typeof e.repo === 'string' && GH_SLUG.test(e.repo) ? e.repo : null)
      const href = repo && Number.isSafeInteger(n) && n > 0 ? `https://github.com/${repo}/issues/${n}` : null
      add('issue_number', href
        ? { text: `#${n}`, href, title: `Open ${repo} issue #${n}` }
        : { label: 'issue', text: `#${short(e.issue_number)}` })
    }
    if (has('verdict') && typeof e.verdict !== 'object') {
      const v = String(e.verdict)
      add('verdict', { label: 'verdict', text: short(v), tone: v === 'verified_fix' ? 'ok' : v === 'fix_incomplete' ? 'bad' : undefined })
    }
    for (const [key, text, tone] of [['stop_the_line', 'stop the line', 'bad'], ['actionable', 'actionable', 'info']] as const) {
      used.add(key)
      const n = Array.isArray(e[key]) ? evidenceList(e[key]).length : 0
      if (e[key] === true || n) add(key, { text: n ? `${text} ${n}` : text, tone })
    }
    used.add('counts')
    const issues = evidenceCount(e.issue_numbers) ||
      (e.counts && typeof e.counts === 'object' && !Array.isArray(e.counts) ? Object.values<Wire>(e.counts).reduce((s: number, x) => s + (Number.isSafeInteger(x) && x > 0 ? x : 0), 0) : 0)
    if (issues || has('issue_numbers')) add('issue_numbers', { label: 'issues', text: String(issues), title: `issues ${issues}` }, ['issue_numbers', 'counts'])
  }
  if (d?.decision === 'skill_eval') {
    used.add('verdict')
    const winner = has('winner_label') ? e.winner_label : e.winner
    used.add('winner'); used.add('winner_label')
    if (winner != null && winner !== '' && winner !== 'none' && typeof winner !== 'object') {
      add(has('winner_label') ? 'winner_label' : 'winner', { label: 'winner', text: short(winner), tone: winner === 'tie' ? 'warn' : 'ok' }, ['winner', 'winner_label'])
    }
    const dq = Array.isArray(e.disqualified) ? evidenceList(e.disqualified).filter(x => typeof x !== 'object') : (has('disqualified') && typeof e.disqualified !== 'object' && e.disqualified !== false ? [e.disqualified] : [])
    used.add('disqualified')
    if (dq.length) add('disqualified', { label: 'disqualified', text: short(dq.join(', ')), tone: 'bad' })
    if (has('eval_phase') && typeof e.eval_phase !== 'object') add('eval_phase', { label: 'eval phase', text: short(e.eval_phase) })
    if (has('decided_by') && typeof e.decided_by !== 'object') add('decided_by', { label: 'decided by', text: short(e.decided_by) })
  }
  return out
}

// `deterministic_verify` (Automated checks) pills, in order: PR or branch → base, Harness, Formal, CI,
// Fast-path, short SHA. Only enums and the target reach a pill; the receipt's objects never fall through.
const AC_TONE: Readonly<Record<string, string>> = { pass: 'ok', fail: 'bad', pending: 'warn', skipped: 'muted' }
function automatedChecksPills(e: Wire, prPill: Wire) {
  const out = prPill ? [prPill] : []
  if (!prPill && typeof e.branch === 'string' && e.branch) {
    const base = typeof e.base_branch === 'string' && e.base_branch ? ` → ${e.base_branch}` : ''
    out.push({ key: 'branch', text: `${e.branch.slice(0, 48)}${base}`, title: `Branch ${e.branch}${base}` })
  }
  const st = (key: Wire, label: Wire, full: Wire, v: Wire, extra = '') => {
    const s = statusOf(v)
    if (typeof s === 'string' && CHECK_STATUSES.has(s)) out.push({ key, label, text: s, tone: AC_TONE[s], title: `${full} ${s}${extra}` })
  }
  const policy = statusOf(e.ci_gate) !== undefined && CI_PREGATE_OPTIONS.includes(e.ci_gate?.policy) ? e.ci_gate.policy : null
  st('harness', 'Harness', 'Harness', e.local_layer_a)
  st('formal', 'Formal', 'Formal Check', e.formal_spec)
  st('ci', 'CI', 'GitHub CI', e.ci_gate, policy ? ` · CI pre-gate ${policy}` : '')
  if (e.blackbox_mode === 'layer_a_deterministic') out.push({ key: 'fast', text: 'Fast-path', tone: 'info', title: 'Behavior Check covered by Harness' })
  if (typeof e.head_sha === 'string' && e.head_sha) out.push({ key: 'head_sha', text: e.head_sha.slice(0, 7), title: 'Commit' })
  return out
}

// Ordered evidence pills: { key, text, label?, tone?, href?, title }.
function evidencePills(d: Wire, gh: Wire) {
  const raw = d?.evidence && typeof d.evidence === 'object' && !Array.isArray(d.evidence) ? d.evidence : {}
  const e = safeEvidence(raw)
  const has = (k: Wire) => e[k] != null && e[k] !== ''
  const out = []
  if (d?.decision === 'deterministic_verify') {
    const n = Number(e.pr_number)
    const ok = has('pr_number') && Number.isSafeInteger(n) && n > 0
    const href = ok && gh ? `https://github.com/${gh}/pull/${n}` : null
    return automatedChecksPills(e, ok ? { key: 'pr_number', text: `PR #${n}`, href, title: href ? `Open ${gh}#${n}` : `PR #${n}` } : null)
  }
  if (has('pr_number')) {
    const n = Number(e.pr_number)
    const href = gh && Number.isSafeInteger(n) && n > 0 ? `https://github.com/${gh}/pull/${n}` : null
    out.push({ key: 'pr_number', text: `PR #${e.pr_number}`, href, title: href ? `Open ${gh}#${n}` : `pr_number ${e.pr_number}` })
  }
  if (has('head_sha')) out.push({ key: 'head_sha', text: String(e.head_sha).slice(0, 7), title: `head_sha ${e.head_sha}` })
  const hasBase = has('base_branch') && typeof e.base_branch !== 'object'
  if (has('branch') && typeof e.branch !== 'object') {
    out.push({
      key: 'branch',
      label: 'branch',
      text: String(e.branch).slice(0, 48) + (hasBase ? ` → ${e.base_branch}` : ''),
      title: `branch ${e.branch}` + (hasBase ? ` → base ${e.base_branch}` : '')
    })
  } else if (hasBase) {
    out.push({ key: 'base_branch', label: 'base branch', text: String(e.base_branch).slice(0, 32), title: `base_branch ${e.base_branch}` })
  }
  if (e.draft === true) out.push({ key: 'draft', text: 'draft', title: 'draft true' })
  if (has('patch_id')) out.push({ key: 'patch_id', label: 'patch-id', text: String(e.patch_id).slice(0, 7), title: `patch_id ${e.patch_id}` })
  if (has('tests_passed')) out.push({ key: 'tests_passed', text: `${e.tests_passed} pass`, tone: 'ok', title: `tests_passed ${e.tests_passed}` })
  if (has('tests_failed') && Number(e.tests_failed) !== 0) out.push({ key: 'tests_failed', text: `${e.tests_failed} fail`, tone: 'bad', title: `tests_failed ${e.tests_failed}` })
  if (has('escaped_from')) out.push({ key: 'escaped_from', label: 'escaped from', text: String(e.escaped_from), title: `escaped_from ${e.escaped_from}` })
  if (has('side_effect_age_s')) out.push({ key: 'side_effect_age_s', label: 'idle', text: fmtIdle(e.side_effect_age_s), tone: 'bad', title: `side_effect_age_s ${e.side_effect_age_s}` })
  if (has('worker_pid')) out.push({ key: 'worker_pid', label: 'pid', text: String(e.worker_pid), title: `worker_pid ${e.worker_pid}` })
  if (has('card_id')) out.push({ key: 'card_id', text: String(e.card_id), title: `card_id ${e.card_id}` })
  const used = new Set()
  out.push(...wave5Pills(d, e, gh, used))
  for (const [k, v] of Object.entries(e)) {
    if (TRAIL_KNOWN_EVIDENCE.has(k) || used.has(k) || v == null || v === '' || typeof v === 'object') continue
    out.push({ key: k, label: k.replace(/_/g, ' '), text: String(v).slice(0, 32), title: `${k} ${v}` })
  }
  return out
}

const prefersReducedMotion = () => {
  try { return !!globalThis.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches } catch { return false }
}

// `?tenant=` from the hash route (`#/factonio?tenant=…`) or the plain search string.
function routeQueryParam(name: Wire) {
  try {
    const loc = globalThis.location
    const hash = String(loc?.hash || '')
    const q = hash.includes('?') ? hash.slice(hash.indexOf('?') + 1) : String(loc?.search || '').replace(/^\?/, '')
    return new URLSearchParams(q).get(name) || null
  } catch {
    return null
  }
}

function retryQuery(query: Wire, queryClient: Wire, queryKey: Wire) {
  if (typeof query?.refetch === 'function') return query.refetch()
  if (typeof queryClient?.invalidateQueries === 'function') return queryClient.invalidateQueries({ queryKey })
  return null
}

function trailWsLabel(tenant: Wire, ghRepos: Wire) {
  return wsName(tenant, ghRepos).slug
}

// ---------------------------------------------------------------------------
// Decision History (approved Phase 1b design `d_889fc8b89d65`): Attention banner from
// GET /trail/audit, signal presets, routine-tick folding, inline supersession chains, the
// Evidence Inspector and confirmation-gated human decisions (POST /trail/decisions).
// ---------------------------------------------------------------------------

const ROUTINE_DECISIONS = new Set(['pr_gate', 'bootstrap_verify'])
// Mirrors trail.py `_routine_sql`: these results keep a routine code visible under Key Decisions.
const ROUTINE_KEEP_RESULTS = new Set(['proof_failed', 'product_regression', 'error', 'refused', 'escalated'])
const ATTENTION_RESULTS = new Set(['fail', 'reject', 'blocked', 'escalated', 'needs_input', 'inconclusive', 'conflict', 'proof_failed', 'refused', 'error', 'stalled', 'dead_worker', 'stop_the_line', 'product_regression', 'changes_requested', 'fix_incomplete'])
const TIER1_RESULTS = new Set(['fail', 'reject', 'product_regression', 'refused', 'proof_failed', 'stalled', 'inconclusive'])
const AUDIT_KINDS = ['gate_loosening', 'unclosed_escalation', 'weak_evidence', 'missing_evidence']
const AUDIT_KIND_LABEL: Readonly<Record<string, string>> = { gate_loosening: 'gate loosening', missing_evidence: 'missing evidence', weak_evidence: 'weak evidence', unclosed_escalation: 'unclosed escalation' }
const AUDIT_SEVERITY: Readonly<Record<string, string>> = { gate_loosening: 'high', unclosed_escalation: 'medium', weak_evidence: 'medium', missing_evidence: 'low' }
const HUMAN_DECISION_PHASES = ['define', 'design', 'implement', 'verify', 'publish', 'gate', 'merge', 'intake', 'harness', 'eval', 'escape', 'watchdog', 'retro']
const TRAIL_PHASE_OPTGROUPS = [['Delivery', TRAIL_PHASE_GROUPS[0]], ['Factory', TRAIL_PHASE_GROUPS[1]], ['Signals', TRAIL_PHASE_GROUPS[2]]]
// `attention` stays the wire value (`?signal=attention`); the label reads Flagged.
const SIGNAL_PRESETS = [['key', 'Key Decisions'], ['attention', 'Flagged'], ['all', 'All']]
const DECISION_PRESETS = ['approve_design', 'request_design_revision', 'override_gate', 'accept_risk', 'start_workstream']
const EVIDENCE_MAX_BYTES = 16 * 1024
const TENANT_SLUG_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/
const DH_PAGE = 60
const DH_MAX_LIMIT = 1000
const low = (v: Wire) => String(v ?? '').trim().toLowerCase()
const utf8Bytes = (s: Wire) => (typeof TextEncoder === 'function' ? new TextEncoder().encode(String(s)).length : unescape(encodeURIComponent(String(s))).length)

// Routine tick (the server `signal=key` exclusion): a non-human pr_gate / bootstrap_verify row that
// supersedes nothing, is not an escape/retro and did not fail hard.
function isRoutineDecision(d: Wire) {
  return !!d && ROUTINE_DECISIONS.has(low(d.decision)) && low(d.actor) !== 'human' && !d.supersedes_id &&
    low(d.phase) !== 'escape' && low(d.phase) !== 'retro' && !ROUTINE_KEEP_RESULTS.has(low(d.result))
}

// Client mirror of `signal=attention`: active rows with an audit finding, or non-routine escapes,
// watchdog rows and escalating / failing results.
function isAttentionDecision(d: Wire, auditIds: Wire) {
  if (!d || d.is_superseded) return false
  if (auditIds?.has?.(d.id)) return true
  if (isRoutineDecision(d)) return false
  const phase = low(d.phase)
  return phase === 'escape' || phase === 'watchdog' || ATTENTION_RESULTS.has(low(d.result))
}

// 1 Attention, 2 Key, 3 Routine (DESIGN.md §1.6).
function trailTier(d: Wire, auditIds: Wire) {
  if (!d) return 2
  if (auditIds?.has?.(d.id) || ['escape', 'watchdog'].includes(low(d.phase)) || TIER1_RESULTS.has(low(d.result)) || /override|policy/.test(low(d.decision))) return 1
  return isRoutineDecision(d) ? 3 : 2
}

// Case-insensitive keyword match over the public row text. A query naming holdout never matches,
// so search cannot probe what the barrier withheld.
function decisionMatchesQuery(d: Wire, q: Wire) {
  const needle = String(q ?? '').trim().toLowerCase()
  if (!needle) return true
  if (!d || mentionsHoldout(needle)) return false
  let ev = ''
  try { ev = JSON.stringify(stripHoldout(d.evidence ?? {})) } catch { ev = '' }
  return [d.decision, humanDecision(d.decision), d.why, d.result, d.card_id, d.tenant, d.repo_slug, d.id, d.phase, phaseDisplayLabel(d.phase), d.actor, ev]
    .some(v => typeof v === 'string' && !mentionsHoldout(v) && v.toLowerCase().includes(needle))
}

// Recursively drop holdout-referencing keys and values (client-side information barrier).
function stripHoldout(v: Wire, depth = 0): Wire {
  if (v == null || typeof v === 'boolean' || typeof v === 'number') return v
  if (typeof v === 'string') return mentionsHoldout(v) ? undefined : v
  if (depth > 6) return undefined
  if (Array.isArray(v)) return v.map(x => stripHoldout(x, depth + 1)).filter(x => x !== undefined)
  if (typeof v === 'object') {
    const out: Record<string, Wire> = {}
    for (const [k, x] of Object.entries(v)) {
      if (mentionsHoldout(k)) continue
      const y = stripHoldout(x, depth + 1)
      if (y !== undefined) out[k] = y
    }
    return out
  }
  return undefined
}

const pad2 = (n: Wire) => String(n).padStart(2, '0')
function dayKeyOfMs(ms: Wire) {
  const t = new Date(ms)
  return `${t.getFullYear()}-${pad2(t.getMonth() + 1)}-${pad2(t.getDate())}`
}
function trailDayKey(ts: Wire) {
  const ms = trailMs(ts)
  return ms == null ? 'unknown' : dayKeyOfMs(ms)
}
// "Today · Nov 27", "Yesterday · Nov 26", then the ISO date.
function trailDayLabel(key: Wire, now = Date.now()) {
  if (key === 'unknown') return 'Unknown date'
  const [y, m, d] = key.split('-').map(Number)
  const short = new Date(y, m - 1, d).toLocaleDateString([], { month: 'short', day: 'numeric' })
  if (key === dayKeyOfMs(now)) return `Today · ${short}`
  if (key === dayKeyOfMs(now - 86400000)) return `Yesterday · ${short}`
  return key
}

function foldSummary(run: Wire) {
  const passed = run.filter((d: Wire) => resultTone(d.result) === 'ok').length
  const blocked = run.filter((d: Wire) => resultTone(d.result) === 'bad').length
  return {
    kind: 'fold',
    key: `fold:${run[0].id}`,
    decision: low(run[0].decision),
    phase: String(run[0].phase || ''),
    rows: run,
    count: run.length,
    passed,
    blocked,
    other: run.length - passed - blocked,
    from: fmtTrailClock(run[run.length - 1].ts),
    to: fmtTrailClock(run[0].ts)
  }
}

// Newest-first rows -> [{ kind: 'row', d } | { kind: 'fold', ... }]: two or more consecutive routine
// rows with the same decision code on the same calendar day fold into one summary chip.
function foldRoutineDecisions(rows: Wire, isRoutine = isRoutineDecision) {
  const list = Array.isArray(rows) ? rows.filter(Boolean) : []
  const out = []
  for (let i = 0; i < list.length;) {
    const d = list[i]
    if (isRoutine(d)) {
      const code = low(d.decision)
      const day = trailDayKey(d.ts)
      let j = i + 1
      while (j < list.length && isRoutine(list[j]) && low(list[j].decision) === code && trailDayKey(list[j].ts) === day) j++
      if (j - i >= 2) {
        out.push(foldSummary(list.slice(i, j)))
        i = j
        continue
      }
    }
    out.push({ kind: 'row', d })
    i++
  }
  return out
}

function foldText(f: Wire) {
  const parts = [`${f.passed} passed`]
  if (f.blocked) parts.push(`${f.blocked} blocked`)
  if (f.other) parts.push(`${f.other} other`)
  return { lead: `${f.count} routine ${f.decision} checks`, detail: parts.join(', '), span: f.from === f.to ? f.to : `${f.from}–${f.to}` }
}

// Calendar-day groups (sticky headers) of folded rows.
function groupTrailRows(rows: Wire, now = Date.now()) {
  const days: Wire[] = []
  for (const d of Array.isArray(rows) ? rows : []) {
    if (!d) continue
    const key = trailDayKey(d.ts)
    let day = days[days.length - 1]
    if (!day || day.key !== key) {
      day = { key, rows: [] }
      days.push(day)
    }
    day.rows.push(d)
  }
  return days.map(day => ({ key: day.key, label: trailDayLabel(day.key, now), count: day.rows.length, items: foldRoutineDecisions(day.rows) }))
}

// { [correctionId]: { priors: [nearest original first ...], missing: [ids not loaded] } }. Follows
// `supersedes_id` transitively; a cycle or a 50-hop chain stops instead of looping.
function buildSupersessionChains(rows: Wire) {
  const byId = new Map()
  for (const d of Array.isArray(rows) ? rows : []) if (d && d.id && !byId.has(d.id)) byId.set(d.id, d)
  const chains: Record<string, Wire> = {}
  for (const d of byId.values()) {
    if (!d.supersedes_id) continue
    const priors = []
    const missing = []
    const seen = new Set([d.id])
    let id = d.supersedes_id
    while (id && !seen.has(id) && priors.length < 50) {
      seen.add(id)
      const p = byId.get(id)
      if (!p) {
        missing.push(String(id))
        break
      }
      priors.push(p)
      id = p.supersedes_id
    }
    chains[d.id] = { priors, missing }
  }
  return chains
}

// GET /trail/audit -> { available, clean, findings, counts, inspected, ids, byId }. Anything that is not
// an audit payload (404/503 on older or broken backends) reads as unavailable: no banner, no pill.
function summarizeTrailAudit(data: Wire, error: Wire) {
  const none = { available: false, clean: false, findings: [], counts: [], inspected: null, ids: new Set(), byId: new Map() }
  if (error || !data || typeof data !== 'object' || Array.isArray(data) || !Array.isArray(data.findings) || data.ok === false) return none
  const findings: Wire[] = []
  for (const f of data.findings) {
    if (!f || typeof f !== 'object' || !AUDIT_KIND_LABEL[f.kind]) continue
    const id = barrierStr(f.decision_id)
    if (!id) continue
    const sev = ['high', 'medium', 'low'].includes(f.severity) ? f.severity : AUDIT_SEVERITY[f.kind]
    findings.push({ kind: f.kind, label: AUDIT_KIND_LABEL[f.kind], decisionId: id, message: barrierStr(f.message) || AUDIT_KIND_LABEL[f.kind], severity: sev, decision: barrierStr(f.decision) })
  }
  const counts = AUDIT_KINDS.map(k => [k, findings.filter(f => f.kind === k).length] as const).filter(([, n]) => n > 0)
  const byId = new Map()
  for (const f of findings) {
    if (!byId.has(f.decisionId)) byId.set(f.decisionId, [])
    byId.get(f.decisionId).push(f)
  }
  const inspected = Number.isSafeInteger(data.inspected) && data.inspected >= 0 ? data.inspected : null
  return { available: true, clean: findings.length === 0, findings, counts, inspected, ids: new Set(byId.keys()), byId }
}

// `14 shown · 10 routine · 2 superseded hidden`; zero parts are omitted.
function formatDecisionCountMeta({ shown, routineHidden, supersededHidden }: { shown?: Wire; routineHidden?: Wire; supersededHidden?: Wire } = {}) {
  const n = (v: Wire) => (Number.isSafeInteger(v) && v > 0 ? v : 0)
  const hidden = [n(routineHidden) ? `${n(routineHidden)} routine` : null, n(supersededHidden) ? `${n(supersededHidden)} superseded` : null].filter(Boolean)
  return `${n(shown)} shown${hidden.length ? ` · ${hidden.join(' · ')} hidden` : ''}`
}

function trailPath({ tenant, limit = TRAIL_LIMIT, signal, q }: { tenant?: Wire; limit?: Wire; signal?: Wire; q?: Wire } = {}) {
  const parts = []
  if (tenant) parts.push(`tenant=${encodeURIComponent(tenant)}`)
  parts.push(`limit=${limit}`)
  if (signal && signal !== 'all') parts.push(`signal=${encodeURIComponent(signal)}`)
  if (q) parts.push(`q=${encodeURIComponent(q)}`)
  return `/trail?${parts.join('&')}`
}

// At most 3 scan-line pills in a fixed order (PR, branch -> base, head sha, then the first other key)
// plus the number of further safe evidence keys left for the inspector.
const SCAN_ORDER = ['pr_number', 'branch', 'base_branch', 'head_sha']
function scanEvidence(d: Wire, gh: Wire, max = 3) {
  const pills = evidencePills(d, gh)
  // Automated checks keep their fixed order: the target plus Harness, Formal and CI stay visible.
  if (d?.decision === 'deterministic_verify') return { top: pills.slice(0, max + 1), more: Math.max(0, pills.length - max - 1) }
  const ranked = [...pills].sort((a, b) => {
    const ra = SCAN_ORDER.indexOf(a.key)
    const rb = SCAN_ORDER.indexOf(b.key)
    return (ra < 0 ? 99 : ra) - (rb < 0 ? 99 : rb)
  })
  const top = ranked.slice(0, max)
  const covered = new Set(top.map(p => p.key))
  if (covered.has('branch')) covered.add('base_branch')
  const raw = d?.evidence && typeof d.evidence === 'object' && !Array.isArray(d.evidence) ? safeEvidence(d.evidence) : {}
  const more = Object.keys(raw).filter(k => !covered.has(k) && raw[k] != null && raw[k] !== '').length
  return { top, more }
}

const ROW_TONE = (r: Wire) => resultTone(r) || undefined

// Log Human Decision / Supersede form: { field: message } for every invalid field.
function validateDecisionDraft(f: Wire) {
  const v = f || {}
  const errors: Record<string, Wire> = {}
  if (!String(v.decision ?? '').trim()) errors.decision = 'A decision code is required.'
  else if (/\s/.test(String(v.decision).trim())) errors.decision = 'Use a short code without spaces, e.g. override_gate.'
  if (!String(v.why ?? '').trim()) errors.why = 'Explain why; a future reader needs it.'
  if (!HUMAN_DECISION_PHASES.includes(v.phase)) errors.phase = 'Choose a phase.'
  const tenant = String(v.tenant ?? '').trim()
  if (tenant && (!TENANT_SLUG_RE.test(tenant) || tenant.includes('..'))) errors.tenant = 'Workstream must be a tenant slug (letters, digits, . _ -).'
  const ev = String(v.evidence ?? '').trim()
  if (ev) {
    let parsed
    try { parsed = JSON.parse(ev) } catch { parsed = undefined }
    if (parsed === undefined) errors.evidence = 'Evidence is not valid JSON.'
    else if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) errors.evidence = 'Evidence must be a JSON object.'
    else if (utf8Bytes(JSON.stringify(parsed)) > EVIDENCE_MAX_BYTES) errors.evidence = 'Evidence must be 16 KiB or less.'
  }
  return errors
}

// POST /trail/decisions body. `actor` is never sent: the server always records `human`.
function humanDecisionBody(f: Wire, target: Wire) {
  const v = f || {}
  const body: Record<string, Wire> = { decision: String(v.decision).trim(), phase: v.phase, why: String(v.why).trim(), confirmed: true }
  for (const k of ['result', 'repo', 'tenant', 'card_id']) {
    const s = String(v[k] ?? '').trim()
    if (s) body[k] = s
  }
  if (target?.id) body.supersedes_id = String(target.id)
  const ev = String(v.evidence ?? '').trim()
  if (ev) body.evidence = JSON.parse(ev)
  return body
}

function decisionDraftFor(target: Wire, tenant: Wire) {
  if (!target) return { phase: 'gate', decision: '', why: '', result: '', repo: '', tenant: tenant || '', card_id: '', evidence: '', confirm: false }
  return {
    phase: HUMAN_DECISION_PHASES.includes(target.phase) ? target.phase : 'gate',
    decision: `override_${String(target.decision || 'decision').replace(/^override_/, '')}`,
    why: '',
    result: '',
    repo: barrierStr(target.repo_slug) || '',
    tenant: barrierStr(target.tenant) || '',
    card_id: barrierStr(target.card_id) || '',
    evidence: '',
    confirm: false
  }
}

function invalidateKeys(queryClient: Wire, keys: Wire) {
  for (const queryKey of keys) {
    try { queryClient?.invalidateQueries?.({ queryKey }) } catch { /* refresh is best-effort */ }
  }
}

// Shared async-action state: { status: idle|busy|ok|error, result?, error? }; a newer run wins.
function useAction() {
  const [state, setState] = useState<Wire>({ status: 'idle' })
  const seq = useRef(0)
  const run = async (fn: Wire) => {
    const n = ++seq.current
    setState({ status: 'busy' })
    try {
      const result = await fn()
      if (n === seq.current) setState({ status: 'ok', result, at: Date.now() })
      return { ok: true, result }
    } catch (err) {
      const error = describeSaveError(err)
      if (n === seq.current) setState({ status: 'error', error })
      return { ok: false, error }
    }
  }
  return [state, run, setState] as const
}

function errorLine(error: Wire) {
  if (!error?.status) return 'Network error.'
  return `${error.status}: ${error.detail}`
}

// Shared modal shell: role=dialog + aria-modal, Escape and × close (blocked while busy), focus guards
// keep Tab / Shift+Tab inside (no DOM queries), focus restored to the trigger on close.
// lastRef may be one ref or a list (preferred first); guards skip disabled controls because native
// focus() is a no-op on them, and fall back to the dialog itself (tabIndex -1) when all are disabled.
function ConfirmModal({ id, title, sub, size, busy, onClose, initialFocusRef, lastRef, children, foot }: { id: Wire; title: Wire; sub: Wire; size: Wire; busy: Wire; onClose: Handler; initialFocusRef: Wire; lastRef: Wire; children: ReactNode; foot: Wire }) {
  const dialogRef = useRef<Wire>(null)
  const closeBtnRef = useRef<Wire>(null)
  const trigger = useRef<Wire>(undefined)
  if (trigger.current === undefined) trigger.current = globalThis.document?.activeElement || null
  const close = () => {
    if (busy) return
    onClose()
    try { trigger.current?.focus?.() } catch { /* trigger may be gone */ }
  }
  useEffect(() => {
    const el = initialFocusRef?.current || dialogRef.current
    try {
      el?.focus?.()
      if (el && typeof el.value === 'string' && typeof el.setSelectionRange === 'function' && el.tagName !== 'SELECT') el.setSelectionRange(el.value.length, el.value.length)
    } catch { /* focus is best-effort */ }
  }, [])
  useEffect(() => {
    // Disabling the focused control drops focus to <body>; keep it on the dialog while in flight.
    if (busy) try { dialogRef.current?.focus?.() } catch { /* focus is best-effort */ }
  }, [busy])
  const lastRefs = [].concat(lastRef || [])
  const focusEnabled = (refs: Wire) => {
    const el = refs.map((r: Wire) => r?.current).find((c: Wire) => c && !c.disabled) || dialogRef.current
    try { el?.focus?.() } catch { /* focus is best-effort */ }
  }
  const focusLast = () => focusEnabled([...lastRefs, closeBtnRef])
  const focusFirst = () => focusEnabled([closeBtnRef, initialFocusRef, ...lastRefs])
  const onKeyDown = (e: Wire) => {
    if (e?.key === 'Tab' && e.target && e.target === dialogRef.current) {
      e.preventDefault?.()
      if (e.shiftKey) focusLast()
      else focusFirst()
      return
    }
    if (e?.key !== 'Escape') return
    e.preventDefault?.()
    e.stopPropagation?.()
    close()
  }
  const guard = (edge: Wire) => jsx('span', {
    key: `guard-${edge}`,
    tabIndex: 0,
    'aria-hidden': 'true',
    'data-focus-guard': edge,
    className: 'fc-m-guard',
    onFocus: edge === 'start' ? focusLast : focusFirst
  })
  return jsx('div', {
    className: 'fc-m-scrim',
    onClick: (e: Wire) => { if (e?.target === e?.currentTarget) close() },
    children: jsxs('div', {
      className: 'fc-m',
      'data-size': size || undefined,
      'data-modal': id,
      role: 'dialog',
      'aria-modal': 'true',
      'aria-labelledby': `${id}-t`,
      'aria-busy': busy ? 'true' : undefined,
      tabIndex: -1,
      ref: dialogRef,
      onKeyDown,
      onClick: (e: Wire) => e?.stopPropagation?.(),
      children: [
        guard('start'),
        jsxs('div', {
          key: 'h',
          className: 'fc-m-h',
          children: [
            jsxs('div', { className: 'fc-m-ht', children: [jsx('h2', { id: `${id}-t`, children: title }), sub ? jsx('p', { children: sub }) : null] }),
            jsx('button', { type: 'button', className: 'fc-m-x', ref: closeBtnRef, 'data-action': 'close-modal', 'aria-label': 'Close dialog', disabled: busy, onClick: close, children: jsx(Icon, { name: 'x', size: 14 }) })
          ]
        }),
        jsx('div', { key: 'b', className: 'fc-m-b', children }),
        foot ? jsx('div', { key: 'f', className: 'fc-m-f', children: typeof foot === 'function' ? foot(close) : foot }) : null,
        guard('end')
      ]
    })
  })
}

function Banner({ tone, icon = 'attention', role, title, children, action }: { tone: Wire; icon?: Wire; role: Wire; title: Wire; children: ReactNode; action: Wire }) {
  return jsxs('div', {
    className: 'fc-banner',
    'data-tone': tone,
    role: role || (tone === 'bad' ? 'alert' : 'status'),
    children: [
      jsx(Icon, { key: 'i', name: icon, size: 13 }),
      jsxs('div', { key: 'b', className: 'fc-banner-body', children: [title ? jsx('b', { children: title }) : null, title && children ? ' ' : null, children] }),
      action || null
    ]
  })
}

const OPTIONAL_DECISION_FIELDS = ['result', 'repo', 'tenant', 'card_id', 'evidence']

function LogDecisionModal({ ctx, target, tenant, repoOpts, tenantOpts, onClose, onAppended }: { ctx: PluginContext; target: Wire; tenant: Wire; repoOpts: Wire; tenantOpts: Wire; onClose: Handler; onAppended: Handler }) {
  const [form, setForm] = useState<Record<string, Wire>>(() => decisionDraftFor(target, tenant))
  const [tried, setTried] = useState(false)
  const [moreOpen, setMoreOpen] = useState(() => !!(target && (target.repo_slug || target.tenant || target.card_id)))
  const [state, run] = useAction()
  const phaseRef = useRef<Wire>(null)
  const goRef = useRef<Wire>(null)
  const cancelRef = useRef<Wire>(null)
  const optionalRefs = useRef<Record<string, Wire>>({})
  const busy = state.status === 'busy'
  const errors = tried ? validateDecisionDraft(form) : {}
  const set = (k: Wire, v: Wire) => setForm(prev => ({ ...prev, [k]: v }))
  const ready = !!form.confirm && !!form.phase && !!String(form.decision ?? '').trim() && !!String(form.why ?? '').trim()
  const submit = async (e: Wire) => {
    e?.preventDefault?.()
    if (busy) return
    setTried(true)
    const found = validateDecisionDraft(form)
    // An invalid optional field is hidden in the disclosure: open it and focus the field.
    const optionalErr = OPTIONAL_DECISION_FIELDS.find(k => found[k])
    if (optionalErr) {
      setMoreOpen(true)
      try { optionalRefs.current[optionalErr]?.focus?.() } catch { /* focus is best-effort */ }
    }
    if (Object.keys(found).length || !form.confirm) return
    const body = humanDecisionBody(form, target)
    const res = await run(() => ctx.rest<Wire>('/trail/decisions', { method: 'POST', body }))
    if (res.ok) onAppended(res.result?.decision || null, target)
  }
  const field = (name: Wire, label: Wire, control: Wire, { hint, full }: { hint?: Wire; full?: Wire } = {}) => jsxs('div', {
    key: name,
    className: full ? 'fc-field fc-full' : 'fc-field',
    'data-field': name,
    children: [
      jsx('label', { htmlFor: `fc-hd-${name}`, children: label }),
      control({
        id: `fc-hd-${name}`,
        name,
        disabled: busy,
        'aria-invalid': errors[name] ? 'true' : undefined,
        'aria-describedby': errors[name] ? `fc-hd-${name}-e` : undefined,
        value: form[name],
        onChange: (ev: Wire) => set(name, ev?.target?.value ?? '')
      }),
      errors[name] ? jsx('span', { className: 'fc-field-err', id: `fc-hd-${name}-e`, children: errors[name] }) : hint ? jsx('span', { className: 'fc-field-hint', children: hint }) : null
    ]
  })
  const refFor = (name: Wire) => (el: Wire) => { optionalRefs.current[name] = el }
  const input = (extra: Wire = {}) => (props: Wire) => jsx('input', { ...props, ref: extra.ref, list: extra.list, className: `fc-input${extra.mono ? ' fc-mono' : ''}`, type: 'text', spellCheck: false, autoComplete: 'off', placeholder: extra.placeholder })
  const textarea = (rows: Wire, extra: Wire = {}) => (props: Wire) => jsx('textarea', { ...props, ref: extra.ref, className: `fc-input${extra.mono ? ' fc-mono' : ''}`, rows, placeholder: extra.placeholder })
  // Known options first; a value outside them (e.g. prefilled from a superseded row) stays selectable.
  const choice = (opts: Wire, current: Wire, label: Wire, none: Wire) => (props: Wire) => jsx('select', {
    ...props,
    ref: refFor(props.name),
    className: 'fc-input fc-mono',
    children: [
      jsx('option', { key: '__none', value: '', children: none }),
      ...[...new Set([...(Array.isArray(opts) ? opts : []), ...(current ? [current] : [])])].map(o => jsx('option', { key: o, value: o, children: label(o) }))
    ]
  })
  const err = state.status === 'error' ? state.error : null
  const optionalSet = OPTIONAL_DECISION_FIELDS.filter(k => String(form[k] ?? '').trim()).length
  return jsx(ConfirmModal, {
    id: 'fc-hd',
    title: target ? 'Supersede decision' : 'Log decision',
    sub: target ? 'Record a correction. The original stays in the trail, shown struck through beneath yours.' : 'Record a human decision in the trail.',
    busy,
    onClose,
    initialFocusRef: phaseRef,
    lastRef: [goRef, cancelRef],
    foot: (close: Wire) => [
      jsx('span', { key: 's', className: 'fc-spacer' }),
      jsx('button', { key: 'c', type: 'button', className: 'fc-btn', ref: cancelRef, 'data-action': 'cancel-modal', disabled: busy, onClick: close, children: 'Cancel' }),
      jsxs('button', {
        key: 'go',
        type: 'button',
        className: 'fc-btn fc-btn--primary',
        ref: goRef,
        'data-action': 'append-decision',
        disabled: busy || !ready,
        onClick: submit,
        children: [busy ? jsx('span', { key: 'sp', className: 'fc-spin', 'aria-hidden': 'true' }) : null, busy ? 'Logging…' : 'Log decision']
      })
    ],
    children: jsxs('form', {
      className: 'fc-m-form',
      noValidate: true,
      onSubmit: submit,
      children: [
        err ? jsx(Banner, { key: 'err', tone: 'bad', title: err.status ? `Not recorded (${err.status}).` : 'Not recorded.', children: `${err.status ? err.detail : 'Network error.'} Nothing was logged. Your entries are kept.` }) : null,
        target
          ? jsxs('blockquote', {
              key: 'q',
              className: 'fc-m-quote',
              'data-target': target.id,
              children: [
                jsx('b', { children: humanDecision(target.decision) }),
                ` · ${target.phase ? phaseDisplayLabel(target.phase) : '—'} · ${target.result || '—'} · `,
                jsx('code', { children: target.id }),
                target.why ? [jsx('br', { key: 'br' }), target.why] : null
              ]
            })
          : null,
        jsxs('div', {
          key: 'g1',
          className: 'fc-m-grid2',
          children: [
            field('phase', 'Phase', (props: Wire) => jsx('select', { ...props, ref: phaseRef, className: 'fc-input', children: HUMAN_DECISION_PHASES.map(p => jsx('option', { key: p, value: p, children: phaseDisplayLabel(p) })) })),
            field('decision', 'Decision', input({ mono: true, placeholder: 'override_gate', list: 'fc-hd-decision-presets' }))
          ]
        }),
        jsx('datalist', { key: 'dl', id: 'fc-hd-decision-presets', children: DECISION_PRESETS.map(v => jsx('option', { key: v, value: v })) }),
        field('why', 'Why', textarea(3, { placeholder: 'The reason a future reader needs' })),
        jsxs('details', {
          key: 'more',
          className: 'fc-disc',
          'data-field': 'context',
          open: moreOpen,
          onToggle: (ev: Wire) => { if (typeof ev?.currentTarget?.open === 'boolean' && ev.currentTarget.open !== moreOpen) setMoreOpen(ev.currentTarget.open) },
          children: [
            jsxs('summary', {
              key: 's',
              'data-action': 'toggle-context',
              'aria-expanded': String(moreOpen),
              onClick: (ev: Wire) => { ev?.preventDefault?.(); setMoreOpen(!moreOpen) },
              children: [
                jsx(Icon, { key: 'c', name: 'chev', size: 11, className: 'fc-disc-chev' }),
                'Context & evidence (optional)',
                optionalSet ? jsx('span', { key: 'n', className: 'fc-disc-n', children: `${optionalSet} set` }) : null
              ]
            }),
            jsxs('div', {
              key: 'b',
              className: 'fc-disc-body',
              children: [
                field('result', 'Result', input({ placeholder: 'approved', ref: refFor('result') })),
                field('card_id', 'Card ID', input({ mono: true, placeholder: 't_…', ref: refFor('card_id') })),
                field('repo', 'Repo', choice(repoOpts, form.repo, (o: Wire) => o, 'None')),
                field('tenant', 'Workstream', choice(tenantOpts, form.tenant, (o: Wire) => o, 'None')),
                field('evidence', 'Evidence JSON', textarea(3, { mono: true, placeholder: '{"pr_number": 44}', ref: refFor('evidence') }), { hint: 'A JSON object, up to 16 KB.', full: true })
              ]
            })
          ]
        }),
        jsxs('label', {
          key: 'ok',
          className: 'fc-chk fc-chk--wrap fc-confirm',
          children: [
            jsx('input', { type: 'checkbox', 'data-field': 'confirm', checked: !!form.confirm, disabled: busy, onChange: (ev: Wire) => set('confirm', !!ev?.target?.checked) }),
            jsx('span', { children: 'I confirm this logs a permanent decision attributed to me.' })
          ]
        })
      ]
    })
  })
}

function DhPill({ ctx, pill }: { ctx: PluginContext; pill: Wire }) {
  const kids = [pill.label ? jsx('span', { key: 'k', className: 'fc-chip-k', children: pill.label }) : null, pill.text]
  if (pill.href) {
    return jsxs('a', {
      className: 'fc-chip',
      href: pill.href,
      target: '_blank',
      rel: 'noopener noreferrer',
      title: pill.title,
      'data-ev': pill.key,
      'data-action': 'open-pr',
      onClick: (e: Wire) => {
        e?.preventDefault?.()
        e?.stopPropagation?.()
        openExternalUrl(ctx, pill.href)
      },
      children: [...kids, jsx(Icon, { key: 'ext', name: 'ext', size: 10 })]
    })
  }
  return jsxs('span', { className: 'fc-chip', 'data-ev': pill.key, 'data-tone': pill.tone || undefined, title: pill.title, children: kids })
}

function EvidenceInspector({ ctx, d, tab, onTab, onSupersede, superseded }: { ctx: PluginContext; d: Wire; tab: Wire; onTab: Handler; onSupersede: Handler; superseded: Wire }) {
  const ev = d.evidence && typeof d.evidence === 'object' && !Array.isArray(d.evidence) ? safeEvidence(d.evidence) : {}
  const val = (v: Wire) => (v == null || v === '' ? '—' : typeof v === 'object' ? JSON.stringify(stripHoldout(v)) : String(v))
  const field = (v: Wire) => (barrierStr(v) ?? (v == null || v === '' ? '—' : mentionsHoldout(v) ? '[redacted]' : String(v)))
  const fields = [
    ['why', field(d.why), true],
    ['id', d.id],
    ['decision', field(d.decision)],
    ['actor', field(d.actor)],
    ['card_id', field(d.card_id)],
    ['tenant', field(d.tenant)],
    ['repo_slug', field(d.repo_slug)],
    ['ts', field(d.ts)],
    ...(d.supersedes_id ? [['supersedes_id', String(d.supersedes_id)]] : []),
    ...Object.entries(ev).map(([k, v]) => [`evidence.${k}`, val(v)])
  ]
  const json = JSON.stringify(stripHoldout({ ...d }), null, 2)
  return jsxs('div', {
    className: 'fc-dh-insp',
    id: `insp-${domSafe(d.id)}`,
    role: 'region',
    'aria-label': 'Evidence inspector',
    onClick: (e: Wire) => e?.stopPropagation?.(),
    children: [
      jsxs('div', {
        key: 'tabs',
        className: 'fc-dh-insp-tabs',
        children: [
          jsx('span', {
            className: 'fc-seg',
            role: 'group',
            'aria-label': 'Evidence view',
            children: [['fields', 'Fields'], ['json', 'JSON']].map(([v, l]) => jsx('button', { key: v, type: 'button', 'data-tab': v, 'aria-pressed': String(tab === v), onClick: () => onTab(v), children: l }))
          }),
          jsx('span', { className: 'fc-spacer' }),
          jsxs('button', { type: 'button', className: 'fc-btn fc-btn--s', 'data-action': 'copy-decision-id', onClick: () => copyText(ctx, d.id, 'decision ID'), children: [jsx(Icon, { name: 'copy', size: 11 }), 'Copy id'] }),
          superseded
            ? null
            : jsxs('button', { type: 'button', className: 'fc-btn fc-btn--s', 'data-action': 'supersede', onClick: () => onSupersede(d), children: [jsx(Icon, { name: 'link', size: 11 }), 'Supersede…'] })
        ]
      }),
      tab === 'json'
        ? jsx('pre', { key: 'json', className: 'fc-dh-json', children: json })
        : jsx('dl', {
            key: 'kv',
            className: 'fc-dh-kv',
            children: fields.flatMap(([k, v, prose]) => [
              jsx('dt', { key: `${k}-t`, children: k }),
              jsx('dd', { key: `${k}-d`, className: prose ? 'fc-dh-prose' : undefined, 'data-k': k, children: v })
            ])
          })
    ]
  })
}

function SupersessionChain({ d, chain, open, loading, failed, onToggle }: { d: Wire; chain: Wire; open: Wire; loading: Wire; failed: Wire; onToggle: Handler }) {
  const n = chain.priors.length + chain.missing.length
  const listId = `chain-${domSafe(d.id)}`
  const sha = d.evidence && typeof d.evidence === 'object' && barrierStr(String(d.evidence.head_sha ?? '')) ? String(d.evidence.head_sha).slice(0, 7) : null
  return jsxs('div', {
    className: 'fc-dh-chain',
    onClick: (e: Wire) => e?.stopPropagation?.(),
    children: [
      jsxs('button', {
        key: 'b',
        type: 'button',
        className: 'fc-dh-chain-btn',
        'data-action': 'toggle-chain',
        'aria-expanded': String(!!open),
        'aria-controls': listId,
        onClick: onToggle,
        children: [jsx(Icon, { name: 'link', size: 11 }), `Supersedes ${plural(n, 'prior decision', 'prior decisions')} · original → corrected`]
      }),
      open
        ? jsxs('ul', {
            key: 'l',
            className: 'fc-dh-chain-list',
            id: listId,
            children: [
              ...chain.priors.map((p: Wire) => jsxs('li', {
                key: p.id,
                className: 'fc-dh-chain-item',
                'data-id': p.id,
                children: [
                  jsx('span', { className: 'fc-mono', children: fmtTrailClock(p.ts) }),
                  ' · ',
                  jsx('s', { children: `${humanDecision(p.decision)} — ${p.result || '—'}` }),
                  jsx('span', { className: 'fc-trail-sr', children: ' (superseded)' }),
                  barrierStr(p.why) ? jsx('span', { className: 'fc-dh-chain-why', children: p.why }) : null,
                  jsxs('span', {
                    className: 'fc-dh-chain-fix',
                    children: [
                      jsx('span', { className: 'fc-dh-arrow', children: '→ corrected:' }),
                      ` ${d.result || '—'}`,
                      sha ? [' at ', jsx('code', { key: 's', children: sha })] : null,
                      ' · ',
                      jsx('code', { children: p.id })
                    ]
                  })
                ]
              })),
              ...chain.missing.map((id: Wire) => jsxs('li', {
                key: `m:${id}`,
                className: 'fc-dh-chain-item',
                'data-missing': id,
                children: [loading ? 'Loading prior decision ' : 'Prior decision ', jsx('code', { children: id }), loading ? '…' : failed ? ' could not be loaded.' : ' is outside the loaded window.']
              }))
            ]
          })
        : null
    ]
  })
}

function DecisionRow({ ctx, d, gh, tier, findings, open, tab, flash, superseded, chain, chainOpen, chainLoading, showWs, wsLabel, wsKind, chainFailed, onToggle, onTab, onSupersede, onChain, onJump, rowRef, chevRef }: { ctx: PluginContext; d: Wire; gh: Wire; tier: Wire; findings: Wire; open: Wire; tab: Wire; flash: Wire; superseded: Wire; chain: Wire; chainOpen: Wire; chainLoading: Wire; showWs: Wire; wsLabel: Wire; wsKind: Wire; chainFailed: Wire; onToggle: Handler; onTab: Handler; onSupersede: Handler; onChain: Handler; onJump: Handler; rowRef: Wire; chevRef: Wire }) {
  const human = low(d.actor) === 'human'
  const tone = ROW_TONE(d.result)
  const hardFail = ['escape', 'watchdog'].includes(low(d.phase)) || TIER1_RESULTS.has(low(d.result)) || /override|policy/.test(low(d.decision))
  const waiting = d.decision === 'deterministic_verify' && low(d.result) === 'pending'
  const accent = tier !== 1 ? (waiting ? 'warn' : undefined) : hardFail || findings.some((f: Wire) => f.kind === 'gate_loosening') ? 'bad' : 'warn'
  const title = humanDecision(d.decision)
  const supBy = superseded && Array.isArray(d.superseded_by) && d.superseded_by.length ? String(d.superseded_by[0]) : null
  // Collapsed rows stay scannable: 2 evidence pills after an audit / superseded badge, else 3.
  const scan = tier === 3 ? { top: [], more: 0 } : scanEvidence(d, gh, findings.length || supBy ? 2 : 3)
  const why = barrierStr(d.why)
  const inspId = `insp-${domSafe(d.id)}`
  const toggle = (e: Wire) => {
    const sel = globalThis.getSelection?.()
    if (sel && String(sel.toString?.() || '')) return
    e?.stopPropagation?.()
    onToggle(d.id)
  }
  return jsxs('li', {
    className: 'fc-dh-row',
    id: `trail-${domSafe(d.id)}`,
    ref: rowRef,
    'data-id': d.id,
    'data-tier': String(tier),
    'data-accent': accent,
    'data-human': human && tier !== 1 ? 'true' : undefined,
    'data-superseded': String(!!superseded),
    'data-flash': String(!!flash),
    'aria-expanded': String(!!open),
    children: [
      jsxs('div', {
        key: 'main',
        className: 'fc-dh-main',
        onClick: toggle,
        children: [
          jsxs('div', {
            key: 't',
            className: 'fc-dh-time',
            children: [jsx('time', { dateTime: d.ts, title: d.ts, children: fmtTrailClock(d.ts) }), jsx('small', { children: fmtAgo(d.ts) })]
          }),
          jsx('span', { key: 'p', className: 'fc-dh-phase', 'data-phase': d.phase || '', title: phaseDisplayLabel(d.phase) || '', children: phaseDisplayLabel(d.phase) || '—' }),
          jsxs('div', {
            key: 'b',
            className: 'fc-dh-body',
            children: [
              jsxs('h3', {
                className: 'fc-dh-title',
                title: d.decision,
                children: [
                  title,
                  superseded ? jsx('span', { key: 'sr', className: 'fc-trail-sr', children: ' (superseded)' }) : null,
                  jsxs('span', {
                    key: 'a',
                    className: 'fc-dh-actor',
                    'data-actor': d.actor || '',
                    children: [human ? jsx(Icon, { key: 'i', name: 'person', size: 11 }) : null, d.actor || 'unknown']
                  })
                ]
              }),
              why ? jsx('p', { className: 'fc-dh-why', children: why }) : null,
              findings.length || supBy || scan.top.length || showWs
                ? jsxs('div', {
                    className: 'fc-dh-ev',
                    children: [
                      ...findings.map((f: Wire) => jsxs('span', { key: `a:${f.kind}`, className: 'fc-chip', 'data-tone': f.kind === 'gate_loosening' ? 'bad' : 'warn', 'data-ev': 'audit', children: [jsx(Icon, { name: 'attention', size: 10 }), `audit · ${f.label}`] })),
                      supBy
                        ? jsxs('button', {
                            key: 'sb',
                            type: 'button',
                            className: 'fc-chip fc-chip--btn',
                            'data-tone': 'info',
                            'data-ev': 'superseded-by',
                            'data-action': 'jump-correction',
                            'data-jump': supBy,
                            'aria-label': `Superseded by ${supBy}, jump to it`,
                            onClick: (e: Wire) => {
                              e?.stopPropagation?.()
                              return onJump(supBy)
                            },
                            children: [jsx(Icon, { key: 'i', name: 'link', size: 10 }), 'superseded by ', jsx('code', { key: 'c', children: supBy })]
                          })
                        : null,
                      ...scan.top.map(p => jsx(DhPill, { key: p.key, ctx, pill: p })),
                      scan.more > 0
                        ? jsx('button', {
                            key: 'more',
                            type: 'button',
                            className: 'fc-chip fc-chip--muted',
                            'data-ev': 'more',
                            'data-action': 'show-more',
                            'aria-controls': inspId,
                            'aria-label': `${plural(scan.more, 'more evidence field', 'more evidence fields')}, open the inspector`,
                            onClick: (e: Wire) => {
                              e?.stopPropagation?.()
                              if (!open) onToggle(d.id)
                            },
                            children: `+${scan.more} more`
                          })
                        : null,
                      showWs && d.tenant
                        ? jsxs('span', {
                            key: 'ws',
                            className: 'fc-chip',
                            'data-ev': 'tenant',
                            title: d.tenant,
                            children: [
                              jsx('span', { key: 'k', className: 'fc-chip-k', children: 'ws' }),
                              wsLabel,
                              BADGED_MODES.has(wsKind) && d.decision !== 'start_workstream' ? jsx('span', { key: 'm', className: 'fc-dh-mode', children: wsKind }) : null
                            ]
                          })
                        : null
                    ]
                  })
                : null
            ]
          }),
          jsxs('div', {
            key: 'e',
            className: 'fc-dh-end',
            children: [
              jsx('span', { className: 'fc-chip fc-dh-result', 'data-tone': tone, children: d.result || '—' }),
              jsx('button', {
                type: 'button',
                className: 'fc-dh-chev',
                ref: chevRef,
                'data-action': 'toggle-row',
                'aria-expanded': String(!!open),
                'aria-controls': inspId,
                'aria-label': `${open ? 'Collapse' : 'Expand'} evidence for ${title}`,
                onClick: toggle,
                children: jsx(Icon, { name: 'chev', size: 12 })
              })
            ]
          })
        ]
      }),
      chain && (chain.priors.length || chain.missing.length)
        ? jsx(SupersessionChain, { key: 'chain', d, chain, open: chainOpen, loading: chainLoading, failed: chainFailed, onToggle: () => onChain(d.id) })
        : null,
      open ? jsx(EvidenceInspector, { key: 'insp', ctx, d, tab, onTab: (v: Wire) => onTab(d.id, v), onSupersede, superseded }) : null
    ]
  })
}

function FoldChip({ fold, open, onToggle, children }: { fold: Wire; open: Wire; onToggle: Handler; children: ReactNode }) {
  const t = foldText(fold)
  const id = `fold-${domSafe(fold.key)}`
  return jsxs('li', {
    className: 'fc-dh-foldwrap',
    'data-fold': fold.key,
    children: [
      jsxs('button', {
        key: 'b',
        type: 'button',
        className: 'fc-dh-fold',
        'data-action': 'toggle-fold',
        'aria-expanded': String(!!open),
        'aria-controls': id,
        onClick: onToggle,
        children: [
          jsx('span', { key: 'i', className: 'fc-dh-fold-ico', children: jsx(Icon, { name: 'chev', size: 12, className: 'fc-dh-fold-chev' }) }),
          jsx('span', { key: 'p', className: 'fc-dh-phase', 'data-phase': fold.phase, children: phaseDisplayLabel(fold.phase) || '—' }),
          jsxs('span', { key: 'l', className: 'fc-dh-fold-l', children: [jsx('b', { children: t.lead }), ` · ${t.detail} · `, jsx('span', { className: 'fc-mono', children: t.span })] }),
          jsx('span', { key: 'x', className: 'fc-dh-fold-x', children: open ? 'Collapse' : 'Expand' })
        ]
      }),
      open ? jsx('ul', { key: 'rows', className: 'fc-dh-list fc-dh-foldrows', id, children }) : null
    ]
  })
}

function DhSkeleton() {
  const row = (i: Wire, a: Wire, b: Wire) => jsxs('div', {
    key: i,
    className: 'fc-dh-skel',
    'aria-hidden': 'true',
    children: [jsx('span', { style: { width: '80%' } }), jsx('span', { style: { width: '100%' } }), jsxs('div', { children: [jsx('span', { style: { width: `${a}%` } }), jsx('span', { style: { width: `${b}%` } })] })]
  })
  return [row(0, 40, 82), row(1, 34, 70), row(2, 46, 88), row(3, 30, 64), row(4, 38, 76), jsx('span', { key: 'sr', className: 'fc-trail-sr', children: 'Loading decision history…' })]
}

// Decision History view state: filters, pagination, per-row disclosure, supersession chains, deep
// jumps and the Log Human Decision modal. State-only actions live here; data-dependent ones in TrailSection.
function useTrailState(routeTenant: Wire) {
  const [preset, setPreset] = useState('key')
  const [q, setQ] = useState('')
  const [qServer, setQServer] = useState('')
  const [repo, setRepo] = useState('')
  const [tenant, setTenant] = useState(routeTenant || '')
  const [phase, setPhase] = useState('')
  const [showSup, setShowSup] = useState(false)
  const [scoped, setScoped] = useState(routeTenant || null)
  const [limit, setLimit] = useState(TRAIL_LIMIT)
  const [shown, setShown] = useState(DH_PAGE)
  const [open, setOpen] = useState<Record<string, Wire>>({})
  const [tabs, setTabs] = useState<Record<string, Wire>>({})
  const [folds, setFolds] = useState<Record<string, Wire>>({})
  const [chains, setChains] = useState<Record<string, Wire>>({})
  const [chainLoading, setChainLoading] = useState<Record<string, Wire>>({})
  const [chainFailed, setChainFailed] = useState<Record<string, Wire>>({})
  const [auditOpen, setAuditOpen] = useState(false)
  const [reveal, setReveal] = useState<Wire>(null)
  const [flash, setFlash] = useState<Wire>(null)
  const [msg, setMsg] = useState('')
  const [pinned, setPinned] = useState<Record<string, Wire>>({})
  const [modal, setModal] = useState<Wire>(null)
  const headingRef = useRef<Wire>(null)
  const rowEls = useRef<Record<string, Wire>>({})
  const chevEls = useRef<Record<string, Wire>>({})
  const pendingJump = useRef<Wire>(null)
  const flashTimer = useRef<Wire>(null)
  const qTimer = useRef<Wire>(null)
  const jumpSeq = useRef(0)

  useEffect(() => {
    if (!routeTenant) return
    setTenant(routeTenant)
    setScoped(routeTenant)
    setRepo('')
    setPhase('')
    headingRef.current?.scrollIntoView?.({ block: 'start', behavior: prefersReducedMotion() ? 'auto' : 'smooth' })
  }, [routeTenant])

  const resetFilters = () => {
    setRepo(''); setTenant(''); setPhase(''); setQ(''); setQServer(''); setScoped(null)
  }
  const clearAll = () => {
    resetFilters()
    setShowSup(false)
    setPreset('all')
    setMsg('Filters cleared.')
  }
  const onQuery = (v: Wire) => {
    const next = String(v ?? '')
    setQ(next)
    clearTimeout(qTimer.current)
    qTimer.current = setTimeout(() => setQServer(next.trim()), 250)
  }
  const onShowSup = (v: Wire) => {
    setShowSup(v)
    setMsg(v ? 'Superseded decisions shown in place.' : 'Superseded decisions hidden; open a chain to see them.')
  }

  return {
    preset, setPreset, q, qServer, repo, setRepo, tenant, setTenant, phase, setPhase, showSup, setShowSup,
    scoped, setScoped, limit, setLimit, shown, setShown, open, setOpen, tabs, setTabs, folds, setFolds,
    chains, setChains, chainLoading, setChainLoading, chainFailed, setChainFailed, auditOpen, setAuditOpen,
    reveal, setReveal, flash, setFlash, msg, setMsg, pinned, setPinned, modal, setModal,
    headingRef, rowEls, chevEls, pendingJump, flashTimer, jumpSeq,
    resetFilters, clearAll, onQuery, onShowSup
  }
}

// (decision, filters) -> shown? for one superseded-id set and audit-flagged id set.
function trailFilterPredicate(supersededIds: Wire, auditIds: Wire) {
  const isSup = (d: Wire) => supersededIds.has(d.id)
  const presetOk = (d: Wire, p: Wire) => (p === 'all' ? true : p === 'key' ? !isRoutineDecision(d) : isAttentionDecision({ ...d, is_superseded: isSup(d) }, auditIds))
  return (d: Wire, f: Wire) => (!f.repo || d.repo_slug === f.repo) && (!f.tenant || d.tenant === f.tenant) && (!f.phase || d.phase === f.phase) &&
    (f.showSup || !isSup(d)) && presetOk(d, f.preset) && decisionMatchesQuery(d, f.q)
}

function TrailHeader({ headingRef, hasData, loading, audit, total, onLog }: { headingRef: Wire; hasData: Wire; loading: Wire; audit: Wire; total: Wire; onLog: Handler }) {
  return jsxs('div', {
    className: 'fc-sec-head',
    children: [
      jsxs('div', {
        className: 'fc-trail-head-l',
        children: [
          jsx('h2', { id: 'fc-trail-h', ref: headingRef, children: 'Decision History' }),
          jsx('p', { className: 'fc-sec-sub', children: 'Append-only decision ledger. Key decisions by default; routine gate ticks are folded.' })
        ]
      }),
      jsxs('div', {
        className: 'fc-dh-status',
        children: [
          hasData && audit.available && audit.clean
            ? jsxs('span', { key: 'clean', className: 'fc-chip', 'data-tone': 'ok', 'data-field': 'audit-clean', title: 'trail --audit: 0 findings', children: [jsx(Icon, { name: 'shieldOk', size: 12 }), 'Audit clean'] })
            : null,
          jsxs('span', { key: 'n', className: 'fc-chip', 'data-field': 'total', children: [jsx('b', { className: 'fc-mono', children: hasData ? String(total) : '–' }), ' decisions'] }),
          jsxs('button', {
            key: 'log',
            type: 'button',
            className: 'fc-btn fc-btn--primary',
            'data-action': 'log-decision',
            disabled: loading,
            onClick: onLog,
            children: [jsx(Icon, { name: 'plus', size: 12 }), 'Log decision']
          })
        ]
      })
    ]
  })
}

// Attention banner for GET /trail/audit findings; each "Show decision ›" deep-jumps to its row.
function TrailAuditBanner({ audit, hasData, open, onToggle, onShow }: { audit: Wire; hasData: Wire; open: Wire; onToggle: Handler; onShow: Handler }) {
  if (!hasData || !audit.available || audit.clean) return null
  return jsxs('div', {
    className: 'fc-dh-audit',
    role: 'region',
    'aria-label': 'Trail audit findings',
    children: [
      jsxs('button', {
        key: 'h',
        type: 'button',
        className: 'fc-dh-audit-head',
        'data-action': 'toggle-audit',
        'aria-expanded': String(open),
        'aria-controls': 'fc-dh-audit-list',
        onClick: onToggle,
        children: [
          jsx(Icon, { key: 'i', name: 'attention', size: 13 }),
          jsx('b', { key: 't', children: `Audit findings · ${audit.findings.length}` }),
          jsx('span', {
            key: 'c',
            className: 'fc-dh-audit-cats',
            children: audit.counts.map(([k, n]: Wire) => jsx('span', { key: k, className: 'fc-chip', 'data-tone': k === 'gate_loosening' ? 'bad' : 'warn', 'data-kind': k, children: `${AUDIT_KIND_LABEL[k]} ${n}` }))
          }),
          jsx('span', { key: 'm', className: 'fc-m-note', children: `trail --audit${audit.inspected != null ? ` · ${audit.inspected.toLocaleString('en-US')} inspected` : ''}` }),
          jsx(Icon, { key: 'chev', name: 'chev', size: 12, className: 'fc-dh-audit-chev' })
        ]
      }),
      open
        ? jsx('ul', {
            key: 'l',
            className: 'fc-dh-audit-list',
            id: 'fc-dh-audit-list',
            children: audit.findings.map((f: Wire, i: Wire) => jsxs('li', {
              key: `${f.decisionId}:${f.kind}:${i}`,
              className: 'fc-dh-audit-item',
              'data-id': f.decisionId,
              children: [
                jsx('span', { className: 'fc-chip', 'data-tone': f.severity === 'high' ? 'bad' : 'warn', children: f.severity }),
                jsxs('div', { children: [jsx('p', { children: f.message }), jsxs('small', { children: [`${f.label} · `, jsx('code', { children: f.decisionId })] })] }),
                jsxs('button', { type: 'button', className: 'fc-btn fc-btn--s', 'data-action': 'show-decision', 'data-id': f.decisionId, onClick: () => onShow(f.decisionId), children: ['Show decision', jsx(Icon, { key: 'c', name: 'chev', size: 10 })] })
              ]
            }))
          })
        : null
    ]
  })
}

// Signal presets, keyword search, repo / workstream / phase selects and the Show superseded toggle.
function TrailFilterBar({ filters, controlsOff, hasData, loading, counts, facets, wsOptionLabel, onPreset, onQuery, onFilter, onShowSup }: { filters: Wire; controlsOff: Wire; hasData: Wire; loading: Wire; counts: Wire; facets: Wire; wsOptionLabel: Wire; onPreset: Handler; onQuery: Handler; onFilter: Handler; onShowSup: Handler }) {
  const { preset, q, repo, tenant, phase, showSup } = filters
  const { visible, routineHidden, supersededHidden, attnN, scopeN, phaseN } = counts
  const select = (id: Wire, key: Wire, label: Wire, children: ReactNode, value: Wire) => jsxs('span', {
    key,
    className: 'fc-trail-sel',
    children: [
      jsx('label', { htmlFor: id, children: label }),
      jsx('select', { id, className: 'fc-input', 'data-filter': key, 'data-set': String(!!value), disabled: controlsOff, value, onChange: (ev: Wire) => onFilter(key, ev?.target?.value), children })
    ]
  })
  const opt = (v: Wire, l: Wire, extra?: Wire) => jsx('option', { key: v || '__all', value: v, ...extra, children: l })
  return jsxs('div', {
    className: 'fc-dh-bar fc-trail-bar',
    role: 'search',
    'aria-label': 'Filter decisions',
    'data-disabled': String(controlsOff),
    children: [
      jsxs('div', {
        key: 'r1',
        className: 'fc-dh-row1',
        children: [
          jsx('span', {
            className: 'fc-seg',
            role: 'group',
            'aria-label': 'Signal preset',
            children: SIGNAL_PRESETS.map(([v, l]) => jsxs('button', {
              key: v,
              type: 'button',
              'data-action': 'preset',
              'data-value': v,
              'aria-pressed': String(preset === v),
              disabled: controlsOff,
              onClick: () => onPreset(v),
              children: [l, v === 'attention' && hasData && attnN > 0 ? jsx('span', { key: 'n', className: 'fc-count', 'aria-label': `${attnN} flagged`, children: String(attnN) }) : null]
            }))
          }),
          jsxs('div', {
            className: 'fc-dh-search',
            children: [
              jsx(Icon, { key: 'i', name: 'search', size: 13 }),
              jsx('label', { key: 'l', className: 'fc-trail-sr', htmlFor: 'fc-dh-q', children: 'Search decisions' }),
              jsx('input', {
                key: 'q',
                id: 'fc-dh-q',
                type: 'search',
                className: 'fc-input',
                'data-filter': 'q',
                'data-set': String(!!q),
                placeholder: 'Search decision, why, card, PR, sha…',
                autoComplete: 'off',
                spellCheck: false,
                disabled: controlsOff,
                value: q,
                onChange: (ev: Wire) => onQuery(ev?.target?.value)
              }),
              q ? jsx('button', { key: 'x', type: 'button', 'data-action': 'clear-q', 'aria-label': 'Clear search', onClick: () => onQuery(''), children: jsx(Icon, { name: 'x', size: 11 }) }) : null
            ]
          })
        ]
      }),
      jsxs('div', {
        key: 'r2',
        className: 'fc-dh-row2',
        children: [
          select('fc-trail-repo', 'repo', 'Repository', [opt('', 'All repos'), ...facets.repoOpts.map((r: Wire) => opt(r, r))], repo),
          select('fc-trail-ws', 'tenant', 'Workstream', [opt('', 'All workstreams'), ...facets.tenantOpts.map((t: Wire) => opt(t, wsOptionLabel(t)))], tenant),
          select('fc-trail-phase', 'phase', 'Phase', [
            opt('', `All phases (${scopeN})`),
            ...[...TRAIL_PHASE_OPTGROUPS, ...(facets.extraPhases.length ? [['Other', facets.extraPhases]] : [])].map(([g, ps]) => jsx('optgroup', {
              key: g,
              label: g,
              children: ps.map((p: Wire) => {
                const n = hasData ? phaseN(p) : 0
                return opt(p, `${phaseDisplayLabel(p)} (${n})`, { disabled: n === 0 && phase !== p })
              })
            }))
          ], phase),
          jsxs('label', {
            key: 'sup',
            className: 'fc-chk',
            children: [
              jsx('input', { type: 'checkbox', 'data-filter': 'sup', checked: showSup, disabled: controlsOff, onChange: (ev: Wire) => onShowSup(!!ev?.target?.checked) }),
              'Show superseded'
            ]
          }),
          jsx('span', {
            key: 'meta',
            className: 'fc-dh-meta',
            'aria-live': 'polite',
            'data-field': 'shown',
            children: loading ? 'Loading…' : hasData ? formatDecisionCountMeta({ shown: visible, routineHidden: preset === 'key' ? routineHidden : 0, supersededHidden: showSup ? 0 : supersededHidden }) : ''
          })
        ]
      })
    ]
  })
}

// Contents of the .fc-dh-scroll ledger: skeleton, empty / filtered states, or sticky day blocks of
// folded routine rows and decision rows (inspector + supersession chain) with "Load 50 older".
function TrailLedger({ state, visible, shown, limit, total, loadedN, allN, folds, reveal, chips, rowProps, onFold, onMore, onClear }: { state: Wire; visible: Wire; shown: Wire; limit: Wire; total: Wire; loadedN: Wire; allN: Wire; folds: Wire; reveal: Wire; chips: Wire; rowProps: Wire; onFold: Handler; onMore: Handler; onClear: Handler }) {
  const page = useMemo(() => visible.slice(0, shown), [visible, shown])
  const today = dayKeyOfMs(Date.now())
  const days = useMemo(() => (state === 'populated' ? groupTrailRows(page) : []), [state, page, today])
  if (state === 'loading') return jsx(DhSkeleton, {})
  if (state === 'empty') {
    return jsxs('div', {
      className: 'fc-trail-state',
      'data-state': 'empty',
      children: [
        jsx('span', { className: 'fc-trail-state-ico', children: jsx(Icon, { name: 'trail', size: 16 }) }),
        jsx('h3', { children: 'No decisions yet' }),
        jsx('p', { children: 'Gates, pivots and overrides are appended to trail.db as workstreams run. You can log a human decision now, or inspect the ledger from a terminal:' }),
        jsx('div', { className: 'fc-step-cmd', children: 'hermes factonio trail --limit 20' })
      ]
    })
  }
  if (state === 'filtered') {
    return jsxs('div', {
      className: 'fc-trail-state',
      'data-state': 'filtered',
      children: [
        jsx('span', { className: 'fc-trail-state-ico', children: jsx(Icon, { name: 'filter', size: 16 }) }),
        jsx('h3', { children: 'No decisions match' }),
        jsx('div', { className: 'fc-trail-active', children: chips.map(([k, t]: Wire) => jsx('span', { key: k, className: 'fc-chip', children: t })) }),
        jsx('p', { children: `${plural(allN, 'decision is', 'decisions are')} loaded outside this view.` }),
        jsx('button', { type: 'button', className: 'fc-btn fc-btn--primary', 'data-action': 'clear', onClick: onClear, children: 'Clear filters' })
      ]
    })
  }
  const moreLocal = visible.length > shown
  const moreServer = !moreLocal && total > loadedN && limit < DH_MAX_LIMIT
  const renderRow = (d: Wire) => jsx(DecisionRow, { key: d.id, ...rowProps(d) })
  return [
    ...days.map(day => jsxs('section', {
      key: day.key,
      className: 'fc-dh-dayblock',
      'aria-label': day.label,
      children: [
        jsxs('div', { key: 'h', className: 'fc-dh-day', role: 'heading', 'aria-level': 3, children: [jsx('span', { children: day.label }), jsx('span', { children: plural(day.count, 'decision', 'decisions') })] }),
        jsx('ol', {
          key: 'l',
          className: 'fc-dh-list',
          'aria-label': 'Decisions, newest first',
          children: day.items.map((item: Wire) => (item.kind === 'row'
            ? renderRow(item.d)
            : jsx(FoldChip, {
                key: item.key,
                fold: item,
                open: !!folds[item.key] || item.rows.some((r: Wire) => r.id === reveal),
                onToggle: () => onFold(item),
                children: item.rows.map(renderRow)
              })))
        })
      ]
    })),
    jsx('div', {
      key: 'more',
      className: 'fc-dh-more',
      children: moreLocal || moreServer
        ? jsx('button', { type: 'button', className: 'fc-btn', 'data-action': 'load-more', onClick: () => onMore(moreServer), children: 'Load 50 older' })
        : jsx('span', { className: 'fc-m-note', children: `Start of loaded window · server limit ${limit}` })
    })
  ]
}

function TrailSection({ ctx, reposQ, openAuditTick, routeTenant = routeQueryParam('tenant') }: { ctx: PluginContext; reposQ: Wire; openAuditTick: Wire; routeTenant?: Wire }) {
  const s = useTrailState(routeTenant)
  // GovernanceAlertBar "Inspect in Decisions" bumps the tick; the global findings it advertises are
  // unscoped, so each bump drops every local scope/filter and opens the unscoped findings list.
  useEffect(() => {
    if (!openAuditTick) return
    s.resetFilters()
    s.setAuditOpen(true)
  }, [openAuditTick])
  const { preset, q, qServer, repo, tenant, phase, showSup, scoped, limit, shown, pinned, modal } = s
  const queryClient = useQueryClient()

  const baseKey = scoped ? [...TRAIL_QUERY_KEY, 'tenant', scoped] : TRAIL_QUERY_KEY
  const queryKey = limit === TRAIL_LIMIT ? baseKey : [...baseKey, 'limit', limit]
  const query = useQuery({
    queryKey,
    queryFn: () => ctx.rest<Wire>(trailPath({ tenant: scoped, limit })),
    refetchInterval: 30000
  })
  // Server-side signal / keyword page beyond the base window; refreshed on key change or invalidation,
  // never on a timer of its own (the base query's 30s interval stays the only one).
  const signalOn = preset !== 'all' || !!qServer
  const signalKey = [...queryKey, 'signal', preset, ...(qServer ? ['q', qServer] : [])]
  const signalQ = useQuery({
    queryKey: signalKey,
    queryFn: () => ctx.rest<Wire>(trailPath({ tenant: scoped, limit, signal: preset, q: qServer })),
    enabled: signalOn,
    staleTime: 30000,
    retry: false
  })
  const auditKey = ['factonio', 'trail', 'audit', scoped || 'all']
  const auditQ = useQuery({
    queryKey: auditKey,
    queryFn: () => ctx.rest<Wire>(scoped ? `/trail/audit?tenant=${encodeURIComponent(scoped)}` : '/trail/audit'),
    staleTime: 30000,
    retry: false
  })
  const auditData = auditQ?.data
  const auditErr = auditQ?.isError
  const audit = useMemo(() => summarizeTrailAudit(auditData, auditErr), [auditData, auditErr])

  // Each successful refresh of the polled base page also refreshes the audit and an active server-filtered
  // page, so they never stay cached behind a newer ledger. No timer of their own; a key change only re-arms.
  const baseMark = useRef<Wire>(null)
  const baseStamp = Number(query?.dataUpdatedAt) || query?.data || null
  const baseKeyStr = JSON.stringify(queryKey)
  useEffect(() => {
    const prev = baseMark.current
    baseMark.current = { key: baseKeyStr, stamp: baseStamp }
    if (!prev || prev.key !== baseKeyStr || prev.stamp == null || baseStamp == null || Object.is(prev.stamp, baseStamp)) return
    auditQ?.refetch?.()
    if (signalOn) signalQ?.refetch?.()
  }, [baseKeyStr, baseStamp])

  // Derived ledger transforms are memoized on their inputs, so unrelated UI state (modal, audit
  // disclosure, row tabs, flash) re-renders without re-sorting, re-chaining or re-filtering the ledger.
  const data = query.data
  const isError = !!query.isError
  const hasData = data != null
  const loading = !hasData && !isError
  const signalData = (signalOn && !signalQ?.isError && signalQ?.data) || null
  const signalRows = useMemo(() => (signalData ? trailDecisions(signalData) : []), [signalData])
  const loaded = useMemo(() => trailDecisions(data), [data])
  const all = useMemo(() => {
    const known = new Map()
    for (const d of [...loaded, ...signalRows, ...Object.values(pinned)]) if (d && d.id && !known.has(d.id)) known.set(d.id, d)
    return trailDecisions({ decisions: [...known.values()] })
  }, [loaded, signalRows, pinned])
  const supersededIds = useMemo(() => new Set([...all.filter((d: Wire) => d.is_superseded).map((d: Wire) => d.id), ...all.map((d: Wire) => d.supersedes_id).filter(Boolean)]), [all])
  const isSup = (d: Wire) => supersededIds.has(d.id)
  const chainMap = useMemo<Record<string, Wire>>(() => buildSupersessionChains(all), [all])
  const empty = hasData && loaded.length === 0 && !scoped && !signalRows.length

  const repoList = reposQ?.data?.repos
  const { registered, ghBySlug, ghRepos } = useMemo(() => {
    const regs = Array.isArray(repoList) ? repoList : []
    const bySlug = Object.fromEntries(regs.filter(r => r?.slug && r?.repo).map(r => [r.slug, r.repo]))
    const repos = [...new Set([...regs.map(r => r?.repo).filter(Boolean), ...all.map((d: Wire) => trailGithubRepo(d.repo_slug, bySlug)).filter(Boolean)])]
    return { registered: regs, ghBySlug: bySlug, ghRepos: repos }
  }, [repoList, all])
  const summary = data?.summary && typeof data.summary === 'object' ? data.summary : {}
  const total = Number.isFinite(summary.total) ? summary.total : all.length

  const facets = useMemo(() => {
    const repoOpts = [...new Set([...all.map((d: Wire) => d.repo_slug).filter(Boolean), ...registered.map(r => r?.slug).filter(Boolean), ...(repo ? [repo] : [])])].sort()
    const tenantOpts = [...new Set([
      ...Object.keys(summary.by_tenant && typeof summary.by_tenant === 'object' ? summary.by_tenant : {}).filter(t => t && t !== 'unknown'),
      ...all.map((d: Wire) => d.tenant).filter(Boolean),
      ...(tenant ? [tenant] : [])
    ])].filter(t => !mentionsHoldout(t)).sort()
    const knownPhases = new Set(TRAIL_PHASE_ORDER)
    const extraPhases = [...new Set([...all.map((d: Wire) => d.phase).filter(Boolean), ...(phase ? [phase] : [])])].filter(p => !knownPhases.has(p) && !mentionsHoldout(p)).sort()
    return { repoOpts, tenantOpts, extraPhases }
  }, [all, registered, summary.by_tenant, repo, tenant, phase])
  const byTenantRows = useMemo(() => groupBy(all.filter((d: Wire) => d.tenant), (d: Wire) => d.tenant), [all])
  const modeKind = useMemo(() => {
    const cache = new Map()
    return (t: Wire) => {
      if (!cache.has(t)) cache.set(t, workstreamMode(t, null, [], byTenantRows.get(t) || []).kind)
      return cache.get(t)
    }
  }, [byTenantRows])
  const wsOptionLabel = (t: Wire) => {
    const k = modeKind(t)
    const slug = trailWsLabel(t, ghRepos)
    if (!BADGED_MODES.has(k)) return slug
    return k === 'investigate' ? `${slug} · investigate · read-only` : `${slug} · ${k}`
  }
  const passes = useMemo(() => trailFilterPredicate(supersededIds, audit.ids), [supersededIds, audit])
  const filters = { repo, tenant, phase, showSup, preset, q }
  const visible = useMemo(() => all.filter((d: Wire) => passes(d, { repo, tenant, phase, showSup, preset, q })), [all, passes, repo, tenant, phase, showSup, preset, q])
  const scope = useMemo(() => {
    const rows = all.filter((d: Wire) => (!repo || d.repo_slug === repo) && (!tenant || d.tenant === tenant))
    const phases = new Map()
    for (const d of rows) phases.set(d.phase, (phases.get(d.phase) || 0) + 1)
    return {
      n: rows.length,
      phases,
      routineHidden: preset === 'key' ? rows.filter((d: Wire) => isRoutineDecision(d) && (showSup || !supersededIds.has(d.id))).length : 0,
      attnN: rows.filter((d: Wire) => isAttentionDecision({ ...d, is_superseded: supersededIds.has(d.id) }, audit.ids)).length
    }
  }, [all, repo, tenant, preset, showSup, supersededIds, audit])
  const hiddenSupIds = useMemo(
    () => new Set(showSup ? [] : all.filter((d: Wire) => supersededIds.has(d.id) && passes(d, { repo, tenant, phase, showSup: true, preset, q })).map((d: Wire) => d.id)),
    [all, supersededIds, passes, repo, tenant, phase, showSup, preset, q]
  )
  // Hidden predecessors rendered inline by an expanded chain on the rendered page count as shown, once
  // each even when chains share an ancestor.
  const chainsOpen = s.chains
  const revealedN = useMemo(() => {
    if (!hiddenSupIds.size) return 0
    const revealed = new Set()
    for (const d of visible.slice(0, shown)) {
      if (!chainsOpen[d.id]) continue
      for (const p of chainMap[d.id]?.priors || []) if (hiddenSupIds.has(p.id)) revealed.add(p.id)
    }
    return revealed.size
  }, [hiddenSupIds, visible, shown, chainsOpen, chainMap])
  const supersededHidden = hiddenSupIds.size - revealedN
  const controlsOff = !hasData

  // Keep a pending jump until its row mounts: grow the rendered page to reach it first, and drop it only
  // once loading settled and the target is neither visible nor mountable.
  useEffect(() => {
    const id = s.pendingJump.current
    if (!id) return
    const idx = visible.findIndex((d: Wire) => d.id === id)
    if (idx >= shown) {
      s.setShown(idx + 1)
      return
    }
    const row = idx >= 0 ? s.rowEls.current[id] : null
    if (!row) {
      if (!loading) s.pendingJump.current = null
      return
    }
    s.pendingJump.current = null
    row.scrollIntoView?.({ block: 'center', behavior: prefersReducedMotion() ? 'auto' : 'smooth' })
    ;(s.chevEls.current[id] || row).focus?.({ preventScroll: true })
    clearTimeout(s.flashTimer.current)
    s.flashTimer.current = setTimeout(() => s.setFlash((cur: Wire) => (cur === id ? null : cur)), 1600)
  })

  const shownMsg = (next: Wire) => plural(all.filter((d: Wire) => passes(d, next)).length, 'decision', 'decisions')
  const onFilter = (key: Wire, value: Wire) => {
    const v = value || ''
    if (key === 'repo') s.setRepo(v)
    if (key === 'phase') s.setPhase(v)
    if (key === 'tenant') {
      s.setTenant(v)
      if (scoped && v !== scoped) s.setScoped(null)
    }
    s.setMsg(`${shownMsg({ ...filters, [key]: v })} shown.`)
  }
  const onPreset = (p: Wire) => {
    s.setPreset(p)
    s.setShown(DH_PAGE)
    s.setMsg(`${SIGNAL_PRESETS.find(x => x[0] === p)?.[1] || p}: ${shownMsg({ ...filters, preset: p })} shown.`)
  }

  // Single-row lookup; older hosts without GET /trail/{id} fall back to one wide unscoped /trail page.
  const fetchDecision = async (id: Wire, mayBeOutside: Wire) => {
    try {
      const res = await ctx.rest<Wire>(`/trail/${encodeURIComponent(id)}`)
      if (res?.decision?.id === id) return res.decision
    } catch (err) {
      if (describeSaveError(err).status === 404) return null
    }
    if (!mayBeOutside) return null
    return trailDecisions(await ctx.rest<Wire>('/trail?limit=1000')).find((d: Wire) => d.id === id) || null
  }
  // Clear the filters (Show decision), unfold and open the row, then scroll, focus and flash it.
  const jumpTo = async (id: Wire, announce?: Wire) => {
    const seq = ++s.jumpSeq.current
    const hadFilters = !visible.some((d: Wire) => d.id === id)
    s.resetFilters()
    s.setPreset('all')
    s.setReveal(id)
    s.setOpen(cur => ({ ...cur, [id]: true }))
    let target = all.find((d: Wire) => d.id === id) || null
    if (!target) {
      s.pendingJump.current = null
      s.setMsg(`Loading ${id}…`)
      target = await fetchDecision(id, true).catch(() => null)
      if (seq !== s.jumpSeq.current) return
      if (!target) {
        s.setMsg(`Could not load decision ${id}.`)
        return
      }
      const row = target
      s.setPinned(cur => ({ ...cur, [row.id]: row }))
    }
    if (target.is_superseded || isSup(target)) s.setShowSup(true)
    s.pendingJump.current = id
    s.setFlash(id)
    s.setMsg(announce || (hadFilters ? `Filters cleared to show ${id}.` : `Jumped to ${id}.`))
  }
  const loadChain = async (rootId: Wire) => {
    let map = new Map(all.map((d: Wire) => [d.id, d]))
    const found: Record<string, Wire> = {}
    s.setChainLoading(cur => ({ ...cur, [rootId]: true }))
    for (let hop = 0; hop < 10; hop++) {
      const missing = buildSupersessionChains([...map.values()])[rootId]?.missing || []
      if (!missing.length) break
      const row = await fetchDecision(missing[0], true).catch(() => null)
      if (!row) {
        s.setChainFailed(cur => ({ ...cur, [rootId]: true }))
        break
      }
      found[row.id] = row
      map = new Map([...map, [row.id, row]])
    }
    s.setChainLoading(cur => ({ ...cur, [rootId]: false }))
    if (Object.keys(found).length) s.setPinned(cur => ({ ...cur, ...found }))
  }
  const toggleChain = (id: Wire) => {
    const next = !(s.chains[id] ?? showSup)
    s.setChains(cur => ({ ...cur, [id]: next }))
    if (next && chainMap[id]?.missing.length) return loadChain(id)
    return null
  }
  const onAppended = (row: Wire, target: Wire) => {
    s.setModal(null)
    s.resetFilters()
    s.setPreset('key')
    if (row?.id) {
      s.setPinned(cur => ({ ...cur, [row.id]: row }))
      if (target) s.setChains(cur => ({ ...cur, [row.id]: true }))
      s.pendingJump.current = row.id
      s.setFlash(row.id)
      s.setMsg(`Logged ${row.decision || 'decision'}`)
    } else {
      s.setMsg('Decision logged')
    }
    host.notify?.({ kind: 'info', message: `Logged ${row?.decision || 'decision'}` })
    invalidateKeys(queryClient, [['factonio', 'trail']])
  }

  let errStatus = null
  if (isError) errStatus = describeSaveError(query.error).status
  const updated = Number(query.dataUpdatedAt) || 0
  const alert = isError
    ? jsxs('div', {
        key: 'alert',
        className: 'fc-alert fc-trail-alert',
        role: 'alert',
        children: [
          jsx(Icon, { name: 'attention' }),
          jsxs('div', {
            className: 'fc-trail-alert-body',
            children: [
              jsx('b', { children: hasData ? 'Couldn’t refresh the ledger.' : 'Couldn’t load the ledger.' }),
              hasData ? ` Showing data from ${updated ? fmtTrailClock(new Date(updated).toISOString()) : 'earlier'}.` : '',
              errStatus
                ? [' ', jsx('span', { key: 'r', className: 'fc-mono', children: 'GET /trail' }), ' returned ', jsx('span', { key: 's', className: 'fc-mono', children: String(errStatus) }), '.']
                : ' The trail endpoint could not be reached.',
              ' Nothing was changed.'
            ]
          }),
          jsxs('button', { type: 'button', className: 'fc-btn', 'data-action': 'retry', onClick: () => retryQuery(query, queryClient, queryKey), children: [jsx(Icon, { name: 'retry' }), 'Retry'] })
        ]
      })
    : null

  const rowProps = (d: Wire) => ({
    ctx,
    d,
    gh: trailGithubRepo(d.repo_slug, ghBySlug),
    tier: trailTier(d, audit.ids),
    findings: audit.byId.get(d.id) || [],
    open: !!s.open[d.id],
    tab: s.tabs[d.id] || 'fields',
    flash: s.flash === d.id,
    superseded: isSup(d),
    chain: chainMap[d.id] || null,
    chainOpen: s.chains[d.id] ?? showSup,
    chainLoading: !!s.chainLoading[d.id],
    chainFailed: !!s.chainFailed[d.id],
    showWs: !tenant && (!!repo || !!phase || !!q),
    wsLabel: trailWsLabel(d.tenant, ghRepos),
    wsKind: d.tenant ? modeKind(d.tenant) : null,
    onToggle: (id: Wire) => s.setOpen(cur => ({ ...cur, [id]: !cur[id] })),
    onTab: (id: Wire, v: Wire) => s.setTabs(cur => ({ ...cur, [id]: v })),
    onSupersede: (t: Wire) => s.setModal({ target: t }),
    onChain: toggleChain,
    onJump: (id: Wire) => jumpTo(id),
    rowRef: (el: Wire) => { s.rowEls.current[d.id] = el },
    chevRef: (el: Wire) => { s.chevEls.current[d.id] = el }
  })

  const ledgerState = loading ? 'loading' : !hasData ? null : empty ? 'empty' : !visible.length ? 'filtered' : 'populated'
  const chips = ledgerState === 'filtered'
    ? [
        preset !== 'all' ? ['preset', `preset: ${SIGNAL_PRESETS.find(x => x[0] === preset)?.[1]}`] : null,
        q ? ['q', `“${mentionsHoldout(q) ? '[redacted]' : q}”`] : null,
        repo ? ['repo', `repo ${repo}`] : null,
        tenant ? ['ws', [`workstream ${trailWsLabel(tenant, ghRepos)}`, BADGED_MODES.has(modeKind(tenant)) ? jsx('span', { key: 'm', className: 'fc-dh-mode', children: modeKind(tenant) }) : null]] : null,
        phase ? ['phase', `phase ${phaseDisplayLabel(phase)}`] : null
      ].filter(Boolean)
    : []
  const body = ledgerState
    ? jsx('div', {
        key: 'body',
        className: 'fc-dh-scroll',
        ...(loading ? { 'aria-busy': 'true', 'aria-label': 'Loading decisions' } : {}),
        children: jsx(TrailLedger, {
          state: ledgerState,
          visible,
          shown,
          limit,
          total,
          loadedN: loaded.length,
          allN: all.length,
          folds: s.folds,
          reveal: s.reveal,
          chips,
          rowProps,
          onFold: (item: Wire) => s.setFolds(cur => ({ ...cur, [item.key]: !(cur[item.key] || item.rows.some((r: Wire) => r.id === s.reveal)) })),
          onMore: (moreServer: Wire) => {
            s.setShown(shown + 50)
            if (moreServer) s.setLimit(Math.min(DH_MAX_LIMIT, limit + 50))
          },
          onClear: s.clearAll
        })
      })
    : null

  return jsxs('section', {
    className: 'fc-sec fc-trail fc-dh',
    'aria-labelledby': 'fc-trail-h',
    'aria-busy': String(loading),
    'data-state': loading ? 'loading' : isError && !hasData ? 'error' : empty ? 'empty' : hasData && !visible.length ? 'filtered' : 'populated',
    'data-preset': preset,
    children: [
      jsx(TrailHeader, { key: 'head', headingRef: s.headingRef, hasData, loading, audit, total, onLog: () => s.setModal({ target: null }) }),
      jsx(TrailAuditBanner, {
        key: 'audit',
        audit,
        hasData,
        open: s.auditOpen,
        onToggle: () => s.setAuditOpen(!s.auditOpen),
        onShow: (id: Wire) => jumpTo(id, 'Filters cleared · showing the flagged decision')
      }),
      alert,
      empty
        ? null
        : jsx(TrailFilterBar, {
            key: 'bar',
            filters,
            controlsOff,
            hasData,
            loading,
            counts: { visible: visible.length + revealedN, routineHidden: scope.routineHidden, supersededHidden, attnN: scope.attnN, scopeN: scope.n, phaseN: (p: Wire) => scope.phases.get(p) || 0 },
            facets,
            wsOptionLabel,
            onPreset,
            onQuery: s.onQuery,
            onFilter,
            onShowSup: s.onShowSup
          }),
      body,
      jsx('p', { key: 'live', className: 'fc-trail-sr', 'aria-live': 'polite', children: s.msg }),
      modal
        ? jsx(LogDecisionModal, {
            key: 'modal',
            ctx,
            target: modal.target,
            tenant: tenant || scoped || '',
            repoOpts: facets.repoOpts,
            tenantOpts: facets.tenantOpts,
            onClose: () => s.setModal(null),
            onAppended
          })
        : null
    ]
  })
}

// ---------------------------------------------------------------------------
// Part A control plane (DESIGN.md Part 2): safe Markdown report viewer, Publish PR confirmation,
// repo harness audit drawer, design approval strip and panel / arena Re-evaluate.
// ---------------------------------------------------------------------------

const SHA_SHORT = 12
const FULL_SHA_RE = /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/
const MD_LIST_RE = /^\s*([-*+]|\d+[.)])\s+/
const MD_TABLE_SEP_RE = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/
const MD_INLINE_RE = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(\*[^*\s][^*\n]*\*)|(\[[^\]\n]+\]\([^)\s]+\))/g
const shortSha = (s: Wire) => String(s || '').slice(0, SHA_SHORT)
const fmtKiB = (n: Wire) => `${(Math.max(0, Number(n) || 0) / 1024).toFixed(1)} KiB`

// Only absolute https:// URLs become links; javascript:, data:, relative and file paths stay text.
function safeMarkdownHref(raw: Wire) {
  const s = String(raw ?? '').trim()
  if (!/^https:\/\/[^\s"'<>\\`]+$/i.test(s) || mentionsHoldout(s)) return null
  try {
    const u = new URL(s)
    return u.protocol === 'https:' && u.hostname && !u.username && !u.password ? u.href : null
  } catch {
    return null
  }
}

// Inline tokens: text | code | strong | em | link (https only). Never HTML.
function parseInlineMarkdown(text: Wire) {
  const s = String(text ?? '')
  const re = new RegExp(MD_INLINE_RE.source, 'g')
  const out = []
  let last = 0
  let m
  while ((m = re.exec(s))) {
    if (m.index > last) out.push({ type: 'text', text: s.slice(last, m.index) })
    const t = m[0]
    if (m[1]) out.push({ type: 'code', text: t.slice(1, -1) })
    else if (m[2]) out.push({ type: 'strong', text: t.slice(2, -2) })
    else if (m[3]) out.push({ type: 'em', text: t.slice(1, -1) })
    else {
      const lm = /^\[([^\]]+)\]\(([^)\s]+)\)$/.exec(t)
      const href = lm ? safeMarkdownHref(lm[2]) : null
      out.push(href ? { type: 'link', text: lm![1], href } : { type: 'text', text: t })
    }
    last = re.lastIndex
  }
  if (last < s.length) out.push({ type: 'text', text: s.slice(last) })
  return out
}

// Block tokens: heading | paragraph | code | quote | list | table | rule.
function parseMarkdownBlocks(src: Wire) {
  const lines = String(src ?? '').replace(/\r\n?/g, '\n').split('\n')
  const cells = (row: Wire) => {
    let t = row.trim()
    if (t.startsWith('|')) t = t.slice(1)
    if (t.endsWith('|')) t = t.slice(0, -1)
    return t.split('|').map((c: Wire) => c.trim())
  }
  const tableAt = (i: Wire) => lines[i]!.includes('|') && i + 1 < lines.length && lines[i + 1]!.includes('|') && lines[i + 1]!.includes('-') && MD_TABLE_SEP_RE.test(lines[i + 1]!)
  const startsBlock = (i: Wire) => /^\s*(```|~~~|#{1,6}\s|>)/.test(lines[i]!) || MD_LIST_RE.test(lines[i]!) || tableAt(i)
  const blocks: Wire[] = []
  let i = 0
  while (i < lines.length) {
    const l = lines[i]!
    if (!l.trim()) { i++; continue }
    const fence = /^\s*(```|~~~)\s*([A-Za-z0-9_+-]*)/.exec(l)
    if (fence) {
      const buf = []
      i++
      while (i < lines.length && !lines[i]!.trim().startsWith(fence[1]!)) buf.push(lines[i++]!)
      i++
      blocks.push({ type: 'code', lang: fence[2] || null, text: buf.join('\n') })
      continue
    }
    const h = /^(#{1,6})\s+(.*?)\s*#*\s*$/.exec(l)
    if (h) { blocks.push({ type: 'heading', level: Math.min(h[1]!.length, 4), text: h[2] }); i++; continue }
    if (/^\s*>/.test(l)) {
      const buf = []
      while (i < lines.length && /^\s*>/.test(lines[i]!)) buf.push(lines[i++]!.replace(/^\s*>\s?/, ''))
      blocks.push({ type: 'quote', text: buf.join(' ').trim() })
      continue
    }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(l)) { blocks.push({ type: 'rule' }); i++; continue }
    if (MD_LIST_RE.test(l)) {
      const ordered = /^\s*\d/.test(l)
      const items = []
      while (i < lines.length && MD_LIST_RE.test(lines[i]!) && /^\s*\d/.test(lines[i]!) === ordered) items.push(lines[i++]!.replace(MD_LIST_RE, ''))
      blocks.push({ type: 'list', ordered, items })
      continue
    }
    if (tableAt(i)) {
      const head = cells(l)
      i += 2
      const rows = []
      while (i < lines.length && lines[i]!.trim() && lines[i]!.includes('|')) rows.push(cells(lines[i++]!))
      blocks.push({ type: 'table', head, rows })
      continue
    }
    const buf = [l.trim()]
    i++
    while (i < lines.length && lines[i]!.trim() && !startsBlock(i)) buf.push(lines[i++]!.trim())
    blocks.push({ type: 'paragraph', text: buf.join(' ') })
  }
  return blocks
}

function renderInline(text: Wire, ctx: PluginContext) {
  return parseInlineMarkdown(text).map((t, i) => {
    if (t.type === 'code') return jsx('code', { key: i, children: t.text })
    if (t.type === 'strong') return jsx('strong', { key: i, children: t.text })
    if (t.type === 'em') return jsx('em', { key: i, children: t.text })
    if (t.type === 'link') {
      return jsx('a', {
        key: i,
        href: t.href,
        target: '_blank',
        rel: 'noopener noreferrer',
        onClick: (e: Wire) => {
          e?.preventDefault?.()
          openExternalUrl(ctx, t.href)
        },
        children: t.text
      })
    }
    return t.text
  })
}

// Markdown as plain React elements: text is always a child string, never markup.
function renderMarkdown(src: Wire, ctx: PluginContext) {
  return parseMarkdownBlocks(src).map((b, i) => {
    if (b.type === 'heading') return jsx(`h${b.level}` as ElementType, { key: i, children: renderInline(b.text, ctx) })
    if (b.type === 'code') return jsx('pre', { key: i, 'data-lang': b.lang || undefined, children: jsx('code', { children: b.text }) })
    if (b.type === 'quote') return jsx('blockquote', { key: i, children: jsx('p', { children: renderInline(b.text, ctx) }) })
    if (b.type === 'rule') return jsx('hr', { key: i })
    if (b.type === 'list') return jsx(b.ordered ? 'ol' : 'ul', { key: i, children: b.items.map((it: Wire, j: number) => jsx('li', { key: j, children: renderInline(it, ctx) })) })
    if (b.type === 'table') {
      return jsx('div', {
        key: i,
        className: 'fc-md-table',
        children: jsxs('table', {
          children: [
            jsx('thead', { children: jsx('tr', { children: b.head.map((c: Wire, j: Wire) => jsx('th', { key: j, children: renderInline(c, ctx) })) }) }),
            jsx('tbody', { children: b.rows.map((r: Wire, k: number) => jsx('tr', { key: k, children: r.map((c: Wire, j: Wire) => jsx('td', { key: j, children: renderInline(c, ctx) })) })) })
          ]
        })
      })
    }
    return jsx('p', { key: i, children: renderInline(b.text, ctx) })
  })
}

// GET /workstreams/{tenant}/report -> view model. Lines that still mention holdout are withheld client
// side too; the filename is always the bare `investigation.md`, never a path.
function reportView(data: Wire) {
  const r = data && typeof data === 'object' && !Array.isArray(data) ? data : {}
  if (r.exists !== true || typeof r.content !== 'string') return { exists: false }
  let redacted = r.redacted === true
  const lines = r.content.split('\n').map((line: Wire) => {
    if (!mentionsHoldout(line)) return line
    redacted = true
    return '[redacted]'
  })
  const size = Number.isFinite(r.size_bytes) && r.size_bytes >= 0 ? r.size_bytes : utf8Bytes(r.content)
  return {
    exists: true,
    content: lines.join('\n'),
    truncated: r.truncated === true,
    redacted,
    sizeBytes: size,
    shownBytes: utf8Bytes(lines.join('\n')),
    updated: typeof r.updated_at === 'string' ? fmtTrailClock(r.updated_at) : null
  }
}

function ReportModal({ ctx, tenant, label, onClose }: { ctx: PluginContext; tenant: Wire; label: Wire; onClose: Handler }) {
  const queryClient = useQueryClient()
  const closeRef = useRef<Wire>(null)
  const key = ['factonio', 'report', tenant]
  const q = useQuery({
    queryKey: key,
    queryFn: () => ctx.rest<Wire>(`/workstreams/${encodeURIComponent(tenant)}/report`),
    staleTime: 60000,
    retry: false
  })
  const view = q?.data != null ? reportView(q.data) : null
  let body
  let state
  if (q?.isError && q?.data == null) {
    state = 'error'
    const e = describeSaveError(q.error)
    body = jsx(Banner, {
      tone: 'bad',
      title: e.status ? `Couldn’t load the report (${e.status}).` : 'Couldn’t load the report.',
      children: e.status === 403 ? 'The file is not a regular file, so it was not read.' : e.status ? e.detail : 'The report endpoint could not be reached.',
      action: jsxs('button', { key: 'r', type: 'button', className: 'fc-btn fc-btn--s', 'data-action': 'retry-report', onClick: () => retryQuery(q, queryClient, key), children: [jsx(Icon, { name: 'retry', size: 11 }), 'Retry'] })
    })
  } else if (!view) {
    state = 'loading'
    body = jsxs('div', { className: 'fc-m-skel', 'aria-busy': 'true', children: [jsx('span', { style: { width: '60%' } }), jsx('span', {}), jsx('span', { style: { width: '90%' } }), jsx('span', { style: { width: '70%' } })] })
  } else if (!view.exists) {
    state = 'missing'
    body = jsxs('div', {
      className: 'fc-trail-state',
      'data-state': 'missing',
      children: [jsx('h3', { children: 'Report not written yet' }), jsxs('p', { children: ['The investigation hasn’t produced ', jsx('code', { children: 'investigation.md' }), ' yet. It appears here once the investigate card finishes.'] })]
    })
  } else {
    state = view.truncated ? 'truncated' : 'populated'
    body = [
      jsxs('div', {
        key: 'meta',
        className: 'fc-m-meta',
        children: [
          jsxs('span', { className: 'fc-chip', 'data-field': 'filename', children: [jsx(Icon, { name: 'doc', size: 11 }), 'investigation.md'] }),
          jsx('span', { className: 'fc-m-note', children: [view.updated ? `updated ${view.updated}` : null, view.truncated ? `${fmtKiB(view.shownBytes)} of ${fmtKiB(view.sizeBytes)}` : fmtKiB(view.sizeBytes)].filter(Boolean).join(' · ') })
        ]
      }),
      view.truncated ? jsx(Banner, { key: 'trunc', tone: 'warn', role: 'note', title: 'Truncated at the 256 KiB cap.', children: 'The end of the report isn’t shown.' }) : null,
      view.redacted ? jsx(Banner, { key: 'red', tone: 'info', icon: 'shield', role: 'note', title: 'Redacted.', children: 'Lines the information barrier restricts were withheld before display.' }) : null,
      jsx('article', { key: 'md', className: 'fc-md', 'aria-label': 'Investigation report', children: renderMarkdown(view.content, ctx) })
    ]
  }
  return jsx(ConfirmModal, {
    id: 'fc-report',
    title: 'Investigation report',
    sub: [jsx('code', { key: 'c', children: label }), ' · investigate · read-only'],
    size: 'wide',
    onClose,
    initialFocusRef: closeRef,
    lastRef: closeRef,
    foot: (close: Wire) => [
      jsxs('span', { key: 'n', className: 'fc-m-note', children: [jsx(Icon, { name: 'shield', size: 12 }), 'Read-only. Rendered as plain elements; HTML in the file is shown as text.'] }),
      jsx('span', { key: 's', className: 'fc-spacer' }),
      jsx('button', { key: 'c', type: 'button', className: 'fc-btn', ref: closeRef, 'data-action': 'close-report', onClick: close, children: 'Close' })
    ],
    children: jsx('div', { className: 'fc-m-report', 'data-state': state, children: body })
  })
}

// Local verification of an unpublished branch from the polled /cards lanes. Mirrors
// metrics.local_branch_verification_status; the server re-checks before anything is pushed.
function localVerification(target: Wire, wsCards: Wire, panels: Wire) {
  const sha = low(target?.head_sha)
  const repo = low(target?.repo)
  const lanes = (Array.isArray(wsCards) ? wsCards : []).filter(c => {
    const lt = c?.local_target
    if (!lt || (c.phase !== 'verify-diff' && c.phase !== 'verify-blackbox')) return false
    return lt.branch === target.branch && low(lt.head_sha) === sha && (!repo || !lt.repo || low(lt.repo) === repo)
  })
  if (!lanes.length) return { verified: false, mode: 'none', label: 'not verified', reason: 'No local verification at this head yet.', lanes: [] }
  const standard = lanes.filter(c => !c.panel_id)
  const blockers = standard.filter(c => (['reject', 'warn'] as (string | null)[]).includes(verdictTone(c.verdict)))
  if (blockers.length) return { verified: false, mode: 'standard', label: 'rejected', reason: `${plural(blockers.length, 'verification card', 'verification cards')} rejected or inconclusive at this head.`, lanes }
  const panelIds = new Set(lanes.filter(c => c.panel_id).map(c => String(c.panel_id)))
  if (panelIds.size) {
    const p = (Array.isArray(panels) ? panels : []).find(x => panelIds.has(x.id))
    if (p && p.consensus === 'pass') return { verified: true, mode: 'panel', label: `Panel PASS · ${plural(Array.isArray(p.vendors) ? p.vendors.length : p.lanes.length, 'vendor', 'vendors')}`, reason: '', lanes, panelId: p.id }
    return { verified: false, mode: 'panel', label: `Panel ${p?.consensus || 'pending'}`, reason: 'The verification panel has not reached a pass consensus.', lanes }
  }
  const passed = (ph: Wire) => standard.some(c => c.phase === ph && c.status === 'done' && verdictTone(c.verdict) === 'pass')
  const allDone = standard.every(c => c.status === 'done' && verdictTone(c.verdict) === 'pass')
  if (passed('verify-diff') && passed('verify-blackbox') && allDone) return { verified: true, mode: 'standard', label: 'Code Check PASS · Behavior Check PASS', reason: '', lanes }
  return { verified: false, mode: 'standard', label: 'verifying', reason: 'Code Check and Behavior Check must both pass at this head.', lanes }
}

// Publish PR is offered only for a non-verify card with an unpublished local target, a known
// owner/repo, a full head SHA and passing local verification at exactly that SHA.
function publishEligibility(card: Wire, wsCards: Wire, panels: Wire) {
  const t = card?.local_target
  if (!t || typeof t !== 'object' || Array.isArray(t)) return { eligible: false, reason: 'no-local-target' }
  if (card.pr) return { eligible: false, reason: 'has-pr' }
  if (card.phase === 'verify-diff' || card.phase === 'verify-blackbox') return { eligible: false, reason: 'verify-card' }
  const branch = barrierStr(t.branch)
  const sha = low(t.head_sha)
  const repo = barrierStr(t.repo)
  if (!branch || !FULL_SHA_RE.test(sha)) return { eligible: false, reason: 'invalid-target' }
  const target = {
    repo: repo && GH_SLUG.test(repo) ? repo : null,
    branch,
    base_branch: barrierStr(t.base_branch),
    head_sha: sha,
    pr_title: barrierStr(t.pr_title),
    pr_body: barrierStr(t.pr_body)
  }
  if (!target.repo) return { eligible: false, reason: 'unknown-repo', target }
  const verification = localVerification(target, wsCards, panels)
  return { eligible: verification.verified, reason: verification.verified ? null : 'unverified', target, verification }
}

function publishDefaults(card: Wire, target: Wire, verification: Wire) {
  return {
    title: target.pr_title || stripTag(card?.title) || target.branch,
    body: target.pr_body || `Verified locally: ${verification?.label || 'local verification passed'} at ${shortSha(target.head_sha)}.`,
    draft: false
  }
}

// POST /publish-pr body: the exact verified target plus the confirmed, edited title / body.
function publishRequestBody(target: Wire, form: Wire, card: Wire) {
  const body: Record<string, Wire> = {
    repo: target.repo,
    branch: target.branch,
    expected_head_sha: target.head_sha,
    title: String(form?.title ?? '').trim(),
    draft: !!form?.draft,
    confirmed: true
  }
  const text = String(form?.body ?? '').trim()
  if (text) body.body = text
  if (target.base_branch) body.base_branch = target.base_branch
  if (typeof card?.tenant === 'string' && TENANT_SLUG_RE.test(card.tenant)) body.tenant = card.tenant
  if (typeof card?.id === 'string' && card.id) body.card_id = card.id
  return body
}

const PUBLISH_ERROR_TITLES: Readonly<Record<string, string>> = { 404: 'Repository not registered', 409: 'Publish refused', 422: 'Request rejected', 502: 'GitHub push failed' }
function publishErrorText(err: Wire, sha: Wire) {
  if (err?.status === 409) return `Nothing was pushed: ${sha} is no longer the verified head, or its verification changed. Re-verify before publishing.`
  if (err?.status === 502) return 'GitHub push or PR readback failed. Retry is safe; no duplicate PR is created.'
  return err?.status ? err.detail : 'Network error. Nothing was pushed.'
}

// Innermost structured object of a rejected ctx.rest call (FastAPI nests refusals as {detail: {...}}),
// or null when the server sent no JSON object.
function errorDetailObject(err: Wire) {
  const e = err && typeof err === 'object' ? err : {}
  let body = e.detail ?? e.body ?? e.data ?? e.response?.data
  if (body == null) body = /(?:^|[^0-9])[1-5][0-9]{2}:\s?([\s\S]*)$/.exec(String(e.message ?? ''))?.[1]
  if (typeof body === 'string') {
    try { body = JSON.parse(body.trim()) } catch { return null }
  }
  for (let i = 0; i < 3 && body?.detail && typeof body.detail === 'object' && !Array.isArray(body.detail); i++) body = body.detail
  return body && typeof body === 'object' && !Array.isArray(body) ? body : null
}

const HEX_SHA = /^[0-9a-f]{7,40}$/i
// 409 drift facts: the observed head (when it differs from the verified one) and the scrubbed server message.
function publishDrift(info: Wire, verifiedSha: Wire) {
  if (!info) return null
  const expected = HEX_SHA.test(String(info.expected_head_sha || '')) ? info.expected_head_sha : verifiedSha
  const observed = HEX_SHA.test(String(info.head_sha || '')) && String(info.head_sha).toLowerCase() !== String(expected || '').toLowerCase() ? info.head_sha : null
  const message = barrierStr(info.error) || barrierStr(info.message)
  return observed || message ? { expected, observed, message } : null
}

function PublishModal({ ctx, card, target, verification, onClose }: { ctx: PluginContext; card: Wire; target: Wire; verification: Wire; onClose: Handler }) {
  const queryClient = useQueryClient()
  const [form, setForm] = useState(() => publishDefaults(card, target, verification))
  const [tried, setTried] = useState(false)
  const [state, run] = useAction()
  const [errInfo, setErrInfo] = useState<Wire>(null)
  const [copied, setCopied] = useState(false)
  const titleRef = useRef<Wire>(null)
  const goRef = useRef<Wire>(null)
  const busy = state.status === 'busy'
  const done = state.status === 'ok' ? state.result : null
  const err = state.status === 'error' ? state.error : null
  const titleErr = tried && !String(form.title).trim()
  const set = (k: Wire, v: Wire) => setForm(prev => ({ ...prev, [k]: v }))
  const submit = async (e: Wire) => {
    e?.preventDefault?.()
    if (busy) return
    setTried(true)
    if (!String(form.title).trim()) return
    setErrInfo(null)
    const res = await run(async () => {
      try {
        return await ctx.rest<Wire>('/publish-pr', { method: 'POST', body: publishRequestBody(target, form, card) })
      } catch (error) {
        setErrInfo(errorDetailObject(error))
        throw error
      }
    })
    if (res.ok) {
      const n = res.result?.pr_number
      host.notify?.({ kind: 'info', message: n ? `Published PR #${n}` : 'Published the PR' })
      invalidateKeys(queryClient, [['factonio', 'cards'], ['factonio', 'trail']])
    }
  }
  const sha = shortSha(target.head_sha)
  const drift = err?.status === 409 ? publishDrift(errInfo, target.head_sha) : null
  const facts = [
    ['Repository', jsx('code', { children: target.repo })],
    ['Branch', [jsx('code', { key: 'b', children: target.branch }), ' → ', jsx('code', { key: 'base', children: target.base_branch || 'default branch' })]],
    ['Verified head', [
      jsx('span', { key: 'sha', className: 'fc-chip', 'data-field': 'head', title: target.head_sha, children: jsx('code', { children: sha }) }),
      jsxs('button', {
        key: 'copy',
        type: 'button',
        className: 'fc-chip fc-copy-sha',
        'data-action': 'copy-sha',
        'data-tone': copied ? 'ok' : undefined,
        'aria-label': `Copy verified head SHA ${target.head_sha}`,
        title: 'Copy the full verified head SHA',
        onClick: async () => {
          if (await copyText(ctx, target.head_sha, 'head SHA')) {
            setCopied(true)
            setTimeout(() => setCopied(false), 1200)
          }
        },
        children: [jsx(Icon, { key: 'i', name: copied ? 'check' : 'copy', size: 10 }), copied ? 'Copied' : 'Copy']
      })
    ]],
    ['Local verification', jsxs('span', { className: 'fc-chip', 'data-tone': 'ok', children: [jsx(Icon, { name: 'check', size: 10 }), verification.label] })]
  ]
  if (done) {
    const url = typeof done.url === 'string' && /^https:\/\//i.test(done.url) ? done.url : null
    return jsx(ConfirmModal, {
      id: 'fc-publish',
      title: 'PR published',
      sub: 'Readback confirmed on GitHub.',
      onClose,
      initialFocusRef: titleRef,
      lastRef: titleRef,
      foot: (close: Wire) => [jsx('span', { key: 's', className: 'fc-spacer' }), jsx('button', { key: 'd', type: 'button', className: 'fc-btn fc-btn--primary', ref: titleRef, 'data-action': 'close-modal', onClick: close, children: 'Done' })],
      children: [
        jsx(Banner, { key: 'ok', tone: 'ok', icon: 'check', title: `${target.repo} #${done.pr_number ?? '?'} is open${form.draft ? ' as a draft' : ''}.`, children: form.title }),
        jsxs('dl', {
          key: 'facts',
          className: 'fc-m-facts',
          children: [
            jsx('dt', { children: 'Pull request' }),
            jsx('dd', {
              children: url
                ? jsxs('a', { className: 'fc-chip', 'data-tone': 'ok', href: url, target: '_blank', rel: 'noopener noreferrer', 'data-action': 'open-pr', onClick: (e: Wire) => { e?.preventDefault?.(); openExternalUrl(ctx, url) }, children: [url.replace(/^https:\/\//, ''), jsx(Icon, { key: 'e', name: 'ext', size: 10 })] })
                : `#${done.pr_number ?? '?'}`
            }),
            jsx('dt', { children: 'Head' }),
            jsxs('dd', { children: [jsx('code', { children: sha }), ' (unchanged)'] }),
            jsx('dt', { children: 'Trail' }),
            jsxs('dd', { children: [jsx('code', { children: 'publish_pr' }), ' · actor human'] })
          ]
        })
      ]
    })
  }
  return jsx(ConfirmModal, {
    id: 'fc-publish',
    title: 'Publish PR to GitHub',
    sub: ['Pushes the verified branch to ', jsx('code', { key: 'o', children: 'origin' }), ' and opens a pull request.'],
    busy,
    onClose,
    initialFocusRef: titleRef,
    lastRef: goRef,
    foot: (close: Wire) => [
      jsx('span', { key: 'n', className: 'fc-m-note', 'aria-live': 'polite', children: busy ? 'Publishing… pushing branch and reading the PR back' : '' }),
      jsx('span', { key: 's', className: 'fc-spacer' }),
      jsx('button', { key: 'c', type: 'button', className: 'fc-btn', 'data-action': 'cancel-modal', disabled: busy, onClick: close, children: 'Cancel' }),
      jsxs('button', {
        key: 'go',
        type: 'button',
        className: 'fc-btn fc-btn--primary',
        ref: goRef,
        'data-action': 'publish-go',
        disabled: busy,
        onClick: submit,
        children: [busy ? jsx('span', { key: 'sp', className: 'fc-spin', 'aria-hidden': 'true' }) : jsx(Icon, { key: 'i', name: 'up', size: 12 }), err ? 'Retry publish' : busy ? 'Publishing…' : form.draft ? 'Publish Draft PR' : 'Publish to GitHub']
      })
    ],
    children: jsxs('form', {
      className: 'fc-m-form',
      noValidate: true,
      onSubmit: submit,
      children: [
        err
          ? jsx(Banner, {
              key: 'err',
              tone: 'bad',
              title: err.status ? `${err.status} · ${drift?.observed ? 'Head drifted' : PUBLISH_ERROR_TITLES[err.status] || 'Publish failed'}` : 'Publish failed',
              children: drift
                ? [
                    drift.observed
                      ? jsxs('span', { key: 'h', 'data-field': 'drift', children: ['The branch is now at ', jsx('code', { key: 'o', 'data-field': 'observed-head', title: drift.observed, children: shortSha(drift.observed) }), ', not the verified ', jsx('code', { key: 'v', 'data-field': 'verified-head', title: drift.expected, children: shortSha(drift.expected) }), '. Re-verify before publishing.'] })
                      : publishErrorText(err, sha),
                    ' Your title and body are kept.',
                    drift.message ? jsx('span', { key: 'd', className: 'fc-banner-detail', 'data-field': 'server-detail', children: drift.message }) : null
                  ]
                : `${publishErrorText(err, sha)} Your title and body are kept.`
            })
          : null,
        jsx('dl', { key: 'facts', className: 'fc-m-facts', children: facts.flatMap(([k, v]) => [jsx('dt', { key: `${k}-t`, children: k }), jsx('dd', { key: `${k}-d`, children: v })]) }),
        jsxs('div', {
          key: 'title',
          className: 'fc-field',
          'data-field': 'title',
          children: [
            jsx('label', { htmlFor: 'fc-pp-title', children: 'PR title' }),
            jsx('input', { id: 'fc-pp-title', ref: titleRef, className: 'fc-input', type: 'text', value: form.title, disabled: busy, 'aria-invalid': titleErr ? 'true' : undefined, 'aria-describedby': titleErr ? 'fc-pp-title-e' : undefined, onChange: (ev: Wire) => set('title', ev?.target?.value ?? '') }),
            titleErr ? jsx('span', { className: 'fc-field-err', id: 'fc-pp-title-e', children: 'A title is required.' }) : null
          ]
        }),
        jsxs('div', {
          key: 'body',
          className: 'fc-field',
          'data-field': 'body',
          children: [
            jsxs('label', { htmlFor: 'fc-pp-body', children: ['PR body', jsx('span', { key: 'o', className: 'fc-field-hint', children: ' (optional)' })] }),
            jsx('textarea', { id: 'fc-pp-body', className: 'fc-input', rows: 6, value: form.body, disabled: busy, onChange: (ev: Wire) => set('body', ev?.target?.value ?? '') })
          ]
        }),
        jsxs('label', { key: 'draft', className: 'fc-chk', children: [jsx('input', { type: 'checkbox', 'data-field': 'draft', checked: !!form.draft, disabled: busy, onChange: (ev: Wire) => set('draft', !!ev?.target?.checked) }), 'Open as draft PR'] }),
        jsxs('p', {
          key: 'note',
          className: 'fc-m-shield',
          children: [jsx(Icon, { name: 'shield', size: 12 }), jsxs('span', { children: ['The server re-checks that ', jsx('code', { key: 's', children: sha }), ' is still the verified head. If the branch moved, nothing is pushed.'] })]
        })
      ]
    })
  })
}

// POST /repos/{slug}/harness/audit -> drawer view model.
const AUDIT_CLASS_TONE: Readonly<Record<string, string>> = { clean: 'ok', doc_drift: 'warn', harness_gap: 'bad', product_regression: 'bad' }
function formatHarnessAudit(res: Wire) {
  const r = res && typeof res === 'object' && !Array.isArray(res) ? res : {}
  const text = (x: Wire) => {
    if (typeof x === 'string') return x
    if (x && typeof x === 'object') {
      if (typeof x.name === 'string' && Array.isArray(x.changed_files)) return `${x.name} — ${x.changed_files.filter((f: Wire) => typeof f === 'string').join(', ') || 'covered files changed'}`
      for (const k of ['message', 'path', 'file', 'name', 'glob', 'hook']) if (typeof x[k] === 'string') return x[k]
      try { return JSON.stringify(x) } catch { return '' }
    }
    return x == null ? '' : String(x)
  }
  const list = (v: Wire) => [...new Set((Array.isArray(v) ? v : []).map(text).filter(s => s && !mentionsHoldout(s)))]
  // Fail closed: an unrecognised payload never reads as clean.
  const severity = ['clean', 'stale', 'missing'].includes(r.severity) ? r.severity : r.drifted === true ? 'stale' : r.drifted === false ? 'clean' : 'unknown'
  const dc = r.drift_classification
  const named = typeof dc === 'string' ? dc : dc && typeof dc === 'object' && typeof dc.classification === 'string' ? dc.classification : null
  const classification = barrierStr(named) || (severity === 'clean' ? 'clean' : 'unknown')
  const gate = r.gate_loosening && typeof r.gate_loosening === 'object' ? r.gate_loosening : {}
  const gateItems = list(gate.findings)
  return {
    severity,
    tone: severity === 'clean' ? 'ok' : severity === 'missing' ? 'bad' : 'warn',
    mode: barrierStr(r.mode) || (r.present === false ? 'absent' : 'unknown'),
    classification,
    classTone: AUDIT_CLASS_TONE[classification] || 'warn',
    driftedFiles: list([...(Array.isArray(r.uncovered_changed_files) ? r.uncovered_changed_files : []), ...(Array.isArray(r.visual_baseline_changes) ? r.visual_baseline_changes : [])]),
    staleInvariants: list(r.stale_invariants),
    gateLoosening: gateItems.length ? gateItems : gate.loosened === true ? ['A required gate was loosened since the base.'] : [],
    manifestErrors: list(r.manifest_errors),
    recommendations: list(r.recommendations),
    head: barrierStr(r.head_commit) ? String(r.head_commit).slice(0, 7) : null
  }
}

function AuditDrawer({ repo, audit, onRun, onClose, id }: { repo: Wire; audit: Wire; onRun: Handler; onClose: Handler; id: Wire }) {
  const label = repo.repo || repo.slug
  const btns = [
    jsxs('button', { key: 'r', type: 'button', className: 'fc-btn fc-btn--s', 'data-action': 're-audit', disabled: audit.status === 'busy', onClick: onRun, children: [jsx(Icon, { name: 'retry', size: 11 }), 'Re-audit'] }),
    jsx('button', { key: 'c', type: 'button', className: 'fc-btn fc-btn--s', 'data-action': 'close-audit', onClick: onClose, children: 'Close' })
  ]
  let inner
  if (audit.status === 'busy') {
    inner = jsxs('div', {
      key: 'busy',
      className: 'fc-au-h',
      'aria-busy': 'true',
      children: [jsx('span', { className: 'fc-spin', 'aria-hidden': 'true' }), jsxs('span', { children: ['Auditing ', jsx('code', { children: '.factonio/' }), ' against ', jsx('code', { children: repo.default_branch || 'HEAD' }), ' — read-only, no repo files touched…'] })]
    })
  } else if (audit.status === 'error') {
    const e = audit.error || {}
    inner = [
      jsx(Banner, {
        key: 'e',
        tone: 'bad',
        title: e.status === 409 ? '409 · Local checkout missing.' : e.status ? `Audit failed (${e.status}).` : 'Audit failed.',
        children: e.status === 409 ? [jsx('code', { key: 'c', children: label }), ' has no checkout on this machine, so the harness can’t be audited. Clone it or update the registered path, then re-audit.'] : `${e.status ? e.detail : 'The server could not be reached.'} Nothing was changed.`
      }),
      jsxs('div', { key: 'h', className: 'fc-au-h', children: [jsx('span', { className: 'fc-spacer' }), ...btns] })
    ]
  } else {
    const v = formatHarnessAudit(audit.result)
    const card = (key: Wire, title: Wire, items: Wire, full?: Wire) => jsxs('section', {
      key,
      'data-section': key,
      className: full ? 'fc-au-full' : undefined,
      children: [
        jsx('h4', { children: full ? title : `${title} · ${items.length}` }),
        items.length ? jsx('ul', { children: items.map((x: Wire, i: Wire) => jsx('li', { key: i, children: x })) }) : jsx('p', { className: 'fc-au-none', children: 'None' })
      ]
    })
    inner = [
      jsxs('div', {
        key: 'h',
        className: 'fc-au-h',
        children: [
          jsxs('span', { className: 'fc-chip', 'data-tone': v.tone, 'data-field': 'severity', children: [jsx(Icon, { name: v.severity === 'clean' ? 'check' : 'attention', size: 10 }), v.severity] }),
          jsxs('span', { className: 'fc-chip', 'data-field': 'mode', children: ['mode ', jsx('code', { children: v.mode })] }),
          jsxs('span', { className: 'fc-chip', 'data-tone': v.classification === 'clean' ? undefined : v.classTone, 'data-field': 'drift', children: ['drift ', jsx('code', { children: v.classification })] }),
          jsxs('span', { className: 'fc-m-note', children: ['audited just now · logged ', jsx('code', { children: 'harness_audit' }), ' to trail'] }),
          jsx('span', { className: 'fc-spacer' }),
          ...btns
        ]
      }),
      v.severity === 'clean' && !v.recommendations.length
        ? jsxs('p', { key: 'ok', className: 'fc-m-note', children: [jsx(Icon, { name: 'check', size: 11 }), v.head ? ['feature_map, hooks and invariants match the tree at ', jsx('code', { key: 'h', children: v.head }), '.'] : 'feature_map, hooks and invariants match the tree.'] })
        : jsxs('div', {
            key: 'grid',
            className: 'fc-au-grid',
            children: [
              card('drifted', 'Drifted files', v.driftedFiles),
              card('stale', 'Stale invariants', v.staleInvariants),
              card('gate', 'Gate loosening', v.gateLoosening),
              card('manifest', 'Manifest errors', v.manifestErrors),
              card('recs', 'Recommendations', v.recommendations, true)
            ]
          })
    ]
  }
  return jsx('tr', {
    className: 'fc-au-row',
    'data-slug': repo.slug,
    children: jsx('td', {
      colSpan: REPO_COLS,
      children: jsxs('div', {
        className: 'fc-au',
        id,
        role: 'region',
        'aria-label': `Harness audit result for ${label}`,
        'data-status': audit.status,
        children: [
          ...([] as Wire[]).concat(inner),
          jsxs('p', {
            key: 'note',
            className: 'fc-au-note',
            'data-field': 'audit-note',
            children: ['Read-only. The audit reads committed files through ', jsx('code', { key: 'c', children: '.git/index' }), ' and never changes the working tree.']
          })
        ]
      })
    })
  })
}

// --- sidebar actions ---------------------------------------------------------

const APPROVE_DESIGN_CODES = new Set(['approve_design', 'design_approved'])
const REVISE_DESIGN_CODES = new Set(['request_design_revision', 'design_revision_requested'])

// 'awaiting' | 'approved' | 'revising' | null for a finished design card. The newest active approval /
// revision row for the card (or an unscoped design row in its workstream) decides; once a newer
// Implementation card exists the design is taken as approved and no strip is shown.
function designApprovalState(card: Wire, wsCards: Wire, trailRows: Wire) {
  if (!card || card.phase !== 'design' || card.arena_role === 'candidate') return null
  if (card.status !== 'done' && card.status !== 'review') return null
  const rows = (Array.isArray(trailRows) ? trailRows : []).filter(d => d && !d.is_superseded &&
    (APPROVE_DESIGN_CODES.has(low(d.decision)) || REVISE_DESIGN_CODES.has(low(d.decision))) &&
    (d.card_id === card.id || (!d.card_id && low(d.phase) === 'design')))
  const newest = rows.sort((a, b) => (trailMs(b.ts) ?? 0) - (trailMs(a.ts) ?? 0))[0]
  if (newest) return APPROVE_DESIGN_CODES.has(low(newest.decision)) ? 'approved' : 'revising'
  if ((Array.isArray(wsCards) ? wsCards : []).some(c => c && c.phase === 'implement' && (c.created_at || 0) >= (card.created_at || 0) && c.id !== card.id)) return null
  return 'awaiting'
}

function DesignApproval({ ctx, card, state: initial }: { ctx: PluginContext; card: Wire; state: Wire }) {
  const queryClient = useQueryClient()
  const [kind, setKind] = useState<Wire>(null)
  const [note, setNote] = useState('')
  const [action, run, setAction] = useAction()
  const busy = action.status === 'busy'
  const recorded = action.status === 'ok' ? action.result : null
  const state = recorded ? (recorded.kind === 'approve' ? 'approved' : 'revising') : initial
  const approve = kind === 'approve'
  const code = approve ? 'approve_design' : 'request_design_revision'
  const send = async () => {
    if (busy || (!approve && !note.trim())) return
    const body: Record<string, Wire> = {
      decision: code,
      phase: 'design',
      why: note.trim() || 'Design approved from the Factonio sidebar.',
      confirmed: true
    }
    if (typeof card.tenant === 'string' && TENANT_SLUG_RE.test(card.tenant)) body.tenant = card.tenant
    if (card.id) body.card_id = card.id
    const res = await run(async () => ({ kind, row: (await ctx.rest<Wire>('/trail/decisions', { method: 'POST', body }))?.decision || null }))
    if (res.ok) {
      host.notify?.({ kind: 'info', message: approve ? 'Design approved' : 'Revision requested' })
      invalidateKeys(queryClient, [['factonio', 'trail']])
    }
  }
  const pill = jsx('span', {
    className: 'fc-sb-tag',
    'data-tone': state === 'awaiting' ? 'warn' : state === 'approved' ? 'pass' : 'info',
    'data-field': 'design-state',
    children: state === 'awaiting' ? 'awaiting approval' : state
  })
  let ctl = null
  if (recorded) {
    const id = recorded.row?.id
    ctl = jsx(Banner, {
      tone: recorded.kind === 'approve' ? 'ok' : 'info',
      icon: 'check',
      title: recorded.kind === 'approve' ? 'Design approved' : 'Revision requested',
      children: ['by you · just now', id ? [' · ', jsx('code', { key: 'c', children: id }), ' appended to trail.db'] : null]
    })
  } else if (state !== 'awaiting') {
    ctl = null
  } else if (kind) {
    const err = action.status === 'error' ? action.error : null
    ctl = jsxs('div', {
      className: 'fc-sb-confirm',
      role: 'group',
      'aria-label': approve ? 'Confirm design approval' : 'Request design revision',
      children: [
        err ? jsx(Banner, { key: 'e', tone: 'bad', title: err.status ? `Not recorded (${err.status}).` : 'Not recorded.', children: 'Your note is kept.' }) : null,
        jsxs('label', {
          key: 'l',
          children: [
            approve ? 'Note (optional)' : 'What needs to change? (required)',
            jsx('textarea', {
              className: 'fc-input',
              rows: 2,
              'data-field': 'design-note',
              value: note,
              disabled: busy,
              placeholder: approve ? 'Anything the builder should know' : 'e.g. Attention banner should collapse to one line when clean',
              onChange: (ev: Wire) => setNote(ev?.target?.value ?? '')
            })
          ]
        }),
        jsxs('div', { key: 'n', className: 'fc-sb-confirm-note', children: [jsx(Icon, { name: 'person', size: 11 }), jsxs('span', { children: ['Appends an immutable human decision · ', jsx('code', { children: code })] })] }),
        jsxs('div', {
          key: 'a',
          className: 'fc-sb-confirm-a',
          children: [
            jsxs('button', { type: 'button', className: 'fc-sb-btn fc-sb-btn--primary', 'data-action': 'design-confirm', disabled: busy || (!approve && !note.trim()), onClick: send, children: [busy ? jsx('span', { key: 's', className: 'fc-spin', 'aria-hidden': 'true' }) : null, approve ? 'Confirm approval' : 'Send revision request'] }),
            jsx('button', { type: 'button', className: 'fc-sb-btn', 'data-action': 'design-cancel', disabled: busy, onClick: () => { setKind(null); setAction({ status: 'idle' }) }, children: 'Cancel' })
          ]
        })
      ]
    })
  } else {
    ctl = jsxs('div', {
      className: 'fc-sb-appr-a',
      children: [
        jsxs('button', { type: 'button', className: 'fc-sb-btn fc-sb-btn--primary', 'data-action': 'design-approve', onClick: () => setKind('approve'), children: [jsx(Icon, { name: 'check', size: 11 }), 'Approve Design'] }),
        jsx('button', { type: 'button', className: 'fc-sb-btn', 'data-action': 'design-revise', onClick: () => setKind('revise'), children: 'Request Revision' })
      ]
    })
  }
  return jsxs('div', {
    className: 'fc-sb-appr',
    'data-state': state,
    onClick: (e: Wire) => e?.stopPropagation?.(),
    children: [jsx('div', { key: 'p', className: 'fc-sb-appr-top', children: pill }), ctl ? jsx('div', { key: 'c', children: ctl }) : null]
  })
}

function ReevalButton({ label, state, onRun }: { label: Wire; state: Wire; onRun: Handler }) {
  const busy = state.status === 'busy'
  return jsxs('button', {
    type: 'button',
    className: 'fc-sb-btn fc-sb-reeval',
    'data-action': 're-evaluate',
    'aria-label': `Re-evaluate ${label}`,
    title: `Re-evaluate ${label}`,
    'aria-busy': busy ? 'true' : undefined,
    disabled: busy,
    onClick: (e: Wire) => {
      e?.stopPropagation?.()
      return onRun()
    },
    children: [busy ? jsx('span', { key: 's', className: 'fc-spin', 'aria-hidden': 'true' }) : jsx(Icon, { key: 'i', name: 'retry', size: 11 }), jsx('span', { key: 'l', className: 'fc-sb-reeval-l', children: busy ? 'Evaluating' : 'Re-evaluate' })]
  })
}

function ReevalMessage({ state, onRun, what }: { state: Wire; onRun: Handler; what: Wire }) {
  if (state.status === 'ok') return jsxs('div', { className: 'fc-sb-strip-msg', 'data-tone': 'ok', role: 'status', children: [jsx(Icon, { name: 'check', size: 10 }), 'Updated just now'] })
  if (state.status !== 'error') return null
  const e = state.error || {}
  return jsxs('div', {
    className: 'fc-sb-strip-msg',
    'data-tone': 'bad',
    role: 'alert',
    children: [
      jsx(Icon, { name: 'attention', size: 10 }),
      jsx('span', { children: `Evaluate failed (${e.status ? `${e.status}: ${e.status === 404 ? `${what} not found` : e.detail}` : 'network error'}).` }),
      jsx('button', { type: 'button', className: 'fc-sb-linkbtn', 'data-action': 're-evaluate-retry', onClick: (e2: Wire) => { e2?.stopPropagation?.(); return onRun() }, children: 'Retry' })
    ]
  })
}

// --- sidebar --------------------------------------------------------------

// One `{ status, byTenant, byCard, retry }` view of the shared trail query.
function sidebarTrail(query: Wire, queryClient: Wire) {
  const data = query?.data
  const isError = !!query?.isError
  const retry = () => retryQuery(query, queryClient, TRAIL_QUERY_KEY)
  if (data == null) return { status: isError ? 'error' : 'loading', byTenant: new Map(), byCard: new Map(), retry }
  const all = trailDecisions(data)
  return { status: 'ready', stale: isError, byTenant: groupBy(all, (d: Wire) => d.tenant || ''), byCard: groupBy(all.filter((d: Wire) => d.card_id), (d: Wire) => d.card_id), retry }
}

function TrailItem({ d, why, hideCard }: { d: Wire; why: Wire; hideCard: Wire }) {
  const tone = resultTone(d.result)
  const phase = barrierStr(d.phase)
  const result = barrierStr(d.result)
  const decision = barrierStr(d.decision)
  const whyText = why ? barrierStr(d.why) : null
  const sup = !!d.is_superseded
  const pills = evidencePills(d, null).filter(p => !(hideCard && p.key === 'card_id'))
  const max = d.decision === 'deterministic_verify' ? 4 : 3
  const chip = (p: Wire) => jsx('span', {
    key: p.key,
    className: 'fc-sb-chip',
    'data-ev': p.key,
    'data-tone': p.tone || undefined,
    title: p.title,
    children: p.label ? `${p.label} ${p.text}` : p.text
  })
  const chips = [
    ...pills.slice(0, max).map(chip),
    pills.length > max
      ? jsx('span', { key: 'more', className: 'fc-sb-chip', 'data-ev': 'more', title: pills.slice(max).map(p => p.title).join(', '), children: `+${pills.length - max}` })
      : null
  ]
  return jsxs('li', {
    className: 'fc-sb-trail-item',
    'data-id': d.id,
    'data-superseded': String(sup),
    children: [
      jsxs('div', {
        className: 'fc-sb-trail-top',
        children: [
          jsx('span', { className: 'fc-sb-tag', 'data-phase': phase || '', children: phaseDisplayLabel(phase) || '—' }),
          jsx('span', { className: 'fc-sb-tag', 'data-tone': TRAIL_SB_TONE[String(tone)] || undefined, 'data-result': result || '', children: result || '—' }),
          sup
            ? jsx('span', { className: 'fc-sb-trail-sup', title: `Superseded by ${(d.superseded_by || []).join(', ')}`, children: 'superseded' })
            : null,
          jsx('time', { className: 'fc-sb-trail-time', dateTime: d.ts, title: d.ts, children: fmtTrailClock(d.ts) })
        ]
      }),
      jsx('p', { className: 'fc-sb-trail-title', title: decision ?? undefined, children: cardText(d.decision, '') === WITHHELD ? WITHHELD : humanDecision(decision) }),
      whyText ? jsx('p', { className: 'fc-sb-trail-why', children: whyText }) : null,
      pills.length ? jsx('div', { className: 'fc-sb-trail-ev', children: chips }) : null
    ]
  })
}

function TrailStrip({ tenant, trail, open, onToggle }: { tenant: Wire; trail: Wire; open: Wire; onToggle: Handler }) {
  if (!trail) return null
  if (trail.status === 'loading') {
    return jsx('div', {
      className: 'fc-sb-trail',
      children: jsxs('button', {
        type: 'button',
        className: 'fc-sb-trail-toggle',
        'data-action': 'toggle-trail',
        disabled: true,
        'aria-busy': 'true',
        children: [jsx(Icon, { name: 'trail' }), jsx('span', { children: 'Loading decisions…' })]
      })
    })
  }
  if (trail.status === 'error') {
    return jsx('div', {
      className: 'fc-sb-trail',
      children: jsxs('button', {
        type: 'button',
        className: 'fc-sb-trail-toggle',
        'data-action': 'retry-trail',
        title: 'Retry loading decisions',
        onClick: (e: Wire) => {
          e?.stopPropagation?.()
          trail.retry()
        },
        children: [
          jsx('span', { className: 'fc-sb-tone-attention', children: jsx(Icon, { name: 'attention' }) }),
          jsx('span', { style: { flex: 1, minWidth: 0 }, children: 'Decisions unavailable' }),
          jsx('span', { className: 'fc-sb-tone-running', children: 'Retry' })
        ]
      })
    })
  }
  const ds = trail.byTenant.get(tenant || '') || []
  if (!ds.length) return null
  const listId = `fc-sb-trail-${domSafe(tenant || '__ungrouped')}`
  const bad = ds.filter((d: Wire) => resultTone(d.result) === 'bad' && !d.is_superseded)
  const uniq = [...new Set(ds.map((d: Wire) => phaseDisplayLabel(barrierStr(d.phase))).filter(Boolean))]
  const phases = uniq.length > 3 ? `${uniq.slice(0, 3).join(' · ')} · +${uniq.length - 3}` : uniq.join(' · ')
  const cap = 5
  return jsxs('div', {
    className: 'fc-sb-trail',
    'data-tenant': tenant || '',
    children: [
      jsxs('button', {
        key: 'toggle',
        type: 'button',
        className: 'fc-sb-trail-toggle',
        'data-action': 'toggle-trail',
        'aria-expanded': String(open),
        'aria-controls': listId,
        onClick: onToggle,
        children: [
          jsx(Icon, { name: 'chev', className: 'fc-sb-chev' }),
          jsx(Icon, { name: 'trail' }),
          jsxs('span', { children: [jsx('span', { className: 'fc-sb-mono', children: String(ds.length) }), ds.length === 1 ? ' decision' : ' decisions'] }),
          jsx('span', { className: 'fc-sb-trail-phases', children: phases }),
          bad.length
            ? jsxs('span', {
                className: 'fc-sb-trail-flag',
                title: `${plural(bad.length, 'active decision', 'active decisions')} need attention: ${bad.map((d: Wire) => d.result).join(', ')}`,
                children: [jsx(Icon, { name: 'attention', size: 10 }), String(bad.length)]
              })
            : null
        ]
      }),
      open
        ? jsxs('ul', {
            key: 'list',
            className: 'fc-sb-trail-list',
            id: listId,
            'aria-label': 'Decisions for this workstream, newest first',
            children: [
              ...ds.slice(0, cap).map((d: Wire) => jsx(TrailItem, { key: d.id, d })),
              jsxs('li', {
                key: 'more',
                className: 'fc-sb-trail-more',
                children: [
                  jsx('span', { children: ds.length > cap ? `+${ds.length - cap} older` : 'Full ledger' }),
                  jsx('button', {
                    type: 'button',
                    'data-action': 'open-trail',
                    onClick: () => host.navigate(`${ROUTE_PATH}?tenant=${encodeURIComponent(tenant || '')}`),
                    children: 'Open in Decision Trail ›'
                  })
                ]
              })
            ]
          })
        : null
    ]
  })
}

function CardDecisions({ card, trail }: { card: Wire; trail: Wire }) {
  const ds = trail?.status === 'ready' ? trail.byCard.get(card.id) || [] : []
  let value
  if (!trail || trail.status === 'loading') value = jsx('span', { className: 'fc-sb-trail-none', children: 'Loading…' })
  else if (trail.status === 'error') value = jsx('span', { className: 'fc-sb-trail-none', children: 'Unavailable' })
  else if (!ds.length) value = jsx('span', { className: 'fc-sb-trail-none', children: 'None recorded' })
  else {
    value = jsx('ul', {
      className: 'fc-sb-trail-list',
      'aria-label': 'Decisions for this card, newest first',
      children: ds.map((d: Wire) => jsx(TrailItem, { key: d.id, d, why: true, hideCard: true }))
    })
  }
  return [
    jsxs('dt', {
      key: 'decisions-t',
      className: 'fc-sb-full fc-sb-trail-dt',
      children: ['Decisions', trail?.status === 'ready' ? jsx('span', { key: 'n', className: 'fc-sb-mono', children: ` · ${ds.length}` }) : null]
    }),
    jsx('dd', { key: 'decisions-d', className: 'fc-sb-full fc-sb-trail-dd', 'data-field': 'decisions', children: value })
  ]
}

// ---------------------------------------------------------------------------
// Verification Panels KPI, verify_panel / rigor status, and the /metrics/history trend strip.
// ---------------------------------------------------------------------------

function VerificationPanelsKpi({ m }: { m: Wire }) {
  const head = jsx('div', { className: 'fc-k', children: 'Verification Panels' })
  if (!m) {
    return jsxs('div', {
      className: 'fc-card fc-kpi-vp',
      children: [head, jsx('div', { className: 'fc-v', children: '—' }), jsx('div', { className: 'fc-hint', children: 'Loading' })]
    })
  }
  const vp = m.verification_panels && typeof m.verification_panels === 'object' ? m.verification_panels : {}
  const n = (k: Wire) => (Number.isFinite(vp[k]) ? vp[k] : 0)
  const total = n('total')
  if (!total) {
    return jsxs('div', {
      className: 'fc-card fc-kpi-vp',
      'data-state': 'empty',
      children: [head, jsx('div', { className: 'fc-v', children: '0' }), jsx('div', { className: 'fc-hint', children: 'No panels yet · repos with rigor high run one' })]
    })
  }
  const dis = n('disagreements')
  const parts = [['ok', 'pass', 'pass'], ['bad', 'reject', 'reject'], ['warn', 'inconclusive', 'inconcl.'], ['pending', 'pending', 'pending']]
  return jsxs('div', {
    className: 'fc-card fc-kpi-vp',
    'data-flag': dis ? 'disagree' : undefined,
    'data-state': 'populated',
    children: [
      head,
      jsxs('div', {
        className: 'fc-kpi-row',
        children: [
          jsxs('div', { className: 'fc-v', children: [String(total), jsx('span', { className: 'fc-kpi-unit', children: total === 1 ? 'panel' : 'panels' })] }),
          dis
            ? jsxs('span', { className: 'fc-kpi-flag', children: [jsx(Icon, { name: 'split', size: 11 }), plural(dis, 'panel disagreement', 'panel disagreements')] })
            : null
        ]
      }),
      jsx('div', {
        className: 'fc-kpi-bar',
        role: 'img',
        'aria-label': `${n('pass')} pass, ${n('reject')} reject, ${n('inconclusive')} inconclusive, ${n('pending')} pending`,
        children: parts.filter(([, k]) => n(k) > 0).map(([tone, k]) => jsx('span', { key: k, 'data-tone': tone, style: { flex: n(k) } }))
      }),
      jsx('div', {
        className: 'fc-kpi-break',
        children: parts.map(([tone, k, label]) => jsxs('span', {
          key: k,
          'data-tone': tone === 'pending' ? undefined : tone,
          children: [jsx('b', { children: String(n(k)) }), ` ${label}`]
        }))
      })
    ]
  })
}

// GET /models `verify_panel` (config.validate_verify_panel) + `default_rigor`.
function VerifyPanelStatus({ query }: { query: Wire }) {
  const title = jsx('span', { className: 'fc-vp-title', children: 'Verification panel' })
  if (query?.isError && query?.data == null) return null
  if (query?.data == null) {
    return jsxs('div', {
      className: 'fc-card fc-vp',
      'aria-busy': 'true',
      'data-state': 'loading',
      children: [jsx('div', { className: 'fc-vp-bar', children: title }), jsx('span', { className: 'fc-vp-skel' })]
    })
  }
  const p = query.data.verify_panel
  if (!p || typeof p !== 'object') return null
  const entries = Array.isArray(p.entries) ? p.entries : []
  const dups = Array.isArray(p.duplicate_vendors) ? p.duplicate_vendors : []
  const advisories = Array.isArray(p.advisories) ? p.advisories : []
  const rigor = query.data.default_rigor ? String(query.data.default_rigor) : null
  const state = p.valid ? 'ready' : entries.length ? 'incomplete' : 'unconfigured'
  const ready = {
    ready: jsxs('span', { className: 'fc-ready', 'data-tone': 'ok', children: [jsx(Icon, { name: 'check', size: 11 }), `Ready · ${plural(p.distinct_vendor_count ?? 0, 'vendor', 'vendors')}`] }),
    incomplete: jsxs('span', { className: 'fc-ready', 'data-tone': 'warn', children: [jsx(Icon, { name: 'attention', size: 11 }), 'Incomplete'] }),
    unconfigured: jsxs('span', { className: 'fc-ready', 'data-tone': 'muted', children: [jsx(Icon, { name: 'dot', size: 11 }), 'Unconfigured'] })
  }[state]
  const members = entries.length
    ? jsx('ul', {
        className: 'fc-vp-members',
        'aria-label': 'Panel members',
        children: entries.map((e: Wire, i: Wire) => {
          const pill = panelMemberVendorPill(e, dups)
          return jsxs('li', {
            key: `${i}:${e?.label}`,
            className: 'fc-vp-member',
            'data-vendor': e?.vendor ? String(e.vendor) : 'unknown',
            children: [
              jsx('span', { key: 'i', className: 'fc-vp-idx', children: String((Number.isInteger(e?.index) ? e.index : i) + 1) }),
              jsx('span', { key: 'l', className: 'fc-mono', title: String(e?.label ?? ''), children: String(e?.label ?? '—') }),
              pill ? jsx('span', { key: 'v', className: 'fc-vendor', 'data-dup': String(pill.warn), children: pill.text }) : null
            ]
          })
        })
      })
    : jsxs('p', { className: 'fc-vp-empty', children: ['No panel members. Add ≥2 models from different vendors under ', jsx('span', { className: 'fc-mono', children: 'settings.verify_panel' }), '.'] })
  const warn = !p.valid && p.warning
    ? jsxs('div', {
        className: 'fc-vp-warn',
        role: 'status',
        children: [
          jsx(Icon, { name: 'attention', size: 13 }),
          jsxs('div', {
            children: [
              String(p.warning),
              advisories.length ? jsx('ul', { children: advisories.map((a: Wire) => jsx('li', { key: a, children: String(a) })) }) : null
            ]
          })
        ]
      })
    : null
  return jsxs('div', {
    className: 'fc-card fc-vp',
    'aria-label': 'Verification panel and rigor status',
    'data-state': state,
    children: [
      jsxs('div', {
        className: 'fc-vp-bar',
        children: [
          title,
          jsx('span', { className: 'fc-vp-lbl', children: 'Default rigor' }),
          jsx('span', { className: 'fc-tag fc-rigor', 'data-rigor': rigor || '', children: rigor || 'invalid' }),
          ready,
          p.source && p.source !== 'unset' ? jsx('span', { className: 'fc-vp-src', title: 'Config source', children: String(p.source) }) : null
        ]
      }),
      members,
      warn
    ]
  })
}

// Inline-SVG sparkline geometry. Pure helpers, exported for tests.
const SPARK = { W: 240, H: 56, PX: 4, PT: 6, PB: 6 }
const finiteOrNull = (v: Wire) => (typeof v === 'number' && Number.isFinite(v) ? v : null)

function sparkX(i: Wire, n: Wire) {
  return n === 1 ? SPARK.W / 2 : SPARK.PX + (i * (SPARK.W - 2 * SPARK.PX)) / (n - 1)
}
function sparkY(v: Wire, lo: Wire, hi: Wire) {
  return SPARK.PT + (1 - (v - lo) / (hi - lo || 1)) * (SPARK.H - SPARK.PT - SPARK.PB)
}
// [[x, y] | null] per snapshot; null where the value is missing.
function sparkPoints(values: Wire, lo: Wire, hi: Wire) {
  const n = values.length
  return values.map((raw: Wire, i: Wire) => {
    const v = finiteOrNull(raw)
    return v == null ? null : [Number(sparkX(i, n).toFixed(1)), Number(sparkY(v, lo, hi).toFixed(1))]
  })
}
// "M x,y L x,y …"; a missing value starts a new segment instead of bridging the gap.
function sparkPath(points: Wire) {
  let d = ''
  let pen = false
  for (const p of points) {
    if (!p) { pen = false; continue }
    d += `${d ? ' ' : ''}${pen ? 'L' : 'M'}${p[0]},${p[1]}`
    pen = true
  }
  return d
}

const fmtCount = (v: Wire) => (finiteOrNull(v) == null ? '—' : String(v))
const fmtShortDate = (ts: Wire) => {
  const ms = trailMs(ts)
  return ms == null ? '—' : new Date(ms).toLocaleDateString([], { month: 'short', day: 'numeric' })
}
const ptsDelta = (d: Wire) => `${Math.round(Math.abs(d) * 100)} pts`
const passDomain = (vals: Wire) => (vals.some((v: Wire) => v != null && v < 0.6) ? [0, 1] : [0.6, 1])
const maxOf = (vals: Wire) => Math.max(0, ...vals.filter((v: Wire) => v != null))

const TREND_METRICS = [
  {
    metric: 'pass',
    title: 'Verification Pass Rate',
    a: (s: Wire) => finiteOrNull(s.diff_pass_rate),
    b: (s: Wire) => finiteOrNull(s.blackbox_pass_rate),
    domains: (as: Wire, bs: Wire) => { const d = passDomain([...as, ...bs]); return [d, d] },
    upGood: true,
    fmt: fmtPct,
    delta: ptsDelta,
    flat: (d: Wire) => Math.round(d * 100) === 0,
    sub: (s: Wire) => `Behavior ${fmtPct(finiteOrNull(s.blackbox_pass_rate))}`,
    legend: ['Code check', 'Behavior check'],
    read: (s: Wire) => [['Code', fmtPct(finiteOrNull(s.diff_pass_rate))], ['Behavior', fmtPct(finiteOrNull(s.blackbox_pass_rate))]]
  },
  {
    metric: 'escape',
    title: 'Escape Rate',
    a: (s: Wire) => finiteOrNull(s.escape_rate),
    domains: (as: Wire) => [[0, Math.max(0.2, maxOf(as))]],
    upGood: false,
    area: true,
    fmt: fmtPct,
    delta: ptsDelta,
    flat: (d: Wire) => Math.round(d * 100) === 0,
    read: (s: Wire) => [['Escape', fmtPct(finiteOrNull(s.escape_rate))]]
  },
  {
    metric: 'throughput',
    title: 'Workstreams / Throughput',
    // One primary series: cards done (a different scale) lives in the legend and readout only.
    a: (s: Wire) => finiteOrNull(s.workstreams_total),
    domains: (as: Wire) => [[0, maxOf(as) * 1.15 || 1]],
    upGood: true,
    fmt: fmtCount,
    delta: (d: Wire) => String(Math.abs(d)),
    flat: (d: Wire) => d === 0,
    sub: (s: Wire) => `${fmtCount(finiteOrNull(s.cards_done))} cards done`,
    legendText: (s: Wire) => `Workstreams · ${fmtCount(finiteOrNull(s.cards_done))} cards done`,
    read: (s: Wire) => [['', fmtCount(finiteOrNull(s.workstreams_total)), 'workstreams'], ['', fmtCount(finiteOrNull(s.cards_done)), 'cards done']]
  }
]

function SparkCard({ cfg, snaps }: { cfg: Wire; snaps: Wire }) {
  const [hover, setHover] = useState<Wire>(null)
  const n = snaps.length
  const as = snaps.map(cfg.a)
  const bs = cfg.b ? snaps.map(cfg.b) : null
  const [domA, domB] = cfg.domains(as, bs || [])
  const p1 = sparkPoints(as, domA[0], domA[1])
  const p2 = bs ? sparkPoints(bs, (domB || domA)[0], (domB || domA)[1]) : null
  const last = snaps[n - 1]
  const finiteA = as.filter((v: Wire) => v != null)
  const color = cfg.metric === 'escape' ? 'var(--fc-warn)' : 'var(--ui-accent)'
  const base = SPARK.H - SPARK.PB

  let tone = 'flat'
  let deltaText = n === 1 ? 'first snapshot' : '—'
  let arrow = null
  if (n > 1 && finiteA.length >= 2) {
    const d = finiteA[finiteA.length - 1] - finiteA[0]
    if (cfg.flat(d)) deltaText = 'no change'
    else {
      tone = (d > 0) === cfg.upGood ? 'ok' : 'bad'
      deltaText = `${d > 0 ? '+' : '−'}${cfg.delta(d)}`
      arrow = jsx(Icon, { name: d > 0 ? 'up' : 'down', size: 11 })
    }
  }

  const drawn = p1.filter(Boolean)
  let body
  if (n === 1) {
    const y = p1[0] ? p1[0][1] : base
    body = [
      jsx('line', { key: 'base', className: 'fc-spark-base', x1: SPARK.PX, y1: y, x2: SPARK.W - SPARK.PX, y2: y, strokeDasharray: '2 3' }),
      p1[0] ? jsx('circle', { key: 'end', className: 'fc-spark-end', cx: p1[0][0], cy: y, r: 3.5, style: { color } }) : null
    ]
  } else {
    const lastPt = drawn[drawn.length - 1]
    const idx = hover == null ? null : Math.max(0, Math.min(n - 1, hover))
    const hot = idx == null ? null : p1[idx]
    const hot2 = idx == null || !p2 ? null : p2[idx]
    const cursorX = idx == null ? 0 : Number(sparkX(idx, n).toFixed(1))
    body = [
      jsx('line', { key: 'base', className: 'fc-spark-base', x1: SPARK.PX, y1: base, x2: SPARK.W - SPARK.PX, y2: base }),
      cfg.area && drawn.length >= 2
        ? jsx('path', { key: 'area', className: 'fc-spark-area', d: `${sparkPath(p1)} L${lastPt[0]},${base} L${drawn[0][0]},${base} Z` })
        : null,
      p2 ? jsx('path', { key: 'l2', className: 'fc-spark-line fc-spark-line--2', d: sparkPath(p2) }) : null,
      jsx('path', { key: 'l1', className: 'fc-spark-line', d: sparkPath(p1) }),
      lastPt ? jsx('circle', { key: 'end', className: 'fc-spark-end', cx: lastPt[0], cy: lastPt[1], r: 2.75, style: { color } }) : null,
      jsxs('g', {
        key: 'hover',
        className: 'fc-spark-hover',
        visibility: idx == null ? 'hidden' : 'visible',
        children: [
          jsx('line', { className: 'fc-spark-cursor', x1: cursorX, y1: SPARK.PT - 2, x2: cursorX, y2: base }),
          hot ? jsx('circle', { key: 'h1', className: 'fc-spark-hot', cx: hot[0], cy: hot[1], r: 3.25, style: { color } }) : null,
          hot2 ? jsx('circle', { key: 'h2', className: 'fc-spark-hot', cx: hot2[0], cy: hot2[1], r: 2.75, style: { color: 'var(--ui-text-secondary)' } }) : null
        ]
      })
    ]
  }

  const readIdx = hover == null ? n - 1 : Math.max(0, Math.min(n - 1, hover))
  const r = snaps[readIdx]
  const label = `${cfg.title}: ${plural(n, 'snapshot', 'snapshots')}, latest ${cfg.fmt(cfg.a(last))}. Use left and right arrow keys to read each snapshot.`
  const keys: Record<string, Wire> = { ArrowLeft: -1, ArrowRight: 1 }
  return jsxs('div', {
    className: 'fc-card fc-spark',
    'data-metric': cfg.metric,
    children: [
      jsx('div', { className: 'fc-k', children: cfg.title }),
      jsxs('div', {
        className: 'fc-spark-top',
        children: [
          jsxs('div', { className: 'fc-spark-v', children: [cfg.fmt(cfg.a(last)), cfg.sub ? jsx('small', { children: cfg.sub(last) }) : null] }),
          jsxs('span', { className: 'fc-spark-delta', 'data-tone': tone, title: 'Change vs first snapshot in window', children: [arrow, deltaText] })
        ]
      }),
      jsx('div', {
        className: 'fc-spark-plot',
        tabIndex: 0,
        role: 'group',
        'aria-label': label,
        onPointerMove: (e: Wire) => {
          if (n < 2) return
          const box = e?.currentTarget?.getBoundingClientRect?.()
          if (!box || !box.width) return
          const vx = ((e.clientX - box.left) / box.width) * SPARK.W
          setHover(Math.max(0, Math.min(n - 1, Math.round(((vx - SPARK.PX) / (SPARK.W - 2 * SPARK.PX)) * (n - 1)))))
        },
        onPointerLeave: (e: Wire) => {
          if (globalThis.document?.activeElement !== e?.currentTarget) setHover(null)
        },
        onFocus: () => setHover((cur: Wire) => (cur == null ? n - 1 : cur)),
        onBlur: () => setHover(null),
        onKeyDown: (e: Wire) => {
          const key = e?.key
          let next = null
          if (key in keys) next = (hover == null ? n - 1 : hover) + keys[key]
          else if (key === 'Home') next = 0
          else if (key === 'End') next = n - 1
          else if (key === 'Escape') {
            e?.currentTarget?.blur?.()
            return
          }
          if (next == null) return
          e?.preventDefault?.()
          setHover(Math.max(0, Math.min(n - 1, next)))
        },
        children: jsx('svg', {
          className: 'fc-spark-svg',
          viewBox: `0 0 ${SPARK.W} ${SPARK.H}`,
          preserveAspectRatio: 'none',
          'aria-hidden': 'true',
          focusable: 'false',
          children: body
        })
      }),
      cfg.legend
        ? jsxs('div', {
            className: 'fc-spark-legend',
            'aria-hidden': 'true',
            children: [
              jsxs('span', { key: 'a', children: [jsx('i', {}), cfg.legend[0]] }),
              jsxs('span', { key: 'b', children: [jsx('i', { 'data-s': '2' }), cfg.legend[1]] })
            ]
          })
        : cfg.legendText
          ? jsx('div', { className: 'fc-spark-legend', 'aria-hidden': 'true', children: jsxs('span', { children: [jsx('i', {}), cfg.legendText(last)] }) })
          : null,
      jsxs('div', {
        className: 'fc-spark-read',
        'aria-live': 'polite',
        children: [
          jsx('span', { key: 'd', children: `${readIdx === n - 1 ? 'Latest · ' : ''}${fmtShortDate(r.ts)}` }),
          r.source ? jsx('span', { key: 's', className: 'fc-trail-pill', children: String(r.source) }) : null,
          ...cfg.read(r).map(([k, v, unit]: Wire, i: Wire) => jsxs('span', { key: k || unit || i, children: [k ? `${k} ` : null, jsx('b', { key: 'v', children: v }), unit ? ` ${unit}` : null] }))
        ]
      })
    ]
  })
}

function TrendSkeleton() {
  return jsx('div', {
    className: 'fc-trend-skel',
    'aria-hidden': 'true',
    children: [0, 1, 2].map(i => jsxs('div', {
      key: i,
      className: 'fc-card',
      children: [jsx('span', { style: { width: '45%' } }), jsx('span', { style: { width: '30%', height: '14px' } }), jsx('span', { className: 'fc-skel-plot' })]
    }))
  })
}

const HISTORY_LIMIT = 100

// GET /metrics/history {snapshots, summary, filters}; `since` follows the page range.
function MetricsTrendSection({ ctx, range }: { ctx: PluginContext; range: Wire }) {
  const queryClient = useQueryClient()
  const queryKey = ['factonio', 'metrics-history', range]
  const query = useQuery({
    queryKey,
    queryFn: () => ctx.rest<Wire>(`/metrics/history?since=${encodeURIComponent(range)}&limit=${HISTORY_LIMIT}`),
    refetchInterval: 30000
  })
  const data = query.data
  const hasData = data != null
  const isError = !!query.isError
  const raw = Array.isArray(data?.snapshots) ? data.snapshots.filter((s: Wire) => s && typeof s === 'object') : []
  const snaps = raw.map((s: Wire, i: Wire) => [s, i]).sort((a: Wire, b: Wire) => (trailMs(a[0].ts) ?? 0) - (trailMs(b[0].ts) ?? 0) || a[1] - b[1]).map((x: Wire) => x[0])
  const summary = data?.summary && typeof data.summary === 'object' ? data.summary : {}
  const state = !hasData ? (isError ? 'error' : 'loading') : snaps.length ? 'populated' : 'empty'

  let sub = null
  let srcs = null
  if (state === 'loading') sub = 'Loading snapshots…'
  else if (state === 'populated') {
    const total = Number.isFinite(summary.snapshot_count) ? summary.snapshot_count : snaps.length
    const first = fmtShortDate(snaps[0].ts)
    const lastD = fmtShortDate(snaps[snaps.length - 1].ts)
    const count = total > snaps.length ? `${snaps.length} of ${total} snapshots` : plural(snaps.length, 'snapshot', 'snapshots')
    sub = `${count} · ${first}${snaps.length > 1 && lastD !== first ? ` – ${lastD}` : ''}`
    const bySrc = summary.by_source && typeof summary.by_source === 'object'
      ? summary.by_source
      : snaps.reduce((acc: Wire, s: Wire) => ({ ...acc, [s.source || 'unknown']: (acc[s.source || 'unknown'] || 0) + 1 }), {})
    srcs = jsx('div', {
      className: 'fc-trend-srcs',
      'aria-label': 'Snapshots by source',
      children: Object.entries(bySrc).map(([k, v]) => jsxs('span', { key: k, className: 'fc-trail-pill', children: [jsx('span', { className: 'fc-trail-k', children: k }), ` ${v}`] }))
    })
  }

  let alert = null
  if (isError) {
    const status = describeSaveError(query.error).status
    const updated = Number(query.dataUpdatedAt) || 0
    const mins = updated ? Math.max(0, Math.round((Date.now() - updated) / 60000)) : null
    alert = jsxs('div', {
      className: 'fc-alert fc-trail-alert',
      role: 'alert',
      children: [
        jsx(Icon, { name: 'attention' }),
        jsxs('div', {
          className: 'fc-trail-alert-body',
          children: [
            jsx('b', { children: status ? `Couldn’t refresh snapshots (HTTP ${status}).` : 'Couldn’t refresh snapshots.' }),
            hasData ? ` Showing data from ${mins == null ? 'earlier' : mins < 1 ? 'just now' : `${mins} min ago`}.` : ' The history endpoint could not be loaded.'
          ]
        }),
        jsxs('button', {
          type: 'button',
          className: 'fc-btn',
          'data-action': 'retry-history',
          onClick: () => retryQuery(query, queryClient, queryKey),
          children: [jsx(Icon, { name: 'retry' }), 'Retry']
        })
      ]
    })
  }

  let body = null
  if (state === 'loading') body = jsx(TrendSkeleton, {})
  else if (state === 'empty') {
    body = jsxs('div', {
      className: 'fc-trail-state',
      'data-state': 'empty',
      children: [
        jsx('span', { className: 'fc-trail-state-ico', children: jsx(Icon, { name: 'trend', size: 16 }) }),
        jsx('h3', { children: 'Snapshots appear automatically as PRs merge' }),
        jsxs('p', { children: ['Capture one now with ', jsx('code', { className: 'fc-trend-cmd', children: 'hermes factonio metrics --snapshot' })] })
      ]
    })
  } else if (state === 'populated') {
    body = jsx('div', {
      className: 'fc-trend-grid',
      children: TREND_METRICS.map(cfg => jsx(SparkCard, { key: cfg.metric, cfg, snaps }))
    })
  }

  return jsxs('section', {
    className: 'fc-trend',
    'aria-labelledby': 'fc-trend-h',
    'aria-busy': state === 'loading' ? 'true' : undefined,
    'data-state': state,
    'data-stale': isError && hasData ? 'true' : undefined,
    children: [
      jsxs('div', {
        className: 'fc-trend-head',
        children: [
          jsxs('div', { children: [jsx('h2', { id: 'fc-trend-h', children: 'Trends' }), sub ? jsx('p', { className: 'fc-sec-sub', children: sub }) : null] }),
          srcs
        ]
      }),
      alert,
      body
    ]
  })
}

const RANGES = ['7d', '30d', '90d', 'all']
const RANGE_LABEL: Readonly<Record<string, string>> = { '7d': 'Last 7 days', '30d': 'Last 30 days', '90d': 'Last 90 days', all: 'All time' }
const PHASE_DURATION_ROWS = ['define', 'design', 'implement', 'verify-diff', 'verify-blackbox']

function KpiCard({ label, value, hint }: { label: Wire; value: Wire; hint: Wire }) {
  return jsxs('div', {
    className: 'fc-card',
    children: [jsx('div', { key: 'k', className: 'fc-k', children: label }), jsx('div', { key: 'v', className: 'fc-v', children: value }), jsx('div', { key: 'h', className: 'fc-hint', children: hint })]
  })
}

function KpiGrid({ m }: { m: Wire }) {
  return jsxs('div', {
    className: 'fc-grid fc-grid--6',
    children: [
      jsx(KpiCard, { key: 'ws', label: 'Workstreams', value: m?.totals?.workstreams ?? '—', hint: m ? `${m.totals.done} done · ${m.totals.running} running · ${m.totals.blocked} blocked` : 'Loading' }),
      jsx(KpiCard, { key: 'diff', label: 'Code Check Pass', value: fmtPct(m?.verification?.diff?.pass_rate), hint: m ? `${m.verification.diff.pass} pass · ${m.verification.diff.reject} reject` : '—' }),
      jsx(KpiCard, { key: 'bb', label: 'Behavior Check Pass', value: fmtPct(m?.verification?.blackbox?.pass_rate), hint: m ? `${m.verification.blackbox.pass} pass · ${m.verification.blackbox.reject} reject` : '—' }),
      jsx(KpiCard, { key: 'esc', label: 'Escape Rate', value: fmtPct(m?.escapes?.escape_rate), hint: m ? `${plural(m.escapes.count, 'escape', 'escapes')} / ${m.escapes.verified_total} verified` : '—' }),
      jsx(KpiCard, { key: 'rw', label: 'Rework', value: m?.rework?.avg_runs_per_implement_card ?? '—', hint: m ? `avg runs/card (${m.rework.cards_with_rework} reworked)` : '—' }),
      jsx(VerificationPanelsKpi, { key: 'vp', m })
    ]
  })
}

function PhaseDurations({ m }: { m: Wire }) {
  const num = (children: ReactNode) => ({ className: 'fc-num', children })
  return jsxs('div', {
    className: 'fc-sec',
    children: [
      jsx('h2', { key: 'h', children: 'Phase Durations' }),
      jsx('div', {
        key: 't',
        className: 'fc-tbox',
        children: jsxs('table', {
          className: 'fc-table fc-durations',
          children: [
            jsx('thead', {
              children: jsxs('tr', {
                children: [
                  jsx('th', { key: 'p', children: 'Phase' }),
                  jsx('th', { key: 'c', ...num('Cards') }),
                  jsx('th', { key: 'd', ...num('Done') }),
                  jsx('th', { key: 'm', ...num('Median') }),
                  jsx('th', { key: 'p90', ...num('P90') })
                ]
              })
            }),
            jsx('tbody', {
              children: PHASE_DURATION_ROWS.map(phase => {
                const row = m?.phases?.[phase] || {}
                return jsxs('tr', {
                  key: phase,
                  children: [
                    jsx('td', { key: 'p', children: jsx('span', { className: 'fc-ph', children: phaseDisplayLabel(phase) }) }),
                    jsx('td', { key: 'c', ...num(row.count ?? 0) }),
                    jsx('td', { key: 'd', ...num(row.done ?? 0) }),
                    jsx('td', { key: 'm', ...num(fmtDur(row.median_seconds)) }),
                    jsx('td', { key: 'p90', ...num(fmtDur(row.p90_seconds)) })
                  ]
                })
              })
            })
          ]
        })
      })
    ]
  })
}

// GET /models verify_panel readiness: ready | incomplete | unconfigured (null when absent).
function panelReadiness(data: Wire) {
  const p = data?.verify_panel
  if (!p || typeof p !== 'object') return null
  const entries = Array.isArray(p.entries) ? p.entries : []
  if (p.valid) return { state: 'ready', tone: 'ok', text: `Ready · ${plural(p.distinct_vendor_count ?? 0, 'vendor', 'vendors')}` }
  return entries.length ? { state: 'incomplete', tone: 'warn', text: 'Incomplete' } : { state: 'unconfigured', tone: 'muted', text: 'Unconfigured' }
}

// One-line model routing + verification panel status on Overview (the full table lives in Settings).
function ModelRoutingStatusChip({ modelsQ }: { modelsQ: Wire }) {
  const queryClient = useQueryClient()
  const data = modelsQ?.data
  const link = (route: Wire, label: Wire, action: Wire) => jsxs('button', {
    key: action,
    type: 'button',
    className: 'fc-btn fc-btn--s fc-btn--ghost',
    'data-action': action,
    onClick: () => host.navigate(route),
    children: [label, jsx(Icon, { key: 'i', name: 'ext', size: 10 })]
  })
  const links = jsxs('span', { key: 'acts', className: 'fc-route-acts', children: [link(PLUGIN_SETTINGS_ROUTE, 'Factonio settings', 'open-settings'), link(DEFAULT_AUX_MODEL_ROUTE, 'Auxiliary models', 'open-aux-models')] })
  let state
  let body
  if (data == null && modelsQ?.isError) {
    state = 'error'
    body = [
      jsx('span', { key: 'p', className: 'fc-pillx', 'data-tone': 'muted', children: 'Unavailable' }),
      jsx('span', { key: 't', className: 'fc-route-k', children: 'Couldn’t read /models.' }),
      jsx('button', { key: 'r', type: 'button', className: 'fc-btn fc-btn--s', 'data-action': 'retry-models', onClick: () => retryQuery(modelsQ, queryClient, MODELS_QUERY_KEY), children: 'Retry' })
    ]
  } else if (data == null) {
    state = 'loading'
    body = [jsx('span', { key: 's', className: 'fc-spin', 'aria-hidden': 'true' }), jsx('span', { key: 't', className: 'fc-route-k', children: 'Checking model routing…' })]
  } else {
    const ready = panelReadiness(data)
    state = ready?.state || 'unknown'
    const rigor = data.default_rigor ? String(data.default_rigor) : null
    body = [
      jsx('span', { key: 'rk', className: 'fc-route-k', children: 'Rigor' }),
      jsx('b', { key: 'rv', className: 'fc-mono', 'data-field': 'rigor', children: rigor || 'invalid' }),
      jsx('span', { key: 'sep', className: 'fc-route-sep', 'aria-hidden': 'true' }),
      jsx('span', { key: 'vk', className: 'fc-route-k', children: 'Verification panel' }),
      jsx('span', { key: 'vp', className: 'fc-pillx', 'data-tone': ready?.tone || 'muted', 'data-field': 'readiness', children: ready?.text || 'Unknown' })
    ]
  }
  return jsxs('div', {
    className: 'fc-route',
    role: 'group',
    'aria-label': 'Model routing',
    'aria-busy': state === 'loading' ? 'true' : undefined,
    'data-state': state,
    children: [jsx('span', { key: 'k', className: 'fc-route-k fc-route-title', children: 'Model routing' }), ...body, links]
  })
}

function OverviewTab({ ctx, range, setRange, modelsQ }: { ctx: PluginContext; range: Wire; setRange: Handler; modelsQ: Wire }) {
  const metricsQ = useQuery({
    queryKey: ['factonio', 'metrics', range],
    queryFn: () => ctx.rest<Wire>(`/metrics?range=${encodeURIComponent(range)}`),
    refetchInterval: 30000
  })
  const m = metricsQ.data
  return [
    jsxs('div', {
      key: 'head',
      className: 'fc-tabhead',
      children: [
        jsx('h2', { key: 'h', id: 'fc-range-h', children: RANGE_LABEL[range] || range }),
        jsx('span', {
          key: 'r',
          className: 'fc-seg fc-ranges',
          role: 'group',
          'aria-label': 'Time range for KPIs, trends and phase durations',
          children: RANGES.map(r => jsx('button', {
            key: r,
            type: 'button',
            'data-range': r,
            'aria-pressed': String(range === r),
            onClick: () => setRange(r),
            children: r
          }))
        })
      ]
    }),
    jsx(ModelRoutingStatusChip, { key: 'route', modelsQ }),
    jsx(KpiGrid, { key: 'kpi', m }),
    jsx(MetricsTrendSection, { key: 'trend', ctx, range }),
    jsx(PhaseDurations, { key: 'dur', m })
  ]
}

// Above-the-fold amber rows for confirmed audit findings and cross-model routing warnings.
function GovernanceAlertBar({ audit, warning, onInspect }: { audit: Wire; warning: Wire; onInspect: Handler }) {
  const findings = audit?.available && !audit.clean ? audit.findings.length : 0
  if (!findings && !warning) return null
  return jsxs('div', {
    className: 'fc-gov',
    'aria-label': 'Governance alerts',
    role: 'region',
    children: [
      findings
        ? jsx(GovRow, {
            key: 'audit',
            kind: 'audit',
            title: plural(findings, 'audit finding', 'audit findings'),
            chips: audit.counts.map(([k, n]: Wire) => jsx('span', { key: k, className: 'fc-gov-chip', 'data-kind': k, children: `${AUDIT_KIND_LABEL[k]} ${n}` })),
            action: jsxs('button', { type: 'button', className: 'fc-btn fc-btn--s', 'data-action': 'inspect-audit', onClick: onInspect, children: ['Inspect in Decisions', jsx(Icon, { key: 'i', name: 'chev', size: 10 })] })
          })
        : null,
      warning
        ? jsx(GovRow, {
            key: 'model',
            kind: 'model',
            title: 'Same vendor',
            message: String(warning),
            action: jsxs('button', { type: 'button', className: 'fc-btn fc-btn--s', 'data-action': 'open-settings', onClick: () => host.navigate(PLUGIN_SETTINGS_ROUTE), children: ['Factonio settings', jsx(Icon, { key: 'i', name: 'ext', size: 10 })] })
          })
        : null
    ]
  })
}

// ARIA tabs with roving tabindex; selection follows focus (ArrowLeft/Right wrap, Home/End jump).
function PageTabs({ tab, onSelect, findings }: { tab: Wire; onSelect: Handler; findings: Wire }) {
  const refs = useRef<Record<string, Wire>>({})
  const onKeyDown = (e: Wire) => {
    const i = PAGE_TABS.indexOf(tab)
    const next = ({ ArrowLeft: PAGE_TABS[(i + PAGE_TABS.length - 1) % PAGE_TABS.length], ArrowRight: PAGE_TABS[(i + 1) % PAGE_TABS.length], Home: PAGE_TABS[0], End: PAGE_TABS[PAGE_TABS.length - 1] } as Record<string, string | undefined>)[e?.key]
    if (!next) return
    e.preventDefault?.()
    onSelect(next)
    try { refs.current[next]?.focus?.() } catch { /* focus is best-effort */ }
  }
  return jsx('div', {
    className: 'fc-tabs',
    role: 'tablist',
    'aria-label': 'Factonio sections',
    onKeyDown,
    children: PAGE_TABS.map(t => jsxs('button', {
      key: t,
      type: 'button',
      role: 'tab',
      id: `fc-tab-${t}`,
      ref: (el: Wire) => { refs.current[t] = el },
      'data-tab': t,
      'aria-selected': String(tab === t),
      'aria-controls': `fc-panel-${t}`,
      tabIndex: tab === t ? 0 : -1,
      className: 'fc-tab',
      onClick: () => onSelect(t),
      children: [
        PAGE_TAB_LABELS[t],
        t === 'decisions' && findings > 0 ? jsx('span', { key: 'n', className: 'fc-tab-n', 'aria-label': `${plural(findings, 'audit finding', 'audit findings')}`, children: String(findings) }) : null
      ]
    }))
  })
}

function FactonioPage({ ctx }: { ctx: PluginContext }) {
  const tabParam = routeQueryParam('tab')
  const tenantParam = routeQueryParam('tenant')
  const [tab, setTab] = useState(() => resolvePageTab(tabParam, tenantParam))
  const [range, setRange] = useState('30d')
  const [openAuditTick, setOpenAuditTick] = useState(0)
  // Global audit inspection overrides the route `?tenant=` scope it was clicked under; any route
  // change re-applies route scoping and retires the inspection trigger, so a later Decisions
  // remount never replays it.
  const [inspectedRoute, setInspectedRoute] = useState<Wire>(undefined)
  const routeTenant = inspectedRoute === tenantParam ? null : tenantParam
  useEffect(() => {
    setTab(resolvePageTab(tabParam, tenantParam))
    setInspectedRoute(undefined)
    setOpenAuditTick(0)
  }, [tabParam, tenantParam])
  const reposQ = useQuery({
    queryKey: REPOS_QUERY_KEY,
    queryFn: () => ctx.rest<Wire>('/repos'),
    refetchInterval: 30000
  })
  const modelsQ = useQuery({
    queryKey: MODELS_QUERY_KEY,
    queryFn: () => ctx.rest<Wire>('/models'),
    refetchInterval: 30000
  })
  // Same key as the unscoped Decisions audit query, so both share one cached request; no timer.
  const auditQ = useQuery({
    queryKey: ['factonio', 'trail', 'audit', 'all'],
    queryFn: () => ctx.rest<Wire>('/trail/audit'),
    staleTime: 30000,
    retry: false
  })
  const auditData = auditQ?.data
  const auditErr = !!auditQ?.isError
  const audit = useMemo(() => summarizeTrailAudit(auditData, auditErr), [auditData, auditErr])
  const findings = audit.available && !audit.clean ? audit.findings.length : 0

  let panel
  if (tab === 'decisions') panel = jsx(TrailSection, { ctx, reposQ, openAuditTick, routeTenant })
  else if (tab === 'repositories') panel = jsx(ReposSection, { ctx, reposQ })
  else panel = jsx(OverviewTab, { ctx, range, setRange, modelsQ })

  return jsx('div', {
    className: 'fc-page',
    children: jsxs('div', {
      className: 'fc-wrap',
      children: [
        jsxs('header', {
          key: 'head',
          className: 'fc-head',
          children: [
            jsxs('div', {
              key: 't',
              className: 'fc-head-t',
              children: [
                jsx('h1', { className: 'fc-title', children: 'Factonio' }),
                jsx('p', { className: 'fc-sub', children: 'Workstream quality, decisions and repository policy' })
              ]
            }),
            jsx(PageTabs, { key: 'tabs', tab, onSelect: setTab, findings })
          ]
        }),
        jsx(GovernanceAlertBar, {
          key: 'gov',
          audit,
          warning: modelsQ.data?.cross_model_warning,
          onInspect: () => {
            setInspectedRoute(tenantParam)
            setTab('decisions')
            setOpenAuditTick(n => n + 1)
          }
        }),
        jsx('section', {
          key: `panel-${tab}`,
          className: 'fc-tabpanel',
          role: 'tabpanel',
          id: `fc-panel-${tab}`,
          'aria-labelledby': `fc-tab-${tab}`,
          'data-tab': tab,
          children: panel
        })
      ]
    })
  })
}

// ---------------------------------------------------------------------------
// Factonio sidebar tab (right sidebar, docked in the Files tab strip).
// Pure derivation helpers are ported 1:1 from the approved Phase 1b design
// (design/preview.html) and reuse fmtDur / formatPhaseModelLabel above.
// ---------------------------------------------------------------------------

function revealSidebar() {
  if (typeof host.revealPane === 'function') host.revealPane(PANE_ID)
  else host.navigate(ROUTE_PATH)
}

const ACTIVE = new Set(['running', 'ready', 'todo', 'review'])
const QUEUED = new Set(['ready', 'todo', 'review'])
const PHASE_LABEL: Readonly<Record<string, string>> = { define: 'define', design: 'design', implement: 'build', 'verify-diff': 'code check', 'verify-blackbox': 'behavior check', other: 'other' }
const PHASE_RANK: Readonly<Record<string, number>> = { define: 0, design: 1, implement: 2, 'verify-diff': 3, 'verify-blackbox': 4, other: 5 }
const WS_RANK: Readonly<Record<string, number>> = { attention: 0, active: 1, completed: 2 }
// Same reject vocabulary as metrics.py `_REJECT_VERDICTS` (counts.rejected).
const REJECT_VERDICTS = new Set(['reject', 'fail', 'block', 'changes_requested'])
const SCOPES = ['thread', 'all']
const STATUS_FILTERS = ['all', 'active', 'attention', 'done']
const PHASE_FILTERS = ['all', 'define', 'design', 'implement', 'verify']

function fmtTime(ts: Wire) {
  if (!ts) return '—'
  return new Date(ts * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}
const stripTag = (t: Wire) => String(t || '').replace(/^\s*\[[^\]]+\]\s*/, '')
const safePrUrl = (pr: Wire) => (pr && typeof pr.url === 'string' && /^https:\/\//i.test(pr.url)) ? pr.url : null

// 'pass' | 'reject' | 'warn' (inconclusive) | null — normalizes the API verdict for tones and resolution.
function verdictTone(v: Wire) {
  const s = String(v || '').toLowerCase()
  if (!s) return null
  if (REJECT_VERDICTS.has(s)) return 'reject'
  if (s === 'pass') return 'pass'
  if (s === 'inconclusive') return 'warn'
  return null
}

// A reject / inconclusive is unresolved until it is superseded inside its own delivery unit
// (isSupersededVerdict): a pass or fix round on another PR never clears it.
function isUnresolvedVerdict(c: Wire, wsCards: Wire, tone: Wire) {
  if (verdictTone(c?.verdict) !== tone) return false
  return !isSupersededVerdict(c, unitCardsOf(c, wsCards))
}
const isUnresolvedReject = (c: Wire, wsCards: Wire) => isUnresolvedVerdict(c, wsCards, 'reject')
const isUnresolvedInconclusive = (c: Wire, wsCards: Wire) => isUnresolvedVerdict(c, wsCards, 'warn')
const isAttention = (c: Wire, wsCards: Wire) => c.status === 'blocked' || c.status === 'triage' || isUnresolvedReject(c, wsCards) || isUnresolvedInconclusive(c, wsCards)
const isCollapsibleDone = (c: Wire, wsCards: Wire) => c.status === 'done' && !isUnresolvedReject(c, wsCards) && !isUnresolvedInconclusive(c, wsCards)

function cardRank(c: Wire, wsCards: Wire) {
  if (isAttention(c, wsCards)) return 0
  if (c.status === 'running') return 1
  if (QUEUED.has(c.status)) return 2
  return 3
}
// Newest card of a phase: highest created_at, ties broken deterministically by id.
function latestCard(cs: Wire) {
  let best = null
  for (const c of cs) {
    if (!best) { best = c; continue }
    const d = (c.created_at ?? 0) - (best.created_at ?? 0)
    if (d > 0 || (d === 0 && String(c.id ?? '') > String(best.id ?? ''))) best = c
  }
  return best
}

// --- Sidebar IA v2: Initiative → Delivery Units (pure core) ------------------
// Structural partition only: PR number, local branch, parent links and card order.
// No title parsing anywhere (spec non-goal).
const UNIT_PHASES = new Set(['implement', 'verify-diff', 'verify-blackbox'])
const posInt = (n: Wire) => Number.isInteger(n) && n > 0
const byChrono = (a: Wire, b: Wire) => (a.created_at || 0) - (b.created_at || 0) || String(a.id ?? '').localeCompare(String(b.id ?? ''))
function cardIndex(cards: Wire) {
  const m = new Map()
  for (const c of Array.isArray(cards) ? cards : []) if (c && typeof c === 'object' && c.id != null) m.set(String(c.id), c)
  return m
}
function prUnitKey(pr: Wire) {
  if (!pr || typeof pr !== 'object' || !posInt(pr.number)) return null
  return `pr:${low(barrierStr(pr.repo) || '')}#${pr.number}`
}

// `pr:<repo_lower>#<n>` → `local:<branch>` → (a targetless card inherits its parent unit card's
// key) → `card:<id>` for a pre-PR implement card → `unlinked`. Non-unit phases return null.
function deliveryUnitKey(card: Wire, cardsById: Wire, seen = new Set<Wire>()): Wire {
  if (!card || typeof card !== 'object' || !UNIT_PHASES.has(card.phase)) return null
  const pr = prUnitKey(card.pr)
  if (pr) return pr
  const lt = card.local_target
  const branch = lt && typeof lt === 'object' ? barrierStr(lt.branch) : null
  if (branch) return `local:${branch}`
  seen.add(String(card.id))
  const byId = cardsById instanceof Map ? cardsById : cardIndex(Object.values(cardsById || {}))
  for (const p of Array.isArray(card.parents) ? card.parents : []) {
    const parent = byId.get(String(p))
    if (!parent || seen.has(String(parent.id))) continue
    const k = deliveryUnitKey(parent, byId, seen)
    if (k && k !== 'unlinked') return k
  }
  return card.phase === 'implement' ? `card:${card.id}` : 'unlinked'
}

// Per-render cache: wsCards arrays are rebuilt from every poll, so identity keys are safe.
const UNIT_KEYS = new WeakMap()
function unitKeysOf(wsCards: Wire) {
  if (!Array.isArray(wsCards)) return new Map()
  let keys = UNIT_KEYS.get(wsCards)
  if (!keys) {
    const byId = cardIndex(wsCards)
    keys = new Map(wsCards.filter(c => c && typeof c === 'object').map(c => [c, deliveryUnitKey(c, byId)]))
    UNIT_KEYS.set(wsCards, keys)
  }
  return keys
}
function unitCardsOf(c: Wire, wsCards: Wire) {
  const list = Array.isArray(wsCards) ? wsCards : []
  const keys = unitKeysOf(list)
  const k = keys.has(c) ? keys.get(c) : deliveryUnitKey(c, cardIndex(list))
  return list.filter(o => keys.get(o) === k)
}

// A reject / inconclusive verify card is superseded by a strictly newer implement card (fix
// round) or a newer card of the same phase in the same unit. Panel peers never supersede.
function isSupersededVerdict(card: Wire, unitCards: Wire) {
  const tone = verdictTone(card?.verdict)
  if (tone !== 'reject' && tone !== 'warn') return false
  return (Array.isArray(unitCards) ? unitCards : []).some(o => o && typeof o === 'object' && o !== card && o.id !== card.id &&
    (o.phase === 'implement' || o.phase === card.phase) && byChrono(o, card) > 0 &&
    !(card.panel_id && o.panel_id === card.panel_id))
}

const GH_PR_URL = /^https:\/\/github\.com\/([^/]+\/[^/]+)\/pull\/\d+/i
// Every repository a `merge_pr` row names (evidence.repo, evidence.url, row.repo_slug), lower-cased.
function mergeRowRepos(d: Wire, ev: Wire) {
  const out = []
  if (typeof ev.repo === 'string' && GH_SLUG.test(ev.repo.trim())) out.push(low(ev.repo))
  const m = typeof ev.url === 'string' ? GH_PR_URL.exec(ev.url.trim()) : null
  if (m) out.push(low(m[1]))
  if (typeof d.repo_slug === 'string' && d.repo_slug.trim()) out.push(low(d.repo_slug))
  return out
}
// A unit repo is named either `owner/repo` or by the hyphenated `owner-repo` slug.
const repoSpellings = (repo: Wire) => (repo ? [repo, repo.replace('/', '-')] : [])

// Merged when GET /cards `merged_prs` confirms it, else an unsuperseded `merge_pr` /trail row
// for the same number whose named repositories all match the unit's (no repo named = any).
function isUnitMerged(unit: Wire, wsMeta: Wire, wsTrail: Wire) {
  const n = unit?.number
  if (!posInt(n)) return false
  const repo = low(unit.repo)
  const sameRepo = (r: Wire) => !repo || typeof r !== 'string' || !r || low(r) === repo
  const merged = wsMeta && typeof wsMeta === 'object' && Array.isArray(wsMeta.merged_prs) ? wsMeta.merged_prs : []
  if (merged.some((e: Wire) => e === n || (e && typeof e === 'object' && e.number === n && sameRepo(e.repo)))) return true
  const mine = repoSpellings(repo)
  return (Array.isArray(wsTrail) ? wsTrail : []).some(d => {
    const ev = d?.evidence
    if (!ev || typeof ev !== 'object' || d.decision !== 'merge_pr' || d.result !== 'merged' || d.is_superseded) return false
    if (ev.pr_number !== n && ev.pr_number !== String(n)) return false
    return mergeRowRepos(d, ev).every(r => mine.includes(r))
  })
}

// Rounds in order: `Round 1`, `Retry 1`, `Retry 2`… Each verify card joins the implement card it
// links to via `parents`, else the newest implement card created before it.
function computeUnitRounds(unitCards: Wire) {
  const cards = (Array.isArray(unitCards) ? unitCards : []).filter(c => c && typeof c === 'object').sort(byChrono)
  const impls = cards.filter(c => c.phase === 'implement')
  if (!impls.length) return cards.length ? [{ index: 0, label: 'Round 1', implCard: null, verifyCards: cards, cards }] : []
  const rounds = impls.map((implCard, index) => ({ index, label: index === 0 ? 'Round 1' : `Retry ${index}`, implCard, verifyCards: [] as Wire[], cards: [implCard] }))
  const roundOf = new Map(impls.map((c, i) => [String(c.id), i]))
  for (const c of cards) {
    if (c.phase === 'implement') continue
    const linked = (Array.isArray(c.parents) ? c.parents : []).map((p: Wire) => roundOf.get(String(p))).filter((i: Wire) => i != null)
    let i = linked.length ? Math.max(...linked) : 0
    if (!linked.length) impls.forEach((impl, j) => { if ((impl.created_at || 0) <= (c.created_at || 0)) i = j })
    rounds[i]!.verifyCards.push(c)
    rounds[i]!.cards.push(c)
  }
  return rounds
}

const PANEL_NODE: Readonly<Record<string, string>> = { reject: 'attention', inconclusive: 'needs_input', pass: 'done', pending: 'pending' }
const VERIFY_PHASES = ['verify-diff', 'verify-blackbox']
// The lanes governing one phase: its newest card plus that card's panel peers. Older cards
// and panels of the same phase are superseded and never govern it (panel or not).
function phaseLanes(cs: Wire) {
  const last = latestCard(cs)
  if (!last) return []
  return last.panel_id ? cs.filter((c: Wire) => c.panel_id === last.panel_id) : [last]
}
// { 'verify-diff': lanes, 'verify-blackbox': lanes } for one round: the single selection
// shared by the flow chart, the unit's panel hold and its panel strip.
function activeVerifyLanes(round: Wire) {
  const vc = (Array.isArray(round?.verifyCards) ? round.verifyCards : []).filter((c: Wire) => c && typeof c === 'object')
  return Object.fromEntries(VERIFY_PHASES.map(ph => [ph, phaseLanes(vc.filter((c: Wire) => c.phase === ph))]))
}
const lanesPanelId = (lanes: Wire) => (lanes.length && lanes[0].panel_id ? String(lanes[0].panel_id) : null)
// Panel ids governing the current (newest) round, one per panel-tagged verify phase.
function activePanelIds(rounds: Wire) {
  const cur = Array.isArray(rounds) && rounds.length ? rounds[rounds.length - 1] : null
  return [...new Set(Object.values(activeVerifyLanes(cur)).map(lanesPanelId).filter(Boolean))]
}
// One flow node from a phase's governing lanes (panel lanes resolve together). A panel
// phase reads done only on its panel's consensus pass; a missing panel fails closed.
function flowNodeState(lanes: Wire, unitCards: Wire, panels: Wire) {
  if (!lanes.length) return 'pending'
  const open = (tone: Wire) => lanes.some((c: Wire) => verdictTone(c.verdict) === tone && !isSupersededVerdict(c, unitCards))
  if (lanes.some(needsInput)) return 'needs_input'
  if (lanes.some((c: Wire) => c.status === 'blocked' || c.status === 'triage') || open('reject')) return 'attention'
  if (open('warn')) return 'needs_input'
  if (lanes.some((c: Wire) => c.status === 'running')) return 'running'
  if (lanes.some((c: Wire) => c.status !== 'done')) return 'queued'
  const id = lanesPanelId(lanes)
  if (!id) return 'done'
  const panel = (Array.isArray(panels) ? panels : []).find(p => p && p.id === id)
  return panel && Object.hasOwn(PANEL_NODE, panel.consensus) ? PANEL_NODE[panel.consensus] : 'pending'
}

// A merged unit whose newest round has no `phase` verify cards (e.g. a rebase-only fix round)
// reads that phase from the latest earlier round that ran it: `done` only on a real pass judged
// against that round's own cards (a later implement card never masks its reject), else `pending`.
function mergedVerifyFallback(rounds: Wire, phase: Wire, panels: Wire) {
  const rs = Array.isArray(rounds) ? rounds : []
  for (let i = rs.length - 2; i >= 0; i--) {
    const r = rs[i]
    const lanes = activeVerifyLanes(r)[phase]
    if (!lanes.length) continue
    const state = flowNodeState(lanes, Array.isArray(r?.cards) ? r.cards : [], panels)
    const passed = !!lanesPanelId(lanes) || lanes.every((c: Wire) => verdictTone(c.verdict) === 'pass')
    return state === 'done' && passed ? 'done' : 'pending'
  }
  return 'pending'
}

// { impl, diff, bb, gate: { label, state }, fixLoop: { count, max, state }, checks, retry }. Code and
// Behavior reflect the current (newest) round only, so a fresh fix round reads `pending`, never stale;
// only a merged unit falls back to the earlier round that verified it (mergedVerifyFallback). The
// optional `checks` (resolveUnitPhase3a) holds lane-less Code / Behavior Checks (`held`) while Automated
// Checks fail or wait, and marks a lane-less Behavior Check `fast` on an earned Harness fast-path.
function computeUnitFlow(unit: Wire, panels: Wire, isMerged: Wire, maxFixRounds: Wire, checks: Wire = null) {
  const cards = Array.isArray(unit?.cards) ? unit.cards : []
  const rounds = Array.isArray(unit?.rounds) ? unit.rounds : computeUnitRounds(cards)
  const active = activeVerifyLanes(rounds[rounds.length - 1])
  const impls = cards.filter((c: Wire) => c && c.phase === 'implement')
  const latestImpl = latestCard(impls)
  const ck = checks && typeof checks === 'object' ? checks : null
  const check = (ph: Wire) => {
    if (active[ph].length) return flowNodeState(active[ph], cards, panels)
    if (isMerged) return mergedVerifyFallback(rounds, ph, panels)
    if (ck?.blocked) return 'held'
    if (ck?.fastPath && ph === 'verify-blackbox') return 'fast'
    return 'pending'
  }
  const diff = check('verify-diff')
  const bb = check('verify-blackbox')
  const panelHeld = ([['verify-diff', diff], ['verify-blackbox', bb]] as const).some(([ph, s]) => s !== 'done' && lanesPanelId(active[ph]))
  let gate
  if (unit?.kind === 'local') gate = { label: 'Publish', state: unit.publishReady && !panelHeld && !ck?.blocked ? 'ready' : 'pending' }
  else gate = isMerged ? { label: 'Merged', state: 'merged' } : { label: 'Merge Gate', state: 'pending' }
  const count = Math.max(0, impls.length - 1)
  const complete = !!isMerged || !!unit?.isComplete
  const max = posInt(maxFixRounds) ? maxFixRounds : null
  const state = count === 0 ? 'hidden' : complete ? 'muted' : 'active'
  // A Retry came from Code / Behavior Check when the round before it ran AI checks, else from Automated Checks.
  const prev = rounds.length > 1 ? rounds[rounds.length - 2] : null
  const from = prev && (prev.verifyCards || []).length ? 'verify' : ck ? 'checks' : 'verify'
  return {
    impl: latestImpl ? flowNodeState([latestImpl], cards, panels) : 'pending',
    diff,
    bb,
    gate,
    fixLoop: { count, max, state },
    checks: ck ? ck.status : null,
    retry: count ? { n: count, max, state, from } : null
  }
}

// --- Automated Checks (`deterministic_verify`) view -----------------------------------------
// GET /cards `workstreams[tenant].deterministic_gates` (newest per target) or, on older backends, the
// newest active `deterministic_verify` /trail row → one Unit's scrubbed view. Only enums, counts and the
// fixed phrases below ever reach the sidebar: never errors, paths, filenames or raw output.
const CHECK_STATUSES = new Set(['pass', 'fail', 'pending', 'skipped'])
const checkStatus = (s: Wire, dflt: Wire) => (typeof s === 'string' && CHECK_STATUSES.has(s) ? s : dflt)
const statusOf = (v: Wire) => (typeof v === 'string' ? v : v && typeof v === 'object' ? v.status : undefined)
const countOf = (v: Wire) => (Number.isInteger(v) && v >= 0 ? v : 0)
const ratio = (a: Wire, b: Wire) => (b > 0 ? `${a}/${b}` : null)
const plainObj = (v: Wire) => (v && typeof v === 'object' && !Array.isArray(v) ? v : {})
// Canonical `owner-repo` slug (the backend's `repo_slug`): `acme/api` and `acme-api` name one repository.
const repoKey = (r: Wire) => low(r).replace(/[^a-z0-9-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 64)
// A repo-scoped Unit only takes a receipt naming the same repository (a repo-less receipt never matches),
// so same-number PRs from distinct repositories in one workstream never share Automated Checks.
function gateMatchesUnit(g: Wire, unit: Wire, gateRepo: Wire) {
  const want = repoKey(unit?.repo)
  if (want && repoKey(gateRepo) !== want) return false
  if (unit?.kind === 'pr') return g.target_mode === 'pr' && posInt(unit.number) && g.pr_number === unit.number
  return unit?.kind === 'local' && g.target_mode === 'local' && typeof g.branch === 'string' && g.branch === unit.branch
}
// One GET /cards summary or raw trail receipt → the same flat shape (both wire forms, fail closed).
function normalizeGate(g: Wire, decisionId: Wire) {
  const counts = plainObj(g.counts)
  const fs = plainObj(g.formal_spec)
  const ci = plainObj(g.ci_gate)
  const hooks = Array.isArray(g.hook_results) ? g.hook_results : null
  const gl = g.gate_loosening
  const loosened = typeof gl === 'boolean' ? gl : !(gl && typeof gl === 'object' && gl.loosened === false)
  return {
    status: g.status,
    harnessPresent: g.harness_present,
    targetMode: g.target_mode,
    harness: statusOf(g.local_layer_a),
    harnessPassed: hooks ? hooks.filter((h: Wire) => h && h.ok === true).length : countOf(counts.harness_passed),
    harnessTotal: hooks ? hooks.length : countOf(counts.harness_total),
    formal: statusOf(g.formal_spec),
    formalInSync: typeof g.formal_in_sync === 'boolean' ? g.formal_in_sync : fs.in_sync === true,
    formalHooks: countOf(counts.formal_hooks ?? fs.hook_count),
    formalStale: countOf(counts.formal_stale ?? fs.stale_count),
    ci: ci.status,
    ciPolicy: typeof ci.policy === 'string' && CI_PREGATE_OPTIONS.includes(ci.policy) ? ci.policy : null,
    ciPassed: countOf(counts.ci_passed ?? ci.checks_passed),
    ciFailed: countOf(counts.ci_failed ?? ci.checks_failed),
    ciPending: countOf(counts.ci_pending ?? ci.checks_pending),
    loosened,
    findings: countOf(counts.gate_loosening_findings ?? (Array.isArray(plainObj(gl).findings) ? gl.findings.length : 0)),
    fastMode: g.blackbox_mode === 'layer_a_deterministic',
    ts: g.ts,
    decisionId: typeof decisionId === 'string' ? decisionId : null
  }
}
function unitGate(unit: Wire, gates: Wire, trailRows: Wire) {
  const g = (Array.isArray(gates) ? gates : []).find(x => x && typeof x === 'object' && gateMatchesUnit(x, unit, x.repo_slug || x.repo))
  if (g) return normalizeGate(g, g.decision_id)
  const rows = (Array.isArray(trailRows) ? trailRows : []).filter(d => d && d.decision === 'deterministic_verify' && !d.is_superseded &&
    d.evidence && typeof d.evidence === 'object' && gateMatchesUnit(d.evidence, unit, d.repo_slug || d.evidence.repo))
  const row = rows.sort((a, b) => (trailMs(b.ts) ?? 0) - (trailMs(a.ts) ?? 0))[0]
  return row ? normalizeGate({ ...row.evidence, blackbox_mode: undefined, ts: row.ts }, row.id) : null
}
function gateReason(n: Wire, status: Wire, harness: Wire, formal: Wire, ci: Wire) {
  if (status === 'fail') {
    const lead = 'AI checks held'
    if (n.loosened) return [lead, `Gate Loosening detected (${plural(n.findings || 1, 'finding', 'findings')})`]
    if (harness.state === 'fail') return [lead, harness.n ? `Harness failed (${harness.n} checks passed)` : 'Harness failed']
    if (formal.state === 'fail') return [lead, n.formalInSync ? 'Formal Check failed' : `Formal Check out of sync (${n.formalStale || 1} of ${n.formalHooks || 1} stale)`]
    if (ci.state === 'fail') return [lead, ci.n ? `GitHub CI failed (${ci.n} checks passed)` : 'GitHub CI failed']
    return [lead, 'Automated Checks failed']
  }
  if (status === 'pending') return ['Waiting on GitHub CI', `${plural(n.ciPending, 'check', 'checks')} pending`]
  if (status === 'skipped') return ['No Harness in this repository', 'AI checks run directly']
  return [null, null]
}
// Without a Harness only the Harness pillar is skipped: a failing or pending receipt (or GitHub CI)
// still holds the Unit; the overall `skipped` display is reserved for an otherwise clean receipt.
function noHarnessStatus(status: Wire, ciState: Wire) {
  if (status !== 'pass' && status !== 'skipped') return status
  return ciState === 'fail' || ciState === 'pending' ? ciState : 'skipped'
}
// null when no receipt matches the Unit, or when its newest Build started after the receipt (a Retry
// whose checks have not run yet). Unknown statuses read `pending`: fail closed, never `pass`.
function resolveUnitPhase3a(unit: Wire, gates: Wire, trailRows: Wire = null) {
  const n = unitGate(unit, gates, trailRows)
  if (!n) return null
  const gateAt = trailMs(n.ts)
  const impl = latestCard((Array.isArray(unit?.cards) ? unit.cards : []).filter((c: Wire) => c && c.phase === 'implement'))
  if (impl && gateAt !== null && Number.isFinite(gateAt) && Number(impl.created_at) * 1000 > gateAt) return null
  const noHarness = n.harnessPresent === false
  const ciState = checkStatus(n.ci, 'pending')
  const status = noHarness ? noHarnessStatus(checkStatus(n.status, 'pending'), ciState) : checkStatus(n.status, 'pending')
  const fastPath = n.fastMode && status === 'pass'
  let hState = noHarness ? 'skipped' : n.loosened ? 'fail' : checkStatus(n.harness, 'pending')
  if (fastPath && hState === 'pass') hState = 'fast'
  const harness = { state: hState, n: n.loosened || noHarness ? null : ratio(n.harnessPassed, n.harnessTotal) }
  const formal = { state: checkStatus(n.formal, 'skipped') }
  const ci = { state: ciState, n: ciState === 'skipped' ? null : ratio(n.ciPassed, n.ciPassed + n.ciFailed + n.ciPending), policy: n.ciPolicy }
  let [lead, reason] = gateReason(n, status, harness, formal, ci)
  if (!lead && fastPath) lead = 'Behavior Check covered by Harness'
  else if (!lead && status === 'pass' && n.targetMode === 'local') [lead, reason] = ['Local branch', 'GitHub CI skipped']
  return { status, fastPath, blocked: status === 'fail' || status === 'pending', harness, formal, ci, lead, reason, decisionId: n.decisionId }
}

// GET /repos repo + defaults → CI pre-gate display; unknown or invalid → effective null ("—").
const CI_PREGATE_OPTIONS = ['auto', 'always', 'never']
function resolveGateVerifyOnCi(repo: Wire, defaults: Wire) {
  const ok = (v: Wire) => (typeof v === 'string' && CI_PREGATE_OPTIONS.includes(v) ? v : null)
  const r = plainObj(repo)
  const value = ok(r.gate_verify_on_ci)
  let effective = value
  if (!effective) effective = Object.hasOwn(r, 'effective_gate_verify_on_ci') ? ok(r.effective_gate_verify_on_ci) : ok(plainObj(defaults).gate_verify_on_ci)
  return { value, inherited: !value, effective }
}

const PANEL_HOLD_RANK: Readonly<Record<string, number>> = { reject: 3, inconclusive: 2, pending: 1 }
// Worst unresolved consensus among the current round's governing panels ('reject' >
// 'inconclusive' > 'pending'), or null when each recorded `pass` (or none governs). A
// missing panel or an unknown consensus value fails closed to 'pending'.
function unitPanelHold(rounds: Wire, panels: Wire) {
  let hold = null
  for (const id of activePanelIds(rounds)) {
    const panel = (Array.isArray(panels) ? panels : []).find(x => x && x.id === id)
    const consensus = panel?.consensus
    const h = consensus === 'pass' ? null : Object.hasOwn(PANEL_HOLD_RANK, consensus) ? consensus : 'pending'
    if (h && (!hold || PANEL_HOLD_RANK[h]! > PANEL_HOLD_RANK[hold]!)) hold = h
  }
  return hold
}

function unitStatus(cards: Wire, wsCards: Wire, f: Wire) {
  if (f.human) return { state: 'human', tone: 'info', badge: 'Ready', word: 'ready to publish' }
  if (cards.some(needsInput)) return { state: 'needs_input', tone: 'warn', badge: 'Needs reply', word: 'needs your reply' }
  if (cards.some((c: Wire) => isAttention(c, wsCards))) {
    const rej = cards.some((c: Wire) => isUnresolvedReject(c, wsCards))
    return { state: 'attention', tone: 'bad', badge: rej ? 'Rejected' : 'Blocked', word: rej ? 'rejected' : 'blocked' }
  }
  if (f.merged) return { state: 'merged', tone: 'ok', badge: 'Merged', word: 'merged' }
  if (f.checks === 'fail') return { state: 'attention', tone: 'bad', badge: 'Blocked', word: 'automated checks blocked' }
  if (f.checks === 'pending') return { state: 'gate_wait', tone: 'warn', badge: 'Waiting on CI', word: 'waiting on GitHub CI' }
  if (f.panelHold === 'reject') return { state: 'attention', tone: 'bad', badge: 'Rejected', word: 'panel rejected' }
  if (f.panelHold === 'inconclusive') return { state: 'attention', tone: 'warn', badge: 'Inconclusive', word: 'panel inconclusive' }
  const running = latestCard(cards.filter((c: Wire) => c.status === 'running'))
  if (running) {
    const impl = running.phase === 'implement'
    return { state: 'running', tone: 'info', badge: impl ? 'Building' : 'Verifying', word: impl ? 'building' : 'verifying' }
  }
  if (f.panelHold) return { state: 'queued', tone: undefined, badge: 'Pending', word: 'panel consensus pending' }
  if (f.allDone) return { state: 'done', tone: 'ok', badge: 'Passed', word: 'passed' }
  return { state: 'queued', tone: undefined, badge: 'Queued', word: 'queued' }
}

function buildUnit(key: Wire, cards: Wire, wsCards: Wire, o: Wire) {
  const kind = key.includes(':') ? key.slice(0, key.indexOf(':')) : key
  const prCards = cards.filter((c: Wire) => prUnitKey(c.pr) === key)
  const number = prCards.length ? prCards[0].pr.number : null
  const repo = prCards.length ? barrierStr(prCards[0].pr.repo) || '' : ''
  const impls = cards.filter((c: Wire) => c.phase === 'implement')
  const titleCard = impls[0] || cards[0]
  const rounds = computeUnitRounds(cards)
  const merged = kind === 'pr' && isUnitMerged({ number, repo }, o.wsMeta, o.trailRows)
  const publishIds = kind === 'local' ? cards.filter((c: Wire) => publishEligibility(c, wsCards, o.panels).eligible).map((c: Wire) => c.id) : []
  const human = publishIds.length > 0
  const allDone = cards.every((c: Wire) => statusBucket(c, wsCards) === 'done')
  const panelHold = merged ? null : unitPanelHold(rounds, o.panels)
  const branch = kind === 'local' ? key.slice('local:'.length) : null
  const gates = o.wsMeta && typeof o.wsMeta === 'object' ? o.wsMeta.deterministic_gates : null
  const checks = resolveUnitPhase3a({ kind, number, repo, branch, cards }, gates, o.trailRows)
  const held = !merged && !!checks?.blocked
  const status = unitStatus(cards, wsCards, { human, merged, allDone, panelHold, checks: held ? checks.status : null })
  const unit: Record<string, Wire> = {
    key,
    kind,
    number,
    repo,
    url: prCards.map((c: Wire) => safePrUrl(c.pr)).find(Boolean) || null,
    branch,
    title: barrierStr(stripTag(titleCard.title)) || '',
    cards,
    visible: cards.filter((c: Wire) => o.visibleSet.has(c)),
    rounds,
    fixRounds: Math.max(0, impls.length - 1),
    maxFixRounds: o.maxFixRounds,
    merged,
    publishReady: human,
    publishIds,
    panelHold,
    activePanelIds: activePanelIds(rounds),
    checks,
    ...status,
    isComplete: !human && status.state !== 'needs_input' && (merged || (allDone && !panelHold && !held)),
    firstAt: cards[0]
  }
  unit.flow = computeUnitFlow(unit, o.panels, merged, o.maxFixRounds, checks)
  return unit
}

const STEP_WORD: Readonly<Record<string, string>> = { done: 'done', running: 'running', queued: 'queued', attention: 'needs action', awaiting: 'awaiting', skipped: 'skipped' }
function sharedStep(cs: Wire, wsCards: Wire) {
  if (!cs.length) return null
  const last = latestCard(cs)
  if (isAttention(last, wsCards)) return 'attention'
  if (last.status === 'running') return 'running'
  return last.status === 'done' ? 'done' : 'queued'
}
function framingSteps(shared: Wire, wsCards: Wire, trailRows: Wire, hasUnits: Wire) {
  const designCards = shared.filter((c: Wire) => c.phase === 'design')
  let design = sharedStep(designCards, wsCards)
  if (trailRows && designCards.some((c: Wire) => designApprovalState(c, wsCards, trailRows) === 'awaiting')) design = 'awaiting'
  const define = sharedStep(shared.filter((c: Wire) => c.phase === 'define'), wsCards)
  if (!designCards.length) design = hasUnits && define ? 'skipped' : null
  const busy = shared.some((c: Wire) => statusBucket(c, wsCards) !== 'done')
  return { define, design, defaultOpen: !hasUnits || busy || design === 'awaiting' }
}
function unitSummary(units: Wire, framing: Wire) {
  if (!units.length) {
    if (framing.design === 'awaiting') return [{ text: 'Design awaiting', tone: 'warn' }]
    if (!framing.define) return []
    return [{ text: `Define ${STEP_WORD[framing.define]}`, tone: framing.define === 'done' ? 'done' : framing.define === 'attention' ? 'attention' : undefined }]
  }
  const count = (pred: Wire) => units.filter(pred).length
  const prs = count((u: Wire) => u.kind === 'pr')
  const merged = count((u: Wire) => u.merged)
  const local = count((u: Wire) => u.kind === 'local')
  const pre = count((u: Wire) => u.kind === 'card' || u.kind === 'unlinked')
  const active = count((u: Wire) => u.state === 'running' || u.state === 'queued' || u.state === 'gate_wait')
  const need = count((u: Wire) => u.state === 'attention' || u.state === 'needs_input')
  const ready = count((u: Wire) => u.state === 'human')
  const out = []
  if (prs) out.push({ text: plural(prs, 'PR', 'PRs') })
  if (merged) out.push({ text: `${merged} merged`, tone: 'done' })
  if (local) out.push({ text: local === 1 && units.length === 1 ? '1 local branch' : `${local} local` })
  if (pre) out.push({ text: `${pre} pre-PR` })
  if (active) out.push({ text: `${active} active` })
  if (need) out.push({ text: `${need} need action`, tone: 'attention' })
  if (ready) out.push({ text: ready === units.length ? 'verified' : `${ready} ready` })
  return out
}
const PR_CHIP_WORDS: Readonly<Record<string, string>> = { merged: 'merged', running: 'running', reject: 'rejected', open: 'open' }
function prChip(u: Wire) {
  let state = 'open'
  if (u.merged) state = 'merged'
  else if (u.cards.some((c: Wire) => c.status === 'running')) state = 'running'
  else if (u.state === 'attention' && u.badge === 'Rejected') state = 'reject'
  const fix = u.fixRounds ? ` · Retry ${u.fixRounds}` : ''
  return { key: u.key, number: u.number, repo: u.repo, url: u.url, state, fixRounds: u.fixRounds, words: `${PR_CHIP_WORDS[state]}${fix}` }
}

// { sharedCards, sharedVisible, framing, units, prs, summary, summaryText, maxFixRounds } for
// one workstream. Units sort by their earliest card so lanes never jump between polls.
function partitionWorkstreamUnits(wsCards: Wire, visibleCards: Wire, wsMeta: Wire, wsTrail: Wire, panels: Wire) {
  const all = (Array.isArray(wsCards) ? wsCards : []).filter(c => c && typeof c === 'object')
  const keys = unitKeysOf(Array.isArray(wsCards) ? wsCards : all)
  const visibleSet = new Set(Array.isArray(visibleCards) ? visibleCards : all)
  const sharedCards = all.filter(c => keys.get(c) == null)
  const trailRows = Array.isArray(wsTrail) ? wsTrail : null
  const maxFixRounds = wsMeta && typeof wsMeta === 'object' && posInt(wsMeta.max_fix_rounds) ? wsMeta.max_fix_rounds : null
  const o = { wsMeta, trailRows, panels, maxFixRounds, visibleSet }
  const groups = groupBy(all.filter(c => keys.get(c) != null).sort(byChrono), (c: Wire) => keys.get(c))
  const units = [...groups].map(([key, cards]) => buildUnit(key, cards, wsCards, o))
  const prs = units.filter(u => u.kind === 'pr').sort((a, b) => a.number - b.number || a.repo.localeCompare(b.repo)).map(prChip)
  const framing = framingSteps(sharedCards, wsCards, trailRows, units.length > 0)
  const summary = unitSummary(units, framing)
  return {
    sharedCards,
    sharedVisible: sharedCards.filter(c => visibleSet.has(c)),
    framing,
    units,
    prs,
    summary,
    summaryText: summary.map(s => s.text).join(' · '),
    maxFixRounds
  }
}
// Derived from statusBucket so any card the Active tile counts keeps its workstream active
// (and open by default); only an all-`done` workstream is completed.
function wsState(wsCards: Wire) {
  const buckets = wsCards.map((c: Wire) => statusBucket(c, wsCards))
  if (buckets.includes('attention')) return 'attention'
  if (buckets.includes('active')) return 'active'
  return 'completed'
}
// Strict partition of every card into exactly one status tile: Needs action (`attention`)
// wins, then a cleanly completed card (`done`), and everything else is `active`, so
// Active + Needs action + Done always equals All.
function statusBucket(c: Wire, wsCards: Wire) {
  if (isAttention(c, wsCards)) return 'attention'
  if (isCollapsibleDone(c, wsCards)) return 'done'
  return 'active'
}
function matchStatus(c: Wire, f: Wire, wsCards: Wire) {
  return f === 'all' || !STATUS_FILTERS.includes(f) || statusBucket(c, wsCards) === f
}
function matchPhase(c: Wire, f: Wire) {
  if (f === 'all') return true
  if (f === 'verify') return c.phase === 'verify-diff' || c.phase === 'verify-blackbox'
  return c.phase === f
}
function groupBy(list: Wire, key: Wire) {
  const m = new Map()
  for (const x of list) {
    const k = key(x)
    if (!m.has(k)) m.set(k, [])
    m.get(k).push(x)
  }
  return m
}
// "tozes-factonio-improve-factonio-sidebar" + repo "tozes/factonio" -> { repo: "factonio", slug: "improve-factonio-sidebar" }
function wsName(tenant: Wire, repos: Wire) {
  if (!tenant) return { repo: null, slug: 'Ungrouped' }
  for (const r of repos) {
    const [owner, name] = String(r).split('/')
    if (!owner || !name) continue
    const p = `${owner}-${name}-`
    if (tenant.startsWith(p) && tenant.length > p.length) return { repo: name, slug: tenant.slice(p.length) }
  }
  return { repo: null, slug: tenant }
}
function statusCounts(scoped: Wire, byTenant: Wire) {
  const n = { all: scoped.length, active: 0, attention: 0, done: 0 }
  for (const c of scoped) n[statusBucket(c, byTenant.get(c.tenant || '') || [])]++
  return n
}
function filterCards(scoped: Wire, byTenant: Wire, status: Wire, phase: Wire) {
  return scoped.filter((c: Wire) => matchStatus(c, status, byTenant.get(c.tenant || '') || []) && matchPhase(c, phase))
}
// Visible workstreams (>= 1 card passes the filters), ordered attention → active → completed,
// ties by most recent max(started_at || created_at). Pipelines use every scoped card.
function groupWorkstreams(byTenant: Wire, visible: Wire, repos: Wire) {
  const vis = groupBy(visible, (c: Wire) => c.tenant || '')
  const latest = (cs: Wire) => Math.max(0, ...cs.map((c: Wire) => c.started_at || c.created_at || 0))
  return [...vis.keys()].map(t => {
    const wsCards = byTenant.get(t) || []
    return { tenant: t, wsCards, visible: vis.get(t), state: wsState(wsCards), name: wsName(t, repos) }
  }).sort((a, b) => WS_RANK[a.state]! - WS_RANK[b.state]! || latest(b.wsCards) - latest(a.wsCards))
}
function sortCards(list: Wire, wsCards: Wire) {
  return [...list].sort((a, b) =>
    cardRank(a, wsCards) - cardRank(b, wsCards) ||
    (PHASE_RANK[a.phase] ?? 5) - (PHASE_RANK[b.phase] ?? 5) ||
    (a.created_at || 0) - (b.created_at || 0))
}
// Card text as displayed: `absent` when empty, WITHHELD when the information barrier drops it.
const WITHHELD = 'Details withheld'
const cardText = (v: Wire, absent: Wire = null) => (v == null || String(v).trim() === '' ? absent : barrierStr(String(v)) ?? WITHHELD)
// Display title: a title the barrier withholds falls back to the phase name.
const cardTitle = (c: Wire) => barrierStr(stripTag(c.title)) || PHASE_LABEL[c.phase] || 'task'

// Spotlight rows drop the phase pill, so a verify card titled only by the unit's own target ref
// (`owner/repo#76`, `#76`, `owner/repo@feat/x`, optionally `[panel:<vendor>]`) reads as its check
// name, and parallel verify cards sharing any other title get a check-name prefix.
const VERIFY_SPOTLIGHT_LABEL: Readonly<Record<string, string>> = { 'verify-diff': 'Code Check', 'verify-blackbox': 'Behavior Check' }
const PANEL_SUFFIX = /\s*\[panel:[^\]]+\]\s*$/i
const verifySpotLabel = (phase: Wire) => (typeof phase === 'string' && Object.hasOwn(VERIFY_SPOTLIGHT_LABEL, phase) ? VERIFY_SPOTLIGHT_LABEL[phase] : null)
function unitTargetRefs(unit: Wire, card: Wire) {
  const refs = new Set()
  const addPr = (repo: Wire, n: Wire) => {
    if (!posInt(n)) return
    const r = low(barrierStr(repo) || '')
    if (r) refs.add(`${r}#${n}`)
    refs.add(`#${n}`).add(`pr #${n}`)
  }
  const addBranch = (repo: Wire, branch: Wire) => {
    const b = low(barrierStr(branch) || '')
    if (!b) return
    const r = low(barrierStr(repo) || '')
    if (r) refs.add(`${r}@${b}`)
    refs.add(`@${b}`).add(b)
  }
  if (unit && typeof unit === 'object') {
    if (unit.kind === 'pr') addPr(unit.repo, unit.number)
    if (unit.kind === 'local') addBranch(unit.repo, unit.branch)
  }
  if (card.pr && typeof card.pr === 'object') addPr(card.pr.repo, card.pr.number)
  if (card.local_target && typeof card.local_target === 'object') addBranch(card.local_target.repo, card.local_target.branch)
  return refs
}
function spotlightCardTitle(card: Wire, unit: Wire, spotCards: Wire) {
  const c = card && typeof card === 'object' ? card : {}
  const cleaned = barrierStr(stripTag(c.title))
  if (!cleaned) return (typeof c.phase === 'string' && Object.hasOwn(PHASE_LABEL, c.phase) ? PHASE_LABEL[c.phase] : null) || 'task'
  const label = verifySpotLabel(c.phase)
  if (!label) return cleaned
  if (unitTargetRefs(unit, c).has(low(cleaned.replace(PANEL_SUFFIX, '')))) return label
  const same = low(cleaned)
  const twin = (Array.isArray(spotCards) ? spotCards : []).some(o => o && typeof o === 'object' && o !== c &&
    verifySpotLabel(o.phase) && o.phase !== c.phase && low(barrierStr(stripTag(o.title)) || '') === same)
  return twin ? `${label} · ${cleaned}` : cleaned
}
function cardCallouts(c: Wire, wsCards: Wire) {
  const out = []
  if (c.status === 'blocked') {
    const kind = barrierStr(String(c.block_kind || 'blocked').replace(/_/g, ' ')) || 'blocked'
    out.push({ tone: c.block_kind === 'needs_input' ? 'warn' : 'danger', kind, text: barrierStr(c.block_reason) || 'Blocked' })
  }
  if (c.status === 'triage') out.push({ tone: 'warn', kind: 'triage', text: barrierStr(c.block_reason) || 'Waiting for triage' })
  if (isUnresolvedReject(c, wsCards)) out.push({ tone: 'danger', kind: 'rejected', text: cardText(c.summary, 'Verification rejected') })
  if (c.last_error) out.push({ tone: 'danger', kind: 'error', text: cardText(c.last_error) })
  return out
}
const domSafe = (s: Wire) => String(s || '').replace(/[^A-Za-z0-9_-]/g, '_')
// Injective id segment: every non-alphanumeric code point (including `_` and `-`) becomes
// `_<hex>_`, so output never contains `-` and segments can be joined with `-` unambiguously.
const domToken = (s: Wire) => Array.from(String(s ?? ''), ch => (/^[A-Za-z0-9]$/.test(ch) ? ch : `_${ch.codePointAt(0)!.toString(16)}_`)).join('')

// --- verification panels (rigor=high) ------------------------------------
// Client-side mirror of metrics.aggregate_panel_verdicts over the already-polled
// /cards lanes (`panel_id`, `panel_vendor`, `verdict`, `status`) joined with the
// newest `verify_panel_consensus` row from /trail. Fail closed: a recorded
// consensus and the live lanes are combined by severity, and a pass needs the
// orchestrator's recorded consensus.
const PANEL_SEVERITY: Readonly<Record<string, number>> = { reject: 3, inconclusive: 2, pending: 1, pass: 0 }
const PANEL_TONE: Readonly<Record<string, string>> = { pass: 'pass', reject: 'reject', inconclusive: 'warn', pending: 'info' }
const PANEL_GLYPH: Readonly<Record<string, string>> = { pass: 'check', reject: 'x', inconclusive: 'attention', pending: 'spin' }
const PASS_VERDICTS = new Set(['pass'])
const knownVendor = (v: Wire) => {
  const s = String(v || '').trim().toLowerCase()
  return s && s !== 'unknown' && s !== 'none' ? s : null
}

function laneBucket(verdict: Wire) {
  const s = String(verdict ?? '').trim().toLowerCase()
  if (!s) return null
  if (REJECT_VERDICTS.has(s)) return 'reject'
  if (PASS_VERDICTS.has(s)) return 'pass'
  return 'inconclusive'
}

function aggregatePanelLanes(lanes: Wire) {
  const buckets: Record<string, Wire> = { pass: [], reject: [], inconclusive: [], pending: [] }
  const vendors: Wire[] = []
  let incomplete = false
  for (const lane of lanes) {
    const v = knownVendor(lane.vendor)
    if (v && !vendors.includes(v)) vendors.push(v)
    const complete = lane.status === 'done' && lane.bucket != null
    if (!complete) incomplete = true
    if (lane.bucket != null && (complete || lane.bucket !== 'pass')) buckets[lane.bucket].push(lane)
    else buckets.pending.push(lane)
  }
  let consensus
  if (buckets.reject.length) consensus = 'reject'
  else if (buckets.inconclusive.length) consensus = 'inconclusive'
  else if (incomplete) consensus = 'pending'
  else if (lanes.length >= 2 && vendors.length >= 2) consensus = 'pass'
  else consensus = 'inconclusive'
  const decided = ['pass', 'reject', 'inconclusive'].filter(b => buckets[b].length)
  return { consensus, buckets, vendors, hasDisagreement: decided.length > 1 }
}

// "{dissenting vendor} {verdict} vs {other vendors} {verdict}: “{dissenting summary}”"
function panelDissent(buckets: Wire) {
  const worst = buckets.reject.length ? 'reject' : 'inconclusive'
  const dissent = buckets[worst]
  const others = ['pass', 'reject', 'inconclusive'].filter(b => b !== worst && buckets[b].length)
  if (!dissent.length || !others.length) return null
  const names = (ls: Wire) => [...new Set(ls.map((l: Wire) => l.vendor || 'unknown'))].join(', ')
  const vs = others.map(b => `${names(buckets[b])} ${b}`).join(', ')
  const quote = dissent.map((l: Wire) => l.summary).find(Boolean)
  return { lead: `${names(dissent)} ${worst} vs ${vs}`, quote: quote ? String(quote) : null }
}

const laneIdOf = (l: Wire) => {
  const id = Array.isArray(l) ? l[0] : l && typeof l === 'object' ? l.task_id ?? l.id : l
  return id == null || id === '' ? null : String(id)
}
const laneIdList = (v: Wire): string[] => (Array.isArray(v) ? v.map(laneIdOf).filter((id): id is string => Boolean(id)) : [])
const laneCount = (v: Wire) => (Number.isInteger(v) && v > 0 ? v : 0)

// Lanes a panel must contain before it can pass, mirroring backend summarize_panel's
// expected_lane_ids: every lane spawn_verify recorded plus every lane a recorded consensus
// covered. `recordedIds` is the newest consensus row's own lane set (null when unrecorded).
function expectedPanelLanes(spawnRows: Wire, row: Wire) {
  const ids = new Set<string>()
  let count = 0
  for (const d of spawnRows) {
    const ev = d.evidence
    for (const l of Array.isArray(ev.panel_lanes) ? ev.panel_lanes : []) {
      if (!l || typeof l !== 'object') continue
      for (const k of ['verify_diff_task_id', 'verify_blackbox_task_id', 'task_id']) if (l[k]) ids.add(String(l[k]))
    }
    for (const id of [...laneIdList(ev.expected_lane_ids), ...laneIdList(ev.lanes)]) ids.add(id)
    count = Math.max(count, laneCount(ev.expected_lane_count))
  }
  let recordedIds = null
  if (row) {
    const ev = row.evidence
    const own = [...laneIdList(ev.lanes), ...laneIdList(ev.lane_fingerprint)]
    if (own.length) recordedIds = new Set(own)
    for (const id of [...own, ...laneIdList(ev.expected_lane_ids), ...laneIdList(ev.missing_lane_ids)]) ids.add(id)
    count = Math.max(count, laneCount(ev.expected_lane_count), laneCount(ev.lane_count))
  }
  return { ids: [...ids], count: Math.max(count, ids.size), recordedIds }
}

// Panels of one workstream, newest first: [{ id, consensus, lanes, decided, vendors,
// hasDisagreement, dissent, recorded, missingLaneIds, expectedLaneCount, reason, createdAt }].
// `trailDecisions` are that tenant's /trail rows (any order).
function computeWorkstreamPanels(wsCards: Wire, trailDecisions: Wire) {
  const groups = groupBy((wsCards || []).filter((c: Wire) => c && c.panel_id), (c: Wire) => String(c.panel_id))
  const rows = (Array.isArray(trailDecisions) ? trailDecisions : []).filter(d => d && d.evidence && typeof d.evidence === 'object')
  const consensusRows = rows.filter(d => d.decision === 'verify_panel_consensus' && !d.is_superseded)
  const spawnRows = rows.filter(d => d.decision === 'spawn_verify')
  const out = []
  for (const [id, cards] of groups) {
    const ordered = [...cards].sort((a, b) => (a.created_at || 0) - (b.created_at || 0) || String(a.id).localeCompare(String(b.id)))
    const lanes = ordered.map(c => ({
      cardId: c.id,
      vendor: c.panel_vendor ? String(c.panel_vendor) : 'unknown',
      model: formatPhaseModelLabel(c),
      phase: c.phase,
      status: c.status,
      verdict: c.verdict ? String(c.verdict).toLowerCase() : null,
      bucket: laneBucket(c.verdict),
      summary: c.summary || null
    }))
    const live = aggregatePanelLanes(lanes)
    const row = consensusRows
      .filter(d => d.evidence.panel_id === id)
      .sort((a, b) => (trailMs(b.ts) ?? 0) - (trailMs(a.ts) ?? 0))[0] || null
    const recorded = row && Object.hasOwn(PANEL_SEVERITY, row.result) && row.result !== 'pending' ? row.result : null
    const expected = expectedPanelLanes(spawnRows.filter(d => String(d.evidence.panel_id ?? '') === id), row)
    const liveIds = new Set(lanes.map(l => String(l.cardId)))
    const missingLaneIds = expected.ids.filter(x => !liveIds.has(x))
    const short = missingLaneIds.length || expected.count > lanes.length
    // A recorded pass only vouches for the exact lane set it evaluated.
    const stale = recorded === 'pass' && expected.recordedIds &&
      (expected.recordedIds.size !== liveIds.size || [...liveIds].some(x => !expected.recordedIds!.has(x)))
    let consensus = live.consensus === 'pass' && (!recorded || stale) ? 'pending' : live.consensus
    if (recorded && PANEL_SEVERITY[recorded]! > PANEL_SEVERITY[consensus]!) consensus = recorded
    let reason = null
    if (short && consensus !== 'reject') {
      consensus = 'inconclusive'
      const n = missingLaneIds.length || expected.count - lanes.length
      reason = `${n} expected lane(s) missing${missingLaneIds.length ? `: ${missingLaneIds.join(', ')}` : ''}`
    }
    const hasDisagreement = live.hasDisagreement || !!row?.evidence?.has_disagreement
    let dissent = null
    if (hasDisagreement) {
      const summary = row?.evidence?.disagreement_summary
      dissent = summary ? { lead: String(summary), quote: null } : panelDissent(live.buckets)
    }
    out.push({
      id,
      consensus,
      recorded,
      lanes,
      decided: lanes.filter(l => l.verdict).length,
      vendors: live.vendors,
      hasDisagreement,
      dissent,
      missingLaneIds,
      expectedLaneCount: expected.count || null,
      reason,
      createdAt: Math.max(0, ...ordered.map(c => c.created_at || 0))
    })
  }
  return out.sort((a, b) => b.createdAt - a.createdAt || b.id.localeCompare(a.id))
}

function VendorChip({ lane, mixed }: { lane: Wire; mixed: Wire }) {
  const verdict = lane.bucket || 'pending'
  return jsxs('span', {
    className: 'fc-sb-vendor',
    'data-verdict': verdict,
    title: `${PHASE_LABEL[lane.phase] || lane.phase || 'lane'} · ${lane.model}: ${lane.verdict || 'running'}`,
    children: [jsx(Icon, { name: PANEL_GLYPH[verdict], size: 10 }), mixed ? `${lane.vendor} · ${PHASE_LABEL[lane.phase] || lane.phase}` : lane.vendor]
  })
}

const mixedPhases = (lanes: Wire) => new Set(lanes.map((l: Wire) => l.phase)).size > 1

// A clean pass (no disagreement, no missing lanes) folds to a 1-line summary strip.
const isCompactPanel = (p: Wire) => !!p && p.consensus === 'pass' && !p.hasDisagreement && !(p.missingLaneIds || []).length && !p.reason
// A synthesized arena with no advisories and a confirmed cross-vendor judge folds likewise.
const isCompactArena = (a: Wire) => !!a && !a.legacy && a.status === 'synthesized' && !(a.advisories || []).length && a.judge?.cross_vendor === true

function panelSummary(p: Wire, total: Wire) {
  const n = (b: Wire) => p.lanes.filter((l: Wire) => (l.bucket || 'pending') === b).length
  // Short enough for a 280px pane; the vendor lanes below carry the per-verdict detail.
  if (p.hasDisagreement) return 'Vendors disagree'
  if (p.reason) return `Missing lanes · ${p.decided} of ${total} lanes decided`
  if (p.consensus === 'pass') return `Pass · ${p.decided} of ${total} lanes agree`
  return `${p.consensus[0].toUpperCase()}${p.consensus.slice(1)} · ${p.decided} of ${total} lanes`
}

// Shared collapsible strip shell for PanelStrip / ArenaStrip: neither the bar nor the body
// carries raw ar_* / vp_* IDs (those live in the card drawer), and clean outcomes start folded.
function DiagStrip({ className, label, data, tone, compact, bodyId, kind, summary, tag, children }: { className: Wire; label: Wire; data: Wire; tone: Wire; compact: Wire; bodyId: Wire; kind: Wire; summary: Wire; tag: Wire; children: ReactNode }) {
  const [choice, setChoice] = useState<Wire>(null)
  const open = choice ?? !compact
  return jsxs('div', {
    ...data,
    className,
    role: 'group',
    'aria-label': label,
    'data-tone': tone,
    'data-compact': String(!!compact),
    'data-open': String(open),
    children: [
      jsxs('button', {
        key: 'bar',
        type: 'button',
        className: 'fc-sb-strip-bar',
        'data-action': 'toggle-strip',
        'aria-expanded': String(open),
        'aria-controls': bodyId,
        title: summary,
        onClick: (e: Wire) => {
          e?.stopPropagation?.()
          setChoice(!open)
        },
        children: [jsx(Icon, { key: 'c', name: 'chev', className: 'fc-sb-chev' }), kind, jsx('span', { key: 's', className: 'fc-sb-strip-sum', children: summary }), tag]
      }),
      open ? jsx('div', { key: 'body', className: 'fc-sb-strip-body', id: bodyId, children }) : null
    ]
  })
}

// Raw vp_* / ar_* IDs stay in the card drawer (DESIGN.md §§0, 5.6), never on the strip.
function stripActs(reevalBtn: Wire) {
  return reevalBtn ? jsx('div', { key: 'acts', className: 'fc-sb-strip-acts', children: [reevalBtn] }) : null
}

function PanelStrip({ ctx, panel: p, tenant }: { ctx: PluginContext; panel: Wire; tenant: Wire }) {
  const queryClient = useQueryClient()
  const [action, run] = useAction()
  const reeval = () => run(async () => {
    const body: Record<string, Wire> = { panel_id: p.id }
    if (typeof tenant === 'string' && TENANT_SLUG_RE.test(tenant)) body.tenant = tenant
    const res = await ctx.rest<Wire>('/panels/evaluate', { method: 'POST', body })
    invalidateKeys(queryClient, [['factonio', 'cards'], ['factonio', 'trail']])
    return res
  })
  const mixed = mixedPhases(p.lanes)
  const total = Math.max(p.lanes.length, p.expectedLaneCount || 0)
  const label = `Verification panel: ${p.consensus}, ${p.decided} of ${total} lanes${p.hasDisagreement ? ', lanes disagree' : ''}${p.reason ? ', expected lanes missing' : ''}`
  const full = p.dissent ? `${p.dissent.lead}${p.dissent.quote ? `: “${p.dissent.quote}”` : ''}` : ''
  return jsx(DiagStrip, {
    className: 'fc-sb-panel fc-sb-strip',
    label,
    data: { 'data-panel': p.id, 'data-consensus': p.consensus, 'data-disagree': String(!!p.hasDisagreement) },
    tone: p.consensus === 'reject' || p.hasDisagreement ? 'reject' : undefined,
    compact: isCompactPanel(p),
    bodyId: `fc-sb-vp-${domSafe(p.id)}`,
    kind: jsxs('span', { key: 'k', className: 'fc-sb-strip-k', title: 'Multi-vendor verification panel', children: [jsx(Icon, { key: 'i', name: 'panel', size: 11 }), 'Panel'] }),
    summary: panelSummary(p, total),
    tag: jsx('span', { key: 't', className: 'fc-sb-tag', 'data-tone': PANEL_TONE[p.consensus], 'data-consensus': p.consensus, children: p.consensus }),
    children: [
      jsx('div', {
        key: 'v',
        className: 'fc-sb-vendors',
        'aria-label': 'Lanes by vendor',
        children: p.lanes.map((l: Wire) => jsx(VendorChip, { key: l.cardId, lane: l, mixed }))
      }),
      p.reason
        ? jsxs('div', {
            key: 'miss',
            className: 'fc-sb-callout',
            'data-tone': 'warn',
            'data-kind': 'missing',
            role: 'note',
            children: [
              jsx(Icon, { key: 'i', name: 'attention' }),
              jsxs('span', {
                key: 'b',
                className: 'fc-sb-callout-body',
                title: `${p.reason}; the panel cannot pass without every lane`,
                children: [jsx('span', { key: 'k', className: 'fc-sb-kind', children: 'missing' }), p.reason]
              })
            ]
          })
        : null,
      p.hasDisagreement && p.dissent
        ? jsxs('div', {
            key: 'dis',
            className: 'fc-sb-callout',
            'data-tone': 'warn',
            'data-kind': 'disagree',
            role: 'note',
            children: [
              jsx(Icon, { key: 'i', name: 'split' }),
              jsxs('span', {
                key: 'b',
                className: 'fc-sb-callout-body',
                title: full,
                children: [
                  jsx('span', { key: 'k', className: 'fc-sb-kind', children: 'disagree' }),
                  p.dissent.lead,
                  p.dissent.quote ? [': ', jsx('q', { key: 'q', children: p.dissent.quote })] : null
                ]
              })
            ]
          })
        : null,
      stripActs(ctx ? jsx(ReevalButton, { key: 're', label: 'verification panel', state: action, onRun: reeval }) : null),
      ctx ? jsx(ReevalMessage, { key: 'msg', state: action, onRun: reeval, what: 'panel' }) : null
    ]
  })
}

// --- Wave 5: workstream modes and /arena ------------------------------------
const WORKSTREAM_KINDS = new Set(['feature', 'bug', 'quick', 'refactor', 'perf', 'investigate'])
const BADGED_MODES = new Set(['refactor', 'perf', 'investigate'])
const MODE_GLYPH: Readonly<Record<string, string>> = { perf: 'trend', refactor: 'retry', investigate: 'eye' }
const MODE_TITLE: Readonly<Record<string, string>> = {
  perf: 'Performance mode: benchmark checklist contract',
  refactor: 'Refactor mode: behaviour-preservation contract',
  investigate: 'Investigate mode · read-only: workers may not change the repository'
}
const isWsKind = (k: Wire) => typeof k === 'string' && WORKSTREAM_KINDS.has(k)
const newestFirst = (a: Wire, b: Wire) => (b.created_at || 0) - (a.created_at || 0) || String(b.id || '').localeCompare(String(a.id || ''))

// { kind, readOnly, reportName, reportExists } for one workstream. Sources, in order: GET /cards
// `workstreams`, the newest card `workstream_kind` (older backend), the newest start_workstream row.
function workstreamMode(tenant: Wire, workstreams: Wire, wsCards: Wire, trailRows: Wire) {
  const t = String(tenant || '')
  let kind = null
  let readOnly = false
  let reportPath = null
  let reportExists = false
  const ws = t && workstreams && typeof workstreams === 'object' && !Array.isArray(workstreams) ? workstreams[t] : null
  if (ws && typeof ws === 'object' && isWsKind(ws.kind)) {
    kind = ws.kind
    readOnly = ws.read_only === true
    reportPath = ws.report_path
    reportExists = ws.report_exists === true
  } else {
    const card = (Array.isArray(wsCards) ? wsCards : []).filter(c => c && isWsKind(c.workstream_kind)).sort(newestFirst)[0]
    if (card) {
      kind = card.workstream_kind
    } else {
      const row = (Array.isArray(trailRows) ? trailRows : [])
        .filter(d => d && d.decision === 'start_workstream' && (!t || !d.tenant || d.tenant === t) && d.evidence && isWsKind(d.evidence.kind))
        .sort((a, b) => (trailMs(b.ts) ?? 0) - (trailMs(a.ts) ?? 0))[0]
      if (row) {
        kind = row.evidence.kind
        readOnly = row.evidence.read_only === true
      }
    }
  }
  const investigate = kind === 'investigate'
  return { kind, readOnly: readOnly || investigate, reportName: investigate ? safeBasename(reportPath) : null, reportExists: investigate && reportExists }
}

function ModePill({ mode, suffix }: { mode: Wire; suffix: Wire }) {
  if (!mode || !BADGED_MODES.has(mode.kind)) return null
  const ro = suffix && mode.kind === 'investigate'
  return jsxs('span', {
    className: 'fc-sb-mode',
    'data-mode': mode.kind,
    title: MODE_TITLE[mode.kind],
    children: [jsx(Icon, { key: 'i', name: MODE_GLYPH[mode.kind], size: 10 }), mode.kind, ro ? jsx('span', { key: 'ro', className: 'fc-sb-mode-ro', children: ' · read-only' }) : null]
  })
}

function ReportIndicator({ mode, onOpen }: { mode: Wire; onOpen: Handler }) {
  const ready = !!mode.reportExists
  if (ready && onOpen) {
    return jsxs('button', {
      type: 'button',
      className: 'fc-sb-report fc-sb-report-btn',
      'data-ready': 'true',
      'data-action': 'open-report',
      'aria-haspopup': 'dialog',
      title: 'Open investigation.md (read-only)',
      onClick: (e: Wire) => {
        e?.stopPropagation?.()
        onOpen()
      },
      children: [jsx(Icon, { key: 'i', name: 'doc', size: 10 }), 'report ready', jsx(Icon, { key: 'c', name: 'chev', size: 9 })]
    })
  }
  return jsxs('span', {
    className: 'fc-sb-report',
    'data-ready': String(ready),
    title: ready ? 'investigation.md ready' : 'investigation.md not written yet',
    children: [jsx(Icon, { key: 'i', name: ready ? 'check' : 'queued', size: 10 }), ready ? 'report ready' : 'report pending']
  })
}

interface ArenaStatusInfo { label: string; tone: string; callout?: string; copy?: string }
const ARENA_STATUS: Readonly<Record<string, ArenaStatusInfo>> = {
  candidates_in_progress: { label: 'in progress', tone: 'info' },
  ready_for_synthesis: { label: 'ready', tone: 'info' },
  judging: { label: 'judging', tone: 'info' },
  synthesized: { label: 'synthesized', tone: 'pass' },
  needs_attention: { label: 'attention', tone: 'warn', callout: 'advisory', copy: 'A candidate needs attention before the judge can run.' },
  degraded: { label: 'degraded', tone: 'warn', callout: 'degraded', copy: 'No cross-vendor judge was available; the judge shares a vendor with a candidate.' },
  blocked: { label: 'blocked', tone: 'reject', callout: 'blocked', copy: 'The arena cannot reach a judge. Unblock a candidate card or start a new arena.' }
}
const ARENA_RUN_ICON: Readonly<Record<string, string>> = { ready: 'check', done: 'check', running: 'spin', 'no-artifact': 'attention', failed: 'x' }
const ARENA_FAILED = new Set(['blocked', 'failed', 'error'])

function arenaRunState(status: Wire, artifactReady: Wire) {
  const s = String(status || '').toLowerCase()
  if (s === 'done') return artifactReady === true ? 'ready' : artifactReady === false ? 'no-artifact' : 'done'
  if (s === 'running') return 'running'
  if (ARENA_FAILED.has(s)) return 'failed'
  return null
}

const arenaStr = barrierStr
function arenaCandidate(c: Wire) {
  if (!c || typeof c !== 'object') return null
  return {
    slot: arenaStr(c.slot),
    vendor: arenaStr(c.vendor),
    model: arenaStr(c.model),
    task_id: arenaStr(c.task_id),
    status: arenaStr(c.status),
    artifact_ready: typeof c.artifact_ready === 'boolean' ? c.artifact_ready : null
  }
}
function arenaJudge(j: Wire) {
  if (!j || typeof j !== 'object') return null
  return {
    task_id: arenaStr(j.task_id),
    status: arenaStr(j.status),
    vendor: arenaStr(j.vendor),
    model: arenaStr(j.model),
    cross_vendor: typeof j.cross_vendor === 'boolean' ? j.cross_vendor : null
  }
}

// Newest-first arenas of one workstream from GET /cards `arenas`; when an older backend omits
// `arenas`, rebuilt from card `arena_*` tags (status unknown, marked `legacy`).
function computeWorkstreamArenas(tenant: Wire, wsCards: Wire, apiArenas: Wire) {
  const t = String(tenant || '')
  if (!t) return []
  if (Array.isArray(apiArenas)) {
    return apiArenas
      .filter(a => a && typeof a === 'object' && a.tenant === t && arenaStr(a.arena_id))
      .map(a => ({
        arena_id: a.arena_id,
        tenant: t,
        title: arenaStr(a.title),
        target: arenaStr(a.target),
        status: arenaStr(a.status),
        legacy: false,
        created_at: Number.isFinite(a.created_at) ? a.created_at : null,
        candidates: (Array.isArray(a.candidates) ? a.candidates : []).map(arenaCandidate).filter(Boolean),
        judge: arenaJudge(a.judge),
        advisories: (Array.isArray(a.advisories) ? a.advisories : []).filter((x: Wire) => arenaStr(x))
      }))
  }
  const tagged = (Array.isArray(wsCards) ? wsCards : []).filter(c => c && arenaStr(c.arena_id) && (c.arena_role === 'candidate' || c.arena_role === 'judge'))
  const out = []
  for (const [id, cards] of groupBy(tagged, (c: Wire) => String(c.arena_id))) {
    const ordered = [...cards].sort((a, b) => (a.created_at || 0) - (b.created_at || 0) || String(a.id).localeCompare(String(b.id)))
    const judgeCard = ordered.filter(c => c.arena_role === 'judge').sort(newestFirst)[0]
    out.push({
      arena_id: id,
      tenant: t,
      title: null,
      target: arenaStr(ordered.find(c => arenaStr(c.arena_target))?.arena_target),
      status: null,
      legacy: true,
      created_at: Math.max(0, ...ordered.map(c => c.created_at || 0)),
      candidates: ordered.filter(c => c.arena_role === 'candidate').map(c => arenaCandidate({ slot: c.arena_slot, vendor: c.arena_vendor, model: formatPhaseModelLabel(c), task_id: c.id, status: c.status })),
      judge: judgeCard ? arenaJudge({ task_id: judgeCard.id, status: judgeCard.status, vendor: judgeCard.arena_vendor, model: formatPhaseModelLabel(judgeCard) }) : null,
      advisories: []
    })
  }
  return out.sort((a, b) => b.created_at - a.created_at || b.arena_id.localeCompare(a.arena_id))
}

function arenaStatusInfo(a: Wire) {
  if (a.legacy || !a.status) return { label: 'from cards', tone: undefined, title: 'Older backend: rebuilt from card tags; arena status and artifact readiness unknown' }
  const s = ARENA_STATUS[a.status]
  return s ? { ...s, title: `Status: ${a.status}` } : { label: a.status, tone: undefined, title: `Status: ${a.status}` }
}

function arenaCounts(a: Wire) {
  const n = a.candidates.length
  if (a.legacy) {
    const done = a.candidates.filter((c: Wire) => c.status === 'done').length
    return { n, k: done, text: `${done}/${n} done`, title: `${done} of ${n} candidate cards done` }
  }
  const ready = a.candidates.filter((c: Wire) => c.artifact_ready === true).length
  return { n, k: ready, text: `${ready}/${n} ready`, title: `${ready} of ${n} candidate artifacts ready` }
}

function ArenaCandidateChip({ cand }: { cand: Wire }) {
  const run = arenaRunState(cand.status, cand.artifact_ready)
  const label = [cand.slot, cand.model].filter(Boolean).join(' · ') || 'candidate'
  return jsxs('span', {
    className: 'fc-sb-vendor',
    'data-run': run || undefined,
    title: `${label}: ${cand.status || 'queued'}${cand.artifact_ready === true ? ', artifact ready' : ''}`,
    children: [jsx(Icon, { key: 'i', name: ARENA_RUN_ICON[String(run)] || 'queued', size: 10 }), cand.vendor || 'unknown']
  })
}

function ArenaJudgeChip({ judge }: { judge: Wire }) {
  const run = judge?.task_id ? arenaRunState(judge.status, null) : null
  const cross = judge?.cross_vendor
  let glyph = judge?.task_id ? (run === 'done' ? 'check' : ARENA_RUN_ICON[String(run)] || 'queued') : 'pending'
  if (cross === false) glyph = 'attention'
  const crossText = cross === true ? ', cross-vendor' : cross === false ? ', same vendor as a candidate' : ''
  return jsxs('span', {
    className: 'fc-sb-vendor',
    'data-role': 'judge',
    'data-cross': cross == null ? undefined : String(cross),
    'data-run': run || undefined,
    title: `Judge${judge?.model ? ` · ${judge.model}` : ''}: ${judge?.task_id ? judge.status || 'queued' : 'not spawned yet'}${crossText}`,
    children: [jsx(Icon, { key: 'i', name: glyph, size: 10 }), judge?.vendor ? `judge · ${judge.vendor}` : 'judge']
  })
}

function arenaCallout(a: Wire) {
  const s = a.legacy ? null : ARENA_STATUS[a.status]
  const advisories = a.advisories || []
  if (!s?.callout && !advisories.length) return null
  const kind = s?.callout || 'advisory'
  return { kind, tone: kind === 'blocked' ? undefined : 'warn', text: advisories[0] || s!.copy, title: advisories.length ? advisories.join('\n') : s!.copy }
}

function ArenaStrip({ ctx, arena: a }: { ctx: PluginContext; arena: Wire }) {
  const queryClient = useQueryClient()
  const [action, run] = useAction()
  const canEval = !!ctx && /^ar_[0-9a-f]+$/i.test(String(a.arena_id || ''))
  const reeval = () => run(async () => {
    const body: Record<string, Wire> = { arena_id: a.arena_id }
    if (typeof a.tenant === 'string' && TENANT_SLUG_RE.test(a.tenant)) body.tenant = a.tenant
    const res = await ctx.rest<Wire>('/arenas/evaluate', { method: 'POST', body })
    invalidateKeys(queryClient, [['factonio', 'cards']])
    return res
  })
  const st = arenaStatusInfo(a)
  const cnt = arenaCounts(a)
  const judge = a.judge
  const judgeLabel = judge
    ? ` Judge ${judge.vendor || 'unknown'} ${judge.task_id ? judge.status || 'queued' : 'not spawned'}${judge.cross_vendor === true ? ', cross-vendor' : judge.cross_vendor === false ? ', same vendor as a candidate' : ''}.`
    : ' No judge yet.'
  const on = a.target ? ` on ${a.target}` : ''
  const label = a.legacy
    ? `Arena${on}: rebuilt from cards. ${cnt.k} of ${cnt.n} candidate cards done.${judgeLabel}`
    : `Arena${on}: ${st.label}. ${cnt.k} of ${cnt.n} candidate artifacts ready.${judgeLabel}`
  const summary = [a.target, `${cnt.n} ${cnt.n === 1 ? 'candidate' : 'candidates'}`, cnt.text, judge?.vendor ? `judge ${judge.vendor}` : null].filter(Boolean).join(' · ')
  const co = arenaCallout(a)
  return jsx(DiagStrip, {
    className: 'fc-sb-panel fc-sb-strip fc-sb-arena',
    label,
    data: { 'data-arena': a.arena_id, 'data-status': a.status || (a.legacy ? 'legacy' : '') },
    tone: st.tone === 'reject' ? 'reject' : undefined,
    compact: isCompactArena(a),
    bodyId: `fc-sb-ar-${domSafe(a.arena_id)}`,
    kind: jsxs('span', {
      key: 'k',
      className: 'fc-sb-strip-k fc-sb-arena-k',
      title: a.title ? `Arena · ${a.title}` : 'Arena',
      children: [jsx(Icon, { key: 'i', name: 'arena', size: 11 }), jsx('span', { key: 'w', className: 'fc-sb-arena-word', children: 'Arena' })]
    }),
    summary,
    tag: jsx('span', { key: 's', className: 'fc-sb-tag', 'data-tone': st.tone, title: st.title, children: st.label }),
    children: [
      jsx('div', {
        key: 'v',
        className: 'fc-sb-vendors',
        'aria-label': 'Candidates and judge',
        children: [
          ...a.candidates.map((c: Wire, i: Wire) => jsx(ArenaCandidateChip, { key: c.task_id || `c${i}`, cand: c })),
          jsx(ArenaJudgeChip, { key: 'judge', judge })
        ]
      }),
      co
        ? jsxs('div', {
            key: 'co',
            className: 'fc-sb-callout',
            'data-tone': co.tone,
            'data-kind': co.kind,
            role: 'note',
            children: [
              jsx(Icon, { key: 'i', name: 'attention' }),
              jsxs('span', { key: 'b', className: 'fc-sb-callout-body', title: co.title, children: [jsx('span', { key: 'k', className: 'fc-sb-kind', children: co.kind }), co.text] })
            ]
          })
        : null,
      stripActs(canEval ? jsx(ReevalButton, { key: 're', label: 'arena', state: action, onRun: reeval }) : null),
      canEval ? jsx(ReevalMessage, { key: 'msg', state: action, onRun: reeval, what: 'arena' }) : null
    ]
  })
}

function openExternalUrl(ctx: PluginContext, url: Wire) {
  const fallback = () => {
    try { globalThis.window?.open?.(url, '_blank', 'noopener,noreferrer') } catch { /* ignore */ }
  }
  if (typeof ctx?.os?.openExternal === 'function') {
    Promise.resolve()
      .then(() => ctx.os.openExternal(url))
      .then(ok => { if (ok === false) fallback() }, fallback)
  } else {
    fallback()
  }
}

async function copyText(ctx: PluginContext, text: Wire, what: Wire) {
  let ok = false
  try {
    if (typeof ctx?.os?.writeClipboard === 'function') ok = (await ctx.os.writeClipboard(text)) !== false
  } catch { ok = false }
  if (!ok) {
    try {
      const clip = globalThis.navigator?.clipboard
      if (typeof clip?.writeText === 'function') {
        await clip.writeText(text)
        ok = true
      }
    } catch { ok = false }
  }
  host.notify(ok ? { kind: 'info', message: `Copied ${what}` } : { kind: 'error', message: `Failed to copy ${what}` })
  return ok
}
const copyCardId = (ctx: PluginContext, id: Wire) => copyText(ctx, id, 'card ID')

const REPLY_ID_RE = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/
const needsInput = (c: Wire) => c?.status === 'blocked' && c.block_kind === 'needs_input'
// Barrier-scrubbed reply prompt for a blocked (needs_input) card: holdout-tainted text is
// dropped rather than echoed into the user's composer.
function formatReplyPrompt(card: Wire) {
  const c = card && typeof card === 'object' ? card : {}
  const id = typeof c.id === 'string' && REPLY_ID_RE.test(c.id) ? c.id : null
  const phase = barrierStr(PHASE_LABEL[c.phase] || c.phase)
  const title = barrierStr(stripTag(c.title))
  const ask = barrierStr(c.block_reason)
  const head = `Re: Factonio ${phase ? `${phase} ` : ''}card${id ? ` ${id}` : ''}${title ? ` (${title.trim()})` : ''}`
  return `${head}\n${ask ? `> ${ask.trim().replace(/\s*\n\s*/g, ' ')}\n` : ''}\nMy answer: `
}

// Prefill + focus the active composer (never submits). Falls back to the clipboard with a
// clear notice when this host has no composer draft API or no composer is mounted.
async function replyInChat(ctx: PluginContext, card: Wire) {
  const text = formatReplyPrompt(card)
  const composer = host.composer
  let placed = false
  try {
    if (typeof composer?.insertText === 'function') placed = (await composer.insertText(null, text, { mode: 'block' })) === true
    if (!placed && typeof composer?.setDraft === 'function') placed = (await composer.setDraft(null, text)) === true
  } catch { placed = false }
  if (placed) {
    try { if (typeof composer?.focus === 'function') composer.focus(null) } catch { /* focus is best-effort */ }
    return 'composer'
  }
  let copied = false
  try {
    if (typeof ctx?.os?.writeClipboard === 'function') copied = (await ctx.os.writeClipboard(text)) !== false
    if (!copied && typeof globalThis.navigator?.clipboard?.writeText === 'function') {
      await globalThis.navigator.clipboard.writeText(text)
      copied = true
    }
  } catch { copied = false }
  host.notify(copied
    ? { kind: 'info', message: 'No chat composer is open; copied the reply prompt. Paste it into the thread.' }
    : { kind: 'error', message: 'No chat composer is open and the reply prompt could not be copied.' })
  return copied ? 'clipboard' : 'failed'
}

// Icons — 12px viewBox, 1.5 stroke, currentColor (ICON table from preview.html).
type IconShape = readonly [tag: string, attrs: Readonly<Record<string, string | number>>]
const ICON: Readonly<Record<string, readonly IconShape[]>> = {
  check: [['path', { d: 'M2.5 6.3 5 8.7l4.5-5.2' }]],
  x: [['path', { d: 'M3.5 3.5l5 5M8.5 3.5l-5 5' }]],
  running: [['circle', { cx: 6, cy: 6, r: 4.6 }], ['circle', { cx: 6, cy: 6, r: 1.8, fill: 'currentColor', stroke: 'none' }]],
  queued: [['circle', { cx: 6, cy: 6, r: 4.6 }], ['path', { d: 'M6 3.6V6l1.6 1.1' }]],
  attention: [['path', { d: 'M6 1.6 10.8 10H1.2z' }], ['path', { d: 'M6 5v2.1M6 8.6v.1' }]],
  pending: [['circle', { cx: 6, cy: 6, r: 4.2 }]],
  skipped: [['circle', { cx: 6, cy: 6, r: 4.4, strokeDasharray: '1.6 1.9' }], ['path', { d: 'M4 6h4' }]],
  chev: [['path', { d: 'M4.5 2.8 7.7 6 4.5 9.2' }]],
  copy: [['rect', { x: 4.2, y: 4.2, width: 6, height: 6, rx: 1.2 }], ['path', { d: 'M7.8 4.2V2.9c0-.6-.5-1.1-1.1-1.1H2.9c-.6 0-1.1.5-1.1 1.1v3.8c0 .6.5 1.1 1.1 1.1h1.3' }]],
  ext: [['path', { d: 'M5 2.5H2.5v7h7V7' }], ['path', { d: 'M7 2.5h2.5V5M9.5 2.5 5.6 6.4' }]],
  dash: [['rect', { x: 1.8, y: 1.8, width: 3.6, height: 4.2, rx: 0.8 }], ['rect', { x: 6.6, y: 1.8, width: 3.6, height: 2.6, rx: 0.8 }], ['rect', { x: 6.6, y: 5.6, width: 3.6, height: 4.6, rx: 0.8 }], ['rect', { x: 1.8, y: 7.2, width: 3.6, height: 3, rx: 0.8 }]],
  thread: [['path', { d: 'M2 2.5h8v5.5H5.2L3 10V8H2z' }]],
  filter: [['path', { d: 'M1.8 2.5h8.4L7 6.3v3.4L5 10.5V6.3z' }]],
  inbox: [['path', { d: 'M1.8 6.8 3.2 2.5h5.6l1.4 4.3v2.7H1.8z' }], ['path', { d: 'M1.8 6.8h2.6l.6 1.2h2l.6-1.2h2.6' }]],
  trail: [['circle', { cx: 2.6, cy: 2.8, r: 1.1 }], ['circle', { cx: 2.6, cy: 9.2, r: 1.1 }], ['path', { d: 'M2.6 3.9v4.2M5.2 2.8h5M5.2 6h5M5.2 9.2h3.4' }]],
  person: [['circle', { cx: 6, cy: 4, r: 2 }], ['path', { d: 'M2.2 10.4c.4-2 1.9-3.2 3.8-3.2s3.4 1.2 3.8 3.2' }]],
  link: [['path', { d: 'M5 7 7 5' }], ['path', { d: 'M4.3 5.4 3.1 6.6a1.7 1.7 0 0 0 2.4 2.4l1.2-1.2M7.7 6.6l1.2-1.2a1.7 1.7 0 0 0-2.4-2.4L5.3 4.2' }]],
  retry: [['path', { d: 'M9.6 5.2A3.8 3.8 0 1 0 9 8' }], ['path', { d: 'M9.8 2.4v2.9H6.9' }]],
  panel: [['circle', { cx: 4.4, cy: 6, r: 2.7 }], ['circle', { cx: 7.6, cy: 6, r: 2.7 }]],
  split: [['path', { d: 'M6 10.2V6M6 6 2.9 2.4M6 6l3.1-3.6' }]],
  up: [['path', { d: 'M6 9.6V2.6M3.4 5.2 6 2.6l2.6 2.6' }]],
  down: [['path', { d: 'M6 2.4v7M3.4 6.8 6 9.4l2.6-2.6' }]],
  trend: [['path', { d: 'M1.8 8.6l2.7-2.7 1.9 1.9 3.8-3.8' }], ['path', { d: 'M7.6 4h2.6v2.6' }]],
  dot: [['circle', { cx: 6, cy: 6, r: 2, fill: 'currentColor', stroke: 'none' }]],
  spin: [['circle', { cx: 6, cy: 6, r: 4.2, strokeDasharray: '15 11' }]],
  arena: [['path', { d: 'M1.8 2.6 5 6 1.8 9.4' }], ['path', { d: 'M10.2 2.6 7 6l3.2 3.4' }]],
  eye: [['path', { d: 'M1.2 6S3 2.8 6 2.8 10.8 6 10.8 6 9 9.2 6 9.2 1.2 6 1.2 6z' }], ['circle', { cx: 6, cy: 6, r: 1.5 }]],
  shield: [['path', { d: 'M6 1.5 9.8 3v3c0 2.2-1.6 3.8-3.8 4.5C3.8 9.8 2.2 8.2 2.2 6V3z' }]],
  shieldOk: [['path', { d: 'M6 1.5 9.8 3v3c0 2.2-1.6 3.8-3.8 4.5C3.8 9.8 2.2 8.2 2.2 6V3z' }], ['path', { d: 'M4.4 6.1 5.5 7.2 7.6 4.9' }]],
  plus: [['path', { d: 'M6 2.4v7.2M2.4 6h7.2' }]],
  search: [['circle', { cx: 5.2, cy: 5.2, r: 3.3 }], ['path', { d: 'm7.7 7.7 2.5 2.5' }]],
  doc: [['path', { d: 'M3 1.6h4l2 2v6.8H3z' }], ['path', { d: 'M7 1.6v2h2M4.6 6h2.8M4.6 8h2.8' }]],
  reply: [['path', { d: 'M4.6 3 1.8 5.8l2.8 2.8' }], ['path', { d: 'M1.8 5.8h5.4c1.7 0 3 1.3 3 3v.6' }]],
  archive: [['rect', { x: 1.6, y: 2, width: 8.8, height: 2.6, rx: 0.6 }], ['path', { d: 'M2.6 4.6v5.2h6.8V4.6M4.9 6.7h2.2' }]]
}

function Icon({ name, size = 12, className = '' }: { name: Wire; size?: Wire; className?: Wire }) {
  return jsx('svg', {
    className: `fc-sb-ico ${className}`.trim(),
    width: size,
    height: size,
    viewBox: '0 0 12 12',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 1.5,
    strokeLinecap: 'round',
    strokeLinejoin: 'round',
    'aria-hidden': 'true',
    focusable: 'false',
    children: (ICON[name] || []).map(([tag, attrs]: Wire, i: Wire) => jsx(tag, { ...attrs, key: i }))
  })
}

function Seg({ label, items, value, onSelect, fit }: { label: Wire; items: Wire; value: Wire; onSelect: Handler; fit: Wire }) {
  return jsx('div', {
    className: fit ? 'fc-sb-seg fc-sb-seg--fit' : 'fc-sb-seg',
    role: 'group',
    'aria-label': label,
    children: items.map(([v, l]: Wire) =>
      jsx('button', {
        key: v,
        type: 'button',
        'data-value': v,
        'aria-pressed': String(value === v),
        onClick: () => onSelect(v),
        children: l
      })
    )
  })
}

const STATUS_TILES = [['all', 'All', 'All cards in scope'], ['active', 'Active', 'Running, queued and in review'], ['attention', 'Needs action', 'Active blockers and human actions'], ['done', 'Done', 'Cleanly completed']]
const PHASE_OPTIONS = [['all', 'All phases'], ['define', 'Define'], ['design', 'Design'], ['implement', 'Build'], ['verify', 'Verify']]

// Three rows: title + Dashboard · Scope + Phase select · four disjoint status tiles.
function SidebarHeader({ n, scope, setScope, status, setStatus, phase, setPhase }: { n: Wire; scope: Wire; setScope: Handler; status: Wire; setStatus: Handler; phase: Wire; setPhase: Handler }) {
  const stat = ([v, l, tip]: Wire) => {
    const hot = v === 'attention' && !!n && n.attention > 0
    return jsxs('button', {
      key: v,
      type: 'button',
      className: 'fc-sb-stat',
      'data-value': v,
      'aria-pressed': String(status === v),
      'data-hot': hot ? 'true' : undefined,
      title: tip,
      onClick: () => setStatus(status === v ? 'all' : v),
      children: [
        jsx('span', { key: 'n', className: 'fc-sb-stat-n', children: n ? String(n[v]) : '–' }),
        jsx('span', { key: 'l', className: 'fc-sb-stat-l', children: l })
      ]
    })
  }
  return jsxs('div', {
    className: 'fc-sb-head',
    children: [
      jsxs('div', {
        key: 'title',
        className: 'fc-sb-titlebar',
        children: [
          jsx('h2', { key: 'h', className: 'fc-sb-title', children: 'Factonio' }),
          jsx('span', { key: 'sp', className: 'fc-sb-spacer' }),
          jsxs('button', {
            key: 'dash',
            type: 'button',
            className: 'fc-sb-btn',
            'data-action': 'dashboard',
            title: 'Open the Factonio dashboard',
            onClick: () => host.navigate(ROUTE_PATH),
            children: [jsx(Icon, { key: 'i', name: 'dash' }), 'Dashboard']
          })
        ]
      }),
      jsxs('div', {
        key: 'filters',
        className: 'fc-sb-row2 fc-sb-filters',
        children: [
          jsx(Seg, { key: 'scope', label: 'Scope', items: [['thread', 'This thread'], ['all', 'All sessions']], value: scope, onSelect: setScope }),
          jsx('select', {
            key: 'phase',
            className: 'fc-sb-sel',
            'data-filter': 'phase',
            'aria-label': 'Filter by phase',
            title: 'Filter by phase',
            value: phase,
            onChange: (e: Wire) => {
              const v = e?.target?.value
              if (PHASE_FILTERS.includes(v)) setPhase(v)
            },
            children: PHASE_OPTIONS.map(([v, l]) => jsx('option', { key: v, value: v, children: l }))
          })
        ]
      }),
      jsx('div', {
        key: 'stats',
        className: 'fc-sb-stats',
        role: 'group',
        'aria-label': 'Filter by status',
        children: STATUS_TILES.map(stat)
      })
    ]
  })
}

function SidebarEmpty({ icon, title, text, cta, onCta }: { icon: Wire; title: Wire; text: Wire; cta: Wire; onCta: Handler }) {
  return jsxs('div', {
    className: 'fc-sb-empty',
    children: [
      jsx('span', { className: 'fc-sb-empty-ico', children: jsx(Icon, { name: icon, size: 16 }) }),
      jsx('h3', { children: title }),
      jsx('p', { children: text }),
      cta ? jsx('button', { type: 'button', className: 'fc-sb-btn fc-sb-btn--primary', onClick: onCta, children: cta }) : null
    ]
  })
}

function SidebarSkeleton() {
  const one = (w: Wire, i: Wire) => jsxs('div', {
    key: i,
    className: 'fc-sb-skel',
    'aria-hidden': 'true',
    children: [
      jsx('span', { style: { width: `${w}%` } }),
      jsx('span', { style: { width: '90%', height: '3px' } }),
      jsx('span', { style: { width: '70%' } }),
      jsx('span', { style: { width: '45%' } })
    ]
  })
  return [one(62, 0), one(48, 1), one(55, 2), jsx('span', { key: 'sr', className: 'fc-sb-sr', children: 'Loading cards' })]
}

function PrLink({ ctx, pr, className, title, data, children }: { ctx: PluginContext; pr: Wire; className: Wire; title: Wire; data: Wire; children: ReactNode }) {
  const url = safePrUrl(pr)
  if (!url) return null
  return jsx('a', {
    ...data,
    className,
    href: url,
    target: '_blank',
    rel: 'noopener noreferrer',
    title,
    'data-action': 'open-pr',
    onClick: (e: Wire) => {
      e?.stopPropagation?.()
      e?.preventDefault?.()
      openExternalUrl(ctx, url)
    },
    children
  })
}

function panelRows(c: Wire, panel: Wire, row: Wire) {
  const lane = panel.lanes.find((l: Wire) => l.cardId === c.id)
  const peers = panel.lanes.filter((l: Wire) => l.cardId !== c.id)
  const mixed = mixedPhases(panel.lanes)
  const pos = lane ? panel.lanes.indexOf(lane) + 1 : null
  return [
    ...row('panel', 'Panel', [
      jsx('span', { key: 'id', className: 'fc-sb-mono', children: panel.id }),
      jsx('span', { key: 'c', className: 'fc-sb-tag', 'data-tone': PANEL_TONE[panel.consensus], title: panel.reason || undefined, children: panel.consensus })
    ]),
    ...(lane
      ? row('vendor', 'Vendor', [
          jsx(VendorChip, { key: 'v', lane, mixed }),
          jsx('span', { key: 'n', className: 'fc-sb-lane', children: `lane ${pos}/${panel.lanes.length}` })
        ])
      : []),
    ...(peers.length ? row('peers', 'Peers', peers.map((l: Wire) => jsx(VendorChip, { key: l.cardId, lane: l, mixed }))) : []),
    ...(panel.reason ? row('missing', 'Missing', panel.reason, { className: 'fc-sb-mono' }) : [])
  ]
}

function modeRows(mode: Wire, row: Wire, onReport: Handler) {
  if (!mode?.kind) return []
  const out = row('mode', 'Mode', BADGED_MODES.has(mode.kind)
    ? [
        jsx(ModePill, { key: 'p', mode }),
        mode.readOnly ? jsx('span', { key: 'ro', className: 'fc-sb-tag', 'data-tone': 'warn', children: 'read-only' }) : null
      ]
    : [
        jsx('span', { key: 'k', className: 'fc-sb-mono', children: mode.kind }),
        mode.readOnly ? jsx('span', { key: 'ro', className: 'fc-sb-tag', 'data-tone': 'warn', children: 'read-only' }) : null
      ])
  if (mode.kind !== 'investigate') return out
  return [
    ...out,
    ...row('report', 'Report', [
      jsx('span', { key: 's', className: 'fc-sb-tag', 'data-tone': mode.reportExists ? 'pass' : undefined, children: mode.reportExists ? 'ready' : 'pending' }),
      mode.reportExists && onReport
        ? jsx('button', {
            key: 'n',
            type: 'button',
            className: 'fc-sb-linkbtn fc-sb-mono',
            'data-action': 'open-report',
            'aria-haspopup': 'dialog',
            title: 'Open investigation.md (read-only)',
            onClick: (e: Wire) => { e?.stopPropagation?.(); onReport() },
            children: 'investigation.md'
          })
        : mode.reportName ? jsx('span', { key: 'n', className: 'fc-sb-mono', title: mode.reportName, children: mode.reportName }) : null
    ])
  ]
}

function arenaRows(c: Wire, arena: Wire, row: Wire) {
  const id = barrierStr(c.arena_id)
  if (!id || (c.arena_role !== 'candidate' && c.arena_role !== 'judge')) return []
  const target = arena?.target || barrierStr(c.arena_target)
  const st = arena && !arena.legacy ? arenaStatusInfo(arena) : null
  const slot = barrierStr(c.arena_slot)
  const out = [
    ...row('arena', 'Arena', [
      jsx('span', { key: 'id', className: 'fc-sb-mono', title: id, children: id }),
      target ? jsx('span', { key: 't', className: 'fc-sb-arena-target', title: 'Arena target', children: target }) : null,
      st ? jsx('span', { key: 's', className: 'fc-sb-tag', 'data-tone': st.tone, title: st.title, children: st.label }) : null
    ]),
    ...row('role', 'Role', c.arena_role === 'judge' ? 'judge' : `candidate${slot ? ` · ${slot}` : ''}`, { className: 'fc-sb-mono' })
  ]
  if (!arena || arena.legacy) return out
  return [
    ...out,
    ...(arena.candidates.length ? row('candidates', 'Candidates', arena.candidates.map((x: Wire, i: Wire) => jsx(ArenaCandidateChip, { key: x.task_id || `c${i}`, cand: x }))) : []),
    ...row('judge', 'Judge', jsx(ArenaJudgeChip, { judge: arena.judge }))
  ]
}

function localTargetRows(c: Wire, publish: Wire, row: Wire) {
  const t = c.local_target
  if (!t || typeof t !== 'object' || c.phase === 'verify-diff' || c.phase === 'verify-blackbox') return []
  const branch = barrierStr(t.branch)
  if (!branch) return []
  const base = barrierStr(t.base_branch)
  const sha = barrierStr(String(t.head_sha ?? ''))
  const v = publish?.verification
  return [
    ...row('branch', 'Branch', `${branch}${base ? ` → ${base}` : ''}`, { className: 'fc-sb-mono' }),
    ...(sha ? row('head', 'Head', jsx('span', { className: 'fc-sb-mono', title: sha, children: sha.slice(0, 7) })) : []),
    ...row('verify', 'Verify', v ? jsx('span', { className: 'fc-sb-tag', 'data-tone': v.verified ? 'pass' : undefined, title: v.reason || undefined, children: v.label }) : 'unknown'),
    ...row('pr', 'PR', 'local only', { className: 'fc-sb-mono' })
  ]
}

function CardDrawer({ ctx, card: c, id, trail, panel, mode, arena, publish, onReport }: { ctx: PluginContext; card: Wire; id: Wire; trail: Wire; panel: Wire; mode: Wire; arena: Wire; publish: Wire; onReport: Handler }) {
  const rework = c.phase === 'implement' && c.runs > 1
  const tone = verdictTone(c.verdict)
  const row = (k: Wire, label: Wire, value: Wire, extra?: Wire) => [
    jsx('dt', { key: `${k}-t`, className: extra?.full ? 'fc-sb-full' : undefined, children: label }),
    jsx('dd', { key: `${k}-d`, 'data-field': k, className: extra?.className, children: value })
  ]
  return jsxs('dl', {
    className: 'fc-sb-drawer',
    id,
    // Clicks inside the drawer never toggle the card, so its text stays selectable.
    onClick: (e: Wire) => e?.stopPropagation?.(),
    children: [
      ...modeRows(mode, row, onReport),
      ...row('model', 'Model', cardText(formatPhaseModelLabel(c), '—'), { className: 'fc-sb-mono' }),
      ...localTargetRows(c, publish, row),
      ...arenaRows(c, arena, row),
      ...(panel ? panelRows(c, panel, row) : []),
      ...row('runs', 'Runs', [
        jsx('span', { key: 'n', className: 'fc-sb-mono', children: String(c.runs ?? 1) }),
        rework ? jsx('span', { key: 'rw', className: 'fc-sb-tag', 'data-tone': 'warn', children: `Rework · ${c.runs} runs` }) : null
      ]),
      ...row('active', 'Active', fmtDur(c.active_duration_seconds), { className: 'fc-sb-mono' }),
      ...row('wall', 'Wall', fmtDur(c.elapsed_seconds), { className: 'fc-sb-mono' }),
      ...row('created', 'Created', fmtTime(c.created_at), { className: 'fc-sb-mono' }),
      ...row('started', 'Started', fmtTime(c.started_at), { className: 'fc-sb-mono' }),
      ...row('completed', 'Completed', fmtTime(c.completed_at), { className: 'fc-sb-mono' }),
      ...(Array.isArray(c.parents) && c.parents.length
        ? row('parents', 'Parents', c.parents.map((p: Wire) => jsx('span', { key: p, className: 'fc-sb-chip', children: cardText(p, '—') })))
        : []),
      ...(c.verdict ? row('verdict', 'Verdict', jsx('span', { className: 'fc-sb-tag', 'data-tone': tone || undefined, children: cardText(c.verdict) })) : []),
      ...(c.last_outcome ? row('outcome', 'Outcome', cardText(String(c.last_outcome).replace(/_/g, ' ')), { className: 'fc-sb-mono' }) : []),
      ...row('card-id', 'Card ID', [
        jsx('span', { key: 'id', className: 'fc-sb-mono', children: c.id }),
        jsxs('button', {
          key: 'copy',
          type: 'button',
          className: 'fc-sb-idbtn',
          'data-action': 'copy-id',
          'aria-label': `Copy card ID ${c.id}`,
          title: 'Copy card ID',
          onClick: (e: Wire) => {
            e?.stopPropagation?.()
            return copyCardId(ctx, c.id)
          },
          children: [jsx(Icon, { key: 'i', name: 'copy', size: 11 }), 'Copy']
        })
      ]),
      ...CardDecisions({ card: c, trail }),
      ...(c.summary ? row('summary', 'Worker summary', cardText(c.summary), { full: true, className: 'fc-sb-full fc-sb-summary' }) : [])
    ]
  })
}

// `arena:<vendor>` / `arena:judge` tag for arena candidate and judge cards.
function cardArenaTag(c: Wire) {
  const id = barrierStr(c.arena_id)
  if (!id) return null
  if (c.arena_role === 'judge') return { text: 'arena:judge', title: 'Arena judge' }
  if (c.arena_role !== 'candidate') return null
  const slot = barrierStr(c.arena_slot)
  return { text: `arena:${barrierStr(c.arena_vendor) || 'unknown'}`, title: `Arena candidate${slot ? ` ${slot}` : ''}` }
}

// Amber (`warn`) marks cards a human must answer or look at (needs_input, triage,
// inconclusive); red (`bad`) is reserved for rejects and hard blocks.
function cardAttn(c: Wire, attn: Wire, rej: Wire) {
  if (!attn) return 'false'
  if (rej || (c.status === 'blocked' && !needsInput(c))) return 'bad'
  return 'warn'
}

function CardRow({ ctx, card: c, wsCards, open, onToggle, trail, panel, mode, arena, publish, design, human, round, calmRunning = false, hidePhaseTag = false, titleOverride = null, onPublish, onReport }: { ctx: PluginContext; card: Wire; wsCards: Wire; open: Wire; onToggle: Handler; trail: Wire; panel: Wire; mode: Wire; arena: Wire; publish: Wire; design: Wire; human: Wire; round: Wire; calmRunning?: Wire; hidePhaseTag?: Wire; titleOverride?: Wire; onPublish: Handler | null; onReport: Handler }) {
  const rej = isUnresolvedReject(c, wsCards)
  const inc = !rej && isUnresolvedInconclusive(c, wsCards)
  const attn = isAttention(c, wsCards)
  const ask = needsInput(c)
  const tone = verdictTone(c.verdict)
  const rework = c.phase === 'implement' && c.runs > 1
  const dur = c.active_duration_seconds ?? c.elapsed_seconds
  const drawerId = `fc-sb-card-${domSafe(c.id)}`
  const title = titleOverride || cardTitle(c)
  const verdict = c.verdict ? barrierStr(String(c.verdict)) : null
  const vendor = c.panel_vendor ? barrierStr(String(c.panel_vendor)) : null
  const pr = c.pr && !mentionsHoldout(c.pr) ? c.pr : null
  const callouts = cardCallouts(c, wsCards)
  const dotStatus = ask ? 'needs_input' : rej ? 'reject' : inc ? 'inconclusive' : c.status
  const repoName = pr?.repo ? String(pr.repo).split('/').pop() : ''
  const arenaTag = cardArenaTag(c)
  return jsxs('article', {
    className: 'fc-sb-card',
    'data-id': c.id,
    'data-open': String(open),
    'data-attn': cardAttn(c, attn, rej),
    'data-human': human ? 'true' : undefined,
    'data-round': round ? String(round) : undefined,
    // Escape inside an open card closes its drawer.
    onKeyDown: (e: Wire) => {
      if (e?.key === 'Escape' && open) {
        e.stopPropagation?.()
        onToggle()
      }
    },
    // Mouse convenience: click anywhere outside the drawer/footer toggles; the
    // footer chevron button is the keyboard-accessible toggle.
    onClick: () => {
      const sel = globalThis.getSelection?.()
      if (sel && String(sel.toString?.() || '')) return
      onToggle()
    },
    children: [
      jsxs('div', {
        className: 'fc-sb-card-top',
        children: [
          jsx('span', { className: 'fc-sb-dot', 'data-status': dotStatus, 'data-calm': calmRunning && dotStatus === 'running' ? 'true' : undefined, role: 'img', 'aria-label': `Status: ${ask ? 'needs input' : rej ? 'rejected' : inc ? 'inconclusive' : c.status}` }),
          hidePhaseTag ? null : jsx('span', { className: 'fc-sb-tag', 'data-phase': barrierStr(c.phase) || undefined, children: PHASE_LABEL[c.phase] || barrierStr(c.phase) || 'other' }),
          arenaTag
            ? jsx('span', { className: 'fc-sb-vendor fc-sb-arena-tag', 'data-arena-role': c.arena_role, title: arenaTag.title, children: arenaTag.text })
            : vendor ? jsx('span', { className: 'fc-sb-vendor', 'data-panel-vendor': vendor, title: 'Panel lane vendor', children: vendor }) : null,
          verdict ? jsx('span', { className: 'fc-sb-tag', 'data-tone': tone || undefined, 'data-verdict': verdict, children: verdict }) : null,
          round > 0 ? jsx('span', { className: 'fc-sb-tag fc-sb-fixtag', 'data-tone': 'warn', title: `Retry ${round}`, children: `Retry ${round}` }) : null,
          rework && !open ? jsx('span', { className: 'fc-sb-tag', 'data-tone': 'warn', title: `${c.runs} runs`, children: 'rework' }) : null,
          jsx('span', { className: 'fc-sb-dur', title: `Active ${fmtDur(c.active_duration_seconds)} · Wall ${fmtDur(c.elapsed_seconds)}`, children: fmtDur(dur) })
        ]
      }),
      jsx('h4', { className: 'fc-sb-card-title', title: barrierStr(c.title) || title, children: title }),
      ...callouts.map((co, i) => jsxs('div', {
        key: `co-${i}`,
        className: 'fc-sb-callout',
        'data-tone': co.tone,
        'data-kind': co.kind,
        role: 'note',
        children: [
          jsx(Icon, { name: co.tone === 'warn' ? 'queued' : 'attention' }),
          jsxs('span', { className: 'fc-sb-callout-body', children: [jsx('span', { className: 'fc-sb-kind', children: co.kind }), co.text] })
        ]
      })),
      design ? jsx(DesignApproval, { key: `design:${c.id}`, ctx, card: c, state: design }) : null,
      open ? jsx(CardDrawer, { key: 'drawer', ctx, card: c, id: drawerId, trail, panel, mode, arena, publish, onReport }) : null,
      jsxs('div', {
        className: 'fc-sb-card-foot',
        children: [
          publish?.eligible && onPublish
            ? jsxs('button', {
                key: 'pub',
                type: 'button',
                className: 'fc-sb-btn fc-sb-btn--primary fc-sb-pub',
                'data-action': 'publish-pr',
                'aria-haspopup': 'dialog',
                title: `Publish ${publish.target.branch} at ${shortSha(publish.target.head_sha)}`,
                onClick: (e: Wire) => {
                  e?.stopPropagation?.()
                  onPublish(c, publish)
                },
                children: [jsx(Icon, { key: 'i', name: 'up', size: 11 }), 'Publish PR']
              })
            : null,
          publish?.eligible && onPublish
            ? jsx('span', { key: 'pubnote', className: 'fc-sb-pub-note', children: publish.verification?.mode === 'panel' ? 'panel passed' : 'both checks passed' })
            : null,
          jsx(PrLink, {
            ctx,
            pr,
            className: 'fc-sb-pr',
            title: pr ? `Open ${pr.repo}#${pr.number}` : '',
            children: [`${repoName}#${pr?.number ?? ''}`, jsx(Icon, { key: 'ext', name: 'ext', size: 10 })]
          }),
          ask
            ? jsxs('button', {
                key: 'reply',
                type: 'button',
                className: 'fc-sb-btn fc-sb-btn--warn',
                'data-action': 'reply-in-chat',
                title: 'Prefill a reply in the chat composer (you review and send it)',
                onClick: (e: Wire) => {
                  e?.stopPropagation?.()
                  return replyInChat(ctx, c)
                },
                children: [jsx(Icon, { key: 'i', name: 'reply', size: 11 }), 'Reply in chat']
              })
            : null,
          jsx('button', {
            type: 'button',
            className: 'fc-sb-iconbtn',
            'data-action': 'toggle-card',
            'aria-expanded': String(open),
            'aria-controls': drawerId,
            'aria-label': `${open ? 'Hide' : 'Show'} details for ${title}`,
            onClick: (e: Wire) => {
              e?.stopPropagation?.()
              onToggle()
            },
            children: jsx(Icon, { name: 'chev', className: 'fc-sb-chev' })
          })
        ]
      })
    ]
  })
}

// --- Sidebar IA v2 shell: Initiative header, framing strip, delivery units ----------------
// Thin renderers over partitionWorkstreamUnits / computeUnitFlow. All paint comes from
// `.fc-sb-*` classes (host tokens only); icons are inline stroke SVG, never glyphs.
const SB_ICON: Readonly<Record<string, string>> = {
  check: 'M2.5 6.2 5 8.5 9.5 3.5',
  x: 'M3 3l6 6M9 3l-6 6',
  loop: 'M9.7 6.6A3.8 3.8 0 1 1 8.6 3.3M9.2 1.4v2.3H6.9',
  dash: 'M3.5 6h5',
  ring: 'M6 2.4a3.6 3.6 0 1 1 0 7.2a3.6 3.6 0 1 1 0-7.2',
  bolt: 'M6.8 1.5 3.2 6.8h2.6L5.2 10.5 8.8 5.2H6.2z',
  publish: 'M6 9.5V3M3.3 5.6 6 2.9l2.7 2.7M2.5 10h7',
  shield: 'M6 1.3 2.2 2.8v3c0 2.5 1.7 4.1 3.8 4.9 2.1-.8 3.8-2.4 3.8-4.9v-3z',
  // git-merge: two commits, the trunk and the merge curve.
  merge: 'M3 10.5V4.5a4.5 4.5 0 0 0 4.5 4.5M4.5 3a1.5 1.5 0 1 1-3 0a1.5 1.5 0 1 1 3 0M10.5 9a1.5 1.5 0 1 1-3 0a1.5 1.5 0 1 1 3 0'
}
function SbIcon({ name, className = '', label }: { name: Wire; className?: Wire; label: Wire }) {
  return jsx('svg', {
    className: `fc-sb-i ${className}`.trim(),
    viewBox: '0 0 12 12',
    'data-icon': name,
    'aria-hidden': label ? undefined : 'true',
    'aria-label': label || undefined,
    role: label ? 'img' : undefined,
    focusable: 'false',
    children: jsx('path', { d: SB_ICON[name] })
  })
}
const LoopIcon = () => jsx(SbIcon, { name: 'loop' })
const Spinner = () => jsx('span', { className: 'fc-sb-spin', 'aria-hidden': 'true' })
const sep = (k: Wire) => jsx('span', { className: 'fc-sb-sep', 'aria-hidden': 'true', children: '·' }, k)

// Fix-round counts live only in the flow chart's loop pill and the round history, never on chips.
function PrChip({ ctx, pr }: { ctx: PluginContext; pr: Wire }) {
  const children = [
    pr.state === 'running' ? jsx(Spinner, {}, 's') : null,
    jsx('span', { children: `#${pr.number}` }, 'n'),
    pr.state === 'merged' ? jsx(SbIcon, { name: 'merge', label: 'merged' }, 'ok') : null,
    pr.state === 'reject' ? jsx(SbIcon, { name: 'x', label: 'rejected' }, 'x') : null
  ]
  const data = { 'data-state': pr.state, 'data-pr': String(pr.number) }
  const title = `PR #${pr.number} · ${pr.words}`
  if (pr.url) return jsx(PrLink, { ctx, pr: { url: pr.url }, className: 'fc-sb-prchip', title, data, children })
  return jsx('span', { className: 'fc-sb-prchip', title, ...data, children })
}

// Vertical Delivery Unit pipeline (`.fc-vf`): Build → Automated Checks [Harness · Formal Check · CI] →
// Code Check | Behavior Check → Merge Gate / Publish / Merged, with a left-gutter Retry rail. A CSS grid
// capped at 420px; connectors are CSS strokes and triangles, so nothing scales with the pane width.
const VF_WORD: Readonly<Record<string, string>> = { done: 'passed', running: 'running', queued: 'queued', pending: 'queued', held: 'held', fast: 'Covered by Harness', attention: 'rejected', needs_input: 'inconclusive' }
const VF_ICON: Readonly<Record<string, string>> = { done: 'check', queued: 'ring', pending: 'ring', held: 'dash', fast: 'bolt', attention: 'x', needs_input: 'ring' }
const BUILD_WORD: Readonly<Record<string, string>> = { done: 'done', running: 'running', attention: 'blocked', needs_input: 'waiting for your reply', queued: 'queued', pending: 'queued' }
const CK_WORD: Readonly<Record<string, string>> = { pass: 'passed', fail: 'blocked', pending: 'waiting on CI', skipped: 'skipped' }
const CK_ICON: Readonly<Record<string, string>> = { pass: 'check', fast: 'bolt', fail: 'x', pending: 'ring', skipped: 'dash' }
const CK_SR: Readonly<Record<string, string>> = { pass: 'passed', fast: 'passed, fast-path', fail: 'failed', pending: 'waiting', skipped: 'skipped' }
const CK_SHIELD_MARK: Readonly<Record<string, string>> = { pass: 'M4.2 6.1 5.5 7.4 7.9 4.8', fail: 'M4.6 4.6l2.8 2.8M7.4 4.6 4.6 7.4', pending: 'M6 4.2V6.3l1.3.8', skipped: 'M4.4 6h3.2', fast: 'M6.4 3.6 4.6 6.3h1.6L5.6 8.4l1.8-2.7H5.8z' }
const vfNodeIcon = (state: Wire) => (state === 'running' ? jsx('span', { className: 'fc-vf-spin', 'aria-hidden': 'true' }) : jsx(SbIcon, { name: VF_ICON[state] || 'check' }))
function gateNodeView(gate: Wire) {
  if (gate.state === 'merged') return { label: 'Merged', icon: 'merge', sub: null }
  if (gate.state === 'ready') return { label: gate.label, icon: 'publish', sub: 'ready' }
  return { label: gate.label, icon: 'ring', sub: 'waiting' }
}
function flowAria(flow: Wire, checks: Wire) {
  const ck = checks ? (checks.fastPath ? 'passed, fast-path' : CK_WORD[checks.status]) : null
  const g = gateNodeView(flow.gate)
  const r = flow.retry
  return [
    `Pipeline: Build ${BUILD_WORD[flow.impl] || flow.impl}`,
    ck ? `Automated Checks ${ck}` : null,
    `Code Check ${VF_WORD[flow.diff] || flow.diff}`,
    `Behavior Check ${VF_WORD[flow.bb] || flow.bb}`,
    g.sub ? `${g.label} ${g.sub}` : g.label,
    r ? `Retry ${r.n}${r.max ? ` of ${r.max}` : ''}` : null
  ].filter(Boolean).join('; ')
}
function AiNode({ node, label, state }: { node: Wire; label: Wire; state: Wire }) {
  return jsxs('div', {
    className: 'fc-vf-node',
    'data-node': node,
    'data-state': state,
    children: [jsxs('span', { className: 'fc-vf-l', children: [vfNodeIcon(state), label] }, 'l'), jsx('span', { className: 'fc-vf-sub', children: VF_WORD[state] || state }, 's')]
  })
}
function CheckRow({ name, label, check, value }: { name: Wire; label: Wire; check: Wire; value: Wire }) {
  return jsxs('li', {
    className: 'fc-vf-ck',
    'data-check': name,
    'data-state': check.state,
    children: [jsx(SbIcon, { name: CK_ICON[check.state] || 'dash' }, 'i'), jsx('span', { className: 't', children: label }, 't'), jsx('span', { className: 'v', children: value }, 'v'), jsx('span', { className: 'fc-sr', children: `: ${CK_SR[check.state] || check.state}` }, 'sr')]
  })
}
function AutomatedChecks({ checks: c }: { checks: Wire }) {
  const word = c.fastPath ? [jsx(SbIcon, { name: 'bolt' }, 'b'), 'fast-path'] : CK_WORD[c.status]
  const ciWord = ({ pass: 'pass', fail: 'fail', pending: 'waiting' } as Readonly<Record<string, string>>)[c.ci.state]
  const ciVal = c.ci.state === 'skipped' ? 'skipped' : `${ciWord}${c.ci.n ? ` ${c.ci.n}` : ''}`
  const hVal = c.harness.state === 'skipped' ? 'skipped' : c.harness.n || (c.harness.state === 'fast' ? 'pass' : c.harness.state)
  const shield = jsxs('svg', { className: 'fc-vf-ck-ico', viewBox: '0 0 12 12', 'aria-hidden': 'true', focusable: 'false', children: [jsx('path', { d: SB_ICON.shield }, 's'), jsx('path', { d: CK_SHIELD_MARK[c.fastPath ? 'fast' : c.status] }, 'm')] })
  return jsxs('div', {
    className: 'fc-vf-checks',
    'data-status': c.status,
    'data-fast': c.fastPath ? 'true' : undefined,
    children: [
      jsxs('div', { className: 'fc-vf-ck-head', children: [shield, jsx('span', { className: 'fc-vf-ck-k', children: 'Automated Checks' }, 'k'), jsx('span', { className: 'fc-vf-ck-word', children: word }, 'w')] }, 'h'),
      jsxs('ul', {
        className: 'fc-vf-ck-list',
        'aria-label': 'Automated Checks',
        children: [
          jsx(CheckRow, { name: 'harness', label: 'Harness', check: c.harness, value: hVal }, 'h'),
          jsx(CheckRow, { name: 'formal', label: 'Formal Check', check: c.formal, value: c.formal.state }, 'f'),
          jsx(CheckRow, { name: 'ci', label: 'CI', check: c.ci, value: ciVal }, 'c')
        ]
      }, 'l'),
      c.lead ? jsxs('p', { className: 'fc-vf-why', role: c.blocked ? 'status' : undefined, children: [jsx('b', { children: c.lead }, 'b'), c.reason ? ` · ${c.reason}` : null] }, 'y') : null
    ]
  })
}
function RetryRail({ retry: r }: { retry: Wire }) {
  const by = r.from === 'checks' ? 'Automated Checks' : 'Code Check or Behavior Check'
  return [
    jsxs('div', { className: 'fc-vf-rail', 'data-from': r.from, 'aria-hidden': 'true', children: [jsx('svg', { viewBox: '0 0 10 100', preserveAspectRatio: 'none', focusable: 'false', children: jsx('path', { d: 'M10 0H5Q0 0 0 6V94Q0 100 5 100H10' }) }, 's'), jsx('span', { className: 'fc-vf-rhead' }, 'h')] }, 'rail'),
    jsxs('span', { className: 'fc-vf-pill', title: `Retry ${r.n}${r.max ? ` of ${r.max}` : ''} · sent back by ${by}`, children: [jsx(LoopIcon, {}, 'i'), `Retry ${r.n}${r.max ? `/${r.max}` : ''}`] }, 'pill')
  ]
}
const VF_LINK = jsx('div', { className: 'fc-vf-link', 'aria-hidden': 'true', children: jsx('span', { className: 'fc-vf-head' }) }, 'link')
const VF_FORK = jsxs('div', { className: 'fc-vf-fork', 'aria-hidden': 'true', children: [jsx('span', { className: 'fc-vf-bar' }, 'b'), jsx('span', { className: 'fc-vf-head' }, 'h1'), jsx('span', { className: 'fc-vf-head' }, 'h2')] }, 'fork')
const VF_JOIN = jsxs('div', { className: 'fc-vf-join', 'aria-hidden': 'true', children: [jsx('span', { className: 'fc-vf-bar' }, 'b'), jsx('span', { className: 'fc-vf-head' }, 'h')] }, 'join')
function UnitPipeline({ flow, checks }: { flow: Wire; checks: Wire }) {
  const ck = checks && flow.checks ? checks : null
  const r = flow.retry
  const g = gateNodeView(flow.gate)
  const held = ck?.blocked && (flow.diff === 'held' || flow.bb === 'held') ? ck.status : undefined
  return jsxs('div', {
    className: 'fc-vf',
    role: 'group',
    'data-retry': r ? r.state : undefined,
    'data-held': held,
    'aria-label': flowAria(flow, ck),
    children: [
      ...(r ? RetryRail({ retry: r }) : []),
      jsx('div', { className: 'fc-vf-node', 'data-node': 'build', 'data-state': flow.impl, children: jsxs('span', { className: 'fc-vf-l', children: [vfNodeIcon(flow.impl), 'Build'] }) }, 'build'),
      VF_LINK,
      ck ? jsx(AutomatedChecks, { checks: ck }, 'checks') : null,
      VF_FORK,
      jsxs('div', { className: 'fc-vf-ai', children: [jsx(AiNode, { node: 'code', label: 'Code Check', state: flow.diff }, 'code'), jsx(AiNode, { node: 'behavior', label: 'Behavior Check', state: flow.bb }, 'behavior')] }, 'ai'),
      VF_JOIN,
      jsxs('div', { className: 'fc-vf-node', 'data-node': 'gate', 'data-state': flow.gate.state, children: [jsxs('span', { className: 'fc-vf-l', children: [jsx(SbIcon, { name: g.icon }, 'i'), g.label] }, 'l'), g.sub ? jsx('span', { className: 'fc-vf-sub', children: g.sub }, 's') : null] }, 'gate')
    ]
  })
}

const FRAME_LINK = jsxs('svg', { className: 'fc-sb-link', viewBox: '0 0 22 8', preserveAspectRatio: 'none', 'aria-hidden': 'true', children: [jsx('path', { d: 'M0 4H18' }, 'l'), jsx('path', { className: 'h', d: 'M17 1 22 4 17 7Z' }, 'h')] })
function FrameStep({ label, state }: { label: Wire; state: Wire }) {
  let lead = null
  if (state === 'done') lead = jsx(SbIcon, { name: 'check' })
  else if (state === 'running') lead = jsx(Spinner, {})
  else if (state === 'awaiting') lead = jsx('span', { className: 'fc-sb-adot', 'aria-hidden': 'true' })
  else if (state === 'attention') lead = jsx(SbIcon, { name: 'x' })
  const word = state === 'awaiting' ? ' awaiting' : ''
  return jsxs('span', {
    className: 'fc-sb-step',
    'data-state': state,
    title: `${label}: ${STEP_WORD[state] || state}`,
    children: [lead, label + word, state === 'skipped' ? jsx('em', { children: ' skipped' }, 'e') : null]
  })
}

const HIST_KIND: Readonly<Record<string, string>> = { implement: 'BUILD', 'verify-diff': 'CODE', 'verify-blackbox': 'BEHAVIOR' }
const HIST_NAME: Readonly<Record<string, string>> = { implement: 'Build', 'verify-diff': 'Code Check', 'verify-blackbox': 'Behavior Check' }
function HistRow({ card: c, unitCards, onOpen }: { card: Wire; unitCards: Wire; onOpen: Handler }) {
  const sup = isSupersededVerdict(c, unitCards)
  const tone = verdictTone(c.verdict)
  // A title the barrier withholds falls back to the phase name, never to an empty row.
  const title = barrierStr(stripTag(c.title)) || HIST_NAME[c.phase] || 'Card'
  const verdict = c.verdict ? barrierStr(String(c.verdict)) : null
  return jsx('li', {
    className: 'fc-sb-hrow',
    'data-id': c.id,
    'data-superseded': sup ? 'true' : undefined,
    children: jsxs('button', {
      type: 'button',
      className: 'fc-sb-hrow-btn',
      'data-action': 'open-history-card',
      'aria-expanded': 'false',
      'aria-label': `${HIST_KIND[c.phase] || barrierStr(c.phase) || 'CARD'} · ${title}${verdict ? ` · ${verdict}` : ''}${sup ? ' · superseded' : ''}. Show details`,
      title,
      onClick: (e: Wire) => { e?.stopPropagation?.(); onOpen() },
      children: [
        sup ? jsx(SbIcon, { name: 'x', className: 'fc-sb-i--sup' }, 'i') : jsx('span', { className: 'fc-sb-dot', 'data-status': c.status }, 'i'),
        jsx('span', { className: 'fc-sb-k', children: HIST_KIND[c.phase] || 'CARD' }, 'k'),
        verdict ? jsx('span', { className: 'fc-sb-tag', 'data-tone': tone === 'warn' ? 'warn' : tone || undefined, children: verdict }, 'v') : null,
        jsx('span', { className: 't', children: title }, 't'),
        jsx('span', { className: 'fc-sb-dur', children: fmtDur(c.active_duration_seconds ?? c.elapsed_seconds) }, 'd')
      ]
    })
  })
}

function RoundHistoryGroup({ wsKey, unit, cards, open, onToggle, renderCard, cardOpen }: { wsKey: Wire; unit: Wire; cards: Wire; open: Wire; onToggle: Handler; renderCard: Wire; cardOpen: Wire }) {
  const listId = `fc-sb-hist-${domToken(wsKey)}-${domToken(unit.key)}`
  const ids = new Set(cards.map((c: Wire) => c.id))
  const last = unit.rounds.length - 1
  const groups = unit.rounds.map((r: Wire) => ({ r, cs: r.cards.filter((c: Wire) => ids.has(c.id)) })).filter((g: Wire) => g.cs.length)
  const what = unit.fixRounds ? plural(unit.fixRounds, 'retry', 'retries') : 'first pass'
  return jsxs('div', {
    className: 'fc-sb-hist',
    'data-open': String(open),
    children: [
      jsxs('button', {
        type: 'button',
        className: 'fc-sb-hist-toggle',
        'data-action': 'toggle-history',
        'aria-expanded': String(open),
        'aria-controls': listId,
        onClick: (e: Wire) => { e?.stopPropagation?.(); onToggle() },
        children: [jsx(Icon, { name: 'chev', className: 'fc-sb-chev' }, 'c'), `Round history · ${what}`]
      }, 't'),
      open
        ? jsx('div', {
            className: 'fc-sb-hist-list',
            id: listId,
            children: groups.map(({ r, cs }: { r: Wire; cs: Wire }) => jsxs('div', {
              className: 'fc-sb-rgroup',
              'data-round': String(r.index),
              children: [
                jsx('h4', { children: r.index === last && unit.fixRounds ? `${r.label} · current` : r.label }, 'h'),
                jsx('ol', { children: cs.map((c: Wire) => (cardOpen[c.id] ? jsx('li', { className: 'fc-sb-hcard', children: renderCard(c, r.index) }, c.id) : jsx(HistRow, { card: c, unitCards: unit.cards, onOpen: () => renderCard.toggle(c.id) }, c.id))) }, 'o')
              ]
            }, `r${r.index}`))
          }, 'l')
        : null
    ]
  })
}

const flowHasRunningNode = (flow: Wire) => !!flow && ['impl', 'diff', 'bb'].some(k => flow[k] === 'running')
// An expanded running unit shows a calm dot: its flow chart's active node is the one live spinner.
function unitStatusIcon(unit: Wire, open = false) {
  if (unit.state === 'running') return open && flowHasRunningNode(unit.flow) ? jsx('span', { className: 'fc-sb-rdot', 'aria-hidden': 'true' }) : jsx(Spinner, {})
  if (unit.state === 'merged') return jsx(SbIcon, { name: 'merge', className: 'fc-sb-i--ok' })
  if (unit.state === 'done') return jsx(SbIcon, { name: 'check', className: 'fc-sb-i--ok' })
  if (unit.state === 'attention') return jsx(SbIcon, { name: 'x', className: 'fc-sb-i--bad' })
  if (unit.state === 'needs_input') return jsx('span', { className: 'fc-sb-adot', 'aria-hidden': 'true' })
  if (unit.state === 'human') return jsx('span', { className: 'fc-sb-idot', 'aria-hidden': 'true' })
  return null
}
function unitRef(unit: Wire) {
  if (unit.kind === 'pr') return jsx('span', { className: 'fc-sb-unit-ref', children: `#${unit.number}` })
  const text = unit.kind === 'local' ? unit.branch : unit.kind === 'card' ? 'pre-PR' : 'unlinked'
  return jsx('span', { className: 'fc-sb-branch', title: text, children: text })
}
function unitAria(unit: Wire) {
  const ref = unit.kind === 'pr' ? `PR #${unit.number}` : unit.kind === 'local' ? `Local branch ${unit.branch}` : unit.kind === 'card' ? 'Pre-PR unit' : 'Unlinked verification'
  const loop = unit.fixRounds ? `, Retry ${unit.fixRounds}${unit.maxFixRounds ? ` of ${unit.maxFixRounds}` : ''}` : ''
  return `${ref}, ${unit.title || 'untitled'}, ${unit.word}${loop}`
}

function DeliveryUnit({ wsKey, unit, ui, open, onToggle, histOpen, onHist, renderCard, isHuman, panel, arena }: { wsKey: Wire; unit: Wire; ui: Wire; open: Wire; onToggle: Handler; histOpen: Wire; onHist: Handler; renderCard: Wire; isHuman: Wire; panel: Wire; arena: Wire }) {
  const bodyId = `fc-sb-unit-${domToken(wsKey)}-${domToken(unit.key)}`
  const vis = new Set(unit.visible)
  const curIdx = unit.rounds.length - 1
  const roundOf = new Map(unit.rounds.flatMap((r: Wire) => r.cards.map((c: Wire) => [c.id, r.index])))
  // Spotlight holds only the current round's open work; earlier rounds, finished or not, fold into history.
  const current = new Set(unit.rounds[curIdx]?.cards || [])
  const spot = unit.cards.filter((c: Wire) => vis.has(c) && current.has(c) && (statusBucket(c, ui.wsCards) !== 'done' || isHuman(c)))
  const spotIds = new Set(spot.map((c: Wire) => c.id))
  const hist = unit.cards.filter((c: Wire) => vis.has(c) && !spotIds.has(c.id))
  const showPanel = panel && panel.lanes.some((l: Wire) => unit.rounds[curIdx]?.cards.some((c: Wire) => c.id === l.cardId))
  const head = jsxs('button', {
    type: 'button',
    className: 'fc-sb-unit-head',
    'data-action': 'toggle-unit',
    'aria-expanded': String(open),
    'aria-controls': bodyId,
    'aria-label': unitAria(unit),
    title: unitAria(unit),
    onClick: onToggle,
    children: [
      jsx(Icon, { name: 'chev', className: 'fc-sb-chev' }, 'c'),
      jsx('span', { className: 'fc-sb-unit-ico', children: unitStatusIcon(unit, open) }, 'i'),
      jsx('span', { className: 'fc-sb-unit-refwrap', children: unitRef(unit) }, 'r'),
      !open ? sep('s') : null,
      jsx('span', { className: 'fc-sb-unit-title', children: unit.title }, 't'),
      jsx('span', { className: 'fc-sb-badge', 'data-tone': unit.tone, children: unit.badge }, 'b')
    ]
  })
  return jsxs('div', {
    className: 'fc-sb-unit',
    'data-unit': unit.key,
    'data-kind': unit.kind,
    'data-state': unit.state,
    'data-open': String(open),
    children: [
      head,
      open
        ? jsxs('div', {
            className: 'fc-sb-unit-body',
            id: bodyId,
            children: [
              jsx(UnitPipeline, { flow: unit.flow, checks: unit.checks }, 'flow'),
              spot.length || showPanel || arena
                ? jsxs('div', {
                    className: 'fc-sb-spot',
                    children: [
                      ...spot.map((c: Wire) => renderCard(c, roundOf.get(c.id) ?? 0, { calmRunning: true, hidePhaseTag: true, titleOverride: spotlightCardTitle(c, unit, spot) })),
                      arena ? jsx(ArenaStrip, { ctx: ui.ctx, arena }, `arena:${arena.arena_id}`) : null,
                      showPanel ? jsx(PanelStrip, { ctx: ui.ctx, panel, tenant: ui.tenant }, `panel:${panel.id}`) : null
                    ]
                  }, 'spot')
                : null,
              hist.length ? jsx(RoundHistoryGroup, { wsKey, unit, cards: hist, open: histOpen, onToggle: onHist, renderCard, cardOpen: ui.cardOpen }, 'hist') : null
            ]
          }, 'body')
        : null
    ]
  })
}

function InitiativeFramingStrip({ ws, part, mode, open, onToggle, cards, arena, ctx, designCard, designState }: { ws: Wire; part: Wire; mode: Wire; open: Wire; onToggle: Handler; cards: Wire; arena: Wire; ctx: PluginContext; designCard: Wire; designState: Wire }) {
  const bodyId = `fc-sb-frame-${domToken(ws.tenant || '__ungrouped')}`
  const f = part.framing
  const steps = []
  if (f.define) steps.push(jsx(FrameStep, { label: mode.kind === 'investigate' ? 'Investigate' : 'Define', state: f.define }, 'define'))
  if (f.design) {
    if (steps.length) steps.push(jsx('span', { className: 'fc-sb-linkwrap', children: FRAME_LINK }, 'link'))
    steps.push(jsx(FrameStep, { label: 'Design', state: f.design }, 'design'))
  }
  return jsxs('div', {
    className: 'fc-sb-frame',
    'data-open': String(open),
    children: [
      jsxs('button', {
        type: 'button',
        className: 'fc-sb-frame-toggle',
        'data-action': 'toggle-frame',
        'aria-expanded': String(open),
        'aria-controls': bodyId,
        onClick: onToggle,
        children: [
          jsx(Icon, { name: 'chev', className: 'fc-sb-chev' }, 'c'),
          jsx('span', { className: 'fc-sb-frame-k', children: 'Shared' }, 'k'),
          jsx('span', { className: 'fc-sb-frame-steps', children: steps.length ? steps : jsx('span', { className: 'fc-sb-step', 'data-state': 'skipped', children: plural(part.sharedCards.length, 'card', 'cards') }) }, 's')
        ]
      }, 't'),
      designCard ? jsx('div', { className: 'fc-sb-frame-acts', 'data-card': designCard.id, children: jsx(DesignApproval, { ctx, card: designCard, state: designState }) }, 'acts') : null,
      open && (cards.length || arena)
        ? jsx('div', { className: 'fc-sb-frame-cards', id: bodyId, children: [...cards, arena ? jsx(ArenaStrip, { ctx, arena }, `arena:${arena.arena_id}`) : null] }, 'cards')
        : null
    ]
  })
}

const WS_GLYPH: Readonly<Record<string, string>> = { attention: 'attention', active: 'running', completed: 'check' }
const WS_TONE: Readonly<Record<string, string>> = { attention: 'attention', active: 'running', completed: 'done' }
function wsBadge(ws: Wire, canPublish: Wire, awaitsDesign: Wire) {
  if (ws.wsCards.some(needsInput)) return { tone: 'warn', text: 'needs reply' }
  if (ws.wsCards.some(canPublish)) return { tone: 'info', text: 'ready to publish' }
  if (ws.wsCards.some(awaitsDesign)) return { tone: 'info', text: 'approve design' }
  return null
}

// Archive is offered only for a real named workstream with cards and nothing running; the
// server re-checks under its write lock and answers 409 when a card started running meanwhile.
function canArchiveWorkstream(ws: Wire): boolean {
  if (!ws || typeof ws !== 'object') return false
  if (typeof ws.tenant !== 'string' || !TENANT_SLUG_RE.test(ws.tenant)) return false
  if (Number(ws.running) > 0) return false
  return Array.isArray(ws.wsCards) && ws.wsCards.length > 0 && !ws.wsCards.some((c: Wire) => !c || c.status === 'running')
}
const archiveWorkstreamPath = (tenant: string) => `/workstreams/${encodeURIComponent(tenant)}/archive`
const ARCHIVE_DETAIL_MAX = 160
function archiveErrorText(err: Wire): string {
  if (!err?.status) return 'Network error. Try again.'
  if (err.status === 409) return 'A card in this workstream started running. Try again once it finishes.'
  if (err.status === 404) return 'No Factonio cards were found for this workstream.'
  const detail = barrierStr(String(err.detail ?? '').replace(ANSI_RE, '').trim())
  return `${err.status}: ${detail ? detail.slice(0, ARCHIVE_DETAIL_MAX) : 'Request failed.'}`
}
const ARCHIVE_INVALIDATE: readonly (readonly string[])[] = [['factonio', 'cards'], ['factonio', 'trail'], ['factonio', 'status']]

interface ArchiveTrigger {
  open: boolean
  id: string
  ref: { current: Wire }
  busy: boolean
  onToggle: () => void
}

// Presentational strip: the request, its single-flight guard and its error live in Workstream,
// so dismissing or re-toggling the strip can never orphan or duplicate a pending POST.
function ArchiveWorkstreamConfirm({ id, count, busy, err, canConfirm, onConfirm, onCancel }: { id: string; count: number; busy: boolean; err: Wire; canConfirm: boolean; onConfirm: () => void; onCancel: () => void }) {
  const cancelRef = useRef<Wire>(null)
  useEffect(() => {
    try { cancelRef.current?.focus?.() } catch { /* focus is best-effort */ }
  }, [])
  const cancel = () => {
    if (!busy) onCancel()
  }
  const confirm = (e: Wire) => {
    e?.stopPropagation?.()
    if (!busy && canConfirm) onConfirm()
  }
  const onKeyDown = (e: Wire) => {
    if (e?.key !== 'Escape') return
    e.preventDefault?.()
    e.stopPropagation?.()
    cancel()
  }
  const cards = `${count} ${count === 1 ? 'card' : 'cards'}`
  return jsxs('div', {
    className: 'fc-sb-confirm fc-sb-ws-archive-confirm',
    id,
    role: 'group',
    'aria-label': 'Archive workstream',
    'aria-busy': busy ? 'true' : undefined,
    'data-role': 'archive-ws-confirm',
    onClick: (e: Wire) => e?.stopPropagation?.(),
    onKeyDown,
    children: [
      err ? jsx(Banner, { key: 'e', tone: 'bad', title: 'Not archived.', children: archiveErrorText(err) }) : null,
      jsxs('p', { key: 'q', className: 'fc-sb-confirm-q', children: [jsx('b', { children: 'Archive workstream?' }, 'b'), ` Archives ${cards} in this workstream.`] }),
      jsxs('div', { key: 'n', className: 'fc-sb-confirm-note', children: [jsx(Icon, { name: 'archive', size: 11 }), jsx('span', { children: 'Leaves the sidebar; PRs and branches are untouched.' })] }),
      jsxs('div', {
        key: 'a',
        className: 'fc-sb-confirm-a',
        children: [
          jsxs('button', { type: 'button', className: 'fc-sb-btn fc-sb-btn--warn', 'data-action': 'archive-ws-confirm', disabled: busy || !canConfirm, onClick: confirm, children: [busy ? jsx('span', { key: 's', className: 'fc-spin', 'aria-hidden': 'true' }) : null, busy ? 'Archiving…' : 'Archive'] }),
          jsx('button', { type: 'button', className: 'fc-sb-btn', 'data-action': 'archive-ws-cancel', ref: cancelRef, disabled: busy, onClick: (e: Wire) => { e?.stopPropagation?.(); cancel() }, children: 'Cancel' })
        ]
      })
    ]
  })
}

function InitiativeHeader({ ctx, ws, part, open, bodyId, badge, mode, onToggle, onReport, archive }: { ctx: PluginContext; ws: Wire; part: Wire; open: Wire; bodyId: Wire; badge: Wire; mode: Wire; onToggle: Handler; onReport: Handler | null; archive: ArchiveTrigger | null }) {
  const badged = BADGED_MODES.has(mode.kind)
  const meta = [
    ws.name.repo ? jsx('span', { className: 'fc-sb-ws-repo', children: ws.name.repo }, 'repo') : null,
    ...part.summary.flatMap((s: Wire, i: Wire) => [
      i || ws.name.repo ? sep(`s${i}`) : null,
      jsx('span', { className: s.tone ? `fc-sb-tone-${s.tone}` : undefined, children: s.text }, `p${i}`)
    ])
  ]
  return [
    jsxs('div', {
      className: 'fc-sb-ws-head',
      children: [
        jsxs('button', {
          type: 'button',
          className: 'fc-sb-ws-toggle',
          'data-action': 'toggle-ws',
          'aria-expanded': String(open),
          'aria-controls': bodyId,
          title: ws.tenant || 'Ungrouped',
          onClick: onToggle,
          children: [
            jsx(Icon, { name: 'chev', className: 'fc-sb-chev' }, 'c'),
            jsx('span', { className: `fc-sb-tone-${WS_TONE[ws.state]}`, children: jsx(Icon, { name: WS_GLYPH[ws.state] }) }, 'g'),
            jsxs('span', {
              className: 'fc-sb-ws-text',
              children: [
                jsxs('span', {
                  className: 'fc-sb-ws-labelrow',
                  children: [
                    jsx('span', { className: 'fc-sb-ws-label', children: ws.name.slug }, 'l'),
                    badged ? jsx(ModePill, { mode, suffix: true }, 'm') : null,
                    badge ? jsx('span', { className: 'fc-sb-badge', 'data-tone': badge.tone, children: badge.text }, 'b') : null
                  ]
                }, 'lr'),
                jsx('span', { className: 'fc-sb-ws-meta', children: meta }, 'meta')
              ]
            }, 't')
          ]
        }, 'tg'),
        mode.kind === 'investigate' ? jsx(ReportIndicator, { mode, onOpen: onReport }, 'report') : null,
        archive
          ? jsx('button', {
              type: 'button',
              className: 'fc-sb-iconbtn fc-sb-ws-archive',
              'data-action': 'archive-ws',
              'aria-label': 'Archive workstream',
              title: 'Archive workstream',
              'aria-expanded': String(archive.open),
              'aria-controls': archive.open ? archive.id : undefined,
              ref: archive.ref,
              disabled: archive.busy,
              onClick: (e: Wire) => {
                e?.stopPropagation?.()
                if (!archive.busy) archive.onToggle()
              },
              children: jsx(Icon, { name: 'archive' })
            }, 'archive')
          : null
      ]
    }, 'head'),
    part.prs.length
      ? jsx('div', { className: 'fc-sb-prs', role: 'group', 'aria-label': 'Pull requests', children: part.prs.map((pr: Wire) => jsx(PrChip, { ctx, pr }, pr.key)) }, 'prs')
      : null
  ]
}

// Unit-scoped strips: a unit shows the panel governing its current round (never a
// superseded one); an arena belongs to the unit holding one of its cards.
const panelOfUnit = (panels: Wire, unit: Wire) => panels.find((p: Wire) => (unit.activePanelIds || []).includes(p.id)) || null
const arenaOfCards = (arenas: Wire, ids: Wire) => arenas.find((a: Wire) => [...a.candidates.map((c: Wire) => c.task_id), a.judge?.task_id].some(id => id && ids.has(id))) || null

// A workstream whose cards are all done is still not completed while a unit's panel
// consensus is unresolved: a reject / inconclusive needs action, a pending one is active.
function initiativeState(state: Wire, units: Wire) {
  if (state !== 'completed') return state
  const holds = (Array.isArray(units) ? units : []).map(u => u?.panelHold).filter(Boolean)
  if (!holds.length) return state
  return holds.some(h => h !== 'pending') ? 'attention' : 'active'
}

function Workstream({ ctx, ws: wsIn, ui }: { ctx: PluginContext; ws: Wire; ui: Wire }) {
  let ws = wsIn
  const [modal, setModal] = useState<Wire>(null)
  const [archiveOpen, setArchiveOpen] = useState(false)
  const [archivePinned, setArchivePinned] = useState(false)
  const [archivedIds, setArchivedIds] = useState<Set<Wire> | null>(null)
  const archiveRef = useRef<Wire>(null)
  const [archiveAction, runArchive, setArchiveAction] = useAction()
  const archiveInflight = useRef(false)
  const queryClient = useQueryClient()
  const key = ws.tenant || '__ungrouped'
  const bodyId = `fc-sb-ws-${domToken(key)}`
  // Hidden as soon as the archive succeeds; a card created afterwards brings the workstream back.
  if (archivedIds && ws.wsCards.every((c: Wire) => archivedIds.has(c.id))) return null
  const wsTrail = ui.trail?.status === 'ready' ? ui.trail.byTenant.get(ws.tenant || '') || [] : []
  const trailRows = ui.trail?.status === 'ready' ? wsTrail : null
  const panels = computeWorkstreamPanels(ws.wsCards, wsTrail)
  const wsMeta = ui.workstreams && typeof ui.workstreams === 'object' && !Array.isArray(ui.workstreams) ? ui.workstreams[ws.tenant || ''] : null
  const part = partitionWorkstreamUnits(ws.wsCards, ws.visible, wsMeta, trailRows || wsTrail, panels)
  ws = { ...ws, state: initiativeState(ws.state, part.units) }
  // Cards waiting on a human (publish or design approval) keep their workstream open.
  const canPublish = (c: Wire) => (c.local_target ? !!publishEligibility(c, ws.wsCards, panels).eligible : false)
  const designOf = (c: Wire) => (trailRows ? designApprovalState(c, ws.wsCards, trailRows) : null)
  const awaitsDesign = (c: Wire) => designOf(c) === 'awaiting'
  const needsHuman = (c: Wire) => canPublish(c) || awaitsDesign(c)
  const humanTurn = ws.wsCards.some(needsHuman)
  const done = ui.status === 'done'
  const filtering = ui.status !== 'all' || ui.phase !== 'all'
  const open = ui.wsOpen[key] ?? (ws.state !== 'completed' || humanTurn || done)
  const mode = workstreamMode(ws.tenant, ui.workstreams, ws.wsCards, wsTrail)
  const investigate = mode.kind === 'investigate'
  const onReport = investigate && ws.tenant ? () => setModal({ kind: 'report' }) : null
  const badged = BADGED_MODES.has(mode.kind)
  const canArchive = canArchiveWorkstream(ws)
  const archiveId = `${bodyId}-archive`
  const archiveBusy = archiveAction.status === 'busy'
  // Every dismissal / toggle path is a no-op while the POST is pending.
  const closeArchive = () => {
    if (archiveInflight.current) return
    setArchiveOpen(false)
    setArchivePinned(false)
    setArchiveAction({ status: 'idle' })
  }
  const dismissArchive = () => {
    if (archiveInflight.current) return
    closeArchive()
    try { archiveRef.current?.focus?.() } catch { /* trigger may be gone */ }
  }
  const confirmArchive = async () => {
    if (archiveInflight.current || !canArchive) return
    archiveInflight.current = true
    setArchivePinned(true)
    const res = await runArchive(() => ctx.rest(archiveWorkstreamPath(ws.tenant), { method: 'POST', body: { confirmed: true } }))
    archiveInflight.current = false
    if (res.ok) {
      host.notify?.({ kind: 'info', message: 'Workstream archived' })
      closeArchive()
      setArchivedIds(new Set(ws.wsCards.map((c: Wire) => c.id)))
      invalidateKeys(queryClient, ARCHIVE_INVALIDATE)
    } else if (res.error?.status === 409) {
      invalidateKeys(queryClient, ARCHIVE_INVALIDATE)
    }
  }
  const archive: ArchiveTrigger | null = canArchive
    ? { open: archiveOpen, id: archiveId, ref: archiveRef, busy: archiveBusy, onToggle: () => (archiveOpen ? closeArchive() : setArchiveOpen(true)) }
    : null
  const head = InitiativeHeader({ ctx, ws, part, open, bodyId, badge: wsBadge(ws, canPublish, awaitsDesign), mode, onReport, archive, onToggle: () => ui.setWsOpen({ ...ui.wsOpen, [key]: !open }) })
  // A card that starts running closes an untried confirmation; once Archive was attempted the
  // strip stays (Confirm disabled) so a 409 refusal survives the refetch until dismissed.
  const showArchive = archiveOpen && (canArchive || archivePinned)
  if (archiveOpen && !showArchive) setArchiveOpen(false)
  if (showArchive) {
    head.splice(1, 0, jsx(ArchiveWorkstreamConfirm, {
      id: archiveId,
      count: ws.wsCards.length,
      busy: archiveBusy,
      err: archiveAction.status === 'error' ? archiveAction.error : null,
      canConfirm: canArchive,
      onConfirm: confirmArchive,
      onCancel: dismissArchive
    }, 'archive-confirm'))
  }
  const sectionProps = {
    className: 'fc-sb-ws',
    'data-state': ws.state,
    'data-human': humanTurn ? 'true' : undefined,
    'data-tenant': ws.tenant || '',
    'data-open': String(open),
    'aria-label': `${ws.name.slug} workstream, ${ws.state}${badged ? `, ${mode.kind} mode` : ''}${investigate ? `, read-only, report ${mode.reportExists ? 'ready' : 'pending'}` : ''}`,
    'data-mode': badged ? mode.kind : undefined
  }
  const modalEl = !modal
    ? null
    : modal.kind === 'report'
      ? jsx(ReportModal, { ctx, tenant: ws.tenant, label: ws.name.slug, onClose: () => setModal(null) }, 'modal')
      : jsx(PublishModal, { ctx, card: modal.card, target: modal.publish.target, verification: modal.publish.verification, onClose: () => setModal(null) }, 'modal')
  if (!open) return jsx('section', { ...sectionProps, children: [...head, modalEl] })

  const arenas = computeWorkstreamArenas(ws.tenant, ws.wsCards, ui.arenas)
  const toggleCard = (id: Wire) => ui.setCardOpen({ ...ui.cardOpen, [id]: !ui.cardOpen[id] })
  // Done and any phase filter open every disclosure by default so each matching card renders.
  const reveal = done || ui.phase !== 'all'
  const disc = (k: Wire, dflt: Wire) => {
    const isOpen = ui.discOpen[k] ?? (reveal || dflt)
    return { open: isOpen, toggle: () => ui.setDiscOpen({ ...ui.discOpen, [k]: !isOpen }) }
  }
  const designAwaiting = trailRows ? part.sharedCards.filter(c => designOf(c) === 'awaiting').sort(newestFirst)[0] || null : null
  // Spotlight rows pass { calmRunning, hidePhaseTag, titleOverride }; framing and history rows pass none.
  const renderCard = (c: Wire, round: Wire, spot: Wire = {}) => jsx(CardRow, {
    ctx,
    card: c,
    wsCards: ws.wsCards,
    open: !!ui.cardOpen[c.id],
    onToggle: () => toggleCard(c.id),
    trail: ui.trail,
    panel: c.panel_id ? panels.find(p => p.id === String(c.panel_id)) || null : null,
    mode,
    arena: c.arena_id && c.arena_role ? arenas.find(a => a.arena_id === String(c.arena_id)) || null : null,
    publish: c.local_target ? publishEligibility(c, ws.wsCards, panels) : null,
    design: c === designAwaiting ? null : designOf(c),
    human: needsHuman(c),
    round,
    calmRunning: !!spot.calmRunning,
    hidePhaseTag: !!spot.hidePhaseTag,
    titleOverride: spot.titleOverride || null,
    onPublish: (card: Wire, publish: Wire) => setModal({ kind: 'publish', card, publish }),
    onReport
  }, c.id)
  renderCard.toggle = toggleCard

  const unitUi = { ...ui, ctx, tenant: ws.tenant, wsCards: ws.wsCards }
  const units = part.units.filter(u => !filtering || u.visible.length).map(u => {
    const ids = new Set(u.cards.map((c: Wire) => c.id))
    const uo = disc(`unit:${key}:${u.key}`, !u.isComplete)
    const ho = disc(`hist:${key}:${u.key}`, false)
    return jsx(DeliveryUnit, {
      wsKey: key,
      unit: u,
      ui: unitUi,
      open: uo.open,
      onToggle: uo.toggle,
      histOpen: ho.open,
      onHist: ho.toggle,
      renderCard,
      isHuman: needsHuman,
      panel: panelOfUnit(panels, u),
      arena: arenaOfCards(arenas, ids)
    }, `unit:${u.key}`)
  })
  const sharedIds = new Set(part.sharedCards.map(c => c.id))
  const sharedArena = arenaOfCards(arenas, sharedIds) || (part.units.length ? null : arenas[0] || null)
  const fo = disc(`frame:${key}`, part.framing.defaultOpen)
  const showFrame = part.sharedCards.length && (!filtering || part.sharedVisible.length)
  return jsxs('section', {
    ...sectionProps,
    children: [
      ...head,
      jsxs('div', {
        className: 'fc-sb-ws-body',
        id: bodyId,
        children: [
          showFrame
            ? jsx(InitiativeFramingStrip, {
                ws,
                part,
                mode,
                ctx,
                open: fo.open,
                onToggle: fo.toggle,
                cards: sortCards(part.sharedVisible, ws.wsCards).map(c => renderCard(c, 0)),
                arena: sharedArena,
                designCard: designAwaiting && (!filtering || part.sharedVisible.includes(designAwaiting)) ? designAwaiting : null,
                designState: 'awaiting'
              }, 'frame')
            : null,
          units.length ? jsx('div', { className: 'fc-sb-units-h', children: `Delivery units · ${units.length}` }, 'uh') : null,
          ...units,
          filtering ? null : jsx(TrailStrip, { tenant: ws.tenant || '', trail: ui.trail, open: !!ui.trailOpen[key], onToggle: () => ui.setTrailOpen({ ...ui.trailOpen, [key]: !ui.trailOpen[key] }) }, 'trail')
        ]
      }, 'body'),
      modalEl
    ]
  })
}

// Scope + filters persist through the curated ctx.storage door (feature-detected).
function usePersistedChoice(ctx: PluginContext, key: Wire, allowed: Wire, fallback: Wire) {
  const storage = ctx?.storage
  const [value, setValue] = useState(() => {
    let v = fallback
    try {
      if (typeof storage?.get === 'function') v = storage.get(key, fallback)
    } catch {
      v = fallback
    }
    return v === fallback || allowed.includes(v) ? v : fallback
  })
  const update = (next: Wire) => {
    setValue(next)
    try {
      if (typeof storage?.set === 'function') storage.set(key, next)
    } catch { /* storage is best-effort */ }
  }
  return [value, update]
}

function ThreadCardsPane({ ctx, visible = true }: { ctx: PluginContext; visible?: Wire }) {
  const sessionId = useValue(host.state.focusedStoredSessionId) || null
  const [scopeChoice, setScope] = usePersistedChoice(ctx, 'sidebar.scope', SCOPES, null)
  const [status, setStatusChoice] = usePersistedChoice(ctx, 'sidebar.status', STATUS_FILTERS, 'all')
  const [phase, setPhase] = usePersistedChoice(ctx, 'sidebar.phase', PHASE_FILTERS, 'all')
  const [wsOpenByMode, setWsOpenByMode] = useState({ other: {}, done: {} })
  const [discOpenByMode, setDiscOpenByMode] = useState({ other: {}, done: {} })
  const [cardOpen, setCardOpen] = useState<Record<string, Wire>>({})
  // Workstream, framing-strip, delivery-unit and round-history overrides are partitioned by
  // filter mode (Done vs everything else), and the Done partition is reset on entry, so
  // entering Done always opens every disclosure while returning to All/Active/Attention
  // restores the user's earlier choices there.
  const doneMode = status === 'done' ? 'done' : 'other'
  const wsOpen = wsOpenByMode[doneMode] || {}
  const setWsOpen = (next: Wire) => setWsOpenByMode({ ...wsOpenByMode, [doneMode]: next })
  const discOpen = discOpenByMode[doneMode] || {}
  const setDiscOpen = (next: Wire) => setDiscOpenByMode({ ...discOpenByMode, [doneMode]: next })
  const setStatus = (next: Wire) => {
    if (next === 'done' && status !== 'done') {
      setWsOpenByMode({ ...wsOpenByMode, done: {} })
      setDiscOpenByMode({ ...discOpenByMode, done: {} })
    }
    setStatusChoice(next)
  }

  // Initial scope follows focus; an explicit user choice sticks even when focus changes.
  const scope = scopeChoice || (sessionId ? 'thread' : 'all')
  const thread = scope === 'thread'
  const enabled = !thread || !!sessionId
  const query = useQuery({
    queryKey: ['factonio', 'cards', thread ? (sessionId || '__unfocused__') : 'all'],
    queryFn: () => ctx.rest<Wire>(thread ? `/cards?session_id=${encodeURIComponent(String(sessionId))}` : '/cards'),
    enabled,
    refetchInterval: visible ? CARDS_POLL_MS : false
  })
  const [trailOpen, setTrailOpen] = useState<Record<string, Wire>>({})
  const trailQuery = useQuery({
    queryKey: TRAIL_QUERY_KEY,
    queryFn: () => ctx.rest<Wire>(`/trail?limit=${TRAIL_LIMIT}`),
    refetchInterval: visible ? CARDS_POLL_MS : false
  })
  const trail = sidebarTrail(trailQuery, useQueryClient())

  const data = enabled ? query.data : undefined
  const scoped = Array.isArray(data?.cards) ? data.cards : []
  const isError = enabled && !!query.isError
  const loading = enabled && data == null && !isError
  const byTenant = groupBy(scoped, (c: Wire) => c.tenant || '')
  const n = loading ? null : statusCounts(scoped, byTenant)
  const clearFilters = () => {
    setStatus('all')
    setPhase('all')
  }

  let body
  if (thread && !sessionId) {
    body = jsx(SidebarEmpty, {
      icon: 'thread',
      title: 'No thread in focus',
      text: 'Open a chat thread to see its Factonio cards, or browse every session.',
      cta: 'Switch to All sessions',
      onCta: () => setScope('all')
    })
  } else if (loading) {
    body = jsx(SidebarSkeleton, {})
  } else if (!scoped.length && thread) {
    body = jsx(SidebarEmpty, {
      icon: 'inbox',
      title: 'No cards in this thread',
      text: 'Factonio hasn’t created cards for this thread yet.',
      cta: 'Show All sessions',
      onCta: () => setScope('all')
    })
  } else if (!scoped.length) {
    body = jsx(SidebarEmpty, { icon: 'inbox', title: 'No Factonio cards yet', text: 'Cards appear here once Factonio starts a workstream.' })
  } else {
    const visibleCards = filterCards(scoped, byTenant, status, phase)
    if (!visibleCards.length) {
      const s = Object.fromEntries(STATUS_TILES.map(([v, l]) => [v, v === 'all' ? '' : l]))[status] || ''
      const p = phase === 'all' ? '' : phase[0].toUpperCase() + phase.slice(1)
      body = jsx(SidebarEmpty, {
        icon: 'filter',
        title: 'No cards match these filters',
        text: `${[s, p].filter(Boolean).join(' · ')} hides all ${scoped.length} cards in this scope.`,
        cta: 'Clear filters',
        onCta: clearFilters
      })
    } else {
      const repos = [...new Set(scoped.filter((c: Wire) => c.pr?.repo).map((c: Wire) => c.pr.repo))]
      const ui = { status, phase, wsOpen, setWsOpen, discOpen, setDiscOpen, cardOpen, setCardOpen, trail, trailOpen, setTrailOpen, workstreams: data?.workstreams, arenas: data?.arenas }
      body = groupWorkstreams(byTenant, visibleCards, repos).map(ws =>
        jsx(Workstream, { key: ws.tenant || '__ungrouped', ctx, ws, ui })
      )
    }
  }

  let banner = null
  if (isError) {
    const updated = Number(query.dataUpdatedAt) || 0
    const mins = updated ? Math.max(0, Math.round((Date.now() - updated) / 60000)) : null
    const text = data != null
      ? `Couldn’t refresh cards. Showing results from ${mins == null ? 'earlier' : `${mins} min ago`}; retrying every 15s.`
      : 'Couldn’t refresh cards; retrying every 15s.'
    banner = jsxs('div', {
      className: 'fc-sb-banner',
      role: 'status',
      children: [jsx(Icon, { name: 'attention' }), jsx('span', { children: text })]
    })
  }

  return jsxs('div', {
    className: 'fc-sb',
    'data-scope': scope,
    'data-visible': String(!!visible),
    children: [
      jsx(SidebarHeader, { n, scope, setScope, status, setStatus, phase, setPhase }),
      loading ? jsx('div', { className: 'fc-sb-progress', role: 'progressbar', 'aria-label': 'Loading cards' }) : null,
      banner,
      jsx('div', { className: 'fc-sb-body', 'aria-busy': String(loading), children: body })
    ]
  })
}

// Hook-safe visibility wrapper: only mounted when host.paneVisibility exists, so
// ThreadCardsPane's hook order never depends on the host version.
function LiveVisibleThreadCardsPane({ ctx }: { ctx: PluginContext }) {
  const visible = useValue(host.paneVisibility(PANE_ID))
  return jsx(ThreadCardsPane, { ctx, visible: visible === true })
}

function FactonioSidebar({ ctx }: { ctx: PluginContext }) {
  return typeof host.paneVisibility === 'function'
    ? jsx(LiveVisibleThreadCardsPane, { ctx })
    : jsx(ThreadCardsPane, { ctx, visible: true })
}

function StatusPill({ ctx }: { ctx: PluginContext }) {
  const query = useQuery({
    queryKey: ['factonio', 'status'],
    queryFn: () => ctx.rest<Wire>('/status'),
    refetchInterval: 20000
  })
  const c = query.data?.counts || { running: 0, blocked: 0, triage: 0 }
  const active = (c.running || 0) + (c.blocked || 0) + (c.triage || 0)
  const dot = (c.blocked || c.triage) ? 'fc-dot fc-dot-red' : (c.running ? 'fc-dot fc-dot-green' : 'fc-dot fc-dot-muted')
  return jsxs('button', {
    type: 'button',
    className: 'fc-pill',
    onClick: revealSidebar,
    title: 'Show Factonio sidebar',
    children: [
      jsx('span', { className: dot }),
      jsx('span', { children: active ? `Factonio ${c.running} run · ${c.blocked + c.triage} attn` : 'Factonio idle' })
    ]
  })
}

function YourTurnCard({ attrs, sessionId }: { attrs: Wire; sessionId: Wire }) {
  const [done, setDone] = useState(false)
  const step = attrs?.do || 'Complete manual step'
  const where = attrs?.where || ''
  const cmd = attrs?.cmd || ''

  const copyCmd = () => {
    if (!cmd) return
    navigator.clipboard.writeText(cmd).then(
      () => host.notify({ kind: 'info', message: 'Copied command' }),
      () => host.notify({ kind: 'error', message: 'Failed to copy command' })
    )
  }

  const markDone = () => {
    setDone(true)
    const msg = `Done: ${step}.`
    if (sessionId !== undefined) host.composer.submit(sessionId, msg)
    else host.composer.submit(null, msg)
  }

  return jsxs('div', {
    className: 'fc-step',
    children: [
      jsxs('div', {
        style: { display: 'flex', justifyContent: 'space-between', gap: '8px' },
        children: [
          jsx('strong', { children: step }),
          where ? jsx('span', { className: 'fc-badge', children: where }) : null
        ]
      }),
      cmd ? jsx('pre', { className: 'fc-step-cmd', children: cmd }) : null,
      jsxs('div', {
        className: 'fc-step-actions',
        children: [
          cmd ? jsx('button', { type: 'button', className: 'fc-btn', onClick: copyCmd, children: 'Copy' }) : null,
          jsx('button', {
            type: 'button',
            className: 'fc-btn',
            disabled: done,
            onClick: markDone,
            children: done ? 'Done' : 'Mark Done'
          })
        ]
      })
    ]
  })
}

// Pure helpers exposed for clean-room tests; the host only consumes the default export.
export {
  validateRepoDraft, repoDraftChanges, seedRepoDraft, describeSaveError, verdictTone, computeWorkstreamPanels, sparkPoints, sparkPath,
  workstreamMode, computeWorkstreamArenas, evidencePills, summarizeHarnessBadge,
  isRoutineDecision, isAttentionDecision, trailTier, decisionMatchesQuery, phaseDisplayLabel, spotlightCardTitle, stripHoldout, foldRoutineDecisions, groupTrailRows,
  buildSupersessionChains, summarizeTrailAudit, scanEvidence, validateDecisionDraft, humanDecisionBody, trailPath,
  safeMarkdownHref, parseInlineMarkdown, parseMarkdownBlocks, reportView, localVerification, publishEligibility,
  publishRequestBody, formatHarnessAudit, designApprovalState,
  resolvePageTab, hasCustomModelSource, panelMemberVendorPill, formatDecisionCountMeta,
  statusBucket, statusCounts, matchStatus, filterCards, isCompactArena, isCompactPanel, formatReplyPrompt, replyInChat,
  wsState, deliveryUnitKey, isSupersededVerdict, isUnresolvedVerdict, isUnitMerged, computeUnitRounds, computeUnitFlow,
  partitionWorkstreamUnits, activeVerifyLanes, mergedVerifyFallback, canArchiveWorkstream, archiveErrorText,
  resolveUnitPhase3a, resolveGateVerifyOnCi, ciPreGateHint
}

export default {
  id: 'factonio',
  name: 'Factonio',
  register(ctx: PluginContext) {
    const style = document.createElement('style')
    style.textContent = STYLES
    document.head.appendChild(style)
    ctx.onDispose(() => style.remove())

    ctx.registerMany([
      {
        id: 'page',
        area: ROUTES_AREA,
        data: { path: ROUTE_PATH },
        render: () => jsx(FactonioPage, { ctx })
      },
      {
        id: 'nav',
        area: SIDEBAR_NAV_AREA,
        order: 52,
        data: { codicon: 'circuit-board', label: 'Factonio', path: ROUTE_PATH }
      },
      {
        id: 'open',
        area: PALETTE_AREA,
        data: {
          id: 'factonio.open',
          label: 'Open Factonio',
          keywords: ['factonio', 'factory', 'metrics', 'pipeline', 'verify'],
          run: () => host.navigate(ROUTE_PATH)
        }
      },
      {
        id: 'show-pane',
        area: PALETTE_AREA,
        data: {
          id: 'factonio.showPane',
          label: 'Show Factonio Sidebar',
          keywords: ['factonio', 'sidebar', 'pane', 'cards', 'workstreams'],
          run: revealSidebar
        }
      },
      {
        id: 'pane',
        area: PANES_AREA,
        title: 'Factonio',
        data: {
          placement: 'right',
          width: '320px',
          collapsible: true,
          hideOnly: true,
          dock: { pane: 'files', pos: 'center', enforce: true }
        },
        render: () => jsx(FactonioSidebar, { ctx })
      },
      {
        id: 'status-pill',
        area: STATUSBAR_AREAS.right,
        order: 72,
        render: () => jsx(StatusPill, { ctx })
      },
      {
        id: 'your-turn',
        area: TRANSCRIPT_DIRECTIVE_AREA,
        data: { name: 'your-turn', render: (props: Wire) => jsx(YourTurnCard, { ...props }) }
      }
    ])

    // Settings → Plugins → Factonio landing page. Feature-detected for older
    // hosts; config_schema is auto-folded beneath it as "Agent settings".
    ctx.registerSettingsPage?.({
      id: 'settings',
      title: 'Factonio',
      icon: 'circuit-board',
      render: () => jsx(FactonioSettingsPage, { ctx })
    })
  }
}
