// First-run setup: find the AI engines on this Mac, connect one, pick the engine for agents.
import { useCallback, useEffect, useState } from 'react'
import { Check, Cpu, Loader2, RefreshCw, Rocket, Server, Sparkles, X } from 'lucide-react'
import { call } from '../lib/api'
import { BrandLogo } from './BrandLogo'
import { EngineCards, StarterModel, useEngineListing } from './EngineInstaller'

type Engine = {
  id: string, kind: string, name: string, base_url: string, models: string[],
  status: 'ok' | 'needs_key', connected: string | null,
}
type Setup = {
  done: boolean
  machine: { name: string, chip: string, memory_gb: number, apple_silicon: boolean }
  engines: Engine[]
  install: { id: string, name: string, text: string, command: string, url: string }[]
  clis: { id: string, name: string, installed: boolean }[]
  agents_engine: string
  recommended?: { model: string, size_gb: number, why: string }
}

export const SETUP_EVENT = 'laios:open-setup'
export const openSetup = () => window.dispatchEvent(new Event(SETUP_EVENT))

function Steps({ step }: { step: number }) {
  return <div className="flex items-center gap-2 text-xs">
    {['Your Mac', 'Local AI engine', 'Model', 'Cloud subscriptions'].map((s, i) => <span key={s}
      className={`rounded-full border px-2.5 py-1 ${i === step ? 'border-indigo-500 text-indigo-200' : i < step ? 'border-emerald-700 text-emerald-300' : 'border-slate-700 text-slate-500'}`}>
      {i < step ? <Check size={11} className="mr-1 inline"/> : `${i + 1}. `}{s}</span>)}
  </div>
}

export function SetupWizard() {
  const [open, setOpen] = useState(false)
  const [s, setS] = useState<Setup | null>(null)
  const [step, setStep] = useState(0)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [models, setModels] = useState<Record<string, string>>({})
  const [helper, setHelper] = useState(true)
  const [meaning, setMeaning] = useState(true)
  const [engine, setEngine] = useState('')
  const inst = useEngineListing()

  const load = useCallback(async (show = false) => {
    try {
      const d: Setup = await call('/setup')
      setS(d)
      if (show || !d.done) setOpen(true)
    } catch { /* not an admin, or an older backend: no wizard */ }
  }, [])

  useEffect(() => { void load() }, [load])
  useEffect(() => {
    const h = () => { setStep(0); void load(true) }
    window.addEventListener(SETUP_EVENT, h)
    return () => window.removeEventListener(SETUP_EVENT, h)
  }, [load])

  if (!open || !s) return null

  async function search() {
    setBusy('search'); setError('')
    try { setS(await call('/setup')) } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    setBusy('')
  }

  async function connect(e: Engine, forAgents: boolean) {
    setBusy(e.id); setError('')
    try {
      const r = await call('/setup/connect', { method: 'POST', body: JSON.stringify({ id: e.id, model: models[e.id] || null, use_for_agents: forAgents }) })
      setS(x => x && { ...x, engines: r.engines, agents_engine: r.agents_engine })
    } catch (err) { setError(err instanceof Error ? err.message : String(err)) }
    setBusy('')
  }

  async function finish(withExtras = false) {
    // one queue, one download after another
    const ids = [...(meaning ? ['embedder'] : []), ...(helper ? ['helper'] : [])]
    if (withExtras && ids.length) await call('/extras/install', { method: 'POST', body: JSON.stringify({ ids }) }).catch(() => undefined)
    await call('/setup/done', { method: 'POST' }).catch(() => undefined)
    setOpen(false)
  }

  const m = s.machine
  // the engine the picker starts on: one that already runs or is installed, else Ollama
  const listed = inst.data?.engines ?? []
  const chosen = listed.find(e => e.id === engine)
    ?? listed.find(e => e.running) ?? listed.find(e => e.installed && e.supported) ?? listed.find(e => e.id === 'ollama')
  const fits = m.memory_gb >= 96 ? 'large models (70B+ or big mixture-of-experts)' : m.memory_gb >= 48 ? 'models up to about 30-70B'
    : m.memory_gb >= 24 ? 'models up to about 14-30B' : m.memory_gb >= 16 ? 'small models (7-12B)' : 'very small models (1-4B)'

  return <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4 backdrop-blur-sm">
    <div className="os-panel max-h-[92vh] w-full max-w-3xl overflow-auto p-6 text-sm">
      <div className="mb-4 flex items-start justify-between gap-3">
        <div className="flex items-center gap-3">
          <BrandLogo size={40}/>
          <div>
            <h2 className="text-lg font-semibold text-white">Welcome to Mac Local AI OS <span className="text-sm font-normal text-slate-400">by DashX</span></h2>
            <p className="text-xs text-slate-400">Four quick steps. You can change everything later, and open this again from Settings.</p>
          </div>
        </div>
        <button className="os-action" onClick={() => void finish()} title="Skip setup"><X size={14}/></button>
      </div>
      <Steps step={step}/>

      {step === 0 && <div className="mt-5 space-y-4">
        <div className="grid gap-3 sm:grid-cols-3">
          <div className="rounded-xl border border-slate-800 p-3"><div className="text-xs text-slate-500">Mac</div><div className="font-semibold text-white">{m.name}</div></div>
          <div className="rounded-xl border border-slate-800 p-3"><div className="text-xs text-slate-500">Chip</div><div className="font-semibold text-white">{m.chip}</div></div>
          <div className="rounded-xl border border-slate-800 p-3"><div className="text-xs text-slate-500">Memory</div><div className="font-semibold text-white">{m.memory_gb} GB</div></div>
        </div>
        {s.recommended && <p className="rounded-xl border border-indigo-800/60 bg-indigo-950/20 p-3 text-slate-300">
          Suggested starter model: <b className="font-mono text-white">{s.recommended.model}</b> (about {s.recommended.size_gb} GB), {s.recommended.why}.
          The setup downloads it for you in two steps.</p>}
        {m.apple_silicon
          ? <p className="flex items-start gap-2 text-slate-300"><Cpu size={16} className="mt-0.5 shrink-0 text-indigo-300"/>With {m.memory_gb} GB of unified memory this Mac runs {fits} comfortably, next to your other apps.</p>
          : <p className="rounded-lg border border-amber-800 bg-amber-950/30 p-3 text-amber-300">This Mac has an Intel processor. Local models run much slower here and MLX engines do not work; Ollama still does. Cloud subscriptions work normally.</p>}
        <div className="flex justify-end"><button className="os-primary" onClick={() => setStep(1)}>Next</button></div>
      </div>}

      {step === 1 && <div className="mt-5 space-y-4">
        <p className="text-slate-300">Choose the engine that runs AI models on this Mac. Install puts it in Applications and starts it; you can add more engines later under Connections.</p>
        {inst.error && <p className="text-xs text-rose-300">{inst.error}</p>}
        {inst.data ? <EngineCards data={inst.data} act={inst.act} selected={chosen?.id} onSelect={setEngine}/>
          : <Loader2 size={16} className="animate-spin text-slate-500"/>}
        {s.engines.length > 0 && <div className="space-y-3">
          <div className="flex items-center justify-between gap-2">
            <p className="text-slate-300">Engines already running on this Mac:</p>
            <button className="os-action" disabled={busy === 'search'} onClick={() => void search()}>
              {busy === 'search' ? <Loader2 size={14} className="animate-spin"/> : <RefreshCw size={14}/>} Search again</button>
          </div>
          {s.engines.map(e => {
            const forAgents = e.connected !== null && e.connected === s.agents_engine
            return <div key={e.id} className="rounded-xl border border-slate-800 p-4">
              <div className="flex flex-wrap items-center gap-2">
                <Server size={16} className="text-indigo-300"/>
                <b className="text-white">{e.name}</b>
                <span className="text-xs text-slate-500">{e.base_url}</span>
                {e.connected && <span className="rounded-full border border-emerald-700 px-2 py-0.5 text-[11px] text-emerald-300">Connected</span>}
                {forAgents && <span className="rounded-full border border-indigo-600 px-2 py-0.5 text-[11px] text-indigo-200">Agents use it</span>}
              </div>
              {e.status === 'needs_key'
                ? <p className="mt-2 text-xs text-amber-300">It asks for an API key. Add the key in Connections, then connect it there.</p>
                : e.models.length === 0
                  ? <p className="mt-2 text-xs text-slate-400">No models yet. The next step downloads one.</p>
                  : <div className="mt-3 flex flex-wrap items-center gap-2">
                    <select className="os-field py-1 text-xs" value={models[e.id] ?? e.models[0]} onChange={ev => setModels({ ...models, [e.id]: ev.target.value })}>
                      {e.models.map(x => <option key={x} value={x}>{x}</option>)}
                    </select>
                    {!e.connected && <button className="os-action" disabled={!!busy} onClick={() => void connect(e, false)}>
                      {busy === e.id ? <Loader2 size={14} className="animate-spin"/> : <Check size={14}/>} Connect</button>}
                    {!forAgents && <button className="os-primary" disabled={!!busy} onClick={() => void connect(e, true)}>
                      <Sparkles size={14}/> {e.connected ? 'Use it for the agents' : 'Connect and use it for the agents'}</button>}
                  </div>}
            </div>
          })}
        </div>}
        {error && <div className="rounded-lg border border-rose-800 bg-rose-950/30 p-2 text-rose-300">{error}</div>}
        <div className="flex flex-wrap items-center justify-between gap-2"><button className="os-action" onClick={() => setStep(0)}>Back</button>
          <div className="flex flex-wrap items-center gap-2">
            <button className="os-action" onClick={() => setStep(3)} title="You can do this later under Connections">Skip, I'll do this later</button>
            <button className="os-primary" disabled={!chosen} onClick={() => { void search(); setStep(2) }}>Next</button>
          </div></div>
      </div>}

      {step === 2 && <div className="mt-5 space-y-4">
        <p className="text-slate-300">A model for {chosen?.name ?? 'your engine'}. The recommended one fits this Mac's {m.memory_gb} GB of memory next to your other apps.</p>
        {chosen && inst.data ? <StarterModel e={chosen} act={inst.act} memoryGb={inst.data.machine.memory_gb}/>
          : <Loader2 size={16} className="animate-spin text-slate-500"/>}
        <p className="text-xs text-slate-500">The download keeps going in the background if you move on.</p>
        <div className="flex flex-wrap items-center justify-between gap-2"><button className="os-action" onClick={() => setStep(1)}>Back</button>
          <div className="flex flex-wrap items-center gap-2">
            <button className="os-action" onClick={() => setStep(3)}>Skip, you can do this later</button>
            <button className="os-primary" onClick={() => { void search(); setStep(3) }}>Next</button>
          </div></div>
      </div>}

      {step === 3 && <div className="mt-5 space-y-4">
        <p className="text-slate-300">Optional: use the AI subscriptions you already pay for. They run through their official apps and your own sign-in; no API keys are stored here. You use your own subscription, for yourself, under the provider's terms and limits.</p>
        <div className="grid gap-2 sm:grid-cols-3">
          {s.clis.map(c => <div key={c.id} className="rounded-xl border border-slate-800 p-3">
            <div className="font-semibold text-white">{c.name}</div>
            <div className={`text-xs ${c.installed ? 'text-emerald-300' : 'text-slate-500'}`}>{c.installed ? 'Installed' : 'Not installed'}</div>
          </div>)}
        </div>
        <p className="text-xs text-slate-400">Install and sign in under <b>Connections → Your AI subscriptions</b>. Before anything goes to a cloud model, passwords and keys are masked (Security → Secret masking).</p>
        <label className="flex items-start gap-2 rounded-xl border border-slate-800 p-3 text-xs">
          <input type="checkbox" className="mt-0.5" checked={helper} onChange={e => setHelper(e.target.checked)}/>
          <span><span className="font-medium text-slate-100">Install the helper model (recommended)</span><br/>
            <span className="text-slate-400">A small local model (Qwen3, 1–2 GB download, 1.3–3 GB of memory while it works) does the background work: memory notes, search words, titles, the privacy check. Your main model only chats. It downloads in the background; Settings → Assistant &amp; reports shows the progress.</span></span>
        </label>
        <label className="flex items-start gap-2 rounded-xl border border-slate-800 p-3 text-xs">
          <input type="checkbox" className="mt-0.5" checked={meaning} onChange={e => setMeaning(e.target.checked)}/>
          <span><span className="font-medium text-slate-100">Install search by meaning (recommended)</span><br/>
            <span className="text-slate-400">Brain / Knowledge finds text by meaning in your documents, in many languages (bge-m3, 1.2 GB download). Works with every chat engine. Settings → Add-ons shows the progress.</span></span>
        </label>
        <div className="flex justify-between"><button className="os-action" onClick={() => setStep(2)}>Back</button>
          <button className="os-primary" onClick={() => void finish(true)}><Rocket size={14}/> Start using it</button></div>
      </div>}
    </div>
  </div>
}
