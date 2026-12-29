// Linux sandbox: agent commands (run_shell / run_python) in a small Linux VM
// through Apple's open source `container` tool; falls back to the macOS sandbox.
import { useCallback, useState } from 'react'
import { Box, Download, FlaskConical, Folder, Globe, Loader2, Square } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ErrorLine, Pill, Section, Segmented } from './ui'
import { More } from './More'

type Status = {
  installed: boolean, service: boolean, image_ready: boolean, offline_network: boolean | null, version: string | null,
  mode: 'off' | 'auto' | 'on', image: string, cpus: number, memory: string, running_vms: number,
  vms?: { name: string, workspace: string, network: boolean, idle_seconds: number, trial: boolean }[],
  pull: { running: boolean, error: string | null, done_at: number | null },
}

export function SandboxTab() {
  const [s, setS] = useState<Status | null>(null)
  const [image, setImage] = useState('')
  const [trial, setTrial] = useState<{ busy: boolean, output?: string, seconds?: number, ok?: boolean }>({ busy: false })
  const { error, run } = useError()
  const load = useCallback(() => run(async () => { const r: Status = await call('/sandbox'); setS(r); setImage(i => i || r.image) }), [run])
  usePoll(load, s?.pull.running ? 3000 : 20000, [s?.pull.running ? 1 : 0])
  const put = (body: Record<string, unknown>) => run(async () => setS(await call('/sandbox/settings', { method: 'PUT', body: JSON.stringify(body) })))
  if (!s) return <ErrorLine error={error}/>
  const ready = s.installed && s.service && s.image_ready
  const active = s.mode !== 'off' && ready

  return <Section icon={<Box size={16} className="text-emerald-300"/>} title="Linux sandbox"
    subtitle="Agent commands (Run a command, Run Python) can run inside a small Linux virtual machine instead of on your Mac. Only the task's workspace folder is shared with it; your home folder, Keychain, SSH keys and app data are not. Agents may install packages there freely, and the VM is deleted when the task ends."
    right={active ? <Pill tone="ok">In use</Pill> : s.mode === 'off' ? <Pill tone="off">Off</Pill> : <Pill tone="warn">macOS sandbox</Pill>}>
    <div className="space-y-4 text-xs">
      <ErrorLine error={error}/>
      <div className="grid gap-2 sm:grid-cols-4">
        {([['Apple container tool', s.installed, s.version || 'installed', 'not installed'],
           ['Service', s.service, 'running', 'stopped'],
           ['Linux image', s.image_ready, 'downloaded', 'not downloaded'],
           ['Offline network', !!s.offline_network, 'ready', s.offline_network === null ? 'unknown' : 'missing (macOS 26)']] as const).map(([label, ok, yes, no]) =>
          <div key={label} className="rounded-lg border border-slate-800 bg-slate-950/40 p-3">
            <div className="text-slate-500">{label}</div>
            <div className={ok ? 'mt-1 font-medium text-emerald-300' : 'mt-1 font-medium text-amber-300'}>{ok ? yes : no}</div>
          </div>)}
      </div>

      {!s.installed && <p className="leading-relaxed text-slate-400">
        Needs a Mac with Apple Silicon. Install it in Settings › Add-ons (“Linux sandbox for agents”): the app downloads
        Apple's signed installer and macOS asks for your password once. Until then commands use the macOS sandbox
        (writes only to the workspace, no internet unless allowed).
      </p>}

      <div className="flex flex-wrap items-center gap-2">
        <button className="os-primary" disabled={!s.installed || s.pull.running}
          onClick={() => run(async () => setS(await call('/sandbox/prepare', { method: 'POST' })))}>
          <Download size={14}/> {s.pull.running ? 'Preparing… (downloading Linux, a few minutes)' : ready ? 'Prepare again' : 'Prepare'}
        </button>
        {s.running_vms > 0 && <button className="os-action" onClick={() => run(async () => setS(await call('/sandbox/stop', { method: 'POST' })))}>
          <Square size={13}/> Stop {s.running_vms} running VM{s.running_vms === 1 ? '' : 's'}</button>}
        {ready && <button className="os-action" disabled={trial.busy}
          onClick={() => run(async () => { setTrial({ busy: true }); try { const r = await call('/sandbox/try', { method: 'POST' }); setTrial({ busy: false, ...r }) } catch (e) { setTrial({ busy: false }); throw e } })}>
          {trial.busy ? <Loader2 size={13} className="animate-spin"/> : <FlaskConical size={13}/>} {trial.busy ? 'Starting a test VM…' : 'Try it: look inside a VM'}</button>}
        {s.pull.error && <span className="text-rose-300">{s.pull.error}</span>}
      </div>

      {trial.output !== undefined && <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
        <div className="mb-2 flex items-center justify-between text-slate-400">
          <span>A test VM, started like an agent's (offline, sees one empty folder), then deleted · {trial.seconds} s</span>
          <button className="text-slate-500 hover:text-slate-300" onClick={() => setTrial({ busy: false })}>Close</button>
        </div>
        <pre className="max-h-80 overflow-auto whitespace-pre-wrap font-mono text-[11px] leading-relaxed text-slate-200">{trial.output}</pre>
      </div>}

      <div className="space-y-1">
        <div className="text-slate-400">Running now</div>
        {(s.vms ?? []).filter(v => !v.trial).length === 0
          ? <p className="text-slate-500">No VM is running. One starts when an agent runs its first command and is deleted when the task ends.</p>
          : <div className="divide-y divide-slate-800 rounded-lg border border-slate-800">
            <More items={(s.vms ?? []).filter(v => !v.trial)}>{v => <div key={v.name} className="flex flex-wrap items-center gap-x-4 gap-y-1 p-2.5">
              <span className="inline-flex min-w-0 items-center gap-1.5 text-slate-200"><Folder size={13} className="shrink-0 text-slate-500"/><span className="truncate" title={v.workspace}>{v.workspace}</span></span>
              <span className={`inline-flex items-center gap-1 ${v.network ? 'text-sky-300' : 'text-slate-400'}`}><Globe size={12}/> {v.network ? 'internet on' : 'offline'}</span>
              <span className="text-slate-500">idle {v.idle_seconds < 60 ? `${v.idle_seconds} s` : `${Math.round(v.idle_seconds / 60)} min`}</span>
            </div>}</More>
          </div>}
        <p className="text-slate-500">What an agent makes in the VM stays in its workspace folder (shown above), so you find the files there after the task. Each step's command and output are in the task's timeline on the Agents page.</p>
      </div>

      <div className="grid gap-3 lg:grid-cols-2">
        <div className="space-y-1">
          <div className="text-slate-400">Use it</div>
          <Segmented value={s.mode} onChange={v => put({ mode: v })} options={[
            { value: 'off', label: 'Off' }, { value: 'auto', label: 'When ready' }, { value: 'on', label: 'Always (required)' }]}/>
          <p className="text-slate-500">“When ready” uses the VM once it is prepared and the macOS sandbox otherwise. “Always” refuses to run commands without the VM.</p>
        </div>
        <div className="grid grid-cols-[1fr_auto_auto] items-end gap-2">
          <label className="min-w-0 space-y-1"><span className="block text-slate-400">Linux image</span>
            <input className="os-field w-full" value={image} onChange={e => setImage(e.target.value)} onBlur={() => image !== s.image && put({ image: image.trim() })}/></label>
          <label className="space-y-1"><span className="block text-slate-400">CPUs</span>
            <select className="os-field" value={s.cpus} onChange={e => put({ cpus: Number(e.target.value) })}>{[1, 2, 4, 6, 8].map(n => <option key={n} value={n}>{n}</option>)}</select></label>
          <label className="space-y-1"><span className="block text-slate-400">Memory</span>
            <select className="os-field" value={s.memory} onChange={e => put({ memory: e.target.value })}>{['1G', '2G', '4G', '8G', '16G'].map(m => <option key={m}>{m}</option>)}</select></label>
        </div>
      </div>
      <p className="leading-relaxed text-slate-500">Internet inside the VM follows each agent's Network switch: without it the VM gets a host-only network with no DNS. Secrets the agent may use are passed in a temporary file, never on a command line. VMs idle for 15 minutes are deleted.</p>
    </div>
  </Section>
}
