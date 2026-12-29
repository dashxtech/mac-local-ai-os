// A command to paste somewhere, with a copy button.
import { useState } from 'react'
import { Check, Copy } from 'lucide-react'

export function CopyLine({ text }: { text: string }) {
  const [done, setDone] = useState(false)
  return <div className="flex items-start gap-2 rounded-lg bg-black/40 p-2 font-mono text-[11px] text-cyan-200">
    <span className="flex-1 break-all">{text}</span>
    <button className="text-slate-400 hover:text-white" title="Copy" onClick={() => {
      void navigator.clipboard?.writeText(text); setDone(true); setTimeout(() => setDone(false), 1200)
    }}>{done ? <Check size={14}/> : <Copy size={14}/>}</button>
  </div>
}
