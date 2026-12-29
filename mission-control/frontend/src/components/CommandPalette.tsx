// 172: Cmd+K (Ctrl+K) from any screen: jump to a page, an agent or a
// recent conversation, or send what you typed straight to the Hub.
import { useEffect, useMemo, useRef, useState } from 'react'
import { ArrowRight, Bot, CornerDownLeft, MessageSquare, Search, Sparkles, Wand2 } from 'lucide-react'
import type { ReactNode } from 'react'
import { modules, pageTabs } from '../config/navigation'
import { pageName } from '../layouts/Sidebar'
import { call } from '../lib/api'
import { askInHub, go, openInAskAI } from '../lib/nav'

type Item = { key: string, group: string, label: string, hint?: string, icon: ReactNode, run: () => void }

export function CommandPalette() {
  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const [sel, setSel] = useState(0)
  const [agents, setAgents] = useState<{ id: string, name: string, role: string }[]>([])
  const [convs, setConvs] = useState<{ id: string, title: string }[]>([])
  const input = useRef<HTMLInputElement | null>(null)

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); setOpen(o => !o) }
      else if (e.key === 'Escape') setOpen(false)
    }
    const onOpen = () => setOpen(true)
    window.addEventListener('keydown', onKey)
    window.addEventListener('laios:palette', onOpen)
    return () => { window.removeEventListener('keydown', onKey); window.removeEventListener('laios:palette', onOpen) }
  }, [])

  useEffect(() => {
    if (!open) return
    setQ(''); setSel(0)
    window.setTimeout(() => input.current?.focus(), 10)
    void call('/agents').then(d => setAgents((d.agents ?? []).filter((a: { enabled: boolean }) => a.enabled))).catch(() => undefined)
    void call('/ai/conversations?limit=8').then(d => setConvs(d.conversations ?? [])).catch(() => undefined)
  }, [open])

  const items = useMemo(() => {
    const s = q.trim().toLowerCase()
    const close = (fn: () => void) => () => { setOpen(false); fn() }
    const list: Item[] = []
    let ask: Item | null = null
    if (q.trim()) {
      ask = ({ key: 'ask', group: 'Ask', label: `Ask: “${q.trim()}”`, hint: 'Auto picks chat or agent', icon: <Wand2 size={15}/>,
        run: close(() => askInHub({ text: q.trim(), mode: 'auto', send: true })) })
    }
    for (const m of modules) {
      if (!s || m.name.toLowerCase().includes(s)) {
        const Icon = m.icon
        list.push({ key: 'p:' + m.id, group: 'Pages', label: m.name, icon: <Icon size={15}/>, run: close(() => go(pageName(m.id, m.name))) })
      }
      for (const t of pageTabs[m.name] ?? []) {
        if (t.page !== m.name && (!s || t.page.toLowerCase().includes(s))) {
          list.push({ key: 't:' + t.page, group: 'Pages', label: t.page, hint: `in ${m.name}`, icon: <t.icon size={15}/>, run: close(() => go(t.page)) })
        }
      }
    }
    for (const a of agents) {
      if (!s || `${a.name} ${a.role}`.toLowerCase().includes(s)) {
        list.push({ key: 'a:' + a.id, group: 'Agents', label: a.name, hint: a.role, icon: <Bot size={15}/>,
          run: close(() => askInHub({ text: q.trim(), mode: 'agent', agent: a.id })) })
      }
    }
    for (const c of convs) {
      if (s && (c.title ?? '').toLowerCase().includes(s)) {
        list.push({ key: 'c:' + c.id, group: 'Conversations', label: c.title || 'Untitled', icon: <MessageSquare size={15}/>, run: close(() => openInAskAI(c.id)) })
      }
    }
    // A long question goes first; a short word is more likely a page name.
    if (ask) {
      if (list.length && q.trim().split(/\s+/).length < 3) list.push(ask)
      else list.unshift(ask)
    }
    return list.slice(0, 40)
  }, [q, agents, convs])

  if (!open) return null
  const current = Math.min(sel, Math.max(0, items.length - 1))
  let lastGroup = ''
  return <div className="fixed inset-0 z-[100] flex items-start justify-center bg-black/50 p-4 pt-[12vh] backdrop-blur-sm" onMouseDown={() => setOpen(false)}>
    <div className="os-panel w-full max-w-xl overflow-hidden shadow-2xl" onMouseDown={e => e.stopPropagation()}>
      <div className="flex items-center gap-3 border-b border-slate-800 px-4 py-3">
        <Search size={17} className="text-slate-400"/>
        <input ref={input} value={q} placeholder="Search pages and agents, or type an ask…"
          className="flex-1 bg-transparent text-sm outline-none placeholder:text-slate-500"
          onChange={e => { setQ(e.target.value); setSel(0) }}
          onKeyDown={e => {
            if (e.key === 'ArrowDown') { e.preventDefault(); setSel(Math.min(current + 1, items.length - 1)) }
            if (e.key === 'ArrowUp') { e.preventDefault(); setSel(Math.max(current - 1, 0)) }
            if (e.key === 'Enter') { e.preventDefault(); items[current]?.run() }
          }}/>
        <span className="os-kbd">esc</span>
      </div>
      <div className="max-h-[55vh] overflow-y-auto p-2">
        {items.length === 0 && <div className="p-6 text-center text-xs text-slate-500">Nothing found.</div>}
        {items.map((it, i) => {
          const head = it.group !== lastGroup
          lastGroup = it.group
          return <div key={it.key}>
            {head && <div className="px-2 pb-1 pt-2 text-[10.5px] font-semibold uppercase tracking-wide text-slate-500">{it.group}</div>}
            <button onMouseEnter={() => setSel(i)} onClick={it.run}
              className={`flex w-full items-center gap-3 rounded-lg px-2.5 py-2 text-left text-sm ${i === current ? 'bg-indigo-500/15 text-white' : 'text-slate-300'}`}>
              <span className={i === current ? 'text-indigo-300' : 'text-slate-500'}>{it.icon}</span>
              <span className="min-w-0 flex-1 truncate">{it.label}</span>
              {it.hint && <span className="truncate text-[11px] text-slate-500">{it.hint}</span>}
              {i === current && (it.key === 'ask' ? <CornerDownLeft size={13} className="text-slate-400"/> : <ArrowRight size={13} className="text-slate-400"/>)}
            </button>
          </div>
        })}
      </div>
      <div className="flex items-center gap-3 border-t border-slate-800 px-4 py-2 text-[11px] text-slate-500">
        <Sparkles size={12} className="text-indigo-300"/> Type a question and press Enter to send it to the Hub
        <span className="flex-1"/><span className="os-kbd">↑↓</span> move <span className="os-kbd">↵</span> open
      </div>
    </div>
  </div>
}
