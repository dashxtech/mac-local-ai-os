// Tools > Methods: show a task once in an app, replay it later without a model.
import { useCallback, useState } from 'react'
import { Circle, Play, Trash2, X } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { openSettingsTab } from '../lib/nav'
import { ConfirmButton, ErrorLine, Pill, Section, Toggle } from './ui'
import { More } from './More'

type Step = { kind: string, text_line: string, ask?: boolean }
type Recording = { id: string, name: string, app: string, steps: Step[], runs: number, last_run: string | null, last_ok: boolean | null }
type Live = { active: boolean, recording: { app: string, steps: string[] } | null }

export function MacRecordings() {
  const [items, setItems] = useState<Recording[] | null>(null)
  const [ready, setReady] = useState<boolean | null>(null)
  const [live, setLive] = useState<Live | null>(null)
  const [open, setOpen] = useState('')
  const [app, setApp] = useState('')
  const [name, setName] = useState('')
  const [pick, setPick] = useState<{ app: string, windows: { id: number, title: string }[] } | null>(null)
  const { error, run } = useError()
  const load = useCallback(() => run(async () => {
    const [s, l, r] = await Promise.all([call('/mac-control'), call('/mac-control/live'), call('/mac-control/recordings')])
    setReady(s.settings.enabled && s.running); setLive(l); setItems(r.recordings)
  }), [run])
  usePoll(load, live?.active ? 1500 : 6000, [live?.active])
  const post = (path: string, body: object = {}, after?: () => void) => run(async () => {
    await call('/mac-control' + path, { method: 'POST', body: JSON.stringify(body) }); after?.(); await load()
  })
  const patch = (r: Recording, body: object) => run(async () => { await call(`/mac-control/recordings/${r.id}`, { method: 'PATCH', body: JSON.stringify(body) }); await load() })
  const choose = () => run(async () => {
    const w = await call('/mac-control/windows?app=' + encodeURIComponent(app.trim()))
    if (w.windows.length > 1) setPick(w)
    else await post('/recordings/start', { app: app.trim() }, () => setApp(''))
  })
  if (!items) return error ? null : <ErrorLine error={error}/>      // only admins see recordings
  return <Section icon={<Circle size={16} className="text-rose-300"/>} title={`Recorded steps (${items.length})`}
    subtitle="Do something once in an app and replay it later without a model. Passwords are never recorded: at a sign-in or payment the replay waits for you. An agent with Mac control can replay a recording by its name.">
    <ErrorLine error={error}/>
    {ready === false && <p className="mb-3 text-xs text-slate-400">Recording needs Mac control. <button className="text-cyan-300 hover:underline" onClick={() => openSettingsTab('mac')}>Turn it on in Settings</button></p>}
    {ready && (live?.recording
      ? <div className="mb-3 space-y-2 rounded-xl border border-rose-900/60 bg-rose-950/10 p-3">
        <div className="font-medium">Recording {live.recording.app}: do the task now, then come back here</div>
        <ol className="max-h-48 list-decimal space-y-0.5 overflow-auto pl-6 text-xs text-slate-300">{live.recording.steps.map((x, i) => <li key={i}>{x}</li>)}</ol>
        <div className="flex flex-wrap gap-2">
          <input className="os-field min-w-40 flex-1 text-xs" placeholder="Name, for example Weekly report" value={name} onChange={e => setName(e.target.value)}/>
          <button className="os-primary" onClick={() => post('/recordings/finish', { name }, () => setName(''))}>Save</button>
          <button className="os-action" onClick={() => post('/recordings/finish', { keep: false })}>Discard</button>
        </div>
      </div>
      : <div className="mb-3 flex flex-wrap items-center gap-2">
        <input className="os-field min-w-40 flex-1 text-xs sm:max-w-xs" placeholder="App to record, for example Safari" value={app}
          onChange={e => { setApp(e.target.value); setPick(null) }} onKeyDown={e => { if (e.key === 'Enter' && app.trim()) void choose() }}/>
        <button className="os-primary" disabled={!app.trim() || live?.active} onClick={choose}><Circle size={13}/> Record</button>
      </div>)}
    {pick && !live?.recording && <div className="mb-3 space-y-1 rounded-xl border border-slate-800 p-3 text-xs">
      <div className="text-slate-400">Which window of {pick.app}?</div>
      {pick.windows.map(w => <button key={w.id} className="os-action block w-full truncate text-left"
        onClick={() => post('/recordings/start', { app: app.trim(), window: w.id }, () => { setPick(null); setApp('') })}>{w.title || 'Window without a title'}</button>)}
    </div>}
    {!items.length && <p className="rounded-lg border border-dashed border-slate-700 p-6 text-center text-slate-500">Nothing recorded yet.</p>}
    <div className="space-y-2"><More items={items}>{r => <div key={r.id} className="rounded-xl border border-slate-800 bg-slate-950/40">
      <div className="flex flex-wrap items-center gap-2 p-3">
        <button className="min-w-0 flex-1 text-left" onClick={() => setOpen(open === r.id ? '' : r.id)}>
          <div className="truncate font-medium">{r.name}</div>
          <div className="text-xs text-slate-500">{r.app} · {r.steps.length} step{r.steps.length === 1 ? '' : 's'}{r.last_run ? ` · last run ${new Date(r.last_run).toLocaleString()}` : ''}</div>
        </button>
        {r.last_ok !== null && <Pill tone={r.last_ok ? 'ok' : 'warn'}>{r.last_ok ? 'Worked' : 'Stopped early'}</Pill>}
        <button className="os-action" disabled={!ready || live?.active} onClick={() => post(`/recordings/${r.id}/replay`)}><Play size={13}/> Replay</button>
        <ConfirmButton danger question="Delete?" onConfirm={() => run(async () => { await call(`/mac-control/recordings/${r.id}`, { method: 'DELETE' }); await load() })}><Trash2 size={13}/></ConfirmButton>
      </div>
      {open === r.id && <ol className="space-y-1 border-t border-slate-800 p-3 text-xs">{r.steps.map((x, i) => <li key={i} className="flex flex-wrap items-center gap-2">
        <span className="w-5 text-slate-500">{i + 1}.</span><span className="min-w-0 flex-1 break-words">{x.text_line}</span>
        {x.kind === 'type' && <label className="flex items-center gap-1 text-slate-400"><Toggle on={!!x.ask} onChange={() => patch(r, { ask_step: i })}/> ask me each time</label>}
        {r.steps.length > 1 && <button className="text-slate-500 hover:text-rose-300" aria-label={`Remove step ${i + 1}`} onClick={() => patch(r, { remove_step: i })}><X size={13}/></button>}
      </li>)}</ol>}
    </div>}</More></div>
  </Section>
}
