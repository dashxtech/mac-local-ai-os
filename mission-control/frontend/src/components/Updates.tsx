// "Installed 1.2, Latest 1.3, Update": one line for everything the app downloads
// (AI programs, models, MCP servers, add-ons, node agents). Pages get the entries
// of their kind with useUpdates(['cli']) and show <UpdateLine/> where it belongs.
import { useCallback, useState } from 'react'
import { ArrowUpCircle, Check, RefreshCw, Undo2 } from 'lucide-react'
import { call, usePoll } from '../lib/api'
import { JobLine, since, type EngineJob } from './EngineInstaller'
import { More } from './More'

export type UpdateGroup = 'cli' | 'model' | 'ollama' | 'mcp' | 'addon' | 'node'
export type UpdateItem = {
  key: string, group: UpdateGroup, name: string, installed: string | null, latest: string | null, available: boolean,
  kind: string | null, blocked: string | null, previous: string | null, hint: string | null, published: number | null,
  size: number | null, checked_at: number | null, error: string | null, job: EngineJob | null,
  addon?: string | null, server?: string, node?: string, active?: boolean,
}
export type Updates = {
  items: UpdateItem[], error: string, checking: boolean, find: (key: string) => UpdateItem | undefined,
  update: (key: string) => Promise<void>, previous: (key: string) => Promise<void>, check: () => Promise<void>,
}

/** Entries of some kinds, polled fast while an update runs. onDone: an update has just ended. */
export function useUpdates(groups: UpdateGroup[], onDone?: () => void): Updates {
  const [items, setItems] = useState<UpdateItem[]>([])
  const [error, setError] = useState('')
  const [checking, setChecking] = useState(false)
  const list = groups.join(',')
  const busy = items.some(i => i.job?.state === 'running')
  const load = useCallback(async () => {
    const r = await call('/updates?' + list.split(',').map(g => `group=${g}`).join('&'))
    setItems(r.items)
    if (busy && !r.items.some((i: UpdateItem) => i.job?.state === 'running')) onDone?.()
  }, [list, busy, onDone])
  usePoll(load, busy ? 1500 : 30000, [busy])
  const post = async (path: string, body: object) => {
    setError('')
    try { await call('/updates/' + path, { method: 'POST', body: JSON.stringify(body) }) } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    try { await load() } catch { /* the next round shows it */ }
  }
  return {
    items, error, checking, find: key => items.find(i => i.key === key),
    update: key => post('update', { key }), previous: key => post('previous', { key }),
    check: async () => { setChecking(true); await post('check', { groups }); setChecking(false) },
  }
}

const size = (n: number) => n >= 1024 ** 3 ? `${(n / 1024 ** 3).toFixed(1)} GB` : `${Math.max(1, Math.round(n / 1024 ** 2))} MB`

export function CheckButton({ u }: { u: Updates }) {
  return <button className="os-action" disabled={u.checking} onClick={() => void u.check()}>
    <RefreshCw size={14} className={u.checking ? 'animate-spin' : ''}/> Check for updates</button>
}

/** Installed and latest version with Update and Go back. title: show the name too (lists). */
export function UpdateLine({ i, u, title }: { i?: UpdateItem, u: Updates, title?: boolean }) {
  if (!i) return null
  const busy = i.job?.state === 'running'
  // models have no version numbers, only checksums and a date
  const sums = i.group === 'model' || i.group === 'ollama'
  return <div className="text-xs">
    {title && <div className="mb-1 break-all text-sm font-medium text-slate-200">{i.name}
      {i.active && <span className="ml-2 text-xs font-normal text-emerald-300">active</span>}</div>}
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <span className="text-slate-400">Installed <b className={`text-slate-200 ${sums ? 'font-mono font-medium' : ''}`}>{i.installed ?? 'unknown'}</b>{i.kind ? ` (${i.kind})` : ''}</span>
      {i.latest && !(sums && !i.available) && <span className="text-slate-400">Latest <b className={`${sums ? 'font-mono font-medium' : ''} ${i.available ? 'text-amber-300' : 'text-slate-200'}`}>{i.latest}</b>
        {i.available && i.published ? `, published ${new Date(i.published * 1000).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })}` : ''}</span>}
      {i.latest && i.installed && !i.available && <span className="flex items-center gap-1 text-emerald-300"><Check size={12}/> Up to date</span>}
      {i.checked_at && <span className="text-slate-500">checked {since(i.checked_at)}</span>}
    </div>
    {i.error && <p className="mt-1 text-amber-300">Could not check for a new version: {i.error}</p>}
    {i.blocked && (i.available || !i.latest) && <p className="mt-1 text-slate-500">{i.blocked}</p>}
    {!busy && ((i.available && !i.blocked) || i.previous) && <div className="mt-2 flex flex-wrap items-center gap-2">
      {i.available && !i.blocked && <button className="os-primary" onClick={() => void u.update(i.key)}>
        <ArrowUpCircle size={14}/> {sums ? 'Update' : `Update to ${i.latest}`}{i.size ? ` (${size(i.size)})` : ''}</button>}
      {i.previous && <button className="os-action" onClick={() => void u.previous(i.key)}><Undo2 size={13}/> Go back to {i.previous}</button>}
    </div>}
    {!busy && i.available && !i.blocked && i.hint && <p className="mt-1 text-slate-500">{i.hint}</p>}
    <JobLine job={i.job}/>
  </div>
}

/** All entries as a list, the ones with an update first. */
export function UpdateList({ u, empty }: { u: Updates, empty: string }) {
  const rows = [...u.items].sort((a, b) => Number(b.available) - Number(a.available) || Number(!!b.active) - Number(!!a.active))
  return <div className="space-y-2">
    {u.error && <p className="text-xs text-rose-300">{u.error}</p>}
    {rows.length === 0 && <p className="text-xs text-slate-500">{empty}</p>}
    <More items={rows}>{i => <div key={i.key} className="rounded-lg border border-slate-700/50 p-3"><UpdateLine i={i} u={u} title/></div>}</More>
  </div>
}
