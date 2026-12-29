// AI Engine page without Splash: says what is going on instead of a page of N/A.
import { CircleStop, Cpu, Loader2, Server } from 'lucide-react'
import { go } from '../lib/nav'
import { EngineCards, useEngineListing } from './EngineInstaller'

export function EngineOff() {
  const { data, error, act } = useEngineListing()
  const running = data?.engines.filter(e => e.running) ?? []
  const stopped = data?.engines.filter(e => e.installed && !e.running) ?? []
  return <section className="os-panel p-5 text-sm">
    <h2 className="mb-2 flex items-center gap-2 font-semibold">{running.length ? <Cpu size={17}/> : <CircleStop size={17}/>}
      {running.length ? `${running.map(e => e.name).join(' and ')} is running` : 'No AI engine is running on this Mac'}</h2>
    {!data && !error && <Loader2 size={16} className="animate-spin text-slate-500"/>}
    {error && <p className="mb-3 text-xs text-rose-300">{error}</p>}
    {data && <p className="mb-4 max-w-3xl text-xs text-slate-400">{running.some(e => e.id === 'splash')
      ? 'Splash answers, but its detailed readings have not arrived yet. They appear here by themselves.'
      : running.length ? 'The detailed readings on this page (memory, queue, speed) come from Splash. Models of the engine you run are in My Local Models.'
      : stopped.length ? 'An engine is installed but stopped. Start it and its readings appear here.'
      : 'Install one to run AI models on this Mac. You can also use only cloud models and subscriptions.'}</p>}
    {data && stopped.length > 0 && running.length === 0 && <div className="mb-4"><EngineCards data={{ ...data, engines: stopped }} act={act}/></div>}
    <div className="flex flex-wrap gap-2">
      {running.length > 0 && <button className="os-action" onClick={() => go('My Local Models')}><Cpu size={14}/> My Local Models</button>}
      <button className={running.length || stopped.length ? 'os-action' : 'os-primary'} onClick={() => go('Connections')}><Server size={14}/> All engines</button>
    </div>
  </section>
}
