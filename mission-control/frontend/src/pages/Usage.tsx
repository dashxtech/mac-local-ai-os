// Phase 9 (170): usage & costs, budgets, model performance, subscriptions (marketplace: Marketplace.tsx).
import { useMemo, useState } from 'react'
import { ink } from '../lib/chartTheme'
import ReactECharts from 'echarts-for-react'
import {
  Activity, AlertTriangle, CalendarClock, Check, CheckCircle2, CircleDollarSign, Cloud, Coins, CreditCard,
  ExternalLink, Gauge, Home, PiggyBank, Plus, Save, RefreshCw, ShieldAlert, Sparkles, Tag, Terminal, Trash2,
  X, XCircle, Zap,
} from 'lucide-react'
import { call, fmtTokens, money, useError, usePoll } from '../lib/api'
import { ConfirmButton, ErrorLine, Meter, Pill, Section, Segmented, Stat, Toggle } from '../components/ui'
import { More } from '../components/More'

// ---- types ------------------------------------------------------------------------------

type Bucket = {
  key?: string, requests: number, prompt_tokens: number, completion_tokens: number, duration: number,
  api_cost: number, energy_cost: number, errors: number, tokens_per_s: number | null,
  api: number, energy: number, cost: number,   // in the display currency
  subscription_requests: number, subscription_value: number,   // CLI runs on your plan; value = API-price estimate
}
type Rates = { display: string, rates: Record<string, number>, updated_at: number | null, source: string, common: string[] }
type Summary = {
  days: number, total: Bucket, local: Bucket, cloud: Bucket, energy_currency: string, energy_price_per_kwh: number,
  unpriced_models: string[], currency: string, missing_rates: string[], rates: Rates, by_provider: Bucket[], by_model: Bucket[], by_source: Bucket[], by_agent: Bucket[],
  by_workflow: Bucket[], by_project: Bucket[], by_day: Bucket[],
}
type Perf = {
  provider: string, model: string, local: boolean, requests: number, errors: number, tokens_per_s: number | null,
  median_ttft: number | null, success_rate: number | null, cost: number, cost_display: number | null, subscription?: boolean,
}
type Price = { pattern: string, provider: string, input: number | string, output: number | string }
type Budget = {
  id?: string, name: string, scope: 'global' | 'agent' | 'project' | 'provider', target: string | null,
  period: 'day' | 'week' | 'month', limit_cost: number | null, limit_tokens: number | null, action: 'warn' | 'block',
  enabled: boolean, currency: string, spent_cost?: number, spent_currency?: string, spent_tokens?: number, used?: number, exceeded?: boolean,
}

const SOURCE_LABEL: Record<string, string> = { chat: 'Ask AI chats', agent: 'Agents', workflow: 'Workflows' }
const isNode = (p?: string) => !!p?.startsWith('conn:node-')
const prettyProvider = (p: string) => p === 'conn:node-auto' ? 'Nodes · best available' : isNode(p) ? `Node · ${p.slice(10)}` : p === 'splash' ? 'Splash (this Mac)' : p === 'claude-code' || p === 'claude_code' ? 'Claude Code' : p === 'codex' ? 'Codex' : p === 'gemini_cli' ? 'Gemini CLI' : p === 'antigravity' ? 'Antigravity CLI' : p === 'grok' ? 'Grok Build'
  : p.startsWith('conn:') ? p.slice(5) : p

const tooltip = { trigger: 'axis', backgroundColor: '#0f172a', borderColor: '#334155', textStyle: { color: '#e2e8f0', fontSize: 12 } }

// ---- 170A-E: Usage & Costs ------------------------------------------------------------------

export function UsagePage() {
  const [days, setDays] = useState(30)
  const [s, setS] = useState<Summary | null>(null)
  const [perf, setPerf] = useState<Perf[]>([])
  const { error, run } = useError()
  usePoll(() => run(async () => {
    const [a, b] = await Promise.all([call(`/costs?days=${days}`), call(`/costs/performance?days=${days}`)])
    setS(a); setPerf(b.models)
  }), 30000, [days])

  const cur = s?.currency ?? 'USD'
  const reload = () => run(async () => { setS(await call(`/costs?days=${days}`)) })
  return <div className="space-y-5">
    <Section icon={<CircleDollarSign size={17}/>} title="Usage & costs"
      subtitle="Every answer from Ask AI, agents and workflows is counted here. Local models cost only electricity (measured chip power × your price per kWh); models on your nodes count as local too, but the electricity your nodes use is not measured; cloud APIs cost what the provider charges; Claude Code and Codex run on your own subscription (no extra charge); next to them you see what the same work would cost through the API."
      right={<Segmented value={days} onChange={setDays} options={[{ value: 1, label: 'Today' }, { value: 7, label: '7 days' }, { value: 30, label: '30 days' }, { value: 90, label: '90 days' }, { value: 365, label: '1 year' }]}/>}>
      <ErrorLine error={error}/>
      {s && <CurrencyBar s={s} onChanged={reload}/>}
      {s && <>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-6">
          <Stat icon={<Activity size={12}/>} label="Requests" value={s.total.requests.toLocaleString()}
            hint={s.total.errors ? `${s.total.errors} failed` : 'none failed'} tone={s.total.errors ? 'warn' : undefined}/>
          <Stat icon={<Sparkles size={12}/>} label="Tokens" value={fmtTokens(s.total.prompt_tokens + s.total.completion_tokens)}
            hint={`${fmtTokens(s.total.prompt_tokens)} in · ${fmtTokens(s.total.completion_tokens)} out`}/>
          <Stat icon={<Home size={12}/>} label="Local share" tone="ok"
            value={s.total.requests ? `${Math.round(100 * s.local.requests / s.total.requests)} %` : '—'}
            hint={`${s.local.requests} local · ${s.cloud.requests} cloud`}/>
          <Stat icon={<Zap size={12}/>} label="Electricity (local AI)" value={money(s.local.energy, cur)}
            hint={s.energy_price_per_kwh ? `at ${s.energy_price_per_kwh} ${s.energy_currency}/kWh${s.by_provider.some(b => isNode(b.key)) ? ' · this Mac only' : ''}` : 'set a price in Mac > Hardware'}/>
          <Stat icon={<Cloud size={12}/>} label="Cloud API spend" value={money(s.cloud.api, cur)}
            tone={s.cloud.api > 0 ? 'info' : undefined}
            hint={s.unpriced_models.length ? `${s.unpriced_models.length} model(s) without a price` : 'all models priced'}/>
          <Stat icon={<Sparkles size={12}/>} label="Subscriptions · API value" value={money(s.total.subscription_value, cur)}
            tone={s.total.subscription_value > 0 ? 'info' : undefined}
            hint={s.total.subscription_requests
              ? `${s.total.subscription_requests} subscription runs (Claude Code, Codex, Antigravity…). At API list prices you would have paid this much.`
              : 'no subscription runs yet'}/>
        </div>
        <SplitBar s={s}/>
        <DailyChart s={s}/>
        {s.unpriced_models.length > 0 && <div className="mt-4 flex items-start gap-2 rounded-lg border border-amber-800 bg-amber-950/20 p-3 text-xs text-amber-200">
          <AlertTriangle size={15} className="mt-0.5 shrink-0"/>
          <div>These cloud models have no price yet, so their cost shows as 0: <b>{s.unpriced_models.map(k => { const [p, m] = k.split(' · '); return `${m} (${prettyProvider(p)})` }).join(', ')}</b>. Add them under “Prices” below.</div>
        </div>}
      </>}
    </Section>
    {s && <Breakdown s={s}/>}
    <PerformancePanel perf={perf} cur={cur}/>
    <BudgetsPanel cur={cur}/>
    <PricingPanel/>
  </div>
}

function CurrencyBar({ s, onChanged }: { s: Summary, onChanged: () => Promise<void> }) {
  const r = s.rates
  const needed = [...new Set([r.display, s.energy_currency].filter(c => c && c !== 'USD'))]
  const [draft, setDraft] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const { error, run } = useError()
  const save = (body: object) => run(async () => {
    setBusy(true)
    try { await call('/costs/currency', { method: 'PUT', body: JSON.stringify(body) }); setDraft({}); await onChanged() } finally { setBusy(false) }
  })
  const refresh = () => run(async () => {
    setBusy(true)
    try { await call('/costs/currency/refresh', { method: 'POST' }); setDraft({}); await onChanged() } finally { setBusy(false) }
  })
  const options = [...new Set([...r.common, r.display, s.energy_currency])]
  return <div className="mb-4 rounded-xl border border-slate-800 bg-slate-950/40 p-3 text-xs">
    <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
      <label className="flex items-center gap-2 text-slate-300"><Coins size={14} className="text-amber-300"/>Show costs in
        <select className="os-field py-1 text-xs" value={r.display} disabled={busy} onChange={e => save({ display: e.target.value })}>
          {options.map(c => <option key={c} value={c}>{c}</option>)}</select></label>
      {needed.map(c => <label key={c} className="flex items-center gap-1.5 text-slate-400">1 USD =
        <input className="os-field w-20 py-1 text-xs" inputMode="decimal" placeholder="rate"
          value={draft[c] ?? (r.rates[c] ? String(r.rates[c]) : '')} onChange={e => setDraft({ ...draft, [c]: e.target.value })}/>{c}</label>)}
      {Object.keys(draft).length > 0 && <button className="os-action" disabled={busy}
        onClick={() => save({ rates: Object.fromEntries(Object.entries(draft).map(([k, v]) => [k, v.trim() ? Number(v.replace(',', '.')) : null])) })}><Save size={13}/> Save rates</button>}
      <button className="os-action" disabled={busy} onClick={refresh}><RefreshCw size={13} className={busy ? 'animate-spin' : ''}/> Today's rates</button>
      <span className="text-slate-500">{r.updated_at ? `Rates from ${r.source === 'manual' ? 'you' : r.source}, ${new Date(r.updated_at * 1000).toLocaleDateString()}` : 'Cloud prices are in USD; electricity in ' + s.energy_currency + '.'}</span>
    </div>
    {s.missing_rates.length > 0 && <div className="mt-2 flex items-center gap-2 text-amber-300"><AlertTriangle size={13}/>
      Missing exchange rate for {s.missing_rates.join(', ')}. Type it in or press “Today's rates” (European Central Bank). Until then those costs count as 0.</div>}
    <ErrorLine error={error}/>
  </div>
}

function SplitBar({ s }: { s: Summary }) {
  const t = s.total.prompt_tokens + s.total.completion_tokens
  const l = s.local.prompt_tokens + s.local.completion_tokens
  const n = s.by_provider.filter(b => isNode(b.key)).reduce((a, b) => a + b.prompt_tokens + b.completion_tokens, 0)
  const pct = t ? (100 * l) / t : 0
  const nodePct = t ? (100 * n) / t : 0
  if (!t) return <p className="mt-4 rounded-lg border border-dashed border-slate-700 p-4 text-center text-xs text-slate-500">No AI usage in this period yet. Ask something in Ask AI or run an agent and it will show up here.</p>
  return <div className="mt-4">
    <div className="mb-1 flex justify-between text-xs text-slate-400">
      <span className="flex items-center gap-1"><Home size={12} className="text-emerald-400"/>On this Mac: {fmtTokens(l - n)} tokens{n > 0 && <> · <span className="text-lime-300">Nodes: {fmtTokens(n)} tokens</span></>}</span>
      <span className="flex items-center gap-1">Cloud: {fmtTokens(t - l)} tokens<Cloud size={12} className="text-cyan-400"/></span>
    </div>
    <div className="flex h-3 overflow-hidden rounded-full bg-slate-800">
      <div className="bg-emerald-500" style={{ width: `${pct - nodePct}%` }}/>
      {n > 0 && <div className="bg-lime-400" style={{ width: `${nodePct}%` }}/>}
      <div className="bg-cyan-500" style={{ width: `${100 - pct}%` }}/>
    </div>
  </div>
}

function DailyChart({ s }: { s: Summary }) {
  const option = useMemo(() => ({
    animation: false, backgroundColor: 'transparent', tooltip,
    legend: { top: 0, right: 0, textStyle: { color: ink().text, fontSize: 11 }, itemWidth: 12, itemHeight: 8 },
    grid: { left: 50, right: 56, top: 28, bottom: 24 },
    xAxis: { type: 'category', data: s.by_day.map(d => new Date(d.key + 'T12:00').toLocaleDateString([], { month: 'short', day: 'numeric' })),
      axisLabel: { color: ink().label, fontSize: 10 }, axisLine: { lineStyle: { color: ink().axis } } },
    yAxis: [
      { type: 'value', axisLabel: { color: ink().label, fontSize: 10, formatter: (v: number) => fmtTokens(v) }, splitLine: { lineStyle: { color: ink().grid } } },
      { type: 'value', axisLabel: { color: ink().label, fontSize: 10, formatter: `{value} ${s.currency}` }, splitLine: { show: false } },
    ],
    series: [
      { name: 'Tokens in', type: 'bar', stack: 't', data: s.by_day.map(d => d.prompt_tokens), itemStyle: { color: '#164e63' }, barMaxWidth: 22 },
      { name: 'Tokens out', type: 'bar', stack: 't', data: s.by_day.map(d => d.completion_tokens), itemStyle: { color: '#22d3ee', borderRadius: [4, 4, 0, 0] }, barMaxWidth: 22 },
      { name: `Cost (${s.currency})`, type: 'line', yAxisIndex: 1, data: s.by_day.map(d => d.cost), showSymbol: false, lineStyle: { color: '#fbbf24', width: 1.5 }, itemStyle: { color: '#fbbf24' } },
    ],
  }), [s])
  if (!s.by_day.length) return null
  return <div className="mt-4"><ReactECharts option={option} style={{ height: 220 }} notMerge/></div>
}

const BREAKDOWNS: { id: keyof Summary, label: string, name: (k: string) => string }[] = [
  { id: 'by_provider', label: 'Engine', name: prettyProvider },
  { id: 'by_model', label: 'Model', name: k => { const [p, m] = k.split(' · '); return `${m} — ${prettyProvider(p)}` } },
  { id: 'by_source', label: 'Where from', name: k => SOURCE_LABEL[k] ?? k },
  { id: 'by_agent', label: 'Agent', name: k => k },
  { id: 'by_workflow', label: 'Workflow', name: k => k },
  { id: 'by_project', label: 'Project', name: k => k },
]

function Breakdown({ s }: { s: Summary }) {
  const [tab, setTab] = useState<keyof Summary>('by_provider')
  const [metric, setMetric] = useState<'tokens' | 'cost' | 'requests'>('tokens')
  const def = BREAKDOWNS.find(b => b.id === tab)!
  const rows = (s[tab] as Bucket[]) ?? []
  const val = (b: Bucket) => metric === 'tokens' ? b.prompt_tokens + b.completion_tokens : metric === 'cost' ? b.cost : b.requests
  const sorted = [...rows].sort((a, b) => val(b) - val(a))
  const max = Math.max(1e-9, ...sorted.map(val))
  return <Section icon={<Gauge size={17}/>} title="Where the usage goes"
    subtitle="Split by engine, model, agent, workflow or project. Agents tagged “project:name” are counted under that project."
    right={<Segmented value={metric} onChange={setMetric} options={[{ value: 'tokens', label: 'Tokens' }, { value: 'cost', label: 'Cost' }, { value: 'requests', label: 'Requests' }]}/>}>
    <div className="mb-3 flex flex-wrap gap-1 border-b border-slate-800 pb-2">
      {BREAKDOWNS.map(b => <button key={b.id} onClick={() => setTab(b.id)}
        className={`rounded-md px-2.5 py-1 text-xs ${tab === b.id ? 'bg-slate-800 text-white' : 'text-slate-400 hover:text-slate-200'}`}>
        {b.label} <span className="text-slate-500">{((s[b.id] as Bucket[]) ?? []).length}</span></button>)}
    </div>
    {!sorted.length && <p className="py-6 text-center text-xs text-slate-500">Nothing here in this period.</p>}
    <div className="space-y-2">
      <More key={tab} items={sorted}>{b => <div key={b.key} className="grid grid-cols-[minmax(0,14rem)_1fr_auto] items-center gap-3">
        <div className="truncate text-xs text-slate-200" title={b.key}>{def.name(b.key ?? '')}</div>
        <div className="h-2.5 overflow-hidden rounded-full bg-slate-800">
          <div className="h-full rounded-full bg-gradient-to-r from-cyan-600 to-cyan-300" style={{ width: `${(100 * val(b)) / max}%` }}/>
        </div>
        <div className="w-56 text-right text-xs text-slate-400">
          <span className="text-slate-200">{fmtTokens(b.prompt_tokens + b.completion_tokens)}</span> tok · {b.requests} req
          {b.api > 0 && <> · <span className="text-cyan-300" title="cloud API">{money(b.api, s.currency)}</span></>}
          {b.energy > 0 && <> · <span className="text-emerald-300" title="electricity">{money(b.energy, s.currency)}</span></>}
          {b.subscription_requests > 0 && <> · <span className="text-violet-300" title="Runs on your subscription. This is what the same work would cost through the API.">
            {b.subscription_value ? `${money(b.subscription_value, s.currency)} API value` : 'subscription'}</span></>}
        </div>
      </div>}</More>
    </div>
  </Section>
}

function PerformancePanel({ perf, cur }: { perf: Perf[], cur: string }) {
  return <Section icon={<Activity size={17}/>} title="Model performance"
    subtitle="Measured on your real requests: generation speed, time to the first word, and how many requests finished without an error.">
    {!perf.length ? <p className="py-6 text-center text-xs text-slate-500">No requests in this period yet.</p> :
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead className="text-[11px] uppercase tracking-wide text-slate-500">
            <tr><th className="py-2 pr-3">Model</th><th className="pr-3">Runs on</th><th className="pr-3 text-right">Requests</th>
              <th className="pr-3 text-right">Speed</th><th className="pr-3 text-right">First word after</th>
              <th className="pr-3">Success</th><th className="text-right">Cost</th></tr>
          </thead>
          <tbody>
            <More as="tr" items={perf}>{p => <tr key={p.provider + p.model} className="border-t border-slate-800/70">
              <td className="py-2 pr-3 font-medium text-slate-200">{p.model}</td>
              <td className="pr-3">{p.local ? <Pill tone="ok"><Home size={10}/>{prettyProvider(p.provider)}</Pill> : <Pill tone="info"><Cloud size={10}/>{prettyProvider(p.provider)}</Pill>}</td>
              <td className="pr-3 text-right">{p.requests}</td>
              <td className="pr-3 text-right">{p.tokens_per_s ? <b className="text-slate-100">{p.tokens_per_s} tok/s</b> : '—'}</td>
              <td className="pr-3 text-right">{p.median_ttft !== null ? `${p.median_ttft} s` : '—'}</td>
              <td className="pr-3"><div className="flex items-center gap-2"><div className="w-20"><Meter value={(p.success_rate ?? 0) / 100}
                tone={(p.success_rate ?? 0) >= 95 ? 'ok' : (p.success_rate ?? 0) >= 80 ? 'warn' : 'bad'}/></div>{p.success_rate ?? '—'} %</div></td>
              <td className="text-right">{p.subscription ? <span className="text-violet-300" title="Runs on your Claude / ChatGPT plan. This is what it would cost through the API.">{p.cost_display ? `${money(p.cost_display, cur)} API value` : 'subscription'}</span> : !p.cost ? <span className="text-slate-500" title={isNode(p.provider) ? 'Runs on your own node. Its electricity is not measured.' : undefined}>free</span> : p.cost_display !== null ? money(p.cost_display, cur) : '—'}</td>
            </tr>}</More>
          </tbody>
        </table>
      </div>}
  </Section>
}

// ---- 170D: budgets ---------------------------------------------------------------------------

const EMPTY_BUDGET: Budget = { name: '', scope: 'global', target: null, period: 'month', limit_cost: null, limit_tokens: null, action: 'warn', enabled: true, currency: 'USD' }
const SCOPE_LABEL = { global: 'Everything', agent: 'One agent', project: 'One project', provider: 'One engine' }
const PERIOD_LABEL = { day: 'per day', week: 'per week', month: 'per month' }

function BudgetsPanel({ cur }: { cur: string }) {
  const [items, setItems] = useState<Budget[]>([])
  const [edit, setEdit] = useState<{ index: number, b: Budget } | null>(null)
  const { error, run } = useError()
  usePoll(() => run(async () => { setItems((await call('/costs/budgets')).budgets) }), 30000)

  const save = (list: Budget[]) => run(async () => {
    const body = list.map(b => ({ id: b.id, name: b.name, scope: b.scope, target: b.scope === 'global' ? null : b.target,
      period: b.period, limit_cost: b.limit_cost, limit_tokens: b.limit_tokens, action: b.action, enabled: b.enabled, currency: b.currency || 'USD' }))
    setItems((await call('/costs/budgets', { method: 'PUT', body: JSON.stringify(body) })).budgets)
    setEdit(null)
  })

  return <Section icon={<PiggyBank size={17}/>} title="Budgets"
    subtitle="Limits for cloud spend or tokens. At 80 % you get a notification; when a limit is reached it either only warns or stops new requests until the next period."
    right={<button className="os-action" onClick={() => setEdit({ index: -1, b: { ...EMPTY_BUDGET, currency: cur } })}><Plus size={14}/> New budget</button>}>
    <ErrorLine error={error}/>
    {!items.length && !edit && <p className="rounded-lg border border-dashed border-slate-700 p-4 text-center text-xs text-slate-500">No budgets yet. Example: “Cloud APIs, 20 {cur} per month, stop when reached”.</p>}
    <div className="grid gap-3 md:grid-cols-2">
      <More first={6} tail items={items}>{(b, i) => <div key={b.id ?? i} className={`rounded-xl border p-3 ${b.exceeded ? 'border-rose-800 bg-rose-950/20' : 'border-slate-800 bg-slate-950/40'}`}>
        <div className="flex items-start justify-between gap-2">
          <div>
            <div className="font-medium text-slate-100">{b.name}</div>
            <div className="text-xs text-slate-400">{SCOPE_LABEL[b.scope]}{b.target ? `: ${b.target}` : ''} · {PERIOD_LABEL[b.period]}</div>
          </div>
          <div className="flex items-center gap-2">
            {b.action === 'block' ? <Pill tone="bad"><ShieldAlert size={10}/>stops at limit</Pill> : <Pill tone="warn"><AlertTriangle size={10}/>warns only</Pill>}
            <Toggle on={b.enabled} label="Enabled" onChange={v => save(items.map((x, j) => j === i ? { ...x, enabled: v } : x))}/>
          </div>
        </div>
        <div className="mt-3"><Meter value={b.used ?? 0}/></div>
        <div className="mt-1.5 flex justify-between text-xs text-slate-400">
          <span>
            {b.limit_cost !== null && <>{money(b.spent_cost ?? 0, b.spent_currency ?? b.currency)} of {money(b.limit_cost, b.currency)}</>}
            {b.limit_cost !== null && b.limit_tokens !== null && ' · '}
            {b.limit_tokens !== null && <>{fmtTokens(b.spent_tokens ?? 0)} of {fmtTokens(b.limit_tokens)} tokens</>}
          </span>
          <span className={b.exceeded ? 'font-semibold text-rose-300' : ''}>{Math.round((b.used ?? 0) * 100)} %</span>
        </div>
        <div className="mt-2 flex gap-2">
          <button className="text-xs text-cyan-300 hover:underline" onClick={() => setEdit({ index: i, b: { ...b } })}>Edit</button>
          <ConfirmButton question="Delete this budget?" danger onConfirm={() => save(items.filter((_, j) => j !== i))}><Trash2 size={12}/></ConfirmButton>
        </div>
      </div>}</More>
    </div>
    {edit && <BudgetForm value={edit.b} onCancel={() => setEdit(null)}
      onSave={b => save(edit.index < 0 ? [...items, b] : items.map((x, j) => j === edit.index ? b : x))}/>}
  </Section>
}

function BudgetForm({ value, onSave, onCancel }: { value: Budget, onSave: (b: Budget) => void, onCancel: () => void }) {
  const [b, setB] = useState(value)
  const [cost, setCost] = useState(value.limit_cost?.toString() ?? '')
  const [tokens, setTokens] = useState(value.limit_tokens?.toString() ?? '')
  const ok = b.name.trim() && (cost || tokens) && (b.scope === 'global' || b.target)
  return <div className="mt-4 rounded-xl border border-cyan-900 bg-cyan-950/10 p-4">
    <div className="grid gap-3 md:grid-cols-3">
      <label className="text-xs text-slate-400">Name<input className="os-field mt-1 w-full" value={b.name} placeholder="Cloud APIs" onChange={e => setB({ ...b, name: e.target.value })}/></label>
      <label className="text-xs text-slate-400">Applies to<select className="os-field mt-1 w-full" value={b.scope} onChange={e => setB({ ...b, scope: e.target.value as Budget['scope'] })}>
        {Object.entries(SCOPE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
      {b.scope !== 'global' && <label className="text-xs text-slate-400">{b.scope === 'agent' ? 'Agent id' : b.scope === 'project' ? 'Project name' : 'Engine id (e.g. conn:openai)'}
        <input className="os-field mt-1 w-full" value={b.target ?? ''} onChange={e => setB({ ...b, target: e.target.value })}/></label>}
      <label className="text-xs text-slate-400">Period<select className="os-field mt-1 w-full" value={b.period} onChange={e => setB({ ...b, period: e.target.value as Budget['period'] })}>
        <option value="day">Each day</option><option value="week">Each week</option><option value="month">Each month</option></select></label>
      <label className="text-xs text-slate-400">Cloud spend limit ({b.currency})<input className="os-field mt-1 w-full" inputMode="decimal" value={cost} placeholder="optional" onChange={e => setCost(e.target.value)}/></label>
      <label className="text-xs text-slate-400">Token limit<input className="os-field mt-1 w-full" inputMode="numeric" value={tokens} placeholder="optional, e.g. 5000000" onChange={e => setTokens(e.target.value)}/></label>
    </div>
    <div className="mt-3 flex flex-wrap items-center gap-4 text-xs">
      <span className="text-slate-400">When the limit is reached:</span>
      {(['warn', 'block'] as const).map(a => <label key={a} className="flex items-center gap-1.5 text-slate-200">
        <input type="radio" checked={b.action === a} onChange={() => setB({ ...b, action: a })}/>{a === 'warn' ? 'Only notify me' : 'Stop new requests'}</label>)}
      <span className="flex-1"/>
      <button className="os-action" onClick={onCancel}><X size={14}/> Cancel</button>
      <button className="os-action" disabled={!ok} onClick={() => onSave({ ...b, limit_cost: cost ? Number(cost) : null, limit_tokens: tokens ? Math.round(Number(tokens)) : null })}><Save size={14}/> Save budget</button>
    </div>
  </div>
}

// ---- 170B: prices ---------------------------------------------------------------------------

function PricingPanel() {
  const [rows, setRows] = useState<Price[] | null>(null)
  const [dirty, setDirty] = useState(false)
  const [saved, setSaved] = useState(false)
  const { error, run } = useError()
  usePoll(() => { if (!dirty) return run(async () => { setRows((await call('/costs/pricing')).models) }) }, 60000, [dirty])
  const set = (i: number, k: keyof Price, v: string) => { setRows(r => r!.map((x, j) => j === i ? { ...x, [k]: v } : x)); setDirty(true) }
  const save = () => run(async () => {
    const body = rows!.filter(r => String(r.pattern).trim()).map(r => ({ pattern: r.pattern.trim(), provider: r.provider || '*', input: Number(r.input) || 0, output: Number(r.output) || 0 }))
    setRows((await call('/costs/pricing', { method: 'PUT', body: JSON.stringify(body) })).models)
    setDirty(false); setSaved(true); setTimeout(() => setSaved(false), 2000)
  })
  return <Section icon={<Tag size={17}/>} title="Prices for cloud models"
    subtitle="Used when a provider does not report the cost itself. Prices are in USD per 1 million tokens; check your provider's price list. Use * as a wildcard, for example “gpt-5*”. The first matching row wins."
    right={<div className="flex gap-2">
      <button className="os-action" onClick={() => { setRows(r => [...(r ?? []), { pattern: '', provider: '*', input: '', output: '' }]); setDirty(true) }}><Plus size={14}/> Add model</button>
      <button className="os-action" disabled={!dirty} onClick={save}>{saved ? <Check size={14}/> : <Save size={14}/>} {saved ? 'Saved' : 'Save prices'}</button>
    </div>}>
    <ErrorLine error={error}/>
    {rows && !rows.length && <p className="rounded-lg border border-dashed border-slate-700 p-4 text-center text-xs text-slate-500">No prices yet. Local models and Claude Code / Codex subscriptions do not need one.</p>}
    {rows && rows.length > 0 && <table className="w-full text-xs">
      <thead className="text-left text-[11px] uppercase tracking-wide text-slate-500"><tr>
        <th className="pb-2">Model name</th><th className="pb-2">Engine</th><th className="pb-2">Input / 1M</th><th className="pb-2">Output / 1M</th><th/></tr></thead>
      <tbody><More as="tr" tail items={rows}>{(r, i) => <tr key={i}>
        <td className="py-1 pr-2"><input className="os-field w-full py-1 text-xs" placeholder="claude-sonnet-*" value={r.pattern} onChange={e => set(i, 'pattern', e.target.value)}/></td>
        <td className="py-1 pr-2"><input className="os-field w-full py-1 text-xs" placeholder="*" value={r.provider} onChange={e => set(i, 'provider', e.target.value)}/></td>
        <td className="py-1 pr-2"><input className="os-field w-24 py-1 text-xs" inputMode="decimal" value={r.input} onChange={e => set(i, 'input', e.target.value)}/></td>
        <td className="py-1 pr-2"><input className="os-field w-24 py-1 text-xs" inputMode="decimal" value={r.output} onChange={e => set(i, 'output', e.target.value)}/></td>
        <td><button className="text-slate-500 hover:text-rose-300" title="Remove" onClick={() => { setRows(rows.filter((_, j) => j !== i)); setDirty(true) }}><Trash2 size={13}/></button></td>
      </tr>}</More></tbody>
    </table>}
  </Section>
}

// ---- 170C: subscriptions ----------------------------------------------------------------------

type Sub = {
  id?: string, name: string, provider: string, plan: string, price: number | null, currency: string, cycle: 'month' | 'year',
  renews_on: string | null, auth: string, limits: string, url: string, remind_days: number,
  next_renewal?: string | null, days_left?: number | null,
}
type SubsResp = { subscriptions: Sub[], monthly_total: Record<string, number>, currency: string, monthly_total_display: number | null, clis: { id: string, name: string, auth: string, installed: boolean, usage_url: string, tracked: boolean }[] }
const EMPTY_SUB: Sub = { name: '', provider: '', plan: '', price: null, currency: 'USD', cycle: 'month', renews_on: null, auth: '', limits: '', url: '', remind_days: 7 }

export function SubscriptionsPage() {
  const [d, setD] = useState<SubsResp | null>(null)
  const [edit, setEdit] = useState<{ index: number, s: Sub } | null>(null)
  const { error, run } = useError()
  usePoll(() => run(async () => { setD(await call('/subscriptions')) }), 60000)
  const save = (list: Sub[]) => run(async () => {
    const body = list.map(({ next_renewal: _n, days_left: _d, ...s }) => s)
    setD(await call('/subscriptions', { method: 'PUT', body: JSON.stringify(body) })); setEdit(null)
  })
  const subs = d?.subscriptions ?? []
  return <div className="space-y-5">
    <Section icon={<CreditCard size={17}/>} title="Subscriptions"
      subtitle="Keep track of what you pay for and when it renews. You get a notification a few days before each renewal."
      right={<button className="os-action" onClick={() => setEdit({ index: -1, s: { ...EMPTY_SUB } })}><Plus size={14}/> Add subscription</button>}>
      <ErrorLine error={error}/>
      {d && <div className="mb-4 grid gap-3 sm:grid-cols-3">
        <Stat label="Monthly total" value={d.monthly_total_display !== null ? `${d.monthly_total_display.toFixed(2)} ${d.currency}` : Object.entries(d.monthly_total).map(([c, v]) => `${v.toFixed(2)} ${c}`).join(' + ') || '—'}
          hint={d.monthly_total_display === null ? 'add exchange rates on Usage & Costs to see one total' : `yearly plans counted as 1/12 · shown in ${d.currency}`}/>
        <Stat label="Subscriptions" value={subs.length}/>
        <Stat label="Next renewal" value={(() => { const n = [...subs].filter(s => s.days_left !== null && s.days_left !== undefined).sort((a, b) => a.days_left! - b.days_left!)[0]; return n ? `${n.days_left === 0 ? 'today' : `in ${n.days_left} days`}` : '—' })()}
          hint={[...subs].filter(s => s.days_left !== null && s.days_left !== undefined).sort((a, b) => a.days_left! - b.days_left!)[0]?.name}/>
      </div>}
      {d && !subs.length && !edit && <p className="rounded-lg border border-dashed border-slate-700 p-4 text-center text-xs text-slate-500">No subscriptions yet. Add your Claude or ChatGPT plan to see renewals here.</p>}
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        <More first={6} tail items={subs}>{(s, i) => <SubCard key={s.id ?? i} s={s} onEdit={() => setEdit({ index: i, s: { ...s } })} onDelete={() => save(subs.filter((_, j) => j !== i))}/>}</More>
      </div>
      {edit && <SubForm value={edit.s} onCancel={() => setEdit(null)} onSave={s => save(edit.index < 0 ? [...subs, s] : subs.map((x, j) => j === edit.index ? s : x))}/>}
    </Section>
    {d && <Section icon={<Terminal size={17}/>} title="Claude Code & Codex"
      subtitle="These run through the official command-line tools with your own login. Mac Local AI OS never reads app sessions or works around plan limits, so remaining limits are shown on the provider's own page.">
      <div className="grid gap-3 md:grid-cols-2">
        {d.clis.map(c => <div key={c.id} className="rounded-xl border border-slate-800 bg-slate-950/40 p-3">
          <div className="flex items-center justify-between gap-2">
            <div className="font-medium text-slate-100">{c.name}</div>
            {c.installed ? <Pill tone="ok"><CheckCircle2 size={10}/>installed</Pill> : <Pill tone="off"><XCircle size={10}/>not installed</Pill>}
          </div>
          <div className="mt-1 text-xs text-slate-400">{c.auth}</div>
          <div className="mt-3 flex flex-wrap items-center gap-3 text-xs">
            <a className="inline-flex items-center gap-1 text-cyan-300 hover:underline" href={c.usage_url} target="_blank" rel="noreferrer">See remaining limits <ExternalLink size={11}/></a>
            {!c.tracked && <button className="text-slate-300 hover:text-white" onClick={() => setEdit({ index: -1, s: { ...EMPTY_SUB, name: c.name.split(' (')[0], provider: c.id, url: c.usage_url, auth: c.auth } })}>
              <Plus size={11} className="inline"/> Track its subscription</button>}
          </div>
        </div>)}
      </div>
    </Section>}
  </div>
}

function SubCard({ s, onEdit, onDelete }: { s: Sub, onEdit: () => void, onDelete: () => void }) {
  const days = s.days_left
  const cycleDays = s.cycle === 'year' ? 365 : 30
  const soon = days !== null && days !== undefined && days <= s.remind_days
  return <div className={`rounded-xl border p-4 ${soon ? 'border-amber-800 bg-amber-950/10' : 'border-slate-800 bg-slate-950/40'}`}>
    <div className="flex items-start justify-between gap-2">
      <div>
        <div className="font-semibold text-slate-100">{s.name}</div>
        <div className="text-xs text-slate-400">{[s.plan, s.provider && prettyProvider(s.provider)].filter(Boolean).join(' · ') || '—'}</div>
      </div>
      <div className="text-right">
        <div className="text-lg font-semibold text-slate-100">{s.price !== null ? `${s.price} ${s.currency}` : '—'}</div>
        <div className="text-[11px] text-slate-500">per {s.cycle}</div>
      </div>
    </div>
    {s.next_renewal ? <div className="mt-3">
      <div className="mb-1 flex justify-between text-xs">
        <span className="flex items-center gap-1 text-slate-400"><CalendarClock size={12}/>Renews {new Date(s.next_renewal + 'T12:00').toLocaleDateString([], { day: 'numeric', month: 'long', year: 'numeric' })}</span>
        <span className={soon ? 'font-semibold text-amber-300' : 'text-slate-300'}>{days === 0 ? 'today' : `in ${days} days`}</span>
      </div>
      <Meter value={1 - Math.min(1, (days ?? 0) / cycleDays)} tone={soon ? 'warn' : 'ok'}/>
    </div> : <div className="mt-3 text-xs text-slate-500">No renewal date set.</div>}
    {s.limits && <div className="mt-2 text-xs text-slate-400">Limits: {s.limits}</div>}
    <div className="mt-3 flex items-center gap-3 text-xs">
      {s.url && <a className="inline-flex items-center gap-1 text-cyan-300 hover:underline" href={s.url} target="_blank" rel="noreferrer">Usage page <ExternalLink size={11}/></a>}
      <span className="flex-1"/>
      <button className="text-cyan-300 hover:underline" onClick={onEdit}>Edit</button>
      <ConfirmButton question="Remove?" danger onConfirm={onDelete}><Trash2 size={12}/></ConfirmButton>
    </div>
  </div>
}

function SubForm({ value, onSave, onCancel }: { value: Sub, onSave: (s: Sub) => void, onCancel: () => void }) {
  const [s, setS] = useState(value)
  const [price, setPrice] = useState(value.price?.toString() ?? '')
  const f = (k: keyof Sub) => (e: { target: { value: string } }) => setS({ ...s, [k]: e.target.value })
  return <div className="mt-4 rounded-xl border border-cyan-900 bg-cyan-950/10 p-4">
    <div className="grid gap-3 md:grid-cols-4">
      <label className="text-xs text-slate-400">Name<input className="os-field mt-1 w-full" value={s.name} placeholder="Claude Max" onChange={f('name')}/></label>
      <label className="text-xs text-slate-400">Plan<input className="os-field mt-1 w-full" value={s.plan} placeholder="Max 5×" onChange={f('plan')}/></label>
      <label className="text-xs text-slate-400">Engine<select className="os-field mt-1 w-full" value={s.provider} onChange={f('provider')}>
        <option value="">Other</option><option value="claude-code">Claude Code</option><option value="codex">Codex</option></select></label>
      <label className="text-xs text-slate-400">Renews on<input type="date" className="os-field mt-1 w-full" value={s.renews_on ?? ''} onChange={e => setS({ ...s, renews_on: e.target.value || null })}/></label>
      <label className="text-xs text-slate-400">Price<input className="os-field mt-1 w-full" inputMode="decimal" value={price} onChange={e => setPrice(e.target.value)}/></label>
      <label className="text-xs text-slate-400">Currency<input className="os-field mt-1 w-full" value={s.currency} onChange={f('currency')}/></label>
      <label className="text-xs text-slate-400">Billed<select className="os-field mt-1 w-full" value={s.cycle} onChange={f('cycle')}><option value="month">Monthly</option><option value="year">Yearly</option></select></label>
      <label className="text-xs text-slate-400">Remind me (days before)<input className="os-field mt-1 w-full" inputMode="numeric" value={s.remind_days} onChange={e => setS({ ...s, remind_days: Number(e.target.value) || 0 })}/></label>
      <label className="text-xs text-slate-400 md:col-span-2">Limits (your notes)<input className="os-field mt-1 w-full" value={s.limits} placeholder="e.g. weekly limit, resets Monday" onChange={f('limits')}/></label>
      <label className="text-xs text-slate-400 md:col-span-2">Usage page (https://…)<input className="os-field mt-1 w-full" value={s.url} onChange={f('url')}/></label>
    </div>
    <div className="mt-3 flex justify-end gap-2">
      <button className="os-action" onClick={onCancel}><X size={14}/> Cancel</button>
      <button className="os-action" disabled={!s.name.trim()} onClick={() => onSave({ ...s, price: price ? Number(price) : null })}><Save size={14}/> Save</button>
    </div>
  </div>
}

// 170G-J: the Marketplace page lives in Marketplace.tsx (kept exported from here).
export { MarketplacePage } from './Marketplace'
