// One Mac control step that waits for your OK. The text comes from what the
// app itself saw in the window, not from the agent's own description.
import { useState } from 'react'
import { CheckCheck, CheckCircle2, CreditCard, HelpCircle, Hand, MousePointerClick, XCircle } from 'lucide-react'
import { call } from '../lib/api'
import type { ApprovalItem } from './ApprovalCard'

type Args = {
  action?: string, app?: string, what?: string, kind?: string, window_title?: string, text?: string,
  windows?: { id: number, title: string }[], window?: number | null, steps?: string[],
  target?: { role?: string } | null,
}

export function MacApproval({ a, onDone, compact }: { a: ApprovalItem, onDone: () => void, compact?: boolean }) {
  const args = (a.args ?? {}) as Args
  const windows = args.windows ?? []
  const [win, setWin] = useState<number | null>(args.window ?? null)
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const handoff = a.tool === 'mac_handoff'
  const open = args.action === 'open'

  async function decide(decision: 'approve' | 'reject' | 'approve_rest' | 'clarify') {
    setBusy(true); setError('')
    try {
      const ok = decision === 'approve' || decision === 'approve_rest'
      await call(`/agents/approvals/${a.id}`, {
        method: 'POST',
        body: JSON.stringify({ decision, note: note || null, ...(ok && open && win !== null ? { args: { window: win } } : {}) }),
      })
      onDone()
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) } finally { setBusy(false) }
  }

  return <div className="rounded-xl border border-amber-800/60 bg-amber-950/10 p-3 text-sm">
    <div className="flex flex-wrap items-center gap-2">
      {handoff ? (args.kind === 'payment' ? <CreditCard size={15} className="text-amber-300"/> : <Hand size={15} className="text-amber-300"/>)
        : <MousePointerClick size={15} className="text-amber-300"/>}
      <span className="font-semibold">{handoff ? 'Your turn on the Mac' : `${a.agent_id} wants to use ${args.app ?? 'an app'}`}</span>
      {!compact && a.task_title && <span className="text-xs text-slate-500">· {a.task_title}</span>}
    </div>
    <p className="mt-2 whitespace-pre-wrap break-words text-slate-200">{args.what}</p>
    {args.window_title && <p className="mt-1 text-xs text-slate-500">Window: {args.window_title}</p>}
    {args.target?.role === 'spot' && <p className="mt-1 text-xs text-amber-300">A model found this place in a picture, so the name may be wrong. Check it on the screen first.</p>}
    {!handoff && a.reason && <p className="mt-1 text-xs text-slate-400">Why: {a.reason}</p>}
    {!!args.steps?.length && <ol className="mt-2 max-h-48 list-decimal space-y-0.5 overflow-auto rounded bg-black/30 py-2 pl-8 pr-2 text-xs">
      {args.steps.map((s, i) => <li key={i} className="break-words">{s}</li>)}</ol>}
    {open && windows.length > 0 && <div className="mt-2 grid gap-1 text-xs">
      <span className="text-slate-500">Only this window</span>
      {windows.map(w => <label key={w.id} className={`flex items-center gap-2 rounded-lg border px-2 py-1.5 ${win === w.id ? 'border-cyan-700 bg-cyan-950/30' : 'border-slate-800'}`}>
        <input type="radio" name={`window-${a.id}`} checked={win === w.id} onChange={() => setWin(w.id)}/>
        <span className="min-w-0 truncate">{w.title || 'Window without a title'}</span></label>)}
    </div>}
    {open && !windows.length && <p className="mt-1 text-xs text-slate-500">{args.app} is not open yet. It will be opened and its first window used.</p>}
    {error && <div className="mt-2 text-xs text-rose-300">{error}</div>}
    <div className="mt-2 flex flex-wrap items-center gap-2">
      <button className="os-primary" disabled={busy} onClick={() => void decide('approve')}><CheckCircle2 size={14}/> {handoff ? 'Continue' : 'Allow'}</button>
      {!handoff && <button className="os-action" disabled={busy} title="Sending, deleting and other steps with consequences are still asked one by one"
        onClick={() => void decide('approve_rest')}><CheckCheck size={14}/> Allow {args.app} until the task ends</button>}
      <button className="os-action" disabled={busy} onClick={() => void decide('reject')}><XCircle size={14}/> {handoff ? 'Skip this part' : 'Reject'}</button>
      {!handoff && <>
        <input className="os-field min-w-40 flex-1 text-xs" placeholder="note, or a question for the agent" value={note} onChange={e => setNote(e.target.value)}/>
        <button className="os-action" disabled={busy || !note.trim()} onClick={() => void decide('clarify')}><HelpCircle size={14}/> Ask first</button>
      </>}
    </div>
  </div>
}
