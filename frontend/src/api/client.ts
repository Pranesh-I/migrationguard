type ApiPath = `/${string}`
type RequestOptions = {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
  body?: object
  signal?: AbortSignal
  session?: 'required' | 'optional'
  idempotencyKey?: string
  onResponseHeaders?: (headers: Headers) => void
}

export const sessionEvents = new EventTarget()

export class ApiError extends Error {
  readonly status: number
  readonly code?: string
  readonly retryAfter?: string

  constructor(status: number, code?: string, retryAfter?: string) {
    super(`API request failed (${status})`)
    this.status = status
    this.code = code
    this.retryAfter = retryAfter
  }
}

let pendingCsrf: Promise<string> | undefined

function csrfToken() {
  pendingCsrf ??= apiRequest<{ csrf_token: string }>('/auth/csrf', { session: 'optional' })
    .then(({ csrf_token }) => csrf_token)
    .finally(() => { pendingCsrf = undefined })
  return pendingCsrf
}

export async function apiRequest<T>(path: ApiPath, options: RequestOptions = {}): Promise<T> {
  const { method = 'GET', body, signal, session = 'required' } = options
  const headers = new Headers({ Accept: 'application/json' })
  if (method !== 'GET') headers.set('X-CSRF-Token', await csrfToken())
  if (options.idempotencyKey) headers.set('Idempotency-Key', options.idempotencyKey)
  if (body !== undefined) headers.set('Content-Type', 'application/json')
  const response = await fetch(`/api/v1${path}`, {
    method, headers, signal, credentials: 'same-origin', cache: 'no-store', redirect: 'error',
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!response.ok) {
    const error: unknown = await response.json().catch(() => undefined)
    const code = error && typeof error === 'object' && 'code' in error && typeof error.code === 'string'
      ? error.code
      : undefined
    if (response.status === 401 && session === 'required') {
      sessionEvents.dispatchEvent(new Event('expired'))
    }
    throw new ApiError(response.status, code, response.headers.get('Retry-After') ?? undefined)
  }
  options.onResponseHeaders?.(response.headers)
  return response.status === 204 ? undefined as T : await response.json() as T
}
