// 172: Tools - the tool library (grouped, with what each tool may do and which
// agents use it), the drafts agents wrote for you, methods and the Linux sandbox.
// Agents are built on the Agents page (templates or blank); skills live in
// Marketplace > Skills.
import { useCallback, useEffect, useState } from 'react'
import {
  Bot, CheckCircle2, Puzzle, Copy, Library, Mail, MessageCircle,
  Search, ShieldAlert, Trash2, Wand2, Wrench, Timer, Activity, AlertTriangle,
} from 'lucide-react'
import { call, useError } from '../lib/api'
import { ConfirmButton, ErrorLine, Pill, Section, Segmented, Stat } from '../components/ui'
import { askInHub, go, openMarketplaceTab, takePendingToolsTab } from '../lib/nav'
import { MethodsTab } from '../components/MethodsTab'
import { MacRecordings } from '../components/MacRecordings'
import { SandboxTab } from '../components/SandboxTab'
import { More } from '../components/More'

type Usage = { uses: number, errors: number, avg_seconds: number | null, max_seconds: number | null, last_used: string, agents: string[] }
type Tool = { name: string, label: string, summary: string, description: string, risk: string, risk_label: string, category: string, asks_first: boolean, used_by: string[], params: Record<string, string>,
  usage: Usage | null, timeout: number, default_timeout: number, timeout_custom: boolean }
type Draft = { id: string, kind: 'email' | 'post', created_at: string, agent_id: string, status: string, to?: string, subject?: string, body?: string, platform?: string, text?: string }


export function ToolsPage() {
  type Tab = 'library' | 'drafts' | 'methods' | 'sandbox'
  const [tab, setTab] = useState<Tab>(() => (takePendingToolsTab() as Tab | null) ?? 'library')
  const [skills, setSkills] = useState<{ total: number, added: string[] } | null>(null)
  useEffect(() => {
    const on = () => { const t = takePendingToolsTab(); if (t) setTab(t as Tab) }
    window.addEventListener('laios:tools-tab', on)
    return () => window.removeEventListener('laios:tools-tab', on)
  }, [])
  const [tools, setTools] = useState<Tool[]>([])
  const [groups, setGroups] = useState<string[]>([])
  const [drafts, setDrafts] = useState<Draft[]>([])
  const { error, run } = useError()

  const load = useCallback(() => run(async () => {
    const t = await call('/agents/tools')
    setTools(t.tools); setGroups(t.categories)
    setDrafts((await call('/agents/drafts')).drafts)
    const m = await call('/marketplace').catch(() => null)
    if (m) {
      const sk = (m.packages as { kind?: string, name: string, installed?: string | null, error?: string }[]).filter(p => p.kind === 'skill' && !p.error)
      setSkills({ total: sk.length, added: sk.filter(p => p.installed).map(p => p.name) })
    }
  }), [run])
  useEffect(() => { void load() }, [load])

  const ready = drafts.filter(d => d.status === 'ready').length
  return <div className="space-y-5">
    <ErrorLine error={error}/>
    <Segmented value={tab} onChange={setTab} options={[
      { value: 'library', label: `Tool library (${tools.length})` },
      { value: 'drafts', label: `Drafts${ready ? ` (${ready} new)` : ''}` },
      { value: 'methods', label: 'Methods' },
      { value: 'sandbox', label: 'Linux sandbox' },
    ]}/>
    {tab === 'library' && skills && <div className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-800 p-3 text-sm">
      <Puzzle size={16} className="text-amber-300"/>
      <span className="flex-1 text-slate-300">
        Skills are in the Marketplace: {skills.added.length ? `${skills.added.length} added (${skills.added.slice(0, 3).join(', ')}${skills.added.length > 3 ? '…' : ''})` : 'none added yet'}, {skills.total} available.
        New agents are made on the Agents page, from a ready-made template or from blank.</span>
      <button className="os-action" onClick={() => openMarketplaceTab('skill')}><Puzzle size={14}/> Skills</button>
      <button className="os-action" onClick={() => go('Agents')}><Bot size={14}/> Agents</button>
    </div>}
    {tab === 'library' && <LibraryTab tools={tools} groups={groups} reload={() => void load()}/>}
    {tab === 'drafts' && <DraftsTab drafts={drafts} reload={() => void load()}/>}
    {tab === 'methods' && <div className="space-y-5"><MacRecordings/><MethodsTab/></div>}
    {tab === 'sandbox' && <SandboxTab/>}
  </div>
}

// ---- library ---------------------------------------------------------------------

function ago(iso: string) {
  const sec = (Date.now() - new Date(iso).getTime()) / 1000
  return sec < 60 ? 'just now' : sec < 3600 ? `${Math.round(sec / 60)} min ago` : sec < 86400 ? `${Math.round(sec / 3600)} h ago` : `${Math.round(sec / 86400)} d ago`
}
const secs = (n: number | null) => n == null ? '—' : n < 1 ? `${Math.round(n * 1000)} ms` : `${n.toFixed(n < 10 ? 1 : 0)} s`

function TimeLimit({ t, reload }: { t: Tool, reload: () => void }) {
  const [edit, setEdit] = useState<string | null>(null)
  const { error, run } = useError()
  const save = (v: number | null) => run(async () => {
    await call(`/agents/tools/${t.name}/settings`, { method: 'PUT', body: JSON.stringify({ timeout: v }) })
    setEdit(null); reload()
  })
  if (edit === null) return <button className="flex items-center gap-1 text-[11px] text-slate-400 hover:text-indigo-300" onClick={() => setEdit(String(t.timeout))}
    title="How long one call may take before it is stopped">
    <Timer size={11}/> limit {t.timeout} s{t.timeout_custom ? ' (yours)' : ''}</button>
  return <span className="flex flex-wrap items-center gap-1 text-[11px]">
    <Timer size={11} className="text-slate-400"/>
    <input className="os-field w-16 py-0.5 text-[11px]" type="number" min={5} max={1800} value={edit} onChange={e => setEdit(e.target.value)} autoFocus/> s
    <button className="rounded bg-white/10 px-1.5 py-0.5 hover:bg-white/20" onClick={() => void save(Math.max(5, Math.min(1800, Number(edit) || t.default_timeout)))}>Save</button>
    {t.timeout_custom && <button className="px-1 text-slate-400 hover:text-white" onClick={() => void save(null)}>Default ({t.default_timeout} s)</button>}
    <button className="px-1 text-slate-500 hover:text-white" onClick={() => setEdit(null)}>Cancel</button>
    {error && <span className="text-rose-300">{error}</span>}
  </span>
}

function UsageLine({ t }: { t: Tool }) {
  const [errs, setErrs] = useState<{ at: string, text: string }[] | null>(null)
  const u = t.usage
  if (!u) return <div className="mt-2 text-[11px] text-slate-600">Not used in the last 30 days</div>
  const rate = u.uses ? Math.round(100 * u.errors / u.uses) : 0
  return <div className="mt-2 space-y-1 text-[11px]">
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-slate-400">
      <span className="flex items-center gap-1"><Activity size={11}/> {u.uses} call{u.uses === 1 ? '' : 's'}</span>
      {u.errors > 0
        ? <button className={`flex items-center gap-1 ${rate >= 30 ? 'text-rose-300' : 'text-amber-300'} hover:underline`}
          onClick={() => void (errs ? setErrs(null) : call(`/agents/tools/${t.name}/errors`).then(r => setErrs(r.errors)))}>
          <AlertTriangle size={11}/> {u.errors} failed ({rate}%)</button>
        : <span className="flex items-center gap-1 text-emerald-400"><CheckCircle2 size={11}/> no errors</span>}
      <span>avg {secs(u.avg_seconds)} · slowest {secs(u.max_seconds)}</span>
      <span>last {ago(u.last_used)}</span>
    </div>
    {errs && <div className="space-y-1 rounded bg-black/30 p-2 font-mono text-[10.5px] text-rose-200/80">
      <More items={errs}>{(e, i) => <div key={i} className="line-clamp-2" title={e.text}>{ago(e.at)}: {e.text.replace(/^Error: /, '')}</div>}</More></div>}
  </div>
}

function LibraryTab({ tools, groups, reload }: { tools: Tool[], groups: string[], reload: () => void }) {
  const [q, setQ] = useState('')
  const [group, setGroup] = useState('all')
  const [sort, setSort] = useState<'group' | 'used'>('group')
  const shown = tools.filter(t => (group === 'all' || t.category === group)
    && (`${t.label} ${t.name} ${t.summary} ${t.category}`.toLowerCase().includes(q.toLowerCase())))
  const calls = tools.reduce((n, t) => n + (t.usage?.uses ?? 0), 0)
  const failed = tools.reduce((n, t) => n + (t.usage?.errors ?? 0), 0)
  const slowest = [...tools].filter(t => t.usage?.avg_seconds != null).sort((a, b) => (b.usage!.avg_seconds ?? 0) - (a.usage!.avg_seconds ?? 0))[0]
  const top = [...tools].filter(t => t.usage).sort((a, b) => b.usage!.uses - a.usage!.uses)[0]
  const card = (t: Tool) => <div key={t.name} className="os-node p-3">
    <div className="flex items-center gap-2">
      <Wrench size={14} className="text-indigo-300"/>
      <span className="font-medium">{t.label}</span>
      <span className="font-mono text-[10.5px] text-slate-500">{t.name}</span>
      <span className="flex-1"/>
      {t.risk === 'draft' ? <Pill tone="violet">waits for your OK</Pill> : t.asks_first ? <Pill tone="warn"><ShieldAlert size={10}/> asks first</Pill> : <Pill tone="ok">no approval needed</Pill>}
    </div>
    <p className="mt-1.5 text-xs text-slate-400">{t.summary}</p>
    <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500"><span>{t.risk_label}</span><TimeLimit t={t} reload={reload}/></div>
    {Object.keys(t.params).length > 0 && <div className="mt-1 flex flex-wrap gap-1">{Object.keys(t.params).map(p => <span key={p} className="rounded bg-slate-800/60 px-1.5 py-0.5 font-mono text-[10px] text-slate-400" title={t.params[p]}>{p}</span>)}</div>}
    <UsageLine t={t}/>
    <div className="mt-1 text-[11px] text-slate-500">{t.used_by.length ? `Agents with this tool: ${t.used_by.join(', ')}` : 'Not given to any agent yet'}</div>
  </div>
  return <Section icon={<Library size={16}/>} title="Tool library"
    subtitle="Everything an agent can do, how often it was used in the last 30 days, how often it failed and how long it may run. Tools that change something wait for your OK in Approvals, depending on the agent's approval setting; drafts always do."
    right={<div className="os-search w-64"><Search size={15}/><input value={q} onChange={e => setQ(e.target.value)} placeholder="Find a tool…"/></div>}>
    <div className="mb-4 grid grid-cols-2 gap-3 lg:grid-cols-4">
      <Stat label="Tool calls (30 days)" value={calls}/>
      <Stat label="Failed" value={calls ? `${failed} (${Math.round(100 * failed / calls)}%)` : '0'} tone={calls && failed / calls >= 0.2 ? 'warn' : undefined}/>
      <Stat label="Most used" value={top ? top.label : '—'} hint={top ? `${top.usage!.uses} calls` : undefined}/>
      <Stat label="Slowest on average" value={slowest ? slowest.label : '—'} hint={slowest ? secs(slowest.usage!.avg_seconds) : undefined}/>
    </div>
    <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
      <div className="flex flex-wrap gap-1">
        <button className={`os-chip ${group === 'all' ? 'os-chip-on' : ''}`} onClick={() => setGroup('all')}>All ({tools.length})</button>
        {groups.map(g => <button key={g} className={`os-chip ${group === g ? 'os-chip-on' : ''}`} onClick={() => setGroup(g)}>
          {g} ({tools.filter(t => t.category === g).length})</button>)}
      </div>
      <Segmented value={sort} onChange={setSort} options={[{ value: 'group', label: 'By group' }, { value: 'used', label: 'Most used' }]}/>
    </div>
    {sort === 'used'
      ? <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3"><More key={group} first={6} items={[...shown].sort((a, b) => (b.usage?.uses ?? 0) - (a.usage?.uses ?? 0))}>{card}</More></div>
      : groups.filter(g => shown.some(t => t.category === g)).map(g => <div key={g} className="mb-5">
        <div className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-slate-500">{g}</div>
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3"><More key={group} first={group === 'all' ? 3 : 6} items={shown.filter(t => t.category === g)}>{card}</More></div>
      </div>)}
    {shown.length === 0 && <p className="text-xs text-slate-500">No tool matches.</p>}
  </Section>
}

// ---- drafts ---------------------------------------------------------------------

function DraftsTab({ drafts, reload }: { drafts: Draft[], reload: () => void }) {
  const [copied, setCopied] = useState('')
  const { error, run } = useError()
  const copy = (d: Draft) => {
    const t = d.kind === 'email' ? `${d.subject ? `Subject: ${d.subject}\n\n` : ''}${d.body ?? ''}` : d.text ?? ''
    void navigator.clipboard.writeText(t).then(() => { setCopied(d.id); window.setTimeout(() => setCopied(''), 2000) })
  }
  const mailto = (d: Draft) => `mailto:${encodeURIComponent(d.to && d.to.includes('@') ? d.to : '')}?subject=${encodeURIComponent(d.subject ?? '')}&body=${encodeURIComponent(d.body ?? '')}`
  const mark = (d: Draft, status: string) => void run(async () => { await call(`/agents/drafts/${d.id}`, { method: 'POST', body: JSON.stringify({ status }) }); reload() })
  const remove = (d: Draft) => void run(async () => { await call(`/agents/drafts/${d.id}`, { method: 'DELETE' }); reload() })

  return <Section icon={<Mail size={16}/>} title="Drafts written for you"
    subtitle="Emails and posts that agents prepared and you approved. Nothing here was sent: copy it, or open an email in Mail and send it yourself.">
    <ErrorLine error={error}/>
    {drafts.length === 0 && <div className="flex flex-col items-center gap-2 py-8 text-center text-xs text-slate-500">
      <Mail size={26}/>No drafts yet. Try the Hub: “Draft an email to my landlord about the broken heating”.
      <button className="os-action mt-2" onClick={() => askInHub({ text: 'Draft an email to my landlord about the broken heating, friendly but firm.', mode: 'agent', agent: 'writer' })}>
        <Wand2 size={14}/> Try it</button>
    </div>}
    <div className="grid gap-3 xl:grid-cols-2"><More first={6} items={drafts}>{d => <div key={d.id} className={`os-node p-3 ${d.status === 'ready' ? '' : 'opacity-70'}`}>
      <div className="flex flex-wrap items-center gap-2 text-xs">
        {d.kind === 'email' ? <Mail size={14} className="text-violet-300"/> : <MessageCircle size={14} className="text-violet-300"/>}
        <span className="font-semibold">{d.kind === 'email' ? (d.subject || 'Email without subject') : `${d.platform === 'x' ? 'X' : (d.platform ?? 'other').replace(/^./, c => c.toUpperCase())} post`}</span>
        {d.kind === 'email' && d.to && <span className="text-slate-400">to {d.to}</span>}
        <span className="flex-1"/>
        <Pill tone={d.status === 'ready' ? 'violet' : 'off'}>{d.status === 'ready' ? 'Ready' : d.status === 'used' ? 'Sent by you' : 'Archived'}</Pill>
      </div>
      <pre className="mt-2 max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-slate-950/50 p-2.5 font-sans text-xs leading-relaxed text-slate-300">{d.kind === 'email' ? d.body : d.text}</pre>
      <div className="mt-1 text-[10.5px] text-slate-500">by {d.agent_id} · {new Date(d.created_at).toLocaleString()}</div>
      <div className="mt-2 flex flex-wrap gap-2">
        <button className="os-action" onClick={() => copy(d)}><Copy size={13}/> {copied === d.id ? 'Copied' : 'Copy'}</button>
        {d.kind === 'email' && <a className="os-action" href={mailto(d)}><Mail size={13}/> Open in Mail</a>}
        {d.status === 'ready' && <button className="os-action" onClick={() => mark(d, 'used')}><CheckCircle2 size={13}/> I sent it</button>}
        <ConfirmButton question="Delete this draft?" danger onConfirm={() => remove(d)}><Trash2 size={13}/> Delete</ConfirmButton>
      </div>
    </div>}</More></div>
  </Section>
}
