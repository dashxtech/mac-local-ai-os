// 172: "which engine got the ask and why" - the ask on the left, every engine
// with its fit score on the right, curved links, the pick highlighted.
import { Cpu, Lock, MessageSquareText, Sparkles, Terminal, Code2, Cloud } from 'lucide-react'
import type { ReactNode } from 'react'
import { PHONE, useMedia } from '../lib/useMedia'

export type Candidate = {
  id: string, name: string, fit: number, eligible: boolean, note: string,
  family?: string, chosen?: boolean, available?: boolean,
}
export type RouteResult = {
  category: string, category_label: string, signals: string[], sensitive: string[],
  candidates: Candidate[], chosen: string | null, chosen_name: string | null,
  reason: string, rule: string | null, mode: 'chat' | 'quick' | 'agent', mode_reasons: string[], agent?: string | null,
}

export function engineIcon(id: string, family?: string, size = 15): ReactNode {
  if (id === 'splash' || family === 'local') return <Cpu size={size} className="text-emerald-300"/>
  if (id === 'claude_code') return <Sparkles size={size} className="text-orange-300"/>
  if (id === 'codex') return <Terminal size={size} className="text-teal-300"/>
  if (/gemini/i.test(id)) return <Sparkles size={size} className="text-sky-300"/>
  if (family === 'cloud') return <Cloud size={size} className="text-sky-300"/>
  return <Code2 size={size} className="text-slate-300"/>
}

const ROW = 50
const GAP = 8

export function RouteMap({ ask, candidates, chosen, reason, category, live, max = 5 }: {
  ask: string, candidates: Candidate[], chosen: string | null, reason?: string,
  category?: string, live?: boolean, max?: number,
}) {
  const rows = [...candidates]
    .sort((a, b) => Number(b.id === chosen) - Number(a.id === chosen) || Number(b.eligible) - Number(a.eligible) || b.fit - a.fit)
    .slice(0, max)
  const height = Math.max(rows.length * (ROW + GAP) - GAP, 120)
  const mid = height / 2
  const phone = useMedia(PHONE)        // a phone stacks the ask above the engines, no lines
  return <div>
    <div className={`grid items-center ${phone ? 'gap-3' : 'gap-0'}`}
      style={{ gridTemplateColumns: phone ? 'minmax(0, 1fr)' : 'minmax(180px, 320px) 90px minmax(0, 1fr)' }}>
      <div className="os-node p-3" style={{ minHeight: 92 }}>
        <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-indigo-300">
          <MessageSquareText size={13}/> Your ask
        </div>
        <p className="mt-1.5 max-h-80 overflow-y-auto whitespace-pre-wrap break-words text-xs text-slate-300">{ask.replace(/<image\b[^>]*\/>/g, '[picture]').trim()}</p>
        {category && <div className="mt-2 text-[10.5px] text-slate-500">Type: {category}</div>}
      </div>
      {!phone && <svg width="90" height={height} className="overflow-visible" aria-hidden>
        <defs>
          <linearGradient id="route-g" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="90" y2="0">
            <stop offset="0" stopColor="#3b82f6"/><stop offset="1" stopColor="#8b5cf6"/>
          </linearGradient>
        </defs>
        {rows.map((c, i) => {
          const y = i * (ROW + GAP) + ROW / 2
          const on = c.id === chosen
          return <path key={c.id} d={`M0 ${mid} C 45 ${mid}, 45 ${y}, 90 ${y}`} fill="none"
            stroke={on ? 'url(#route-g)' : 'var(--color-slate-700)'} strokeWidth={on ? 2.4 : 1.2}
            className={on && live ? 'os-flow' : ''} opacity={c.eligible || on ? 1 : 0.5}/>
        })}
      </svg>}
      <div className="space-y-2" style={{ minHeight: height }}>
        {rows.map(c => {
          const on = c.id === chosen
          return <div key={c.id} title={c.note}
            className={`os-node flex items-center gap-3 px-3 ${on ? 'os-node-chosen' : ''} ${!c.eligible && !on ? 'opacity-55' : ''}`}
            style={{ height: ROW }}>
            <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-slate-800/70">{engineIcon(c.id, c.family)}</span>
            <div className="min-w-0 flex-1">
              <div className={`truncate text-xs font-medium ${on ? 'text-white' : 'text-slate-200'}`}>{c.name}</div>
              <div className="flex items-center gap-1 truncate text-[10.5px] text-slate-500">
                {!c.eligible && /private/.test(c.note) && <Lock size={10}/>}
                {on ? 'Picked' : c.note}
              </div>
            </div>
            <div className="text-right">
              <div className="text-[9.5px] uppercase tracking-wide text-slate-500">Fit</div>
              <div className={`text-sm font-semibold tabular-nums ${on ? 'text-indigo-200' : c.eligible ? 'text-slate-300' : 'text-slate-600'}`}
                title={c.eligible || on ? undefined : `Would fit ${c.fit}, but ${c.note}`}>{c.eligible || on ? c.fit : '—'}</div>
            </div>
          </div>
        })}
      </div>
    </div>
    {reason && chosen && <div className="mt-3 flex flex-wrap items-center gap-2 rounded-lg border border-slate-800 bg-slate-950/40 px-3 py-2 text-xs">
      <span className="font-semibold text-indigo-300">Routed to {rows.find(r => r.id === chosen)?.name ?? chosen}</span>
      <span className="text-slate-400">because {plainReason(reason).replace(/\.+$/, "")}.</span>
    </div>}
  </div>
}

/** Router reasons are short machine-ish phrases; make them read well. */
export function plainReason(reason: string) {
  return reason
    .replace(/^default: local model$/, 'local first: it runs on your Mac, private and free')
    .replace(/^sensitive data stays local: /, 'private data must stay on your Mac (found: ')
    .replace(/^(private data must stay on your Mac \(found: .*)$/, '$1)')
    .replace(/^large code task$/, 'it is a large code task')
    .replace(/^local model unavailable$/, 'the local model is not running')
    .replace(/^Splash unavailable, other local model$/, 'Splash is down, so another local model takes it')
    .replace(/^your rule: /, 'of your rule ')
}
