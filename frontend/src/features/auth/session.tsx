import { createContext, useContext, useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { auth } from '../../api/auth'
import type { Account } from '../../api/auth'
import { ApiError, sessionEvents } from '../../api/client'

type Session =
  | { status: 'loading' | 'unavailable' }
  | { status: 'guest'; expired: boolean }
  | { status: 'ready'; account: Account }

type SessionContext = {
  session: Session
  setAccount: (account: Account | null) => void
  retry: () => void
  inviteToken: string
  setInviteToken: (token: string) => void
}

const Context = createContext<SessionContext | null>(null)

export function SessionProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<Session>({ status: 'loading' })
  const [inviteToken, setInviteToken] = useState('')
  const [attempt, retry] = useState(0)
  const version = useRef(0)

  useEffect(() => {
    const controller = new AbortController()
    let pending = false

    async function restore(initial: boolean) {
      if (pending) return
      pending = true
      const requestVersion = version.current
      if (initial) setSession({ status: 'loading' })
      try {
        const account = await auth.me(controller.signal)
        if (!controller.signal.aborted && requestVersion === version.current) {
          setSession({ status: 'ready', account })
        }
      } catch (error) {
        if (controller.signal.aborted || requestVersion !== version.current) return
        if (error instanceof ApiError && error.status === 401) {
          setSession(current => ({
            status: 'guest', expired: current.status === 'ready' ||
              (current.status === 'guest' && current.expired),
          }))
        } else if (initial) {
          setSession({ status: 'unavailable' })
        }
      } finally {
        pending = false
      }
    }

    const focused = () => { void restore(false) }
    const expired = () => {
      version.current += 1
      setSession({ status: 'guest', expired: true })
    }
    void restore(true)
    window.addEventListener('focus', focused)
    sessionEvents.addEventListener('expired', expired)
    return () => {
      controller.abort()
      window.removeEventListener('focus', focused)
      sessionEvents.removeEventListener('expired', expired)
    }
  }, [attempt])

  function setAccount(account: Account | null) {
    version.current += 1
    setSession(account ? { status: 'ready', account } : { status: 'guest', expired: false })
  }

  return (
    <Context.Provider value={{
      session, setAccount, retry: () => retry(value => value + 1), inviteToken, setInviteToken,
    }}>
      {children}
    </Context.Provider>
  )
}

// oxlint-disable-next-line react/only-export-components -- Keep the session hook with its private context provider.
export function useSession() {
  const context = useContext(Context)
  if (context === null) throw new Error('Session provider is missing')
  return context
}
