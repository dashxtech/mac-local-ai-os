// Shared fetch + polling helpers for the newer pages.
import { useCallback, useEffect, useRef, useState } from 'react'
import { ensureSession } from './session'

export async function call(path: string, init: RequestInit = {}) {
  await ensureSession()
  const r = await fetch('/api/v1' + path, {
    ...init, cache: 'no-store',
    headers: init.body ? { 'Content-Type': 'application/json' } : {},
  })
  if (r.status === 204) return {}
  const data = await r.json().catch(() => ({}))
  if (!r.ok) {
    const d = data.detail
    throw new Error(typeof d === 'string' ? d : Array.isArray(d) ? d.map((x: { msg?: string, loc?: unknown[] }) => x.msg).join(', ') : `HTTP ${r.status}`)
  }
  return data
}

export function useError() {
  const [error, setError] = useState('')
  const run = useCallback(async (fn: () => Promise<void>) => {
    setError('')
    try { await fn() } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }, [])
  return { error, run, setError }
}

export function usePoll(fn: () => void | Promise<void>, ms: number, deps: unknown[] = []) {
  // The next round starts only after the previous one finished (no pile-up on a slow
  // remote link). Hidden tabs refresh rarely; coming back refreshes at once.
  // ms <= 0 switches polling off.
  const ref = useRef(fn)
  useEffect(() => { ref.current = fn })
  useEffect(() => {
    if (ms <= 0) return
    let stopped = false, running = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const tick = async () => {
      if (stopped) return
      running = true
      try { await ref.current() } catch { /* the page shows its own error */ } finally { running = false }
      if (!stopped) timer = setTimeout(tick, document.hidden ? Math.max(ms * 6, 60000) : ms)
    }
    const onVisible = () => {
      if (!document.hidden && !running && !stopped) { clearTimeout(timer); void tick() }
    }
    void tick()
    document.addEventListener('visibilitychange', onVisible)
    return () => { stopped = true; clearTimeout(timer); document.removeEventListener('visibilitychange', onVisible) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ms, ...deps])
}

export const fmtTokens = (n?: number | null) => {
  if (n === undefined || n === null) return '—'
  if (n >= 1e9) return (n / 1e9).toFixed(2) + ' B'
  if (n >= 1e6) return (n / 1e6).toFixed(n >= 1e7 ? 1 : 2) + ' M'
  if (n >= 1e4) return (n / 1e3).toFixed(0) + ' k'
  if (n >= 1e3) return (n / 1e3).toFixed(1) + ' k'
  return String(n)
}

export const money = (v?: number | null, cur = 'USD') => {
  if (v === undefined || v === null) return '—'
  const digits = v !== 0 && Math.abs(v) < 0.1 ? 4 : 2
  return `${v.toFixed(digits)} ${cur}`
}
