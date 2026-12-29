// "Use from other AI apps": Mac Local AI OS as an MCP server for Claude Code,
// Codex, Claude Desktop, Cursor... The app's rules still apply and
// approvals stay in the app.
import { useState } from 'react'
import { CheckCircle2, Copy, Loader2, Plug, ShieldCheck } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ErrorLine, Pill, Section, Segmented, Toggle } from './ui'
import { More } from './More'

type Info = {
  enabled: boolean, tools: string[] | null, name: string, script: string, script_exists: boolean,
  snippets: { claude_code: string, codex: string, json: string },
  all_tools: { name: string, description: string, read_only: boolean }[],
  usage: { tool: string, client: string, ok: boolean, seconds: number, at: string }[],
  added: Record<string, string>,
}
type Client = 'claude_code' | 'codex' | 'json'
const CLIENTS: { value: Client, label: string }[] = [
  { value: 'claude_code', label: 'Claude Code' }, { value: 'codex', label: 'Codex' },
  { value: 'json', label: 'Claude Desktop / Cursor / other' },
]
const HOW: Record<Client, string> = {
  claude_code: 'Press the button, or run this in Terminal:',
  codex: 'Press the button, or add this to ~/.codex/config.toml:',
  json: 'Add this to the app\'s MCP settings (Claude Desktop: Settings > Developer > Edit Config):',
}
const label = (n: string) => n.replace(/_/g, ' ').replace(/^./, c => c.toUpperCase())

function CodeBox({ text }: { text: string }) {
  const [done, setDone] = useState(false)
  return <div className="relative rounded-lg border border-slate-800 bg-slate-950/70 p-3 pr-9 font-mono text-[11px] text-slate-300">
    <pre className="whitespace-pre-wrap break-all">{text}</pre>
    <button className="absolute right-2 top-2 text-slate-400 hover:text-slate-100" title="Copy"
      onClick={() => { void navigator.clipboard?.writeText(text); setDone(true); window.setTimeout(() => setDone(false), 1500) }}>
      {done ? <CheckCircle2 size={13} className="text-emerald-300"/> : <Copy size={13}/>}
    </button>
  </div>
}

export function McpServerCard() {
  const [info, setInfo] = useState<Info | null>(null)
  const [client, setClient] = useState<Client>('claude_code')
  const [busy, setBusy] = useState<string | null>(null)
  const [result, setResult] = useState<{ ok: boolean, output: string } | null>(null)
  const { error, run } = useError()
  usePoll(() => run(async () => setInfo(await call('/mcp-server'))), 15000)

  const save = (enabled: boolean, tools: string[] | null) => run(async () => {
    setInfo(await call('/mcp-server', { method: 'PUT', body: JSON.stringify({ enabled, tools }) }))
  })
  const toggleTool = (name: string, on: boolean) => {
    if (!info) return
    const all = info.all_tools.map(t => t.name)
    const cur = info.tools ?? all
    const next = on ? [...new Set([...cur, name])] : cur.filter(t => t !== name)
    void save(info.enabled, next.length === all.length ? null : next)
  }
  const install = (c: Client) => run(async () => {
    setBusy(c); setResult(null)
    try { setResult(await call('/mcp-server/install', { method: 'POST', body: JSON.stringify({ client: c }) })) }
    finally { setBusy(null) }
    setInfo(await call('/mcp-server'))
  })

  if (!info) return <Section icon={<Plug size={16} className="text-violet-300"/>} title="Use from other AI apps (MCP)"><ErrorLine error={error}/><Loader2 size={16} className="animate-spin text-slate-500"/></Section>
  const active = (n: string) => info.tools === null || info.tools.includes(n)
  const snippet = client === 'claude_code' ? info.snippets.claude_code : client === 'codex' ? info.snippets.codex : info.snippets.json

  return <Section icon={<Plug size={16} className="text-violet-300"/>} title="Use from other AI apps (MCP)"
    subtitle="Claude Code, Codex, Claude Desktop or Cursor on this Mac can ask your local models, give tasks to your agents and search your knowledge base. Privacy rules and secret masking still apply, and risky agent steps still wait for your OK here."
    right={<div className="flex items-center gap-2 text-xs text-slate-400">{info.enabled ? 'On' : 'Off'}<Toggle on={info.enabled} onChange={v => void save(v, info.tools)} label="MCP server on/off"/></div>}>
    <ErrorLine error={error}/>
    <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_minmax(0,340px)]">
      <div className="space-y-3">
        <Segmented value={client} onChange={v => { setClient(v); setResult(null) }} options={CLIENTS}/>
        <p className="text-xs text-slate-400">{HOW[client]}</p>
        <CodeBox text={snippet}/>
        {client !== 'json' && <div className="flex flex-wrap items-center gap-3">
          <button className="os-action" disabled={!!busy || !info.enabled} onClick={() => void install(client)}>
            {busy === client ? <Loader2 size={13} className="mr-1 inline animate-spin"/> : null}Add to {CLIENTS.find(x => x.value === client)?.label}
          </button>
          {info.added[client] && <Pill tone="ok">Added {new Date(info.added[client]).toLocaleString()}</Pill>}
        </div>}
        {result && <div className={`rounded-lg border p-2 text-xs ${result.ok ? 'border-emerald-800 text-emerald-200' : 'border-rose-800 text-rose-200'}`}>
          {result.ok ? 'Added. Start a new session in the app to see the tools.' : 'Could not add it.'}
          {result.output && <pre className="mt-1 whitespace-pre-wrap text-[11px] text-slate-400">{result.output}</pre>}
        </div>}
        <div>
          <div className="mb-2 mt-4 text-xs uppercase tracking-wide text-slate-500">Recent calls</div>
          {info.usage.length === 0 ? <p className="text-xs text-slate-500">No calls yet.</p> :
            <div className="divide-y divide-slate-800 rounded-lg border border-slate-800 text-xs">
              <More items={info.usage}>{(u, i) => <div key={i} className="flex items-center gap-3 px-3 py-1.5">
                <span className={u.ok ? 'text-emerald-300' : 'text-rose-300'}>●</span>
                <span className="font-medium">{label(u.tool)}</span>
                <span className="text-slate-500">{u.client}</span>
                <span className="ml-auto text-slate-500">{u.seconds}s · {new Date(u.at).toLocaleTimeString()}</span>
              </div>}</More>
            </div>}
        </div>
      </div>
      <div className="rounded-xl border border-slate-800 bg-slate-950/40 p-4">
        <div className="mb-3 flex items-center gap-2 text-xs uppercase tracking-wide text-slate-500"><ShieldCheck size={13}/> Tools other apps can use</div>
        <ul className="space-y-3">
          <More as="li" items={info.all_tools}>{t => <li key={t.name} className="flex gap-3">
            <Toggle on={active(t.name)} disabled={!info.enabled} onChange={v => toggleTool(t.name, v)} label={t.name}/>
            <div className="min-w-0">
              <div className="flex items-center gap-2 text-sm">{label(t.name)}{t.read_only ? <Pill tone="off">read only</Pill> : <Pill tone="info">does work</Pill>}</div>
              <p className="text-[11px] text-slate-500">{t.description}</p>
            </div>
          </li>}</More>
        </ul>
        <p className="mt-4 text-[11px] text-slate-500">Approving agent actions is never possible from another app. It always happens on the Approvals page.</p>
      </div>
    </div>
  </Section>
}
