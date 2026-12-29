// Sign-in for the UI.
// On this Mac (loopback) the backend sets an HttpOnly session cookie
// automatically, so no key has to be pasted. From another device in the
// LAN (164K) the user logs in with a user name and password.
// SESSION is a marker meaning "authenticated by cookie, send no header".
export const SESSION = '__session__'

export type AuthStatus = {
  authenticated: boolean
  local: boolean
  password_required?: boolean
  user?: string
  role?: 'admin' | 'operator' | 'viewer'
}

let pending: Promise<boolean> | null = null

export async function authStatus(): Promise<AuthStatus> {
  try {
    const ctrl = new AbortController()
    const timer = setTimeout(() => ctrl.abort(), 10000)    // a dropped proxy connection must not hang the UI
    const r = await fetch('/api/v1/auth/status', { cache: 'no-store', credentials: 'same-origin', signal: ctrl.signal })
      .finally(() => clearTimeout(timer))
    if (r.ok) return await r.json()
    return { authenticated: false, local: false }
  } catch {
    return { authenticated: false, local: false }
  }
}

export function ensureSession(): Promise<boolean> {
  if (!pending) {
    pending = (async () => {
      const status = await authStatus()
      if (status.authenticated) return true
      // The automatic session exists only for the browser on this Mac (and not when
      // remote access is set up); elsewhere the login form shows without a failed request.
      if (!status.local || status.password_required) return false
      const r = await fetch('/api/v1/auth/session', {
        method: 'POST',
        credentials: 'same-origin',
        cache: 'no-store',
      }).catch(() => null)
      return !!r?.ok
    })().then(ok => {
      if (!ok) pending = null
      return ok
    })
  }
  return pending
}

export async function login(username: string, password: string): Promise<string | null> {
  const r = await fetch('/api/v1/auth/login', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password }),
  }).catch(() => null)
  if (!r) return 'Backend not reachable'
  if (r.ok) { pending = null; return null }
  const data = await r.json().catch(() => ({}))
  return typeof data.detail === 'string' ? data.detail : `HTTP ${r.status}`
}

export async function logout() {
  await fetch('/api/v1/auth/logout', { method: 'POST', credentials: 'same-origin' }).catch(() => null)
  pending = null
  location.reload()
}

export function authHeaders(token: string): Record<string, string> {
  return token && token !== SESSION
    ? { Authorization: `Bearer ${token}` }
    : {}
}
