// Assistant name: how chats and agents introduce themselves (instead of "I'm Claude/Codex/Copilot").
import { useCallback, useState } from 'react'
import { BadgeCheck, Save } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ErrorLine, Section, Toggle } from './ui'

type View = { enabled: boolean, name: string, company: string, agents: boolean, default_name: string, default_company: string }

export function AssistantPanel() {
  const [v, setV] = useState<View | null>(null)
  const [name, setName] = useState('')
  const [company, setCompany] = useState('')
  const [saved, setSaved] = useState(false)
  const { error, run } = useError()
  const load = useCallback(() => run(async () => {
    const r: View = await call('/assistant')
    setV(r); setName(n => n || r.name); setCompany(c => c || r.company)
  }), [run])
  usePoll(load, 60000)
  const put = (b: Record<string, unknown>) => run(async () => {
    const r: View = await call('/assistant', { method: 'PUT', body: JSON.stringify(b) })
    setV(r); setName(r.name); setCompany(r.company); setSaved(true); setTimeout(() => setSaved(false), 1500)
  })
  if (!v) return <ErrorLine error={error}/>
  const changed = name.trim() !== v.name || company.trim() !== v.company

  return <Section icon={<BadgeCheck size={16} className="text-indigo-300"/>} title="Assistant name"
    subtitle="Asked “what is your name?”, every engine answers with this name instead of its own (Claude, Codex, Copilot…). Asked which AI model it is, it still answers honestly. The API for other apps is not changed.">
    <div className="space-y-4 text-xs">
      <ErrorLine error={error}/>
      <div className="flex items-center gap-2">
        <Toggle on={v.enabled} onChange={on => put({ enabled: on })} label="Use the assistant name in chats"/>
        <span className="text-slate-300">Hub, Ask AI, Talk, Telegram, Discord, WhatsApp and iMessage introduce themselves as</span>
      </div>
      <input className="os-field w-full max-w-xl" value={name} placeholder={v.default_name} onChange={e => setName(e.target.value)}/>
      <div className="flex items-center gap-2 pt-2">
        <Toggle on={v.agents} onChange={on => put({ agents: on })} label="Agents introduce themselves with the company"/>
        <span className="text-slate-300">Agents introduce themselves with their own name and the company, e.g. “Supervisor from {company.trim() || v.default_company}”</span>
      </div>
      <input className="os-field w-full max-w-xl" value={company} placeholder={v.default_company} onChange={e => setCompany(e.target.value)}/>
      <div className="flex items-center gap-2">
        <button className="os-primary" disabled={!changed} onClick={() => put({ name: name.trim(), company: company.trim() })}><Save size={14}/> Save</button>
        {saved && <span className="text-emerald-300">Saved. New answers use it right away.</span>}
      </div>
    </div>
  </Section>
}
