// Memory about you: "About me" text, facts (yours, learned, pinned; learned
// ones fade over time) and short notes about earlier conversations. Only the
// parts that fit a question go into the answer. Everything stays on this Mac.
import { useCallback, useState } from 'react'
import { Brain, Eye, History, Pin, PinOff, Plus, Save, Search, Sparkles, Trash2, UserRound } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ConfirmButton, ErrorLine, Pill, Section, Stat, Toggle } from '../components/ui'
import { More } from '../components/More'

type Fact = { id: string, text: string, source: 'you' | 'learned', pinned: boolean, created_at: string, last_used: string | null, uses: number, salience: number }
type Episode = { id: string, conversation_id: string, summary: string, at: string, keywords: string[] }
type Settings = { enabled: boolean, learn: boolean, cloud: boolean, episodes: boolean }
type View = { settings: Settings, name: string, place: string, home_place: string | null, about: string, facts: Fact[], episodes: Episode[] }

function day(iso: string | null) {
  return iso ? new Date(iso).toLocaleDateString() : 'never'
}

export function MemoryPage() {
  const [v, setV] = useState<View | null>(null)
  const [about, setAbout] = useState<string | null>(null)
  const [name, setName] = useState<string | null>(null)
  const [place, setPlace] = useState<string | null>(null)
  const [fact, setFact] = useState('')
  const [filter, setFilter] = useState('')
  const [editing, setEditing] = useState<{ id: string, text: string } | null>(null)
  const [question, setQuestion] = useState('')
  const [preview, setPreview] = useState<{ text: string } | null>(null)
  const { error, run } = useError()

  const load = useCallback(() => run(async () => { setV(await call('/memory')) }), [run])
  usePoll(load, 30000)
  const act = (fn: () => Promise<View>) => run(async () => setV(await fn()))
  const body = (o: unknown) => ({ body: JSON.stringify(o) })

  if (!v) return <ErrorLine error={error}/>
  const s = v.settings
  const shown = v.facts.filter(f => !filter || f.text.toLowerCase().includes(filter.toLowerCase()))
  const aboutText = about ?? v.about
  const nameText = name ?? v.name
  const placeText = place ?? v.place ?? ''
  const dirty = (about !== null && about !== v.about) || (name !== null && name !== v.name) || (place !== null && place !== (v.place ?? ''))

  return <div className="space-y-5">
    <ErrorLine error={error}/>
    <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
      <Stat label="Facts" value={v.facts.length} hint={`${v.facts.filter(f => f.pinned).length} pinned · ${v.facts.filter(f => f.source === 'learned').length} learned`} icon={<Brain size={12}/>}/>
      <Stat label="Earlier conversations" value={v.episodes.length} hint="short notes" icon={<History size={12}/>}/>
      <Stat label="Memory" value={s.enabled ? 'On' : 'Off'} tone={s.enabled ? 'ok' : 'info'} hint={s.learn ? 'learns with a local model' : 'only what you add'} icon={<Sparkles size={12}/>}/>
      <Stat label="Cloud engines" value={s.cloud ? 'Get memory' : 'No memory'} tone="info" hint={s.cloud ? 'secrets are masked first' : 'only local models'} icon={<Eye size={12}/>}/>
    </div>

    <Section icon={<UserRound size={16}/>} title="Memory about you"
      subtitle="Before each answer only the parts that fit the question are added (about 800 tokens at most). In any chat, in your own language, you can say “remember that …” or “forget …”.">
      <div className="grid gap-x-6 gap-y-3 text-xs md:grid-cols-2">
        {([['enabled', 'Use memory in answers', 'Ask AI, Hub, Talk, Telegram and Discord'],
          ['learn', 'Learn from my messages', 'a LOCAL model picks durable facts (job, tools, preferences); never passwords or health'],
          ['episodes', 'Remember earlier conversations', 'short notes made locally; “what did we do yesterday?” also looks at your chats and agent jobs of that day'],
          ['cloud', 'Use with cloud engines', 'Claude Code, Codex, Antigravity… get the relevant facts, with secret masking'],
        ] as const).map(([k, label, hint]) => <label key={k} className="flex items-start gap-3">
          <Toggle on={s[k]} onChange={on => void act(() => call('/memory/settings', { method: 'PUT', ...body({ [k]: on }) }))}/>
          <span><span className="font-medium text-slate-100">{label}</span><br/><span className="text-slate-500">{hint}</span></span>
        </label>)}
      </div>
    </Section>

    <Section icon={<Sparkles size={16}/>} title="About me" subtitle="Your own words, always used. Who you are, what you work on, how you like answers.">
      <label className="mb-3 flex flex-wrap items-center gap-3 text-xs">
        <span className="font-medium text-slate-100">Your name</span>
        <input className="os-field w-56" maxLength={60} placeholder="What should the assistant call you?" value={nameText} onChange={e => setName(e.target.value)}/>
        <span className="text-slate-500">Also learned when you say “call me …” or “mam na imię …”.</span>
      </label>
      <label className="mb-3 flex flex-wrap items-center gap-3 text-xs">
        <span className="font-medium text-slate-100">Home town</span>
        <input className="os-field w-56" maxLength={80} placeholder={v.home_place ? `Learned: ${v.home_place}` : 'E.g. Austin, TX'} value={placeText} onChange={e => setPlace(e.target.value)}/>
        <span className="text-slate-500">Used for weather when you don't name a place.{!v.place && v.home_place ? ` Now: ${v.home_place} (from your memory).` : ''}</span>
      </label>
      <textarea className="os-field min-h-24 w-full" maxLength={2000} placeholder="E.g. I'm Alex, I run a small web studio. I write in English and Spanish. I like short, practical answers with commands I can paste."
        value={aboutText} onChange={e => setAbout(e.target.value)}/>
      <div className="mt-2 flex items-center gap-2">
        <button className="os-primary" disabled={!dirty}
          onClick={() => void act(async () => { const r = await call('/memory/about', { method: 'PUT', ...body({ about: aboutText, name: nameText, place: placeText }) }); setAbout(null); setName(null); setPlace(null); return r })}><Save size={14}/> Save</button>
        <span className="text-[11px] text-slate-500">{aboutText.length} / 2000</span>
      </div>
    </Section>

    <Section icon={<Brain size={16}/>} title="Facts" subtitle="Pinned facts are always used. The others are used when they fit the question; learned ones fade unless they keep being useful."
      right={<div className="relative"><Search size={13} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-500"/><input className="os-field w-48" style={{ paddingLeft: 28 }} placeholder="Filter" value={filter} onChange={e => setFilter(e.target.value)}/></div>}>
      <div className="mb-3 flex gap-2">
        <input className="os-field flex-1" maxLength={300} placeholder="Add a fact, e.g. “My main firewall is a Fortinet 100F.”" value={fact} onChange={e => setFact(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter' && fact.trim().length > 2) void act(async () => { const r = await call('/memory/facts', { method: 'POST', ...body({ text: fact }) }); setFact(''); return r }) }}/>
        <button className="os-primary" disabled={fact.trim().length < 3}
          onClick={() => void act(async () => { const r = await call('/memory/facts', { method: 'POST', ...body({ text: fact }) }); setFact(''); return r })}><Plus size={14}/> Add</button>
      </div>
      {!shown.length && <p className="rounded-xl border border-dashed border-slate-700 p-5 text-center text-xs text-slate-400">
        {v.facts.length ? 'No fact matches the filter.' : 'Nothing yet. Add a fact, write “remember that …” in a chat, or just talk: with learning on, a local model notes what is worth keeping.'}</p>}
      <div className="space-y-1.5">
        <More items={shown}>{f => <div key={f.id} className="flex items-center gap-2 rounded-lg border border-slate-800 bg-slate-950/40 px-3 py-2 text-xs">
          <button title={f.pinned ? 'Unpin' : 'Pin: always use it'} className={f.pinned ? 'text-amber-300' : 'text-slate-500 hover:text-amber-300'}
            onClick={() => void act(() => call(`/memory/facts/${f.id}`, { method: 'PATCH', ...body({ pinned: !f.pinned }) }))}>{f.pinned ? <Pin size={14}/> : <PinOff size={14}/>}</button>
          {editing?.id === f.id
            ? <input autoFocus className="os-field flex-1" value={editing.text} onChange={e => setEditing({ id: f.id, text: e.target.value })}
              onKeyDown={e => {
                if (e.key === 'Escape') setEditing(null)
                if (e.key === 'Enter' && editing.text.trim().length > 2) void act(async () => { const r = await call(`/memory/facts/${f.id}`, { method: 'PATCH', ...body({ text: editing.text }) }); setEditing(null); return r })
              }} onBlur={() => setEditing(null)}/>
            : <button className="min-w-0 flex-1 text-left text-slate-100" title="Click to edit" onClick={() => setEditing({ id: f.id, text: f.text })}>{f.text}</button>}
          <Pill tone={f.source === 'you' ? 'violet' : 'info'}>{f.source === 'you' ? 'you' : 'learned'}</Pill>
          {!f.pinned && <span className="w-16 shrink-0" title="How strongly it is remembered (fades over time when unused)">
            <span className="block h-1.5 rounded-full bg-slate-800"><span className="block h-1.5 rounded-full bg-cyan-400" style={{ width: `${Math.round(f.salience * 100)}%` }}/></span>
          </span>}
          <span className="hidden w-24 shrink-0 text-right text-slate-500 md:block" title="Last used in an answer">{f.uses ? `used ${f.uses}×` : day(f.created_at)}</span>
          <button className="text-slate-500 hover:text-rose-300" title="Delete" onClick={() => void act(() => call(`/memory/facts/${f.id}`, { method: 'DELETE' }))}><Trash2 size={13}/></button>
        </div>}</More>
      </div>
    </Section>

    <div className="grid gap-5 xl:grid-cols-2">
      <Section icon={<History size={16}/>} title="Earlier conversations" subtitle="Short notes a local model writes after longer conversations, so “like last time” works.">
        {!v.episodes.length && <p className="text-xs text-slate-500">Nothing yet.</p>}
        <div className="space-y-1.5">
          <More items={v.episodes}>{e => <div key={e.id} className="flex items-start gap-2 rounded-lg border border-slate-800 px-3 py-2 text-xs">
            <span className="w-20 shrink-0 text-slate-500">{day(e.at)}</span>
            <span className="flex-1 text-slate-200">{e.summary}</span>
            <button className="text-slate-500 hover:text-rose-300" title="Delete" onClick={() => void act(() => call(`/memory/episodes/${e.id}`, { method: 'DELETE' }))}><Trash2 size={13}/></button>
          </div>}</More>
        </div>
      </Section>

      <Section icon={<Eye size={16}/>} title="What would the AI see?" subtitle="Type a question to see exactly which memory goes with it.">
        <div className="flex gap-2">
          <input className="os-field flex-1" placeholder="E.g. How do I set up a VPN on my firewall?" value={question} onChange={e => setQuestion(e.target.value)}
            onKeyDown={e => { if (e.key === 'Enter' && question.trim()) void run(async () => setPreview(await call('/memory/preview', { method: 'POST', ...body({ question }) }))) }}/>
          <button className="os-action" disabled={!question.trim()} onClick={() => void run(async () => setPreview(await call('/memory/preview', { method: 'POST', ...body({ question }) })))}><Eye size={14}/> Show</button>
        </div>
        {preview && <pre className="mt-3 max-h-80 overflow-auto whitespace-pre-wrap rounded-lg bg-slate-950/70 p-3 text-[11px] text-slate-300">{preview.text || 'Nothing from memory fits this question.'}</pre>}
        <div className="mt-4 flex justify-end">
          <ConfirmButton danger question="Delete everything in memory (About me, facts and conversation notes)?" onConfirm={() => void act(() => call('/memory', { method: 'DELETE' }))}><Trash2 size={14}/> Forget everything</ConfirmButton>
        </div>
      </Section>
    </div>
  </div>
}
