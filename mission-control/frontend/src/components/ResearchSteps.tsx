// The live-answer research steps: searches, pages read, the local model's
// check and refined queries. Live while the answer is prepared, then a
// collapsed summary.
import { useState } from 'react'
import { Check, ChevronDown, ChevronRight, CloudSun, FileText, Globe, Loader2, Search, Sparkles, TriangleAlert, X } from 'lucide-react'

export type ResearchStep = { kind: string, text: string, t: number }

const ICON: Record<string, typeof Search> = {
  query: Sparkles, search: Search, read: FileText, found: Globe, check: Loader2, missing: TriangleAlert,
  done: Check, gave_up: X, error: TriangleAlert, weather: CloudSun,
}
const TONE: Record<string, string> = {
  done: 'text-emerald-300', gave_up: 'text-amber-300', error: 'text-amber-300', missing: 'text-amber-200',
}

export function summarize(steps: ResearchStep[]) {
  const searches = steps.filter(s => s.kind === 'search').length
  const reads = steps.filter(s => s.kind === 'read').length
  const end = [...steps].reverse().find(s => s.kind === 'done' || s.kind === 'gave_up')
  const parts = [`${searches} search${searches === 1 ? '' : 'es'}`]
  if (reads) parts.push(`${reads} page read${reads === 1 ? '' : 's'}`)
  return { text: parts.join(', '), ok: end ? end.kind === 'done' : null }
}

export default function ResearchSteps({ steps, live }: { steps: ResearchStep[], live?: boolean }) {
  const [open, setOpen] = useState(false)
  if (!steps.length) return null
  const sum = summarize(steps)
  const show = live || open
  return <div className="rounded-lg border border-cyan-900/60 bg-cyan-950/20 px-3 py-2 text-xs text-cyan-100">
    <button type="button" className="flex w-full items-center gap-2 text-left" onClick={() => setOpen(v => !v)} disabled={live}>
      {live ? <Loader2 size={13} className="animate-spin text-cyan-300"/> : <Globe size={13} className="text-cyan-300"/>}
      <span className="font-medium">{live ? 'Researching the web…' : 'Researched the web'}</span>
      <span className="text-cyan-300/80">{sum.text}</span>
      {!live && sum.ok === true && <span className="text-emerald-300">· found the answer</span>}
      {!live && sum.ok === false && <span className="text-amber-300">· answer not found</span>}
      {!live && <span className="ml-auto text-cyan-300/70">{open ? <ChevronDown size={13}/> : <ChevronRight size={13}/>}</span>}
    </button>
    {show && <ol className="mt-2 space-y-1">
      {steps.map((s, i) => {
        const Icon = ICON[s.kind] ?? Globe
        const spinning = live && i === steps.length - 1 && s.kind !== 'done' && s.kind !== 'gave_up'
        return <li key={i} className={`flex items-start gap-2 ${TONE[s.kind] ?? 'text-cyan-100/90'}`}>
          {spinning ? <Loader2 size={12} className="mt-0.5 shrink-0 animate-spin"/> : <Icon size={12} className="mt-0.5 shrink-0"/>}
          <span className="min-w-0 flex-1 break-words">{s.text}</span>
          <span className="shrink-0 tabular-nums text-cyan-300/50">{s.t.toFixed(1)} s</span>
        </li>
      })}
    </ol>}
  </div>
}
