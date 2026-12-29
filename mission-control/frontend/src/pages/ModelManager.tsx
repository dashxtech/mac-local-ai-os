import { ModelControls } from './ModelControls'
import { ensureSession } from '../lib/session'
import { ModelHub } from './ModelHub'
import { LocalEngines } from '../components/LocalEngines'
import { useEffect, useState } from 'react'
import {
  BrainCircuit, GitBranch, RefreshCw,
  Download,
  Activity, LockKeyhole, AlertTriangle,
} from 'lucide-react'
import { More } from '../components/More'

type Profile = {
  id: string
  configured: boolean
  settings: Record<string, string>
}

type ModelStatus = {
  inventory: {
    manager_available: boolean
    configured_profile: string | null
    profile_count: number
    profiles: Profile[]
    operation_locked: boolean
    management_enabled: boolean
    inventory_errors: {
      profile: string
      error: string
    }[]
  }
  runtime: {
    reachable: boolean
    ready: boolean | null
    model?: string
    pid?: number
    context_tokens?: number
    memory_bytes?: number
    kv_bytes?: number
    memory_pressure?: string
    thermal_state?: string
    metal_healthy?: boolean
    active_requests?: number
    completed_requests?: number
    failed_requests?: number
    error?: string
  }
}

function gib(value?: number) {
  return typeof value === 'number'
    ? `${(value / 2 ** 30).toFixed(2)} GiB`
    : 'N/A'
}

function count(value?: number) {
  return typeof value === 'number'
    ? value.toLocaleString() : 'N/A'
}

const labels: Record<string, string> = {
  model: 'Model repository',
  revision: 'Configured revision',
  'draft-model': 'Draft model',
  'draft-revision': 'Draft revision',
  'max-context': 'Maximum context',
  'max-concurrent-requests': 'Concurrent requests',
  'kv-format': 'KV cache format',
  weights: 'Model weights',
  activations: 'Activations',
  'default-reasoning-effort': 'Reasoning effort',
  'max-cache-disk': 'Disk cache limit',
  'idle-release': 'Idle release',
  'ple-memory': 'PLE memory',
  'expert-memory': 'Expert memory',
  'verify-rows': 'Verify rows',
}

export function ModelManager() {
  const [data, setData] = useState<ModelStatus | null>(null)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [updated, setUpdated] = useState<number | null>(null)

  useEffect(() => {
    let stopped = false
    let timer: ReturnType<typeof setTimeout>
    let controller: AbortController | undefined

    async function poll() {
      controller = new AbortController()
      const timeout = setTimeout(
        () => controller?.abort(), 10000
      )

      try {
        await ensureSession()
        const response = await fetch('/api/v1/models/status', {
          signal: controller.signal,
          cache: 'no-store',
        })

        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`)
        }

        const result: ModelStatus = await response.json()

        if (!result.inventory ||
            !Array.isArray(result.inventory.profiles) ||
            !result.runtime) {
          throw new Error('Invalid API response')
        }

        if (!stopped) {
          setData(result)
          setUpdated(Date.now())
          setError('')
        }
      } catch {
        if (!stopped) {
          setData(null)
          setError('')
        }
      } finally {
        clearTimeout(timeout)
        if (!stopped) timer = setTimeout(poll, 5000)
      }
    }

    void poll()

    return () => {
      stopped = true
      clearTimeout(timer)
      controller?.abort()
    }
  }, [refresh])

  const inventory = data?.inventory
  const runtime = data?.runtime
  const ready = runtime?.reachable && runtime.ready === true
  // Splash parts only on Macs that have Splash (profiles or a running server).
  const splashPresent = !!data && (runtime?.reachable === true || (inventory?.profile_count ?? 0) > 0)

  // Start, stop and profiles need the ai-model manager; the Splash app controls its own models.
  const managed = inventory?.manager_available === true

  const stats = [
    ['Runtime memory', gib(runtime?.memory_bytes)],
    ['KV cache', gib(runtime?.kv_bytes)],
    ['Context tokens', count(runtime?.context_tokens)],
    ['Configured profiles', count(inventory?.profile_count)],
  ]

  const status = [
    ['Process ID', count(runtime?.pid)],
    ['Metal GPU', runtime?.metal_healthy === true
      ? 'Healthy' : runtime?.metal_healthy === false
      ? 'Unhealthy' : 'N/A'],
    ['Memory pressure', runtime?.memory_pressure ?? 'N/A'],
    ['Thermal state', runtime?.thermal_state ?? 'N/A'],
    ['Active requests', count(runtime?.active_requests)],
    ['Completed requests', count(runtime?.completed_requests)],
    ['Failed requests', count(runtime?.failed_requests)],
    ['Manager lock', inventory
      ? inventory.operation_locked ? 'Locked' : 'Available'
      : 'N/A'],
  ]

  return <div className="space-y-5">
    <div className="flex flex-wrap items-center
      justify-between gap-4">
      <div>
        <h2 className="text-xl font-semibold">
          Model Management
        </h2>
        <p className="mt-1 text-sm text-slate-400">
          Local models, revisions and runtime configuration.
        </p>
      </div>
      <div className="flex flex-wrap gap-2">
        <button className="os-action"
          onClick={() => setRefresh(x => x + 1)}>
          <RefreshCw size={16}/> Refresh
        </button>
        <button className="os-action"
          onClick={() => document.getElementById('model-hub')
            ?.scrollIntoView({ behavior: 'smooth' })}>
          <Download size={16}/> Download model
        </button>
      </div>
    </div>

    {error && <div className="os-panel flex items-center
      gap-3 p-4 text-amber-400">
      <AlertTriangle size={18}/>{error}
    </div>}

    <LocalEngines splashPresent={splashPresent}/>

    {splashPresent && <>
    {managed ? <ModelControls
      profiles={inventory?.profiles ?? []}
      ready={ready === true}
      reachable={runtime?.reachable === true}
      activeRequests={runtime?.active_requests}
      managerLocked={inventory?.operation_locked ?? true}
      onRefresh={() => setRefresh(x => x + 1)}
    /> : <p className="text-xs text-slate-400">Start, stop and change models in the Splash app. This page follows by itself.</p>}

    <section className="os-panel p-6">
      <div className="flex flex-wrap items-center gap-4">
        <div className="os-feature-icon">
          <BrainCircuit size={30}/>
        </div>
        <div className="min-w-0 flex-1">
          <div className="text-xs uppercase tracking-widest
            text-indigo-400">
            Splash Native Runtime
          </div>
          <h3 className="mt-2 break-all text-xl font-semibold">
            {runtime?.model ?? 'Runtime unavailable'}
          </h3>
          {managed && <p className="mt-2 text-sm text-slate-400">
            Configured profile:
            {' '}{inventory?.configured_profile?.toUpperCase()
              ?? 'Unknown'}
          </p>}
        </div>
        <span className={ready
          ? 'text-emerald-400' : 'text-amber-400'}>
          {ready ? 'Ready' : runtime?.reachable
            ? 'Not ready' : 'Unavailable'}
        </span>
      </div>


    </section>

    <div className="grid grid-cols-2 gap-4 xl:grid-cols-4">
      {stats.map(([label, value]) =>
        <section key={label} className="os-panel p-5">
          <div className="text-xs text-slate-400">{label}</div>
          <div className="mt-3 text-2xl font-semibold">
            {value}
          </div>
        </section>)}
    </div>

    {(inventory?.profile_count ?? 0) > 0 && <div className="flex items-center justify-between">
      <h3 className="font-semibold">Configured model profiles</h3>
      <span className="text-xs text-slate-400">
        {inventory?.profile_count ?? '--'} profiles
      </span>
    </div>}

    <div className="grid gap-5 xl:grid-cols-2">
      <More first={6} items={inventory?.profiles ?? []}>{profile =>
        <section key={profile.id} className="os-panel p-5">
          <div className="flex items-center gap-3">
            <div className="os-feature-icon-small">
              <GitBranch size={21}/>
            </div>
            <div className="min-w-0 flex-1">
              <h3 className="font-semibold">
                Profile {profile.id.toUpperCase()}
              </h3>
              <p className="mt-1 break-all text-xs text-slate-400">
                {profile.settings.model ?? 'Unknown model'}
              </p>
            </div>
            <span className={profile.configured
              ? 'text-xs text-emerald-400'
              : 'text-xs text-slate-400'}>
              {profile.configured ? 'Configured' : 'Alternative'}
            </span>
          </div>

          <div className="my-5 space-y-3 text-sm">
            {['revision', 'draft-model', 'max-context',
              'kv-format', 'default-reasoning-effort'].map(key =>
              <div key={key} className="border-b
                border-slate-800 pb-3">
                <div className="text-xs text-slate-400">
                  {labels[key]}
                </div>
                <div className="mt-1 break-all">
                  {profile.settings[key] ?? 'N/A'}
                </div>
              </div>)}
          </div>

          <details className="mb-4">
            <summary className="cursor-pointer text-sm
              text-indigo-400">
              Full profile configuration
            </summary>
            <div className="mt-4 space-y-3">
              {Object.entries(profile.settings).map(([key, value]) =>
                <div key={key} className="border-b
                  border-slate-800 pb-2">
                  <div className="text-xs text-slate-400">
                    {labels[key] ?? key}
                  </div>
                  <div className="mt-1 break-all text-sm">
                    {value}
                  </div>
                </div>)}
            </div>
          </details>


        </section>}</More>
    </div>

    </>}

    <ModelHub onChanged={() => setRefresh(x => x + 1)}/>

    {inventory?.inventory_errors.map(item =>
      <div key={item.profile}
        className="os-panel p-4 text-amber-400">
        {item.profile}: {item.error}
      </div>)}

    {splashPresent && <section className="os-panel p-5">
      <div className="mb-4 flex items-center gap-2">
        <Activity size={19} className="text-indigo-400"/>
        <h3 className="font-semibold">Live runtime status</h3>
      </div>
      <div className="grid gap-x-8 xl:grid-cols-2">
        {status.map(([label, value]) =>
          <div key={label} className="flex justify-between
            gap-3 border-b border-slate-800 py-3 text-sm">
            <span className="text-slate-400">{label}</span>
            <span>{value}</span>
          </div>)}
      </div>
    </section>}

    {splashPresent && managed && <section className="os-panel flex items-start gap-3 p-4">
      <LockKeyhole size={19}
        className="shrink-0 text-indigo-400"/>
      <div>
        <div className="text-sm font-medium">
          Protected management mode
        </div>
        <p className="mt-1 text-xs text-slate-400">
          Profile inventory is live. Administrative operations require
          authorization through the protected controls above.
        </p>
        <p className="mt-2 text-xs text-slate-500">
          Last successful update:
          {' '}{updated ? new Date(updated).toLocaleTimeString()
            : 'Waiting for data'}
        </p>
      </div>
    </section>}
  </div>
}
