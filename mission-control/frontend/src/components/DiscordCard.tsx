// Discord: talk to Mac Local AI OS in direct messages with your own bot.
// Token from the Developer Portal (kept in the Keychain); you send the bot
// "pair <code>" to get on the allowlist, strangers only show up under "Asked for access".
import { useCallback, useState } from 'react'
import { Bell, Check, Copy, ExternalLink, KeyRound, Link2, MessagesSquare, Send, ShieldCheck, Trash2, UserPlus, X } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ConfirmButton, ErrorLine, Pill, Section, Toggle } from './ui'
import { More } from './More'

type DcUser = { id: string, name: string, username?: string | null, added_at?: string, engine?: string | null }
type DcRequest = { id: string, name: string, username?: string | null, at: string, text?: string }
type DcView = {
  configured: boolean, enabled: boolean, bot: { id: string, username: string, name: string } | null,
  links: { profile: string, add_to_server: string } | null,
  engine: string, masking: string, notify: boolean, allowed: DcUser[], requests: DcRequest[],
  pairing: { code: string, message: string, expires_in: number } | null,
  state: { running: boolean, connected: boolean, last_ok: string | null, last_error: string | null, handled: number },
}
type Engine = { id: string, name: string, available: boolean }

export function DiscordCard() {
  const [v, setV] = useState<DcView | null>(null)
  const [engines, setEngines] = useState<Engine[]>([])
  const [token, setToken] = useState('')
  const [busy, setBusy] = useState('')
  const [copied, setCopied] = useState(false)
  const [note, setNote] = useState('')
  const { error, run, setError } = useError()

  const load = useCallback(() => run(async () => {
    const [t, r] = await Promise.all([call('/discord'), call('/router/settings').catch(() => ({ engines: [] }))])
    setV(t); setEngines((r.engines ?? []) as Engine[])
  }), [run])
  usePoll(load, v?.pairing ? 3000 : 15000, [v?.pairing ? 1 : 0])

  const act = async (key: string, fn: () => Promise<DcView | void>) => {
    setBusy(key); setError(''); setNote('')
    try { const r = await fn(); if (r) setV(r) } catch (e) { setError(e instanceof Error ? e.message : String(e)) } finally { setBusy('') }
  }
  const put = (body: Record<string, unknown>) => act('settings', () => call('/discord/settings', { method: 'PUT', body: JSON.stringify(body) }))

  if (!v) return null
  const ok = v.state.connected && !v.state.last_error

  return <Section icon={<span className="text-indigo-300"><MessagesSquare size={16}/></span>} title="Discord"
    subtitle="Talk to Mac Local AI OS in Discord direct messages: chat with your engines, give the Supervisor a task, get notifications. Only people you allow get answers."
    right={v.configured && <div className="flex items-center gap-2">
      {v.enabled ? <Pill tone={ok ? 'ok' : v.state.last_error ? 'bad' : 'info'}>{ok ? 'Connected' : v.state.last_error ? 'Problem' : 'Connecting…'}</Pill> : <Pill tone="off">Off</Pill>}
      <Toggle on={v.enabled} onChange={on => void put({ enabled: on })} label="Switch the Discord bot on or off"/>
    </div>}>
    <div className="space-y-4">
      <ErrorLine error={error}/>
      {v.state.last_error && v.enabled && <p className="text-xs text-rose-300">Discord: {v.state.last_error}</p>}

      {!v.configured ? <div className="grid gap-4 lg:grid-cols-2">
        <ol className="list-decimal space-y-1.5 pl-5 text-xs leading-relaxed text-slate-300">
          <li>Open the <a className="text-indigo-300 hover:underline" href="https://discord.com/developers/applications" target="_blank" rel="noreferrer">Discord Developer Portal</a> and press “New Application”.</li>
          <li>Go to <b>Bot</b>, press “Reset Token” and copy the token.</li>
          <li>Paste it here. No special intents are needed: the bot only reads direct messages.</li>
          <li>Then add the bot to your own server (link shown after saving) and press “Add my Discord”.</li>
        </ol>
        <div className="space-y-2">
          <label className="text-xs text-slate-400">Bot token</label>
          <div className="flex gap-2">
            <input className="os-field flex-1" type="password" autoComplete="off" placeholder="MTA…" value={token} onChange={e => setToken(e.target.value)}/>
            <button className="os-primary" disabled={!token.trim() || !!busy}
              onClick={() => void act('token', async () => { const r = await call('/discord/token', { method: 'PUT', body: JSON.stringify({ token: token.trim() }) }); setToken(''); return r })}>
              <KeyRound size={14}/> {busy === 'token' ? 'Checking…' : 'Save'}
            </button>
          </div>
          <p className="text-[11px] text-slate-500">The token is checked with Discord and saved in your Mac's Keychain, never in a file. No port is opened: the app keeps one outgoing connection to Discord.</p>
        </div>
      </div> : <>
        <div className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-800 bg-slate-950/40 p-3">
          <div className="grid h-10 w-10 place-items-center rounded-xl bg-gradient-to-br from-indigo-500/30 to-violet-500/10 text-indigo-300 ring-1 ring-white/10"><MessagesSquare size={18}/></div>
          <div className="min-w-0 flex-1">
            <div className="font-semibold">{v.bot?.name}</div>
            <span className="text-xs text-indigo-300">@{v.bot?.username}</span>
            <span className="ml-2 text-[11px] text-slate-500">{v.state.handled ? `${v.state.handled} messages answered since start` : ''}</span>
          </div>
          <button className="os-action" disabled={!!busy} onClick={() => void act('pair', () => call('/discord/pair', { method: 'POST' }))}><UserPlus size={14}/> Add my Discord</button>
          {v.links && <a className="os-action" href={v.links.add_to_server} target="_blank" rel="noreferrer"><ExternalLink size={14}/> Add bot to a server</a>}
          <button className="os-action" disabled={!!busy || !v.allowed.length}
            onClick={() => void act('test', async () => { const r = await call('/discord/test', { method: 'POST' }); setNote(`Test message sent to ${r.sent} ${r.sent === 1 ? 'person' : 'people'}.`) })}><Send size={14}/> Send a test</button>
          <ConfirmButton danger question="Remove the bot token from this Mac?" onConfirm={() => void act('remove', () => call('/discord/token', { method: 'DELETE' }))}><Trash2 size={14}/></ConfirmButton>
        </div>
        {note && <p className="text-xs text-emerald-300">{note}</p>}

        {v.pairing && <div className="rounded-xl border border-indigo-700/60 bg-indigo-950/30 p-3 text-xs">
          <div className="mb-1 flex items-center gap-2 font-medium text-indigo-200"><Link2 size={14}/> Send this to the bot in a direct message (valid {Math.max(1, Math.round(v.pairing.expires_in / 60))} min, once)</div>
          <div className="flex flex-wrap items-center gap-2">
            <code className="min-w-0 flex-1 truncate rounded bg-slate-950/70 px-2 py-1 text-base text-indigo-100">{v.pairing.message}</code>
            <button className="os-action" onClick={() => { void navigator.clipboard?.writeText(v.pairing!.message); setCopied(true); setTimeout(() => setCopied(false), 1500) }}>{copied ? <Check size={13}/> : <Copy size={13}/>} Copy</button>
            {v.links && <a className="os-action" href={v.links.profile} target="_blank" rel="noreferrer"><ExternalLink size={13}/> Open the bot</a>}
          </div>
          <p className="mt-1 text-slate-400">To write to the bot you need to share a server with it: add it to your own server first (button above), then click the bot's name and “Message”. This card updates by itself.</p>
        </div>}

        <div className="grid gap-4 lg:grid-cols-2">
          <div className="space-y-2">
            <div className="text-[11px] font-medium uppercase tracking-wide text-slate-500">Who may talk to it</div>
            {!v.allowed.length && <p className="text-xs text-slate-400">Nobody yet. Press “Add my Discord”.</p>}
            <More tail items={v.allowed}>{u => <div key={u.id} className="flex items-center gap-2 rounded-lg border border-slate-800 px-3 py-2 text-xs">
              <ShieldCheck size={14} className="text-emerald-300"/>
              <span className="font-medium text-slate-100">{u.name}</span>
              {u.username && <span className="text-slate-500">@{u.username}</span>}
              <span className="ml-auto text-slate-500">ID {u.id}</span>
              <ConfirmButton danger question={`Remove ${u.name}?`} onConfirm={() => void act('rm' + u.id, () => call(`/discord/allowed/${u.id}`, { method: 'DELETE' }))}><X size={12}/></ConfirmButton>
            </div>}</More>
            {v.requests.length > 0 && <>
              <div className="pt-2 text-[11px] font-medium uppercase tracking-wide text-amber-400/80">Asked for access</div>
              {v.requests.map(r => <div key={r.id} className="flex items-center gap-2 rounded-lg border border-amber-900/60 bg-amber-950/20 px-3 py-2 text-xs">
                <span className="font-medium text-slate-100">{r.name}</span>
                {r.username && <span className="text-slate-500">@{r.username}</span>}
                {r.text && <span className="truncate text-slate-500">“{r.text}”</span>}
                <button className="os-action ml-auto" onClick={() => void act('allow' + r.id, () => call('/discord/allow', { method: 'POST', body: JSON.stringify({ id: r.id }) }))}><Check size={12}/> Allow</button>
                <button className="text-slate-500 hover:text-rose-300" title="Dismiss" onClick={() => void act('dismiss' + r.id, () => call(`/discord/requests/${r.id}`, { method: 'DELETE' }))}><X size={13}/></button>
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
              <span className="text-slate-500">Alerts, approvals and workflow results also go to Discord</span>
            </div>
            <p className="leading-relaxed text-slate-500">In a direct message: just write, or use <code>!agent</code> &lt;task&gt;, <code>!engine</code>, <code>!new</code>, <code>!status</code>. Pictures work with engines that can see. Every chat is saved in Ask AI as “Discord: …”. Messages in servers are ignored. Approvals stay in the app.</p>
          </div>
        </div>
      </>}
    </div>
  </Section>
}
