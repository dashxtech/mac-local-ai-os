// AI Engine live stats: prefill / decode speed and time to first token from
// your real answers, speculative decoding from the engine's own metrics,
// other local engines, and every metric the engine publishes.
import { useState } from 'react'
import { ChevronDown, ChevronRight, Cpu, Gauge, Rocket, Search, Server, Timer, Zap } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ErrorLine, Meter, Pill, Section, Stat } from './ui'
import { More } from './More'

type Run = { at: string, provider: string, model: string | null, ttft: number | null, prompt_tokens: number | null, tokens: number | null, decode: number | null, prefill: number | null }
type Stats = {
  summary: { decode: number | null, prefill: number | null, ttft: number | null, samples: number, window: string, best_decode: number | null },
  recent: Run[], live: Record<string, number | null>,
  speculative: { acceptance: number | null, accepted: number | null, proposed: number | null, metrics: Record<string, number> } | null,
  metrics: Record<string, { name: string, value: number | null }[]>,
  engines: { id: string, name: string, ok: boolean, models: number | null, latency_ms: number | null, error: string | null }[],
}

const f = (n: number | null | undefined, d = 1) => n == null ? '—' : n >= 100 ? Math.round(n).toLocaleString() : n.toFixed(d)
const time = (iso: string) => new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })

function Spark({ values }: { values: number[] }) {
  if (values.length < 2) return null
  const max = Math.max(...values), min = Math.min(...values)
  const pts = values.map((v, i) => `${(i / (values.length - 1)) * 100},${28 - ((v - min) / (max - min || 1)) * 24}`).join(' ')
  return <svg viewBox="0 0 100 30" className="h-8 w-full" preserveAspectRatio="none"><polyline points={pts} fill="none" stroke="var(--color-cyan-400)" strokeWidth="1.5" vectorEffect="non-scaling-stroke"/></svg>
}

export function EngineLive() {
  const [s, setS] = useState<Stats | null>(null)
  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const { error, run } = useError()
  usePoll(() => run(async () => setS(await call('/engine/stats'))), 5000)
  if (!s) return <ErrorLine error={error}/>
  const decodes = [...s.recent].reverse().map(r => r.decode).filter((v): v is number => v != null)
  const busy = (s.live.prefilling ?? 0) + (s.live.decoding ?? 0)
  const spec = s.speculative
  const groups = Object.entries(s.metrics)
  const total = groups.reduce((n, [, l]) => n + l.length, 0)
  return <div className="space-y-5">
    <ErrorLine error={error}/>
    <Section icon={<Gauge size={16}/>} title="Live speed"
      subtitle={`Measured on your real answers (${s.summary.samples ? `${s.summary.window}, ${s.summary.samples} answer${s.summary.samples === 1 ? '' : 's'}` : 'no answers in the last 24 hours yet'}). Prefill = how fast the prompt is read, decode = how fast the answer is written.`}
      right={<Pill tone={busy ? 'ok' : 'off'}>{busy ? `Working now: ${s.live.prefilling ?? 0} reading, ${s.live.decoding ?? 0} writing` : 'Idle'}{s.live.queued ? ` · ${s.live.queued} queued` : ''}</Pill>}>
      <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
        <Stat icon={<Zap size={14}/>} label="Decode" value={`${f(s.summary.decode)} tok/s`} hint={decodes.length > 1 ? <Spark values={decodes}/> : 'answer writing speed'}/>
        <Stat icon={<Rocket size={14}/>} label="Prefill" value={`${f(s.summary.prefill, 0)} tok/s`} hint="prompt reading speed"/>
        <Stat icon={<Timer size={14}/>} label="Time to first token" value={s.summary.ttft == null ? '—' : `${f(s.summary.ttft, 2)} s`} hint="how long until the answer starts"/>
        <Stat icon={<Gauge size={14}/>} label="Best decode (24 h)" value={`${f(s.summary.best_decode)} tok/s`} hint="fastest single answer"/>
      </div>
      {s.recent.length > 0 && <div className="mt-4 overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead className="text-slate-500"><tr><th className="py-1 font-normal">Time</th><th className="font-normal">Model</th><th className="font-normal">Prompt</th><th className="font-normal">Prefill</th><th className="font-normal">First token</th><th className="font-normal">Answer</th><th className="font-normal">Decode</th></tr></thead>
          <tbody><More as="tr" items={s.recent}>{(r, i) => <tr key={i} className="border-t border-slate-800">
            <td className="py-1.5 text-slate-400">{time(r.at)}</td>
            <td className="max-w-[260px] truncate" title={r.model ?? ''}>{r.model ?? r.provider}</td>
            <td>{r.prompt_tokens?.toLocaleString() ?? '—'} tok</td>
            <td>{f(r.prefill, 0)} tok/s</td>
            <td>{r.ttft == null ? '—' : `${f(r.ttft, 2)} s`}</td>
            <td>{r.tokens?.toLocaleString() ?? '—'} tok</td>
            <td className="font-medium text-cyan-300">{f(r.decode)} tok/s</td>
          </tr>}</More></tbody>
        </table>
      </div>}
    </Section>

    <div className="grid gap-5 xl:grid-cols-2">
      <Section icon={<Rocket size={16}/>} title="Speculative decoding"
        subtitle="A small draft model guesses the next tokens and the main model checks them. A higher acceptance rate means more speed-up.">
        {spec
          ? <div className="space-y-3 text-xs">
            <div className="flex items-end justify-between"><span className="text-slate-400">Draft tokens accepted</span>
              <span className="text-2xl font-semibold">{spec.acceptance == null ? '—' : `${Math.round(spec.acceptance * 100)}%`}</span></div>
            {spec.acceptance != null && <Meter value={spec.acceptance * 100} tone={spec.acceptance >= 0.6 ? 'ok' : spec.acceptance >= 0.35 ? 'warn' : 'bad'}/>}
            {spec.proposed != null && <div className="text-slate-400">{spec.accepted?.toLocaleString() ?? 0} of {spec.proposed.toLocaleString()} draft tokens kept since the engine started</div>}
            <div className="space-y-0.5 font-mono text-[10.5px] text-slate-500">{Object.entries(spec.metrics).slice(0, 8).map(([k, v]) => <div key={k} className="truncate">{k}: {v}</div>)}</div>
          </div>
          : <p className="text-xs text-slate-400">The engine does not publish speculative decoding counters in its metrics right now. Your speed numbers above already include the speed-up from the draft model, if one is loaded.</p>}
      </Section>

      <Section icon={<Server size={16}/>} title="Other local engines"
        subtitle="Engines on this Mac or your network, next to Splash (Ollama, LM Studio, nodes). Add more on the Connections page.">
        {s.engines.length === 0
          ? <p className="text-xs text-slate-400">Only Splash is set up. Add Ollama, LM Studio or a node on Connections to run more engines side by side.</p>
          : <div className="space-y-2"><More items={s.engines}>{e => <div key={e.id} className="flex items-center gap-3 rounded-lg border border-slate-800 px-3 py-2 text-xs">
            <Cpu size={15} className={e.ok ? 'text-emerald-300' : 'text-slate-500'}/>
            <span className="flex-1 font-medium">{e.name}</span>
            {e.ok ? <><span className="text-slate-400">{e.models ?? 0} models</span><span className="text-slate-400">{e.latency_ms ?? '—'} ms</span><Pill tone="ok">Ready</Pill></>
              : <Pill tone="bad" title={e.error ?? ''}>{e.error ?? 'Not reachable'}</Pill>}
          </div>}</More></div>}
      </Section>
    </div>

    <Section icon={<Search size={16}/>} title={`All engine metrics (${total})`}
      subtitle="Everything Splash publishes on /metrics, grouped, refreshed every few seconds."
      right={<button className="os-action" onClick={() => setOpen(!open)}>{open ? <ChevronDown size={14}/> : <ChevronRight size={14}/>} {open ? 'Hide' : 'Show'}</button>}>
      {open && <>
        <div className="os-search mb-3 w-72"><Search size={15}/><input value={q} onChange={e => setQ(e.target.value)} placeholder="Filter metrics…"/></div>
        {total === 0 && <p className="text-xs text-slate-400">No metrics yet: the engine is not reachable from the backend.</p>}
        <div className="grid gap-4 lg:grid-cols-2">{groups.map(([g, list]) => {
          const shown = list.filter(m => m.name.toLowerCase().includes(q.toLowerCase()))
          if (!shown.length) return null
          return <div key={g}>
            <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-slate-500">{g}</div>
            <div className="divide-y divide-slate-800 rounded-lg border border-slate-800"><More items={shown}>{m => <div key={m.name} className="flex justify-between gap-3 px-2 py-1 font-mono text-[10.5px]">
              <span className="truncate text-slate-400" title={m.name}>{m.name}</span><span className="shrink-0 text-slate-200">{m.value == null ? '—' : Number.isInteger(m.value) ? m.value.toLocaleString() : m.value.toFixed(3)}</span></div>}</More></div>
          </div>
        })}</div>
      </>}
    </Section>
  </div>
}
