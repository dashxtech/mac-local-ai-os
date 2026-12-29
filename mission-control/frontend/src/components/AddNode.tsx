// Nodes > Add node: one command for the other machine, then live status until it connects.
import { useCallback, useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import { AlertTriangle, Check, CheckCircle2, Copy, Loader2, Network, Plug, RefreshCw, X } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { go, openSettingsTab } from '../lib/nav'

type Enroll = { code: string, expires: number, enroll_id: string, servers: string[], pin: string | null,
  lan_ready: boolean, install_url: string }
type Connected = { id: string, name: string, online: boolean, enroll_id?: string,
  info: { os?: string, models: string[], serve_url: string | null, engine_local_only?: string } }

export function CopyCommand({ text }: { text: string }) {
  const [done, setDone] = useState(false)
  return <div className="rounded-lg bg-black/40 p-3">
    <div className="select-all break-all font-mono text-[11px] leading-relaxed text-cyan-200">{text}</div>
    <div className="mt-2 flex justify-end">
      <button className="os-action py-1 text-xs" onClick={() => {
        void navigator.clipboard?.writeText(text).then(() => { setDone(true); setTimeout(() => setDone(false), 1500) })
      }}>{done ? <><Check size={13}/> Copied</> : <><Copy size={13}/> Copy command</>}</button>
    </div>
  </div>
}

/** The node's engine answers only on the node itself: how to open it to the LAN. */
export function EngineLocalOnly({ engine, os }: { engine: string, os?: string }) {
  return <div className="space-y-2 rounded-lg border border-amber-800 bg-amber-950/20 p-3 text-xs text-amber-200">
    <div className="flex items-start gap-2"><AlertTriangle size={14} className="mt-0.5 shrink-0"/>
      <span>{engine} runs on this node, but it only answers on the node itself, so its models cannot be used from here yet.
        {engine === 'Ollama' && os?.startsWith('Linux') ? ' If Ollama runs as a systemd service, this command opens it to your network:'
          : engine === 'Ollama' ? ' In the Ollama app on that Mac, turn on Settings > Expose Ollama to the network.'
            : ` Allow network access in the ${engine} settings on that machine.`}</span></div>
    {engine === 'Ollama' && os?.startsWith('Linux') && <CopyCommand text={'sudo mkdir -p /etc/systemd/system/ollama.service.d && printf \'[Service]\\nEnvironment="OLLAMA_HOST=0.0.0.0"\\n\' | sudo tee /etc/systemd/system/ollama.service.d/lan.conf && sudo systemctl daemon-reload && sudo systemctl restart ollama'}/>}
    <div className="text-slate-400">{engine} has no password by default: every device on that network will be able to use it. The models appear here by themselves within a minute.</div>
  </div>
}

function Row({ state, children }: { state: 'done' | 'busy' | 'warn', children: ReactNode }) {
  return <div className="flex items-start gap-2">
    {state === 'done' ? <CheckCircle2 size={16} className="mt-0.5 shrink-0 text-emerald-400"/>
      : state === 'warn' ? <AlertTriangle size={16} className="mt-0.5 shrink-0 text-amber-400"/>
        : <Loader2 size={16} className="mt-0.5 shrink-0 animate-spin text-cyan-300"/>}
    <div className="min-w-0 flex-1">{children}</div>
  </div>
}

/** update = name of a node whose agent is installed again (it stays the same node). */
export function AddNode({ onClose, onConnected, update }: { onClose: () => void, onConnected: () => void, update?: string }) {
  const [enroll, setEnroll] = useState<Enroll | null>(null)
  const [server, setServer] = useState('')
  const [node, setNode] = useState<Connected | null>(null)
  const [reach, setReach] = useState<{ url: string, ok: boolean } | null>(null)
  const { error, run } = useError()

  const start = useCallback(() => run(async () => {
    const e: Enroll = await call('/nodes/enroll', { method: 'POST' })
    setEnroll(e); setServer(e.servers[0] ?? ''); setNode(null); setReach(null)
  }), [run])
  useEffect(() => { void start() }, [start])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  usePoll(async () => {
    if (!enroll) return
    const found = ((await call('/nodes')).nodes as Connected[]).find(n => n.enroll_id === enroll.enroll_id)
    if (!found) {
      // A window left open always shows a command that works.
      if (Date.now() / 1000 > enroll.expires - 60) await start()
      return
    }
    if (!node) onConnected()
    setNode(found)
    const url = found.info.serve_url
    if (url && !(reach?.ok && reach.url === url)) {
      setReach({ url, ok: (await call(`/nodes/${found.id}/reachable`)).ok })
    }
  }, enroll ? 3000 : 0, [enroll?.enroll_id])

  const ready = !!(enroll?.lan_ready && enroll.pin && server)
  const command = ready
    ? `curl -fsSk --noproxy '*' --pinnedpubkey '${enroll!.pin}' ${server}${enroll!.install_url} | sh -s -- --server ${server} --code ${enroll!.code}`
    : ''
  const leave = (page: string) => { onClose(); go(page) }

  return <div className="fixed inset-0 z-50 overflow-y-auto bg-slate-950/80 p-3 backdrop-blur-sm sm:p-8" onMouseDown={onClose}>
    <div role="dialog" aria-modal="true" aria-label={update ? 'Update the agent' : 'Add a node'} onMouseDown={e => e.stopPropagation()}
      className="os-panel mx-auto max-w-2xl space-y-5 p-5 text-sm">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h2 className="flex items-center gap-2 text-base font-semibold"><Network size={18}/> {update ? `Update the agent on ${update}` : 'Add a node'}</h2>
          <p className="mt-1 text-xs text-slate-400">{update ? 'Run the command once on that machine. It installs the new agent over the old one; the node keeps its name and settings.' : <>Connect a Linux server or another Mac on your network. A small agent is installed there;
            it reports CPU, memory, disk and GPU, and lets this app use the AI models of that machine.</>}</p>
        </div>
        <button className="text-slate-400 hover:text-white" aria-label="Close" onClick={onClose}><X size={17}/></button>
      </div>

      {error && <div className="flex items-start gap-2 rounded-lg border border-rose-800 bg-rose-950/30 p-2 text-rose-300">
        <AlertTriangle size={15} className="mt-0.5 shrink-0"/>{error}</div>}

      {enroll && !ready && <div className="space-y-3 rounded-lg border border-amber-800 bg-amber-950/20 p-3 text-amber-200">
        <div className="flex items-start gap-2"><AlertTriangle size={15} className="mt-0.5 shrink-0"/>
          Other machines in your network cannot reach this Mac yet. Choose “DashX + local network” or “Local network only” in Settings &gt; Network access, then try again.</div>
        <div className="flex gap-2">
          <button className="os-action" onClick={() => { onClose(); openSettingsTab('remote') }}>Open Network access</button>
          <button className="os-action" onClick={() => void start()}><RefreshCw size={14}/> Try again</button>
        </div>
      </div>}

      {ready && !node && <>
        <div className="space-y-2">
          <div className="font-medium">1. Run this command in a terminal on {update ?? 'the other machine (Linux or macOS)'}</div>
          <CopyCommand text={command}/>
          <p className="text-xs text-slate-500">It downloads the agent from this Mac, pairs it and starts it as a background service that survives restarts.
            It needs curl and Python 3. On Linux it asks for the sudo password if you are not root.</p>
          {enroll!.servers.length > 1 && <label className="flex flex-wrap items-center gap-2 text-xs text-slate-400">
            Address of this Mac
            <select className="os-field w-auto py-1 text-xs" value={server} onChange={e => setServer(e.target.value)}>
              {enroll!.servers.map(s => <option key={s}>{s}</option>)}
            </select>
            <span className="text-slate-500">pick another one if the other machine cannot reach it</span></label>}
        </div>
        <div className="space-y-2">
          <div className="font-medium">2. Wait for it to connect</div>
          <Row state="busy">Waiting for the node… <span className="text-xs text-slate-500">The command works once, until {new Date(enroll!.expires * 1000)
              .toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}. Later, copy a new one here.</span></Row>
        </div>
        {!update && <div className="space-y-2 rounded-lg border border-slate-800 p-3 text-xs text-slate-400">
          <p><b className="text-slate-200">Ollama, LM Studio or vLLM on that machine?</b> The agent finds it by itself and its models appear in Ask AI and agents.
            You do not need to add it in Connections.</p>
          <p>Only want the models, without the agent? <button className="inline-flex items-center gap-1 text-indigo-300 hover:underline" onClick={() => leave('Connections')}>
            <Plug size={12}/> Add it as a connection</button> with the address http://server-ip:11434.</p>
        </div>}
      </>}

      {node && <div className="space-y-3">
        <Row state="done"><b>{node.name}</b> is connected{node.info.os ? <span className="text-slate-400"> ({node.info.os})</span> : null}.</Row>
        {node.info.serve_url
          ? <>
            <Row state="done">{node.info.models.length
              ? <>Found {node.info.models.length} {node.info.models.length === 1 ? 'model' : 'models'}: <span className="text-slate-400">{node.info.models.slice(0, 6).join(', ')}{node.info.models.length > 6 ? '…' : ''}</span></>
              : 'Found an AI engine, but it has no models yet.'}</Row>
            {reach?.url !== node.info.serve_url ? <Row state="busy">Checking that this Mac can use the models…</Row>
              : reach.ok ? <Row state="done">This Mac can use them. In Ask AI choose “Node · {node.name}”.</Row>
                : <Row state="warn">This Mac cannot open {node.info.serve_url}. A firewall on the node probably blocks that port; allow it for this Mac.
                  Checking again every few seconds.</Row>}
          </>
          : node.info.engine_local_only ? <EngineLocalOnly engine={node.info.engine_local_only} os={node.info.os}/>
            : <Row state="warn">No Ollama, LM Studio or vLLM found there, so this node only reports its health. If you start one later, it is found automatically.</Row>}
        <div className="flex justify-end"><button className="os-action" onClick={onClose}><Check size={14}/> Done</button></div>
      </div>}
    </div>
  </div>
}
