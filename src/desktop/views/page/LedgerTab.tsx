import { LedgerView } from '../ledger/LedgerView'
import type { PageTabSpec, TabProps } from './tabSpec'

export function LedgerTab({ ctx }: TabProps) {
  return <LedgerView ctx={ctx} />
}

export const LEDGER_TAB: PageTabSpec = { id: 'ledger', label: 'Ledger', shipped: true, Panel: LedgerTab }
