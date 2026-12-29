// Phase 5 (166): Brain / Knowledge, Projects & Goals, Workspaces.
import { useCallback, useEffect, useState } from 'react'
import {
  Plus, Trash2, Upload, FolderGit2, Link, FileText, Search, RefreshCw,
  FolderOpen, GitCommit, Undo2, ChevronRight, Lock,
} from 'lucide-react'
import { ensureSession } from '../lib/session'
import { EmbeddingModel, type EmbedSettings } from '../components/EmbeddingModel'
import { More } from '../components/More'

async function call(path: string, init: RequestInit = {}) {
  await ensureSession()
  const r = await fetch('/api/v1' + path, {
    ...init,
    cache: 'no-store',
    headers: init.body && typeof init.body === 'string' ? { 'Content-Type': 'application/json', ...(init.headers ?? {}) } : init.headers,
  })
  if (r.status === 204) return {}
  const data = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${r.status}`)
  return data
}

function useRun() {
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const run = useCallback(async (fn: () => Promise<void>) => {
    setError(''); setBusy(true)
    try { await fn() } catch (e) { setError(e instanceof Error ? e.message : String(e)) } finally { setBusy(false) }
  }, [])
  return { error, busy, run }
}

function ErrorLine({ error }: { error: string }) {
  return error ? <div className="rounded-lg border border-rose-800 bg-rose-950/30 p-2 text-sm text-rose-300">{error}</div> : null
}

type Collection = {
  id: string, name: string, description: string, documents: number, chunks: number,
  embedded: number, embedding_model: string | null, updated_at: string, agents?: string[] | null,
}

/** Which agents may search a collection with search_knowledge. */
function AccessPanel({ c, onSaved }: { c: Collection, onSaved: () => void }) {
  const [agents, setAgents] = useState<{ id: string, name: string }[]>([])
  const [err, setErr] = useState('')
  useEffect(() => { void call('/agents').then(d => setAgents(d.agents ?? [])).catch(() => {}) }, [])
  const save = async (list: string[] | null) => {
    setErr('')
    try {
      await call(`/knowledge/collections/${c.id}`, { method: 'PUT', body: JSON.stringify({ name: c.name, description: c.description, agents: list, set_agents: true }) })
      onSaved()
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)) }
  }
  const open = c.agents == null
  const chosen = c.agents ?? []
  return <div className="rounded-lg border border-slate-800 bg-slate-950/30 p-3 text-xs">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <span className="flex items-center gap-1.5 font-medium"><Lock size={13}/> Which agents may search it</span>
      <div className="flex gap-1">
        <button className={`os-chip ${open ? 'os-chip-on' : ''}`} onClick={() => void save(null)}>Every agent</button>
        <button className={`os-chip ${!open ? 'os-chip-on' : ''}`} onClick={() => void save(open ? [] : chosen)}>Only the ones I pick</button>
      </div>
    </div>
    {!open && <div className="mt-2 flex flex-wrap gap-1.5">
      {agents.map(a => {
        const on = chosen.includes(a.id)
        return <button key={a.id} className={`os-chip ${on ? 'os-chip-on' : ''}`}
          onClick={() => void save(on ? chosen.filter(x => x !== a.id) : [...chosen, a.id])}>{on ? '✓ ' : ''}{a.name}</button>
      })}
      {chosen.length === 0 && <span className="text-amber-300">No agent can search this collection. You can still use it in Ask AI.</span>}
    </div>}
    {err && <div className="mt-1 text-rose-300">{err}</div>}
  </div>
}
type Doc = { id: string, title: string, source: string, source_type: string, chunks: number, size: number, updated_at: string, meta?: { git_commit?: string } }
type Job = { id: string, kind: string, source: string, status: string, total: number, done: number, errors: number, message: string | null }
type Hit = { id: number, title: string, source: string, text: string, start_line: number | null, end_line: number | null, score: number, lexical: number | null, semantic: number | null }

export function KnowledgeManager() {
  const [cols, setCols] = useState<Collection[]>([])
  const [settings, setSettings] = useState<EmbedSettings | null>(null)
  const [fts, setFts] = useState(true)
  const [embedError, setEmbedError] = useState<string | null>(null)
  const [sel, setSel] = useState<string | null>(null)
  const [docs, setDocs] = useState<Doc[]>([])
  const [jobs, setJobs] = useState<Job[]>([])
  const [newName, setNewName] = useState('')
  const [folder, setFolder] = useState('')
  const [url, setUrl] = useState('')
  const [query, setQuery] = useState('')
  const [hits, setHits] = useState<Hit[]>([])
  const { error, busy, run } = useRun()

  const load = useCallback(() => run(async () => {
    const d = await call('/knowledge/collections')
    setCols(d.collections); setSettings(d.settings); setFts(d.fts); setEmbedError(d.embedding_error ?? null)
  }), [run])

  const loadDocs = useCallback(async (id: string) => {
    const d = await call(`/knowledge/collections/${id}/documents`)
    setDocs(d.documents); setJobs(d.jobs)
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => { if (sel) void run(() => loadDocs(sel)) }, [sel, run, loadDocs])

  // poll running jobs
  useEffect(() => {
    if (!sel || !jobs.some(j => j.status === 'running' || j.status === 'queued')) return
    const t = window.setTimeout(() => void (async () => { await loadDocs(sel); await load() })(), 1500)
    return () => window.clearTimeout(t)
  }, [jobs, sel, loadDocs, load])

  const settingsSaved = useCallback(async () => { await load(); if (sel) await run(() => loadDocs(sel)) }, [load, loadDocs, run, sel])

  function create() {
    void run(async () => {
      const c = await call('/knowledge/collections', { method: 'POST', body: JSON.stringify({ name: newName }) })
      setNewName(''); setSel(c.id); await load()
    })
  }

  function remove(c: Collection) {
    if (!confirm(`Delete collection "${c.name}" and its index? The original files are not touched.`)) return
    void run(async () => { await call(`/knowledge/collections/${c.id}`, { method: 'DELETE' }); setSel(null); await load() })
  }

  function uploadFiles(files: FileList | null) {
    if (!files || !sel) return
    void run(async () => {
      for (const f of Array.from(files)) {
        await call(`/knowledge/collections/${sel}/upload`, {
          method: 'POST', body: f, headers: { 'X-Filename': encodeURIComponent(f.name) },
        })
      }
      await loadDocs(sel); await load()
    })
  }

  function addFolder() {
    if (!sel) return
    void run(async () => {
      await call(`/knowledge/collections/${sel}/folder`, { method: 'POST', body: JSON.stringify({ path: folder.trim() }) })
      await loadDocs(sel)
    })
  }

  function addUrl() {
    if (!sel) return
    void run(async () => {
      await call(`/knowledge/collections/${sel}/url`, { method: 'POST', body: JSON.stringify({ url: url.trim() }) })
      setUrl(''); await loadDocs(sel); await load()
    })
  }

  function doSearch() {
    void run(async () => {
      const ids = sel ? [sel] : cols.map(c => c.id)
      const d = await call('/knowledge/search', { method: 'POST', body: JSON.stringify({ query, collections: ids, k: 8 }) })
      setHits(d.results); setEmbedError(d.semantic_error ?? null)
    })
  }

  const current = cols.find(c => c.id === sel)

  return <div className="space-y-5 text-sm">
    <ErrorLine error={error}/>
    {settings && <EmbeddingModel saved={settings} fts={fts} lastError={embedError} onSaved={settingsSaved}/>}

    <div className="grid gap-5 xl:grid-cols-[320px_minmax(0,1fr)]">
      <section className="os-panel p-5">
        <h2 className="mb-3 font-semibold">Collections</h2>
        <div className="mb-3 flex gap-2">
          <input className="os-field flex-1" placeholder="new collection" value={newName} onChange={e => setNewName(e.target.value)}/>
          <button className="os-action" disabled={!newName.trim()} onClick={create}><Plus size={14}/></button>
        </div>
        <More tail items={cols}>{c => <button key={c.id} onClick={() => setSel(c.id)}
          className={`mb-1 flex w-full items-center gap-2 rounded-md px-2 py-2 text-left hover:bg-slate-500/10 ${sel === c.id ? 'bg-indigo-500/15' : ''}`}>
          <div className="min-w-0 flex-1">
            <div className="truncate font-medium">{c.name}</div>
            <div className="text-[11px] text-slate-500">{c.documents} docs · {c.chunks} chunks{c.chunks ? ` · ${Math.round(100 * c.embedded / c.chunks)}% embedded` : ''}</div>
          </div>
          <ChevronRight size={14}/>
        </button>}</More>
        {cols.length === 0 && <p className="text-slate-500">No collections yet.</p>}
      </section>

      <section className="os-panel space-y-4 p-5">
        {!current && <p className="text-slate-500">Select or create a collection to add documents.</p>}
        {current && <>
          <div className="flex items-center justify-between">
            <h2 className="font-semibold">{current.name} <span className="font-mono text-xs text-slate-500">{current.id}</span></h2>
            <div className="flex gap-2">
              {settings && settings.provider !== 'none' && (current.chunks > current.embedded || (current.chunks > 0 && current.embedding_model !== `${settings.provider}:${settings.model}`)) &&
                <button className="os-action" onClick={() => void run(async () => { await call(`/knowledge/collections/${current.id}/reembed`, { method: 'POST' }); await loadDocs(current.id) })}><RefreshCw size={14}/> Update embeddings</button>}
              <button className="os-action" onClick={() => remove(current)}><Trash2 size={14}/></button>
            </div>
          </div>
          <AccessPanel c={current} onSaved={() => void load()}/>
          <div className="grid gap-2 md:grid-cols-2">
            <label className="os-action cursor-pointer justify-center"><Upload size={14}/> Upload files (PDF, Markdown, code…)
              <input type="file" multiple className="hidden" onChange={e => uploadFiles(e.target.files)}/></label>
            <div className="flex gap-2">
              <input className="os-field flex-1" placeholder="https://…" value={url} onChange={e => setUrl(e.target.value)}/>
              <button className="os-action" disabled={!url.trim()} onClick={addUrl}><Link size={14}/></button>
            </div>
          </div>
          <div className="flex gap-2">
            <input className="os-field flex-1" placeholder="Folder or Git repository on this Mac, e.g. /Users/you/Documents/project" value={folder} onChange={e => setFolder(e.target.value)}/>
            <button className="os-action" disabled={!folder.trim() || busy} onClick={addFolder}><FolderGit2 size={14}/> Index / sync</button>
          </div>
          {jobs.slice(0, 3).map(j => <div key={j.id} className="text-xs text-slate-400">
            {j.kind === 'reembed' ? 'Updating embeddings' : `Indexing ${j.source}`}: <b>{j.status}</b> {j.total ? `${j.done}/${j.total}` : ''} {j.errors ? `· ${j.errors} skipped` : ''} {j.message ?? ''}
          </div>)}
          <table className="w-full text-left text-xs"><tbody>
            <More key={current.id} as="tr" items={docs}>{d => <tr key={d.id} className="border-t border-slate-800">
              <td className="py-1"><FileText size={12} className="mr-1 inline"/>{d.title}</td>
              <td className="text-slate-500">{d.source_type}{d.meta?.git_commit ? ` @${d.meta.git_commit}` : ''}</td>
              <td>{d.chunks} chunks</td>
              <td className="text-right"><button onClick={() => void run(async () => { await call(`/knowledge/documents/${d.id}`, { method: 'DELETE' }); await loadDocs(current.id); await load() })}><Trash2 size={12}/></button></td>
            </tr>}</More>
          </tbody></table>
        </>}
      </section>
    </div>

    <section className="os-panel p-5">
      <h2 className="mb-2 flex items-center gap-2 font-semibold"><Search size={16}/> Test search {current ? `in ${current.name}` : 'in all collections'}</h2>
      <div className="flex gap-2">
        <input className="os-field flex-1" value={query} onChange={e => setQuery(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') doSearch() }}/>
        <button className="os-action" disabled={!query.trim() || !cols.length} onClick={doSearch}><Search size={14}/></button>
      </div>
      <div className="mt-3 space-y-2">
        <More items={hits}>{(h, i) => <div key={h.id} className="rounded border border-slate-800 p-2 text-xs">
          <div className="mb-1 text-slate-400">[{i + 1}] <b className="text-slate-200">{h.title}</b>{h.start_line ? `:${h.start_line}-${h.end_line}` : ''} · keyword {h.lexical ?? '—'} · semantic {h.semantic ?? '—'}</div>
          <pre className="max-h-40 overflow-auto whitespace-pre-wrap">{h.text}</pre>
        </div>}</More>
      </div>
    </section>
  </div>
}

type Ws = { id: string, name: string, kind: string, path: string, exists: boolean, git: boolean }

export function WorkspacesManager() {
  const [items, setItems] = useState<Ws[]>([])
  const [sel, setSel] = useState<Ws | null>(null)
  const [path, setPath] = useState('.')
  const [listing, setListing] = useState<{ entries?: { name: string, dir: boolean, size: number | null }[], content?: string, path: string } | null>(null)
  const [git, setGit] = useState<{ git: boolean, status?: string, diff?: string, log?: string } | null>(null)
  const [message, setMessage] = useState('')
  const { error, run } = useRun()

  const load = useCallback(() => run(async () => { setItems((await call('/workspaces')).workspaces) }), [run])
  useEffect(() => { void load() }, [load])

  const open = useCallback((w: Ws, p = '.') => run(async () => {
    setSel(w); setPath(p)
    setListing(await call(`/workspaces/files?id=${encodeURIComponent(w.id)}&path=${encodeURIComponent(p)}`))
    setGit(await call(`/workspaces/git?id=${encodeURIComponent(w.id)}`))
  }), [run])

  function gitAction(kind: 'init' | 'commit' | 'revert') {
    if (!sel) return
    if (kind === 'revert' && !confirm('Discard all uncommitted changes in this workspace (tracked files)?')) return
    void run(async () => {
      await call(`/workspaces/git/${kind}`, { method: 'POST', body: JSON.stringify(kind === 'commit' ? { id: sel.id, message } : { id: sel.id }) })
      setMessage(''); await open(sel, path)
    })
  }

  const up = path === '.' ? null : path.split('/').slice(0, -1).join('/') || '.'

  return <div className="grid gap-5 text-sm xl:grid-cols-[300px_minmax(0,1fr)]">
    <section className="os-panel p-5">
      <ErrorLine error={error}/>
      <h2 className="mb-3 font-semibold">Workspaces</h2>
      <More items={items}>{w => <button key={w.id} onClick={() => void open(w)}
        className={`mb-1 w-full rounded-md px-2 py-2 text-left hover:bg-slate-500/10 ${sel?.id === w.id ? 'bg-indigo-500/15' : ''}`}>
        <div className="font-medium">{w.name} {w.git && <span className="text-[10px] text-emerald-400">git</span>}</div>
        <div className="truncate text-[11px] text-slate-500">{w.kind} · {w.path}</div>
      </button>}</More>
    </section>
    <section className="os-panel space-y-4 p-5">
      {!sel && <p className="text-slate-500">Select a workspace to browse files and review the agents' changes.</p>}
      {sel && listing && <>
        <div className="text-xs text-slate-400 break-all">{sel.path}/{listing.path === '.' ? '' : listing.path}</div>
        {listing.entries && <div className="space-y-0.5">
          {up && <button className="block text-xs text-indigo-300" onClick={() => void open(sel, up)}>..</button>}
          <More key={path} items={listing.entries}>{e => <button key={e.name} className="flex w-full items-center gap-2 text-left text-xs hover:text-white"
            onClick={() => void open(sel, path === '.' ? e.name : `${path}/${e.name}`)}>
            {e.dir ? <FolderOpen size={12}/> : <FileText size={12}/>} {e.name} {e.size != null && <span className="text-slate-500">{e.size} B</span>}
          </button>}</More>
        </div>}
        {listing.content !== undefined && <>
          <button className="text-xs text-indigo-300" onClick={() => void open(sel, up ?? '.')}>← back</button>
          <pre className="max-h-96 overflow-auto whitespace-pre-wrap rounded bg-black/30 p-2 text-xs">{listing.content}</pre>
        </>}
        <div className="border-t border-slate-800 pt-3">
          <h3 className="mb-2 font-semibold">Changes</h3>
          {git && !git.git && <button className="os-action" onClick={() => gitAction('init')}><GitCommit size={14}/> Enable change tracking (git init)</button>}
          {git?.git && <>
            <pre className="mb-2 max-h-24 overflow-auto rounded bg-black/30 p-2 text-xs">{git.status}</pre>
            <pre className="max-h-96 overflow-auto rounded bg-black/30 p-2 text-xs">{(git.diff || 'No uncommitted changes to tracked files.').split('\n').map((l, i) =>
              <span key={i} className={l.startsWith('+') && !l.startsWith('+++') ? 'text-emerald-400' : l.startsWith('-') && !l.startsWith('---') ? 'text-rose-400' : ''}>{l}{'\n'}</span>)}</pre>
            <div className="mt-2 flex flex-wrap gap-2">
              <input className="os-field flex-1" placeholder="commit message" value={message} onChange={e => setMessage(e.target.value)}/>
              <button className="os-action" disabled={!message.trim()} onClick={() => gitAction('commit')}><GitCommit size={14}/> Accept (commit)</button>
              <button className="os-action" onClick={() => gitAction('revert')}><Undo2 size={14}/> Discard changes</button>
            </div>
            <pre className="mt-2 max-h-32 overflow-auto text-[11px] text-slate-500">{git.log}</pre>
          </>}
        </div>
      </>}
    </section>
  </div>
}
