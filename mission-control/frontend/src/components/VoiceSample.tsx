// Which voice OmniVoice and Higgs copy for one language: the best macOS voice,
// another installed macOS voice, or the user's own recording (read a sentence
// aloud in the app, or upload an audio file).
import { useEffect, useRef, useState } from 'react'
import { Loader2, Mic, Play, Square, Trash2, Upload, UserRound } from 'lucide-react'
import { call } from '../lib/api'
import { ensureSession } from '../lib/session'
import { Mic as MicStream, micError, previewVoice } from '../lib/voice'

type Refs = {
  language: string, choice: string, engine: string, copies_voice: boolean,
  voices: { id: string, name: string, quality: 'premium' | 'enhanced' | 'standard' }[],
  synthetic?: { id: string, name: string }[],
  own: { seconds?: number, text?: string | null, at?: string } | null,
  read_text: string | null, whisper: boolean,
}
const MAX_RECORD = 20

export function VoiceSample({ lang, label }: { lang: string, label: string }) {
  const [r, setR] = useState<Refs | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  const [took, setTook] = useState(0)
  const [rec, setRec] = useState<number | null>(null)          // seconds recorded so far
  const [confirm, setConfirm] = useState(false)
  const mic = useRef<MicStream | null>(null)
  const timer = useRef<number | null>(null)
  const file = useRef<HTMLInputElement>(null)

  useEffect(() => {
    call(`/ai/voice/speech/refs/${lang}`).then(setR).catch(e => setError(String(e.message ?? e)))
    return () => { mic.current?.stop(); if (timer.current) window.clearInterval(timer.current) }
  }, [lang])

  const choose = async (choice: string) => {
    setError('')
    try { setR(await call(`/ai/voice/speech/refs/${lang}`, { method: 'PUT', body: JSON.stringify({ choice }) })) } catch (e) { setError(String((e as Error).message)) }
  }
  const test = async () => {
    setBusy('test'); setError('')
    try { setTook(await previewVoice(lang, { natural: true }) || 0) } catch (e) { setError(String((e as Error).message)) } finally { setBusy('') }
  }
  const send = async (blob: Blob, text?: string | null) => {
    setBusy('upload'); setError('')
    try {
      await ensureSession()
      const q = text ? `?text=${encodeURIComponent(text)}` : ''
      const res = await fetch(`/api/v1/ai/voice/speech/refs/${lang}/own${q}`, { method: 'POST', body: blob, cache: 'no-store' })
      const data = await res.json().catch(() => ({}))
      if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${res.status}`)
      setR(data)
    } catch (e) { setError(String((e as Error).message)) } finally { setBusy('') }
  }
  const stopRecording = () => {
    if (timer.current) { window.clearInterval(timer.current); timer.current = null }
    const blob = mic.current?.take() ?? null
    mic.current?.stop(); mic.current = null
    setRec(null)
    if (blob) void send(blob, r?.read_text)
  }
  const startRecording = async () => {
    setError('')
    try {
      const m = new MicStream()
      await m.start()
      m.record()
      mic.current = m
      const t0 = Date.now()
      setRec(0)
      timer.current = window.setInterval(() => {
        const s = (Date.now() - t0) / 1000
        setRec(s)
        if (s >= MAX_RECORD) stopRecording()
      }, 200)
    } catch (e) { setError(micError(e)) }
  }
  const remove = async () => {
    setConfirm(false); setError('')
    try { setR(await call(`/ai/voice/speech/refs/${lang}/own`, { method: 'DELETE' })) } catch (e) { setError(String((e as Error).message)) }
  }

  if (!r) return error ? <p className="text-rose-300">{error}</p> : <div className="flex items-center gap-2 text-slate-400"><Loader2 size={12} className="animate-spin"/> Loading voices…</div>
  const engineName = r.engine === 'higgs' ? 'Higgs' : 'OmniVoice'
  const sel = 'min-w-0 flex-1 rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-100'
  return <div className="space-y-2 rounded-md border border-slate-800 bg-slate-950/40 p-2.5">
    <div className="flex items-center gap-1.5 font-medium text-slate-200"><UserRound size={13} className="text-cyan-300"/> {label}: the voice {engineName} copies</div>
    {!r.copies_voice && <p className="text-slate-500">This language uses its own fixed voices; the choice below applies when OmniVoice or Higgs speaks it.</p>}
    <div className="flex items-center gap-2">
      <select className={sel} value={r.choice} disabled={busy === 'choose'} onChange={e => { setBusy('choose'); void choose(e.target.value).finally(() => setBusy('')) }} aria-label={`Voice for ${label}`}>
        <option value="auto">Best macOS voice (automatic)</option>
        {r.own && <option value="own">My own voice{r.own.seconds ? ` (${r.own.seconds} s)` : ''}</option>}
        {!!r.synthetic?.length && <optgroup label="Natural voices (synthetic, free to use)">
          {r.synthetic.map(v => <option key={v.id} value={v.id}>{v.name}</option>)}
        </optgroup>}
        {!!r.voices.length && <optgroup label="macOS voices">
          {r.voices.map(v => <option key={v.id} value={v.id}>{v.name.replace(/\s*\((Premium|Enhanced)\)/i, '')}{v.quality !== 'standard' ? ` · ${v.quality}` : ''}</option>)}
        </optgroup>}
      </select>
      <button type="button" className="inline-flex shrink-0 items-center gap-1 rounded-md border border-slate-700 px-2 py-1 text-[11px] text-slate-200 hover:border-cyan-500"
        disabled={!!busy || rec !== null} onClick={() => void test()}>
        {busy === 'test' ? <Loader2 size={11} className="animate-spin"/> : <Play size={11}/>} Test{took ? ` · ${(took / 1000).toFixed(1)} s` : ''}
      </button>
    </div>
    {busy === 'choose' && <div className="flex items-center gap-1 text-cyan-200"><Loader2 size={11} className="animate-spin"/> Preparing the voice sample…</div>}
    <p className="text-slate-500">{engineName} copies the tone of a short sample. A real human recording sounds the most natural; macOS voices sound more like a speech synthesizer.</p>

    <div className="space-y-1.5 border-t border-slate-800 pt-2">
      <div className="text-slate-300">Your own voice</div>
      {rec !== null
        ? <div className="space-y-1.5 rounded-md border border-rose-800/60 bg-rose-500/5 p-2">
            {r.read_text && <p className="text-slate-100">“{r.read_text}”</p>}
            <div className="flex items-center gap-2">
              <span className="h-2 w-2 animate-pulse rounded-full bg-rose-400"/>
              <span className="tabular-nums text-rose-200">Recording {rec.toFixed(0)} s / {MAX_RECORD} s</span>
              <button type="button" className="ml-auto inline-flex items-center gap-1 rounded-md border border-rose-700 px-2 py-1 text-[11px] text-rose-100"
                onClick={stopRecording}><Square size={11}/> Stop and use it</button>
            </div>
          </div>
        : <div className="flex flex-wrap items-center gap-2">
            <button type="button" className="inline-flex items-center gap-1 rounded-md border border-slate-700 px-2 py-1 text-[11px] text-slate-200 hover:border-cyan-500"
              disabled={!!busy} onClick={() => void startRecording()}><Mic size={11}/> Record a sample</button>
            <button type="button" className="inline-flex items-center gap-1 rounded-md border border-slate-700 px-2 py-1 text-[11px] text-slate-200 hover:border-cyan-500"
              disabled={!!busy} onClick={() => file.current?.click()}><Upload size={11}/> Upload audio</button>
            <input ref={file} type="file" hidden accept="audio/*,.wav,.m4a,.mp3,.aiff,.aif,.caf"
              onChange={e => { const f = e.target.files?.[0]; e.target.value = ''; if (f) void send(f) }}/>
            {busy === 'upload' && <span className="flex items-center gap-1 text-cyan-200"><Loader2 size={11} className="animate-spin"/> Preparing the sample…</span>}
            {r.own && (confirm
              ? <span className="inline-flex items-center gap-1">
                  <button type="button" className="rounded-md border border-rose-700 px-2 py-0.5 text-[11px] text-rose-200" onClick={() => void remove()}>Remove</button>
                  <button type="button" className="rounded-md border border-slate-700 px-2 py-0.5 text-[11px] text-slate-300" onClick={() => setConfirm(false)}>Keep</button>
                </span>
              : <button type="button" className="inline-flex items-center gap-1 text-[11px] text-slate-500 hover:text-rose-300" onClick={() => setConfirm(true)}><Trash2 size={11}/> Remove my sample</button>)}
          </div>}
      <p className="text-slate-500">
        {r.read_text ? 'Record reads the sentence shown aloud: 5 to 15 seconds, calm voice, quiet room. ' : 'Speak 5 to 15 seconds in a calm voice in a quiet room. '}
        An uploaded file can be WAV, M4A or MP3{r.whisper ? '; Voice input writes down its words' : ''}. Use only your own voice or one you have the person's permission for. The sample stays on this Mac.
      </p>
      {r.own?.text && <p className="text-slate-500">Words in your sample: “{r.own.text}”</p>}
    </div>
    <p className="text-slate-500">More macOS voices: System Settings › Accessibility › Spoken Content › System voice › Manage Voices…, download one marked Premium or Enhanced.</p>
    {error && <p className="text-rose-300">{error}</p>}
  </div>
}
