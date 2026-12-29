// Shows any JSON-like value (tool arguments, step outputs) as labelled,
// readable text instead of raw JSON.
import { useState } from 'react'
import { fmtNum, labelOf } from '../lib/humanize'

const LONG = 600

function Text({ value }: { value: string }) {
  const [open, setOpen] = useState(false)
  const long = value.length > LONG
  const shown = long && !open ? value.slice(0, LONG) + '…' : value
  const multi = value.includes('\n')
  return <span className={multi ? 'block whitespace-pre-wrap break-words' : 'break-words'}>
    {/^https?:\/\//.test(value) && !multi
      ? <a href={value} target="_blank" rel="noreferrer noopener" className="text-cyan-300 hover:underline">{shown}</a>
      : shown}
    {long && <button type="button" className="ml-1 text-cyan-300 hover:underline" onClick={() => setOpen(!open)}>
      {open ? 'show less' : 'show all'}</button>}
  </span>
}

export function Readable({ value, depth = 0 }: { value: unknown, depth?: number }) {
  if (value === null || value === undefined || value === '') return <span className="text-slate-500">empty</span>
  if (typeof value === 'boolean') return <span>{value ? 'yes' : 'no'}</span>
  if (typeof value === 'number') return <span>{fmtNum(value, 4)}</span>
  if (typeof value === 'string') return <Text value={value}/>
  if (Array.isArray(value)) {
    if (!value.length) return <span className="text-slate-500">none</span>
    if (value.every(v => typeof v !== 'object' || v === null)) return <span>{value.map(v => String(v)).join(', ')}</span>
    return <ol className="list-decimal space-y-1 pl-4">
      {value.slice(0, 50).map((v, i) => <li key={i}><Readable value={v} depth={depth + 1}/></li>)}
      {value.length > 50 && <li className="list-none text-slate-500">…and {value.length - 50} more</li>}
    </ol>
  }
  if (typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>)
    if (!entries.length) return <span className="text-slate-500">nothing</span>
    if (depth > 3) return <span className="text-slate-500">{entries.length} fields</span>
    return <dl className={`grid grid-cols-[max-content_minmax(0,1fr)] gap-x-3 gap-y-1 ${depth ? 'border-l border-slate-800 pl-2' : ''}`}>
      {entries.map(([k, v]) => <div key={k} className="contents">
        <dt className="text-slate-500">{labelOf(k)}</dt>
        <dd className="min-w-0 text-slate-200"><Readable value={v} depth={depth + 1}/></dd>
      </div>)}
    </dl>
  }
  return <span>{String(value)}</span>
}
