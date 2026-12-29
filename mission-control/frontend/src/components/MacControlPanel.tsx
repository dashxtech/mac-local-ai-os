// Settings > Mac control: the switch, permissions, shortcuts, remote use.
import { useCallback, useState } from 'react'
import type { ReactNode } from 'react'
import { CheckCircle2, Keyboard, Loader2, Mic, MonitorSmartphone, MousePointerClick, ShieldCheck } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ErrorLine, Pill, Section, Toggle } from './ui'

type Settings = { enabled: boolean, remote: boolean, bar: boolean, voice_commands: boolean, cloud_pictures: boolean, bar_key: string, stop_key: string }
type Status = {
  settings: Settings, supported: boolean, installed: boolean, building: boolean, running: boolean, problem: string, outdated: boolean,
  here: boolean, permissions: Record<Permission, boolean> | null, shortcut_problem?: string,
  bar_keys: Record<string, string>, stop_keys: Record<string, string>,
  commands: { id: string, label: string, phrases: string[] }[],
}
type Permission = 'accessibility' | 'screen' | 'microphone'

// where: names of the macOS lists; macOS 27 renamed the Accessibility one
const PERMISSIONS: { id: Permission, name: string, why: string, where: string, add?: boolean }[] = [
  { id: 'accessibility', name: 'Accessibility', why: 'needed to read, click and type in the chosen window', add: true,
    where: 'Privacy & Security > Device Control and Data Access (called Accessibility in older macOS). The separate Accessibility page in the sidebar is something else.' },
  { id: 'screen', name: 'Screen Recording', why: 'for the live view, and for finding controls in a picture', add: true,
    where: 'Privacy & Security > Screen & System Audio Recording.' },
  { id: 'microphone', name: 'Microphone', why: 'for speaking in the floating bar',
    where: 'Privacy & Security > Microphone. The helper appears there after its first request.' },
]

function Row({ on, set, title, children, disabled }: { on: boolean, set: (v: boolean) => void, title: string, children: ReactNode, disabled?: boolean }) {
  return <div className="flex items-start gap-3 rounded-xl border border-slate-800 bg-slate-950/40 p-3">
    <Toggle on={on} onChange={set} disabled={disabled} label={title}/>
    <div className="min-w-0"><div className="font-medium">{title}</div><p className="mt-0.5 text-xs text-slate-400">{children}</p></div>
  </div>
}

export function MacControlPanel() {
  const [s, setS] = useState<Status | null>(null)
  const [phrases, setPhrases] = useState(false)
  const { error, run } = useError()
  const load = useCallback(() => run(async () => setS(await call('/mac-control'))), [run])
  usePoll(load, 4000)
  const put = (p: Partial<Settings>) => run(async () => setS(await call('/mac-control/settings', { method: 'PUT', body: JSON.stringify(p) })))
  const post = (path: string, body?: object) => run(async () => {
    await call('/mac-control' + path, { method: 'POST', ...(body ? { body: JSON.stringify(body) } : {}) })
    setS(await call('/mac-control'))
  })
  if (!s) return <ErrorLine error={error}/>
  const v = s.settings
  const locked = !s.here
  return <div className="space-y-5">
    <Section icon={<MousePointerClick size={16} className="text-cyan-300"/>} title="Mac control"
      subtitle="Agents can use one window of an app you choose: read it, click and type. Give an agent the Mac control tool in Agents > Create agent; no agent has it by default."
      right={s.building ? <Pill tone="info"><Loader2 size={11} className="animate-spin"/> Installing</Pill> : !v.enabled ? <Pill tone="off">Off</Pill>
        : s.running ? <Pill tone="ok">Running</Pill> : <Pill tone="warn">Not running</Pill>}>
      <ErrorLine error={error || s.problem}/>
      {!s.supported && <p className="mt-2 text-xs text-amber-300">Mac control works only when the app runs on a Mac.</p>}
      {locked && <p className="mt-2 text-xs text-amber-300">You are on another device. Change these settings on the Mac itself; from here you can only turn things off.</p>}
      <div className="mt-3 space-y-2">
        {!s.installed && <div className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-800 bg-slate-950/40 p-3">
          <div className="min-w-0 flex-1"><div className="font-medium">1. Install the helper</div>
            <p className="mt-0.5 text-xs text-slate-400">A small app, built on this Mac from the source in the project folder. Takes about a minute and needs Apple's Command Line Tools.</p></div>
          <button className="os-primary" disabled={s.building || locked || !s.supported} onClick={() => post('/install')}>{s.building ? 'Installing…' : 'Install'}</button>
        </div>}
        <Row on={v.enabled} set={x => put({ enabled: x })} title="Mac control is on" disabled={!v.enabled && (locked || !s.installed)}>
          Every click and every text is shown to you first. You can allow one app until the task ends; sending and deleting are still asked one by one.</Row>
        {s.installed && s.outdated && <div className="flex flex-wrap items-center gap-3 rounded-xl border border-amber-800/60 bg-amber-950/10 p-3">
          <p className="min-w-0 flex-1 text-xs text-slate-300">A newer helper is ready. After the update macOS asks for the permissions below again: remove the old entry there and add the new one.</p>
          <button className="os-action" disabled={s.building || locked} onClick={() => post('/install')}>Update helper</button>
        </div>}
      </div>
    </Section>

    {v.enabled && s.running && <Section icon={<CheckCircle2 size={16} className="text-cyan-300"/>} title="macOS permissions"
      subtitle="They go to “Mac Local AI OS Helper” only. Never give them to Python or Terminal.">
      <div className="space-y-2">{PERMISSIONS.map(p => <div key={p.id} className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-800 bg-slate-950/40 p-3">
        <div className="min-w-0 flex-1"><span className="font-medium">{p.name}</span> <span className="text-xs text-slate-400">{p.why}</span></div>
        {s.permissions?.[p.id] ? <Pill tone="ok">Allowed</Pill>
          : <button className="os-action" disabled={locked} onClick={() => post('/permissions', { kind: p.id })}>Open macOS settings</button>}
        {!s.permissions?.[p.id] && <p className="w-full text-xs text-slate-500">By hand: System Settings &gt; {p.where}{p.add && ' If “Mac Local AI OS Helper” is not in the list, click + and choose it.'}</p>}
      </div>)}</div>
      {PERMISSIONS.some(p => p.add && !s.permissions?.[p.id]) &&
        <button className="os-action mt-2" disabled={locked} onClick={() => post('/reveal')}>Show helper in Finder</button>}
      <p className="mt-2 text-xs text-slate-500">After allowing Screen Recording, macOS may ask to reopen the helper. Turn Mac control off and on again if the status does not change.</p>
    </Section>}

    <Section icon={<Keyboard size={16} className="text-cyan-300"/>} title="Shortcuts and voice"
      subtitle="They work over any app while Mac control is on.">
      {s.shortcut_problem && <p className="mb-3 text-xs text-amber-300">{s.shortcut_problem}</p>}
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="grid gap-1 text-xs text-slate-400">Stop everything at once
          <select className="os-field" value={v.stop_key} disabled={locked} onChange={e => put({ stop_key: e.target.value })}>
            {Object.entries(s.stop_keys).map(([k, name]) => <option key={k} value={k}>{name}</option>)}</select></label>
        <label className="grid gap-1 text-xs text-slate-400">Open the floating bar
          <select className="os-field" value={v.bar_key} disabled={locked || !v.bar} onChange={e => put({ bar_key: e.target.value })}>
            {Object.entries(s.bar_keys).map(([k, name]) => <option key={k} value={k}>{name}</option>)}</select></label>
      </div>
      <div className="mt-3 space-y-2">
        <Row on={v.bar} set={x => put({ bar: x })} title="Floating bar" disabled={locked}>
          A small bar over the app you are in: ask a question or start an agent. Press the shortcut again to speak.</Row>
        <Row on={v.voice_commands} set={x => put({ voice_commands: x })} title="Instant voice commands" disabled={locked}>
          Phrases like “scroll down” or “przewiń w dół” run at once, without a model, in the bar and in Talk.{' '}
          <button className="text-cyan-300 hover:underline" onClick={() => setPhrases(!phrases)}>{phrases ? 'Hide phrases' : 'Show all phrases'}</button></Row>
      </div>
      {phrases && <div className="mt-3 grid gap-2 text-xs sm:grid-cols-2">{s.commands.map(c => <div key={c.id} className="rounded-lg border border-slate-800 p-2">
        <div className="flex items-center gap-1 font-medium"><Mic size={12} className="text-cyan-300"/>{c.label}</div>
        <div className="mt-0.5 text-slate-400">{c.phrases.join(' · ')}</div></div>)}</div>}
    </Section>

    <Section icon={<MonitorSmartphone size={16} className="text-cyan-300"/>} title="Other devices and cloud models" subtitle="Both are off until you turn them on here, on the Mac.">
      <div className="space-y-2">
        <Row on={v.remote} set={x => put({ remote: x })} title="Allow from other devices" disabled={locked && !v.remote}>
          Start and approve Mac control from your phone over DashX private access or your home network, with a live view of the window and a Stop button. Telegram, Discord, WhatsApp and iMessage never can.</Row>
        <Row on={v.cloud_pictures} set={x => put({ cloud_pictures: x })} title="Cloud models may see pictures of the window" disabled={locked}>
          Used only when an app does not describe its buttons and no local vision model answers. Pictures cannot be masked. Text of the window follows the agent's own engine and secret masking.</Row>
      </div>
    </Section>

    <Section icon={<ShieldCheck size={16} className="text-cyan-300"/>} title="What it never does">
      <ul className="list-disc space-y-1 pl-5 text-xs text-slate-300">
        <li>Sign in or pay. On such a page the agent stops and asks you to do that part.</li>
        <li>Use password managers, System Settings, terminals, script and code editors, or this app itself.</li>
        <li>Work from chat channels, automations or workflows, or while the Mac is locked.</li>
        <li>Click when the window changed after your OK. It looks again and asks again.</li>
      </ul>
    </Section>
  </div>
}
