// API for other apps: OpenAI / Anthropic / Ollama compatible endpoints so
// Cursor, Raycast, Open WebUI, scripts... can use the engines of this Mac.
import { useCallback, useState } from 'react'
import { Check, Copy, KeyRound, Plug, Trash2 } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ConfirmButton, ErrorLine, Pill, Section, Toggle } from './ui'
import { More } from './More'

type Key = { id: string, name: string, prefix: string, created_at: string, last_used: string | null, uses: number }
type View = { enabled: boolean, local_without_key: boolean, memory: boolean, default_engine: string, masking: string,
  keys: Key[], stats: { calls: number, last_at: string | null, last_app: string | null } }
type Engine = { id: string, name: string, available: boolean, subscription_cli?: boolean }

function CopyLine({ text }: { text: string }) {
  const [ok, setOk] = useState(false)
  return <div className="flex items-center gap-2">
    <code className="min-w-0 flex-1 truncate rounded bg-slate-950/70 px-2 py-1 text-slate-200">{text}</code>
    <button className="os-action" onClick={() => { void navigator.clipboard?.writeText(text); setOk(true); setTimeout(() => setOk(false), 1200) }}>{ok ? <Check size={12}/> : <Copy size={12}/>}</button>
  </div>
}

export function CompatApiPanel() {
  const [v, setV] = useState<View | null>(null)
  const [engines, setEngines] = useState<Engine[]>([])
  const [name, setName] = useState('')
  const [fresh, setFresh] = useState<string | null>(null)
  const { error, run } = useError()
  const load = useCallback(() => run(async () => {
    const [a, r] = await Promise.all([call('/compat-api'), call('/router/settings').catch(() => ({ engines: [] }))])
    setV(a); setEngines((r.engines ?? []) as Engine[])
  }), [run])
  usePoll(load, 20000)
  const put = (b: Record<string, unknown>) => run(async () => setV(await call('/compat-api/settings', { method: 'PUT', body: JSON.stringify(b) })))
  if (!v) return <ErrorLine error={error}/>
  const base = `${window.location.protocol}//${window.location.hostname}:${window.location.port || (window.location.protocol === 'https:' ? '443' : '80')}`

  return <Section icon={<Plug size={16} className="text-cyan-300"/>} title="API for other apps"
    subtitle="Let apps that speak the OpenAI, Anthropic or Ollama API (Cursor, Raycast, Open WebUI, Zed, n8n, your scripts) use the engines of this Mac. They get the same routing, secret masking and usage tracking as Ask AI. The model name picks the engine: auto, splash or one of your connections. Claude Code, Codex, Antigravity and Grok Build are not offered here, because they run on your personal subscription."
    right={<div className="flex items-center gap-2">{v.enabled ? <Pill tone="ok">On</Pill> : <Pill tone="off">Off</Pill>}
      <Toggle on={v.enabled} onChange={on => put({ enabled: on })} label="Switch the API for other apps on or off"/></div>}>
    <div className="space-y-4 text-xs">
      <ErrorLine error={error}/>
      <div className="grid gap-3 lg:grid-cols-3">
        <div className="space-y-1"><div className="text-slate-400">OpenAI (base URL)</div><CopyLine text={`${base}/v1`}/></div>
        <div className="space-y-1"><div className="text-slate-400">Anthropic (base URL)</div><CopyLine text={base}/></div>
        <div className="space-y-1"><div className="text-slate-400">Ollama (host)</div><CopyLine text={base}/></div>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <div className="space-y-2">
          <div className="text-[11px] font-medium uppercase tracking-wide text-slate-500">API keys</div>
          {fresh && <div className="rounded-lg border border-emerald-700/60 bg-emerald-950/30 p-3">
            <div className="mb-1 font-medium text-emerald-200">Copy this key now. It is shown only once.</div>
            <CopyLine text={fresh}/>
          </div>}
          <More tail items={v.keys}>{k => <div key={k.id} className="flex items-center gap-2 rounded-lg border border-slate-800 px-3 py-2">
            <KeyRound size={13} className="text-amber-300"/>
            <span className="font-medium text-slate-100">{k.name}</span>
            <span className="text-slate-500">{k.prefix}</span>
            <span className="ml-auto text-slate-500">{k.uses ? `${k.uses} calls, last ${new Date(k.last_used!).toLocaleString()}` : 'never used'}</span>
            <ConfirmButton danger question={`Delete the key “${k.name}”? Apps using it stop working.`}
              onConfirm={() => run(async () => setV(await call(`/compat-api/keys/${k.id}`, { method: 'DELETE' })))}><Trash2 size={12}/></ConfirmButton>
          </div>}</More>
          <div className="flex gap-2">
            <input className="os-field flex-1" placeholder="Name, e.g. Cursor on MacBook" value={name} onChange={e => setName(e.target.value)}/>
            <button className="os-primary" disabled={!name.trim()} onClick={() => run(async () => {
              const r = await call('/compat-api/keys', { method: 'POST', body: JSON.stringify({ name: name.trim() }) })
              setFresh(r.new_key); setName(''); setV(r)
            })}><KeyRound size={13}/> New key</button>
          </div>
          <label className="flex items-center gap-2 pt-1"><Toggle on={v.local_without_key} onChange={on => put({ local_without_key: on })}/>
            <span className="text-slate-300">Apps on this Mac may skip the key <span className="text-slate-500">(web pages never can)</span></span></label>
        </div>

        <div className="space-y-3">
          <div className="text-[11px] font-medium uppercase tracking-wide text-slate-500">How it answers</div>
          <label className="flex items-center gap-2"><span className="w-36 shrink-0 text-slate-400">Unknown model names</span>
            <select className="os-field flex-1" value={v.default_engine} onChange={e => put({ default_engine: e.target.value })}>
              <option value="auto">Auto (best engine for each question)</option>
              {engines.filter(e => !e.subscription_cli && (e.available || e.id === v.default_engine)).map(e => <option key={e.id} value={e.id}>{e.name}</option>)}
            </select></label>
          <label className="flex items-center gap-2"><span className="w-36 shrink-0 text-slate-400">Secret masking</span>
            <select className="os-field flex-1" value={v.masking} onChange={e => put({ masking: e.target.value })}>
              <option value="default">Default (as in Settings)</option><option value="full">Full (also IPs and host names)</option><option value="off">Off</option>
            </select></label>
          <label className="flex items-center gap-2"><span className="w-36 shrink-0 text-slate-400">Personal Memory</span>
            <Toggle on={v.memory} onChange={on => put({ memory: on })}/><span className="text-slate-500">Add what the app knows about you to answers</span></label>
          <p className="text-slate-500">{v.stats.calls ? `${v.stats.calls} calls since start, last from ${v.stats.last_app}.` : 'No calls since start.'} Remote access (tunnels) never reaches this API; from other devices in your network it needs LAN access and a key.</p>
        </div>
      </div>
    </div>
  </Section>
}
