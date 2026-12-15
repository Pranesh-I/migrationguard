import { useEffect, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { Link, Navigate, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { auth } from '../../api/auth'
import { ApiError } from '../../api/client'
import { useSession } from './session'

function returnPath(state: unknown): string {
  if (!state || typeof state !== 'object' || !('next' in state)) return '/'
  const { next } = state
  if (typeof next !== 'string' || !next.startsWith('/') || next.startsWith('//') ||
      next.includes('\\') || [...next].some(character => character.charCodeAt(0) <= 32)) return '/'
  const url = new URL(next, window.location.origin)
  if (url.origin !== window.location.origin || /^\/(login|register)\/?$/i.test(url.pathname)) return '/'
  return url.pathname + url.search + url.hash
}

function errorText(error: unknown) {
  if (!(error instanceof ApiError)) return 'Could not reach MigrationGuard. Try again.'
  const messages = new Map([
    ['invalid_credentials', 'Invalid email or password.'],
    ['registration_conflict', 'This email or organization is already in use.'],
    ['password_required', 'Choose a password to create your account.'],
    ['invitation_mismatch', 'This invitation belongs to a different account.'],
    ['already_member', 'You are already a member of this organization.'],
    ['invalid_csrf', 'Your browser verification expired. Try again.'],
    ['invalid_origin', 'Open MigrationGuard at its configured address and try again.'],
  ])
  const message = error.code && messages.get(error.code)
  if (message) return message
  if (error.status === 403) return 'You do not have permission to complete this action.'
  if (error.status === 404) return 'This invitation is invalid or has expired.'
  if (error.status === 422) return 'Check the form fields and try again.'
  if (error.status === 429) return 'Too many attempts. Wait a moment and try again.'
  return 'MigrationGuard could not complete the request. Try again.'
}

function AuthCard({ title, children }: { title: string; children: ReactNode }) {
  return <section className="auth-card" aria-labelledby="auth-title">
    <h1 id="auth-title">{title}</h1>
    {children}
  </section>
}

function SessionStatus() {
  const { session, retry } = useSession()
  if (session.status === 'loading') return <p role="status">Checking your session…</p>
  return <AuthCard title="MigrationGuard is unavailable">
    <p role="alert">Your session could not be verified.</p>
    <button type="button" onClick={retry}>Try again</button>
  </AuthCard>
}

export function RequireSession() {
  const { session } = useSession()
  const location = useLocation()
  if (session.status === 'ready') return <Outlet />
  if (session.status === 'guest') {
    return <Navigate to="/login" state={{ next: location.pathname + location.search + location.hash }} replace />
  }
  return <SessionStatus />
}

export function CredentialsScreen({ register = false }: { register?: boolean }) {
  const { session, setAccount } = useSession()
  const location = useLocation()
  const navigate = useNavigate()
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const next = returnPath(location.state)
  if (session.status === 'ready') return <Navigate to={next} replace />
  if (session.status !== 'guest') return <SessionStatus />

  const title = register ? 'Create your organization' : 'Sign in'
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const credentials = { email: String(form.get('email')).trim(), password: String(form.get('password')) }
    setPending(true)
    setError('')
    try {
      const account = register
        ? await auth.register({ ...credentials, org_slug: String(form.get('org_slug')).trim() })
        : await auth.login(credentials)
      setAccount(account)
      navigate(next, { replace: true })
    } catch (failure) {
      setError(errorText(failure))
    } finally {
      setPending(false)
    }
  }

  return <AuthCard title={title}>
    {!register && session.expired && <p role="status">Your session expired. Sign in again to continue.</p>}
    <form className="auth-form" onSubmit={submit}>
      <label>Email <input type="email" name="email" autoComplete="username" maxLength={320} required /></label>
      {register && <label>Organization slug
        <input name="org_slug" autoComplete="organization" maxLength={63} required
          pattern="[a-z0-9]+(?:-[a-z0-9]+)*" aria-describedby="slug-hint" />
        <span className="field-hint" id="slug-hint">Use lowercase letters, numbers, and hyphens.</span>
      </label>}
      <label>Password
        <input type="password" name="password" autoComplete={register ? 'new-password' : 'current-password'}
          minLength={register ? 12 : 1} maxLength={128} required aria-describedby={register ? 'password-hint' : undefined} />
        {register && <span id="password-hint" className="field-hint">Use at least 12 characters.</span>}
      </label>
      {error && <p className="form-error" role="alert">{error}</p>}
      <button disabled={pending}>{pending ? 'Please wait…' : title}</button>
    </form>
    <div className="auth-links">
      <Link to={register ? '/login' : '/register'} state={{ next }}>
        {register ? 'Sign in instead' : 'Create an organization'}
      </Link>
      <Link to="/invite">Accept an invitation</Link>
    </div>
  </AuthCard>
}

export function InvitationScreen() {
  const { session, setAccount, inviteToken, setInviteToken } = useSession()
  const location = useLocation()
  const navigate = useNavigate()
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    const token = new URLSearchParams(location.search).get('token')
    if (token === null) return
    setInviteToken(token.length <= 64 ? token : '')
    navigate('/invite', { replace: true })
  }, [location.search, navigate, setInviteToken])

  if (session.status !== 'guest' && session.status !== 'ready') return <SessionStatus />
  const signedIn = session.status === 'ready'

  async function accept(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const password = String(new FormData(event.currentTarget).get('password') ?? '')
    const token = inviteToken.trim()
    setPending(true)
    setError('')
    try {
      const account = await auth.invite({ token, ...(password && { password }) })
      setInviteToken('')
      setAccount(account)
      navigate('/', { replace: true })
    } catch (failure) {
      if (failure instanceof ApiError && failure.code === 'login_required') {
        setAccount(null)
        navigate('/login', { state: { next: '/invite' }, replace: true })
      } else {
        setError(errorText(failure))
      }
    } finally {
      setPending(false)
    }
  }

  return <AuthCard title="Accept an invitation">
    {session.status === 'ready' && <p>Signed in as {session.account.email}.</p>}
    <form className="auth-form" onSubmit={accept}>
      <label>Invitation token
        <input name="token" value={inviteToken} onChange={event => setInviteToken(event.target.value)}
          autoComplete="off" spellCheck={false} maxLength={64} required />
      </label>
      {!signedIn && <label>New password
        <input type="password" name="password" autoComplete="new-password" minLength={12} maxLength={128}
          aria-describedby="invite-password-hint" />
        <span id="invite-password-hint" className="field-hint">For a new account, choose at least 12 characters.</span>
      </label>}
      {error && <p className="form-error" role="alert">{error}</p>}
      <button disabled={pending}>{pending ? 'Accepting…' : 'Accept invitation'}</button>
    </form>
    {!signedIn && <div className="auth-links"><Link to="/login" state={{ next: '/invite' }}>Sign in to an existing account</Link></div>}
  </AuthCard>
}

export function SignOut() {
  const { setAccount } = useSession()
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')

  async function signOut() {
    setPending(true)
    setError('')
    try {
      await auth.logout()
      setAccount(null)
    } catch (failure) {
      if (!(failure instanceof ApiError && failure.status === 401)) setError(errorText(failure))
    } finally {
      setPending(false)
    }
  }

  return <div className="sign-out">
    <button type="button" disabled={pending} onClick={signOut}>{pending ? 'Signing out…' : 'Sign out'}</button>
    {error && <span role="alert" className="form-error">{error}</span>}
  </div>
}
