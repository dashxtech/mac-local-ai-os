// Telegram: talk to Mac Local AI OS from your phone through your own bot.
// Token from @BotFather (kept in the Keychain), a one-time pairing link adds
// you to the allowlist, strangers only show up under "Asked for access".
import { useCallback, useState } from 'react'
import { Bell, Check, Copy, ExternalLink, KeyRound, Link2, Send, ShieldCheck, Trash2, UserPlus, X } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ConfirmButton, ErrorLine, Pill, Section, Toggle } from './ui'
import { More } from './More'

type TgUser = { id: number, name: string, username?: string | null, added_at?: string, engine?: string | null }
type TgRequest = { id: number, name: string, username?: string | null, at: string, text?: string }
type TgView = {
  configured: boolean, enabled: boolean, bot: { id: number, username: string, name: string } | null,
  engine: string, masking: string, notify: boolean, allowed: TgUser[], requests: TgRequest[],
  pairing: { link: string, code: string, expires_in: number } | null,
  state: { running: boolean, last_ok: string | null, last_error: string | null, handled: number },
}
type Engine = { id: string, name: string, available: boolean }

export function TelegramIcon({ size = 18 }: { size?: number }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="currentColor" aria-hidden>
    <path d="M21.9 4.3 18.6 20c-.2 1.1-.9 1.4-1.8.9l-5-3.7-2.4 2.3c-.3.3-.5.5-1 .5l.4-5.1 9.3-8.4c.4-.4-.1-.6-.6-.2L6 13.5 1.1 12c-1.1-.3-1.1-1.1.2-1.6L20.5 3c.9-.3 1.7.2 1.4 1.3Z"/>
  </svg>
}

export function TelegramCard() {
  const [v, setV] = useState<TgView | null>(null)
  const [engines, setEngines] = useState<Engine[]>([])
  const [token, setToken] = useState('')
  const [busy, setBusy] = useState('')
  const [copied, setCopied] = useState(false)
  const [note, setNote] = useState('')
  const { error, run, setError } = useError()

  const load = useCallback(() => run(async () => {
    const [t, r] = await Promise.all([call('/telegram'), call('/router/settings').catch(() => ({ engines: [] }))])
    setV(t); setEngines((r.engines ?? []) as Engine[])
  }), [run])
  usePoll(load, v?.pairing ? 3000 : 15000, [v?.pairing ? 1 : 0])

  const act = async (key: string, fn: () => Promise<TgView | void>) => {
    setBusy(key); setError(''); setNote('')
    try { const r = await fn(); if (r) setV(r) } catch (e) { setError(e instanceof Error ? e.message : String(e)) } finally { setBusy('') }
  }
  const put = (body: Record<string, unknown>) => act('settings', () => call('/telegram/settings', { method: 'PUT', body: JSON.stringify(body) }))

  if (!v) return null
  const ok = v.state.running && !v.state.last_error

  return <Section icon={<span className="text-sky-300"><TelegramIcon size={16}/></span>} title="Telegram"
    subtitle="Talk to Mac Local AI OS from your phone: chat with your engines, give the Supervisor a task, get notifications. Only people you allow get answers."
    right={v.configured && <div className="flex items-center gap-2">
      {v.enabled ? <Pill tone={ok ? 'ok' : v.state.last_error ? 'bad' : 'info'}>{ok ? 'Listening' : v.state.last_error ? 'Problem' : 'Starting…'}</Pill> : <Pill tone="off">Off</Pill>}
      <Toggle on={v.enabled} onChange={on => void put({ enabled: on })} label="Switch the Telegram bot on or off"/>
    </div>}>
    <div className="space-y-4">
      <ErrorLine error={error}/>
      {v.state.last_error && v.enabled && <p className="text-xs text-rose-300">Telegram: {v.state.last_error}</p>}

      {!v.configured ? <div className="grid gap-4 lg:grid-cols-2">
        <ol className="list-decimal space-y-1.5 pl-5 text-xs leading-relaxed text-slate-300">
          <li>In Telegram open <a className="text-sky-300 hover:underline" href="https://t.me/BotFather" target="_blank" rel="noreferrer">@BotFather</a> and send <code>/newbot</code>.</li>
          <li>Pick a name and a user name ending in “bot”.</li>
          <li>Copy the token it gives you (it looks like <code>123456789:AA…</code>) and paste it here.</li>
          <li>Then press “Add my Telegram” and open the link on your phone.</li>
        </ol>
        <div className="space-y-2">
          <label className="text-xs text-slate-400">Bot token</label>
          <div className="flex gap-2">
            <input className="os-field flex-1" type="password" autoComplete="off" placeholder="123456789:AA…" value={token} onChange={e => setToken(e.target.value)}/>
            <button className="os-primary" disabled={!token.trim() || !!busy}
              onClick={() => void act('token', async () => { const r = await call('/telegram/token', { method: 'PUT', body: JSON.stringify({ token: token.trim() }) }); setToken(''); return r })}>
              <KeyRound size={14}/> {busy === 'token' ? 'Checking…' : 'Save'}
            </button>
          </div>
          <p className="text-[11px] text-slate-500">The token is checked with Telegram and saved in your Mac's Keychain, never in a file. No port is opened: the app asks Telegram for new messages.</p>
        </div>
      </div> : <>
        <div className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-800 bg-slate-950/40 p-3">
          <div className="grid h-10 w-10 place-items-center rounded-xl bg-gradient-to-br from-sky-500/30 to-cyan-500/10 text-sky-300 ring-1 ring-white/10"><TelegramIcon/></div>
          <div className="min-w-0 flex-1">
            <div className="font-semibold">{v.bot?.name}</div>
            <a className="text-xs text-sky-300 hover:underline" href={`https://t.me/${v.bot?.username}`} target="_blank" rel="noreferrer">@{v.bot?.username}</a>
            <span className="ml-2 text-[11px] text-slate-500">{v.state.handled ? `${v.state.handled} messages answered since start` : ''}</span>
          </div>
          <button className="os-action" disabled={!!busy} onClick={() => void act('pair', () => call('/telegram/pair', { method: 'POST' }))}><UserPlus size={14}/> Add my Telegram</button>
          <button className="os-action" disabled={!!busy || !v.allowed.length}
            onClick={() => void act('test', async () => { const r = await call('/telegram/test', { method: 'POST' }); setNote(`Test message sent to ${r.sent} ${r.sent === 1 ? 'person' : 'people'}.`) })}><Send size={14}/> Send a test</button>
          <ConfirmButton danger question="Remove the bot token from this Mac?" onConfirm={() => void act('remove', () => call('/telegram/token', { method: 'DELETE' }))}><Trash2 size={14}/></ConfirmButton>
        </div>
        {note && <p className="text-xs text-emerald-300">{note}</p>}

        {v.pairing && <div className="rounded-xl border border-sky-700/60 bg-sky-950/30 p-3 text-xs">
          <div className="mb-1 flex items-center gap-2 font-medium text-sky-200"><Link2 size={14}/> Open this link on your phone (valid {Math.max(1, Math.round(v.pairing.expires_in / 60))} min, once)</div>
          <div className="flex flex-wrap items-center gap-2">
            <code className="min-w-0 flex-1 truncate rounded bg-slate-950/70 px-2 py-1 text-sky-100">{v.pairing.link}</code>
            <button className="os-action" onClick={() => { void navigator.clipboard?.writeText(v.pairing!.link); setCopied(true); setTimeout(() => setCopied(false), 1500) }}>{copied ? <Check size={13}/> : <Copy size={13}/>} Copy</button>
            <a className="os-action" href={v.pairing.link} target="_blank" rel="noreferrer"><ExternalLink size={13}/> Open</a>
          </div>
          <p className="mt-1 text-slate-400">Telegram opens your bot; press Start and you are on the list. This card updates by itself.</p>
        </div>}

        <div className="grid gap-4 lg:grid-cols-2">
          <div className="space-y-2">
            <div className="text-[11px] font-medium uppercase tracking-wide text-slate-500">Who may talk to it</div>
            {!v.allowed.length && <p className="text-xs text-slate-400">Nobody yet. Press “Add my Telegram”.</p>}
            <More tail items={v.allowed}>{u => <div key={u.id} className="flex items-center gap-2 rounded-lg border border-slate-800 px-3 py-2 text-xs">
              <ShieldCheck size={14} className="text-emerald-300"/>
              <span className="font-medium text-slate-100">{u.name}</span>
              {u.username && <span className="text-slate-500">@{u.username}</span>}
              <span className="ml-auto text-slate-500">ID {u.id}</span>
              <ConfirmButton danger question={`Remove ${u.name}?`} onConfirm={() => void act('rm' + u.id, () => call(`/telegram/allowed/${u.id}`, { method: 'DELETE' }))}><X size={12}/></ConfirmButton>
            </div>}</More>
            {v.requests.length > 0 && <>
              <div className="pt-2 text-[11px] font-medium uppercase tracking-wide text-amber-400/80">Asked for access</div>
              {v.requests.map(r => <div key={r.id} className="flex items-center gap-2 rounded-lg border border-amber-900/60 bg-amber-950/20 px-3 py-2 text-xs">
                <span className="font-medium text-slate-100">{r.name}</span>
                {r.username && <span className="text-slate-500">@{r.username}</span>}
                {r.text && <span className="truncate text-slate-500">“{r.text}”</span>}
                <button className="os-action ml-auto" onClick={() => void act('allow' + r.id, () => call('/telegram/allow', { method: 'POST', body: JSON.stringify({ id: r.id }) }))}><Check size={12}/> Allow</button>
                <button className="text-slate-500 hover:text-rose-300" title="Dismiss" onClick={() => void act('dismiss' + r.id, () => call(`/telegram/requests/${r.id}`, { method: 'DELETE' }))}><X size={13}/></button>
              </div>)}
            </>}
          </div>

          <div className="space-y-3 text-xs">
            <div className="text-[11px] font-medium uppercase tracking-wide text-slate-500">How it answers</div>
            <label className="flex items-center gap-2">
              <span className="w-28 shrink-0 text-slate-400">Engine</span>
              <select className="os-field flex-1" value={v.engine} onChange={e => void put({ engine: e.target.value })}>
                <option value="auto">Auto (best engine for each question)</option>
                {engines.filter(e => e.available || e.id === v.engine).map(e => <option key={e.id} value={e.id}>{e.name}</option>)}
              </select>
            </label>
            <label className="flex items-center gap-2">
              <span className="w-28 shrink-0 text-slate-400">Secret masking</span>
              <select className="os-field flex-1" value={v.masking} onChange={e => void put({ masking: e.target.value })}>
                <option value="default">Default (as in Settings)</option>
                <option value="full">Full (also IPs and host names)</option>
                <option value="off">Off</option>
              </select>
            </label>
            <div className="flex items-center gap-2">
              <span className="flex w-28 shrink-0 items-center gap-1 text-slate-400"><Bell size={12}/> Notifications</span>
              <Toggle on={v.notify} onChange={on => void put({ notify: on })}/>
              <span className="text-slate-500">Alerts, approvals and workflow results also go to Telegram</span>
            </div>
            <p className="leading-relaxed text-slate-500">On the phone: just write, or use <code>/agent</code> &lt;task&gt;, <code>/engine</code>, <code>/new</code>, <code>/status</code>. Pictures work with engines that can see. Every chat is saved in Ask AI as “Telegram: …”. Approvals stay in the app.</p>
          </div>
        </div>
      </>}
    </div>
  </Section>
}
