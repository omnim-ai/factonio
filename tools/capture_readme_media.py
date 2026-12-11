#!/usr/bin/env python3
"""Render the real Factonio Desktop plugin (`desktop/plugin.js`) to generate README screenshots and GIFs.

Usage:
    # Preview every scene live in any browser (zero external dependencies):
    python3 tools/capture_readme_media.py --serve-only --port 18432

    # Build GIFs from captured frame directories (requires ffmpeg):
    python3 tools/capture_readme_media.py --encode-gifs --frames-dir /tmp/factonio-frames --out docs/images

The harness loads the unmodified ES module `desktop/plugin.js` in Chromium using an
import map pointing `@hermes/plugin-sdk`, `react`, and `react/jsx-runtime` to small
zero-dependency local shims, themed with authentic Hermes Desktop GitHub Dark + green accent tokens.
"""

from __future__ import annotations

import argparse
import glob
import http.server
import mimetypes
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# Minimal offline React + jsx-runtime ES module shim (supports desktop/plugin.js)
# ---------------------------------------------------------------------------

REACT_SHIM_JS = r"""
const SVG_NS = 'http://www.w3.org/2000/svg';
const SVG_TAGS = new Set([
  'svg', 'path', 'circle', 'rect', 'line', 'polyline', 'polygon', 'g', 'defs', 'use'
]);

// Mounted roots in mount order (a scene may mount the page and the status-bar Beacon side by side).
let roots = [];
let hookStore = new Map();
let refStore = new Map();
let effectStore = new Map();
let memoStore = new Map();
let activePath = 'root';
let hookIdx = 0;
let pendingEffects = [];
let rerenderQueued = false;

function scheduleRender() {
  if (rerenderQueued) return;
  rerenderQueued = true;
  Promise.resolve().then(() => {
    rerenderQueued = false;
    renderNow();
  });
}

export function __rerender() {
  renderNow();
}

export function __reset() {
  hookStore = new Map();
  refStore = new Map();
  effectStore = new Map();
  memoStore = new Map();
}

export function useState(init) {
  const key = activePath + '#s' + (hookIdx++);
  if (!hookStore.has(key)) {
    hookStore.set(key, typeof init === 'function' ? init() : init);
  }
  const setState = (next) => {
    const prev = hookStore.get(key);
    const value = typeof next === 'function' ? next(prev) : next;
    if (!Object.is(prev, value)) {
      hookStore.set(key, value);
      scheduleRender();
    }
  };
  return [hookStore.get(key), setState];
}

export function useRef(init) {
  const key = activePath + '#r' + (hookIdx++);
  if (!refStore.has(key)) {
    refStore.set(key, { current: init });
  }
  return refStore.get(key);
}

export function useEffect(fn, deps) {
  const key = activePath + '#e' + (hookIdx++);
  const prev = effectStore.get(key);
  let changed = true;
  if (prev && Array.isArray(deps) && Array.isArray(prev.deps) && deps.length === prev.deps.length) {
    changed = deps.some((d, i) => !Object.is(d, prev.deps[i]));
  }
  if (changed) {
    pendingEffects.push({ key, fn, deps: Array.isArray(deps) ? [...deps] : null });
  }
}

export function useMemo(factory, deps) {
  const key = activePath + '#m' + (hookIdx++);
  const prev = memoStore.get(key);
  if (prev && Array.isArray(deps) && Array.isArray(prev.deps) && deps.length === prev.deps.length
      && deps.every((d, i) => Object.is(d, prev.deps[i]))) {
    return prev.value;
  }
  const value = factory();
  memoStore.set(key, { value, deps: Array.isArray(deps) ? [...deps] : null });
  return value;
}

function setRef(ref, el) {
  if (!ref) return;
  if (typeof ref === 'function') ref(el);
  else if (typeof ref === 'object') ref.current = el;
}

function applyProps(el, props, isSvg) {
  for (const [k, v] of Object.entries(props || {})) {
    if (k === 'children' || k === 'key' || k === 'ref' || v === undefined || v === null) continue;
    if (k === 'className') {
      if (isSvg) el.setAttribute('class', String(v));
      else el.className = String(v);
    } else if (k === 'style' && typeof v === 'object') {
      for (const [sk, sv] of Object.entries(v)) {
        if (sv !== undefined && sv !== null) el.style[sk] = String(sv);
      }
    } else if (k === 'htmlFor') {
      el.setAttribute('for', String(v));
    } else if (k === 'colSpan') {
      el.setAttribute('colspan', String(v));
    } else if (k === 'noValidate') {
      if (v) el.setAttribute('novalidate', '');
    } else if (k === 'spellCheck') {
      el.setAttribute('spellcheck', String(v));
    } else if (k === 'autoComplete') {
      el.setAttribute('autocomplete', String(v));
    } else if (k === 'inputMode') {
      el.setAttribute('inputmode', String(v));
    } else if (k === 'strokeWidth') {
      el.setAttribute('stroke-width', String(v));
    } else if (k === 'strokeLinecap') {
      el.setAttribute('stroke-linecap', String(v));
    } else if (k === 'strokeLinejoin') {
      el.setAttribute('stroke-linejoin', String(v));
    } else if (k === 'fillRule') {
      el.setAttribute('fill-rule', String(v));
    } else if (k === 'clipRule') {
      el.setAttribute('clip-rule', String(v));
    } else if (k === 'strokeDasharray') {
      el.setAttribute('stroke-dasharray', String(v));
    } else if (k === 'strokeOpacity') {
      el.setAttribute('stroke-opacity', String(v));
    } else if (k === 'viewBox') {
      el.setAttribute('viewBox', String(v));
    } else if (k === 'onChange') {
      const tag = el.tagName.toLowerCase();
      el.addEventListener(tag === 'select' ? 'change' : 'input', v);
    } else if (k.startsWith('on') && typeof v === 'function') {
      el.addEventListener(k.slice(2).toLowerCase(), v);
    } else if (k === 'disabled' || k === 'checked' || k === 'selected' || k === 'readOnly') {
      el[k] = Boolean(v);
      if (v) el.setAttribute(k.toLowerCase(), '');
    } else if (k === 'value') {
      el.value = String(v);
    } else if (typeof v === 'boolean') {
      if (v) el.setAttribute(k, '');
    } else {
      el.setAttribute(k, String(v));
    }
  }
}

function buildDom(vnode, path, inSvg = false) {
  if (vnode === null || vnode === undefined || typeof vnode === 'boolean') {
    return document.createTextNode('');
  }
  if (typeof vnode === 'string' || typeof vnode === 'number') {
    return document.createTextNode(String(vnode));
  }
  if (Array.isArray(vnode)) {
    const frag = document.createDocumentFragment();
    vnode.forEach((child, i) => {
      const ck = child && typeof child === 'object' && child.key != null ? `k:${child.key}` : `i:${i}`;
      frag.appendChild(buildDom(child, `${path}/${ck}`, inSvg));
    });
    return frag;
  }
  if (vnode.type === 'fragment') {
    return buildDom(vnode.props?.children, path, inSvg);
  }
  if (typeof vnode.type === 'function') {
    const prevPath = activePath;
    const prevIdx = hookIdx;
    const name = vnode.type.name || 'Fn';
    const keyPart = vnode.key != null ? `:${vnode.key}` : '';
    activePath = `${path}/${name}${keyPart}`;
    hookIdx = 0;
    const rendered = vnode.type(vnode.props || {});
    const dom = buildDom(rendered, activePath, inSvg);
    activePath = prevPath;
    hookIdx = prevIdx;
    return dom;
  }
  const tag = String(vnode.type);
  const isSvg = inSvg || SVG_TAGS.has(tag);
  const el = isSvg ? document.createElementNS(SVG_NS, tag) : document.createElement(tag);
  const props = vnode.props || {};
  applyProps(el, props, isSvg);
  if (props.children !== undefined) {
    el.appendChild(buildDom(props.children, `${path}/${tag}`, isSvg));
  }
  // Re-apply value after <option> children exist for <select>
  if (tag === 'select' && props.value !== undefined && props.value !== null) {
    el.value = String(props.value);
  }
  if (props.ref) setRef(props.ref, el);
  return el;
}

function renderNow() {
  if (!roots.length) return;
  pendingEffects = [];
  roots.forEach((r, i) => r.container.replaceChildren(buildDom(r.component(), i ? `root:${i}` : 'root', false)));
  const effects = pendingEffects;
  pendingEffects = [];
  for (const eff of effects) {
    const prev = effectStore.get(eff.key);
    if (prev && typeof prev.cleanup === 'function') {
      try { prev.cleanup(); } catch {}
    }
    const cleanup = eff.fn();
    effectStore.set(eff.key, { deps: eff.deps, cleanup: typeof cleanup === 'function' ? cleanup : null });
  }
}

export function __mount(container, componentFn) {
  const root = roots.find(r => r.container === container);
  if (root) root.component = componentFn;
  else roots.push({ container, component: componentFn });
  renderNow();
}

export default { useState, useRef, useEffect, useMemo };
"""

JSX_RUNTIME_SHIM_JS = r"""
export const Fragment = 'fragment';
export function jsx(type, props, key) {
  return { type, props: props || {}, key: key !== undefined ? key : (props && props.key !== undefined ? props.key : null) };
}
export const jsxs = jsx;
"""

PLUGIN_SDK_SHIM_JS = r"""
import { __rerender } from 'react';
import { jsx, jsxs } from 'react/jsx-runtime';

export const ROUTES_AREA = 'routes';
export const SIDEBAR_NAV_AREA = 'sidebar-nav';
export const PALETTE_AREA = 'palette';
export const PANES_AREA = 'panes';
export const STATUSBAR_AREAS = { left: 'statusbar-left', right: 'statusbar-right' };
export const TRANSCRIPT_DIRECTIVE_AREA = 'transcript-directive';

export function EmptyState({ title, description }) {
  return jsxs('div', {
    className: 'fc-empty-fallback',
    style: { padding: '24px 16px', textAlign: 'center', color: 'var(--ui-text-secondary)' },
    children: [
      jsx('div', { style: { fontWeight: 600, color: 'var(--ui-text-primary)', marginBottom: '4px' }, children: title }),
      jsx('div', { style: { fontSize: '12px' }, children: description })
    ]
  });
}

const state = window.__fcMock || {
  sessionId: 'sess_demo',
  visible: true,
  routes: {},
  toasts: [],
  onPatchRepo: null,
};
window.__fcMock = state;

const cache = new Map();

export const host = {
  // Like the host: the route moves in the hash, so ROUTE readers re-render on `hashchange`.
  navigate(path) {
    state.lastNav = path;
    location.hash = '#' + String(path).replace(/^#/, '');
  },
  notify(n) {
    state.toasts = [...(state.toasts || []), n];
    if (typeof window.__fcOnNotify === 'function') window.__fcOnNotify(n);
  },
  composer: {
    submit(sid, msg) {
      state.lastSubmit = { sid, msg };
    },
    // `Reply in chat` prefills (never sends): the draft is recorded for Behavior Checks.
    insertText(sid, text) {
      state.lastDraft = text;
      return true;
    },
    setDraft(sid, text) {
      state.lastDraft = text;
      return true;
    },
    focus() {}
  },
  state: {
    focusedStoredSessionId: { get: () => state.sessionId }
  },
  revealPane(id) {
    state.lastReveal = id;
  },
  paneVisibility() {
    return { get: () => state.visible !== false };
  }
};

// Like the host's nanostores `useStore`: read the atom and re-render when it emits (atoms with `listen`).
const listenedAtoms = new WeakSet();
export function useValue(v) {
  if (!v || typeof v !== 'object' || typeof v.get !== 'function') return v;
  if (typeof v.listen === 'function' && !listenedAtoms.has(v)) {
    listenedAtoms.add(v);
    v.listen(() => __rerender());
  }
  return v.get();
}

export function useQuery({ queryKey, queryFn, enabled = true }) {
  if (!enabled) {
    return { data: undefined, isLoading: false, isError: false, dataUpdatedAt: 0 };
  }
  const key = JSON.stringify(queryKey);
  if (!cache.has(key) || state.__version !== cache.get(key).version) {
    try {
      const res = queryFn();
      if (res && typeof res.then === 'function') {
        const prev = cache.get(key)?.data;
        cache.set(key, { data: prev, version: state.__version, isLoading: prev === undefined, isError: false, updated: Date.now() });
        res.then((val) => {
          cache.set(key, { data: val, version: state.__version, isLoading: false, isError: false, updated: Date.now() });
          __rerender();
        }).catch(() => {
          cache.set(key, { data: prev, version: state.__version, isLoading: false, isError: true, updated: Date.now() });
          __rerender();
        });
      } else {
        cache.set(key, { data: res, version: state.__version, isLoading: false, isError: false, updated: Date.now() });
      }
    } catch {
      cache.set(key, { data: undefined, version: state.__version, isLoading: false, isError: true, updated: Date.now() });
    }
  }
  const hit = cache.get(key);
  return { data: hit.data, isLoading: hit.isLoading, isError: hit.isError, dataUpdatedAt: hit.updated };
}

export function useQueryClient() {
  return {
    setQueryData(queryKey, updater) {
      const key = JSON.stringify(queryKey);
      const prev = cache.get(key)?.data;
      const next = typeof updater === 'function' ? updater(prev) : updater;
      cache.set(key, { data: next, version: state.__version, isLoading: false, isError: false, updated: Date.now() });
      __rerender();
    },
    invalidateQueries({ queryKey } = {}) {
      if (!queryKey) {
        cache.clear();
      } else {
        const prefix = JSON.stringify(queryKey).slice(0, -1);
        for (const k of [...cache.keys()]) {
          if (k.startsWith(prefix)) cache.delete(k);
        }
      }
      __rerender();
      return Promise.resolve();
    }
  };
}
"""

# ---------------------------------------------------------------------------
# Shared Hermes Desktop GitHub Dark + Green Accent Theme CSS + Shell Chrome
# Mirrors apps/shared/src/theme-presets.ts (`github.darkColors`),
# apps/desktop/src/themes/accents.ts (`green` = #2ea043), and
# apps/desktop/src/styles.css token derivation.
# ---------------------------------------------------------------------------

DESKTOP_SHELL_CSS = r"""
:root {
  color-scheme: dark;
  --ui-base: #e6edf3;
  --ui-accent: #2ea043;
  --ui-bg-chrome: color-mix(in srgb, #0d1117 74%, #0d0d0e);
  --ui-chat-surface-background: var(--ui-bg-chrome);
  --ui-bg-sidebar: #010409;
  --ui-bg-elevated: color-mix(in srgb, #161b22 46%, #161618);
  --ui-bg-card: color-mix(in srgb, var(--ui-accent) 4%, color-mix(in srgb, var(--ui-base) 4%, transparent));
  --ui-text-primary: color-mix(in srgb, var(--ui-base) 94%, transparent);
  --ui-text-secondary: color-mix(in srgb, var(--ui-base) 74%, transparent);
  --ui-text-tertiary: color-mix(in srgb, var(--ui-base) 54%, transparent);
  --ui-stroke-primary: color-mix(in srgb, var(--ui-accent) 24%, color-mix(in srgb, var(--ui-base) 10%, transparent));
  --ui-stroke-secondary: color-mix(in srgb, var(--ui-accent) 16%, color-mix(in srgb, var(--ui-base) 7%, transparent));
  --ui-stroke-tertiary: color-mix(in srgb, var(--ui-accent) 10%, color-mix(in srgb, var(--ui-base) 5%, transparent));
  --ui-success: #2cb879;
  --ui-yellow: #c08532;
  --dt-destructive: #f85149;
  --ui-row-hover-background: color-mix(in srgb, var(--ui-accent) 4%, color-mix(in srgb, var(--ui-base) 3%, transparent));
  --ui-row-active-background: color-mix(in srgb, var(--ui-accent) 8%, color-mix(in srgb, var(--ui-base) 5%, transparent));
  --dt-font-sans: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, sans-serif;
  --dt-font-mono: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

/* Dark themed subtle scrollbars across every pane */
*::-webkit-scrollbar { width: 6px; height: 6px; }
*::-webkit-scrollbar-track { background: transparent; }
*::-webkit-scrollbar-thumb { background: color-mix(in srgb, var(--ui-base) 20%, transparent); border-radius: 999px; }

/* Pause infinite CSS animations during deterministic frame capture */
*, *::before, *::after { animation: none !important; transition: none !important; }

* { box-sizing: border-box; }
html, body {
  margin: 0; padding: 0; width: 100%; height: 100%;
  background: #010409;
  color: var(--ui-text-primary);
  font-family: var(--dt-font-sans);
  -webkit-font-smoothing: antialiased;
  overflow: hidden;
}

.hd-frame {
  width: 100%; height: 100%;
  display: flex; flex-direction: column;
  background: var(--ui-bg-chrome);
}

.hd-titlebar {
  height: 36px; flex: none;
  display: flex; align-items: center; gap: 10px;
  padding: 0 14px;
  background: var(--ui-bg-sidebar);
  border-bottom: 1px solid var(--ui-stroke-tertiary);
  font-size: 12px; color: var(--ui-text-secondary);
}

.hd-dots { display: flex; gap: 7px; margin-right: 6px; }
.hd-dots span { width: 11px; height: 11px; border-radius: 999px; display: block; }
.hd-dots span:nth-child(1) { background: #ff5f57; }
.hd-dots span:nth-child(2) { background: #febc2e; }
.hd-dots span:nth-child(3) { background: #28c840; }

.hd-crumb { font-weight: 600; color: var(--ui-text-primary); }
.hd-crumb-sep { opacity: 0.45; }
.hd-profile-pill {
  margin-left: auto;
  font-family: var(--dt-font-mono); font-size: 10.5px;
  padding: 2px 8px; border-radius: 999px;
  background: color-mix(in srgb, var(--ui-accent) 16%, transparent);
  border: 1px solid color-mix(in srgb, var(--ui-accent) 42%, transparent);
  color: color-mix(in srgb, var(--ui-accent) 70%, var(--ui-text-primary));
}

.hd-main {
  flex: 1; min-height: 0; display: flex; overflow: hidden;
}

.hd-nav {
  width: 172px; flex: none;
  background: var(--ui-bg-sidebar);
  border-right: 1px solid var(--ui-stroke-tertiary);
  padding: 10px 8px;
  display: flex; flex-direction: column; gap: 2px;
}

.hd-nav-item {
  display: flex; align-items: center; gap: 8px;
  padding: 6px 10px; border-radius: 6px;
  font-size: 12px; color: var(--ui-text-secondary);
}
.hd-nav-item.active {
  background: var(--ui-row-active-background);
  color: var(--ui-text-primary); font-weight: 600;
}
.hd-nav-sec {
  font-size: 10px; font-weight: 600; letter-spacing: 0.06em;
  text-transform: uppercase; color: var(--ui-text-tertiary);
  padding: 10px 10px 4px;
}

.hd-content {
  flex: 1; min-width: 0; min-height: 0; overflow: hidden;
  display: flex; flex-direction: column;
  background: var(--ui-chat-surface-background);
}

.hd-right-pane {
  width: var(--hd-pane-w, 320px); flex: none;
  display: flex; flex-direction: column;
  background: var(--ui-bg-sidebar);
  border-left: 1px solid var(--ui-stroke-secondary);
}

.hd-tabs {
  height: 33px; flex: none;
  display: flex; align-items: stretch; gap: 2px;
  padding: 0 8px;
  border-bottom: 1px solid var(--ui-stroke-tertiary);
  background: var(--ui-bg-sidebar);
}
.hd-tab {
  display: inline-flex; align-items: center; gap: 6px;
  padding: 0 10px; font-size: 11.5px; color: var(--ui-text-secondary);
  border-bottom: 2px solid transparent;
}
.hd-tab.active {
  color: var(--ui-text-primary); font-weight: 600;
  border-bottom-color: var(--ui-accent);
}
.hd-pane-mount { flex: 1; min-height: 0; overflow: hidden; }

.hd-statusbar {
  height: 28px; flex: none;
  display: flex; align-items: center; justify-content: space-between;
  padding: 0 12px;
  background: var(--ui-bg-sidebar);
  border-top: 1px solid var(--ui-stroke-tertiary);
  font-size: 11px; color: var(--ui-text-secondary);
}
.hd-statusbar-left { display: flex; align-items: center; gap: 12px; }
.hd-statusbar-right { display: flex; align-items: center; gap: 10px; }

/* Chat column for split-view / workflow demo */
.hd-chat {
  flex: 1; min-width: 0; min-height: 0;
  display: flex; flex-direction: column;
  padding: 18px 22px 14px; gap: 12px; overflow: hidden;
}
.hd-msg { display: flex; flex-direction: column; gap: 6px; max-width: 100%; }
.hd-msg-user {
  align-self: flex-end; max-width: 86%;
  background: color-mix(in srgb, var(--ui-accent) 14%, var(--ui-bg-elevated));
  border: 1px solid color-mix(in srgb, var(--ui-accent) 34%, transparent);
  border-radius: 10px; padding: 9px 12px;
  font-size: 12.5px; line-height: 1.45; color: var(--ui-text-primary);
}
.hd-msg-role {
  font-size: 10.5px; font-weight: 600; color: var(--ui-text-tertiary);
  text-transform: uppercase; letter-spacing: 0.05em;
}
.hd-msg-bot {
  font-size: 12.5px; line-height: 1.5; color: color-mix(in srgb, var(--ui-base) 88%, transparent);
  display: flex; flex-direction: column; gap: 8px;
}
.hd-tool-chip {
  display: inline-flex; align-items: center; gap: 6px;
  padding: 4px 9px; border-radius: 6px; width: fit-content;
  background: var(--ui-bg-elevated);
  border: 1px solid var(--ui-stroke-secondary);
  font-family: var(--dt-font-mono); font-size: 11px;
  color: color-mix(in srgb, var(--ui-accent) 68%, var(--ui-text-primary));
}
.hd-tool-chip .dot { width: 6px; height: 6px; border-radius: 999px; background: var(--ui-success); }
.hd-tool-chip .dot.run { background: var(--ui-accent); }
.hd-tool-chip .dot.err { background: var(--dt-destructive); }
.hd-step-banner {
  margin-top: auto;
  display: flex; align-items: center; justify-content: space-between; gap: 10px;
  padding: 9px 12px; border-radius: 8px;
  background: linear-gradient(90deg, color-mix(in srgb, var(--ui-accent) 16%, transparent), color-mix(in srgb, var(--ui-success) 9%, transparent));
  border: 1px solid color-mix(in srgb, var(--ui-accent) 38%, transparent);
  font-size: 12px; color: var(--ui-text-primary);
}
.hd-step-badge {
  font-family: var(--dt-font-mono); font-size: 10.5px; font-weight: 700;
  padding: 2px 7px; border-radius: 999px;
  background: color-mix(in srgb, var(--ui-accent) 26%, transparent);
  color: color-mix(in srgb, var(--ui-accent) 60%, var(--ui-text-primary));
  flex: none;
}

/* Toast notification overlay for repo editor demo */
.hd-toast {
  position: fixed; bottom: 38px; right: 20px; z-index: 99;
  display: flex; align-items: center; gap: 8px;
  padding: 8px 13px; border-radius: 8px;
  background: color-mix(in srgb, var(--ui-success) 14%, var(--ui-bg-elevated));
  border: 1px solid color-mix(in srgb, var(--ui-success) 52%, transparent);
  color: color-mix(in srgb, var(--ui-success) 55%, var(--ui-text-primary)); font-size: 12px; font-weight: 500;
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.45);
}

/* Settings shell */
.hd-settings-wrap {
  max-width: 820px; margin: 0 auto; padding: 22px 28px; width: 100%;
}
.hd-settings-h1 { font-size: 17px; font-weight: 600; margin: 0 0 4px; }
.hd-settings-sub { font-size: 12px; color: var(--ui-text-secondary); margin: 0 0 16px; }
.hd-agent-settings {
  margin-top: 10px; padding-top: 14px;
  border-top: 1px solid var(--ui-stroke-tertiary);
}
.hd-agent-settings h3 { font-size: 12.5px; font-weight: 600; margin: 0 0 10px; color: var(--ui-text-primary); }
.hd-kv-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.hd-kv {
  border: 1px solid var(--ui-stroke-tertiary); border-radius: 7px;
  padding: 8px 10px; background: var(--ui-bg-elevated);
  display: flex; justify-content: space-between; align-items: center; font-size: 12px;
}
.hd-kv span:first-child { color: var(--ui-text-secondary); }
.hd-kv code { font-family: var(--dt-font-mono); font-size: 11px; color: var(--ui-text-primary); }
"""

# ---------------------------------------------------------------------------
# Shared Boot Helper (loads real /desktop/plugin.js and collects registrations)
# ---------------------------------------------------------------------------

BOOT_SNIPPET = r"""
  <script type="importmap">
  {
    "imports": {
      "@hermes/plugin-sdk": "/__harness/plugin-sdk.js",
      "react": "/__harness/react.js",
      "react/jsx-runtime": "/__harness/jsx-runtime.js"
    }
  }
  </script>
"""

SHARED_MOCK_DATA_JS = r"""
// ---------------------------------------------------------------------------
// /v2 fixtures (shapes of dashboard/schemas.py, checked by tests/test_desktop_plugin.py). One section per
// surface: each Unit edits only its own section. `bootPlugin` answers `/status` and `/v2/*` from here.
// ---------------------------------------------------------------------------
const V2_NOW = Date.now();
const V2_REPO = 'omnim-ai-factonio';
const V2_WS = 'omnim-ai-factonio-ui-v2-w2-thin-desktop-ui';
const V2_HEAD = '9c4e1a27d3b5f6a7c8d9e0f1a2b3c4d5e6f7a8b9';
const pf = (effective, source = 'default', value = null) => ({ value, inherited: effective, effective, source });
export const v2Action = (o) => ({ enabled: true, disabled_reason: null, method: 'POST', pins: {}, inputs: [], confirmation: 'confirm', accepts_idempotency_key: false, ...o });
const LAND = v2Action({
  kind: 'land_change', label: 'Land #352', consequence_label: `Merges change 352 of omnim-ai/factonio at ${V2_HEAD.slice(0, 7)} (squash).`,
  endpoint: '/land-change', pins: { repo: 'omnim-ai/factonio', change_id: 352, expected_head_sha: V2_HEAD, method: 'squash', workstream: V2_WS }, confirmation: 'hold_or_sha',
});

// ===== v2 fixtures: status (Beacon, capability gate) =====
export const V2_CAPABILITIES = [
  'arena_evaluate', 'countersign', 'harness_approve', 'harness_audit', 'land_change', 'metrics_history', 'panel_evaluate', 'publish_change',
  'record_decision', 'refresh_gate', 'repo_settings', 'trail_audit', 'workstream_archive', 'workstream_report', 'v2_events', 'v2_inbox',
  'v2_insights', 'v2_meta_taxonomy', 'v2_policy', 'v2_refresh', 'v2_repos', 'v2_trail', 'v2_trail_decisions', 'v2_workstreams',
];
export const V2_ATTENTION = {
  need_you_count: 4, running_count: 3, audit_count: 1, outside_need_you_count: null,
  preview: [{ kind: 'land_change', title: 'PR #352 is ready to land' }, { kind: 'reply_blocked', title: 'Choose where the sidebar keeps open units' },
    { kind: 'approve_design', title: 'Quota badge design' }, { kind: 'approve_harness', title: 'Harness commands changed in omnim-ai/factonio' }],
};
export const V2_STATUS = {
  ok: true, repos_count: 3, counts: { running: 3, blocked: 1, triage: 0, unresolved_attention: 4 }, models: {}, cross_model_warning: null,
  api_version: 1, capabilities: V2_CAPABILITIES, attention: V2_ATTENTION,
};

// ===== v2 fixtures: meta, events, refresh =====
export const V2_TAXONOMY = {
  version: '1',
  decision_types: [{ code: 'land_change', label: 'Change landed', category: 'gate', importance: 'key', aliases: ['merge_pr'] }],
  results: [{ code: 'pass', label: 'Pass', tone: 'ok' }, { code: 'merged', label: 'Merged', tone: 'ok' }, { code: 'reject', label: 'Reject', tone: 'bad' }],
  categories: [{ code: 'gate', label: 'Gate' }, { code: 'human', label: 'Human' }],
  stages: [{ code: 'build', label: 'Build' }, { code: 'mechanical_verification', label: 'Mechanical Verification' }, { code: 'ai_verification', label: 'AI Verification' }, { code: 'merge_gate', label: 'Merge Gate' }],
  workstream_statuses: [{ code: 'needs_you', label: 'Needs you' }, { code: 'attention', label: 'Attention' }, { code: 'in_progress', label: 'In progress' }, { code: 'waiting', label: 'Waiting' }, { code: 'done', label: 'Done' }],
  inbox_kinds: [['land_change', 'Land change'], ['approve_design', 'Approve design'], ['approve_harness', 'Approve harness'], ['reply_blocked', 'Reply to blocked card'],
    ['review_rejection', 'Review rejection'], ['publish_change', 'Publish change'], ['audit_finding', 'Audit finding']].map(([code, label]) => ({ code, label })),
  phases: [{ code: 'build', label: 'Build' }, { code: 'merge', label: 'Merge' }, { code: 'verify', label: 'Verify' }],
  card_phases: [['define', 'Define'], ['design', 'Design'], ['build', 'Build'], ['verify-code', 'Code Check'], ['verify-behavior', 'Behavior Check'],
    ['verify-formal', 'Formal Check']].map(([code, label]) => ({ code, label })),
};
export const V2_EVENTS_FIRST = { cursor: 'c1', reset: false, events: [] };
export const V2_REFRESH = { summaries_kicked: true, gate_refresh_kicked: false };

// ===== v2 fixtures: inbox (Unit 3) =====
// Four needs-you items (the V2_ATTENTION previews) and one being-handled rejection whose countersign waits on a retry;
// one open audit finding is counted (`summary.audit_count`), never listed.
const V2_LAND_ID = 'land_change-3f9a1c2b7d4e5f60';
const V2_REPLY_ID = 'reply_blocked-7a2e4c91d0b35f86';
const V2_DESIGN_ID = 'approve_design-2c5f8e0a91b4d736';
const V2_WS_RATE = 'acme-payments-api-rate-limit-i42';
const V2_HARNESS_ID = 'approve_harness-8c1d0e7a2b9f4a63';
export const V2_INBOX = {
  scope: 'global', summary: V2_ATTENTION, version: 'i1',
  items: [{
    id: V2_LAND_ID, kind: 'land_change', needs_you: true, title: 'PR #352 is ready to land',
    sentence: 'A verified Change with a green Merge Gate waits for you to land it.', context: 'UI-v2 Wave 2: thin desktop UI', workstream: V2_WS,
    unit_key: 'pr:352', repo: V2_REPO, card_id: 't_9c9cc2a2', created_ms: V2_NOW - 600000, deep_link: `/v2/workstreams/${V2_WS}`, actions: [LAND], in_session: null,
  }, {
    id: V2_REPLY_ID, kind: 'reply_blocked', needs_you: true, title: 'Choose where the sidebar keeps open units',
    sentence: 'A Design card is blocked on a question only you can answer.', context: 'Per session, or one set shared by every session?', workstream: V2_WS,
    unit_key: null, repo: V2_REPO, card_id: 't_1c246b01', created_ms: V2_NOW - 900000, deep_link: `/v2/workstreams/${V2_WS}`, actions: [], in_session: null,
  }, {
    id: V2_DESIGN_ID, kind: 'approve_design', needs_you: true, title: 'Quota badge design',
    sentence: 'A design waits for your approval before Build starts.', context: 'Token-bucket rate limiting for /v1/events', workstream: V2_WS_RATE,
    unit_key: null, repo: 'acme-payments-api', card_id: 't_des42', created_ms: V2_NOW - 1000000, deep_link: `/v2/workstreams/${V2_WS_RATE}`, actions: [], in_session: null,
  }, {
    id: V2_HARNESS_ID, kind: 'approve_harness', needs_you: true, title: 'Harness commands changed in omnim-ai/factonio',
    sentence: 'The live .factonio/ harness is not approved; Mechanical Verification waits for you.', context: 'Two commands were added since the last approval.', workstream: null,
    unit_key: null, repo: V2_REPO, card_id: null, created_ms: V2_NOW - 1200000, deep_link: `/v2/repos/${V2_REPO}/harness`, actions: [v2Action({
      kind: 'approve_harness', label: 'Approve harness', consequence_label: 'Approves the reviewed .factonio/ command digest feedbeef00 of omnim-ai-factonio for Mechanical Verification.',
      endpoint: `/repos/${V2_REPO}/harness/approve`, pins: { expected_digest: 'feedbeef00' }, confirmation: 'hold_or_sha',
    })], in_session: null,
  }, {
    id: 'review_rejection-51b7e09c3a2d8f14', kind: 'review_rejection', needs_you: false, title: 'Rail, Beacon popover and ::your-turn',
    sentence: 'Retry 2 of 4 is running.', context: 'Build Retry 2 of 4 is running; countersign opens when it ends.',
    workstream: V2_WS, unit_key: 'pr:356', repo: V2_REPO, card_id: 't_6e2a90b1', created_ms: V2_NOW - 2400000, deep_link: `/v2/workstreams/${V2_WS}`, actions: [v2Action({
      kind: 'countersign', label: 'Countersign', consequence_label: 'Accepts the rejected round of change 356 at 51b7e09 and sends it to the Merge Gate.',
      endpoint: '/countersign', enabled: false, disabled_reason: 'A Build retry is running; countersign opens when it ends.', accepts_idempotency_key: true,
    })], in_session: null,
  }],
};

// ===== v2 fixtures: workstreams + Unit Inspector (Unit 3) =====
const V2_CHANGE = { forge: 'github', change_id: 352, url: null, head_sha: V2_HEAD };
const V2_UNIT = { key: 'pr:352', title: 'v2 client foundation', state: 'gate_wait', spine: ['pass', 'pass', 'pass', 'pass'], badge: 'Ready to land', tone: 'warn',
  change: V2_CHANGE, featured_stage: 'merge_gate', status_line: 'Land #352', active_seconds: 4300, live_anchors_ms: [],
  need: { item_id: V2_LAND_ID, kind: 'land_change' } };
const V2_SUMMARY = {
  workstream: V2_WS, title: 'UI-v2 Wave 2: thin desktop UI', repo: V2_REPO, mode: 'feature', status: 'needs_you', status_label: 'Needs you', tone: 'warn',
  framing: { define: 'done', design: 'done' }, planned_units: 7, done_units: 1, running_count: 1, needs_you_count: 2, audit_count: 1,
  latest_activity_ms: V2_NOW - 600000, created_ms: V2_NOW - 86400000, version: 'w1',
  needs: [{ item_id: V2_LAND_ID, kind: 'land_change', title: 'PR #352 is ready to land', unit_key: 'pr:352' },
    { item_id: V2_REPLY_ID, kind: 'reply_blocked', title: 'Choose where the sidebar keeps open units', unit_key: null }],
  framing_need: { item_id: V2_REPLY_ID, kind: 'reply_blocked' }, framing_active: null, in_session: null,
  units: [V2_UNIT, { key: 'pr:356', title: 'Rail, Beacon popover and ::your-turn', state: 'running', spine: ['running', 'pending', 'fail', 'pending'],
    badge: 'Retry 2 of 4', tone: 'info', change: { ...V2_CHANGE, change_id: 356 }, featured_stage: 'build',
    status_line: 'Build Retry 2 of 4 is running; countersign opens when it ends.', active_seconds: 1500, live_anchors_ms: [V2_NOW - 252000], need: null }],
};
const V2_SUMMARY_DONE = {
  ...V2_SUMMARY, workstream: 'omnim-ai-factonio-ws6-stack-matrix', title: 'WS-6: stack support matrix', status: 'done', status_label: 'Done', tone: 'ok',
  planned_units: 3, done_units: 3, running_count: 0, needs_you_count: 0, audit_count: 0, created_ms: V2_NOW - 172800000, version: 'w2', needs: [], framing_need: null,
  units: [{ key: 'pr:350', title: 'README stack support matrix', state: 'merged', spine: ['pass', 'pass', 'pass', 'pass'], badge: 'Merged', tone: 'ok',
    change: { ...V2_CHANGE, change_id: 350 }, featured_stage: 'merge_gate', status_line: 'Merged', active_seconds: 3900, live_anchors_ms: [], need: null }],
};
const V2_SUMMARY_DESIGN = {
  ...V2_SUMMARY_DONE, workstream: V2_WS_RATE, title: 'Token-bucket rate limiting for /v1/events', repo: 'acme-payments-api',
  status: 'needs_you', status_label: 'Needs you', tone: 'warn', framing: { define: 'done', design: 'awaiting' }, planned_units: null, done_units: 0,
  needs_you_count: 1, needs: [{ item_id: V2_DESIGN_ID, kind: 'approve_design', title: 'Quota badge design', unit_key: null }],
  framing_need: { item_id: V2_DESIGN_ID, kind: 'approve_design' },
  latest_activity_ms: V2_NOW - 1000000, created_ms: V2_NOW - 3600000, version: 'w3', units: [],
};
export const V2_WORKSTREAMS = {
  scope: 'global', workstreams: [V2_SUMMARY, V2_SUMMARY_DESIGN, V2_SUMMARY_DONE], next_cursor: null, has_more: false, total_count: 3,
  counts: { needs_you: 2, attention: 0, in_progress: 0, waiting: 0, done: 1 },
};
const { needs: _v2Needs, framing_need: _v2FramingNeed, framing_active: _v2FramingActive, in_session: _v2InSession, ...V2_SUMMARY_FIELDS } = V2_SUMMARY;
export const V2_WORKSTREAM_DETAIL = {
  ...V2_SUMMARY_FIELDS, arenas: [], framing_cards: [], actions: [], units: [{
    ...V2_UNIT, fast_path: false, retry: null,
    stage_flow: [
      { stage: 'build', label: 'Build', status: 'pass', started_ms: V2_NOW - 7200000, ended_ms: V2_NOW - 5400000 },
      { stage: 'mechanical_verification', label: 'Mechanical Verification', status: 'pass', started_ms: V2_NOW - 5400000, ended_ms: V2_NOW - 4800000 },
      { stage: 'ai_verification', label: 'AI Verification', status: 'pass', started_ms: V2_NOW - 4800000, ended_ms: V2_NOW - 3600000 },
      { stage: 'merge_gate', label: 'Merge Gate', status: 'pass', started_ms: V2_NOW - 3600000, ended_ms: V2_NOW - 600000 },
    ],
    checks: [{ group: 'desktop', name: 'desktop-test', state: 'pass', url: null, repro_command: 'bun run desktop:test', duration_seconds: 41.2 }],
    merge_gate: { state: 'pass', method: 'squash', head_sha: V2_HEAD, cells: [{ key: 'ci', label: 'CI', state: 'ok', value: 'Passed' }, { key: 'reviews', label: 'Reviews', state: 'ok', value: 'Approved' },
      { key: 'branch', label: 'Branch', state: 'ok', value: 'Up to date' }], snapshot_ms: V2_NOW - 60000, stale: false },
    rounds: [{ index: 1, started_ms: V2_NOW - 7200000, ended_ms: V2_NOW - 3600000, duration_seconds: 3600, verdicts: { 'verify-code': 'pass', 'verify-behavior': 'pass' }, cards: [
      { id: 't_9c9cc2a2', phase: 'build', title: '[build] v2 client foundation', status: 'done', verdict: null, vendor: 'anthropic', model_short: 'claude-sonnet-5-5', active_seconds: 3400, anchor_epoch_ms: null, panel_id: null },
      { id: 't_53ba982e', phase: 'verify-code', title: '[verify:code] #352', status: 'done', verdict: 'pass', vendor: 'openai', model_short: 'gpt-6.1', active_seconds: 900, anchor_epoch_ms: null, panel_id: null },
    ] }],
    panel: null, countersign: null, actions: [LAND], active_seconds: 4300, wall_seconds: 3600, anchor_epoch_ms: null, live_anchors_ms: [],
  }],
};
const { needs: _v2DesignNeeds, framing_need: _v2DesignFramingNeed, framing_active: _v2DesignFramingActive, in_session: _v2DesignInSession,
  ...V2_SUMMARY_DESIGN_FIELDS } = V2_SUMMARY_DESIGN;
export const V2_WORKSTREAM_DETAIL_RATE = { ...V2_SUMMARY_DESIGN_FIELDS, arenas: [], framing_cards: [], actions: [], units: [] };

// ===== v2 fixtures: ledger (Unit 4) =====
const ledgerItem = (o) => ({
  ts: new Date(o.ts_ms).toISOString(), code: o.canonical_code, kind: o.canonical_code, category: 'gate', importance: 'key', result: null,
  result_label: 'Recorded', result_tone: 'info', actor: 'orchestrator', actor_kind: 'system', workstream: V2_WS, repo: V2_REPO, repo_registered: true,
  card_id: null, phase: null, evidence: {}, supersedes_id: null, superseded_by: [], is_superseded: false, flagged: false, flag_kinds: [], ...o,
});
export const V2_TRAIL = {
  items: [
    ledgerItem({ id: 'd_v2fixture0003', ts_ms: V2_NOW - 300000, canonical_code: 'note', label: 'Note', category: 'human', actor: 'human', actor_kind: 'human', phase: 'merge', why: 'Checked the Insights capture against the prototype at 1240px.', evidence: { screenshot: 'docs/images/dashboard.png' } }),
    ledgerItem({ id: 'd_v2fixture0001', ts_ms: V2_NOW - 900000, canonical_code: 'land_change', label: 'Change landed', result: 'merged', result_label: 'Merged', result_tone: 'ok', card_id: 't_9c9cc2a2', phase: 'merge', why: 'PR #351 merged after every gate passed.', evidence: { change_id: 351, head_sha: '06c2ff04' } }),
    ledgerItem({ id: 'd_v2fixture0002', ts_ms: V2_NOW - 86400000 - 3600000, canonical_code: 'override_code_check', label: 'Override', category: 'human', importance: 'attention', actor: 'human', actor_kind: 'human', result_tone: 'warn', result_label: 'Override', phase: 'verify', why: 'Accepted a flaky e2e timeout on PR #349.', evidence: { failing_check: 'e2e-linux' }, flagged: true, flag_kinds: ['weak_evidence'] }),
  ],
  next_cursor: null, has_more: false, total_count: 3,
  facets: { by_category: { gate: 1, human: 2 }, by_repo: { [V2_REPO]: 3 }, by_result_tone: { ok: 1, info: 1, warn: 1 }, by_actor_kind: { system: 1, human: 2 } },
};

// `GET /v2/trail?workstream=<ws>&unit=pr:352&preset=human&limit=20`: the Inspector's `Decisions on this unit`.
export const V2_UNIT_TRAIL = { ...V2_TRAIL, total_count: 2, facets: { by_category: { human: 2 }, by_repo: { [V2_REPO]: 2 }, by_result_tone: { ok: 1, info: 1 }, by_actor_kind: { human: 2 } },
  items: [
    ledgerItem({ id: 'd_v2fixture0005', ts_ms: V2_NOW - 300000, canonical_code: 'note', label: 'Note', category: 'human', actor: 'tozes', actor_kind: 'human', card_id: 't_9c9cc2a2', phase: 'merge', why: 'Checked the Work tab capture against the prototype at 1440 px; ready to land.' }),
    ledgerItem({ id: 'd_v2fixture0004', ts_ms: V2_NOW - 5400000, canonical_code: 'reply', label: 'Reply', category: 'human', actor: 'tozes', actor_kind: 'human', card_id: 't_9c9cc2a2', phase: 'build', why: 'Keep the live feed cursor in memory; the server owns replay.' }),
  ] };

// ===== v2 fixtures: insights (Unit 4) =====
// 30 daily buckets; the tiles are the window totals the server folds from them (value, previous window, delta).
const insightsBuckets = Array.from({ length: 30 }, (_, i) => {
  const units = 5 + ((i * 7) % 4);
  const codePass = Math.max(0, units - (i % 9 === 0 ? 1 : 0));
  const behPass = Math.max(0, units - (i % 7 === 3 ? 1 : 0));
  return {
    start_ms: V2_NOW - (30 - i) * 86400000, end_ms: V2_NOW - (29 - i) * 86400000,
    code_check: { pass: codePass, total: units }, behavior_check: { pass: behPass, total: units },
    escapes: { escaped: i === 11 || i === 23 ? 1 : 0, verified: units }, retries: { retries: i % 3 === 0 ? 1 : 0, units },
    workstreams_started: [1, 0, 1, 1, 0, 1][i % 6] + (i % 10 === 4 ? 1 : 0),
  };
});
const sumOf = (f) => insightsBuckets.reduce((n, b) => n + f(b), 0);
const insightsTile = (key, label, num, den, previous) => {
  const value = den ? num / den : null;
  return { key, label, value, previous, delta: value !== null && previous !== null ? value - previous : null, numerator: num, denominator: den };
};
const unitsTotal = sumOf(b => b.retries.units);
export const V2_INSIGHTS = {
  range: '30d', repo: null, generated_ms: V2_NOW, buckets: insightsBuckets,
  tiles: [
    insightsTile('code_check_pass_rate', 'Code Check pass rate', sumOf(b => b.code_check.pass), sumOf(b => b.code_check.total), 0.86),
    insightsTile('behavior_check_pass_rate', 'Behavior Check pass rate', sumOf(b => b.behavior_check.pass), sumOf(b => b.behavior_check.total), 0.9),
    insightsTile('escape_rate', 'Escape rate', sumOf(b => b.escapes.escaped), sumOf(b => b.escapes.verified), 0.03),
    insightsTile('avg_retries', 'Avg retries per unit', sumOf(b => b.retries.retries), unitsTotal, 0.14),
    { ...insightsTile('workstreams_count', 'Workstreams started', sumOf(b => b.workstreams_started), 1, 18), denominator: 1 },
  ],
  phase_durations: [
    { phase: 'define', label: 'Define', median_seconds: 370, p90_seconds: 842, count: 18 },
    { phase: 'design', label: 'Design', median_seconds: 1260, p90_seconds: 2400, count: 6 },
    { phase: 'build', label: 'Build', median_seconds: 1800, p90_seconds: 5400, count: unitsTotal },
    { phase: 'verify-code', label: 'Code Check', median_seconds: 540, p90_seconds: 1320, count: unitsTotal },
    { phase: 'verify-behavior', label: 'Behavior Check', median_seconds: 780, p90_seconds: 1800, count: unitsTotal },
  ],
};

// ===== v2 fixtures: repositories, policy and settings (Unit 5) =====
const V2_POLICY_DEFAULTS = {
  merge_policy: pf('ask', 'global', 'ask'), merge_method: pf('squash'), publish_policy: pf('ask', 'global', 'ask'), max_retries: pf(3),
  gate_verify_on_ci: pf('auto'), overlap_rebase_policy: pf('strict'), default_rigor: pf('standard'), design_provider: pf('hermes'), design_approval: pf('ask'),
  o11y_check: pf('off'), flag_audit: pf('off'),
};
// A repository field inheriting the global level, one set on the repository, one with an unreadable stored value.
const inh = (field) => ({ ...field, value: null, inherited: field.effective });
const own = (value, field) => ({ value, inherited: field.effective, effective: value, source: 'repo' });
const bad = (value, field) => ({ value, inherited: field.effective, effective: field.effective, source: 'invalid' });
const V2_REPO_INHERIT = Object.fromEntries(Object.entries(V2_POLICY_DEFAULTS).map(([k, f]) => [k, inh(f)]));
const V2_DIGEST = 'a3f9c2d17e5b40c8916f2a7d3e0b5c4f';
const harnessAction = (slug, o) => v2Action({ endpoint: `/repos/${slug}/harness/approve`, ...o });
const V2_HARNESS_OK = {
  present: true, approved: true, reason: null, live_digest: 'feedbeef00c0ffee', approved_digest: 'feedbeef00c0ffee', approved_at: '2026-12-02T10:00:00Z',
  approved_by: 'tozes', commands: ['bun test', 'bunx tsc --noEmit', 'bunx oxlint .'], added_commands: [], removed_commands: [], actions: [],
};
export const V2_REPOS = {
  defaults: V2_POLICY_DEFAULTS,
  repos: [{
    slug: V2_REPO, repo: 'omnim-ai/factonio', forge: 'github', host: null, url: null, default_branch: 'main', has_required_checks: true,
    ...V2_REPO_INHERIT, merge_policy: own('auto', V2_POLICY_DEFAULTS.merge_policy), models: {},
    harness: {
      present: true, approved: false, reason: 'the live .factonio/ commands differ from the approved digest', live_digest: V2_DIGEST,
      approved_digest: 'feedbeef00c0ffee', approved_at: '2026-12-07T09:30:00Z', approved_by: 'tozes',
      commands: ['python3 tools/run_tests.py', 'uvx ruff check .', 'bun run desktop:test', 'bun run desktop:mutation'],
      added_commands: ['bun run desktop:mutation'], removed_commands: ['node --check desktop/plugin.js'],
      actions: [
        harnessAction(V2_REPO, { kind: 'approve_harness', label: 'Approve harness', consequence_label: `Approves the reviewed .factonio/ command digest ${V2_DIGEST.slice(0, 12)} of ${V2_REPO} for Mechanical Verification.`, pins: { expected_digest: V2_DIGEST }, confirmation: 'hold_or_sha' }),
        harnessAction(V2_REPO, { kind: 'revoke_harness', label: 'Revoke harness approval', consequence_label: `Revokes the harness approval of ${V2_REPO}; Mechanical Verification stops until it is re-approved.`, pins: { revoke: true } }),
      ],
    },
  }, {
    slug: 'acme-payments-api', repo: 'acme/payments-api', forge: 'github', host: null, url: null, default_branch: 'main', has_required_checks: true,
    ...V2_REPO_INHERIT, publish_policy: own('auto', V2_POLICY_DEFAULTS.publish_policy), max_retries: own(5, V2_POLICY_DEFAULTS.max_retries), models: {},
    harness: V2_HARNESS_OK,
  }, {
    slug: 'platform-web', repo: 'platform/web', forge: 'gitlab', host: 'gitlab.internal', url: null, default_branch: 'develop', has_required_checks: false,
    ...V2_REPO_INHERIT, default_rigor: own('high', V2_POLICY_DEFAULTS.default_rigor), merge_method: bad('fast', V2_POLICY_DEFAULTS.merge_method), models: {},
    harness: { ...V2_HARNESS_OK, commands: ['pnpm test', 'pnpm lint'] },
  }],
};
const model = (effective, vendor, effort = null) => ({ value: effective, inherited: null, effective, source: 'global', vendor, model_short: effective.split('/').pop(), reasoning_effort: effort, reasoning_effort_source: effort === null ? 'default' : 'global' });
export const V2_POLICY = {
  defaults: V2_POLICY_DEFAULTS, precedence: ['repo', 'global', 'default'],
  phase_models: {
    define: model('anthropic/claude-opus-5-5', 'anthropic'), design: model('anthropic/claude-sonnet-5-5', 'anthropic', 'xhigh'), build: model('anthropic/claude-sonnet-5-5', 'anthropic'),
    verify: model('openai/gpt-6.1', 'openai'), watchdog: model('google/gemini-4-flash', 'google'),
  },
  verify_panel: { source: 'global', valid: true, warning: null, advisories: [], members: [{ label: 'openai/gpt-6.1', vendor: 'openai', model_short: 'gpt-6.1', reasoning_effort: 'high' }, { label: 'google/gemini-4-pro', vendor: 'google', model_short: 'gemini-4-pro', reasoning_effort: null }] },
  watchdog: { interval_minutes: 5, stale_heartbeat_minutes: 30, initial_progress_minutes: 15 },
  telemetry: {
    otlp_export: { value: 'both', inherited: 'off', effective: 'both', source: 'global' },
    otlp_endpoint: { value: 'http://localhost:4318', effective: 'http://localhost:4318/v1/traces', source: 'global' },
    file_sink: 'default', sinks: ['file', 'http'], auth_header_env: ['OTEL_EXPORTER_OTLP_TRACES_HEADERS', 'OTEL_EXPORTER_OTLP_HEADERS'],
    auth_headers_configured: 1, warnings: [],
  },
  doctor: {
    ok: false, failing: ['GitLab CLI signed in'], warnings_count: 1,
    checks: [{ name: 'Kanban database', ok: true }, { name: 'GitHub CLI signed in', ok: true }, { name: 'GitLab CLI signed in', ok: false }, { name: 'Decision trail', ok: true }, { name: 'Worker profile', ok: true }],
  },
};

// ===== v2 fixtures: rail, Beacon popover and ::your-turn (Unit 6) =====
// The focused session `sess_demo` watches four workstreams (the done one hides under Active). A scene may answer
// any `/status` or `/v2/*` read itself through `window.__fcV2Scene(route, query)` (sidebar and workflow scenes).
export const RAIL_SESSION = 'sess_demo';
const RAIL_LABEL = { needs_you: 'Needs you', attention: 'Attention', in_progress: 'In progress', waiting: 'Waiting', done: 'Done' };
const RAIL_TONE = { needs_you: 'warn', attention: 'bad', in_progress: 'info', waiting: 'muted', done: 'ok' };
const RAIL_STAGES = [['build', 'Build'], ['mechanical_verification', 'Mechanical Verification'], ['ai_verification', 'AI Verification'], ['merge_gate', 'Merge Gate']];
export const RAIL_TAXONOMY = V2_TAXONOMY;
/** The served `featured_stage` rule, for fixtures only: first running, else fail, else warn, else furthest reached. */
const railFeatured = (spine) => {
  for (const want of ['running', 'fail', 'warn']) { const at = spine.indexOf(want); if (at >= 0) return RAIL_STAGES[at][0]; }
  const reached = spine.map((s, i) => [s, i]).filter(([s]) => s !== 'pending' && s !== 'skipped');
  return reached.length ? RAIL_STAGES[reached[reached.length - 1][1]][0] : 'build';
};
/** The served `status_line` of a fixture unit without an inbox item (state word, or the running stage label). */
const railLine = (state, spine) => ({ queued: 'Queued', merged: 'Merged', gate_wait: 'Waiting on CI' })[state]
  ?? (state === 'running' ? RAIL_STAGES.find(([stage]) => stage === railFeatured(spine))[1] : RAIL_LABEL.in_progress);
/** A unit summary; a running unit's live anchor started `live` seconds ago (its detail serves the same timers). */
export const railUnit = (key, title, state, spine, { live = 60, ...o } = {}) => ({ key, title, state, spine, badge: RAIL_LABEL.in_progress,
  tone: 'info', change: null, featured_stage: railFeatured(spine), status_line: railLine(state, spine), active_seconds: 0,
  live_anchors_ms: state === 'running' ? [V2_NOW - live * 1000] : [], need: null, ...o });
export const railWs = (workstream, title, status, units, o = {}) => ({
  workstream, title, repo: V2_REPO, mode: 'feature', status, status_label: RAIL_LABEL[status], tone: RAIL_TONE[status],
  framing: { define: 'done', design: 'done' }, planned_units: units.length, done_units: units.filter(u => u.state === 'merged').length,
  running_count: units.filter(u => u.state === 'running').length, needs_you_count: 0, audit_count: 0, latest_activity_ms: V2_NOW - 60000,
  created_ms: V2_NOW - 86400000, version: `rw-${workstream}`, needs: [], framing_need: null, framing_active: null, in_session: null, units, ...o,
});
/** `{scope, workstreams, counts}` with served per-status counts of the whole list. */
export const railList = (scope, workstreams) => ({
  scope, workstreams, next_cursor: null, has_more: false, total_count: workstreams.length,
  counts: Object.fromEntries(Object.keys(RAIL_LABEL).map(s => [s, workstreams.filter(w => w.status === s).length])),
});
/** A detail payload: each unit's 4 stages from its spine (`mins` ago per stage start) and its summary's timers;
 * `timing[key].served` adds that unit's served rounds, checks, Merge Gate, retry; `extra` adds framing cards and arenas. */
export function railDetail({ needs: _needs, framing_need: _framingNeed, framing_active: _framingActive, in_session: _inSession, ...summary }, timing = {}, extra = {}) {
  return {
    ...summary, arenas: [], framing_cards: [], actions: [], ...extra,
    units: summary.units.map(u => {
      const t = timing[u.key] || {};
      const starts = t.starts || [140, 110, 80, 40];
      return { ...u,
        stage_flow: RAIL_STAGES.map(([stage, label], i) => ({ stage, label, status: u.spine[i],
          started_ms: u.spine[i] === 'pending' ? null : V2_NOW - starts[i] * 60000,
          ended_ms: ['pending', 'running'].includes(u.spine[i]) ? null : V2_NOW - (starts[i + 1] ?? 4) * 60000 })),
        fast_path: false, retry: null, checks: [], merge_gate: null, rounds: [], panel: null, countersign: null, actions: [], wall_seconds: t.wall ?? 2400,
        anchor_epoch_ms: u.live_anchors_ms[0] ?? null, ...t.served };
    }),
  };
}
export const railItem = (id, kind, needs, title, o = {}) => ({
  id, kind, needs_you: needs, title, sentence: o.sentence || title, context: o.context ?? null, workstream: o.workstream ?? null, unit_key: o.unit_key ?? null,
  repo: o.repo ?? V2_REPO, card_id: null, created_ms: V2_NOW - (o.ago ?? 10) * 60000, deep_link: o.workstream ? `/v2/workstreams/${o.workstream}` : '/v2/inbox', actions: [], in_session: null,
});
/** A served card (`agoSecs` set: running since then, the live anchor). */
export const railCard = (id, phase, status, model, { agoSecs, ...o } = {}) => ({ id, phase, title: `[${phase}] ${id}`, status, verdict: null,
  vendor: model.startsWith('gpt') ? 'openai' : model.startsWith('gemini') ? 'google' : 'anthropic', model_short: model, active_seconds: 0,
  anchor_epoch_ms: agoSecs === undefined ? null : V2_NOW - agoSecs * 1000, panel_id: null, ...o });
export const railCheck = (group, name, state, secs, o = {}) => ({ group, name, state, url: null, repro_command: null, duration_seconds: secs, ...o });
/** One served round from its cards (`verdicts` of the decided ones). */
export const railRound = (index, cards, mins = [60, 20]) => ({ index, started_ms: V2_NOW - mins[0] * 60000, ended_ms: mins[1] === null ? null : V2_NOW - mins[1] * 60000,
  duration_seconds: mins[1] === null ? null : (mins[0] - mins[1]) * 60,
  verdicts: Object.fromEntries(cards.filter(c => c.verdict !== null).map(c => [c.phase, c.verdict])), cards });
/** The approved harness commands and the Formal outcome of a green Mechanical Verification. */
export const RAIL_MECH_PASS = [
  railCheck('harness', 'python3 tools/run_tests.py', 'pass', 214), railCheck('harness', 'uvx ruff check .', 'pass', 3),
  railCheck('harness', 'bun run desktop:test', 'pass', 41), railCheck('formal', 'Formal', 'pass', 12),
];
export const railCi = (state) => ['test-core', 'test-desktop', 'lint', 'mutation'].map((n, i) => railCheck('ci', n, state, 180 + i * 47));
export const railGate = (state, head) => ({ state, method: 'squash', head_sha: head, snapshot_ms: V2_NOW - 45000, stale: false, cells: [
  { key: 'ci', label: 'CI', state: 'ok', value: 'Passed' }, { key: 'reviews', label: 'Reviews', state: 'ok', value: 'Approved' },
  { key: 'branch', label: 'Branch', state: 'ok', value: 'Up to date' }] });
export const railInbox = (scope, items, outside = 0) => {
  const need = items.filter(i => i.needs_you);
  return { scope, version: `ri-${items.length}`, items, summary: { need_you_count: need.length, running_count: 0, audit_count: 0, preview: need.slice(0, 5).map(i => ({ kind: i.kind, title: i.title })),
    outside_need_you_count: scope === 'session' ? outside : null } };
};
const RW_UI = 'omnim-ai-factonio-ui-v2-w2';
const RW_PILL = 'omnim-ai-factonio-status-pill';
const RW_CHK = 'omnim-ai-factonio-checkout-retry';
const RW_TRAIL = 'omnim-ai-factonio-trail-keyset';
const RW_CACHE = 'omnim-ai-factonio-cache-miss-spike';
const P = 'pass';
const RAIL_LAND_ID = `land_change:${V2_REPO}:352`;
const RAIL_DESIGN_ID = `approve_design:${V2_REPO}:pill`;
const RAIL_REPLY_ID = `reply_blocked:${V2_REPO}:idem`;
const RAIL_RETRY_LINE = 'Retry 2 of 4 is queued; countersign opens when it ends.';
/** The served design decisions (`approve_design` / `request_design_revision`): a Why form posted to `/trail/decisions`. */
const designAction = (kind, label, consequence_label, workstream) => v2Action({ kind, label, consequence_label, endpoint: '/trail/decisions',
  pins: { decision: kind, phase: 'design', workstream, card_id: 't_des_pill' },
  inputs: [{ name: 'why', label: 'Why', type: 'multiline', required: true, max_length: 4000 }] });
export const railDesignActions = (workstream) => [
  designAction('approve_design', 'Approve design', 'Records the design as approved; Build may start.', workstream),
  designAction('request_design_revision', 'Request revision', 'Records a design revision request; the design is reworked before Build.', workstream)];
export const RAIL_WORKSTREAMS = railList('session', [
  railWs(RW_UI, 'UI-v2 Wave 2: thin desktop UI', 'needs_you', [
    railUnit('pr:352', 'Client foundation: live feed and executor', 'gate_wait', [P, P, P, P], { badge: 'Ready to land', tone: 'warn',
      change: { forge: 'github', change_id: 352, url: null, head_sha: V2_HEAD }, status_line: 'Land #352', active_seconds: 5200,
      need: { item_id: RAIL_LAND_ID, kind: 'land_change' } }),
    railUnit('pr:354', 'Session watch rail and Beacon popover', 'running', [P, P, 'running', 'pending'], { live: 252, active_seconds: 1500,
      status_line: 'AI Verification · Code 1/1 · Behavior 0/1', change: { forge: 'github', change_id: 354, url: null, head_sha: V2_HEAD } }),
    railUnit('pr:355', 'Ledger and Insights', 'running', ['running', 'pending', 'pending', 'pending'], { live: 610,
      status_line: 'Build · claude-sonnet-5-5' }),
    railUnit('branch:repos', 'Repositories and policy', 'queued', ['pending', 'pending', 'pending', 'pending'], { badge: 'Queued', tone: 'muted' }),
  ], { needs_you_count: 1, needs: [{ item_id: RAIL_LAND_ID, kind: 'land_change', title: 'PR #352 is ready to land', unit_key: 'pr:352' }] }),
  railWs(RW_PILL, 'Status-bar pill redesign', 'needs_you', [], { framing: { define: 'done', design: 'awaiting' }, planned_units: null,
    needs_you_count: 1, needs: [{ item_id: RAIL_DESIGN_ID, kind: 'approve_design', title: 'Status-bar pill design', unit_key: null }],
    framing_need: { item_id: RAIL_DESIGN_ID, kind: 'approve_design' } }),
  railWs(RW_CHK, 'Idempotent checkout retries', 'attention', [
    railUnit('pr:68', 'Retry declined card captures', 'attention', [P, P, 'fail', 'pending'], { badge: 'Retry 2 of 4', tone: 'bad',
      status_line: RAIL_RETRY_LINE, change: { forge: 'github', change_id: 68, url: null, head_sha: V2_HEAD } }),
    railUnit('branch:idem', 'Idempotency keys for capture retries', 'needs_input', ['warn', 'pending', 'pending', 'pending'], {
      status_line: 'Reply to blocked card', need: { item_id: RAIL_REPLY_ID, kind: 'reply_blocked' } }),
  ], { needs_you_count: 1, needs: [{ item_id: RAIL_REPLY_ID, kind: 'reply_blocked', title: 'Choose where idempotency keys are stored',
    unit_key: 'branch:idem' }] }),
  railWs(RW_TRAIL, 'Trail keyset pagination', 'in_progress', [
    railUnit('pr:47', 'Keyset cursor for the trail', 'merged', [P, P, P, P], { badge: 'Merged', tone: 'ok' }),
    railUnit('pr:49', 'Decision type registry', 'merged', [P, P, P, P], { badge: 'Merged', tone: 'ok' }),
    railUnit('pr:51', 'Server facets', 'merged', [P, P, P, P], { badge: 'Merged', tone: 'ok' }),
    railUnit('pr:53', 'Change feed cursor', 'running', [P, 'running', 'pending', 'pending'], { live: 95, active_seconds: 2100,
      status_line: 'Mechanical Verification · Harness 2/4' }),
  ]),
  railWs(RW_CACHE, 'Cache-miss spike investigation', 'done', [], { mode: 'investigate', framing: { define: 'done', design: null }, planned_units: 0 }),
]);
export const RAIL_INBOX = railInbox('session', [
  { ...railItem(RAIL_LAND_ID, 'land_change', true, 'PR #352 is ready to land', { workstream: RW_UI, unit_key: 'pr:352', context: 'UI-v2 Wave 2: thin desktop UI',
    sentence: 'A verified Change with a green Merge Gate waits for you to land it.' }), actions: [{ ...LAND, pins: { ...LAND.pins, workstream: RW_UI } }] },
  { ...railItem(RAIL_DESIGN_ID, 'approve_design', true, 'Status-bar pill design', { workstream: RW_PILL, context: 'Status-bar pill redesign', ago: 25,
    sentence: 'A design waits for your approval before Build starts.' }), actions: railDesignActions(RW_PILL) },
  railItem(RAIL_REPLY_ID, 'reply_blocked', true, 'Choose where idempotency keys are stored', { workstream: RW_CHK, unit_key: 'branch:idem', ago: 40,
    context: 'Per payment intent, or one key per capture attempt?', sentence: 'A Build card is blocked on a question only you can answer.' }),
  railItem(`review_rejection:${V2_REPO}:68`, 'review_rejection', false, 'Code Check rejected PR #68', { workstream: RW_CHK, unit_key: 'pr:68', ago: 50,
    context: RAIL_RETRY_LINE, sentence: RAIL_RETRY_LINE }),
], 1);
export const RAIL_GLOBAL_INBOX = railInbox('global', [
  RAIL_INBOX.items[0],
  railItem(`approve_harness:${V2_REPO}`, 'approve_harness', true, 'Harness commands changed in omnim-ai/factonio', { context: 'omnim-ai/factonio · Harness', ago: 20 }),
  ...RAIL_INBOX.items.slice(1),
].map(i => ({ ...i })));
// `GET /v2/workstreams?scope=global&status=in_progress`: this session's in-progress workstream plus another session's.
export const RAIL_RUNNING = railList('global', [
  railWs('acme-payments-api-rate-limit-i42', 'Token-bucket rate limiting for /v1/events', 'in_progress', [
    railUnit('pr:42', 'Token-bucket middleware and Retry-After', 'running', [P, P, 'running', 'pending'], { live: 140,
      status_line: 'AI Verification · Code 0/1 · Behavior 0/1' }),
    railUnit('branch:quota-badge', 'Live quota badge component', 'running', ['running', 'pending', 'pending', 'pending'], { live: 380,
      status_line: 'Build · claude-sonnet-5-5' }),
  ], { repo: 'acme-payments-api' }),
  ...RAIL_WORKSTREAMS.workstreams.filter(w => w.status === 'in_progress'),
]);
const railBuilt = (id, model, active) => railCard(id, 'build', 'done', model, { active_seconds: active });
const RAIL_REFRESH_GATE = v2Action({ kind: 'refresh_gate', label: 'Refresh gate', consequence_label: 'Re-reads the CI and review state of change 352 from the forge.',
  endpoint: `/changes/${V2_REPO}/352/refresh-gate`, pins: { expected_head_sha: V2_HEAD, workstream: RW_UI }, confirmation: 'none' });
export const RAIL_DETAILS = Object.fromEntries(RAIL_WORKSTREAMS.workstreams.map(w => [`/v2/workstreams/${w.workstream}`, railDetail(w, {
  'pr:352': { starts: [190, 150, 141, 96], wall: 7800, served: {
    checks: [...RAIL_MECH_PASS, ...railCi('pass')], merge_gate: railGate('pass', V2_HEAD), actions: [RAIL_REFRESH_GATE],
    rounds: [railRound(1, [railBuilt('t_9c9cc2a2', 'claude-sonnet-5-5', 3400),
      railCard('t_53ba982e', 'verify-code', 'done', 'gpt-6.1', { verdict: 'pass', active_seconds: 900 }),
      railCard('t_53ba982f', 'verify-behavior', 'done', 'gemini-4-pro', { verdict: 'pass', active_seconds: 1310 })], [190, 96])] } },
  'pr:354': { starts: [96, 58, 51, 4], served: {
    checks: RAIL_MECH_PASS, fast_path: true,
    rounds: [railRound(1, [railBuilt('t_e686e4e3', 'claude-sonnet-5-5', 2280),
      railCard('t_7ab97755', 'verify-code', 'done', 'gpt-6.1', { verdict: 'pass', active_seconds: 352 }),
      railCard('t_9eca521d', 'verify-behavior', 'running', 'gemini-4-pro', { active_seconds: 0, agoSecs: 252 })], [96, null])] } },
})]));
// `GET /v2/trail?workstream=<UI-v2 W2>&preset=human&limit=5`: the workstream's `Decisions` disclosure.
export const RAIL_TRAIL = { ...V2_TRAIL, total_count: 3, facets: { by_category: { human: 3 }, by_repo: { [V2_REPO]: 3 }, by_result_tone: { ok: 2, info: 1 }, by_actor_kind: { human: 3 } },
  items: [
    ledgerItem({ id: 'd_railfixture003', ts_ms: V2_NOW - 1500000, canonical_code: 'reply', label: 'Reply', category: 'human', actor: 'tozes', actor_kind: 'human', workstream: RW_UI, phase: 'build', why: 'One open set per chat; the sidebar remembers it across remounts.' }),
    ledgerItem({ id: 'd_railfixture002', ts_ms: V2_NOW - 7200000, canonical_code: 'approve_design', label: 'Design approved', category: 'human', actor: 'tozes', actor_kind: 'human', workstream: RW_UI, result: 'pass', result_label: 'Approved', result_tone: 'ok', phase: 'design', why: 'The 320 px previews read well in both themes.' }),
    ledgerItem({ id: 'd_railfixture001', ts_ms: V2_NOW - 86400000, canonical_code: 'approve_harness', label: 'Harness approved', category: 'human', actor: 'tozes', actor_kind: 'human', workstream: RW_UI, result: 'pass', result_label: 'Approved', result_tone: 'ok', phase: 'verify', why: 'Reviewed the four harness commands before Mechanical Verification.' }),
  ] };
export const RAIL_TRAIL_PATH = `/v2/trail?workstream=${RW_UI}&preset=human&limit=5`;
/** The units the sidebar scene opens (`ctx.storage` `rail.open` ids: workstream NUL unit key). */
export const RAIL_OPEN = [`${RW_UI}\u0000pr:352`];
export const RAIL_STATUS = { ...V2_STATUS, attention: { ...V2_ATTENTION, need_you_count: 4, running_count: 5, preview: RAIL_GLOBAL_INBOX.summary.preview } };
export const V2_RAIL_SCHEMAS = {
  [`/v2/workstreams?scope=session&session_id=${RAIL_SESSION}`]: 'WorkstreamListResponse', [`/v2/inbox?scope=session&session_id=${RAIL_SESSION}`]: 'InboxResponse',
  '/v2/workstreams?scope=global&status=in_progress': 'WorkstreamListResponse', [RAIL_TRAIL_PATH]: 'LedgerResponse',
  ...Object.fromEntries(Object.keys(RAIL_DETAILS).map(p => [p, 'WorkstreamDetailResponse'])),
};
/** Unit 6 answers: the scene override first, then the session-scoped and running reads and their details. */
export function v2RailFixture(route, query) {
  const scene = typeof globalThis.__fcV2Scene === 'function' ? globalThis.__fcV2Scene(route, query) : undefined;
  if (scene !== undefined) return scene;
  const q = new URLSearchParams(query);
  if (route === '/v2/workstreams' && q.get('scope') === 'session') return RAIL_WORKSTREAMS;
  if (route === '/v2/inbox' && q.get('scope') === 'session') return RAIL_INBOX;
  if (route === '/v2/workstreams' && q.get('status') === 'in_progress') return RAIL_RUNNING;
  if (route === '/v2/trail' && q.get('workstream') === RW_UI && !q.has('unit')) return RAIL_TRAIL;
  if (route === '/v2/trail' && q.get('workstream') === V2_WS && q.get('unit') === 'pr:352') return V2_UNIT_TRAIL;
  return RAIL_DETAILS[route];
}

// ===== v2 router =====
// Fixture path -> dashboard/schemas.py model (tests/test_desktop_plugin.py validates every fixture).
export const V2_SCHEMAS = {
  '/status': 'StatusResponse', '/v2/meta/taxonomy': 'TaxonomyResponse', '/v2/events': 'EventsResponse', '/v2/refresh': 'V2RefreshResponse',
  '/v2/inbox': 'InboxResponse', '/v2/workstreams': 'WorkstreamListResponse', [`/v2/workstreams/${V2_WS}`]: 'WorkstreamDetailResponse',
  [`/v2/workstreams/${V2_WS_RATE}`]: 'WorkstreamDetailResponse',
  '/v2/trail': 'LedgerResponse', [`/v2/trail?limit=20&preset=human&workstream=${V2_WS}&unit=pr%3A352`]: 'LedgerResponse', '/v2/insights': 'InsightsResponse', '/v2/repos': 'ReposResponse', [`/v2/repos/${V2_REPO}`]: 'RepoV2', '/v2/policy': 'PolicyResponse',
  ...V2_RAIL_SCHEMAS,
};
const V2_ROUTES = {
  '/status': () => V2_STATUS, '/v2/meta/taxonomy': () => V2_TAXONOMY, '/v2/refresh': () => V2_REFRESH, '/v2/inbox': () => V2_INBOX,
  '/v2/workstreams': () => V2_WORKSTREAMS, [`/v2/workstreams/${V2_WS}`]: () => V2_WORKSTREAM_DETAIL,
  [`/v2/workstreams/${V2_WS_RATE}`]: () => V2_WORKSTREAM_DETAIL_RATE, '/v2/trail': () => V2_TRAIL,
  '/v2/insights': () => V2_INSIGHTS, '/v2/repos': () => V2_REPOS, [`/v2/repos/${V2_REPO}`]: () => V2_REPOS.repos[0], '/v2/policy': () => V2_POLICY,
};
/** The `/status` or `/v2/*` answer for `path` (query ignored), else undefined; a long-poll never answers (an idle store). */
export function v2Fixture(path) {
  const [route, query = ''] = String(path).split('?');
  if (route === '/v2/events') return query.includes('since=') ? new Promise(() => {}) : V2_EVENTS_FIRST;
  const rail = v2RailFixture(route, query);
  if (rail !== undefined) return rail;
  const answer = V2_ROUTES[route];
  return answer ? answer() : undefined;
}

/** Boots the bundle; `stored` seeds `ctx.storage` (for example the rail's open units). */
export async function bootPlugin(restHandler, stored = {}) {
  const mod = await import('/desktop/plugin.js');
  const plugin = mod.default;
  const regs = {};
  let settingsPage = null;
  const storage = new Map(Object.entries(stored));
  // Every REST call, in order: `{at, method, path, body}` (inspect `window.__fcRestLog` in the served harness).
  const restLog = (window.__fcRestLog = window.__fcRestLog || []);
  const ctx = {
    rest: (path, opts) => {
      restLog.push({ at: Date.now(), method: (opts && opts.method) || 'GET', path, body: opts && opts.body !== undefined ? opts.body : null });
      const v2 = v2Fixture(path);
      // The SDK's `rest` always answers with a promise.
      return Promise.resolve(v2 === undefined ? restHandler(path, opts) : v2);
    },
    storage: {
      get: (k) => storage.get(k),
      set: (k, v) => storage.set(k, v),
    },
    os: {
      openExternal: () => Promise.resolve(),
      writeClipboard: () => Promise.resolve(true),
    },
    onDispose: () => {},
    registerMany(items) {
      for (const item of items) regs[item.id] = item;
    },
    registerSettingsPage(cfg) {
      settingsPage = cfg;
    },
  };
  plugin.register(ctx);
  return { regs, settingsPage, ctx };
}
"""

# ---------------------------------------------------------------------------
# Scene 1: Dashboard screenshot (/factonio)
# ---------------------------------------------------------------------------

DASHBOARD_HTML = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Factonio Dashboard</title>
  <style>{DESKTOP_SHELL_CSS}</style>
  {BOOT_SNIPPET}
</head>
<body>
  <div class="hd-frame">
    <div class="hd-titlebar">
      <div class="hd-dots"><span></span><span></span><span></span></div>
      <span>Hermes Desktop</span>
      <span class="hd-crumb-sep">/</span>
      <span class="hd-crumb">Factonio</span>
      <span class="hd-profile-pill">worker: factonio · cross-model verify</span>
    </div>
    <div class="hd-main">
      <aside class="hd-nav">
        <div class="hd-nav-sec">Workspace</div>
        <div class="hd-nav-item">Chat</div>
        <div class="hd-nav-item">Kanban</div>
        <div class="hd-nav-item">Sessions</div>
        <div class="hd-nav-sec">Plugins</div>
        <div class="hd-nav-item active">Factonio</div>
        <div class="hd-nav-sec">System</div>
        <div class="hd-nav-item">Capabilities</div>
        <div class="hd-nav-item">Settings</div>
      </aside>
      <main class="hd-content" id="page-mount"></main>
    </div>
    <div class="hd-statusbar">
      <div class="hd-statusbar-left">
        <span>omnim-ai/factonio</span>
        <span>branch: main</span>
      </div>
      <div class="hd-statusbar-right" id="pill-mount"></div>
    </div>
  </div>
  <script type="module">
    import {{ __mount }} from 'react';
    import {{ bootPlugin }} from '/__harness/mock-data.js';

    window.__fcMock = {{ sessionId: 'sess_dash', visible: true, __version: 1 }};

    const {{ regs }} = await bootPlugin((path, opts) => {{
      if (path.startsWith('/repos/') && path.endsWith('/harness/audit')) return {{
        ok: true, severity: 'stale', drifted: true, mode: 'advisory', present: true, head_commit: '9c4e1a27d3',
        drift_classification: {{ classification: 'doc_drift' }},
        uncovered_changed_files: ['desktop/plugin.js', 'tools/capture_readme_media.py'],
        stale_invariants: [{{ name: 'readme-media', changed_files: ['docs/images/dashboard.png'] }}],
        gate_loosening: {{ loosened: false, findings: [] }}, manifest_errors: [],
        recommendations: ['Run `hermes factonio harness sync` to refresh the feature map.'],
      }};
      return {{}};
    }});

    // dashboard.png is the Work tab with PR #352 open in the Inspector beside the list, unless the URL names a tab
    // (`?tab=work&item=` is inbox.png: the selected gate). The status-bar Beacon reads GET /status.attention.
    if (!new URLSearchParams(location.search).has('tab')) history.replaceState(null, '', location.pathname + '?tab=work&ws=omnim-ai-factonio-ui-v2-w2-thin-desktop-ui&unit=pr%3A352');
    __mount(document.getElementById('page-mount'), () => regs.page.render());
    __mount(document.getElementById('pill-mount'), () => regs['status-pill'].render());
    await new Promise(r => setTimeout(r, 80));
    window.__ready = true;
  </script>
</body>
</html>
"""

# ---------------------------------------------------------------------------
# Scene 2: Sidebar screenshot (Chat + docked Factonio right-sidebar tab)
# ---------------------------------------------------------------------------

SIDEBAR_HTML = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Factonio Right Sidebar</title>
  <style>{DESKTOP_SHELL_CSS}
    .hd-yt {{ max-width: 560px; }}
  </style>
  {BOOT_SNIPPET}
</head>
<body>
  <div class="hd-frame">
    <div class="hd-titlebar">
      <div class="hd-dots"><span></span><span></span><span></span></div>
      <span>Hermes Desktop</span>
      <span class="hd-crumb-sep">/</span>
      <span class="hd-crumb">omnim-ai/factonio</span>
      <span class="hd-profile-pill">Factonio Orchestrator</span>
    </div>
    <div class="hd-main">
      <div class="hd-chat">
        <div class="hd-msg">
          <div class="hd-msg-user">
            Ship UI-v2 Wave 2: a thin desktop client of the /v2 projections, with a sidebar I can act from.
          </div>
        </div>
        <div class="hd-msg">
          <div class="hd-msg-role">Hermes · factonio:orchestrator</div>
          <div class="hd-msg-bot">
            <div class="hd-tool-chip"><span class="dot"></span>factonio_start · repo=omnim-ai/factonio · 4 units</div>
            <div>Definition and the approved design are shared by every unit. <strong>PR #352</strong> passed every gate and waits for you to land it; two more units are building.</div>
            <div class="hd-tool-chip"><span class="dot run"></span>PR #354 · AI Verification running · PR #355 · Build running</div>
            <div>A design and a blocked question also wait on you. Land, approve or reply in the Factonio sidebar without leaving this chat; the Beacon below counts what needs you in every chat.</div>
            <div class="hd-yt" id="yt-mount"></div>
          </div>
        </div>
      </div>
      <aside class="hd-right-pane">
        <div class="hd-tabs">
          <div class="hd-tab">Files</div>
          <div class="hd-tab active">Factonio</div>
        </div>
        <div class="hd-pane-mount" id="pane-mount"></div>
      </aside>
    </div>
    <div class="hd-statusbar">
      <div class="hd-statusbar-left">
        <span>omnim-ai/factonio</span>
        <span>model: anthropic/claude-sonnet-5-5</span>
      </div>
      <div class="hd-statusbar-right" id="pill-mount"></div>
    </div>
  </div>
  <script type="module">
    import {{ __mount }} from 'react';
    import {{ bootPlugin, RAIL_GLOBAL_INBOX, RAIL_OPEN, RAIL_SESSION, RAIL_STATUS, RAIL_TAXONOMY }} from '/__harness/mock-data.js';

    // Global reads of this scene: 4 need you across chats (3 here), with the real inbox-kind labels.
    window.__fcV2Scene = (route, query) => {{
      if (route === '/status') return RAIL_STATUS;
      if (route === '/v2/meta/taxonomy') return RAIL_TAXONOMY;
      if (route === '/v2/inbox' && !query.includes('scope=session')) return RAIL_GLOBAL_INBOX;
      return undefined;
    }};
    // QA-only: `?pane=260|280|480|560` render narrow and wide panes (the registered default is 320px); `?archive=1` opens the first workstream's Archive confirmation; `?popover=1` opens the
    // Beacon; `?idle=1` focuses no session over an empty store (the idle watermark); `?session=none` focuses no chat.
    const qs = new URLSearchParams(location.search);
    const idle = qs.get('idle') === '1';
    const unfocused = idle || qs.get('session') === 'none';
    if (idle) window.__fcV2Scene = (route) => route === '/v2/workstreams' ? {{ scope: 'global', workstreams: [], next_cursor: null, has_more: false, total_count: 0,
      counts: {{ needs_you: 0, attention: 0, in_progress: 0, waiting: 0, done: 0 }} }} : undefined;
    window.__fcMock = {{ sessionId: unfocused ? null : RAIL_SESSION, visible: true, __version: 1 }};
    const {{ regs }} = await bootPlugin((path) => {{
      if (path.startsWith('/workstreams/') && path.endsWith('/archive')) return {{ ok: true, archived: true, archived_count: 0 }};
      return {{}};
    }}, {{ 'rail.open': RAIL_OPEN }});

    const paneW = Number(qs.get('pane'));
    if ([260, 280, 320, 344, 480, 560].includes(paneW)) document.documentElement.style.setProperty('--hd-pane-w', `${{paneW}}px`);
    __mount(document.getElementById('pane-mount'), () => regs.pane.render());
    __mount(document.getElementById('pill-mount'), () => regs['status-pill'].render());
    const yt = {{ do: 'Rotate the staging signing key', where: 'terminal', cmd: 'vault rotate --env staging' }};
    __mount(document.getElementById('yt-mount'), () => regs['your-turn'].data.render({{ attrs: yt, sessionId: RAIL_SESSION }}));
    const settle = (ms = 60) => new Promise(r => setTimeout(r, ms));
    await settle(120);
    if (qs.get('archive') === '1') {{
      document.querySelector('[data-action="ws-menu"]')?.click();
      await settle();
      document.querySelector('[data-action="ws-archive"]')?.click();
      await settle();
    }}
    // The first workstream's `Decisions` disclosure opens (its newest human Ledger rows).
    document.querySelector('.fc2-rws-dec .fc2-disc-btn')?.click();
    await settle();
    if (qs.get('popover') === '1') {{
      document.querySelector('.fc2-beacon')?.click();
      await settle(120);
    }}
    // Controls clipped by the pane edge, or a horizontally scrolling rail, land in data-qa-overflow.
    const rail = document.querySelector('.fc2-rail');
    const edge = rail?.getBoundingClientRect();
    const clipped = edge ? [...rail.querySelectorAll('button, a')].filter(b => {{
      const r = b.getBoundingClientRect();
      return r.width > 0 && (r.left < edge.left - 0.5 || r.right > edge.right + 0.5);
    }}).map(b => b.dataset.action || b.textContent.trim()) : [];
    if (rail && rail.scrollWidth > rail.clientWidth + 1) clipped.push('fc2-rail:scroll-x');
    document.body.dataset.qaOverflow = clipped.join(',');
    window.__ready = true;
  </script>
</body>
</html>
"""

# ---------------------------------------------------------------------------
# Scene 3: Settings -> Plugins -> Factonio screenshot
# ---------------------------------------------------------------------------

SETTINGS_HTML = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Settings -> Plugins -> Factonio</title>
  <style>{DESKTOP_SHELL_CSS}</style>
  {BOOT_SNIPPET}
</head>
<body>
  <div class="hd-frame">
    <div class="hd-titlebar">
      <div class="hd-dots"><span></span><span></span><span></span></div>
      <span>Settings</span>
      <span class="hd-crumb-sep">/</span>
      <span>Plugins</span>
      <span class="hd-crumb-sep">/</span>
      <span class="hd-crumb">Factonio</span>
    </div>
    <div class="hd-main">
      <aside class="hd-nav">
        <div class="hd-nav-sec">Settings</div>
        <div class="hd-nav-item">General</div>
        <div class="hd-nav-item">Model</div>
        <div class="hd-nav-item">Appearance</div>
        <div class="hd-nav-sec">Plugins</div>
        <div class="hd-nav-item active">Factonio</div>
      </aside>
      <main class="hd-content" style="overflow:auto;">
        <div class="hd-settings-wrap">
          <h1 class="hd-settings-h1">Factonio</h1>
          <p class="hd-settings-sub">Pure-Hermes, phase-based software factory plugin for any GitHub, GitLab or local Git repository.</p>
          <div id="settings-mount"></div>
          <div class="hd-agent-settings">
            <h3>Agent settings</h3>
            <div class="hd-kv-grid">
              <div class="hd-kv"><span>Repositories directory</span><code>~/dev</code></div>
              <div class="hd-kv"><span>Max concurrent workers</span><code>4</code></div>
              <div class="hd-kv"><span>Default Merge Gate policy</span><code>auto</code></div>
              <div class="hd-kv"><span>Default max retries</span><code>3</code></div>
              <div class="hd-kv"><span>Design provider</span><code>auto</code></div>
              <div class="hd-kv"><span>Design approval policy</span><code>ask</code></div>
            </div>
          </div>
        </div>
      </main>
    </div>
  </div>
  <script type="module">
    import {{ __mount }} from 'react';
    import {{ bootPlugin }} from '/__harness/mock-data.js';

    window.__fcMock = {{ sessionId: 'sess_set', visible: true, __version: 1 }};
    // The page renders Factory policy & Doctor (GET /v2/policy) above the host's Agent settings.
    const {{ settingsPage }} = await bootPlugin(() => ({{}}));

    __mount(document.getElementById('settings-mount'), () => settingsPage.render());
    window.__ready = true;
  </script>
</body>
</html>
"""

# ---------------------------------------------------------------------------
# Scene 4: Animated Workflow Demo (driven step-by-step via window.__demo.setStep)
# ---------------------------------------------------------------------------

WORKFLOW_DEMO_HTML = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Factonio End-to-End Workflow Demo</title>
  <style>{DESKTOP_SHELL_CSS}</style>
  {BOOT_SNIPPET}
</head>
<body>
  <div class="hd-frame">
    <div class="hd-titlebar">
      <div class="hd-dots"><span></span><span></span><span></span></div>
      <span>Hermes Desktop</span>
      <span class="hd-crumb-sep">/</span>
      <span class="hd-crumb">acme/payments-api</span>
      <span class="hd-profile-pill">Factonio Software Factory</span>
    </div>
    <div class="hd-main">
      <div class="hd-chat" id="chat-area"></div>
      <aside class="hd-right-pane">
        <div class="hd-tabs">
          <div class="hd-tab">Files</div>
          <div class="hd-tab active">Factonio</div>
        </div>
        <div class="hd-pane-mount" id="pane-mount"></div>
      </aside>
    </div>
    <div class="hd-statusbar">
      <div class="hd-statusbar-left">
        <span>acme/payments-api</span>
        <span>cross-model: claude-sonnet-5-5 → gpt-6.1 + gemini-4-pro</span>
      </div>
      <div class="hd-statusbar-right" id="pill-mount"></div>
    </div>
  </div>
  <script type="module">
    import {{ __mount, __rerender }} from 'react';
    import {{ bootPlugin, railCard, railCi, railDesignActions, railDetail, railGate, railInbox, railItem, railList, railRound, railUnit, railWs, v2Action, RAIL_MECH_PASS, RAIL_TAXONOMY }} from '/__harness/mock-data.js';

    const SESSION = 'sess_demo';
    const WS = 'acme-payments-api-rate-limit-i42';
    const REPO = 'acme-payments-api';
    const TITLE = 'Token-bucket rate limiting for /v1/events';
    const P = 'pass', W = 'pending', R = 'running';
    const HEAD = 'f8b30d9a41c27e5b6d0f3a9c8e7b1d2f4a6c5e90';
    const CHANGE = {{ forge: 'github', change_id: 42, url: null, head_sha: HEAD }};
    const UNIT = 'Token-bucket middleware & UI quota badge';
    // Served framing cards (Define, then Design) and per-step detail of PR #42: its rounds, checks and Merge Gate.
    const DEFINE_RUN = railCard('t_def42', 'define', 'running', 'claude-opus-5-5', {{ title: 'spec.md', active_seconds: 95, agoSecs: 132 }});
    const DEFINE_DONE = {{ ...DEFINE_RUN, status: 'done', active_seconds: 412, anchor_epoch_ms: null }};
    const DESIGN_DONE = railCard('t_des42', 'design', 'done', 'claude-sonnet-5-5', {{ title: 'Previews', active_seconds: 1260 }});
    /** The served `framing_active` of a running framing card. */
    const activeOf = (c) => ({{ phase: c.phase, label: c.phase === 'define' ? 'Define' : 'Design', vendor: c.vendor, model_short: c.model_short,
      active_seconds: c.active_seconds, anchor_epoch_ms: c.anchor_epoch_ms }});
    const build1 = (status, o = {{}}) => railCard('t_b42', 'build', status, 'claude-sonnet-5-5', {{ active_seconds: 1310, ...o }});
    const code = (status, verdict, o = {{}}) => railCard('t_vc42', 'verify-code', status, 'gpt-6.1', {{ verdict, active_seconds: 402, ...o }});
    const behavior = (status, verdict, o = {{}}) => railCard('t_vb42', 'verify-behavior', status, 'gemini-4-pro', {{ verdict, active_seconds: 655, ...o }});
    const ROUND1_REJECT = railRound(1, [build1('done'), code('done', 'pass'), behavior('done', 'reject')], [46, 18]);
    const ROUND2_PASS = railRound(2, [railCard('t_b42r', 'build', 'done', 'claude-sonnet-5-5', {{ active_seconds: 980 }}),
      code('done', 'pass', {{ id: 't_vc42r', active_seconds: 377 }}), behavior('done', 'pass', {{ id: 't_vb42r', active_seconds: 702 }})], [17, 3]);
    const SERVED = {{
      verify: {{ checks: RAIL_MECH_PASS, rounds: [railRound(1, [build1('done'), code('running', null, {{ active_seconds: 0, agoSecs: 145 }}),
        behavior('running', null, {{ active_seconds: 0, agoSecs: 131 }})], [46, null])] }},
      reject: {{ checks: RAIL_MECH_PASS, rounds: [ROUND1_REJECT] }},
      retry: {{ checks: [], retry: {{ round: 2, max_rounds: 6 }}, rounds: [ROUND1_REJECT, railRound(2, [railCard('t_b42r', 'build', 'running', 'claude-sonnet-5-5', {{ active_seconds: 0, agoSecs: 145 }})], [6, null])] }},
      merged: {{ checks: [...RAIL_MECH_PASS, ...railCi('pass')], merge_gate: railGate('pass', HEAD), rounds: [ROUND1_REJECT, ROUND2_PASS] }},
    }};
    // The served needs-you items: the design's approval, then the verified Change to land (press and hold, or type the SHA).
    const DESIGN_ITEM = {{ ...railItem(`approve_design:${{REPO}}:42`, 'approve_design', true, 'Quota badge design', {{ workstream: WS, repo: REPO, context: TITLE,
      sentence: 'A design waits for your approval before Build starts.' }}), actions: railDesignActions(WS) }};
    const LAND_ITEM = {{ ...railItem(`land_change:${{REPO}}:42`, 'land_change', true, 'PR #42 is ready to land', {{ workstream: WS, unit_key: 'pr:42', repo: REPO, context: TITLE,
      sentence: 'A verified Change with a green Merge Gate waits for you to land it.' }}), actions: [v2Action({{ kind: 'land_change', label: 'Land #42',
      consequence_label: `Merges change 42 of acme/payments-api at ${{HEAD.slice(0, 7)}} (squash).`, endpoint: '/land-change', confirmation: 'hold_or_sha',
      pins: {{ repo: 'acme/payments-api', change_id: 42, expected_head_sha: HEAD, method: 'squash', workstream: WS }} }})] }};
    const RETRY_LINE = 'Retry 2 of 6 is queued.';
    const USER = `<div class="hd-msg"><div class="hd-msg-user">Add token-bucket rate limiting to <code>POST /v1/events</code> with a status header and UI quota badge (issue #42).</div></div>`;
    const bot = (body) => `${{USER}}<div class="hd-msg"><div class="hd-msg-role">Hermes · factonio:orchestrator</div><div class="hd-msg-bot">${{body}}</div></div>`;
    // One step per frame: the chat, then the served /v2 state of the session's one workstream.
    const STEPS = [
      {{ badge: 'STEP 1 / 8', caption: 'Phase 1 · Definition explores the repo, writes spec.md + hidden holdout/ checks; the sidebar shows it live', chat: bot(`
            <div class="hd-tool-chip"><span class="dot run"></span>factonio_start · repo=acme/payments-api · mode=feature · issue=#42</div>
            <div>Spawned <strong>Phase 1 Definition</strong> on the headless <code>factonio</code> worker profile (<code>claude-opus-5-5</code>).</div>
            <div style="color:var(--ui-text-secondary);">Authoring <code>spec.md</code> (acceptance criteria + parallel task DAG) and private behavior checks under <code>holdout/</code>.</div>`),
        status: 'in_progress', framing: {{ define: 'running', design: null }}, framingCards: [DEFINE_RUN], active: DEFINE_RUN, units: [] }},
      {{ badge: 'STEP 2 / 8', caption: 'Phase 1b · Design previews (blind to holdout/) wait for you: Approve design right in the sidebar, beside the chat', chat: bot(`
            <div class="hd-tool-chip"><span class="dot"></span>Definition complete · spec.md + private holdout/ ready · has_ui=true</div>
            <div class="hd-tool-chip"><span class="dot"></span>factonio_spawn_design · provider=claude-design · DESIGN.md + previews ready</div>
            <div>The quota badge design is ready. Approve it or request a revision in the Factonio sidebar; you never leave this chat. <code>holdout/</code> remains strictly hidden.</div>`),
        status: 'needs_you', framing: {{ define: 'done', design: 'awaiting' }}, framingCards: [DEFINE_DONE, DESIGN_DONE], items: [DESIGN_ITEM], need: DESIGN_ITEM, units: [] }},
      {{ badge: 'STEP 3 / 8', caption: 'Phase 2 · Parallel Build runs in isolated git worktrees and opens PR #42', chat: bot(`
            <div class="hd-tool-chip"><span class="dot"></span>Design approved · attached design/DESIGN.md</div>
            <div class="hd-tool-chip"><span class="dot run"></span>factonio_spawn_build × 2 (parallel git worktrees)</div>
            <div>Two scoped units are building concurrently from <code>spec.md</code> and <code>design/</code> — zero access to <code>holdout/</code>.</div>`), status: 'in_progress', units: [
        railUnit('pr:42', UNIT, 'running', [R, W, W, W], {{ live: 145, active_seconds: 1167, status_line: 'Build · claude-sonnet-5-5', change: CHANGE }}),
        railUnit('branch:quota-badge', 'Live quota badge component', 'running', [R, W, W, W], {{ live: 280, status_line: 'Build · claude-sonnet-5-5' }}),
      ] }},
      {{ badge: 'STEP 4 / 8', caption: 'Phase 3 · Isolated Parallel Verification launches Code Check and Behavior Check on a separate model', chat: bot(`
            <div class="hd-tool-chip"><span class="dot"></span>PR #42 opened · unit tests green (head 9c4e1a2)</div>
            <div class="hd-tool-chip"><span class="dot run"></span>factonio_spawn_verify · cross-model gpt-6.1 + gemini-4-pro</div>
            <div><strong>Information Barrier active:</strong><br/>• <code>verify-code</code> inspects <code>spec.md</code> + <code>git diff</code> (blind to <code>holdout/</code>)<br/>• <code>verify-behavior</code> runs the live server + <code>holdout/</code> (blind to <code>git diff</code>)</div>`),
        status: 'in_progress', open: true, served: SERVED.verify, units: [railUnit('pr:42', UNIT, 'running', [P, P, R, W], {{ live: 145, active_seconds: 1567,
          status_line: 'AI Verification · Code 0/1 · Behavior 0/1', change: CHANGE }})] }},
      {{ badge: 'STEP 5 / 8', caption: 'Information Barrier in action: Code Check PASSES, while Behavior Check catches a burst-concurrency bug!', chat: bot(`
            <div class="hd-tool-chip"><span class="dot"></span>verify-code · PASS (PR #42)</div>
            <div class="hd-tool-chip"><span class="dot err"></span>verify-behavior · REJECT (observable failure on concurrent burst)</div>
            <div>Behavior Check caught a race condition under simultaneous requests: two burst calls both received <code>200 OK</code> when only 1 token remained, and <code>Retry-After</code> was <code>0</code>.</div>
            <div style="color:var(--ui-text-secondary);">Dispatching bounded Retry 2 of 6 (reporting observable symptom only — never leaking <code>holdout/</code>).</div>`), status: 'attention', open: true, served: SERVED.reject,
        units: [railUnit('pr:42', UNIT, 'attention', [P, P, 'fail', W], {{ badge: 'Retry 2 of 6', tone: 'bad', active_seconds: 2367, status_line: RETRY_LINE, change: CHANGE }})],
        items: [railItem(`review_rejection:${{REPO}}:42`, 'review_rejection', false, 'Behavior Check rejected PR #42', {{ workstream: WS, unit_key: 'pr:42', repo: REPO,
          context: RETRY_LINE, sentence: RETRY_LINE }})] }},
      {{ badge: 'STEP 6 / 8', caption: 'Bounded Retry 2 of 6 fixes the atomic token debit on PR #42 and pushes a new HEAD', chat: bot(`
            <div class="hd-tool-chip"><span class="dot run"></span>factonio_spawn_build · Retry 2 of 6 · PR #42</div>
            <div>Worker is patching token consumption with an atomic lock + regression test for concurrent burst requests and clamping <code>Retry-After &gt;= 1</code>.</div>`),
        status: 'in_progress', open: true, served: SERVED.retry, units: [railUnit('pr:42', UNIT, 'running', [R, W, W, W], {{ badge: 'Retry 2 of 6', live: 145, active_seconds: 2367,
          status_line: 'Build · claude-sonnet-5-5', change: CHANGE }})] }},
      {{ badge: 'STEP 7 / 8', caption: 'Re-Verify: Code Check and Behavior Check PASS on the exact HEAD → CI green → press and hold Land #42 in the sidebar', chat: bot(`
            <div class="hd-tool-chip"><span class="dot"></span>verify-code PASS + verify-behavior PASS (round 2 · head f8b30d9)</div>
            <div class="hd-tool-chip"><span class="dot"></span>factonio_change_gate → ready_to_merge: true (CI green, exact HEAD match)</div>
            <div><strong>PR #42 is ready to land.</strong> Merge policy is <code>ask</code>: press and hold <strong>Land #42</strong> in the Factonio sidebar (or type the first 7 characters of the head SHA).</div>`),
        status: 'needs_you', served: SERVED.merged, items: [LAND_ITEM], units: [railUnit('pr:42', UNIT, 'gate_wait', [P, P, P, P], {{ badge: 'Ready to land', tone: 'warn',
          active_seconds: 3749, status_line: 'Land #42', change: CHANGE, need: {{ item_id: LAND_ITEM.id, kind: 'land_change' }} }})] }},
      {{ badge: 'STEP 8 / 8', caption: 'Landed: PR #42’s Signal Spine opens in place (two columns from 560 px); Open in Inspector ↗ for the full history', chat: bot(`
            <div class="hd-tool-chip"><span class="dot"></span>Land #42 held · factonio_land_change → squash-merged acme/payments-api#42</div>
            <div><strong>Shipped!</strong> PR #42 passed CI, independent Code Check and hidden Behavior Check on commit <code>f8b30d9</code> and was squash-merged to <code>main</code>.</div>
            <div style="color:var(--ui-text-secondary);">Open any unit in the Factonio sidebar to read its stages, verdicts and timings in place.</div>`),
        status: 'done', all: true, wide: true, open: true, served: SERVED.merged, units: [railUnit('pr:42', UNIT, 'merged', [P, P, P, P], {{ badge: 'Merged', tone: 'ok',
          active_seconds: 3749, change: CHANGE }})] }},
    ];

    let current = STEPS[0];
    const needRef = (item) => ({{ item_id: item.id, kind: item.kind }});
    const wsOf = step => {{
      const needs = (step.items || []).filter(i => i.needs_you);
      return railWs(WS, TITLE, step.status, step.units, {{ repo: REPO, framing: step.framing || {{ define: 'done', design: 'done' }},
        planned_units: step.units.length || null, needs_you_count: needs.length,
        needs: needs.map(i => ({{ ...needRef(i), title: i.title, unit_key: i.unit_key }})),
        framing_need: step.need ? needRef(step.need) : null, framing_active: step.active ? activeOf(step.active) : null }});
    }};
    const runningOf = step => step.units.filter(u => u.state === 'running').length + (step.active ? 1 : 0);
    // This scene answers every `/status` and `/v2/*` read from the current step.
    window.__fcV2Scene = (route, query) => {{
      const ws = wsOf(current);
      const items = current.items || [];
      const needs = items.filter(i => i.needs_you);
      if (route === '/status') return {{ ok: true, repos_count: 1, counts: {{}}, models: {{}}, cross_model_warning: null, api_version: 1,
        capabilities: ['v2_events', 'v2_inbox', 'v2_meta_taxonomy', 'v2_refresh', 'v2_workstreams'],
        attention: {{ need_you_count: needs.length, running_count: runningOf(current), audit_count: 0,
          preview: needs.map(i => ({{ kind: i.kind, title: i.title }})), outside_need_you_count: null }} }};
      if (route === '/v2/meta/taxonomy') return RAIL_TAXONOMY;
      if (route === '/v2/inbox') return railInbox(query.includes('scope=session') ? 'session' : 'global', items);
      if (route === '/v2/workstreams') {{
        if (query.includes('scope=session')) return railList('session', [ws]);
        return railList('global', ws.status === 'in_progress' ? [ws] : []);
      }}
      if (route === `/v2/workstreams/${{WS}}`) return railDetail(ws, {{ 'pr:42': {{ starts: [46, 24, 21, 6], served: current.served }} }},
        {{ framing_cards: current.framingCards || [DEFINE_DONE, DESIGN_DONE] }});
      return undefined;
    }};

    window.__fcMock = {{ sessionId: SESSION, visible: true, __version: 1 }};
    const stepParam = Number(new URLSearchParams(location.search).get('step') ?? '0');
    const stepAt = Number.isFinite(stepParam) ? Math.max(0, Math.min(STEPS.length - 1, stepParam)) : 0;
    // Each frame is its own page load: a step that shows PR #42's Signal Spine boots with that unit open.
    const {{ regs }} = await bootPlugin(() => ({{}}), {{ 'rail.open': STEPS[stepAt].open ? [`${{WS}}\\u0000pr:42`] : [] }});
    __mount(document.getElementById('pane-mount'), () => regs.pane.render());
    __mount(document.getElementById('pill-mount'), () => regs['status-pill'].render());

    const badgeOverride = new URLSearchParams(location.search).get('badge');
    const settle = (ms = 60) => new Promise(r => setTimeout(r, ms));

    function renderChat(step) {{
      const chat = document.getElementById('chat-area');
      chat.innerHTML = step.chat + `<div class="hd-step-banner"><span>${{step.caption}}</span><span class="hd-step-badge">${{badgeOverride || step.badge}}</span></div>`;
    }}

    window.__demo = {{
      count: STEPS.length,
      async setStep(i) {{
        current = STEPS[i];
        window.__fcMock.__version++;
        document.documentElement.style.setProperty('--hd-pane-w', current.wide ? '600px' : '360px');
        renderChat(current);
        __rerender();
        await settle();
        // A merged workstream leaves the Active filter: show All, as the owner would.
        const all = document.querySelector('.fc2-seg-btn[data-value="all"]');
        if (current.all && all?.getAttribute('aria-pressed') === 'false') all.click();
        await settle();
        // A done workstream starts folded: unfold it where the step shows PR #42's Signal Spine.
        if (current.open) document.querySelector('[data-action="toggle-ws"][aria-expanded="false"]')?.click();
        await settle(80);
      }}
    }};

    await window.__demo.setStep(stepAt);
    window.__ready = true;
  </script>
</body>
</html>
"""

# ---------------------------------------------------------------------------
# Scene 5: Animated Inline Repo Editor Demo (real desktop/plugin.js PATCH flow)
# ---------------------------------------------------------------------------

REPO_EDITOR_DEMO_HTML = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Factonio Settings · Repositories Demo</title>
  <style>{DESKTOP_SHELL_CSS}
    .fc2-page-head, .fc-gov {{ display: none !important; }}
    .fc2-wrap {{ padding: 14px 24px 28px !important; }}
  </style>
  {BOOT_SNIPPET}
</head>
<body>
  <div class="hd-frame">
    <div class="hd-titlebar">
      <div class="hd-dots"><span></span><span></span><span></span></div>
      <span>Hermes Desktop</span>
      <span class="hd-crumb-sep">/</span>
      <span class="hd-crumb">Factonio · Settings · Repositories</span>
      <span class="hd-profile-pill">GET /v2/repos · PATCH /repos/:slug</span>
    </div>
    <div class="hd-main">
      <main class="hd-content" id="page-mount"></main>
    </div>
    <div class="hd-statusbar">
      <div class="hd-statusbar-left">
        <span id="demo-caption">Per-repository policy and harness trust</span>
      </div>
      <div class="hd-statusbar-right">
        <span id="demo-badge" class="hd-step-badge">STEP 1 / 6</span>
      </div>
    </div>
  </div>
  <div id="toast-root"></div>
  <script type="module">
    import {{ __mount }} from 'react';
    import {{ V2_REPOS, bootPlugin }} from '/__harness/mock-data.js';

    window.__fcMock = {{ sessionId: 'sess_ed', visible: true, __version: 1 }};
    window.__fcOnNotify = (n) => {{
      document.getElementById('toast-root').innerHTML = `<div class="hd-toast">✓ ${{n.message}}</div>`;
    }};

    // PATCH /repos/:slug applies the sent fields to the /v2/repos fixture, as the server would re-project them.
    const {{ regs }} = await bootPlugin((path, opts) => {{
      if (path.startsWith('/repos/') && opts?.method === 'PATCH') {{
        const slug = decodeURIComponent(path.slice('/repos/'.length));
        const i = V2_REPOS.repos.findIndex(r => r.slug === slug);
        const next = {{ ...V2_REPOS.repos[i] }};
        for (const [k, v] of Object.entries(opts.body || {{}})) {{
          if (k === 'confirmed') continue;
          const global = V2_REPOS.defaults[k];
          next[k] = v === null ? {{ ...global, value: null, inherited: global.effective }} : {{ value: v, inherited: global.effective, effective: v, source: 'repo' }};
        }}
        V2_REPOS.repos[i] = next;
        return Promise.resolve({{ ok: true }});
      }}
      return {{}};
    }});

    history.replaceState(null, '', location.pathname + location.search + '#/factonio?tab=settings');
    __mount(document.getElementById('page-mount'), () => regs.page.render());

    const wait = (ms) => new Promise(r => setTimeout(r, ms));
    const card = () => document.querySelector('article[data-slug="omnim-ai-factonio"]');
    function setCaption(step, text) {{
      document.getElementById('demo-badge').textContent = `STEP ${{step}} / 6`;
      document.getElementById('demo-caption').textContent = text;
    }}
    function keepInView(sel) {{
      const page = document.querySelector('.fc2-page');
      const el = document.querySelector(sel);
      if (!page || !el) return;
      const top = el.getBoundingClientRect().top - page.getBoundingClientRect().top + page.scrollTop;
      page.scrollTop = Math.max(0, top - 12);
    }}
    function choose(name, value) {{
      const el = document.querySelector(`form[data-editor] select[name="${{name}}"]`);
      if (!el) return;
      el.value = value;
      el.dispatchEvent(new Event('change', {{ bubbles: true }}));
    }}
    const press = (sel) => document.querySelector(sel)?.click();

    window.__demo = {{
      count: 6,
      async setStep(i) {{
        await wait(40);
        if (i === 0) {{
          document.getElementById('toast-root').innerHTML = '';
          setCaption(1, 'Every policy field shows its effective value and where it comes from: set here, inherited, or an invalid value that fails closed');
        }} else if (i === 1) {{
          setCaption(2, 'Harness status is read-only: opening it sends no request; Approve pins the reviewed digest, Run audit is its own button');
          press('article[data-slug="omnim-ai-factonio"] button[data-action="harness-open"]');
          await wait(40);
          keepInView('[data-drawer="harness"]');
        }} else if (i === 2) {{
          setCaption(3, 'Edit policy: optional fields offer Inherit (global: …); merge/publish policy and max retries are set explicitly per repository');
          press('button[data-action="close-harness"]');
          await wait(40);
          press('article[data-slug="omnim-ai-factonio"] button[data-action="edit-policy"]');
          await wait(40);
          keepInView('article[data-slug="omnim-ai-factonio"]');
        }} else if (i === 3) {{
          setCaption(4, 'Override Merge method to rebase and Rigor to high: changed fields are marked, a background refresh never resets them');
          choose('merge_method', 'rebase');
          await wait(20);
          choose('default_rigor', 'high');
          await wait(40);
          keepInView('article[data-slug="omnim-ai-factonio"]');
        }} else if (i === 4) {{
          setCaption(5, 'Escape with unsaved edits asks first: Discard 2 unsaved changes? Keep editing or Discard');
          document.querySelector('form[data-editor]')?.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Escape', bubbles: true }}));
          await wait(40);
          keepInView('article[data-slug="omnim-ai-factonio"]');
        }} else if (i === 5) {{
          setCaption(6, 'Keep editing, then Save policy: PATCH sends only the two changed fields; the card now reads "set here"');
          press('button[data-action="keep-editing"]');
          await wait(40);
          press('button[data-action="save-policy"]');
          await wait(120);
          keepInView('article[data-slug="omnim-ai-factonio"]');
        }}
        await wait(30);
      }}
    }};

    const targetStep = Number(new URLSearchParams(location.search).get('step') ?? '0');
    const clamped = Number.isFinite(targetStep) ? Math.max(0, Math.min(5, targetStep)) : 0;
    for (let s = 0; s <= clamped; s++) {{
      await window.__demo.setStep(s);
    }}
    window.__ready = true;
  </script>
</body>
</html>
"""

VIRTUAL_ROUTES: dict[str, tuple[str, str]] = {
    "/__harness/react.js": ("application/javascript; charset=utf-8", REACT_SHIM_JS),
    "/__harness/jsx-runtime.js": ("application/javascript; charset=utf-8", JSX_RUNTIME_SHIM_JS),
    "/__harness/plugin-sdk.js": ("application/javascript; charset=utf-8", PLUGIN_SDK_SHIM_JS),
    "/__harness/mock-data.js": ("application/javascript; charset=utf-8", SHARED_MOCK_DATA_JS),
    "/__harness/dashboard.html": ("text/html; charset=utf-8", DASHBOARD_HTML),
    "/__harness/sidebar.html": ("text/html; charset=utf-8", SIDEBAR_HTML),
    "/__harness/settings.html": ("text/html; charset=utf-8", SETTINGS_HTML),
    "/__harness/workflow-demo.html": ("text/html; charset=utf-8", WORKFLOW_DEMO_HTML),
    "/__harness/repo-editor-demo.html": ("text/html; charset=utf-8", REPO_EDITOR_DEMO_HTML),
}


class HarnessHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in VIRTUAL_ROUTES:
            ctype, body = VIRTUAL_ROUTES[path]
            self._send_bytes(ctype, body.encode("utf-8"))
        else:
            self._serve_repo_file(path)

    def _serve_repo_file(self, path: str) -> None:
        target = (REPO_ROOT / path.lstrip("/")).resolve()
        if not str(target).startswith(str(REPO_ROOT)) or not target.is_file():
            self.send_error(404)
            return
        self._send_bytes(_file_content_type(target), target.read_bytes())

    def _send_bytes(self, ctype: str, data: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


def _file_content_type(target: Path) -> str:
    guessed, _ = mimetypes.guess_type(str(target))
    if target.suffix == ".js":
        return "application/javascript; charset=utf-8"
    return guessed or "application/octet-stream"


def encode_gif(frame_paths: list[Path], durations_s: list[float], out_gif: Path, width: int = 960) -> None:
    """Encode PNG frames into a high-quality, compact 2-pass palette GIF via ffmpeg."""
    concat_file = out_gif.with_suffix(".concat.txt")
    palette_file = out_gif.with_suffix(".palette.png")
    lines: list[str] = []
    for p, dur in zip(frame_paths, durations_s, strict=False):
        lines.append(f"file '{p.resolve()}'")
        lines.append(f"duration {dur:.2f}")
    # Repeat last frame per ffmpeg concat demuxer requirement
    lines.append(f"file '{frame_paths[-1].resolve()}'")
    concat_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    try:
        subprocess.run(
            [
                "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file),
                "-vf", f"scale={width}:-1:flags=lanczos,palettegen=max_colors=256:stats_mode=diff",
                str(palette_file),
            ],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file),
                "-i", str(palette_file),
                "-lavfi", f"scale={width}:-1:flags=lanczos[x];[x][1:v]paletteuse=dither=sierra2_4a",
                "-loop", "0",
                str(out_gif),
            ],
            check=True,
            capture_output=True,
        )
    finally:
        concat_file.unlink(missing_ok=True)
        palette_file.unlink(missing_ok=True)


def serve(port: int) -> None:
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer(("127.0.0.1", port), HarnessHandler) as httpd:
        print(f"Serving Factonio Desktop capture harness on http://127.0.0.1:{port}", flush=True)
        for route in [r for r in sorted(VIRTUAL_ROUTES) if r.endswith(".html")]:
            print(f"  http://127.0.0.1:{port}{route}", flush=True)
        httpd.serve_forever()


VALID_TARGETS = ("dashboard", "inbox", "sidebar", "settings", "workflow", "repo-editor", "architecture")
DEFAULT_CAPTURE_TARGETS = ("dashboard", "inbox", "sidebar", "settings", "workflow", "repo-editor")
GIF_TARGETS = frozenset({"workflow", "repo-editor"})


def find_chrome() -> str:
    """Locate a headless Chromium / Chrome binary across Linux, macOS, and Playwright caches."""
    found = _chrome_from_env() or _chrome_on_path() or _chrome_mac_app() or _chrome_playwright_cache()
    if found:
        return found
    raise FileNotFoundError(
        "Could not find Chrome/Chromium. Install chromium/google-chrome, run `npx playwright install chromium`, "
        "or set CHROME_BIN=/path/to/chrome."
    )


def _chrome_from_env() -> str | None:
    """``CHROME_BIN`` when set (a missing file is an error), else None."""
    env_chrome = os.environ.get("CHROME_BIN", "").strip()
    p = Path(env_chrome).expanduser()
    if not env_chrome:
        return None
    elif p.is_file():
        return str(p)
    else:
        raise FileNotFoundError(f"CHROME_BIN points to a missing file: {env_chrome}")


def _chrome_on_path() -> str | None:
    names = (
        "chromium",
        "chromium-browser",
        "google-chrome",
        "google-chrome-stable",
        "chrome-headless-shell",
        "brave-browser",
        "microsoft-edge",
    )
    return next((hit for name in names if (hit := shutil.which(name))), None)


def _chrome_mac_app() -> str | None:
    mac_paths = (
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    )
    return next((mp for mp in mac_paths if Path(mp).is_file()), None)


def _chrome_playwright_cache() -> str | None:
    cache_roots = (
        Path.home() / ".cache" / "ms-playwright",
        Path.home() / "Library" / "Caches" / "ms-playwright",
    )
    binaries = ("chrome-headless-shell", "chrome", "Google Chrome for Testing")
    candidates = [
        hit
        for root in cache_roots
        if root.is_dir()
        for binary in binaries
        for hit in glob.glob(str(root / "chromium*" / "**" / binary), recursive=True)
    ]
    return next((path for path in sorted(candidates, reverse=True) if Path(path).is_file()), None)


def find_ffmpeg() -> str | None:
    return shutil.which("ffmpeg")


def check_deps() -> int:
    """Report availability of headless Chrome/Chromium and ffmpeg."""
    ok = _check_chrome()
    _check_ffmpeg()
    return 0 if ok else 1


def _check_chrome() -> bool:
    try:
        chrome = find_chrome()
        print(f"  [OK  ] chrome: {chrome}")
    except FileNotFoundError as exc:
        print(f"  [FAIL] chrome: {exc}")
        return False
    return True


def _check_ffmpeg() -> None:
    ffmpeg = find_ffmpeg()
    if ffmpeg:
        print(f"  [OK  ] ffmpeg: {ffmpeg}")
    else:
        print("  [WARN] ffmpeg: not found on PATH (needed only for GIF targets: workflow, repo-editor)")
        print("         Install with: brew install ffmpeg | sudo apt install ffmpeg | sudo dnf install ffmpeg")


def _verify_image(path: Path, expected_magic: bytes) -> None:
    data = path.read_bytes()
    if len(data) < len(expected_magic) or not data.startswith(expected_magic):
        raise RuntimeError(f"Generated file {path} failed {expected_magic!r} header validation ({len(data)} bytes)")


def parse_targets(raw_only: list[str] | None) -> list[str]:
    selected: list[str] = []
    tokens = (name for item in raw_only or [] for tok in item.split(",") if (name := tok.strip().lower()))
    for name in tokens:
        _select_target(selected, name)
    return selected or list(DEFAULT_CAPTURE_TARGETS)


def _select_target(selected: list[str], name: str) -> None:
    if name == "all":
        _merge_targets(selected, DEFAULT_CAPTURE_TARGETS)
    elif name not in VALID_TARGETS:
        raise ValueError(f"Unknown target {name!r}. Valid targets: all, {', '.join(VALID_TARGETS)}")
    else:
        _merge_targets(selected, (name,))


def _merge_targets(selected: list[str], names: tuple[str, ...]) -> None:
    selected.extend([t for t in names if t not in selected])


def capture_url(chrome: str, url: str, dest: Path, width: int, height: int, scale: int = 2) -> None:
    """Render a URL in headless Chromium and save a crisp PNG screenshot."""
    subprocess.run(
        [
            chrome,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--hide-scrollbars",
            f"--force-device-scale-factor={scale}",
            f"--window-size={width},{height}",
            "--virtual-time-budget=2500",
            f"--screenshot={dest}",
            url,
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    _verify_image(dest, b"\x89PNG")


# target -> (harness page, viewport width, viewport height) for the static PNG captures.
STATIC_CAPTURES = {
    "dashboard": ("dashboard.html", 1440, 1160),
    "inbox": ("dashboard.html?tab=work&item=land_change-3f9a1c2b7d4e5f60", 1440, 1160),
    "sidebar": ("sidebar.html", 1100, 1740),
    "settings": ("settings.html", 980, 1610),
}
# target -> QA-only variants (file name, harness page, viewport) written to --qa-dir, never docs/images.
QA_STATIC_CAPTURES = {
    "sidebar": (
        ("sidebar-260.png", "sidebar.html?pane=260", 1040, 1560),
        ("sidebar-280.png", "sidebar.html?pane=280", 1060, 1560),
        ("sidebar-480.png", "sidebar.html?pane=480", 1260, 1560),
        ("sidebar-560.png", "sidebar.html?pane=560", 1340, 1560),
        ("sidebar-260-archive.png", "sidebar.html?pane=260&archive=1", 1040, 1560),
        ("sidebar-280-archive.png", "sidebar.html?pane=280&archive=1", 1060, 1560),
        ("sidebar-320-archive.png", "sidebar.html?pane=320&archive=1", 1100, 1560),
        ("sidebar-480-archive.png", "sidebar.html?pane=480&archive=1", 1260, 1560),
        ("sidebar-560-archive.png", "sidebar.html?pane=560&archive=1", 1340, 1560),
    ),
}


def _capture_static(chrome: str, base: str, out_dir: Path, targets: list[str], qa_dir: Path | None) -> None:
    """Static PNG screenshots plus the architecture QA preview."""
    for target, (page, width, height) in STATIC_CAPTURES.items():
        if target in targets:
            dest = out_dir / f"{target}.png"
            capture_url(chrome, f"{base}/__harness/{page}", dest, width, height, scale=2)
            print(f"Wrote {dest} ({dest.stat().st_size} bytes)")
    qa_variants = [v for t in targets for v in QA_STATIC_CAPTURES.get(t, ())] if qa_dir is not None else []
    for name, page, width, height in qa_variants:
        qa_dest = (qa_dir or out_dir) / name
        capture_url(chrome, f"{base}/__harness/{page}", qa_dest, width, height, scale=2)
        print(f"Wrote QA preview {qa_dest}")
    if "architecture" in targets or qa_dir is not None:
        arch_dest = (qa_dir or out_dir) / "architecture.png"
        if "architecture" in targets or (REPO_ROOT / "docs" / "images" / "architecture.svg").is_file():
            capture_url(chrome, f"{base}/docs/images/architecture.svg", arch_dest, 1080, 530, scale=2)
            print(f"Wrote QA preview {arch_dest} ({arch_dest.stat().st_size} bytes)")


def _capture_gif_demo(
    chrome: str,
    base: str,
    tmp_path: Path,
    out_dir: Path,
    qa_dir: Path | None,
    *,
    name: str,
    page: str,
    size: tuple[int, int],
    durations: list[float],
    keyframes: tuple[int, ...],
) -> None:
    """Capture one stepped demo page frame-by-frame, encode `demo-<name>.gif`, and copy QA keyframes."""
    frames_dir = tmp_path / name
    frames_dir.mkdir()
    frames = _capture_frames(chrome, base, frames_dir, page, size, len(durations))
    out_gif = out_dir / f"demo-{name}.gif"
    encode_gif(frames, durations, out_gif, width=size[0])
    _verify_image(out_gif, b"GIF89a")
    print(f"Wrote {out_gif} ({out_gif.stat().st_size} bytes)")
    if qa_dir is not None:
        _copy_keyframes(qa_dir, name, frames, keyframes)


def _capture_frames(
    chrome: str, base: str, frames_dir: Path, page: str, size: tuple[int, int], count: int
) -> list[Path]:
    width, height = size
    frames: list[Path] = []
    for i in range(count):
        frame = frames_dir / f"frame_{i:02d}.png"
        capture_url(chrome, f"{base}/__harness/{page}?step={i}", frame, width, height, scale=2)
        frames.append(frame)
    return frames


def _copy_keyframes(qa_dir: Path, name: str, frames: list[Path], keyframes: tuple[int, ...]) -> None:
    for idx in keyframes:
        qa_dest = qa_dir / f"{name}_step{idx}.png"
        shutil.copy2(frames[idx], qa_dest)
        print(f"Wrote QA keyframe {qa_dest}")


def capture_selected(out_dir: Path, targets: list[str], qa_dir: Path | None = None) -> None:
    """Render the requested static screenshots and animated GIFs into `out_dir`."""
    chrome = find_chrome()
    _require_ffmpeg_for(targets)
    _prepare_output_dirs(out_dir, qa_dir)
    httpd, base = _start_capture_server()
    try:
        _capture_static(chrome, base, out_dir, targets, qa_dir)
        if any(t in GIF_TARGETS for t in targets):
            _capture_gifs(chrome, base, out_dir, targets, qa_dir)
    finally:
        httpd.shutdown()


def _require_ffmpeg_for(targets: list[str]) -> None:
    if any(t in GIF_TARGETS for t in targets) and not find_ffmpeg():
        raise FileNotFoundError(
            "ffmpeg is required to encode GIF targets (workflow, repo-editor). "
            "Install ffmpeg or restrict capture to static PNGs with --only dashboard,sidebar,settings."
        )


def _prepare_output_dirs(out_dir: Path, qa_dir: Path | None) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    if qa_dir is not None:
        qa_dir.mkdir(parents=True, exist_ok=True)


def _start_capture_server() -> tuple[socketserver.TCPServer, str]:
    """Serve the harness on an ephemeral loopback port in a daemon thread; return the server and base URL."""

    class ThreadedServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
        allow_reuse_address = True
        daemon_threads = True

    httpd = ThreadedServer(("127.0.0.1", 0), HarnessHandler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{port}"


# Marketplace gallery stills exported alongside demo-workflow.gif (Hermes catalog caps screenshots at 6).
WORKFLOW_STILLS: tuple[tuple[int, str, str], ...] = (
    (1, "workflow-1-define-design.png", "STEP 1 / 6"),
    (2, "workflow-2-parallel-build.png", "STEP 2 / 6"),
    (3, "workflow-3-isolated-verify.png", "STEP 3 / 6"),
    (4, "workflow-4-behavior-catch.png", "STEP 4 / 6"),
    (5, "workflow-5-bounded-retry.png", "STEP 5 / 6"),
    (7, "workflow-6-merged-drawer.png", "STEP 6 / 6"),
)


def _capture_workflow_stills(chrome: str, base: str, out_dir: Path, size: tuple[int, int]) -> None:
    """Render the 6 Marketplace workflow stills with STEP 1..6 / 6 badges into `out_dir`."""
    from urllib.parse import urlencode

    width, height = size
    for step_idx, filename, badge in WORKFLOW_STILLS:
        dest = out_dir / filename
        query = urlencode({"step": step_idx, "badge": badge})
        capture_url(chrome, f"{base}/__harness/workflow-demo.html?{query}", dest, width, height, scale=2)
        print(f"Wrote {dest} ({dest.stat().st_size} bytes)")


def _capture_gifs(chrome: str, base: str, out_dir: Path, targets: list[str], qa_dir: Path | None) -> None:
    demos: tuple[tuple[str, str, tuple[int, int], list[float], tuple[int, ...]], ...] = (
        ("workflow", "workflow-demo.html", (960, 760), [2.2, 2.6, 2.0, 2.2, 3.0, 2.0, 2.8, 3.2], (0, 1, 4, 6, 7)),
        ("repo-editor", "repo-editor-demo.html", (1080, 640), [2.0, 1.8, 1.5, 1.5, 2.0, 3.0], (0, 1, 2, 3, 4, 5)),
    )
    with tempfile.TemporaryDirectory(prefix="factonio-media-") as tmp:
        tmp_path = Path(tmp)
        for name, page, size, durations, keyframes in [d for d in demos if d[0] in targets]:
            _capture_gif_demo(
                chrome, base, tmp_path, out_dir, qa_dir,
                name=name, page=page, size=size, durations=durations, keyframes=keyframes,
            )
            if name == "workflow":
                _capture_workflow_stills(chrome, base, out_dir, size)


def capture_all(out_dir: Path) -> None:
    """Backwards-compatible helper capturing all README PNGs and GIFs."""
    capture_selected(out_dir, list(DEFAULT_CAPTURE_TARGETS))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Factonio README media harness and GIF encoder.")
    parser.add_argument("--check-deps", action="store_true", help="Check Chrome/Chromium and ffmpeg availability.")
    parser.add_argument("--capture", action="store_true", help="Capture README screenshots and animated GIFs.")
    parser.add_argument(
        "--only",
        action="append",
        default=None,
        help="Comma-separated target(s) for --capture: all, dashboard, inbox, sidebar, settings, workflow, repo-editor, architecture.",
    )
    parser.add_argument(
        "--qa-dir",
        type=Path,
        default=None,
        help="Optional scratch directory where GIF keyframe PNGs and architecture.svg PNG preview are exported for visual QA.",
    )
    parser.add_argument("--serve-only", action="store_true", help="Serve the live HTML harness for browser inspection/capture.")
    parser.add_argument("--port", type=int, default=18432, help="Loopback port (default: 18432).")
    parser.add_argument("--encode-gifs", action="store_true", help="Encode GIFs from captured PNG frames.")
    parser.add_argument("--frames-dir", type=Path, default=None, help="Directory containing workflow/ and repo-editor/ PNG frames.")
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "docs" / "images", help="Output directory for PNGs and GIFs.")
    return parser


def main() -> int:
    parser = _build_parser()
    args = parser.parse_args()
    if args.check_deps:
        return check_deps()
    elif args.capture:
        return _run_capture(args)
    elif args.serve_only:
        serve(args.port)
        return 0
    elif args.encode_gifs:
        return _run_encode_gifs(args)
    parser.print_help()
    return 0


def _run_capture(args: argparse.Namespace) -> int:
    try:
        targets = parse_targets(args.only)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return _capture_and_report(args, targets)


def _capture_and_report(args: argparse.Namespace, targets: list[str]) -> int:
    try:
        capture_selected(args.out, targets, qa_dir=args.qa_dir)
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


def _run_encode_gifs(args: argparse.Namespace) -> int:
    if not args.frames_dir:
        print("Error: --frames-dir is required with --encode-gifs", file=sys.stderr)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    _encode_frames_dir(args.frames_dir / "workflow", args.out / "demo-workflow.gif",
                       [2.1, 2.0, 2.0, 2.2, 2.8, 2.0, 2.4, 3.0], width=960)
    _encode_frames_dir(args.frames_dir / "repo-editor", args.out / "demo-repo-editor.gif",
                       [2.0, 1.8, 1.5, 1.5, 2.0, 2.8], width=1080)
    return 0


def _encode_frames_dir(frames_dir: Path, out_gif: Path, durations: list[float], *, width: int) -> None:
    frames = sorted(frames_dir.glob("frame_*.png"))
    if frames:
        encode_gif(frames, durations[: len(frames)], out_gif, width=width)
        print(f"Wrote {out_gif} ({out_gif.stat().st_size} bytes)")


if __name__ == "__main__":
    raise SystemExit(main())
