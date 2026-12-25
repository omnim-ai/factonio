// The state of an action's inline form, whichever way it confirms: open or closed, its typed values, its run, and which
// control takes focus.
import { useCarried } from '../api/carried'
import { useFocusWhen } from '../api/host'
import { useState } from '../api/runtime'
import { carryKey, useActionRun } from './actionParts'
import type { Focusable, Shared } from './actionParts'
import type { ActionV2 } from '../types/api.generated'

/** What a form starts with: the served `initial` of each input that has one. */
const initialValues = (action: ActionV2): Readonly<Record<string, string>> =>
  Object.fromEntries(action.inputs.flatMap(i => (typeof i.initial === 'string' ? [[i.name, i.initial]] : [])))

export function useActionForm(p: Shared) {
  const [open, setOpen] = useCarried<boolean>(p.ctx, carryKey(p, 'open'), false)
  // Only what the owner typed: a field they left alone follows the served `initial`, which a refresh can change.
  const [edits, setEdits] = useCarried<Readonly<Record<string, string>>>(p.ctx, carryKey(p, 'edits'), {})
  // Bumped when the form opens or an attempt is refused before it is sent: the first field takes focus.
  const [fieldFocus, setFieldFocus] = useState(0)
  const run = useActionRun(p)
  // Closed: the opener. Open: the first field, else Confirm, so a reveal reaches the open form and keeps its values.
  const inputRef = useFocusWhen<Focusable>(p.focus, fieldFocus)
  const toField = () => setFieldFocus(n => n + 1)
  return {
    ...run, open, values: { ...initialValues(p.action), ...edits }, inputRef, toField,
    show: () => { setOpen(true); toField() },
    close: () => setOpen(false),
    clear: () => setEdits({}),
    edit: (name: string, value: string) => {
      run.amend(name)
      setEdits(prev => ({ ...prev, [name]: value }))
    },
  }
}
