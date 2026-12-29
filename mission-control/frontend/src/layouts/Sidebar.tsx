import { useEffect, useState } from 'react'
import { call } from '../lib/api'
import { BrandLogo } from '../components/BrandLogo'
import {
  ChevronDown, Search, Sun, Moon,
  Monitor, Bell, PanelLeftClose, PanelLeftOpen, X,
} from 'lucide-react'
import { menuPageOf, modules, navigation, searchTabs } from '../config/navigation'

export function pageName(id: string, name: string) {
  if (id === 'overview') return 'Overview'
  return name
}

export function Sidebar({ page, onPage, connected, light, onTheme, mobileOpen = false, onClose }: {
  page: string
  onPage: (page: string) => void
  connected: boolean
  light: boolean
  onTheme: () => void
  /** Phones and narrow windows: the menu is a drawer that slides in. */
  mobileOpen?: boolean
  onClose?: () => void
}) {
  const [query, setQuery] = useState('')
  const [collapsed, setCollapsed] = useState(false)
  const [closed, setClosed] = useState<string[]>([])
  const [machine, setMachine] = useState({ name: 'This Mac', detail: '' })
  useEffect(() => {
    void call('/system').then(s => setMachine({
      name: s.machine_name || 'This Mac',
      detail: [s.chip, s.memory_total_bytes ? `${Math.round(s.memory_total_bytes / 2 ** 30)} GiB` : ''].filter(Boolean).join(' / '),
    })).catch(() => undefined)
  }, [])

  useEffect(() => {
    if (!mobileOpen) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose?.() }
    window.addEventListener('keydown', onKey)
    const overflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'          // the page behind does not scroll
    return () => { window.removeEventListener('keydown', onKey); document.body.style.overflow = overflow }
  }, [mobileOpen, onClose])

  const search = query.trim().toLowerCase()
  const open = (target: string) => { onPage(target); onClose?.() }
  // on a phone the drawer always shows names, never the icon-only rail
  const narrow = collapsed && !mobileOpen

  return (<>
    {mobileOpen && <div className="fixed inset-0 z-40 bg-black/60 backdrop-blur-[1px] lg:hidden" aria-hidden onClick={onClose}/>}
    <aside aria-label="Main menu" className={`os-sidebar flex flex-col
      fixed inset-y-0 left-0 z-50 w-[86vw] max-w-[320px] overflow-hidden transition-transform duration-200
      ${mobileOpen ? 'translate-x-0 shadow-2xl' : '-translate-x-full'}
      lg:sticky lg:top-0 lg:z-auto lg:h-screen lg:max-w-none lg:shrink-0 lg:translate-x-0 lg:shadow-none
      ${collapsed ? 'lg:w-[76px]' : 'lg:w-[268px]'}`}
      style={{ paddingTop: 'env(safe-area-inset-top)', paddingBottom: 'env(safe-area-inset-bottom)' }}>

      <div className="flex items-center gap-3 p-4">
        <BrandLogo size={42}/>
        {!narrow && <div className="flex-1 leading-tight">
          <div className="text-[17px] font-extrabold tracking-tight text-white">
            Mac Local AI OS
          </div>
          <div className="mt-0.5 text-[11px] font-medium tracking-wide text-slate-400">
            by Dash<span className="os-brand-x">X</span>
          </div>
        </div>}
        {mobileOpen && <button className="os-icon-button lg:hidden" title="Close menu" aria-label="Close menu" onClick={onClose}>
          <X size={17}/>
        </button>}
      </div>

      <div className="flex items-center justify-center gap-2 px-3 pb-3">
        <button className="os-icon-button" title="Toggle theme"
          onClick={onTheme}>
          {light ? <Moon size={17}/> : <Sun size={17}/>}
        </button>
        <button className="os-icon-button" title="Notifications"
          onClick={() => open('Notifications')}>
          <Bell size={17}/>
        </button>
        {!mobileOpen && <button className="os-icon-button"
          title="Toggle sidebar"
          onClick={() => setCollapsed(!collapsed)}>
          {collapsed ? <PanelLeftOpen size={17}/> :
            <PanelLeftClose size={17}/>}
        </button>}
      </div>

      {!narrow && <div className="px-3 pb-3">
        <div className="os-search">
          <Search size={16}/>
          <input value={query}
            onChange={e => setQuery(e.target.value)}
            placeholder="Find a module..."
            aria-label="Search modules"/>
          <button className="os-kbd shrink-0 hover:text-slate-200" title="Search everything (Cmd+K)"
            onClick={() => window.dispatchEvent(new Event('laios:palette'))}>⌘K</button>
        </div>
        {search && <div className="px-2 pt-2 text-xs text-slate-500">
          {modules.reduce((n, m) => n + searchTabs(m.name, search).length
            + (m.name.toLowerCase().includes(search) ? 1 : 0), 0)} results
        </div>}
      </div>}

      <nav className="flex-1 overflow-y-auto px-3 pb-4">
        {navigation.map(group => {
          const items = group.items.filter(item =>
            item.name.toLowerCase().includes(search)
            || searchTabs(item.name, search).length > 0)
          if (!items.length) return null
          const hidden = !search && !narrow &&
            closed.includes(group.title)

          return <div key={group.title} className="mb-4">
            {!narrow && <button
              className="os-group-title"
              onClick={() => setClosed(previous =>
                previous.includes(group.title)
                  ? previous.filter(x => x !== group.title)
                  : [...previous, group.title])}>
              {group.title}
              <ChevronDown size={13}
                className={hidden ? '-rotate-90' : ''}/>
            </button>}

            {!hidden && items.map(item => {
              const target = pageName(item.id, item.name)
              const found = searchTabs(item.name, search)
              return <div key={item.id}><button
                title={item.name}
                onClick={() => {
                  open(target)
                  setQuery('')
                }}
                className={`os-nav-item
                  ${page === menuPageOf(target) ? 'os-nav-active' : ''}
                  ${narrow ? 'justify-center' : ''}`}>
                <item.icon size={17} className="shrink-0"/>
                {!narrow && <>
                  <span className="flex-1">{item.name}</span>
                  {item.status === 'available' &&
                    <span className="h-1.5 w-1.5 rounded-full bg-emerald-400"/>}
                </>}
              </button>
              {!narrow && found.map(tab => <button key={tab.page}
                onClick={() => {
                  open(tab.page)
                  setQuery('')
                }}
                className="os-nav-item" style={{ paddingLeft: 38 }}>
                <tab.icon size={15} className="shrink-0"/>
                <span className="flex-1">{tab.label}</span>
              </button>)}
              </div>
            })}
          </div>
        })}
      </nav>

      <div className="border-t border-slate-800 p-3">
        <div className="flex items-center gap-3 rounded-lg p-2">
          <Monitor size={22} className="shrink-0 text-blue-400"/>
          {!narrow && <div className="flex-1">
            <div className="text-sm font-medium">{machine.name}</div>
            <div className="text-[10px] text-slate-400">
              {machine.detail}
            </div>
            <div className={`mt-1 text-[10px]
              ${connected ? 'text-emerald-400' : 'text-amber-400'}`}>
              {connected ? 'Local node connected' : 'Disconnected'}
            </div>
          </div>}
        </div>
      </div>
    </aside>
  </>)
}
