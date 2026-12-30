// Settings > Network access: one choice for DashX (or Tailscale) and the local network.
import { useState } from 'react'
import { CheckCircle2, Copy, ExternalLink, Globe, Loader2, Lock, Network, ShieldCheck, Wifi } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { BrandLogo } from './BrandLogo'
import { LanDetails } from './LanDetails'
import { ErrorLine, Pill, Section } from './ui'

type Mode = 'dashx' | 'tailscale' | 'lan'
type Remote = {
  choice: Choice, nodes: number, mode: Mode, region: 'eu' | 'us', app_url: string, hosts: string[],
  dashx: { installed: boolean, running: boolean, connected: boolean | null, version: string | null, server: string | null, hostname: string | null, since: string | null, connect_app: boolean },
  tailscale: { installed: boolean, running: boolean, name: string | null },
  lan: { enabled: boolean, port: number, hosts: string[], listening: number | null, error: string | null },
  local_only: boolean, admins: number, local_port: number, always_login: boolean, connector_ips: string[], connector_only: boolean,
  password_on_mac: { on: boolean, wanted: boolean, reason: string },
  seen: { host: string | null, at: string | null, blocked: number, untrusted_proxy: string | null },
  usage: Usage | null,
}

type Usage = { used: number, limit: number, resets: string, at: string | null, share: number, warn: boolean, over: boolean }

/** Bytes as the DashX plan counts them: 2254857830 -> "2.1 GB", 5368709120 -> "5 GB". */
function size(bytes: number) {
  const units = ['bytes', 'KB', 'MB', 'GB', 'TB']
  let n = bytes, i = 0
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++ }
  const text = i === 0 ? String(n) : n >= 100 || Number.isInteger(n) ? String(Math.round(n)) : n.toFixed(1).replace(/\.0$/, '')
  return `${text} ${units[i]}`
}

function UsageMeter({ u }: { u: Usage }) {
  const resets = new Date(u.resets).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
  const pct = Math.min(100, Math.round(u.share * 100))
  const bar = u.over ? 'bg-rose-500' : u.warn ? 'bg-amber-400' : 'bg-indigo-500'
  return <div className="mt-4 rounded-xl border border-slate-800 p-3" title={u.at ? `Last reported by DashX at ${new Date(u.at).toLocaleString()}` : undefined}>
    <div className="flex flex-wrap items-baseline justify-between gap-2 text-xs">
      <span className="font-medium text-slate-200">DashX free plan traffic</span>
      <span className="text-slate-400">{size(u.used)} of {size(u.limit)} used this month · resets {resets}</span>
    </div>
    <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-slate-800"><div className={`h-full ${bar}`} style={{ width: `${pct}%` }}/></div>
    {u.over ? <p className="mt-2 text-xs text-rose-300">The monthly limit is used up. Remote access through DashX is paused until {resets}, or upgrade on dashxtech.com.</p>
      : u.warn && <p className="mt-2 text-xs text-amber-300">{pct}% of this month's free traffic is used. Remote access pauses at the limit until {resets}.</p>}
  </div>
}

type Choice = 'both' | 'tunnel' | 'lan' | 'none'

function choices(t: string): { id: Choice, title: string, icon: React.ReactNode, text: string, badge?: string }[] {
  const logo = t === 'DashX' ? <BrandLogo size={20}/> : <Network size={18} className="text-sky-300"/>
  return [
    { id: 'both', title: `${t} + local network`, badge: 'Most flexible', icon: <>{logo}<Wifi size={18} className="text-emerald-300"/></>,
      text: `From anywhere through ${t}, and directly from phones and computers in your network.` },
    { id: 'tunnel', title: `${t} only`, icon: logo,
      text: `From anywhere, but always through ${t}. Other devices in your network are refused.` },
    { id: 'lan', title: 'Local network only', icon: <Wifi size={18} className="text-emerald-300"/>,
      text: 'Only devices at home or in the office. Nothing from the internet.' },
    { id: 'none', title: 'This Mac only', icon: <Lock size={18} className="text-slate-300"/>,
      text: 'No other device can open the app.' },
  ]
}

function Copyable({ text }: { text: string }) {
  const [done, setDone] = useState(false)
  return <div className="mt-1 flex items-center gap-2 rounded-lg border border-slate-800 bg-slate-950/60 px-2 py-1.5 font-mono text-[11px] text-slate-300">
    <span className="flex-1 break-all">{text}</span>
    <button className="text-slate-400 hover:text-slate-100" title="Copy" onClick={() => { void navigator.clipboard?.writeText(text); setDone(true); window.setTimeout(() => setDone(false), 1500) }}>
      {done ? <CheckCircle2 size={13} className="text-emerald-300"/> : <Copy size={13}/>}
    </button>
  </div>
}

function Step({ n, title, children }: { n: number, title: string, children: React.ReactNode }) {
  return <li className="flex gap-3">
    <span className="mt-0.5 grid h-5 w-5 shrink-0 place-items-center rounded-full bg-indigo-500/20 text-[11px] font-semibold text-indigo-200">{n}</span>
    <div className="min-w-0 flex-1"><div className="font-medium text-slate-200">{title}</div><div className="mt-0.5 text-xs text-slate-400">{children}</div></div>
  </li>
}

export function RemoteAccessPanel() {
  const [r, setR] = useState<Remote | null>(null)
  const [url, setUrl] = useState<string | null>(null)
  const [ips, setIps] = useState<string | null>(null)
  const [more, setMore] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState(false)
  const { error, run } = useError()
  usePoll(() => run(async () => setR(await call('/security/remote-access'))), 10000)

  const save = (patch: Partial<Pick<Remote, 'mode' | 'region' | 'app_url' | 'hosts' | 'always_login' | 'connector_ips' | 'connector_only'>>) => run(async () => {
    if (!r) return
    setBusy(true)
    try {
      const body = { mode: r.mode, region: r.region, app_url: r.app_url, hosts: r.hosts, always_login: r.always_login, connector_ips: r.connector_ips, connector_only: r.connector_only, ...patch }
      setR(await call('/security/remote-access', { method: 'PUT', body: JSON.stringify(body) }))
      setSaved(true); window.setTimeout(() => setSaved(false), 2500)
    } finally { setBusy(false) }
  })

  const choose = (choice: Choice, tunnel?: 'dashx' | 'tailscale') => run(async () => {
    setBusy(true)
    try {
      setR(await call('/security/remote-access/choice', { method: 'PUT', body: JSON.stringify({ choice, tunnel }) }))
      setSaved(true); window.setTimeout(() => setSaved(false), 2500)
    } finally { setBusy(false) }
  })

  // With "DashX only" the choice is applied again: a connector on another device needs the network port, for itself alone.
  const saveConnectors = async (connector_ips: string[]) => {
    const again = r?.choice === 'tunnel'
    await save({ connector_ips })
    if (again) await choose('tunnel')
  }

  if (!r) return <Section icon={<Globe size={16} className="text-cyan-300"/>} title="Network access"><ErrorLine error={error}/><Loader2 size={16} className="animate-spin text-slate-500"/></Section>
  const d = r.dashx
  const agent = !d.installed ? <Pill tone="off">Agent not installed</Pill>
    : !d.running ? <Pill tone="warn">Agent installed, not running</Pill>
    : d.connected ? <Pill tone="ok">Agent connected{d.server ? ` to ${d.server}` : ''}</Pill>
    : d.connected === false ? <Pill tone="warn">Agent running, not connected</Pill>
    : <Pill tone="info">Agent running</Pill>
  const appUrl = url ?? r.app_url
  const lanIp = r.lan.hosts.find(h => /^\d+\.\d+\.\d+\.\d+$/.test(h))
  const consoleUrl = r.region === 'us' ? 'https://us.dashxtech.com' : 'https://eu.dashxtech.com'

  const tunnel = r.mode === 'tailscale' ? 'Tailscale' : 'DashX'
  const other = r.mode === 'tailscale' ? 'dashx' : 'tailscale'
  const usesTunnel = r.choice === 'both' || r.choice === 'tunnel'

  return <Section icon={<Globe size={16} className="text-cyan-300"/>} title="Who can open this app"
    subtitle="Pick where you want to use Mac Local AI OS from. This one choice covers your local network and access from the internet. Every other device signs in with a user name and password."
    right={saved ? <span className="flex items-center gap-1 text-xs text-emerald-300"><CheckCircle2 size={12}/> Saved, active now</span> : undefined}>
    <ErrorLine error={error}/>
    <div role="radiogroup" aria-label="Who can open this app" className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      {choices(tunnel).map(o => <button key={o.id} role="radio" aria-checked={r.choice === o.id} disabled={busy} onClick={() => o.id !== r.choice && void choose(o.id)}
        className={`rounded-xl border p-3 text-left transition ${r.choice === o.id ? 'border-indigo-500 bg-indigo-500/10 ring-1 ring-indigo-500/60' : 'border-slate-800 hover:border-slate-600'}`}>
        <div className="flex items-center gap-2">
          {o.icon}{r.choice === o.id ? <CheckCircle2 size={16} className="ml-auto text-indigo-300"/>
            : o.badge && <span className="ml-auto rounded-full bg-indigo-500/20 px-2 py-0.5 text-[10px] font-medium text-indigo-200">{o.badge}</span>}
        </div>
        <div className="mt-2 font-semibold">{o.title}</div>
        <p className="mt-1 text-xs text-slate-400">{o.text}</p>
      </button>)}
    </div>
    {usesTunnel && <p className="mt-2 text-xs text-slate-500">{r.mode === 'dashx' ? 'Using Tailscale instead of DashX?' : 'DashX adds single sign-on and MFA.'}{' '}
      <button className="text-indigo-300 hover:underline" disabled={busy} onClick={() => void choose(r.choice, other)}>Switch to {other === 'dashx' ? 'DashX' : 'Tailscale'}</button></p>}
    {r.nodes > 0 && <p className={`mt-2 text-xs ${r.lan.enabled ? 'text-slate-400' : 'text-amber-300'}`}>
      {r.lan.enabled ? (r.choice === 'tunnel' ? 'Your paired nodes keep reporting; they cannot open the app.' : null)
        : `${r.nodes === 1 ? 'Your node' : `Your ${r.nodes} nodes`} cannot report now. Choose an option with the local network.`}</p>}

    <div className="mt-4 flex flex-wrap gap-2">
      {r.local_only ? <Pill tone="ok">App listens on 127.0.0.1 only</Pill> : <Pill tone="info">{r.choice === 'tunnel' ? `Network port ${r.lan.port}: DashX connector and nodes only` : `Local network is on (port ${r.lan.port})`}</Pill>}
      {r.admins > 0 ? <Pill tone="ok">{r.admins} admin login{r.admins > 1 ? 's' : ''} ready</Pill> : <Pill tone="warn">No password login yet</Pill>}
      {r.seen.host && <Pill tone="violet" title={r.seen.at ?? ''}>Last remote visit via {r.seen.host}</Pill>}
      {r.seen.untrusted_proxy && !r.connector_ips.includes(r.seen.untrusted_proxy) && <button className="os-action text-xs" disabled={busy}
        title="Visits arrived with X-Forwarded-* headers from this device, which is not saved as the DashX connector, so they were refused."
        onClick={() => void saveConnectors([...r.connector_ips, r.seen.untrusted_proxy!])}>
        Proxy at {r.seen.untrusted_proxy} was refused: trust it as the DashX connector</button>}
      {r.seen.blocked > 0 && <Pill tone="warn">{r.seen.blocked} remote request{r.seen.blocked > 1 ? 's' : ''} refused</Pill>}
    </div>
    {r.password_on_mac.on && <p className="mt-2 flex items-start gap-1.5 text-xs text-emerald-300"><Lock size={13} className="mt-0.5 shrink-0"/>
      Sign-in with a password is required on this Mac too, because {r.password_on_mac.reason}. Scripts and the laios command keep working with the admin key.</p>}
    {r.password_on_mac.wanted && !r.password_on_mac.on && <p className="mt-2 text-xs text-rose-300">
      Not protected yet: {r.password_on_mac.reason}, but there is no admin user with a password. Visitors coming through the tunnel would get in without a password.
      Create an admin user on the Security page now; password sign-in then switches on by itself.</p>}
    {!r.password_on_mac.wanted && r.admins === 0 && r.mode !== 'lan' && <p className="mt-2 text-xs text-amber-300">Create an admin user with a password (Security, Users and roles) first. Once the tunnel is installed, this Mac asks for it too.</p>}
    <label className="mt-3 flex items-center gap-2 text-xs text-slate-300">
      <input type="checkbox" checked={r.always_login} disabled={busy} onChange={e => void save({ always_login: e.target.checked })}/>
      Always ask for a password, also on this Mac (use this with any other tunnel or reverse proxy).
    </label>

    {(r.choice === 'both' || r.choice === 'lan') && <LanDetails onChange={() => void run(async () => setR(await call('/security/remote-access')))}/>}

    {r.mode === 'dashx' && r.usage && <UsageMeter u={r.usage}/>}

    {r.mode === 'dashx' && <div className="mt-5 grid gap-5 lg:grid-cols-[minmax(0,1fr)_minmax(0,320px)]">
      <div>
        <div className="mb-3 flex flex-wrap items-center gap-3">
          <h3 className="font-semibold">Set up with DashX</h3>
          <div className="flex gap-1 text-xs">{(['eu', 'us'] as const).map(g => <button key={g} onClick={() => save({ region: g })}
            className={`rounded-lg px-2 py-0.5 ${r.region === g ? 'bg-slate-700 text-slate-100' : 'text-slate-400 hover:bg-slate-800'}`}>{g.toUpperCase()}</button>)}</div>
          <a className="os-action ml-auto inline-flex items-center gap-1" href="https://dashxtech.com/?utm_source=github&utm_medium=app&utm_campaign=mac-local-ai-os" target="_blank" rel="noreferrer">dashxtech.com <ExternalLink size={12}/></a>
        </div>
        <ol className="space-y-4">
          <Step n={1} title="Create a DashX account">Sign up on dashxtech.com. One web app for one user is always free (up to 5 GB of traffic per month), also after the 30-day trial. For more users or apps: Starter plan ($19/month) plus Private Access at $3.99 per user per month.</Step>
          <Step n={2} title="Install the DashX agent on this Mac">
            In the DashX console open <b>Admin → Deploy Agent</b>, copy your organization's install token and run in Terminal:
            <Copyable text={`curl -fsSL "${consoleUrl}/dashx-api/agent/install.sh?token=YOUR_INSTALL_TOKEN" | sudo bash`}/>
            <span className="mt-1 block">The agent only connects outwards, so no ports are opened on your router.</span>
          </Step>
          <Step n={3} title="Publish Mac Local AI OS">
            Open <b>Secure Access → Private Access → Publish resource</b>, choose a web app, pick this Mac as the connector and enter the address below. Turn on MFA.
            <Copyable text={`http://127.0.0.1:${r.local_port}`}/>
          </Step>
          <Step n={4} title="Optional: share your AI engine">
            Publish the engine API as a TCP resource (for example Splash on 127.0.0.1:8000 or Ollama on 127.0.0.1:11434). Your laptop then reaches it through the DashX Connect app or the <code>dashx-access</code> command.
          </Step>
          <Step n={5} title="Save the address DashX gave you">
            <div className="mt-1 flex gap-2">
              <input className="os-field flex-1" placeholder={`https://yourorg-app-laios.access.${r.region}.dashxtech.com`} value={appUrl}
                onChange={e => setUrl(e.target.value)}/>
              <button className="os-action" disabled={busy || appUrl === r.app_url} onClick={() => { void save({ app_url: appUrl.trim() }); setUrl(null) }}>Save</button>
            </div>
            <span className="mt-1 block">Every dashxtech.com address is accepted, also from a second DashX organization (for example to test another account). Every visit through DashX needs a password either way.</span>
            <div className="mt-3 flex gap-2">
              <input className="os-field flex-1" placeholder="More addresses, comma separated (your own domain or reverse proxy)" value={more ?? r.hosts.join(', ')}
                onChange={e => setMore(e.target.value)}/>
              <button className="os-action" disabled={busy || more === null} onClick={() => {
                const hosts = (more ?? '').split(/[\s,]+/).map(x => x.replace(/^https?:\/\//i, '').split('/')[0].toLowerCase()).filter(Boolean)
                void save({ hosts }); setMore(null)
              }}>Save</button>
            </div>
            <span className="mt-1 block">Only needed for names outside dashxtech.com. A connector of a second organization on another device goes into the connector IP list under “Alternative” below (up to 5, comma separated).</span>
          </Step>
        </ol>
        <details className="mt-5 rounded-xl border border-slate-800 p-3 text-xs text-slate-400">
          <summary className="cursor-pointer font-medium text-slate-200">Alternative: run the DashX agent on another device in your network</summary>
          <p className="mt-2">Use this when you do not want the DashX agent on this Mac, for example when a small server or another computer at home or in the office already runs it.
            That device becomes the connector and reaches this Mac over your network.</p>
          <ol className="mt-2 list-decimal space-y-1.5 pl-5">
            <li>Give this Mac a fixed IP address in your router (DHCP reservation). If the address changes, the published app stops working.</li>
            <li>In DashX publish a web app with scheme <b>https</b>, host = this Mac's LAN IP, port <b>{r.lan.port}</b>, and pick the other device as the connector. DashX accepts this Mac's own certificate on that internal leg.
              <Copyable text={`https://${lanIp ?? 'MAC-LAN-IP'}:${r.lan.port}`}/></li>
            <li>Enter the connector's IP address in your network below. Only this device may tell the app, through X-Forwarded-* headers, that a visit came through DashX; visitors still sign in with a password.
              <div className="mt-1 flex gap-2">
                <input className="os-field flex-1" placeholder="192.168.1.50" value={ips ?? r.connector_ips.join(', ')} onChange={e => setIps(e.target.value)}/>
                <button className="os-action" disabled={busy || ips === null} onClick={() => { void saveConnectors((ips ?? '').split(/[\s,]+/).filter(Boolean)); setIps(null) }}>Save</button>
              </div></li>
          </ol>
          <p className="mt-2">Trade-off: from DashX to the connector the traffic is protected by DashX; the hop from the connector to this Mac runs over your network, protected by this app's HTTPS. “DashX only” above lets in just the connector and your paired nodes; “DashX + local network” also lets in other devices in your network, with the usual sign-in.</p>
        </details>
      </div>
      <div className="space-y-3">
        <div className="rounded-xl border border-slate-800 bg-slate-950/40 p-4">
          <div className="mb-2 flex items-center gap-2 text-xs uppercase tracking-wide text-slate-500"><ShieldCheck size={13}/> DashX on this Mac</div>
          {agent}
          <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
            {d.version && <><dt className="text-slate-500">Version</dt><dd>{d.version}</dd></>}
            {d.hostname && <><dt className="text-slate-500">Device</dt><dd>{d.hostname}</dd></>}
            {d.since && <><dt className="text-slate-500">Running since</dt><dd>{d.since}</dd></>}
            <dt className="text-slate-500">DashX Connect</dt><dd>{d.connect_app ? 'installed' : 'not installed (only needed for TCP resources)'}</dd>
          </dl>
        </div>
        {r.app_url && <a className="flex items-center gap-2 rounded-xl border border-indigo-700 bg-indigo-500/10 p-3 text-sm text-indigo-100 hover:bg-indigo-500/20" href={r.app_url} target="_blank" rel="noreferrer">
          <Lock size={14}/><span className="flex-1 truncate">{r.app_url}</span><ExternalLink size={13}/></a>}
        <p className="text-[11px] text-slate-500">DashX closes connections that stay silent for 30 seconds. Very long prompts on large models can be cut while the model reads them.</p>
      </div>
    </div>}

    {r.mode === 'tailscale' && <div className="mt-5 space-y-3">
      <div className="flex flex-wrap gap-2">
        {!r.tailscale.installed ? <Pill tone="off">Tailscale not installed</Pill> : r.tailscale.running ? <Pill tone="ok">Tailscale running{r.tailscale.name ? ` as ${r.tailscale.name}` : ''}</Pill> : <Pill tone="warn">Tailscale installed, not running</Pill>}
      </div>
      <ol className="space-y-4">
        <Step n={1} title="Install Tailscale">Install it from tailscale.com and sign in on this Mac and on your other devices.</Step>
        <Step n={2} title="Serve the app in your tailnet">Run in Terminal:<Copyable text={`tailscale serve --bg ${r.local_port}`}/></Step>
        <Step n={3} title="Open it">{r.tailscale.name ? <>Open <b>https://{r.tailscale.name}</b> on another device and sign in.</> : 'Open https://<this-mac>.<tailnet>.ts.net on another device and sign in.'}</Step>
      </ol>
    </div>}

  </Section>
}
