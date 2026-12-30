// Marketplace > Apps: one-click install of popular apps through their official MCP
// servers, plus the built-in integrations (Slack webhook, GitHub / Notion / Shopify
// read-only tokens, IMAP inbox, webhooks) with their own connect form. "Sign in" apps use OAuth (the browser comes back to this Mac),
// token apps keep the key in the API Vault (Keychain). Installed apps become
// MCP servers that agents use with mcp_list / mcp_call; each call waits for
// your OK unless you let read-only tools run without asking.
import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  BadgeCheck, CheckCircle2, MessageCircle, Cloud, Copy, ExternalLink, Eye, HardDrive, KeyRound, LayoutGrid, Lock, LogIn,
  PlugZap, RefreshCw, Search, ShieldCheck, Trash2, TriangleAlert, X, XCircle,
} from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ConfirmButton, ErrorLine, Pill, Section, Segmented, Stat, Toggle } from '../components/ui'
import { openSettingsTab } from '../lib/nav'
import { AppSafetyRules, BuiltinConnect } from './Apps'
import { More } from '../components/More'
import { UpdateLine, useUpdates, type Updates } from '../components/Updates'

type Input = { key: string, label: string, hint?: string, kind: 'folder' | 'url' | 'text' | 'env' }
type Method = {
  id: string, label: string, transport: 'http' | 'stdio' | 'builtin', auth?: 'none' | 'token' | 'oauth' | 'oauth_client',
  secret_label?: string, secret_hint?: string, secret_url?: string, client_help?: string, client_url?: string,
  client_group?: string, has_client?: boolean, note?: string, builtin?: string, inputs: Input[],
  where: string, program?: string, missing: string[],
}
type Installed = {
  id: string, name: string, enabled: boolean, catalog_method: string, auth: string, last_ok: string | null,
  last_error: string | null, last_check: string | null, calls: number, trusted: string[], trust_read_only: boolean,
  has_secret: boolean, signed_in?: boolean, tools: number,
}
type CatalogApp = {
  id: string, name: string, vendor: string, category: string, summary: string, homepage: string, docs: string,
  color: string, methods: Method[], installed: Installed[], connected?: Connected[],
}
type Connected = { id: string, name: string, type: string, enabled: boolean, last_ok: boolean | null, last_error: string | null }
const isOn = (a: CatalogApp) => a.installed.length + (a.connected?.length ?? 0) > 0
type Catalog = { categories: string[], apps: CatalogApp[], redirect_uri: string }

const AUTH_LABEL: Record<string, string> = { none: 'No account needed', token: 'API key', oauth: 'Sign in', oauth_client: 'Sign in' }

function Monogram({ app, size = 'h-11 w-11 text-lg' }: { app: CatalogApp, size?: string }) {
  const letters = app.name.replace(/[^A-Za-z0-9 ]/g, '').split(' ').filter(Boolean).slice(0, 2).map(w => w[0]).join('')
  return <div className={`grid ${size} shrink-0 place-items-center rounded-xl font-bold ring-1 ring-white/10`}
    style={{ background: `linear-gradient(135deg, ${app.color}55, ${app.color}14)`, color: app.color }}>
    {letters.toUpperCase()}
  </div>
}

function status(s: Installed) {
  if (!s.enabled) return <Pill tone="off">Off</Pill>
  if (s.auth === 'oauth' && !s.signed_in) return <Pill tone="warn"><LogIn size={11}/> Waiting for sign-in</Pill>
  if (s.last_error) return <Pill tone="bad"><XCircle size={11}/> Needs attention</Pill>
  if (s.last_ok) return <Pill tone="ok"><CheckCircle2 size={11}/> Working · {s.tools} tools</Pill>
  return <Pill tone="info">Not checked yet</Pill>
}

function isOfficial(app: CatalogApp) { return app.vendor !== 'MCP reference servers' }

export function AppCatalogPage({ initialCat = 'All' }: { initialCat?: string } = {}) {
  const [data, setData] = useState<Catalog | null>(null)
  const [q, setQ] = useState('')
  const [cat, setCat] = useState<string>(initialCat)
  const [open, setOpen] = useState<CatalogApp | null>(null)
  const { error, run } = useError()

  const load = useCallback(() => run(async () => { setData(await call('/app-catalog')) }), [run])
  usePoll(load, 20000)
  useEffect(() => {
    const onMsg = (e: MessageEvent) => { if (e.data?.type === 'laios-oauth') void load() }
    window.addEventListener('message', onMsg)
    return () => window.removeEventListener('message', onMsg)
  }, [load])

  const apps = useMemo(() => data?.apps ?? [], [data])
  const installed = apps.filter(isOn)
  const attention = installed.flatMap(a => a.installed).filter(s => s.enabled && (s.last_error || (s.auth === 'oauth' && !s.signed_in))).length
    + installed.flatMap(a => a.connected ?? []).filter(x => x.enabled && x.last_ok === false).length
  const shown = useMemo(() => {
    const needle = q.trim().toLowerCase()
    return apps.filter(a => (cat === 'All' || (cat === 'Installed' ? isOn(a) : a.category === cat))
      && (!needle || `${a.name} ${a.vendor} ${a.summary} ${a.category}`.toLowerCase().includes(needle)))
  }, [apps, q, cat])
  const current = open ? apps.find(a => a.id === open.id) ?? open : null

  return <div className="space-y-5">
    <ErrorLine error={error}/>
    <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
      <Stat label="Apps" value={apps.length} hint="official MCP servers and built-in" icon={<LayoutGrid size={12}/>}/>
      <Stat label="Installed" value={installed.length} hint={installed.length ? installed.map(a => a.name).slice(0, 3).join(', ') : 'none yet'} tone="info" icon={<PlugZap size={12}/>}/>
      <Stat label="Tool calls by agents" value={installed.flatMap(a => a.installed).reduce((n, s) => n + (s.calls || 0), 0)} hint="through MCP" icon={<Eye size={12}/>}/>
      <Stat label="Need attention" value={attention} tone={attention ? 'bad' : 'ok'} hint={attention ? 'sign in or check the key' : 'all good'} icon={<ShieldCheck size={12}/>}/>
    </div>

    {current && <InstallPanel app={current} redirect={data?.redirect_uri ?? ''} onClose={() => setOpen(null)} reload={() => void load()}/>}

    <Section icon={<LayoutGrid size={16}/>} title="Apps"
      subtitle="Connect an app in one click. Most use the vendor's own MCP server: agents get its tools, and every action waits for your OK unless you let read-only tools run on their own. Apps marked “Built in” connect with a read-only token or a webhook."
      right={<div className="os-search w-64"><Search size={15}/><input value={q} onChange={e => setQ(e.target.value)} placeholder="Search apps…"/></div>}>
      <div className="mb-4 flex flex-wrap gap-1.5">
        {['All', ...(data?.categories ?? []), 'Installed'].map(c => {
          const n = c === 'All' ? apps.length : c === 'Installed' ? installed.length : apps.filter(a => a.category === c).length
          return <button key={c} className={`os-chip ${cat === c ? 'os-chip-on' : ''}`} onClick={() => setCat(c)}>{c} <span className="opacity-60">{n}</span></button>
        })}
      </div>
      {shown.length === 0
        ? <div className="rounded-xl border border-dashed border-slate-700 p-6 text-center text-slate-400">{q.trim() ? `No app matches “${q.trim()}”.` : cat === 'Installed' ? 'No apps installed yet. Pick one from All.' : 'No apps here.'}</div>
        : <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
          <More key={cat} first={8} items={shown}>{a => <Tile key={a.id} app={a} onOpen={() => { setOpen(a); window.scrollTo({ top: 0, behavior: 'smooth' }) }}/>}</More>
        </div>}
      <p className="mt-4 text-xs text-slate-500">
        Apps marked “Official” run the vendor's own server. “This Mac” apps start only while an agent uses them; “Cloud” apps talk to the vendor directly.
        Keys and sign-ins are kept in your Mac's Keychain (API Vault). Advanced servers: Connections › MCP servers.
      </p>
    </Section>
    <AppSafetyRules/>
    <div className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-800 p-3 text-sm">
      <MessageCircle size={16} className="text-indigo-300"/>
      <span className="flex-1 text-slate-300">Chat with your agents from Telegram, Discord, WhatsApp or iMessage: set them up in Settings › Chat channels.</span>
      <button className="os-action" onClick={() => openSettingsTab('channels')}>Open Chat channels</button>
    </div>
  </div>
}

function Tile({ app, onOpen }: { app: CatalogApp, onOpen: () => void }) {
  const auths = [...new Set(app.methods.filter(m => m.transport !== 'builtin').map(m => AUTH_LABEL[m.auth ?? 'none']))]
  const where = [...new Set(app.methods.map(m => m.where))]
  return <button onClick={onOpen}
    className="flex flex-col rounded-xl border border-slate-800 bg-slate-950/40 p-4 text-left transition hover:border-slate-600 hover:bg-slate-900/50">
    <div className="flex items-start gap-3">
      <Monogram app={app}/>
      <div className="min-w-0 flex-1">
        <div className="truncate font-semibold">{app.name}</div>
        <div className="truncate text-[11px] uppercase tracking-wide text-slate-500">{app.category} · {app.vendor}</div>
      </div>
      {isOn(app) && <Pill tone="ok"><CheckCircle2 size={11}/> {app.installed.length ? 'Installed' : 'Connected'}</Pill>}
    </div>
    <p className="mt-2 line-clamp-3 flex-1 text-xs leading-relaxed text-slate-400">{app.summary}</p>
    <div className="mt-3 flex flex-wrap gap-1">
      {isOfficial(app) && <Pill tone="violet"><BadgeCheck size={10}/> Official</Pill>}
      {where.map(w => <Pill key={w} tone="info">{w === 'cloud' ? <Cloud size={10}/> : <HardDrive size={10}/>} {w === 'cloud' ? 'Cloud' : w === 'this Mac' ? 'This Mac' : 'Built in'}</Pill>)}
      {auths.map(a => <Pill key={a} tone="off">{a}</Pill>)}
    </div>
  </button>
}

function InstallPanel({ app, redirect, onClose, reload }: { app: CatalogApp, redirect: string, onClose: () => void, reload: () => void }) {
  const methods = app.methods
  const versions = useUpdates(['mcp'], reload)
  const [mid, setMid] = useState(methods[0].id)
  const m = methods.find(x => x.id === mid) ?? methods[0]
  const [inputs, setInputs] = useState<Record<string, string>>({})
  const [secret, setSecret] = useState('')
  const [clientId, setClientId] = useState('')
  const [clientSecret, setClientSecret] = useState('')
  const [access, setAccess] = useState<'ask' | 'read_only'>('read_only')
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<{ ok: boolean, text: string } | null>(null)
  const { error, run } = useError()

  const needsClient = m.auth === 'oauth_client' && !m.has_client
  const ready = m.missing.length === 0
    && (m.auth !== 'token' || secret.trim())
    && (!needsClient || clientId.trim())
    && m.inputs.every(i => (inputs[i.key] ?? '').trim())

  async function install() {
    setBusy(true); setNote(null)
    // open the sign-in window now (inside the click) so the browser does not block it
    const popup = m.auth === 'oauth' || m.auth === 'oauth_client' ? window.open('', '_blank') : null
    await run(async () => {
      try {
        const r = await call(`/app-catalog/${app.id}/install`, { method: 'POST', body: JSON.stringify({
          method: m.id, inputs, secret: secret || null, client_id: clientId || null, client_secret: clientSecret || null, access,
        }) })
        if (r.authorize_url) {
          if (popup) popup.location.href = r.authorize_url
          else window.open(r.authorize_url, '_blank')
          setNote({ ok: true, text: `Finish the sign-in in the new tab. This page updates by itself when ${app.name} is connected.` })
        } else if (r.test?.ok) {
          setNote({ ok: true, text: `${app.name} is installed: ${r.test.tools} tools ready for your agents.` })
        } else {
          setNote({ ok: false, text: `Installed, but the first check failed: ${r.test?.error ?? 'no answer'}. Fix it and press Check.` })
        }
        setSecret(''); setClientSecret('')
      } catch (e) { popup?.close(); throw e }
    })
    setBusy(false); reload()
  }

  return <Section icon={<Monogram app={app} size="h-7 w-7 text-xs"/>} title={app.name} subtitle={app.summary}
    right={<div className="flex gap-2">
      {app.docs && <a className="os-action" href={app.docs} target="_blank" rel="noreferrer"><ExternalLink size={14}/> Docs</a>}
      <button className="os-action" onClick={onClose}><X size={14}/> Close</button></div>}>

    {versions.error && <p className="mb-2 text-xs text-rose-300">{versions.error}</p>}
    {app.installed.length > 0 && <div className="mb-4 grid gap-3 lg:grid-cols-2">
      <More items={app.installed}>{s => <InstalledCard key={s.id} s={s} reload={reload} versions={versions}/>}</More>
    </div>}

    <div className="space-y-3 rounded-xl border border-slate-700/70 bg-slate-950/40 p-4">
      <div className="text-sm font-semibold">{m.transport === 'builtin' ? 'Connect' : app.installed.length ? 'Install another account' : 'Install'}</div>
      {methods.length > 1 && <Segmented value={mid} onChange={v => { setMid(v); setNote(null) }} options={methods.map(x => ({ value: x.id, label: x.label }))}/>}

      {m.transport === 'builtin'
        ? <BuiltinConnect key={m.builtin} type={m.builtin ?? ''} onChange={reload}/>
        : <>
          <div className="flex flex-wrap gap-2 text-xs text-slate-400">
            <Pill tone="info">{m.where === 'cloud' ? <Cloud size={10}/> : <HardDrive size={10}/>} {m.where === 'cloud' ? 'Runs in the cloud at ' + app.vendor : 'Runs on this Mac'}</Pill>
            <Pill tone="off">{AUTH_LABEL[m.auth ?? 'none']}</Pill>
            {m.program && <span className="font-mono text-[11px] text-slate-500">{m.program}</span>}
          </div>
          {m.note && <p className="text-xs leading-relaxed text-slate-300">{m.note}</p>}
          {m.missing.map(x => <div key={x} className="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 p-2 text-xs text-amber-200"><TriangleAlert size={14} className="mt-0.5 shrink-0"/>{x}</div>)}

          <div className="grid gap-3 md:grid-cols-2">
            {m.inputs.map(i => <label key={i.key} className="grid gap-1 text-xs text-slate-400">{i.label}
              <input className="os-field" value={inputs[i.key] ?? ''} placeholder={i.hint} onChange={e => setInputs({ ...inputs, [i.key]: e.target.value })}/>
              {i.kind === 'folder' && <span className="text-[11px] text-slate-500">Full path on this Mac. Agents can reach this folder only.</span>}
            </label>)}

            {m.auth === 'token' && <label className="grid gap-1 text-xs text-slate-400 md:col-span-2">{m.secret_label ?? 'API key'}
              <input className="os-field font-mono" type="password" autoComplete="off" value={secret} placeholder={m.secret_hint} onChange={e => setSecret(e.target.value)}/>
              <span className="flex flex-wrap items-center gap-2 text-[11px] text-slate-500"><Lock size={11}/> Saved in your Mac's Keychain, never in a file.
                {m.secret_url && <a className="text-indigo-300 underline" href={m.secret_url} target="_blank" rel="noreferrer">Get a key</a>}</span>
            </label>}

            {m.auth === 'oauth_client' && <div className="space-y-2 md:col-span-2">
              <p className="text-xs leading-relaxed text-slate-300">{m.client_help}
                {m.client_url && <> <a className="text-indigo-300 underline" href={m.client_url} target="_blank" rel="noreferrer">How to create it</a></>}</p>
              <CopyLine label="Redirect address to add" value={redirect}/>
              {m.has_client && <p className="text-xs text-emerald-300">Your saved client is used. Paste a new one only to replace it.</p>}
              <div className="grid gap-3 md:grid-cols-2">
                <label className="grid gap-1 text-xs text-slate-400">Client ID
                  <input className="os-field font-mono" value={clientId} onChange={e => setClientId(e.target.value)} placeholder="1234-abc.apps.googleusercontent.com"/></label>
                <label className="grid gap-1 text-xs text-slate-400">Client secret
                  <input className="os-field font-mono" type="password" autoComplete="off" value={clientSecret} onChange={e => setClientSecret(e.target.value)}/></label>
              </div>
            </div>}

            {m.auth === 'oauth' && <p className="text-xs leading-relaxed text-slate-400 md:col-span-2">
              A new tab opens at {app.vendor}. Sign in and allow access; you come back here automatically. Finish it in a browser on this Mac.</p>}
          </div>

          <div className="space-y-1">
            <div className="text-xs text-slate-400">What agents may do</div>
            <Segmented value={access} onChange={setAccess} options={[
              { value: 'read_only', label: 'Read-only tools run on their own' },
              { value: 'ask', label: 'Ask me before every action' },
            ]}/>
            <div className="text-[11px] text-slate-500">{access === 'read_only'
              ? 'Tools the server marks as read-only (search, read, list) run without asking. Anything that changes data waits in Approvals.'
              : 'Every tool call waits for your OK in Approvals.'}</div>
          </div>

          <ErrorLine error={error}/>
          {note && <div className={`text-xs ${note.ok ? 'text-emerald-300' : 'text-rose-300'}`}>{note.text}</div>}
          <button className="os-primary" disabled={busy || !ready} onClick={() => void install()}>
            {m.auth === 'oauth' || m.auth === 'oauth_client' ? <LogIn size={14}/> : <PlugZap size={14}/>}
            {busy ? 'Installing…' : m.auth === 'oauth' || m.auth === 'oauth_client' ? `Install and sign in to ${app.vendor}` : `Install ${app.name}`}
          </button>
        </>}
    </div>
  </Section>
}

function CopyLine({ label, value }: { label: string, value: string }) {
  const [done, setDone] = useState(false)
  return <div className="flex flex-wrap items-center gap-2 text-xs">
    <span className="text-slate-400">{label}:</span>
    <code className="rounded bg-slate-900 px-2 py-1 font-mono text-slate-200">{value}</code>
    <button className="os-action" onClick={() => { void navigator.clipboard?.writeText(value); setDone(true); setTimeout(() => setDone(false), 1500) }}>
      <Copy size={12}/> {done ? 'Copied' : 'Copy'}</button>
  </div>
}

function ago(iso: string | null) {
  if (!iso) return 'never'
  const s = (Date.now() - new Date(iso).getTime()) / 1000
  return s < 60 ? 'just now' : s < 3600 ? `${Math.round(s / 60)} min ago` : s < 86400 ? `${Math.round(s / 3600)} h ago` : new Date(iso).toLocaleDateString()
}

function InstalledCard({ s, reload, versions }: { s: Installed, reload: () => void, versions: Updates }) {
  const [busy, setBusy] = useState(false)
  const { error, run } = useError()
  const put = (body: object) => run(async () => { await call(`/app-catalog/installed/${s.id}`, { method: 'PUT', body: JSON.stringify(body) }); reload() })
  async function check() {
    setBusy(true)
    await run(async () => { const r = await call(`/app-catalog/installed/${s.id}/test`, { method: 'POST' }); if (!r.ok) throw new Error(r.error) })
    setBusy(false); reload()
  }
  async function signIn() {
    const popup = window.open('', '_blank')
    await run(async () => {
      try {
        const r = await call(`/app-catalog/installed/${s.id}/sign-in`, { method: 'POST' })
        if (popup) popup.location.href = r.authorize_url
      } catch (e) { popup?.close(); throw e }
    })
  }
  return <div className={`rounded-xl border p-3 ${s.enabled ? 'border-slate-700 bg-slate-900/40' : 'border-slate-800 bg-slate-950/30 opacity-70'}`}>
    <div className="flex items-center gap-2">
      <span className="font-semibold">{s.name}</span>{status(s)}
      <span className="flex-1"/>
      <Toggle on={s.enabled} label={s.enabled ? 'Switch off' : 'Switch on'} onChange={v => void put({ enabled: v })}/>
    </div>
    <div className="mt-1 text-xs text-slate-500">{s.auth === 'oauth' ? 'Signed in' : s.has_secret ? 'API key in Keychain' : 'No account'} · checked {ago(s.last_check)} · {s.calls} calls · {s.trusted.length} tools run without asking</div>
    {s.last_error && <div className="mt-1 text-xs text-rose-300">{s.last_error}</div>}
    {versions.find(`mcp:${s.id}`) && <div className="mt-2"><UpdateLine i={versions.find(`mcp:${s.id}`)} u={versions}/></div>}
    <div className="mt-2"><Segmented value={s.trust_read_only ? 'read_only' : 'ask'} onChange={v => void put({ access: v })}
      options={[{ value: 'read_only', label: 'Read-only on their own' }, { value: 'ask', label: 'Always ask' }]}/></div>
    <ErrorLine error={error}/>
    <div className="mt-2 flex flex-wrap gap-2">
      <button className="os-action" disabled={busy} onClick={() => void check()}><RefreshCw size={13}/> {busy ? 'Checking…' : 'Check'}</button>
      {s.auth === 'oauth' && <button className="os-action" onClick={() => void signIn()}><KeyRound size={13}/> Sign in again</button>}
      <ConfirmButton danger question={`Remove ${s.name} and delete its key or sign-in?`} onConfirm={() => void run(async () => {
        await call(`/app-catalog/installed/${s.id}`, { method: 'DELETE' }); reload()
      })}><Trash2 size={13}/> Remove</ConfirmButton>
    </div>
  </div>
}
