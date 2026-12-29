// The app updates itself in the background; a tab left open keeps the old page.
// Says so and offers a reload. It never reloads by itself: a half-written message would be lost.
import { useState } from 'react'
import { RefreshCw, X } from 'lucide-react'
import { usePoll } from '../lib/api'

const scriptOf = (html: string) => /assets\/index-[\w-]+\.js/.exec(html)?.[0]
const loaded = [...document.scripts].map(s => scriptOf(s.src)).find(Boolean)

export function UpdateNotice() {
  const [latest, setLatest] = useState<string>()
  const [dismissed, setDismissed] = useState<string>()
  usePoll(async () => {
    const r = await fetch('/', { cache: 'no-cache' })
    if (r.ok) setLatest(scriptOf(await r.text()))
  }, loaded ? 30000 : 0)

  if (!loaded || !latest || latest === loaded || latest === dismissed) return null
  return <div role="status" className="fixed bottom-4 right-4 z-[90] flex max-w-[calc(100vw-2rem)] items-center gap-3 rounded-xl border border-cyan-700 bg-slate-900 p-3 text-sm text-slate-100 shadow-xl">
    <span>The app was updated. Reload this page to see the new version.</span>
    <button className="os-action shrink-0" onClick={() => location.reload()}><RefreshCw size={14}/> Reload</button>
    <button className="text-slate-400 hover:text-white" aria-label="Later" onClick={() => setDismissed(latest)}><X size={15}/></button>
  </div>
}
