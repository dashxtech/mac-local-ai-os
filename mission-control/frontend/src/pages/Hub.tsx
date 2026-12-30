// 172: Hub - the home page. One box for everything: ask a question (chat)
// or hand over a job (agent). Auto decides, the route is shown with fit
// scores, drafts wait for your OK right here, and the map below shows every
// engine and agent wired into this Mac.
import { usePrivacyReview } from '../components/PrivacyReview'
import { PendingConfigChanges, useConfigChange } from '../components/ConfigChange'
import { HubWidgets } from '../components/HubWidgets'
import { useCallback, useEffect, useRef, useState } from 'react'
import ResearchSteps, { type ResearchStep } from '../components/ResearchSteps'
import { MicButton, ReadAloudButton, TalkMode, talkToResume } from '../components/Voice'
import { fetchWithin, readWithin, retryOnce } from '../lib/voice'
import { imageFiles, pictureUrl, splitPictures, uploadPicture, type Picture } from '../lib/pictures'
import type { ReactNode } from 'react'
import {
  ArrowRight, ArrowUp, Bot, Building2, CheckCircle2, ChevronDown, CircleStop, Cpu,
  FileText, LayoutDashboard, Loader2, MessageSquare, Route, ShieldCheck, Sparkles,
  AudioLines, Globe, History, ImagePlus, RotateCcw, Wand2, Wrench, X, XCircle,
} from 'lucide-react'
import { call, usePoll } from '../lib/api'
import { authStatus, ensureSession } from '../lib/session'
import { go, openInAskAI, takePendingAsk } from '../lib/nav'
import { BrandLogo } from '../components/BrandLogo'
import { RouteMap, engineIcon, plainReason } from '../components/RouteMap'
import type { Candidate, RouteResult } from '../components/RouteMap'
import { ApprovalCard } from '../components/ApprovalCard'
import { Toggle } from '../components/ui'
import type { ApprovalItem } from '../components/ApprovalCard'
import { Markdown } from './Markdown'
import { StepView } from './Agents'
import type { Step } from './Agents'
import { cleanResult } from '../lib/agentText'
import { ExportMenu } from '../components/ExportMenu'
import { STATUS } from './botcity/shared'
import { PHONE, useMedia } from '../lib/useMedia'
import { SwitchedNote, type Switched } from '../components/SwitchedNote'

type Mode = 'auto' | 'chat' | 'agent'
const DEEP_KEY = 'laios-deep-research'
type Engine = { id: string, name: string, family: string, available: boolean, installed?: boolean, strength: string }
type Agent = { id: string, name: string, role: string, status: string, enabled: boolean, provider: string, current_task: { title: string } | null, description?: string }
type Preset = { id: string, name: string, temperature: number, max_tokens: number, reasoning: string, system_prompt: string }
type Reuse = { when: string, question: string, source: string, id: string }

function ReuseLine({ r }: { r: Reuse }) {
  return <div className="flex flex-wrap items-center gap-2 rounded-lg border border-violet-900/60 bg-violet-950/20 px-3 py-2 text-xs text-violet-100">
    <History size={13} className="text-violet-300"/> You asked this on {r.when}, so it starts from that answer and checks only what is new since then.
  </div>
}

type QuickLite = { id: string, conversation_id: string, question: string, status: string, engine: string, created_at: string }

type TaskLite = { id: string, agent_id: string, title: string, input?: string, status: string, result: string | null, error: string | null, created_at: string }
type TaskFull = TaskLite & { steps_log: Step[], children: TaskLite[] }
type Decision = { at: string, category: string, chosen_name: string | null, chosen: string | null, reason: string, local: boolean }

type WebInfo = { native?: boolean, engine?: string, query: string, provider: string | null, results: number, error: string | null, fallback: string | null, steps?: ResearchStep[], rounds?: number, answered?: boolean | null }
type WebSource = { n: number, title: string, source: string }

type ChatRun = {
  kind: 'chat', ask: string, status: 'routing' | 'streaming' | 'done' | 'failed' | 'stopped',
  route: { chosen: string | null, reason: string, category?: string, candidates: Candidate[] } | null,
  picked?: string, text: string, thinking: number, error?: string, conversation?: string, modeWhy?: string[], reuse?: Reuse, finishedAt?: number,
  web?: WebInfo | null, sources?: WebSource[], masked?: { active: boolean, total: number }, research?: ResearchStep[],
  pictures?: { id: string, name: string }[], switched?: Switched,
}
type AgentRun = {
  kind: 'agent', ask: string, taskId: string, agent: string, started: number,
  task: TaskFull | null, approvals: ApprovalItem[], error?: string, modeWhy?: string[],
}
type Run = ChatRun | AgentRun
type ConvLite = { id: string, title: string, updated_at?: string, created_at?: string, message_count?: number }
type StoredMsg = { role: string, content: string, reasoning?: string, status?: string, updated_at?: string, created_at?: string, stats?: { sources?: WebSource[], route?: { provider: string, reason: string, category?: string, candidates?: Candidate[], web?: (WebInfo & { reuse?: Reuse }) | null }, web?: (WebInfo & { reuse?: Reuse }) | null, switched?: Switched } }

// The last Hub ask survives a reload: it is saved like any chat (Ask AI
// history) or agent job, and only its id is remembered here.
const LAST_KEY = 'laios.hub.last'
type Last = { kind: 'chat', id: string } | { kind: 'agent', id: string }
const remember = (l: Last) => { try { localStorage.setItem(LAST_KEY, JSON.stringify(l)) } catch { /* private mode */ } }
function lastAsk(): Last | null { try { return JSON.parse(localStorage.getItem(LAST_KEY) || 'null') } catch { return null } }

async function loadChatRun(id: string): Promise<ChatRun> {
  const c = await call(`/ai/conversations/${id}`)
  const msgs = (c.messages as StoredMsg[]).filter(m => m.role !== 'system')
  const userIdx = msgs.map(m => m.role).lastIndexOf('user')
  const ans = msgs.slice(userIdx + 1).find(m => m.role === 'assistant')
  const route = ans?.stats?.route
  return {
    kind: 'chat', ask: splitPictures(msgs[userIdx]?.content ?? '').text || c.title, conversation: id,
    pictures: splitPictures(msgs[userIdx]?.content ?? '').pics,
    status: !ans || ans.status === 'failed' ? 'failed' : ans.status === 'complete' ? 'done' : 'stopped',
    error: !ans ? 'No answer was saved for this ask.' : ans.status === 'failed' ? 'The engine stopped with an error.' : undefined,
    route: route ? { chosen: route.provider, reason: route.reason, category: route.category, candidates: route.candidates ?? [] } : null,
    web: route?.web ?? ans?.stats?.web ?? null, sources: ans?.stats?.sources, text: ans?.content ?? '', thinking: ans?.reasoning?.length ?? 0,
    reuse: (route?.web ?? ans?.stats?.web)?.reuse, switched: ans?.stats?.switched, finishedAt: Date.parse(ans?.updated_at ?? ans?.created_at ?? '') || 0,
  }
}

const TERMINAL = ['completed', 'failed', 'cancelled']
const CATEGORY_LABEL: Record<string, string> = { chat: 'Chat', live: 'Live info', writing: 'Writing', code: 'Code', research: 'Research' }

const ENGINE_NAME: Record<string, string> = { searxng: 'your SearXNG', duckduckgo: 'DuckDuckGo', brave: 'Brave Search', tavily: 'Tavily' }

function WebLine({ web, live }: { web: WebInfo, live?: boolean }) {
  if (web.native) return <div className="flex flex-wrap items-center gap-2 rounded-lg border border-cyan-900/60 bg-cyan-950/20 px-3 py-2 text-xs text-cyan-100">
    <Globe size={13} className="text-cyan-300"/> Quick research: {web.engine ?? 'the engine'} searches and reads the web itself in one run (read-only). Its searches show under Thinking.
  </div>
  const engine = ENGINE_NAME[web.provider ?? ''] ?? 'the web'
  if (web.steps && web.steps.length && !web.error) return <div className="space-y-1.5">
    <ResearchSteps steps={web.steps} live={live}/>
    {web.fallback && <div className="text-[11px] text-amber-300">{web.fallback}, so {ENGINE_NAME[web.provider ?? ''] ?? 'another search'} answered.</div>}
  </div>
  if (web.error) return <div className="flex items-center gap-2 rounded-lg border border-amber-800/60 bg-amber-950/20 px-3 py-2 text-xs text-amber-200">
    <Globe size={13}/> Needed live data, but the web search failed: {web.error}. Check Security › Web search.</div>
  return <div className="flex flex-wrap items-center gap-2 rounded-lg border border-cyan-900/60 bg-cyan-950/20 px-3 py-2 text-xs text-cyan-100">
    <Globe size={13} className="text-cyan-300"/> Needs live data, so it searched {engine} first: {web.results} results, plus today's date and time.
    {web.fallback && <span className="text-amber-300">{web.fallback}, so {ENGINE_NAME[web.provider ?? ''] ?? 'another search'} answered.</span>}
  </div>
}

function greeting() {
  const h = new Date().getHours()
  return h < 5 ? 'Good night' : h < 12 ? 'Good morning' : h < 18 ? 'Good afternoon' : 'Good evening'
}

function ago(iso: string) {
  const s = (Date.now() - new Date(iso).getTime()) / 1000
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.round(s / 60)} min ago`
  if (s < 86400) return `${Math.round(s / 3600)} h ago`
  return `${Math.round(s / 86400)} d ago`
}

// ---- data shared by the page ---------------------------------------------------

function useHubData() {
  const [engines, setEngines] = useState<Engine[]>([])
  const [agents, setAgents] = useState<Agent[]>([])
  const [waiting, setWaiting] = useState(0)
  const [drafts, setDrafts] = useState(0)
  const [tools, setTools] = useState({ count: 0, groups: 0 })
  const [decisions, setDecisions] = useState<Decision[]>([])
  const [tasks, setTasks] = useState<TaskLite[]>([])
  const [convs, setConvs] = useState<ConvLite[]>([])
  const [quick, setQuick] = useState<QuickLite[]>([])
  const [preferLocal, setPreferLocal] = useState(true)
  const [routerSettings, setRouterSettings] = useState<Record<string, unknown> | null>(null)
  usePoll(async () => {
    const [r, a, rt, wf, d, t, dec, tk, cv, qr] = await Promise.allSettled([
      call('/router/settings'), call('/agents'), call('/agents/runtime'),
      call('/workflows/approvals'), call('/agents/drafts'), call('/agents/tools'),
      call('/router/decisions?limit=5'), call('/agents/tasks?roots=true&limit=5'),
      call('/ai/conversations?limit=5'), call('/ai/quick-runs?limit=5'),
    ])
    if (r.status === 'fulfilled') { setEngines(r.value.engines ?? []); setPreferLocal(r.value.settings?.prefer_local ?? true); setRouterSettings(r.value.settings ?? null) }
    if (a.status === 'fulfilled') setAgents(a.value.agents ?? [])
    const agentWait = rt.status === 'fulfilled' ? rt.value.pending_approvals ?? 0 : 0
    const wfWait = wf.status === 'fulfilled' ? (wf.value.approvals ?? []).filter((x: { status: string }) => x.status === 'pending').length : 0
    setWaiting(agentWait + wfWait)
    if (d.status === 'fulfilled') setDrafts((d.value.drafts ?? []).filter((x: { status: string }) => x.status === 'ready').length)
    if (t.status === 'fulfilled') setTools({ count: t.value.tools?.length ?? 0, groups: t.value.categories?.length ?? 0 })
    if (dec.status === 'fulfilled') setDecisions(dec.value.decisions ?? [])
    if (tk.status === 'fulfilled') setTasks((tk.value.tasks ?? []).filter((x: TaskLite & { parent_id?: string | null }) => !x.parent_id).slice(0, 5))
    if (cv.status === 'fulfilled') setConvs(cv.value.conversations ?? [])
    if (qr.status === 'fulfilled') setQuick(qr.value.runs ?? [])
  }, 8000)
  return { engines, agents, waiting, drafts, tools, decisions, tasks, convs, quick, preferLocal, routerSettings, setRouterSettings }
}

// ---- page ------------------------------------------------------------------------

export function HubPage() {
  const data = useHubData()
  const [user, setUser] = useState('')
  const [text, setText] = useState('')
  const [mode, setMode] = useState<Mode>('auto')
  const [deep, setDeepState] = useState(() => { try { return localStorage.getItem(DEEP_KEY) === '1' } catch { return false } })
  const setDeep = (v: boolean) => { setDeepState(v); try { localStorage.setItem(DEEP_KEY, v ? '1' : '0') } catch { /* private mode */ } }
  const [engine, setEngine] = useState('auto')
  const [maskMode, setMaskMode] = useState<'default' | 'full' | 'off'>('default')
  const privacy = usePrivacyReview()
  const config = useConfigChange()
  const [agentId, setAgentId] = useState('supervisor')
  const [presets, setPresets] = useState<Preset[]>([])
  const [preset, setPreset] = useState('')
  const [hint, setHint] = useState<RouteResult | null>(null)
  const [run, setRun] = useState<Run | null>(null)
  const [busy, setBusy] = useState(false)
  const [pics, setPics] = useState<Picture[]>([])
  const [picBusy, setPicBusy] = useState(false)
  const [picError, setPicError] = useState('')
  const [talk, setTalk] = useState(talkToResume)
  const abort = useRef<AbortController | null>(null)
  const box = useRef<HTMLTextAreaElement | null>(null)
  const picInput = useRef<HTMLInputElement | null>(null)

  const addPictures = async (files: File[]) => {
    if (!files.length) return
    setPicBusy(true); setPicError('')
    try {
      for (const f of files.slice(0, 6)) {
        const p = await uploadPicture(f)
        setPics(cur => cur.some(x => x.id === p.id) ? cur : [...cur, p])
      }
    } catch (e) { setPicError(e instanceof Error ? e.message : String(e)) } finally { setPicBusy(false) }
  }

  useEffect(() => {
    void authStatus().then(s => setUser(s.user && s.user !== 'local' ? s.user : ''))
    void call('/ai/presets').then(d => setPresets(d.presets ?? [])).catch(() => undefined)
  }, [])

  const openChat = useCallback(async (id: string) => {
    try { setRun(await loadChatRun(id)); remember({ kind: 'chat', id }) } catch { /* deleted meanwhile */ }
  }, [])
  const openJob = useCallback((t: TaskLite) => {
    setRun({ kind: 'agent', ask: t.input || t.title, taskId: t.id, agent: t.agent_id, started: Date.parse(t.created_at), task: null, approvals: [] })
    remember({ kind: 'agent', id: t.id })
  }, [])

  // The Hub opens clean. Only an agent job that is still running comes back
  // after a reload; finished asks are under Recent asks / Recent jobs.
  useEffect(() => {
    const l = lastAsk()
    if (l?.kind === 'chat') {
      void loadChatRun(l.id).then(r => {
        if (Date.now() - (r.finishedAt ?? 0) < 60 * 60 * 1000) setRun(cur => cur ?? r)
      }).catch(() => undefined)
      return
    }
    if (!l || l.kind !== 'agent') return
    void call(`/agents/tasks/${l.id}`).then((t: TaskFull) => {
      if (TERMINAL.includes(t.status)) return
      setRun(cur => cur ?? { kind: 'agent', ask: t.input || t.title, taskId: t.id, agent: t.agent_id, started: Date.parse(t.created_at), task: t, approvals: [] })
    }).catch(() => undefined)
  }, [])

  // Live hint: what Auto would do with the text typed so far.
  useEffect(() => {
    if (text.trim().length < 4 || (mode !== 'auto' && engine !== 'auto')) { setHint(null); return }
    const t = window.setTimeout(() => {
      void call('/ai/route', { method: 'POST', body: JSON.stringify({ text, deep }) }).then(setHint).catch(() => setHint(null))
    }, 550)
    return () => window.clearTimeout(t)
  }, [text, mode, engine, deep])

  const submit = useCallback(async (ask: string, forced?: { mode?: Mode, agent?: string }) => {
    let prompt = ask.trim()
    if ((!prompt && !pics.length) || busy) return
    if (!pics.length && !forced && await config.detect(prompt, 'hub')) { setText(''); return }
    setBusy(true)
    let useMode: Mode | 'quick' = forced?.mode ?? mode
    const shown = prompt || 'What is in this picture?'
    if (pics.length) {
      // pictures go to a chat with an engine that can see them
      prompt = shown + '\n\n' + pics.map(p => p.marker).join('\n')
      useMode = 'chat'
    }
    let why: string[] | undefined
    let suggested: string | null | undefined
    try {
      if (useMode === 'auto') {
        const info: RouteResult = await call('/ai/route', { method: 'POST', body: JSON.stringify({ text: prompt, deep }) })
        useMode = info.mode
        why = info.mode_reasons.length ? info.mode_reasons : undefined
        suggested = info.agent
      }
      if (useMode === 'agent') await startAgent(prompt, forced?.agent ?? suggested ?? agentId, why)
      else await startChat(prompt, why, shown)
      setText('')
      setPics([])
    } catch (e) {
      setRun({ kind: 'chat', ask: prompt, status: 'failed', route: null, text: '', thinking: 0, error: e instanceof Error ? e.message : String(e) })
    } finally {
      setBusy(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [busy, mode, agentId, engine, preset, presets, pics, deep])

  // An ask prepared elsewhere (Cmd+K, Tools page ...).
  useEffect(() => {
    const take = () => {
      const p = takePendingAsk()
      if (!p) return
      setText(p.text)
      if (p.mode) setMode(p.mode)
      if (p.agent) setAgentId(p.agent)
      if (p.send) void submit(p.text, { mode: p.mode, agent: p.agent })
      else box.current?.focus()
    }
    take()
    window.addEventListener('laios:hub-ask', take)
    return () => window.removeEventListener('laios:hub-ask', take)
  }, [submit])

  async function startAgent(prompt: string, agent: string, why?: string[]) {
    const t = await call('/agents/tasks', { method: 'POST', body: JSON.stringify({ agent_id: agent, input: prompt, masking: maskMode }) })
    setRun({ kind: 'agent', ask: prompt, taskId: t.id, agent, started: Date.now() - 2000, task: null, approvals: [], modeWhy: why })
    remember({ kind: 'agent', id: t.id })
  }

  async function startChat(prompt: string, why?: string[], shown?: string) {
    const verdict = await privacy.check(engine, prompt, maskMode)
    if (verdict === 'cancel') return
    const sendMask = verdict === 'full' ? 'full' : maskMode
    const p = presets.find(x => x.id === preset)
    const base: ChatRun = { kind: 'chat', ask: shown ?? prompt, pictures: splitPictures(prompt).pics, status: 'routing', route: null, text: '', thinking: 0, modeWhy: why,
      picked: engine === 'auto' ? undefined : data.engines.find(e => e.id === engine)?.name ?? engine }
    setRun(base)
    let state = base
    const set = (patch: Partial<ChatRun>) => { state = { ...state, ...patch }; setRun(state) }
    const controller = new AbortController()
    abort.current = controller
    await ensureSession()
    try {
      const conv = await call('/ai/conversations', { method: 'POST', body: JSON.stringify({ model: engine === 'auto' ? 'auto' : engine, title: prompt.slice(0, 80) }) })
        .catch(() => null)
      const r = await retryOnce(() => fetchWithin('/api/v1/ai/chat', {
        method: 'POST', signal: controller.signal, headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          provider: engine, model: null, conversation_id: conv?.id ?? null, masking: sendMask,
          messages: [{ role: 'user', content: prompt }],
          temperature: p?.temperature ?? 0.6, max_tokens: p?.max_tokens ?? 8192,
          system_prompt: p?.system_prompt || null, reasoning: p?.reasoning ?? 'auto', preset: p?.id ?? null, stream: true,
        }),
      }, 60000, 'The engine'), undefined, controller.signal)
      if (!r.ok || !r.body) {
        const d = await r.json().catch(() => ({}))
        throw new Error(typeof d.detail === 'string' ? d.detail : `Request failed (${r.status})`)
      }
      set({ status: 'streaming', conversation: conv?.id })
      if (conv?.id) remember({ kind: 'chat', id: conv.id })
      const reader = r.body.getReader()
      const dec = new TextDecoder()
      let buf = ''
      let text = ''
      let thinking = 0
      let last = 0
      for (;;) {
        const { done, value } = await readWithin(reader)
        if (done) break
        buf += dec.decode(value, { stream: true }).replace(/\r\n/g, '\n')
        let i: number
        while ((i = buf.indexOf('\n\n')) !== -1) {
          const block = buf.slice(0, i)
          buf = buf.slice(i + 2)
          const lines = block.split('\n')
          const ev = lines.find(l => l.startsWith('event:'))?.slice(6).trim()
          const payload = lines.filter(l => l.startsWith('data:')).map(l => l.slice(5).trimStart()).join('\n')
          if (!payload || payload === '[DONE]') continue
          const obj = JSON.parse(payload)
          if (ev === 'route') {
            set({ route: { chosen: obj.provider, reason: obj.reason, category: obj.category, candidates: obj.candidates ?? [] }, web: obj.web ?? null })
            continue
          }
          if (ev === 'sources') { set({ sources: obj.sources ?? [] }); continue }
          if (ev === 'research') { set({ research: [...(state.research ?? []), obj] }); continue }
          if (ev === 'web') { set({ web: obj }); continue }
          if (ev === 'reuse') { set({ reuse: obj }); continue }
          if (ev === 'masked') { set({ masked: obj }); continue }
          if (ev === 'switched') { set({ switched: obj }); continue }
          if (ev === 'gateway_error') throw new Error(obj.error || 'The engine stopped with an error')
          if (ev) continue
          for (const ch of obj.choices ?? []) {
            const d = ch.delta ?? {}
            if (d.content) text += d.content
            const th = d.reasoning_content ?? d.reasoning
            if (th) thinking += String(th).length
          }
          if (performance.now() - last > 60) { last = performance.now(); set({ text, thinking }) }
        }
      }
      set({ text, thinking, status: 'done' })
    } catch (e) {
      if (controller.signal.aborted) set({ status: 'stopped' })
      else set({ status: 'failed', error: e instanceof Error ? e.message : String(e) })
    } finally {
      abort.current = null
    }
  }

  // Follow an agent run until it ends.
  const agentRun = run?.kind === 'agent' ? run : null
  usePoll(async () => {
    if (!agentRun) return
    if (agentRun.task && TERMINAL.includes(agentRun.task.status)) return
    const [t, ap] = await Promise.all([
      call(`/agents/tasks/${agentRun.taskId}`),
      call('/agents/approvals?status=pending'),
    ])
    const ids = new Set([t.id, ...(t.children ?? []).map((c: TaskLite) => c.id)])
    const mine = (ap.approvals ?? []).filter((a: ApprovalItem) => ids.has(a.task_id) || new Date(a.created_at).getTime() >= agentRun.started)
    setRun(r => r && r.kind === 'agent' && r.taskId === agentRun.taskId ? { ...r, task: t, approvals: mine } : r)
  }, 1500, [agentRun?.taskId, agentRun?.task?.status])

  function stop() {
    if (run?.kind === 'chat') abort.current?.abort()
    if (run?.kind === 'agent') void call(`/agents/tasks/${run.taskId}/cancel`, { method: 'POST' })
  }

  const running = run && ((run.kind === 'chat' && (run.status === 'routing' || run.status === 'streaming'))
    || (run.kind === 'agent' && !(run.task && TERMINAL.includes(run.task.status))))
  const enabledAgents = data.agents.filter(a => a.enabled)

  return <div className="space-y-5">
    {privacy.sheet}
    {config.view}
    <PendingConfigChanges skip={config.ids}/>
    {/* greeting + quick links */}
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 className="text-2xl font-semibold text-white">{greeting()}{user ? `, ${user}` : ''}</h2>
        <p className="mt-1 text-sm text-slate-400">Ask anything, or give it a job. Everything runs through your Mac first.</p>
      </div>
      <div className="flex flex-wrap gap-2">
        <button className="os-action" onClick={() => go('Approvals')}>
          <ShieldCheck size={14} className={data.waiting ? 'text-amber-300' : ''}/>
          {data.waiting ? `${data.waiting} waiting for your OK` : 'Nothing waiting for you'}
        </button>
        <button className="os-action" onClick={() => go('Overview')}><LayoutDashboard size={14}/> Mission Control</button>
        <button className="os-action" onClick={() => go('Bot City')}><Building2 size={14}/> Bot City</button>
      </div>
    </div>

    {talk && <TalkMode provider={mode === 'agent' ? 'auto' : engine} masking={maskMode}
      engineName={engine === 'auto' || mode === 'agent' ? 'Auto (best engine for each question)' : data.engines.find(e => e.id === engine)?.name ?? engine}
      onClose={() => setTalk(false)} onOpenConversation={id => openInAskAI(id)}/>}

    {/* the ask box */}
    <section className="os-panel p-5">
      <div className="mb-3 flex items-center gap-2 font-semibold"><Sparkles size={16} className="text-indigo-300"/> Ask Mac Local AI OS</div>
      <div className="os-hub-ask p-3">
        <textarea ref={box} rows={3} value={text} placeholder="Ask anything, or give it a job. Enter sends, Shift+Enter adds a line. Paste or drop a picture to ask about it."
          onChange={e => setText(e.target.value)}
          onPaste={e => { const f = imageFiles(e.clipboardData?.items); if (f.length) { e.preventDefault(); void addPictures(f) } }}
          onDrop={e => { const f = imageFiles(e.dataTransfer?.files); if (f.length) { e.preventDefault(); void addPictures(f) } }}
          onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void submit(text) } }}/>
        {(pics.length > 0 || picBusy || picError) && <div className="mt-2 flex flex-wrap items-center gap-2">
          {pics.map(p => <span key={p.id} className="group relative">
            <img src={pictureUrl(p.id)} alt={p.name} title={p.name} className="h-14 w-14 rounded-lg border border-slate-700 object-cover"/>
            <button className="absolute -right-1.5 -top-1.5 hidden h-5 w-5 place-items-center rounded-full bg-slate-800 text-slate-300 group-hover:grid" title="Remove"
              onClick={() => setPics(cur => cur.filter(x => x.id !== p.id))}><X size={11}/></button></span>)}
          {picBusy && <Loader2 size={14} className="animate-spin text-slate-400"/>}
          {pics.length > 0 && <span className="text-[11px] text-slate-500">Goes to an engine that can see pictures. Pictures are sent as they are (masking cannot hide text inside them).</span>}
          {picError && <span className="text-xs text-rose-300">{picError}</span>}
        </div>}
        <input ref={picInput} type="file" accept="image/*" multiple hidden onChange={e => { void addPictures(imageFiles(e.target.files)); e.target.value = '' }}/>
        <div className="mt-2 flex flex-wrap items-center gap-1">
          {([['auto', 'Auto', <Wand2 key="a" size={13}/>], ['chat', 'Chat', <MessageSquare key="c" size={13}/>], ['agent', 'Agent', <Bot key="g" size={13}/>]] as const)
            .map(([v, label, icon]) => <button key={v} className={`os-chip ${mode === v ? 'os-chip-on' : ''}`} onClick={() => setMode(v)}>{icon}{label}</button>)}
          {mode === 'auto' && data.routerSettings && <label className="ml-2 flex cursor-pointer items-center gap-2 text-xs text-slate-400"
            title="On: every ask in Auto becomes a Supervisor job that plans and hands work to the agents. Off: simple questions are answered directly.">
            <Toggle on={!!data.routerSettings.always_supervisor} onChange={v => void call('/router/settings', {
              method: 'PUT', body: JSON.stringify({ ...data.routerSettings, always_supervisor: v }),
            }).then(d => data.setRouterSettings(d.settings)).catch(() => undefined)}/>
            Always use the Supervisor</label>}
          {mode === 'auto' && !data.routerSettings?.always_supervisor && <label className="ml-2 flex cursor-pointer items-center gap-2 text-xs text-slate-400"
            title="Off (Quick): research questions get one Claude Code or Codex run that searches and reads the web itself, usually 1-2 minutes. On (Deep): the Supervisor team researches and a Reviewer checks the sources. Slower and uses more tokens.">
            <Toggle on={deep} onChange={setDeep}/>
            Deep research</label>}
          <div className="flex-1"/>
          <button className="grid h-9 w-9 place-items-center rounded-lg border border-slate-700 text-slate-300 hover:border-cyan-500 hover:text-cyan-200"
            title="Add a picture (or paste one)" onClick={() => picInput.current?.click()}><ImagePlus size={15}/></button>
          <MicButton onText={t => { setText(cur => (cur.trim() ? cur.trimEnd() + ' ' : '') + t); box.current?.focus() }}/>
          <button className="os-action" title="Talk with the AI hands-free: it listens, answers aloud, and you can interrupt it" onClick={() => setTalk(true)}>
            <AudioLines size={14}/> Talk</button>
          {running
            ? <button className="os-action" onClick={stop}><CircleStop size={14}/> Stop</button>
            : <button className="os-primary" disabled={(!text.trim() && !pics.length) || busy} onClick={() => void submit(text)}>
              {busy ? <Loader2 size={14} className="animate-spin"/> : <ArrowUp size={14}/>} Send</button>}
        </div>
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-x-5 gap-y-2 text-xs">
        {mode !== 'agent' && <div className="flex flex-wrap items-center gap-1">
          <span className="mr-1 text-slate-500">Engine</span>
          <button className={`os-chip ${engine === 'auto' ? 'os-chip-on' : ''}`} onClick={() => setEngine('auto')}><Route size={13}/> Auto</button>
          {data.engines.filter(e => e.available || e.id === engine).map(e => <button key={e.id} disabled={!e.available} title={e.available ? e.strength : 'Not working right now'}
            className={`os-chip ${engine === e.id ? 'os-chip-on' : ''}`} onClick={() => setEngine(e.id)}>{engineIcon(e.id, e.family, 13)}{e.name}</button>)}
        </div>}
        {mode === 'agent' && <label className="flex items-center gap-2">
          <span className="text-slate-500">Who does it</span>
          <select className="os-field py-1 text-xs" value={agentId} onChange={e => setAgentId(e.target.value)}>
            {enabledAgents.map(a => <option key={a.id} value={a.id}>{a.id === 'supervisor' ? 'The team (Supervisor plans and delegates)' : `${a.name} · ${a.role}`}</option>)}
          </select>
        </label>}
        {mode !== 'agent' && presets.length > 0 && <div className="flex flex-wrap items-center gap-1">
          <span className="mr-1 text-slate-500">Style</span>
          <button className={`os-chip ${preset === '' ? 'os-chip-on' : ''}`} onClick={() => setPreset('')}>Default</button>
          {presets.slice(0, 5).map(p => <button key={p.id} className={`os-chip ${preset === p.id ? 'os-chip-on' : ''}`} onClick={() => setPreset(p.id)}>{p.name}</button>)}
        </div>}
        <div className="flex flex-wrap items-center gap-1" title="Before text goes to a cloud model, passwords, keys and (if you want) IPs are swapped for placeholders and put back in the answer. Local models get the real text.">
          <span className="mr-1 text-slate-500">Cloud masking</span>
          {([['default', 'Secrets'], ['full', 'Secrets + IPs'], ['off', 'Off']] as const).map(([v, label]) =>
            <button key={v} className={`os-chip ${maskMode === v ? 'os-chip-on' : ''}`} onClick={() => setMaskMode(v)}>{v === 'off' ? null : <ShieldCheck size={13}/>}{label}</button>)}
        </div>
        <span className="ml-auto flex items-center gap-1 text-slate-500"><span className="os-kbd">⌘K</span> from any screen</span>
      </div>

      {hint && !run?.ask && <div className="mt-3 flex flex-wrap items-center gap-2 text-[11.5px] text-slate-400">
        <Wand2 size={13} className="text-indigo-300"/>
        {mode === 'auto' && <span>Auto would use <b className="text-slate-200">{hint.mode === 'agent' ? 'the Supervisor team' : hint.mode === 'quick' ? 'Quick research' : 'Chat'}</b>{hint.mode === 'quick' ? ': one run that searches the web itself, about 1-2 min' : ''}{hint.mode !== 'quick' && hint.mode_reasons.length ? ` (${hint.mode_reasons.join(', ')})` : ''}</span>}
        {(mode !== 'agent' && engine === 'auto' && hint.mode !== 'agent' || mode === 'chat') && hint.chosen_name && <span>· engine <b className="text-slate-200">{hint.chosen_name}</b> for {hint.category_label.toLowerCase()}</span>}
        {hint.sensitive.length > 0 && <span className="text-amber-300">· private data found, it stays on your Mac</span>}
      </div>}

      {run && <RunPanel run={run} onAgain={busy || running ? undefined : () => void submit(run.ask)} onClose={running ? undefined : () => setRun(null)} onDecided={id => setRun(r => r && r.kind === 'agent' ? { ...r, approvals: r.approvals.filter(a => a.id !== id) } : r)}/>}
    </section>

    <EnginesMap engines={data.engines} agents={enabledAgents} waiting={data.waiting} drafts={data.drafts}
      tools={data.tools} preferLocal={data.preferLocal}
      answering={run?.kind === 'chat' && running ? (run.picked ?? run.route?.chosen ?? null) : null}/>

    <div className="grid gap-5 xl:grid-cols-3">
      <section className="os-panel p-5 text-sm">
        <div className="mb-3 flex items-center justify-between">
          <h3 className="flex items-center gap-2 font-semibold"><MessageSquare size={16}/> Recent asks</h3>
          <button className="text-xs text-indigo-300 hover:text-indigo-200" onClick={() => go('Ask AI')}>All chats →</button>
        </div>
        {data.convs.length === 0 && <p className="text-xs text-slate-500">Your questions and answers are saved here and in Ask AI.</p>}
        <div className="space-y-1.5">{data.convs.map(c => <div key={c.id}
          className={`group flex items-center gap-2 rounded-lg px-2 py-1.5 hover:bg-slate-800/40 ${run?.kind === 'chat' && run.conversation === c.id ? 'bg-slate-800/50' : ''}`}>
          <button className="flex min-w-0 flex-1 items-center gap-2 text-left" title="Show the answer" onClick={() => void openChat(c.id)}>
            <MessageSquare size={13} className="shrink-0 text-slate-500"/>
            <span className="min-w-0 flex-1 truncate">{c.title || 'Untitled'}</span>
          </button>
          <button className="shrink-0 rounded p-0.5 text-slate-500 hover:text-indigo-300" title="Ask it again now" disabled={busy || !!running}
            onClick={() => void loadChatRun(c.id).then(r => submit(r.ask)).catch(() => submit(c.title))}><RotateCcw size={13}/></button>
          <span className="shrink-0 text-[11px] text-slate-500">{ago(c.updated_at ?? c.created_at ?? '')}</span>
        </div>)}</div>
      </section>
      <section className="os-panel p-5 text-sm">
        <div className="mb-3 flex items-center justify-between">
          <h3 className="flex items-center gap-2 font-semibold"><Bot size={16}/> Recent jobs</h3>
          <button className="text-xs text-indigo-300 hover:text-indigo-200" onClick={() => go('Activity & Runs')}>All runs →</button>
        </div>
        {data.tasks.length === 0 && data.quick.length === 0 && <p className="text-xs text-slate-500">No jobs yet. Research questions in Auto run as Quick research; switch the box to Agent for the team.</p>}
        <div className="space-y-1.5">{[...data.quick.map(q => ({ q, t: null as TaskLite | null, at: q.created_at })), ...data.tasks.map(t => ({ q: null as QuickLite | null, t, at: t.created_at }))]
          .sort((a, b) => Date.parse(b.at) - Date.parse(a.at)).slice(0, 5).map(({ q, t }) => q ? <button key={'q' + q.id} onClick={() => void openChat(q.conversation_id)}
          className={`flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-slate-800/40 ${run?.kind === 'chat' && run.conversation === q.conversation_id ? 'bg-slate-800/50' : ''}`}>
          <span className="h-2 w-2 shrink-0 rounded-full" style={{ background: q.status === 'completed' ? '#22d3ee' : '#f59e0b' }}/>
          <span className="min-w-0 flex-1 truncate" title={q.question}>{q.question}</span>
          <span className="shrink-0 text-[11px] text-slate-500">Quick · {q.engine} · {ago(q.created_at)}</span>
        </button> : t && <button key={t.id} onClick={() => openJob(t)}
          className={`flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-slate-800/40 ${run?.kind === 'agent' && run.taskId === t.id ? 'bg-slate-800/50' : ''}`}>
          <span className="h-2 w-2 shrink-0 rounded-full" style={{ background: t.status === 'completed' ? '#22c55e' : t.status === 'failed' ? '#f43f5e' : t.status === 'cancelled' ? '#64748b' : '#f59e0b' }}/>
          <span className="min-w-0 flex-1 truncate">{t.title}</span>
          <span className="shrink-0 text-[11px] text-slate-500">{data.agents.find(a => a.id === t.agent_id)?.name ?? t.agent_id} · {ago(t.created_at)}</span>
        </button>)}</div>
      </section>
      <section className="os-panel p-5 text-sm">
        <div className="mb-3 flex items-center justify-between">
          <h3 className="flex items-center gap-2 font-semibold"><Route size={16}/> Recent routing</h3>
          <button className="text-xs text-indigo-300 hover:text-indigo-200" onClick={() => go('Model Router')}>Model Router →</button>
        </div>
        {data.decisions.length === 0 && <p className="text-xs text-slate-500">Chats sent with Engine: Auto show up here with the reason for each pick.</p>}
        <div className="space-y-1.5">{data.decisions.map((d, i) => <div key={i} className="flex items-center gap-2 rounded-lg px-2 py-1.5 hover:bg-slate-800/40">
          {engineIcon(d.chosen ?? '', d.local ? 'local' : undefined, 14)}
          <span className="shrink-0 font-medium">{d.chosen_name ?? d.chosen}</span>
          <span className="min-w-0 flex-1 truncate text-xs text-slate-400">{CATEGORY_LABEL[d.category] ?? d.category} · {plainReason(d.reason)}</span>
          <span className="shrink-0 text-[11px] text-slate-500">{ago(d.at)}</span>
        </div>)}</div>
      </section>
    </div>
    <HubWidgets/>
  </div>
}

// ---- result of the last ask ---------------------------------------------------

function AgainButtons({ onAgain, onClose }: { onAgain?: () => void, onClose?: () => void }) {
  return <>
    {onAgain && <button className="flex items-center gap-1 text-xs text-indigo-300 hover:text-indigo-200" onClick={onAgain}><RotateCcw size={12}/> Ask again</button>}
    {onClose && <button className="flex items-center gap-1 text-xs text-slate-400 hover:text-slate-200" onClick={onClose}><X size={12}/> Clear</button>}
  </>
}

function RunPanel({ run, onDecided, onAgain, onClose }: { run: Run, onDecided: (id: string) => void, onAgain?: () => void, onClose?: () => void }) {
  const [steps, setSteps] = useState(false)
  const phone = useMedia(PHONE)
  if (run.kind === 'chat') {
    const status = run.status === 'routing' ? { t: 'Picking an engine…', c: 'text-indigo-300' }
      : run.status === 'streaming' ? { t: run.text ? 'Answering' : run.thinking ? 'Thinking…' : 'Starting…', c: 'text-cyan-300' }
        : run.status === 'done' ? { t: 'Done', c: 'text-emerald-300' }
          : run.status === 'stopped' ? { t: 'Stopped', c: 'text-slate-400' } : { t: 'Failed', c: 'text-rose-300' }
    return <div className="mt-5 space-y-4 border-t border-slate-800 pt-4">
      <RunHeader icon={<MessageSquare size={14}/>} label="Chat" status={status} why={run.modeWhy}
        right={run.status === 'streaming' || run.status === 'routing' ? null : <span className="flex items-center gap-3">
          <AgainButtons onAgain={onAgain} onClose={onClose}/>
          {run.conversation && <button className="text-xs text-indigo-300 hover:text-indigo-200" onClick={() => openInAskAI(run.conversation!)}>Continue in Ask AI →</button>}</span>}/>
      {run.route && <RouteMap ask={run.ask} candidates={run.route.candidates} chosen={run.route.chosen}
        reason={run.route.reason} category={run.route.category} live={run.status === 'streaming'}/>}
      {run.research && run.research.length > 0 && !run.web?.steps && <ResearchSteps steps={run.research} live={run.status === 'streaming' && !run.text}/>}
      {run.switched && <SwitchedNote s={run.switched}/>}
      {run.reuse && <ReuseLine r={run.reuse}/>}
      {run.web && (run.web.steps || !run.research) && <WebLine web={run.web}/>}
      {!run.route && run.picked && <div className="text-xs text-slate-400">You picked <b className="text-slate-200">{run.picked}</b> for this ask.</div>}
      {run.thinking > 0 && <div className="flex items-center gap-2 text-[11.5px] text-slate-500"><Cpu size={12}/> Thought it through ({run.thinking.toLocaleString()} characters of reasoning)</div>}
      {run.masked && <div className={`flex items-center gap-2 text-[11.5px] ${run.masked.active ? 'text-emerald-400' : 'text-amber-400'}`}><ShieldCheck size={12}/>
        {!run.masked.active ? 'Sent to the cloud without masking' : run.masked.total ? `${run.masked.total} private item${run.masked.total === 1 ? '' : 's'} masked before sending, real values restored here` : 'Masking on, nothing private found'}</div>}
      {run.pictures && run.pictures.length > 0 && <div className="flex flex-wrap gap-2">{run.pictures.map(p =>
        <img key={p.id} src={pictureUrl(p.id)} alt={p.name} title={p.name} className="h-20 rounded-lg border border-slate-700 object-cover"/>)}</div>}
      {run.text && <div className="relative rounded-xl border border-slate-800 bg-slate-950/40 p-4"><Markdown text={run.text}/>
        {run.status === 'done' && <div className="mt-2 flex items-center justify-end gap-1"><ExportMenu title={run.ask} markdown={run.text}
          subtitle={run.route?.chosen ? `Answer from ${run.route.candidates.find(c => c.id === run.route?.chosen)?.name ?? run.route.chosen}` : run.picked ? `Answer from ${run.picked}` : 'Answer'}/>
          <ReadAloudButton text={run.text}/></div>}</div>}
      {run.sources && run.sources.length > 0 && run.status !== 'streaming' && <div className="flex flex-wrap gap-1.5 text-[11px]">
        <span className="text-slate-500">Sources:</span>
        {run.sources.map(s => <a key={s.n} href={s.source} target="_blank" rel="noreferrer"
          className="max-w-72 truncate rounded-full border border-slate-700 px-2 py-0.5 text-slate-300 hover:border-indigo-500 hover:text-indigo-200">[{s.n}] {s.title}</a>)}
      </div>}
      {run.error && <div className="rounded-lg border border-rose-800 bg-rose-950/30 p-3 text-sm text-rose-300">{run.error}</div>}
    </div>
  }

  const t = run.task
  const status = !t ? { t: 'Starting…', c: 'text-indigo-300' }
    : t.status === 'completed' ? { t: 'Done', c: 'text-emerald-300' }
      : t.status === 'failed' ? { t: 'Failed', c: 'text-rose-300' }
        : t.status === 'cancelled' ? { t: 'Stopped', c: 'text-slate-400' }
          : run.approvals.length ? { t: 'Needs your OK', c: 'text-amber-300' }
            : t.status === 'waiting_children' ? { t: 'Team at work', c: 'text-sky-300' } : { t: 'Working', c: 'text-cyan-300' }
  const reused = t?.steps_log.find(s => s.kind === 'reuse')?.content as Reuse | undefined
  const team = t ? [{ id: t.id, agent_id: t.agent_id, title: 'Leads the job', status: t.status }, ...t.children] : []
  return <div className="mt-5 space-y-4 border-t border-slate-800 pt-4">
    <RunHeader icon={<Bot size={14}/>} label={run.agent === 'supervisor' ? 'Sent to the Supervisor' : 'Agent job'} status={status} why={run.modeWhy}
      right={<span className="flex items-center gap-3">
        {t && TERMINAL.includes(t.status) && <AgainButtons onAgain={onAgain} onClose={onClose}/>}
        <button className="text-xs text-indigo-300 hover:text-indigo-200" onClick={() => go('Activity & Runs')}>Open in Activity & Runs →</button></span>}/>
    {reused && <ReuseLine r={reused}/>}
    {t && <div className={`grid items-center ${phone ? 'gap-3' : 'gap-0'}`} style={{ gridTemplateColumns: phone ? 'minmax(0, 1fr)' : 'minmax(180px, 320px) 60px minmax(0, 1fr)' }}>
      <div className="os-node p-3">
        <div className="text-[11px] font-semibold uppercase tracking-wide text-indigo-300">Your job</div>
        <p className="mt-1.5 max-h-80 overflow-y-auto whitespace-pre-wrap break-words text-xs text-slate-300">{(t.input || run.ask).replace(/<image\b[^>]*\/>/g, '[picture]').trim()}</p>
      </div>
      {!phone && <div className="h-px bg-gradient-to-r from-blue-500 to-violet-500"/>}
      <div className="flex flex-wrap gap-2">{team.map((m, i) => {
        const s = m.status === 'running' ? STATUS.running : m.status === 'waiting_approval' ? STATUS.waiting_approval
          : m.status === 'waiting_children' ? STATUS.waiting : m.status === 'queued' ? STATUS.queued
            : m.status === 'completed' ? { label: 'Done', color: '#22c55e' } : m.status === 'failed' ? { label: 'Failed', color: '#f43f5e' } : { label: 'Stopped', color: '#64748b' }
        return <div key={m.id} className={`os-node flex min-w-44 items-center gap-2 px-3 py-2 ${i === 0 ? 'os-node-chosen' : ''}`}>
          <Bot size={15} className="shrink-0 text-indigo-300"/>
          <div className="min-w-0">
            <div className="truncate text-xs font-medium">{m.agent_id}</div>
            <div className="flex items-center gap-1 text-[10.5px]" style={{ color: s.color }}>
              <span className="h-1.5 w-1.5 rounded-full" style={{ background: s.color }}/>{s.label}</div>
          </div>
        </div>
      })}</div>
    </div>}
    {run.approvals.map(a => <ApprovalCard key={a.id} a={a} compact onDone={() => onDecided(a.id)}/>)}
    {t?.status === 'completed' && t.result && <div className="rounded-xl border border-emerald-900/60 bg-slate-950/40 p-4"><Markdown text={cleanResult(t.result)}/>
      <div className="mt-2 flex justify-end"><ExportMenu title={run.ask} markdown={cleanResult(t.result)} subtitle={run.agent === 'supervisor' ? 'Result from the Supervisor team' : `Result from the ${run.agent} agent`}/></div></div>}
    {t?.status === 'failed' && <div className="rounded-lg border border-rose-800 bg-rose-950/30 p-3 text-sm text-rose-300">{t.error || 'The job failed.'}</div>}
    {t && t.steps_log.length > 0 && <div>
      <button className="flex items-center gap-1 text-xs text-slate-400 hover:text-slate-200" onClick={() => setSteps(v => !v)}>
        <ChevronDown size={13} className={steps ? 'rotate-180' : ''}/> {steps ? 'Hide' : 'Show'} the steps ({t.steps_log.length})</button>
      {steps && <div className="mt-2 max-h-[420px] space-y-3 overflow-y-auto pr-2">{t.steps_log.map(s => <StepView key={s.id} s={s}/>)}</div>}
      {!steps && TERMINAL.indexOf(t.status) < 0 && <LastStep s={t.steps_log[t.steps_log.length - 1]}/>}
    </div>}
  </div>
}

function LastStep({ s }: { s: Step }) {
  const c = s.content as Record<string, unknown>
  const text = s.kind === 'action' ? `Using ${String(c.tool)}${c.thought ? `: ${String(c.thought)}` : ''}`
    : s.kind === 'mac' ? `On the Mac: ${String(c.text)}` : s.kind === 'delegate' ? `Handed work to ${(c.agents as string[] ?? []).join(', ')}`
      : s.kind === 'observation' ? `Got a result from ${String(c.tool ?? 'a tool')}` : s.kind === 'start' ? 'Reading the job' : String(c.text ?? s.kind)
  return <div className="mt-1 flex items-center gap-2 truncate text-[11.5px] text-slate-500"><Loader2 size={12} className="animate-spin"/>{text}</div>
}

function RunHeader({ icon, label, status, why, right }: {
  icon: ReactNode, label: string, status: { t: string, c: string }, why?: string[], right?: ReactNode,
}) {
  return <div className="flex flex-wrap items-center gap-2 text-xs">
    <span className="flex items-center gap-1.5 rounded-full border border-slate-700 px-2 py-0.5 text-slate-300">{icon}{label}</span>
    <span className={`flex items-center gap-1 font-medium ${status.c}`}>
      {['Done'].includes(status.t) ? <CheckCircle2 size={13}/> : ['Failed'].includes(status.t) ? <XCircle size={13}/> : null}{status.t}</span>
    {why && <span className="text-slate-500">· Auto chose this: {why.join(', ')}</span>}
    <span className="flex-1"/>{right}
  </div>
}

// ---- engines + agents wired into the Mac -------------------------------------------

const ROW = 46
const GAP = 8

function Links({ count, height, side, active, ready, row = ROW }: { count: number, height: number, side: 'left' | 'right', active: boolean[], ready?: boolean[], row?: number }) {
  const mid = height / 2
  return <svg width="64" height={height} className="hidden shrink-0 overflow-visible md:block" aria-hidden>
    <defs><linearGradient id={`hub-${side}`} gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="64" y2="0"><stop offset="0" stopColor="#3b82f6"/><stop offset="1" stopColor="#8b5cf6"/></linearGradient></defs>
    {Array.from({ length: count }, (_, i) => {
      const y = i * (row + GAP) + row / 2
      const d = side === 'left' ? `M0 ${y} C 32 ${y}, 32 ${mid}, 64 ${mid}` : `M0 ${mid} C 32 ${mid}, 32 ${y}, 64 ${y}`
      // working right now: thick, moving; ready but idle: thin, still
      const on = active[i]
      const idle = !on && (ready?.[i] ?? false)
      return <path key={i} d={d} fill="none" stroke={on || idle ? `url(#hub-${side})` : 'var(--color-slate-700)'}
        strokeWidth={on ? 2.4 : 1} className={on ? 'os-flow' : ''} opacity={on ? 1 : idle ? 0.35 : 0.6}/>
    })}
  </svg>
}

function EnginesMap({ engines, agents, waiting, drafts, tools, preferLocal, answering }: {
  engines: Engine[], agents: Agent[], waiting: number, drafts: number, tools: { count: number, groups: number }, preferLocal: boolean,
  answering?: string | null,
}) {
  const stack = useMedia('(max-width: 899px)')     // phones: the hub card, then engines and agents as lists
  // only engines that work right now are wired in (the local model always shows)
  const left = engines.filter(e => e.available || e.id === 'splash').slice(0, 7)
  const hidden = engines.filter(e => !e.available && e.installed !== false && e.id !== 'splash').length
  // every agent is listed; rows get more compact when the team grows
  const right = agents
  const rowR = right.length > 9 ? 36 : ROW
  const height = Math.max(left.length * (ROW + GAP), right.length * (rowR + GAP), 4 * (ROW + GAP)) - GAP
  const working = agents.filter(a => ['running', 'waiting', 'waiting_approval', 'queued'].includes(a.status))
  const busy = working.length
  // which engine is doing the work right now: the Hub question being answered, and
  // the engine of every agent that is working
  const usedBy = (id: string) => [
    ...(answering === id ? ['your question'] : []),
    // an agent waiting for your OK does not use its engine meanwhile
    ...working.filter(a => a.provider === id && a.status !== 'waiting_approval').map(a => a.name),
  ]
  const up = engines.filter(e => e.available).length
  return <section className="os-panel p-5 text-sm">
    <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
      <h3 className="flex items-center gap-2 font-semibold"><Cpu size={16}/> Your engines and agents, wired in</h3>
      <span className="text-xs text-slate-500">{up} engine{up === 1 ? '' : 's'} ready · {agents.length} agents
        {hidden > 0 && <> · <button className="underline decoration-dotted hover:text-slate-300" onClick={() => go('Connections')}
          title="Installed but not working (failed test or sign-in). Fix or test them in Connections.">{hidden} not working</button></>}</span>
    </div>
    {stack
      ? <div className="space-y-4">
      <div className={stack ? 'flex flex-col' : 'mt-6 flex w-64 shrink-0 flex-col items-center justify-center self-stretch'}>
        <div className="os-node os-node-chosen w-full p-4 text-center" style={{ marginTop: stack ? 0 : Math.max(0, height / 2 - 120) }}>
          <div className="flex justify-center"><BrandLogo size={46}/></div>
          <div className="mt-2 text-lg font-extrabold tracking-tight text-white">Dash<span className="os-brand-x">X</span></div>
          <div className="text-[11px] text-slate-400">Mac Local AI OS</div>
          <div className="mt-3 space-y-1 text-left text-[11.5px]">
            <div className="flex items-center gap-2"><span className={`h-1.5 w-1.5 rounded-full ${busy ? 'bg-emerald-400' : 'bg-slate-500'}`}/>{busy ? `${busy} agent${busy > 1 ? 's' : ''} working` : 'No jobs running'}</div>
            <div className="flex items-center gap-2"><span className={`h-1.5 w-1.5 rounded-full ${waiting ? 'bg-amber-400' : 'bg-slate-500'}`}/>{waiting ? `${waiting} need${waiting === 1 ? 's' : ''} your OK` : 'Nothing waiting for you'}</div>
            <div className="flex items-center gap-2"><span className="h-1.5 w-1.5 rounded-full bg-indigo-400"/>Routing: {preferLocal ? 'local first' : 'best fit'}</div>
          </div>
          <button className="os-primary mt-3 w-full" onClick={() => go('Tools')}><Wrench size={14}/> Tools</button>
          <div className="mt-3 grid grid-cols-3 gap-1 text-center">
            {[[tools.count, 'tools'], [tools.groups, 'groups'], [drafts, 'drafts']].map(([n, l]) =>
              <div key={l} className="rounded-lg bg-slate-950/40 py-1.5"><div className="text-base font-semibold tabular-nums">{n}</div><div className="text-[10px] text-slate-500">{l}</div></div>)}
          </div>
        </div>
      </div>
        <div className="grid gap-4 sm:grid-cols-2">
      <div className={stack ? 'space-y-2' : 'w-56 shrink-0 space-y-2'}>
        <div className="-mt-1 mb-1 text-[10.5px] uppercase tracking-wide text-slate-500">Engines</div>
        {left.map(e => {
          const by = usedBy(e.id)
          return <button key={e.id} onClick={() => go(e.family === 'local' && e.id === 'splash' ? 'My Local Models' : 'Connections')}
            className={`os-node flex w-full items-center gap-2.5 px-3 text-left hover:border-indigo-500/60 ${by.length ? 'os-node-chosen ring-1 ring-indigo-400/70 shadow-[0_0_24px_rgba(99,102,241,.45)]' : ''}`}
            style={{ height: ROW }} title={by.length ? `Working now for: ${by.join(', ')}` : e.strength}>
            <span className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-lg ${by.length ? 'bg-indigo-500/30 animate-pulse' : 'bg-slate-800/70'}`}>{engineIcon(e.id, e.family)}</span>
            <div className="min-w-0 flex-1">
              <div className="truncate text-xs font-medium">{e.name}</div>
              {by.length
                ? <div className="truncate text-[10.5px] font-medium text-indigo-300">{answering === e.id ? 'Answering' : 'Working'}{by.length ? `: ${by.join(', ')}` : ''}</div>
                : <div className={`text-[10.5px] ${e.available ? 'text-emerald-400' : 'text-slate-500'}`}>{e.available ? 'Ready' : 'Not working'}</div>}
            </div>
          </button>
        })}
      </div>
      <div className={stack ? 'space-y-2' : 'w-60 shrink-0 space-y-2'}>
        <div className="-mt-1 mb-1 text-[10.5px] uppercase tracking-wide text-slate-500">Agents</div>
        {right.map(a => {
          const s = STATUS[a.status] ?? STATUS.idle
          return <button key={a.id} onClick={() => go('Agents')} className={`os-node flex w-full items-center gap-2.5 px-3 text-left hover:border-indigo-500/60 ${working.includes(a) ? 'ring-1 ring-emerald-400/60 shadow-[0_0_20px_rgba(52,211,153,.3)]' : ''}`} style={{ height: rowR }}
            title={a.current_task?.title ?? a.description ?? a.role}>
            <Bot size={15} className="shrink-0 text-indigo-300"/>
            <div className="min-w-0 flex-1">
              <div className="truncate text-xs font-medium">{a.name}</div>
              <div className="truncate text-[10.5px] text-slate-500">{a.role || a.description || 'Custom agent'}</div>
            </div>
            <span className="flex shrink-0 items-center gap-1 text-[10.5px]" style={{ color: s.color }}><span className="h-1.5 w-1.5 rounded-full" style={{ background: s.color }}/>{s.label}</span>
          </button>
        })}
      </div>
        </div>
      </div>
      : <div className="flex items-start justify-center gap-0 overflow-x-auto">
      <div className={stack ? 'space-y-2' : 'w-56 shrink-0 space-y-2'}>
        <div className="-mt-1 mb-1 text-[10.5px] uppercase tracking-wide text-slate-500">Engines</div>
        {left.map(e => {
          const by = usedBy(e.id)
          return <button key={e.id} onClick={() => go(e.family === 'local' && e.id === 'splash' ? 'My Local Models' : 'Connections')}
            className={`os-node flex w-full items-center gap-2.5 px-3 text-left hover:border-indigo-500/60 ${by.length ? 'os-node-chosen ring-1 ring-indigo-400/70 shadow-[0_0_24px_rgba(99,102,241,.45)]' : ''}`}
            style={{ height: ROW }} title={by.length ? `Working now for: ${by.join(', ')}` : e.strength}>
            <span className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-lg ${by.length ? 'bg-indigo-500/30 animate-pulse' : 'bg-slate-800/70'}`}>{engineIcon(e.id, e.family)}</span>
            <div className="min-w-0 flex-1">
              <div className="truncate text-xs font-medium">{e.name}</div>
              {by.length
                ? <div className="truncate text-[10.5px] font-medium text-indigo-300">{answering === e.id ? 'Answering' : 'Working'}{by.length ? `: ${by.join(', ')}` : ''}</div>
                : <div className={`text-[10.5px] ${e.available ? 'text-emerald-400' : 'text-slate-500'}`}>{e.available ? 'Ready' : 'Not working'}</div>}
            </div>
          </button>
        })}
      </div>
      <div className="pt-6"><Links count={left.length} height={height} side="left" active={left.map(e => usedBy(e.id).length > 0)} ready={left.map(e => e.available)}/></div>
      <div className={stack ? 'flex flex-col' : 'mt-6 flex w-64 shrink-0 flex-col items-center justify-center self-stretch'}>
        <div className="os-node os-node-chosen w-full p-4 text-center" style={{ marginTop: stack ? 0 : Math.max(0, height / 2 - 120) }}>
          <div className="flex justify-center"><BrandLogo size={46}/></div>
          <div className="mt-2 text-lg font-extrabold tracking-tight text-white">Dash<span className="os-brand-x">X</span></div>
          <div className="text-[11px] text-slate-400">Mac Local AI OS</div>
          <div className="mt-3 space-y-1 text-left text-[11.5px]">
            <div className="flex items-center gap-2"><span className={`h-1.5 w-1.5 rounded-full ${busy ? 'bg-emerald-400' : 'bg-slate-500'}`}/>{busy ? `${busy} agent${busy > 1 ? 's' : ''} working` : 'No jobs running'}</div>
            <div className="flex items-center gap-2"><span className={`h-1.5 w-1.5 rounded-full ${waiting ? 'bg-amber-400' : 'bg-slate-500'}`}/>{waiting ? `${waiting} need${waiting === 1 ? 's' : ''} your OK` : 'Nothing waiting for you'}</div>
            <div className="flex items-center gap-2"><span className="h-1.5 w-1.5 rounded-full bg-indigo-400"/>Routing: {preferLocal ? 'local first' : 'best fit'}</div>
          </div>
          <button className="os-primary mt-3 w-full" onClick={() => go('Tools')}><Wrench size={14}/> Tools</button>
          <div className="mt-3 grid grid-cols-3 gap-1 text-center">
            {[[tools.count, 'tools'], [tools.groups, 'groups'], [drafts, 'drafts']].map(([n, l]) =>
              <div key={l} className="rounded-lg bg-slate-950/40 py-1.5"><div className="text-base font-semibold tabular-nums">{n}</div><div className="text-[10px] text-slate-500">{l}</div></div>)}
          </div>
        </div>
      </div>
      <div className="pt-6"><Links count={right.length} height={height} side="right" row={rowR} active={right.map(a => working.includes(a))} ready={right.map(() => true)}/></div>
      <div className={stack ? 'space-y-2' : 'w-60 shrink-0 space-y-2'}>
        <div className="-mt-1 mb-1 text-[10.5px] uppercase tracking-wide text-slate-500">Agents</div>
        {right.map(a => {
          const s = STATUS[a.status] ?? STATUS.idle
          return <button key={a.id} onClick={() => go('Agents')} className={`os-node flex w-full items-center gap-2.5 px-3 text-left hover:border-indigo-500/60 ${working.includes(a) ? 'ring-1 ring-emerald-400/60 shadow-[0_0_20px_rgba(52,211,153,.3)]' : ''}`} style={{ height: rowR }}
            title={a.current_task?.title ?? a.description ?? a.role}>
            <Bot size={15} className="shrink-0 text-indigo-300"/>
            <div className="min-w-0 flex-1">
              <div className="truncate text-xs font-medium">{a.name}</div>
              <div className="truncate text-[10.5px] text-slate-500">{a.role || a.description || 'Custom agent'}</div>
            </div>
            <span className="flex shrink-0 items-center gap-1 text-[10.5px]" style={{ color: s.color }}><span className="h-1.5 w-1.5 rounded-full" style={{ background: s.color }}/>{s.label}</span>
          </button>
        })}
      </div>
    </div>}
    <div className="mt-4 flex flex-wrap items-center justify-center gap-4 text-[11.5px] text-slate-500">
      <span className="flex items-center gap-1"><FileText size={12}/> Drafts never leave the Mac until you send them yourself</span>
      <button className="flex items-center gap-1 text-indigo-300 hover:text-indigo-200" onClick={() => go('Model Router')}>How routing works <ArrowRight size={12}/></button>
    </div>
  </section>
}
