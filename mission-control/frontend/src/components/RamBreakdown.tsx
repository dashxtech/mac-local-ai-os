// What uses the Mac's memory: this app's pieces and the AI engines (Activity Monitor numbers).
import { useCallback, useState } from 'react'
import { Cpu, Loader2, MemoryStick } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ErrorLine, Section } from './ui'

type Row = { id: string, label: string, bytes: number, processes: number, detail?: string }
type Ram = { total: number, used: number, percent: number, rows: Row[], ours: number, other: number, can_free_voice: boolean,
  freed?: { speech_recognition: boolean, natural_voices: boolean } }

const COLORS: Record<string, string> = { splash: '#6366f1', helper: '#e879f9', embedder: '#2dd4bf', app: '#22d3ee', voice: '#a78bfa', browser: '#f59e0b',
  ollama: '#34d399', lmstudio: '#f472b6', openwebui: '#60a5fa' }

function gb(bytes: number) {
  const g = bytes / 1024 ** 3
  return g >= 10 ? `${Math.round(g)} GB` : g >= 1 ? `${g.toFixed(1)} GB` : `${Math.round(bytes / 1024 ** 2)} MB`
}

export function RamBreakdown() {
  const [r, setR] = useState<Ram | null>(null)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  const { error, run } = useError()
  const load = useCallback(() => run(async () => { setR(await call('/system/ram')) }), [run])
  usePoll(load, 10000)

  const free = () => run(async () => {
    setBusy(true)
    try {
      const out: Ram = await call('/system/ram/free-voice', { method: 'POST' })
      setR(out)
      const f = out.freed
      setNote(f && (f.speech_recognition || f.natural_voices)
        ? 'Voice models freed. They load again the next time you talk (the first answer takes a few seconds longer).'
        : 'Nothing to free: no voice model was loaded.')
    } finally { setBusy(false) }
  })

  if (!r) return <ErrorLine error={error}/>
  const scale = Math.max(r.total, 1)
  return <Section icon={<MemoryStick size={16}/>} title="What is using memory"
    subtitle="This app and the AI engines, measured like Activity Monitor does (GPU memory of local models included)."
    right={r.can_free_voice ? <button className="os-action inline-flex items-center gap-1 text-xs" disabled={busy} onClick={() => void free()}>
      {busy ? <Loader2 size={12} className="animate-spin"/> : <Cpu size={12}/>} Free voice memory</button> : undefined}>
    <ErrorLine error={error}/>
    <div className="flex h-3 overflow-hidden rounded-full bg-slate-800" title={`${gb(r.used)} of ${gb(r.total)} in use`}>
      {r.rows.map(row => <div key={row.id} style={{ width: `${(row.bytes / scale) * 100}%`, background: COLORS[row.id] ?? '#94a3b8' }} title={`${row.label}: ${gb(row.bytes)}`}/>)}
      <div style={{ width: `${(r.other / scale) * 100}%` }} className="bg-slate-600" title={`Other apps and macOS: ${gb(r.other)}`}/>
    </div>
    <div className="mt-4 space-y-2 text-sm">
      {r.rows.map(row => <div key={row.id} className="flex items-start gap-3">
        <span className="mt-1.5 h-2.5 w-2.5 shrink-0 rounded-full" style={{ background: COLORS[row.id] ?? '#94a3b8' }}/>
        <div className="min-w-0 flex-1">
          <div className="flex justify-between gap-3"><span className="text-slate-200">{row.label}</span><span className="tabular-nums text-slate-300">{gb(row.bytes)}</span></div>
          {row.detail && <div className="text-xs text-slate-500">{row.detail}</div>}
        </div>
      </div>)}
      <div className="flex items-start gap-3">
        <span className="mt-1.5 h-2.5 w-2.5 shrink-0 rounded-full bg-slate-600"/>
        <div className="flex flex-1 justify-between gap-3"><span className="text-slate-400">Other apps and macOS (incl. file cache)</span><span className="tabular-nums text-slate-400">{gb(r.other)}</span></div>
      </div>
    </div>
    {note && <p className="mt-3 text-xs text-emerald-300">{note}</p>}
    <p className="mt-3 text-xs text-slate-500">A local model's memory grows while it keeps conversations in its cache (KV cache, see AI Runtime Memory above) and shrinks when the model is reloaded.</p>
  </Section>
}
