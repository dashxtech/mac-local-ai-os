// Move downloaded models to an external SSD: copy + check, switch when the
// engine is idle, undo at any time. The app never deletes model files.
import { useState } from 'react'
import { ArrowLeftRight, CheckCircle2, HardDrive, Undo2, Usb } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ConfirmButton, ErrorLine, Meter, Pill, Section } from './ui'

type Size = { files: number, bytes: number } | null
type State = {
  cache: string, on_ssd: boolean, target: string | null, target_missing: boolean, size: Size,
  mac_copies: { path: string, size: Size }[],
  volumes: { name: string, path: string, free_bytes: number, total_bytes: number }[],
  job: { state: string, copied_bytes?: number, total_bytes?: number, error?: string | null, target?: string, volume?: string },
}

const gb = (b?: number | null) => b == null ? '—' : `${(b / 1e9).toFixed(b < 10e9 ? 1 : 0)} GB`

export function ModelStorage() {
  const [s, setS] = useState<State | null>(null)
  const [vol, setVol] = useState('')
  const { error, run } = useError()
  const load = () => run(async () => setS(await call('/system/storage')))
  usePoll(load, s && ['copying', 'verifying'].includes(s.job.state) ? 1500 : 15000, [s?.job.state])
  const post = (path: string, body?: object) => run(async () => {
    await call(`/system/storage/${path}`, { method: 'POST', ...(body ? { body: JSON.stringify(body) } : {}) }); await load()
  })
  if (!s) return <ErrorLine error={error}/>
  const job = s.job
  const busy = ['copying', 'verifying'].includes(job.state)
  const need = s.size?.bytes ?? 0
  return <Section icon={<HardDrive size={16}/>} title="Models on an external SSD"
    subtitle="Free space on the Mac by keeping your downloaded models on a fast external SSD. The app copies and checks every file first, switches only when the engine is idle, and keeps the Mac copy until you delete it yourself."
    right={s.on_ssd ? <Pill tone="violet"><Usb size={11}/> Models run from the SSD</Pill> : <Pill tone="info">Models on this Mac</Pill>}>
    <ErrorLine error={error}/>
    <div className="space-y-3 text-xs">
      <div className="flex flex-wrap gap-x-6 gap-y-1 text-slate-400">
        <span>Models: <b className="text-slate-200">{gb(s.size?.bytes)}</b>{s.size ? ` in ${s.size.files.toLocaleString()} files` : ''}</span>
        <span className="font-mono">{s.on_ssd ? s.target : s.cache}</span>
      </div>
      {s.target_missing && <div className="rounded-lg border border-rose-800 bg-rose-950/30 p-2 text-rose-200">
        The SSD with your models is not connected. The engine cannot load models until you plug it in, or press Undo to use the Mac copy.</div>}

      {!s.on_ssd && !busy && job.state !== 'copied' && <>
        {s.volumes.length === 0
          ? <p className="text-slate-500">No external disk is connected. Plug in an SSD (APFS, Thunderbolt or USB 4 recommended) and it shows up here.</p>
          : <div className="space-y-2">
            {s.volumes.map(v => {
              const fits = v.free_bytes > need * 1.05
              return <label key={v.path} className={`flex cursor-pointer items-center gap-3 rounded-lg border px-3 py-2 ${vol === v.path ? 'border-cyan-600 bg-cyan-950/20' : 'border-slate-800'} ${fits ? '' : 'opacity-50'}`}>
                <input type="radio" disabled={!fits} checked={vol === v.path} onChange={() => setVol(v.path)}/>
                <Usb size={15} className="text-slate-400"/>
                <span className="w-40 font-medium">{v.name}</span>
                <div className="flex-1"><Meter value={100 - (v.free_bytes / v.total_bytes) * 100}/></div>
                <span className="w-32 text-right text-slate-400">{gb(v.free_bytes)} free{fits ? '' : ' (too small)'}</span>
              </label>
            })}
            <button className="os-primary" disabled={!vol} onClick={() => void post('copy', { volume: vol })}><ArrowLeftRight size={14}/> Copy models to the SSD</button>
          </div>}
      </>}

      {busy && <div className="space-y-1">
        <div className="flex justify-between text-slate-400"><span>{job.state === 'verifying' ? 'Checking every file…' : 'Copying…'}</span>
          <span>{gb(job.copied_bytes)} of {gb(job.total_bytes)}</span></div>
        <Meter value={job.total_bytes ? 100 * (job.copied_bytes ?? 0) / job.total_bytes : 0}/>
        <button className="os-action" onClick={() => void post('cancel')}>Cancel</button>
      </div>}

      {job.state === 'failed' && <div className="text-rose-300">Copy failed: {job.error}. Nothing changed on the Mac.</div>}

      {job.state === 'copied' && !s.on_ssd && <div className="space-y-2 rounded-lg border border-emerald-800 bg-emerald-950/20 p-3">
        <div className="flex items-center gap-2 text-emerald-300"><CheckCircle2 size={14}/> All files copied and checked on the SSD.</div>
        <p className="text-slate-400">Switch now: the Mac folder is renamed (not deleted) and the engine loads models from the SSD on its next start. Keep the SSD plugged in.</p>
        <ConfirmButton question="Switch models to the SSD?" onConfirm={() => void post('switch')}><Usb size={14}/> Use the SSD</ConfirmButton>
      </div>}

      {s.on_ssd && <div className="flex flex-wrap items-center gap-3">
        <ConfirmButton question="Use the Mac copy again?" onConfirm={() => void post('undo')} disabled={s.mac_copies.length === 0}><Undo2 size={14}/> Undo (back to the Mac)</ConfirmButton>
        {s.mac_copies.length === 0 && <span className="text-slate-500">The Mac copy was deleted; Undo is not possible.</span>}
      </div>}

      {s.mac_copies.length > 0 && <div className="rounded-lg border border-slate-800 p-3 text-slate-400">
        Mac copy kept for safety: {s.mac_copies.map(m => <div key={m.path} className="font-mono text-[11px] text-slate-300">{m.path} ({gb(m.size?.bytes)})</div>)}
        When the engine has worked from the SSD for a while, delete this folder in Finder to free the space. Undo needs it.
      </div>}
    </div>
  </Section>
}
