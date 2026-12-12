import { apiRequest } from './client'

export type Account = {
  id: string
  email: string
  memberships: { org_id: string; org_slug: string; role: 'admin' | 'developer' | 'viewer' }[]
}

type Credentials = { email: string; password: string }

export const auth = {
  me: (signal?: AbortSignal) => apiRequest<Account>('/auth/me', { signal, session: 'optional' }),
  login: (body: Credentials) =>
    apiRequest<Account>('/auth/login', { method: 'POST', body, session: 'optional' }),
  register: (body: Credentials & { org_slug: string }) =>
    apiRequest<Account>('/auth/register', { method: 'POST', body, session: 'optional' }),
  invite: (body: { token: string; password?: string }) =>
    apiRequest<Account>('/auth/invitations/accept', { method: 'POST', body, session: 'optional' }),
  logout: () => apiRequest<void>('/auth/logout', { method: 'POST' }),
}
