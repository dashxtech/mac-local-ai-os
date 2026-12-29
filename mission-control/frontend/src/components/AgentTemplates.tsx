// Agents > Create agent: start from a ready-made agent of the library (the same
// ones as Marketplace > Agents) or from a blank form. Picking a template only
// fills the form; nothing is saved until you press Save.
import { useEffect, useRef, useState } from 'react'
import { Bot, Cloud, Cpu, FilePlus2, Search, X } from 'lucide-react'
import { call, useError } from '../lib/api'
import { LIBRARY_ICONS } from '../lib/libraryIcons'
import { ErrorLine } from './ui'
import { More } from './More'

export type AgentTemplate = {
  name: string, role: string, description: string, instructions: string, tools: string[], max_steps?: number | null,
}
type Pkg = {
  id: string, name: string, kind?: string, category?: string, description?: string, icon?: string, model?: 'local' | 'strong',
  error?: string, examples?: string[],
  contents?: { agents: { name: string, role: string, tools: string[], instructions?: string, description?: string, max_steps?: number | null }[] },
}

export function AgentTemplatePicker({ onPick, onBlank, onClose }: {
  onPick: (t: AgentTemplate) => void, onBlank: () => void, onClose: () => void,
}) {
  const [pkgs, setPkgs] = useState<Pkg[]>([])
  const [q, setQ] = useState('')
  const [cat, setCat] = useState('all')
  const { error, run } = useError()
  const box = useRef<HTMLElement>(null)
  useEffect(() => { box.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }) }, [])
  useEffect(() => {
    void run(async () => {
      const m = await call('/marketplace')
      setPkgs((m.packages as Pkg[]).filter(p => p.kind === 'agent' && !p.error && p.contents?.agents.length === 1))
    })
  }, [run])
  const cats = [...new Set(pkgs.map(p => p.category ?? 'General'))].sort()
  const needle = q.trim().toLowerCase()
  const shown = pkgs.filter(p => (cat === 'all' || p.category === cat)
    && (!needle || `${p.name} ${p.description} ${p.category} ${p.contents?.agents[0].role}`.toLowerCase().includes(needle)))

  const pick = (p: Pkg) => {
    const a = p.contents!.agents[0]
    onPick({ name: a.name, role: a.role, description: a.description || p.description || '', instructions: a.instructions ?? '',
      tools: a.tools, max_steps: a.max_steps })
  }

  return <section ref={box} className="os-panel scroll-mt-4 space-y-3 p-5 text-sm">
    <div className="flex flex-wrap items-center gap-3">
      <h2 className="font-semibold">Create agent</h2>
      <span className="text-xs text-slate-400">Start from a ready-made agent and change what you like, or start from a blank form.</span>
      <button className="ml-auto text-slate-400 hover:text-white" onClick={onClose} title="Close"><X size={16}/></button>
    </div>
    <ErrorLine error={error}/>
    <div className="flex flex-wrap items-center gap-2">
      <div className="relative"><Search size={13} className="absolute left-2.5 top-2.5 text-slate-500"/>
        <input className="os-field w-64 text-xs" style={{ paddingLeft: 30 }} placeholder="Search templates" value={q} onChange={e => setQ(e.target.value)}/></div>
      {['all', ...cats].map(c => <button key={c} onClick={() => setCat(c)}
        className={`rounded-full border px-2.5 py-1 text-xs ${cat === c ? 'border-cyan-600 bg-cyan-500/20 text-cyan-100' : 'border-slate-700 text-slate-400 hover:text-slate-200'}`}>
        {c === 'all' ? 'All' : c}</button>)}
    </div>
    <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
      <button onClick={onBlank} className="flex flex-col rounded-xl border border-dashed border-slate-600 p-4 text-left transition hover:border-cyan-600">
        <div className="flex items-center gap-3"><div className="rounded-lg bg-slate-800 p-2 text-slate-300"><FilePlus2 size={18}/></div>
          <div className="font-semibold text-slate-100">Start from blank</div></div>
        <p className="mt-2 text-xs text-slate-400">An empty form: you write the name, instructions and pick the tools yourself.</p>
      </button>
      <More key={cat} items={shown}>{p => {
        const Icon = LIBRARY_ICONS[p.icon ?? ''] ?? Bot
        const a = p.contents!.agents[0]
        return <button key={p.id} onClick={() => pick(p)} className="flex flex-col rounded-xl border border-slate-800 bg-slate-950/40 p-4 text-left transition hover:border-cyan-700">
          <div className="flex items-start gap-3">
            <div className="rounded-lg bg-slate-800 p-2 text-cyan-300"><Icon size={18}/></div>
            <div className="min-w-0 flex-1">
              <div className="truncate font-semibold text-slate-100">{p.name}</div>
              <div className="truncate text-[11px] text-slate-500">{p.category}{a.role ? ` · ${a.role}` : ''}</div>
            </div>
          </div>
          <p className="mt-2 line-clamp-2 text-xs text-slate-400">{p.description}</p>
          <div className="mt-auto flex items-center gap-1.5 pt-2 text-[10px] text-slate-500">
            {p.model === 'strong' ? <><Cloud size={11}/> best with a strong model</> : <><Cpu size={11}/> local model OK</>}
            <span className="ml-auto">{a.tools.length} tools</span>
          </div>
        </button>
      }}</More>
    </div>
    {!shown.length && pkgs.length > 0 && <p className="text-center text-xs text-slate-500">No template matches.</p>}
  </section>
}
