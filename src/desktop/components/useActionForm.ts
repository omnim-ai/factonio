// The state of an action's inline form, whichever way it confirms: open or closed, its typed values, its run, and which
// control takes focus.
import { useFocusWhen } from '../api/host'
import { useState } from '../api/runtime'
import { useActionRun } from './actionParts'
import type { Focusable, Shared } from './actionParts'

export function useActionForm(p: Shared) {
  const [open, setOpen] = useState(false)
  const [values, setValues] = useState<Readonly<Record<string, string>>>({})
  // Bumped when the form opens or an attempt is refused before it is sent: the first field takes focus.
  const [fieldFocus, setFieldFocus] = useState(0)
  const run = useActionRun(p)
  // Closed: the opener. Open: the first field, else Confirm, so a reveal reaches the open form and keeps its values.
  const inputRef = useFocusWhen<Focusable>(p.focus, fieldFocus)
  const toField = () => setFieldFocus(n => n + 1)
  return {
    ...run, open, values, inputRef, toField,
    show: () => { setOpen(true); toField() },
    close: () => setOpen(false),
    clear: () => setValues({}),
    edit: (name: string, value: string) => setValues(prev => ({ ...prev, [name]: value })),
  }
}
