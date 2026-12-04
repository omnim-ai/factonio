export function PanelGlyph({ size = 11 }: { size?: number }) {
  return <Icon name="panel" size={size} />
}

export function AlertIcon() {
  return <svg width={13} height={13} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.6} aria-hidden="true" focusable="false">
    <circle cx={8} cy={8} r={6.5} />
    <path d="M8 4.5v4M8 11v.01" strokeLinecap="round" />
  </svg>
}

// Icons — 12px viewBox, 1.5 stroke, currentColor (ICON table from preview.html).
type IconShape = readonly [tag: 'path' | 'circle' | 'rect', attrs: Readonly<Record<string, string | number>>]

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

// Unknown or missing names render an empty glyph (callers look names up in string tables).
export function Icon({ name, size = 12, className = '' }: { name: string | undefined; size?: number; className?: string }) {
  return <svg className={`fc-sb-ico ${className}`.trim()} width={size} height={size} viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
    {(ICON[String(name)] || []).map(([Tag, attrs], i) => <Tag key={i} {...attrs} />)}
  </svg>
}

// --- Sidebar spine layout shell: Initiative header, framing strip, delivery units --------
// Thin renderers over partitionWorkstreamUnits / computeUnitFlow. All paint comes from
// `.fc-sb-*` classes (host tokens only); icons are inline stroke SVG, never glyphs.
export const SB_ICON: Readonly<Record<string, string>> = {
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

export function SbIcon({ name, className = '', label }: { name: string; className?: string; label?: string }) {
  return <svg className={`fc-sb-i ${className}`.trim()} viewBox="0 0 12 12" data-icon={name} aria-hidden={label ? undefined : 'true'} aria-label={label || undefined} role={label ? 'img' : undefined} focusable="false">
    <path d={SB_ICON[name]} />
  </svg>
}

// The 3x3 micro-LED Raster Scan running cue: nine dots lit in a serpentine order (styles.ts `.fc-mtx`).
const MTX_DOTS = [0, 1, 2, 3, 4, 5, 6, 7, 8] as const

export function RasterScan() {
  return <span className="fc-mtx" aria-hidden="true">{MTX_DOTS.map(i => <i key={i} />)}</span>
}

/** A running stage's spine node: the Raster Scan on an opaque knockout that breaks the rail around it. */
export function SpineNode() {
  return <span className="fc-vf-node" aria-hidden="true"><RasterScan /></span>
}

// Semantic Git glyphs (16px grid, 1.5 stroke, currentColor) for units and the Merge Gate / Publish PR
// stage: an open pull request, a merged one, or a local branch. `data-tone` colours them by state.
const GIT_PATHS: Readonly<Record<string, readonly string[]>> = {
  pr: ['M4.5 5.25v5.5', 'M9.5 3.5h.75a1.25 1.25 0 0 1 1.25 1.25v6'],
  merge: ['M4.5 5.25v5.5', 'M4.5 5.5c0 3 2 4.5 5.25 5.5'],
  branch: ['M4.5 5.25v5.5', 'M11.5 7.25c0 2.75-2 3.5-7 3.5']
}

const GIT_NODES: Readonly<Record<string, readonly (readonly [number, number])[]>> = {
  pr: [[4.5, 3.5], [4.5, 12.5], [11.5, 12.5]],
  merge: [[4.5, 3.5], [4.5, 12.5], [11.5, 11.5]],
  branch: [[4.5, 3.5], [4.5, 12.5], [11.5, 5.5]]
}

export function GitIcon({ kind, tone }: { kind: string; tone: string }) {
  const k = Object.hasOwn(GIT_PATHS, kind) ? kind : 'branch'
  return <svg className="fc-sb-git" data-git={k} data-tone={tone} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
    {[
      ...(GIT_NODES[k] || []).map(([cx, cy], i) => <circle key={`c${i}`} cx={cx} cy={cy} r={1.75} />),
      ...(GIT_PATHS[k] || []).map((d, i) => <path key={`p${i}`} d={d} />)
    ]}
  </svg>
}
