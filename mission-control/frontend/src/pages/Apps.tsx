// 172B: built-in app integrations - connect the apps your agents may read from
// (Shopify, GitHub, Notion, an email inbox) or send to (Slack, Zapier / Make /
// n8n webhooks), shown as apps in Marketplace > Apps. Tokens go to the API Vault (Keychain); every send waits for
// your OK in Approvals, and email / social posts always stay drafts.
import { useCallback, useState } from 'react'
import type { ReactNode } from 'react'
import {
  AppWindow, CheckCircle2, Eye, GitBranch, Hash, Inbox, KeyRound, Lock, NotebookText,
  Pencil, PlugZap, Send, ShieldCheck, ShoppingBag, Trash2, Webhook, XCircle,
} from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ConfirmButton, ErrorLine, Pill, Section, Toggle } from '../components/ui'
import { go, openToolsTab } from '../lib/nav'
import { TelegramCard } from '../components/TelegramCard'
import { DiscordCard } from '../components/DiscordCard'
import { IMessageCard, WhatsAppCard } from '../components/PhoneChannels'
import { More } from '../components/More'

type Field = { key: string, label: string, hint: string }
type Kind = { type: string, name: string, category: string, summary: string, fields: Field[], secret: string, secret_hint: string, reads: string[], sends: string[] }
type App = { id: string, type: string, type_name: string, name: string, config: Record<string, string>, enabled: boolean, created_at: string, last_check: string | null, last_ok: boolean | null, last_error: string | null, reads: number, sends: number, has_secret: boolean }

const ICONS: Record<string, ReactNode> = {
  webhook: <Webhook size={18}/>, slack: <Hash size={18}/>, shopify: <ShoppingBag size={18}/>,
  github: <GitBranch size={18}/>, notion: <NotebookText size={18}/>, imap: <Inbox size={18}/>,
}
const TINT: Record<string, string> = {
  webhook: 'from-orange-500/30 to-amber-500/10 text-orange-300',
  slack: 'from-fuchsia-500/30 to-violet-500/10 text-fuchsia-300',
  shopify: 'from-emerald-500/30 to-lime-500/10 text-emerald-300',
  github: 'from-slate-400/30 to-slate-500/10 text-slate-200',
  notion: 'from-zinc-300/30 to-zinc-500/10 text-zinc-200',
  imap: 'from-sky-500/30 to-cyan-500/10 text-sky-300',
}
const ACTION: Record<string, string> = {
  orders: 'orders', products: 'products', customers_count: 'customer count', issues: 'issues',
  pulls: 'pull requests', releases: 'releases', search: 'pages', inbox: 'newest emails',
  unread: 'unread emails', trigger: 'start the automation', message: 'post a message',
}

function ago(iso: string | null) {
  if (!iso) return 'never'
  const s = (Date.now() - new Date(iso).getTime()) / 1000
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.round(s / 60)} min ago`
  if (s < 86400) return `${Math.round(s / 3600)} h ago`
  return new Date(iso).toLocaleDateString()
}

function AppIcon({ type, size = 'h-10 w-10' }: { type: string, size?: string }) {
  return <div className={`grid ${size} shrink-0 place-items-center rounded-xl bg-gradient-to-br ${TINT[type] ?? ''} ring-1 ring-white/10`}>
    {ICONS[type] ?? <AppWindow size={18}/>}
  </div>
}

/** One built-in integration (Slack webhook, GitHub/Notion/Shopify read-only token, IMAP inbox,
 * webhook): its connections and the form to connect another, shown in Marketplace > Apps. */
export function BuiltinConnect({ type, onChange }: { type: string, onChange?: () => void }) {
  const [catalog, setCatalog] = useState<Kind[]>([])
  const [apps, setApps] = useState<App[]>([])
  const [form, setForm] = useState<App | 'new' | null>(null)
  const { error, run } = useError()

  const load = useCallback(() => run(async () => {
    const r = await call('/integrations')
    setCatalog(r.catalog); setApps(r.apps)
  }), [run])
  usePoll(load, 30000)

  const kind = catalog.find(k => k.type === type)
  const mine = apps.filter(a => a.type === type)
  const changed = () => { setForm(null); void load(); onChange?.() }
  if (!kind) return <ErrorLine error={error}/>
  return <div className="space-y-3">
    <ErrorLine error={error}/>
    <div className="flex flex-wrap gap-1">
      {kind.reads.map(r => <Pill key={r} tone="info"><Eye size={10}/> {ACTION[r] ?? r}</Pill>)}
      {kind.sends.map(x => <Pill key={x} tone="warn"><Send size={10}/> {ACTION[x] ?? x} · asks first</Pill>)}
    </div>
    {mine.length > 0 && <div className="grid gap-3 lg:grid-cols-2"><More first={6} items={mine}>{a => <ConnectedCard key={a.id} a={a} kind={kind}
      reload={changed} edit={() => setForm(a)}/>}</More></div>}
    {form
      ? <ConnectForm kind={kind} app={form === 'new' ? undefined : form} onClose={() => setForm(null)} onSaved={changed}/>
      : <button className="os-primary" onClick={() => setForm('new')}><PlugZap size={14}/> {mine.length ? 'Connect another' : 'Connect'}</button>}
  </div>
}

/** Telegram, Discord, WhatsApp and iMessage: chat with your agents from your phone (Settings > Chat channels). */
export function ChatChannels() {
  return <div className="space-y-5">
    <TelegramCard/>
    <DiscordCard/>
    <WhatsAppCard/>
    <IMessageCard/>
  </div>
}

export function AppSafetyRules() {
  return <Section icon={<Lock size={16}/>} title="What agents can and cannot do with apps"
    subtitle="Safety rules that always apply, whatever an agent's approval setting is.">
    <div className="grid gap-3 md:grid-cols-3 text-xs text-slate-300">
      <Rule icon={<Eye size={15} className="text-cyan-300"/>} title="Reading is read-only">
        Shopify, GitHub and Notion tokens should have read scopes only. The inbox opens in read-only mode, so nothing is marked as read, moved or deleted.
      </Rule>
      <Rule icon={<ShieldCheck size={15} className="text-amber-300"/>} title="Every send asks you first">
        A Slack message, a webhook call or an app action waits in <button className="text-indigo-300 underline" onClick={() => go('Approvals')}>Approvals</button>. You can change the text before you approve it.
      </Rule>
      <Rule icon={<Pencil size={15} className="text-violet-300"/>} title="Emails and posts stay drafts">
        Agents never send email or post to X, LinkedIn and others. They write drafts you find under <button className="text-indigo-300 underline" onClick={() => openToolsTab('drafts')}>Tools › Drafts</button>, and you send them yourself.
      </Rule>
    </div>
  </Section>
}

function Rule({ icon, title, children }: { icon: ReactNode, title: string, children: ReactNode }) {
  return <div className="rounded-xl border border-slate-800 bg-slate-950/40 p-3">
    <div className="mb-1 flex items-center gap-2 font-semibold text-slate-100">{icon}{title}</div>
    <div className="leading-relaxed text-slate-400">{children}</div>
  </div>
}

function ConnectedCard({ a, kind, reload, edit }: { a: App, kind?: Kind, reload: () => void, edit: () => void }) {
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<{ ok: boolean, message: string } | null>(null)
  const { error, run } = useError()

  async function test() {
    setBusy(true); setMsg(null)
    await run(async () => { setMsg(await call(`/integrations/${a.id}/test`, { method: 'POST' })) })
    setBusy(false); reload()
  }
  const status = !a.enabled ? <Pill tone="off">Off</Pill>
    : !a.has_secret ? <Pill tone="bad">Token missing</Pill>
      : a.last_ok === false ? <Pill tone="bad"><XCircle size={11}/> Check failed</Pill>
        : a.last_ok ? <Pill tone="ok"><CheckCircle2 size={11}/> Working</Pill>
          : <Pill tone="info">Not tested yet</Pill>
  const details = Object.entries(a.config).filter(([, v]) => v)
  return <div className={`rounded-xl border p-4 ${a.enabled ? 'border-slate-700 bg-slate-900/40' : 'border-slate-800 bg-slate-950/30 opacity-70'}`}>
    <div className="flex items-start gap-3">
      <AppIcon type={a.type}/>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2"><span className="font-semibold">{a.name}</span>{status}</div>
        <div className="text-xs text-slate-500">{a.type_name}{details.length > 0 && ' · ' + details.map(([, v]) => v).join(' · ')}</div>
      </div>
      <Toggle on={a.enabled} label={a.enabled ? 'Switch off' : 'Switch on'} onChange={v => void run(async () => {
        await call(`/integrations/${a.id}`, { method: 'PUT', body: JSON.stringify({ enabled: v }) }); reload()
      })}/>
    </div>
    <div className="mt-3 grid grid-cols-3 gap-2 text-xs">
      <div><div className="text-slate-500">Lookups</div><div className="font-semibold">{kind?.reads.length ? a.reads : '—'}</div></div>
      <div><div className="text-slate-500">Sent</div><div className="font-semibold">{kind?.sends.length ? a.sends : '—'}</div></div>
      <div><div className="text-slate-500">Last check</div><div className="font-semibold">{ago(a.last_check)}</div></div>
    </div>
    {a.last_ok === false && a.last_error && !msg && <div className="mt-2 text-xs text-rose-300">{a.last_error}</div>}
    {msg && <div className={`mt-2 text-xs ${msg.ok ? 'text-emerald-300' : 'text-rose-300'}`}>{msg.message}</div>}
    <ErrorLine error={error}/>
    <div className="mt-3 flex flex-wrap gap-2">
      <button className="os-action" disabled={busy} onClick={() => void test()}><CheckCircle2 size={14}/> {busy ? 'Checking…' : 'Test'}</button>
      <button className="os-action" onClick={edit}><KeyRound size={14}/> Change</button>
      <ConfirmButton danger question={`Disconnect ${a.name} and delete its token?`} onConfirm={() => void run(async () => {
        await call(`/integrations/${a.id}`, { method: 'DELETE' }); reload()
      })}><Trash2 size={14}/> Disconnect</ConfirmButton>
    </div>
  </div>
}

function ConnectForm({ kind, app, onClose, onSaved }: { kind: Kind, app?: App, onClose: () => void, onSaved: () => void }) {
  const [name, setName] = useState(app?.name ?? kind.name.split(' (')[0])
  const [config, setConfig] = useState<Record<string, string>>(app?.config ?? {})
  const [secret, setSecret] = useState('')
  const [busy, setBusy] = useState(false)
  const { error, run } = useError()

  async function save() {
    setBusy(true)
    await run(async () => {
      if (app) {
        await call(`/integrations/${app.id}`, { method: 'PUT', body: JSON.stringify({ name, config, secret: secret || null }) })
      } else {
        const created = await call('/integrations', { method: 'POST', body: JSON.stringify({ type: kind.type, name, config, secret }) })
        await call(`/integrations/${created.id}/test`, { method: 'POST' }).catch(() => null)
      }
      onSaved()
    })
    setBusy(false)
  }
  return <Section icon={<AppIcon type={kind.type} size="h-7 w-7"/>} title={app ? `Change ${app.name}` : `Connect ${kind.name}`}
    subtitle={kind.summary}
    right={<button className="os-action" onClick={onClose}>Close</button>}>
    <div className="grid gap-3 md:grid-cols-2">
      <label className="grid gap-1 text-xs text-slate-400">Name agents will use
        <input className="os-field" value={name} onChange={e => setName(e.target.value)} placeholder="e.g. My store"/></label>
      {kind.fields.map(f => <label key={f.key} className="grid gap-1 text-xs text-slate-400">{f.label}
        <input className="os-field" value={config[f.key] ?? ''} placeholder={f.hint}
          onChange={e => setConfig({ ...config, [f.key]: e.target.value })}/></label>)}
      <label className="grid gap-1 text-xs text-slate-400 md:col-span-2">{kind.secret}{app && ' (leave empty to keep the saved one)'}
        <input className="os-field font-mono" type="password" autoComplete="off" value={secret} placeholder={kind.secret_hint}
          onChange={e => setSecret(e.target.value)}/>
        <span className="flex items-center gap-1 text-[11px] text-slate-500"><Lock size={11}/> Saved in your Mac's Keychain (API Vault), never in a file. Only this app is called with it.</span>
      </label>
    </div>
    <ErrorLine error={error}/>
    <div className="mt-3 flex gap-2">
      <button className="os-primary" disabled={busy || !name.trim() || (!app && !secret.trim())} onClick={() => void save()}>
        <PlugZap size={14}/> {busy ? 'Saving…' : app ? 'Save changes' : 'Connect and test'}</button>
    </div>
  </Section>
}
