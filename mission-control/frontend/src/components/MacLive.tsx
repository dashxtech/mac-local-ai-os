// Shown on every page while something uses an app on the Mac: what it does,
// a live picture of that one window, and Stop. Also asks the questions of a
// replay (continue, text to type).
import { useCallback, useEffect, useRef, useState } from 'react'
import { ChevronDown, ChevronUp, EyeOff, MousePointerClick, OctagonX } from 'lucide-react'
import { call, usePoll } from '../lib/api'
import { ensureSession } from '../lib/session'

type Replay = { name: string, app: string, index: number, total: number, step: string, message: string,
  status: 'running' | 'confirm' | 'handoff' | 'input' | 'done' | 'failed' }
type Live = { active: boolean, hidden?: boolean, who?: string, app?: string, title?: string, doing?: string,
  private?: boolean, replay: Replay | null, recording: { app: string, steps: string[] } | null }

function Picture({ hidden }: { hidden?: boolean }) {
  const [src, setSrc] = useState('')
  const last = useRef('')
  usePoll(async () => {
    await ensureSession()
    const r = await fetch('/api/v1/mac-control/picture', { cache: 'no-store' })
    const url = r.status === 200 ? URL.createObjectURL(await r.blob()) : ''
    if (last.current) URL.revokeObjectURL(last.current)
    last.current = url
    setSrc(url)
  }, hidden ? 0 : 2000)
  useEffect(() => () => { if (last.current) URL.revokeObjectURL(last.current) }, [])
  if (hidden || !src) return <div className="flex h-32 items-center justify-center gap-2 rounded-lg bg-black/40 text-xs text-slate-400">
    <EyeOff size={14}/> {hidden ? 'Hidden while you sign in or pay' : 'No picture right now'}</div>
  return <img src={src} alt="Live view of the window" className="max-h-64 w-full rounded-lg border border-slate-800 object-contain"/>
}

export function MacLive() {
  const [s, setS] = useState<Live | null>(null)
  const [open, setOpen] = useState(() => window.innerWidth >= 640)
  const [text, setText] = useState('')
  const [error, setError] = useState('')
  const [dismissed, setDismissed] = useState('')
  const load = useCallback(async () => {
    try { setS(await call('/mac-control/live')) } catch { setS(null) }     // not an admin, or offline
  }, [])
  usePoll(load, s?.active ? 1500 : 5000, [s?.active])
  const post = async (path: string, body?: object) => {
    setError('')
    try { await call('/mac-control' + path, { method: 'POST', ...(body ? { body: JSON.stringify(body) } : {}) }); setText('') }
    catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    await load()
  }
  const r = s?.replay
  const ended = r && (r.status === 'done' || r.status === 'failed') ? `${r.name}:${r.status}:${r.message}` : ''
  const showEnd = !!ended && ended !== dismissed && !s?.active
  useEffect(() => {
    if (!ended || r?.status === 'failed') return
    const t = setTimeout(() => setDismissed(ended), 8000)
    return () => clearTimeout(t)
  }, [ended, r?.status])
  if (!s || (!s.active && !showEnd)) return null
  const waiting = r && ['confirm', 'handoff', 'input'].includes(r.status)
  return <div className="os-panel fixed inset-x-3 bottom-14 z-40 border border-rose-900/60 p-3 text-sm shadow-2xl sm:left-auto sm:right-5 sm:w-96"
    role="status">
    <div className="flex items-center gap-2">
      <MousePointerClick size={16} className="shrink-0 text-rose-300"/>
      <div className="min-w-0 flex-1">
        <div className="truncate font-medium">{showEnd ? `Replay: ${r?.name}` : s.recording ? `Recording ${s.recording.app}`
          : s.hidden ? `${s.who ?? 'An agent'} is using an app` : `${s.who} is using ${s.app}`}</div>
        <div className="truncate text-xs text-slate-400">{showEnd ? r?.message : s.recording ? `${s.recording.steps.length} steps so far`
          : r && r.status === 'running' ? `Step ${r.index} of ${r.total}: ${r.step}` : s.doing || s.title}</div>
      </div>
      {!s.hidden && s.active && !s.recording && <button className="os-action" aria-label={open ? 'Hide the live view' : 'Show the live view'} onClick={() => setOpen(!open)}>
        {open ? <ChevronDown size={14}/> : <ChevronUp size={14}/>}</button>}
      {s.active ? <button className="flex items-center gap-1 rounded-lg bg-rose-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-rose-500"
        onClick={() => void post('/stop')}><OctagonX size={14}/> Stop</button>
        : <button className="os-action" onClick={() => setDismissed(ended)}>Close</button>}
    </div>
    {waiting && r && <div className="mt-2 space-y-2 rounded-lg border border-amber-800/60 bg-amber-950/20 p-2 text-xs">
      <p className="break-words">{r.status === 'confirm' ? `Do this step? ${r.message}` : r.message}</p>
      {r.status === 'input' && <input className="os-field w-full text-xs" autoFocus value={text} onChange={e => setText(e.target.value)}/>}
      <button className="os-primary" disabled={r.status === 'input' && !text.trim()} onClick={() => void post('/replay/continue', { text })}>
        {r.status === 'confirm' ? 'Yes, do it' : 'Continue'}</button>
    </div>}
    {error && <p className="mt-2 text-xs text-rose-300">{error}</p>}
    {s.active && open && !s.hidden && !s.recording && <div className="mt-2"><Picture hidden={s.private}/></div>}
  </div>
}
