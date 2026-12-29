import { WorkspacePage, workspacePages } from './pages/WorkspacePages'
import { ink } from './lib/chartTheme'
import { firstTabOf, menuPageOf, navigation } from './config/navigation'
import { PageTabs } from './components/PageTabs'
import { Sidebar } from './layouts/Sidebar'
import { MacLive } from './components/MacLive'
import { CommandPalette } from './components/CommandPalette'
import { UpdateNotice } from './components/UpdateNotice'
import { SetupWizard } from './components/SetupWizard'
import { NAV_EVENT } from './lib/nav'
import { call } from './lib/api'
import { EnergyPanel, HistoryPanel } from './pages/Infra'
import { PowerSetup } from './components/PowerSetup'
import { EngineOff } from './components/EngineOff'
import { EngineLive } from './components/EngineLive'
import { ModelStorage } from './components/ModelStorage'
import { DiagnosticsPage } from './pages/Diagnostics'
import { RamBreakdown } from './components/RamBreakdown'
import {
  AgentsWidget, AlertsWidget, ChipWidget, CostsWidget, CustomizePanel, JobsWidget, useLayout,
} from './components/MissionWidgets'
import type { WidgetId } from './components/MissionWidgets'
import {
  HardwareDashboard,
  MemoryDashboard,
  StorageDashboard,
  EngineDashboard,
} from './Dashboards'
import { useCallback, useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import ReactECharts from 'echarts-for-react'
import {
  Activity, Cpu, MemoryStick,
  HardDrive, BrainCircuit, Clock, Menu, Bell,
} from 'lucide-react'
import { BrandLogo } from './components/BrandLogo'

type Payload = Record<string, unknown>

type Source = {
  status: string
  stale: boolean
  age_seconds: number | null
  timestamp?: string
  error: string | null
  data: Payload | null
}

type Telemetry = {
  sequence: number
  system: {
    timestamp: string
    cpu: { utilization_percent: number }
    memory: {
      total_bytes: number
      used_bytes: number
      utilization_percent: number
    }
    storage: {
      total_bytes: number
      used_bytes: number
      utilization_percent: number
    }
  }
  native: Record<string, Source>
}

type Point = {
  time: string
  cpu: number
  memory: number | null
}

function object(value: unknown): Payload {
  return value && typeof value === 'object'
    && !Array.isArray(value)
    ? value as Payload : {}
}

function numeric(value: unknown): number | null {
  return typeof value === 'number'
    && Number.isFinite(value) ? value : null
}

function nativeMemory(item?: Source) {
  const physical = object(item?.data?.physical)

  const total = numeric(physical.total_bytes)
  const free = numeric(physical.non_speculative_free_bytes)
  const cached = numeric(physical.file_backed_bytes)

  if (!item || item.stale || item.status !== 'available'
      || total === null || total <= 0
      || free === null || cached === null) {
    return { total: null, used: null, percent: null }
  }

  const used = total - free - cached

  if (used < 0 || used > total) {
    return { total: null, used: null, percent: null }
  }

  return {
    total,
    used,
    percent: used / total * 100,
  }
}

function gib(value: unknown) {
  const n = numeric(value)
  return n === null ? 'N/A' : (n / 2 ** 30).toFixed(2)
}

// The menu group a page belongs to ("Command Center", "Hardware"...), shown
// under the page title instead of repeating the product name.
function sectionOf(page: string) {
  const name = menuPageOf(page)
  return navigation.find(g => g.items.some(i => i.name === name))?.title ?? ''
}

function format(value: unknown, suffix = '') {
  const n = numeric(value)
  return n === null ? 'N/A' : `${Number.isInteger(n) ? n.toLocaleString() : n.toFixed(1)}${suffix}`
}

function Card({ children }: { children: ReactNode }) {
  return (
    <section className="rounded-xl border border-slate-800
      bg-[#101827] p-5">
      {children}
    </section>
  )
}

function Metric({
  label, value, detail, percent, icon, color,
}: {
  label: string
  value: string
  detail: string
  percent?: number
  icon: ReactNode
  color: string
}) {
  return (
    <Card>
      <div className="flex items-center justify-between
        text-sm text-slate-400">
        {label}
        <span style={{ color }}>{icon}</span>
      </div>
      <div className="mt-3 text-2xl font-semibold
        tracking-tight text-white sm:mt-4 sm:text-3xl">{value}</div>
      <div className="mt-2 text-xs text-slate-400">
        {detail}
      </div>
      {percent !== undefined && (
        <div className="mt-4 h-1.5 overflow-hidden
          rounded-full bg-slate-800">
          <div className="h-full rounded-full
            transition-all duration-500"
            style={{
              width: `${Math.max(0, Math.min(100, percent))}%`,
              background: color,
            }}
          />
        </div>
      )}
    </Card>
  )
}



const sourceNames: Record<string, string> = {
  smc: 'Apple SMC',
  memory: 'Unified Memory',
  storage: 'Storage',
  powermetrics: 'PowerMetrics',
  splash: 'Splash AI Engine',
}

function App() {
  const [page, setPageState] = useState('Hub')
  const setPage = useCallback((name: string) => setPageState(firstTabOf(name)), [])
  const [menuOpen, setMenuOpen] = useState(false)
  const layout = useLayout()
  useEffect(() => {
    const onNav = (e: Event) => {
      setPage((e as CustomEvent<string>).detail)
      setMenuOpen(false)
      window.scrollTo({ top: 0 })
    }
    window.addEventListener(NAV_EVENT, onNav)
    return () => window.removeEventListener(NAV_EVENT, onNav)
  }, [setPage])
  const [build, setBuild] = useState<{ version: string, mode: string } | null>(null)
  const [cores, setCores] = useState<number | null>(null)
  useEffect(() => {
    void call('/system').then(s => setCores(s.logical_cpus ?? null)).catch(() => undefined)
  }, [])
  useEffect(() => {
    fetch('/api/v1/health', { cache: 'no-store' }).then(r => r.ok ? r.json() : null)
      .then(h => { if (h) setBuild({ version: h.version, mode: h.mode }) }).catch(() => null)
  }, [])
  const [light, setLight] = useState(
    () => localStorage.getItem('local-ai-os-theme') === 'light'
  )

  const closeMenu = useCallback(() => setMenuOpen(false), [])
  function toggleTheme() {
    const next = !light
    setLight(next)
    localStorage.setItem('local-ai-os-theme', next ? 'light' : 'dark')
  }

  const [connected, setConnected] = useState(false)
  const [data, setData] = useState<Telemetry | null>(null)
  const [history, setHistory] = useState<Point[]>([])

  useEffect(() => {
    let stopped = false
    let socket: WebSocket | undefined
    let retry: ReturnType<typeof setTimeout>
    let lastSequence: number | null = null

    function connect() {
      if (stopped) return

      const protocol = location.protocol === 'https:'
        ? 'wss:' : 'ws:'

      socket = new WebSocket(
        `${protocol}//${location.host}/ws/telemetry`
      )

      // Proxies (DashX, nginx, Cloudflare) can drop a socket without closing it:
      // no frame for 20 s means it is dead, so close it and the code below reconnects.
      let watchdog: ReturnType<typeof setTimeout> | undefined
      const alive = () => { clearTimeout(watchdog); watchdog = setTimeout(() => socket?.close(), 20000) }
      alive()

      socket.onopen = () => {
        alive()
        setConnected(true)
        lastSequence = null
        setHistory([])
      }

      socket.onmessage = (event) => {
        alive()
        try {
          const next = JSON.parse(event.data) as Telemetry

          if (!next.system || !next.native) return

          setData(next)

          if (next.sequence === lastSequence) return
          lastSequence = next.sequence

          setHistory(previous => [
            ...previous.slice(-149),
            {
              time: new Date(
                next.system.timestamp
              ).toLocaleTimeString(),
              cpu: next.system.cpu.utilization_percent,
              memory: nativeMemory(next.native.memory).percent,
            },
          ])
        } catch {
          // Ignore malformed frames.
        }
      }

      socket.onerror = () => socket?.close()

      socket.onclose = () => {
        clearTimeout(watchdog)
        setConnected(false)
        if (!stopped) retry = setTimeout(connect, 3000)
      }
    }

    connect()

    return () => {
      stopped = true
      clearTimeout(retry)
      socket?.close()
    }
  }, [])

  const system = data?.system
  const native = data?.native ?? {}
  const ram = nativeMemory(connected ? native.memory : undefined)

  function source(name: string): Payload {
    const item = native[name]
    return connected && item?.status === 'available'
      && !item.stale ? object(item.data) : {}
  }

  const splash = source('splash')
  const metrics = object(splash.metrics)
  const models = object(splash.models)
  const model = Array.isArray(models.data)
    ? object(models.data[0]) : {}

  const modelName = typeof model.id === 'string'
    ? model.id.split('/').pop() : 'Unavailable'

  const available = connected
    ? Object.values(native).filter(
        item => item.status === 'available' && !item.stale
      ).length : 0

  const chartOptions = {
    animation: false,
    backgroundColor: 'transparent',
    tooltip: { trigger: 'axis' },
    legend: {
      top: 0,
      textStyle: { color: ink().text },
      data: ['CPU', 'Memory'],
    },
    grid: {
      left: 48, right: 18, top: 40, bottom: 28,
    },
    xAxis: {
      type: 'category',
      data: history.map(p => p.time),
      axisLabel: { color: ink().label },
      axisLine: { lineStyle: { color: ink().axis } },
    },
    yAxis: {
      type: 'value',
      min: 0,
      max: 100,
      axisLabel: {
        color: ink().label,
        formatter: '{value}%',
      },
      splitLine: {
        lineStyle: { color: ink().grid },
      },
    },
    series: [
      {
        name: 'CPU',
        type: 'line',
        data: history.map(p => p.cpu),
        showSymbol: false,
        smooth: false,
        lineStyle: { color: '#60a5fa', width: 2 },
        itemStyle: { color: '#60a5fa' },
        areaStyle: { color: 'rgba(96,165,250,0.08)' },
      },
      {
        name: 'Memory',
        type: 'line',
        data: history.map(p => p.memory),
        showSymbol: false,
        smooth: false,
        lineStyle: { color: '#2dd4bf', width: 2 },
        itemStyle: { color: '#2dd4bf' },
      },
    ],
  }

  function collectorList() {
    return (
      <Card>
        <h2 className="mb-4 font-semibold">
          Telemetry Sources
        </h2>
        {Object.entries(sourceNames).map(([key, label]) => {
          const item = native[key]
          const online = connected
            && item?.status === 'available' && !item.stale

          return (
            <div key={key} className="flex items-center
              justify-between border-b border-slate-800
              py-3 last:border-0">
              <div className="flex items-center gap-3">
                <span className={`h-2 w-2 rounded-full ${
                  online ? 'bg-emerald-400' : 'bg-amber-400'
                }`} />
                <div>
                  <div className="text-sm">{label}</div>
                  <div className="text-xs text-slate-500">
                    {item?.age_seconds != null
                      ? `${item.age_seconds.toFixed(2)}s at receipt`
                      : 'Waiting for data'}
                  </div>
                </div>
              </div>
              <span className={`text-xs ${
                online ? 'text-emerald-400' : 'text-amber-400'
              }`}>
                {online ? 'Online'
                  : connected ? item?.status ?? 'Starting'
                  : 'Disconnected'}
              </span>
            </div>
          )
        })}
      </Card>
    )
  }

  function engineCard() {
    return (
      <Card>
        <div className="flex items-center justify-between">
          <h2 className="font-semibold">AI Engine</h2>
          <BrainCircuit size={20} className="text-violet-400"/>
        </div>
        <div className="mt-5 break-all text-lg font-semibold">
          {modelName}
        </div>
        <div className="mt-1 text-xs text-slate-400">
          Splash Native Runtime
        </div>
        <div className="mt-6 grid grid-cols-2 gap-4">
          {[
            ['Context', numeric(model.context_length)
              ?.toLocaleString() ?? 'N/A'],
            ['Fixed memory', `${gib(metrics[
              'splash_memory_account_bytes{account="fixed",measure="current"}'
            ])} GiB`],
            ['KV cache', `${gib(metrics[
              'splash_memory_account_bytes{account="kv",measure="current"}'
            ])} GiB`],
            ['Completed requests', format(
              metrics.splash_requests_completed_total)],
            ['Active requests', format(
              metrics.splash_frontend_active)],
            ['Metal GPU', metrics.splash_metal_healthy === 1
              ? 'Healthy' : 'Unknown'],
          ].map(([label, value]) => (
            <div key={label} className="rounded-lg
              bg-slate-950/40 p-3">
              <div className="text-xs text-slate-400">
                {label}
              </div>
              <div className="mt-1 text-lg font-medium">
                {value}
              </div>
            </div>
          ))}
        </div>
      </Card>
    )
  }


  return (
    <div className={`min-h-screen lg:flex ${light ? "os-light" : ""}`}>
      <CommandPalette/>
      <UpdateNotice/>
      <SetupWizard/>
      <Sidebar
        page={menuPageOf(page)}
        onPage={setPage}
        connected={connected}
        light={light}
        onTheme={toggleTheme}
        mobileOpen={menuOpen}
        onClose={closeMenu}/>

      {/* phones and narrow windows: a slim bar with the menu button instead of the sidebar */}
      <div className="os-topbar sticky top-0 z-30 flex items-center gap-2 border-b px-3 py-2 lg:hidden"
        style={{ paddingTop: 'max(0.5rem, env(safe-area-inset-top))' }}>
        <button className="os-icon-button" aria-label="Open menu" title="Menu" onClick={() => setMenuOpen(true)}>
          <Menu size={18}/>
        </button>
        <BrandLogo size={28}/>
        <div className="min-w-0 flex-1 truncate text-sm font-semibold text-white">{menuPageOf(page)}</div>
        <span className={`h-2 w-2 shrink-0 rounded-full ${connected ? 'bg-emerald-400' : 'bg-amber-400'}`}
          title={connected ? 'Live connection' : 'Reconnecting'}/>
        <button className="os-icon-button" aria-label="Notifications" title="Notifications" onClick={() => setPage('Notifications')}>
          <Bell size={17}/>
        </button>
      </div>

      <main className="min-w-0 flex-1 px-3 pb-6 pt-4 sm:p-5 lg:p-8">
        {/* on a phone the top bar already shows the page name */}
        <header className="mb-7 hidden flex-wrap items-center justify-between gap-4 lg:flex">
          {page === 'Hub' ? <div/> : <div className="min-w-0">
            <h1 className="text-2xl font-semibold text-white">{menuPageOf(page)}</h1>
            {sectionOf(page) && <p className="mt-1 text-sm text-slate-400">{sectionOf(page)}</p>}
          </div>}
          <div className="hidden items-center gap-2 rounded-full lg:flex
            border border-slate-800 px-4 py-2 text-xs">
            <span className={`h-2 w-2 rounded-full ${
              connected ? 'bg-emerald-400' : 'bg-amber-400'
            }`}/>
            {connected ? 'Live connection' : 'Reconnecting'}
          </div>
        </header>

        <PageTabs page={page} onPage={setPage}/>

        {!connected && (
          <div className="mb-5 rounded-lg border
            border-amber-800 bg-amber-950/30 p-3
            text-sm text-amber-300">
            Backend disconnected. Previous readings may be stale.
          </div>
        )}

        {page === 'Overview' && (
          <>
            <CustomizePanel ctl={layout}/>
            <div className="space-y-5">
              {(() => {
                const parts: Record<WidgetId, ReactNode> = {
                  metrics: (
            <div className="grid grid-cols-2 gap-3 sm:gap-4
              xl:grid-cols-4">
              <Metric
                label="CPU Utilization"
                value={format(
                  system?.cpu.utilization_percent, '%'
                )}
                detail={cores ? `${cores} CPU cores` : 'CPU'}
                percent={system?.cpu.utilization_percent}
                icon={<Cpu size={20}/>}
                color="#60a5fa"
              />
              <Metric
                label="Unified Memory (Est.)"
                value={format(
                  ram.percent, '%'
                )}
                detail={`${gib(ram.used)}
                  / ${gib(ram.total)} GiB`}
                percent={ram.percent ?? undefined}
                icon={<MemoryStick size={20}/>}
                color="#2dd4bf"
              />
              <Metric
                label="Storage"
                value={format(
                  system?.storage.utilization_percent, '%'
                )}
                detail={`${gib(system?.storage.used_bytes)}
                  / ${gib(system?.storage.total_bytes)} GiB`}
                percent={system?.storage.utilization_percent}
                icon={<HardDrive size={20}/>}
                color="#a78bfa"
              />
              <Metric
                label="Telemetry Sources"
                value={`${available}/5`}
                detail="Fresh data sources"
                percent={available * 20}
                icon={<Activity size={20}/>}
                color="#34d399"
              />
            </div>

                  ),
                  chip: <ChipWidget smc={source('smc')} power={source('powermetrics')}/>,
                  agents: <AgentsWidget/>,
                  jobs: <JobsWidget/>,
                  costs: <CostsWidget/>,
                  alerts: <AlertsWidget/>,
                  activity: (
            <div>
              <Card>
                <div className="flex items-center justify-between">
                  <h2 className="font-semibold">
                    Live System Activity
                  </h2>
                  <span className="flex items-center gap-2
                    text-xs text-slate-400">
                    <Clock size={14}/> Last 150 samples
                  </span>
                </div>
                <ReactECharts option={chartOptions}
                  style={{ height: 280 }} />
              </Card>
            </div>

                  ),
                  engine: (
                    <div className="grid gap-5 xl:grid-cols-2">
                      {engineCard()}
                      {collectorList()}
                    </div>
                  ),
                }
                // small widgets sit side by side; wide ones take a full row
                const small: WidgetId[] = ['chip', 'agents', 'jobs', 'costs', 'alerts']
                const rows: ReactNode[] = []
                let run: WidgetId[] = []
                const flush = () => {
                  if (run.length) rows.push(
                    <div key={run.join('-')} className="grid gap-5 md:grid-cols-2 2xl:grid-cols-3">
                      {run.map(id => <div key={id}>{parts[id]}</div>)}
                    </div>)
                  run = []
                }
                for (const id of layout.visible) {
                  if (small.includes(id)) run.push(id)
                  else { flush(); rows.push(<div key={id}>{parts[id]}</div>) }
                }
                flush()
                return rows
              })()}
            </div>
          </>
        )}

        {page === 'Hardware' && <>
          <div className="mb-5 empty:hidden"><PowerSetup/></div>
          <HardwareDashboard
            smc={source('smc')}
            power={source('powermetrics')}/>
          <div className="mt-5 space-y-5"><HistoryPanel group="hardware"/><EnergyPanel/></div>
        </>}

        {page === 'Memory' &&
          <MemoryDashboard
            memory={source('memory')}
            ram={ram}
            splash={splash}/>}
        {page === 'Memory' && <div className="mt-5"><RamBreakdown/></div>}
        {page === 'Memory' && <div className="mt-5"><HistoryPanel group="memory"/></div>}

        {page === 'Storage' &&
          <StorageDashboard
            storage={source('storage')}
            system={connected ? system?.storage : undefined}/>}
        {page === 'Storage' && <div className="mt-5"><ModelStorage/></div>}
        {page === 'Storage' && <div className="mt-5"><HistoryPanel group="storage"/></div>}

        {page === 'AI Engine' && (Object.keys(splash).length > 0
          ? <EngineDashboard splash={splash}/> : <EngineOff/>)}
        {page === 'AI Engine' && <div className="mt-5"><EngineLive/></div>}
        {page === 'AI Engine' && <div className="mt-5"><HistoryPanel group="ai"/></div>}

        {page === 'Diagnostics' && <DiagnosticsPage/>}

        
        
        {workspacePages.includes(page) &&
          <WorkspacePage
            page={page}
            modelName={modelName ?? 'Unavailable'}
            metrics={metrics}/>}





        <footer className="mt-8 flex flex-wrap
          justify-between gap-2 text-xs text-slate-600">
          <span>Mac Local AI OS {build ? `${build.version} · ${build.mode === 'service' ? 'running in the background' : 'running from Terminal'}` : ''}</span>
          <span title="Hardware readings (power, temperatures, memory) refresh every few seconds">
            {system?.timestamp
              ? `Live data · updated ${new Date(system.timestamp).toLocaleTimeString()}`
              : 'Live data · waiting for the first reading'}
          </span>
        </footer>
      </main>
      <MacLive/>
    </div>
  )
}

export default App
