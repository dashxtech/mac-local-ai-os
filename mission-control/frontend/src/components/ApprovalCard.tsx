// 172: one approval request. Drafts (email / post) can be read and edited
// before the OK; approving a draft only saves it, nothing is ever sent.
// app_send (Slack / webhook) shows what goes where; its text can be edited.
import { useState } from 'react'
import { Readable } from './Readable'
import { CheckCheck, CheckCircle2, HelpCircle, Mail, MessageCircle, Send, ShieldAlert, XCircle } from 'lucide-react'
import { call } from '../lib/api'
import { MacApproval } from './MacApproval'

export type ApprovalItem = {
  id: string, task_id: string, agent_id: string, tool: string, args: Record<string, unknown>,
  reason: string, status: string, created_at: string, task_title?: string | null,
}

const PLATFORMS = ['x', 'linkedin', 'facebook', 'instagram', 'threads', 'bluesky', 'mastodon', 'slack', 'teams', 'sms', 'other']

export function ApprovalCard(p: { a: ApprovalItem, onDone: () => void, compact?: boolean }) {
  return p.a.tool === 'mac_control' || p.a.tool === 'mac_handoff' ? <MacApproval {...p}/> : <ToolApproval {...p}/>
}

function ToolApproval({ a, onDone, compact }: { a: ApprovalItem, onDone: () => void, compact?: boolean }) {
  const [args, setArgs] = useState<Record<string, string>>(() =>
    Object.fromEntries(Object.entries(a.args ?? {}).map(([k, v]) => [k, typeof v === 'string' ? v : JSON.stringify(v)])))
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const isDraft = a.tool === 'draft_email' || a.tool === 'draft_post'
  const isSend = a.tool === 'app_send'
  const isApple = a.tool === 'apple_write'
  const edited = isDraft || isApple ? Object.entries(args).some(([k, v]) => v !== String(a.args?.[k] ?? ''))
    : isSend && (args.text ?? '') !== String(a.args?.text ?? '')
  const editedArgs = isSend ? { ...a.args, text: args.text } : args

  async function decide(decision: 'approve' | 'reject' | 'approve_rest' | 'clarify') {
    setBusy(true); setError('')
    try {
      await call(`/agents/approvals/${a.id}`, {
        method: 'POST',
        body: JSON.stringify({ decision, note: note || null, ...(decision === 'approve' && edited ? { args: editedArgs } : {}) }),
      })
      onDone()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally { setBusy(false) }
  }

  const field = (k: string, label: string, rows = 1) => <label className="grid gap-1 text-[11px] text-slate-500">{label}
    {rows > 1
      ? <textarea className="os-field min-h-28 text-xs leading-relaxed text-slate-200" rows={rows} value={args[k] ?? ''}
        onChange={e => setArgs({ ...args, [k]: e.target.value })}/>
      : <input className="os-field text-xs" value={args[k] ?? ''} onChange={e => setArgs({ ...args, [k]: e.target.value })}/>}
  </label>

  if (isSend) return <div className="rounded-xl border border-orange-700/60 bg-orange-950/10 p-3 text-sm">
    <div className="flex flex-wrap items-center gap-2">
      <Send size={15} className="text-orange-300"/>
      <span className="font-semibold">{a.agent_id} wants to send to {String(a.args?.app ?? 'an app')}</span>
      {!compact && a.task_title && <span className="text-xs text-slate-500">· {a.task_title}</span>}
    </div>
    <p className="mt-1 text-[11px] text-slate-500">This really goes out when you approve it (Slack message or your Zapier / Make / n8n automation). Change the text if you like.</p>
    {a.reason && <div className="mt-1 text-xs text-slate-400">Why: {a.reason}</div>}
    <div className="mt-2 grid gap-2">{field('text', 'Message', 6)}
      {a.args?.data !== undefined && <div className="max-h-40 overflow-auto rounded bg-black/30 p-2 text-xs"><Readable value={{ data: a.args.data }}/></div>}
    </div>
    {error && <div className="mt-2 text-xs text-rose-300">{error}</div>}
    <div className="mt-2 flex flex-wrap items-center gap-2">
      <button className="os-primary" disabled={busy || !(args.text ?? '').trim()} onClick={() => void decide('approve')}><Send size={14}/> {edited ? 'Send my version' : 'Approve and send'}</button>
      <button className="os-action" disabled={busy} onClick={() => void decide('reject')}><XCircle size={14}/> Don't send</button>
      <input className="os-field min-w-40 flex-1 text-xs" placeholder="note for the agent (optional)" value={note} onChange={e => setNote(e.target.value)}/>
    </div>
  </div>

  return <div className={`rounded-xl border ${isDraft ? 'border-violet-700/60 bg-violet-950/10' : 'border-amber-800/60 bg-amber-950/10'} p-3 text-sm`}>
    <div className="flex flex-wrap items-center gap-2">
      {a.tool === 'draft_email' ? <Mail size={15} className="text-violet-300"/> : a.tool === 'draft_post'
        ? <MessageCircle size={15} className="text-violet-300"/> : <ShieldAlert size={15} className="text-amber-300"/>}
      <span className="font-semibold">{isDraft ? 'This needs your OK' : `${a.agent_id} wants to run`}</span>
      <span className={`text-xs ${isDraft ? 'text-violet-300' : 'font-mono text-amber-300'}`}>
        {a.tool === 'draft_email' ? 'Email draft' : a.tool === 'draft_post' ? 'Post draft' : a.tool}</span>
      {!compact && a.task_title && <span className="text-xs text-slate-500">· {a.task_title}</span>}
    </div>
    {isDraft && <p className="mt-1 text-[11px] text-slate-500">Read it, change anything you like, then approve. Approving only saves the draft on the Tools page (Drafts): nothing is sent.</p>}
    {!isDraft && a.reason && <div className="mt-1 text-xs text-slate-400">Why: {a.reason}</div>}

    <div className="mt-2 grid gap-2">
      {a.tool === 'draft_email' && <>
        <div className="grid gap-2 sm:grid-cols-2">{field('to', 'To')}{field('subject', 'Subject')}</div>
        {field('body', 'Text', 8)}
      </>}
      {a.tool === 'draft_post' && <>
        <label className="grid gap-1 text-[11px] text-slate-500">Where
          <select className="os-field text-xs" value={args.platform ?? 'other'} onChange={e => setArgs({ ...args, platform: e.target.value })}>
            {PLATFORMS.map(p => <option key={p} value={p}>{p === 'x' ? 'X' : p[0].toUpperCase() + p.slice(1)}</option>)}
          </select></label>
        {field('text', 'Text', 6)}
        <div className="text-right text-[10.5px] text-slate-500">{(args.text ?? '').length} characters</div>
      </>}
      {isApple && <>
        <div className="text-[11px] text-slate-500">{({ add_reminder: 'New reminder', add_event: 'New calendar event', add_note: 'New note' } as Record<string, string>)[args.action] ?? args.action}. Change anything before you approve.</div>
        {field('title', 'Title')}
        {args.action === 'add_reminder' && <div className="grid gap-2 sm:grid-cols-2">{field('due', 'Due (YYYY-MM-DD HH:MM)')}{field('list', 'List')}</div>}
        {args.action === 'add_event' && <><div className="grid gap-2 sm:grid-cols-2">{field('start', 'Start (YYYY-MM-DD HH:MM)')}{field('end', 'End')}</div>
          <div className="grid gap-2 sm:grid-cols-2">{field('calendar', 'Calendar')}{field('location', 'Location')}</div></>}
        {args.action === 'add_note' && field('text', 'Text', 6)}
        {args.action === 'add_reminder' && args.notes !== undefined && field('notes', 'Notes', 3)}
      </>}
      {!isDraft && !isApple && <div className="max-h-64 overflow-auto rounded bg-black/30 p-2 text-xs"><Readable value={a.args ?? {}}/></div>}
    </div>

    {error && <div className="mt-2 text-xs text-rose-300">{error}</div>}
    <div className="mt-2 flex flex-wrap items-center gap-2">
      <button className="os-primary" disabled={busy} onClick={() => void decide('approve')}><CheckCircle2 size={14}/> {edited ? 'Approve with my edits' : 'Approve'}</button>
      {!isDraft && <button className="os-action" disabled={busy} title={`Also run ${a.tool} again in this task without asking`} onClick={() => void decide('approve_rest')}><CheckCheck size={14}/> Approve for the rest of this task</button>}
      <button className="os-action" disabled={busy} onClick={() => void decide('reject')}><XCircle size={14}/> Reject</button>
      <input className="os-field min-w-40 flex-1 text-xs" placeholder={isDraft ? 'note for the agent (optional)' : 'note, or a question for the agent'} value={note} onChange={e => setNote(e.target.value)}/>
      {!isDraft && <button className="os-action" disabled={busy || !note.trim()} title="Do not run it yet: the agent answers your question first, then may ask again" onClick={() => void decide('clarify')}><HelpCircle size={14}/> Ask first</button>}
    </div>
  </div>
}
