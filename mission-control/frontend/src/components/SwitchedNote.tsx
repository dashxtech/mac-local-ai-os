// Shown on a chat answer when the chosen engine ran out of its plan limit (or had a
// subscription / sign-in problem) and a backup model answered instead.
export type Switched = {
  from: string, to: string, provider: string, model?: string | null,
  problem: 'limit' | 'subscription' | null, skipped?: boolean, until?: number, failed?: string[],
}

const WHY = { limit: 'hit its usage limit', subscription: 'has a subscription or sign-in problem' }

export function switchedText(s: Switched) {
  const why = s.problem ? WHY[s.problem] : 'did not answer'
  if (s.skipped) {
    const at = s.until ? new Date(s.until * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : null
    return `${s.from} ${why} a moment ago, so ${s.to} answered.${at ? ` ${s.from.split(' / ')[0]} is tried again after ${at}.` : ''}`
  }
  return `${s.from} ${why}, so ${s.to} took over and answered.`
}

export function SwitchedNote({ s, compact = false }: { s: Switched, compact?: boolean }) {
  return <div className={`${compact ? 'text-[11px]' : 'text-xs'} text-amber-300`} title={(s.failed ?? []).join('\n') || undefined}>
    {switchedText(s)}
  </div>
}
