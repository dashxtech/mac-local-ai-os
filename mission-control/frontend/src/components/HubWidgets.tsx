// Hub widgets: the latest result of an automation or workflow, pinned on the Hub.
import { useCallback, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { ArrowLeft, ArrowRight, LayoutGrid, Loader2, Maximize2, Minimize2, Play, Plus, X } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ErrorLine } from './ui'

type Widget = { id: string, kind: 'automation' | 'workflow', source: string, title: string, size: 'normal' | 'wide',
  text?: string, at?: string | null, last_status?: string | null, last_at?: string | null, error?: string | null,
  running?: boolean, missing?: boolean }
type Source = { kind: 'automation' | 'workflow', source: string, name: string }

function ago(iso?: string | null) {
  if (!iso) return ''
  const s = (Date.now() - new Date(iso).getTime()) / 1000
  if (s < 90) return 'just now'
  if (s < 5400) return `${Math.round(s / 60)} min ago`
  if (s < 129600) return `${Math.round(s / 3600)} h ago`
  return new Date(iso).toLocaleDateString()
}

export function HubWidgets() {
  const [items, setItems] = useState<Widget[] | null>(null)
  const [sources, setSources] = useState<Source[]>([])
  const [adding, setAdding] = useState(false)
  const { error, run } = useError()
  const load = useCallback(() => run(async () => { const r = await call('/widgets'); setItems(r.widgets); setSources(r.sources) }), [run])
  const busy = !!items?.some(w => w.running)
  usePoll(load, busy ? 4000 : 30000, [busy ? 1 : 0])
  const act = (p: Promise<{ widgets: Widget[] }>) => run(async () => { const r = await p; setItems(r.widgets); if (busy) await load() })
  if (!items) return null
  if (!items.length && !sources.length) return null

  return <section className="space-y-3">
    <div className="flex items-center justify-between">
      <h3 className="flex items-center gap-2 text-sm font-semibold"><LayoutGrid size={16}/> Widgets</h3>
      <div className="relative">
        <button className="text-xs text-indigo-300 hover:text-indigo-200" onClick={() => setAdding(a => !a)}><Plus size={12} className="inline"/> Add a widget</button>
        {adding && <div className="absolute right-0 z-20 mt-1 max-h-72 w-72 overflow-auto rounded-xl border border-slate-700 bg-slate-900 p-1 text-xs shadow-xl">
          {!sources.length && <div className="p-3 text-slate-400">Make an automation or workflow first; its latest result can then sit here.</div>}
          {sources.map(s => <button key={s.kind + s.source} className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left hover:bg-slate-800"
            onClick={() => { setAdding(false); act(call('/widgets', { method: 'POST', body: JSON.stringify({ kind: s.kind, source: s.source }) })) }}>
            <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] uppercase text-slate-400">{s.kind}</span>{s.name}</button>)}
        </div>}
      </div>
    </div>
    <ErrorLine error={error}/>
    {!items.length && <p className="rounded-xl border border-dashed border-slate-700 p-4 text-center text-xs text-slate-500">
      Pin the latest result of an automation or workflow here, e.g. a morning briefing or a server check.</p>}
    <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
      {items.map((w, i) => <div key={w.id} className={`os-panel group flex min-h-40 flex-col p-4 ${w.size === 'wide' ? 'md:col-span-2' : ''}`}>
        <div className="mb-2 flex items-center gap-2">
          <span className={`h-2 w-2 shrink-0 rounded-full ${w.running ? 'animate-pulse bg-cyan-400' : w.last_status === 'failed' ? 'bg-rose-400' : w.at ? 'bg-emerald-400' : 'bg-slate-600'}`}/>
          <span className="min-w-0 flex-1 truncate text-sm font-semibold text-slate-100">{w.title}</span>
          <span className="hidden items-center gap-1 text-slate-500 group-hover:flex">
            <button title="Move left" disabled={i === 0} onClick={() => act(call(`/widgets/${w.id}`, { method: 'PATCH', body: JSON.stringify({ move: -1 }) }))}><ArrowLeft size={12}/></button>
            <button title="Move right" disabled={i === items.length - 1} onClick={() => act(call(`/widgets/${w.id}`, { method: 'PATCH', body: JSON.stringify({ move: 1 }) }))}><ArrowRight size={12}/></button>
            <button title={w.size === 'wide' ? 'Make it smaller' : 'Make it wider'} onClick={() => act(call(`/widgets/${w.id}`, { method: 'PATCH', body: JSON.stringify({ size: w.size === 'wide' ? 'normal' : 'wide' }) }))}>{w.size === 'wide' ? <Minimize2 size={12}/> : <Maximize2 size={12}/>}</button>
            <button title="Remove from the Hub" className="hover:text-rose-300" onClick={() => act(call(`/widgets/${w.id}`, { method: 'DELETE' }))}><X size={13}/></button>
          </span>
        </div>
        <div className="prose prose-invert prose-sm max-h-60 min-h-0 flex-1 overflow-auto text-xs leading-relaxed text-slate-300 [&_p]:my-1 [&_ul]:list-disc [&_ul]:pl-4 [&_ol]:list-decimal [&_ol]:pl-4">
          {w.missing ? <p className="text-amber-300">The {w.kind} was deleted.</p>
            : w.text ? <ReactMarkdown>{w.text}</ReactMarkdown>
            : <p className="text-slate-500">No result yet. Run it once.</p>}
        </div>
        {w.error && <div className="mt-1 truncate text-[11px] text-rose-300" title={w.error}>Last run failed: {w.error}</div>}
        <div className="mt-2 flex items-center justify-between text-[11px] text-slate-500">
          <span>{w.at ? `Updated ${ago(w.at)}` : ''}</span>
          {!w.missing && <button className="flex items-center gap-1 text-indigo-300 hover:text-indigo-200 disabled:opacity-50" disabled={w.running}
            onClick={() => act(call(`/widgets/${w.id}/run`, { method: 'POST' }))}>
            {w.running ? <><Loader2 size={11} className="animate-spin"/> Running…</> : <><Play size={11}/> Run now</>}</button>}
        </div>
      </div>)}
    </div>
  </section>
}
