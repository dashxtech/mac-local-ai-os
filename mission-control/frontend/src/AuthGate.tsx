// 164F: shows a login form when the page is opened from another device
// in the LAN. On this Mac the session is created automatically.
import { useEffect, useState, type ReactNode } from 'react'
import { LogIn, LogOut } from 'lucide-react'
import { authStatus, ensureSession, login, logout, type AuthStatus } from './lib/session'
import { BrandLogo } from './components/BrandLogo'

export function AuthGate({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<AuthStatus | null>(null)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    void (async () => {
      await ensureSession()
      setStatus(await authStatus())
    })()
  }, [])

  async function submit(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError('')
    const err = await login(username.trim(), password)
    setBusy(false)
    if (err) { setError(err); return }
    setPassword('')
    setStatus(await authStatus())
  }

  if (status === null) return <div className="p-8 text-sm text-slate-400">Loading…</div>

  if (!status.authenticated) {
    return <div className="flex min-h-screen items-center justify-center p-5">
      <form onSubmit={e => void submit(e)} className="os-panel grid w-full max-w-sm gap-3 p-6 text-sm">
        <div className="flex items-center gap-3"><BrandLogo size={36}/><h1 className="text-lg font-semibold">Mac Local AI OS <span className="text-sm font-normal text-slate-400">by DashX</span></h1></div>
        <p className="text-xs text-slate-400">{status.local && status.password_required
          ? 'Remote access is set up, so this Mac asks for your user name and password too.'
          : 'Sign in to use Mac Local AI OS from this device.'}</p>
        <input className="os-field" autoComplete="username" placeholder="User name"
          value={username} onChange={e => setUsername(e.target.value)} autoFocus/>
        <input className="os-field" type="password" autoComplete="current-password" placeholder="Password"
          value={password} onChange={e => setPassword(e.target.value)}/>
        {error && <div className="text-rose-400">{error}</div>}
        <button className="os-action justify-center" disabled={busy || !username || !password}>
          <LogIn size={15}/> {busy ? 'Signing in…' : 'Sign in'}
        </button>
      </form>
    </div>
  }

  return <>
    {(!status.local || status.password_required) && status.user && status.user !== 'local' && <div className="fixed right-3 bottom-3 z-50 flex items-center gap-2 rounded-full border border-slate-700 bg-slate-900/90 px-3 py-1 text-xs text-slate-300">
      {status.user} · {status.role}
      <button title="Sign out" onClick={() => void logout()}><LogOut size={13}/></button>
    </div>}
    {children}
  </>
}
