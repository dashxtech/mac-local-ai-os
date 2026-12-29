// Helper model: a small local model for background work (memory, search words,
// web result checks, titles, privacy check), so the main model only chats.
import { useCallback, useState } from 'react'
import { Download, Loader2, Play, Sparkles, Square } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ErrorLine, Pill, Section, Toggle } from './ui'

type Model = { id: string, label: string, ram_gb: number, download_gb: number, text: string }
type Job = { state: string, step: string, error: string | null, log: string[] }
type Helper = { enabled: boolean, model: string, repo: string | null, installed: boolean, running: boolean, starting: boolean,
  memory_bytes: number | null, idle_minutes: number, supported: boolean, recommended: string, catalog: Model[], job: Job,
  test?: { answer: string, start_seconds: number, answer_seconds: number } }

const gb = (b: number) => `${(b / 1024 ** 3).toFixed(1)} GB`

export function HelperModelPanel() {
  const [h, setH] = useState<Helper | null>(null)
  const [busy, setBusy] = useState('')
  const { error, run } = useError()
  const load = useCallback(() => run(async () => setH(await call('/helper-model'))), [run])
  usePoll(load, h?.job.state === 'running' || h?.starting ? 2000 : 15000, [h?.job.state, h?.starting])
  const act = (key: string, path: string, body?: unknown) => run(async () => {
    setBusy(key)
    try { setH(await call('/helper-model' + path, { method: body === undefined ? 'POST' : 'PUT', ...(body === undefined ? {} : { body: JSON.stringify(body) }) })) } finally { setBusy('') }
  })

  if (!h) return <ErrorLine error={error}/>
  const pick = h.catalog.find(m => m.id === h.model) ?? h.catalog[0]
  const installing = h.job.state === 'running'
  return <Section icon={<Sparkles size={16} className="text-indigo-300"/>} title="Helper model"
    subtitle="A small local model for the work in the background: memory notes, search words, checking web results, export titles, the privacy check and settings from chat. Your main model only chats, so it never waits for that work."
    right={h.running ? <Pill tone="ok">Running{h.memory_bytes ? ` · ${gb(h.memory_bytes)}` : ''}</Pill>
      : h.starting ? <Pill tone="info">Starting…</Pill> : h.installed && h.enabled ? <Pill tone="off">Sleeping · starts when needed</Pill> : undefined}>
    <ErrorLine error={error}/>
    <div className="grid gap-2 sm:grid-cols-2">
      {h.catalog.map(m => <button key={m.id} disabled={installing || !!busy}
        onClick={() => void act('model', '', { enabled: h.enabled, model: m.id })}
        className={`rounded-xl border p-3 text-left text-xs transition ${h.model === m.id ? 'border-indigo-500 bg-indigo-500/10 ring-1 ring-indigo-500/60' : 'border-slate-800 hover:border-slate-600'}`}>
        <div className="flex items-center justify-between gap-2"><span className="font-medium text-slate-100">{m.label}</span>
          {m.id === h.recommended && <Pill tone="violet">Best for this Mac</Pill>}</div>
        <p className="mt-1 text-slate-400">{m.text}</p>
        <p className="mt-1 text-slate-500">About {m.ram_gb} GB of memory while running · {m.download_gb} GB download</p>
      </button>)}
    </div>
    <div className="mt-3 flex flex-wrap items-center gap-3 text-xs">
      {h.installed
        ? <Toggle on={h.enabled} onChange={on => void act('toggle', '', { enabled: on, model: h.model })} label="Use the helper model"/>
        : <button className="os-primary inline-flex items-center gap-1" disabled={installing || !h.supported} onClick={() => void act('install', '/install')}>
            {installing ? <Loader2 size={13} className="animate-spin"/> : <Download size={13}/>} Install {pick.label}</button>}
      {h.installed && <span className="text-slate-300">{h.enabled ? `On. It stops by itself after ${h.idle_minutes} minutes without work.` : 'Off: the main model does the background work in quiet moments.'}</span>}
      {h.installed && h.enabled && <button className="os-action inline-flex items-center gap-1" disabled={!!busy} onClick={() => void act('test', '/test')}>
        {busy === 'test' ? <Loader2 size={12} className="animate-spin"/> : <Play size={12}/>} Test</button>}
      {h.running && <button className="os-action inline-flex items-center gap-1" disabled={!!busy} onClick={() => void act('stop', '/stop')}><Square size={12}/> Stop now</button>}
    </div>
    {!h.supported && <p className="mt-2 text-xs text-amber-300">The helper model needs a Mac with Apple Silicon.</p>}
    {(installing || h.job.state === 'failed') && <div className="mt-3 text-xs">
      <p className={h.job.state === 'failed' ? 'text-rose-300' : 'text-slate-300'}>{h.job.state === 'failed' ? `Install failed: ${h.job.error}` : h.job.step}</p>
      {h.job.log.length > 0 && <pre className="mt-1 max-h-28 overflow-auto rounded-lg bg-slate-950 p-2 text-[11px] text-slate-500">{h.job.log.join('\n')}</pre>}
    </div>}
    {h.job.state === 'done' && !h.running && <p className="mt-2 text-xs text-emerald-300">{h.job.step}</p>}
    {h.test && <p className="mt-2 text-xs text-emerald-300">Answered in {h.test.answer_seconds} s{h.test.start_seconds > 0.5 ? ` (start took ${h.test.start_seconds} s)` : ''}: {h.test.answer}</p>}
  </Section>
}
