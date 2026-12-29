// Marketplace: one place for apps (MCP catalog + built-in integrations, see
// AppCatalog.tsx) and for 170G-J packages with the ready-made agents and skills
// (marketplace/library/*.json) that are added with one click, plus signed
// packages (agents, workflows, skills, bundles) with their safety checks.
import { useEffect, useState } from 'react'
import {
  AlertTriangle, BadgeCheck, Blocks, Bot, Check, CheckCircle2, ChevronDown, ChevronRight, Cloud, Cpu, Download, FileUp,
  KeyRound, Package, Play, Plus, Puzzle, Save, Search, ShieldAlert, ShieldCheck, Trash2, Workflow, X,
} from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { askInHub, go, openMarketplaceTab, takePendingMarketTab } from '../lib/nav'
import { AppCatalogPage } from './AppCatalog'
import { LIBRARY_ICONS } from '../lib/libraryIcons'
import { ConfirmButton, ErrorLine, Pill, Section, Segmented } from '../components/ui'
import { More } from '../components/More'

type Created = { agents?: Record<string, string>, workflows?: Record<string, string>, skills?: Record<string, string[]> }
type Pkg = {
  id: string, name: string, version?: string, kind?: 'agent' | 'workflow' | 'skill' | 'bundle', publisher?: string, description?: string,
  category?: string, tags?: string[], source?: string, trust?: 'builtin' | 'verified' | 'unsigned', sha256?: string,
  checks?: { check: string, ok: boolean }[], permissions?: string[], warnings?: string[], error?: string,
  counts?: { agents: number, workflows: number, skills: number }, installed?: string | null, update?: boolean,
  library?: boolean, icon?: string, examples?: string[], model?: 'local' | 'strong', suggested_agents?: string[], created?: Created | null,
  contents?: { agents: { name: string, role: string, tools: string[], instructions?: string }[], workflows: { name: string, description: string, steps: number }[],
    skills: { id: string, name: string, description: string, tools: string[], instructions?: string }[] },
}
type KeyRow = { key_id: string, public: string, name?: string, builtin?: boolean }
type AgentRow = { id: string, name: string }

const KIND_ICON = { agent: Bot, workflow: Workflow, skill: Puzzle, bundle: Package }
const KIND_PLURAL: Record<string, string> = { agent: 'agents', skill: 'skills', workflow: 'workflows', bundle: 'bundles', installed: 'what you added' }
const KIND_LABEL = { agent: 'Agent', workflow: 'Workflow', skill: 'Skill', bundle: 'Bundle' }
const MODEL_HINT = {
  local: { icon: Cpu, label: 'Runs well on a local model', short: 'local model OK' },
  strong: { icon: Cloud, label: 'Best with a strong model, for example Claude Code or Codex. You can switch its engine on the Agents page.', short: 'best with a strong model' },
}

function TrustBadge({ trust }: { trust?: Pkg['trust'] }) {
  if (trust === 'builtin') return <Pill tone="ok" title="Ships with Mac Local AI OS"><ShieldCheck size={10}/>Built-in</Pill>
  if (trust === 'verified') return <Pill tone="violet" title="Signed by a publisher you trust"><BadgeCheck size={10}/>Verified</Pill>
  return <Pill tone="warn" title="No trusted signature"><ShieldAlert size={10}/>Unsigned</Pill>
}

const iconOf = (p: Pkg) => LIBRARY_ICONS[p.icon ?? ''] ?? KIND_ICON[p.kind ?? 'bundle']
const agentIdOf = (p: Pkg) => Object.values(p.created?.agents ?? {})[0]
const prettyTool = (labels: Record<string, string>, t: string) => labels[t] ?? t.replace(/_/g, ' ').replace(/^./, c => c.toUpperCase())

/** Old pages (App Integrations, App Catalog) open the Marketplace on the right tab. */
export function MarketplaceRedirect({ tab }: { tab: string }) {
  useEffect(() => { openMarketplaceTab(tab) }, [tab])
  return null
}

/** A renamed page opens its new name. */
export function PageRedirect({ to }: { to: string }) {
  useEffect(() => { go(to) }, [to])
  return null
}

export function MarketplacePage() {
  const [pkgs, setPkgs] = useState<Pkg[]>([])
  const [keys, setKeys] = useState<KeyRow[]>([])
  const [agents, setAgents] = useState<AgentRow[]>([])
  const [labels, setLabels] = useState<Record<string, string>>({})
  const [open, setOpen] = useState<string | null>(null)
  const [kind, setKind] = useState<string>(() => takePendingMarketTab() ?? 'apps')
  useEffect(() => {
    const on = () => { const t = takePendingMarketTab(); if (t) { setKind(t); setCat('all') } }
    window.addEventListener('laios:market-tab', on)
    return () => window.removeEventListener('laios:market-tab', on)
  }, [])
  const [cat, setCat] = useState<string>('all')
  const [q, setQ] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const { error, run } = useError()
  const load = () => run(async () => {
    const [m, a, t] = await Promise.all([call('/marketplace'), call('/agents'), call('/agents/tools').catch(() => ({ tools: [] }))])
    setPkgs(m.packages); setKeys(m.keys); setAgents(a.agents.map((x: AgentRow) => ({ id: x.id, name: x.name })))
    setLabels(Object.fromEntries((t.tools ?? []).map((x: { name: string, label: string }) => [x.name, x.label])))
  })
  usePoll(load, 60000)
  const byKind = pkgs.filter(p => p.kind === kind || (kind === 'installed' && p.installed))
  const allCats = [...new Set(byKind.map(p => p.category ?? 'General'))].sort()
  const shown = byKind.filter(p => (cat === 'all' || (p.category ?? 'General') === cat)
    && (!q || `${p.name} ${p.description} ${p.category} ${(p.tags ?? []).join(' ')} ${(p.examples ?? []).join(' ')}`.toLowerCase().includes(q.toLowerCase())))
  const cats = [...new Set(shown.map(p => p.category ?? 'General'))].sort()
  const current = pkgs.find(p => p.id === open)
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(null) }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])
  const count = (k: string) => pkgs.filter(p => p.kind === k && !p.error).length
  const installedCount = pkgs.filter(p => p.installed).length

  // one click: agents are created, skills go into the agents they are made for
  const quickAdd = (p: Pkg) => run(async () => {
    setBusy(p.id)
    try { await call(`/marketplace/${p.id}/install`, { method: 'POST', body: JSON.stringify({}) }); await load() } finally { setBusy(null) }
  })

  const importFile = (file: File) => run(async () => {
    if (file.size > 512000) throw new Error('File is too large for a package')
    let doc: unknown
    try { doc = JSON.parse(await file.text()) } catch { throw new Error('This file is not a Mac Local AI OS package (.laios.json)') }
    const r = await call('/marketplace/import', { method: 'POST', body: JSON.stringify(doc) })
    await load(); setOpen(r.id)
  })

  return <div className="space-y-5">
    <Section icon={<Blocks size={17}/>} title="Marketplace"
      subtitle={`Everything you can add in one place: apps your agents can use, ${count('agent')} ready-made agents and ${count('skill')} skills, each with a description, instructions, tools and example tasks. Packages from other publishers are checked before installing: checksum, signature, and a list of what they will be allowed to do.`}
      right={<label className="os-action cursor-pointer"><FileUp size={14}/> Import package
        <input type="file" accept=".json,application/json" className="hidden" onChange={e => { const f = e.target.files?.[0]; if (f) void importFile(f); e.target.value = '' }}/></label>}>
      <ErrorLine error={error}/>
      <div className="flex flex-wrap items-center gap-3">
        <Segmented value={kind} onChange={v => { setKind(v); setCat('all') }} options={[{ value: 'apps', label: 'Apps' }, { value: 'agent', label: `Agents (${count('agent')})` },
          { value: 'skill', label: `Skills (${count('skill')})` }, { value: 'workflow', label: 'Workflows' }, { value: 'bundle', label: 'Bundles' },
          { value: 'installed', label: `Installed${installedCount ? ` (${installedCount})` : ''}` }]}/>
        {kind !== 'apps' && <div className="relative ml-auto"><Search size={13} className="absolute left-2.5 top-2.5 text-slate-500"/>
          <input className="os-field w-56 text-xs" style={{ paddingLeft: 30 }} placeholder={`Search ${KIND_PLURAL[kind] ?? 'packages'}`} value={q} onChange={e => setQ(e.target.value)}/></div>}
      </div>
      {kind !== 'apps' && <div className="mt-4">
        {allCats.length > 1 && <div className="mb-4 flex flex-wrap gap-1.5">
          {['all', ...allCats].map(c => <button key={c} onClick={() => setCat(c)}
            className={`rounded-full border px-2.5 py-1 text-xs ${cat === c ? 'border-cyan-600 bg-cyan-500/20 text-cyan-100' : 'border-slate-700 text-slate-400 hover:text-slate-200'}`}>
            {c === 'all' ? 'All categories' : c}</button>)}
        </div>}
        {!shown.length && <p className="py-8 text-center text-xs text-slate-500">{kind === 'installed' ? 'No agents, skills or workflows added yet. Apps you connected are listed below.' : 'Nothing matches.'}</p>}
        {cats.map(c => <div key={c} className="mb-5">
          <div className="mb-2 text-[11px] font-semibold uppercase tracking-widest text-slate-500">{c}</div>
          <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
            <More key={kind + cat} first={cat === 'all' && cats.length > 1 ? 3 : 6} items={shown.filter(p => (p.category ?? 'General') === c)}>{p => <PkgCard key={p.id} p={p} active={p.id === open} busy={busy === p.id}
              onOpen={() => setOpen(p.id === open ? null : p.id)} onAdd={() => quickAdd(p)}/>}</More>
          </div>
        </div>)}
      </div>}
    </Section>
    {current && <div className="fixed inset-0 z-40 overflow-y-auto bg-slate-950/75 p-2 backdrop-blur-sm sm:p-6" onClick={() => setOpen(null)}>
      <div className="mx-auto max-w-5xl" onClick={e => e.stopPropagation()}>
        <PkgDetail key={current.id + (current.installed ?? '')} p={current} agents={agents} labels={labels} onClose={() => setOpen(null)} onChanged={load}/>
      </div>
    </div>}
    {kind === 'apps' && <AppCatalogPage key="apps"/>}
    {kind === 'installed' && <AppCatalogPage key="installed" initialCat="Installed"/>}
    {kind !== 'apps' && <KeysPanel keys={keys} onChanged={load}/>}
  </div>
}

function PkgCard({ p, active, busy, onOpen, onAdd }: { p: Pkg, active: boolean, busy: boolean, onOpen: () => void, onAdd: () => void }) {
  if (p.error) return <div className="rounded-xl border border-rose-900 bg-rose-950/20 p-3 text-xs">
    <div className="font-medium text-rose-200">{p.name}</div><div className="mt-1 text-rose-300">Cannot be used: {p.error}</div></div>
  const Icon = iconOf(p)
  const role = p.contents?.agents[0]?.role
  // one click only where nothing needs a choice or a trust confirmation
  const canQuickAdd = !p.installed && p.trust !== 'unsigned' && (p.kind === 'agent' || p.kind === 'skill')
  return <div onClick={onOpen} role="button" tabIndex={0} onKeyDown={e => { if (e.key === 'Enter') onOpen() }}
    className={`flex cursor-pointer flex-col rounded-xl border p-4 text-left transition hover:border-cyan-700 ${active ? 'border-cyan-600 bg-cyan-950/20' : 'border-slate-800 bg-slate-950/40'}`}>
    <div className="flex items-start gap-3">
      <div className="rounded-lg bg-slate-800 p-2 text-cyan-300"><Icon size={18}/></div>
      <div className="min-w-0 flex-1">
        <div className="truncate font-semibold text-slate-100">{p.name}</div>
        <div className="truncate text-[11px] text-slate-500">{KIND_LABEL[p.kind ?? 'bundle']}{role ? ` · ${role}` : p.library ? '' : ` · v${p.version} · ${p.publisher}`}</div>
      </div>
      {!p.library && <TrustBadge trust={p.trust}/>}
    </div>
    <p className="mt-2 line-clamp-2 text-xs text-slate-400">{p.description}</p>
    <div className="mt-auto flex flex-wrap items-center gap-1.5 pt-3">
      {p.installed ? (p.update ? <Pill tone="info"><Download size={10}/>update to {p.version}</Pill> : <Pill tone="ok"><Check size={10}/>added</Pill>) : null}
      {p.kind === 'agent' && p.model && <span className="text-[10px] text-slate-500" title={MODEL_HINT[p.model].label}>{MODEL_HINT[p.model].short}</span>}
      {!p.library && (p.permissions?.length ?? 0) > 0 && <Pill tone="off"><KeyRound size={10}/>{p.permissions!.length} permission{p.permissions!.length > 1 ? 's' : ''}</Pill>}
      {canQuickAdd && <button className="os-action ml-auto !py-1 text-xs" disabled={busy} onClick={e => { e.stopPropagation(); onAdd() }}>
        <Plus size={13}/> {busy ? 'Adding…' : 'Add'}</button>}
    </div>
  </div>
}

function PkgDetail({ p, agents, labels, onClose, onChanged }: { p: Pkg, agents: AgentRow[], labels: Record<string, string>, onClose: () => void, onChanged: () => Promise<void> }) {
  const c = p.contents!
  const hasSkills = c.skills.length > 0
  const applied = Object.values(p.created?.skills ?? {})[0]
  const suggested = (p.suggested_agents ?? []).filter(a => agents.some(x => x.id === a))
  const [targets, setTargets] = useState<string[]>(applied ?? suggested)
  const [trustIt, setTrustIt] = useState(false)
  const [done, setDone] = useState('')
  const [showText, setShowText] = useState(false)
  const { error, run } = useError()
  const needsTrust = p.trust === 'unsigned'
  const agentId = agentIdOf(p)
  const nameOf = (id: string) => agents.find(a => a.id === id)?.name ?? id
  const install = () => run(async () => {
    await call(`/marketplace/${p.id}/install`, { method: 'POST', body: JSON.stringify({ skill_agents: hasSkills ? targets : undefined, allow_unsigned: trustIt }) })
    setDone(p.installed ? 'Saved.' : 'Added.' + (c.workflows.length ? ' Workflows are switched off until you enable them in Automations > Workflows.' : ''))
    await onChanged()
  })
  const uninstall = () => run(async () => { await call(`/marketplace/${p.id}/uninstall`, { method: 'POST' }); setDone('Removed.'); await onChanged() })
  const tryExample = (text: string) => askInHub(agentId ? { text, mode: 'agent', agent: agentId, send: true } : { text, mode: 'agent' })
  const text = c.agents[0]?.instructions ?? c.skills[0]?.instructions
  const Icon = iconOf(p)
  const Hint = p.model ? MODEL_HINT[p.model] : null

  return <Section icon={<Icon size={17}/>} title={p.name} subtitle={p.description}
    right={<button className="text-slate-400 hover:text-white" onClick={onClose} title="Close"><X size={16}/></button>}>
    <ErrorLine error={error}/>
    {done && <div className="mb-3 flex flex-wrap items-center gap-2 rounded-lg border border-emerald-800 bg-emerald-950/30 p-2 text-xs text-emerald-300"><CheckCircle2 size={14}/>{done}
      {agentId && !done.startsWith('Removed') && <button className="underline" onClick={() => go('Agents')}>Open on the Agents page</button>}</div>}
    <div className="grid gap-5 lg:grid-cols-2">
      <div className="space-y-4">
        {p.library && <div className="space-y-1.5 text-xs text-slate-300">
          <div>Category: <span className="text-slate-100">{p.category}</span></div>
          {Hint && p.kind === 'agent' && <div className="flex items-start gap-1.5"><Hint.icon size={13} className="mt-0.5 text-cyan-300"/>{Hint.label}</div>}
        </div>}
        <div>
          <div className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-slate-500">{p.library ? 'Tools it uses' : "What's inside"}</div>
          <div className="space-y-2">
            {p.library ? <div className="flex flex-wrap gap-1.5">
              {[...(c.agents[0]?.tools ?? []), ...(c.skills[0]?.tools ?? [])].map(t => <span key={t} className="rounded bg-slate-800/80 px-2 py-0.5 text-[11px] text-slate-300">{prettyTool(labels, t)}</span>)}
              {![...(c.agents[0]?.tools ?? []), ...(c.skills[0]?.tools ?? [])].length && <span className="text-xs text-slate-500">No tools: it changes how the agent thinks and writes.</span>}
            </div> : <>
              {c.agents.map(a => <div key={a.name} className="flex items-start gap-2 rounded-lg bg-slate-950/50 p-2 text-xs">
                <Bot size={14} className="mt-0.5 text-cyan-300"/><div><div className="font-medium text-slate-200">{a.name} <span className="font-normal text-slate-500">· {a.role}</span></div>
                  <div className="mt-0.5 text-slate-500">Tools: {a.tools.map(t => prettyTool(labels, t)).join(', ') || 'none'}</div></div></div>)}
              {c.workflows.map(w => <div key={w.name} className="flex items-start gap-2 rounded-lg bg-slate-950/50 p-2 text-xs">
                <Workflow size={14} className="mt-0.5 text-violet-300"/><div><div className="font-medium text-slate-200">{w.name} <span className="font-normal text-slate-500">· {w.steps} steps</span></div>
                  <div className="mt-0.5 text-slate-500">{w.description}</div></div></div>)}
              {c.skills.map(s => <div key={s.id} className="flex items-start gap-2 rounded-lg bg-slate-950/50 p-2 text-xs">
                <Puzzle size={14} className="mt-0.5 text-amber-300"/><div><div className="font-medium text-slate-200">{s.name}</div>
                  <div className="mt-0.5 text-slate-500">{s.description}{s.tools.length ? ` Adds tools: ${s.tools.map(t => prettyTool(labels, t)).join(', ')}.` : ''}</div></div></div>)}
            </>}
          </div>
        </div>
        {(p.examples ?? []).length > 0 && <div>
          <div className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-slate-500">Example tasks</div>
          <div className="space-y-1.5">
            {p.examples!.map(x => <div key={x} className="flex items-center gap-2 rounded-lg bg-slate-950/50 p-2 text-xs text-slate-300">
              <span className="flex-1">{x}</span>
              {p.kind === 'agent' && agentId && <button className="os-action !py-0.5 text-[11px]" onClick={() => tryExample(x)} title="Run this task with the agent in the Hub"><Play size={11}/> Try</button>}
            </div>)}
          </div>
          {p.kind === 'agent' && !agentId && <p className="mt-1 text-[11px] text-slate-500">Add the agent to try these tasks.</p>}
        </div>}
        {text && <div>
          <button className="flex items-center gap-1 text-[11px] font-semibold uppercase tracking-wide text-slate-500 hover:text-slate-300" onClick={() => setShowText(!showText)}>
            {showText ? <ChevronDown size={12}/> : <ChevronRight size={12}/>} {p.kind === 'skill' ? 'What the skill tells the agent' : 'Instructions (system prompt)'}</button>
          {showText && <p className="mt-2 whitespace-pre-wrap rounded-lg bg-slate-950/50 p-2 text-xs leading-relaxed text-slate-400">{text}</p>}
          {showText && p.library && <p className="mt-1 text-[11px] text-slate-500">You can change it after adding, on the Agents page.</p>}
        </div>}
        {!p.library && <div>
          <div className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-slate-500">Safety checks</div>
          <div className="space-y-1">
            {(p.checks ?? []).map(ch => <div key={ch.check} className="flex items-center gap-2 text-xs">
              {ch.ok ? <CheckCircle2 size={13} className="text-emerald-400"/> : <AlertTriangle size={13} className="text-amber-400"/>}
              <span className={ch.ok ? 'text-slate-300' : 'text-amber-200'}>{ch.check}</span></div>)}
          </div>
          <div className="mt-2 truncate font-mono text-[10px] text-slate-600" title={p.sha256}>SHA-256 {p.sha256}</div>
        </div>}
      </div>
      <div className="space-y-4">
        <div className="rounded-xl border border-slate-800 bg-slate-950/40 p-3">
          <div className="mb-2 flex items-center gap-2 text-xs font-semibold text-slate-200"><KeyRound size={13}/>It will be allowed to</div>
          {(p.permissions ?? []).length ? <ul className="space-y-1 text-xs text-slate-300">{p.permissions!.map(x => <li key={x} className="flex gap-2"><span className="text-cyan-400">•</span>{x}</li>)}</ul>
            : <p className="text-xs text-slate-500">Nothing special: it only reads and writes text.</p>}
          {(p.warnings ?? []).map(w => <div key={w} className="mt-2 flex gap-2 text-xs text-amber-300"><AlertTriangle size={13}/>{w}</div>)}
          <p className="mt-2 text-[11px] text-slate-500">Agents still ask for your approval before risky actions, and shell commands run in the macOS sandbox.</p>
        </div>
        {hasSkills && <div>
          <div className="mb-2 text-xs text-slate-300">{p.installed ? 'The skill is used by these agents:' : 'Add the skill to these agents:'}</div>
          <div className="flex flex-wrap gap-1.5">
            {agents.map(a => { const on = targets.includes(a.id); return <button key={a.id} onClick={() => setTargets(on ? targets.filter(x => x !== a.id) : [...targets, a.id])}
              className={`rounded-full border px-2.5 py-1 text-xs ${on ? 'border-cyan-600 bg-cyan-500/20 text-cyan-100' : 'border-slate-700 text-slate-400 hover:text-slate-200'}`}>{on && <Check size={10} className="mr-1 inline"/>}{a.name}</button> })}
          </div>
          {!targets.length && <p className="mt-1 text-[11px] text-slate-500">Pick at least one agent, otherwise the skill is added but not used.</p>}
          {!p.installed && suggested.length > 0 && <p className="mt-1 text-[11px] text-slate-500">Made for {suggested.map(nameOf).join(', ')}. The Add button on the card uses this choice.</p>}
        </div>}
        {needsTrust && <label className="flex items-start gap-2 rounded-lg border border-amber-800 bg-amber-950/20 p-2 text-xs text-amber-200">
          <input type="checkbox" className="mt-0.5" checked={trustIt} onChange={e => setTrustIt(e.target.checked)}/>
          This package is not signed by a publisher I trust. I know where it came from and want to install it anyway.</label>}
        <div className="flex flex-wrap gap-2">
          {(!p.installed || p.update || hasSkills) && <button className="os-action" disabled={needsTrust && !trustIt} onClick={install}>
            {p.installed ? <Save size={14}/> : <Plus size={14}/>} {p.installed ? (p.update ? `Update to ${p.version}` : 'Save agents') : 'Add'}</button>}
          {agentId && <button className="os-action" onClick={() => go('Agents')}><Bot size={14}/> Open Agents page</button>}
          {p.installed && <ConfirmButton danger question={p.kind === 'skill' ? 'Take the skill out of its agents?' : 'Remove what it added?'} onConfirm={uninstall}><Trash2 size={14}/> Remove</ConfirmButton>}
        </div>
      </div>
    </div>
  </Section>
}

function KeysPanel({ keys, onChanged }: { keys: KeyRow[], onChanged: () => Promise<void> }) {
  const [form, setForm] = useState<{ key_id: string, public: string, name: string } | null>(null)
  const { error, run } = useError()
  const add = () => run(async () => { await call('/marketplace/keys', { method: 'POST', body: JSON.stringify(form) }); setForm(null); await onChanged() })
  const remove = (id: string) => run(async () => { await call(`/marketplace/keys/${encodeURIComponent(id)}`, { method: 'DELETE' }); await onChanged() })
  return <Section icon={<ShieldCheck size={17}/>} title="Trusted publishers"
    subtitle="Packages signed with one of these keys are marked Verified. Only add a key you received from the publisher directly. Publishers sign packages with mission-control/tools/package-tool.py."
    right={!form && <button className="os-action" onClick={() => setForm({ key_id: '', public: '', name: '' })}><Plus size={14}/> Add key</button>}>
    <ErrorLine error={error}/>
    {!keys.length && !form && <p className="text-xs text-slate-500">No publisher keys yet. Built-in packages are trusted without a key.</p>}
    <div className="space-y-2">
      <More items={keys}>{k => <div key={k.key_id} className="flex items-center gap-3 rounded-lg bg-slate-950/50 p-2 text-xs">
        <KeyRound size={14} className="text-violet-300"/>
        <div className="min-w-0 flex-1"><div className="font-medium text-slate-200">{k.name || k.key_id} <span className="text-slate-500">({k.key_id})</span></div>
          <div className="truncate font-mono text-[10px] text-slate-500">{k.public}</div></div>
        {k.builtin ? <Pill tone="off">ships with Mac Local AI OS</Pill> : <ConfirmButton danger question="Stop trusting?" onConfirm={() => remove(k.key_id)}><Trash2 size={12}/></ConfirmButton>}
      </div>}</More>
    </div>
    {form && <div className="mt-3 grid gap-2 md:grid-cols-[10rem_12rem_1fr_auto]">
      <input className="os-field text-xs" placeholder="key id" value={form.key_id} onChange={e => setForm({ ...form, key_id: e.target.value })}/>
      <input className="os-field text-xs" placeholder="Publisher name" value={form.name} onChange={e => setForm({ ...form, name: e.target.value })}/>
      <input className="os-field font-mono text-xs" placeholder="Public key (base64)" value={form.public} onChange={e => setForm({ ...form, public: e.target.value })}/>
      <div className="flex gap-2"><button className="os-action" onClick={add} disabled={!form.key_id || !form.public}><Save size={14}/> Trust</button>
        <button className="os-action" onClick={() => setForm(null)}><X size={14}/></button></div>
    </div>}
  </Section>
}
