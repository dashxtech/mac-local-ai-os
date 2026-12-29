// "Check before sending": shows exactly what a cloud engine would read, with
// the masked parts marked. Asked for by Security > Secret masking (review
// setting) or when the local privacy check could not run.
import { useCallback, useRef, useState } from 'react'
import { EyeOff, ShieldAlert, ShieldCheck, X } from 'lucide-react'
import { call } from '../lib/api'

type Item = { placeholder: string, label: string, value: string }
type Review = {
  needed: boolean, cloud: boolean, active: boolean, provider: string | null, provider_name: string,
  text: string, total: number, by_category: Record<string, number>, items: Item[],
  smart: { ran: boolean, found?: number, error?: string } | null, blocked: string | null,
}
export type Verdict = 'send' | 'full' | 'cancel'
type Mode = 'default' | 'full' | 'off'

const NAMES: Record<string, string> = {
  secrets: 'secrets', network: 'device secrets', keys: 'private keys', ips: 'IPs', emails: 'emails', hosts: 'host names',
  terms: 'your words', finance: 'accounts & cards', ids: 'ID numbers', phones: 'phones', custom: 'your rules', people: 'people & addresses',
}
const PH = /(\[\[(?:SECRET|PRIVATE_KEY|IP|EMAIL|HOST|TERM|ACCOUNT|ID|PHONE|CUSTOM|NAME)_\d{1,5}\]\])/

export function usePrivacyReview() {
  const [state, setState] = useState<{ review: Review, mode: Mode } | null>(null)
  const resolver = useRef<((v: Verdict) => void) | null>(null)

  const check = useCallback(async (provider: string, text: string, mode: Mode): Promise<Verdict> => {
    let review: Review
    try {
      review = await call('/security/masking/review', { method: 'POST', body: JSON.stringify({ provider, text, mode }) })
    } catch {
      return 'send'    // the chat itself still masks and checks on the Mac
    }
    if (!review.needed) return 'send'
    return new Promise<Verdict>(resolve => {
      resolver.current = resolve
      setState({ review, mode })
    })
  }, [])

  const done = (v: Verdict) => {
    setState(null)
    resolver.current?.(v)
    resolver.current = null
  }

  const sheet = state ? <Sheet review={state.review} mode={state.mode} onDone={done} onFull={() => done('full')}/> : null
  return { sheet, check }
}

function Sheet({ review, mode, onDone, onFull }: { review: Review, mode: Mode, onDone: (v: Verdict) => void, onFull: () => void }) {
  const [show, setShow] = useState(false)
  const parts = review.text.split(PH)
  const values = Object.fromEntries(review.items.map(i => [i.placeholder, i.value]))
  return <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4" onClick={() => onDone('cancel')}>
    <div className="os-panel flex max-h-[85vh] w-full max-w-3xl flex-col p-5 text-sm" onClick={e => e.stopPropagation()}>
      <div className="mb-3 flex items-start gap-3">
        {review.blocked ? <ShieldAlert className="mt-0.5 text-rose-300" size={20}/> : <ShieldCheck className="mt-0.5 text-cyan-300" size={20}/>}
        <div className="flex-1">
          <h2 className="font-semibold">Check before sending to {review.provider_name || 'the cloud'}</h2>
          <p className="mt-0.5 text-xs text-slate-400">
            {!review.active ? 'Masking is off for this message: the cloud engine reads it exactly as written.'
              : review.total ? `${review.total} private item${review.total === 1 ? '' : 's'} will be replaced by placeholders. The answer comes back with the real values put in again on this Mac.`
                : 'Nothing private was found. This is what the cloud engine will read.'}
          </p>
        </div>
        <button className="text-slate-500 hover:text-white" onClick={() => onDone('cancel')}><X size={18}/></button>
      </div>
      {review.blocked && <div className="mb-3 rounded-lg border border-rose-800 bg-rose-950/30 p-3 text-xs text-rose-200">{review.blocked}</div>}
      {review.total > 0 && <div className="mb-2 flex flex-wrap gap-1.5 text-[11px]">
        {Object.entries(review.by_category).map(([k, n]) => <span key={k} className="rounded-full border border-cyan-800 bg-cyan-950/40 px-2 py-0.5 text-cyan-200">{n} {NAMES[k] ?? k}</span>)}
        {review.smart?.ran && <span className="rounded-full border border-violet-800 bg-violet-950/40 px-2 py-0.5 text-violet-200">local smart check: {review.smart.found} found</span>}
        <button className="ml-auto text-slate-400 underline-offset-2 hover:underline" onClick={() => setShow(!show)}>{show ? 'Hide' : 'Show'} real values</button>
      </div>}
      <pre className="min-h-24 flex-1 overflow-auto whitespace-pre-wrap rounded-lg border border-slate-800 bg-slate-950/60 p-3 font-mono text-xs text-slate-300">
        {parts.map((p, i) => PH.test(p)
          ? <mark key={i} title={values[p]} className="rounded bg-cyan-500/20 px-0.5 text-cyan-200">{show && values[p] ? `${p} = ${values[p]}` : p}</mark>
          : <span key={i}>{p}</span>)}
      </pre>
      <p className="mt-2 text-[11px] text-slate-500">Only this message is shown. Earlier messages of the chat are masked the same way. Pictures are sent as they are.</p>
      <div className="mt-4 flex flex-wrap items-center justify-end gap-2">
        <button className="os-action" onClick={() => onDone('cancel')}>Cancel</button>
        {mode !== 'full' && review.active && !review.blocked && <button className="os-action" onClick={onFull}><EyeOff size={14}/> Also hide IPs &amp; host names</button>}
        <button className="os-primary" disabled={!!review.blocked} onClick={() => onDone('send')}>Send {review.total ? 'masked' : ''}</button>
      </div>
    </div>
  </div>
}
