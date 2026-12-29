// iMessage and WhatsApp: talk to Mac Local AI OS from the phone.
// iMessage uses this Mac's Messages app (needs Full Disk Access); WhatsApp uses
// Meta's official Cloud API with a signed webhook through Remote access (DashX).
import { useCallback, useState } from 'react'
import type { ReactNode } from 'react'
import { Bell, Check, Copy, KeyRound, Link2, MessageCircle, Phone, Send, ShieldCheck, Trash2, UserPlus, X } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ConfirmButton, ErrorLine, Pill, Section, Toggle } from './ui'
import { More } from './More'

type PUser = { id: string, name: string, added_at?: string, engine?: string | null, in_window?: boolean }
type PRequest = { id: string, name: string, at: string, text?: string }
type Base = {
  enabled: boolean, engine: string, masking: string, notify: boolean, allowed: PUser[], requests: PRequest[],
  pairing: { code: string, message: string, expires_in: number } | null,
}
type IMView = Base & { supported: boolean, state: { running: boolean, last_ok: string | null, last_error: string | null, handled: number } }
type WAView = Base & {
  configured: boolean, has_app_secret: boolean, number: { display: string, name: string } | null, phone_number_id: string,
  webhook_url: string | null, verify_token: string | null,
  state: { last_ok: string | null, last_error: string | null, handled: number, refused_signatures: number },
}
type Engine = { id: string, name: string, available: boolean }

function useChannel<T>(path: string) {
  const [v, setV] = useState<T | null>(null)
  const [engines, setEngines] = useState<Engine[]>([])
  const [busy, setBusy] = useState('')
  const [note, setNote] = useState('')
  const { error, run, setError } = useError()
  const load = useCallback(() => run(async () => {
    const [t, r] = await Promise.all([call(path), call('/router/settings').catch(() => ({ engines: [] }))])
    setV(t); setEngines((r.engines ?? []) as Engine[])
  }), [run, path])
  const pairing = (v as Base | null)?.pairing
  usePoll(load, pairing ? 3000 : 15000, [pairing ? 1 : 0])
  const act = async (key: string, fn: () => Promise<T | void>) => {
    setBusy(key); setError(''); setNote('')
    try { const r = await fn(); if (r) setV(r) } catch (e) { setError(e instanceof Error ? e.message : String(e)) } finally { setBusy('') }
  }
  const put = (body: Record<string, unknown>) => act('settings', () => call(`${path}/settings`, { method: 'PUT', body: JSON.stringify(body) }))
  return { v, engines, busy, note, setNote, error, act, put }
}

function CopyLine({ text, big }: { text: string, big?: boolean }) {
  const [copied, setCopied] = useState(false)
  return <div className="flex flex-wrap items-center gap-2">
    <code className={`min-w-0 flex-1 truncate rounded bg-slate-950/70 px-2 py-1 text-slate-100 ${big ? 'text-base' : 'text-xs'}`}>{text}</code>
    <button className="os-action" onClick={() => { void navigator.clipboard?.writeText(text); setCopied(true); setTimeout(() => setCopied(false), 1500) }}>{copied ? <Check size={13}/> : <Copy size={13}/>} Copy</button>
  </div>
}

function People({ path, v, act, addLabel, placeholder, extra }: {
  path: string, v: Base, act: (key: string, fn: () => Promise<Base | void>) => Promise<void>,
  addLabel: string, placeholder: string, extra?: (u: PUser) => ReactNode,
}) {
  const [id, setId] = useState('')
  return <div className="space-y-2">
    <div className="text-[11px] font-medium uppercase tracking-wide text-slate-500">Who may talk to it</div>
    {!v.allowed.length && <p className="text-xs text-slate-400">Nobody yet. Use “{addLabel}” or type a number below.</p>}
    <More tail items={v.allowed}>{u => <div key={u.id} className="flex items-center gap-2 rounded-lg border border-slate-800 px-3 py-2 text-xs">
      <ShieldCheck size={14} className="text-emerald-300"/>
      <span className="font-medium text-slate-100">{u.name}</span>
      {u.name !== u.id && <span className="text-slate-500">{u.id}</span>}
      <span className="ml-auto">{extra?.(u)}</span>
      <ConfirmButton danger question={`Remove ${u.name}?`} onConfirm={() => void act('rm' + u.id, () => call(`${path}/allowed/${encodeURIComponent(u.id)}`, { method: 'DELETE' }))}><X size={12}/></ConfirmButton>
    </div>}</More>
    <div className="flex gap-2">
      <input className="os-field flex-1 text-xs" placeholder={placeholder} value={id} onChange={e => setId(e.target.value)}/>
      <button className="os-action" disabled={!id.trim()} onClick={() => void act('add', async () => { const r = await call(`${path}/allow`, { method: 'POST', body: JSON.stringify({ id: id.trim() }) }); setId(''); return r })}><UserPlus size={13}/> Allow</button>
    </div>
    {v.requests.length > 0 && <>
      <div className="pt-2 text-[11px] font-medium uppercase tracking-wide text-amber-400/80">Asked for access</div>
      {v.requests.map(r => <div key={r.id} className="flex items-center gap-2 rounded-lg border border-amber-900/60 bg-amber-950/20 px-3 py-2 text-xs">
        <span className="font-medium text-slate-100">{r.name}</span>
        {r.name !== r.id && <span className="text-slate-500">{r.id}</span>}
        {r.text && <span className="truncate text-slate-500">“{r.text}”</span>}
        <button className="os-action ml-auto" onClick={() => void act('allow' + r.id, () => call(`${path}/allow`, { method: 'POST', body: JSON.stringify({ id: r.id }) }))}><Check size={12}/> Allow</button>
        <button className="text-slate-500 hover:text-rose-300" title="Dismiss" onClick={() => void act('dismiss' + r.id, () => call(`${path}/requests/${encodeURIComponent(r.id)}`, { method: 'DELETE' }))}><X size={13}/></button>
      </div>)}
    </>}
  </div>
}

function HowItAnswers({ v, engines, put, name, hint }: { v: Base, engines: Engine[], put: (b: Record<string, unknown>) => void, name: string, hint: string }) {
  return <div className="space-y-3 text-xs">
    <div className="text-[11px] font-medium uppercase tracking-wide text-slate-500">How it answers</div>
    <label className="flex items-center gap-2">
      <span className="w-28 shrink-0 text-slate-400">Engine</span>
      <select className="os-field flex-1" value={v.engine} onChange={e => put({ engine: e.target.value })}>
        <option value="auto">Auto (best engine for each question)</option>
        {engines.filter(e => e.available || e.id === v.engine).map(e => <option key={e.id} value={e.id}>{e.name}</option>)}
      </select>
    </label>
    <label className="flex items-center gap-2">
      <span className="w-28 shrink-0 text-slate-400">Secret masking</span>
      <select className="os-field flex-1" value={v.masking} onChange={e => put({ masking: e.target.value })}>
        <option value="default">Default (as in Settings)</option>
        <option value="full">Full (also IPs and host names)</option>
        <option value="off">Off</option>
      </select>
    </label>
    <div className="flex items-center gap-2">
      <span className="flex w-28 shrink-0 items-center gap-1 text-slate-400"><Bell size={12}/> Notifications</span>
      <Toggle on={v.notify} onChange={on => put({ notify: on })}/>
      <span className="text-slate-500">Alerts, approvals and workflow results also go to {name}</span>
    </div>
    <p className="leading-relaxed text-slate-500">Just write, or use <code>/agent</code> &lt;task&gt;, <code>/engine</code>, <code>/new</code>, <code>/status</code>. Pictures work with engines that can see. Every chat is saved in Ask AI as “{name}: …”. {hint} Approvals stay in the app.</p>
  </div>
}

function PairBox({ p, to }: { p: NonNullable<Base['pairing']>, to: string }) {
  return <div className="rounded-xl border border-indigo-700/60 bg-indigo-950/30 p-3 text-xs">
    <div className="mb-1 flex items-center gap-2 font-medium text-indigo-200"><Link2 size={14}/> From your phone, send this to {to} (valid {Math.max(1, Math.round(p.expires_in / 60))} min, once)</div>
    <CopyLine text={p.message} big/>
    <p className="mt-1 text-slate-400">This card updates by itself once the message arrives.</p>
  </div>
}

export function IMessageCard() {
  const { v, engines, busy, note, setNote, error, act, put } = useChannel<IMView>('/imessage')
  if (!v) return null
  const ok = v.state.running && !v.state.last_error
  return <Section icon={<span className="text-sky-300"><MessageCircle size={16}/></span>} title="iMessage"
    subtitle="Text your Mac from your iPhone: the Messages app on this Mac answers with your engines. Only numbers and Apple IDs you allow get answers; strangers are never answered."
    right={v.supported && <div className="flex items-center gap-2">
      {v.enabled ? <Pill tone={ok ? 'ok' : v.state.last_error ? 'bad' : 'info'}>{ok ? 'Listening' : v.state.last_error ? 'Problem' : 'Starting…'}</Pill> : <Pill tone="off">Off</Pill>}
      <Toggle on={v.enabled} onChange={on => void put({ enabled: on })} label="Switch iMessage on or off"/>
    </div>}>
    <div className="space-y-4">
      <ErrorLine error={error}/>
      {!v.supported ? <p className="text-xs text-slate-400">iMessage works only when the app runs on a Mac.</p> : <>
        {v.state.last_error && v.enabled && <p className="text-xs text-rose-300">{v.state.last_error}</p>}
        <ol className="list-decimal space-y-1 pl-5 text-xs leading-relaxed text-slate-300">
          <li>Sign in to the Messages app on this Mac. Best with a separate Apple ID for the Mac, so your own chats never mix with the assistant.</li>
          <li>Give Full Disk Access to the program that runs Mac Local AI OS (System Settings › Privacy &amp; Security › Full Disk Access). The app only reads new messages; nothing leaves the Mac.</li>
          <li>Press “Add my iPhone” and text the code from your phone to the Mac's Apple ID. The first answer makes macOS ask once to let the app control Messages: allow it.</li>
        </ol>
        <div className="flex flex-wrap items-center gap-2">
          <button className="os-action" disabled={!!busy} onClick={() => void act('pair', () => call('/imessage/pair', { method: 'POST' }))}><UserPlus size={14}/> Add my iPhone</button>
          <button className="os-action" disabled={!!busy || !v.allowed.length}
            onClick={() => void act('test', async () => { const r = await call('/imessage/test', { method: 'POST' }); setNote(`Test message sent to ${r.sent} ${r.sent === 1 ? 'person' : 'people'}.`) })}><Send size={14}/> Send a test</button>
          {v.state.handled > 0 && <span className="text-[11px] text-slate-500">{v.state.handled} messages answered since start</span>}
        </div>
        {note && <p className="text-xs text-emerald-300">{note}</p>}
        {v.pairing && <PairBox p={v.pairing} to="this Mac's Apple ID in Messages"/>}
        <div className="grid gap-4 lg:grid-cols-2">
          <People path="/imessage" v={v} act={act as never} addLabel="Add my iPhone" placeholder="+48 600 100 200 or name@icloud.com"/>
          <HowItAnswers v={v} engines={engines} put={b => void put(b)} name="iMessage" hint="Group chats are ignored."/>
        </div>
      </>}
    </div>
  </Section>
}

export function WhatsAppCard() {
  const { v, engines, busy, note, setNote, error, act, put } = useChannel<WAView>('/whatsapp')
  const [form, setForm] = useState({ phone_number_id: '', token: '', app_secret: '' })
  if (!v) return null
  const ok = v.enabled && !v.state.last_error
  return <Section icon={<span className="text-emerald-300"><Phone size={16}/></span>} title="WhatsApp"
    subtitle="Chat with Mac Local AI OS on WhatsApp through Meta's official WhatsApp Cloud API (a business number; a free test number works). Only numbers you allow get answers."
    right={v.configured && <div className="flex items-center gap-2">
      {v.enabled ? <Pill tone={ok ? 'ok' : 'bad'}>{ok ? 'On' : 'Problem'}</Pill> : <Pill tone="off">Off</Pill>}
      <Toggle on={v.enabled} onChange={on => void put({ enabled: on })} label="Switch WhatsApp on or off"/>
    </div>}>
    <div className="space-y-4">
      <ErrorLine error={error}/>
      {v.state.last_error && v.enabled && <p className="text-xs text-rose-300">WhatsApp: {v.state.last_error}</p>}
      {!v.webhook_url && <p className="rounded-lg border border-amber-900/60 bg-amber-950/20 p-2 text-xs text-amber-200">WhatsApp delivers messages to a public address. Set up Remote access with DashX first (Settings › Network access) and save the address DashX gave you.</p>}

      {!v.configured ? <div className="grid gap-4 lg:grid-cols-2">
        <ol className="list-decimal space-y-1.5 pl-5 text-xs leading-relaxed text-slate-300">
          <li>At <a className="text-emerald-300 hover:underline" href="https://developers.facebook.com/apps" target="_blank" rel="noreferrer">developers.facebook.com</a> create an app of type “Business” and add the WhatsApp product.</li>
          <li>Under WhatsApp › API Setup copy the <b>Phone number ID</b>. Create a permanent token (Business settings › System users › Generate token with whatsapp_business_messaging).</li>
          <li>Under App settings › Basic copy the <b>App secret</b>. It proves that messages really come from Meta.</li>
          <li>Paste all three here, then enter the webhook address and verify token shown after saving under WhatsApp › Configuration, and subscribe to “messages”.</li>
        </ol>
        <div className="space-y-2 text-xs">
          <input className="os-field w-full" placeholder="Phone number ID" value={form.phone_number_id} onChange={e => setForm({ ...form, phone_number_id: e.target.value.trim() })}/>
          <input className="os-field w-full" type="password" autoComplete="off" placeholder="Access token (EAA…)" value={form.token} onChange={e => setForm({ ...form, token: e.target.value.trim() })}/>
          <input className="os-field w-full" type="password" autoComplete="off" placeholder="App secret" value={form.app_secret} onChange={e => setForm({ ...form, app_secret: e.target.value.trim() })}/>
          <button className="os-primary" disabled={!form.phone_number_id || !form.token || !form.app_secret || !!busy}
            onClick={() => void act('connect', async () => { const r = await call('/whatsapp/connect', { method: 'PUT', body: JSON.stringify(form) }); setForm({ phone_number_id: '', token: '', app_secret: '' }); return r })}>
            <KeyRound size={14}/> {busy === 'connect' ? 'Checking…' : 'Connect'}</button>
          <p className="text-[11px] text-slate-500">Checked with Meta and saved in your Mac's Keychain, never in a file.</p>
        </div>
      </div> : <>
        <div className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-800 bg-slate-950/40 p-3">
          <div className="grid h-10 w-10 place-items-center rounded-xl bg-gradient-to-br from-emerald-500/30 to-teal-500/10 text-emerald-300 ring-1 ring-white/10"><Phone size={18}/></div>
          <div className="min-w-0 flex-1">
            <div className="font-semibold">{v.number?.name}</div>
            <span className="text-xs text-emerald-300">{v.number?.display}</span>
            {v.state.handled > 0 && <span className="ml-2 text-[11px] text-slate-500">{v.state.handled} messages answered since start</span>}
          </div>
          <button className="os-action" disabled={!!busy} onClick={() => void act('pair', () => call('/whatsapp/pair', { method: 'POST' }))}><UserPlus size={14}/> Add my WhatsApp</button>
          <button className="os-action" disabled={!!busy || !v.allowed.length}
            onClick={() => void act('test', async () => { const r = await call('/whatsapp/test', { method: 'POST' }); setNote(`Test message sent to ${r.sent} ${r.sent === 1 ? 'person' : 'people'}.`) })}><Send size={14}/> Send a test</button>
          <ConfirmButton danger question="Disconnect WhatsApp and remove its token from this Mac?" onConfirm={() => void act('remove', () => call('/whatsapp/connect', { method: 'DELETE' }))}><Trash2 size={14}/></ConfirmButton>
        </div>
        {note && <p className="text-xs text-emerald-300">{note}</p>}
        {v.webhook_url && v.verify_token && <div className="space-y-1.5 rounded-xl border border-slate-800 p-3 text-xs">
          <div className="text-slate-400">In Meta: WhatsApp › Configuration › Webhook. Callback URL:</div>
          <CopyLine text={v.webhook_url}/>
          <div className="text-slate-400">Verify token:</div>
          <CopyLine text={v.verify_token}/>
          <div className="text-slate-500">Then subscribe to the “messages” field.{v.state.refused_signatures > 0 ? ` ${v.state.refused_signatures} unsigned or wrongly signed calls were refused.` : ''}</div>
        </div>}
        {v.pairing && <PairBox p={v.pairing} to={v.number?.display ?? 'the WhatsApp number'}/>}
        <div className="grid gap-4 lg:grid-cols-2">
          <People path="/whatsapp" v={v} act={act as never} addLabel="Add my WhatsApp" placeholder="+48 600 100 200"
            extra={u => u.in_window ? <Pill tone="ok">can get notifications</Pill> : <span className="text-[11px] text-slate-500" title="WhatsApp allows messages only within 24 hours of the person's last message">write to get notifications</span>}/>
          <HowItAnswers v={v} engines={engines} put={b => void put(b)} name="WhatsApp" hint="WhatsApp lets the app write first only within 24 hours of your last message, so notifications reach you after you have written."/>
        </div>
      </>}
    </div>
  </Section>
}
