// Install a local AI engine (Ollama, oMLX, Splash, LM Studio) from the app, then
// download a starter model that fits this Mac. Used by the first-run setup window
// and by Connections, so it can be done later too.
import { useCallback, useState } from 'react'
import { ArrowUpCircle, Check, Download, ExternalLink, Loader2, Play, RefreshCw, Search, Server, Sparkles, TriangleAlert, Undo2 } from 'lucide-react'
import { call, usePoll } from '../lib/api'
import { go } from '../lib/nav'
import { More } from './More'
import { CopyLine } from './CopyLine'
import { Toggle } from './ui'

export type EngineJob = {
  kind: 'install' | 'model' | 'update' | 'restart' | 'previous', state: 'running' | 'done' | 'failed', step: string, progress: number | null,
  detail: string | null, error: string | null, note: string | null, model: string | null,
}
export type EngineVersion = {
  kind: 'brew' | 'app' | 'headless', kind_label: string, installed: string | null, latest: string | null,
  available: boolean, checked_at: number | null, error: string | null, previous: string | null, restart_needed: boolean,
}
type Suggested = { model: string, size_gb: number, why: string, uncensored?: { model: string, size_gb: number } }
export type InstallableEngine = {
  id: string, name: string, text: string, url: string, license: string, supported: boolean, why_not: string | null,
  installed: boolean, running: boolean, connected: string | null, models: string[], port: number,
  model_download: boolean, recommended: Suggested | null, app_model?: Suggested | null, job: EngineJob | null,
  version?: EngineVersion | null, autostart?: boolean | null,
  launch?: { how: 'app' | 'service' | 'terminal', open?: boolean, command?: string, system?: boolean } | null,
}
export type UvTool = {
  name: string, label: string, installed: string | null, latest: string | null, available: boolean,
  pinned: string | null, checked_at: number | null, error: string | null, job: EngineJob | null,
}
export type EngineListing = { machine: { chip: string, memory_gb: number, apple_silicon: boolean, macos: string }, engines: InstallableEngine[], tools?: UvTool[] }

/** Engine list with live progress: polls fast while something runs. */
export function useEngineListing() {
  const [data, setData] = useState<EngineListing | null>(null)
  const [error, setError] = useState('')
  const load = useCallback(async () => {
    try { setData(await call('/engine-install')); setError('') } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }, [])
  const busy = !!(data?.engines.some(e => e.job?.state === 'running') || data?.tools?.some(t => t.job?.state === 'running'))
  usePoll(load, busy ? 1500 : 8000, [busy])
  const act = useCallback(async (path: string, body?: object) => {
    setError('')
    try {
      await call(path, { method: 'POST', body: body ? JSON.stringify(body) : undefined })
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    await load()
  }, [load])
  return { data, error, load, act }
}

function Progress({ job }: { job: EngineJob }) {
  const pct = job.progress != null ? Math.round(job.progress * 100) : null
  return <div className="mt-2 space-y-1 text-xs">
    <div className="flex items-center gap-2 text-slate-300">
      <Loader2 size={13} className="animate-spin text-indigo-300"/>{job.step}
      {pct != null && <span className="text-slate-500">{pct}%</span>}
      {job.detail && <span className="text-slate-500">{job.detail}</span>}
    </div>
    <div className="h-1.5 overflow-hidden rounded-full bg-slate-800">
      <div className={`h-full rounded-full bg-indigo-500 transition-all ${pct == null ? 'w-1/3 animate-pulse' : ''}`}
        style={pct != null ? { width: `${Math.max(3, pct)}%` } : undefined}/>
    </div>
  </div>
}

export function JobLine({ job }: { job: EngineJob | null }) {
  if (!job) return null
  if (job.state === 'running') return <Progress job={job}/>
  if (job.state === 'failed') return <p className="mt-2 flex items-start gap-1.5 text-xs text-rose-300"><TriangleAlert size={13} className="mt-0.5 shrink-0"/>{job.error}</p>
  if (job.note) return <p className={`mt-2 text-xs ${job.kind === 'update' || job.kind === 'previous' ? 'text-emerald-300' : 'text-amber-300'}`}>{job.note}</p>
  return null
}

function State({ e }: { e: InstallableEngine }) {
  const cls = 'rounded-full border px-2 py-0.5 text-[11px]'
  if (e.running) return <span className={`${cls} border-emerald-700 text-emerald-300`}>Running</span>
  if (e.installed) return <span className={`${cls} border-sky-700 text-sky-300`}>Installed</span>
  if (!e.supported) return <span className={`${cls} border-slate-700 text-slate-500`}>Not for this Mac</span>
  return null
}

export const since = (t: number) => {
  const min = Math.round((Date.now() / 1000 - t) / 60)
  return min < 1 ? 'just now' : min < 60 ? `${min} min ago` : min < 1440 ? `${Math.round(min / 60)} h ago` : `${Math.round(min / 1440)} d ago`
}

/** Installed version next to the newest one, with Update, Restart and Go back. */
function VersionLine({ e, act }: { e: InstallableEngine, act: (path: string, body?: object) => Promise<void> }) {
  const v = e.version
  if (!v) return null
  const busy = e.job?.state === 'running'
  const press = (path: string, body?: object) => (ev: { stopPropagation: () => void }) => {
    ev.stopPropagation()
    void act(`/engine-install/${e.id}/${path}`, body)
  }
  return <div className="mt-3 space-y-2 rounded-lg border border-slate-800 p-2.5 text-xs">
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <span className="text-slate-400">Installed <b className="text-slate-200">{v.installed ?? 'unknown'}</b> ({v.kind_label})</span>
      {v.latest && <span className="text-slate-400">Latest <b className={v.available ? 'text-amber-300' : 'text-slate-200'}>{v.latest}</b></span>}
      {v.latest && v.installed && !v.available && <span className="flex items-center gap-1 text-emerald-300"><Check size={12}/> Up to date</span>}
      {v.checked_at && <span className="text-slate-500">checked {since(v.checked_at)}</span>}
    </div>
    {v.error && <p className="text-amber-300">Could not check for a new version: {v.error}</p>}
    {!busy && (v.available || v.restart_needed || v.previous) && <div className="flex flex-wrap items-center gap-2">
      {v.available && <button className="os-primary" onClick={press('update')}><ArrowUpCircle size={14}/> Update to {v.latest}</button>}
      {v.restart_needed && <button className={v.available ? 'os-action' : 'os-primary'} onClick={press('restart')}><RefreshCw size={13}/> Restart to use {v.installed}</button>}
      {v.previous && <button className="os-action" onClick={press('previous', { version: v.previous })}><Undo2 size={13}/> Go back to {v.previous}</button>}
    </div>}
    {!busy && v.available && <p className="text-slate-500">{e.running ? `${e.name} restarts only when it is not answering anyone. Chats with it pause until it is ready again.` : 'It is not running now, so nothing is interrupted.'}</p>}
  </div>
}

/** Installed but not running: what starting it takes. */
function StartHint({ e }: { e: InstallableEngine }) {
  if (e.launch?.how === 'terminal' && e.launch.command) return <div className="mt-3 space-y-1.5 text-xs text-slate-400" onClick={ev => ev.stopPropagation()}>
    <p>{e.name} is on this Mac but not running. It was installed without its app, so start it in Terminal{e.id === 'splash' ? ' with a model (any Hugging Face name; it is downloaded at the first start)' : ''}:</p>
    <CopyLine text={e.launch.command}/>
  </div>
  if (e.id === 'splash' && e.launch?.how === 'app') return <p className="mt-3 text-xs text-amber-300">
    {e.launch.open ? 'Splash is open, but no model runs in it yet.' : 'Splash works once a model runs in it.'} In the Splash window, choose Server, download a model
    if the list is empty, select it and press Start. This page sees it by itself when Splash is ready.
    {e.app_model && <span className="mt-1 block text-slate-300">Good for this Mac: <b className="font-mono text-white">{e.app_model.model}</b> (about {e.app_model.size_gb} GB), {e.app_model.why}.
      {e.app_model.uncensored && <> Uncensored version: <b className="font-mono text-white">{e.app_model.uncensored.model}</b>.</>}</span>}</p>
  if (e.launch?.how === 'service') return <p className="mt-3 text-xs text-slate-400">{e.name} is on this Mac as a background service, and it is stopped.
    {e.launch.system ? ' macOS may ask for an administrator password to start it.' : ''} Loading its model can take a few minutes.</p>
  return null
}

/** One card per engine with an Install button. selected/onSelect turn it into a picker (setup window). */
export function EngineCards({ data, act, selected, onSelect }: {
  data: EngineListing, act: (path: string, body?: object) => Promise<void>,
  selected?: string, onSelect?: (id: string) => void,
}) {
  return <div className="grid gap-3 sm:grid-cols-2">
    {data.engines.map(e => {
      const busy = e.job?.state === 'running' && e.job.kind !== 'model'
      const picked = selected === e.id
      return <div key={e.id} onClick={() => e.supported && onSelect?.(e.id)}
        className={`rounded-xl border p-4 ${picked ? 'border-indigo-500 bg-indigo-950/20' : 'border-slate-800'} ${onSelect && e.supported ? 'cursor-pointer hover:border-slate-600' : ''} ${!e.supported ? 'opacity-60' : ''}`}>
        <div className="flex flex-wrap items-center gap-2">
          <Server size={16} className="text-indigo-300"/><b className="text-white">{e.name}</b><State e={e}/>
          {picked && <Check size={15} className="ml-auto text-indigo-300"/>}
        </div>
        <p className="mt-1 text-xs text-slate-400">{e.text}</p>
        {!e.supported && e.why_not && <p className="mt-1 text-xs text-amber-300">{e.why_not}.</p>}
        <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
          {e.supported && !e.installed && !busy &&
            <button className="os-primary" onClick={ev => { ev.stopPropagation(); onSelect?.(e.id); void act(`/engine-install/${e.id}`) }}>
              <Download size={14}/> Install {e.name}</button>}
          {e.installed && !e.running && !busy && e.launch && e.launch.how !== 'terminal' &&
            <button className="os-action" onClick={ev => { ev.stopPropagation(); void act(`/engine-install/${e.id}/open`) }}>
              {e.launch.how === 'app' ? <><ExternalLink size={13}/> Open {e.name}</> : <><Play size={13}/> Start {e.name}</>}</button>}
          <a className="text-indigo-300 hover:underline" href={e.url} target="_blank" rel="noreferrer" onClick={ev => ev.stopPropagation()}>
            website <ExternalLink size={11} className="inline"/></a>
          <span className="text-slate-500">Licence: {e.license}</span>
        </div>
        {e.installed && !e.running && !busy && <StartHint e={e}/>}
        {e.autostart != null && <div className="mt-3 flex items-start gap-2 text-xs" onClick={ev => ev.stopPropagation()}>
          <Toggle on={e.autostart} label={`Start ${e.name} with Mac Local AI OS`} onChange={on => void act(`/engine-install/${e.id}/autostart`, { on })}/>
          <span className="text-slate-300">Start with Mac Local AI OS
            <span className="block text-slate-500">{e.id === 'splash' ? 'Opens Splash after you sign in and starts the last model you picked in it, which takes its memory.' : `Opens ${e.name} after you sign in.`}</span></span>
        </div>}
        <VersionLine e={e} act={act}/>
        {e.job && e.job.kind !== 'model' && <JobLine job={e.job}/>}
      </div>
    })}
  </div>
}

const UNCENSORED = 'Made by the community: it refuses less and has weaker safety filters, so check what it writes. Approvals for risky actions stay on.'

/** Starter model for one engine: one click for the recommended one, or search Model Hub. */
export function StarterModel({ e, act, memoryGb }: {
  e: InstallableEngine, act: (path: string, body?: object) => Promise<void>, memoryGb: number,
}) {
  const job = e.job?.kind === 'model' ? e.job : null
  const has = e.models.length > 0
  if (!e.model_download) {
    return <div className="space-y-3 rounded-xl border border-slate-800 p-4">
      <p className="text-slate-300">{e.name} chooses and downloads models in its own app, from its list of suggested models.
        You can also download any Hugging Face model in <b>My Local Models</b>.</p>
      {e.app_model && <p className="text-slate-300">Recommended for {memoryGb} GB of memory: <b className="font-mono text-white">{e.app_model.model}</b> (about {e.app_model.size_gb} GB), {e.app_model.why}.</p>}
      {e.app_model?.uncensored && <p className="text-xs text-slate-400">Uncensored version: <b className="font-mono text-slate-200">{e.app_model.uncensored.model}</b>. {UNCENSORED}</p>}
      <div className="flex flex-wrap gap-2">
        {e.launch?.how === 'app' && <button className="os-primary" onClick={() => void act(`/engine-install/${e.id}/open`)}><ExternalLink size={14}/> Open {e.name}</button>}
        <button className="os-action" onClick={() => go('My Local Models')}><Search size={14}/> Search models</button>
      </div>
    </div>
  }
  return <div className="space-y-3 rounded-xl border border-slate-800 p-4">
    {!e.running && <p className="text-xs text-amber-300">{e.name} is not running yet. Install or start it first, then come back here.</p>}
    {has && <p className="flex items-center gap-2 text-emerald-300"><Check size={14}/>{e.name} already has {e.models.length === 1 ? 'a model' : `${e.models.length} models`}: <span className="truncate font-mono text-xs text-slate-300">{e.models.slice(0, 3).join(', ')}</span></p>}
    {e.recommended && <div>
      <p className="text-slate-300">Recommended for {memoryGb} GB of memory: <b className="font-mono text-white">{e.recommended.model}</b> (about {e.recommended.size_gb} GB), {e.recommended.why}.</p>
      <div className="mt-3 flex flex-wrap gap-2">
        {job?.state === 'done' && job.model === e.recommended.model
          ? <span className="flex items-center gap-1.5 text-emerald-300"><Check size={14}/> Downloaded. The built-in agents use it now.</span>
          : <button className="os-primary" disabled={!e.running || job?.state === 'running'}
            onClick={() => void act(`/engine-install/${e.id}/model`, { model: e.recommended!.model })}>
            {job?.state === 'running' ? <Loader2 size={14} className="animate-spin"/> : <Sparkles size={14}/>} Download and use it</button>}
        <button className="os-action" onClick={() => go('My Local Models')}><Search size={14}/> Search another model</button>
      </div>
      {e.recommended.uncensored && <div className="mt-3 border-t border-slate-800 pt-3 text-xs text-slate-400">
        <p>Uncensored version: <b className="font-mono text-slate-200">{e.recommended.uncensored.model}</b> (about {e.recommended.uncensored.size_gb} GB). {UNCENSORED}</p>
        {job?.state === 'done' && job.model === e.recommended.uncensored.model
          ? <span className="mt-2 flex items-center gap-1.5 text-emerald-300"><Check size={14}/> Downloaded. The built-in agents use it now.</span>
          : <button className="os-action mt-2" disabled={!e.running || job?.state === 'running'}
            onClick={() => void act(`/engine-install/${e.id}/model`, { model: e.recommended!.uncensored!.model })}><Download size={14}/> Download the uncensored one</button>}
      </div>}
    </div>}
    <JobLine job={job}/>
  </div>
}

/** Programs installed with uv: Open WebUI, hf and others. */
function UvTools({ tools, act }: { tools: UvTool[], act: (path: string, body?: object) => Promise<void> }) {
  if (tools.length === 0) return null
  return <div className="mt-4">
    <h3 className="mb-1 text-sm font-semibold text-slate-200">Installed with uv</h3>
    <ul className="divide-y divide-slate-800 text-xs">
      <More as="li" items={tools}>{t => <li key={t.name} className="py-2">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <b className="text-slate-200">{t.label}</b>
          <span className="text-slate-400">Installed <b className="text-slate-200">{t.installed ?? 'unknown'}</b></span>
          {t.latest && <span className="text-slate-400">Latest <b className={t.available ? 'text-amber-300' : 'text-slate-200'}>{t.latest}</b></span>}
          {t.latest && t.installed && !t.available && <span className="flex items-center gap-1 text-emerald-300"><Check size={12}/> Up to date</span>}
          {t.checked_at && <span className="text-slate-500">checked {since(t.checked_at)}</span>}
          {t.available && !t.pinned && t.job?.state !== 'running' &&
            <button className="os-action ml-auto" onClick={() => void act(`/uv-tools/${t.name}/update`)}><ArrowUpCircle size={13}/> Update to {t.latest}</button>}
        </div>
        {t.available && t.pinned && <p className="mt-1 text-slate-500">Installed with a fixed version ({t.pinned}), so it is not updated from here.</p>}
        {t.error && <p className="mt-1 text-amber-300">Could not check for a new version: {t.error}</p>}
        <JobLine job={t.job}/>
      </li>}</More>
    </ul>
  </div>
}

/** Connections page: install an engine later. */
export function EngineInstaller() {
  const { data, error, act } = useEngineListing()
  const [checking, setChecking] = useState(false)
  const check = async () => {
    setChecking(true)
    await act('/engine-install/check-updates')
    setChecking(false)
  }
  return <section className="os-panel p-5">
    <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
      <h2 className="flex items-center gap-2 font-semibold"><Server size={17}/> Local AI engines</h2>
      <button className="os-action" disabled={checking} onClick={() => void check()}>
        <RefreshCw size={14} className={checking ? 'animate-spin' : ''}/> Check for updates</button>
    </div>
    <p className="mb-4 text-xs text-slate-400">Runs AI models on this Mac. Each engine comes from its maker's own download and is installed only after macOS confirms the maker's signature. Once it runs, connect it above or download a starter model here. New versions are looked up every 6 hours; nothing is updated until you click.</p>
    {error && <p className="mb-3 text-xs text-rose-300">{error}</p>}
    {!data ? <Loader2 size={16} className="animate-spin text-slate-500"/> : <>
      <EngineCards data={data} act={act}/>
      <UvTools tools={data.tools ?? []} act={act}/>
      {data.engines.filter(e => e.running && e.model_download && e.models.length === 0).map(e =>
        <div key={e.id} className="mt-3"><StarterModel e={e} act={act} memoryGb={data.machine.memory_gb}/></div>)}
    </>}
  </section>
}
