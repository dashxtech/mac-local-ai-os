// Phase 4 (165): Agents, Approvals and Activity & Runs.
import { useCallback, useEffect, useState } from 'react'
import { Readable } from '../components/Readable'
import { labelOf } from '../lib/humanize'

type Job = { tasks: number, steps: number, tokens_in: number, tokens_out: number, cost_usd: number, seconds: number | null }
const tok = (n: number) => n >= 1_000_000 ? `${(n / 1_000_000).toFixed(1)}M` : n >= 10_000 ? `${Math.round(n / 1000)}k` : n.toLocaleString()
const dur = (s: number | null) => s == null ? '' : s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60 ? `${s % 60} s` : ''}`.trim()
function jobLine(j: Job) {
  return `${j.tasks > 1 ? `${j.tasks} agents · ` : ''}${j.steps} steps · ${tok(j.tokens_in + j.tokens_out)} tokens (${tok(j.tokens_in)} in, ${tok(j.tokens_out)} out)${j.cost_usd ? ` · $${j.cost_usd.toFixed(2)}` : ''}${j.seconds != null ? ` · ${dur(j.seconds)}` : ''}`
}
import type { ReactNode } from 'react'
import {
  Bot, Play, Pause, Plus, Save, X, Pencil, Trash2, CheckCircle2, XCircle,
  Ban, RotateCcw, RefreshCw, FlaskConical, ShieldAlert, ChevronRight,
  Flag, Wrench, FileText, Users, Info, ChevronDown, ShieldCheck, MousePointerClick,
} from 'lucide-react'
import { ensureSession } from '../lib/session'
import { Markdown } from './Markdown'
import { cleanResult } from '../lib/agentText'
import { ExportMenu } from '../components/ExportMenu'
import { call as apiCall } from '../lib/api'
import { openInAskAI } from '../lib/nav'
import { AgentTemplatePicker, type AgentTemplate } from '../components/AgentTemplates'

type QuickRun = {
  id: string, conversation_id: string, question: string, answer: string, status: string, engine: string,
  created_at: string, finished_at: string, seconds: number | null, tokens_in: number, tokens_out: number,
  cost_usd: number, reuse: { when: string } | null,
}
function quickLine(q: QuickRun) {
  return `${q.engine} · 1 run · ${tok(q.tokens_in + q.tokens_out)} tokens (${tok(q.tokens_in)} in, ${tok(q.tokens_out)} out)${q.cost_usd ? ` · $${q.cost_usd.toFixed(2)}` : ''}${q.seconds != null ? ` · ${dur(Math.round(q.seconds))}` : ''}`
}
import { ApprovalCard } from '../components/ApprovalCard'
import { ModelSelect } from '../components/ModelSelect'
import type { ModelItem } from '../components/ModelSelect'
import { Toggle } from '../components/ui'
import { More } from '../components/More'

const ORDINAL = ['2nd', '3rd', '4th', '5th']
const SUBSCRIPTION_CLIS = ['claude_code', 'codex', 'grok']

// agents that used Gemini CLI keep this id until Antigravity is installed or another engine is chosen
const REMOVED_ENGINE = 'gemini_cli'

async function call(path: string, init: RequestInit = {}) {
  await ensureSession()
  const r = await fetch('/api/v1/agents' + path, {
    ...init,
    cache: 'no-store',
    headers: init.body ? { 'Content-Type': 'application/json' } : {},
  })
  if (r.status === 204) return {}
  const data = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${r.status}`)
  return data
}

// Live updates from the runtime (Server-Sent Events).
function useAgentEvents(onEvent: () => void) {
  useEffect(() => {
    let timer: number | undefined
    const es = new EventSource('/api/v1/agents/events')
    es.onmessage = () => {
      window.clearTimeout(timer)
      timer = window.setTimeout(onEvent, 300)
    }
    return () => { es.close(); window.clearTimeout(timer) }
  }, [onEvent])
}

function useRun() {
  const [error, setError] = useState('')
  const run = useCallback(async (fn: () => Promise<void>) => {
    setError('')
    try { await fn() } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }, [])
  return { error, run }
}

function ErrorLine({ error }: { error: string }) {
  return error ? <div className="rounded-lg border border-rose-800 bg-rose-950/30 p-2 text-sm text-rose-300">{error}</div> : null
}

type ToolInfo = { name: string, description: string, risk: string }
type Agent = {
  id: string, name: string, kind: string, role: string, description: string, instructions?: string,
  provider: string, model: string | null, temperature: number, max_tokens: number, reasoning: string,
  tools: string[], allowed_hosts: string[], workspace: string, effective_workspace: string,
  max_steps: number, max_seconds: number, token_budget: number, approval_mode: string,
  network: boolean, enabled: boolean, paused: boolean, builtin: boolean, status: string,
  current_task: { id: string, title: string, status: string } | null, memory_chars: number,
}
type Task = {
  id: string, agent_id: string, parent_id: string | null, title: string, input: string, status: string,
  result: string | null, error: string | null, steps: number, tokens_in: number, tokens_out: number,
  cost_usd: number, run_seconds: number, created_at: string, finished_at: string | null, workspace: string,
  tag: string | null, created_by: string | null, job?: Job,
}
export type Step = { id: number, kind: string, content: Record<string, unknown>, created_at: string }
type TaskFull = Task & { steps_log: Step[], children: Task[], approvals: Approval[] }
type Approval = {
  id: string, task_id: string, agent_id: string, tool: string, args: Record<string, unknown>,
  reason: string, status: string, note?: string | null, created_at: string, task_title?: string | null,
  decided_by?: string | null,
}

const STATUS_COLOR: Record<string, string> = {
  running: 'text-sky-400', queued: 'text-slate-300', waiting_approval: 'text-amber-400',
  waiting_children: 'text-indigo-300', waiting: 'text-indigo-300', completed: 'text-emerald-400',
  failed: 'text-rose-400', cancelled: 'text-slate-500', idle: 'text-slate-400',
  paused: 'text-amber-300', disabled: 'text-slate-600',
}

function Status({ s }: { s: string }) {
  return <span className={`text-xs font-medium ${STATUS_COLOR[s] ?? ''}`}>{s.replace('_', ' ')}</span>
}

const RISK_COLOR: Record<string, string> = {
  read: 'text-emerald-400', memory: 'text-slate-400', message: 'text-slate-400', delegate: 'text-indigo-300',
  network: 'text-sky-400', write: 'text-amber-400', exec: 'text-orange-400', remote: 'text-rose-400',
  act: 'text-amber-300', mac: 'text-amber-300',
}

const blank = {
  name: '', kind: 'worker', role: '', description: '', instructions: '', provider: 'splash', model: '',
  temperature: 0.3, max_tokens: 4096, reasoning: 'auto', tools: ['list_files', 'read_file', 'search_files'],
  allowed_hosts: '', workspace: '', max_steps: 20, max_seconds: 1800, token_budget: 200000,
  approval_mode: 'dangerous', network: false, enabled: true, max_children: 0,
  fallbacks: [] as { provider: string, model: string }[],
}
type Form = typeof blank

export function AgentsManager() {
  const [agents, setAgents] = useState<Agent[]>([])
  const [toolList, setToolList] = useState<ToolInfo[]>([])
  const [sandbox, setSandbox] = useState(true)
  const [providers, setProviders] = useState<{ id: string, name: string, local?: boolean, chat_only?: boolean, models?: ModelItem[] }[]>([])
  const [editing, setEditing] = useState<string | null>(null)
  const [form, setForm] = useState<Form | null>(null)
  const [picking, setPicking] = useState(false)
  const [toolMeta, setToolMeta] = useState<{ groups: string[], info: Record<string, { label: string, category: string, summary: string }> }>({ groups: [], info: {} })
  useEffect(() => {
    apiCall('/agents/tools').then((t: { categories: string[], tools: { name: string, label: string, category: string, summary: string }[] }) =>
      setToolMeta({ groups: t.categories, info: Object.fromEntries(t.tools.map(x => [x.name, x])) })).catch(() => null)
  }, [])
  const [memory, setMemory] = useState('')
  const [taskAgent, setTaskAgent] = useState('supervisor')
  const [taskText, setTaskText] = useState('')
  const [taskWs, setTaskWs] = useState('')
  const [taskMask, setTaskMask] = useState('default')
  const [lastTask, setLastTask] = useState<string | null>(null)
  const [evals, setEvals] = useState<Record<string, { passed: number, total: number, done: number, score: number | null }>>({})
  const { error, run } = useRun()

  const load = useCallback(() => run(async () => {
    const d = await call('')
    setAgents(d.agents)
    setToolList(d.tools)
    setSandbox(d.sandbox)
  }), [run])

  const loadProviders = useCallback(async () => {
    try {
      await ensureSession()
      const r = await fetch('/api/v1/ai/providers', { cache: 'no-store' })
      // Antigravity answers in chats only (Google's terms), so agents cannot choose it
      if (r.ok) setProviders((await r.json()).providers.filter((p: { chat_only?: boolean }) => !p.chat_only))
    } catch { /* keep the list we have */ }
  }, [])

  useEffect(() => { void load(); void loadProviders() }, [load, loadProviders])
  useAgentEvents(load)

  // a template only fills the form; it runs on the local engine the other agents use
  function fromTemplate(t: AgentTemplate) {
    const local = providers.find(p => p.local)?.id
    setEditing(null); setPicking(false); setMemory('')
    setForm({ ...blank, provider: local ?? blank.provider, name: t.name, role: t.role, description: t.description,
      instructions: t.instructions, tools: [...t.tools], max_steps: t.max_steps ?? blank.max_steps })
  }

  async function edit(a?: Agent) {
    setPicking(false)
    void loadProviders()   // the page may have been open for days: show today's models
    if (!a) { setEditing(null); setForm({ ...blank }); return }
    const full = await call(`/${a.id}`)
    setEditing(a.id)
    setMemory(full.memory ?? '')
    setForm({
      name: full.name, kind: full.kind, role: full.role, description: full.description,
      instructions: full.instructions, provider: full.provider, model: full.model ?? '',
      temperature: full.temperature, max_tokens: full.max_tokens, reasoning: full.reasoning,
      tools: full.tools, allowed_hosts: (full.allowed_hosts ?? []).join(', '), workspace: full.workspace,
      max_steps: full.max_steps, max_seconds: full.max_seconds, token_budget: full.token_budget,
      approval_mode: full.approval_mode, network: full.network, enabled: full.enabled, max_children: full.max_children ?? 0,
      fallbacks: (full.fallbacks ?? []).map((f: { provider: string, model: string | null }) => ({ provider: f.provider, model: f.model ?? '' })),
    })
  }

  function save() {
    if (!form) return
    void run(async () => {
      if (form.provider === REMOVED_ENGINE) throw new Error('Gemini CLI was removed. Choose another engine for this agent.')
      const body = {
        ...form, model: form.model.trim() || null,
        allowed_hosts: form.allowed_hosts.split(',').map(s => s.trim()).filter(Boolean),
        temperature: Number(form.temperature), max_tokens: Number(form.max_tokens),
        max_steps: Number(form.max_steps), max_seconds: Number(form.max_seconds),
        token_budget: Number(form.token_budget), max_children: Number(form.max_children) || 0,
        // sub agents are reached through the delegate tool
        tools: Number(form.max_children) > 0 && !form.tools.includes('delegate') ? [...form.tools, 'delegate'] : form.tools,
        fallbacks: form.fallbacks.filter(f => f.provider).map(f => ({ provider: f.provider, model: f.model.trim() || null })),
      }
      await call(editing ? `/${editing}` : '', { method: editing ? 'PUT' : 'POST', body: JSON.stringify(body) })
      if (editing) await call(`/${editing}/memory`, { method: 'PUT', body: JSON.stringify({ memory }) })
      setForm(null)
      await load()
    })
  }

  function act(a: Agent, what: 'pause' | 'resume' | 'delete' | 'evaluate') {
    if (what === 'delete' && !confirm(a.builtin ? `Disable ${a.name}?` : `Delete ${a.name}?`)) return
    void run(async () => {
      if (what === 'delete') await call(`/${a.id}`, { method: 'DELETE' })
      else if (what === 'evaluate') {
        const e = await call(`/${a.id}/evaluate`, { method: 'POST', body: JSON.stringify({ cases: [] }) })
        setEvals(v => ({ ...v, [a.id]: e }))
      } else await call(`/${a.id}/${what}`, { method: 'POST' })
      await load()
    })
  }

  // refresh evaluation scores while they run
  useEffect(() => {
    const ids = Object.keys(evals).filter(k => evals[k].score === null)
    if (!ids.length) return
    const t = window.setTimeout(() => void (async () => {
      for (const id of ids) {
        const list = (await call(`/${id}/evaluations`)).evaluations
        if (list[0]) setEvals(v => ({ ...v, [id]: list[0] }))
      }
    })(), 3000)
    return () => window.clearTimeout(t)
  }, [evals])

  function submit() {
    void run(async () => {
      const t = await call('/tasks', { method: 'POST', body: JSON.stringify({
        agent_id: taskAgent, input: taskText, workspace: taskWs.trim() || null, masking: taskMask,
      }) })
      setTaskText('')
      setLastTask(t.id)
      await load()
    })
  }

  const counts = {
    total: agents.filter(a => a.enabled).length,
    working: agents.filter(a => a.status === 'running').length,
    waiting: agents.filter(a => a.status === 'waiting_approval').length,
    idle: agents.filter(a => a.status === 'idle').length,
  }

  return <div className="space-y-5">
    <ErrorLine error={error}/>
    {!sandbox && <div className="rounded-lg border border-amber-800 bg-amber-950/30 p-2 text-xs text-amber-300">
      Sandbox (macOS sandbox-exec) is not available: shell and Python tools run without the extra isolation.
    </div>}

    <div className="grid grid-cols-2 gap-4 xl:grid-cols-4">
      {[['Agents', counts.total], ['Working', counts.working], ['Idle', counts.idle], ['Awaiting approval', counts.waiting]]
        .map(([l, v]) => <div key={l} className="os-panel p-4"><div className="text-xs text-slate-400">{l}</div><div className="text-2xl font-semibold">{v}</div></div>)}
    </div>

    <section className="os-panel p-5 text-sm">
      <h2 className="mb-2 flex items-center gap-2 font-semibold"><Play size={16}/> New task</h2>
      <div className="grid gap-2 md:grid-cols-[220px_1fr]">
        <select className="os-field" value={taskAgent} onChange={e => setTaskAgent(e.target.value)} aria-label="Agent">
          {agents.filter(a => a.enabled).map(a => <option key={a.id} value={a.id}>{a.name}{a.kind === 'supervisor' ? ' (team)' : ''}</option>)}
        </select>
        <textarea className="os-field min-h-20" placeholder="Describe the task. The Supervisor plans it and delegates to the other agents."
          value={taskText} onChange={e => setTaskText(e.target.value)}/>
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <input className="os-field flex-1" placeholder="Workspace folder (optional, admin). Default: the agent's own folder."
          value={taskWs} onChange={e => setTaskWs(e.target.value)}/>
        <select className="os-field" value={taskMask} onChange={e => setTaskMask(e.target.value)}
          title="Only matters for agents on cloud models (Claude Code, Codex, Gemini, paid APIs). Local models always get the real text.">
          <option value="default">Cloud masking: secrets (default)</option>
          <option value="full">Cloud masking: secrets + IPs &amp; hosts</option>
          <option value="off">Cloud masking: off for this task</option>
        </select>
        <button className="os-action" disabled={!taskText.trim()} onClick={submit}><Play size={14}/> Start</button>
      </div>
      {lastTask && <div className="mt-2 text-xs text-emerald-400">Task queued. Follow it in Activity &amp; Runs.</div>}
    </section>

    {picking && <AgentTemplatePicker onPick={fromTemplate} onBlank={() => void edit()} onClose={() => setPicking(false)}/>}

    {form && <section className="os-panel space-y-2 p-5 text-sm">
      <h2 className="font-semibold">{editing ? `Edit ${form.name}` : 'Create agent'}</h2>
      <div className="grid gap-2 md:grid-cols-3">
        <label className="grid gap-1">Name<input className="os-field" value={form.name} onChange={e => setForm({ ...form, name: e.target.value })}/></label>
        <label className="grid gap-1">Role<input className="os-field" value={form.role} onChange={e => setForm({ ...form, role: e.target.value })}/></label>
        <label className="grid gap-1">Type<select className="os-field" value={form.kind} onChange={e => setForm({ ...form, kind: e.target.value })}>
          <option value="worker">worker</option><option value="supervisor">supervisor</option></select></label>
      </div>
      <label className="grid gap-1">Description<input className="os-field" value={form.description} onChange={e => setForm({ ...form, description: e.target.value })}/></label>
      <label className="grid gap-1">Instructions<textarea className="os-field min-h-24" value={form.instructions} onChange={e => setForm({ ...form, instructions: e.target.value })}/></label>
      <div className="grid gap-2 md:grid-cols-4">
        <label className="grid gap-1">Provider<select className="os-field" value={form.provider} onChange={e => setForm({ ...form, provider: e.target.value, model: '' })}>
          {form.provider === REMOVED_ENGINE && <option value={REMOVED_ENGINE} disabled>Choose an engine (Gemini CLI was removed)</option>}
          {(providers.length ? providers : [{ id: 'splash', name: 'Splash' }]).map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
        <label className="grid gap-1">Model<ModelSelect key={form.provider} models={providers.find(p => p.id === form.provider)?.models ?? []} value={form.model ?? ''} onChange={v => setForm({ ...form, model: v })}/></label>
        <label className="grid gap-1">Temperature<input className="os-field" type="number" step="0.1" value={form.temperature} onChange={e => setForm({ ...form, temperature: Number(e.target.value) })}/></label>
        <label className="grid gap-1">Reasoning<select className="os-field" value={form.reasoning} onChange={e => setForm({ ...form, reasoning: e.target.value })}>
          {['auto', 'none', 'low', 'medium', 'high'].map(r => <option key={r}>{r}</option>)}</select></label>
        <label className="grid gap-1">Max steps<input className="os-field" type="number" value={form.max_steps} onChange={e => setForm({ ...form, max_steps: Number(e.target.value) })}/></label>
        <label className="grid gap-1">Timeout (s)<input className="os-field" type="number" value={form.max_seconds} onChange={e => setForm({ ...form, max_seconds: Number(e.target.value) })}/></label>
        <label className="grid gap-1" title="How many teammates it may hand parts of a job to at once. 0 means it always works alone.">Sub agents (0 = works alone)<input className="os-field" type="number" min={0} max={10} value={form.max_children} onChange={e => setForm({ ...form, max_children: Number(e.target.value) })}/></label>
        <label className="grid gap-1">Token budget<input className="os-field" type="number" value={form.token_budget} onChange={e => setForm({ ...form, token_budget: Number(e.target.value) })}/></label>
        <label className="grid gap-1">Approvals<select className="os-field" value={form.approval_mode} onChange={e => setForm({ ...form, approval_mode: e.target.value })}>
          <option value="all">ask for everything risky + web</option>
          <option value="dangerous">ask for writes, commands, SSH</option>
          <option value="none">trusted (SSH still asks)</option></select></label>
      </div>
      <div className="rounded-xl border border-slate-800 p-3">
        <div className="mb-2 flex flex-wrap items-center gap-2">
          <span className="font-medium text-slate-200">Backup engines</span>
          <span className="text-xs text-slate-500">Used in this order when the main engine is down, busy, refuses, hits its subscription limit or has a sign-in problem. The task goes on with the next model, and the run log shows which one took over. An engine that ran out of its limit is skipped for 30 minutes. Privacy rules and secret masking apply to each one.</span>
          {form.fallbacks.length < 4 && <button type="button" className="os-action ml-auto" onClick={() => setForm({ ...form, fallbacks: [...form.fallbacks, { provider: providers.find(p => p.id !== form.provider)?.id ?? 'splash', model: '' }] })}>Add backup</button>}
        </div>
        {form.fallbacks.length === 0 && (providers.find(p => p.id === form.provider)?.local === false
          ? <p className="text-xs text-slate-500">None. If this cloud engine fails, the task moves to your local model. {SUBSCRIPTION_CLIS.includes(form.provider) && 'Tip: add the other subscription (for example Codex for Claude Code) so the task keeps the same quality when your plan limit is used up.'}</p>
          : <p className="text-xs text-slate-500">None. If the main engine fails, the task stops with an error.</p>)}
        <div className="space-y-2">{form.fallbacks.map((f, i) => {
          const setF = (patch: Partial<{ provider: string, model: string }>) => setForm({ ...form, fallbacks: form.fallbacks.map((x, j) => j === i ? { ...x, ...patch } : x) })
          const isCloud = providers.find(p => p.id === f.provider)?.local === false
          return <div key={i} className="grid items-end gap-2 md:grid-cols-[auto_minmax(0,1fr)_minmax(0,1fr)_auto]">
            <span className="pb-2 text-xs text-slate-500">{ORDINAL[i] ?? `${i + 2}th`}</span>
            <label className="grid gap-1 text-xs">Engine<select className="os-field" value={f.provider} onChange={e => setF({ provider: e.target.value, model: '' })}>
              {(providers.length ? providers : [{ id: 'splash', name: 'Splash' }]).map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
            <label className="grid gap-1 text-xs">Model<ModelSelect key={f.provider} models={providers.find(p => p.id === f.provider)?.models ?? []} value={f.model} onChange={v => setF({ model: v })}/></label>
            <button type="button" className="os-action mb-0.5" onClick={() => setForm({ ...form, fallbacks: form.fallbacks.filter((_, j) => j !== i) })}>Remove</button>
            {isCloud && <p className="text-[11px] text-amber-400 md:col-start-2 md:col-span-3">Cloud engine: if it is used, the text leaves this Mac (secrets are masked first).</p>}
          </div>
        })}</div>
      </div>
      <div className="grid gap-2 md:grid-cols-2">
        <label className="grid gap-1">Workspace folder (empty = own folder)<input className="os-field" value={form.workspace} onChange={e => setForm({ ...form, workspace: e.target.value })}/></label>
        <label className="grid gap-1">SSH allowed hosts (comma separated, empty = any, always approved)<input className="os-field" value={form.allowed_hosts} onChange={e => setForm({ ...form, allowed_hosts: e.target.value })}/></label>
      </div>
      <div>
        <div className="mb-1 text-xs text-slate-400">Tools</div>
        {(toolMeta.groups.length ? toolMeta.groups : ['']).map(g => {
          const list = toolList.filter(t => !toolMeta.groups.length || (toolMeta.info[t.name]?.category ?? '') === g)
          if (!list.length) return null
          return <div key={g || 'all'} className="mb-2">
            {g && <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-slate-500">{g}</div>}
            <div className="flex flex-wrap gap-2">
              {list.map(t => <label key={t.name} title={toolMeta.info[t.name]?.summary ?? t.description} className="flex items-center gap-1 rounded border border-slate-800 px-2 py-1 text-xs">
                <input type="checkbox" checked={form.tools.includes(t.name)} onChange={e => setForm({
                  ...form, tools: e.target.checked ? [...form.tools, t.name] : form.tools.filter(x => x !== t.name),
                })}/>{toolMeta.info[t.name]?.label ?? t.name} <span className={RISK_COLOR[t.risk]}>{t.risk}</span>
              </label>)}
            </div>
          </div>
        })}
      </div>
      {editing && <label className="grid gap-1">Memory (notes the agent saved with “remember”; included in every task)
        <textarea className="os-field min-h-20 font-mono text-xs" value={memory} onChange={e => setMemory(e.target.value)}/></label>}
      <div className="flex flex-wrap items-center gap-4">
        <label className="flex items-center gap-2"><input type="checkbox" checked={form.network} onChange={e => setForm({ ...form, network: e.target.checked })}/> Network for shell/Python</label>
        <label className="flex items-center gap-2"><input type="checkbox" checked={form.enabled} onChange={e => setForm({ ...form, enabled: e.target.checked })}/> Enabled</label>
        <div className="ml-auto flex gap-2">
          <button className="os-action" onClick={() => setForm(null)}><X size={14}/> Cancel</button>
          <button className="os-action" disabled={!form.name.trim()} onClick={save}><Save size={14}/> Save</button>
        </div>
      </div>
    </section>}

    <section className="os-panel p-5 text-sm">
      <div className="mb-3 flex items-center justify-between">
        <h2 className="flex items-center gap-2 font-semibold"><Bot size={17}/> Agents</h2>
        <button className="os-action" onClick={() => { setForm(null); setPicking(true) }}><Plus size={14}/> Create agent</button>
      </div>
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        <More first={6} tail items={agents}>{a => <div key={a.id} className={`rounded-lg border border-slate-800 p-3 ${a.enabled ? '' : 'opacity-50'}`}>
          <div className="flex items-start justify-between gap-2">
            <div>
              <div className="font-medium">{a.name}</div>
              <div className="text-xs text-slate-400">{a.role}</div>
            </div>
            <Status s={a.status}/>
          </div>
          <p className="mt-2 text-xs text-slate-400">{a.description}</p>
          {a.current_task && <div className="mt-1 truncate text-xs text-sky-300">▶ {a.current_task.title}</div>}
          <div className="mt-2 text-[11px] text-slate-500">
            {a.provider === REMOVED_ENGINE ? <span className="text-amber-300">No engine: Gemini CLI was removed, press the pencil to choose one</span> : <>{a.provider}{a.model ? ` · ${a.model}` : ''}</>} · {a.tools.length} tools · approvals: {a.approval_mode}
            {a.memory_chars ? ` · memory ${a.memory_chars} chars` : ''}
          </div>
          {evals[a.id] && <div className="mt-1 text-xs">Evaluation: {evals[a.id].score === null
            ? `running ${evals[a.id].done}/${evals[a.id].total}` : `${evals[a.id].passed}/${evals[a.id].total} passed`}</div>}
          <div className="mt-2 flex flex-wrap gap-1">
            <button className="os-action" onClick={() => void edit(a)}><Pencil size={13}/></button>
            {a.paused
              ? <button className="os-action" onClick={() => act(a, 'resume')} title="Resume"><Play size={13}/></button>
              : <button className="os-action" onClick={() => act(a, 'pause')} title="Pause (queued tasks wait)"><Pause size={13}/></button>}
            <button className="os-action" onClick={() => act(a, 'evaluate')} title="Run evaluation"><FlaskConical size={13}/></button>
            {a.enabled && <button className="os-action" onClick={() => act(a, 'delete')} title={a.builtin ? 'Disable' : 'Delete'}><Trash2 size={13}/></button>}
          </div>
        </div>}</More>
      </div>
    </section>
  </div>
}

export function ApprovalsPanel({ standalone = true }: { standalone?: boolean }) {
  const [items, setItems] = useState<Approval[]>([])
  const [history, setHistory] = useState<Approval[]>([])
  const [auto, setAuto] = useState<boolean | null>(null)
  const [onlyAuto, setOnlyAuto] = useState(false)
  const { error, run } = useRun()

  const load = useCallback(() => run(async () => {
    setItems((await call('/approvals?status=pending')).approvals)
    setHistory((await call('/approvals?status=')).approvals.filter((a: Approval) => a.status !== 'pending'))
    setAuto((await call('/approval-settings')).supervisor_auto_approve)
  }), [run])
  const setAutoOn = (v: boolean) => run(async () => {
    setAuto((await call('/approval-settings', { method: 'PUT', body: JSON.stringify({ supervisor_auto_approve: v }) })).supervisor_auto_approve)
  })
  const isAuto = (a: Approval) => a.decided_by === 'Supervisor (auto)'
  const shown = history.filter(a => !onlyAuto || isAuto(a))
  const autoCount = history.filter(isAuto).length
  useEffect(() => { void load() }, [load])
  useAgentEvents(load)

  return <div className="space-y-5 text-sm">
    <ErrorLine error={error}/>
    <section className="os-panel p-5">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="max-w-3xl">
          <h2 className="flex items-center gap-2 font-semibold"><ShieldCheck size={17}/> Supervisor approves low-risk steps</h2>
          <p className="mt-1 text-xs text-slate-400">
            {auto ? 'On' : 'Off'}: reading the web, writing files in an agent's own workspace, and sandboxed commands without internet go through
            {auto ? ' without asking you' : ' only after you say OK'}. These always wait for you: commands with internet, SSH, your own folders,
            deletes, installs, scans, anything about secrets, sending or posting, and drafts. Every auto-approved step is listed below and in the audit log.
          </p>
        </div>
        {auto !== null && <Toggle on={auto} onChange={v => void setAutoOn(v)} label="Supervisor approves low-risk steps"/>}
      </div>
    </section>
    {standalone && <section className="os-panel p-5">
      <h2 className="mb-3 flex items-center gap-2 font-semibold"><ShieldAlert size={17}/> Waiting for your decision ({items.length})</h2>
      {items.length === 0 && <p className="text-slate-500">Nothing to approve.</p>}
      <div className="space-y-3">
        <More items={items}>{a => <ApprovalCard key={a.id} a={a} onDone={() => void load()}/>}</More>
      </div>
    </section>}
    <section className="os-panel p-5">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-semibold">Recent decisions</h2>
        <label className="flex items-center gap-2 text-xs text-slate-400">Only auto-approved ({autoCount})<Toggle on={onlyAuto} onChange={setOnlyAuto}/></label>
      </div>
      <table className="w-full text-left text-xs"><tbody>
        <More key={onlyAuto ? 'auto' : 'all'} as="tr" items={shown}>{a => <tr key={a.id} className="border-t border-slate-800">
          <td className="py-1">{new Date(a.created_at).toLocaleString()}</td><td>{a.agent_id}</td>
          <td className="font-mono">{a.tool}</td><td><Status s={a.status === 'approved' ? 'completed' : a.status === 'rejected' ? 'failed' : 'cancelled'}/> {a.status}</td>
          <td className={isAuto(a) ? 'text-emerald-300' : ''}>{a.decided_by}</td><td className="text-slate-400">{a.note}</td>
        </tr>}</More>
      </tbody></table>
    </section>
  </div>
}

/** Long text folded to a few lines, with a toggle. */
function Fold({ children, long }: { children: ReactNode, long: boolean }) {
  const [open, setOpen] = useState(false)
  if (!long) return <>{children}</>
  return <div>
    <div className={open ? '' : 'relative max-h-40 overflow-hidden'}>
      {children}
      {!open && <div className="pointer-events-none absolute inset-x-0 bottom-0 h-12 bg-gradient-to-t from-slate-950 to-transparent"/>}
    </div>
    <button className="mt-1 flex items-center gap-1 text-[11px] text-sky-300 hover:text-sky-200" onClick={() => setOpen(v => !v)}>
      <ChevronDown size={12} className={open ? 'rotate-180' : ''}/> {open ? 'Show less' : 'Show all'}
    </button>
  </div>
}

/** Results from teammates come as "### agent (status)\nTask: ...\n<answer>" blocks. */
function TeamResults({ text }: { text: string }) {
  const parts = text.split(/^### /m).filter(p => p.trim())
  return <div className="space-y-2">{parts.map((p, i) => {
    const [head, ...rest] = p.split('\n')
    const body = rest.join('\n')
    const task = /^Task: (.*)$/m.exec(body)?.[1]
    const answer = cleanResult(body.replace(/^Task: .*$/m, '').trim())
    const ok = /\(completed\)/.test(head)
    return <div key={i} className="rounded border border-slate-800 bg-black/20 p-2">
      <div className="flex items-center gap-2 font-medium">
        <span className={ok ? 'text-emerald-300' : 'text-amber-300'}>{head.replace(/\(.*\)/, '').trim()}</span>
        <span className="text-slate-500">{(/\((.*)\)/.exec(head)?.[1]) ?? ''}</span>
      </div>
      {task && <div className="mb-1 truncate text-slate-400" title={task}>Task: {task}</div>}
      <Fold long={answer.length > 600}><Markdown text={answer} className="text-xs"/></Fold>
    </div>
  })}</div>
}

const STEP_LOOK: Record<string, { label: string, icon: ReactNode, tone: string }> = {
  start: { label: 'Task', icon: <Flag size={13}/>, tone: 'border-slate-600' },
  action: { label: 'Uses a tool', icon: <Wrench size={13}/>, tone: 'border-sky-700' },
  observation: { label: 'Result', icon: <FileText size={13}/>, tone: 'border-slate-700' },
  mac: { label: 'On the Mac', icon: <MousePointerClick size={13}/>, tone: 'border-rose-700' },
  delegate: { label: 'Team', icon: <Users size={13}/>, tone: 'border-indigo-700' },
  approval: { label: 'Approval', icon: <ShieldAlert size={13}/>, tone: 'border-amber-600' },
  auto_approved: { label: 'Approved by the Supervisor', icon: <ShieldCheck size={13}/>, tone: 'border-emerald-700' },
  masked: { label: 'Secret masking', icon: <ShieldCheck size={13}/>, tone: 'border-emerald-700' },
  method: { label: 'Method that worked before', icon: <Info size={13}/>, tone: 'border-cyan-700' },
  injection_warning: { label: 'Possible prompt injection', icon: <ShieldAlert size={13}/>, tone: 'border-rose-600' },
  final: { label: 'Done', icon: <CheckCircle2 size={13}/>, tone: 'border-emerald-600' },
  error: { label: 'Problem', icon: <XCircle size={13}/>, tone: 'border-rose-700' },
  system: { label: 'Note', icon: <Info size={13}/>, tone: 'border-slate-700' },
}

export function StepView({ s }: { s: Step }) {
  const c = s.content as Record<string, string | boolean | number | object>
  const time = new Date(s.created_at).toLocaleTimeString()
  const oldRetry = s.kind === 'error' && String(c.text) === 'Reply was not a JSON action; asked again.'
  // text about or to AI tools (terms of use): a neutral note, not a warning
  const aiMention = s.kind === 'injection_warning' && c.level === 'mention'
  const look = oldRetry ? STEP_LOOK.system : aiMention ? { ...STEP_LOOK.system, label: 'Text for AI tools' } : STEP_LOOK[s.kind] ?? STEP_LOOK.system
  const plain = (text: unknown) => {
    const t = String(text ?? '')
    return <Fold long={t.length > 700 || t.split('\n').length > 12}>
      <pre className="mt-1 whitespace-pre-wrap break-words rounded bg-black/30 p-2 font-mono text-[11px] leading-relaxed">{t}</pre>
    </Fold>
  }
  const args = (c.args ?? {}) as Record<string, unknown>
  return <div className={`border-l-2 ${look.tone} pl-3 text-xs`}>
    <div className="flex items-center gap-1.5 text-slate-400">{look.icon}<span className="font-medium text-slate-300">{look.label}</span>
      <span className="text-slate-500">· {time}</span></div>
    {s.kind === 'start' && <Fold long={String(c.input ?? '').length > 500}><Markdown text={String(c.input ?? '')} className="mt-1 text-xs"/></Fold>}
    {s.kind === 'action' && <>
      {c.thought ? <div className="mt-1 italic text-slate-300">{String(c.thought)}</div> : null}
      <div className="mt-1">Tool: <span className="font-mono text-sky-300">{String(c.tool)}</span></div>
      {Object.keys(args).length > 0 && <div className="mt-1 space-y-1">
        {Object.entries(args).map(([k, v]) => {
          if (k === 'assignments' && Array.isArray(v)) return <div key={k} className="space-y-1">
            {(v as { agent?: string, task?: string }[]).map((x, i) => <div key={i} className="rounded border border-slate-800 bg-black/20 p-2">
              <div className="font-medium text-indigo-300">→ {x.agent}</div>
              <Fold long={(x.task ?? '').length > 500}><Markdown text={x.task ?? ''} className="text-xs"/></Fold>
            </div>)}
          </div>
          if (v !== null && typeof v === 'object') return <div key={k}><span className="text-slate-500">{labelOf(k)}:</span><div className="mt-0.5 pl-2"><Readable value={v}/></div></div>
          const val = String(v ?? '')
          return <div key={k}><span className="text-slate-500">{labelOf(k)}:</span>{val.length > 80 || val.includes('\n') ? plain(val) : <span className="ml-1">{val}</span>}</div>
        })}
      </div>}
    </>}
    {s.kind === 'observation' && <div className={c.ok === false ? 'text-rose-300' : ''}>
      {c.tool === 'delegate' || /^### /m.test(String(c.text ?? '')) ? <div className="mt-1"><TeamResults text={String(c.text ?? '')}/></div> : plain(c.text)}
    </div>}
    {s.kind === 'final' && <div className="mt-1 text-emerald-300">Final answer is shown at the top.</div>}
    {s.kind === 'approval' && <div className="mt-1 text-amber-300">{c.tool === 'mac_control' || c.tool === 'mac_handoff' ? `Waiting for you: ${String(args.what)}` : `Waiting for approval: ${String(c.tool)}`}</div>}
    {aiMention && <div className="mt-1 text-slate-400">{String(c.text)}</div>}
    {s.kind === 'injection_warning' && !aiMention && <div className="mt-1 text-rose-300">Text in the {String(c.tool)} result tried to give the agent orders ({((c.findings ?? []) as string[]).join('; ')}). The agent was told to ignore it, and every risky step in this task now waits for you.</div>}
    {s.kind === 'masked' && (c.active
      ? <div className="mt-1 text-emerald-300">{Number(c.new)} new private item{Number(c.new) === 1 ? '' : 's'} replaced by placeholders before the cloud model saw them ({Number(c.total)} in this task so far). Real values are put back in the answer and in tool calls.</div>
      : <div className="mt-1 text-amber-300">Masking is off for this task: the cloud model sees the text exactly as it is.</div>)}
    {s.kind === 'fallback' && <div className="mt-1 text-amber-300">
      {c.main ? `${String(c.main)} ${c.problem === 'limit' ? 'hit its usage limit' : c.problem === 'subscription' ? 'has a subscription or sign-in problem' : 'did not answer'}, so ` : 'Main engine did not answer, so '}
      <b>{c.label ? String(c.label) : `${String(c.provider)}${c.model ? ` / ${String(c.model)}` : ''}`}</b> took over and continues the task.
      {((c.failed ?? []) as string[]).map((f, i) => <div key={i} className="text-[11px] text-slate-500">{f}</div>)}</div>}
    {s.kind === 'engine_back' && <div className="mt-1 text-emerald-300">The main engine{c.label ? ` (${String(c.label)})` : ''} works again and took the task back.</div>}
    {s.kind === 'auto_approved' && <div className="mt-1 text-emerald-300">{String(c.tool)}: {/you (approved|allowed)/.test(String(c.reason)) ? '' : 'low risk, '}{String(c.reason)}</div>}
    {s.kind === 'reuse' && <div className="mt-1 text-violet-300">The same question was answered on {String(c.when)}, so that answer was given as the starting point: the agent checks only what is new since then.</div>}
    {s.kind === 'method' && <div className="mt-1 text-cyan-300">Given as a hint: “{String(c.title)}” (worked {Math.round(Number(c.score) * 100)}% of the time). See Tools &amp; Skills → Methods.</div>}
    {s.kind === 'delegate' && <div className="mt-1 text-indigo-300">Handed work to: {(c.agents as string[]).join(', ')}</div>}
    {s.kind === 'mac' && <div className="mt-1 text-slate-200">{String(c.text)}</div>}
    {(s.kind === 'error' || s.kind === 'system') && <div className={`mt-1 ${s.kind === 'error' && !oldRetry ? 'text-rose-300' : 'text-slate-400'}`}>
      {String(c.text) === 'Reply was not a JSON action; asked again.' ? 'The answer was not in the expected format; asked the model to send it again.' : String(c.text)}</div>}
  </div>
}

export function RunsPanel() {
  const [tasks, setTasks] = useState<Task[]>([])
  const [filter, setFilter] = useState('')
  const [open, setOpen] = useState<string | null>(null)
  const [detail, setDetail] = useState<TaskFull | null>(null)
  const [quick, setQuick] = useState<QuickRun[]>([])
  const { error, run } = useRun()

  const load = useCallback(() => run(async () => {
    setTasks((await call(`/tasks?roots=true&limit=100${filter ? `&status=${filter}` : ''}`)).tasks)
    setQuick(filter && filter !== 'completed' ? [] : ((await apiCall('/ai/quick-runs?limit=50').catch(() => ({ runs: [] }))).runs ?? []))
    if (open && !open.startsWith('q:')) setDetail(await call(`/tasks/${open}`))
    else setDetail(null)
  }), [run, filter, open])
  const openQuick = open?.startsWith('q:') ? quick.find(q => 'q:' + q.id === open) ?? null : null
  const rows: ({ kind: 'task', at: string, t: Task } | { kind: 'quick', at: string, q: QuickRun })[] = [
    ...tasks.map(t => ({ kind: 'task' as const, at: t.created_at, t })),
    ...quick.map(q => ({ kind: 'quick' as const, at: q.created_at, q })),
  ].sort((a, b) => Date.parse(b.at) - Date.parse(a.at))
  useEffect(() => { void load() }, [load])
  useAgentEvents(load)

  function act(t: Task, what: 'cancel' | 'retry') {
    void run(async () => {
      const r = await call(`/tasks/${t.id}/${what}`, { method: 'POST' })
      if (what === 'retry') setOpen(r.id)
      await load()
    })
  }

  return <div className="grid gap-5 text-sm xl:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
    <section className="os-panel p-5">
      <ErrorLine error={error}/>
      <div className="mb-3 flex items-center justify-between gap-2">
        <h2 className="font-semibold">Tasks</h2>
        <div className="flex gap-2">
          <select className="os-field" value={filter} onChange={e => setFilter(e.target.value)} aria-label="Status filter">
            <option value="">all</option>
            <option value="queued,running,waiting_approval,waiting_children">active</option>
            <option value="waiting_approval">waiting approval</option>
            <option value="completed">completed</option>
            <option value="failed">failed</option>
            <option value="cancelled">cancelled</option>
          </select>
          <button className="os-action" onClick={() => void load()}><RefreshCw size={14}/></button>
        </div>
      </div>
      {rows.length === 0 && <p className="text-slate-500">No tasks yet. Ask something in the Hub or start one on the Agents page.</p>}
      <div className="space-y-1">
        <More key={filter} items={rows}>{r => r.kind === 'quick' ? <button key={'q:' + r.q.id} onClick={() => setOpen('q:' + r.q.id)}
          className={`flex w-full items-center gap-2 rounded-md px-2 py-2 text-left hover:bg-slate-500/10 ${open === 'q:' + r.q.id ? 'bg-indigo-500/15' : ''}`}>
          <div className="min-w-0 flex-1">
            <div className="line-clamp-2 break-words" title={r.q.question}>{r.q.question}</div>
            <div className="text-[11px] text-slate-500"><span className="text-cyan-300">Quick research</span> · {new Date(r.q.created_at).toLocaleString()} · {quickLine(r.q)}</div>
          </div>
          <Status s={r.q.status}/><ChevronRight size={14}/>
        </button> : (t => <button key={t.id} onClick={() => setOpen(t.id)}
          className={`flex w-full items-center gap-2 rounded-md px-2 py-2 text-left hover:bg-slate-500/10 ${open === t.id ? 'bg-indigo-500/15' : ''}`}>
          <div className="min-w-0 flex-1">
            <div className="line-clamp-2 break-words" title={t.input}>{t.title}</div>
            <div className="text-[11px] text-slate-500">{t.agent_id} · {new Date(t.created_at).toLocaleString()} · {t.job ? jobLine(t.job) : `${t.steps} steps`}</div>
          </div>
          <Status s={t.status}/><ChevronRight size={14}/>
        </button>)(r.t)}</More>
      </div>
    </section>

    <section className="os-panel p-5">
      {!detail && !openQuick && <p className="text-slate-500">Select a task to see every step, tool call and result.</p>}
      {openQuick && <div className="space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="min-w-0 flex-1">
            <h2 className="max-h-80 overflow-y-auto whitespace-pre-wrap break-words font-semibold">{openQuick.question.replace(/<image\b[^>]*\/>/g, '[picture]').trim()}</h2>
            <div className="text-xs text-slate-400"><span className="text-cyan-300">Quick research</span> · <Status s={openQuick.status}/> · {quickLine(openQuick)}</div>
            <div className="text-[11px] text-slate-500">One {openQuick.engine} run that searched and read the web itself (read-only).</div>
            {openQuick.reuse && <div className="mt-1 text-[11px] text-violet-300">Started from the earlier answer of {openQuick.reuse.when} and checked only what is new.</div>}
          </div>
          <div className="flex gap-2">
            <ExportMenu title={openQuick.question} markdown={openQuick.answer} subtitle={`Answer from ${openQuick.engine}`}/>
            <button className="os-action" onClick={() => openInAskAI(openQuick.conversation_id)}>Continue in Ask AI</button>
          </div>
        </div>
        <div className="rounded-lg border border-emerald-800/60 bg-emerald-950/10 p-4"><Markdown text={openQuick.answer}/></div>
      </div>}
      {detail && <div className="space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h2 className="max-h-80 overflow-y-auto whitespace-pre-wrap break-words font-semibold">{(detail.input || detail.title).replace(/<image\b[^>]*\/>/g, '[picture]').trim()}</h2>
            <div className="text-xs text-slate-400">
              {detail.agent_id} · <Status s={detail.status}/> · {detail.steps} steps · {detail.tokens_in + detail.tokens_out} tokens
              {detail.cost_usd ? ` · $${detail.cost_usd.toFixed(4)}` : ''} · {Math.round(detail.run_seconds)} s
              {detail.job && detail.job.tasks > 1 && <div className="mt-0.5 text-slate-300">Whole job: {jobLine(detail.job)}</div>}
            </div>
            <div className="text-[11px] text-slate-500 break-all">workspace: {detail.workspace}</div>
          </div>
          <div className="flex gap-2">
            {detail.result && <ExportMenu title={detail.input || detail.title} markdown={cleanResult(detail.result)}
              subtitle={detail.agent_id === 'supervisor' ? 'Result from the Supervisor team' : `Result from the ${detail.agent_id} agent`}/>}
            {!['completed', 'failed', 'cancelled'].includes(detail.status) &&
              <button className="os-action" onClick={() => act(detail, 'cancel')}><Ban size={14}/> Cancel</button>}
            {['failed', 'cancelled'].includes(detail.status) &&
              <button className="os-action" onClick={() => act(detail, 'retry')}><RotateCcw size={14}/> Retry</button>}
          </div>
        </div>
        {detail.result && <div className="rounded-lg border border-emerald-800/60 bg-emerald-950/10 p-4"><Markdown text={cleanResult(detail.result)}/></div>}
        {detail.error && <div className="rounded-lg border border-rose-800/60 p-3 text-rose-300">{detail.error}</div>}
        {detail.children.length > 0 && <div>
          <div className="mb-1 text-xs text-slate-400">Delegated tasks</div>
          <More items={detail.children}>{c => <button key={c.id} onClick={() => setOpen(c.id)}
            className="flex w-full items-center gap-2 rounded px-2 py-1 text-left text-xs hover:bg-slate-500/10">
            <span className="w-24 shrink-0">{c.agent_id}</span><span className="flex-1 truncate">{c.title}</span><Status s={c.status}/>
          </button>}</More>
        </div>}
        {detail.parent_id && <button className="text-xs text-indigo-300" onClick={() => setOpen(detail.parent_id)}>← parent task</button>}
        <div className="space-y-3"><More key={detail.id} first={['completed', 'failed', 'cancelled'].includes(detail.status) ? 5 : detail.steps_log.length} items={detail.steps_log}>{s => <StepView key={s.id} s={s}/>}</More></div>
      </div>}
    </section>
  </div>
}
