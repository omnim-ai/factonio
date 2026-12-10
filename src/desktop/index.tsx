// Factonio Desktop UI — strictly public @hermes/plugin-sdk surfaces only.
// Registers:
//  - /factonio page (ROUTES_AREA + SIDEBAR_NAV_AREA + PALETTE_AREA)
//  - Factonio tab in the right sidebar (PANES_AREA, hideable, docked as a tab
//    beside Files; `enforce` re-homes existing installs on boot/reload)
//    + 'Show Factonio Sidebar' palette command
//  - Beacon: need-you / running counts from GET /status.attention; opens the global Inbox popover (STATUSBAR_AREAS.right)
//  - ::your-turn manual step card (TRANSCRIPT_DIRECTIVE_AREA)
//  - Settings → Plugins → Factonio landing page (ctx.registerSettingsPage);
//    Hermes Desktop folds plugin.yaml config_schema underneath as "Agent settings"

import type { PluginContext } from '@hermes/plugin-sdk'
import { revealSidebar } from './api/host'
import { PALETTE_AREA, PANES_AREA, ROUTES_AREA, SIDEBAR_NAV_AREA, STATUSBAR_AREAS, TRANSCRIPT_DIRECTIVE_AREA, host } from './api/runtime'
import { ROUTE_PATH } from './pure/constants'
import { STYLES } from './styles/styles'
import { Beacon } from './views/ambient/Beacon'
import { YourTurnCard } from './views/directives/YourTurnCard'
import type { YourTurnCardProps } from './views/directives/YourTurnCard'
import { FactonioPage } from './views/page/FactonioPage'
import { RailPane } from './views/rail/RailPane'
import { SettingsPage } from './views/settings/SettingsPage'

// Pure helpers exposed for clean-room tests; the host only consumes the default export.
export { replyInChat } from './api/host'
export { stripHoldout, formatReplyPrompt } from './pure/barrier'
export { resolveUnitMechanicalVerification, resolveGateVerifyOnCi, blockingCheckGroup, checkGroupRows, headShaOf, displayUnitChecks } from './pure/checks'
export { elapsedSeconds, slowThresholdS, isSlowCheck, hasLiveChecks, checkTimer } from './pure/checkTimers'
export { verdictTone, sparkPoints, sparkPath, phaseDisplayLabel, normalizeWirePhase, resolvePageTab, hasCustomModelSource, panelMemberVendorPill, statusPillSummary } from './pure/formatters'
export { safeMarkdownHref, parseInlineMarkdown, parseMarkdownBlocks, reportView } from './pure/markdown'
export { computeWorkstreamPanels, workstreamMode, computeWorkstreamArenas, isCompactArena, isCompactPanel } from './pure/panels'
export { localVerification, publishEligibility, publishRequestBody } from './pure/publish'
export { shouldShowPanelQuote, sidebarCardsRequest, shouldInlinePanelFooter, shouldHideCardPrLink, verdictLabel, calloutKindLabel, isFramingRunning, gateTone, checksTone } from './pure/sidebar'
export { BUILD_WORD, VF_WORD, CK_WORD, CHECK_GROUP_WORD, checkValues, checksWord, verifyWord, flowAria, gateNodeView, isStageRunning, detailAnchor } from './pure/pipeline'
export { validateRepoDraft, repoDraftChanges, seedRepoDraft, describeSaveError, summarizeHarnessBadge, formatHarnessAudit, ciPreGateHint, resolveMergeMethod, mergeMethodHint, inheritedMergeMethod } from './pure/repos'
export type { TrailImportance } from './types/domain'
export { isRoutineDecision, isAttentionDecision, trailImportance, foldRoutineDecisions, groupTrailRows, buildSupersessionChains, summarizeTrailAudit, validateDecisionDraft, humanDecisionBody, designApprovalState } from './pure/trail'
export { formatDecisionCountMeta, groupRepoFilterOptions, decisionPresetOptions, decisionAttribution, inspectorRows, isRiskyDecision, trailFilterPath, trailFilterPath as trailPath, trailQueryPlan } from './pure/decisions'
export { humanizeAuditCode, parseInlineCodeSpans, auditSections } from './pure/audit'
export { retriesView, designOffSource, rebuildCommandView } from './pure/repoCells'
export { parseRebuildCommand, formatRebuildCommand } from './pure/rebuildCmd'
export { humanizeSnapshotSource, splitVerificationBadges, decisionTitle, decisionTitleSpans, decisionTooltip, inlineTextSpans, routineFoldText, matchesTrailQuery as decisionMatchesQuery, trailEvidencePills as evidencePills, trailScanEvidence as scanEvidence } from './pure/labels'
export { spotlightCardTitle, statusBucket, statusCounts, matchStatus, filterCards, wsState, deliveryUnitKey, isSupersededVerdict, isUnresolvedVerdict, isUnitMerged, computeUnitRounds, computeUnitFlow, partitionWorkstreamUnits, initiativeState, activeVerifyLanes, mergedVerifyFallback, canArchiveWorkstream, archiveErrorText } from './pure/workstreams'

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
        render: () => <FactonioPage ctx={ctx} />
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
        render: () => <RailPane ctx={ctx} />
      },
      {
        id: 'status-pill',
        area: STATUSBAR_AREAS.right,
        order: 72,
        render: () => <Beacon ctx={ctx} />
      },
      {
        id: 'your-turn',
        area: TRANSCRIPT_DIRECTIVE_AREA,
        data: { name: 'your-turn', render: (props: YourTurnCardProps) => <YourTurnCard {...props} ctx={ctx} /> }
      }
    ])

    // Settings → Plugins → Factonio landing page. Feature-detected for older
    // hosts; config_schema is auto-folded beneath it as "Agent settings".
    ctx.registerSettingsPage?.({
      id: 'settings',
      title: 'Factonio',
      icon: 'circuit-board',
      render: () => <SettingsPage ctx={ctx} />
    })
  }
}
