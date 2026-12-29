// 172: Model Router - how Engine: Auto picks an engine, your rules per task
// type, a playground that shows the fit scores, and the recent decisions.
import { useCallback, useEffect, useState } from 'react'
import { FlaskConical, History, Lock, Route, Save, SlidersHorizontal, Cpu } from 'lucide-react'
import { call, useError } from '../lib/api'
import { ErrorLine, Pill, Section, Stat, Toggle } from '../components/ui'
import { RouteMap, engineIcon, plainReason } from '../components/RouteMap'
import type { RouteResult } from '../components/RouteMap'
import { More } from '../components/More'

type Engine = { id: string, name: string, family: string, available: boolean, strength: string, fits: Record<string, number> }
type Settings = { prefer_local: boolean, allow_cloud_auto: boolean, preferences: Record<string, string> }
type Decision = { at: string, source: string, category: string, chosen: string | null, chosen_name: string | null, reason: string, sensitive: boolean, local: boolean, fits: Record<string, number> }
type Summary = { total: number, local: number, cloud: number, private_kept_local: number, by_category: Record<string, number>, by_engine: Record<string, number> }

const FAMILY: Record<string, string> = { local: 'On this Mac', claude_code: 'Claude plan', codex: 'ChatGPT plan', antigravity: 'Google AI plan', grok: 'Grok plan', cloud: 'Paid API' }
const EXAMPLES = [
  'What is a good name for a home lab VLAN plan?',
  'Write a friendly email to my landlord about the broken heating',
  'Check the latest CVEs for PAN-OS 11.2.16-h4',
  'Refactor this Python function and add unit tests',
]

export function RouterPage() {
  const [engines, setEngines] = useState<Engine[]>([])
  const [categories, setCategories] = useState<Record<string, string>>({})
  const [settings, setSettings] = useState<Settings | null>(null)
  const [saved, setSaved] = useState('')
  const [decisions, setDecisions] = useState<Decision[]>([])
  const [summary, setSummary] = useState<Summary | null>(null)
  const [text, setText] = useState(EXAMPLES[1])
  const [result, setResult] = useState<RouteResult | null>(null)
  const { error, run } = useError()

  const load = useCallback(() => run(async () => {
    const s = await call('/router/settings')
    setEngines(s.engines); setCategories(s.categories); setSettings(s.settings)
    const d = await call('/router/decisions?limit=40')
    setDecisions(d.decisions); setSummary(d.summary)
  }), [run])
  useEffect(() => { void load() }, [load])

  function test(t = text) {
    if (!t.trim()) return
    void run(async () => setResult(await call('/ai/route', { method: 'POST', body: JSON.stringify({ text: t }) })))
  }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { test(EXAMPLES[1]) }, [])

  function save() {
    if (!settings) return
    void run(async () => {
      const r = await call('/router/settings', { method: 'PUT', body: JSON.stringify(settings) })
      setSettings(r.settings); setSaved('Saved. New chats use these rules right away.')
      window.setTimeout(() => setSaved(''), 4000)
      test()
    })
  }

  const share = summary && summary.total ? Math.round(summary.local / summary.total * 100) : null
  return <div className="space-y-5">
    <ErrorLine error={error}/>
    <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
      <Stat label="Routed automatically" value={summary?.total ?? '—'} hint="last 500 chats with Engine: Auto" icon={<Route size={12}/>}/>
      <Stat label="Stayed on this Mac" value={share === null ? '—' : `${share}%`} tone="ok" hint={`${summary?.local ?? 0} chats, free and private`} icon={<Cpu size={12}/>}/>
      <Stat label="Went to a subscription or API" value={summary?.cloud ?? '—'} tone="info" hint="Claude Code, Codex, cloud APIs"/>
      <Stat label="Private data kept local" value={summary?.private_kept_local ?? '—'} tone="warn" hint="keys, passwords, secrets found" icon={<Lock size={12}/>}/>
    </div>

    <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.25fr)]">
      <Section icon={<SlidersHorizontal size={16}/>} title="Your routing rules" subtitle="Used whenever Engine is set to Auto (Hub and Ask AI). A rule only applies when that engine is ready; otherwise Auto falls back to the normal order.">
        {settings && <div className="space-y-4">
          <div className="flex items-start justify-between gap-4 rounded-lg border border-slate-800 p-3">
            <div><div className="font-medium">Local first</div>
              <div className="text-xs text-slate-400">The model on this Mac answers unless a rule below, or a large code task, says otherwise. Off: the best fit wins.</div></div>
            <Toggle on={settings.prefer_local} onChange={v => setSettings({ ...settings, prefer_local: v })}/>
          </div>
          <div className="flex items-start justify-between gap-4 rounded-lg border border-slate-800 p-3">
            <div><div className="font-medium">Let Auto use paid APIs</div>
              <div className="text-xs text-slate-400">OpenAI, Anthropic, Gemini and other API connections cost money per token. Off: Auto never picks them; you can still choose them by hand.</div></div>
            <Toggle on={settings.allow_cloud_auto} onChange={v => setSettings({ ...settings, allow_cloud_auto: v })}/>
          </div>
          <div className="rounded-lg border border-slate-800 p-3">
            <div className="mb-2 font-medium">Preferred engine per task type</div>
            <div className="grid gap-2">
              {Object.entries(categories).map(([k, label]) => <label key={k} className="grid grid-cols-[150px_minmax(0,1fr)] items-center gap-3 text-xs">
                <span className="text-slate-300">{label}</span>
                <select className="os-field py-1.5 text-xs" value={settings.preferences[k] ?? 'auto'}
                  onChange={e => setSettings({ ...settings, preferences: { ...settings.preferences, [k]: e.target.value } })}>
                  <option value="auto">Auto (no rule)</option>
                  {engines.map(e => <option key={e.id} value={e.id}>{e.name}{e.available ? '' : ' (not available now)'}</option>)}
                </select>
              </label>)}
            </div>
          </div>
          <div className="flex items-center gap-2 rounded-lg border border-amber-900/60 bg-amber-950/20 p-3 text-xs text-amber-200">
            <Lock size={14} className="shrink-0"/> Private data (API keys, passwords, tokens, private keys, device secrets) always stays on this Mac. This rule cannot be turned off.
          </div>
          <div className="flex items-center gap-3">
            <button className="os-primary" onClick={save}><Save size={14}/> Save rules</button>
            {saved && <span className="text-xs text-emerald-300">{saved}</span>}
          </div>
        </div>}
      </Section>

      <Section icon={<FlaskConical size={16}/>} title="Try it" subtitle="Type an ask and see which engine Auto would pick, with a fit score for each. Nothing is sent to any engine.">
        <textarea className="os-field min-h-20 w-full text-sm" value={text} onChange={e => setText(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) test() }}/>
        <div className="mt-2 flex flex-wrap items-center gap-1">
          <button className="os-primary" onClick={() => test()}><Route size={14}/> Show the route</button>
          {EXAMPLES.map(x => <button key={x} className="os-chip" onClick={() => { setText(x); test(x) }}>{x.length > 34 ? x.slice(0, 32) + '…' : x}</button>)}
        </div>
        {result && <div className="mt-4 space-y-3">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <Pill tone="violet">{result.category_label}</Pill>
            {result.signals.map(s => <Pill key={s} tone="off">{s}</Pill>)}
            {result.sensitive.length > 0 && <Pill tone="warn"><Lock size={10}/> private data: {result.sensitive.join(', ')}</Pill>}
            <Pill tone={result.mode === 'chat' ? 'off' : 'info'}>Hub Auto: {result.mode === 'agent' ? 'Agent job' : result.mode === 'quick' ? 'Quick web research' : 'Chat'}{result.mode_reasons.length ? ` (${result.mode_reasons.join(', ')})` : ''}</Pill>
          </div>
          {result.chosen
            ? <RouteMap ask={text} candidates={result.candidates} chosen={result.chosen} reason={result.reason} category={result.category_label} max={6}/>
            : <div className="rounded-lg border border-rose-800 bg-rose-950/30 p-3 text-xs text-rose-300">No engine can take this right now: {result.reason}.</div>}
        </div>}
      </Section>
    </div>

    <Section icon={<Cpu size={16}/>} title="Engines" subtitle="How well each engine fits each task type before your rules. Local engines get a bonus while Local first is on.">
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {engines.map(e => <div key={e.id} className="os-node p-3">
          <div className="flex items-center gap-2">
            <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-slate-800/70">{engineIcon(e.id, e.family)}</span>
            <div className="min-w-0 flex-1"><div className="truncate font-medium">{e.name}</div><div className="text-[11px] text-slate-500">{e.strength}</div></div>
            <Pill tone={e.available ? 'ok' : 'off'}>{e.available ? 'Ready' : 'Not available'}</Pill>
          </div>
          <div className="mt-3 space-y-1.5">{Object.entries(categories).map(([k, label]) => {
            const v = e.fits?.[k] ?? 0
            return <div key={k} className="grid grid-cols-[120px_minmax(0,1fr)_28px] items-center gap-2 text-[11px]">
              <span className="truncate text-slate-400">{label}</span>
              <div className="h-1.5 overflow-hidden rounded-full bg-slate-800"><div className="h-full rounded-full bg-gradient-to-r from-blue-500 to-violet-500" style={{ width: `${v}%` }}/></div>
              <span className="text-right tabular-nums text-slate-300">{v}</span>
            </div>
          })}</div>
          <div className="mt-2 text-[10.5px] text-slate-500">{FAMILY[e.family] ?? e.family}</div>
        </div>)}
      </div>
    </Section>

    <Section icon={<History size={16}/>} title="Recent decisions" subtitle="Only the task type, the pick and the reason are kept, never your text.">
      {decisions.length === 0 && <p className="text-xs text-slate-500">No automatic routing yet. Send a chat with Engine: Auto from the Hub or Ask AI.</p>}
      <div className="divide-y divide-slate-800"><More items={decisions}>{(d, i) => <div key={i} className="flex flex-wrap items-center gap-3 py-2 text-xs">
        <span className="w-32 shrink-0 text-slate-500">{new Date(d.at).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })}</span>
        <span className="flex w-44 shrink-0 items-center gap-1.5 font-medium">{engineIcon(d.chosen ?? '', d.local ? 'local' : undefined, 13)}{d.chosen_name ?? d.chosen}</span>
        <Pill tone="off">{categories[d.category] ?? d.category}</Pill>
        {d.sensitive && <Pill tone="warn"><Lock size={10}/> private</Pill>}
        <span className="min-w-0 flex-1 text-slate-400">{plainReason(d.reason)}</span>
      </div>}</More></div>
    </Section>
  </div>
}
