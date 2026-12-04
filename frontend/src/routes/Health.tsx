import { useState } from 'react'

export function Health() {
  const [status, setStatus] = useState('Ready to check')
  const [checking, setChecking] = useState(false)

  async function checkReadiness() {
    setChecking(true)
    setStatus('Checking service readiness')
    try {
      const response = await fetch('/api/v1/readyz', {
        headers: { Accept: 'application/json' },
        signal: AbortSignal.timeout(10_000),
      })
      setStatus(response.ok ? 'Services are ready' : 'Services are unavailable')
    } catch {
      setStatus('Could not reach the API')
    } finally {
      setChecking(false)
    }
  }

  return (
    <>
      <h1>Service health</h1>
      <button disabled={checking} onClick={checkReadiness}>Check readiness</button>
      <p role="status">{status}</p>
    </>
  )
}
