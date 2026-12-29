import { NodeWait } from '../components/NodeWait'
import './ask-ai.css'
import { usePrivacyReview } from '../components/PrivacyReview'
import { useConfigChange } from '../components/ConfigChange'
import ResearchSteps, { type ResearchStep } from '../components/ResearchSteps'
import { MicButton, ReadAloudButton, TalkMode } from '../components/Voice'
import { fetchWithin, readWithin, retryOnce } from '../lib/voice'
import { BrandLogo } from '../components/BrandLogo'
import { imageFiles, MARK_RE, pictureUrl } from '../lib/pictures'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import rehypeHighlight from 'rehype-highlight'
import 'highlight.js/styles/github-dark.css'
import { SESSION, authHeaders, ensureSession } from '../lib/session'

import {
  BrainCircuit, MessageSquare, Plus, Send, Square,
  ShieldCheck, LockKeyhole, Unlock, Copy,
  Settings, RefreshCw, Paperclip, AlertCircle,
  Pencil, Trash2, Search, FileText, X,
  RotateCcw, GitBranch, Check, AudioLines, ImagePlus,
  MessagesSquare, ArrowLeft,
} from 'lucide-react'
import { useMedia } from '../lib/useMedia'
import { takePendingConversation } from '../lib/nav'
import { ExportMenu } from '../components/ExportMenu'
import { switchedText, type Switched } from '../components/SwitchedNote'

type Message = {
  id: string
  serverId?: string
  role: 'user' | 'assistant'
  content: string
  reasoning?: string
  route?: string
  research?: ResearchStep[]
  sources?: Source[]
  masked?: MaskInfo
  switched?: Switched
  state?: 'streaming' | 'complete' | 'cancelled' | 'failed' | 'interrupted'
  stats?: {
    tokens?: number
    promptTokens?: number
    speed?: number
    duration?: number
    ttft?: number
    finish?: string
    cost?: number
  }
}

type Source = {
  n: number
  title: string
  source: string
  source_type: string
  start_line?: number | null
  end_line?: number | null
  snippet: string
}

type Model = {
  id: string
  context_length?: number
}

type Provider = {
  id: string
  name: string
  local: boolean
  available: boolean
  models: Model[]
  allowed?: boolean
  blocked_reason?: string
  default_model?: string | null
}

type ConversationSummary = {
  id: string
  title: string
  model: string
  updated_at: string
  message_count?: number
  parent_id?: string | null
}

type StoredMessage = {
  id: string
  role: 'system' | 'user' | 'assistant'
  content: string
  reasoning?: string
  status: Message['state']
  stats?: {
    tokens?: number
    prompt_tokens?: number
    speed?: number
    duration?: number
    ttft?: number
    finish?: string
    cost_usd?: number
    sources?: Source[]
    masked?: MaskInfo
    switched?: Switched
    route?: { web?: { steps?: ResearchStep[] } | null }
    web?: { steps?: ResearchStep[] } | null
  }
}

type MaskInfo = { active: boolean, mode: string, total: number, by_category: Record<string, number> }
type MaskMode = 'default' | 'full' | 'off'

const MASK_LABEL: Record<string, string> = {
  secrets: 'passwords/keys', network: 'device secrets', keys: 'private keys', ips: 'IPs',
  emails: 'emails', hosts: 'host names', terms: 'your terms',
}

function MaskBadge({ info }: { info: MaskInfo }) {
  if (!info.active) {
    return <span className="text-amber-400" title="Secret masking was off for this cloud request">Sent unmasked</span>
  }
  if (!info.total) return <span className="text-emerald-400/80" title="Masking was on; nothing needed masking">Masking on</span>
  const parts = Object.entries(info.by_category).map(([k, n]) => `${n} ${MASK_LABEL[k] ?? k}`).join(', ')
  return <span className="text-emerald-400" title={`Replaced before sending, restored in the answer: ${parts}`}>
    {info.total} item{info.total === 1 ? '' : 's'} masked
  </span>
}

const API = '/api/v1/ai'
const CONVERSATIONS = `${API}/conversations`

function fromStored(m: StoredMessage): Message {
  return {
    id: m.id,
    serverId: m.id,
    role: m.role === 'user' ? 'user' : 'assistant',
    content: m.content,
    reasoning: m.reasoning || undefined,
    sources: m.stats?.sources,
    research: m.stats?.route?.web?.steps ?? m.stats?.web?.steps ?? undefined,
    masked: m.stats?.masked,
    switched: m.stats?.switched,
    state: m.status,
    stats: m.stats && {
      tokens: m.stats.tokens,
      promptTokens: m.stats.prompt_tokens,
      speed: m.stats.speed,
      duration: m.stats.duration,
      ttft: m.stats.ttft === undefined ? undefined : m.stats.ttft * 1000,
      finish: m.stats.finish,
      cost: m.stats.cost_usd,
    },
  }
}

type UsageBucket = {
  responses: number
  prompt_tokens: number
  completion_tokens: number
  cost_usd: number
  avg_tokens_per_second: number | null
}

type Usage = {
  total: UsageBucket
  by_provider: Record<string, UsageBucket>
}

function compact(n: number) {
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`
  if (n >= 1e3) return `${(n / 1e3).toFixed(1)}K`
  return String(n)
}

type Attachment = {
  id: string
  name: string
  kind: string
  chars: number
  truncated: boolean
  text: string
  marker?: string
  pictureId?: string
}

const ATTACHMENT_RE = /\n*<attachment name="([^"]*)">\n([\s\S]*?)\n<\/attachment>/g

function attachmentBlock(a: Attachment) {
  if (a.kind === 'image' && a.marker) return `\n\n${a.marker}`
  const name = a.name.replace(/"/g, "'")
  return `\n\n<attachment name="${name}">\n${a.text}\n</attachment>`
}

// Splits a stored user message into its typed text and attachment names.
function splitAttachments(content: string) {
  const names: string[] = []
  const pics: { id: string, name: string }[] = []
  const text = content.replace(ATTACHMENT_RE, (_m, name: string) => {
    names.push(name)
    return ''
  }).replace(MARK_RE, (_m, id: string, name: string) => {
    pics.push({ id, name })
    return ''
  })
  return { text: text.trim(), names, pics }
}

// "Nodes · best available" is only listed with two or more nodes online; with one, use that node.
function findProvider(list: Provider[], id?: string | null) {
  return list.find(p => p.id === id && p.available)
    ?? (id === 'conn:node-auto' ? list.find(p => p.id.startsWith('conn:node-') && p.available) : undefined)
}

type Reasoning = 'auto' | 'none' | 'low' | 'medium' | 'high'

const REASONING_LEVELS = ['auto', 'none', 'low', 'medium', 'high']

function normalizeReasoning(value: unknown): Reasoning {
  if (value === 'on') return 'high'
  if (value === 'off') return 'none'
  return REASONING_LEVELS.includes(value as string) ? value as Reasoning : 'auto'
}

type Preset = {
  id: string
  name: string
  description?: string
  provider: string
  model?: string | null
  temperature: number
  max_tokens: number
  reasoning: Reasoning
  system_prompt: string
}

const PREFS_KEY = 'local-ai-os.ask-ai.prefs'

type Prefs = {
  provider?: string
  model?: string
  temperature?: number
  maxTokens?: number
  systemPrompt?: string
  reasoning?: Reasoning
  preset?: string
}

function loadPrefs(): Prefs {
  try {
    return JSON.parse(localStorage.getItem(PREFS_KEY) || '{}')
  } catch {
    return {}
  }
}

// Splits Qwen style <think>...</think> blocks out of the visible answer.
function splitThinking(content: string, reasoning?: string) {
  const match = content.match(/^\s*<think>([\s\S]*?)(<\/think>|$)/)
  if (!match) return { thinking: reasoning ?? '', answer: content, open: false }
  return {
    thinking: (reasoning ?? '') + match[1].trim(),
    answer: content.slice(match[0].length).trimStart(),
    open: match[2] !== '</think>',
  }
}

function formatModel(m: Model) {
  const name = m.id.split('/').pop() ?? m.id
  const ctx = m.context_length
    ? ` · ${m.context_length >= 1024 ? `${Math.round(m.context_length / 1024)}K` : m.context_length} ctx`
    : ''
  return name + ctx
}

function relativeTime(iso: string) {
  const seconds = (Date.now() - new Date(iso).getTime()) / 1000
  if (!Number.isFinite(seconds)) return ''
  if (seconds < 60) return 'just now'
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`
  return new Date(iso).toLocaleDateString()
}

function messageId() {
  return crypto.randomUUID()
}

// Code blocks get their own Copy button (configs, scripts, commands).
function CodeBlock({ children, ...rest }: React.ComponentProps<'pre'>) {
  const ref = useRef<HTMLPreElement>(null)
  const [done, setDone] = useState(false)
  return (
    <div className="ask-code group relative">
      <button
        type="button"
        className="os-icon-button absolute right-2 top-2 z-10 opacity-0 transition group-hover:opacity-100"
        title="Copy code"
        onClick={() => {
          void navigator.clipboard.writeText(ref.current?.innerText ?? '').then(() => {
            setDone(true)
            setTimeout(() => setDone(false), 1500)
          })
        }}
      >
        {done ? <Check size={14}/> : <Copy size={14}/>}
      </button>
      <pre ref={ref} {...rest}>{children}</pre>
    </div>
  )
}

function conversationMarkdown(messages: Message[]) {
  const lines: string[] = []
  for (const m of messages) {
    if (m.role === 'user') {
      const { text, names } = splitAttachments(m.content)
      lines.push('## You', '', text)
      if (names.length) lines.push('', `Attached: ${names.join(', ')}`)
    } else {
      lines.push(`## Answer${m.route ? ` (${m.route})` : ''}`, '', splitThinking(m.content, m.reasoning).answer)
    }
    lines.push('')
  }
  return lines.join('\n')
}

type SendOptions = {
  text: string             // prompt to send instead of the composer text
  base: Message[]          // messages shown before the new turn
  conversationId?: string  // send into this conversation (a new branch)
}

export function AskAI() {
  const [credential, setCredential] = useState('')
  const [token, setToken] = useState('')
  const [providers, setProviders] = useState<Provider[]>([])
  const [providerId, setProviderId] = useState(() => loadPrefs().provider ?? 'splash')
  const provider = providers.find(p => p.id === providerId)
  const models = provider?.models ?? []
  const [model, setModel] = useState('')
  const [messages, setMessages] = useState<Message[]>([])
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [connecting, setConnecting] = useState(false)
  const [error, setError] = useState('')
  const [settings, setSettings] = useState(false)
  const [prefs] = useState(loadPrefs)
  const [temperature, setTemperature] = useState(prefs.temperature ?? 0.6)
  const [maxTokens, setMaxTokens] = useState(prefs.maxTokens ?? 8192)
  const [systemPrompt, setSystemPrompt] = useState(prefs.systemPrompt ?? '')
  const [reasoningMode, setReasoningMode] = useState<Reasoning>(normalizeReasoning(prefs.reasoning))
  const [presets, setPresets] = useState<Preset[]>([])
  const [presetId, setPresetId] = useState(prefs.preset ?? '')
  const [allowSensitive, setAllowSensitive] = useState(false)
  const [maskMode, setMaskMode] = useState<MaskMode>('default')
  const privacy = usePrivacyReview()
  const config = useConfigChange()
  // 166G: knowledge collections used for answers (RAG)
  const [collections, setCollections] = useState<{ id: string, name: string }[]>([])
  const [knowledge, setKnowledge] = useState<string[]>(() => {
    try { return JSON.parse(localStorage.getItem('local-ai-os-knowledge') ?? '[]') } catch { return [] }
  })
  useEffect(() => {
    try { localStorage.setItem('local-ai-os-knowledge', JSON.stringify(knowledge)) } catch { /* private mode */ }
  }, [knowledge])
  useEffect(() => {
    void (async () => {
      try {
        await ensureSession()
        const r = await fetch('/api/v1/knowledge/collections', { cache: 'no-store' })
        if (r.ok) {
          const list = (await r.json()).collections as { id: string, name: string }[]
          setCollections(list)
          setKnowledge(k => k.filter(id => list.some(c => c.id === id)))
        }
      } catch { /* knowledge is optional */ }
    })()
  }, [])
  const [showThinking, setShowThinking] = useState<Record<string, boolean>>({})
  const [copied, setCopied] = useState('')
  const [conversations, setConversations] = useState<ConversationSummary[]>([])
  const [activeId, setActiveId] = useState<string | null>(null)
  const [parent, setParent] = useState<{ id: string, title: string } | null>(null)
  const [editing, setEditing] = useState<{ id: string, text: string } | null>(null)
  const [search, setSearch] = useState('')
  const [showAll, setShowAll] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null)
  const layoutRef = useRef<HTMLDivElement | null>(null)
  const [layoutHeight, setLayoutHeight] = useState<string | null>(null)
  // below 1280 px the conversation list folds away behind a button (phones)
  const wide = useMedia('(min-width: 1280px)')
  const [showList, setShowList] = useState(false)
  useEffect(() => { setShowList(false) }, [activeId])

  // On wide screens the page fits the window: the message box stays visible
  // and only the messages (and the left column) scroll.
  useLayoutEffect(() => {
    const fit = () => {
      const el = layoutRef.current
      if (!el || (window.innerWidth < 1280 && showList)) { setLayoutHeight(null); return }
      const top = el.getBoundingClientRect().top + window.scrollY
      setLayoutHeight(`calc(100dvh - ${Math.round(top) + (window.innerWidth < 640 ? 10 : 24)}px)`)
    }
    fit()
    window.addEventListener('resize', fit)
    return () => window.removeEventListener('resize', fit)
  })
  const [usage, setUsage] = useState<Usage | null>(null)
  const [attachments, setAttachments] = useState<Attachment[]>([])
  const [uploading, setUploading] = useState(false)
  const [talk, setTalk] = useState(false)
  const fileInput = useRef<HTMLInputElement>(null)

  const controller = useRef<AbortController | null>(null)
  const bottom = useRef<HTMLDivElement>(null)
  const mounted = useRef(true)
  const copyTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(() => {
    mounted.current = true

    // Automatic local login (no key to paste).
    void (async () => {
      setConnecting(true)
      try {
        if (!(await ensureSession())) return
        await discover(SESSION)
        if (!mounted.current) return
        setToken(SESSION)
        void loadConversations(SESSION)
        // opened from the Hub or Cmd+K: show that conversation
        const pending = takePendingConversation()
        if (pending) void openConversation(pending)
        void loadUsage(SESSION)
        void loadPresets(SESSION)
      } catch (e) {
        if (mounted.current) {
          setError(e instanceof Error ? e.message : 'Connection failed')
        }
      } finally {
        if (mounted.current) setConnecting(false)
      }
    })()

    return () => {
      mounted.current = false
      controller.current?.abort()
      if (copyTimer.current) clearTimeout(copyTimer.current)
    }
  }, [])

  useEffect(() => {
    bottom.current?.scrollIntoView({ block: 'nearest' })
  }, [messages])

  useEffect(() => {
    try {
      localStorage.setItem(PREFS_KEY, JSON.stringify({
        provider: providerId,
        model: model || prefs.model,
        temperature,
        maxTokens,
        systemPrompt,
        reasoning: reasoningMode,
        preset: presetId,
      }))
    } catch {
      // Storage may be unavailable (private mode).
    }
  }, [providerId, model, temperature, maxTokens, systemPrompt, reasoningMode, presetId, prefs.model])

  async function discover(key: string) {
    const response = await fetch(`${API}/providers`, {
      headers: authHeaders(key),
      cache: 'no-store',
      signal: AbortSignal.timeout(15000),
    })

    if (!response.ok) {
      throw new Error(`Authorization or provider error (${response.status})`)
    }

    const data = await response.json()
    const list: Provider[] = [
      {
        id: 'auto',
        name: 'Auto (router)',
        local: true,
        available: true,
        models: [{ id: 'auto' }],
      },
      ...((data.providers ?? []) as Provider[]).map(p => ({
        ...p,
        // Blocked by a Security policy: shown, but not selectable.
        available: p.available && p.allowed !== false,
      })),
    ]

    if (!list.some(p => p.id !== 'auto' && p.available && p.models?.length)) {
      throw new Error('No AI provider is available')
    }

    if (!mounted.current) return

    setProviders(list)
    const current = findProvider(list, providerId)
      ?? list.find(p => p.available && p.models.length)!
    selectProvider(current)
  }

  function selectProvider(p: Provider, preferred?: string) {
    setProviderId(p.id)
    setModel(current => {
      const ids = p.models.map(m => m.id)
      if (preferred && ids.includes(preferred)) return preferred
      if (ids.includes(current)) return current
      if (prefs.model && ids.includes(prefs.model)) return prefs.model
      if (p.default_model && ids.includes(p.default_model)) return p.default_model
      return ids[0] ?? ''
    })
  }

  async function unlock() {
    if (!credential.trim() || connecting) return

    setConnecting(true)
    setError('')

    try {
      const key = credential.trim()
      await discover(key)

      if (mounted.current) {
        setToken(key)
        setCredential('')
        void loadConversations(key)
        void loadUsage(key)
      }
    } catch (e) {
      if (mounted.current) {
        setError(e instanceof Error ? e.message : 'Connection failed')
      }
    } finally {
      if (mounted.current) setConnecting(false)
    }
  }

  async function refresh() {
    if (!token || busy || connecting) return

    setConnecting(true)
    setError('')

    try {
      await discover(token)
    } catch (e) {
      if (mounted.current) {
        setError(e instanceof Error ? e.message : 'Refresh failed')
      }
    } finally {
      if (mounted.current) setConnecting(false)
    }
  }

  async function api(path: string, init: RequestInit = {}, key = token) {
    const response = await fetch(path, {
      ...init,
      headers: {
        ...authHeaders(key),
        ...(init.body ? { 'Content-Type': 'application/json' } : {}),
        ...init.headers,
      },
      cache: 'no-store',
    })

    if (!response.ok) {
      const detail = await response.json().catch(() => ({}))
      throw new Error(
        typeof detail.detail === 'string'
          ? detail.detail
          : `Request failed (${response.status})`
      )
    }

    return response.status === 204 ? null : response.json()
  }

  async function loadConversations(key = token, query = search) {
    try {
      const params = new URLSearchParams({ limit: '100' })
      if (query.trim()) params.set('q', query.trim())
      const data = await api(`${CONVERSATIONS}?${params}`, {}, key)
      if (mounted.current) setConversations(data.conversations ?? [])
    } catch (e) {
      if (mounted.current) {
        setError(e instanceof Error ? e.message : 'Could not load history')
      }
    }
  }

  async function addFiles(files: FileList | null) {
    if (!files?.length) return
    setUploading(true)
    setError('')

    try {
      for (const file of Array.from(files)) {
        const data = await api(`${API}/attachments/extract`, {
          method: 'POST',
          body: file,
          headers: {
            'Content-Type': 'application/octet-stream',
            'X-Filename': encodeURIComponent(file.name),
          },
        })
        if (!mounted.current) return
        setAttachments(prev => [...prev, { ...data, pictureId: data.kind === 'image' ? data.id : undefined, id: messageId() }])
        if (data.truncated) {
          setError(`${file.name} was truncated to ${data.chars.toLocaleString()} characters`)
        }
      }
    } catch (e) {
      if (mounted.current) {
        setError(e instanceof Error ? e.message : 'Attachment failed')
      }
    } finally {
      if (mounted.current) setUploading(false)
      if (fileInput.current) fileInput.current.value = ''
    }
  }

  async function loadPresets(key = token) {
    try {
      const data = await api(`${API}/presets`, {}, key)
      if (mounted.current) setPresets(data.presets ?? [])
    } catch {
      // Presets are optional.
    }
  }

  function applyPreset(id: string) {
    setPresetId(id)
    const p = presets.find(x => x.id === id)
    if (!p) return
    setTemperature(p.temperature)
    setMaxTokens(p.max_tokens)
    setSystemPrompt(p.system_prompt)
    setReasoningMode(normalizeReasoning(p.reasoning))
    const prov = providers.find(x => x.id === p.provider && x.available)
    if (prov) selectProvider(prov, p.model ?? undefined)
  }

  async function importPresets() {
    try {
      const r = await api(`${API}/presets/import-openwebui`, { method: 'POST' })
      await loadPresets()
      setError('')
      window.alert(`Imported from Open WebUI: ${r.imported.join(', ') || 'nothing'}`)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Import failed')
    }
  }

  async function savePreset() {
    const name = window.prompt('Preset name', presets.find(p => p.id === presetId)?.name ?? '')?.trim()
    if (!name) return
    const body = JSON.stringify({
      name,
      provider: providerId,
      model: providerId === 'auto' ? null : model,
      temperature,
      max_tokens: maxTokens,
      reasoning: reasoningMode,
      system_prompt: systemPrompt,
    })
    try {
      const existing = presets.find(p => p.name === name)
      const r = existing
        ? await api(`${API}/presets/${existing.id}`, { method: 'PUT', body })
        : await api(`${API}/presets`, { method: 'POST', body })
      await loadPresets()
      setPresetId(r.id)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Saving preset failed')
    }
  }

  async function loadUsage(key = token) {
    try {
      const data = await api(`${API}/usage?days=30`, {}, key)
      if (mounted.current) setUsage(data)
    } catch {
      // Usage is informational; ignore failures.
    }
  }

  async function openConversation(id: string) {
    if (busy || id === activeId) return

    setError('')

    try {
      const data = await api(`${CONVERSATIONS}/${id}`)
      if (!mounted.current) return

      setActiveId(id)
      setParent(data.parent ?? null)
      setEditing(null)
      setMessages(
        (data.messages as StoredMessage[])
          .filter(m => m.role !== 'system')
          .map(fromStored)
      )

      const saved = data.settings ?? {}
      if (typeof saved.temperature === 'number') setTemperature(saved.temperature)
      if (typeof saved.max_tokens === 'number') setMaxTokens(saved.max_tokens)
      if (typeof saved.system_prompt === 'string') setSystemPrompt(saved.system_prompt)
      if (saved.reasoning) setReasoningMode(normalizeReasoning(saved.reasoning))
      setPresetId(typeof saved.preset === 'string' ? saved.preset : '')
      const saved_provider = findProvider(providers, data.provider)
      if (saved_provider) selectProvider(saved_provider, data.model)
      else if (models.some(m => m.id === data.model)) setModel(data.model)
    } catch (e) {
      if (mounted.current) {
        setError(e instanceof Error ? e.message : 'Could not open conversation')
      }
    }
  }

  async function renameConversation(c: ConversationSummary) {
    const title = window.prompt('Conversation title', c.title)?.trim()
    if (!title || title === c.title) return

    try {
      await api(`${CONVERSATIONS}/${c.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ title }),
      })
      await loadConversations()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Rename failed')
    }
  }

  async function deleteConversation(c: ConversationSummary) {
    if (busy) return
    setConfirmDelete(null)

    try {
      await api(`${CONVERSATIONS}/${c.id}`, { method: 'DELETE' })
      if (c.id === activeId) {
        setActiveId(null)
        setMessages([])
      }
      await loadConversations()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Delete failed')
    }
  }

  function lock() {
    if (busy || connecting) return

    setToken('')
    setCredential('')
    setProviders([])
    setModel('')
    setMessages([])
    setInput('')
    setError('')
    setCopied('')
    setConversations([])
    setActiveId(null)
  }

  function newConversation() {
    if (busy) return

    setActiveId(null)
    setParent(null)
    setEditing(null)
    setMessages([])
    setInput('')
    setError('')
  }

  // Regenerate: drop the question and its answer on the server, then ask again.
  async function regenerate(index: number) {
    const question = messages[index - 1]
    if (busy || !activeId || question?.role !== 'user' || !question.serverId) return
    try {
      await api(`${CONVERSATIONS}/${activeId}/rewind`, {
        method: 'POST', body: JSON.stringify({ message_id: question.serverId }),
      })
      await send({ text: question.content, base: messages.slice(0, index - 1) })
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not regenerate')
    }
  }

  // Edit a sent prompt: replace from here on, or keep the original and branch.
  async function submitEdit(index: number, mode: 'replace' | 'branch') {
    const original = messages[index]
    if (busy || !activeId || !editing || !original?.serverId) return
    const typed = editing.text.trim()
    if (!typed) return
    const kept = original.content.match(ATTACHMENT_RE) ?? []
    const text = typed + kept.map(block => `\n\n${block.trimStart()}`).join('')
    try {
      if (mode === 'replace') {
        await api(`${CONVERSATIONS}/${activeId}/rewind`, {
          method: 'POST', body: JSON.stringify({ message_id: original.serverId }),
        })
        setEditing(null)
        await send({ text, base: messages.slice(0, index) })
      } else {
        const branch = await api(`${CONVERSATIONS}/${activeId}/branch`, {
          method: 'POST', body: JSON.stringify({ message_id: original.serverId, include: false }),
        })
        const from = conversations.find(c => c.id === activeId)
        setActiveId(branch.id)
        setParent({ id: activeId, title: from?.title ?? 'the original conversation' })
        setEditing(null)
        await send({ text, base: messages.slice(0, index), conversationId: branch.id })
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not send the edited prompt')
    }
  }

  // Branch: continue in a copy of this conversation up to (and including) an answer.
  async function branchFrom(message: Message) {
    if (busy || !activeId || !message.serverId) return
    try {
      const branch = await api(`${CONVERSATIONS}/${activeId}/branch`, {
        method: 'POST', body: JSON.stringify({ message_id: message.serverId, include: true }),
      })
      await loadConversations()
      await openConversation(branch.id)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not create a branch')
    }
  }

  async function copyMessage(message: Message) {
    try {
      await navigator.clipboard.writeText(message.content)

      if (!mounted.current) return

      setCopied(message.id)

      if (copyTimer.current) clearTimeout(copyTimer.current)

      copyTimer.current = setTimeout(() => {
        if (mounted.current) setCopied('')
      }, 1500)
    } catch {
      if (mounted.current) setError('Clipboard access failed')
    }
  }

  async function send(options?: SendOptions) {
    const typed = input.trim()

    if (
      (!options && !typed && !attachments.length) || !token || !model ||
      busy || connecting || uploading || controller.current
    ) return

    const prompt = options ? options.text : (
      (typed || (attachments.every(a => a.kind === 'image') ? 'What is in this picture?' : 'Please analyze the attached file(s).'))
      + attachments.map(attachmentBlock).join('')
    )
    if (!options && !attachments.length && await config.detect(prompt, 'ask')) { setInput(''); return }
    let sendMask: MaskMode = maskMode
    const verdict = await privacy.check(providerId, prompt, maskMode)
    if (verdict === 'cancel') return
    if (verdict === 'full') sendMask = 'full'
    if (!options) setAttachments([])

    const user: Message = {
      id: messageId(),
      role: 'user',
      content: prompt,
      state: 'complete',
    }

    const assistantId = messageId()

    const abort = new AbortController()
    controller.current = abort

    let conversationId = options?.conversationId ?? activeId

    setMessages(previous => [
      ...(options ? options.base : previous),
      user,
      {
        id: assistantId,
        role: 'assistant',
        content: '',
        state: 'streaming',
      },
    ])

    if (!options) setInput('')
    setError('')
    setBusy(true)

    let content = ''
    let reasoning = ''
    let done = false
    let finish: string | undefined
    let tokens: number | undefined
    let promptTokens: number | undefined
    let speed: number | undefined
    let ttft: number | undefined
    let cost: number | undefined
    let route: string | undefined
    let sources: Source[] | undefined
    let research: ResearchStep[] | undefined
    let masked: MaskInfo | undefined
    let switched: Switched | undefined

    const started = performance.now()

    function update(state: Message['state']) {
      if (!mounted.current) return

      setMessages(previous => previous.map(m =>
        m.id === assistantId
          ? {
              ...m,
              content,
              reasoning: reasoning || undefined,
              route,
              research,
              sources,
              masked,
              switched,
              state,
              stats: {
                tokens,
                promptTokens,
                speed,
                ttft,
                finish,
                cost,
                duration: (performance.now() - started) / 1000,
              },
            }
          : m
      ))
    }

    function processEvent(block: string) {
      const lines = block.split('\n')

      const event = lines.find(line =>
        line.startsWith('event:')
      )?.slice(6).trim()

      const data = lines
        .filter(line => line.startsWith('data:'))
        .map(line => line.slice(5).trimStart())
        .join('\n')

      if (!data) return

      if (event === 'route') {
        const info = JSON.parse(data)
        const name = providers.find(p => p.id === info.provider)?.name ?? info.provider
        route = `${name} · ${info.reason}`
        update('streaming')
        return
      }

      if (event === 'masked') {
        masked = JSON.parse(data)
        update('streaming')
        return
      }

      if (event === 'switched') {
        switched = JSON.parse(data)
        update('streaming')
        return
      }

      if (event === 'research') {
        research = [...(research ?? []), JSON.parse(data)]
        update('streaming')
        return
      }

      if (event === 'web') {
        const info = JSON.parse(data)
        if (info?.steps?.length) research = info.steps
        update('streaming')
        return
      }

      if (event === 'sources') {
        sources = JSON.parse(data).sources
        update('streaming')
        return
      }

      if (event === 'conversation') {
        // Server side ids of the stored turn: needed to regenerate, edit or branch later.
        const info = JSON.parse(data)
        if (mounted.current) {
          setMessages(previous => previous.map(m =>
            m.id === user.id ? { ...m, serverId: info.user_message_id }
              : m.id === assistantId ? { ...m, serverId: info.assistant_message_id } : m))
        }
        return
      }

      if (event === 'gateway_error') {
        const detail = JSON.parse(data)
        throw new Error(detail.error || 'Gateway stream error')
      }

      if (data === '[DONE]') {
        done = true
        return
      }

      const chunk = JSON.parse(data)

      if (chunk.error) {
        throw new Error('Provider returned a stream error')
      }

      for (const choice of chunk.choices ?? []) {
        const thought = choice.delta?.reasoning_content ?? choice.delta?.reasoning

        if (typeof thought === 'string' && thought.length) {
          if (ttft === undefined) ttft = performance.now() - started
          reasoning += thought
        }

        const text = choice.delta?.content

        if (typeof text === 'string' && text.length) {
          if (ttft === undefined) {
            ttft = performance.now() - started
          }

          content += text
        }

        if (choice.finish_reason) {
          finish = choice.finish_reason
        }
      }

      if (chunk.timings) {
        tokens = chunk.timings.predicted_n ?? tokens
        promptTokens = chunk.timings.prompt_n ?? promptTokens
        speed = chunk.timings.predicted_per_second ?? speed
      }

      if (typeof chunk.cost_usd === 'number') cost = chunk.cost_usd

      if (chunk.usage) {
        tokens = chunk.usage.completion_tokens ?? tokens
        promptTokens = chunk.usage.prompt_tokens ?? promptTokens
      }

      update('streaming')
    }

    let reader: ReadableStreamDefaultReader<Uint8Array> | undefined

    try {
      if (!conversationId) {
        const created = await api(CONVERSATIONS, {
          method: 'POST',
          body: JSON.stringify({
            model,
            temperature,
            max_tokens: maxTokens,
          }),
        })
        conversationId = created.id as string
        if (mounted.current) setActiveId(conversationId)
      }

      const response = await retryOnce(() => fetchWithin(`${API}/chat`, {
        method: 'POST',
        headers: {
          ...authHeaders(token),
          'Content-Type': 'application/json',
        },
        signal: abort.signal,
        body: JSON.stringify({
          provider: providerId,
          allow_sensitive: allowSensitive,
          masking: sendMask,
          model: providerId === 'auto' ? null : model,
          conversation_id: conversationId,
          messages: [
            { role: 'user', content: prompt },
          ],
          temperature,
          max_tokens: maxTokens,
          system_prompt: systemPrompt.trim() || null,
          reasoning: reasoningMode,
          preset: presetId || null,
          knowledge,
          stream: true,
        }),
      }, 60000, 'The engine'), undefined, abort.signal)

      if (!response.ok) {
        const detail = await response.json().catch(() => ({}))

        throw new Error(
          typeof detail.detail === 'string'
            ? detail.detail
            : `Request failed (${response.status})`
        )
      }

      if (
        !response.body ||
        !response.headers.get('content-type')?.includes('text/event-stream')
      ) {
        throw new Error('Invalid streaming response')
      }

      reader = response.body.getReader()

      const decoder = new TextDecoder()
      let buffer = ''

      while (true) {
        const result = await readWithin(reader)

        if (result.done) break

        buffer += decoder.decode(result.value, { stream: true })
        buffer = buffer.replace(/\r\n/g, '\n')

        let boundary: number

        while ((boundary = buffer.indexOf('\n\n')) !== -1) {
          const block = buffer.slice(0, boundary)
          buffer = buffer.slice(boundary + 2)

          processEvent(block)
        }
      }

      buffer += decoder.decode()

      if (buffer.trim()) processEvent(buffer)

      if (!done) throw new Error('Stream ended without completion')

      update('complete')

    } catch (e) {
      if (abort.signal.aborted) {
        update('cancelled')
      } else {
        update('failed')

        if (mounted.current) {
          setError(e instanceof Error ? e.message : 'Generation failed')
        }
      }
    } finally {
      if (reader) {
        try {
          await reader.cancel()
        } catch {
          // Connection may already be closed.
        }

        reader.releaseLock()
      }

      controller.current = null

      if (mounted.current) {
        setBusy(false)
        void loadConversations()
        void loadUsage()
      }
    }
  }

  const selected = models.find(m => m.id === model)

  return (
    <div className="space-y-4">
      {privacy.sheet}
      {config.view}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="hidden sm:block">
          <h2 className="text-xl font-semibold">Ask AI</h2>
          <p className="mt-1 text-sm text-slate-400">
            Unified local AI workspace
          </p>
        </div>

        {!provider || provider.local ? (
          <span className="flex items-center gap-2 text-xs text-emerald-400">
            <ShieldCheck size={16}/>
            Local inference only
          </span>
        ) : (
          <span className="flex items-center gap-2 text-xs text-amber-400">
            <AlertCircle size={16}/>
            {provider.name}: this conversation is sent outside this Mac
          </span>
        )}
      </div>

      {!token ? (
        <section className="os-panel p-6">
          <div className="mx-auto max-w-lg space-y-4">
            <div className="os-feature-icon">
              <LockKeyhole size={26}/>
            </div>

            <h3 className="text-lg font-semibold">
              {connecting ? 'Connecting to Mac Local AI OS…' : 'Automatic sign-in failed'}
            </h3>

            {!connecting && (
              <p className="text-sm text-slate-400">
                Is the backend running (scripts/run-backend.sh)? You can also
                paste the key from ~/.config/local-ai/mission-control-admin-key.
              </p>
            )}

            <p className="text-sm text-slate-400">
              Enter your Mac Local AI OS administrator credential.
              The Splash API key remains on the backend.
            </p>

            <form onSubmit={e => {
              e.preventDefault()
              void unlock()
            }} className="flex flex-wrap gap-2">
              <input
                type="password"
                autoComplete="off"
                className="os-field min-w-0 flex-1"
                placeholder="Administrator credential"
                value={credential}
                disabled={connecting}
                onChange={e => setCredential(e.target.value)}
              />

              <button
                className="os-action"
                disabled={!credential.trim() || connecting}
                type="submit"
              >
                <Unlock size={16}/>
                {connecting ? 'Connecting...' : 'Unlock'}
              </button>
            </form>

            {error && (
              <p className="text-sm text-red-400">{error}</p>
            )}
          </div>
        </section>
      ) : (
        <div ref={layoutRef} style={layoutHeight ? { height: layoutHeight } : undefined}
          className="grid gap-4 xl:grid-cols-[240px_minmax(0,1fr)]">
          <aside className={`os-panel min-h-0 space-y-5 overflow-y-auto p-4 ${wide || showList ? '' : 'hidden'}`}>
            {!wide && <button type="button" className="flex items-center gap-1.5 text-xs text-slate-400 hover:text-white"
              onClick={() => setShowList(false)}><ArrowLeft size={14}/> Back to the chat</button>}
            <button
              className="os-action w-full"
              onClick={newConversation}
              disabled={busy}
            >
              <Plus size={16}/> New conversation
            </button>

            <div>
              <h3 className="text-sm font-semibold">Conversations</h3>

              <form
                className="mt-3 flex items-center gap-2"
                onSubmit={e => {
                  e.preventDefault()
                  void loadConversations(token, search)
                }}
              >
                <Search size={14} className="shrink-0 text-slate-400"/>
                <input
                  className="os-field min-w-0 flex-1 text-xs"
                  placeholder="Search history"
                  aria-label="Search conversations"
                  value={search}
                  onChange={e => {
                    setSearch(e.target.value)
                    if (!e.target.value) void loadConversations(token, '')
                  }}
                />
              </form>

              <div className={`mt-3 space-y-1 pr-1 ${showAll || search ? 'max-h-[45vh] overflow-y-auto' : ''}`}>
                {!conversations.length && (
                  <p className="text-xs text-slate-400">
                    {search ? 'No matches.' : 'No saved conversations yet.'}
                  </p>
                )}

                {(showAll || search ? conversations : conversations.slice(0, 5)).map(c => (
                  <div
                    key={c.id}
                    className={`group rounded-lg p-2 text-sm ${
                      c.id === activeId
                        ? 'bg-indigo-500/15'
                        : 'hover:bg-slate-500/10'
                    }`}
                  >
                    <button
                      className="flex w-full min-w-0 items-center gap-2 text-left disabled:opacity-60"
                      disabled={busy}
                      onClick={() => void openConversation(c.id)}
                      title={c.title}
                    >
                      {c.parent_id ? <GitBranch size={14} className="shrink-0 text-indigo-400"/> : <MessageSquare size={14} className="shrink-0"/>}
                      <span className="truncate">{c.title}</span>
                    </button>

                    <div className="mt-1 flex items-center justify-between text-[11px] text-slate-400">
                      <span>
                        {relativeTime(c.updated_at)}
                        {c.message_count !== undefined && ` · ${c.message_count} msg`}
                      </span>

                      <span className="flex gap-1 opacity-50 transition group-hover:opacity-100">
                        <button
                          className="os-icon-button"
                          title="Rename"
                          onClick={() => void renameConversation(c)}
                        >
                          <Pencil size={12}/>
                        </button>
                        <button
                          className="os-icon-button hover:text-rose-300"
                          title="Delete this conversation"
                          disabled={busy}
                          onClick={() => setConfirmDelete(c.id)}
                        >
                          <Trash2 size={12}/>
                        </button>
                      </span>
                    </div>
                    {confirmDelete === c.id && (
                      <div className="mt-1.5 flex items-center gap-2 rounded-md border border-rose-800 bg-rose-950/30 px-2 py-1 text-[11px] text-rose-200">
                        Delete for good?
                        <button className="rounded bg-rose-600/80 px-2 py-0.5 text-white hover:bg-rose-500" onClick={() => void deleteConversation(c)}>Delete</button>
                        <button className="text-slate-400 hover:text-white" onClick={() => setConfirmDelete(null)}>Cancel</button>
                      </div>
                    )}
                  </div>
                ))}
              </div>

              {!search && conversations.length > 5 && (
                <button className="mt-2 w-full rounded-md py-1 text-xs text-indigo-300 hover:bg-slate-500/10 hover:text-indigo-200"
                  onClick={() => setShowAll(v => !v)}>
                  {showAll ? 'Show only the last 5' : `Show all ${conversations.length} conversations`}
                </button>
              )}

              <p className="mt-2 text-xs text-slate-400">
                Saved on this Mac. Search finds older ones.
              </p>
            </div>

            <div className="border-t border-slate-700/50 pt-4">
              <div className="text-xs text-slate-400">Provider</div>
              <div className="mt-2 space-y-1">
                {providers.map(p => (
                  <button
                    key={p.id}
                    className={`flex w-full items-center gap-2 rounded-md px-2 py-1 text-left text-sm disabled:opacity-50 ${
                      p.id === providerId ? 'bg-indigo-500/15' : 'hover:bg-slate-500/10'
                    }`}
                    disabled={busy || !p.available}
                    title={p.available ? '' : p.blocked_reason ?? 'Not available (not installed, disabled or unreachable)'}
                    onClick={() => selectProvider(p)}
                  >
                    <span className={`h-2 w-2 rounded-full ${
                      !p.available ? 'bg-slate-500' : p.local ? 'bg-emerald-400' : 'bg-amber-400'
                    }`}/>
                    <span className="truncate">{p.name}</span>
                    {!p.local && p.available && (
                      <span className="ml-auto text-[10px] text-amber-400">cloud</span>
                    )}
                  </button>
                ))}
              </div>
            </div>

            {usage && (
              <div className="border-t border-slate-700/50 pt-4 text-xs">
                <div className="text-slate-400">Usage · last 30 days</div>
                <div className="mt-2 grid grid-cols-2 gap-2">
                  <div>
                    <div className="text-slate-500">Tokens</div>
                    <div className="font-medium">
                      {compact(usage.total.prompt_tokens + usage.total.completion_tokens)}
                    </div>
                  </div>
                  <div>
                    <div className="text-slate-500">Cloud cost</div>
                    <div className="font-medium">${usage.total.cost_usd.toFixed(2)}</div>
                  </div>
                </div>
                <div className="mt-2 space-y-1">
                  {Object.entries(usage.by_provider).map(([id, b]) => (
                    <div key={id} className="flex justify-between gap-2 text-slate-400">
                      <span className="truncate">
                        {providers.find(p => p.id === id)?.name ?? id}
                      </span>
                      <span>
                        {b.responses}× · {compact(b.completion_tokens)} out
                        {b.avg_tokens_per_second ? ` · ${b.avg_tokens_per_second} t/s` : ''}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {token !== SESSION && (
              <button
                className="os-action w-full"
                onClick={lock}
                disabled={busy || connecting}
              >
                <LockKeyhole size={15}/> Lock session
              </button>
            )}
          </aside>

          <section className={`os-panel flex min-w-0 flex-col p-3 sm:p-5 ${layoutHeight ? 'min-h-0' : 'min-h-[700px]'} ${!wide && showList ? 'hidden' : ''}`}>
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-700/50 pb-3 sm:gap-3 sm:pb-4">
              <div className="flex min-w-0 flex-1 items-center gap-2">
                {wide ? <BrandLogo size={22}/> : <button type="button" className="os-action shrink-0 !px-2.5" title="Conversations"
                  aria-label="Show conversations" onClick={() => setShowList(true)}><MessagesSquare size={16}/></button>}

                <select
                  className="os-field min-w-0"
                  aria-label="Preset"
                  title="Preset: temperature, max tokens, reasoning and system prompt"
                  value={presetId}
                  disabled={busy || connecting}
                  onChange={e => applyPreset(e.target.value)}
                >
                  <option value="">Custom settings</option>
                  {presets.map(p => (
                    <option key={p.id} value={p.id} title={p.description}>
                      {p.name}
                    </option>
                  ))}
                </select>

                <select
                  className="os-field min-w-0 max-w-full"
                  aria-label="Model"
                  value={model}
                  disabled={busy || connecting}
                  onChange={e => setModel(e.target.value)}
                >
                  {models.map(m => (
                    <option key={m.id} value={m.id} title={m.id}>
                      {formatModel(m)}
                    </option>
                  ))}
                </select>
              </div>

              <div className="flex gap-2">
                <ExportMenu
                  title={conversations.find(c => c.id === activeId)?.title ?? 'Conversation'}
                  markdown={() => conversationMarkdown(messages)}
                  subtitle="Conversation from Ask AI"
                  disabled={!messages.length || busy}
                  buttonClass="os-action"
                />

                <button
                  className="os-action"
                  disabled={busy || connecting}
                  onClick={() => void refresh()}
                  title="Refresh models"
                >
                  <RefreshCw size={15}/>
                </button>

                <button
                  className="os-action"
                  onClick={() => setSettings(!settings)}
                >
                  <Settings size={15}/> Settings
                </button>
              </div>
            </div>

            {settings && (
              <div className="my-3 grid gap-4 rounded-lg border border-slate-700/50 p-4 sm:grid-cols-3">
                <label className="space-y-2 text-xs">
                  <span>Temperature: {temperature.toFixed(1)}</span>
                  <input
                    className="w-full"
                    type="range"
                    min="0"
                    max="2"
                    step="0.1"
                    value={temperature}
                    disabled={busy}
                    onChange={e => setTemperature(Number(e.target.value))}
                  />
                </label>

                <label className="space-y-2 text-xs">
                  <span>Maximum output tokens</span>
                  <select
                    className="os-field w-full"
                    value={maxTokens}
                    disabled={busy}
                    onChange={e => setMaxTokens(Number(e.target.value))}
                  >
                    {[1024, 2048, 4096, 8192, 16384, 32768].map(n => (
                      <option key={n} value={n}>
                        {n.toLocaleString()}
                      </option>
                    ))}
                  </select>
                </label>

                <div className="text-xs">
                  <div className="text-slate-400">Model context</div>
                  <div className="mt-2 font-medium">
                    {selected?.context_length?.toLocaleString() ?? '--'}
                  </div>
                  <div className="mt-1 break-all text-[11px] text-slate-500">
                    {selected?.id}
                  </div>
                </div>

                <label className="space-y-2 text-xs">
                  <span>Reasoning (thinking)</span>
                  <select
                    className="os-field w-full"
                    value={reasoningMode}
                    disabled={busy}
                    onChange={e => setReasoningMode(e.target.value as Reasoning)}
                  >
                    <option value="auto">Default (model or node setting)</option>
                    <option value="none">None (fastest)</option>
                    <option value="low">Low</option>
                    <option value="medium">Medium</option>
                    <option value="high">High</option>
                  </select>
                </label>

                {collections.length > 0 && (
                  <div className="text-xs">
                    <div className="mb-1 text-slate-400">Knowledge (answers cite these collections)</div>
                    <div className="flex flex-wrap gap-2">
                      {collections.map(c => (
                        <label key={c.id} className="flex items-center gap-1">
                          <input
                            type="checkbox"
                            disabled={busy}
                            checked={knowledge.includes(c.id)}
                            onChange={() => setKnowledge(k => k.includes(c.id) ? k.filter(x => x !== c.id) : [...k, c.id])}
                          />
                          {c.name}
                        </label>
                      ))}
                    </div>
                  </div>
                )}

                <div className="space-y-2 text-xs sm:col-span-2">
                  <span>Secret masking for cloud models (local models always get the real text)</span>
                  <div className="flex flex-wrap gap-2">
                    {([['default', 'As in Security settings'], ['full', 'Also mask IPs & host names'], ['off', 'Off for this chat']] as [MaskMode, string][])
                      .map(([v, label]) => (
                        <button key={v} type="button" disabled={busy}
                          className={`os-chip ${maskMode === v ? 'os-chip-on' : ''}`}
                          onClick={() => setMaskMode(v)}>{label}</button>
                      ))}
                  </div>
                  {maskMode === 'off' && <p className="text-amber-400">Cloud models will see passwords, keys and IPs exactly as you type them.</p>}
                </div>

                <label className="flex items-start gap-2 text-xs">
                  <input
                    type="checkbox"
                    checked={allowSensitive}
                    disabled={busy}
                    onChange={e => setAllowSensitive(e.target.checked)}
                  />
                  <span>
                    Allow sending detected secrets (keys, passwords) to cloud
                    providers. Off by default; resets when you reload.
                  </span>
                </label>

                <label className="space-y-2 text-xs sm:col-span-2">
                  <span>System prompt</span>
                  <textarea
                    className="os-field w-full resize-y"
                    rows={3}
                    maxLength={100000}
                    placeholder="e.g. You are a senior network engineer. Answer concisely."
                    value={systemPrompt}
                    disabled={busy}
                    onChange={e => setSystemPrompt(e.target.value)}
                  />
                </label>

                <div className="flex flex-wrap items-end gap-2 sm:col-span-3">
                  <button className="os-action" disabled={busy} onClick={() => void savePreset()}>
                    Save as preset
                  </button>
                  <button className="os-action" disabled={busy} onClick={() => void importPresets()}>
                    Import presets from Open WebUI
                  </button>
                  {presetId && (
                    <span className="text-xs text-slate-400">
                      Changing settings here does not change the preset until you save it.
                    </span>
                  )}
                </div>
              </div>
            )}

            <div className={`flex-1 overflow-y-auto py-5 ${layoutHeight ? 'min-h-0' : 'min-h-[420px] max-h-[65vh]'}`}>
              {!messages.length ? (
                <div className="flex min-h-[420px] flex-col items-center justify-center gap-4 text-center">
                  <div className="os-feature-icon">
                    <MessageSquare size={30}/>
                  </div>

                  <h2 className="text-2xl font-semibold">
                    How can I help you?
                  </h2>

                  <p className="text-sm text-slate-400">
                    Your local model is ready.
                  </p>

                  <div className="grid gap-2 sm:grid-cols-2">
                    {[
                      'Write and review code',
                      'Analyze network security',
                      'Explain a technical concept',
                      'Help me solve a problem',
                    ].map(prompt => (
                      <button
                        key={prompt}
                        className="os-action"
                        onClick={() => setInput(prompt)}
                      >
                        {prompt}
                      </button>
                    ))}
                  </div>
                </div>
              ) : (
                <div className="mx-auto max-w-4xl space-y-6">
                  {parent && (
                    <div className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-700/50 bg-slate-500/5 px-3 py-2 text-xs text-slate-400">
                      <GitBranch size={14} className="text-indigo-400"/>
                      Branch of
                      <button className="text-indigo-300 hover:underline disabled:opacity-60" disabled={busy}
                        onClick={() => void openConversation(parent.id)}>{parent.title}</button>
                      <span>· the original conversation is unchanged.</span>
                    </div>
                  )}
                  {messages.map((message, index) => (
                    <article
                      key={message.id}
                      className={message.role === 'user'
                        ? 'ml-auto max-w-[85%] rounded-xl bg-indigo-500/10 p-4'
                        : 'min-w-0 rounded-xl p-3'}
                    >
                      <div className="mb-3 flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2 text-xs font-semibold">
                          {message.role === 'assistant' && (
                            <BrainCircuit size={17} className="text-indigo-400"/>
                          )}
                          {message.role === 'user' ? 'You' : 'Local AI'}
                        </div>

                        <div className="flex items-center gap-1">
                          {message.role === 'user' && message.serverId && !busy && editing?.id !== message.id && (
                            <button
                              className="os-icon-button"
                              title="Edit this prompt"
                              onClick={() => setEditing({ id: message.id, text: splitAttachments(message.content).text })}
                            >
                              <Pencil size={14}/>
                            </button>
                          )}
                          {message.role === 'assistant' && message.serverId && !busy && message.state !== 'streaming' && (
                            <>
                              {index === messages.length - 1 && (
                                <button
                                  className="os-icon-button"
                                  title="Regenerate this answer"
                                  onClick={() => void regenerate(index)}
                                >
                                  <RotateCcw size={14}/>
                                </button>
                              )}
                              {message.state === 'complete' && (
                                <button
                                  className="os-icon-button"
                                  title="Branch: continue from here in a new conversation"
                                  onClick={() => void branchFrom(message)}
                                >
                                  <GitBranch size={14}/>
                                </button>
                              )}
                            </>
                          )}
                          {message.content && (
                            <button
                              className="os-icon-button"
                              title="Copy message"
                              onClick={() => void copyMessage(message)}
                            >
                              {copied === message.id
                                ? 'Copied'
                                : <Copy size={14}/>}
                            </button>
                          )}
                        </div>
                      </div>

                      {message.role === 'user' && editing?.id === message.id ? (
                        <div className="space-y-2">
                          <textarea
                            className="os-field w-full resize-y text-sm"
                            rows={Math.min(12, Math.max(3, editing.text.split('\n').length + 1))}
                            value={editing.text}
                            autoFocus
                            aria-label="Edit prompt"
                            onChange={e => setEditing({ id: message.id, text: e.target.value })}
                            onKeyDown={e => { if (e.key === 'Escape') setEditing(null) }}
                          />
                          {splitAttachments(message.content).names.length > 0 && (
                            <p className="text-xs text-slate-400">Attached files are kept.</p>
                          )}
                          <div className="flex flex-wrap justify-end gap-2">
                            <button className="os-action" onClick={() => setEditing(null)}>Cancel</button>
                            <button className="os-action" disabled={!editing.text.trim()}
                              title="Keep this conversation as it is and continue the edited prompt in a new branch"
                              onClick={() => void submitEdit(index, 'branch')}>
                              <GitBranch size={14}/> Send as new branch
                            </button>
                            <button className="os-primary" disabled={!editing.text.trim()}
                              title="Replace this prompt and everything after it"
                              onClick={() => void submitEdit(index, 'replace')}>
                              <Send size={14}/> Save and send
                            </button>
                          </div>
                        </div>
                      ) : message.role === 'user' ? (
                        (() => {
                          const { text, names, pics } = splitAttachments(message.content)
                          return (
                            <div className="space-y-2">
                              {pics.length > 0 && (
                                <div className="flex flex-wrap gap-2">
                                  {pics.map(p => (
                                    <a key={p.id} href={pictureUrl(p.id)} target="_blank" rel="noreferrer" title={p.name}>
                                      <img src={pictureUrl(p.id)} alt={p.name} className="max-h-48 max-w-[260px] rounded-lg border border-slate-700 object-cover"/>
                                    </a>
                                  ))}
                                </div>
                              )}
                              {names.length > 0 && (
                                <div className="flex flex-wrap gap-2">
                                  {names.map((n, i) => (
                                    <span key={i} className="flex items-center gap-1 rounded-md bg-slate-500/15 px-2 py-1 text-xs">
                                      <FileText size={12}/> {n}
                                    </span>
                                  ))}
                                </div>
                              )}
                              <div className="whitespace-pre-wrap break-words text-sm">
                                {text}
                              </div>
                            </div>
                          )
                        })()
                      ) : (
                        <div className="ask-markdown">
                          {message.research && message.research.length > 0 && (
                            <div className="mb-3 not-prose">
                              <ResearchSteps steps={message.research} live={message.state === 'streaming' && !message.content}/>
                            </div>
                          )}
                          {(() => {
                            const { thinking, open } = splitThinking(message.content, message.reasoning)
                            if (!thinking) return null
                            const expanded = showThinking[message.id] ?? false
                            return (
                              <div className="mb-3 rounded-lg border border-slate-700/50 bg-slate-500/5 p-2 text-xs">
                                <button
                                  className="flex items-center gap-2 text-slate-400"
                                  onClick={() => setShowThinking(v => ({ ...v, [message.id]: !expanded }))}
                                >
                                  <BrainCircuit size={13}/>
                                  {open && message.state === 'streaming' ? 'Thinking…' : 'Thought process'}
                                  <span>{expanded ? '▾' : '▸'}</span>
                                </button>
                                {expanded && (
                                  <div className="mt-2 max-h-80 overflow-y-auto whitespace-pre-wrap text-slate-400">
                                    {thinking}
                                  </div>
                                )}
                              </div>
                            )
                          })()}
                          <ReactMarkdown
                            remarkPlugins={[remarkGfm]}
                            rehypePlugins={[rehypeHighlight]}
                            skipHtml
                            components={{
                              pre: CodeBlock,
                              img: ({ alt }) => (
                                <span>[Image: {alt || 'not loaded'}]</span>
                              ),
                              a: ({ children }) => (
                                <span className="text-indigo-400">
                                  {children}
                                </span>
                              ),
                            }}
                          >
                            {splitThinking(message.content, message.reasoning).answer}
                          </ReactMarkdown>

                          {message.state === 'streaming' && (
                            <span className="inline-block animate-pulse text-indigo-400">
                              {message.content ? '▋' : providerId.startsWith('conn:node-') ? <NodeWait/> : 'Generating...'}
                            </span>
                          )}
                        </div>
                      )}

                      {message.role === 'assistant' && (
                        <div className="mt-3 flex flex-wrap gap-3 text-xs text-slate-400">
                          {message.state === 'cancelled' && (
                            <span className="text-amber-400">Stopped</span>
                          )}

                          {message.state === 'failed' && (
                            <span className="text-red-400">Failed</span>
                          )}

                          {message.state === 'interrupted' && (
                            <span className="text-amber-400">Interrupted (backend restarted)</span>
                          )}

                          {message.stats?.tokens !== undefined && (
                            <span>{message.stats.tokens} tokens</span>
                          )}

                          {message.stats?.promptTokens !== undefined && (
                            <span>
                              {message.stats.promptTokens.toLocaleString()} input tokens
                              {selected?.context_length
                                ? ` (${((100 * (message.stats.promptTokens + (message.stats.tokens ?? 0))) / selected.context_length).toFixed(1)}% of context)`
                                : ''}
                            </span>
                          )}

                          {message.stats?.speed !== undefined && (
                            <span>{message.stats.speed.toFixed(1)} tok/s</span>
                          )}

                          {message.stats?.ttft !== undefined && (
                            <span>TTFT {message.stats.ttft.toFixed(0)} ms</span>
                          )}

                          {message.state === 'complete' && message.content && (
                            <ReadAloudButton text={splitThinking(message.content, message.reasoning).answer}/>
                          )}

                          {message.role === 'assistant' && message.state === 'complete' && message.content && (
                            <ExportMenu label="Export" up
                              title={(messages[index - 1]?.role === 'user' ? splitAttachments(messages[index - 1].content).text : 'Answer').replace(/<image\b[^>]*\/>/g, '').trim() || 'Answer'}
                              markdown={splitThinking(message.content, message.reasoning).answer}
                              subtitle={message.route ? `Answer from ${message.route}` : 'Answer from Ask AI'}/>
                          )}

                          {message.route && (
                            <span className="text-indigo-300">via {message.route}</span>
                          )}

                          {message.masked && <MaskBadge info={message.masked}/>}

                          {message.switched && <span className="text-amber-300" title={(message.switched.failed ?? []).join('\n') || undefined}>{switchedText(message.switched)}</span>}

                          {message.stats?.cost !== undefined && (
                            <span>${message.stats.cost.toFixed(4)}</span>
                          )}

                          {message.stats?.duration !== undefined && (
                            <span>{message.stats.duration.toFixed(2)} s</span>
                          )}

                          {message.stats?.finish === 'length' && (
                            <span className="text-amber-400">Output limit reached</span>
                          )}
                        </div>
                      )}

                      {message.role === 'assistant' && message.sources && message.sources.length > 0 && (
                        <details className="mt-2 text-xs text-slate-400">
                          <summary className="cursor-pointer">Sources ({message.sources.length})</summary>
                          <ol className="mt-1 space-y-1">
                            {message.sources.map(src => (
                              <li key={src.n} title={src.snippet}>
                                <span className="text-indigo-300">[{src.n}]</span> {src.title}
                                {src.start_line ? `:${src.start_line}-${src.end_line}` : ''}
                                <span className="text-slate-600"> · {src.source_type === 'url' ? src.source : src.source_type}</span>
                              </li>
                            ))}
                          </ol>
                        </details>
                      )}
                    </article>
                  ))}
                  <div ref={bottom}/>
                </div>
              )}
            </div>

            {error && (
              <div className="mb-3 flex items-center gap-2 rounded-lg bg-red-500/10 p-3 text-sm text-red-400">
                <AlertCircle size={16}/>
                {error}
              </div>
            )}

            {talk && <TalkMode provider={providerId} engineName={provider?.name ?? providerId} masking={maskMode}
              onClose={() => { setTalk(false); void loadConversations() }} onOpenConversation={id => void openConversation(id)}/>}
            <div className="os-composer rounded-xl border border-slate-700/50 p-3">
              <textarea
                className="w-full resize-y bg-transparent p-2 text-sm outline-none"
                rows={3}
                value={input}
                maxLength={2000000}
                placeholder="Message your local AI..."
                aria-label="Message"
                onChange={e => setInput(e.target.value)}
                onPaste={e => {
                  const f = imageFiles(e.clipboardData?.items)
                  if (f.length) { e.preventDefault(); const dt = new DataTransfer(); f.forEach(x => dt.items.add(x)); void addFiles(dt.files) }
                }}
                onDrop={e => {
                  if (e.dataTransfer?.files?.length) { e.preventDefault(); void addFiles(e.dataTransfer.files) }
                }}
                onKeyDown={e => {
                  if (
                    e.key === 'Enter' &&
                    !e.shiftKey &&
                    !e.nativeEvent.isComposing
                  ) {
                    e.preventDefault()
                    void send()
                  }
                }}
              />

              <div className="flex items-center justify-between gap-2">
                <div className="flex min-w-0 flex-wrap items-center gap-2">
                  <input
                    ref={fileInput}
                    type="file"
                    multiple
                    hidden
                    accept="image/*,.heic,.pdf,.txt,.md,.csv,.json,.yaml,.yml,.xml,.log,.conf,.cfg,.ini,.toml,.py,.js,.ts,.tsx,.sh,.sql,.html,.css,.swift,.go,.rs,.java,.c,.cpp,.h"
                    onChange={e => void addFiles(e.target.files)}
                  />
                  <button
                    className="os-action shrink-0"
                    disabled={busy || uploading}
                    title="Attach pictures, PDF, text or code files (you can also paste a picture)"
                    aria-label="Attach files"
                    onClick={() => fileInput.current?.click()}
                  >
                    <Paperclip size={16}/> {uploading ? 'Reading…' : <span className="hidden sm:inline">Attach</span>}
                  </button>

                  {attachments.map(a => (
                    <span key={a.id} className="flex items-center gap-1 rounded-md bg-slate-500/15 px-2 py-1 text-xs">
                      {a.pictureId ? <img src={pictureUrl(a.pictureId)} alt="" className="h-6 w-6 rounded object-cover"/> : <FileText size={12}/>}
                      <span className="max-w-[180px] truncate" title={a.name}>{a.name}</span>
                      {a.kind !== 'image' && <span className="text-slate-400">{Math.ceil(a.chars / 1000)}K chars</span>}
                      <button
                        className="text-slate-400 hover:text-red-400"
                        title="Remove"
                        onClick={() => setAttachments(prev => prev.filter(x => x.id !== a.id))}
                      >
                        <X size={12}/>
                      </button>
                    </span>
                  ))}
                </div>

                <div className="flex shrink-0 items-center gap-2">
                <button className="grid h-9 w-9 place-items-center rounded-lg border border-slate-700 text-slate-300 hover:border-cyan-500 hover:text-cyan-200"
                  title="Add a picture (or paste one)" disabled={busy || uploading} onClick={() => fileInput.current?.click()}><ImagePlus size={15}/></button>
                <MicButton disabled={busy} onText={t => setInput(cur => (cur.trim() ? cur.trimEnd() + ' ' : '') + t)}/>
                <button className="os-action" title="Talk with the AI hands-free: it listens, answers aloud, and you can interrupt it"
                  onClick={() => setTalk(true)}><AudioLines size={16}/> Talk</button>
                {busy ? (
                  <button
                    className="os-action"
                    onClick={() => controller.current?.abort()}
                  >
                    <Square size={16}/> Stop generating
                  </button>
                ) : (
                  <button
                    className="os-action"
                    disabled={(!input.trim() && !attachments.length) || connecting || uploading || !model}
                    onClick={() => void send()}
                  >
                    <Send size={16}/> Send
                  </button>
                )}
                </div>
              </div>
            </div>

            <p className="mt-2 text-center text-[11px] text-slate-500">
              Conversations are saved on this Mac.
            </p>
          </section>
        </div>
      )}
    </div>
  )
}
