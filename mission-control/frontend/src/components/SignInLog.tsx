// Settings > Network access: who signed in (DashX, Tailscale, LAN, this Mac),
// from where and for how long; failed sign-ins and locked accounts.
import { useState } from 'react'
import { Ban, History, KeyRound, LockOpen, ShieldAlert, ShieldCheck, Users } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ConfirmButton, ErrorLine, Pill, Section } from './ui'
import { More } from './More'

type Session = {
  id: string, user: string, via: string, host: string, ip: string, agent: string,
  dashx_user: string | null, dashx_mfa: boolean | null,
  login_at: string, last_seen: string | null, ended_at: string | null, end_reason: string | null,
  active: boolean, duration_s: number, idle_s: number | null, current?: boolean,
}
type Failure = { user: string, at: string, reason: string, via: string, ip: string, dashx_user: string | null }
type Log = {
  active: Session[], history: Session[], failures: Failure[],
  locked: { user: string, until: string, minutes_left: number }[],
  retention_days: number, max_fails: number, lock_minutes: number,
}

function dur(s: number) {
  if (s < 60) return `${s} s`
  const m = Math.round(s / 60)
  if (m < 60) return `${m} min`
  const h = Math.floor(m / 60)
  return h < 48 ? `${h} h ${m % 60} min` : `${Math.round(h / 24)} days`
}

function when(iso: string | null) {
  if (!iso) return ''
  const d = new Date(iso)
  return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}

function browser(agent: string) {
  if (!agent) return 'Unknown browser'
  const b = /Edg\//.test(agent) ? 'Edge' : /Chrome\//.test(agent) ? 'Chrome' : /Firefox\//.test(agent) ? 'Firefox' : /Safari\//.test(agent) ? 'Safari' : 'Browser'
  const os = /iPhone|iPad/.test(agent) ? 'iOS' : /Android/.test(agent) ? 'Android' : /Mac OS X|Macintosh/.test(agent) ? 'macOS' : /Windows/.test(agent) ? 'Windows' : /Linux/.test(agent) ? 'Linux' : ''
  return os ? `${b} on ${os}` : b
}

function Who({ s }: { s: { user: string, dashx_user: string | null, dashx_mfa?: boolean | null } }) {
  return <span className="font-medium text-slate-100">{s.user}
    {s.dashx_user && <span className="ml-1.5 font-normal text-slate-400">as {s.dashx_user} in DashX</span>}
    {s.dashx_mfa === true && <span className="ml-1.5 inline-flex items-center gap-0.5 text-[11px] font-normal text-emerald-300"><ShieldCheck size={11}/> MFA</span>}
    {s.dashx_mfa === false && <span className="ml-1.5 text-[11px] font-normal text-amber-300">no MFA</span>}
  </span>
}

const VIA_TONE: Record<string, 'violet' | 'info' | 'ok' | 'off'> = { DashX: 'violet', Tailscale: 'info', LAN: 'ok', 'This Mac': 'off' }

export function SignInLog() {
  const [log, setLog] = useState<Log | null>(null)
  const { error, run } = useError()
  usePoll(() => run(async () => setLog(await call('/security/sign-ins'))), 15000)
  const act = (path: string, body?: unknown) => run(async () => {
    setLog(await call(path, { method: 'POST', body: body ? JSON.stringify(body) : undefined }))
  })

  return <Section icon={<Users size={16} className="text-cyan-300"/>} title="Sign-ins"
    subtitle={log ? `Who signed in, from where and for how long. Kept for ${log.retention_days} days. After ${log.max_fails} wrong passwords an account is locked for ${log.lock_minutes} minutes.` : undefined}>
    <ErrorLine error={error}/>
    {log && <div className="space-y-5">
      {log.locked.length > 0 && <div className="space-y-2">
        {log.locked.map(l => <div key={l.user} className="flex flex-wrap items-center gap-3 rounded-lg border border-amber-800/70 bg-amber-950/20 px-3 py-2 text-xs text-amber-200">
          <ShieldAlert size={14}/><span>Account <b>{l.user}</b> is locked for {l.minutes_left} more min after too many wrong passwords.</span>
          <button className="os-action ml-auto" onClick={() => act('/security/sign-ins/unlock', { user: l.user })}><LockOpen size={13}/> Unlock now</button>
        </div>)}
      </div>}

      <div>
        <div className="mb-2 flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-slate-400">
          <span className="h-2 w-2 rounded-full bg-emerald-400"/> Active now <span className="font-normal normal-case text-slate-500">({log.active.length})</span>
        </div>
        {log.active.length === 0 ? <p className="text-xs text-slate-500">Nobody is signed in with a password right now.</p>
          : <div className="divide-y divide-slate-800 rounded-xl border border-slate-800">
            <More items={log.active}>{s => <div key={s.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-3 py-2.5 text-xs">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2"><Who s={s}/><Pill tone={VIA_TONE[s.via] ?? 'info'}>{s.via}</Pill>
                  {s.current && <Pill tone="ok">This session</Pill>}</div>
                <div className="mt-0.5 text-slate-400">{s.ip || 'unknown address'} · {browser(s.agent)}{s.host ? ` · ${s.host}` : ''}</div>
              </div>
              <div className="text-right text-slate-400">
                <div>Signed in {when(s.login_at)} · {dur(s.duration_s)}</div>
                <div className="text-slate-500">{s.idle_s !== null && s.idle_s < 90 ? 'Active just now' : `Last activity ${when(s.last_seen)}`}</div>
              </div>
              <ConfirmButton danger question={s.current ? 'Sign yourself out?' : `Sign ${s.user} out?`} onConfirm={() => act(`/security/sign-ins/${s.id}/end`)}>
                <Ban size={13}/> Sign out this session
              </ConfirmButton>
            </div>}</More>
          </div>}
      </div>

      <div>
        <div className="mb-2 flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-slate-400"><History size={13}/> Earlier sessions</div>
        {log.history.length === 0 ? <p className="text-xs text-slate-500">No ended sessions yet.</p>
          : <table className="w-full text-left text-xs">
            <thead className="text-slate-500"><tr><th className="py-1 font-normal">User</th><th className="font-normal">Way in</th><th className="font-normal">Address</th><th className="font-normal">Signed in</th><th className="font-normal">Length</th><th className="font-normal">Ended</th></tr></thead>
            <tbody className="divide-y divide-slate-800/70 text-slate-300">
              <More as="tr" items={log.history}>{s => <tr key={s.id}>
                <td className="py-1.5 pr-2"><Who s={s}/></td><td>{s.via}</td><td title={browser(s.agent)}>{s.ip}</td>
                <td>{when(s.login_at)}</td><td>{dur(s.duration_s)}</td>
                <td className="text-slate-400">{when(s.ended_at)} · {s.end_reason}</td>
              </tr>}</More>
            </tbody>
          </table>}
      </div>

      <div>
        <div className="mb-2 flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-slate-400"><KeyRound size={13}/> Failed sign-ins</div>
        {log.failures.length === 0 ? <p className="text-xs text-slate-500">None.</p>
          : <ul className="space-y-1 text-xs">
            <More as="li" items={log.failures}>{(f, i) => <li key={i} className="flex flex-wrap gap-x-3 text-slate-300">
              <span className="w-32 shrink-0 text-slate-500">{when(f.at)}</span>
              <span className="font-medium">{f.user}</span>
              <span className={f.reason === 'account locked' ? 'text-amber-300' : 'text-rose-300'}>{f.reason}</span>
              <span className="text-slate-400">{f.via} · {f.ip}{f.dashx_user ? ` · ${f.dashx_user} in DashX` : ''}</span>
            </li>}</More>
          </ul>}
      </div>
    </div>}
  </Section>
}
