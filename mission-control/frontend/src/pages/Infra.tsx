// Phase 8 (169): history charts, energy, services & logs, backups, nodes, alerts.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ink } from '../lib/chartTheme'
import type { ReactNode } from 'react'
import ReactECharts from 'echarts-for-react'
import {
  Activity, AlertTriangle, Archive, BellRing, Check, CheckCircle2, ChevronDown, ChevronRight, Clock,
  Copy, Cpu, Download, HardDrive, Lock, Network, Pencil, Play, Plus, Power, RefreshCw, RotateCcw,
  Save, ScrollText, Search, Server, ShieldCheck, Square, Trash2, X, XCircle, Zap,
} from 'lucide-react'
import { ensureSession } from '../lib/session'
import { usePoll } from '../lib/api'
import { AddNode, EngineLocalOnly } from '../components/AddNode'
import { NodeMemory } from '../components/NodeMemory'
import type { NodeMemoryT } from '../components/NodeMemory'
import { More } from '../components/More'
import { CopyLine } from '../components/CopyLine'
import { UpdateLine, useUpdates, type Updates } from '../components/Updates'

async function call(path: string, init: RequestInit = {}) {
  await ensureSession()
  const r = await fetch('/api/v1' + path, {
    ...init, cache: 'no-store',
    headers: init.body ? { 'Content-Type': 'application/json' } : {},
  })
  if (r.status === 204) return {}
  const data = await r.json().catch(() => ({}))
  if (!r.ok) {
    const d = data.detail
    throw new Error(typeof d === 'string' ? d : Array.isArray(d) ? d.map((x: { msg?: string }) => x.msg).join(', ') : `HTTP ${r.status}`)
  }
  return data
}

function useError() {
  const [error, setError] = useState('')
  const run = useCallback(async (fn: () => Promise<void>) => {
    setError('')
    try { await fn() } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }, [])
  return { error, run, setError }
}

function ErrorLine({ error }: { error: string }) {
  return error
    ? <div className="flex items-start gap-2 rounded-lg border border-rose-800 bg-rose-950/30 p-2 text-sm text-rose-300">
      <AlertTriangle size={15} className="mt-0.5 shrink-0"/>{error}</div>
    : null
}



// ---- formatting -----------------------------------------------------------------------

const bytes = (n?: number | null) => {
  if (n === undefined || n === null) return '—'
  const u = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0; let v = n
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++ }
  return `${v >= 100 || i === 0 ? v.toFixed(0) : v.toFixed(1)} ${u[i]}`
}
const duration = (s?: number | null) => {
  if (s === undefined || s === null) return '—'
  if (s < 60) return `${Math.round(s)} s`
  if (s < 3600) return `${Math.round(s / 60)} min`
  if (s < 86400) return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`
  return `${Math.floor(s / 86400)} d ${Math.round((s % 86400) / 3600)} h`
}
const ago = (t?: number | string | null) => {
  if (!t) return 'never'
  const ms = typeof t === 'number' ? t * 1000 : Date.parse(t)
  const s = (Date.now() - ms) / 1000
  if (s < 0) return 'in ' + duration(-s)
  if (s < 45) return 'just now'
  return duration(s) + ' ago'
}
const when = (t?: number | string | null) => {
  if (!t) return '—'
  const d = new Date(typeof t === 'number' ? t * 1000 : t)
  return d.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}
const num = (v: number, unit = '') => {
  const s = Math.abs(v) >= 100 ? v.toFixed(0) : Math.abs(v) >= 10 ? v.toFixed(1) : v.toFixed(2)
  return unit ? `${s.replace(/\.0+$/, '')} ${unit}` : s.replace(/\.0+$/, '')
}

function Section({ icon, title, subtitle, right, children }: {
  icon: ReactNode, title: string, subtitle?: ReactNode, right?: ReactNode, children: ReactNode,
}) {
  return <section className="os-panel p-5 text-sm">
    <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 className="flex items-center gap-2 font-semibold">{icon} {title}</h2>
        {subtitle && <p className="mt-1 text-xs text-slate-400">{subtitle}</p>}
      </div>
      {right}
    </div>
    {children}
  </section>
}

function Stat({ label, value, hint, tone }: { label: string, value: ReactNode, hint?: ReactNode, tone?: 'ok' | 'warn' | 'bad' }) {
  const color = tone === 'ok' ? 'text-emerald-300' : tone === 'warn' ? 'text-amber-300' : tone === 'bad' ? 'text-rose-300' : 'text-slate-100'
  return <div className="rounded-xl border border-slate-800 bg-slate-950/40 p-3">
    <div className="text-[11px] uppercase tracking-wide text-slate-500">{label}</div>
    <div className={`mt-1 text-xl font-semibold ${color}`}>{value}</div>
    {hint && <div className="mt-0.5 text-xs text-slate-500">{hint}</div>}
  </div>
}

function Pill({ tone, children }: { tone: 'ok' | 'warn' | 'bad' | 'off' | 'info', children: ReactNode }) {
  const c = {
    ok: 'border-emerald-800 bg-emerald-950/40 text-emerald-300',
    warn: 'border-amber-800 bg-amber-950/40 text-amber-300',
    bad: 'border-rose-800 bg-rose-950/40 text-rose-300',
    off: 'border-slate-700 bg-slate-900 text-slate-400',
    info: 'border-cyan-800 bg-cyan-950/40 text-cyan-300',
  }[tone]
  return <span className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] ${c}`}>{children}</span>
}

function Toggle({ on, onChange, disabled, label }: { on: boolean, onChange: (v: boolean) => void, disabled?: boolean, label?: string }) {
  return <button type="button" disabled={disabled} onClick={() => onChange(!on)} title={label}
    className={`relative h-5 w-9 shrink-0 rounded-full transition disabled:opacity-40 ${on ? 'bg-cyan-500' : 'bg-slate-700'}`}>
    <span className={`absolute top-0.5 h-4 w-4 rounded-full bg-white transition ${on ? 'left-[18px]' : 'left-0.5'}`}/>
  </button>
}

/** Two-step button: first click asks, second click does it. No browser dialogs. */
function ConfirmButton({ onConfirm, children, question, danger, disabled }: {
  onConfirm: () => void, children: ReactNode, question: string, danger?: boolean, disabled?: boolean,
}) {
  const [asking, setAsking] = useState(false)
  if (!asking) return <button className="os-action" disabled={disabled} onClick={() => setAsking(true)}>{children}</button>
  return <span className={`inline-flex items-center gap-2 rounded-lg border px-2 py-1 text-xs ${danger ? 'border-rose-800 bg-rose-950/30 text-rose-200' : 'border-amber-800 bg-amber-950/30 text-amber-200'}`}>
    {question}
    <button className="rounded bg-white/10 px-2 py-0.5 hover:bg-white/20" onClick={() => { setAsking(false); onConfirm() }}>Yes</button>
    <button className="rounded px-1 py-0.5 text-slate-400 hover:text-white" onClick={() => setAsking(false)}>Cancel</button>
  </span>
}

// ---- 169A-E: history charts ---------------------------------------------------------------

type SeriesResp = { resolution: number, from: number, to: number, series: Record<string, number[][]>, meta: Record<string, { label: string, unit: string }> }

const RANGES = ['15m', '1h', '6h', '24h', '7d', '30d', '90d', '1y']
const RANGE_LABEL: Record<string, string> = { '15m': '15 min', '1h': '1 hour', '6h': '6 hours', '24h': '24 hours', '7d': '7 days', '30d': '30 days', '90d': '90 days', '1y': '1 year' }
const PALETTE = ['#22d3ee', '#a78bfa', '#f472b6', '#34d399', '#fbbf24', '#60a5fa']

const HISTORY_GROUPS: Record<string, { title: string, charts: { title: string, metrics: string[] }[] }> = {
  hardware: { title: 'Hardware history', charts: [
    { title: 'CPU & GPU load', metrics: ['cpu_percent', 'gpu_active_percent'] },
    { title: 'Temperatures', metrics: ['cpu_temp_c', 'gpu_temp_c', 'ssd_temp_c'] },
    { title: 'Power', metrics: ['power_total_w', 'power_gpu_w', 'power_cpu_w'] },
    { title: 'Fans', metrics: ['fan_0_rpm', 'fan_1_rpm'] },
  ] },
  memory: { title: 'Memory history', charts: [
    { title: 'Memory used', metrics: ['mem_used_percent'] },
    { title: 'Wired, model & KV cache', metrics: ['mem_wired_gib', 'model_fixed_gib', 'kv_cache_gib'] },
    { title: 'Compressed & swap', metrics: ['mem_compressed_gib', 'swap_used_gib'] },
    { title: 'Memory pressure', metrics: ['mem_pressure'] },
  ] },
  storage: { title: 'Storage history', charts: [
    { title: 'Disk throughput', metrics: ['disk_read_mibs', 'disk_write_mibs'] },
    { title: 'Free space', metrics: ['disk_free_gib'] },
    { title: 'SSD temperature', metrics: ['ssd_temp_c'] },
    { title: 'SSD wear', metrics: ['ssd_wear_percent'] },
  ] },
  ai: { title: 'AI engine history', charts: [
    { title: 'Requests', metrics: ['splash_active', 'splash_waiting'] },
    { title: 'GPU load', metrics: ['gpu_active_percent'] },
    { title: 'KV cache', metrics: ['kv_cache_gib'] },
    { title: 'GPU power', metrics: ['power_gpu_w'] },
  ] },
}

function axisTime(ts: number, span: number) {
  const d = new Date(ts * 1000)
  if (span <= 86400) return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  return d.toLocaleDateString([], { month: 'short', day: 'numeric' }) + (span <= 7 * 86400 ? ' ' + d.toLocaleTimeString([], { hour: '2-digit' }) : '')
}

function MetricChart({ title, data, metrics }: { title: string, data: SeriesResp, metrics: string[] }) {
  const present = useMemo(() => metrics.filter(m => (data.series[m] ?? []).length > 0), [metrics, data])
  const span = data.to - data.from
  const units = useMemo(() => [...new Set(present.map(m => data.meta[m]?.unit ?? ''))], [present, data])
  const option = useMemo(() => ({
    animation: false, backgroundColor: 'transparent',
    grid: { left: 46, right: 12, top: present.length > 1 ? 28 : 12, bottom: 24 },
    legend: present.length > 1 ? { top: 0, left: 0, icon: 'roundRect', itemWidth: 10, itemHeight: 4, textStyle: { color: ink().text, fontSize: 11 } } : undefined,
    tooltip: {
      trigger: 'axis', backgroundColor: '#0f172a', borderColor: '#334155', textStyle: { color: '#e2e8f0', fontSize: 12 },
      valueFormatter: (v: number) => v === null || v === undefined ? '—' : num(v, units.length === 1 ? units[0] : ''),
    },
    xAxis: {
      type: 'time', min: data.from * 1000, max: data.to * 1000,
      axisLabel: { color: ink().label, fontSize: 10, formatter: (v: number) => axisTime(v / 1000, span), hideOverlap: true },
      axisLine: { lineStyle: { color: ink().axis } }, splitLine: { show: false },
    },
    yAxis: {
      type: 'value', scale: true,
      axisLabel: { color: ink().label, fontSize: 10, formatter: (v: number) => num(v) + (units.length === 1 && units[0] === '%' ? '%' : '') },
      splitLine: { lineStyle: { color: ink().grid } },
    },
    series: present.flatMap((m, i) => {
      const pts = data.series[m]
      const color = PALETTE[i % PALETTE.length]
      const name = data.meta[m]?.label ?? m
      const line = {
        name, type: 'line', showSymbol: false, connectNulls: false, sampling: 'lttb',
        data: pts.map(p => [p[0] * 1000, p[1]]), lineStyle: { color, width: 1.6 }, itemStyle: { color },
        areaStyle: present.length === 1 ? { color: color + '18' } : undefined,
      }
      if (present.length > 1 || data.resolution < 60) return [line]
      // min/max band for single-metric charts on rolled-up data
      return [line,
        { name: 'min', type: 'line', stack: 'band' + m, showSymbol: false, silent: true, lineStyle: { opacity: 0 }, tooltip: { show: false },
          data: pts.map(p => [p[0] * 1000, p[2]]) },
        { name: 'range', type: 'line', stack: 'band' + m, showSymbol: false, silent: true, lineStyle: { opacity: 0 }, tooltip: { show: false },
          areaStyle: { color: color + '22' }, data: pts.map(p => [p[0] * 1000, p[3] - p[2]]) }]
    }),
  }), [data, present, span, units])

  const last = present.map(m => ({ m, v: data.series[m].at(-1)?.[1] }))
  return <div className="rounded-xl border border-slate-800 bg-slate-950/40 p-3">
    <div className="mb-1 flex items-baseline justify-between gap-2">
      <div className="text-xs font-medium text-slate-300">{title}</div>
      {present.length === 1 && last[0].v !== undefined &&
        <div className="text-sm font-semibold text-slate-100">{num(last[0].v, data.meta[present[0]]?.unit)}</div>}
    </div>
    {present.length === 0
      ? <div className="grid h-[170px] place-items-center text-xs text-slate-500">No samples yet for this range</div>
      : <ReactECharts option={option} style={{ height: 170 }} notMerge/>}
  </div>
}

export function HistoryPanel({ group }: { group: keyof typeof HISTORY_GROUPS }) {
  const cfg = HISTORY_GROUPS[group]
  const [range, setRange] = useState('24h')
  const [data, setData] = useState<SeriesResp | null>(null)
  const { error, run } = useError()
  const metrics = useMemo(() => [...new Set(cfg.charts.flatMap(c => c.metrics))].join(','), [cfg])

  usePoll(() => run(async () => {
    setData(await call(`/history?metrics=${metrics}&range=${range}`))
  }), range === '15m' || range === '1h' ? 15000 : 60000, [range, metrics])

  const res = data ? data.resolution : 0
  return <Section icon={<Clock size={17}/>} title={cfg.title}
    subtitle={<>Kept on this Mac in a local database. Raw samples for 2 days, then averaged per minute, 15 minutes and hour, so a year stays small.
      {data && <> Resolution: {res < 60 ? `${res} s` : res < 3600 ? `${res / 60} min` : `${res / 3600} h`}.</>}</>}
    right={<div className="flex flex-wrap gap-1">
      {RANGES.map(r => <button key={r} onClick={() => setRange(r)}
        className={`rounded-lg px-2.5 py-1 text-xs transition ${r === range ? 'bg-cyan-500/20 text-cyan-200 ring-1 ring-cyan-600' : 'text-slate-400 hover:bg-slate-800'}`}
        title={RANGE_LABEL[r]}>{r}</button>)}
    </div>}>
    <ErrorLine error={error}/>
    {data && <div className="grid gap-3 lg:grid-cols-2">
      {cfg.charts.map(c => <MetricChart key={c.title} title={c.title} data={data} metrics={c.metrics}/>)}
    </div>}
  </Section>
}

// ---- 169F: energy ----------------------------------------------------------------------------

type Energy = { daily: { day: string, kwh: number, chip_kwh: number, hours: number, cost: number }[], total_kwh: number, total_cost: number,
  today_kwh: number, price_per_kwh: number, price_is_default?: boolean, currency: string, overhead_w: number, hours_measured: number, power_setup?: string | null }

export function EnergyPanel() {
  const [days, setDays] = useState(30)
  const [e, setE] = useState<Energy | null>(null)
  const [edit, setEdit] = useState<{ price: string, currency: string, overhead: string } | null>(null)
  const { error, run } = useError()

  const load = useCallback(() => run(async () => { setE(await call(`/history/energy?days=${days}`)) }), [run, days])
  usePoll(load, 120000, [days])

  function save() {
    if (!edit) return
    void run(async () => {
      await call('/history/settings', { method: 'PUT', body: JSON.stringify({
        electricity_price_per_kwh: Number(edit.price.replace(',', '.')) || 0, currency: edit.currency.trim().toUpperCase() || 'USD',
        idle_overhead_w: Number(edit.overhead) || 0,
      }) })
      setEdit(null); await load()
    })
  }

  const cur = e?.currency ?? ''
  const avgDay = e && e.daily.length ? e.total_kwh / e.daily.length : 0
  const option = e && {
    animation: false, backgroundColor: 'transparent',
    grid: { left: 44, right: 44, top: 16, bottom: 26 },
    tooltip: { trigger: 'axis', backgroundColor: '#0f172a', borderColor: '#334155', textStyle: { color: '#e2e8f0', fontSize: 12 } },
    xAxis: { type: 'category', data: e.daily.map(d => new Date(d.day + 'T12:00').toLocaleDateString([], { month: 'short', day: 'numeric' })),
      axisLabel: { color: ink().label, fontSize: 10 }, axisLine: { lineStyle: { color: ink().axis } } },
    yAxis: [
      { type: 'value', axisLabel: { color: ink().label, fontSize: 10, formatter: '{value} kWh' }, splitLine: { lineStyle: { color: ink().grid } } },
      { type: 'value', axisLabel: { color: ink().label, fontSize: 10, formatter: `{value} ${cur}` }, splitLine: { show: false } },
    ],
    series: [
      { name: 'Chip (measured)', type: 'bar', stack: 'e', data: e.daily.map(d => d.chip_kwh), itemStyle: { color: '#22d3ee', borderRadius: [0, 0, 0, 0] }, barMaxWidth: 22 },
      { name: 'Rest of the Mac (estimate)', type: 'bar', stack: 'e', data: e.daily.map(d => +(d.kwh - d.chip_kwh).toFixed(4)), itemStyle: { color: '#164e63', borderRadius: [4, 4, 0, 0] }, barMaxWidth: 22 },
      { name: 'Cost', type: 'line', yAxisIndex: 1, data: e.daily.map(d => d.cost), showSymbol: false, lineStyle: { color: '#fbbf24', width: 1.5 }, itemStyle: { color: '#fbbf24' } },
    ],
  }

  return <Section icon={<Zap size={17}/>} title="Energy and electricity cost"
    subtitle={<>Chip power (CPU, GPU, Neural Engine) is measured by powermetrics; the rest of the Mac (SSD, fans, USB, network) is added as a fixed estimate of {e?.overhead_w ?? 15} W.</>}
    right={<div className="flex gap-1">{[7, 30, 90, 365].map(d => <button key={d} onClick={() => setDays(d)}
      className={`rounded-lg px-2.5 py-1 text-xs ${d === days ? 'bg-cyan-500/20 text-cyan-200 ring-1 ring-cyan-600' : 'text-slate-400 hover:bg-slate-800'}`}>{d === 365 ? '1 year' : `${d} days`}</button>)}</div>}>
    <ErrorLine error={error}/>
    {e && <>
      <div className="mb-4 grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="Today" value={`${num(e.today_kwh)} kWh`} hint={e.price_per_kwh ? `${(e.today_kwh * e.price_per_kwh).toFixed(2)} ${cur}` : 'set a price to see cost'}/>
        <Stat label={`Last ${days === 365 ? 'year' : days + ' days'}`} value={`${num(e.total_kwh)} kWh`} hint={e.price_per_kwh ? `${e.total_cost.toFixed(2)} ${cur}` : undefined}/>
        <Stat label="Average per day" value={`${num(avgDay)} kWh`} hint={e.price_per_kwh ? `≈ ${(avgDay * e.price_per_kwh * 30).toFixed(0)} ${cur} / month` : undefined}/>
        <div className="rounded-xl border border-slate-800 bg-slate-950/40 p-3">
          <div className="flex items-center justify-between text-[11px] uppercase tracking-wide text-slate-500">Price
            {!edit && <button className="text-slate-400 hover:text-white" onClick={() => setEdit({ price: e.price_is_default ? '' : String(e.price_per_kwh || ''), currency: e.currency, overhead: String(e.overhead_w) })}><Pencil size={12}/></button>}
          </div>
          {edit ? <div className="mt-1 grid gap-1.5">
            <div className="flex gap-1">
              <input className="os-field w-20 py-1 text-xs" placeholder="1.15" value={edit.price} onChange={ev => setEdit({ ...edit, price: ev.target.value })}/>
              <input className="os-field w-16 py-1 text-xs" value={edit.currency} onChange={ev => setEdit({ ...edit, currency: ev.target.value })}/>
              <span className="self-center text-xs text-slate-500">/ kWh</span>
            </div>
            <label className="flex items-center gap-1 text-[11px] text-slate-400">Rest of Mac
              <input className="os-field w-14 py-0.5 text-xs" value={edit.overhead} onChange={ev => setEdit({ ...edit, overhead: ev.target.value })}/> W</label>
            <div className="flex gap-1">
              <button className="os-action py-0.5 text-xs" onClick={save}><Save size={12}/> Save</button>
              <button className="os-action py-0.5 text-xs" onClick={() => setEdit(null)}>Cancel</button>
            </div>
          </div> : <div className="mt-1 text-xl font-semibold">{e.price_per_kwh ? `${e.price_per_kwh} ${cur}` : <span className="text-base text-amber-300">not set</span>}
            {e.price_is_default && <span className="ml-2 text-xs font-normal text-amber-300" title="A typical household price. Click the pencil to enter your own.">typical price, set yours</span>}
            <div className="text-xs font-normal text-slate-500">per kWh</div></div>}
        </div>
      </div>
      {e.daily.length === 0
        ? <div className="rounded-xl border border-dashed border-slate-800 p-6 text-center text-xs text-slate-500">
          {e.power_setup ? 'Power readings are not set up yet. Press Set up power readings at the top of this page.' : 'No power samples yet. The first ones appear a few minutes after the start.'}</div>
        : <ReactECharts option={option!} style={{ height: 230 }} notMerge/>}
    </>}
  </Section>
}

// ---- 169I: alerts -------------------------------------------------------------------------------

type Alert = { id: string, rule_id: string, name: string, level: string, metric: string, value: number, threshold: number, started: number, ended: number | null, acknowledged: boolean }
type Rule = { id: string, name: string, metric: string, op: string, threshold: number, for_seconds: number, level: string, enabled: boolean }

export function AlertsPanel() {
  const [alerts, setAlerts] = useState<Alert[]>([])
  const [rules, setRules] = useState<Rule[] | null>(null)
  const [metrics, setMetrics] = useState<{ id: string, label: string, unit: string }[]>([])
  const [editing, setEditing] = useState(false)
  const [saved, setSaved] = useState('')
  const { error, run } = useError()

  const loadAlerts = useCallback(() => run(async () => { setAlerts((await call('/alerts')).alerts) }), [run])
  usePoll(loadAlerts, 20000)
  useEffect(() => { void run(async () => { const r = await call('/alerts/rules'); setRules(r.rules); setMetrics(r.metrics) }) }, [run])

  const label = (m: string) => metrics.find(x => x.id === m)?.label ?? (m.startsWith('svc_') ? `${m.slice(4, -3)} answers its health check` : m)
  const unit = (m: string) => metrics.find(x => x.id === m)?.unit ?? ''
  const active = alerts.filter(a => a.ended === null)
  const past = alerts.filter(a => a.ended !== null)

  function ack(id: string) { void run(async () => { await call(`/alerts/${id}/ack`, { method: 'POST' }); await loadAlerts() }) }
  function setRule(i: number, patch: Partial<Rule>) { if (rules) setRules(rules.map((r, j) => j === i ? { ...r, ...patch } : r)); setSaved('') }
  function saveRules() {
    void run(async () => { setRules((await call('/alerts/rules', { method: 'PUT', body: JSON.stringify(rules) })).rules); setSaved('Rules saved. They apply from the next sample.') })
  }
  function resetRules() { void run(async () => { setRules((await call('/alerts/rules', { method: 'DELETE' })).rules); setSaved('Default rules restored.') }) }
  function addRule() {
    if (!rules) return
    setRules([...rules, { id: 'rule-' + Math.random().toString(36).slice(2, 8), name: 'New alert', metric: 'cpu_temp_c', op: '>', threshold: 90, for_seconds: 120, level: 'warning', enabled: true }])
    setEditing(true)
  }

  const AlertRow = ({ a }: { a: Alert }) => <li className="flex flex-wrap items-center gap-3 rounded-lg border border-slate-800 bg-slate-950/40 p-2.5">
    <span className={`grid h-7 w-7 place-items-center rounded-full ${a.ended ? 'bg-slate-800 text-slate-400' : a.level === 'critical' ? 'bg-rose-950 text-rose-300' : 'bg-amber-950 text-amber-300'}`}>
      {a.ended ? <CheckCircle2 size={15}/> : <BellRing size={15}/>}</span>
    <div className="min-w-0 flex-1">
      <div className="font-medium">{a.name}</div>
      <div className="text-xs text-slate-400">{a.metric.startsWith('svc_') ? 'Health check failing' : `${label(a.metric)} was ${num(a.value, unit(a.metric))} (limit ${a.threshold}${unit(a.metric) ? ' ' + unit(a.metric) : ''})`} ·
        {a.ended ? ` ${when(a.started)}, lasted ${duration(a.ended - a.started)}` : ` since ${ago(a.started)}`}</div>
    </div>
    {a.ended === null && (a.acknowledged ? <Pill tone="off">acknowledged</Pill>
      : <button className="os-action py-1 text-xs" onClick={() => ack(a.id)}><Check size={13}/> Acknowledge</button>)}
  </li>

  return <Section icon={<BellRing size={17}/>} title="Alerts"
    subtitle="Checked every 10 seconds against live readings. You get a macOS notification when an alert starts and when it clears."
    right={active.length ? <Pill tone="bad">{active.length} active</Pill> : <Pill tone="ok"><CheckCircle2 size={12}/> all clear</Pill>}>
    <ErrorLine error={error}/>
    {active.length > 0 && <ul className="mb-4 space-y-2">{active.map(a => <AlertRow key={a.id} a={a}/>)}</ul>}
    {past.length > 0 && <details className="mb-4">
      <summary className="cursor-pointer text-xs text-slate-400">Recent alerts ({past.length})</summary>
      <ul className="mt-2 space-y-2"><More as="li" items={past}>{a => <AlertRow key={a.id} a={a}/>}</More></ul>
    </details>}
    {active.length === 0 && past.length === 0 && <p className="mb-4 text-xs text-slate-500">No alerts so far.</p>}

    {rules && <div className="rounded-xl border border-slate-800">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-3 py-2">
        <span className="text-xs font-medium text-slate-300">Rules ({rules.filter(r => r.enabled).length} of {rules.length} on)</span>
        <div className="flex gap-2">
          {editing ? <>
            <button className="os-action py-1 text-xs" onClick={addRule}><Plus size={13}/> Add rule</button>
            <ConfirmButton question="Replace all rules with the defaults?" onConfirm={resetRules}><RotateCcw size={13}/> Defaults</ConfirmButton>
            <button className="os-action py-1 text-xs" onClick={() => { saveRules(); setEditing(false) }}><Save size={13}/> Save</button>
          </> : <button className="os-action py-1 text-xs" onClick={() => setEditing(true)}><Pencil size={13}/> Edit rules</button>}
        </div>
      </div>
      <ul className="divide-y divide-slate-800/70">
        <More as="li" first={editing ? rules.length : 5} items={rules}>{(r, i) => <li key={r.id} className="flex flex-wrap items-center gap-3 px-3 py-2">
          <Toggle on={r.enabled} onChange={v => { setRule(i, { enabled: v }); if (!editing) setEditing(true) }}/>
          {editing ? <>
            <input className="os-field w-44 py-1 text-xs" value={r.name} onChange={e => setRule(i, { name: e.target.value })}/>
            <select className="os-field w-56 py-1 text-xs" value={r.metric} onChange={e => setRule(i, { metric: e.target.value })}>
              {!metrics.some(m => m.id === r.metric) && <option value={r.metric}>{label(r.metric)}</option>}
              {metrics.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}
            </select>
            <select className="os-field w-14 py-1 text-xs" value={r.op} onChange={e => setRule(i, { op: e.target.value })}>
              {['>', '>=', '<', '<='].map(o => <option key={o}>{o}</option>)}</select>
            <input className="os-field w-20 py-1 text-xs" type="number" value={r.threshold} onChange={e => setRule(i, { threshold: Number(e.target.value) })}/>
            <span className="text-xs text-slate-500">{unit(r.metric)} for</span>
            <select className="os-field w-24 py-1 text-xs" value={r.for_seconds} onChange={e => setRule(i, { for_seconds: Number(e.target.value) })}>
              {[0, 30, 60, 120, 300, 600, 1800].map(s => <option key={s} value={s}>{s === 0 ? 'instantly' : duration(s)}</option>)}</select>
            <select className="os-field w-24 py-1 text-xs" value={r.level} onChange={e => setRule(i, { level: e.target.value })}>
              <option value="info">info</option><option value="warning">warning</option><option value="critical">critical</option></select>
            <button className="text-slate-500 hover:text-rose-300" title="Remove" onClick={() => setRules(rules.filter((_, j) => j !== i))}><Trash2 size={14}/></button>
          </> : <div className={`flex-1 ${r.enabled ? '' : 'opacity-50'}`}>
            <span className="font-medium">{r.name}</span>
            <span className="ml-2 text-xs text-slate-400">{r.metric.startsWith('svc_')
              ? `when its health check fails${r.for_seconds ? ` for ${duration(r.for_seconds)}` : ''}`
              : `when ${label(r.metric).replace(/ \(.*\)$/, '').toLowerCase()} ${r.op} ${r.threshold}${unit(r.metric) ? ' ' + unit(r.metric) : ''}${r.for_seconds ? ` for ${duration(r.for_seconds)}` : ''}`}</span>
            <span className="ml-2"><Pill tone={r.level === 'critical' ? 'bad' : r.level === 'warning' ? 'warn' : 'info'}>{r.level}</Pill></span>
          </div>}
        </li>}</More>
      </ul>
    </div>}
    {saved && <div className="mt-2 text-xs text-emerald-400">{saved}</div>}
  </Section>
}

// ---- 169G/H: services and logs -------------------------------------------------------------

type Svc = { id: string, label: string, name: string, domain: string, plist: string, user?: string, keep_alive: boolean, logs: string[],
  health_url?: string, auto_restart: boolean, depends_on: string[], state: string, pid: number | null, last_exit: number | null,
  process: { uptime_seconds: number, rss_bytes: number, threads: number } | null,
  health: { ok: boolean, detail?: string, latency_ms?: number, checked_at: number, fails?: number, since?: number } | null, restarts_last_hour: number }
type Collector = { id: string, status: string, age_seconds: number | null, error: string | null }
type ServicesResp = { services: Svc[], collectors: Collector[], backend: { pid: number, uptime_seconds?: number, rss_bytes?: number, can_restart: boolean }, control_ready: boolean }

const COLLECTOR_NAME: Record<string, string> = { smc: 'Temperatures & fans (SMC)', memory: 'Memory', storage: 'Storage', powermetrics: 'Power (powermetrics)', splash: 'Splash metrics' }

function svcTone(s: Svc): ['ok' | 'warn' | 'bad' | 'off', string] {
  if (s.state === 'running') return s.health && !s.health.ok ? ['warn', 'running, not answering'] : ['ok', 'running']
  if (s.state === 'not loaded') return ['off', 'not loaded']
  if (s.state === 'unknown') return ['off', 'unknown']
  return ['bad', s.last_exit ? `stopped (exit ${s.last_exit})` : 'stopped']
}

function UptimeBar({ data }: { data?: number[][] }) {
  if (!data || data.length === 0) return <div className="h-2 rounded bg-slate-800"/>
  return <div className="flex h-2 gap-px overflow-hidden rounded">
    {data.slice(-96).map(p => <span key={p[0]} title={`${when(p[0])}: ${p[1] >= 0.99 ? 'up' : p[1] <= 0.01 ? 'down' : Math.round(p[1] * 100) + '% up'}`}
      className="flex-1" style={{ background: p[1] >= 0.99 ? '#10b981' : p[1] <= 0.01 ? '#f43f5e' : '#f59e0b' }}/>)}
  </div>
}

function ServiceCard({ s, ready, uptime, onChanged }: { s: Svc, ready: boolean, uptime?: number[][], onChanged: () => void }) {
  const [busy, setBusy] = useState('')
  const [msg, setMsg] = useState('')
  const [url, setUrl] = useState<string | null>(null)
  const { error, run } = useError()
  const [tone, text] = svcTone(s)

  function act(action: string) {
    setBusy(action); setMsg('')
    void run(async () => {
      try { await call(`/services/${s.id}/${action}`, { method: 'POST' }); setMsg(action === 'stop' ? 'Stopped.' : action === 'start' ? 'Started.' : 'Restarted.') }
      finally { setBusy(''); setTimeout(onChanged, 1500) }
    })
  }
  function configure(body: object) {
    void run(async () => { await call(`/services/${s.id}`, { method: 'PUT', body: JSON.stringify(body) }); setUrl(null); onChanged() })
  }

  return <div className="rounded-xl border border-slate-800 bg-slate-950/40 p-4">
    <div className="mb-3 flex flex-wrap items-start gap-3">
      <span className={`grid h-9 w-9 place-items-center rounded-lg ${tone === 'ok' ? 'bg-emerald-950 text-emerald-300' : tone === 'warn' ? 'bg-amber-950 text-amber-300' : tone === 'bad' ? 'bg-rose-950 text-rose-300' : 'bg-slate-800 text-slate-400'}`}>
        <Server size={17}/></span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2 font-semibold">{s.name} <Pill tone={tone}>{text}</Pill>
          {s.restarts_last_hour > 0 && <Pill tone="warn">auto-restarted {s.restarts_last_hour}× this hour</Pill>}</div>
        <div className="mt-0.5 font-mono text-[11px] text-slate-500">{s.label} · {s.domain === 'system' ? 'system service (LaunchDaemon)' : 'user service (LaunchAgent)'}{s.user ? ` · runs as ${s.user}` : ''}</div>
      </div>
      <div className="flex flex-wrap gap-2">
        {s.state === 'running'
          ? <>
            <button className="os-action py-1 text-xs" disabled={!!busy} onClick={() => act('restart')}>
              <RefreshCw size={13} className={busy === 'restart' ? 'animate-spin' : ''}/> Restart</button>
            <ConfirmButton disabled={!!busy} question={`Stop ${s.name}?`} danger onConfirm={() => act('stop')}><Square size={13}/> Stop</ConfirmButton>
          </>
          : <button className="os-action py-1 text-xs" disabled={!!busy} onClick={() => act('start')}><Play size={13}/> Start</button>}
      </div>
    </div>
    <div className="mb-3 grid gap-2 text-xs sm:grid-cols-4">
      <div><div className="text-slate-500">Uptime</div><div className="text-slate-200">{s.process ? duration(s.process.uptime_seconds) : '—'}</div></div>
      <div><div className="text-slate-500">Memory</div><div className="text-slate-200">{s.process ? bytes(s.process.rss_bytes) : '—'}</div></div>
      <div><div className="text-slate-500">PID</div><div className="text-slate-200">{s.pid ?? '—'}</div></div>
      <div><div className="text-slate-500">Health check</div><div className={s.health ? (s.health.ok ? 'text-emerald-300' : 'text-rose-300') : 'text-slate-400'}>
        {s.health ? (s.health.ok ? `OK in ${Math.round(s.health.latency_ms ?? 0)} ms` : `failing${s.health.detail ? ` (${s.health.detail})` : ''}`) : s.health_url ? 'First check within a minute' : 'No health address set'}</div></div>
    </div>
    <div className="mb-3">
      <div className="mb-1 flex justify-between text-[11px] text-slate-500"><span>Last 24 hours</span><span>now</span></div>
      <UptimeBar data={uptime}/>
    </div>
    <div className="flex flex-wrap items-center gap-x-5 gap-y-2 border-t border-slate-800 pt-3 text-xs">
      <label className="flex items-center gap-2"><Toggle on={s.auto_restart} onChange={v => configure({ auto_restart: v })} disabled={!ready}/>
        Restart automatically when it stops answering</label>
      {url === null
        ? <span className="flex items-center gap-1 text-slate-400">{s.health_url ? <>Health address <span className="font-mono text-slate-300">{s.health_url}</span></> : 'No health address: add one to check that it answers'}
          <button className="text-slate-500 hover:text-white" onClick={() => setUrl(s.health_url ?? '')}><Pencil size={12}/></button></span>
        : <span className="flex items-center gap-1">
          <input className="os-field w-64 py-1 font-mono text-xs" value={url} onChange={e => setUrl(e.target.value)} placeholder="http://127.0.0.1:8000/health"/>
          <button className="os-action py-1 text-xs" onClick={() => configure({ health_url: url })}><Save size={12}/></button>
          <button className="os-action py-1 text-xs" onClick={() => setUrl(null)}><X size={12}/></button></span>}
      {s.depends_on.length > 0 && <span className="text-slate-500">Needs: {s.depends_on.join(', ')}</span>}
    </div>
    {(error || msg) && <div className={`mt-2 text-xs ${error ? 'text-rose-300' : 'text-emerald-400'}`}>{error || msg}</div>}
  </div>
}

export function ServicesPage() {
  const [d, setD] = useState<ServicesResp | null>(null)
  const [uptime, setUptime] = useState<Record<string, number[][]>>({})
  const [setup, setSetup] = useState<{ command: string } | null>(null)
  const [asking, setAsking] = useState(false)
  const [restarting, setRestarting] = useState(false)
  const { error, run } = useError()

  const load = useCallback(() => run(async () => {
    const r: ServicesResp = await call('/services')
    setD(r)
    if (r.services.length) {
      const h = await call(`/history?metrics=${r.services.map(s => `svc_${s.id}_up`).join(',')}&range=24h`).catch(() => null)
      if (h) setUptime(Object.fromEntries(r.services.map(s => [s.id, h.series[`svc_${s.id}_up`] ?? []])))
    }
    if (!r.control_ready) setSetup(await call('/services/setup'))
  }), [run])
  usePoll(load, 15000)

  function runSetup() {
    setAsking(true)
    void run(async () => {
      try { await call('/services/setup', { method: 'POST' }); await load() } finally { setAsking(false) }
    })
  }
  function restartCollector(id: string) { void run(async () => { await call(`/services/collectors/${id}/restart`, { method: 'POST' }); setTimeout(() => void load(), 2000) }) }
  function restartBackend() {
    setRestarting(true)
    void run(async () => {
      await call('/services/backend/restart', { method: 'POST' })
      const t0 = Date.now()
      await new Promise(r => setTimeout(r, 2500))
      while (Date.now() - t0 < 60000) {
        try { const r = await fetch('/api/v1/info', { cache: 'no-store' }); if (r.ok) break } catch { /* still restarting */ }
        await new Promise(r => setTimeout(r, 1000))
      }
      setRestarting(false); await load()
    })
  }

  return <div className="space-y-5">
    <ErrorLine error={error}/>
    {d && !d.control_ready && setup && <div className="os-panel border-amber-800/60 p-4 text-sm">
      <div className="mb-2 flex items-center gap-2 font-semibold text-amber-200"><Lock size={16}/> Control system services without a password (optional)</div>
      <p className="text-xs text-slate-300">Some services here run as system services, and macOS lets only an administrator start, stop or restart those.
        Without this setup macOS asks for an administrator password each time, and automatic restart does not work for them.
        The setup allows exactly these start, stop and restart commands, and nothing else.</p>
      <div className="mt-3 flex flex-wrap items-center gap-3 text-xs">
        <button className="os-primary" disabled={asking} onClick={runSetup}><Lock size={14}/> Set up</button>
        <span className="text-slate-400">{asking ? 'macOS is asking for an administrator name and password.' : 'macOS asks for an administrator password. The app never sees it.'}</span>
      </div>
      <details className="mt-3 text-xs text-slate-400"><summary className="cursor-pointer">Or run it in Terminal</summary>
        <div className="mt-2"><CopyLine text={setup.command}/></div></details>
    </div>}

    <Section icon={<Server size={17}/>} title="Services"
      subtitle="Background services this Mac runs for Mac Local AI OS. Health checks run every 30 seconds; with automatic restart, a service that stops answering is restarted at most 3 times per hour."
      right={<button className="os-action py-1 text-xs" onClick={() => void load()}><RefreshCw size={13}/> Refresh</button>}>
      {d && d.services.length === 0 && <p className="text-xs text-slate-500">No Local AI services found in /Library/LaunchDaemons or ~/Library/LaunchAgents.</p>}
      <div className="grid gap-3 xl:grid-cols-2">
        {d?.services.map(s => <ServiceCard key={s.id} s={s} ready={d.control_ready || s.domain !== 'system'} uptime={uptime[s.id]} onChanged={() => void load()}/>)}
      </div>
    </Section>

    {d && <div className="grid gap-5 xl:grid-cols-2">
      <Section icon={<Activity size={17}/>} title="Data collectors" subtitle="Small helper programs that read sensors. They restart themselves if they stop.">
        <ul className="divide-y divide-slate-800/70">
          {d.collectors.map(c => <li key={c.id} className="flex items-center gap-3 py-2">
            <span className={`h-2 w-2 rounded-full ${c.status === 'available' ? 'bg-emerald-400' : c.status === 'degraded' || c.status === 'starting' ? 'bg-amber-400' : 'bg-rose-400'}`}/>
            <div className="min-w-0 flex-1">
              <div>{COLLECTOR_NAME[c.id] ?? c.id}</div>
              <div className="truncate text-xs text-slate-500">{c.error ? c.error.split(':')[0] === 'FileNotFoundError' ? 'Collector program not found' : c.error
                : c.age_seconds !== null ? `last reading ${Math.round(c.age_seconds)} s ago` : 'waiting for first reading'}</div>
            </div>
            <button className="os-action py-1 text-xs" onClick={() => restartCollector(c.id)}><RotateCcw size={13}/> Restart</button>
          </li>)}
        </ul>
      </Section>
      <Section icon={<Cpu size={17}/>} title="Mission Control backend" subtitle="The server behind this page.">
        <div className="mb-3 grid grid-cols-3 gap-3">
          <Stat label="Uptime" value={duration(d.backend.uptime_seconds)}/>
          <Stat label="Memory" value={bytes(d.backend.rss_bytes)}/>
          <Stat label="PID" value={d.backend.pid}/>
        </div>
        {d.backend.can_restart
          ? <ConfirmButton question="Restart the backend? This page reconnects in a few seconds." onConfirm={restartBackend} disabled={restarting}>
            <Power size={13} className={restarting ? 'animate-pulse' : ''}/> {restarting ? 'Restarting…' : 'Restart backend'}</ConfirmButton>
          : <p className="text-xs text-slate-500">Restart from the UI works when the backend is started with scripts/run-backend.sh.</p>}
      </Section>
    </div>}

    <LogViewer/>
  </div>
}

type LogSource = { id: string, name: string, path: string, kind: string, size_bytes: number | null, modified: number | null }

export function LogViewer() {
  const [sources, setSources] = useState<LogSource[]>([])
  const [src, setSrc] = useState('')
  const [level, setLevel] = useState('')
  const [q, setQ] = useState('')
  const [query, setQuery] = useState('')
  const [follow, setFollow] = useState(true)
  const [routine, setRoutine] = useState(false)
  const [hidden, setHidden] = useState(0)
  const [lines, setLines] = useState<{ text: string, level: string }[]>([])
  const [logError, setLogError] = useState<string | null>(null)
  const box = useRef<HTMLDivElement>(null)
  const { error, run } = useError()

  useEffect(() => {
    void run(async () => {
      const s: LogSource[] = (await call('/logs')).sources
      setSources(s)
      setSrc(cur => cur || (s.find(x => x.size_bytes && x.kind === 'service') ?? s.find(x => x.size_bytes) ?? s[0])?.id || '')
    })
  }, [run])
  useEffect(() => { const t = setTimeout(() => setQuery(q), 350); return () => clearTimeout(t) }, [q])

  usePoll(() => {
    if (!src) return
    if (!follow && lines.length) return
    return run(async () => {
      const r = await call(`/logs/${encodeURIComponent(src)}?lines=500&level=${level}&q=${encodeURIComponent(query)}&routine=${routine}`)
      setLines(r.lines); setLogError(r.error); setHidden(r.hidden_routine ?? 0)
      requestAnimationFrame(() => { if (box.current && follow) box.current.scrollTop = box.current.scrollHeight })
    })
  }, 5000, [src, level, query, follow, routine])

  const counts = { error: lines.filter(l => l.level === 'error').length, warning: lines.filter(l => l.level === 'warning').length }
  const groups = [...new Set(sources.map(s => s.kind))]
  const color = (lv: string) => lv === 'error' ? 'text-rose-300' : lv === 'warning' ? 'text-amber-200' : lv === 'debug' ? 'text-slate-500' : 'text-slate-300'

  return <Section icon={<ScrollText size={17}/>} title="Logs" subtitle="Live view of service and app logs on this Mac. Nothing leaves the Mac.">
    <ErrorLine error={error}/>
    <div className="mb-3 flex flex-wrap items-center gap-2">
      <select className="os-field w-72 py-1.5 text-xs" value={src} onChange={e => { setSrc(e.target.value); setLines([]) }}>
        {groups.map(g => <optgroup key={g} label={g === 'service' ? 'Services' : 'Mac Local AI OS'}>
          {sources.filter(s => s.kind === g).map(s => <option key={s.id} value={s.id}>{s.name}{s.size_bytes ? ` (${bytes(s.size_bytes)})` : ' (empty)'}</option>)}
        </optgroup>)}
      </select>
      <div className="flex rounded-lg border border-slate-800 p-0.5">
        {[['', 'All'], ['error', `Errors${counts.error ? ' ' + counts.error : ''}`], ['warning', 'Warnings+'], ['info', 'Info+']].map(([v, l]) =>
          <button key={v} onClick={() => setLevel(v)} className={`rounded-md px-2 py-1 text-xs ${level === v ? 'bg-slate-700 text-white' : 'text-slate-400 hover:text-white'}`}>{l}</button>)}
      </div>
      <div className="relative">
        <Search size={13} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-500"/>
        <input className="os-field w-56 py-1.5 text-xs" style={{ paddingLeft: 28 }} placeholder="Filter text" value={q} onChange={e => setQ(e.target.value)}/>
      </div>
      <label className="ml-auto flex items-center gap-2 text-xs text-slate-400" title="Successful page loads, polls and health checks">
        <Toggle on={routine} onChange={setRoutine}/> Show routine requests</label>
      <label className="flex items-center gap-2 text-xs text-slate-400"><Toggle on={follow} onChange={setFollow}/> Follow live</label>
    </div>
    <div ref={box} className="h-80 overflow-auto rounded-xl border border-slate-800 bg-black/50 p-3 font-mono text-[11.5px] leading-5">
      {logError ? <div className="text-rose-300">{logError}</div>
        : lines.length === 0 ? <div className="text-slate-500">{query || level ? 'No lines match the filter.'
          : hidden ? `Nothing new: only routine requests (${hidden}), all answered OK. Switch on "Show routine requests" to see them.` : 'This log is empty.'}</div>
          : lines.map((l, i) => <div key={i} className={`whitespace-pre-wrap break-all ${color(l.level)} ${l.level === 'error' ? 'bg-rose-950/20' : ''}`}>{l.text}</div>)}
    </div>
    <div className="mt-1 text-[11px] text-slate-500">{sources.find(s => s.id === src)?.path} · last {lines.length} lines{!routine && hidden ? ` · ${hidden} routine requests hidden` : ''}</div>
  </Section>
}

// ---- 169J/K: backups -----------------------------------------------------------------------------

type Backup = { name: string, created: string, reason: string, encrypted: boolean, size_bytes: number, sha256: string, files: number, seconds: number, host: string,
  sets: Record<string, { files: number, bytes: number }>, present: boolean,
  last_test: { ok: boolean, summary: string, tested_at: string, checks: { check: string, ok: boolean, detail?: string }[] } | null }
type Job = { id: string, kind: string, status: string, progress: string, started: number, finished?: number, error?: string, result?: { name?: string, summary?: string, restarting?: boolean } }
type BackupsResp = { settings: { destination: string, schedule: string, timezone: string, enabled: boolean, keep: number, encrypt: boolean, sets: string[] },
  backups: Backup[], jobs: Job[], next_run: string | null, destinations: { path: string, label: string, free_bytes: number | null }[],
  sets: Record<string, string>, passphrase_set: boolean, restore_pending: boolean, can_restart: boolean }

const SCHEDULES: [string, string][] = [['0 3 * * *', 'Every day at 03:00'], ['0 */6 * * *', 'Every 6 hours'], ['0 3 * * 0', 'Every Sunday at 03:00'], ['0 3 1 * *', 'Monthly, 1st at 03:00']]

export function BackupsPage() {
  const [d, setD] = useState<BackupsResp | null>(null)
  const [form, setForm] = useState<BackupsResp['settings'] | null>(null)
  const [job, setJob] = useState<Job | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  const [saved, setSaved] = useState('')
  const { error, run } = useError()

  const load = useCallback(() => run(async () => {
    const r: BackupsResp = await call('/backups')
    setD(r); setForm(f => f ?? r.settings)
    const running = r.jobs.find(j => j.status === 'running')
    if (running) setJob(running)
  }), [run])
  usePoll(load, 30000)

  const jobId = job?.status === 'running' ? job.id : null
  usePoll(() => run(async () => {
    if (!jobId) return
    const j: Job = await call(`/backups/jobs/${jobId}`)
    setJob(j)
    if (j.status !== 'running') await load()
  }), jobId ? 1000 : 0, [jobId])

  function start(path: string, label: string) {
    void run(async () => { const r = await call(path, { method: 'POST' }); setJob({ id: r.job_id, kind: label, status: 'running', progress: 'starting', started: Date.now() / 1000 }) })
  }
  function remove(name: string) { void run(async () => { await call(`/backups/${encodeURIComponent(name)}`, { method: 'DELETE' }); await load() }) }
  function saveSettings() {
    if (!form) return
    void run(async () => {
      const s = await call('/backups/settings', { method: 'PUT', body: JSON.stringify(form) })
      setForm(s); setSaved('Saved. The schedule applies right away.'); await load()
    })
  }

  if (!d || !form) return <ErrorLine error={error}/>
  const last = d.backups[0]
  const total = d.backups.reduce((a, b) => a + (b.size_bytes || 0), 0)
  const dirty = JSON.stringify(form) !== JSON.stringify(d.settings)
  const customSchedule = !SCHEDULES.some(([c]) => c === form.schedule)
  const lastAge = last ? (Date.now() - Date.parse(last.created)) / 3600000 : Infinity
  const destFree = d.destinations.find(x => x.path === d.settings.destination)?.free_bytes
  const jobLabel: Record<string, string> = { create: 'Creating backup', 'restore-test': 'Testing restore', restore: 'Restoring' }

  return <div className="space-y-5">
    <ErrorLine error={error}/>
    {d.restore_pending && <div className="os-panel border-amber-800/60 p-3 text-sm text-amber-200">
      A restore is staged and will be applied the next time the backend starts.</div>}

    <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
      <Stat label="Last backup" value={last ? ago(last.created) : 'none yet'} tone={lastAge < 30 ? 'ok' : lastAge < 72 ? 'warn' : 'bad'}
        hint={last ? (last.last_test ? (last.last_test.ok ? 'restore test passed' : 'restore test FAILED') : 'not restore-tested yet') : 'make the first one now'}/>
      <Stat label="Next automatic backup" value={d.settings.enabled && d.next_run ? ago(d.next_run) : 'off'} hint={d.settings.enabled ? SCHEDULES.find(([c]) => c === d.settings.schedule)?.[1] ?? d.settings.schedule : 'schedule disabled'}/>
      <Stat label="Backups kept" value={`${d.backups.length} / ${d.settings.keep}`} hint={`${bytes(total)} in total`}/>
      <Stat label="Destination" value={<span className="text-base">{destFree !== undefined && destFree !== null ? `${bytes(destFree)} free` : 'custom folder'}</span>}
        hint={<span className="font-mono">{d.settings.destination}</span>}/>
    </div>

    <Section icon={<Archive size={17}/>} title="Backups"
      subtitle="Each backup is one archive with a checksum for every file. Databases are copied safely while running. A restore test unpacks the archive in a temporary folder and verifies everything without touching your data."
      right={<button className="os-action" disabled={job?.status === 'running'} onClick={() => start('/backups', 'create')}><Plus size={14}/> Back up now</button>}>
      {job && <div className={`mb-3 flex items-center gap-3 rounded-xl border p-3 text-xs ${job.status === 'running' ? 'border-cyan-800 bg-cyan-950/20 text-cyan-200' : job.status === 'failed' ? 'border-rose-800 bg-rose-950/20 text-rose-200' : 'border-emerald-800 bg-emerald-950/20 text-emerald-200'}`}>
        {job.status === 'running' ? <RefreshCw size={15} className="animate-spin"/> : job.status === 'failed' ? <XCircle size={15}/> : <CheckCircle2 size={15}/>}
        <span className="flex-1">{jobLabel[job.kind] ?? job.kind}: {job.status === 'running' ? job.progress
          : job.status === 'failed' ? job.error : job.result?.summary ?? (job.result?.restarting ? 'staged, restarting the backend…' : job.result?.name ? `${job.result.name} created` : 'done')}</span>
        {job.status !== 'running' && <button onClick={() => setJob(null)} className="text-slate-400 hover:text-white"><X size={14}/></button>}
      </div>}
      {d.backups.length === 0 ? <div className="rounded-xl border border-dashed border-slate-800 p-8 text-center text-xs text-slate-500">No backups in this destination yet.</div>
        : <ul className="space-y-2"><More as="li" items={d.backups}>{b => {
          const isOpen = open === b.name
          return <li key={b.name} className="rounded-xl border border-slate-800 bg-slate-950/40">
            <div className="flex flex-wrap items-center gap-3 p-3">
              <button className="text-slate-500 hover:text-white" onClick={() => setOpen(isOpen ? null : b.name)}>{isOpen ? <ChevronDown size={16}/> : <ChevronRight size={16}/>}</button>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2 font-medium">{when(b.created)}
                  <span className="text-xs font-normal text-slate-500">{ago(b.created)}</span>
                  {b.reason !== 'manual' && <Pill tone="off">{b.reason}</Pill>}
                  {b.encrypted && <Pill tone="info"><Lock size={10}/> encrypted</Pill>}
                  {b.last_test ? <Pill tone={b.last_test.ok ? 'ok' : 'bad'}>{b.last_test.ok ? <ShieldCheck size={11}/> : <XCircle size={11}/>} {b.last_test.summary}</Pill> : <Pill tone="off">not tested</Pill>}
                  {!b.present && <Pill tone="bad">archive missing</Pill>}
                </div>
                <div className="text-xs text-slate-500">{bytes(b.size_bytes)} · {b.files} files · {Object.entries(b.sets).filter(([, v]) => v.files).map(([k]) => k === 'data' ? 'Mac Local AI OS data' : k === 'config' ? 'model profiles' : 'Open WebUI').join(', ')}</div>
              </div>
              <div className="flex flex-wrap gap-2">
                <button className="os-action py-1 text-xs" disabled={job?.status === 'running' || !b.present} onClick={() => start(`/backups/${encodeURIComponent(b.name)}/test`, 'restore-test')}><ShieldCheck size={13}/> Test restore</button>
                <a className="os-action py-1 text-xs" href={`/api/v1/backups/${encodeURIComponent(b.name)}/download`}><Download size={13}/></a>
                <ConfirmButton question={d.can_restart ? 'Replace current data with this backup and restart?' : 'Replace current data at the next backend start?'} danger
                  disabled={job?.status === 'running' || !b.present} onConfirm={() => start(`/backups/${encodeURIComponent(b.name)}/restore`, 'restore')}><RotateCcw size={13}/> Restore</ConfirmButton>
                <ConfirmButton question="Delete this backup for good?" danger onConfirm={() => remove(b.name)}><Trash2 size={13}/></ConfirmButton>
              </div>
            </div>
            {isOpen && <div className="grid gap-4 border-t border-slate-800 p-3 text-xs md:grid-cols-2">
              <div>
                <div className="mb-1 font-medium text-slate-300">Contents</div>
                <ul className="space-y-1">{Object.entries(b.sets).map(([k, v]) => <li key={k} className="flex justify-between text-slate-400">
                  <span>{d.sets[k] ?? k}</span><span>{v.files} files · {bytes(v.bytes)}</span></li>)}</ul>
                <div className="mt-2 break-all font-mono text-[10px] text-slate-600">{b.name} · sha256 {b.sha256.slice(0, 16)}…</div>
              </div>
              <div>
                <div className="mb-1 font-medium text-slate-300">Last restore test {b.last_test && <span className="font-normal text-slate-500">({ago(b.last_test.tested_at)})</span>}</div>
                {b.last_test ? <ul className="space-y-1">{b.last_test.checks.map(c => <li key={c.check} className="flex items-start gap-2">
                  {c.ok ? <CheckCircle2 size={13} className="mt-0.5 text-emerald-400"/> : <XCircle size={13} className="mt-0.5 text-rose-400"/>}
                  <span className={c.ok ? 'text-slate-300' : 'text-rose-300'}>{c.check}{c.detail ? `: ${c.detail}` : ''}</span></li>)}</ul>
                  : <p className="text-slate-500">Run “Test restore” to check this backup can really be restored.</p>}
              </div>
            </div>}
          </li>
        }}</More></ul>}
    </Section>

    <Section icon={<Clock size={17}/>} title="Schedule and destination"
      right={<label className="flex items-center gap-2 text-xs text-slate-300"><Toggle on={form.enabled} onChange={v => { setForm({ ...form, enabled: v }); setSaved('') }}/> Automatic backups</label>}>
      <div className="grid gap-4 lg:grid-cols-2">
        <div className="space-y-3">
          <label className="grid gap-1 text-xs">When
            <select className="os-field" value={customSchedule ? 'custom' : form.schedule} onChange={e => { setForm({ ...form, schedule: e.target.value === 'custom' ? '30 2 * * *' : e.target.value }); setSaved('') }}>
              {SCHEDULES.map(([c, l]) => <option key={c} value={c}>{l}</option>)}<option value="custom">Custom (cron)…</option>
            </select></label>
          {customSchedule && <label className="grid gap-1 text-xs">Cron expression (minute hour day month weekday)
            <input className="os-field font-mono" value={form.schedule} onChange={e => { setForm({ ...form, schedule: e.target.value }); setSaved('') }}/></label>}
          <label className="grid gap-1 text-xs">Keep the newest
            <div className="flex items-center gap-2"><input className="os-field w-24" type="number" min={1} max={365} value={form.keep}
              onChange={e => { setForm({ ...form, keep: Number(e.target.value) }); setSaved('') }}/><span className="text-slate-400">backups, older ones are deleted</span></div></label>
          <div className="text-xs">
            <div className="mb-1">What to include</div>
            {Object.entries(d.sets).map(([k, label]) => <label key={k} className="mb-1 flex items-start gap-2 text-slate-300">
              <input type="checkbox" checked={form.sets.includes(k)} onChange={e => { setForm({ ...form, sets: e.target.checked ? [...form.sets, k] : form.sets.filter(x => x !== k) }); setSaved('') }}/>{label}</label>)}
          </div>
        </div>
        <div className="space-y-3">
          <div className="text-xs">
            <div className="mb-1">Where</div>
            <div className="space-y-1.5">
              {d.destinations.map(x => <label key={x.path} className={`flex cursor-pointer items-center gap-3 rounded-lg border p-2 ${form.destination === x.path ? 'border-cyan-600 bg-cyan-950/20' : 'border-slate-800'}`}>
                <input type="radio" checked={form.destination === x.path} onChange={() => { setForm({ ...form, destination: x.path }); setSaved('') }}/>
                <HardDrive size={15} className="text-slate-400"/>
                <div className="min-w-0 flex-1"><div className="text-slate-200">{x.label}</div><div className="truncate font-mono text-[10px] text-slate-500">{x.path}</div></div>
                {x.free_bytes !== null && <span className="text-slate-500">{bytes(x.free_bytes)} free</span>}
              </label>)}
              <label className="grid gap-1 text-slate-400">Or any folder
                <input className="os-field font-mono text-xs" value={form.destination} onChange={e => { setForm({ ...form, destination: e.target.value }); setSaved('') }}/></label>
            </div>
            <p className="mt-1 text-[11px] text-slate-500">External disks appear here when connected. A second copy off this Mac protects against disk failure.</p>
          </div>
          <label className="flex items-start gap-2 rounded-lg border border-slate-800 p-2 text-xs">
            <input type="checkbox" checked={form.encrypt} onChange={e => { setForm({ ...form, encrypt: e.target.checked }); setSaved('') }}/>
            <span><b>Encrypt backups (AES-256).</b> Only encrypted backups include API keys and other secrets; the password is created for you and kept in the macOS Keychain
              {d.passphrase_set ? ' (already there)' : ''}. Without encryption, secrets are left out.</span>
          </label>
          {d.passphrase_set && <BackupPassword/>}
        </div>
      </div>
      <div className="mt-4 flex items-center gap-3">
        <button className="os-action" disabled={!dirty} onClick={saveSettings}><Save size={14}/> Save</button>
        {dirty && <span className="text-xs text-amber-300">Unsaved changes</span>}
        {saved && !dirty && <span className="text-xs text-emerald-400">{saved}</span>}
      </div>
    </Section>
  </div>
}

// ---- 169L/M: nodes --------------------------------------------------------------------------------

type DiskT = { name?: string, mount?: string, state?: string, total_bytes?: number, free_bytes?: number }
type NodeInfo = { hostname?: string, os?: string, arch?: string, agent_version?: string, cpu_count?: number, cpu_percent?: number, load_1m?: number,
  mem_total_bytes?: number, mem_available_bytes?: number, disk_total_bytes?: number, disk_free_bytes?: number, uptime_seconds?: number,
  gpus: { name?: string, memory_total_mib?: number, memory_used_mib?: number, utilization_percent?: number, temperature_c?: number }[],
  disks?: DiskT[], models: string[], services: { name: string, active: boolean }[], serve_url: string | null, engine_local_only?: string }
type NodeT = { id: string, name: string, created: number, last_seen: number, enabled: boolean, online: boolean, info: NodeInfo, main_model?: string | null, keep?: string[], kept_only?: boolean, skip_thinking?: boolean, memory?: NodeMemoryT | null }
type Ranking = { id: string, name: string, score: number | null, reason: string }

function Bar({ pct, tone = 'cyan' }: { pct: number, tone?: 'cyan' | 'violet' | 'amber' }) {
  const c = { cyan: 'bg-cyan-400', violet: 'bg-violet-400', amber: 'bg-amber-400' }[tone]
  return <div className="h-1.5 overflow-hidden rounded bg-slate-800"><div className={`h-full ${pct > 90 ? 'bg-rose-400' : c}`} style={{ width: `${Math.max(2, Math.min(100, pct))}%` }}/></div>
}

const UNUSED: Record<string, string> = {
  empty: 'empty, not used: no file system on it', 'not mounted': 'has a file system, but is not mounted', unpartitioned: 'space without a partition',
}

function NodeDisks({ disks }: { disks: DiskT[] }) {
  return <div className="mb-3 space-y-2 rounded-lg border border-slate-800 p-2 text-xs">
    {disks.map((x, k) => {
      const pct = x.total_bytes && x.free_bytes !== undefined ? 100 * (1 - x.free_bytes / x.total_bytes) : null
      return <div key={k}>
        <div className="mb-1 flex flex-wrap justify-between gap-x-3 text-slate-400">
          <span><span className="font-mono text-slate-200">{x.mount ?? x.name}</span>{x.mount && x.name !== 'system' ? ` (${x.name})` : ''}</span>
          {pct === null ? <span className="text-amber-300">{bytes(x.total_bytes)}, {UNUSED[x.state ?? ''] ?? 'not used'}</span>
            : <span className={pct > 90 ? 'text-rose-300' : ''}>{bytes(x.free_bytes)} free of {bytes(x.total_bytes)}</span>}
        </div>
        {pct !== null && <Bar pct={pct} tone="amber"/>}
      </div>
    })}
  </div>
}

function NodeCard({ n, rank, latest, versions, onUpdate, onChanged }: { n: NodeT, versions: Updates, rank?: Ranking, latest?: string | null, onUpdate: () => void, onChanged: () => void }) {
  const [name, setName] = useState<string | null>(null)
  const { error, run } = useError()
  const i = n.info
  const version = versions.find(`node:${n.id}`)
  const selfUpdate = !!version && !version.blocked      // older agents need the command
  const memPct = i.mem_total_bytes && i.mem_available_bytes !== undefined ? 100 * (1 - i.mem_available_bytes / i.mem_total_bytes) : null
  const diskPct = i.disk_total_bytes && i.disk_free_bytes !== undefined ? 100 * (1 - i.disk_free_bytes / i.disk_total_bytes) : null
  const update = (body: object) => run(async () => { await call(`/nodes/${n.id}`, { method: 'PUT', body: JSON.stringify(body) }); setName(null); onChanged() })
  const remove = () => run(async () => { await call(`/nodes/${n.id}`, { method: 'DELETE' }); onChanged() })

  return <div className={`rounded-xl border bg-slate-950/40 p-4 ${n.enabled ? 'border-slate-800' : 'border-slate-800/50 opacity-60'}`}>
    <div className="mb-3 flex flex-wrap items-start gap-3">
      <span className={`grid h-9 w-9 place-items-center rounded-lg ${n.online ? 'bg-emerald-950 text-emerald-300' : 'bg-slate-800 text-slate-500'}`}><Network size={17}/></span>
      <div className="min-w-0 flex-1">
        {name === null
          ? <div className="flex items-center gap-2 font-semibold">{n.name}
            <button className="text-slate-500 hover:text-white" onClick={() => setName(n.name)}><Pencil size={12}/></button>
            <Pill tone={n.online ? 'ok' : 'off'}>{n.online ? 'online' : `offline · seen ${ago(n.last_seen)}`}</Pill></div>
          : <div className="flex items-center gap-1"><input className="os-field w-48 py-1 text-xs" value={name} onChange={e => setName(e.target.value)}/>
            <button className="os-action py-1 text-xs" onClick={() => void update({ name })}><Save size={12}/></button>
            <button className="os-action py-1 text-xs" onClick={() => setName(null)}><X size={12}/></button></div>}
        <div className="mt-0.5 text-xs text-slate-500">{[i.hostname, i.os, i.arch, i.cpu_count ? `${i.cpu_count} cores` : null, i.uptime_seconds ? `up ${duration(i.uptime_seconds)}` : null].filter(Boolean).join(' · ') || 'Waiting for the first report'}</div>
      </div>
      <label className="flex items-center gap-2 text-xs text-slate-400"><Toggle on={n.enabled} onChange={v => void update({ enabled: v })}/> Use for AI</label>
      <ConfirmButton question="Remove this node? Its agent stops reporting." danger onConfirm={() => void remove()}><Trash2 size={13}/></ConfirmButton>
    </div>
    {(i.cpu_percent !== undefined || memPct !== null) && <div className="mb-3 grid gap-3 text-xs sm:grid-cols-3">
      {i.cpu_percent !== undefined && <div><div className="mb-1 flex justify-between text-slate-400"><span>CPU</span><span>{Math.round(i.cpu_percent)}%</span></div><Bar pct={i.cpu_percent}/></div>}
      {memPct !== null && <div><div className="mb-1 flex justify-between text-slate-400"><span>Memory</span><span>{bytes(i.mem_total_bytes! - i.mem_available_bytes!)} / {bytes(i.mem_total_bytes)}</span></div><Bar pct={memPct} tone="violet"/></div>}
      {diskPct !== null && <div><div className="mb-1 flex justify-between text-slate-400"><span>{(i.disks?.length ?? 0) > 1 ? 'System disk' : 'Disk'}</span><span>{bytes(i.disk_free_bytes)} free</span></div><Bar pct={diskPct} tone="amber"/></div>}
    </div>}
    {i.disks && (i.disks.length > 1 || i.disks.some(x => !x.mount)) && <NodeDisks disks={i.disks}/>}
    {i.gpus.length > 0 && <div className="mb-3 space-y-2">{i.gpus.map((g, k) => <div key={k} className="rounded-lg border border-slate-800 p-2 text-xs">
      <div className="mb-1 flex flex-wrap justify-between gap-2"><span className="font-medium text-slate-200">{g.name}</span>
        <span className="text-slate-400">{g.utilization_percent !== undefined ? `${g.utilization_percent}% busy` : ''}{g.temperature_c !== undefined ? ` · ${g.temperature_c} °C` : ''}</span></div>
      {g.memory_total_mib ? <><div className="mb-1 flex justify-between text-slate-500"><span>VRAM</span><span>{num((g.memory_used_mib ?? 0) / 1024)} / {num(g.memory_total_mib / 1024)} GB</span></div>
        <Bar pct={100 * (g.memory_used_mib ?? 0) / g.memory_total_mib} tone="violet"/></> : null}
    </div>)}</div>}
    {n.online && n.memory && <NodeMemory id={n.id} models={i.models} memory={n.memory} main={n.main_model ?? ''} keep={n.keep ?? []} keptOnly={!!n.kept_only} skipThinking={!!n.skip_thinking} onChanged={onChanged}/>}
    <div className="space-y-1.5 text-xs">
      <div className="flex flex-wrap items-center gap-1.5"><span className="text-slate-500">AI endpoint:</span>
        {i.serve_url ? <span className="font-mono text-slate-300">{i.serve_url}</span> : <span className="text-slate-500">none (monitoring only)</span>}</div>
      {i.engine_local_only && <EngineLocalOnly engine={i.engine_local_only} os={i.os}/>}
      {i.models.length > 0 && <div className="flex flex-wrap items-center gap-1.5"><span className="text-slate-500">Models:</span>
        {i.models.slice(0, 12).map(m => <span key={m} className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">{m}</span>)}
        {i.models.length > 12 && <span className="text-slate-500">+{i.models.length - 12}</span>}</div>}
      {i.services.length > 0 && <div className="flex flex-wrap items-center gap-1.5"><span className="text-slate-500">Services:</span>
        {i.services.map(s => <Pill key={s.name} tone={s.active ? 'ok' : 'off'}>{s.name}</Pill>)}</div>}
      {rank && <div className="text-slate-500">Scheduler: {rank.score === null ? rank.reason : `score ${rank.score} (${rank.reason})`}</div>}
    </div>
    {selfUpdate && <div className="mt-3 rounded-lg border border-slate-800 p-2"><UpdateLine i={version} u={versions}/></div>}
    {!selfUpdate && latest && i.agent_version && i.agent_version !== latest && <div className="mt-3 flex flex-wrap items-center gap-2 rounded-lg border border-cyan-800 bg-cyan-950/20 p-2 text-xs text-cyan-200">
      <span className="flex-1">A newer agent is available ({latest}, this node has {i.agent_version}).</span>
      <button className="os-action py-1 text-xs" onClick={onUpdate}><Download size={13}/> Update agent</button></div>}
    <ErrorLine error={error}/>
  </div>
}

export function NodesPage() {
  const [d, setD] = useState<{ nodes: NodeT[], schedule: { best: Ranking | null, ranking: Ranking[] }, agent_version?: string | null } | null>(null)
  const [adding, setAdding] = useState<{ update?: string } | null>(null)
  const { error, run } = useError()

  const load = useCallback(() => run(async () => { setD(await call('/nodes')) }), [run])
  usePoll(load, 15000)

  const versions = useUpdates(['node'], load)

  const close = useCallback(() => { setAdding(null); void load() }, [load])

  const online = d?.nodes.filter(n => n.online).length ?? 0
  const gpus = d?.nodes.reduce((a, n) => a + n.info.gpus.length, 0) ?? 0

  return <div className="space-y-5">
    {adding && <AddNode update={adding.update} onClose={close} onConnected={() => void load()}/>}
    <ErrorLine error={error || versions.error}/>
    <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
      <Stat label="Nodes" value={d?.nodes.length ?? '—'} hint={`${online} online`} tone={d && d.nodes.length && online < d.nodes.length ? 'warn' : undefined}/>
      <Stat label="GPUs on nodes" value={gpus}/>
      <Stat label="Models on nodes" value={d ? new Set(d.nodes.flatMap(n => n.info.models)).size : '—'}/>
      <Stat label="Best node now" value={<span className="text-base">{d?.schedule.best?.name ?? 'none available'}</span>} hint={d?.schedule.best?.reason}/>
    </div>

    <Section icon={<Network size={17}/>} title="Compute nodes"
      subtitle="Other machines on your LAN (Linux servers or Macs) that report their health and can serve models. In Ask AI and agents, the provider “Nodes · auto” sends each request to the least busy node that has the model."
      right={<button className="os-action" onClick={() => setAdding({})}><Plus size={14}/> Add node</button>}>
      {d && d.nodes.length === 0 && <div className="rounded-xl border border-dashed border-slate-800 p-8 text-center text-xs text-slate-500">
        No nodes yet. Click “Add node” to get a one-line install command for another machine.</div>}
      {d && <div className="grid gap-3 xl:grid-cols-2">
        <More first={6} items={d.nodes}>{n => <NodeCard key={n.id} n={n} versions={versions} latest={d.agent_version} onUpdate={() => setAdding({ update: n.name })} rank={d.schedule.ranking.find(r => r.id === n.id)} onChanged={() => void load()}/>}</More>
      </div>}
    </Section>
  </div>
}


// The backup password lives in the macOS Keychain. Without it, encrypted backups cannot be
// restored on another Mac, so the owner can show and copy it here (on this Mac only).
function BackupPassword() {
  const [pw, setPw] = useState('')
  const [asking, setAsking] = useState(false)
  const [copied, setCopied] = useState(false)
  const [err, setErr] = useState('')
  const reveal = async () => {
    setAsking(false); setErr('')
    try { setPw((await call('/backups/passphrase/reveal', { method: 'POST' })).passphrase) } catch (e) { setErr(e instanceof Error ? e.message : String(e)) }
  }
  const copy = async () => { await navigator.clipboard.writeText(pw); setCopied(true); setTimeout(() => setCopied(false), 2000) }
  return <div className="rounded-lg border border-slate-800 p-2 text-xs">
    <div className="flex flex-wrap items-center gap-2">
      <Lock size={13} className="text-slate-400"/>
      <span className="flex-1 text-slate-300">Recovery password. You need it to restore an encrypted backup on another Mac (or after reinstalling macOS). Keep a copy off this Mac, e.g. in a password manager.</span>
      {!pw && !asking && <button className="os-action" onClick={() => setAsking(true)}>Show password</button>}
      {asking && <span className="inline-flex items-center gap-2 rounded-lg border border-amber-800 bg-amber-950/30 px-2 py-1 text-amber-200">
        Show it on screen?
        <button className="rounded bg-white/10 px-2 py-0.5 hover:bg-white/20" onClick={() => void reveal()}>Yes</button>
        <button className="rounded px-1 py-0.5 text-slate-400 hover:text-white" onClick={() => setAsking(false)}>Cancel</button>
      </span>}
    </div>
    {pw && <div className="mt-2 flex flex-wrap items-center gap-2">
      <code className="select-all rounded bg-slate-900 px-2 py-1 font-mono text-slate-100">{pw}</code>
      <button className="os-action" onClick={() => void copy()}>{copied ? <Check size={13}/> : <Copy size={13}/>}{copied ? 'Copied' : 'Copy'}</button>
      <button className="os-action" onClick={() => setPw('')}>Hide</button>
    </div>}
    <div className="mt-1 text-[11px] text-slate-500">Also in Keychain Access: login keychain, item "local-ai-os", account "backup-passphrase".</div>
    {err && <div className="mt-1 text-rose-300">{err}</div>}
  </div>
}
