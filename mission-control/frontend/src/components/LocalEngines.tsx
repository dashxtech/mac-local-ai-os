// Every local engine connected here (Ollama, LM Studio, oMLX, llama.cpp ...) with its models.
import { useState } from 'react'
import { CircleStop, Cpu, Download, HardDrive, Play, Plus, RefreshCw, Server, Sparkles, X } from 'lucide-react'
import { call, usePoll } from '../lib/api'
import { ConfirmButton, ErrorLine, Pill } from './ui'
import { openSetup } from './SetupWizard'
import { More } from './More'
import { EngineCards, useEngineListing } from './EngineInstaller'

type Model = { id: string, size_gb?: number | null, params?: string | null, quant?: string | null, family?: string | null, loaded: boolean | null, vram_gb?: number | null, context?: number }
type Engine = { id: string, name: string, kind: string, kind_name: string, base_url: string, reachable: boolean, models: Model[], can_manage: boolean, default_model?: string | null, error?: string }
type Job = { id: string, engine: string, model: string, status: string, detail: string, completed: number, total: number, error: string | null }
type Data = { engines: Engine[], agents_engine: string, jobs: Job[], splash: { profiles: number, manager: boolean } }

/** Engines that are on this Mac but not running, each with the way to start it. */
function StoppedEngines() {
  const { data, error, act } = useEngineListing()
  const stopped = data?.engines.filter(e => e.installed && !e.running) ?? []
  if (!data || stopped.length === 0) return null
  return <div className="mb-4">
    <p className="mb-2 text-xs text-amber-300">{stopped.map(e => e.name).join(' and ')} {stopped.length === 1 ? 'is' : 'are'} installed but not running. Start it to use its models.</p>
    <ErrorLine error={error}/>
    <EngineCards data={{ ...data, engines: stopped }} act={act}/>
  </div>
}

export function LocalEngines({ splashPresent }: { splashPresent: boolean }) {
  const [d, setD] = useState<Data | null>(null)
  const [pullName, setPullName] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const load = async () => { try { setD(await call('/engines')) } catch (e) { setError(e instanceof Error ? e.message : String(e)) } }
  const running = d?.jobs.some(j => j.status === 'running')
  usePoll(load, running ? 1500 : 10000, [running])

  async function act(key: string, fn: () => Promise<unknown>) {
    setBusy(key); setError('')
    try { await fn(); await load() } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    setBusy('')
  }
  const post = (path: string, body: object) => call(path, { method: 'POST', body: JSON.stringify(body) })

  if (!d) return null
  const none = d.engines.length === 0

  return <section className="os-panel p-5 text-sm">
    <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 className="flex items-center gap-2 font-semibold"><Server size={16} className="text-cyan-300"/> Local engines</h2>
        <p className="mt-1 max-w-3xl text-xs text-slate-400">AI engines on this Mac or your network and the models they have. Ollama models can be downloaded, loaded and removed right here; for LM Studio and oMLX use their own app to add models.</p>
      </div>
      <div className="flex gap-2">
        <button className="os-action" onClick={() => void load()}><RefreshCw size={14}/> Refresh</button>
        <button className="os-action" onClick={openSetup}><Plus size={14}/> Find engines</button>
      </div>
    </div>
    <ErrorLine error={error}/>
    {none && !splashPresent && <StoppedEngines/>}
    {none && !splashPresent && <div className="rounded-xl border border-slate-800 p-4 text-slate-400">
      No local engine connected yet. Press <b>Find engines</b>: it searches this Mac for Ollama, LM Studio, oMLX and others, and shows how to install one.</div>}
    {none && splashPresent && <p className="text-xs text-slate-500">Splash is shown below. Other engines (Ollama, LM Studio, oMLX) appear here after <b>Find engines</b>.</p>}

    <div className="space-y-4">
      {d.engines.map(e => {
        const forAgents = d.agents_engine === e.id
        const jobs = d.jobs.filter(j => j.engine === e.id && (j.status === 'running' || j.status === 'failed'))
        return <div key={e.id} className="rounded-xl border border-slate-800 p-4">
          <div className="flex flex-wrap items-center gap-2">
            <b className="text-white">{e.name}</b>
            <span className="text-xs text-slate-500">{e.kind_name} · {e.base_url}</span>
            <Pill tone={e.reachable ? 'ok' : 'bad'}>{e.reachable ? 'Running' : 'Not reachable'}</Pill>
            {forAgents ? <Pill tone="info">Agents use it</Pill>
              : e.reachable && e.models.length > 0 && <button className="os-action ml-auto" disabled={!!busy}
                onClick={() => void act('agents' + e.id, () => post('/engines/agents', { engine: e.id, model: e.default_model || e.models[0].id }))}>
                <Sparkles size={13}/> Use for the agents</button>}
          </div>
          {!e.reachable && <p className="mt-2 text-xs text-amber-300">Start {e.kind_name} on this Mac, then press Refresh.</p>}
          {e.reachable && e.models.length === 0 && <p className="mt-2 text-xs text-slate-400">No models yet.</p>}
          {e.models.length > 0 && <div className="mt-3 overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="text-slate-500"><tr>
                <th className="py-1 pr-3 font-normal">Model</th><th className="pr-3 font-normal">Size</th>
                <th className="pr-3 font-normal">Details</th><th className="pr-3 font-normal">State</th><th/>
              </tr></thead>
              <tbody><More as="tr" items={e.models}>{m => <tr key={m.id} className="border-t border-slate-800/70">
                <td className="py-2 pr-3 font-mono text-slate-200">{m.id}{e.default_model === m.id && <span className="ml-2 text-[10px] text-indigo-300">default</span>}</td>
                <td className="pr-3 text-slate-400">{m.size_gb ? <span><HardDrive size={11} className="mr-1 inline"/>{m.size_gb} GB</span> : '—'}</td>
                <td className="pr-3 text-slate-400">{[m.params, m.quant, m.context ? `${Math.round(m.context / 1024)}K context` : null].filter(Boolean).join(' · ') || '—'}</td>
                <td className="pr-3">{m.loaded === null ? <span className="text-slate-500">—</span> : m.loaded
                  ? <span className="text-emerald-300"><Cpu size={11} className="mr-1 inline"/>In memory{m.vram_gb ? ` (${m.vram_gb} GB)` : ''}</span>
                  : <span className="text-slate-500">On disk</span>}</td>
                <td className="whitespace-nowrap text-right">
                  {e.can_manage && (m.loaded
                    ? <button className="os-action" disabled={!!busy} onClick={() => void act('u' + m.id, () => post(`/engines/${e.id}/unload`, { model: m.id }))}><CircleStop size={13}/> Unload</button>
                    : <button className="os-action" disabled={!!busy} onClick={() => void act('l' + m.id, () => post(`/engines/${e.id}/load`, { model: m.id }))}><Play size={13}/> Load</button>)}
                  {e.can_manage && <span className="ml-1 inline-block"><ConfirmButton danger question={`Delete ${m.id} from Ollama?`} disabled={!!busy}
                    onConfirm={() => void act('d' + m.id, () => post(`/engines/${e.id}/delete`, { model: m.id }))}>Delete</ConfirmButton></span>}
                </td>
              </tr>}</More></tbody>
            </table>
          </div>}
          <More items={jobs}>{j => <div key={j.id} className="mt-3 rounded-lg border border-slate-800 p-2 text-xs">
            <div className="flex items-center gap-2">
              <Download size={13} className="text-cyan-300"/><b>{j.model}</b>
              <span className={j.status === 'failed' ? 'text-rose-300' : 'text-slate-400'}>{j.status === 'failed' ? j.error : j.detail}</span>
              {j.status === 'running' && <button className="os-action ml-auto" onClick={() => void act('c' + j.id, () => post(`/engines/jobs/${j.id}/cancel`, {}))}><X size={12}/> Cancel</button>}
            </div>
            {j.total > 0 && <div className="mt-2 h-1.5 overflow-hidden rounded bg-slate-800"><div className="h-full bg-cyan-500" style={{ width: `${Math.round(100 * j.completed / j.total)}%` }}/></div>}
          </div>}</More>
          {e.can_manage && e.reachable && <div className="mt-3 flex flex-wrap items-center gap-2">
            <input className="os-field w-64 py-1 text-xs" placeholder="Download a model, e.g. qwen3:14b" value={pullName[e.id] ?? ''}
              onChange={ev => setPullName({ ...pullName, [e.id]: ev.target.value })}/>
            <button className="os-action" disabled={!pullName[e.id]?.trim() || !!busy}
              onClick={() => void act('p' + e.id, async () => { await post(`/engines/${e.id}/pull`, { model: pullName[e.id].trim() }); setPullName({ ...pullName, [e.id]: '' }) })}>
              <Download size={13}/> Download</button>
            <a className="text-xs text-indigo-300 hover:underline" href="https://ollama.com/library" target="_blank" rel="noreferrer">Browse the Ollama library</a>
          </div>}
        </div>
      })}
    </div>
  </section>
}
