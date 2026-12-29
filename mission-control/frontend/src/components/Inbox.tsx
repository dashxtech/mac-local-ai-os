// One inbox for everything that waits for you: agent steps and drafts,
// workflow approvals and settings changes asked for in a chat.
import { useCallback, useState } from 'react'
import { Bot, CheckCircle2, Inbox as InboxIcon, Link2, Settings2, XCircle } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ApprovalCard } from './ApprovalCard'
import type { ApprovalItem } from './ApprovalCard'
import { ConfigCard } from './ConfigChange'
import type { Entry } from './ConfigChange'
import { ErrorLine, Section } from './ui'
import { More } from './More'

type WItem = { kind: 'workflow', id: string, title: string, details: string, workflow_name?: string, created_at: string }
type AItem = ApprovalItem & { kind: 'agent', agent_name: string }
type SItem = Entry & { kind: 'settings' }
type Item = AItem | WItem | SItem
type View = { items: Item[], counts: Record<string, number>, total: number }

const KINDS = [
  { id: 'all', label: 'All', icon: <InboxIcon size={13}/> },
  { id: 'agent', label: 'Agent steps', icon: <Bot size={13}/> },
  { id: 'workflow', label: 'Workflows', icon: <Link2 size={13}/> },
  { id: 'settings', label: 'Settings', icon: <Settings2 size={13}/> },
]

export function InboxPanel() {
  const [v, setV] = useState<View | null>(null)
  const [filter, setFilter] = useState('all')
  const { error, run } = useError()
  const load = useCallback(() => run(async () => setV(await call('/inbox'))), [run])
  usePoll(load, 4000)

  const shown = (v?.items ?? []).filter(i => filter === 'all' || i.kind === filter)
  return <Section icon={<InboxIcon size={16} className="text-cyan-300"/>} title={`Inbox${v ? ` (${v.total})` : ''}`}
    subtitle={<>Everything that waits for your OK, in one place. For an agent step you can approve it once, approve that tool for the rest of the task, reject it, or <b>ask first</b>: the agent answers your question before it asks again. Sending, posting and drafts are always shown one by one.</>}
    right={<div className="flex flex-wrap gap-1.5">{KINDS.map(k => <button key={k.id}
      className={`os-chip ${filter === k.id ? 'os-chip-on' : ''}`} onClick={() => setFilter(k.id)}>
      {k.icon}{k.label}{k.id !== 'all' && v?.counts[k.id] ? ` ${v.counts[k.id]}` : ''}</button>)}</div>}>
    <ErrorLine error={error}/>
    {v && !shown.length && <p className="rounded-lg border border-dashed border-slate-700 p-6 text-center text-slate-500">Nothing waits for you.</p>}
    <div className="space-y-3">
      <More key={filter} items={shown}>{i => i.kind === 'agent'
        ? <div key={i.id}>
          <div className="mb-1 text-[11px] text-slate-500">{new Date(i.created_at).toLocaleString()} · {i.agent_name}{i.task_title ? ` · ${i.task_title}` : ''}</div>
          <ApprovalCard a={i} onDone={() => void load()}/>
        </div>
        : i.kind === 'workflow' ? <WorkflowItem key={i.id} a={i} onDone={() => void load()}/>
          : <div key={i.id}>
            <div className="mb-1 text-[11px] text-slate-500">{new Date(i.created_at).toLocaleString()} · settings change from {i.source}</div>
            <ConfigCard key={`${i.id}-${i.status}`} entry={i}/>
          </div>}</More>
    </div>
  </Section>
}

function WorkflowItem({ a, onDone }: { a: WItem, onDone: () => void }) {
  const [note, setNote] = useState('')
  const { error, run } = useError()
  const decide = (decision: 'approve' | 'reject') => run(async () => {
    await call(`/workflows/approvals/${a.id}`, { method: 'POST', body: JSON.stringify({ decision, note: note || null }) })
    onDone()
  })
  return <div>
    <div className="mb-1 text-[11px] text-slate-500">{new Date(a.created_at).toLocaleString()} · workflow {a.workflow_name}</div>
    <div className="rounded-xl border border-sky-800/60 bg-sky-950/10 p-3 text-sm">
      <div className="flex items-center gap-2 font-semibold"><Link2 size={15} className="text-sky-300"/>{a.title}</div>
      {a.details && <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap rounded bg-black/30 p-2 text-xs">{a.details}</pre>}
      <ErrorLine error={error}/>
      <div className="mt-2 flex flex-wrap gap-2">
        <button className="os-primary" onClick={() => decide('approve')}><CheckCircle2 size={14}/> Approve</button>
        <button className="os-action" onClick={() => decide('reject')}><XCircle size={14}/> Reject</button>
        <input className="os-field min-w-40 flex-1 text-xs" placeholder="note (optional)" value={note} onChange={e => setNote(e.target.value)}/>
      </div>
    </div>
  </div>
}
