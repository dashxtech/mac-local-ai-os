// Backup models for Hub quick answers and Ask AI chats: used in order when the
// chosen engine hits its plan limit or has a subscription / sign-in problem.
import { useCallback, useEffect, useState } from 'react'
import { LifeBuoy } from 'lucide-react'
import { call, useError } from '../lib/api'
import { ModelSelect, type ModelItem } from './ModelSelect'
import { ErrorLine, Section, Toggle } from './ui'

type Opt = { provider: string, model: string }
type Provider = { id: string, name: string, local?: boolean, models?: ModelItem[] }
const ORDINAL = ['2nd', '3rd', '4th', '5th']

export function ChatBackupsPanel() {
  const [enabled, setEnabled] = useState(true)
  const [list, setList] = useState<Opt[] | null>(null)
  const [providers, setProviders] = useState<Provider[]>([])
  const [saved, setSaved] = useState(false)
  const { error, run } = useError()

  const load = useCallback(() => run(async () => {
    const s = await call('/ai/backups')
    setEnabled(s.enabled)
    setList((s.backups ?? []).map((b: { provider: string, model: string | null }) => ({ provider: b.provider, model: b.model ?? '' })))
    setProviders((await call('/ai/providers')).providers ?? [])
  }), [run])
  useEffect(() => { void load() }, [load])

  const save = (next: { enabled?: boolean, backups?: Opt[] }) => run(async () => {
    const body = { enabled: next.enabled ?? enabled,
      backups: (next.backups ?? list ?? []).filter(b => b.provider).map(b => ({ provider: b.provider, model: b.model.trim() || null })) }
    const s = await call('/ai/backups', { method: 'PUT', body: JSON.stringify(body) })
    setEnabled(s.enabled)
    setList(s.backups.map((b: { provider: string, model: string | null }) => ({ provider: b.provider, model: b.model ?? '' })))
    setSaved(true)
    setTimeout(() => setSaved(false), 2000)
  })

  return <Section icon={<LifeBuoy size={16} className="text-amber-300"/>} title="Backup models for chats"
    subtitle="Used for Hub answers and Ask AI when the engine you chose (for example Claude Code or Codex) hits its subscription limit or has a sign-in problem. The answer then comes from the next model here, and a note under it says which one answered. An engine that ran out of its limit is skipped for 30 minutes. Agents have their own list in the agent editor.">
    <div className="space-y-3 text-xs">
      <ErrorLine error={error}/>
      <div className="flex items-center gap-2">
        <Toggle on={enabled} onChange={v => { setEnabled(v); void save({ enabled: v }) }} label="Use backup models for chats"/>
        <span className="text-slate-300">Switch to a backup model when the plan limit is used up</span>
        {saved && <span className="text-emerald-300">Saved</span>}
      </div>
      {list && enabled && <>
        {list.length === 0 && <p className="text-slate-500">No list yet. Auto mode then tries the other engines it found suitable, and a hand-picked cloud engine moves to your local model.</p>}
        <div className="space-y-2">{list.map((b, i) => {
          const setB = (patch: Partial<Opt>) => setList(list.map((x, j) => j === i ? { ...x, ...patch } : x))
          const cloud = providers.find(p => p.id === b.provider)?.local === false
          return <div key={i} className="grid items-end gap-2 md:grid-cols-[auto_minmax(0,1fr)_minmax(0,1fr)_auto]">
            <span className="pb-2 text-slate-500">{ORDINAL[i]}</span>
            <label className="grid gap-1">Engine<select className="os-field" value={b.provider} onChange={e => setB({ provider: e.target.value, model: '' })}>
              {providers.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
            <label className="grid gap-1">Model<ModelSelect key={b.provider} models={providers.find(p => p.id === b.provider)?.models ?? []} value={b.model} onChange={v => setB({ model: v })}/></label>
            <button type="button" className="os-action mb-0.5" onClick={() => setList(list.filter((_, j) => j !== i))}>Remove</button>
            {cloud && <p className="text-[11px] text-amber-400 md:col-span-3 md:col-start-2">Cloud engine: if it is used, the text leaves this Mac (secrets are masked first).</p>}
          </div>
        })}</div>
        <div className="flex gap-2">
          {list.length < 4 && <button type="button" className="os-action" onClick={() => setList([...list, { provider: providers.find(p => p.id === 'codex')?.id ?? providers[0]?.id ?? 'splash', model: '' }])}>Add backup</button>}
          <button type="button" className="os-action" onClick={() => void save({ backups: list })}>Save list</button>
        </div>
      </>}
    </div>
  </Section>
}
