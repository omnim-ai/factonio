import { LedgerView } from '../ledger/LedgerView'
import type { PageTabSpec, TabProps } from './tabSpec'

export function LedgerTab({ ctx, legacy }: TabProps) {
  return <LedgerView ctx={ctx} openAuditTick={legacy.openAuditTick} />
}

export const LEDGER_TAB: PageTabSpec = { id: 'ledger', label: 'Ledger', shipped: true, Panel: LedgerTab }
