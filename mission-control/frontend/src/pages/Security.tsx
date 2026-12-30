// Phase 3 (164): Connections, API Vault and Security center.
import { McpServers } from '../components/McpServers'
import { McpServerCard } from '../components/McpServerCard'
import { MaskingPanel } from '../components/MaskingPanel'
import { EngineInstaller } from '../components/EngineInstaller'
import { CheckButton, UpdateLine, useUpdates } from '../components/Updates'
import { useCallback, useEffect, useRef, useState } from 'react'
import {
  Plug, KeyRound, Shield, Plus, Trash2, Activity, CheckCircle2,
  AlertTriangle, Pencil, Save, X, RefreshCw, Lock, Users, Wifi, Download,
  Search, Globe, Server, Play, ExternalLink, Terminal, LogIn, Copy, FolderCog,
} from 'lucide-react'
import { ensureSession } from '../lib/session'
import { openSettingsTab } from '../lib/nav'
import { AuditLog } from './AuditLog'
import { More } from '../components/More'
import { Toggle } from '../components/ui'

async function call(path: string, init: RequestInit = {}) {
  await ensureSession()
  const r = await fetch('/api/v1' + path, {
    ...init,
    cache: 'no-store',
    headers: init.body ? { 'Content-Type': 'application/json' } : {},
  })
  if (r.status === 204) return {}
  const data = await r.json().catch(() => ({}))
  if (!r.ok) {
    throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${r.status}`)
  }
  return data
}

function useError() {
  const [error, setError] = useState('')
  const run = useCallback(async (fn: () => Promise<void>) => {
    setError('')
    try { await fn() } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }, [])
  return { error, run }
}

function ErrorLine({ error }: { error: string }) {
  return error
    ? <div className="rounded-lg border border-rose-800 bg-rose-950/30 p-2 text-sm text-rose-300">{error}</div>
    : null
}

const TYPE_LABEL: Record<string, string> = {
  ollama: 'Ollama',
  lmstudio: 'LM Studio',
  openai_compatible: 'OpenAI compatible (vLLM, llama.cpp, another Splash…)',
  openai: 'OpenAI API',
  anthropic: 'Anthropic API',
  gemini: 'Google Gemini API',
  xai: 'xAI Grok API',
  groq: 'Groq API (fast hosted open models)',
  openrouter: 'OpenRouter (many models, one key)',
  hermes: 'Hermes Agent (Nous Research, on this Mac)',
  openclaw: 'OpenClaw (agent gateway on this Mac)',
  cli: 'Command line tool (any AI CLI)',
}
const KEY_LINKS: Record<string, string> = {
  openai: 'https://platform.openai.com/api-keys', anthropic: 'https://console.anthropic.com/settings/keys',
  gemini: 'https://aistudio.google.com/apikey', xai: 'https://console.x.ai', groq: 'https://console.groq.com/keys',
  openrouter: 'https://openrouter.ai/keys',
}
const GATEWAY_HELP: Record<string, { steps: string, key: string, docs: string }> = {
  hermes: {
    steps: 'In ~/.hermes/.env set API_SERVER_ENABLED=true and API_SERVER_KEY=<a long random text>, then run: hermes gateway',
    key: 'Save the same API_SERVER_KEY in the API Vault below and pick it here.',
    docs: 'https://hermesagent.com/docs/user-guide/features/api-server',
  },
  openclaw: {
    steps: 'In the OpenClaw config turn on gateway.http.endpoints.chatCompletions.enabled, then start the OpenClaw gateway (port 18789).',
    key: 'Save your gateway token (gateway.auth.token or OPENCLAW_GATEWAY_TOKEN) in the API Vault below and pick it here. Model: openclaw/default or openclaw/<agent>.',
    docs: 'https://docs.openclaw.ai/gateway/openai-http-api',
  },
}
type CliTemplate = { name: string, command: string, args: string[], output: string, json_field: string, install: string, login: string, docs: string }

type Connection = {
  id: string
  name: string
  type: string
  base_url: string
  secret_ref?: string | null
  local: boolean
  enabled: boolean
  models: string[]
  default_model?: string | null
  provider: string
  command?: string | null
  args?: string[]
  output?: string
  json_field?: string | null
}

type Health = { provider: string, name: string, local: boolean, ok: boolean, models?: number, latency_ms?: number, error?: string }

type Secret = { name: string, masked: string, description?: string, updated_at?: string, agents?: string[] }

/** Agents that get this secret as an environment variable in their sandboxed commands. */
function SecretAgents({ s, agents, onSaved }: { s: Secret, agents: { id: string, name: string }[], onSaved: () => void }) {
  const [open, setOpen] = useState(false)
  const [err, setErr] = useState('')
  if (/^(app|mcp|notify)-/.test(s.name)) return <span className="text-[11px] text-slate-600">used by its app / server</span>
  const chosen = s.agents ?? []
  const env = s.name.toUpperCase().replace(/[^A-Z0-9]+/g, '_').replace(/^_+|_+$/g, '')
  const toggle = async (id: string) => {
    setErr('')
    try {
      await call(`/vault/${encodeURIComponent(s.name)}/agents`, { method: 'PUT', body: JSON.stringify({ agents: chosen.includes(id) ? chosen.filter(x => x !== id) : [...chosen, id] }) })
      onSaved()
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)) }
  }
  return <div className="text-[11px]">
    <button className="text-left text-slate-400 hover:text-indigo-300" onClick={() => setOpen(!open)}
      title={`Shared agents get $${env} in their sandboxed commands; those commands always wait for your OK.`}>
      {chosen.length ? `Agents: ${chosen.map(id => agents.find(a => a.id === id)?.name ?? id).join(', ')}` : 'No agent'} ✎</button>
    {open && <div className="mt-1 flex max-w-md flex-wrap gap-1">
      {agents.map(a => <button key={a.id} className={`os-chip ${chosen.includes(a.id) ? 'os-chip-on' : ''}`} onClick={() => void toggle(a.id)}>
        {chosen.includes(a.id) ? '✓ ' : ''}{a.name}</button>)}
      <span className="w-full text-slate-500">They see it as ${env}. Output never shows the value, and their commands always wait for your OK.</span>
      {err && <span className="w-full text-rose-300">{err}</span>}
    </div>}
  </div>
}

const emptyForm = {
  name: '', type: 'ollama', base_url: '', secret_ref: '', default_model: '',
  models: '', enabled: true, command: '', args: '', output: 'plain', json_field: '',
}

export function ConnectionsManager() {
  const [items, setItems] = useState<Connection[]>([])
  const [urls, setUrls] = useState<Record<string, string>>({})
  const [templates, setTemplates] = useState<Record<string, CliTemplate>>({})
  const [secrets, setSecrets] = useState<Secret[]>([])
  const [health, setHealth] = useState<Health[]>([])
  const [form, setForm] = useState(emptyForm)
  const [editing, setEditing] = useState<string | null>(null)
  const [open, setOpen] = useState(false)
  const [tests, setTests] = useState<Record<string, string>>({})
  const { error, run } = useError()

  const load = useCallback(() => run(async () => {
    const [c, v] = await Promise.all([call('/connections'), call('/vault')])
    setItems(c.connections)
    setUrls(c.default_urls)
    setTemplates(c.cli_templates ?? {})
    setSecrets(v.secrets)
  }), [run])

  const checkAll = useCallback(() => run(async () => {
    setHealth((await call('/connections/health')).providers)
  }), [run])

  useEffect(() => { void load(); void checkAll() }, [load, checkAll])

  function startEdit(c?: Connection) {
    setOpen(true)
    setEditing(c?.id ?? null)
    setForm(c ? {
      name: c.name, type: c.type, base_url: c.base_url,
      secret_ref: c.secret_ref ?? '', default_model: c.default_model ?? '',
      models: c.models.join(', '), enabled: c.enabled,
      command: c.command ?? '', args: JSON.stringify(c.args ?? []), output: c.output ?? 'plain', json_field: c.json_field ?? '',
    } : emptyForm)
  }

  function submit() {
    void run(async () => {
      const body = {
        name: form.name.trim(),
        type: form.type,
        base_url: form.base_url.trim() || null,
        secret_ref: form.secret_ref || null,
        default_model: form.default_model.trim() || null,
        models: form.models.split(',').map(s => s.trim()).filter(Boolean),
        enabled: form.enabled,
        ...(form.type === 'cli' ? {
          base_url: null, secret_ref: null, command: form.command.trim(),
          args: form.args.trim() ? JSON.parse(form.args) : [], output: form.output, json_field: form.json_field.trim() || null,
        } : {}),
      }
      await call(editing ? `/connections/${editing}` : '/connections', {
        method: editing ? 'PUT' : 'POST', body: JSON.stringify(body),
      })
      setOpen(false)
      await load()
      await checkAll()
    })
  }

  function remove(c: Connection) {
    if (!confirm(`Delete connection "${c.name}"?`)) return
    void run(async () => { await call(`/connections/${c.id}`, { method: 'DELETE' }); await load() })
  }

  function test(c: Connection) {
    void run(async () => {
      setTests(t => ({ ...t, [c.id]: 'testing…' }))
      const r = await call(`/connections/${c.id}/test`, { method: 'POST' })
      setTests(t => ({
        ...t,
        [c.id]: r.ok ? `OK, ${r.models} models, ${r.latency_ms} ms` : `Failed: ${r.error}`,
      }))
    })
  }

  const needsKey = form.type in KEY_LINKS
  const isCli = form.type === 'cli'
  const applyTemplate = (t: CliTemplate) => setForm({ ...form, name: form.name || t.name, command: t.command,
    args: JSON.stringify(t.args), output: t.output, json_field: t.json_field })

  return <div className="space-y-5">
    <ErrorLine error={error}/>
    <section className="os-panel p-5">
      <div className="mb-3 flex items-center justify-between">
        <h2 className="flex items-center gap-2 font-semibold"><Activity size={17}/> Provider health</h2>
        <button className="os-action" onClick={() => void checkAll()}><RefreshCw size={14}/> Check</button>
      </div>
      <table className="w-full text-left text-sm">
        <thead className="text-xs text-slate-400"><tr><th className="py-1">Provider</th><th>Where</th><th>Status</th><th>Models</th><th>Latency</th></tr></thead>
        <tbody>
          <More as="tr" items={health}>{h => <tr key={h.provider} className="border-t border-slate-800">
            <td className="py-2">{h.name}</td>
            <td>{h.local ? 'local' : 'cloud'}</td>
            <td>{h.ok
              ? <span className="flex items-center gap-1 text-emerald-400"><CheckCircle2 size={14}/> OK</span>
              : <span className="flex items-center gap-1 text-amber-400"><AlertTriangle size={14}/> {h.error}</span>}</td>
            <td>{h.models ?? '—'}</td>
            <td>{h.latency_ms != null ? `${h.latency_ms} ms` : '—'}</td>
          </tr>}</More>
        </tbody>
      </table>
    </section>

    <SubscriptionClis onChange={() => void checkAll()}/>
    <EngineInstaller/>

    <McpServers/>
    <McpServerCard/>

    <section className="os-panel p-5">
      <div className="mb-3 flex items-center justify-between">
        <h2 className="flex items-center gap-2 font-semibold"><Plug size={17}/> Connections</h2>
        <button className="os-action" onClick={() => startEdit()}><Plus size={14}/> Add connection</button>
      </div>
      <p className="mb-3 text-xs text-slate-400">
        Extra AI providers next to Splash: Ollama, LM Studio, OpenAI, Anthropic or any OpenAI compatible server.
        They appear in Ask AI. Loopback and LAN addresses count as local; everything else is cloud and follows the
        privacy policies in Security. API keys live in the API Vault (macOS Keychain).
      </p>

      {open && <div className="mb-4 grid gap-2 rounded-lg border border-slate-700 p-3 text-sm md:grid-cols-2">
        <label className="grid gap-1">Name
          <input className="os-field" value={form.name} onChange={e => setForm({ ...form, name: e.target.value })}/></label>
        <label className="grid gap-1">Type
          <select className="os-field" value={form.type} onChange={e => setForm({ ...form, type: e.target.value })}>
            {Object.entries(TYPE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select></label>
        {!isCli && <label className="grid gap-1">Base URL
          <input className="os-field" placeholder={urls[form.type] ?? 'http://host:port/v1'} value={form.base_url}
            onChange={e => setForm({ ...form, base_url: e.target.value })}/></label>}
        {!isCli && <label className="grid gap-1">API key (from API Vault){needsKey ? ' *' : ''}
          <select className="os-field" value={form.secret_ref} onChange={e => setForm({ ...form, secret_ref: e.target.value })}>
            <option value="">none</option>
            {secrets.map(s => <option key={s.name} value={s.name}>{s.name} ({s.masked})</option>)}
          </select>
          {KEY_LINKS[form.type] && <a className="text-xs text-indigo-300 hover:underline" href={KEY_LINKS[form.type]} target="_blank" rel="noreferrer">Get a key, then save it in the API Vault tab</a>}
        </label>}
        {GATEWAY_HELP[form.type] && <div className="grid gap-1 rounded-lg border border-violet-900 bg-violet-950/20 p-3 text-xs text-slate-300 md:col-span-2">
          <div><b>1.</b> {GATEWAY_HELP[form.type].steps}</div>
          <div><b>2.</b> {GATEWAY_HELP[form.type].key}</div>
          <div className="text-amber-300">It runs its own tools and may call cloud models, so Mac Local AI OS treats it as cloud: secrets are masked before it sees them.</div>
          <a className="text-indigo-300 hover:underline" href={GATEWAY_HELP[form.type].docs} target="_blank" rel="noreferrer">Setup guide</a>
        </div>}
        {isCli && <div className="grid gap-2 rounded-lg border border-slate-800 p-3 md:col-span-2">
          {Object.keys(templates).length > 0 && <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400">Start from:
            {Object.entries(templates).map(([k, t]) => <button key={k} className="os-chip" onClick={() => applyTemplate(t)}>{t.name}</button>)}
          </div>}
          {Object.values(templates).filter(t => t.command === form.command).map(t => <div key={t.command} className="text-xs text-slate-400">
            Install: <code className="text-slate-300">{t.install}</code> · then run <code className="text-slate-300">{t.login}</code> once in Terminal to sign in with your account ·
            {' '}<a className="text-indigo-300 hover:underline" href={t.docs} target="_blank" rel="noreferrer">docs</a></div>)}
          <div className="grid gap-2 md:grid-cols-2">
            <label className="grid gap-1">Command
              <input className="os-field font-mono" placeholder="mycli" value={form.command} onChange={e => setForm({ ...form, command: e.target.value })}/></label>
            <label className="grid gap-1">Output
              <select className="os-field" value={form.output} onChange={e => setForm({ ...form, output: e.target.value })}>
                <option value="plain">Plain text</option><option value="json">JSON</option>
              </select></label>
            <label className="grid gap-1 md:col-span-2">Arguments (JSON list; {'{prompt}'}, {'{model}'}, {'{system}'} are filled in; without {'{prompt}'} the prompt goes to stdin)
              <input className="os-field font-mono text-xs" placeholder='["-p", "{prompt}"]' value={form.args} onChange={e => setForm({ ...form, args: e.target.value })}/></label>
            {form.output === 'json' && <label className="grid gap-1">Answer field in the JSON
              <input className="os-field font-mono" placeholder="text" value={form.json_field} onChange={e => setForm({ ...form, json_field: e.target.value })}/></label>}
          </div>
          <p className="text-xs text-slate-500">Runs with your own sign-in of that tool (API key variables are removed), in its own empty folder. Counts as a cloud engine, so secret masking and privacy policies apply. Can only be added on this Mac.</p>
        </div>}
        <label className="grid gap-1">Default model (optional)
          <input className="os-field" value={form.default_model} onChange={e => setForm({ ...form, default_model: e.target.value })}/></label>
        <label className="grid gap-1">Fixed model list (leave empty to always show the live list)
          <input className="os-field" value={form.models} onChange={e => setForm({ ...form, models: e.target.value })}/></label>
        <label className="flex items-center gap-2"><input type="checkbox" checked={form.enabled}
          onChange={e => setForm({ ...form, enabled: e.target.checked })}/> Enabled</label>
        <div className="flex justify-end gap-2">
          <button className="os-action" onClick={() => setOpen(false)}><X size={14}/> Cancel</button>
          <button className="os-action" disabled={!form.name.trim()} onClick={submit}><Save size={14}/> Save</button>
        </div>
      </div>}

      {items.length === 0 && <p className="text-sm text-slate-500">No connections yet.</p>}
      <div className="grid gap-2">
        <More items={items}>{c => <div key={c.id} className="flex flex-wrap items-center gap-3 rounded-lg border border-slate-800 p-3 text-sm">
          <div className="min-w-48 flex-1">
            <div className="font-medium">{c.name} {!c.enabled && <span className="text-xs text-slate-500">(disabled)</span>}</div>
            <div className="text-xs text-slate-400">{TYPE_LABEL[c.type] ?? c.type} · {c.base_url} · {c.local ? 'local' : 'cloud'}{c.secret_ref ? ` · key: ${c.secret_ref}` : ''}</div>
            {tests[c.id] && <div className="text-xs text-slate-300">{tests[c.id]}</div>}
          </div>
          <button className="os-action" onClick={() => test(c)}><Activity size={14}/> Test</button>
          <button className="os-action" onClick={() => startEdit(c)}><Pencil size={14}/> Edit</button>
          <button className="os-action" onClick={() => remove(c)}><Trash2 size={14}/></button>
        </div>}</More>
      </div>
    </section>
  </div>
}

// ---- Claude Code / Codex with your own subscription login ----------------------------

type Cli = {
  id: string, name: string, binary: string, installed: boolean, path: string | null, custom_path: string,
  version?: string | null, signed_in: boolean, how?: string, message: string,
  state: 'ready' | 'signed_out' | 'not_installed' | 'api_key' | 'unknown' | 'failing',
  login_command: string, install_command: string, docs: string, chat_only?: boolean,
  model_list?: { checked_at?: number | null, error?: string | null },
}

function ago(at: number) {
  const min = Math.max(0, Math.round((Date.now() / 1000 - at) / 60))
  if (min < 1) return 'just now'
  if (min < 60) return `${min} min ago`
  if (min < 48 * 60) return `${Math.round(min / 60)} h ago`
  return `${Math.round(min / 1440)} days ago`
}

const CLI_BLURB: Record<string, string> = {
  claude_code: 'Uses your Claude Pro / Max plan through the official Claude Code app. No API key.',
  codex: 'Uses your ChatGPT plan (Plus, Pro, Business) through the official Codex app. No API key.',
  antigravity: 'Uses your Google account (free tier, Google AI Pro or Ultra) through Google\'s official Antigravity CLI (agy). To sign in, run agy once in Terminal. No API key.',
  grok: 'Uses your Grok or X account through xAI\'s official Grok Build app. Works best with SuperGrok; free accounts run out quickly. No API key.',
}

const CLI_TERMS: Record<string, string> = {
  claude_code: 'https://code.claude.com/docs/en/legal-and-compliance',
  codex: 'https://openai.com/policies/row-terms-of-use/',
  antigravity: 'https://antigravity.google/terms',
  grok: 'https://x.ai/legal/terms-of-service',
}

function SubscriptionClis({ onChange }: { onChange: () => void }) {
  const [clis, setClis] = useState<Cli[]>([])
  const [waiting, setWaiting] = useState<Record<string, number>>({})
  const [pathEdit, setPathEdit] = useState<Record<string, string | undefined>>({})
  const [note, setNote] = useState<Record<string, string>>({})
  const [testing, setTesting] = useState<Record<string, boolean>>({})
  const [updating, setUpdating] = useState<Record<string, boolean>>({})
  const [asking, setAsking] = useState(false)   // the Antigravity warning is open
  const [tested, setTested] = useState<Record<string, { ok: boolean, text: string }>>({})
  const { error, run } = useError()
  const changed = useRef(onChange)
  useEffect(() => { changed.current = onChange }, [onChange])

  const load = useCallback(() => run(async () => { setClis((await call('/connections/cli')).clis) }), [run])
  useEffect(() => { void load() }, [load])
  const versions = useUpdates(['cli'], load)

  // after "Sign in" / "Install": look again every 4 s for up to 5 minutes
  const active = Object.keys(waiting).length > 0
  useEffect(() => {
    if (!active) return
    const t = window.setInterval(async () => {
      try {
        const list: Cli[] = (await call('/connections/cli')).clis
        setClis(list)
        setWaiting(w => {
          const next = { ...w }
          for (const [id, until] of Object.entries(w)) {
            const c = list.find(x => x.id === id)
            if (Date.now() > until || (c && c.state === 'ready')) delete next[id]
          }
          if (Object.keys(next).length !== Object.keys(w).length) changed.current()
          return next
        })
      } catch { /* keep trying */ }
    }, 4000)
    return () => window.clearInterval(t)
  }, [active])

  function terminal(c: Cli, action: 'login' | 'install') {
    void run(async () => {
      const r = await call(`/connections/cli/${c.id}/terminal`, { method: 'POST', body: JSON.stringify({ action }) })
      setNote(n => ({ ...n, [c.id]: action === 'login'
        ? 'Terminal is open. Finish the sign-in in your browser; this card updates by itself.'
        : `Terminal is installing it (${r.command}). This card updates by itself when it is done.` }))
      setWaiting(w => ({ ...w, [c.id]: Date.now() + 5 * 60_000 }))
    })
  }

  function test(c: Cli) {
    void run(async () => {
      setTesting(t => ({ ...t, [c.id]: true }))
      try {
        const r = await call(`/connections/cli/${c.id}/test`, { method: 'POST' })
        setClis(list => list.map(x => x.id === c.id ? r.status : x))
        setTested(t => ({ ...t, [c.id]: { ok: r.ok, text: r.ok ? `Answered in ${r.seconds} s: ${r.reply || 'OK'}` : r.error } }))
        onChange()
      } finally { setTesting(t => ({ ...t, [c.id]: false })) }
    })
  }

  function updateModels(c: Cli) {
    void run(async () => {
      setUpdating(t => ({ ...t, [c.id]: true }))
      try {
        const r = await call(`/connections/cli/${c.id}/models`, { method: 'POST' })
        setClis(list => list.map(x => x.id === c.id ? r.status : x))
        onChange()
      } finally { setUpdating(t => ({ ...t, [c.id]: false })) }
    })
  }

  function allowAgents(c: Cli, allowed: boolean) {
    void run(async () => {
      const r = await call('/connections/cli/antigravity/agents', { method: 'PUT', body: JSON.stringify({ allowed, warning_accepted: allowed }) })
      setAsking(false)
      setClis(list => list.map(x => x.id === c.id ? r.status : x))
      onChange()
    })
  }

  function savePath(c: Cli) {
    void run(async () => {
      const st: Cli = await call(`/connections/cli/${c.id}`, { method: 'PUT', body: JSON.stringify({ path: pathEdit[c.id] ?? '' }) })
      setClis(list => list.map(x => x.id === c.id ? st : x))
      setPathEdit(p => ({ ...p, [c.id]: undefined }))
      onChange()
    })
  }

  const tone = (s: Cli['state']) => s === 'ready' ? 'text-emerald-300 bg-emerald-500/15 border-emerald-700'
    : s === 'unknown' ? 'text-sky-300 bg-sky-500/15 border-sky-700' : s === 'failing' ? 'text-rose-300 bg-rose-500/15 border-rose-700' : 'text-amber-300 bg-amber-500/15 border-amber-700'
  const label = { ready: 'Connected', signed_out: 'Sign in needed', not_installed: 'Not installed', api_key: 'Uses an API key', unknown: 'Installed', failing: 'Not working' }

  return <section className="os-panel p-5">
    <div className="mb-1 flex items-center justify-between">
      <h2 className="flex items-center gap-2 font-semibold"><LogIn size={17}/> Your AI subscriptions</h2>
      <div className="flex flex-wrap gap-2">
        <CheckButton u={versions}/>
        <button className="os-action" onClick={() => void load()}><RefreshCw size={14}/> Check again</button>
      </div>
    </div>
    <p className="mb-4 text-xs text-slate-400">
      Claude Code, Codex, Antigravity and Grok Build run on this Mac with the account you sign in to in their own official apps. Test sends one tiny question to check that the sign-in really works.
      Mac Local AI OS never sees or stores your password or a key; it only starts the app for each answer.
    </p>
    <p className="mb-4 rounded-lg border border-slate-700 bg-slate-900/60 p-3 text-xs text-slate-300">
      You use your own subscription, for yourself, under the provider's terms and limits. Do not share one subscription between people.
      For heavy or 24/7 automation use an API key or a local model.
    </p>
    <ErrorLine error={error || versions.error}/>
    <div className="grid gap-3 lg:grid-cols-2">
      {clis.map(c => <div key={c.id} className="rounded-lg border border-slate-800 bg-slate-950/40 p-4">
        <div className="flex items-start justify-between gap-2">
          <div>
            <div className="font-semibold">{c.name}</div>
            <div className="text-xs text-slate-400">{CLI_BLURB[c.id]}</div>
          </div>
          <span className={`shrink-0 rounded-full border px-2 py-0.5 text-xs ${tone(c.state)}`}>
            {waiting[c.id] && c.state !== 'ready' ? 'Waiting…' : label[c.state]}</span>
        </div>
        <div className="mt-3 space-y-1 text-xs text-slate-300">
          <div>{c.message}</div>
          {c.path && <div className="text-slate-500">Program: <span className="font-mono">{c.path}</span>{c.version && !versions.find(`cli:${c.id}`) ? ` · ${c.version}` : ''}</div>}
          {c.installed && <div className="text-slate-500">Model list: {c.model_list?.checked_at ? `checked ${ago(c.model_list.checked_at)}, updates by itself every 3 hours` : 'not checked yet'}
            {c.model_list?.error && <span className="text-amber-300"> · last check failed: {c.model_list.error}</span>}</div>}
          {tested[c.id] && <div className={tested[c.id].ok ? 'text-emerald-300' : 'text-rose-300'}>{tested[c.id].text}</div>}
          {note[c.id] && c.state !== 'ready' && <div className="rounded border border-sky-800 bg-sky-950/40 p-2 text-sky-200">{note[c.id]}</div>}
        </div>
        {versions.find(`cli:${c.id}`) && <div className="mt-3 rounded-lg border border-slate-800 p-2.5"><UpdateLine i={versions.find(`cli:${c.id}`)} u={versions}/></div>}
        <div className="mt-3 flex flex-wrap gap-2">
          {c.state === 'not_installed' && <button className="os-action" onClick={() => terminal(c, 'install')}><Download size={14}/> Install</button>}
          {c.installed && c.state !== 'ready' && <button className="os-action" onClick={() => terminal(c, 'login')}><LogIn size={14}/> Sign in</button>}
          {c.state === 'ready' && <button className="os-action" onClick={() => terminal(c, 'login')}><LogIn size={14}/> Switch account</button>}
          {c.installed && <button className="os-action" disabled={testing[c.id]} onClick={() => test(c)}>
            <RefreshCw size={14} className={testing[c.id] ? 'animate-spin' : ''}/> {testing[c.id] ? 'Testing…' : 'Test'}</button>}
          {c.installed && <button className="os-action" disabled={updating[c.id]} onClick={() => updateModels(c)}>
            <RefreshCw size={14} className={updating[c.id] ? 'animate-spin' : ''}/> {updating[c.id] ? 'Updating…' : 'Update models'}</button>}
          <button className="os-action" onClick={() => setPathEdit(p => ({ ...p, [c.id]: p[c.id] === undefined ? (c.custom_path || c.path || '') : undefined }))}>
            <FolderCog size={14}/> Program location</button>
          <a className="os-action" href={c.docs} target="_blank" rel="noreferrer"><ExternalLink size={14}/> Help</a>
          {CLI_TERMS[c.id] && <a className="os-action" href={CLI_TERMS[c.id]} target="_blank" rel="noreferrer"><ExternalLink size={14}/> Provider's terms</a>}
        </div>
        {c.state === 'not_installed' && <div className="mt-3 text-xs text-slate-400">
          Install opens Terminal with the official installer:
          <div className="mt-1 flex items-center gap-2 rounded bg-slate-900 px-2 py-1 font-mono text-slate-200">
            <Terminal size={12}/><span className="flex-1 truncate">{c.install_command}</span>
            <button aria-label="Copy" onClick={() => void navigator.clipboard?.writeText(c.install_command)}><Copy size={12}/></button>
          </div>
        </div>}
        {c.state === 'api_key' && <div className="mt-3 text-xs text-amber-300">
          This app is signed in with an API key, which is billed per use. Click Switch account and pick your subscription to use your plan instead.</div>}
        {c.id === 'antigravity' && <details className="mt-3 text-xs text-slate-400" open={c.chat_only === false}>
          <summary className="cursor-pointer">Advanced: {c.chat_only === false ? 'agents may use it' : 'answers in chats only'}</summary>
          <div className="mt-2 flex items-start gap-2">
            <Toggle on={c.chat_only === false} onChange={v => v ? setAsking(true) : allowAgents(c, false)} label="Allow Antigravity in agents"/>
            <span><span className="text-slate-200">Allow Antigravity in agents</span><br/>
              <span className="text-amber-300">Google's terms may not allow this. Your Antigravity account could be blocked. Use at your own risk.</span></span>
          </div>
          {asking && c.chat_only !== false && <div className="mt-2 flex flex-wrap items-center gap-2 rounded-lg border border-amber-700 bg-amber-950/30 p-2.5">
            <span className="flex-1 text-amber-200">Turn it on anyway? The audit log keeps the date and that you accepted this warning.</span>
            <button className="os-action" onClick={() => allowAgents(c, true)}>I understand, turn on</button>
            <button className="os-action" onClick={() => setAsking(false)}>Cancel</button>
          </div>}
        </details>}
        {pathEdit[c.id] !== undefined && <div className="mt-3 flex gap-2">
          <input className="os-field flex-1 font-mono text-xs" value={pathEdit[c.id]} placeholder={`/opt/homebrew/bin/${c.binary} (empty = find it automatically)`}
            onChange={e => setPathEdit(p => ({ ...p, [c.id]: e.target.value }))}/>
          <button className="os-action" onClick={() => savePath(c)}><Save size={14}/> Save</button>
        </div>}
      </div>)}
    </div>
  </section>
}

export function VaultManager() {
  const [secrets, setSecrets] = useState<Secret[]>([])
  const [backend, setBackend] = useState('')
  const [name, setName] = useState('')
  const [value, setValue] = useState('')
  const [description, setDescription] = useState('')
  const [agents, setAgents] = useState<{ id: string, name: string }[]>([])
  const [asking, setAsking] = useState<string | null>(null)
  const { error, run } = useError()

  const load = useCallback(() => run(async () => {
    const v = await call('/vault')
    setSecrets(v.secrets)
    setBackend(v.backend)
    setAgents((await call('/agents')).agents ?? [])
  }), [run])

  useEffect(() => { void load() }, [load])

  function save() {
    void run(async () => {
      const n = name.trim().toLowerCase()
      await call(`/vault/${encodeURIComponent(n)}`, {
        method: 'PUT', body: JSON.stringify({ name: n, value, description }),
      })
      setName(''); setValue(''); setDescription('')
      await load()
    })
  }

  function remove(s: Secret) {
    setAsking(null)
    void run(async () => { await call(`/vault/${s.name}`, { method: 'DELETE' }); await load() })
  }

  return <div className="space-y-5">
    <ErrorLine error={error}/>
    <section className="os-panel p-5">
      <h2 className="mb-2 flex items-center gap-2 font-semibold"><KeyRound size={17}/> API Vault</h2>
      <p className="mb-3 text-xs text-slate-400">
        Keys are stored in the {backend === 'macos-keychain' ? 'macOS Keychain' : 'local file store'} and are never shown again
        or written to project files. Connections refer to them by name. Saving an existing name rotates the key.
        You can also share a key with chosen agents: they get it as an environment variable in their sandboxed commands, never see its value, and those commands always wait for your OK.
      </p>
      <div className="mb-4 grid gap-2 text-sm md:grid-cols-[1fr_2fr_1.5fr_auto]">
        <input className="os-field" placeholder="name, e.g. openai" value={name} onChange={e => setName(e.target.value)}/>
        <input className="os-field" type="password" autoComplete="off" placeholder="secret value" value={value}
          onChange={e => setValue(e.target.value)}/>
        <input className="os-field" placeholder="description (optional)" value={description}
          onChange={e => setDescription(e.target.value)}/>
        <button className="os-action" disabled={!name.trim() || !value} onClick={save}><Lock size={14}/> Save</button>
      </div>
      {secrets.length === 0 && <p className="text-sm text-slate-500">No secrets stored.</p>}
      <table className="w-full text-left text-sm">
        <tbody>
          <More as="tr" items={secrets}>{s => <tr key={s.name} className="border-t border-slate-800">
            <td className="py-2 font-medium">{s.name}</td>
            <td className="font-mono text-xs">{s.masked}</td>
            <td className="text-xs text-slate-400">{s.description}</td>
            <td><SecretAgents s={s} agents={agents} onSaved={() => void load()}/></td>
            <td className="text-xs text-slate-500">{s.updated_at ? new Date(s.updated_at).toLocaleString() : ''}</td>
            <td className="text-right">{asking === s.name
              ? <span className="inline-flex items-center gap-2 rounded-lg border border-rose-800 bg-rose-950/30 px-2 py-1 text-xs text-rose-200">Delete from the Keychain?
                <button className="rounded bg-white/10 px-2 py-0.5 hover:bg-white/20" onClick={() => remove(s)}>Yes</button>
                <button className="text-slate-400 hover:text-white" onClick={() => setAsking(null)}>Cancel</button></span>
              : <button className="os-action" onClick={() => setAsking(s.name)}><Trash2 size={14}/></button>}</td>
          </tr>}</More>
        </tbody>
      </table>
    </section>
  </div>
}

type Policies = {
  local_only: boolean
  allow_sensitive_override: boolean
  blocked_providers: string[]
  audit_cloud_chats: boolean
}

export function SecurityCenter() {
  const [policies, setPolicies] = useState<Policies | null>(null)
  const [providers, setProviders] = useState<{ id: string, name: string, local: boolean }[]>([])
  const [auditVersion, setAuditVersion] = useState(0)
  const [saved, setSaved] = useState(false)
  const { error, run } = useError()

  const loadEvents = useCallback(async () => { setAuditVersion(v => v + 1) }, [])

  useEffect(() => {
    void run(async () => {
      const [p, pr] = await Promise.all([call('/security/policies'), call('/ai/providers')])
      setPolicies(p)
      setProviders(pr.providers)
    })
  }, [run])

  function update(next: Policies) {
    setPolicies(next)
    void run(async () => {
      setPolicies(await call('/security/policies', { method: 'PUT', body: JSON.stringify(next) }))
      setSaved(true)
      setTimeout(() => setSaved(false), 1500)
      await loadEvents()
    })
  }

  function toggleBlocked(id: string) {
    if (!policies) return
    const set = new Set(policies.blocked_providers)
    if (set.has(id)) set.delete(id); else set.add(id)
    update({ ...policies, blocked_providers: [...set] })
  }

  return <div className="space-y-5">
    <ErrorLine error={error}/>
    {policies && <section className="os-panel p-5 text-sm">
      <h2 className="mb-3 flex items-center gap-2 font-semibold"><Shield size={17}/> Privacy policies {saved && <span className="text-xs text-emerald-400">saved</span>}</h2>
      <label className="mb-2 flex items-start gap-2">
        <input type="checkbox" checked={policies.local_only} onChange={e => update({ ...policies, local_only: e.target.checked })}/>
        <span><b>Local only.</b> Nothing is sent to cloud providers (Claude Code, Codex, cloud connections). Auto routing stays on this Mac and the LAN.</span>
      </label>
      <label className="mb-2 flex items-start gap-2">
        <input type="checkbox" checked={policies.allow_sensitive_override} onChange={e => update({ ...policies, allow_sensitive_override: e.target.checked })}/>
        <span><b>Allow “send anyway”.</b> When keys, passwords or device secrets are detected, you may still confirm sending them to the cloud. Off = never.</span>
      </label>
      <label className="mb-4 flex items-start gap-2">
        <input type="checkbox" checked={policies.audit_cloud_chats} onChange={e => update({ ...policies, audit_cloud_chats: e.target.checked })}/>
        <span><b>Audit cloud requests.</b> Log provider, model and size of every cloud request (never the content).</span>
      </label>
      <div className="mb-1 text-xs text-slate-400">Allowed providers</div>
      <div className="flex flex-wrap gap-2">
        {providers.map(p => <label key={p.id} className="flex items-center gap-1 rounded border border-slate-800 px-2 py-1 text-xs">
          <input type="checkbox" checked={!policies.blocked_providers.includes(p.id)} onChange={() => toggleBlocked(p.id)}/>
          {p.name} <span className="text-slate-500">({p.local ? 'local' : 'cloud'})</span>
        </label>)}
      </div>
    </section>}

    <MaskingPanel call={call} onChange={() => void loadEvents()}/>
    <UsersPanel onChange={() => void loadEvents()}/>
    <section className="os-panel flex flex-wrap items-center gap-3 p-5 text-sm">
      <Wifi size={17}/>
      <div className="min-w-0 flex-1"><h2 className="font-semibold">Access from other devices</h2>
        <p className="text-xs text-slate-400">Local network, DashX and Tailscale are now set in one place.</p></div>
      <button className="os-action" onClick={() => openSettingsTab('remote')}>Open Network access</button>
    </section>
    <SearchPanel onChange={() => void loadEvents()}/>

    <AuditLog call={call} refreshKey={auditVersion}/>
  </div>
}

type User = { username: string, role: string, disabled: boolean, last_login?: string | null }

function UsersPanel({ onChange }: { onChange: () => void }) {
  const [list, setList] = useState<User[]>([])
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [role, setRole] = useState('operator')
  const { error, run } = useError()

  const load = useCallback(() => run(async () => {
    const users: User[] = (await call('/users')).users
    setList(users)
    // The first user must be an admin, otherwise LAN access cannot be turned on.
    if (!users.some(u => u.role === 'admin' && !u.disabled)) setRole('admin')
  }), [run])

  useEffect(() => { void load() }, [load])

  function create() {
    void run(async () => {
      await call('/users', { method: 'POST', body: JSON.stringify({ username: username.trim().toLowerCase(), password, role }) })
      setUsername(''); setPassword('')
      await load(); onChange()
    })
  }

  function change(u: User, body: Record<string, unknown>) {
    void run(async () => {
      await call(`/users/${u.username}`, { method: 'PUT', body: JSON.stringify(body) })
      await load(); onChange()
    })
  }

  function resetPassword(u: User) {
    const pw = prompt(`New password for ${u.username} (min. 10 characters)`)
    if (pw) change(u, { password: pw })
  }

  function remove(u: User) {
    if (!confirm(`Delete user ${u.username}?`)) return
    void run(async () => { await call(`/users/${u.username}`, { method: 'DELETE' }); await load(); onChange() })
  }

  return <section className="os-panel p-5 text-sm">
    <h2 className="mb-2 flex items-center gap-2 font-semibold"><Users size={17}/> Users and roles</h2>
    <p className="mb-3 text-xs text-slate-400">
      Needed only for access from other devices (LAN). On this Mac you are always signed in as admin.
      Operator: chat, conversations, presets, benchmarks. Viewer: read only. Admin: everything.
    </p>
    <ErrorLine error={error}/>
    <div className="mb-3 grid gap-2 md:grid-cols-[1fr_1fr_auto_auto]">
      <input className="os-field" placeholder="user name" value={username} onChange={e => setUsername(e.target.value)}/>
      <input className="os-field" type="password" autoComplete="new-password" placeholder="password (min. 10)"
        value={password} onChange={e => setPassword(e.target.value)}/>
      <select className="os-field" value={role} onChange={e => setRole(e.target.value)} aria-label="Role">
        <option value="admin">admin</option><option value="operator">operator</option><option value="viewer">viewer</option>
      </select>
      <button className="os-action" disabled={!username.trim() || password.length < 10} onClick={create}><Plus size={14}/> Add</button>
    </div>
    <table className="w-full text-left text-xs">
      <tbody>
        <More as="tr" items={list}>{u => <tr key={u.username} className="border-t border-slate-800">
          <td className="py-2 font-medium">{u.username}</td>
          <td><select className="os-field" value={u.role} onChange={e => change(u, { role: e.target.value })} aria-label="Role">
            <option value="admin">admin</option><option value="operator">operator</option><option value="viewer">viewer</option>
          </select></td>
          <td><label className="flex items-center gap-1"><input type="checkbox" checked={!u.disabled}
            onChange={e => change(u, { disabled: !e.target.checked })}/> active</label></td>
          <td className="text-slate-500">{u.last_login ? `last login ${new Date(u.last_login).toLocaleString()}` : 'never logged in'}</td>
          <td className="text-right">
            <button className="os-action" onClick={() => resetPassword(u)}><KeyRound size={13}/></button>{' '}
            <button className="os-action" onClick={() => remove(u)}><Trash2 size={13}/></button>
          </td>
        </tr>}</More>
      </tbody>
    </table>
  </section>
}

type BackupApi = 'none' | 'brave' | 'tavily'
type SearchSettings = { provider: 'auto' | 'searxng' | 'duckduckgo', searxng_url: string, language: string, safesearch: number, backup_api: BackupApi, keys?: Record<string, boolean>, key_sources?: Record<string, string | null>, source?: string }
const searchBody = ({ provider, searxng_url, language, safesearch, backup_api }: SearchSettings) => ({ provider, searxng_url, language, safesearch, backup_api: backup_api ?? 'none' })
const SEARCH_ENGINE: Record<string, string> = { searxng: 'SearXNG', duckduckgo: 'DuckDuckGo', brave: 'Brave Search', tavily: 'Tavily' }
const BACKUP_APIS: { id: Exclude<BackupApi, 'none'>, title: string, text: string, link: string }[] = [
  { id: 'brave', title: 'Brave Search API', link: 'https://api-dashboard.search.brave.com/',
    text: 'Own independent index, fast. Free monthly credit; you need an account and a key.' },
  { id: 'tavily', title: 'Tavily', link: 'https://app.tavily.com/',
    text: 'Search made for AI answers (longer page excerpts). Free monthly searches with a key.' },
]
type SearchHit = { title: string, url: string, snippet: string, engines?: string[] }
type SearchTest = { ok: boolean, error?: string, provider?: string, fallback?: string | null, results?: SearchHit[], ms?: number }

const SEARCH_MODES: { id: SearchSettings['provider'], title: string, text: string, icon: typeof Search }[] = [
  { id: 'auto', title: 'SearXNG, then DuckDuckGo', icon: Search,
    text: 'Uses your SearXNG first. If it does not answer, agents still get results from DuckDuckGo.' },
  { id: 'searxng', title: 'SearXNG only', icon: Server,
    text: 'Searches go only through your SearXNG. If it is down, the search fails instead of going elsewhere.' },
  { id: 'duckduckgo', title: 'DuckDuckGo only', icon: Globe,
    text: 'Straight from this Mac to DuckDuckGo (no API key). Simple, but your IP sends every query.' },
]

function BackupSearch({ cfg, onSaved }: { cfg: SearchSettings, onSaved: (c: SearchSettings) => void }) {
  const [api, setApi] = useState<Exclude<BackupApi, 'none'>>(cfg.backup_api !== 'none' ? cfg.backup_api : 'brave')
  const [key, setKey] = useState('')
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  const { error, run } = useError()
  const info = BACKUP_APIS.find(b => b.id === api)!
  const has = !!cfg.keys?.[api]
  const fromApp = cfg.key_sources?.[api] === 'app'

  function saveKey() {
    setBusy(true); setNote('')
    void run(async () => {
      try {
        const c = await call(`/security/search/key/${api}`, { method: 'PUT', body: JSON.stringify({ key: key.trim() }) })
        setKey(''); onSaved(c)
        setNote(`Key works (${c.tested} test results). Saved in the Keychain.`)
      } finally { setBusy(false) }
    })
  }
  function removeKey() {
    void run(async () => { onSaved(await call(`/security/search/key/${api}`, { method: 'DELETE' })); setNote('Key removed.') })
  }
  function use(on: boolean) {
    void run(async () => {
      onSaved(await call('/security/search', { method: 'PUT', body: JSON.stringify(searchBody({ ...cfg, backup_api: on ? api : 'none' })) }))
    })
  }

  return <div className="mb-4 rounded-xl border border-slate-800 bg-slate-950/40 p-3 text-xs">
    <div className="mb-1 flex items-center gap-2 font-medium text-slate-200"><KeyRound size={14}/> Backup search API (optional)</div>
    <p className="mb-2 text-slate-400">When SearXNG is down or finds nothing (its Google engine gets blocked sometimes), questions about
      the news, prices or anything current are searched here before DuckDuckGo. Only the search words are sent, never your chat.</p>
    <div className="mb-2 flex flex-wrap gap-2">
      {BACKUP_APIS.map(b => <button key={b.id} type="button" onClick={() => { setApi(b.id); setKey(''); setNote('') }}
        className={`rounded-lg border px-2 py-1 ${api === b.id ? 'border-cyan-500 text-cyan-200' : 'border-slate-700 text-slate-300'}`}>
        {b.title}{cfg.keys?.[b.id] ? ' ✓' : ''}{cfg.backup_api === b.id ? ' (in use)' : ''}</button>)}
    </div>
    <p className="mb-2 text-slate-400">{info.text} <a href={info.link} target="_blank" rel="noreferrer noopener" className="text-cyan-300 hover:underline">Get a key <ExternalLink size={11} className="inline"/></a></p>
    <ErrorLine error={error}/>
    {has ? <div className="flex flex-wrap items-center gap-2">
      <span className="text-emerald-400">{fromApp ? 'Uses the key of the app you installed in Marketplace. No need to enter it again.' : 'Key saved.'}</span>
      {cfg.backup_api === api
        ? <button className="os-action" onClick={() => use(false)}>Stop using it</button>
        : <button className="os-action" onClick={() => use(true)}>Use as backup</button>}
      {!fromApp && <button className="os-action" onClick={removeKey}><Trash2 size={14}/> Remove key</button>}
    </div> : <div className="flex flex-wrap items-center gap-2">
      <input className="os-field w-72 font-mono" type="password" autoComplete="off" placeholder={`${info.title} key`}
        value={key} onChange={e => setKey(e.target.value)}/>
      <button className="os-action" disabled={busy || key.trim().length < 10} onClick={saveKey}>
        {busy ? <RefreshCw size={14} className="animate-spin"/> : <Save size={14}/>} Test and save</button>
    </div>}
    {note && <div className="mt-2 text-emerald-400">{note}</div>}
  </div>
}

function SearchPanel({ onChange }: { onChange: () => void }) {
  const [cfg, setCfg] = useState<SearchSettings | null>(null)
  const [stored, setStored] = useState<SearchSettings | null>(null)
  const [test, setTest] = useState<SearchTest | null>(null)
  const [testing, setTesting] = useState(false)
  const [saved, setSaved] = useState('')
  const [showHelp, setShowHelp] = useState(false)
  const { error, run } = useError()

  useEffect(() => {
    void run(async () => { const c = await call('/security/search'); setCfg(c); setStored(c) })
  }, [run])

  if (!cfg) return <ErrorLine error={error}/>

  const dirty = !stored || JSON.stringify(searchBody(cfg)) !== JSON.stringify(searchBody(stored))
  const needsUrl = cfg.provider !== 'duckduckgo'
  const set = (patch: Partial<SearchSettings>) => { setCfg({ ...cfg, ...patch }); setSaved(''); setTest(null) }

  function save() {
    if (!cfg) return
    void run(async () => {
      const c = await call('/security/search', { method: 'PUT', body: JSON.stringify(searchBody(cfg)) })
      setCfg(c); setStored(c)
      setSaved('Saved. Agents use it from their next search, no restart needed.')
      onChange()
    })
  }

  function importOpenWebui() {
    void run(async () => {
      const ow = await call('/security/search/openwebui')
      if (!ow.found) { setSaved(''); throw new Error('Open WebUI has no SearXNG address saved (Admin Settings > Web Search).') }
      set({ provider: cfg!.provider === 'duckduckgo' ? 'auto' : cfg!.provider, searxng_url: ow.searxng_url, language: ow.language || cfg!.language })
      setSaved('')
    })
  }

  function runTest() {
    if (!cfg) return
    setTesting(true); setTest(null)
    void run(async () => {
      try { setTest(await call('/security/search/test', { method: 'POST', body: JSON.stringify({ ...searchBody(cfg), query: 'PAN-OS security advisories' }) })) }
      finally { setTesting(false) }
    })
  }

  const active = stored && (stored.provider === 'duckduckgo' || !stored.searxng_url
    ? 'DuckDuckGo, directly from this Mac'
    : stored.provider === 'searxng' ? `SearXNG at ${stored.searxng_url} (no fallback)`
    : `SearXNG at ${stored.searxng_url}, then ${stored.backup_api !== 'none' && stored.keys?.[stored.backup_api] ? SEARCH_ENGINE[stored.backup_api] + ', then ' : ''}DuckDuckGo as backup`)

  return <section className="os-panel p-5 text-sm">
    <h2 className="mb-1 flex items-center gap-2 font-semibold"><Search size={17}/> Web search for agents</h2>
    <p className="mb-4 text-xs text-slate-400">
      Used by the <span className="font-mono">web_search</span> tool (Security, Research and Network agents).
      Right now agents search with <b className="text-slate-200">{active}</b>.
    </p>
    {stored?.source === 'open-webui' && <div className="mb-4 flex items-start gap-2 rounded-lg border border-cyan-900 bg-cyan-950/20 p-2 text-xs text-cyan-200">
      <CheckCircle2 size={14} className="mt-0.5 shrink-0"/>
      <span>Taken automatically from your Open WebUI settings (Admin Settings &gt; Web Search). Nothing to set up; click Save only if you want to change it.</span>
    </div>}
    <ErrorLine error={error}/>

    <div className="mb-4 grid gap-2 md:grid-cols-3">
      {SEARCH_MODES.map(m => {
        const on = cfg.provider === m.id
        const Icon = m.icon
        return <button key={m.id} type="button" onClick={() => set({ provider: m.id })}
          className={`rounded-xl border p-3 text-left transition ${on ? 'border-cyan-500 bg-cyan-950/30' : 'border-slate-800 hover:border-slate-600'}`}>
          <div className="mb-1 flex items-center gap-2 font-medium">
            <Icon size={15} className={on ? 'text-cyan-300' : 'text-slate-400'}/>{m.title}
            {m.id === 'auto' && <span className="ml-auto rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">recommended</span>}
          </div>
          <div className="text-xs text-slate-400">{m.text}</div>
        </button>
      })}
    </div>

    {needsUrl && <div className="mb-3 grid gap-2 md:grid-cols-[2fr_1fr_1fr]">
      <label className="grid gap-1 text-xs">SearXNG address
        <input className="os-field font-mono" placeholder="http://192.168.1.20:8888" value={cfg.searxng_url}
          onChange={e => set({ searxng_url: e.target.value })}/></label>
      <label className="grid gap-1 text-xs">Language
        <select className="os-field" value={cfg.language} onChange={e => set({ language: e.target.value })}>
          <option value="">SearXNG default</option><option value="all">All languages</option>
          <option value="en">English</option><option value="pl">Polski</option><option value="de">Deutsch</option>
        </select></label>
      <label className="grid gap-1 text-xs">Safe search
        <select className="os-field" value={cfg.safesearch} onChange={e => set({ safesearch: Number(e.target.value) })}>
          <option value={0}>Off</option><option value={1}>Moderate</option><option value={2}>Strict</option>
        </select></label>
    </div>}

    {cfg.provider === 'auto' && <BackupSearch cfg={cfg} onSaved={c => { setCfg(c); setStored(c); setTest(null); onChange() }}/>}

    <div className="flex flex-wrap items-center gap-2">
      <button className="os-action" disabled={!dirty} onClick={save}><Save size={14}/> Save</button>
      <button className="os-action" disabled={testing || (cfg.provider === 'searxng' && !cfg.searxng_url.trim())} onClick={runTest}>
        {testing ? <RefreshCw size={14} className="animate-spin"/> : <Play size={14}/>} Test search</button>
      {needsUrl && <button className="os-action" onClick={importOpenWebui}><Download size={14}/> Import from Open WebUI</button>}
      {needsUrl && <button className="os-action" onClick={() => setShowHelp(v => !v)}>How to enable JSON in SearXNG</button>}
      {dirty && <span className="text-xs text-amber-300">Unsaved changes</span>}
      {saved && !dirty && <span className="text-xs text-emerald-400">{saved}</span>}
    </div>

    {showHelp && needsUrl && <div className="mt-3 rounded-xl border border-slate-800 bg-slate-950/60 p-3 text-xs text-slate-300">
      <p className="mb-2">Agents read SearXNG results as JSON, which SearXNG turns off by default. In its
        <span className="font-mono"> settings.yml</span> add <span className="font-mono">json</span> to the formats, then restart SearXNG:</p>
      <pre className="mb-2 rounded-lg bg-black/40 p-2 font-mono text-[11px] text-cyan-200">{'search:\n  formats:\n    - html\n    - json'}</pre>
      <p>If SearXNG has the rate limiter on (<span className="font-mono">server.limiter: true</span>), allow this Mac's IP in
        <span className="font-mono"> limiter.toml</span> (<span className="font-mono">pass_ip</span>) or the requests get blocked.</p>
    </div>}

    {test && <div className={`mt-4 rounded-xl border p-3 ${test.ok ? 'border-emerald-900 bg-emerald-950/20' : 'border-rose-900 bg-rose-950/20'}`}>
      {test.ok ? <>
        <div className="mb-2 flex flex-wrap items-center gap-2 text-xs">
          <CheckCircle2 size={15} className="text-emerald-400"/>
          <span className="text-emerald-300">{test.results?.length ?? 0} results from {SEARCH_ENGINE[test.provider ?? ''] ?? 'DuckDuckGo'} in {test.ms} ms</span>
        </div>
        {test.fallback && <div className="mb-2 flex items-start gap-2 text-xs text-amber-300">
          <AlertTriangle size={14} className="mt-0.5 shrink-0"/> {test.fallback}, so {SEARCH_ENGINE[test.provider ?? ''] ?? 'DuckDuckGo'} answered instead.</div>}
        <ol className="space-y-2">
          <More as="li" items={test.results ?? []}>{h => <li key={h.url} className="rounded-lg border border-slate-800 bg-slate-950/40 p-2">
            <a href={h.url} target="_blank" rel="noreferrer noopener" className="flex items-center gap-1 font-medium text-cyan-300 hover:underline">
              {h.title} <ExternalLink size={12}/></a>
            <div className="truncate font-mono text-[11px] text-slate-500">{h.url}</div>
            {h.snippet && <div className="mt-1 text-xs text-slate-300">{h.snippet}</div>}
            {h.engines && h.engines.length > 0 && <div className="mt-1 flex gap-1">
              {h.engines.map(e => <span key={e} className="rounded bg-slate-800 px-1.5 text-[10px] text-slate-400">{e}</span>)}</div>}
          </li>}</More>
        </ol>
      </> : <div className="flex items-start gap-2 text-xs text-rose-300">
        <AlertTriangle size={15} className="mt-0.5 shrink-0"/> {test.error}</div>}
    </div>}
  </section>
}
