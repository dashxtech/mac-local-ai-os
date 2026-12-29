// MCP servers: connect Model Context Protocol servers (a program on this Mac
// or a URL) so agents can use their tools. Calls wait for your OK unless you
// mark a tool as safe. Tokens go to the API Vault, never into this list.
import { useState } from 'react'
import { Boxes, CheckCircle2, ChevronDown, ChevronRight, Globe, Plus, RefreshCw, ShieldCheck, Terminal, Trash2, XCircle } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ConfirmButton, ErrorLine, Pill, Section, Segmented, Toggle } from './ui'
import { More } from './More'
import { CheckButton, UpdateLine, useUpdates, type Updates } from './Updates'

type McpTool = { name: string, title: string, description: string, read_only: boolean }
type Server = {
  id: string, name: string, transport: 'stdio' | 'http', command?: string, args?: string[], url?: string,
  secret_env?: string, enabled: boolean, tools: McpTool[], trusted: string[], last_check: string | null,
  last_ok: string | null, last_error: string | null, server_info: { name: string, version: string } | null,
  calls: number, has_secret: boolean,
}

const EXAMPLES = [
  { label: 'Memory (knowledge graph)', command: 'npx -y @modelcontextprotocol/server-memory' },
  { label: 'Filesystem (one folder)', command: 'npx -y @modelcontextprotocol/server-filesystem ~/Documents/Notes' },
  { label: 'Fetch web pages', command: 'uvx mcp-server-fetch' },
  { label: 'Git repository', command: 'uvx mcp-server-git --repository ~/Projects/my-repo' },
]

function ago(iso: string | null) {
  if (!iso) return 'never'
  const s = (Date.now() - new Date(iso).getTime()) / 1000
  return s < 60 ? 'just now' : s < 3600 ? `${Math.round(s / 60)} min ago` : s < 86400 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} d ago`
}

function AddForm({ onDone }: { onDone: () => void }) {
  const [transport, setTransport] = useState<'stdio' | 'http'>('stdio')
  const [name, setName] = useState('')
  const [command, setCommand] = useState('')
  const [url, setUrl] = useState('')
  const [secretEnv, setSecretEnv] = useState('')
  const [secret, setSecret] = useState('')
  const [busy, setBusy] = useState(false)
  const { error, run } = useError()
  const save = () => run(async () => {
    setBusy(true)
    try {
      const body = transport === 'stdio'
        ? { name, transport, command, secret_env: secretEnv || null, secret: secret || null }
        : { name, transport, url, secret: secret || null }
      const r = await call('/mcp', { method: 'POST', body: JSON.stringify(body) })
      if (!r.test?.ok) throw new Error(`Saved, but the first test failed: ${r.test?.error ?? 'no answer'}. Fix it and press Test.`)
    } finally { setBusy(false); onDone() }
  })
  return <div className="mb-4 space-y-3 rounded-xl border border-slate-700/70 bg-slate-950/40 p-4">
    <div className="flex flex-wrap items-center gap-3">
      <Segmented value={transport} onChange={setTransport}
        options={[{ value: 'stdio', label: 'Program on this Mac' }, { value: 'http', label: 'Remote URL' }]}/>
      <span className="text-xs text-slate-500">{transport === 'stdio'
        ? 'Runs the command only while an agent uses it (no background process).'
        : 'Streamable HTTP endpoint. Use https, or http on this Mac / your LAN.'}</span>
    </div>
    <div className="grid gap-3 md:grid-cols-2">
      <label className="space-y-1 text-xs text-slate-400">Name
        <input className="os-field" value={name} onChange={e => setName(e.target.value)} placeholder="e.g. Notes folder"/></label>
      {transport === 'stdio'
        ? <label className="space-y-1 text-xs text-slate-400">Command
          <input className="os-field font-mono" value={command} onChange={e => setCommand(e.target.value)} placeholder="npx -y @modelcontextprotocol/server-memory"/></label>
        : <label className="space-y-1 text-xs text-slate-400">Server URL
          <input className="os-field font-mono" value={url} onChange={e => setUrl(e.target.value)} placeholder="https://example.com/mcp"/></label>}
      {transport === 'stdio' && <label className="space-y-1 text-xs text-slate-400">Token variable (optional)
        <input className="os-field font-mono" value={secretEnv} onChange={e => setSecretEnv(e.target.value.toUpperCase())} placeholder="GITHUB_PERSONAL_ACCESS_TOKEN"/></label>}
      <label className="space-y-1 text-xs text-slate-400">Token (optional, saved in the API Vault)
        <input className="os-field font-mono" type="password" autoComplete="off" value={secret} onChange={e => setSecret(e.target.value)}
          placeholder={transport === 'stdio' ? 'given to the program in the variable above' : 'sent as Authorization: Bearer …'}/></label>
    </div>
    {transport === 'stdio' && <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">Examples:
      {EXAMPLES.map(e => <button key={e.label} className="os-chip" onClick={() => { setCommand(e.command); if (!name) setName(e.label) }}>{e.label}</button>)}
    </div>}
    <ErrorLine error={error}/>
    <div className="flex gap-2">
      <button className="os-primary" disabled={busy || !name.trim() || (transport === 'stdio' ? !command.trim() : !url.trim())} onClick={() => void save()}>
        {busy ? 'Connecting…' : 'Connect and test'}</button>
    </div>
  </div>
}

function ServerCard({ s, reload, versions }: { s: Server, reload: () => void, versions: Updates }) {
  const [open, setOpen] = useState(false)
  const [testing, setTesting] = useState(false)
  const { error, run } = useError()
  const put = (body: object) => run(async () => { await call(`/mcp/${s.id}`, { method: 'PUT', body: JSON.stringify(body) }); reload() })
  const test = () => run(async () => {
    setTesting(true)
    try { const r = await call(`/mcp/${s.id}/test`, { method: 'POST' }); if (!r.ok) throw new Error(r.error) } finally { setTesting(false); reload() }
  })
  const ok = !!s.last_ok && !s.last_error
  return <div className="rounded-xl border border-slate-700/70 bg-slate-900/50 p-4">
    <div className="flex flex-wrap items-start gap-3">
      <span className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-gradient-to-br ${s.transport === 'stdio' ? 'from-violet-500/30 to-indigo-500/10 text-violet-300' : 'from-sky-500/30 to-cyan-500/10 text-sky-300'}`}>
        {s.transport === 'stdio' ? <Terminal size={17}/> : <Globe size={17}/>}</span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2 font-medium">{s.name}
          {ok ? <Pill tone="ok"><CheckCircle2 size={11}/> Working</Pill> : s.last_error ? <Pill tone="bad"><XCircle size={11}/> Problem</Pill> : <Pill tone="off">Not tested</Pill>}
          {!s.enabled && <Pill tone="off">Off</Pill>}
          {s.has_secret && <Pill tone="violet">Token in vault</Pill>}
        </div>
        <div className="mt-0.5 truncate font-mono text-[11.5px] text-slate-500">
          {s.transport === 'stdio' ? [s.command, ...(s.args ?? [])].join(' ') : s.url}</div>
        <div className="mt-1 text-xs text-slate-400">
          {s.tools.length} tools{s.server_info?.name ? ` · ${s.server_info.name}${s.server_info.version ? ' ' + s.server_info.version : ''}` : ''} · {s.calls} calls by agents · checked {ago(s.last_check)}
        </div>
        {s.last_error && <div className="mt-1 text-xs text-rose-300">{s.last_error}</div>}
        {versions.find(`mcp:${s.id}`) && <div className="mt-2"><UpdateLine i={versions.find(`mcp:${s.id}`)} u={versions}/></div>}
      </div>
      <div className="flex items-center gap-2">
        <Toggle on={s.enabled} onChange={v => void put({ enabled: v })} label="Agents may use this server"/>
        <button className="os-action" disabled={testing} onClick={() => void test()}><RefreshCw size={14} className={testing ? 'animate-spin' : ''}/> Test</button>
        <ConfirmButton danger question="Remove this server and its token?" onConfirm={() => void run(async () => { await call(`/mcp/${s.id}`, { method: 'DELETE' }); reload() })}>
          <Trash2 size={14}/></ConfirmButton>
      </div>
    </div>
    <ErrorLine error={error}/>
    {s.tools.length > 0 && <button className="mt-3 flex items-center gap-1 text-xs text-indigo-300 hover:text-indigo-200" onClick={() => setOpen(!open)}>
      {open ? <ChevronDown size={13}/> : <ChevronRight size={13}/>} Tools and which ones may run without asking you ({s.trusted.length} trusted)</button>}
    {open && <div className="mt-2 divide-y divide-slate-800 rounded-lg border border-slate-800">
      <More items={s.tools}>{t => {
        const trusted = s.trusted.includes(t.name)
        return <div key={t.name} className="flex items-start gap-3 px-3 py-2">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2 font-mono text-xs">{t.name}{t.read_only && <Pill tone="info">read-only</Pill>}</div>
            <div className="mt-0.5 line-clamp-2 text-xs text-slate-400">{t.title || t.description || 'No description'}</div>
          </div>
          <label className="flex shrink-0 items-center gap-2 text-[11px] text-slate-400">{trusted ? 'Runs without asking' : 'Asks you first'}
            <Toggle on={trusted} onChange={v => void put({ trusted: v ? [...s.trusted, t.name] : s.trusted.filter(x => x !== t.name) })}/></label>
        </div>
      }}</More>
    </div>}
  </div>
}

export function McpServers() {
  const [servers, setServers] = useState<Server[] | null>(null)
  const [adding, setAdding] = useState(false)
  const { error, run } = useError()
  const load = () => run(async () => setServers((await call('/mcp')).servers))
  usePoll(load, 30000)
  const versions = useUpdates(['mcp'], load)
  return <Section icon={<Boxes size={17}/>} title="MCP servers"
    subtitle={<>Give your agents more tools through the Model Context Protocol: a program on this Mac (started only while an agent uses it) or a remote server URL.
      Agents with the “Use an MCP tool” skill can call them; every call waits for your OK unless you trust that tool. Tokens stay in the API Vault.</>}
    right={<div className="flex flex-wrap gap-2">{versions.items.length > 0 && <CheckButton u={versions}/>}
      <button className="os-action" onClick={() => setAdding(!adding)}><Plus size={14}/> {adding ? 'Close' : 'Add MCP server'}</button></div>}>
    {adding && <AddForm onDone={() => { void load() }}/>}
    <ErrorLine error={error || versions.error}/>
    {servers && servers.length === 0 && !adding && <div className="flex items-center gap-3 rounded-xl border border-dashed border-slate-700 p-4 text-xs text-slate-400">
      <ShieldCheck size={18} className="text-slate-500"/> No MCP servers yet. Add one, for example the Memory or Filesystem server, then give agents the MCP skills in Tools &amp; Skills.</div>}
    <div className="space-y-3"><More items={servers ?? []}>{s => <ServerCard key={s.id} s={s} reload={() => void load()} versions={versions}/>}</More></div>
  </Section>
}
