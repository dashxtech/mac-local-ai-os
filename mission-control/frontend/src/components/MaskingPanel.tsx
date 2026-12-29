// Secret masking settings: what is swapped for placeholders before text goes to a cloud model.
import { useCallback, useEffect, useState } from 'react'
import { EyeOff, Plus, Save, ScanSearch, ShieldCheck, X } from 'lucide-react'
import { Toggle } from './ui'

type Settings = {
  enabled: boolean
  categories: Record<string, boolean>
  terms: string[]
  agents_off: string[]
  rules: Rule[]
  review: 'off' | 'found' | 'always'
  fail_closed: boolean
  labels: Record<string, string>
}
type Rule = { name: string, pattern: string, enabled: boolean }
type Call = (path: string, init?: RequestInit) => Promise<any> // eslint-disable-line @typescript-eslint/no-explicit-any

const ORDER = ['secrets', 'network', 'keys', 'terms', 'finance', 'ids', 'custom', 'ips', 'hosts', 'emails', 'phones']
const SAMPLE = `hostname edge-fw1
enable secret 9 $9$x8Tq2Lm0$Hk5FCA0IhrKvz
snmp-server community C0mpanyRO RO
crypto isakmp key VpnKey2026 address 10.20.30.1
interface Vlan10
 ip address 10.10.10.1 255.255.255.0
DB_PASSWORD=Sup3rSecret
Invoice for Jan Kowalski, IBAN PL61 1090 1014 0000 0712 1981 2874, ticket INC-204811`

export function MaskingPanel({ call, onChange }: { call: Call, onChange?: () => void }) {
  const [s, setS] = useState<Settings | null>(null)
  const [terms, setTerms] = useState('')
  const [agents, setAgents] = useState<{ id: string, name: string, provider: string }[]>([])
  const [sample, setSample] = useState(SAMPLE)
  const [mode, setMode] = useState('default')
  const [preview, setPreview] = useState<{ text: string, total: number, active: boolean, items?: { placeholder: string, value: string }[], smart?: { ran: boolean, found?: number, error?: string } | null } | null>(null)
  const [rules, setRules] = useState<Rule[] | null>(null)
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)

  const load = useCallback(async () => {
    try {
      const [m, a] = await Promise.all([call('/security/masking'), call('/agents').catch(() => ({ agents: [] }))])
      setS(m)
      setTerms(m.terms.join('\n'))
      setAgents(a.agents ?? [])
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }, [call])
  useEffect(() => { void load() }, [load])

  async function save(patch: Partial<Settings>) {
    setError('')
    try {
      const m = await call('/security/masking', { method: 'PUT', body: JSON.stringify(patch) })
      setS(m)
      setTerms(m.terms.join('\n'))
      setRules(null)
      setSaved(true)
      setTimeout(() => setSaved(false), 1500)
      onChange?.()
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }

  async function test() {
    setError('')
    try {
      setPreview(await call('/security/masking/preview', { method: 'POST', body: JSON.stringify({ text: sample, mode, smart: !!s?.categories.people }) }))
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }

  if (!s) return error ? <div className="text-sm text-rose-300">{error}</div> : null
  const termList = terms.split('\n').map(t => t.trim()).filter(Boolean)
  const termsChanged = termList.join('\n') !== s.terms.join('\n')
  const cloudAgents = agents.filter(a => a.provider && a.provider !== 'splash')
  const ruleList = rules ?? s.rules
  const setRule = (i: number, p: Partial<Rule>) => setRules(ruleList.map((r, j) => j === i ? { ...r, ...p } : r))

  return <section className="os-panel p-5 text-sm">
    <h2 className="mb-1 flex items-center gap-2 font-semibold"><EyeOff size={17}/> Secret masking {saved && <span className="text-xs text-emerald-400">saved</span>}</h2>
    <p className="mb-4 text-xs text-slate-400">
      Before a prompt, file or tool result goes to a cloud model (Claude Code, Codex, Antigravity, paid APIs), this Mac swaps
      private values for placeholders like <code>[[SECRET_1]]</code> or <code>[[IP_2]]</code>. The answer comes back with the real
      values put in again. Local models always get the original text. Only counts are logged, never the values.
      You can still change it per chat (Ask AI, Hub) or per agent task.
    </p>

    <label className="mb-4 flex items-center gap-3">
      <Toggle on={s.enabled} onChange={v => void save({ enabled: v })}/>
      <span><b>Mask before sending to the cloud</b>{!s.enabled && <span className="ml-2 text-amber-400">Off: cloud models see everything as written</span>}</span>
    </label>

    <div className={`grid gap-2 md:grid-cols-2 ${s.enabled ? '' : 'opacity-50'}`}>
      {ORDER.filter(k => s.labels[k]).map(k => <label key={k} className="flex items-center gap-3 rounded-lg border border-slate-800 px-3 py-2">
        <Toggle on={!!s.categories[k]} disabled={!s.enabled} onChange={v => void save({ categories: { [k]: v } })}/>
        <span>{s.labels[k]}</span>
      </label>)}
    </div>
    <p className="mt-2 text-xs text-slate-500">IP addresses and host names are off by default, so you can work with real addressing. Only private ranges (10.x, 172.16-31.x, 192.168.x, 100.64.x) are masked; public IPs stay.</p>

    <div className={`mt-4 grid gap-3 md:grid-cols-2 ${s.enabled ? '' : 'opacity-50'}`}>
      <div className="rounded-lg border border-slate-800 p-3">
        <div className="mb-2 flex items-center gap-2 font-medium"><ShieldCheck size={15}/> Check before sending</div>
        <select className="os-field w-full" value={s.review} disabled={!s.enabled} onChange={e => void save({ review: e.target.value as Settings['review'] })}>
          <option value="off">Off: send right away</option>
          <option value="found">When something private was found</option>
          <option value="always">Always, for every cloud message</option>
        </select>
        <p className="mt-2 text-xs text-slate-500">In Hub and Ask AI you see exactly what the cloud engine will read, with masked parts marked, and can cancel or hide more. Telegram, Discord, agents and automations are not asked (they still mask).</p>
      </div>
      <div className="rounded-lg border border-slate-800 p-3">
        <div className="mb-2 font-medium">Smart check (local model)</div>
        <label className="flex items-center gap-3 text-xs"><Toggle on={!!s.categories.people} disabled={!s.enabled} onChange={v => void save({ categories: { people: v } })}/>
          <span>Your local model reads each cloud chat first and hides names of people, addresses and customers that rules cannot know.</span></label>
        <label className="mt-2 flex items-center gap-3 text-xs"><Toggle on={s.fail_closed} disabled={!s.enabled || !s.categories.people} onChange={v => void save({ fail_closed: v })}/>
          <span>Fail closed: if the local check cannot run, nothing is sent</span></label>
        <p className="mt-2 text-xs text-slate-500">Adds a few seconds per cloud message. Agents use rules only.</p>
      </div>
    </div>

    <div className={`mt-4 rounded-lg border border-slate-800 p-3 ${s.enabled ? '' : 'opacity-50'}`}>
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <span className="font-medium">Your own patterns</span>
        <span className="text-xs text-slate-500">Regular expressions, e.g. ticket numbers <code>INC-\d{'{6}'}</code> or contract IDs. Shown as <code>[[CUSTOM_n]]</code>.</span>
      </div>
      {ruleList.length === 0 && <p className="mb-2 text-xs text-slate-500">No patterns yet.</p>}
      <div className="space-y-1.5">
        {ruleList.map((r, i) => <div key={i} className="flex items-center gap-2">
          <Toggle on={r.enabled} onChange={v => setRule(i, { enabled: v })}/>
          <input className="os-field w-40 text-xs" placeholder="Name" value={r.name} onChange={e => setRule(i, { name: e.target.value })}/>
          <input className="os-field min-w-0 flex-1 font-mono text-xs" placeholder="INC-\d{6}" value={r.pattern} onChange={e => setRule(i, { pattern: e.target.value })}/>
          <button className="os-action" onClick={() => setRules(ruleList.filter((_, j) => j !== i))}><X size={13}/></button>
        </div>)}
      </div>
      <div className="mt-2 flex gap-2">
        <button className="os-action" onClick={() => setRules([...ruleList, { name: 'Rule', pattern: '', enabled: true }])}><Plus size={13}/> Add pattern</button>
        <button className="os-action" disabled={rules === null} onClick={() => void save({ rules: ruleList.filter(r => r.pattern.trim()) })}><Save size={13}/> Save patterns</button>
        <span className="self-center text-xs text-slate-500">Test them with Preview below.</span>
      </div>
    </div>

    <div className="mt-4 grid gap-4 md:grid-cols-2">
      <div>
        <div className="mb-1 text-xs text-slate-400">Your own words to hide (one per line): company, customer and domain names</div>
        <textarea className="os-field min-h-28 w-full font-mono text-xs" value={terms} onChange={e => setTerms(e.target.value)} placeholder={'Contoso\ncontoso.com\nProject Falcon'}/>
        <button className="os-action mt-2" disabled={!termsChanged} onClick={() => void save({ terms: termList })}><Save size={14}/> Save words</button>
      </div>
      <div>
        <div className="mb-1 text-xs text-slate-400">Agents on cloud models that skip masking</div>
        {cloudAgents.length === 0 && <div className="text-xs text-slate-500">All agents use the local model now, so nothing is masked for them (nothing leaves the Mac).</div>}
        <div className="flex flex-wrap gap-2">
          {cloudAgents.map(a => <label key={a.id} className="flex items-center gap-1 rounded border border-slate-800 px-2 py-1 text-xs">
            <input type="checkbox" checked={s.agents_off.includes(a.id)}
              onChange={e => void save({ agents_off: e.target.checked ? [...s.agents_off, a.id] : s.agents_off.filter(x => x !== a.id) })}/>
            {a.name}
          </label>)}
        </div>
      </div>
    </div>

    <div className="mt-5 rounded-xl border border-slate-800 p-3">
      <div className="mb-2 flex flex-wrap items-center gap-2 text-xs text-slate-400">
        <ScanSearch size={14}/> Try it: paste a config and see what the cloud model would get. Nothing is sent anywhere.
        <select className="os-field ml-auto py-1 text-xs" value={mode} onChange={e => setMode(e.target.value)}>
          <option value="default">Settings above</option>
          <option value="full">Also IPs &amp; host names</option>
        </select>
        <button className="os-action" onClick={() => void test()}>Preview</button>
      </div>
      <div className="grid gap-3 md:grid-cols-2">
        <textarea className="os-field min-h-40 w-full font-mono text-xs" value={sample} onChange={e => setSample(e.target.value)}/>
        <pre className="min-h-40 overflow-auto whitespace-pre-wrap rounded-lg border border-slate-800 bg-slate-950/50 p-2 font-mono text-xs text-slate-300">
          {preview ? preview.text : 'The masked text appears here.'}
        </pre>
      </div>
      {preview && <div className={`mt-2 text-xs ${preview.active ? 'text-emerald-400' : 'text-amber-400'}`}>
        {preview.active ? `${preview.total} item${preview.total === 1 ? '' : 's'} masked` : 'Masking is off'}
        {preview.smart && (preview.smart.ran ? <span className="ml-2 text-violet-300">smart check found {preview.smart.found}</span>
          : <span className="ml-2 text-rose-300">smart check could not run: {preview.smart.error}</span>)}
      </div>}
      {preview?.items && preview.items.length > 0 && <div className="mt-2 grid gap-1 text-xs sm:grid-cols-2">
        {preview.items.map(i => <div key={i.placeholder} className="flex gap-2 truncate"><code className="text-cyan-300">{i.placeholder}</code><span className="truncate text-slate-400">{i.value}</span></div>)}
      </div>}
    </div>
    {error && <div className="mt-2 text-sm text-rose-300">{error}</div>}
  </section>
}
