// Module 03: Projects & Goals. Each project has a goal, deadline, milestones with
// due dates, notes, agents, knowledge, a folder, budget and spend, the AI results
// and a full activity history.
import { useCallback, useEffect, useState } from 'react'
import {
  CalendarClock, CheckCircle2, Circle, CircleDollarSign, FileText, FolderKanban, FolderOpen,
  History, ListChecks, Pencil, Play, Plus, Save, Target, Trash2, X,
} from 'lucide-react'
import { call, money, useError, usePoll } from '../lib/api'
import { go } from '../lib/nav'
import { ConfirmButton, ErrorLine, Pill, Section, Segmented, Stat } from '../components/ui'
import { Markdown } from './Markdown'
import { More } from '../components/More'

type Goal = { id: string, text: string, due: string, done: boolean, done_at: string | null }
type Spend = { cost: number, requests: number, tokens: number } | null
type Summary = {
  id: string, name: string, description: string, goal: string, folder: string, status: 'active' | 'paused' | 'done',
  deadline?: string, collections: string[], agents: string[], goals?: Goal[], goals_total: number, goals_done: number,
  tasks: Record<string, number>, spend: Spend, currency: string,
}
type Task = {
  id: string, agent: string, title: string, status: string, created_at: string, finished_at: string | null,
  error: string | null, result: string | null, helpers: number,
}
type Budget = { id: string, name: string, limit_cost: number | null, spent_cost: number, spent_currency: string, used: number, period: string, exceeded: boolean }
type Detail = Summary & {
  notes: string, goals: Goal[], tasks: Task[], activity: { ts: number, kind: string, text: string }[],
  budgets: Budget[], collections_info: { id: string, name: string }[], agents_info: { id: string, name: string }[],
}
type Form = { name: string, description: string, goal: string, folder: string, deadline: string, notes: string,
  collections: string[], agents: string[], status: 'active' | 'paused' | 'done' }
const EMPTY: Form = { name: '', description: '', goal: '', folder: '', deadline: '', notes: '', collections: [], agents: [], status: 'active' }

const STATUS_PILL: Record<string, { label: string, tone: 'ok' | 'warn' | 'bad' | 'off' | 'info' | 'violet' }> = {
  active: { label: 'Active', tone: 'info' }, paused: { label: 'Paused', tone: 'off' }, done: { label: 'Done', tone: 'ok' },
}
const TASK_PILL: Record<string, { label: string, tone: 'ok' | 'warn' | 'bad' | 'off' | 'info' | 'violet' }> = {
  queued: { label: 'Queued', tone: 'off' }, running: { label: 'Running', tone: 'info' },
  waiting_approval: { label: 'Needs your OK', tone: 'warn' }, waiting_children: { label: 'Waiting for team', tone: 'violet' },
  completed: { label: 'Done', tone: 'ok' }, failed: { label: 'Failed', tone: 'bad' }, cancelled: { label: 'Cancelled', tone: 'off' },
}

const today = () => new Date().toISOString().slice(0, 10)
function daysLeft(d?: string) {
  if (!d) return null
  return Math.round((Date.parse(d + 'T00:00:00') - Date.parse(today() + 'T00:00:00')) / 86400000)
}
function DueBadge({ date, done }: { date?: string, done?: boolean }) {
  const n = daysLeft(date)
  if (n === null) return null
  if (done) return <Pill tone="off"><CalendarClock size={11}/>{date}</Pill>
  const tone = n < 0 ? 'bad' : n <= 3 ? 'warn' : 'off'
  const text = n < 0 ? `${-n} d overdue` : n === 0 ? 'due today' : `${n} d left`
  return <Pill tone={tone} title={date}><CalendarClock size={11}/>{text}</Pill>
}
function Progress({ done, total }: { done: number, total: number }) {
  const pct = total ? Math.round(100 * done / total) : 0
  return <div>
    <div className="mb-1 flex justify-between text-[11px] text-slate-400"><span>{total ? `${done} of ${total} goals done` : 'No goals yet'}</span><span>{total ? `${pct}%` : ''}</span></div>
    <div className="h-1.5 rounded-full bg-slate-800"><div className="h-1.5 rounded-full bg-emerald-500 transition-all" style={{ width: `${pct}%` }}/></div>
  </div>
}
const when = (ts: number) => new Date(ts * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })

export function ProjectsPage() {
  const [items, setItems] = useState<Summary[]>([])
  const [open, setOpen] = useState<string | null>(null)
  const [form, setForm] = useState<Form | null>(null)
  const [editing, setEditing] = useState<string | null>(null)
  const [cols, setCols] = useState<{ id: string, name: string }[]>([])
  const [agents, setAgents] = useState<{ id: string, name: string }[]>([])
  const [filter, setFilter] = useState<'active' | 'all' | 'done'>('active')
  const { error, run } = useError()

  const load = useCallback(() => run(async () => {
    const [p, c, a] = await Promise.all([call('/projects'), call('/knowledge/collections'), call('/agents')])
    setItems(p.projects); setCols(c.collections)
    setAgents(a.agents.filter((x: { enabled: boolean }) => x.enabled))
  }), [run])
  useEffect(() => { void load() }, [load])

  const save = () => run(async () => {
    if (!form) return
    const r = await call(editing ? `/projects/${editing}` : '/projects', { method: editing ? 'PUT' : 'POST', body: JSON.stringify(form) })
    setForm(null); setEditing(null); await load(); setOpen(r.id)
  })

  const startEdit = (p: Summary & { notes?: string }) => {
    setEditing(p.id)
    setForm({ name: p.name, description: p.description, goal: p.goal, folder: p.folder, deadline: p.deadline ?? '',
      notes: p.notes ?? '', collections: p.collections, agents: p.agents, status: p.status })
  }

  const shown = items.filter(p => filter === 'all' || (filter === 'done' ? p.status === 'done' : p.status !== 'done'))
  const toggle = (list: string[], v: string) => list.includes(v) ? list.filter(x => x !== v) : [...list, v]

  if (form) return <div className="space-y-5 text-sm">
    <ErrorLine error={error}/>
    <Section icon={<FolderKanban size={17} className="text-cyan-400"/>} title={editing ? 'Edit project' : 'New project'}
      subtitle="A project ties together a goal, a deadline, a folder on this Mac, knowledge collections and agents. Agents started from a project work in its folder, search its knowledge and see its open goals.">
      <div className="grid gap-3">
        <div className="grid gap-3 md:grid-cols-3">
          <label className="grid gap-1 text-xs text-slate-400 md:col-span-2">Name
            <input className="os-field text-sm" value={form.name} onChange={e => setForm({ ...form, name: e.target.value })} placeholder="e.g. DashX website relaunch"/></label>
          <label className="grid gap-1 text-xs text-slate-400">Deadline
            <input className="os-field text-sm" type="date" value={form.deadline} onChange={e => setForm({ ...form, deadline: e.target.value })}/></label>
        </div>
        <label className="grid gap-1 text-xs text-slate-400">Main goal
          <input className="os-field text-sm" value={form.goal} onChange={e => setForm({ ...form, goal: e.target.value })} placeholder="What does done look like?"/></label>
        <label className="grid gap-1 text-xs text-slate-400">Description
          <textarea className="os-field text-sm" rows={2} value={form.description} onChange={e => setForm({ ...form, description: e.target.value })}/></label>
        <label className="grid gap-1 text-xs text-slate-400">Folder on this Mac (optional)
          <input className="os-field text-sm" value={form.folder} onChange={e => setForm({ ...form, folder: e.target.value })} placeholder="~/Documents/my-project"/></label>
        <div className="grid gap-3 md:grid-cols-2">
          <div><div className="mb-1 text-xs text-slate-400">Agents on this project</div>
            <div className="flex flex-wrap gap-2">{agents.map(a => <button key={a.id} type="button" onClick={() => setForm({ ...form, agents: toggle(form.agents, a.id) })}
              className={`rounded-full border px-2.5 py-1 text-xs ${form.agents.includes(a.id) ? 'border-cyan-600 bg-cyan-500/15 text-cyan-200' : 'border-slate-700 text-slate-400'}`}>{a.name}</button>)}</div></div>
          <div><div className="mb-1 text-xs text-slate-400">Knowledge</div>
            <div className="flex flex-wrap gap-2">{cols.length === 0 && <span className="text-xs text-slate-500">No collections yet (Brain / Knowledge).</span>}
              {cols.map(c => <button key={c.id} type="button" onClick={() => setForm({ ...form, collections: toggle(form.collections, c.id) })}
                className={`rounded-full border px-2.5 py-1 text-xs ${form.collections.includes(c.id) ? 'border-violet-600 bg-violet-500/15 text-violet-200' : 'border-slate-700 text-slate-400'}`}>{c.name}</button>)}</div></div>
        </div>
        {editing && <div><div className="mb-1 text-xs text-slate-400">Status</div>
          <Segmented value={form.status} onChange={v => setForm({ ...form, status: v })}
            options={[{ value: 'active', label: 'Active' }, { value: 'paused', label: 'Paused' }, { value: 'done', label: 'Done' }]}/></div>}
        <div className="flex justify-end gap-2">
          <button className="os-action" onClick={() => { setForm(null); setEditing(null) }}>Cancel</button>
          <button className="os-primary" disabled={!form.name.trim()} onClick={() => void save()}><Save size={14}/> Save</button>
        </div>
      </div>
    </Section>
  </div>

  if (open) return <ProjectView id={open} agents={agents} onBack={() => { setOpen(null); void load() }}
    onEdit={startEdit} onDeleted={() => { setOpen(null); void load() }}/>

  return <div className="space-y-5 text-sm">
    <ErrorLine error={error}/>
    <Section icon={<FolderKanban size={17} className="text-cyan-400"/>} title="Projects"
      subtitle="Goals, deadlines, agents, knowledge and results in one place."
      right={<div className="flex items-center gap-2">
        <Segmented value={filter} onChange={setFilter} options={[{ value: 'active', label: 'Open' }, { value: 'done', label: 'Done' }, { value: 'all', label: 'All' }]}/>
        <button className="os-primary" onClick={() => { setEditing(null); setForm({ ...EMPTY }) }}><Plus size={14}/> New project</button>
      </div>}>
      {shown.length === 0
        ? <p className="text-slate-400">{items.length ? 'Nothing here.' : 'No projects yet. Create one to give your agents a goal, a folder and a deadline.'}</p>
        : <div className="grid gap-3 md:grid-cols-2 2xl:grid-cols-3">
          <More key={filter} first={6} items={shown}>{p => {
            const running = (p.tasks.running ?? 0) + (p.tasks.waiting_children ?? 0) + (p.tasks.queued ?? 0)
            return <button key={p.id} onClick={() => setOpen(p.id)}
              className="rounded-xl border border-slate-800 bg-slate-950/30 p-4 text-left transition hover:border-cyan-700">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0"><div className="truncate font-medium text-slate-100">{p.name}</div>
                  <div className="mt-0.5 line-clamp-2 text-xs text-slate-400">{p.goal || p.description || 'No goal set'}</div></div>
                <Pill tone={STATUS_PILL[p.status].tone}>{STATUS_PILL[p.status].label}</Pill>
              </div>
              <div className="mt-3"><Progress done={p.goals_done} total={p.goals_total}/></div>
              <div className="mt-3 flex flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
                {p.status !== 'done' && <DueBadge date={p.deadline}/>}
                {running > 0 && <Pill tone="info">{running} running</Pill>}
                {(p.tasks.waiting_approval ?? 0) > 0 && <Pill tone="warn">{p.tasks.waiting_approval} need your OK</Pill>}
                <span>{p.tasks.completed ?? 0} results</span>
                <span>· {p.spend ? money(p.spend.cost, p.currency) : `0 ${p.currency}`} (30 d)</span>
              </div>
            </button>
          }}</More>
        </div>}
    </Section>
  </div>
}

function ProjectView({ id, agents, onBack, onEdit, onDeleted }: {
  id: string, agents: { id: string, name: string }[], onBack: () => void,
  onEdit: (p: Detail) => void, onDeleted: () => void,
}) {
  const [d, setD] = useState<Detail | null>(null)
  const [tab, setTab] = useState<'goals' | 'results' | 'activity' | 'notes'>('goals')
  const [goalText, setGoalText] = useState('')
  const [goalDue, setGoalDue] = useState('')
  const [editGoal, setEditGoal] = useState<Goal | null>(null)
  const [taskText, setTaskText] = useState('')
  const [taskAgent, setTaskAgent] = useState('supervisor')
  const [notes, setNotes] = useState<string | null>(null)
  const [openTask, setOpenTask] = useState<string | null>(null)
  const { error, run } = useError()

  const load = useCallback(() => run(async () => {
    const r: Detail = await call(`/projects/${id}`)
    setD(r)
  }), [id, run])
  usePoll(load, 8000, [id])
  useEffect(() => { if (d?.agents[0]) setTaskAgent(d.agents[0]) }, [d?.id])  // eslint-disable-line react-hooks/exhaustive-deps

  if (!d) return <div className="space-y-3"><ErrorLine error={error}/><p className="text-sm text-slate-400">Loading project…</p></div>

  const addGoal = () => run(async () => {
    await call(`/projects/${id}/goals`, { method: 'POST', body: JSON.stringify({ text: goalText, due: goalDue }) })
    setGoalText(''); setGoalDue(''); await load()
  })
  const putGoal = (g: Goal) => run(async () => {
    await call(`/projects/${id}/goals/${g.id}`, { method: 'PUT', body: JSON.stringify({ text: g.text, due: g.due, done: g.done }) })
    setEditGoal(null); await load()
  })
  const startTask = () => run(async () => {
    await call(`/projects/${id}/tasks`, { method: 'POST', body: JSON.stringify({ input: taskText, agent_id: taskAgent }) })
    setTaskText(''); setTab('results'); await load()
  })
  const saveNotes = () => run(async () => {
    await call(`/projects/${id}`, { method: 'PUT', body: JSON.stringify({
      name: d.name, description: d.description, goal: d.goal, folder: d.folder, deadline: d.deadline ?? '', notes: notes ?? '',
      collections: d.collections, agents: d.agents, status: d.status }) })
    setNotes(null); await load()
  })

  const goals = [...d.goals].sort((a, b) => Number(a.done) - Number(b.done) || (a.due || '9999').localeCompare(b.due || '9999'))
  const results = d.tasks.filter(t => t.status === 'completed').length
  const budget = d.budgets[0]

  return <div className="space-y-5 text-sm">
    <ErrorLine error={error}/>
    <div className="flex flex-wrap items-center justify-between gap-3">
      <button className="text-xs text-slate-400 hover:text-slate-200" onClick={onBack}>← All projects</button>
      <div className="flex gap-2">
        <button className="os-action" onClick={() => onEdit(d)}><Pencil size={14}/> Edit</button>
        <ConfirmButton danger question="Delete this project? Files and results stay." onConfirm={() => void run(async () => { await call(`/projects/${id}`, { method: 'DELETE' }); onDeleted() })}>
          <Trash2 size={14}/></ConfirmButton>
      </div>
    </div>

    <section className="os-panel p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="flex items-center gap-2 text-lg font-semibold"><FolderKanban size={18} className="text-cyan-400"/>{d.name}</h2>
          {d.goal && <p className="mt-1 flex items-center gap-1.5 text-slate-300"><Target size={14} className="text-emerald-400"/>{d.goal}</p>}
          {d.description && <p className="mt-1 max-w-3xl text-xs text-slate-400">{d.description}</p>}
        </div>
        <div className="flex items-center gap-2"><DueBadge date={d.deadline} done={d.status === 'done'}/><Pill tone={STATUS_PILL[d.status].tone}>{STATUS_PILL[d.status].label}</Pill></div>
      </div>
      <div className="mt-4"><Progress done={d.goals_done} total={d.goals_total}/></div>
      <div className="mt-4 grid grid-cols-2 gap-3 xl:grid-cols-4">
        <Stat icon={<CalendarClock size={12}/>} label="Deadline" value={d.deadline || '—'}
          hint={d.deadline && d.status !== 'done' ? (() => { const n = daysLeft(d.deadline)!; return n < 0 ? `${-n} days overdue` : `${n} days left` })() : undefined}
          tone={d.deadline && d.status !== 'done' && daysLeft(d.deadline)! < 0 ? 'bad' : undefined}/>
        <Stat icon={<ListChecks size={12}/>} label="AI results" value={results} hint={`${d.tasks.length} tasks in total`}/>
        <Stat icon={<CircleDollarSign size={12}/>} label="Spend (30 days)" value={money(d.spend?.cost ?? 0, d.currency)}
          hint={d.spend ? `${d.spend.requests} requests` : 'nothing yet'}/>
        <Stat icon={<CircleDollarSign size={12}/>} label="Budget" value={budget ? `${Math.round(budget.used * 100)}% used` : 'none'}
          tone={budget?.exceeded ? 'bad' : budget && budget.used > 0.8 ? 'warn' : undefined}
          hint={budget ? `${money(budget.spent_cost, budget.spent_currency)} of ${budget.limit_cost ?? '∞'} this ${budget.period}`
            : <button className="text-indigo-300 hover:underline" onClick={() => go('Usage & Costs')}>Set one in Usage & Costs</button>}/>
      </div>
      <div className="mt-4 flex flex-wrap gap-x-6 gap-y-1 text-xs text-slate-400">
        <span className="flex items-center gap-1"><FolderOpen size={13}/>{d.folder || 'own workspace folder'}</span>
        <span>Agents: {d.agents_info.map(a => a.name).join(', ') || 'Supervisor decides'}</span>
        <span>Knowledge: {d.collections_info.map(c => c.name).join(', ') || 'none'}</span>
      </div>
    </section>

    <section className="os-panel p-5">
      <h3 className="mb-2 flex items-center gap-2 font-semibold"><Play size={15} className="text-cyan-400"/> Give the project team a task</h3>
      <div className="flex flex-col gap-2 md:flex-row">
        <select className="os-field md:w-56" value={taskAgent} onChange={e => setTaskAgent(e.target.value)} aria-label="Agent">
          {agents.map(a => <option key={a.id} value={a.id}>{a.name}</option>)}
        </select>
        <input className="os-field flex-1" placeholder="e.g. Check the pricing page for broken links and write a short report"
          value={taskText} onChange={e => setTaskText(e.target.value)} onKeyDown={e => { if (e.key === 'Enter' && taskText.trim()) void startTask() }}/>
        <button className="os-primary" disabled={!taskText.trim()} onClick={() => void startTask()}><Play size={14}/> Start</button>
      </div>
      <p className="mt-1.5 text-[11px] text-slate-500">The agent works in the project folder, searches its knowledge and sees the goal, deadline and open goals.</p>
    </section>

    <Segmented value={tab} onChange={setTab} options={[
      { value: 'goals', label: `Goals (${d.goals_done}/${d.goals_total})` }, { value: 'results', label: `Tasks & results (${d.tasks.length})` },
      { value: 'activity', label: 'Activity' }, { value: 'notes', label: 'Notes' }]}/>

    {tab === 'goals' && <Section icon={<Target size={16} className="text-emerald-400"/>} title="Goals and milestones">
      <div className="mb-3 flex flex-col gap-2 md:flex-row">
        <input className="os-field flex-1" placeholder="New goal, e.g. Pricing page live" value={goalText}
          onChange={e => setGoalText(e.target.value)} onKeyDown={e => { if (e.key === 'Enter' && goalText.trim()) void addGoal() }}/>
        <input className="os-field md:w-44" type="date" value={goalDue} onChange={e => setGoalDue(e.target.value)} aria-label="Due date"/>
        <button className="os-action" disabled={!goalText.trim()} onClick={() => void addGoal()}><Plus size={14}/> Add goal</button>
      </div>
      {goals.length === 0 ? <p className="text-slate-400">No goals yet. Break the main goal into milestones with due dates.</p>
        : <ul className="divide-y divide-slate-800/70">
          <More as="li" tail items={goals}>{g => editGoal?.id === g.id
            ? <li key={g.id} className="flex flex-col gap-2 py-2 md:flex-row">
              <input className="os-field flex-1" value={editGoal.text} onChange={e => setEditGoal({ ...editGoal, text: e.target.value })}/>
              <input className="os-field md:w-44" type="date" value={editGoal.due} onChange={e => setEditGoal({ ...editGoal, due: e.target.value })}/>
              <button className="os-action" onClick={() => setEditGoal(null)}><X size={14}/></button>
              <button className="os-action" disabled={!editGoal.text.trim()} onClick={() => void putGoal(editGoal)}><Save size={14}/> Save</button>
            </li>
            : <li key={g.id} className="group flex items-center justify-between gap-3 py-2">
              <button className="flex min-w-0 items-center gap-2 text-left" onClick={() => void putGoal({ ...g, done: !g.done })} title={g.done ? 'Mark as not done' : 'Mark as done'}>
                {g.done ? <CheckCircle2 size={18} className="shrink-0 text-emerald-400"/> : <Circle size={18} className="shrink-0 text-slate-500"/>}
                <span className={g.done ? 'text-slate-500 line-through' : ''}>{g.text}</span>
              </button>
              <span className="flex shrink-0 items-center gap-2">
                <DueBadge date={g.due} done={g.done}/>
                <span className="flex gap-1 opacity-0 transition group-hover:opacity-100">
                  <button className="os-icon-button" title="Edit" onClick={() => setEditGoal(g)}><Pencil size={13}/></button>
                  <button className="os-icon-button" title="Delete" onClick={() => void run(async () => { await call(`/projects/${id}/goals/${g.id}`, { method: 'DELETE' }); await load() })}><Trash2 size={13}/></button>
                </span>
              </span>
            </li>}</More>
        </ul>}
    </Section>}

    {tab === 'results' && <Section icon={<ListChecks size={16} className="text-cyan-400"/>} title="Tasks and AI results"
      right={<button className="os-action" onClick={() => go('Activity & Runs')}>Open Activity & Runs</button>}>
      {d.tasks.length === 0 ? <p className="text-slate-400">No tasks yet. Start one above.</p>
        : <ul className="space-y-2">
          <More as="li" items={d.tasks}>{t => <li key={t.id} className="rounded-lg border border-slate-800 p-3">
            <button className="flex w-full items-start justify-between gap-3 text-left" onClick={() => setOpenTask(openTask === t.id ? null : t.id)}>
              <div className="min-w-0"><div className="font-medium">{t.title}</div>
                <div className="text-xs text-slate-500">{t.agent}{t.helpers ? ` + ${t.helpers} helper task(s)` : ''} · {new Date(t.created_at).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}</div></div>
              <Pill tone={TASK_PILL[t.status]?.tone ?? 'off'}>{TASK_PILL[t.status]?.label ?? t.status}</Pill>
            </button>
            {openTask === t.id && <div className="mt-3 border-t border-slate-800 pt-3">
              {t.result ? <Markdown text={t.result}/> : t.error ? <p className="text-rose-300">{t.error}</p>
                : <p className="text-slate-400">No result yet.</p>}
            </div>}
          </li>}</More>
        </ul>}
    </Section>}

    {tab === 'activity' && <Section icon={<History size={16} className="text-violet-400"/>} title="Activity history">
      {d.activity.length === 0 ? <p className="text-slate-400">Nothing yet.</p>
        : <ol className="relative ml-2 border-l border-slate-800">
          <More as="li" items={d.activity}>{(a, i) => <li key={i} className="mb-3 ml-4">
            <span className={`absolute -left-[5px] mt-1.5 h-2.5 w-2.5 rounded-full ${a.kind === 'goal_done' || a.kind === 'task_completed' ? 'bg-emerald-500'
              : a.kind === 'task_failed' ? 'bg-rose-500' : a.kind === 'task' ? 'bg-cyan-500' : 'bg-slate-500'}`}/>
            <div className="text-slate-200">{a.text}</div>
            <div className="text-[11px] text-slate-500">{when(a.ts)}</div>
          </li>}</More>
        </ol>}
    </Section>}

    {tab === 'notes' && <Section icon={<FileText size={16} className="text-amber-400"/>} title="Notes and documentation"
      subtitle="Decisions, links, requirements. Markdown works."
      right={notes === null
        ? <button className="os-action" onClick={() => setNotes(d.notes ?? '')}><Pencil size={14}/> Edit</button>
        : <div className="flex gap-2"><button className="os-action" onClick={() => setNotes(null)}>Cancel</button>
          <button className="os-primary" onClick={() => void saveNotes()}><Save size={14}/> Save</button></div>}>
      {notes !== null
        ? <textarea className="os-field min-h-[320px] w-full font-mono text-xs" value={notes} onChange={e => setNotes(e.target.value)}/>
        : d.notes ? <Markdown text={d.notes}/> : <p className="text-slate-400">No notes yet.</p>}
    </Section>}
  </div>
}
