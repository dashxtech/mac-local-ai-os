// Nodes: which Ollama models are in the node's memory, with Load / Unload.
import { useState } from 'react'
import { Loader2, MemoryStick } from 'lucide-react'
import { call, useError } from '../lib/api'
import { ErrorLine } from './ui'

export type NodeMemoryT = {
  loaded: { name: string, size_bytes?: number | null, context?: number | null, expires_at?: string | null }[]
  loading: { model: string, since: number } | null, error: string | null
}

function until(at?: string | null) {
  const ms = at ? Date.parse(at) - Date.now() : NaN
  if (Number.isNaN(ms)) return ''
  return ms > 30 * 86400e3 || ms < 0 ? 'stays in memory' : `until ${new Date(Date.parse(at!)).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' })}`
}

export function NodeMemory({ id, models, memory, main, keep, keptOnly, skipThinking, onChanged }: { id: string, models: string[], memory: NodeMemoryT, main: string, keep: string[], keptOnly: boolean, skipThinking: boolean, onChanged: () => void }) {
  const [pick, setPick] = useState('')
  const [busy, setBusy] = useState(false)
  const { error, run } = useError()
  const act = (action: 'load' | 'unload', model: string) => run(async () => {
    setBusy(true)
    try { await call(`/nodes/${id}/${action}`, { method: 'POST', body: JSON.stringify({ model }) }); setPick('') }
    finally { setBusy(false); onChanged() }
  })
  const save = (change: { main_model?: string, kept_only?: boolean, skip_thinking?: boolean }) => run(async () => {
    setBusy(true)
    try { await call(`/nodes/${id}`, { method: 'PUT', body: JSON.stringify(change) }) }
    finally { setBusy(false); onChanged() }
  })
  const idle = models.filter(m => !memory.loaded.some(l => l.name === m))
  const minutes = memory.loading ? Math.floor((Date.now() / 1000 - memory.loading.since) / 60) : 0

  return <div className="mb-3 space-y-2 rounded-lg border border-slate-800 p-2 text-xs">
    <label className="block text-slate-400">Main model (used when you do not pick another one)
      <select className="os-field mt-1 w-full py-1 text-xs" value={main} disabled={busy} onChange={e => void save({ main_model: e.target.value })}>
        <option value="">Automatic: one that is in memory</option>
        {[...new Set(main ? [main, ...models] : models)].map(m => <option key={m}>{m}</option>)}
      </select>
    </label>
    <div className="flex items-center gap-1.5 text-slate-400"><MemoryStick size={13}/> In memory now (answers at once)</div>
    {memory.loaded.map(m => <div key={m.name} className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <span className="min-w-0 flex-1 break-all font-mono text-emerald-300">{m.name}</span>
      <span className="text-slate-500">{[m.size_bytes ? `${(m.size_bytes / 1024 ** 3).toFixed(0)} GB` : '', m.context ? `${m.context} context` : '', until(m.expires_at)].filter(Boolean).join(' · ')}</span>
      <button className="os-action py-0.5 text-xs" disabled={busy || !!memory.loading} onClick={() => void act('unload', m.name)}>Unload</button>
    </div>)}
    {memory.loaded.length === 0 && !memory.loading && <div className="text-slate-500">Nothing. The first question has to load the model, which can take minutes.</div>}
    {memory.loading
      ? <div className="flex items-center gap-2 text-cyan-300"><Loader2 size={13} className="shrink-0 animate-spin"/><span className="break-all">Loading {memory.loading.model}{minutes > 0 ? ` (${minutes} min)` : ''}…</span></div>
      : idle.length > 0 && <div className="flex gap-2">
        <select aria-label="Model to load" className="os-field min-w-0 flex-1 py-1 text-xs" value={pick} onChange={e => setPick(e.target.value)}>
          <option value="">Choose a model to load…</option>
          {idle.map(m => <option key={m}>{m}</option>)}
        </select>
        <button className="os-action py-1 text-xs" disabled={!pick || busy} onClick={() => void act('load', pick)}>Load and keep</button>
      </div>}
    {(keep.length > 0 || keptOnly) && <label className="flex items-start gap-2 text-slate-400">
      <input type="checkbox" className="mt-0.5" checked={keptOnly} disabled={busy} onChange={e => void save({ kept_only: e.target.checked })}/>
      <span>Offer only the main model and the ones kept in memory when choosing a model{keptOnly ? '' : ` (now all ${models.length})`}</span>
    </label>}
    <label className="flex items-start gap-2 text-slate-400">
      <input type="checkbox" className="mt-0.5" checked={skipThinking} disabled={busy} onChange={e => void save({ skip_thinking: e.target.checked })}/>
      <span>Answer without thinking first (fastest). A chat can still choose a level under Reasoning.</span>
    </label>
    <ErrorLine error={error || memory.error || ''}/>
  </div>
}
