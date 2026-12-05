import { prefersReducedMotion } from '../../api/host'
import { useEffect, useMemo, useRef, useState } from '../../api/runtime'
import { DH_PAGE, TRAIL_LIMIT } from '../../pure/constants'
import type { TrailDecision } from '../../types/domain'

/** The open Log / Supersede decision modal (`target` is the superseded row, if any). */
export interface TrailModalState {
  target: TrailDecision | null
}

/** A Show decision lookup that failed (5xx / network), kept for its Retry until the next jump or filter reset. */
export interface TrailJumpError {
  id: string
  announce: string | undefined
  /** The request that actually failed, e.g. `GET /trail/<id>` or the `GET /trail?limit=1000` fallback. */
  route: string
  error: unknown
}

// Decision History view state: filters, pagination, per-row disclosure, supersession chains, deep
// jumps and the Log Human Decision modal. State-only actions live here; data-dependent ones in TrailSection.
export function useTrailState(routeWorkstream: string | null) {
  const [preset, setPreset] = useState('key')
  const [q, setQ] = useState('')
  const [qServer, setQServer] = useState('')
  const [repo, setRepo] = useState('')
  const [workstream, setWorkstream] = useState(routeWorkstream || '')
  const [phase, setPhase] = useState('')
  const [showSup, setShowSup] = useState(false)
  const [scoped, setScoped] = useState(routeWorkstream || null)
  const [limit, setLimit] = useState(TRAIL_LIMIT)
  const [shown, setShown] = useState(DH_PAGE)
  const [open, setOpen] = useState<Record<string, boolean>>({})
  const [tabs, setTabs] = useState<Record<string, string>>({})
  const [folds, setFolds] = useState<Record<string, boolean>>({})
  const [chains, setChains] = useState<Record<string, boolean>>({})
  const [chainLoading, setChainLoading] = useState<Record<string, boolean>>({})
  const [chainFailed, setChainFailed] = useState<Record<string, boolean>>({})
  const [auditOpen, setAuditOpen] = useState(false)
  const [reveal, setReveal] = useState<string | null>(null)
  const [flash, setFlash] = useState<string | null>(null)
  const [msg, setMsg] = useState('')
  const [pinned, setPinned] = useState<Record<string, TrailDecision>>({})
  const [modal, setModal] = useState<TrailModalState | null>(null)
  const [jumpError, setJumpError] = useState<TrailJumpError | null>(null)
  const headingRef = useRef<HTMLHeadingElement | null>(null)
  const rowEls = useRef<Record<string, HTMLLIElement | null>>({})
  const chevEls = useRef<Record<string, HTMLButtonElement | null>>({})
  const pendingJump = useRef<string | null>(null)
  const flashTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const qTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const jumpSeq = useRef(0)

  const prevRouteWorkstreamRef = useRef(routeWorkstream)

  useEffect(() => {
    const prev = prevRouteWorkstreamRef.current
    prevRouteWorkstreamRef.current = routeWorkstream
    if (!routeWorkstream) {
      // Leaving a scoped route (scoped -> unscoped) drops its scope; an unscoped mount keeps manual filters.
      if (prev) { setWorkstream(''); setScoped(null) }
      return
    }
    setWorkstream(routeWorkstream)
    setScoped(routeWorkstream)
    setRepo('')
    setPhase('')
    headingRef.current?.scrollIntoView?.({ block: 'start', behavior: prefersReducedMotion() ? 'auto' : 'smooth' })
  }, [routeWorkstream])

  // State-only actions touch nothing but state setters and refs, so one stable identity serves every
  // render: effects can depend on them without re-running.
  const actions = useMemo(() => {
    // Advancing jumpSeq drops any pending Show decision lookup, so a stale failure cannot restore its alert.
    const resetFilters = () => {
      jumpSeq.current += 1
      setRepo(''); setWorkstream(''); setPhase(''); setQ(''); setQServer(''); setScoped(null); setJumpError(null)
    }
    const clearAll = () => {
      resetFilters()
      setShowSup(false)
      setPreset('all')
      setMsg('Filters cleared.')
    }
    const onQuery = (v: string | null | undefined) => {
      const next = String(v ?? '')
      setQ(next)
      clearTimeout(qTimer.current)
      qTimer.current = setTimeout(() => setQServer(next.trim()), 250)
    }
    const onShowSup = (v: boolean) => {
      setShowSup(v)
      setMsg(v ? 'Superseded decisions shown in place.' : 'Superseded decisions hidden; open a chain to see them.')
    }
    const openAuditList = () => setAuditOpen(true)
    return { resetFilters, clearAll, onQuery, onShowSup, openAuditList }
  }, [])

  return {
    preset, setPreset, q, qServer, repo, setRepo, workstream, setWorkstream, phase, setPhase, showSup, setShowSup,
    scoped, setScoped, limit, setLimit, shown, setShown, open, setOpen, tabs, setTabs, folds, setFolds,
    chains, setChains, chainLoading, setChainLoading, chainFailed, setChainFailed, auditOpen, setAuditOpen,
    reveal, setReveal, flash, setFlash, msg, setMsg, pinned, setPinned, modal, setModal, jumpError, setJumpError,
    headingRef, rowEls, chevEls, pendingJump, flashTimer, jumpSeq,
    ...actions
  }
}

