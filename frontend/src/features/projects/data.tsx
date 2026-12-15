import { useEffect, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { ApiError } from '../../api/client'

type LoadState<T> = { status: 'loading' } | { status: 'error'; error: unknown } | { status: 'ready'; data: T }

// oxlint-disable-next-line react/only-export-components -- Shared data hook for the inventory views below.
export function useInventoryData<T>(load: (signal: AbortSignal) => Promise<T>) {
  const [state, setState] = useState<LoadState<T>>({ status: 'loading' })
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    load(controller.signal).then(
      data => { if (!controller.signal.aborted) setState({ status: 'ready', data }) },
      error => { if (!controller.signal.aborted) setState({ status: 'error', error }) },
    )
    return () => controller.abort()
  }, [load, attempt])
  const reload = () => setAttempt(value => value + 1)
  const retry = () => { setState({ status: 'loading' }); reload() }
  return { state, reload, retry }
}

function message(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 403) return 'This action is unavailable to your account or browser. Refresh and try again.'
    if (error.status === 404) return 'This item is unavailable in the selected scope.'
    if (error.status === 409) return 'This change conflicts with existing inventory. Refresh and try again.'
    if (error.status === 422) return 'Check the entered values and try again.'
    if (error.status === 429) return 'Too many requests. Wait a moment and try again.'
  }
  return 'MigrationGuard could not complete the request. Try again.'
}

export function DataView<T>({ state, retry, label, children }: {
  state: LoadState<T>; retry: () => void; label: string; children: (data: T) => ReactNode
}) {
  if (state.status === 'loading') return <p role="status">Loading {label}…</p>
  if (state.status === 'error') return <div className="inventory-state">
    <p role="alert">{message(state.error)}</p>
    <button type="button" onClick={retry}>Retry {label}</button>
  </div>
  return children(state.data)
}

// oxlint-disable-next-line react/only-export-components -- Shared action state for InventoryForm and ActionFeedback.
export function useInventoryAction() {
  const running = useRef(false)
  const [pending, setPending] = useState(false)
  const [feedback, setFeedback] = useState<{ text: string; error: boolean } | null>(null)
  async function run(work: () => Promise<unknown>, success: string) {
    if (running.current) return false
    running.current = true
    setPending(true)
    setFeedback(null)
    try {
      await work()
      setFeedback({ text: success, error: false })
      return true
    } catch (error) {
      setFeedback({ text: message(error), error: true })
      return false
    } finally {
      running.current = false
      setPending(false)
    }
  }
  return { pending, feedback, run }
}

export function ActionFeedback({ feedback }: { feedback: ReturnType<typeof useInventoryAction>['feedback'] }) {
  return feedback && <p role={feedback.error ? 'alert' : 'status'} className={feedback.error ? 'form-error' : undefined}>
    {feedback.text}
  </p>
}

export function InventoryForm({ label, onSave, children }: {
  label: string; onSave: (data: FormData) => Promise<unknown>; children: ReactNode
}) {
  const action = useInventoryAction()
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const data = new FormData(form)
    if (await action.run(() => onSave(data), `${label} completed.`)) form.reset()
  }
  return <form className="inventory-form" onSubmit={submit}>
    <fieldset disabled={action.pending}>{children}<button>{label}</button></fieldset>
    <ActionFeedback feedback={action.feedback} />
  </form>
}

export const slugPattern = '[a-z0-9]+(?:-[a-z0-9]+)*'
