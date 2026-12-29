// Readable audit log: plain-language events on a timeline, grouped by day,
// with categories, search and expandable details.
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Readable } from '../components/Readable'
import type { LucideIcon } from 'lucide-react'
import {
  Bot, ChevronDown, ChevronRight, Cloud, FolderGit2, KeyRound, LogIn, RefreshCw,
  ScrollText, Search, ShieldCheck, ShieldAlert, Users, Wifi, Workflow, BookOpen,
} from 'lucide-react'
import { ensureSession } from '../lib/session'
import { usePoll } from '../lib/api'
import { MoreButtons } from '../components/More'
import { FIRST } from '../lib/more'

type Details = Record<string, unknown>
type AuditEvent = { time: string, event: string, details?: Details }

type Category = { id: string, label: string, color: string, icon: LucideIcon, prefixes: string[] }

const CATEGORIES: Category[] = [
  { id: 'access', label: 'Access', color: '#38bdf8', icon: LogIn, prefixes: ['login', 'session', 'user'] },
  { id: 'security', label: 'Security', color: '#a78bfa', icon: ShieldCheck, prefixes: ['policy', 'vault', 'lan', 'search'] },
  { id: 'agents', label: 'Agents', color: '#22c55e', icon: Bot, prefixes: ['agent'] },
  { id: 'workflows', label: 'Workflows', color: '#f59e0b', icon: Workflow, prefixes: ['workflow'] },
  { id: 'cloud', label: 'AI & cloud', color: '#f472b6', icon: Cloud, prefixes: ['cloud', 'connection'] },
  { id: 'knowledge', label: 'Knowledge', color: '#2dd4bf', icon: BookOpen, prefixes: ['knowledge', 'project', 'workspace'] },
]
const OTHER: Category = { id: 'other', label: 'Other', color: '#94a3b8', icon: ScrollText, prefixes: [] }

function categoryOf(event: string): Category {
  const head = event.split('.')[0]
  return CATEGORIES.find(c => c.prefixes.includes(head)) ?? OTHER
}

const s = (v: unknown) => v === undefined || v === null ? '' : v === 'local' ? 'this Mac' : String(v)
const agentName = (id: unknown) => {
  const t = s(id)
  return t ? t.charAt(0).toUpperCase() + t.slice(1) : 'An agent'
}

type Tone = 'ok' | 'warn' | 'bad' | 'info'

/** Plain-language sentence, tone and the icon to show for one event. */
function describe(e: AuditEvent): { text: string, tone: Tone, icon?: LucideIcon } {
  const d = e.details ?? {}
  switch (e.event) {
    case 'login.success': return { text: `${s(d.user)} signed in${d.ip ? ` from ${s(d.ip)}` : ''}`, tone: 'ok' }
    case 'login.failure': return { text: `Failed sign-in for “${s(d.user)}”${d.ip ? ` from ${s(d.ip)}` : ''}`, tone: 'bad', icon: ShieldAlert }
    case 'session.create': return { text: 'Browser on this Mac connected', tone: 'info' }
    case 'user.create': return { text: `User ${s(d.user)} created as ${s(d.role)}`, tone: 'ok', icon: Users }
    case 'user.update': return { text: `User ${s(d.user)} updated${Array.isArray(d.changed) && d.changed.length ? ` (${d.changed.join(', ')})` : ''}`, tone: 'info', icon: Users }
    case 'user.delete': return { text: `User ${s(d.user)} deleted`, tone: 'warn', icon: Users }
    case 'lan.update': return d.enabled
      ? { text: `LAN access turned on (port ${s(d.port)})`, tone: 'ok', icon: Wifi }
      : { text: 'LAN access turned off', tone: 'warn', icon: Wifi }
    case 'lan.certificate': return { text: 'LAN certificate renewed', tone: 'info', icon: Wifi }
    case 'policy.update': return { text: d.unchanged ? 'Privacy policies saved (no change)' : 'Privacy policies changed', tone: 'info' }
    case 'search.settings': return { text: d.unchanged ? 'Web search settings saved (no change)'
      : d.provider === 'duckduckgo' ? 'Web search set to DuckDuckGo only'
      : d.searxng_url ? `Web search now uses SearXNG at ${s(d.searxng_url)}` : 'Web search settings changed', tone: 'info', icon: Search }
    case 'vault.create': return { text: `Secret “${s(d.name)}” saved in the Keychain`, tone: 'ok', icon: KeyRound }
    case 'vault.rotate': return { text: `Secret “${s(d.name)}” replaced`, tone: 'info', icon: KeyRound }
    case 'vault.delete': return { text: `Secret “${s(d.name)}” removed`, tone: 'warn', icon: KeyRound }
    case 'cloud.chat': return { text: `Request sent to ${s(d.provider)}${d.model ? ` (${s(d.model)})` : ''}${d.agent ? ` by ${agentName(d.agent)}` : ''}`, tone: 'warn' }
    case 'connection.create': return { text: `Connection ${s(d.id)} added${d.host ? ` → ${s(d.host)}` : ''}`, tone: 'ok' }
    case 'connection.update': return { text: `Connection ${s(d.id)} updated${d.enabled === false ? ' (disabled)' : ''}`, tone: 'info' }
    case 'connection.delete': return { text: `Connection ${s(d.id)} removed`, tone: 'warn' }
    case 'agent.task': return { text: `${agentName(d.agent)} got a new task${d.by ? ` from ${s(d.by)}` : ''}`, tone: 'info' }
    case 'agent.tool': return d.ok === false
      ? { text: `${agentName(d.agent)} tried ${s(d.tool)}, it failed`, tone: 'bad' }
      : { text: `${agentName(d.agent)} used ${s(d.tool)}`, tone: 'ok' }
    case 'agent.approval_requested': return { text: `${agentName(d.agent)} asked for approval to use ${s(d.tool)}`, tone: 'warn' }
    case 'agent.approval': return d.decision === 'rejected'
      ? { text: `${s(d.tool)} rejected${d.by ? ` by ${s(d.by)}` : ''}`, tone: 'bad' }
      : { text: `${s(d.tool)} approved${d.by ? ` by ${s(d.by)}` : ''}`, tone: 'ok' }
    case 'agent.create': return { text: `Agent ${agentName(d.agent)} created`, tone: 'ok' }
    case 'agent.update': return { text: `Agent ${agentName(d.agent)} settings changed`, tone: 'info' }
    case 'agent.delete': return { text: `Agent ${agentName(d.agent)} deleted`, tone: 'warn' }
    case 'agent.memory_edit': return { text: `Memory of ${agentName(d.agent)} edited`, tone: 'info' }
    case 'workflow.create': return { text: `Workflow ${s(d.workflow)} created`, tone: 'ok' }
    case 'workflow.update': return { text: `Workflow ${s(d.workflow)} saved`, tone: 'info' }
    case 'workflow.delete': return { text: `Workflow ${s(d.workflow)} deleted`, tone: 'warn' }
    case 'workflow.run': return { text: `Workflow ${s(d.workflow)} started${d.by ? ` by ${s(d.by)}` : ''}`, tone: 'info' }
    case 'workflow.approval': return { text: `Workflow step ${d.decision === 'reject' ? 'rejected' : 'approved'}${d.by ? ` by ${s(d.by)}` : ''}`, tone: d.decision === 'reject' ? 'bad' : 'ok' }
    case 'knowledge.collection_create': return { text: `Knowledge collection ${s(d.collection)} created`, tone: 'ok' }
    case 'knowledge.collection_delete': return { text: `Knowledge collection ${s(d.collection)} deleted`, tone: 'warn' }
    case 'knowledge.index_folder': return { text: `Folder indexed into ${s(d.collection)}`, tone: 'info' }
    case 'knowledge.settings': return { text: `Embedding settings changed (${s(d.provider)})`, tone: 'info' }
    case 'project.create': return { text: `Project ${s(d.project)} created`, tone: 'ok', icon: FolderGit2 }
    case 'workspace.git_init': return { text: `Git started in workspace ${s(d.workspace)}`, tone: 'info', icon: FolderGit2 }
    case 'workspace.commit': return { text: `Changes committed in workspace ${s(d.workspace)}`, tone: 'ok', icon: FolderGit2 }
    case 'workspace.revert': return { text: `Changes reverted in workspace ${s(d.workspace)}`, tone: 'warn', icon: FolderGit2 }
    default: {
      const words = e.event.replace(/[._]/g, ' ')
      return { text: words.charAt(0).toUpperCase() + words.slice(1), tone: 'info' }
    }
  }
}

const TONE: Record<Tone, string> = { ok: '#22c55e', warn: '#f59e0b', bad: '#ef4444', info: '#64748b' }

function dayLabel(d: Date) {
  const today = new Date(); today.setHours(0, 0, 0, 0)
  const that = new Date(d); that.setHours(0, 0, 0, 0)
  const diff = Math.round((today.getTime() - that.getTime()) / 86400000)
  if (diff === 0) return 'Today'
  if (diff === 1) return 'Yesterday'
  return d.toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long' })
}

function ago(d: Date) {
  const sec = Math.round((Date.now() - d.getTime()) / 1000)
  if (sec < 60) return 'just now'
  if (sec < 3600) return `${Math.floor(sec / 60)} min ago`
  if (sec < 86400) return `${Math.floor(sec / 3600)} h ago`
  return ''
}

function Value({ v }: { v: unknown }) {
  if (typeof v === 'boolean') return <span className={v ? 'text-emerald-400' : 'text-red-400'}>{v ? 'yes' : 'no'}</span>
  if (Array.isArray(v)) return <span className="flex flex-wrap gap-1">{v.map((x, i) => <span key={i} className="rounded bg-slate-800 px-1.5 py-0.5">{String(x)}</span>)}</span>
  if (v && typeof v === 'object') return <Readable value={v}/>
  const t = String(v ?? '')
  return /^[0-9a-f]{10,}$/i.test(t) ? <span className="font-mono text-slate-400" title={t}>{t.slice(0, 8)}…</span> : <span>{t}</span>
}

const label = (k: string) => k.replace(/_/g, ' ').replace(/^./, c => c.toUpperCase())

function actorOf(d: Details) {
  return s(d.by) || s(d.user) || ''
}

export function AuditLog({ call, refreshKey }: { call: (path: string) => Promise<{ events: AuditEvent[] }>, refreshKey?: number }) {
  const [events, setEvents] = useState<AuditEvent[]>([])
  const [cat, setCat] = useState('all')
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState<Set<number>>(new Set())
  const [limit, setLimit] = useState(FIRST)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try { await ensureSession(); setEvents((await call('/security/audit?limit=1000')).events); setError('') }
    catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setLoading(false) }
  }, [call])

  useEffect(() => { void load() }, [load, refreshKey])
  usePoll(load, 20000)

  const rows = useMemo(() => events.map((e, i) => ({ e, i, c: categoryOf(e.event), d: describe(e), at: new Date(e.time) })), [events])
  const counts = useMemo(() => {
    const m: Record<string, number> = { all: rows.length }
    for (const r of rows) m[r.c.id] = (m[r.c.id] ?? 0) + 1
    return m
  }, [rows])
  const q = query.trim().toLowerCase()
  const shown = rows.filter(r => (cat === 'all' || r.c.id === cat)
    && (!q || r.d.text.toLowerCase().includes(q) || r.e.event.includes(q) || JSON.stringify(r.e.details ?? {}).toLowerCase().includes(q)))

  const dayAgo = Date.now() - 86400000
  const last24 = rows.filter(r => r.at.getTime() > dayAgo)
  const stats = [
    { label: 'Events in 24 h', value: last24.length, color: 'var(--color-slate-200)' },
    { label: 'Sign-ins', value: last24.filter(r => r.e.event === 'login.success').length, color: '#38bdf8' },
    { label: 'Failed sign-ins', value: last24.filter(r => r.e.event === 'login.failure').length, color: '#ef4444' },
    { label: 'Approvals', value: last24.filter(r => r.e.event === 'agent.approval' || r.e.event === 'workflow.approval').length, color: '#22c55e' },
    { label: 'Cloud requests', value: last24.filter(r => r.e.event === 'cloud.chat').length, color: '#f472b6' },
  ]

  type Row = (typeof shown)[number] & { repeat: number }
  const groups: { day: string, items: Row[] }[] = []
  const lines: (Row & { day: string })[] = []
  for (const r of shown) {
    const day = dayLabel(r.at)
    const prev = lines.at(-1)
    // Collapse runs of the same event (e.g. many page loads) into one row.
    if (prev && prev.day === day && prev.e.event === r.e.event && prev.d.text === r.d.text && !prev.e.event.startsWith('agent.')) prev.repeat++
    else lines.push({ ...r, repeat: 1, day })
  }
  for (const r of lines.slice(0, limit)) {
    if (groups.at(-1)?.day !== r.day) groups.push({ day: r.day, items: [] })
    groups.at(-1)!.items.push(r)
  }

  function toggle(i: number) {
    setOpen(prev => { const n = new Set(prev); if (n.has(i)) n.delete(i); else n.add(i); return n })
  }

  return <section className="os-panel p-5 text-sm">
    <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 className="flex items-center gap-2 font-semibold"><ScrollText size={17}/> Audit log</h2>
        <p className="text-xs text-slate-400">Everything security-relevant that happened, in plain language. Content of chats and files is never logged.</p>
      </div>
      <div className="flex items-center gap-2">
        <label className="relative">
          <Search size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-500"/>
          <input className="os-field w-56" style={{ paddingLeft: 30 }} placeholder="Search events" value={query} onChange={e => setQuery(e.target.value)}/>
        </label>
        <button className="os-action" onClick={() => void load()} aria-label="Refresh"><RefreshCw size={14} className={loading ? 'animate-spin' : ''}/></button>
      </div>
    </div>

    <div className="mb-4 grid grid-cols-2 gap-2 sm:grid-cols-5">
      {stats.map(x => <div key={x.label} className="rounded-lg border border-slate-800 bg-slate-950/40 px-3 py-2">
        <div className="text-[11px] uppercase tracking-wide text-slate-500">{x.label}</div>
        <div className="text-xl font-semibold" style={{ color: x.value ? x.color : 'var(--color-slate-600)' }}>{x.value}</div>
      </div>)}
    </div>

    <div className="mb-4 flex flex-wrap gap-1.5">
      {[{ id: 'all', label: 'All', color: 'var(--color-slate-200)' }, ...CATEGORIES, OTHER].filter(c => c.id === 'all' || counts[c.id]).map(c =>
        <button key={c.id} onClick={() => setCat(c.id)}
          className="rounded-full border px-3 py-1 text-xs transition"
          style={cat === c.id
            ? { borderColor: c.color, background: `color-mix(in srgb, ${c.color} 13%, transparent)`, color: c.color }
            : { borderColor: 'var(--color-slate-800)', color: 'var(--color-slate-400)' }}>
          {c.label} <span className="opacity-60">{counts[c.id] ?? 0}</span>
        </button>)}
    </div>

    {error && <div className="mb-3 text-xs text-red-400">{error}</div>}
    {shown.length === 0 && <div className="py-8 text-center text-slate-500">No matching events.</div>}

    <div className="space-y-5">
      {groups.map(g => <div key={g.day}>
        <div className="mb-2 text-xs font-medium uppercase tracking-wide text-slate-500">{g.day}</div>
        <ol className="relative ml-3 border-l border-slate-800">
          {g.items.map(({ e, i, c, d, at, repeat }) => {
            const Icon = d.icon ?? c.icon
            const isOpen = open.has(i)
            const det = e.details ?? {}
            const actor = actorOf(det)
            return <li key={i} className="group relative pb-1 pl-6">
              <span className="absolute -left-[13px] top-1.5 flex h-6 w-6 items-center justify-center rounded-full border"
                style={{ borderColor: c.color + '66', background: '#0b1220', color: c.color }}>
                <Icon size={12}/>
              </span>
              <button className="flex w-full items-start gap-3 rounded-md px-2 py-1.5 text-left hover:bg-slate-800/40" onClick={() => toggle(i)}>
                <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full" style={{ background: TONE[d.tone] }}/>
                <span className="min-w-0 flex-1">
                  <span className="block text-slate-100">{d.text}{repeat > 1 && <span className="ml-2 rounded-full bg-slate-800 px-2 py-px text-[11px] text-slate-400">×{repeat}</span>}</span>
                  <span className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
                    <span>{at.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}</span>
                    {ago(at) && <span>· {ago(at)}</span>}
                    <span className="rounded px-1.5 py-px" style={{ background: c.color + '1a', color: c.color }}>{c.label}</span>
                    {actor && <span className="rounded bg-slate-800 px-1.5 py-px text-slate-300">{actor}</span>}
                  </span>
                </span>
                {Object.keys(det).length > 0 && (isOpen ? <ChevronDown size={14} className="mt-1 text-slate-500"/> : <ChevronRight size={14} className="mt-1 text-slate-600 opacity-0 group-hover:opacity-100"/>)}
              </button>
              {isOpen && <dl className="mb-2 ml-7 mr-2 grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 rounded-md border border-slate-800 bg-slate-950/50 p-3 text-xs">
                <dt className="text-slate-500">Event</dt><dd className="font-mono text-slate-400">{e.event}</dd>
                <dt className="text-slate-500">Time</dt><dd className="text-slate-300">{at.toLocaleString()}</dd>
                {Object.entries(det).map(([k, v]) => <div key={k} className="contents">
                  <dt className="text-slate-500">{label(k)}</dt><dd className="text-slate-200"><Value v={v}/></dd>
                </div>)}
              </dl>}
            </li>
          })}
        </ol>
      </div>)}
    </div>

    <MoreButtons total={lines.length} shown={Math.min(limit, lines.length)} onChange={setLimit}/>
  </section>
}
