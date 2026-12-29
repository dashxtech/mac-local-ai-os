// Mission Control widgets: chip & thermals, agents, recent jobs, costs and alerts,
// plus the layout (which widgets show, in which order) saved in this browser.
import { useState } from 'react'
import type { ReactNode } from 'react'
import {
  Activity, AlertTriangle, ArrowDown, ArrowUp, Bot, CheckCircle2, CircleDollarSign,
  Cpu, Eye, EyeOff, Flame, LayoutGrid, ListChecks, ShieldCheck, Thermometer, Zap,
} from 'lucide-react'
import { call, money, usePoll } from '../lib/api'
import { go } from '../lib/nav'
import { Pill, Stat } from './ui'

type Obj = Record<string, unknown>
const obj = (v: unknown): Obj => (v && typeof v === 'object' && !Array.isArray(v) ? v as Obj : {})
const num = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) ? v : null)
const fmt = (v: unknown, unit = '', digits = 0) => {
  const n = num(v)
  return n === null ? '—' : `${n.toFixed(digits)}${unit}`
}

function ago(when?: string | number | null) {
  if (when === undefined || when === null || when === '') return ''
  const t = typeof when === 'number' ? when * 1000 : Date.parse(when)
  if (!Number.isFinite(t)) return ''
  const s = Math.max(0, (Date.now() - t) / 1000)
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)} min ago`
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`
  return `${Math.floor(s / 86400)} d ago`
}

function Box({ icon, title, page, children }: { icon: ReactNode, title: string, page?: string, children: ReactNode }) {
  return <section className="os-panel flex min-h-[210px] flex-col p-5 text-sm">
    <div className="mb-3 flex items-center justify-between gap-2">
      <h2 className="flex items-center gap-2 font-semibold">{icon} {title}</h2>
      {page && <button className="text-xs text-indigo-300 hover:underline" onClick={() => go(page)}>Open {page}</button>}
    </div>
    <div className="flex-1">{children}</div>
  </section>
}

// ---- chip & thermals (from the live telemetry the page already has) -----------

export function ChipWidget({ smc, power }: { smc: Obj, power: Obj }) {
  const sensors = obj(smc.metrics)
  const sensor = (k: string) => obj(sensors[k]).value
  const gpu = obj(power.gpu)
  const watts = obj(power.power)
  const pressure = typeof power.thermal_pressure === 'string' ? power.thermal_pressure : ''
  const hot = (num(sensor('cpu_temperature')) ?? 0) >= 95 || (num(sensor('gpu_temperature')) ?? 0) >= 95
  return <Box icon={<Cpu size={16} className="text-sky-400"/>} title="Chip & thermals" page="Hardware">
    <div className="grid grid-cols-2 gap-2">
      <Stat icon={<Activity size={12}/>} label="GPU busy" value={fmt(gpu.active_percent, '%')}
        hint={num(gpu.frequency_mhz) !== null ? `${fmt(gpu.frequency_mhz)} MHz` : undefined}/>
      <Stat icon={<Zap size={12}/>} label="Chip power" value={fmt(watts.combined_w, ' W', 1)}
        hint={`CPU ${fmt(watts.cpu_w, ' W', 1)} · GPU ${fmt(watts.gpu_w, ' W', 1)}`}/>
      <Stat icon={<Thermometer size={12}/>} label="CPU temp" value={fmt(sensor('cpu_temperature'), ' °C')}
        tone={hot ? 'warn' : undefined}/>
      <Stat icon={<Flame size={12}/>} label="GPU temp" value={fmt(sensor('gpu_temperature'), ' °C')}
        tone={hot ? 'warn' : undefined}/>
    </div>
    {num(watts.combined_w) === null && <button className="mt-3 text-left text-xs text-amber-300 hover:underline" onClick={() => go('Hardware')}>
      GPU activity and chip power need a one-time setup. Open Hardware.</button>}
    <div className="mt-3 flex items-center gap-2 text-xs text-slate-400">
      Thermal state
      <Pill tone={!pressure ? 'off' : /nominal/i.test(pressure) ? 'ok' : /fair|moderate/i.test(pressure) ? 'warn' : 'bad'}>
        {pressure || 'no data'}
      </Pill>
    </div>
  </Box>
}

// ---- agents & recent jobs ----------------------------------------------------

type Task = { id: string, agent_id: string, title: string, status: string, created_at: string, finished_at?: string | null, error?: string | null }
type Runtime = { counts: Record<string, number>, pending_approvals: number, workers: number }
type AgentInfo = { id: string, name: string }

const STATUS: Record<string, { label: string, tone: 'ok' | 'warn' | 'bad' | 'off' | 'info' | 'violet' }> = {
  queued: { label: 'Queued', tone: 'off' },
  running: { label: 'Running', tone: 'info' },
  waiting_approval: { label: 'Needs your OK', tone: 'warn' },
  waiting_children: { label: 'Waiting for team', tone: 'violet' },
  completed: { label: 'Done', tone: 'ok' },
  failed: { label: 'Failed', tone: 'bad' },
  cancelled: { label: 'Cancelled', tone: 'off' },
}

function useAgents() {
  const [runtime, setRuntime] = useState<Runtime | null>(null)
  const [tasks, setTasks] = useState<Task[]>([])
  const [names, setNames] = useState<Record<string, string>>({})
  const [error, setError] = useState('')
  usePoll(async () => {
    try {
      const [r, t, a] = await Promise.all([
        call('/agents/runtime'), call('/agents/tasks?roots=true&limit=6'), call('/agents'),
      ])
      setRuntime(r)
      setTasks(t.tasks ?? [])
      setNames(Object.fromEntries((a.agents ?? []).map((x: AgentInfo) => [x.id, x.name])))
      setError('')
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }, 5000)
  return { runtime, tasks, names, error }
}

export function AgentsWidget() {
  const { runtime, names, error, tasks } = useAgents()
  const c = runtime?.counts ?? {}
  const active = tasks.filter(t => ['running', 'waiting_approval', 'waiting_children', 'queued'].includes(t.status))
  return <Box icon={<Bot size={16} className="text-violet-400"/>} title="Agents at work" page="Agents">
    {error ? <p className="text-xs text-slate-400">Agent runtime not reachable.</p> : <>
      <div className="grid grid-cols-3 gap-2">
        <Stat label="Running" value={(c.running ?? 0) + (c.waiting_children ?? 0)} tone={(c.running ?? 0) ? 'info' : undefined}/>
        <Stat label="Queued" value={c.queued ?? 0}/>
        <Stat label="Need your OK" value={runtime?.pending_approvals ?? 0}
          tone={(runtime?.pending_approvals ?? 0) ? 'warn' : undefined}/>
      </div>
      <ul className="mt-3 space-y-1.5 text-xs">
        {active.length === 0 && <li className="text-slate-400">No agent is working right now.</li>}
        {active.slice(0, 3).map(t => (
          <li key={t.id} className="flex items-center justify-between gap-2">
            <span className="truncate"><span className="text-slate-400">{names[t.agent_id] ?? t.agent_id}:</span> {t.title}</span>
            <Pill tone={STATUS[t.status]?.tone ?? 'off'}>{STATUS[t.status]?.label ?? t.status}</Pill>
          </li>
        ))}
      </ul>
      {(runtime?.pending_approvals ?? 0) > 0 &&
        <button className="mt-3 text-xs text-amber-300 hover:underline" onClick={() => go('Approvals')}>Review approvals</button>}
    </>}
  </Box>
}

export function JobsWidget() {
  const { tasks, names, error } = useAgents()
  return <Box icon={<ListChecks size={16} className="text-emerald-400"/>} title="Recent jobs" page="Activity & Runs">
    {error ? <p className="text-xs text-slate-400">Agent runtime not reachable.</p>
      : tasks.length === 0 ? <p className="text-xs text-slate-400">No jobs yet. Ask something in the Hub.</p>
        : <ul className="space-y-2 text-xs">
          {tasks.map(t => (
            <li key={t.id} className="flex items-center justify-between gap-2" title={t.error ?? undefined}>
              <div className="min-w-0">
                <div className="truncate">{t.title}</div>
                <div className="text-slate-500">{names[t.agent_id] ?? t.agent_id} · {ago(t.finished_at || t.created_at)}</div>
              </div>
              <Pill tone={STATUS[t.status]?.tone ?? 'off'}>{STATUS[t.status]?.label ?? t.status}</Pill>
            </li>
          ))}
        </ul>}
  </Box>
}

// ---- costs -------------------------------------------------------------------

type Bucket = { requests: number, cost: number, api: number, energy: number, prompt_tokens: number, completion_tokens: number }
type Costs = { total: Bucket, local: Bucket, cloud: Bucket, currency: string }

export function CostsWidget() {
  const [today, setToday] = useState<Costs | null>(null)
  const [month, setMonth] = useState<Costs | null>(null)
  const [error, setError] = useState('')
  usePoll(async () => {
    try {
      const [d, m] = await Promise.all([call('/costs?days=1'), call('/costs?days=30')])
      setToday(d); setMonth(m); setError('')
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }, 60000)
  const cur = month?.currency ?? 'USD'
  return <Box icon={<CircleDollarSign size={16} className="text-amber-400"/>} title="Costs" page="Usage & Costs">
    {error ? <p className="text-xs text-slate-400">Usage data not reachable.</p> : <>
      <div className="grid grid-cols-2 gap-2">
        <Stat label="Today" value={money(today?.total.cost, cur)} hint={`${today?.total.requests ?? 0} requests`}/>
        <Stat label="Last 30 days" value={money(month?.total.cost, cur)} hint={`${month?.total.requests ?? 0} requests`}/>
      </div>
      <div className="mt-3 space-y-1 text-xs text-slate-400">
        <div className="flex justify-between"><span>Local AI electricity (30 d)</span><span className="text-slate-200">{money(month?.local.energy, cur)}</span></div>
        <div className="flex justify-between"><span>Cloud APIs (30 d)</span><span className="text-slate-200">{money(month?.cloud.api, cur)}</span></div>
      </div>
    </>}
  </Box>
}

// ---- alerts ------------------------------------------------------------------

type Alert = { id: string, name: string, level: string, value: number | null, threshold: number | null, started: number, ended: number | null }

export function AlertsWidget() {
  const [alerts, setAlerts] = useState<Alert[]>([])
  const [error, setError] = useState('')
  usePoll(async () => {
    try { setAlerts((await call('/alerts')).alerts ?? []); setError('') } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }, 15000)
  const active = alerts.filter(a => a.ended === null)
  const recent = alerts.filter(a => a.ended !== null).slice(0, 3)
  return <Box icon={<AlertTriangle size={16} className="text-rose-400"/>} title="Alerts" page="Notifications">
    {error ? <p className="text-xs text-slate-400">Alerts not reachable.</p> : <>
      {active.length === 0
        ? <p className="flex items-center gap-2 text-sm text-emerald-300"><CheckCircle2 size={16}/> All clear: no active alerts.</p>
        : <ul className="space-y-1.5 text-xs">
          {active.slice(0, 4).map(a => (
            <li key={a.id} className="flex items-center justify-between gap-2">
              <span className="truncate">{a.name}</span>
              <Pill tone={a.level === 'critical' ? 'bad' : 'warn'}>{ago(a.started)}</Pill>
            </li>
          ))}
        </ul>}
      {recent.length > 0 && <div className="mt-3 text-xs text-slate-500">
        <div className="mb-1">Recently resolved</div>
        {recent.map(a => <div key={a.id} className="truncate">{a.name} · {ago(a.ended)}</div>)}
      </div>}
    </>}
  </Box>
}

// ---- layout ------------------------------------------------------------------

export type WidgetId = 'metrics' | 'chip' | 'agents' | 'jobs' | 'costs' | 'alerts' | 'activity' | 'engine'
export const WIDGETS: { id: WidgetId, label: string }[] = [
  { id: 'metrics', label: 'CPU, memory and storage' },
  { id: 'chip', label: 'Chip & thermals' },
  { id: 'agents', label: 'Agents at work' },
  { id: 'jobs', label: 'Recent jobs' },
  { id: 'costs', label: 'Costs' },
  { id: 'alerts', label: 'Alerts' },
  { id: 'activity', label: 'Live system activity chart' },
  { id: 'engine', label: 'AI engine and data sources' },
]
type Layout = { order: WidgetId[], hidden: WidgetId[] }
const KEY = 'laios.overview.layout'

function loadLayout(): Layout {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) || '{}') as Partial<Layout>
    const known = WIDGETS.map(w => w.id)
    const order = (raw.order ?? []).filter((id): id is WidgetId => known.includes(id as WidgetId))
    for (const id of known) if (!order.includes(id)) order.push(id)
    return { order, hidden: (raw.hidden ?? []).filter(id => known.includes(id)) }
  } catch { return { order: WIDGETS.map(w => w.id), hidden: [] } }
}

export function useLayout() {
  const [layout, setLayout] = useState<Layout>(loadLayout)
  const save = (next: Layout) => { setLayout(next); localStorage.setItem(KEY, JSON.stringify(next)) }
  return {
    layout,
    visible: layout.order.filter(id => !layout.hidden.includes(id)),
    toggle: (id: WidgetId) => save({ ...layout, hidden: layout.hidden.includes(id) ? layout.hidden.filter(x => x !== id) : [...layout.hidden, id] }),
    move: (id: WidgetId, dir: -1 | 1) => {
      const order = [...layout.order]
      const i = order.indexOf(id), j = i + dir
      if (j < 0 || j >= order.length) return
      ;[order[i], order[j]] = [order[j], order[i]]
      save({ ...layout, order })
    },
    reset: () => save({ order: WIDGETS.map(w => w.id), hidden: [] }),
  }
}

export function CustomizePanel({ ctl }: { ctl: ReturnType<typeof useLayout> }) {
  const [open, setOpen] = useState(false)
  return <div className="mb-4">
    <div className="flex justify-end">
      <button className="os-action" onClick={() => setOpen(!open)}><LayoutGrid size={15}/> {open ? 'Done' : 'Customize'}</button>
    </div>
    {open && <div className="os-panel mt-3 p-4 text-sm">
      <p className="mb-3 text-xs text-slate-400">Choose which widgets Mission Control shows and in what order. Saved in this browser.</p>
      <ul className="grid gap-1.5 sm:grid-cols-2">
        {ctl.layout.order.map((id, i) => {
          const hidden = ctl.layout.hidden.includes(id)
          return <li key={id} className="flex items-center justify-between gap-2 rounded-lg border border-slate-800 px-3 py-1.5">
            <span className={hidden ? 'text-slate-500 line-through' : ''}>{WIDGETS.find(w => w.id === id)?.label}</span>
            <span className="flex gap-1">
              <button className="os-icon-button" title="Move up" disabled={i === 0} onClick={() => ctl.move(id, -1)}><ArrowUp size={13}/></button>
              <button className="os-icon-button" title="Move down" disabled={i === ctl.layout.order.length - 1} onClick={() => ctl.move(id, 1)}><ArrowDown size={13}/></button>
              <button className="os-icon-button" title={hidden ? 'Show' : 'Hide'} onClick={() => ctl.toggle(id)}>{hidden ? <EyeOff size={13}/> : <Eye size={13}/>}</button>
            </span>
          </li>
        })}
      </ul>
      <button className="mt-3 flex items-center gap-1 text-xs text-slate-400 hover:text-slate-200" onClick={ctl.reset}><ShieldCheck size={13}/> Reset to default</button>
    </div>}
  </div>
}
