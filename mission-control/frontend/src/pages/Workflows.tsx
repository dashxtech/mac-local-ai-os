// Phase 6 (167): Workflows (visual editor, runs, versions, templates),
// Scheduler and Notifications.
import { NotifyChannels } from '../components/NotifyChannels'
import type { NotifySettings } from '../components/NotifyChannels'
import { useCallback, useEffect, useRef, useState } from 'react'
import {
  Workflow as WorkflowIcon, Plus, Save, Play, Trash2, Ban, RotateCcw, History, Bell,
  CheckCircle2, XCircle, CalendarClock, LayoutTemplate, Link2, X,
} from 'lucide-react'
import { ensureSession } from '../lib/session'
import { Markdown } from './Markdown'
import { usePoll } from '../lib/api'
import { describeCron, parseCron, toCron } from '../lib/humanize'
import type { Sched } from '../lib/humanize'
import { Readable } from '../components/Readable'
import { More } from '../components/More'

const TRIGGER_LABEL: Record<string, string> = { manual: 'Run now', schedule: 'Schedule', retry: 'Retry', api: 'API', automation: 'Automation' }
const tzNote = (tz: string | null) => !tz || tz === 'local' ? '' : ` (${tz})`

function ScheduleSelect({ value, onChange }: { value: string, onChange: (cron: string) => void }) {
  const manual = !value.trim()
  const sched = parseCron(value.trim() || '0 8 * * *')
  const setSched = (p: Partial<Sched>) => onChange(toCron({ ...sched, ...p }))
  return <div className="space-y-1">
    <div className="grid grid-cols-2 gap-2">
      <label className="grid gap-1 text-xs">Runs
        <select className="os-field" value={manual ? 'manual' : sched.mode} onChange={e => e.target.value === 'manual' ? onChange('')
          : setSched({ mode: e.target.value as Sched['mode'], cron: sched.cron || '0 8 * * *' })}>
          <option value="manual">Only when started by hand</option><option value="daily">Every day</option>
          <option value="weekdays">Weekdays</option><option value="hourly">Every hour</option>
          <option value="minutes">Every N minutes</option><option value="cron">Custom (cron)</option></select></label>
      {!manual && (sched.mode === 'daily' || sched.mode === 'weekdays') && <label className="grid gap-1 text-xs">At
        <input type="time" className="os-field" value={sched.time} onChange={e => setSched({ time: e.target.value })}/></label>}
      {!manual && sched.mode === 'minutes' && <label className="grid gap-1 text-xs">Minutes
        <input type="number" min={1} max={59} className="os-field" value={sched.minutes} onChange={e => setSched({ minutes: +e.target.value })}/></label>}
      {!manual && sched.mode === 'cron' && <label className="grid gap-1 text-xs">Cron (min hour day month weekday)
        <input className="os-field font-mono" value={value} onChange={e => onChange(e.target.value)}/></label>}
    </div>
    {!manual && <div className="text-[11px] text-slate-400">{describeCron(value)}</div>}
  </div>
}

async function call(path: string, init: RequestInit = {}) {
  await ensureSession()
  const r = await fetch('/api/v1' + path, {
    ...init, cache: 'no-store',
    headers: init.body ? { 'Content-Type': 'application/json' } : {},
  })
  if (r.status === 204) return {}
  const data = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${r.status}`)
  return data
}

function useRun() {
  const [error, setError] = useState('')
  const run = useCallback(async (fn: () => Promise<void>) => {
    setError('')
    try { await fn() } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }, [])
  return { error, run, setError }
}

function ErrorLine({ error }: { error: string }) {
  return error ? <div className="rounded-lg border border-rose-800 bg-rose-950/30 p-2 text-sm text-rose-300">{error}</div> : null
}

type Cfg = Record<string, unknown>
type WNode = { id: string, type: string, name: string, x: number, y: number, config: Cfg, retry?: { max?: number, delay?: number }, on_error?: string, timeout?: number }
type WEdge = { from: string, to: string, condition?: string }
type Definition = { nodes: WNode[], edges: WEdge[] }
type Wf = {
  id: string, name: string, description: string, enabled: boolean, version: number, next_run: string | null,
  schedule: string | null, timezone: string | null, definition: Definition,
  last_run: { id: string, status: string, started_at: string } | null,
}
type Run = { id: string, status: string, trigger: string, started_at: string, finished_at: string | null, error: string | null, version: number }
type NodeRun = { status: string, attempt: number, error: string | null, output: Record<string, unknown> | null }
type RunFull = Run & { nodes: Record<string, NodeRun>, definition: Definition }

const W = 170, H = 56

const STATUS_FILL: Record<string, string> = {
  completed: '#065f46', failed: '#7f1d1d', running: '#1e3a8a', waiting: '#78350f', skipped: '#334155', pending: '#1e293b',
}
const EDGE_COLOR: Record<string, string> = { always: '#64748b', true: '#10b981', false: '#f43f5e', success: '#10b981', error: '#f59e0b' }

const DEFAULT_CONFIG: Record<string, Cfg> = {
  trigger: { schedule: '', timezone: Intl.DateTimeFormat().resolvedOptions().timeZone },
  agent: { agent_id: 'developer', prompt: '', workspace: '' },
  llm: { provider: 'splash', model: '', prompt: '', system: '' },
  shell: { command: '', workspace: '', timeout: 300, network: false, allow_failure: false },
  http: { method: 'GET', url: 'https://', body: '', secret_ref: '', allow_failure: false },
  condition: { left: '{{nodes.x.output}}', op: 'contains', right: '' },
  approval: { title: 'Approve?', details: '' },
  notify: { title: '', body: '', level: 'info' },
  delay: { seconds: 60 },
  set: { vars: {} },
}

function Field({ label, children }: { label: string, children: React.ReactNode }) {
  return <label className="grid gap-1 text-xs"><span className="text-slate-400">{label}</span>{children}</label>
}

function NodeConfig({ node, onChange, agents }: { node: WNode, onChange: (n: WNode) => void, agents: { id: string, name: string }[] }) {
  const c = node.config
  const set = (k: string, v: unknown) => onChange({ ...node, config: { ...c, [k]: v } })
  const text = (k: string, area = false, ph = '') => area
    ? <textarea className="os-field min-h-20 font-mono text-xs" placeholder={ph} value={String(c[k] ?? '')} onChange={e => set(k, e.target.value)}/>
    : <input className="os-field" placeholder={ph} value={String(c[k] ?? '')} onChange={e => set(k, e.target.value)}/>
  const check = (k: string, label: string) => <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={!!c[k]} onChange={e => set(k, e.target.checked)}/>{label}</label>
  return <div className="space-y-2">
    <Field label="Name"><input className="os-field" value={node.name} onChange={e => onChange({ ...node, name: e.target.value })}/></Field>
    {node.type === 'trigger' && <>
      <ScheduleSelect value={String(c.schedule ?? '')} onChange={v => set('schedule', v)}/>
      <Field label="Time zone (local = this Mac's time)">{text('timezone')}</Field>
    </>}
    {node.type === 'agent' && <>
      <Field label="Agent"><select className="os-field" value={String(c.agent_id ?? '')} onChange={e => set('agent_id', e.target.value)}>
        {agents.map(a => <option key={a.id} value={a.id}>{a.name}</option>)}</select></Field>
      <Field label="Task (use {{nodes.<id>.output}}, {{input.x}})">{text('prompt', true)}</Field>
      <Field label="Workspace folder (optional)">{text('workspace')}</Field>
    </>}
    {node.type === 'llm' && <>
      <Field label="Provider">{text('provider')}</Field>
      <Field label="Model (optional)">{text('model')}</Field>
      <Field label="System prompt">{text('system', true)}</Field>
      <Field label="Prompt">{text('prompt', true)}</Field>
    </>}
    {node.type === 'shell' && <>
      <Field label="Command (zsh, sandboxed)">{text('command', true)}</Field>
      <Field label="Workspace folder (optional)">{text('workspace')}</Field>
      <Field label="Timeout (s)"><input className="os-field" type="number" value={Number(c.timeout ?? 300)} onChange={e => set('timeout', Number(e.target.value))}/></Field>
      {check('network', 'Allow network (e.g. git pull)')}
      {check('allow_failure', 'Non-zero exit code is OK')}
    </>}
    {node.type === 'http' && <>
      <Field label="Method"><select className="os-field" value={String(c.method ?? 'GET')} onChange={e => set('method', e.target.value)}>
        {['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map(m => <option key={m}>{m}</option>)}</select></Field>
      <Field label="URL">{text('url')}</Field>
      <Field label="Body">{text('body', true)}</Field>
      <Field label="Bearer token from API Vault (name, optional)">{text('secret_ref')}</Field>
      {check('allow_failure', 'HTTP errors are OK')}
    </>}
    {node.type === 'condition' && <>
      <Field label="Value">{text('left', false, '{{nodes.x.output}}')}</Field>
      <Field label="Operator"><select className="os-field" value={String(c.op ?? 'contains')} onChange={e => set('op', e.target.value)}>
        {['contains', 'not_contains', 'equals', 'not_equals', 'regex', 'gt', 'lt', 'empty', 'not_empty'].map(o => <option key={o}>{o}</option>)}</select></Field>
      <Field label="Compare with">{text('right')}</Field>
      <p className="text-[11px] text-slate-500">Connect the next nodes with “true” / “false” edges.</p>
    </>}
    {node.type === 'approval' && <>
      <Field label="Question">{text('title')}</Field>
      <Field label="Details shown to you">{text('details', true)}</Field>
    </>}
    {node.type === 'notify' && <>
      <Field label="Title">{text('title')}</Field>
      <Field label="Text">{text('body', true)}</Field>
      <Field label="Level"><select className="os-field" value={String(c.level ?? 'info')} onChange={e => set('level', e.target.value)}>
        {['info', 'warning', 'error'].map(l => <option key={l}>{l}</option>)}</select></Field>
    </>}
    {node.type === 'delay' && <Field label="Seconds"><input className="os-field" type="number" value={Number(c.seconds ?? 60)} onChange={e => set('seconds', Number(e.target.value))}/></Field>}
    {node.type === 'set' && <Field label='Variables (JSON), e.g. {"env": "prod"}'>
      <textarea className="os-field min-h-16 font-mono text-xs" defaultValue={JSON.stringify(c.vars ?? {}, null, 1)}
        onBlur={e => { try { set('vars', JSON.parse(e.target.value)) } catch { /* keep */ } }}/></Field>}
    {node.type !== 'trigger' && <div className="grid grid-cols-3 gap-2 border-t border-slate-800 pt-2">
      <Field label="Attempts"><input className="os-field" type="number" min={1} max={10} value={node.retry?.max ?? 1}
        onChange={e => onChange({ ...node, retry: { ...node.retry, max: Number(e.target.value) } })}/></Field>
      <Field label="Retry delay (s)"><input className="os-field" type="number" value={node.retry?.delay ?? 5}
        onChange={e => onChange({ ...node, retry: { ...node.retry, delay: Number(e.target.value) } })}/></Field>
      <Field label="On error"><select className="os-field" value={node.on_error ?? 'fail'} onChange={e => onChange({ ...node, on_error: e.target.value })}>
        <option value="fail">stop run</option><option value="continue">continue</option></select></Field>
    </div>}
  </div>
}

function Canvas({ def, setDef, selected, setSelected, statuses, readOnly }: {
  def: Definition, setDef: (d: Definition) => void, selected: string | null, setSelected: (id: string | null) => void,
  statuses?: Record<string, NodeRun>, readOnly?: boolean,
}) {
  const svg = useRef<SVGSVGElement>(null)
  const [drag, setDrag] = useState<{ id: string, dx: number, dy: number } | null>(null)
  const [linkFrom, setLinkFrom] = useState<string | null>(null)
  const byId = Object.fromEntries(def.nodes.map(n => [n.id, n]))
  const width = Math.max(900, ...def.nodes.map(n => n.x + W + 60))
  const height = Math.max(360, ...def.nodes.map(n => n.y + H + 60))

  function point(e: React.PointerEvent) {
    const r = svg.current!.getBoundingClientRect()
    return { x: e.clientX - r.left, y: e.clientY - r.top }
  }

  function cycleEdge(i: number) {
    if (readOnly) return
    const order = ['always', 'true', 'false', 'success', 'error', 'delete']
    const e = def.edges[i]
    const next = order[(order.indexOf(e.condition ?? 'always') + 1) % order.length]
    setDef({ ...def, edges: next === 'delete' ? def.edges.filter((_, j) => j !== i) : def.edges.map((x, j) => j === i ? { ...x, condition: next } : x) })
  }

  return <div className="overflow-auto rounded-lg border border-slate-800 bg-black/20">
    {!readOnly && <div className="px-3 pt-2 text-[11px] text-slate-500">
      Drag nodes to move. Click ⚬ on a node, then another node, to connect. Click an edge label to change it (always → true → false → success → error → delete).
      {linkFrom && <span className="ml-2 text-indigo-300">Connecting from {linkFrom}… <button onClick={() => setLinkFrom(null)}>cancel</button></span>}
    </div>}
    <svg ref={svg} width={width} height={height}
      onPointerMove={e => { if (drag && !readOnly) { const p = point(e); setDef({ ...def, nodes: def.nodes.map(n => n.id === drag.id ? { ...n, x: Math.max(0, Math.round(p.x - drag.dx)), y: Math.max(0, Math.round(p.y - drag.dy)) } : n) }) } }}
      onPointerUp={() => setDrag(null)}
      onClick={e => { if (e.target === svg.current) setSelected(null) }}>
      <defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#64748b"/></marker></defs>
      {def.edges.map((e, i) => {
        const a = byId[e.from], b = byId[e.to]
        if (!a || !b) return null
        const x1 = a.x + W, y1 = a.y + H / 2, x2 = b.x, y2 = b.y + H / 2
        const mx = (x1 + x2) / 2
        const cond = e.condition ?? 'always'
        return <g key={i}>
          <path d={`M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`} stroke={EDGE_COLOR[cond]} strokeWidth="2" fill="none" markerEnd="url(#arrow)"/>
          {(cond !== 'always' || !readOnly) && <text x={mx} y={(y1 + y2) / 2 - 6} fill={EDGE_COLOR[cond]} fontSize="11" textAnchor="middle"
            className={readOnly ? '' : 'cursor-pointer'} onClick={() => cycleEdge(i)}>{cond}</text>}
        </g>
      })}
      {def.nodes.map(n => {
        const st = statuses?.[n.id]?.status
        return <g key={n.id} transform={`translate(${n.x},${n.y})`}
          onPointerDown={e => { if (readOnly) return; const p = point(e); setDrag({ id: n.id, dx: p.x - n.x, dy: p.y - n.y }); e.stopPropagation() }}
          onClick={e => {
            e.stopPropagation()
            if (linkFrom && linkFrom !== n.id && !readOnly) {
              if (!def.edges.some(x => x.from === linkFrom && x.to === n.id)) setDef({ ...def, edges: [...def.edges, { from: linkFrom, to: n.id, condition: byId[linkFrom]?.type === 'condition' ? 'true' : 'always' }] })
              setLinkFrom(null)
            } else setSelected(n.id)
          }}
          className="cursor-pointer">
          <rect width={W} height={H} rx="10" fill={st ? STATUS_FILL[st] ?? '#1e293b' : '#0f172a'}
            stroke={selected === n.id ? '#818cf8' : '#334155'} strokeWidth={selected === n.id ? 2 : 1}/>
          <text x="12" y="22" fill="#e2e8f0" fontSize="13" fontWeight="600">{n.name.slice(0, 20)}</text>
          <text x="12" y="40" fill="#94a3b8" fontSize="11">{n.type}{st ? ` · ${st}` : ''}{statuses?.[n.id]?.attempt && statuses[n.id].attempt > 1 ? ` (try ${statuses[n.id].attempt})` : ''}</text>
          {!readOnly && <circle cx={W} cy={H / 2} r="7" fill={linkFrom === n.id ? '#818cf8' : '#475569'}
            onClick={e => { e.stopPropagation(); setLinkFrom(n.id) }} onPointerDown={e => e.stopPropagation()}/>}
        </g>
      })}
    </svg>
  </div>
}

export function WorkflowsManager() {
  const [items, setItems] = useState<Wf[]>([])
  const [types, setTypes] = useState<Record<string, string>>({})
  const [templates, setTemplates] = useState<{ id: string, name: string, description: string }[]>([])
  const [agents, setAgents] = useState<{ id: string, name: string }[]>([])
  const [current, setCurrent] = useState<Wf | null>(null)
  const [def, setDef] = useState<Definition>({ nodes: [], edges: [] })
  const [meta, setMeta] = useState({ name: '', description: '', enabled: true })
  const [selected, setSelected] = useState<string | null>(null)
  const [runs, setRuns] = useState<Run[]>([])
  const [versions, setVersions] = useState<{ version: number, note: string | null, created_at: string }[]>([])
  const [runView, setRunView] = useState<RunFull | null>(null)
  const [preview, setPreview] = useState<string[]>([])
  const [saved, setSaved] = useState('')
  const { error, run } = useRun()

  const load = useCallback(() => run(async () => {
    const d = await call('/workflows')
    setItems(d.workflows); setTypes(d.node_types); setTemplates(d.templates)
    try { setAgents((await call('/agents')).agents.filter((a: { enabled: boolean }) => a.enabled)) } catch { /* optional */ }
  }), [run])
  useEffect(() => { void load() }, [load])

  const open = useCallback((id: string) => run(async () => {
    const w = await call(`/workflows/${id}`)
    setCurrent(w); setDef(w.definition); setMeta({ name: w.name, description: w.description, enabled: w.enabled })
    setRuns(w.runs); setVersions(w.versions); setSelected(null); setRunView(null)
  }), [run])

  // live run view
  useEffect(() => {
    if (!runView || ['completed', 'failed', 'cancelled'].includes(runView.status)) return
    const t = window.setTimeout(() => void run(async () => {
      setRunView(await call(`/workflows/runs/${runView.id}`))
      if (current) setRuns((await call(`/workflows/${current.id}`)).runs)
    }), 1500)
    return () => window.clearTimeout(t)
  }, [runView, current, run])

  // cron preview
  const trigger = def.nodes.find(n => n.type === 'trigger')
  const schedule = String(trigger?.config.schedule ?? '')
  const tz = String(trigger?.config.timezone ?? 'UTC')
  useEffect(() => {
    if (!schedule.trim()) { setPreview([]); return }
    const t = window.setTimeout(() => void (async () => {
      try { setPreview((await call('/workflows/cron/preview', { method: 'POST', body: JSON.stringify({ schedule, timezone: tz }) })).next) }
      catch (e) { setPreview([e instanceof Error ? e.message : 'invalid']) }
    })(), 400)
    return () => window.clearTimeout(t)
  }, [schedule, tz])

  function newWorkflow() {
    setCurrent({ id: '', name: 'New workflow', description: '', enabled: true, version: 0, next_run: null, schedule: null, timezone: null, definition: { nodes: [], edges: [] }, last_run: null })
    setMeta({ name: 'New workflow', description: '', enabled: true })
    setDef({ nodes: [{ id: 'start', type: 'trigger', name: 'Start', x: 40, y: 120, config: { ...DEFAULT_CONFIG.trigger } }], edges: [] })
    setRuns([]); setVersions([]); setRunView(null)
  }

  function addNode(type: string) {
    let i = 1
    while (def.nodes.some(n => n.id === `${type}${i}`)) i++
    const id = `${type}${i}`
    const last = def.nodes[def.nodes.length - 1]
    const n: WNode = { id, type, name: `${type} ${i}`, x: last ? last.x + W + 50 : 40, y: last ? last.y : 120, config: structuredClone(DEFAULT_CONFIG[type] ?? {}) }
    setDef({ nodes: [...def.nodes, n], edges: last ? [...def.edges, { from: last.id, to: id, condition: last.type === 'condition' ? 'true' : 'always' }] : def.edges })
    setSelected(id)
  }

  function removeNode(id: string) {
    setDef({ nodes: def.nodes.filter(n => n.id !== id), edges: def.edges.filter(e => e.from !== id && e.to !== id) })
    setSelected(null)
  }

  function save() {
    void run(async () => {
      const body = { ...meta, definition: def }
      const w = current?.id
        ? await call(`/workflows/${current.id}`, { method: 'PUT', body: JSON.stringify(body) })
        : await call('/workflows', { method: 'POST', body: JSON.stringify(body) })
      setSaved(`Saved (version ${w.version})${w.next_run ? `, next run ${new Date(w.next_run).toLocaleString()}` : ''}`)
      setTimeout(() => setSaved(''), 4000)
      await load(); await open(w.id)
    })
  }

  function start() {
    if (!current?.id) return
    void run(async () => {
      const r = await call(`/workflows/${current.id}/run`, { method: 'POST', body: JSON.stringify({ input: {} }) })
      setRunView(await call(`/workflows/runs/${r.run_id}`))
    })
  }

  function fromTemplate(id: string) {
    void run(async () => { const w = await call('/workflows/from-template', { method: 'POST', body: JSON.stringify({ template: id }) }); await load(); await open(w.id) })
  }

  const sel = def.nodes.find(n => n.id === selected) ?? null

  return <div className="space-y-5 text-sm">
    <ErrorLine error={error}/>
    {!current && <>
      <section className="os-panel p-5">
        <div className="mb-3 flex items-center justify-between">
          <h2 className="flex items-center gap-2 font-semibold"><WorkflowIcon size={17}/> Workflows</h2>
          <button className="os-action" onClick={newWorkflow}><Plus size={14}/> New workflow</button>
        </div>
        {items.length === 0 && <p className="text-slate-500">No workflows yet. Start from a template below.</p>}
        <table className="w-full text-left text-xs">
          {items.length > 0 && <thead><tr className="text-[11px] text-slate-500">
            <th className="py-1 font-normal">Name</th><th className="font-normal">Status</th><th className="font-normal">Schedule</th>
            <th className="font-normal">Next run</th><th className="font-normal">Last run</th><th className="font-normal">Version</th></tr></thead>}
          <tbody>
          <More as="tr" items={items}>{w => <tr key={w.id} className="cursor-pointer border-t border-slate-800 hover:bg-slate-500/10" onClick={() => void open(w.id)}>
            <td className="py-2 font-medium">{w.name}</td>
            <td>{w.enabled ? 'enabled' : <span className="text-slate-500">disabled</span>}</td>
            <td title={w.schedule ?? undefined}>{w.schedule ? describeCron(w.schedule) + tzNote(w.timezone) : 'Manual only'}</td>
            <td>{w.next_run ? new Date(w.next_run).toLocaleString() : '—'}</td>
            <td>{w.last_run ? `${w.last_run.status} · ${new Date(w.last_run.started_at).toLocaleString()}` : 'Never run'}</td>
            <td title="Each save keeps a version you can restore">{w.version}</td>
          </tr>}</More>
        </tbody></table>
      </section>
      <section className="os-panel p-5">
        <h2 className="mb-3 flex items-center gap-2 font-semibold"><LayoutTemplate size={17}/> Templates</h2>
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          <More first={6} items={templates}>{t => <div key={t.id} className="rounded-lg border border-slate-800 p-3">
            <div className="font-medium">{t.name}</div>
            <p className="my-2 text-xs text-slate-400">{t.description}</p>
            <button className="os-action" onClick={() => fromTemplate(t.id)}><Plus size={13}/> Use template</button>
          </div>}</More>
        </div>
        <p className="mt-2 text-[11px] text-slate-500">Workflows from templates start disabled, so nothing runs on a schedule before you check the settings (e.g. the repository folder).</p>
      </section>
    </>}

    {current && <>
      <section className="os-panel space-y-3 p-5">
        <div className="flex flex-wrap items-center gap-2">
          <button className="os-action" onClick={() => { setCurrent(null); void load() }}>← All workflows</button>
          <input className="os-field min-w-64 flex-1 font-semibold" value={meta.name} onChange={e => setMeta({ ...meta, name: e.target.value })}/>
          <label className="flex items-center gap-1 text-xs"><input type="checkbox" checked={meta.enabled} onChange={e => setMeta({ ...meta, enabled: e.target.checked })}/> enabled (schedule active)</label>
          <button className="os-action" onClick={save}><Save size={14}/> Save</button>
          {current.id && <button className="os-action" onClick={start}><Play size={14}/> Run now</button>}
          {current.id && <button className="os-action" onClick={() => { if (confirm('Delete this workflow?')) void run(async () => { await call(`/workflows/${current.id}`, { method: 'DELETE' }); setCurrent(null); await load() }) }}><Trash2 size={14}/></button>}
        </div>
        {saved && <div className="text-xs text-emerald-400">{saved}</div>}
        {preview.length > 0 && <div className="text-[11px] text-slate-400">Next runs: {preview.map(p => p.includes('T') ? new Date(p).toLocaleString() : p).join(' · ')}</div>}
        <div className="flex flex-wrap gap-1">
          {Object.entries(types).filter(([t]) => t !== 'trigger').map(([t, d]) => <button key={t} className="os-action" title={d} onClick={() => addNode(t)}><Plus size={12}/> {t}</button>)}
        </div>
        <div className="grid gap-3 xl:grid-cols-[minmax(0,1fr)_320px]">
          <Canvas def={runView ? runView.definition : def} setDef={setDef} selected={selected} setSelected={setSelected}
            statuses={runView?.nodes} readOnly={!!runView}/>
          <div className="rounded-lg border border-slate-800 p-3">
            {runView ? <div className="space-y-2 text-xs">
              <div className="flex items-center justify-between"><b>Run {runView.id.slice(0, 8)} · {runView.status}</b>
                <button onClick={() => setRunView(null)}><X size={14}/></button></div>
              {runView.error && <div className="text-rose-300">{runView.error}</div>}
              {!['completed', 'failed', 'cancelled'].includes(runView.status) &&
                <button className="os-action" onClick={() => void run(async () => setRunView(await call(`/workflows/runs/${runView.id}/cancel`, { method: 'POST' }).then(() => call(`/workflows/runs/${runView.id}`))))}><Ban size={13}/> Cancel</button>}
              {selected && runView.nodes[selected] && <div>
                <div className="font-medium">{selected}: {runView.nodes[selected].status}</div>
                {runView.nodes[selected].error && <div className="text-rose-300">{runView.nodes[selected].error}</div>}
                {typeof runView.nodes[selected].output?.text === 'string'
                  ? <div className="mt-1 max-h-96 overflow-auto rounded bg-black/20 p-3"><Markdown text={String(runView.nodes[selected].output?.text)}/></div>
                  : <div className="mt-1 max-h-80 overflow-auto rounded bg-black/20 p-2"><Readable value={runView.nodes[selected].output ?? {}}/></div>}
              </div>}
              {!selected && <p className="text-slate-500">Click a node to see its output.</p>}
            </div> : sel ? <div className="space-y-2">
              <div className="flex items-center justify-between text-xs"><span className="font-mono text-slate-400">{sel.id} · {sel.type}</span>
                {sel.type !== 'trigger' && <button onClick={() => removeNode(sel.id)}><Trash2 size={13}/></button>}</div>
              <NodeConfig node={sel} agents={agents} onChange={n => setDef({ ...def, nodes: def.nodes.map(x => x.id === n.id ? n : x) })}/>
            </div> : <p className="text-xs text-slate-500">Select a node to edit it. Use {'{{nodes.<id>.output}}'} to pass results between nodes, {'{{input.x}}'} for run input, {'{{vars.x}}'} for variables.</p>}
          </div>
        </div>
      </section>

      {current.id && <div className="grid gap-5 xl:grid-cols-2">
        <section className="os-panel p-5">
          <h2 className="mb-2 flex items-center gap-2 font-semibold"><History size={16}/> Runs</h2>
          {runs.length === 0 && <p className="text-xs text-slate-500">No runs yet.</p>}
          <table className="w-full text-left text-xs">
            {runs.length > 0 && <thead><tr className="text-[11px] text-slate-500"><th className="py-1 font-normal">Started</th>
              <th className="font-normal">How</th><th className="font-normal">Version</th><th className="font-normal">Result</th><th className="font-normal">Took</th><th/></tr></thead>}
            <tbody>
            <More as="tr" items={runs}>{r => <tr key={r.id} className="cursor-pointer border-t border-slate-800 hover:bg-slate-500/10"
              onClick={() => void run(async () => { setRunView(await call(`/workflows/runs/${r.id}`)); setSelected(null) })}>
              <td className="py-1">{new Date(r.started_at).toLocaleString()}</td><td>{TRIGGER_LABEL[r.trigger] ?? r.trigger}</td><td>{r.version}</td>
              <td className={r.status === 'failed' ? 'text-rose-400' : r.status === 'completed' ? 'text-emerald-400' : 'text-sky-300'}>{r.status}</td>
              <td>{r.finished_at ? `${Math.round((+new Date(r.finished_at) - +new Date(r.started_at)) / 1000)} s` : ''}</td>
              <td>{['failed', 'cancelled'].includes(r.status) && <button onClick={e => { e.stopPropagation(); void run(async () => { const x = await call(`/workflows/runs/${r.id}/retry`, { method: 'POST' }); setRunView(await call(`/workflows/runs/${x.run_id}`)) }) }}><RotateCcw size={12}/></button>}</td>
            </tr>}</More>
          </tbody></table>
        </section>
        <section className="os-panel p-5">
          <h2 className="mb-2 font-semibold">Versions</h2>
          <table className="w-full text-left text-xs"><tbody>
            <More as="tr" items={versions}>{v => <tr key={v.version} className="border-t border-slate-800">
              <td className="py-1">Version {v.version}{v.version === current.version ? ' (current)' : ''}</td><td>{v.note}</td><td>{new Date(v.created_at).toLocaleString()}</td>
              <td>{v.version !== current.version && <button className="os-action" onClick={() => void run(async () => { await call(`/workflows/${current.id}/versions/${v.version}/restore`, { method: 'POST' }); await open(current.id) })}>restore</button>}</td>
            </tr>}</More>
          </tbody></table>
        </section>
      </div>}
    </>}
  </div>
}

export function SchedulerPanel() {
  const [items, setItems] = useState<Wf[]>([])
  const { error, run } = useRun()
  const load = useCallback(() => run(async () => { setItems((await call('/workflows')).workflows) }), [run])
  useEffect(() => { void load() }, [load])

  function toggle(w: Wf) {
    void run(async () => {
      await call(`/workflows/${w.id}`, { method: 'PUT', body: JSON.stringify({ name: w.name, description: w.description, enabled: !w.enabled, definition: w.definition }) })
      await load()
    })
  }

  const scheduled = items.filter(w => w.schedule)
  return <section className="os-panel p-5 text-sm">
    <ErrorLine error={error}/>
    <h2 className="mb-2 flex items-center gap-2 font-semibold"><CalendarClock size={17}/> Scheduled workflows</h2>
    <p className="mb-3 text-xs text-slate-400">Schedules are set on the Start node of a workflow. Runs that were missed while the backend was off start once when it is back. A workflow never runs twice at the same time.</p>
    {scheduled.length === 0 && <p className="text-slate-500">No scheduled workflows.</p>}
    <table className="w-full text-left text-xs"><tbody>
      <More as="tr" items={scheduled}>{w => <tr key={w.id} className="border-t border-slate-800">
        <td className="py-2 font-medium">{w.name}</td>
        <td title={w.schedule ?? undefined}>{describeCron(w.schedule)}</td><td>{w.timezone === 'local' ? 'Mac time' : w.timezone}</td>
        <td>{w.enabled && w.next_run ? new Date(w.next_run).toLocaleString() : '—'}</td>
        <td>{w.last_run ? `${w.last_run.status} · ${new Date(w.last_run.started_at).toLocaleString()}` : 'Never run'}</td>
        <td><button className="os-action" onClick={() => toggle(w)}>{w.enabled ? 'Disable' : 'Enable'}</button></td>
      </tr>}</More>
    </tbody></table>
  </section>
}

type WApproval = { id: string, run_id: string, title: string, details: string, workflow_name: string | null, created_at: string }

export function WorkflowApprovals() {
  const [items, setItems] = useState<WApproval[]>([])
  const [notes, setNotes] = useState<Record<string, string>>({})
  const { error, run } = useRun()
  const load = useCallback(() => run(async () => { setItems((await call('/workflows/approvals?status=pending')).approvals) }), [run])
  usePoll(load, 5000)
  function decide(a: WApproval, decision: string) {
    void run(async () => { await call(`/workflows/approvals/${a.id}`, { method: 'POST', body: JSON.stringify({ decision, note: notes[a.id] || null }) }); await load() })
  }
  return <section className="os-panel p-5 text-sm">
    <ErrorLine error={error}/>
    <h2 className="mb-3 flex items-center gap-2 font-semibold"><Link2 size={16}/> Workflow approvals ({items.length})</h2>
    {items.length === 0 && <p className="text-slate-500">No workflow is waiting.</p>}
    <More items={items}>{a => <div key={a.id} className="mb-3 rounded-lg border border-amber-800/60 p-3">
      <div className="font-medium">{a.title} <span className="text-xs text-slate-500">· {a.workflow_name}</span></div>
      {a.details && <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap rounded bg-black/30 p-2 text-xs">{a.details}</pre>}
      <div className="mt-2 flex gap-2">
        <input className="os-field flex-1" placeholder="note (optional)" value={notes[a.id] ?? ''} onChange={e => setNotes({ ...notes, [a.id]: e.target.value })}/>
        <button className="os-action" onClick={() => decide(a, 'approve')}><CheckCircle2 size={14}/> Approve</button>
        <button className="os-action" onClick={() => decide(a, 'reject')}><XCircle size={14}/> Reject</button>
      </div>
    </div>}</More>
  </section>
}

type Note = { id: string, level: string, title: string, body: string, source: string | null, read: boolean, created_at: string, resolved?: boolean }

export function NotificationsPanel() {
  const [items, setItems] = useState<Note[]>([])
  const [settings, setSettings] = useState<NotifySettings | null>(null)
  const { error, run } = useRun()
  const load = useCallback(() => run(async () => {
    const d = await call('/notifications'); setItems(d.notifications); setSettings(d.settings)
  }), [run])
  useEffect(() => { void load() }, [load])
  function saveSettings(s: NotifySettings) {
    setSettings(s)
    void run(async () => { setSettings(await call('/notifications/settings', { method: 'PUT', body: JSON.stringify({ macos: s.macos, approvals: s.approvals }) })) })
  }
  const color: Record<string, string> = { error: 'text-rose-400', warning: 'text-amber-400', info: 'text-sky-300' }
  return <section className="os-panel p-5 text-sm">
    <ErrorLine error={error}/>
    <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
      <h2 className="flex items-center gap-2 font-semibold"><Bell size={17}/> Notifications</h2>
      <div className="flex flex-wrap items-center gap-3 text-xs">
        {settings && <>
        <label className="flex items-center gap-1"><input type="checkbox" checked={settings.macos} onChange={e => saveSettings({ ...settings, macos: e.target.checked })}/> macOS banners</label>
        <label className="flex items-center gap-1"><input type="checkbox" checked={settings.approvals} onChange={e => saveSettings({ ...settings, approvals: e.target.checked })}/> notify when an agent needs approval</label>
        </>}
        <button className="os-action" onClick={() => void run(async () => { await call('/notifications/read', { method: 'POST' }); await load() })}>Mark all read</button>
      </div>
    </div>
    {settings && <NotifyChannels key={settings.email.host + settings.email.to} settings={settings} onSaved={setSettings}/>}
    {items.length === 0 && <p className="text-slate-500">No notifications.</p>}
    <More items={items}>{n => <div key={n.id} className={`border-t border-slate-800 py-2 ${n.read ? 'opacity-60' : ''}`}>
      <div className="flex justify-between"><span className={`font-medium ${n.resolved ? 'text-slate-400' : color[n.level] ?? ''}`}>{n.title}
        {n.resolved && <span className="ml-2 rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-normal text-slate-400">handled</span>}</span>
        <span className="text-xs text-slate-500">{n.source} · {new Date(n.created_at).toLocaleString()}</span></div>
      {n.body && <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap text-xs text-slate-300">{n.body}</pre>}
    </div>}</More>
  </section>
}
