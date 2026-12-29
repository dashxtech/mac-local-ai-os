// Local network part of Settings > Network access.
import { useCallback, useEffect, useState } from 'react'
import { Download, RefreshCw, Save, Wifi } from 'lucide-react'
import { call, useError } from '../lib/api'
import { ErrorLine } from './ui'

type Lan = {
  enabled: boolean, port: number, hosts: string[], certificate: boolean,
  detected_hosts: string[], users: number,
  admins: number, listening: number | null, frontend_built: boolean,
  listen_error?: string | null, live_apply?: boolean,
}

/** Address, port and certificate of the local network listener (shown while it is on). */
export function LanDetails({ onChange }: { onChange: () => void }) {
  const [lan, setLan] = useState<Lan | null>(null)
  const [hosts, setHosts] = useState('')
  const [saved, setSaved] = useState('')
  const { error, run } = useError()

  const load = useCallback(() => run(async () => {
    const l = await call('/security/lan')
    setLan(l)
    setHosts((l.hosts.length ? l.hosts : l.detected_hosts).join(', '))
  }), [run])

  useEffect(() => { void load() }, [load])

  function save() {
    if (!lan) return
    void run(async () => {
      const r = await call('/security/lan', { method: 'PUT', body: JSON.stringify({
        enabled: true, port: lan.port, hosts: hosts.split(',').map(h => h.trim()).filter(Boolean),
      }) })
      setSaved(!lan.live_apply ? 'Saved. Restart the backend (scripts/run-backend.sh) to apply.'
        : r.listen_error ? '' : `Saved, listening on port ${r.listening}.`)
      await load(); onChange()
    })
  }

  function renew() {
    void run(async () => {
      await call('/security/lan/certificate', { method: 'POST' })
      setSaved(lan?.live_apply ? 'New certificate created and in use.' : 'New certificate created. Restart the backend to apply.')
      await load(); onChange()
    })
  }

  if (!lan) return <ErrorLine error={error}/>

  const url = `https://${(lan.hosts[0] ?? lan.detected_hosts[0] ?? 'this-mac.local')}:${lan.port}`

  return <div className="mt-4 rounded-xl border border-slate-800 p-4 text-sm">
    <h3 className="mb-1 flex items-center gap-2 font-semibold"><Wifi size={16} className="text-emerald-300"/> In your local network</h3>
    <p className="mb-3 text-xs text-slate-400">
      Open <span className="select-all font-mono text-slate-200">{url}</span> on the other device (https, not http) and sign in with a user from
      Security &gt; Users and roles. The browser warns about the certificate until you install the CA certificate on that device.
    </p>
    <ErrorLine error={error}/>
    <div className="mb-3 grid gap-2 md:grid-cols-[2fr_1fr]">
      <label className="grid gap-1 text-xs">Host names / IPs of this Mac
        <input className="os-field" value={hosts} onChange={e => setHosts(e.target.value)}/></label>
      <label className="grid gap-1 text-xs">Port
        <input className="os-field" type="number" value={lan.port}
          onChange={e => setLan({ ...lan, port: Number(e.target.value) })}/></label>
    </div>
    <div className="flex flex-wrap items-center gap-2">
      <button className="os-action" onClick={save}><Save size={14}/> Save address/port</button>
      {lan.certificate && <>
        <button className="os-action" onClick={renew}><RefreshCw size={14}/> Renew certificate</button>
        <a className="os-action" href="/api/v1/security/lan/ca.crt"><Download size={14}/> CA certificate</a>
      </>}
      <span className="text-xs text-slate-400">
        Status: {lan.listening ? `listening on port ${lan.listening}` : lan.enabled ? 'on, not listening yet' : 'off'}
        {lan.certificate ? ', certificate ready' : ''}
      </span>
    </div>
    {saved && <div className="mt-2 text-xs text-emerald-400">{saved}</div>}
    <ul className="mt-3 space-y-1 text-xs">
      {lan.listen_error && <li className="text-red-400">{lan.listen_error}</li>}
      {lan.enabled && !lan.listening && !lan.live_apply && <li className="text-amber-300">
        This backend was not started with scripts/run-backend.sh, so LAN changes apply only after a restart.</li>}
      {!lan.frontend_built && <li className="text-amber-300">
        The UI is not built yet, so {url} would show only the API. Build it once:
        <span className="font-mono"> cd mission-control/frontend && npm run build</span></li>}
      {!lan.listening && <li className="text-slate-400">If macOS asks whether Python may accept incoming connections, click Allow.</li>}
    </ul>
  </div>
}
