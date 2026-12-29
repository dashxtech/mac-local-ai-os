// Shared building blocks for the newer pages (same look as Infra / Audit log).
import { useState } from 'react'
import type { ReactNode } from 'react'
import { AlertTriangle } from 'lucide-react'

export function ErrorLine({ error }: { error: string }) {
  return error
    ? <div className="flex items-start gap-2 rounded-lg border border-rose-800 bg-rose-950/30 p-2 text-sm text-rose-300">
      <AlertTriangle size={15} className="mt-0.5 shrink-0"/>{error}</div>
    : null
}

export function Section({ icon, title, subtitle, right, children }: {
  icon: ReactNode, title: string, subtitle?: ReactNode, right?: ReactNode, children: ReactNode,
}) {
  return <section className="os-panel p-4 text-sm sm:p-5">
    <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 className="flex items-center gap-2 font-semibold">{icon} {title}</h2>
        {subtitle && <p className="mt-1 max-w-3xl text-xs text-slate-400">{subtitle}</p>}
      </div>
      {right}
    </div>
    {children}
  </section>
}

export function Stat({ label, value, hint, tone, icon }: {
  label: string, value: ReactNode, hint?: ReactNode, tone?: 'ok' | 'warn' | 'bad' | 'info', icon?: ReactNode,
}) {
  const color = tone === 'ok' ? 'text-emerald-300' : tone === 'warn' ? 'text-amber-300' : tone === 'bad' ? 'text-rose-300' : tone === 'info' ? 'text-cyan-300' : 'text-slate-100'
  return <div className="os-stat rounded-xl border border-slate-800 bg-slate-950/40 p-3">
    <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wide text-slate-500">{icon}{label}</div>
    <div className={`mt-1 text-xl font-semibold ${color}`}>{value}</div>
    {hint && <div className="mt-0.5 text-xs text-slate-500">{hint}</div>}
  </div>
}

export function Pill({ tone, children, title }: { tone: 'ok' | 'warn' | 'bad' | 'off' | 'info' | 'violet', children: ReactNode, title?: string }) {
  const c = {
    ok: 'border-emerald-800 bg-emerald-950/40 text-emerald-300',
    warn: 'border-amber-800 bg-amber-950/40 text-amber-300',
    bad: 'border-rose-800 bg-rose-950/40 text-rose-300',
    off: 'border-slate-700 bg-slate-900 text-slate-400',
    info: 'border-cyan-800 bg-cyan-950/40 text-cyan-300',
    violet: 'border-violet-800 bg-violet-950/40 text-violet-300',
  }[tone]
  return <span title={title} className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-[11px] ${c}`}>{children}</span>
}

export function Toggle({ on, onChange, disabled, label }: { on: boolean, onChange: (v: boolean) => void, disabled?: boolean, label?: string }) {
  return <button type="button" disabled={disabled} onClick={() => onChange(!on)} title={label}
    className={`relative h-5 w-9 shrink-0 rounded-full transition disabled:opacity-40 ${on ? 'bg-cyan-500' : 'bg-slate-700'}`}>
    <span className={`absolute top-0.5 h-4 w-4 rounded-full bg-white transition ${on ? 'left-[18px]' : 'left-0.5'}`}/>
  </button>
}

/** Two-step button: first click asks, second click does it. No browser dialogs. */
export function ConfirmButton({ onConfirm, children, question, danger, disabled }: {
  onConfirm: () => void, children: ReactNode, question: string, danger?: boolean, disabled?: boolean,
}) {
  const [asking, setAsking] = useState(false)
  if (!asking) return <button className="os-action" disabled={disabled} onClick={() => setAsking(true)}>{children}</button>
  return <span className={`inline-flex items-center gap-2 rounded-lg border px-2 py-1 text-xs ${danger ? 'border-rose-800 bg-rose-950/30 text-rose-200' : 'border-amber-800 bg-amber-950/30 text-amber-200'}`}>
    {question}
    <button className="rounded bg-white/10 px-2 py-0.5 hover:bg-white/20" onClick={() => { setAsking(false); onConfirm() }}>Yes</button>
    <button className="rounded px-1 py-0.5 text-slate-400 hover:text-white" onClick={() => setAsking(false)}>Cancel</button>
  </span>
}

export function Meter({ value, tone }: { value: number, tone?: 'ok' | 'warn' | 'bad' }) {
  const t = tone ?? (value >= 1 ? 'bad' : value >= 0.8 ? 'warn' : 'ok')
  const c = t === 'bad' ? 'bg-rose-500' : t === 'warn' ? 'bg-amber-400' : 'bg-cyan-400'
  return <div className="h-2 w-full overflow-hidden rounded-full bg-slate-800">
    <div className={`h-full rounded-full ${c}`} style={{ width: `${Math.min(100, Math.max(0, value * 100))}%` }}/>
  </div>
}

export function Segmented<T extends string | number>({ value, options, onChange }: {
  value: T, options: { value: T, label: string }[], onChange: (v: T) => void,
}) {
  return <div className="flex flex-wrap gap-1">{options.map(o => <button key={String(o.value)} onClick={() => onChange(o.value)}
    className={`rounded-lg px-2.5 py-1 text-xs ${o.value === value ? 'bg-cyan-500/20 text-cyan-200 ring-1 ring-cyan-600' : 'text-slate-400 hover:bg-slate-800'}`}>{o.label}</button>)}</div>
}
