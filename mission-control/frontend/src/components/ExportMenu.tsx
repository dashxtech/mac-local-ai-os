// Export an answer or a task result as PDF, Word, Markdown or a printed page. The
// backend makes every format (POST /api/v1/export) and decides about the DashX footer.
import { useEffect, useRef, useState } from 'react'
import { Download, FileCode2, FileText, FileType2, Loader2, Printer } from 'lucide-react'
import { ensureSession } from '../lib/session'

type Format = 'pdf' | 'docx' | 'html' | 'md'

function clean(md: string) {
  // picture markers and leftover thinking tags are not part of the document
  return md.replace(/<image\b[^>]*\/>/g, '').replace(/<think>[\s\S]*?<\/think>/g, '').trim()
}

async function fetchExport(format: Format, title: string, markdown: string, subtitle?: string) {
  await ensureSession()
  const r = await fetch('/api/v1/export', {
    method: 'POST', cache: 'no-store', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ format, question: title.slice(0, 20000), subtitle: (subtitle ?? '').slice(0, 300), markdown: clean(markdown) }),
  })
  if (!r.ok) {
    const d = await r.json().catch(() => ({}))
    const err = new Error(typeof d.detail === 'string' ? d.detail : `Export failed (${r.status})`) as Error & { status?: number }
    err.status = r.status
    throw err
  }
  const cd = r.headers.get('Content-Disposition') ?? ''
  const m = /filename\*=UTF-8''([^;]+)/.exec(cd)
  return { blob: await r.blob(), name: m ? decodeURIComponent(m[1]) : `export.${format}` }
}

function save(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 10_000)
}

function printHtml(blob: Blob) {
  const url = URL.createObjectURL(blob)
  const w = window.open(url, '_blank')
  if (!w) { save(blob, 'export.html'); return }
  w.addEventListener('load', () => { w.focus(); w.print() })
  window.setTimeout(() => URL.revokeObjectURL(url), 60_000)
}

export function ExportMenu({ title, markdown, subtitle, className = '', label, up = false, disabled = false, buttonClass }: {
  title: string, markdown: string | (() => string), subtitle?: string, className?: string,
  /** text next to the icon (e.g. "Export"); without it only the icon shows */
  label?: string, up?: boolean, disabled?: boolean, buttonClass?: string,
}) {
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState<Format | null>(null)
  const [note, setNote] = useState('')
  const box = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const close = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false) }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [open])

  async function go(format: Format) {
    setBusy(format)
    setNote('')
    const text = typeof markdown === 'function' ? markdown() : markdown
    try {
      const { blob, name } = await fetchExport(format, title, text, subtitle)
      if (format === 'html') printHtml(blob)
      else save(blob, name)
      setOpen(false)
    } catch (e) {
      const status = (e as { status?: number }).status
      if (format === 'pdf' && status === 503) {
        // no Chrome-based browser on the Mac: print the page instead (Save as PDF)
        setNote('No Chrome on this Mac, so the print window opened: choose "Save as PDF".')
        try { printHtml((await fetchExport('html', title, text, subtitle)).blob) } catch { /* note shown */ }
      } else {
        setNote(e instanceof Error ? e.message : String(e))
      }
    } finally {
      setBusy(null)
    }
  }

  const item = 'flex w-full items-center gap-2 rounded-md px-2.5 py-1.5 text-left text-xs text-slate-200 hover:bg-slate-700/40 disabled:opacity-50'
  return <div ref={box} className={`relative inline-block ${className}`}>
    <button className={buttonClass ?? (label ? 'inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-slate-400 hover:bg-slate-700/40 hover:text-slate-100' : 'os-icon-button')}
      title="Export as PDF, Word or Markdown" aria-haspopup="menu" aria-expanded={open} disabled={disabled}
      onClick={() => setOpen(v => !v)}>
      {busy ? <Loader2 size={14} className="animate-spin"/> : <Download size={14}/>}{label && <span>{label}</span>}
    </button>
    {open && <div role="menu" className={`absolute right-0 z-30 w-52 rounded-lg border border-slate-700 bg-slate-900 p-1 shadow-xl ${up ? 'bottom-full mb-1' : 'mt-1'}`}>
      <button role="menuitem" className={item} disabled={!!busy} onClick={() => void go('pdf')}><FileText size={14} className="text-rose-300"/> PDF document</button>
      <button role="menuitem" className={item} disabled={!!busy} onClick={() => void go('docx')}><FileType2 size={14} className="text-sky-300"/> Word document (.docx)</button>
      <button role="menuitem" className={item} disabled={!!busy} onClick={() => void go('md')}><FileCode2 size={14} className="text-emerald-300"/> Markdown (.md)</button>
      <button role="menuitem" className={item} disabled={!!busy} onClick={() => void go('html')}><Printer size={14} className="text-slate-300"/> Print</button>
      <div className="px-2.5 pb-1 pt-1.5 text-[10.5px] leading-snug text-slate-500">The DashX footer is added only when the answer lists its sources with links.</div>
      {note && <div className="px-2.5 pb-1.5 text-[11px] text-amber-300">{note}</div>}
    </div>}
  </div>
}
