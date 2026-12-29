// Add-ons: everything optional in one place (voices, helper model, agent tools).
// Tick what you want and install it in one go; big downloads run one after another
// in the background. Installed add-ons show their size on disk and can be removed.
import { useCallback, useState, type ReactNode } from 'react'
import { Bot, Check, Download, ExternalLink, Loader2, Mic, PackagePlus, Sparkles, Store, Trash2, TriangleAlert } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { go, openToolsTab } from '../lib/nav'
import { ErrorLine, Pill, Section } from './ui'
import { CheckButton, UpdateLine, useUpdates } from './Updates'

type Item = {
  id: string, group: string, title: string, about: string, size: string, recommended: boolean, installed: boolean,
  supported: boolean, running: boolean, step: string | null, error: string | null, needs?: string | null, detail?: string | null,
  license?: string, license_url?: string, accept?: boolean, accept_text?: string, accepted?: boolean, removable?: boolean,
  requires?: string, in_use?: boolean, disk_bytes?: number | null,
}
type View = { items: Item[], queue: { running: boolean, current: string | null, done: string[], failed: Record<string, string> } }

const GROUPS: { id: string, title: string, icon: ReactNode }[] = [
  { id: 'Voice', title: 'Voice', icon: <Mic size={14} className="text-cyan-300"/> },
  { id: 'Assistant', title: 'Assistant', icon: <Sparkles size={14} className="text-violet-300"/> },
  { id: 'Agents', title: 'Agents', icon: <Bot size={14} className="text-emerald-300"/> },
]

function bytes(n?: number | null) {
  if (!n) return ''
  const gb = n / 1024 ** 3
  return gb >= 1 ? `${gb.toFixed(1)} GB` : `${Math.max(1, Math.round(n / 1024 ** 2))} MB`
}

export function ExtrasPanel() {
  const [v, setV] = useState<View | null>(null)
  const [pick, setPick] = useState<Set<string> | null>(null)
  const [accepted, setAccepted] = useState<Set<string>>(new Set())
  const [confirm, setConfirm] = useState('')
  const [removing, setRemoving] = useState('')
  const { error, run } = useError()
  const load = useCallback(() => run(async () => {
    const r: View = await call('/extras')
    setV(r)
    setPick(p => p ?? new Set(r.items.filter(i => i.recommended && !i.installed && i.supported).map(i => i.id)))
  }), [run])
  const busy = !!v && (v.queue.running || v.items.some(i => i.running))
  const versions = useUpdates(['addon', 'model'], load)
  usePoll(load, busy ? 3000 : 20000, [busy ? 1 : 0])
  if (!v || !pick) return <ErrorLine error={error}/>
  const byId = Object.fromEntries(v.items.map(i => [i.id, i]))
  const chosen = v.items.filter(i => pick.has(i.id) && !i.installed && i.supported)
  const blocked = chosen.filter(i => i.accept && !i.accepted && !accepted.has(i.id))
  const toggle = (id: string) => setPick(p => {
    const n = new Set(p)
    if (n.has(id)) n.delete(id)
    else {
      n.add(id)
      const need = byId[id]?.requires
      if (need && !byId[need]?.installed) n.add(need)      // a voice needs the voice engine
    }
    return n
  })
  const install = () => run(async () => setV(await call('/extras/install', {
    method: 'POST', body: JSON.stringify({ ids: chosen.map(i => i.id), accept: [...accepted] }),
  })))
  const remove = (id: string) => run(async () => {
    setRemoving(id)
    try { setV(await call('/extras/remove', { method: 'POST', body: JSON.stringify({ id }) })) } finally { setRemoving(''); setConfirm('') }
  })

  const card = (i: Item) => {
    const ticked = pick.has(i.id) && !i.installed
    return <div key={i.id} className={`rounded-xl border p-3 ${ticked ? 'border-cyan-700/60 bg-cyan-950/20' : 'border-slate-800'}`}>
      <div className="flex items-start gap-3">
        <input type="checkbox" aria-label={`Install ${i.title}`} className="mt-1 accent-cyan-400" disabled={i.installed || !i.supported || busy}
          checked={i.installed || pick.has(i.id)} onChange={() => toggle(i.id)}/>
        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-medium text-slate-100">{i.title}</span>
            {i.recommended && !i.installed && <Pill tone="violet">recommended</Pill>}
            {i.in_use && <Pill tone="info">in use</Pill>}
          </div>
          <div className="text-slate-400">{i.about}</div>
          <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-slate-500">
            <span>{i.installed && i.disk_bytes ? `${bytes(i.disk_bytes)} on disk` : `Download: ${i.size}`}</span>
            {i.license && <span>Licence: {i.license_url
              ? <a className="text-slate-300 underline decoration-slate-600 hover:text-cyan-200" href={i.license_url} target="_blank" rel="noreferrer">{i.license}</a>
              : i.license}</span>}
            {i.requires && !byId[i.requires]?.installed && <span>Needs: {byId[i.requires]?.title}</span>}
          </div>
          {i.detail && <div className="text-slate-500">{i.detail}</div>}
          {i.installed && versions.items.filter(x => x.addon === i.id).map(x =>
            <div key={x.key} className="rounded-lg border border-slate-800 p-2"><UpdateLine i={x} u={versions} title/></div>)}
          {i.id === 'sandbox' && i.installed && <button className="w-fit text-cyan-300 hover:underline" onClick={() => openToolsTab('sandbox')}>Open the Linux sandbox: look inside, see running VMs, settings →</button>}
          {ticked && i.accept && !i.accepted && <label className="flex items-start gap-2 rounded-md border border-amber-800/60 bg-amber-500/5 p-2 text-amber-100">
            <input type="checkbox" className="mt-0.5 accent-amber-400" checked={accepted.has(i.id)}
              onChange={e => setAccepted(a => { const n = new Set(a); if (e.target.checked) n.add(i.id); else n.delete(i.id); return n })}/>
            <span>{i.accept_text}</span>
          </label>}
          {i.running && <div className="flex items-center gap-1.5 text-cyan-200"><Loader2 size={12} className="animate-spin"/> {i.step || 'Working'}…</div>}
          {i.error && !i.running && !i.installed && <div className="text-rose-300">{i.error}</div>}
          {v.queue.failed[i.id] && !i.error && !i.installed && <div className="text-rose-300">{v.queue.failed[i.id]}</div>}
          {i.needs && !i.installed && <div className="flex items-center gap-1.5 text-amber-200"><TriangleAlert size={12}/> {i.needs}</div>}
        </div>
        <div className="flex shrink-0 flex-col items-end gap-1.5">
          {i.installed ? <Pill tone="ok"><Check size={10}/> installed</Pill> : !i.supported ? <Pill tone="warn">not available</Pill> : null}
          {i.installed && i.removable && (confirm === i.id
            ? <div className="flex items-center gap-1">
                <button className="rounded-md border border-rose-700 px-2 py-0.5 text-[11px] text-rose-200 hover:bg-rose-500/10" disabled={!!removing}
                  onClick={() => remove(i.id)}>{removing === i.id ? <Loader2 size={11} className="animate-spin"/> : 'Remove'}</button>
                <button className="rounded-md border border-slate-700 px-2 py-0.5 text-[11px] text-slate-300" onClick={() => setConfirm('')}>Keep</button>
              </div>
            : <button className="inline-flex items-center gap-1 text-[11px] text-slate-500 hover:text-rose-300" disabled={busy}
                onClick={() => setConfirm(i.id)}><Trash2 size={11}/> Remove</button>)}
        </div>
      </div>
    </div>
  }

  return <Section icon={<PackagePlus size={16} className="text-cyan-300"/>} title="Add-ons"
    subtitle="Optional voices, models and tools. Each one downloads once and then works offline on this Mac; remove it any time to free the disk. The installer offers the same list (laios extras install in Terminal)."
    right={busy ? <Pill tone="info">Installing…</Pill> : <CheckButton u={versions}/>}>
    <div className="space-y-4 text-xs">
      <ErrorLine error={error || versions.error}/>
      {GROUPS.map(g => {
        const items = v.items.filter(i => (i.group ?? 'Agents') === g.id)
        if (!items.length) return null
        return <div key={g.id} className="space-y-2">
          <div className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-wide text-slate-400">{g.icon} {g.title}</div>
          {items.map(card)}
        </div>
      })}
      <div className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-800 p-3">
        <Store size={16} className="shrink-0 text-amber-300"/>
        <div className="min-w-0 flex-1">
          <div className="text-sm font-medium text-slate-100">Agents, workflows and skills</div>
          <div className="text-slate-400">Ready-made agents and workflows are installed from the Marketplace, where each package shows what it is allowed to do before you confirm.</div>
        </div>
        <button className="os-action" onClick={() => go('Marketplace')}><ExternalLink size={13}/> Open Marketplace</button>
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <button className="os-primary" disabled={busy || !chosen.length || blocked.length > 0} onClick={install}>
          <Download size={14}/> {busy ? 'Installing…' : chosen.length ? `Install ${chosen.length} selected` : 'Everything selected is installed'}
        </button>
        {blocked.length > 0
          ? <span className="text-amber-200">Accept the licence of {blocked.map(i => i.title).join(', ')} first.</span>
          : <span className="text-slate-500">Downloads run one after another; you can keep using the app.</span>}
      </div>
    </div>
  </Section>
}
