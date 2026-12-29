// Phase 2 (163): model hub UI — discover on Hugging Face, check
// compatibility and memory, download with progress, create a profile,
// manage the disk cache and benchmark models.
import { useCallback, useEffect, useState } from 'react'
import {
  Search, Download, Pause, Play, X, ShieldCheck, Trash2,
  Gauge, HardDrive, Compass, CheckCircle2, AlertTriangle, FilePlus2, ArrowUpCircle,
} from 'lucide-react'
import { ensureSession } from '../lib/session'
import { usePoll } from '../lib/api'
import { More } from '../components/More'
import { CheckButton, UpdateList, useUpdates } from '../components/Updates'

const BASE = '/api/v1/models'

async function call(path: string, init: RequestInit = {}) {
  await ensureSession()
  const r = await fetch(BASE + path, {
    ...init,
    cache: 'no-store',
    headers: init.body ? { 'Content-Type': 'application/json' } : {},
  })
  const data = await r.json().catch(() => ({}))
  if (!r.ok) {
    throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${r.status}`)
  }
  return data
}

const gib = (b?: number | null) =>
  typeof b === 'number' ? `${(b / 2 ** 30).toFixed(1)} GiB` : '—'

type SearchHit = { id: string, downloads?: number, likes?: number, tags: string[] }

type Details = {
  id: string
  sha: string
  gated: boolean
  download_bytes: number
  weights_bytes: number
  quantization_bits?: number
  context_length?: number
  disk_free_bytes: number
  cached: boolean
  is_draft: boolean
  draft_for?: string | null
  suggested_draft?: string | null
  hidden_size?: number | null
  vocab_size?: number | null
  compatibility: { level: string, architecture?: string, reasons: string[] }
  memory: {
    unified_memory_gib: number
    budget_gib: number
    weights_gib: number
    kv_cache_gib: number | null
    total_gib: number
    fits: boolean
    context_tokens: number
    max_context_that_fits: number | null
  }
}

type Draft = {
  repo: string
  revision: string
  size_bytes: number
  downloaded: boolean
  suggested: boolean
  status: string | null
  percent: number | null
}

type Job = {
  id: string
  repo: string
  revision: string
  status: string
  percent: number | null
  downloaded_bytes: number
  expected_bytes: number
  error?: string | null
  verified?: boolean
}

type CacheItem = {
  repo: string
  revision: string
  size_bytes: number
  used_by: string[]
  active: boolean
  deletable: boolean
}

type BenchRow = {
  profile: string | null
  preset?: string | null
  model: string
  runs: number
  suite?: string
  decode_tps: number | null
  prefill_tps: number | null
  ttft_s: number | null
  time_to_answer_s?: number | null
  reasoning_chars?: number | null
}

type Tab = 'discover' | 'downloads' | 'updates' | 'cache' | 'bench'

/** A profile name from a model name: at most 32 characters, whole words only. */
function profileNameFor(repo: string) {
  const name = repo.split('/').pop()!.toLowerCase().replace(/[^a-z0-9_]+/g, '-').replace(/^[-_]+/, '')
  let cut = name.slice(0, 32)
  if (name.length > 32 && !/[-_]/.test(name[32])) cut = cut.replace(/[-_][^-_]*$/, '')
  return cut.replace(/[-_]+$/, '')
}

export function ModelHub({ onChanged }: { onChanged: () => void }) {
  const [tab, setTab] = useState<Tab>('discover')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  // discover
  const [query, setQuery] = useState('qwen')
  const [mlxOnly, setMlxOnly] = useState(true)
  const [hits, setHits] = useState<SearchHit[]>([])
  const [details, setDetails] = useState<Details | null>(null)
  const [context, setContext] = useState(131072)
  const [busy, setBusy] = useState(false)

  // profile form
  const [profileName, setProfileName] = useState('')
  const [profileCtx, setProfileCtx] = useState('128K')
  const [drafts, setDrafts] = useState<Draft[] | null>(null)
  const [draftRev, setDraftRev] = useState<string | null>(null)   // null: not chosen yet, '': none in the profile

  // downloads / cache / bench
  const [jobs, setJobs] = useState<Job[]>([])
  const [cache, setCache] = useState<CacheItem[]>([])
  const [diskFree, setDiskFree] = useState<number>()
  const [bench, setBench] = useState<BenchRow[]>([])
  const [benchRunning, setBenchRunning] = useState(false)
  const [presets, setPresets] = useState<{ id: string, name: string }[]>([])
  const [benchPreset, setBenchPreset] = useState('')

  const wrap = useCallback(async (fn: () => Promise<void>) => {
    setError('')
    setNotice('')
    try {
      await fn()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Request failed')
    }
  }, [])

  const versions = useUpdates(['model', 'ollama'], onChanged)

  const loadJobs = useCallback(() => wrap(async () => {
    setJobs((await call('/downloads')).downloads)
  }), [wrap])

  const loadCache = useCallback(() => wrap(async () => {
    const d = await call('/cache')
    setCache(d.items)
    setDiskFree(d.disk_free_bytes)
  }), [wrap])

  const loadBench = useCallback(() => wrap(async () => {
    setBench((await call('/benchmarks')).comparison)
    await ensureSession()
    const r = await fetch('/api/v1/ai/presets', { cache: 'no-store' })
    if (r.ok) setPresets((await r.json()).presets)
  }), [wrap])

  useEffect(() => {
    if (tab === 'downloads') void loadJobs()
    if (tab === 'cache') void loadCache()
    if (tab === 'bench') void loadBench()
  }, [tab, loadJobs, loadCache, loadBench])

  // Poll while a download runs.
  const downloading = jobs.some(j => j.status === 'running' || j.status === 'queued')
  usePoll(loadJobs, downloading ? 1500 : 0, [downloading])

  // Draft models that fit the open model; the known one is preselected.
  const { suggested_draft, hidden_size, vocab_size, is_draft } = details ?? {}
  const loadDrafts = useCallback(async () => {
    const p = new URLSearchParams({
      suggested: suggested_draft ?? '', hidden_size: String(hidden_size ?? 0), vocab_size: String(vocab_size ?? 0),
    })
    return (await call(`/hub/drafts?${p}`)).drafts as Draft[]
  }, [suggested_draft, hidden_size, vocab_size])
  const openId = details?.id
  useEffect(() => {
    if (!openId || is_draft || tab !== 'discover') return
    let on = true
    loadDrafts().then(d => { if (on) setDrafts(d) })
      .catch(e => { if (on) { setDrafts([]); setError(e instanceof Error ? e.message : 'Request failed') } })
    return () => { on = false }
  }, [openId, is_draft, tab, loadDrafts])
  const fetching = drafts?.some(d => d.status === 'running' || d.status === 'queued') ?? false
  usePoll(async () => {
    try { setDrafts(await loadDrafts()) } catch { /* the next round tries again */ }
  }, fetching && tab === 'discover' ? 2000 : 0, [fetching, tab, loadDrafts])
  const draft = draftRev === null
    ? drafts?.find(d => d.suggested) : drafts?.find(d => d.revision === draftRev)

  async function search() {
    setBusy(true)
    await wrap(async () => {
      const p = new URLSearchParams({ q: query, library: mlxOnly ? 'mlx' : 'any' })
      setHits((await call(`/hub/search?${p}`)).models)
      setDetails(null)
    })
    setBusy(false)
  }

  async function open(repo: string, ctx = context) {
    setBusy(true)
    await wrap(async () => {
      const p = new URLSearchParams({ repo, context: String(ctx) })
      const d: Details = await call(`/hub/model?${p}`)
      setDetails(d)
      if (details?.id !== d.id) {
        setDrafts(null)
        setDraftRev(null)
        setProfileName(profileNameFor(repo))
      }
    })
    setBusy(false)
  }

  async function download() {
    if (!details) return
    await wrap(async () => {
      await call('/downloads', {
        method: 'POST',
        body: JSON.stringify({ repo: details.id, revision: details.sha }),
      })
      setTab('downloads')
    })
  }

  async function downloadDraft(d: Draft) {
    await wrap(async () => {
      await call('/downloads', {
        method: 'POST', body: JSON.stringify({ repo: d.repo, revision: d.revision }),
      })
      setDrafts(await loadDrafts())
    })
  }

  async function jobAction(id: string, action: string) {
    await wrap(async () => {
      await call(`/downloads/${id}/${action}`, { method: 'POST' })
      if (action === 'verify') setNotice('Verification finished')
      await loadJobs()
    })
  }

  async function createProfile(repo: string, revision: string) {
    await wrap(async () => {
      const r = await call('/profiles', {
        method: 'POST',
        body: JSON.stringify({
          name: profileName, model: repo, revision, max_context: profileCtx,
          draft_model: draft?.repo ?? null, draft_revision: draft?.revision ?? null,
        }),
      })
      const missing = [!r.weights_cached && 'the model', r.draft_cached === false && 'the draft model'].filter(Boolean)
      setNotice(missing.length
        ? `Profile ${r.profile} created. Download ${missing.join(' and ')} before you switch to it: Splash starts offline.`
        : `Profile ${r.profile} created. Switch to it in Administrative controls.`)
      onChanged()
    })
  }

  async function removeRevision(item: CacheItem) {
    await wrap(async () => {
      const preview = await call('/cache/delete', {
        method: 'POST', body: JSON.stringify({ revision: item.revision }),
      })
      if (!window.confirm(`Delete ${item.repo} @ ${item.revision.slice(0, 8)} (${gib(item.size_bytes)})?\n\n${preview.output}`)) return
      await call('/cache/delete', {
        method: 'POST', body: JSON.stringify({ revision: item.revision, confirm: true }),
      })
      setNotice('Removed')
      await loadCache()
    })
  }

  async function runBenchmark(suite: string) {
    setBenchRunning(true)
    await wrap(async () => {
      const r = await call('/benchmarks', { method: 'POST', body: JSON.stringify({ suite, preset: benchPreset || null }) })
      setNotice(`Benchmark done: ${r.summary.decode_tps ?? '—'} tok/s decode, TTFT ${r.summary.ttft_s ?? '—'} s`)
      await loadBench()
    })
    setBenchRunning(false)
  }

  const tabs: [Tab, string, typeof Compass][] = [
    ['discover', 'Discover', Compass],
    ['downloads', 'Downloads', Download],
    ['updates', 'Updates', ArrowUpCircle],
    ['cache', 'Disk cache', HardDrive],
    ['bench', 'Benchmarks', Gauge],
  ]

  return <section id="model-hub" className="os-panel space-y-4 p-5">
    <div className="flex flex-wrap items-center gap-2">
      <h3 className="mr-auto font-semibold">Model hub</h3>
      {tabs.map(([id, label, Icon]) =>
        <button key={id}
          className={`os-action ${tab === id ? 'ring-1 ring-indigo-400' : ''}`}
          onClick={() => { setTab(id); if (id === 'discover' && details) void open(details.id) }}>
          <Icon size={15}/> {label}
        </button>)}
    </div>

    {error && <div className="flex items-center gap-2 rounded-lg bg-red-500/10 p-3 text-sm text-red-400">
      <AlertTriangle size={16}/>{error}
    </div>}
    {notice && <div className="flex items-center gap-2 rounded-lg bg-emerald-500/10 p-3 text-sm text-emerald-400">
      <CheckCircle2 size={16}/>{notice}
    </div>}

    {tab === 'discover' && <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)]">
      <div className="space-y-3">
        <form className="flex gap-2" onSubmit={e => { e.preventDefault(); void search() }}>
          <input className="os-field min-w-0 flex-1" value={query}
            placeholder="Search Hugging Face (e.g. qwen 8bit)"
            onChange={e => setQuery(e.target.value)}/>
          <button className="os-action" disabled={busy}><Search size={15}/> Search</button>
        </form>
        <label className="flex items-center gap-2 text-xs text-slate-400">
          <input type="checkbox" checked={mlxOnly} onChange={e => setMlxOnly(e.target.checked)}/>
          MLX models only (runs on Splash)
        </label>
        <div className="space-y-1">
          <More items={hits}>{h =>
            <button key={h.id} onClick={() => void open(h.id)}
              className={`block w-full rounded-lg p-2 text-left text-sm hover:bg-slate-500/10 ${details?.id === h.id ? 'bg-indigo-500/15' : ''}`}>
              <div className="break-all font-medium">{h.id}</div>
              <div className="text-xs text-slate-400">
                {h.downloads?.toLocaleString() ?? 0} downloads · {h.tags.join(', ')}
              </div>
            </button>}</More>
        </div>
      </div>

      {details && <div className="space-y-3 text-sm">
        <div>
          <div className="break-all text-lg font-semibold">{details.id}</div>
          <div className="text-xs text-slate-400">revision {details.sha}</div>
        </div>

        <div className={`rounded-lg p-3 ${
          details.compatibility.level === 'compatible' ? 'bg-emerald-500/10 text-emerald-300'
            : details.compatibility.level === 'incompatible' ? 'bg-red-500/10 text-red-300'
            : 'bg-amber-500/10 text-amber-300'}`}>
          <div className="font-medium">{details.is_draft && details.compatibility.level === 'compatible'
            ? `Draft model${details.draft_for ? ` for ${details.draft_for}` : ''}`
            : <span className="capitalize">{details.compatibility.level}</span>}</div>
          <ul className="mt-1 list-disc pl-5 text-xs">
            {details.compatibility.reasons.map(r => <li key={r}>{r}</li>)}
          </ul>
        </div>

        <div className="grid grid-cols-2 gap-2 text-xs">
          <div>Download: <b>{gib(details.download_bytes)}</b></div>
          <div>Free disk: <b>{gib(details.disk_free_bytes)}</b></div>
          <div>Quantization: <b>{details.quantization_bits ? `${details.quantization_bits}-bit` : '—'}</b></div>
          <div>Max context: <b>{details.context_length?.toLocaleString() ?? '—'}</b></div>
        </div>

        {!details.is_draft && <div className="rounded-lg border border-slate-700/50 p-3 text-xs">
          <div className="mb-2 flex items-center gap-2">
            <span>Memory at context</span>
            <select className="os-field" value={context}
              onChange={e => { const v = Number(e.target.value); setContext(v); void open(details.id, v) }}>
              {[8192, 32768, 131072, 262144, 524288, 1048576].map(v =>
                <option key={v} value={v}>{v >= 1024 ? `${v / 1024}K` : v}</option>)}
            </select>
          </div>
          <div>Weights {details.memory.weights_gib} GiB + KV cache {details.memory.kv_cache_gib ?? '?'} GiB + overhead = <b>{details.memory.total_gib} GiB</b> of {details.memory.budget_gib} GiB available</div>
          <div className={details.memory.fits ? 'text-emerald-400' : 'text-red-400'}>
            {details.memory.fits ? 'Fits in memory' : 'Does not fit at this context'}
            {details.memory.max_context_that_fits
              ? ` · max context that fits ≈ ${Math.floor(details.memory.max_context_that_fits / 1024)}K tokens` : ''}
          </div>
        </div>}

        <div className="flex flex-wrap gap-2">
          <button className="os-action"
            disabled={details.compatibility.level === 'incompatible' || details.cached}
            onClick={() => void download()}>
            <Download size={15}/> {details.cached ? 'Already downloaded' : 'Download'}
          </button>
        </div>

        {details.is_draft ? <p className="text-xs text-slate-400">
          To use it, open its main model here and create the profile there: this draft is offered in the Draft model list.
        </p> : <div className="rounded-lg border border-slate-700/50 p-3">
          <div className="mb-2 flex items-center gap-2 text-xs font-medium">
            <FilePlus2 size={14}/> Create Splash profile (based on v1)
          </div>
          <div className="flex flex-wrap gap-2">
            <input className="os-field w-40" value={profileName} aria-label="Profile name"
              onChange={e => setProfileName(e.target.value)} placeholder="profile name"/>
            <input className="os-field w-24" value={profileCtx} aria-label="Maximum context"
              onChange={e => setProfileCtx(e.target.value)} placeholder="128K"/>
          </div>
          <label className="mt-2 block text-xs text-slate-400">
            Draft model
            <select className="os-field mt-1 block w-full" value={draft?.revision ?? ''} disabled={!drafts}
              onChange={e => setDraftRev(e.target.value)}>
              {drafts?.map(d => <option key={d.repo + d.revision} value={d.revision}>
                {d.repo}{drafts.filter(x => x.repo === d.repo).length > 1 ? ` @ ${d.revision.slice(0, 8)}` : ''}
                {d.suggested ? ' (recommended)' : ''}{d.downloaded ? '' : ' - not downloaded'}
              </option>)}
              <option value="">{drafts ? 'None in the profile (Splash picks its own)' : 'Looking for draft models…'}</option>
            </select>
          </label>
          {drafts && <p className="mt-2 text-[11px] text-slate-400">
            {draft
              ? <>A draft model makes answers faster and needs about {gib(draft.size_bytes)} more memory. {draft.downloaded
                  ? <span className="text-emerald-400">It is on this Mac.</span>
                  : draft.status === 'running' ? <span className="text-indigo-300">Downloading{draft.percent != null ? `: ${draft.percent}%` : '…'}</span>
                  : draft.status === 'queued' ? <span className="text-indigo-300">Waiting for the current download.</span>
                  : <span className="text-amber-300">Download it before you switch to this profile: Splash starts offline.</span>}</>
              : 'Splash then looks for the draft it knows for this model. Splash starts offline, so without that draft on this Mac the model does not start.'}
          </p>}
          <div className="mt-2 flex flex-wrap gap-2">
            {draft && !draft.downloaded && draft.status !== 'running' && draft.status !== 'queued' &&
              <button className="os-action" onClick={() => void downloadDraft(draft)}>
                <Download size={15}/> Download draft ({gib(draft.size_bytes)})
              </button>}
            <button className="os-action" disabled={!profileName || !drafts}
              onClick={() => void createProfile(details.id, details.sha)}>
              Create profile
            </button>
          </div>
        </div>}
      </div>}
    </div>}

    {tab === 'downloads' && <div className="space-y-2">
      {!jobs.length && <p className="text-sm text-slate-400">No downloads yet.</p>}
      <More items={jobs}>{j => <div key={j.id} className="rounded-lg border border-slate-700/50 p-3 text-sm">
        <div className="flex flex-wrap items-center gap-2">
          <span className="min-w-0 flex-1 break-all font-medium">{j.repo}</span>
          <span className="text-xs text-slate-400">{j.status}</span>
        </div>
        <div className="mt-2 h-2 overflow-hidden rounded bg-slate-700/50">
          <div className="h-full bg-indigo-500 transition-all"
            style={{ width: `${j.percent ?? 0}%` }}/>
        </div>
        <div className="mt-1 text-xs text-slate-400">
          {gib(j.downloaded_bytes)} / {gib(j.expected_bytes)} {j.percent != null && `(${j.percent}%)`}
          {j.verified && <span className="ml-2 text-emerald-400">verified</span>}
        </div>
        {j.error && <div className="mt-1 text-xs text-red-400">{j.error}</div>}
        <div className="mt-2 flex flex-wrap gap-2">
          {j.status === 'running' && <button className="os-action" onClick={() => void jobAction(j.id, 'pause')}><Pause size={14}/> Pause</button>}
          {(j.status === 'paused' || j.status === 'failed') && <button className="os-action" onClick={() => void jobAction(j.id, 'resume')}><Play size={14}/> Resume</button>}
          {!['completed', 'cancelled'].includes(j.status) && <button className="os-action" onClick={() => void jobAction(j.id, 'cancel')}><X size={14}/> Cancel</button>}
          {j.status === 'completed' && <button className="os-action" onClick={() => void jobAction(j.id, 'verify')}><ShieldCheck size={14}/> Verify checksums</button>}
        </div>
      </div>}</More>
    </div>}

    {tab === 'updates' && <div className="space-y-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-slate-400">Downloaded models with a newer version from their maker. Only changed model files count, not a new description. Looked up every 6 hours; nothing is downloaded until you click, and the old version stays on disk.</p>
        <CheckButton u={versions}/>
      </div>
      <UpdateList u={versions} empty="No models are downloaded yet."/>
    </div>}

    {tab === 'cache' && <div className="space-y-2 text-sm">
      <div className="text-xs text-slate-400">Free disk space: {gib(diskFree)}</div>
      <More items={cache}>{c => <div key={c.repo + c.revision}
        className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-700/50 p-3">
        <div className="min-w-0 flex-1">
          <div className="break-all font-medium">{c.repo}</div>
          <div className="text-xs text-slate-400">
            {c.revision.slice(0, 12)} · {gib(c.size_bytes)}
            {c.active && <span className="ml-2 text-emerald-400">active</span>}
            {c.used_by.length > 0 && <span className="ml-2">used by {c.used_by.join(', ')}</span>}
          </div>
        </div>
        <button className="os-action" disabled={!c.deletable}
          title={c.deletable ? 'Delete this revision' : 'Used by a profile; cannot delete'}
          onClick={() => void removeRevision(c)}>
          <Trash2 size={14}/> Delete
        </button>
      </div>}</More>
    </div>}

    {tab === 'bench' && <div className="space-y-3 text-sm">
      <div className="flex flex-wrap gap-2">
        <select className="os-field" value={benchPreset} disabled={benchRunning}
          onChange={e => setBenchPreset(e.target.value)} aria-label="Benchmark preset">
          <option value="">Raw (temperature 0, no system prompt)</option>
          {presets.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
        <button className="os-action" disabled={benchRunning} onClick={() => void runBenchmark('quick')}>
          <Gauge size={15}/> {benchRunning ? 'Running…' : 'Quick benchmark'}
        </button>
        <button className="os-action" disabled={benchRunning} onClick={() => void runBenchmark('standard')}>
          Standard benchmark
        </button>
        <button className="os-action" disabled={benchRunning} onClick={() => void runBenchmark('throughput')}
          title="Two long answers (~2000 tokens). Closest to a direct Splash CLI speed test.">
          Throughput (long answers)
        </button>
        <span className="self-center text-xs text-slate-400">Benchmarks the currently loaded model. Chat is paused while it runs.</span>
      </div>
      <table className="w-full text-left text-xs">
        <thead className="text-slate-400">
          <tr><th className="py-2">Profile</th><th>Preset</th><th>Model</th><th>Test</th><th>Runs</th><th>Decode tok/s</th><th>Prefill tok/s</th><th>TTFT s</th><th title="Time until the first answer token, after thinking">Answer after s</th><th>Thinking chars</th></tr>
        </thead>
        <tbody>
          {bench.map(b => <tr key={(b.profile ?? '') + (b.preset ?? '') + b.model + (b.suite ?? '')} className="border-t border-slate-800">
            <td className="py-2">{b.profile ?? '—'}</td>
            <td>{b.preset ?? 'raw'}</td>
            <td className="break-all">{b.model}</td>
            <td>{b.suite ?? 'quick'}</td>
            <td>{b.runs}</td>
            <td>{b.decode_tps ?? '—'}</td>
            <td>{b.prefill_tps ?? '—'}</td>
            <td>{b.ttft_s ?? '—'}</td>
            <td>{b.time_to_answer_s ?? '—'}</td>
            <td>{b.reasoning_chars ? Math.round(b.reasoning_chars).toLocaleString() : '0'}</td>
          </tr>)}
        </tbody>
      </table>
    </div>}
  </section>
}
