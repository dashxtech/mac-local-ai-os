// Methods: recipes from agent tasks that went well. Shown to the same agent as
// a hint for a similar task; each use is scored, failing ones stop being used.
import { useCallback, useState } from 'react'
import { BookMarked, Trash2 } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ConfirmButton, ErrorLine, Meter, Pill, Section, Toggle } from './ui'
import { More } from './More'

type Step = { tool: string, args: Record<string, string> }
type Method = { id: string, agent_id: string, title: string, example: string, steps: Step[], successes: number, failures: number,
  uses: number, learned_from?: number, enabled: boolean, score: number, last_used: string | null, created_at: string }
type View = { settings: { enabled: boolean, learn: boolean }, methods: Method[] }

export function MethodsTab() {
  const [v, setV] = useState<View | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  const { error, run } = useError()
  const load = useCallback(() => run(async () => setV(await call('/methods'))), [run])
  usePoll(load, 30000)
  const settings = (p: Partial<View['settings']>) => run(async () => setV(await call('/methods/settings', { method: 'PUT', body: JSON.stringify(p) })))
  const patch = (m: Method, p: Partial<Method>) => run(async () => { await call(`/methods/${m.id}`, { method: 'PATCH', body: JSON.stringify(p) }); await load() })
  const remove = (m: Method) => run(async () => { await call(`/methods/${m.id}`, { method: 'DELETE' }); await load() })
  if (!v) return <ErrorLine error={error}/>
  return <Section icon={<BookMarked size={16} className="text-cyan-300"/>} title={`Methods (${v.methods.length})`}
    subtitle="When an agent finishes a task well after a few tool steps, the order of those steps is kept as a method. The same agent sees the best matching method as a hint next time. Each use is scored: methods that keep working rise, ones that fail are no longer suggested. Secrets in arguments are never kept.">
    <ErrorLine error={error}/>
    <div className="mb-4 flex flex-wrap gap-6 text-xs text-slate-300">
      <label className="flex items-center gap-2"><Toggle on={v.settings.learn} onChange={on => settings({ learn: on })}/> Learn new methods</label>
      <label className="flex items-center gap-2"><Toggle on={v.settings.enabled} onChange={on => settings({ enabled: on })}/> Suggest methods to agents</label>
    </div>
    {!v.methods.length && <p className="rounded-lg border border-dashed border-slate-700 p-6 text-center text-slate-500">No methods yet. They appear after agents finish tasks with two or more tool steps.</p>}
    <div className="space-y-2">
      <More items={v.methods}>{m => <div key={m.id} className={`rounded-xl border border-slate-800 bg-slate-950/40 ${m.enabled ? '' : 'opacity-60'}`}>
        <div className="flex flex-wrap items-center gap-3 p-3 text-sm">
          <Toggle on={m.enabled} onChange={on => patch(m, { enabled: on })}/>
          <button className="min-w-0 flex-1 text-left" onClick={() => setOpen(open === m.id ? null : m.id)}>
            <div className="truncate font-medium">{m.title || 'Untitled'}</div>
            <div className="mt-0.5 flex flex-wrap gap-1 text-[11px] text-slate-400">
              <Pill tone="violet">{m.agent_id}</Pill>
              {m.steps.map((s, i) => <span key={i} className="font-mono text-cyan-300/80">{i ? '→ ' : ''}{s.tool}</span>)}
            </div>
          </button>
          <div className="w-40 text-xs">
            <div className="mb-1 flex justify-between text-slate-400"><span>worked {m.successes}/{m.successes + m.failures}</span><span>{Math.round(m.score * 100)}%</span></div>
            <Meter value={m.score} tone={m.score >= 0.6 ? 'ok' : m.score >= 0.5 ? 'warn' : 'bad'}/>
          </div>
          <span className="w-24 text-right text-xs text-slate-500">used {m.uses}×</span>
          <ConfirmButton danger question="Delete?" onConfirm={() => remove(m)}><Trash2 size={13}/></ConfirmButton>
        </div>
        {open === m.id && <div className="space-y-1 border-t border-slate-800 p-3 text-xs">
          {m.example && <p className="mb-2 text-slate-400">Learned from: “{m.example}”</p>}
          {m.steps.map((s, i) => <div key={i} className="flex gap-2"><span className="w-5 text-slate-500">{i + 1}.</span>
            <span className="font-mono text-cyan-200">{s.tool}</span>
            <span className="truncate text-slate-400">{Object.entries(s.args).map(([k, a]) => `${k}=${a}`).join(', ')}</span></div>)}
        </div>}
      </div>}</More>
    </div>
  </Section>
}
