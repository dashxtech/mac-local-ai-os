// One rule for every long list in the app: show the first few entries, the rest
// behind "Show more". Use it instead of {items.map(...)}:
//   <More items={rows}>{r => <li key={r.id}>…</li>}</More>
// Search and filters must run on the full list before it gets here.
import { useState } from 'react'
import type { ReactNode } from 'react'
import { ChevronDown, ChevronUp } from 'lucide-react'
import { FIRST, STEP } from '../lib/more'

/** The buttons alone, for lists that slice by themselves (e.g. grouped by day). */
export function MoreButtons({ total, shown, first = FIRST, onChange }: {
  total: number, shown: number, first?: number, onChange: (n: number) => void,
}) {
  const left = total - shown
  if (left <= 0 && (shown <= first || total <= first)) return null
  const link = 'inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-cyan-300 hover:bg-slate-500/10 hover:text-cyan-200'
  return <div className="flex flex-wrap items-center justify-center gap-2 py-1.5">
    {left > 0 && <button type="button" className={link} onClick={() => onChange(shown + STEP)}>
      <ChevronDown size={13}/> Show more <span className="text-slate-500">({left})</span></button>}
    {left > STEP && <button type="button" className={link} onClick={() => onChange(Infinity)}>Show all {total}</button>}
    {shown > first && <button type="button" className={link} onClick={() => onChange(first)}><ChevronUp size={13}/> Show less</button>}
  </div>
}

export function More<T>({ items, children, first = FIRST, as = 'div', tail }: {
  items: readonly T[], children: (item: T, index: number) => ReactNode,
  /** How many to show at first. Card grids use a number that fills whole rows. */
  first?: number,
  /** Element that holds the buttons, so the list stays valid HTML. */
  as?: 'div' | 'li' | 'tr',
  /** New entries are added at the end by the user: open the list so they see them. */
  tail?: boolean,
}) {
  const [limit, setLimit] = useState(first)
  const [count, setCount] = useState(items.length)
  if (items.length !== count) {
    setCount(items.length)
    if (tail && count > 0 && items.length > count) setLimit(Infinity)
  }
  const max = Math.max(limit, first)
  const shown = Math.min(items.length, max)
  const buttons = items.length > first
    ? <MoreButtons total={items.length} shown={shown} first={first} onChange={setLimit}/> : null
  return <>
    {items.slice(0, shown).map(children)}
    {buttons && (as === 'tr' ? <tr><td colSpan={99}>{buttons}</td></tr>
      : as === 'li' ? <li className="col-span-full list-none">{buttons}</li>
        : <div className="col-span-full">{buttons}</div>)}
  </>
}
