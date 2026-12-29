// Settings changes asked for in a chat ("turn off learning", "wyłącz banery"):
// a card with old -> new values that waits for your OK, plus the history with Undo.
import { useCallback, useState } from 'react'
import { ArrowRight, Check, History, RotateCcw, Settings2, TriangleAlert, X } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ErrorLine, Pill, Section } from './ui'
import { More } from './More'

export type Change = { key: string, label: string, group: string, old: unknown, new: unknown, show_old: unknown, show_new: unknown, careful: boolean }
export type Entry = { id: string, status: 'pending' | 'applied' | 'rejected' | 'undone' | 'failed', created_at: string, source: string, request: string, changes: Change[], error?: string, skipped?: string[] }

// Same words the backend looks for; only these messages are checked (by the local model).
const INTENT = /\b(turn\s+(on|off)|switch\s+(on|off|to)|enable|disable|set|change|use|make|stop|start|mute|unmute|włącz|wlacz|wyłącz|wylacz|ustaw|zmień|zmien|przełącz|przelacz|przestaw|użyj|uzyj|niech|zatrzymaj)/i

function show(v: unknown) {
  if (v === true) return 'on'
  if (v === false) return 'off'
  if (v === null || v === undefined || v === '') return '—'
  return String(v)
}

export function useConfigChange() {
  const [cards, setCards] = useState<Entry[]>([])
  const detect = useCallback(async (text: string, source: 'hub' | 'ask'): Promise<boolean> => {
    const t = text.trim()
    if (t.length < 3 || t.length > 600 || !INTENT.test(t) || t.includes('\n\n') || t.includes('<image')) return false
    try {
      const r = await call('/configurator/detect', { method: 'POST', body: JSON.stringify({ text: t, source }) })
      if (!r.proposal) return false
      setCards(c => [r.proposal, ...c.filter(x => x.id !== r.proposal.id)])
      return true
    } catch {
      return false
    }
  }, [])
  const view = cards.length ? <div className="space-y-2">
    {cards.map(e => <ConfigCard key={`${e.id}-${e.status}`} entry={e} onClose={() => setCards(c => c.filter(x => x.id !== e.id))}/>)}
  </div> : null
  return { detect, view, ids: cards.map(c => c.id) }
}

export function ConfigCard({ entry, onClose, compact }: { entry: Entry, onClose?: () => void, compact?: boolean }) {
  const [e, setE] = useState(entry)
  const { error, run } = useError()
  const act = (what: 'apply' | 'reject' | 'undo') => run(async () => setE(await call(`/configurator/${e.id}/${what}`, { method: 'POST' })))
  const careful = e.changes.some(c => c.careful)
  return <div className={`rounded-xl border p-4 text-sm ${e.status === 'pending' ? 'border-indigo-700/70 bg-indigo-950/20' : 'border-slate-800 bg-slate-950/40'}`}>
    <div className="mb-2 flex items-start gap-2">
      <Settings2 size={16} className="mt-0.5 text-indigo-300"/>
      <div className="flex-1">
        <div className="font-medium">{e.status === 'pending' ? 'Change these settings?' : e.status === 'applied' ? 'Settings changed' : e.status === 'undone' ? 'Change undone' : e.status === 'rejected' ? 'Change not made' : 'Change failed'}</div>
        {!compact && e.request && <div className="mt-0.5 text-xs text-slate-500">You asked{e.source === 'telegram' ? ' on Telegram' : e.source === 'discord' ? ' on Discord' : ''}: “{e.request}”</div>}
      </div>
      {onClose && e.status !== 'pending' && <button className="text-slate-500 hover:text-white" onClick={onClose}><X size={15}/></button>}
    </div>
    <div className="space-y-1">
      {e.changes.map(c => <div key={c.key} className="flex flex-wrap items-center gap-2 rounded-lg bg-black/20 px-3 py-1.5 text-xs">
        <span className="min-w-0 flex-1 text-slate-200">{c.label}</span>
        <span className="text-slate-400">{show(c.show_old)}</span><ArrowRight size={12} className="text-slate-500"/>
        <span className={c.careful ? 'font-medium text-amber-300' : 'font-medium text-cyan-200'}>{show(c.show_new)}</span>
        {c.careful && <Pill tone="warn"><TriangleAlert size={10}/> less private / may cost</Pill>}
      </div>)}
    </div>
    {e.status === 'failed' && <p className="mt-2 text-xs text-rose-300">{e.error} Nothing was changed.</p>}
    {e.status === 'undone' && !!e.skipped?.length && <p className="mt-2 text-xs text-amber-300">Left as is because they were changed again later: {e.skipped.join(', ')}</p>}
    <ErrorLine error={error}/>
    <div className="mt-3 flex flex-wrap items-center gap-2">
      {e.status === 'pending' && <>
        <button className={careful ? 'os-action border-amber-700 text-amber-200' : 'os-primary'} onClick={() => act('apply')}><Check size={14}/> Apply</button>
        <button className="os-action" onClick={() => act('reject')}><X size={14}/> No, keep as is</button>
        <span className="text-xs text-slate-500">Nothing changes until you apply. You can undo it later.</span>
      </>}
      {e.status === 'applied' && <button className="os-action" onClick={() => act('undo')}><RotateCcw size={14}/> Undo</button>}
    </div>
  </div>
}

/** Pending changes from anywhere (Telegram too), shown in the Hub. */
export function PendingConfigChanges({ skip = [] }: { skip?: string[] }) {
  const [items, setItems] = useState<Entry[]>([])
  usePoll(async () => { try { setItems((await call('/configurator')).pending ?? []) } catch { /* not admin or offline */ } }, 15000)
  const shown = items.filter(e => !skip.includes(e.id))
  if (!shown.length) return null
  return <div className="space-y-2">{shown.map(e => <ConfigCard key={`${e.id}-${e.status}`} entry={e}/>)}</div>
}

export function ConfigHistory() {
  const [items, setItems] = useState<Entry[] | null>(null)
  const { error, run } = useError()
  usePoll(() => run(async () => setItems((await call('/configurator')).history)), 20000)
  return <Section icon={<History size={16} className="text-cyan-300"/>} title="Changes made from chat"
    subtitle={<>Ask in Hub, Ask AI, Telegram or Discord, e.g. “turn off learning in memory” or “use Codex for the Supervisor”. The local model prepares the change and nothing happens until you apply it. Users, passwords, LAN and remote access, the vault and connections can never be changed this way.</>}>
    <ErrorLine error={error}/>
    {items && !items.length && <p className="text-sm text-slate-500">No changes yet.</p>}
    <div className="space-y-2"><More items={items ?? []}>{e => <div key={`${e.id}-${e.status}`}>
      <div className="mb-1 text-[11px] text-slate-500">{new Date(e.created_at).toLocaleString()} · {e.source}</div>
      <ConfigCard entry={e} compact={false}/>
    </div>}</More></div>
  </Section>
}
