// Where notifications go besides this app: your own Slack channel (through a
// Slack app from Marketplace > Apps) and/or your own email address (SMTP).
import { useEffect, useState } from 'react'
import { Hash, Mail, Send } from 'lucide-react'
import { call, useError } from '../lib/api'
import { ErrorLine, Pill, Segmented, Toggle } from './ui'
import { openMarketplaceTab } from '../lib/nav'

type Status = { ok: boolean, at: string, error: string | null } | null
export type NotifySettings = {
  macos: boolean, approvals: boolean, slack_app: string, min_level: 'info' | 'warning' | 'error',
  email: { enabled: boolean, host: string, port: number, security: 'starttls' | 'ssl' | 'none', user: string, sender: string, to: string, has_password: boolean },
  status: { slack: Status, email: Status },
}

function StatusLine({ s }: { s: Status }) {
  if (!s) return null
  return s.ok ? <Pill tone="ok">last send OK</Pill> : <Pill tone="bad" title={s.error ?? ''}>last send failed: {s.error}</Pill>
}

export function NotifyChannels({ settings, onSaved }: { settings: NotifySettings, onSaved: (s: NotifySettings) => void }) {
  const [slackApps, setSlackApps] = useState<{ id: string, name: string }[]>([])
  const [email, setEmail] = useState({ ...settings.email, password: '' })
  const [testing, setTesting] = useState('')
  const { error, run } = useError()
  useEffect(() => {
    void call('/integrations').then(d => setSlackApps((d.apps ?? []).filter((a: { type: string }) => a.type === 'slack'))).catch(() => {})
  }, [])
  const put = (body: object) => run(async () => {
    onSaved(await call('/notifications/settings', { method: 'PUT', body: JSON.stringify({ macos: settings.macos, approvals: settings.approvals, ...body }) }))
  })
  const saveEmail = (enabled: boolean) => {
    const { has_password: _hp, password, ...rest } = email
    void _hp
    void put({ email: { ...rest, enabled, ...(password ? { password } : {}) } })
    setEmail(e => ({ ...e, password: '', enabled }))
  }
  const test = (channel: 'slack' | 'email') => run(async () => {
    setTesting(channel)
    try {
      const r = await call('/notifications/test', { method: 'POST', body: JSON.stringify({ channel }) })
      onSaved({ ...settings, status: { ...settings.status, [channel]: r } })
    } finally { setTesting('') }
  })
  return <div className="mb-4 space-y-3 rounded-xl border border-slate-700/70 bg-slate-950/30 p-4 text-xs">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div>
        <div className="font-medium text-slate-200">Also send notifications to you</div>
        <div className="text-slate-500">Only this app's own alerts, approvals and workflow results, to your own channel or inbox. Agents can never use these.</div>
      </div>
      <label className="flex items-center gap-2 text-slate-400">From level
        <Segmented value={settings.min_level} onChange={v => void put({ min_level: v })}
          options={[{ value: 'info', label: 'Everything' }, { value: 'warning', label: 'Warnings' }, { value: 'error', label: 'Errors only' }]}/></label>
    </div>
    <div className="grid items-start gap-3 lg:grid-cols-2">
      <div className="space-y-2 rounded-lg border border-slate-800 p-3">
        <div className="flex items-center gap-2 font-medium"><Hash size={14} className="text-fuchsia-300"/> Slack <StatusLine s={settings.status.slack}/></div>
        {slackApps.length === 0
          ? <div className="text-slate-500">Connect a Slack channel in <button className="text-indigo-300 hover:underline" onClick={() => openMarketplaceTab('apps')}>Marketplace › Apps</button> first.</div>
          : <div className="flex flex-wrap items-center gap-2">
            <select className="os-field w-auto" value={settings.slack_app} onChange={e => void put({ slack_app: e.target.value })}>
              <option value="">Off</option>
              {slackApps.map(a => <option key={a.id} value={a.id}>{a.name}</option>)}
            </select>
            <button className="os-action" disabled={!settings.slack_app || testing === 'slack'} onClick={() => void test('slack')}><Send size={13}/> Send a test</button>
          </div>}
      </div>
      <div className="space-y-2 rounded-lg border border-slate-800 p-3">
        <div className="flex items-center gap-2 font-medium"><Mail size={14} className="text-sky-300"/> Email
          <Toggle on={settings.email.enabled} onChange={v => saveEmail(v)} label="Email notifications"/> <StatusLine s={settings.status.email}/></div>
        <div className="grid gap-2 sm:grid-cols-2">
          <input className="os-field" placeholder="Send to (your address)" value={email.to} onChange={e => setEmail({ ...email, to: e.target.value })}/>
          <input className="os-field" placeholder="Mail server, e.g. smtp.gmail.com" value={email.host} onChange={e => setEmail({ ...email, host: e.target.value })}/>
          <div className="flex gap-2">
            <input className="os-field w-20" type="number" value={email.port} onChange={e => setEmail({ ...email, port: Number(e.target.value) || 587 })}/>
            <select className="os-field flex-1" value={email.security} onChange={e => setEmail({ ...email, security: e.target.value as 'starttls' | 'ssl' | 'none' })}>
              <option value="starttls">STARTTLS</option><option value="ssl">SSL</option><option value="none">No encryption</option></select>
          </div>
          <input className="os-field" placeholder="Sign-in name (usually your address)" value={email.user} onChange={e => setEmail({ ...email, user: e.target.value })}/>
          <input className="os-field" type="password" autoComplete="off" placeholder={settings.email.has_password ? 'Password saved in the API Vault' : 'App password (saved in the API Vault)'}
            value={email.password} onChange={e => setEmail({ ...email, password: e.target.value })}/>
          <input className="os-field" placeholder="From (optional)" value={email.sender} onChange={e => setEmail({ ...email, sender: e.target.value })}/>
        </div>
        <div className="flex gap-2">
          <button className="os-action" onClick={() => saveEmail(email.enabled)}>Save</button>
          <button className="os-action" disabled={!settings.email.host || testing === 'email'} onClick={() => void test('email')}><Send size={13}/> Send a test</button>
        </div>
      </div>
    </div>
    <ErrorLine error={error}/>
  </div>
}
