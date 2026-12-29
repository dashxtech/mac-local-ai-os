import { useEffect, useState } from 'react'
import { SESSION, authHeaders, ensureSession } from '../lib/session'
import {
  LockKeyhole, Unlock, Play, Square, RefreshCw,
  ShieldCheck, GitBranch, History, AlertTriangle,
} from 'lucide-react'
import { More } from '../components/More'

type Action = 'start' | 'stop' | 'restart' | 'switch' | 'verify'

type Operation = {
  id: string
  action: Action
  profile?: string | null
  status: string
  created_at: string
  started_at?: string
  finished_at?: string
  exit_code?: number
  error?: string
  log_tail?: string
  report?: {
    configured_profile?: string | null
    runtime_ready?: boolean
    rolled_back?: boolean
    previous_profile?: string | null
    advice?: string
  }
}

type OperationState = {
  busy: boolean
  operations: Operation[]
}

type Props = {
  profiles: {
    id: string
    configured: boolean
  }[]
  ready: boolean
  reachable: boolean
  activeRequests?: number
  managerLocked: boolean
  onRefresh: () => void
}

const endpoint = '/api/v1/models/operations'

async function request(
  token: string,
  options: RequestInit = {},
) {
  const response = await fetch(endpoint, {
    ...options,
    cache: 'no-store',
    headers: {
      ...authHeaders(token),
      'Content-Type': 'application/json',
    },
  })

  const result = await response.json()

  if (!response.ok) {
    throw new Error(
      typeof result.detail === 'string'
        ? result.detail : `HTTP ${response.status}`,
    )
  }

  return result
}

function statusColor(status: string) {
  if (status === 'completed') return 'text-emerald-400'
  if (status === 'failed') return 'text-red-400'
  if (status === 'recovery_required' ||
      status === 'interrupted') return 'text-red-400'
  if (status === 'running' ||
      status === 'queued') return 'text-amber-400'
  return 'text-slate-400'
}

function duration(operation: Operation) {
  if (!operation.started_at) return '--'

  const start = Date.parse(operation.started_at)
  const end = operation.finished_at
    ? Date.parse(operation.finished_at) : Date.now()

  if (!Number.isFinite(start) ||
      !Number.isFinite(end)) return '--'

  const seconds = Math.max(0, Math.floor((end - start) / 1000))

  return `${Math.floor(seconds / 60)}m ${seconds % 60}s`
}

export function ModelControls({
  profiles,
  ready,
  reachable,
  activeRequests,
  managerLocked,
  onRefresh,
}: Props) {
  const [credential, setCredential] = useState('')
  const [token, setToken] = useState('')
  const [state, setState] = useState<OperationState | null>(null)
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const [selection, setSelection] = useState<{
    action: Action
    profile?: string
  } | null>(null)

  async function unlock() {
    if (!credential.trim() || pending) return

    setPending(true)
    setError('')

    try {
      const result = await request(credential.trim())
      setState(result)
      setToken(credential.trim())
      setCredential('')
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Access denied')
    } finally {
      setPending(false)
    }
  }

  useEffect(() => {
    let cancelled = false
    void (async () => {
      if (!(await ensureSession())) return
      try {
        const result = await request(SESSION)
        if (cancelled) return
        setState(result)
        setToken(SESSION)
      } catch {
        // Fall back to the manual key form.
      }
    })()
    return () => { cancelled = true }
  }, [])

  function lock() {
    setToken('')
    setCredential('')
    setState(null)
    setSelection(null)
    setError('')
  }

  useEffect(() => {
    if (!token) return

    let stopped = false
    let timer: ReturnType<typeof setTimeout>

    async function poll() {
      try {
        const result = await request(token)

        if (!stopped) {
          setState(result)
          setError('')
        }
      } catch (e) {
        if (!stopped) {
          setState(null)
          setError(e instanceof Error ? e.message : 'API unavailable')
        }
      } finally {
        if (!stopped) timer = setTimeout(poll, 2000)
      }
    }

    void poll()

    return () => {
      stopped = true
      clearTimeout(timer)
    }
  }, [token])

  async function execute() {
    if (!selection || !token || pending || !state || state.busy) return

    setPending(true)
    setError('')

    try {
      const operation = await request(token, {
        method: 'POST',
        body: JSON.stringify({
          ...selection,
          confirm: true,
        }),
      })

      setState(previous => ({
        busy: true,
        operations: [
          operation,
          ...(previous?.operations ?? []).filter(
            item => item.id !== operation.id
          ),
        ],
      }))

      setSelection(null)
      onRefresh()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Operation rejected')
    } finally {
      setPending(false)
    }
  }

  const busy = pending || state?.busy === true || managerLocked
  const disabled = !token || !state || busy
  const disruptiveAllowed = reachable && activeRequests === 0

  return <section className="os-panel p-5 space-y-5">
    <div className="flex flex-wrap items-center gap-3">
      <div className="os-feature-icon-small">
        <ShieldCheck size={21}/>
      </div>
      <div className="flex-1">
        <h3 className="font-semibold">Administrative controls</h3>
        <p className="mt-1 text-xs text-slate-400">
          Protected local model management
        </p>
      </div>
      {token === SESSION
        ? <span className="os-status">Signed in</span>
        : token
        ? <button className="os-action" onClick={lock}>
            <LockKeyhole size={15}/> Lock
          </button>
        : <span className="os-status">Locked</span>}
    </div>

    {!token && <form
      className="flex flex-wrap gap-3"
      onSubmit={event => {
        event.preventDefault()
        void unlock()
      }}>
      <input
        className="os-field min-w-[200px] flex-1"
        type="password"
        autoComplete="off"
        placeholder="Administrator token"
        aria-label="Administrator token"
        value={credential}
        onChange={event => setCredential(event.target.value)}
      />
      <button
        className="os-action"
        disabled={!credential.trim() || pending}
        type="submit">
        <Unlock size={15}/> Unlock
      </button>
    </form>}

    {error && <div className="flex items-center gap-2
      rounded-lg border border-amber-900 p-3
      text-sm text-amber-400">
      <AlertTriangle size={16}/>{error}
    </div>}

    {token && token !== SESSION && <div className="text-xs text-emerald-400">
      Administrator session unlocked
    </div>}

    <div className="flex flex-wrap gap-2">
      <button className="os-action"
        disabled={disabled || ready}
        onClick={() => setSelection({action: 'start'})}>
        <Play size={15}/> Start
      </button>

      <button className="os-action"
        disabled={disabled || !disruptiveAllowed}
        onClick={() => setSelection({action: 'stop'})}>
        <Square size={15}/> Stop
      </button>

      <button className="os-action"
        disabled={disabled || !disruptiveAllowed}
        onClick={() => setSelection({action: 'restart'})}>
        <RefreshCw size={15}/> Restart
      </button>

      <button className="os-action"
        disabled={disabled || !ready}
        onClick={() => setSelection({action: 'verify'})}>
        <ShieldCheck size={15}/> Verify revision
      </button>
    </div>

    <div className="border-t border-slate-800 pt-4">
      <h4 className="mb-3 text-sm font-medium">
        Switch model profile
      </h4>

      <div className="flex flex-wrap gap-2">
        {profiles.map(profile =>
          <button
            key={profile.id}
            className="os-action"
            disabled={
              disabled ||
              profile.configured ||
              !disruptiveAllowed
            }
            onClick={() => setSelection({
              action: 'switch',
              profile: profile.id,
            })}>
            <GitBranch size={15}/>
            {profile.id.toUpperCase()}
            {profile.configured ? ' (configured)' : ''}
          </button>
        )}
      </div>
    </div>

    {selection && <div className="rounded-lg
      border border-amber-800 p-4 space-y-3">
      <div className="flex items-center gap-2 text-amber-400">
        <AlertTriangle size={18}/>
        <span className="font-medium">Confirm operation</span>
      </div>

      <p className="text-sm">
        Execute {selection.action}
        {selection.profile ? ` ${selection.profile.toUpperCase()}` : ''}?
      </p>

      {selection.action !== 'verify' &&
        <p className="text-xs text-slate-400">
          This operation may interrupt inference.
          Ensure no other clients are submitting requests.
        </p>}

      <div className="flex gap-2">
        <button className="os-action"
          disabled={disabled}
          onClick={() => void execute()}>
          Confirm
        </button>
        <button className="os-action"
          disabled={pending}
          onClick={() => setSelection(null)}>
          Cancel
        </button>
      </div>
    </div>}

    {busy && <div className="flex items-center gap-2
      text-sm text-amber-400">
      <RefreshCw size={16} className="animate-spin"/>
      Manager operation in progress
    </div>}

    <div className="border-t border-slate-800 pt-4">
      <div className="mb-4 flex items-center gap-2">
        <History size={18} className="text-indigo-400"/>
        <h4 className="font-medium">Operation history</h4>
      </div>

      {!token
        ? <p className="text-sm text-slate-500">
            Unlock to view operation history.
          </p>
        : !state
        ? <p className="text-sm text-slate-500">
            Waiting for operation status.
          </p>
        : state.operations.length === 0
        ? <p className="text-sm text-slate-500">
            No operations recorded.
          </p>
        : <div className="overflow-x-auto">
            <table className="os-table">
              <thead>
                <tr>
                  <th>Action</th>
                  <th>Profile</th>
                  <th>Status</th>
                  <th>Duration</th>
                  <th>Created</th>
                </tr>
              </thead>
              <tbody>
                <More as="tr" items={state.operations}>{operation =>
                  <tr key={operation.id}
                    className="border-b border-slate-800">
                    <td className="p-3">{operation.action}</td>
                    <td className="p-3">
                      {operation.profile?.toUpperCase() ?? '--'}
                    </td>
                    <td className={'p-3 ' + statusColor(operation.status)}>
                      {operation.status.replaceAll('_', ' ')}
                    </td>
                    <td className="p-3">{duration(operation)}</td>
                    <td className="p-3 whitespace-nowrap">
                      {new Date(operation.created_at).toLocaleString()}
                      {operation.report && <details className="mt-2 max-w-md whitespace-normal text-xs">
                        <summary className="cursor-pointer text-amber-400">
                          Failure report{operation.report.rolled_back ? ' · rolled back' : ''}
                        </summary>
                        <p className="mt-2">{operation.report.advice}</p>
                        {operation.report.previous_profile && !operation.report.runtime_ready &&
                          <button className="os-action mt-2"
                            disabled={!token || busy}
                            onClick={() => setSelection({
                              action: 'switch',
                              profile: operation.report!.previous_profile!,
                            })}>
                            Switch back to {operation.report.previous_profile}
                          </button>}
                        {operation.log_tail && <pre className="mt-2 max-h-48 overflow-auto rounded bg-black/40 p-2 text-[11px]">
                          {operation.log_tail}
                        </pre>}
                      </details>}
                    </td>
                  </tr>}</More>
              </tbody>
            </table>
          </div>}
    </div>

    <p className="text-xs leading-relaxed text-slate-500">
      Signed in automatically on this Mac. Leaving this page does not
      cancel an accepted backend operation.
    </p>
  </section>
}
