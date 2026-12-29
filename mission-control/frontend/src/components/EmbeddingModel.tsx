// Brain / Knowledge: which local engine and model make the embeddings.
// The built-in one, Splash, Ollama, oMLX, LM Studio, llama.cpp and other local connections.
import { useCallback, useState } from 'react'
import { Brain, Check, Copy, Download, Link, Loader2, RefreshCw, Save, Server, TriangleAlert, Type } from 'lucide-react'
import { call, usePoll } from '../lib/api'
import { go } from '../lib/nav'
import type { EngineJob } from './EngineInstaller'

export type EmbedSettings = { provider: string, model: string, chunk_chars: number, top_k: number }
type Engine = {
  id: string | null, kind: string, name: string, models: string[], note: string | null, detected?: string,
  status: 'ready' | 'no_model' | 'offline' | 'needs_key' | 'missing' | 'unsupported',
  command: string | null, download: { name: string, size_gb: number } | null, job: EngineJob | null,
}
const OTHER = '__other__'
const badge = (e: Engine): [string, string] => e.detected ? ['Not connected', 'border-sky-700 text-sky-300']
  : e.kind === 'builtin' && e.status === 'no_model' ? ['Not downloaded', 'border-sky-700 text-sky-300']
    : e.kind === 'builtin' && e.status === 'unsupported' ? ['Not for this Mac', 'border-slate-700 text-slate-500'] : STATUS[e.status]
const cardText = (e: Engine) => e.status === 'ready' ? e.models.slice(0, 3).join(', ')
  : e.kind === 'builtin' ? (e.status === 'unsupported' ? 'Needs Apple silicon.' : 'Recommended. Works without any other engine.')
    : e.status === 'unsupported' ? 'Runs chat models only.' : e.status === 'no_model' ? 'No embedding model yet.' : ''
const key = (e: Engine) => e.id ?? e.detected ?? e.kind

const STATUS: Record<Engine['status'], [string, string]> = {
  ready: ['Ready', 'border-emerald-700 text-emerald-300'],
  no_model: ['Needs a model', 'border-amber-700 text-amber-300'],
  offline: ['Not running', 'border-amber-700 text-amber-300'],
  needs_key: ['Needs a key', 'border-amber-700 text-amber-300'],
  missing: ['Not running', 'border-slate-700 text-slate-500'],
  unsupported: ['No embeddings', 'border-slate-700 text-slate-500'],
}

export function EmbeddingModel({ saved, fts, lastError, onSaved }: {
  saved: EmbedSettings, fts: boolean, lastError: string | null, onSaved: () => Promise<void> | void,
}) {
  const [engines, setEngines] = useState<Engine[] | null>(null)
  const [form, setForm] = useState<EmbedSettings>(saved)
  const [picked, setPicked] = useState<string>(saved.provider)
  const [typing, setTyping] = useState(false)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<{ ok: boolean, text: string } | null>(null)
  const [wasRunning, setWasRunning] = useState(false)
  const running = !!engines?.some(e => e.job?.state === 'running')

  const load = useCallback(async () => {
    try {
      const list = (await call('/knowledge/embedding-engines')).engines as Engine[]
      // nothing set up and no engine has a model: show the built-in one first
      if (!engines && saved.provider === 'none' && !list.some(e => e.kind !== 'builtin' && e.status === 'ready')) {
        const own = list.find(e => e.kind === 'builtin' && e.status !== 'unsupported')
        if (own) { setPicked(key(own)); setForm(f => ({ ...f, provider: 'builtin', model: own.models[0] ?? '' })) }
      }
      setEngines(list)
      const now = list.some(e => e.job?.state === 'running')
      if (wasRunning && !now) {       // a download ended: it saved its own choice
        const s = await call('/knowledge/settings') as EmbedSettings
        setForm(s); setPicked(s.provider); await onSaved()
      }
      setWasRunning(now)
    } catch (e) { setMsg({ ok: false, text: e instanceof Error ? e.message : String(e) }) }
  }, [wasRunning, onSaved, engines, saved.provider])
  usePoll(load, running ? 1500 : 30000, [running])

  const act = async (fn: () => Promise<void>) => {
    setBusy(true); setMsg(null)
    try { await fn() } catch (e) { setMsg({ ok: false, text: e instanceof Error ? e.message : String(e) }) } finally { setBusy(false) }
  }

  const choose = (e: Engine | null) => {
    setMsg(null); setTyping(false)
    if (!e) { setPicked('none'); setForm({ ...form, provider: 'none' }); return }
    setPicked(key(e))
    if (e.id) setForm({ ...form, provider: e.id, model: e.id === saved.provider && saved.model ? saved.model : e.models[0] ?? '' })
  }

  const save = () => act(async () => {
    const r = await call('/knowledge/settings', { method: 'PUT', body: JSON.stringify(form) })
    const n = r.reindexing as number
    setMsg(!r.test ? { ok: true, text: 'Saved. Search uses keywords (BM25) only.' }
      : r.test.ok ? { ok: true, text: `The model works (${r.test.dims} dimensions).${n ? ` Updating ${n === 1 ? '1 collection' : `${n} collections`} in the background; keyword search keeps working meanwhile.` : ''}` }
        : { ok: false, text: `Saved, but the test failed: ${r.test.error} Until it works, search uses keywords (BM25).` })
    await onSaved()
  })

  const connect = (e: Engine) => act(async () => {
    const r = await call('/setup/connect', { method: 'POST', body: JSON.stringify({ id: e.detected }) })
    setPicked(r.provider); setForm({ ...form, provider: r.provider, model: e.models[0] ?? '' })
    await load()
  })

  const download = (e: Engine) => act(async () => {
    await call('/knowledge/embedding-engines/download', { method: 'POST', body: JSON.stringify({ provider: e.id }) })
    await load()
  })

  const cur = engines?.find(e => key(e) === picked) ?? null
  const usable = picked === 'none' || (!!cur?.id && cur.status !== 'unsupported' && !!form.model.trim())
  const free = typing || (!!form.model && !!cur && !cur.models.includes(form.model))

  return <section className="os-panel p-5">
    <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
      <h2 className="flex items-center gap-2 font-semibold"><Brain size={17}/> Embedding model</h2>
      <button className="os-action" disabled={busy} onClick={() => void act(load)}><RefreshCw size={13}/> Check again</button>
    </div>
    <p className="mb-3 text-xs text-slate-400">
      Finds text by meaning, not only by the same words. A small model does it, next to the chat model: the built-in one or one in your own engine.
      <span className="font-mono"> bge-m3</span> is a good choice for many languages. Without a model, or while its engine is
      off, search uses keywords (BM25{fts ? '' : ', simple matching on this Mac'}). Documents never go to the cloud for this.
    </p>
    {saved.provider !== 'none' && lastError && <p className="mb-3 flex items-start gap-1.5 text-xs text-amber-300">
      <TriangleAlert size={13} className="mt-0.5 shrink-0"/>Search uses keywords only right now: {lastError}</p>}

    <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3" role="radiogroup" aria-label="Embedding engine">
      <Card on={picked === 'none'} active={saved.provider === 'none'} onClick={() => choose(null)} icon={<Type size={15}/>} name="Keywords only"
        badge={['Always works', 'border-slate-700 text-slate-400']} text="No model needed. Good for code and config files."/>
      {engines?.map(e => <Card key={key(e)} on={picked === key(e)} active={!!e.id && saved.provider === e.id} onClick={() => choose(e)}
        icon={<Server size={15}/>} name={e.name} badge={badge(e)} text={cardText(e)}/>)}
      {!engines && <div className="flex items-center gap-2 p-3 text-xs text-slate-500"><Loader2 size={14} className="animate-spin"/> Looking for engines on this Mac…</div>}
    </div>

    {cur && <div className="mt-3 space-y-3 rounded-xl border border-slate-800 p-4 text-xs">
      {cur.note && <p className="text-slate-300">{cur.note}</p>}
      {cur.command && <div className="flex items-start gap-2">
        <code className="min-w-0 flex-1 break-all rounded-md bg-slate-950/60 p-2 font-mono text-slate-300">{cur.command}</code>
        <button className="os-action" title="Copy" aria-label="Copy command" onClick={() => void navigator.clipboard?.writeText(cur.command!)}><Copy size={13}/></button>
      </div>}
      {cur.detected && cur.status !== 'needs_key' && <button className="os-primary" disabled={busy} onClick={() => void connect(cur)}><Link size={14}/> Connect {cur.name}</button>}
      {(cur.status === 'missing' || cur.status === 'offline' || cur.status === 'needs_key') &&
        <button className="os-action" onClick={() => go('Connections')}><Link size={13}/> Open Connections</button>}
      {cur.id && cur.status !== 'unsupported' && cur.kind !== 'builtin' && <label className="block max-w-xl">
        <span className="mb-1 block text-slate-400">Embedding model</span>
        {cur.models.length > 0 && <select className="os-field w-full" value={free ? OTHER : form.model}
          onChange={ev => { const o = ev.target.value === OTHER; setTyping(o); setForm({ ...form, model: o ? '' : ev.target.value }) }}>
          {cur.models.map(m => <option key={m} value={m}>{m}</option>)}
          <option value={OTHER}>Another model…</option>
        </select>}
        {(free || cur.models.length === 0) && <input className="os-field mt-2 w-full" placeholder="Exact model name in this engine, e.g. bge-m3" aria-label="Model name"
          value={form.model} onChange={ev => { setTyping(true); setForm({ ...form, model: ev.target.value }) }}/>}
      </label>}
      {cur.download && cur.job?.state !== 'running' && <button className={cur.models.length ? 'os-action' : 'os-primary'} disabled={busy || running} onClick={() => void download(cur)}>
        <Download size={14}/> Download {cur.download.name} (about {cur.download.size_gb} GB) and use it</button>}
      {cur.job?.state === 'running' && <div className="flex items-center gap-2 text-slate-300"><Loader2 size={13} className="animate-spin text-indigo-300"/>
        {cur.job.step}{cur.job.progress != null && ` ${Math.round(cur.job.progress * 100)}%`}</div>}
      {cur.job?.state === 'failed' && <p className="flex items-start gap-1.5 text-rose-300"><TriangleAlert size={13} className="mt-0.5 shrink-0"/>{cur.job.error}</p>}
    </div>}

    <div className="mt-3 flex flex-wrap items-end gap-3 text-xs">
      <label><span className="mb-1 block text-slate-400">Chunk size (characters)</span>
        <input className="os-field w-32" type="number" min={300} max={8000} value={form.chunk_chars} onChange={e => setForm({ ...form, chunk_chars: Number(e.target.value) })}/></label>
      <label><span className="mb-1 block text-slate-400">Sources per answer</span>
        <input className="os-field w-32" type="number" min={1} max={30} value={form.top_k} onChange={e => setForm({ ...form, top_k: Number(e.target.value) })}/></label>
      <button className="os-primary" disabled={busy || running || !usable} onClick={() => void save()}>
        {busy ? <Loader2 size={14} className="animate-spin"/> : <Save size={14}/>} {picked === 'none' ? 'Save' : 'Save & test'}</button>
    </div>
    {msg && <p className={`mt-2 text-xs ${msg.ok ? 'text-emerald-300' : 'text-rose-300'}`} role="status">{msg.text}</p>}
  </section>
}

function Card({ on, active, onClick, icon, name, badge, text }: {
  on: boolean, active: boolean, onClick: () => void, icon: React.ReactNode, name: string, badge: [string, string], text: string,
}) {
  return <button role="radio" aria-checked={on} onClick={onClick}
    className={`rounded-xl border p-3 text-left ${on ? 'border-indigo-500 bg-indigo-950/20' : 'border-slate-800 hover:border-slate-600'}`}>
    <span className="flex flex-wrap items-center gap-2">
      <span className="text-indigo-300">{icon}</span><b>{name}</b>
      <span className={`rounded-full border px-2 py-0.5 text-[11px] ${badge[1]}`}>{badge[0]}</span>
      {active && <span className="ml-auto flex items-center gap-1 text-[11px] text-emerald-300"><Check size={13}/> In use</span>}
    </span>
    {text && <span className="mt-1 block truncate text-xs text-slate-400">{text}</span>}
  </button>
}
