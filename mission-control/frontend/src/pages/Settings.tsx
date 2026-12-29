// Phase 10 (171): Settings — version and readiness, start after login, updates,
// databases and configuration export/import.
import { ExportSettingsPanel } from '../components/ExportSettingsPanel'
import { ChatBackupsPanel } from '../components/ChatBackupsPanel'
import { HelperModelPanel } from '../components/HelperModelPanel'
import { ConfigHistory } from '../components/ConfigChange'
import { CompatApiPanel } from '../components/CompatApiPanel'
import { ExtrasPanel } from '../components/ExtrasPanel'
import { AssistantPanel } from '../components/AssistantPanel'
import { useEffect, useRef, useState } from 'react'
import { ChatChannels } from './Apps'
import { takePendingSettingsTab } from '../lib/nav'
import {
  ArchiveRestore, CheckCircle2, CircleAlert, Database, Download, ExternalLink, FileUp, GitBranch,
  Clock, Cpu, Eraser, Info, Loader2, Power, RefreshCw, Rocket, ShieldCheck, Upload, XCircle,
} from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ensureSession } from '../lib/session'
import { openSetup } from '../components/SetupWizard'
import { RemoteAccessPanel } from '../components/RemoteAccess'
import { SignInLog } from '../components/SignInLog'
import { MacControlPanel } from '../components/MacControlPanel'
import { ConfirmButton, ErrorLine, Pill, Section, Segmented, Stat } from '../components/ui'
import { More } from '../components/More'

type Check = { id: string, title: string, ok: boolean, detail: string, level: 'required' | 'recommended' | 'info', action?: string | null }
type Readiness = { version: string, checks: Check[], ready: boolean, passed: number, total: number }
type Service = {
  supported: boolean, installed: boolean, loaded: boolean, running: boolean, pid: number | null, last_exit: number | null,
  this_process_is_service: boolean, needs_disk_access: boolean, access_programs: string[], plist: string, logs: string[]
}
type GitInfo = { version: string, git: boolean, branch?: string, commit?: { hash: string, subject: string, time: number } | null, upstream?: string | null, remote?: string | null, changed_files?: number }
type Overview = { product: string, version: string, git: GitInfo, service: Service, can_restart: boolean }
type Job = { id: string, kind: string, status: 'running' | 'completed' | 'failed', progress: string, result: Record<string, unknown> | null, error: string | null }
type Db = { file: string, name: string, size_bytes: number, ok: boolean | null, problem?: string, schema_version?: number, tables?: number, journal?: string }
type DbStatus = { version: string, databases: Db[], upgrades: { from: string | null, to: string, at: number, backup: string | null }[], upgrade_backups: { name: string, size_bytes: number, files: number }[] }
type PreviewItem = { kind: 'setting' | 'agent' | 'workflow', id: string, label: string, change: 'new' | 'replace' | 'same' }

const bytes = (n: number) => n >= 2 ** 30 ? `${(n / 2 ** 30).toFixed(1)} GB` : n >= 2 ** 20 ? `${(n / 2 ** 20).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`
const when = (s: number) => new Date(s * 1000).toLocaleString()

async function waitJob(id: string, onStep?: (j: Job) => void): Promise<Job> {
  for (;;) {
    const j = await call(`/system/jobs/${id}`) as Job
    onStep?.(j)
    if (j.status !== 'running') return j
    await new Promise(r => setTimeout(r, 1500))
  }
}

async function waitForBackend(seconds = 90) {
  const end = Date.now() + seconds * 1000
  await new Promise(r => setTimeout(r, 2500))
  while (Date.now() < end) {
    try { const r = await fetch('/api/v1/health', { cache: 'no-store' }); if (r.ok) return true } catch { /* not back yet */ }
    await new Promise(r => setTimeout(r, 1500))
  }
  return false
}

// Restart the app (backend + newest UI build). The background service also does this
// by itself after code changes; this button is the manual way.
function RestartButton() {
  const [busy, setBusy] = useState(false)
  const { error, run } = useError()
  const restart = () => run(async () => {
    setBusy(true)
    try {
      await call('/system/restart', { method: 'POST' })
      await waitForBackend()
      location.reload()
    } finally { setBusy(false) }
  })
  if (busy) return <span className="inline-flex items-center gap-1.5 text-xs text-slate-400"><Loader2 size={13} className="animate-spin"/>Restarting…</span>
  return <>
    <ConfirmButton question="Restart the app now? Open pages reload by themselves." onConfirm={() => void restart()}>
      <RefreshCw size={13}/>Restart app
    </ConfirmButton>
    {error && <span className="text-xs text-rose-300">{error}</span>}
  </>
}

export function SettingsPage() {
  type Tab = 'overview' | 'startup' | 'remote' | 'updates' | 'data' | 'config' | 'time' | 'retention' | 'chat' | 'api' | 'extras' | 'assistant' | 'channels' | 'mac'
  const [tab, setTab] = useState<Tab>(() => (takePendingSettingsTab() as Tab | null) ?? 'overview')
  useEffect(() => {
    const on = () => { const t = takePendingSettingsTab(); if (t) setTab(t as Tab) }
    window.addEventListener('laios:settings-tab', on)
    return () => window.removeEventListener('laios:settings-tab', on)
  }, [])
  const [ov, setOv] = useState<Overview | null>(null)
  const { error, run } = useError()
  usePoll(() => run(async () => setOv(await call('/system/overview'))), 15000)
  return <div className="space-y-5">
    <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
      <Stat icon={<Info size={12}/>} label="Version" value={ov ? ov.version : '…'} hint={ov?.git.commit ? `build ${ov.git.commit.hash}` : 'Mac Local AI OS'}/>
      <Stat icon={<Power size={12}/>} label="Start after login" tone={ov?.service.installed ? (ov.service.needs_disk_access ? 'warn' : 'ok') : undefined}
        value={!ov ? '…' : ov.service.installed ? (ov.service.needs_disk_access ? 'Blocked' : 'On') : 'Off'}
        hint={ov?.service.this_process_is_service ? 'running in the background now' : 'running from Terminal now'}/>
      <Stat icon={<GitBranch size={12}/>} label="Updates" value={!ov ? '…' : ov.git.upstream ? 'Connected' : 'Local copy'}
        hint={ov?.git.upstream ? ov.git.remote ?? ov.git.upstream : 'not linked to an online repository yet'}/>
      <Stat icon={<ShieldCheck size={12}/>} label="Changed files" value={!ov ? '…' : ov.git.git ? ov.git.changed_files ?? 0 : '—'} hint="edited here since the last update"/>
    </div>
    <ErrorLine error={error}/>
    <div className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-800 p-3 text-sm">
      <Rocket size={16} className="text-indigo-300"/>
      <span className="flex-1 text-slate-300">Find AI engines on this Mac (Splash, Ollama, LM Studio, oMLX) and choose the one the agents use.</span>
      <button className="os-action" onClick={openSetup}>Run setup again</button>
      {ov?.can_restart && <RestartButton/>}
    </div>
    <Segmented value={tab} onChange={setTab} options={[
      { value: 'overview', label: 'Ready for daily use' }, { value: 'assistant', label: 'Assistant & reports' }, { value: 'channels', label: 'Chat channels' }, { value: 'mac', label: 'Mac control' }, { value: 'extras', label: 'Add-ons' }, { value: 'startup', label: 'Startup' }, { value: 'remote', label: 'Network access' },
      { value: 'updates', label: 'Updates' }, { value: 'data', label: 'Databases' }, { value: 'config', label: 'Export / import' }, { value: 'time', label: 'Time zone' },
      { value: 'retention', label: 'Data & limits' }, { value: 'chat', label: 'Changes from chat' }, { value: 'api', label: 'API for other apps' }]}/>
    {tab === 'overview' && <ReadinessPanel onAction={a => setTab(a === 'startup' ? 'startup' : a === 'database' ? 'data' : 'overview')}/>}
    {tab === 'startup' && ov && <StartupPanel service={ov.service} refresh={() => run(async () => setOv(await call('/system/overview')))}/>}
    {tab === 'remote' && <><RemoteAccessPanel/><SignInLog/></>}
    {tab === 'updates' && ov && <UpdatesPanel git={ov.git}/>}
    {tab === 'data' && <DatabasePanel/>}
    {tab === 'config' && <ConfigPanel canRestart={!!ov?.can_restart}/>}
    {tab === 'time' && <TimezonePanel/>}
    {tab === 'retention' && <RetentionPanel/>}
    {tab === 'chat' && <ConfigHistory/>}
    {tab === 'api' && <CompatApiPanel/>}
    {tab === 'mac' && <MacControlPanel/>}
    {tab === 'extras' && <ExtrasPanel/>}
    {tab === 'channels' && <ChatChannels/>}
    {tab === 'assistant' && <><AssistantPanel/><ChatBackupsPanel/><HelperModelPanel/><ExportSettingsPanel/></>}
  </div>
}

// ---- 171L/M readiness ------------------------------------------------------------------------

function ReadinessPanel({ onAction }: { onAction: (a: string) => void }) {
  const [r, setR] = useState<Readiness | null>(null)
  const [job, setJob] = useState<Job | null>(null)
  const { error, run } = useError()
  const load = () => run(async () => setR(await call('/system/readiness')))
  usePoll(load, 60000)
  const recovery = () => run(async () => {
    const { job_id } = await call('/system/recovery-check', { method: 'POST' })
    const j = await waitJob(job_id, setJob)
    setJob(j)
    await load()
  })
  const res = job?.result as { ok?: boolean, summary?: string, backup?: string, checks?: { check: string, ok: boolean, detail?: string }[] } | null
  const required = r?.checks.filter(c => c.level === 'required') ?? []
  return <Section icon={<Rocket size={16} className="text-cyan-300"/>} title="Ready for daily use"
    subtitle="Everything a production install needs, checked on this Mac. Required items protect your data; recommended items make it run without you."
    right={<div className="flex gap-2">
      <button className="os-action" onClick={() => void load()}><RefreshCw size={14}/>Check again</button>
      <button className="os-action" disabled={job?.status === 'running'} onClick={() => void recovery()}>
        {job?.status === 'running' ? <Loader2 size={14} className="animate-spin"/> : <ArchiveRestore size={14}/>}Run recovery check</button>
    </div>}>
    <ErrorLine error={error}/>
    {r && <div className={`mb-4 flex items-center gap-3 rounded-xl border p-3 ${r.ready ? 'border-emerald-800 bg-emerald-950/30' : 'border-amber-800 bg-amber-950/30'}`}>
      {r.ready ? <CheckCircle2 className="text-emerald-300"/> : <CircleAlert className="text-amber-300"/>}
      <div>
        <div className="font-semibold">{r.ready ? `Mac Local AI OS ${r.version} is ready.` : `${required.filter(c => !c.ok).length} required item(s) still open.`}</div>
        <div className="text-xs text-slate-400">{r.passed} of {r.total} checks passed.</div>
      </div>
    </div>}
    {job && <div className="mb-4 rounded-xl border border-slate-800 bg-slate-950/40 p-3 text-xs">
      {job.status === 'running' && <span className="flex items-center gap-2"><Loader2 size={13} className="animate-spin"/>Recovery check: {job.progress}…</span>}
      {job.status === 'failed' && <span className="text-rose-300">Recovery check failed: {job.error}</span>}
      {job.status === 'completed' && res && <div>
        <div className={`font-semibold ${res.ok ? 'text-emerald-300' : 'text-rose-300'}`}>{res.ok ? 'Recovery works.' : 'Recovery check FAILED.'} {res.summary}</div>
        <div className="mt-1 text-slate-400">A fresh backup ({res.backup}) was made, unpacked in a temporary folder and verified. Your data was not touched.</div>
        <ul className="mt-2 space-y-0.5">{res.checks?.map(c => <li key={c.check} className="flex items-center gap-1.5">
          {c.ok ? <CheckCircle2 size={12} className="text-emerald-300"/> : <XCircle size={12} className="text-rose-300"/>}{c.check}{c.detail ? ` (${c.detail})` : ''}</li>)}</ul>
      </div>}
    </div>}
    <div className="grid gap-2 md:grid-cols-2">
      {r?.checks.map(c => <div key={c.id} className="flex items-start gap-3 rounded-xl border border-slate-800 bg-slate-950/40 p-3">
        {c.level === 'info' ? <Info size={17} className="mt-0.5 shrink-0 text-cyan-300"/> : c.ok
          ? <CheckCircle2 size={17} className="mt-0.5 shrink-0 text-emerald-300"/>
          : c.level === 'required' ? <XCircle size={17} className="mt-0.5 shrink-0 text-rose-300"/> : <CircleAlert size={17} className="mt-0.5 shrink-0 text-amber-300"/>}
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2 font-medium">{c.title}
            {c.level === 'required' && !c.ok && <Pill tone="bad">required</Pill>}
            {c.level === 'recommended' && !c.ok && <Pill tone="warn">recommended</Pill>}</div>
          <div className="mt-0.5 text-xs text-slate-400">{c.detail}</div>
          {!c.ok && c.action && c.action !== 'recovery' && <button className="mt-1.5 text-xs text-cyan-300 hover:underline" onClick={() => onAction(c.action!)}>Fix this →</button>}
          {!c.ok && c.action === 'recovery' && <button className="mt-1.5 text-xs text-cyan-300 hover:underline" onClick={() => void recovery()}>Make a backup and test it →</button>}
        </div>
      </div>)}
    </div>
  </Section>
}

// ---- 171B startup ---------------------------------------------------------------------------

function StartupPanel({ service, refresh }: { service: Service, refresh: () => void }) {
  const { error, run } = useError()
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const install = () => run(async () => {
    setBusy(true)
    try {
      const r = await call('/system/service/install', { method: 'POST', body: JSON.stringify({ handover: true }) })
      if (r.handing_over) {
        setNote('Moving to the background… This page reconnects by itself, and you can close the Terminal window.')
        const back = await waitForBackend(120)
        setNote(back ? 'Mac Local AI OS now runs in the background and starts by itself after login.' : 'The background copy did not answer yet. Check Settings > Startup again in a minute.')
      } else setNote('Turned on. It starts by itself after the next login.')
      refresh()
    } finally { setBusy(false) }
  })
  const remove = () => run(async () => {
    const r = await call('/system/service/uninstall', { method: 'POST' })
    setNote(r.stopping ? 'Turned off. The app stops now; start it again from Terminal with scripts/run-backend.sh.' : 'Turned off. The app no longer starts after login.')
    refresh()
  })
  return <Section icon={<Power size={16} className="text-cyan-300"/>} title="Start after login"
    subtitle="Runs Mac Local AI OS in the background as a macOS login item (LaunchAgent): it starts after a restart and FileVault unlock, with no Terminal windows. It restarts itself if it ever crashes.">
    <ErrorLine error={error}/>
    {note && <div className="mb-3 rounded-lg border border-cyan-800 bg-cyan-950/30 p-2 text-xs text-cyan-200">{note}</div>}
    {!service.supported && <p className="text-xs text-slate-400">Only available on macOS.</p>}
    {service.supported && <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        {service.installed
          ? <Pill tone={service.needs_disk_access ? 'warn' : service.running ? 'ok' : 'info'}>{service.needs_disk_access ? 'Blocked by macOS privacy' : service.running ? `Running (pid ${service.pid})` : 'On, waiting'}</Pill>
          : <Pill tone="off">Off</Pill>}
        {!service.installed && <button className="os-action" disabled={busy} onClick={() => void install()}>
          {busy ? <Loader2 size={14} className="animate-spin"/> : <Power size={14}/>}Turn on</button>}
        {service.installed && <ConfirmButton danger question="Stop starting after login?" onConfirm={() => void remove()}><Power size={14}/>Turn off</ConfirmButton>}
      </div>
      {service.needs_disk_access && <div className="rounded-xl border border-amber-800 bg-amber-950/30 p-3 text-xs text-amber-100">
        <div className="font-semibold">One step for macOS: allow access to the Documents folder</div>
        <p className="mt-1 text-amber-200/90">The app lives in Documents, and macOS blocks background programs from reading it until you allow them. Open Full Disk Access, press +, and add these programs (press ⌘⇧G in the file window and paste the path):</p>
        <ul className="mt-2 space-y-1 font-mono">{service.access_programs.map(p => <li key={p} className="rounded bg-black/30 px-2 py-1">{p}</li>)}</ul>
        <button className="os-action mt-2" onClick={() => void run(async () => { await call('/system/service/privacy', { method: 'POST' }) })}><ExternalLink size={14}/>Open Full Disk Access</button>
        <p className="mt-2 text-amber-200/80">The service tries again every few seconds, so it starts as soon as access is allowed.</p>
      </div>}
      <div className="grid gap-2 text-xs text-slate-400 md:grid-cols-2">
        <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-2"><div className="text-slate-500">Login item</div><div className="break-all font-mono">{service.plist}</div></div>
        <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-2"><div className="text-slate-500">Logs</div>{service.logs.map(l => <div key={l} className="break-all font-mono">{l}</div>)}</div>
      </div>
    </div>}
  </Section>
}

// ---- 171I updates ---------------------------------------------------------------------------

type Check4 = GitInfo & { available: boolean, message: string, behind?: number, changes?: { hash: string, subject: string }[], new_version?: string | null }

function UpdatesPanel({ git }: { git: GitInfo }) {
  const [c, setC] = useState<Check4 | null>(null)
  const [job, setJob] = useState<Job | null>(null)
  const [checking, setChecking] = useState(false)
  const { error, run } = useError()
  const check = () => run(async () => { setChecking(true); try { setC(await call('/system/updates')) } finally { setChecking(false) } })
  const apply = () => run(async () => {
    const { job_id } = await call('/system/updates/apply', { method: 'POST' })
    const j = await waitJob(job_id, setJob)
    if (j.status === 'completed') { await waitForBackend(180); location.reload() }
  })
  const steps = (job?.result as { steps?: { step: string, ok: boolean }[] } | null)?.steps ?? []
  return <Section icon={<Download size={16} className="text-cyan-300"/>} title="Updates"
    subtitle="Downloads the newest version from the repository this copy was installed from, updates packages, rebuilds the app and restarts. A copy of every database is taken first, and nothing you changed here is overwritten."
    right={<button className="os-action" disabled={checking} onClick={() => void check()}>{checking ? <Loader2 size={14} className="animate-spin"/> : <RefreshCw size={14}/>}Check for updates</button>}>
    <ErrorLine error={error}/>
    <div className="grid gap-2 text-xs md:grid-cols-3">
      <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-2"><div className="text-slate-500">Installed</div><div className="font-semibold">{git.version}{git.commit ? ` · ${git.commit.hash}` : ''}</div>{git.commit && <div className="text-slate-400">{git.commit.subject}</div>}</div>
      <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-2"><div className="text-slate-500">Source</div><div className="break-all">{git.remote ?? 'Not linked to an online repository yet'}</div>{git.branch && <div className="text-slate-400">branch {git.branch}</div>}</div>
      <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-2"><div className="text-slate-500">Local changes</div><div>{git.changed_files ? `${git.changed_files} file(s) edited here` : 'None'}</div></div>
    </div>
    {c && <div className={`mt-3 rounded-xl border p-3 text-sm ${c.available ? 'border-cyan-800 bg-cyan-950/30' : 'border-slate-800 bg-slate-950/40'}`}>
      <div className="font-semibold">{c.available && c.new_version ? `Version ${c.new_version} is available.` : c.message}</div>
      {c.available && <>
        <ul className="mt-2 space-y-0.5 text-xs text-slate-300"><More as="li" items={c.changes ?? []}>{x => <li key={x.hash}><span className="font-mono text-slate-500">{x.hash}</span> {x.subject}</li>}</More></ul>
        <div className="mt-3"><ConfirmButton question="Install the update and restart?" onConfirm={() => void apply()} disabled={job?.status === 'running'}><Download size={14}/>Install update</ConfirmButton></div>
      </>}
    </div>}
    {job && <div className="mt-3 rounded-xl border border-slate-800 bg-slate-950/40 p-3 text-xs">
      {job.status === 'running' && <div className="flex items-center gap-2"><Loader2 size={13} className="animate-spin"/>{job.progress}…</div>}
      {job.status === 'failed' && <div className="text-rose-300">Update stopped: {job.error}</div>}
      {job.status === 'completed' && <div className="text-emerald-300">Updated. Restarting and reloading…</div>}
      <ul className="mt-1 space-y-0.5">{steps.map(s => <li key={s.step} className="flex items-center gap-1.5">{s.ok ? <CheckCircle2 size={12} className="text-emerald-300"/> : <XCircle size={12} className="text-rose-300"/>}{s.step}</li>)}</ul>
    </div>}
  </Section>
}

// ---- 171H databases -------------------------------------------------------------------------

function DatabasePanel() {
  const [s, setS] = useState<DbStatus | null>(null)
  const [checking, setChecking] = useState(false)
  const { error, run } = useError()
  const load = (check = false) => run(async () => { setChecking(check); try { setS(await call(`/system/database${check ? '?check=true' : ''}`)) } finally { setChecking(false) } })
  usePoll(() => load(true), 300000)
  const total = s?.databases.reduce((a, d) => a + d.size_bytes, 0) ?? 0
  return <Section icon={<Database size={16} className="text-cyan-300"/>} title="Databases"
    subtitle="All data is kept in SQLite files on this Mac. Each part upgrades its own tables when a new version starts; before that, a copy of every database is saved automatically (the last 5 are kept)."
    right={<div className="flex gap-2">
      <button className="os-action" disabled={checking} onClick={() => void load(true)}>{checking ? <Loader2 size={14} className="animate-spin"/> : <ShieldCheck size={14}/>}Check integrity</button>
      <button className="os-action" onClick={() => void run(async () => { await call('/system/database/snapshot', { method: 'POST' }); await load() })}><ArchiveRestore size={14}/>Save a copy now</button>
    </div>}>
    <ErrorLine error={error}/>
    {s && <>
      <div className="mb-3 text-xs text-slate-400">{s.databases.length} databases, {bytes(total)} in total.</div>
      <div className="grid gap-2 md:grid-cols-2 xl:grid-cols-3">
        <More first={6} items={[...s.databases].sort((a, b) => Number(a.ok !== false) - Number(b.ok !== false))}>{d => <div key={d.file} className="rounded-xl border border-slate-800 bg-slate-950/40 p-3">
          <div className="flex items-center justify-between gap-2">
            <div className="font-medium">{d.name}</div>
            {d.ok === true && <Pill tone="ok"><CheckCircle2 size={10}/>healthy</Pill>}
            {d.ok === false && <Pill tone="bad"><XCircle size={10}/>problem</Pill>}
          </div>
          <div className="mt-1 text-xs text-slate-400">{d.file} · {bytes(d.size_bytes)} · {d.tables ?? '?'} tables{d.schema_version ? ` · schema v${d.schema_version}` : ''}</div>
          {d.problem && <div className="mt-1 text-xs text-rose-300">{d.problem}</div>}
        </div>}</More>
      </div>
      <div className="mt-4 grid gap-3 md:grid-cols-2">
        <div><h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-slate-500">Version history</h3>
          {s.upgrades.length ? <ul className="space-y-1 text-xs"><More as="li" items={s.upgrades}>{u => <li key={u.at} className="rounded-lg border border-slate-800 bg-slate-950/40 px-2 py-1">
            {u.from ? <>Updated {u.from} → <b>{u.to}</b></> : <>Installed <b>{u.to}</b></>} <span className="text-slate-500">· {when(u.at)}</span></li>}</More></ul>
            : <p className="text-xs text-slate-400">No upgrades yet.</p>}</div>
        <div><h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-slate-500">Saved copies (data/upgrade-backups)</h3>
          {s.upgrade_backups.length ? <ul className="space-y-1 text-xs"><More as="li" items={s.upgrade_backups}>{b => <li key={b.name} className="rounded-lg border border-slate-800 bg-slate-950/40 px-2 py-1 font-mono">{b.name} <span className="font-sans text-slate-500">· {b.files} files · {bytes(b.size_bytes)}</span></li>}</More></ul>
            : <p className="text-xs text-slate-400">None yet. One is made automatically before every upgrade.</p>}</div>
      </div>
    </>}
  </Section>
}

// ---- 171J configuration ---------------------------------------------------------------------

function ConfigPanel({ canRestart }: { canRestart: boolean }) {
  const file = useRef<HTMLInputElement>(null)
  const [doc, setDoc] = useState<Record<string, unknown> | null>(null)
  const [items, setItems] = useState<PreviewItem[] | null>(null)
  const [pick, setPick] = useState<Set<string>>(new Set())
  const [done, setDone] = useState('')
  const { error, run, setError } = useError()
  const exportCfg = () => run(async () => {
    await ensureSession()
    const r = await fetch('/api/v1/system/config/export', { cache: 'no-store' })
    if (!r.ok) throw new Error(`Export failed (HTTP ${r.status})`)
    const blob = await r.blob()
    const name = /filename="([^"]+)"/.exec(r.headers.get('content-disposition') ?? '')?.[1] ?? 'mac-local-ai-os-config.json'
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob); a.download = name; a.click()
    setTimeout(() => URL.revokeObjectURL(a.href), 2000)
  })
  const open = (f: File) => run(async () => {
    setDone('')
    let parsed: Record<string, unknown>
    try { parsed = JSON.parse(await f.text()) } catch { throw new Error('This file is not valid JSON') }
    const p = await call('/system/config/preview', { method: 'POST', body: JSON.stringify({ doc: parsed }) })
    setDoc(parsed); setItems(p.items)
    setPick(new Set((p.items as PreviewItem[]).filter(i => i.change !== 'same').map(i => `${i.kind}:${i.id}`)))
  })
  const apply = () => run(async () => {
    const r = await call('/system/config/import', { method: 'POST', body: JSON.stringify({ doc, selected: [...pick] }) })
    setDone(`Imported ${r.applied.length} item(s).${r.kept_copies ? ' Replaced files were saved first.' : ''}`)
    setDoc(null); setItems(null)
  })
  const kindLabel = { setting: 'Setting', agent: 'Agent', workflow: 'Workflow' }
  return <Section icon={<FileUp size={16} className="text-cyan-300"/>} title="Export / import configuration"
    subtitle="Move your setup to another Mac or keep it safe: providers and connections (names only), policies, presets, prices, budgets, alerts, backup schedule, Bot City layout, agents and workflows. Never included: API keys, passwords, users, certificates, chats, documents or agent memory.">
    <ErrorLine error={error}/>
    <div className="flex flex-wrap gap-2">
      <button className="os-action" onClick={() => void exportCfg()}><Download size={14}/>Export to a file</button>
      <button className="os-action" onClick={() => { setError(''); file.current?.click() }}><Upload size={14}/>Import a file…</button>
      <input ref={file} type="file" accept="application/json,.json" className="hidden"
        onChange={e => { const f = e.target.files?.[0]; e.target.value = ''; if (f) void open(f) }}/>
    </div>
    {done && <div className="mt-3 flex flex-wrap items-center gap-3 rounded-lg border border-emerald-800 bg-emerald-950/30 p-2 text-xs text-emerald-200">{done}
      {canRestart && <button className="os-action" onClick={() => void run(async () => { await call('/system/restart', { method: 'POST' }); await waitForBackend(); location.reload() })}><RefreshCw size={13}/>Restart to apply everything</button>}</div>}
    {items && <div className="mt-4">
      <div className="mb-2 text-xs text-slate-400">Choose what to import. Imported workflows start switched off. Nothing changes until you press Import.</div>
      <div className="grid gap-1.5 md:grid-cols-2">{items.map(i => {
        const key = `${i.kind}:${i.id}`
        return <label key={key} className={`flex items-center gap-2 rounded-lg border border-slate-800 bg-slate-950/40 px-2 py-1.5 text-xs ${i.change === 'same' ? 'opacity-50' : ''}`}>
          <input type="checkbox" disabled={i.change === 'same'} checked={pick.has(key)}
            onChange={e => { const n = new Set(pick); if (e.target.checked) n.add(key); else n.delete(key); setPick(n) }}/>
          <span className="text-slate-500">{kindLabel[i.kind]}</span><span className="flex-1 font-medium">{i.label}</span>
          {i.change === 'new' && <Pill tone="info">new</Pill>}{i.change === 'replace' && <Pill tone="warn">replaces current</Pill>}{i.change === 'same' && <Pill tone="off">no change</Pill>}
        </label>
      })}</div>
      <div className="mt-3 flex gap-2">
        <button className="os-action" disabled={!pick.size} onClick={() => void apply()}><Upload size={14}/>Import {pick.size} item(s)</button>
        <button className="os-action" onClick={() => { setDoc(null); setItems(null) }}>Cancel</button>
      </div>
    </div>}
  </Section>
}


// ---- 172E: time zone for "what time is it" answers --------------------------------

type Tz = { timezone: string, mac_zone: string | null, effective: string, now: string, zones: string[] }

function TimezonePanel() {
  const [tz, setTz] = useState<Tz | null>(null)
  const [saved, setSaved] = useState(false)
  const { error, run } = useError()
  usePoll(() => run(async () => setTz(await call('/system/timezone'))), 60000)
  const save = (zone: string) => run(async () => {
    setTz(await call('/system/timezone', { method: 'PUT', body: JSON.stringify({ timezone: zone }) }))
    setSaved(true); window.setTimeout(() => setSaved(false), 2500)
  })
  const local = tz ? new Date(tz.now).toLocaleString(undefined, { timeZone: tz.effective, weekday: 'long', day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit' }) : '…'
  return <Section icon={<Clock size={16} className="text-cyan-300"/>} title="Time zone"
    subtitle="Answers about the time and date use this zone. For any city or zone you name in a question (e.g. “time in Warsaw”), the exact time there is computed by the app, not guessed by the model.">
    <ErrorLine error={error}/>
    {tz && <div className="grid gap-4 md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <label className="grid gap-1 text-xs text-slate-400">Your time zone
        <select className="os-field" value={tz.timezone} onChange={e => void save(e.target.value)}>
          <option value="">Same as this Mac{tz.mac_zone ? ` (${tz.mac_zone})` : ''}</option>
          {tz.zones.map(z => <option key={z} value={z}>{z.replace(/_/g, ' ')}</option>)}
        </select>
        {saved && <span className="flex items-center gap-1 text-emerald-300"><CheckCircle2 size={12}/> Saved. Used from the next question.</span>}
      </label>
      <div className="rounded-xl border border-slate-800 bg-slate-950/40 p-3">
        <div className="text-[11px] uppercase tracking-wide text-slate-500">Now in {tz.effective.replace(/_/g, ' ')}</div>
        <div className="mt-1 text-lg font-semibold">{local}</div>
      </div>
    </div>}
  </Section>
}

type DataSettings = {
  retention: Record<string, number>, limits: { agent_workers: number },
  labels: Record<string, string>, would_remove: Record<string, number>,
}
const KEEP = [
  { value: 0, label: 'Forever' }, { value: 7, label: '7 days' }, { value: 30, label: '30 days' }, { value: 90, label: '90 days' },
  { value: 180, label: '6 months' }, { value: 365, label: '1 year' }, { value: 730, label: '2 years' },
]

function RetentionPanel() {
  const [d, setD] = useState<DataSettings | null>(null)
  const [draft, setDraft] = useState<DataSettings | null>(null)
  const [done, setDone] = useState('')
  const { error, run } = useError()
  usePoll(() => run(async () => { const r = await call('/system/data-settings'); setD(r); setDraft(x => x ?? r) }), 120000)
  if (!d || !draft) return <ErrorLine error={error}/>
  const changed = JSON.stringify([draft.retention, draft.limits]) !== JSON.stringify([d.retention, d.limits])
  const save = () => run(async () => {
    const r = await call('/system/data-settings', { method: 'PUT', body: JSON.stringify({ retention: draft.retention, limits: draft.limits }) })
    setD(r); setDraft(r); setDone('Saved. Limits apply now; old data is cleaned within a few hours, or now with Clean up now.')
  })
  const cleanup = () => run(async () => {
    const r = await call('/system/cleanup', { method: 'POST' })
    const n = Object.values(r.removed as Record<string, number>).reduce((a, b) => a + b, 0)
    setDone(n ? `Removed ${n} old item(s).` : 'Nothing to remove.')
    const fresh = await call('/system/data-settings'); setD(fresh); setDraft(fresh)
  })
  const pending = Object.values(d.would_remove).reduce((a, b) => a + b, 0)
  const options = (v: number) => KEEP.some(k => k.value === v) ? KEEP : [...KEEP, { value: v, label: `${v} days` }]
  return <div className="space-y-5">
    <ErrorLine error={error}/>
    {done && <div className="flex items-center gap-2 text-xs text-emerald-300"><CheckCircle2 size={13}/>{done}</div>}
    <Section icon={<Eraser size={16} className="text-amber-300"/>} title="Data retention"
      subtitle="How long finished items are kept. Only finished chats, tasks and runs are removed, never anything still running. The audit log is never trimmed; telemetry history has its own setting in Mac > Hardware. Back up first if you may need old data."
      right={<ConfirmButton question={pending ? `Remove ${pending} old item(s) now?` : 'Nothing is old enough yet. Run anyway?'}
        onConfirm={() => void cleanup()}><Eraser size={14}/> Clean up now</ConfirmButton>}>
      <div className="grid gap-3 md:grid-cols-2">
        {Object.entries(d.labels).map(([key, label]) => <label key={key} className="grid gap-1 rounded-xl border border-slate-800 bg-slate-950/40 p-3 text-xs text-slate-400">
          <span className="text-sm text-slate-200">{label}</span>
          <select className="os-field" value={draft.retention[key]}
            onChange={e => setDraft({ ...draft, retention: { ...draft.retention, [key]: Number(e.target.value) } })}>
            {options(draft.retention[key]).map(o => <option key={o.value} value={o.value}>{o.value ? `Keep ${o.label}` : 'Keep forever'}</option>)}
          </select>
          {d.would_remove[key] > 0 && <span className="text-amber-300">{d.would_remove[key]} item(s) are older than this and will be removed.</span>}
        </label>)}
      </div>
    </Section>
    <Section icon={<Cpu size={16} className="text-cyan-300"/>} title="Resource limits"
      subtitle="Each running agent uses the AI engine; more at once is faster for teams but shares the Mac's GPU and memory.">
      <label className="grid max-w-md gap-1 text-xs text-slate-400">
        <span className="text-sm text-slate-200">Agents working at the same time: {draft.limits.agent_workers}</span>
        <input type="range" min={1} max={8} value={draft.limits.agent_workers}
          onChange={e => setDraft({ ...draft, limits: { agent_workers: Number(e.target.value) } })}/>
        <span>Others wait in the queue. Applies at once, no restart.</span>
      </label>
    </Section>
    <div className="flex justify-end gap-2">
      <button className="os-action" disabled={!changed} onClick={() => setDraft(d)}>Undo changes</button>
      <button className="os-primary" disabled={!changed} onClick={() => void save()}>Save</button>
    </div>
  </div>
}
