// Module 30: Diagnostics. Every component in plain words, provider tests,
// database checks, recent errors and a report you can share (secrets removed).
import { useState } from 'react'
import {
  AlertTriangle, CheckCircle2, CircleSlash, Download, FileText, Globe, Info, RefreshCw,
  Stethoscope, XCircle,
} from 'lucide-react'
import { call, useError } from '../lib/api'
import { go } from '../lib/nav'
import { ErrorLine, Pill, Section, Stat } from '../components/ui'
import { useEffect } from 'react'
import { More } from '../components/More'

type Status = 'ok' | 'warn' | 'bad' | 'off'
type Check = { id: string, title: string, status: Status, detail: string, action: string | null }
type Group = { id: string, title: string, checks: Check[] }
type Result = {
  groups: Group[], counts: Record<Status, number>, versions: Record<string, string>,
  errors: { source: string, text: string }[], checked_at: number,
}

const ICON: Record<Status, React.ReactNode> = {
  ok: <CheckCircle2 size={16} className="text-emerald-400"/>,
  warn: <AlertTriangle size={16} className="text-amber-400"/>,
  bad: <XCircle size={16} className="text-rose-400"/>,
  off: <CircleSlash size={16} className="text-slate-500"/>,
}
const LABEL: Record<Status, string> = { ok: 'OK', warn: 'Warning', bad: 'Problem', off: 'Not set up' }
const TONE: Record<Status, 'ok' | 'warn' | 'bad' | 'off'> = { ok: 'ok', warn: 'warn', bad: 'bad', off: 'off' }

export function DiagnosticsPage() {
  const [data, setData] = useState<Result | null>(null)
  const [loading, setLoading] = useState(false)
  const [search, setSearch] = useState<{ ok: boolean, detail: string } | null>(null)
  const [testing, setTesting] = useState(false)
  const { error, run } = useError()

  const check = () => run(async () => {
    setLoading(true)
    try { setData(await call('/diagnostics')) } finally { setLoading(false) }
  })
  useEffect(() => { void check() }, [])  // eslint-disable-line react-hooks/exhaustive-deps

  const testSearch = () => run(async () => {
    setTesting(true)
    try { setSearch(await call('/diagnostics/search-test', { method: 'POST' })) } finally { setTesting(false) }
  })

  const download = () => run(async () => {
    const r = await call('/diagnostics/report')
    const url = URL.createObjectURL(new Blob([r.text], { type: 'text/markdown' }))
    const a = document.createElement('a')
    a.href = url
    a.download = r.filename
    a.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  })

  const c = data?.counts
  const problems = data ? data.groups.flatMap(g => g.checks.filter(x => x.status === 'bad' || x.status === 'warn')) : []

  return <div className="space-y-5">
    <ErrorLine error={error}/>

    <Section icon={<Stethoscope size={17} className="text-cyan-400"/>} title="System health"
      subtitle="Checks every part of Mac Local AI OS: AI engines and providers, telemetry collectors, background services, databases, storage and the vault. Nothing is changed."
      right={<div className="flex flex-wrap gap-2">
        <button className="os-action" disabled={loading} onClick={() => void check()}>
          <RefreshCw size={15} className={loading ? 'animate-spin' : ''}/> {loading ? 'Checking…' : 'Check again'}
        </button>
        <button className="os-action" disabled={!data} onClick={() => void download()}
          title="A Markdown file with versions, all checks and recent errors. API keys, tokens, e-mail addresses and your home folder path are removed.">
          <Download size={15}/> Diagnostic report
        </button>
      </div>}>
      {!data ? <p className="text-slate-400">{loading ? 'Running checks…' : 'No result yet.'}</p> : <>
        <div className="grid gap-3 sm:grid-cols-4">
          <Stat label="OK" value={c?.ok ?? 0} tone="ok"/>
          <Stat label="Warnings" value={c?.warn ?? 0} tone={c?.warn ? 'warn' : undefined}/>
          <Stat label="Problems" value={c?.bad ?? 0} tone={c?.bad ? 'bad' : undefined}/>
          <Stat label="Not set up" value={c?.off ?? 0}/>
        </div>
        <p className="mt-3 text-xs text-slate-500">Checked {new Date(data.checked_at * 1000).toLocaleTimeString()}.</p>
        {problems.length > 0 && <div className="mt-4 rounded-xl border border-amber-800/60 bg-amber-950/20 p-3">
          <div className="mb-2 text-xs font-semibold text-amber-300">Needs attention</div>
          <ul className="space-y-1 text-xs">
            {problems.map(p => <li key={p.id} className="flex items-start gap-2">{ICON[p.status]}
              <span><span className="font-medium text-slate-200">{p.title}:</span> <span className="text-slate-400">{p.detail}</span></span></li>)}
          </ul>
        </div>}
      </>}
    </Section>

    {data && <div className="grid gap-5 xl:grid-cols-2">
      {data.groups.map(g => (
        <Section key={g.id} icon={ICON[g.checks.some(x => x.status === 'bad') ? 'bad' : g.checks.some(x => x.status === 'warn') ? 'warn' : g.checks.every(x => x.status === 'off') ? 'off' : 'ok']}
          title={g.title}
          right={g.id === 'system' ? <button className="os-action" disabled={testing} onClick={() => void testSearch()}>
            <Globe size={14}/> {testing ? 'Testing…' : 'Test web search'}</button> : undefined}>
          <ul className="divide-y divide-slate-800/70">
            {g.checks.map(x => (
              <li key={x.id} className="flex items-start justify-between gap-3 py-2">
                <div className="flex min-w-0 items-start gap-2">
                  <span className="mt-0.5">{ICON[x.status]}</span>
                  <div className="min-w-0">
                    <div className="font-medium">{x.title}</div>
                    <div className="break-words text-xs text-slate-400">{x.detail}</div>
                  </div>
                </div>
                <div className="flex shrink-0 items-center gap-2">
                  {x.action && x.status !== 'ok' && <button className="text-xs text-indigo-300 hover:underline" onClick={() => go(x.action!)}>Open {x.action}</button>}
                  <Pill tone={TONE[x.status]}>{LABEL[x.status]}</Pill>
                </div>
              </li>
            ))}
          </ul>
          {g.id === 'system' && search && <div className={`mt-3 flex items-start gap-2 rounded-lg p-2 text-xs ${search.ok ? 'bg-emerald-950/30 text-emerald-300' : 'bg-rose-950/30 text-rose-300'}`}>
            {search.ok ? <CheckCircle2 size={14}/> : <XCircle size={14}/>} {search.detail}</div>}
        </Section>
      ))}

      <Section icon={<Info size={17} className="text-sky-400"/>} title="Component versions">
        <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-1.5 text-sm">
          {Object.entries(data.versions).map(([k, v]) => <div key={k} className="contents">
            <dt className="text-slate-400">{k}</dt><dd className="font-mono text-xs leading-5">{v}</dd></div>)}
        </dl>
      </Section>

      <Section icon={<FileText size={17} className="text-rose-400"/>} title="Recent errors"
        subtitle="The last errors from the backend log, with secrets removed."
        right={<button className="os-action" onClick={() => go('Services')}>Open log viewer</button>}>
        {data.errors.length === 0
          ? <p className="flex items-center gap-2 text-emerald-300"><CheckCircle2 size={16}/> No errors in the backend log.</p>
          : <ul className="space-y-1 font-mono text-[11px] text-rose-200/90">
            <More as="li" items={data.errors}>{(e, i) => <li key={i} className="break-all rounded bg-rose-950/20 px-2 py-1">{e.text}</li>}</More>
          </ul>}
      </Section>
    </div>}
  </div>
}
