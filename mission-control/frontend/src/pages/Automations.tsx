// Automations: When -> Only if -> Do. A lighter companion to Workflows:
// one trigger, a few conditions, a few steps, and a run history.
import { useCallback, useState } from 'react'
import { describeCron, parseCron, toCron } from '../lib/humanize'
import type { Sched } from '../lib/humanize'
import type { ReactNode } from 'react'
import {
  ArrowDown, ArrowRight, ArrowUp, Bell, Bot, CalendarClock, CheckCircle2, Copy, Filter, FolderOpen,
  History, Pencil, Play, Plus, RefreshCw, Rss, Save, Sparkles, Trash2, TriangleAlert, Webhook, Workflow, X, Zap,
} from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ConfirmButton, ErrorLine, Pill, Section, Stat, Toggle } from '../components/ui'
import { More } from '../components/More'

type Obj = Record<string, any>
type Auto = { id?: string, name: string, enabled: boolean, when: Obj, only_if: Obj[], do: Obj[], state?: Obj, webhook_path?: string, running?: boolean }
type Run = { id: string, automation_id: string, name: string, trigger: string, status: string, reason?: string, error?: string, started_at: string, finished_at?: string, steps: Obj[], event: Obj }
type View = { automations: Auto[], runs: Run[], catalog: { when: Obj, only_if: Obj, do: Obj }, templates: (Auto & { id: string })[] }

const WHEN_ICON: Record<string, ReactNode> = {
  schedule: <CalendarClock size={14}/>, folder: <FolderOpen size={14}/>, webhook: <Webhook size={14}/>,
  rss: <Rss size={14}/>, failed: <TriangleAlert size={14}/>, app: <Zap size={14}/>, manual: <Play size={14}/>,
}
const DO_ICON: Record<string, ReactNode> = {
  ask_ai: <Sparkles size={13}/>, agent: <Bot size={13}/>, workflow: <Workflow size={13}/>, notify: <Bell size={13}/>,
}
const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']

function when(iso?: string) {
  if (!iso) return '—'
  const d = new Date(iso)
  return d.toLocaleDateString() === new Date().toLocaleDateString()
    ? d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : d.toLocaleString([], { dateStyle: 'short', timeStyle: 'short' })
}

function summary(a: Auto) {
  const w = a.when
  switch (w.type) {
    case 'schedule': {
      return describeCron(w.cron || '')
    }
    case 'folder': return `New file in ${w.path}${w.pattern && w.pattern !== '*' ? ` (${w.pattern})` : ''}`
    case 'webhook': return 'Webhook call'
    case 'rss': return `New item in ${(w.url || '').replace(/^https?:\/\//, '').slice(0, 40)}`
    case 'failed': return `Something failed (${w.source || 'any'})`
    case 'app': return `${w.app} opened`
    default: return 'Run by hand'
  }
}

const blank = (): Auto => ({ name: 'New automation', enabled: true, when: { type: 'schedule', cron: '0 8 * * *', timezone: 'local', catch_up: true }, only_if: [], do: [{ type: 'notify', title: '{{automation.name}}', body: '{{event.title}}' }] })

export function AutomationsPage() {
  const [v, setV] = useState<View | null>(null)
  const [agents, setAgents] = useState<Obj[]>([])
  const [workflows, setWorkflows] = useState<Obj[]>([])
  const [providers, setProviders] = useState<Obj[]>([])
  const [edit, setEdit] = useState<Auto | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  const { error, run } = useError()

  const load = useCallback(() => run(async () => { setV(await call('/automations')) }), [run])
  usePoll(load, 10000)
  const extras = useCallback(async () => {
    const [a, w, p] = await Promise.allSettled([call('/agents'), call('/workflows'), call('/ai/providers')])
    if (a.status === 'fulfilled') setAgents(a.value.agents ?? [])
    if (w.status === 'fulfilled') setWorkflows(w.value.workflows ?? [])
    if (p.status === 'fulfilled') setProviders((p.value.providers ?? []).filter((x: Obj) => !x.chat_only))
  }, [])
  usePoll(extras, 120000)

  if (!v) return <ErrorLine error={error}/>
  const today = new Date().toDateString()
  const runsToday = v.runs.filter(r => new Date(r.started_at).toDateString() === today && r.status !== 'skipped')
  const failed = v.runs.filter(r => r.status === 'failed' && Date.now() - +new Date(r.started_at) < 86400000)

  const save = () => edit && run(async () => {
    const body = JSON.stringify({ name: edit.name, enabled: edit.enabled, when: edit.when, only_if: edit.only_if, do: edit.do })
    const saved = await call(edit.id ? `/automations/${edit.id}` : '/automations', { method: edit.id ? 'PUT' : 'POST', body })
    setEdit(null); setOpen(saved.id); await load()
  })
  const toggle = (a: Auto, on: boolean) => run(async () => {
    await call(`/automations/${a.id}`, { method: 'PUT', body: JSON.stringify({ name: a.name, enabled: on, when: a.when, only_if: a.only_if, do: a.do }) })
    await load()
  })
  const runNow = (a: Auto) => run(async () => { await call(`/automations/${a.id}/run`, { method: 'POST', body: '{}' }); setTimeout(load, 800) })
  const remove = (a: Auto) => run(async () => { await call(`/automations/${a.id}`, { method: 'DELETE' }); await load() })
  const rotate = (a: Auto) => run(async () => { await call(`/automations/${a.id}/token`, { method: 'POST' }); await load() })

  return <div className="space-y-5">
    <ErrorLine error={error}/>
    <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
      <Stat label="Automations" value={v.automations.length} hint={`${v.automations.filter(a => a.enabled).length} switched on`} icon={<Zap size={12}/>}/>
      <Stat label="Runs today" value={runsToday.length} hint={`${v.runs.filter(r => r.status === 'skipped').length} skipped by "Only if"`} icon={<History size={12}/>} tone="info"/>
      <Stat label="Failed (24 h)" value={failed.length} tone={failed.length ? 'bad' : 'ok'} hint={failed.length ? failed[0].name : 'all good'} icon={<TriangleAlert size={12}/>}/>
      <Stat label="Next" value={nextRun(v.automations)} hint="scheduled run" icon={<CalendarClock size={12}/>}/>
    </div>

    {edit
      ? <Editor a={edit} set={setEdit} catalog={v.catalog} agents={agents} workflows={workflows} providers={providers} onSave={save} onCancel={() => setEdit(null)}/>
      : <Section icon={<Zap size={16}/>} title="Automations"
        subtitle={<>Each automation is <b className="text-cyan-300">When</b> something happens → <b className="text-amber-300">Only if</b> conditions hold → <b className="text-violet-300">Do</b> steps in order. AI steps use your local model unless you pick another engine; cloud engines get masked text. Agent approvals stay in Approvals.</>}
        right={<button className="os-primary" onClick={() => setEdit(blank())}><Plus size={14}/> New automation</button>}>
        <div className="mb-4 flex flex-wrap items-center gap-2 text-xs">
          <span className="text-slate-500">Start from:</span>
          {v.templates.map(t => <button key={t.id} className="os-action" onClick={() => setEdit({ ...t, id: undefined, enabled: true })}>
            {WHEN_ICON[t.when.type]} {t.name}</button>)}
        </div>
        {v.automations.length === 0 && <p className="rounded-lg border border-dashed border-slate-700 p-6 text-center text-slate-400">No automations yet. Start from a template above.</p>}
        <div className="space-y-2">
          <More items={v.automations}>{a => <div key={a.id} className="rounded-xl border border-slate-800 bg-slate-950/40">
            <div className="flex flex-wrap items-center gap-3 p-3">
              <Toggle on={a.enabled} onChange={on => toggle(a, on)} label="On / off"/>
              <button className="min-w-0 flex-1 text-left" onClick={() => setOpen(open === a.id ? null : a.id!)}>
                <div className="font-medium">{a.name}</div>
                <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-xs text-slate-400">
                  <span className="inline-flex items-center gap-1 text-cyan-300">{WHEN_ICON[a.when.type]}{summary(a)}</span>
                  {a.only_if.length > 0 && <><ArrowRight size={11}/><span className="inline-flex items-center gap-1 text-amber-300"><Filter size={11}/>{a.only_if.length} condition{a.only_if.length > 1 ? 's' : ''}</span></>}
                  <ArrowRight size={11}/>
                  {a.do.map((d, i) => <span key={i} className="inline-flex items-center gap-1 text-violet-300">{DO_ICON[d.type]}{v.catalog.do[d.type]}{i < a.do.length - 1 && ','}</span>)}
                </div>
              </button>
              <div className="flex items-center gap-2 text-xs text-slate-400">
                {a.running ? <Pill tone="info"><RefreshCw size={10} className="animate-spin"/> running</Pill>
                  : a.state?.last_status ? <Pill tone={a.state.last_status === 'done' ? 'ok' : 'bad'}>{a.state.last_status} {when(a.state.last_done)}</Pill> : <Pill tone="off">not run yet</Pill>}
                {a.when.type === 'schedule' && a.enabled && a.state?.next_run && <span title="Next run">next {when(a.state.next_run)}</span>}
              </div>
              <div className="flex items-center gap-1.5">
                <button className="os-action" onClick={() => runNow(a)} disabled={a.running} title="Run now (conditions are not checked)"><Play size={13}/> Run</button>
                <button className="os-action" onClick={() => setEdit(JSON.parse(JSON.stringify(a)))}><Pencil size={13}/></button>
                <ConfirmButton danger question="Delete?" onConfirm={() => remove(a)}><Trash2 size={13}/></ConfirmButton>
              </div>
            </div>
            {open === a.id && <div className="space-y-3 border-t border-slate-800 p-3 text-xs">
              {a.webhook_path && <Hook a={a} onRotate={() => rotate(a)}/>}
              {a.state?.rss_error && <p className="text-amber-300">Feed problem: {a.state.rss_error}</p>}
              <RunList runs={v.runs.filter(r => r.automation_id === a.id)}/>
            </div>}
          </div>}</More>
        </div>
      </Section>}

    <Section icon={<History size={16}/>} title="Run history" subtitle="Every time an automation fired, was skipped by a condition or missed a scheduled time (Mac asleep or app off).">
      <RunList runs={v.runs} names/>
    </Section>
  </div>
}

function nextRun(list: Auto[]) {
  const n = list.filter(a => a.enabled && a.state?.next_run).map(a => a.state!.next_run as string).sort()[0]
  return n ? when(n) : '—'
}

function Hook({ a, onRotate }: { a: Auto, onRotate: () => void }) {
  const url = `${location.origin}${a.webhook_path}`
  return <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3">
    <div className="mb-1 flex items-center gap-2 font-medium text-slate-200"><Webhook size={13}/> Webhook address <span className="font-normal text-slate-500">(the secret is part of it; keep it private)</span></div>
    <div className="flex flex-wrap items-center gap-2">
      <code className="min-w-0 flex-1 truncate rounded bg-black/40 px-2 py-1 text-cyan-200">{url}</code>
      <button className="os-action" onClick={() => navigator.clipboard?.writeText(url)}><Copy size={12}/> Copy</button>
      <ConfirmButton question="New address? The old one stops working." onConfirm={onRotate}><RefreshCw size={12}/> New secret</ConfirmButton>
    </div>
    <p className="mt-2 text-slate-500">Example: <code className="text-slate-300">curl -X POST -H 'Content-Type: application/json' -d '{"{"}"msg":"hello"{"}"}' {url}</code>. Use <code>{'{{event.body}}'}</code> or <code>{'{{event.data.msg}}'}</code> in the steps. Works on this Mac; from other devices only when LAN or DashX access is on.</p>
  </div>
}

function RunList({ runs, names }: { runs: Run[], names?: boolean }) {
  const [open, setOpen] = useState<string | null>(null)
  if (!runs.length) return <p className="text-slate-500">No runs yet.</p>
  const tone = (s: string) => s === 'done' ? 'ok' : s === 'failed' ? 'bad' : s === 'running' ? 'info' : s === 'missed' ? 'warn' : 'off'
  return <div className="divide-y divide-slate-800/70 rounded-lg border border-slate-800">
    <More items={runs}>{r => <div key={r.id} className="text-xs">
      <button className="flex w-full flex-wrap items-center gap-3 px-3 py-2 text-left hover:bg-white/5" onClick={() => setOpen(open === r.id ? null : r.id)}>
        <span className="w-28 shrink-0 text-slate-500">{when(r.started_at)}</span>
        {names && <span className="w-48 shrink-0 truncate font-medium text-slate-200">{r.name}</span>}
        <span className="inline-flex items-center gap-1 text-slate-400">{WHEN_ICON[r.trigger]}{r.trigger}</span>
        <Pill tone={tone(r.status)}>{r.status}</Pill>
        <span className="min-w-0 flex-1 truncate text-slate-400">{r.reason || r.error || r.event?.title || ''}</span>
      </button>
      {open === r.id && <div className="space-y-1.5 bg-black/20 px-3 py-2">
        {r.steps.length === 0 && <p className="text-slate-500">{r.reason || 'No steps ran.'}</p>}
        {r.steps.map((s, i) => <div key={i} className="flex gap-2">
          <span className={s.status === 'failed' ? 'text-rose-300' : 'text-emerald-300'}>{s.status === 'failed' ? <X size={13}/> : <CheckCircle2 size={13}/>}</span>
          <span className="w-20 shrink-0 text-slate-400">{s.type}</span>
          <span className="whitespace-pre-wrap text-slate-300">{(s.error || s.output || '').slice(0, 1200)}</span>
        </div>)}
      </div>}
    </div>}</More>
  </div>
}

// ---- editor -----------------------------------------------------------------

function Field({ label, children, hint }: { label: string, children: ReactNode, hint?: ReactNode }) {
  return <label className="grid min-w-0 content-start gap-1 text-xs text-slate-400 [&>input]:w-full [&>select]:w-full">{label}{children}{hint && <span className="text-[11px] text-slate-500">{hint}</span>}</label>
}

function Column({ tone, title, icon, children }: { tone: 'cyan' | 'amber' | 'violet', title: string, icon: ReactNode, children: ReactNode }) {
  const c = { cyan: 'border-cyan-900/70 text-cyan-300', amber: 'border-amber-900/70 text-amber-300', violet: 'border-violet-900/70 text-violet-300' }[tone]
  return <div className={`flex-1 rounded-xl border bg-slate-950/40 p-4 ${c}`}>
    <div className="mb-3 flex items-center gap-2 text-sm font-semibold">{icon}{title}</div>
    <div className="space-y-3 text-slate-200">{children}</div>
  </div>
}

function Editor({ a, set, catalog, agents, workflows, providers, onSave, onCancel }: {
  a: Auto, set: (a: Auto) => void, catalog: View['catalog'], agents: Obj[], workflows: Obj[], providers: Obj[], onSave: () => void, onCancel: () => void,
}) {
  const w = a.when
  const setWhen = (p: Obj) => set({ ...a, when: { ...w, ...p } })
  const sched = parseCron(w.cron || '0 8 * * *')
  const setSched = (p: Partial<Sched>) => setWhen({ cron: toCron({ ...sched, ...p }) })
  const setCond = (i: number, p: Obj) => set({ ...a, only_if: a.only_if.map((c, j) => j === i ? { ...c, ...p } : c) })
  const setStep = (i: number, p: Obj) => set({ ...a, do: a.do.map((s, j) => j === i ? { ...s, ...p } : s) })
  const move = (i: number, d: number) => {
    const list = [...a.do]; const [s] = list.splice(i, 1); list.splice(i + d, 0, s); set({ ...a, do: list })
  }
  const vars = w.type === 'folder' ? '{{event.name}} {{event.path}} {{event.text}}'
    : w.type === 'rss' ? '{{event.title}} {{event.link}} {{event.summary}}'
      : w.type === 'webhook' ? '{{event.body}} {{event.data.<key>}}'
        : w.type === 'failed' ? '{{event.title}} {{event.error}}' : '{{event.title}} {{now}}'

  return <section className="os-panel space-y-4 p-5 text-sm">
    <div className="flex flex-wrap items-center gap-3">
      <input className="os-field min-w-0 flex-1 text-base font-semibold" value={a.name} maxLength={80} onChange={e => set({ ...a, name: e.target.value })}/>
      <span className="flex items-center gap-2 text-xs text-slate-400"><Toggle on={a.enabled} onChange={on => set({ ...a, enabled: on })}/> On</span>
      <button className="os-action" onClick={onCancel}>Cancel</button>
      <button className="os-primary" onClick={onSave}><Save size={14}/> Save</button>
    </div>
    <div className="flex flex-col gap-3 xl:flex-row">
      <Column tone="cyan" title="When" icon={WHEN_ICON[w.type]}>
        <select className="os-field w-full" value={w.type} onChange={e => set({ ...a, when: { type: e.target.value, ...(e.target.value === 'schedule' ? { cron: '0 8 * * *', timezone: 'local', catch_up: true } : e.target.value === 'folder' ? { path: '~/Downloads', pattern: '*', on: 'created' } : e.target.value === 'rss' ? { url: '', minutes: 30 } : e.target.value === 'failed' ? { source: 'any' } : {}) } })}>
          {Object.entries(catalog.when).map(([k, label]) => <option key={k} value={k}>{label as string}</option>)}
        </select>
        {w.type === 'schedule' && <>
          <div className="grid grid-cols-2 gap-2">
            <Field label="Repeat"><select className="os-field" value={sched.mode} onChange={e => setSched({ mode: e.target.value as Sched['mode'] })}>
              <option value="daily">Every day</option><option value="weekdays">Weekdays</option><option value="hourly">Every hour</option>
              <option value="minutes">Every N minutes</option><option value="cron">Custom (cron)</option></select></Field>
            {(sched.mode === 'daily' || sched.mode === 'weekdays') && <Field label="At"><input type="time" className="os-field" value={sched.time} onChange={e => setSched({ time: e.target.value })}/></Field>}
            {sched.mode === 'minutes' && <Field label="Minutes"><input type="number" min={1} max={59} className="os-field" value={sched.minutes} onChange={e => setSched({ minutes: +e.target.value })}/></Field>}
            {sched.mode === 'cron' && <Field label="Cron" hint="min hour day month weekday"><input className="os-field font-mono" value={w.cron} onChange={e => setWhen({ cron: e.target.value })}/></Field>}
          </div>
          <label className="flex items-start gap-2 text-xs text-slate-300"><Toggle on={w.catch_up !== false} onChange={on => setWhen({ catch_up: on })}/>
            <span>Catch up a missed run<br/><span className="text-slate-500">If the Mac was asleep or the app was off, run once when it is back.</span></span></label>
        </>}
        {w.type === 'folder' && <>
          <Field label="Folder" hint="Full path, e.g. ~/Downloads. App secrets and system folders are refused."><input className="os-field" value={w.path || ''} onChange={e => setWhen({ path: e.target.value })}/></Field>
          <div className="grid grid-cols-2 gap-2">
            <Field label="Files" hint="e.g. *.pdf, *.csv"><input className="os-field" value={w.pattern || '*'} onChange={e => setWhen({ pattern: e.target.value })}/></Field>
            <Field label="Fire on"><select className="os-field" value={w.on || 'created'} onChange={e => setWhen({ on: e.target.value })}>
              <option value="created">New file</option><option value="modified">Changed file</option><option value="deleted">Deleted file</option><option value="any">Any change</option></select></Field>
          </div>
          <label className="flex items-center gap-2 text-xs text-slate-300"><Toggle on={!!w.recursive} onChange={on => setWhen({ recursive: on })}/> Include subfolders</label>
          <p className="text-[11px] text-slate-500">Fires only after the file stops changing (a download or copy has finished). Text files are passed in as {'{{event.text}}'}.</p>
        </>}
        {w.type === 'webhook' && <p className="text-xs text-slate-400">After saving you get a private address with a secret. Any app or script that POSTs to it starts this automation (max 30 calls a minute).</p>}
        {w.type === 'rss' && <div className="grid grid-cols-[1fr_6rem] gap-2">
          <Field label="Feed address (RSS or Atom)"><input className="os-field" placeholder="https://…/feed.xml" value={w.url || ''} onChange={e => setWhen({ url: e.target.value })}/></Field>
          <Field label="Check every"><select className="os-field" value={w.minutes || 30} onChange={e => setWhen({ minutes: +e.target.value })}>
            {[5, 15, 30, 60, 180, 720].map(m => <option key={m} value={m}>{m < 60 ? `${m} min` : `${m / 60} h`}</option>)}</select></Field>
        </div>}
        {w.type === 'failed' && <Field label="What"><select className="os-field" value={w.source || 'any'} onChange={e => setWhen({ source: e.target.value })}>
          <option value="any">Anything</option><option value="workflows">A workflow</option><option value="agents">An agent task</option><option value="services">A service or monitor</option><option value="security">Security (sign-ins)</option></select></Field>}
        {w.type === 'app' && <Field label="App name" hint="As in /Applications, e.g. Xcode or Microsoft Teams. Checked every 10 s."><input className="os-field" value={w.app || ''} onChange={e => setWhen({ app: e.target.value })}/></Field>}
        {w.type === 'manual' && <p className="text-xs text-slate-400">Runs only with the Run button (or from a workflow).</p>}
      </Column>

      <Column tone="amber" title="Only if" icon={<Filter size={14}/>}>
        {a.only_if.length === 0 && <p className="text-xs text-slate-500">No conditions: it always runs.</p>}
        {a.only_if.map((c, i) => <div key={i} className="space-y-2 rounded-lg border border-slate-800 p-2">
          <div className="flex gap-2">
            <select className="os-field flex-1" value={c.type} onChange={e => setCond(i, { type: e.target.value })}>
              {Object.entries(catalog.only_if).map(([k, label]) => <option key={k} value={k}>{label as string}</option>)}</select>
            <button className="os-action" onClick={() => set({ ...a, only_if: a.only_if.filter((_, j) => j !== i) })}><X size={13}/></button>
          </div>
          {c.type === 'time' && <>
            <div className="grid grid-cols-2 gap-2">
              <Field label="From"><input type="time" className="os-field" value={c.from || '08:00'} onChange={e => setCond(i, { from: e.target.value })}/></Field>
              <Field label="To"><input type="time" className="os-field" value={c.to || '18:00'} onChange={e => setCond(i, { to: e.target.value })}/></Field>
            </div>
            <div className="flex flex-wrap gap-1">{DAYS.map((d, k) => {
              const days: number[] = c.days || [1, 2, 3, 4, 5, 6, 7]; const on = days.includes(k + 1)
              return <button key={d} className={`rounded px-2 py-0.5 text-xs ${on ? 'bg-amber-500/20 text-amber-200' : 'bg-slate-800 text-slate-500'}`}
                onClick={() => setCond(i, { days: on ? days.filter(x => x !== k + 1) : [...days, k + 1].sort() })}>{d}</button>
            })}</div>
          </>}
          {(c.type === 'contains' || c.type === 'not_contains') && <Field label="Words" hint="Comma separated, any of them. Checks the title, text and error of the event."><input className="os-field" value={c.text || ''} onChange={e => setCond(i, { text: e.target.value })}/></Field>}
          {c.type === 'cooldown' && <Field label="Minutes between runs"><input type="number" min={1} className="os-field" value={c.minutes || 60} onChange={e => setCond(i, { minutes: +e.target.value })}/></Field>}
        </div>)}
        <button className="os-action" onClick={() => set({ ...a, only_if: [...a.only_if, { type: 'time', from: '08:00', to: '18:00', days: [1, 2, 3, 4, 5], timezone: 'local' }] })}><Plus size={13}/> Add condition</button>
      </Column>

      <Column tone="violet" title="Do" icon={<Play size={14}/>}>
        {a.do.map((s, i) => <div key={i} className="space-y-2 rounded-lg border border-slate-800 p-2">
          <div className="flex items-center gap-1.5">
            <span className="w-5 text-center text-xs text-slate-500">{i + 1}</span>
            <select className="os-field flex-1" value={s.type} onChange={e => setStep(i, { type: e.target.value })}>
              {Object.entries(catalog.do).map(([k, label]) => <option key={k} value={k}>{label as string}</option>)}</select>
            <button className="os-action" disabled={i === 0} onClick={() => move(i, -1)}><ArrowUp size={12}/></button>
            <button className="os-action" disabled={i === a.do.length - 1} onClick={() => move(i, 1)}><ArrowDown size={12}/></button>
            <button className="os-action" disabled={a.do.length === 1} onClick={() => set({ ...a, do: a.do.filter((_, j) => j !== i) })}><X size={12}/></button>
          </div>
          {s.type === 'ask_ai' && <>
            <Field label="Engine"><select className="os-field" value={s.provider || ''} onChange={e => setStep(i, { provider: e.target.value || undefined })}>
              <option value="">Local model (default, private)</option>
              {providers.map(p => <option key={p.id} value={p.id}>{p.name}{p.local === false ? ' (cloud, masked)' : ''}</option>)}</select></Field>
            <Field label="Prompt"><textarea rows={4} className="os-field" value={s.prompt || ''} onChange={e => setStep(i, { prompt: e.target.value })}/></Field>
          </>}
          {s.type === 'agent' && <>
            <Field label="Agent"><select className="os-field" value={s.agent_id || ''} onChange={e => setStep(i, { agent_id: e.target.value })}>
              <option value="">Choose…</option>{agents.map(g => <option key={g.id} value={g.id}>{g.name}</option>)}</select></Field>
            <Field label="Task"><textarea rows={4} className="os-field" value={s.prompt || ''} onChange={e => setStep(i, { prompt: e.target.value })}/></Field>
            <label className="flex items-center gap-2 text-xs text-slate-300"><Toggle on={s.wait !== false} onChange={on => setStep(i, { wait: on })}/> Wait for the answer (up to 1 h) and pass it on</label>
          </>}
          {s.type === 'workflow' && <Field label="Workflow" hint="Gets the event and the last result as input."><select className="os-field" value={s.workflow_id || ''} onChange={e => setStep(i, { workflow_id: e.target.value })}>
            <option value="">Choose…</option>{workflows.map(f => <option key={f.id} value={f.id}>{f.name}</option>)}</select></Field>}
          {s.type === 'notify' && <>
            <Field label="Title"><input className="os-field" value={s.title || ''} onChange={e => setStep(i, { title: e.target.value })}/></Field>
            <Field label="Text" hint="Also goes to Slack, Telegram, Discord or email when those channels are on."><textarea rows={3} className="os-field" value={s.body || ''} onChange={e => setStep(i, { body: e.target.value })}/></Field>
          </>}
        </div>)}
        <button className="os-action" onClick={() => set({ ...a, do: [...a.do, { type: 'notify', title: '{{automation.name}}', body: '{{result}}' }] })}><Plus size={13}/> Add step</button>
        <p className="text-[11px] text-slate-500">You can use {vars} and {'{{result}}'} (the answer of the last AI or agent step).</p>
      </Column>
    </div>
  </section>
}
