// macOS shows chip power only to an administrator. Until that is allowed once, this
// panel explains the empty readings on Hardware and sets them up with one click.
import { useState } from 'react'
import { Loader2, Zap } from 'lucide-react'
import { call, usePoll } from '../lib/api'
import { CopyLine } from './CopyLine'

export function PowerSetup() {
  const [command, setCommand] = useState<string | null>(null)
  const [state, setState] = useState<'idle' | 'asking' | 'waiting'>('idle')
  const [error, setError] = useState('')
  usePoll(async () => {
    try { setCommand((await call('/history/power-setup')).command) } catch { /* the next poll tries again */ }
  }, state === 'waiting' ? 2000 : 10000, [state])

  async function setup() {
    setState('asking'); setError('')
    try { await call('/history/power-setup', { method: 'POST' }); setState('waiting') }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); setState('idle') }
  }

  if (!command) return null
  return <section className="os-panel border-amber-800/60 p-4 text-sm">
    <h2 className="mb-1 flex items-center gap-2 font-semibold text-amber-200"><Zap size={16}/> Turn on power readings</h2>
    <p className="max-w-3xl text-xs text-slate-300">Chip power, CPU cluster activity, GPU activity and electricity cost show N/A, because macOS gives
      them only to an administrator. Allow it once: the app may then run one read-only command (powermetrics, with fixed options), and nothing else.</p>
    <div className="mt-3 flex flex-wrap items-center gap-3 text-xs">
      <button className="os-primary" disabled={state !== 'idle'} onClick={() => void setup()}>
        {state === 'idle' ? <Zap size={14}/> : <Loader2 size={14} className="animate-spin"/>} Set up power readings</button>
      <span className="text-slate-400">{state === 'asking' ? 'macOS is asking for an administrator name and password.'
        : state === 'waiting' ? 'Done. Waiting for the first reading…' : 'macOS asks for an administrator password. The app never sees it.'}</span>
    </div>
    {error && <p className="mt-2 text-xs text-rose-300">{error}</p>}
    <details className="mt-3 text-xs text-slate-400">
      <summary className="cursor-pointer">Or run it in Terminal</summary>
      <div className="mt-2"><CopyLine text={command}/></div>
    </details>
  </section>
}
