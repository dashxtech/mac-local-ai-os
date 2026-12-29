// Voice in Hub and Ask AI: setup card, dictation mic button and the
// hands-free two-way Talk mode (voice detection, answers spoken sentence by
// sentence while they stream, interrupt by speaking). Speech recognition
// runs on this Mac (Whisper); answers are spoken with natural voices made on
// this Mac (Kokoro / OmniVoice) or the system voices.
import { useEffect, useRef, useState } from 'react'
import { AudioLines, Download, Gauge, Globe, Loader2, Mic, MicOff, PhoneOff, Play, Settings2, Square, UserRound, Volume2, VolumeX, X } from 'lucide-react'
import { VoiceSample } from './VoiceSample'
import { call } from '../lib/api'
import { ensureSession } from '../lib/session'
import {
  Mic as MicStream, Speaker, Vad, langTag, micError, pickVoice, previewVoice, readAloud, setSpeechPrefs, speechSupported,
  fetchWithin, readWithin, retryOnce, transcribe, transcribeFull, voices, warmVoice, type SpeechStatus, type VoiceStatus,
} from '../lib/voice'

let prefsLoaded = false
/** Load once which languages have a natural voice (for the read-aloud buttons). */
async function loadSpeechPrefs() {
  if (prefsLoaded) return
  try { const s: VoiceStatus = await call('/ai/voice'); setSpeechPrefs(s.speech); prefsLoaded = true } catch { /* system voices */ }
}

// ---- setup ---------------------------------------------------------------------

export function useVoiceStatus(open: boolean) {
  const [st, setSt] = useState<VoiceStatus | null>(null)
  useEffect(() => {
    if (!open) return
    let stop = false
    let timer: ReturnType<typeof setTimeout>
    const tick = async () => {
      try {
        const s: VoiceStatus = await call('/ai/voice')
        setSpeechPrefs(s.speech); prefsLoaded = true
        if (!stop) setSt(s)
        if (s.job.state === 'running' || s.speech?.job.state === 'running') timer = setTimeout(tick, 2000)
      } catch { /* shown by caller */ }
    }
    void tick()
    return () => { stop = true; clearTimeout(timer) }
  }, [open])
  return [st, setSt] as const
}

export function VoiceSetup({ st, onChange }: { st: VoiceStatus, onChange: (s: VoiceStatus) => void }) {
  const [error, setError] = useState('')
  const install = async () => {
    setError('')
    try {
      onChange(await call('/ai/voice/install', { method: 'POST' }))
      const poll = async () => {
        const s: VoiceStatus = await call('/ai/voice')
        onChange(s)
        if (s.job.state === 'running') setTimeout(() => void poll(), 2000)
      }
      setTimeout(() => void poll(), 1500)
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }
  const running = st.job.state === 'running'
  return <div className="space-y-2 text-xs text-slate-300">
    <div className="flex items-center gap-2 font-medium text-slate-100"><Mic size={14} className="text-cyan-300"/> Voice input runs on this Mac</div>
    <p className="text-slate-400">Speech is turned into text by Whisper on this Mac's GPU, nothing leaves the Mac. It needs a one-time download: the Whisper program and the speech model ({st.models[st.model] ?? st.model}).</p>
    {!st.supported && <p className="text-amber-300">Whisper needs a Mac with Apple Silicon.</p>}
    {st.supported && !running && <button className="os-action" onClick={() => void install()}><Download size={13}/> {st.installed ? 'Download the speech model' : 'Install voice input'}</button>}
    {running && <div className="flex items-center gap-2 text-cyan-200"><Loader2 size={13} className="animate-spin"/> {st.job.step}… this can take a few minutes.</div>}
    {st.job.state === 'failed' && <p className="text-rose-300">{st.job.error}. {st.log.slice(-2).join(' ')}</p>}
    {error && <p className="text-rose-300">{error}</p>}
  </div>
}

// ---- dictation button ----------------------------------------------------------

/** Click to talk, click again (or pause) to stop; the text goes into the box. */
export function MicButton({ onText, disabled, className }: { onText: (text: string) => void, disabled?: boolean, className?: string }) {
  const [state, setState] = useState<'idle' | 'recording' | 'transcribing' | 'setup'>('idle')
  const [level, setLevel] = useState(0)
  const [error, setError] = useState('')
  const [st, setSt] = useVoiceStatus(state === 'setup')
  const mic = useRef<MicStream | null>(null)

  useEffect(() => () => mic.current?.stop(), [])
  useEffect(() => { if (state === 'setup' && st?.ready) setState('idle') }, [st?.ready, state])

  const finish = async () => {
    const m = mic.current
    mic.current = null
    const wav = m?.take()
    m?.stop()
    setLevel(0)
    if (!wav) { setState('idle'); return }
    setState('transcribing')
    try {
      const text = await transcribe(wav)
      if (text) onText(text)
      else setError('Nothing heard. Try again a bit closer to the microphone.')
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    setState('idle')
  }

  const start = async () => {
    setError('')
    try {
      const s: VoiceStatus = await call('/ai/voice')
      if (!s.ready) { setSt(s); setState('setup'); return }
      const m = new MicStream()
      await m.start()
      mic.current = m
      m.record()
      let quiet = 0, heard = false
      const vad = new Vad(() => { heard = true }, () => {}, 1500)
      m.onChunk = (_c, rms) => {
        setLevel(rms)
        const ms = 2048 / m.rate * 1000
        vad.feed(rms, ms)
        quiet = vad.speaking || !heard ? 0 : quiet + ms
        if (heard && quiet > 1600 && mic.current === m) void finish()   // stop after a pause
      }
      setState('recording')
    } catch (e) { setError(micError(e)); mic.current?.stop(); mic.current = null; setState('idle') }
  }

  const title = state === 'recording' ? 'Stop and turn into text' : 'Speak instead of typing (runs on this Mac)'
  return <span className="relative inline-flex">
    <button type="button" disabled={disabled || state === 'transcribing'} title={title}
      className={className ?? `grid h-9 w-9 place-items-center rounded-lg border transition ${state === 'recording' ? 'border-rose-500 bg-rose-500/20 text-rose-200' : 'border-slate-700 text-slate-300 hover:border-cyan-500 hover:text-cyan-200'}`}
      onClick={() => state === 'recording' ? void finish() : state === 'setup' ? setState('idle') : void start()}>
      {state === 'transcribing' ? <Loader2 size={15} className="animate-spin"/> : state === 'recording'
        ? <span className="relative grid place-items-center"><span className="absolute h-6 w-6 rounded-full bg-rose-500/30" style={{ transform: `scale(${1 + Math.min(level * 12, 0.8)})` }}/><Square size={12}/></span>
        : <Mic size={15}/>}
    </button>
    {(state === 'setup' || error) && <div className="absolute bottom-11 right-0 z-30 w-80 rounded-xl border border-slate-700 bg-slate-900 p-3 shadow-xl">
      <button className="absolute right-2 top-2 text-slate-500 hover:text-slate-200" onClick={() => { setError(''); setState('idle') }}><X size={13}/></button>
      {error ? <p className="pr-4 text-xs text-rose-300">{error}</p>
        : st ? <VoiceSetup st={st} onChange={setSt}/> : <Loader2 size={14} className="animate-spin text-slate-500"/>}
    </div>}
  </span>
}

/** Speaker icon that reads one answer aloud (click again to stop). */
export function ReadAloudButton({ text, className }: { text: string, className?: string }) {
  const [on, setOn] = useState(false)
  if (!text) return null
  return <button type="button" title={on ? 'Stop reading' : 'Read aloud'} className={className ?? 'text-slate-400 hover:text-slate-100'}
    onClick={() => { void loadSpeechPrefs().then(() => setOn(readAloud(text, () => setOn(false)))) }}>
    {on ? <VolumeX size={14}/> : <Volume2 size={14}/>}
  </button>
}

// ---- voice of the answers ---------------------------------------------------------

const err = (e: unknown) => e instanceof Error ? e.message : String(e)

function useSystemVoices() {
  const [list, setList] = useState<SpeechSynthesisVoice[]>(() => voices())
  useEffect(() => {
    if (!speechSupported()) return
    const upd = () => setList(voices())
    speechSynthesis.addEventListener?.('voiceschanged', upd)
    const t = setTimeout(upd, 400)
    return () => { speechSynthesis.removeEventListener?.('voiceschanged', upd); clearTimeout(t) }
  }, [])
  return list
}

/** Natural vs system voices, voice choice with a test button, speed, install. */
export function VoicePanel({ st, onChange }: { st: VoiceStatus, onChange: (s: VoiceStatus) => void }) {
  const sp: SpeechStatus = st.speech
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  const [took, setTook] = useState<Record<string, number>>({})
  const [speed, setSpeed] = useState(sp.speed)
  const [, force] = useState(0)
  const sys = useSystemVoices()
  const chosen = Object.entries(sp.languages).filter(([, v]) => v.chosen).map(([k]) => k)
  const running = sp.job.state === 'running'

  const poll = async () => {
    try {
      const s: VoiceStatus = await call('/ai/voice')
      setSpeechPrefs(s.speech); onChange(s)
      if (s.speech.job.state === 'running') setTimeout(() => void poll(), 2000)
    } catch (e) { setError(err(e)) }
  }
  const save = async (patch: { mode?: string, en_voice?: string, en_engine?: string, multi_engine?: string, matcha_voice?: string, speed?: number, languages?: string[] }) => {
    setError('')
    try {
      const s: VoiceStatus = await call('/ai/voice/speech', { method: 'PUT', body: JSON.stringify({ mode: sp.mode, en_voice: sp.en_voice, en_engine: sp.en_engine ?? 'kokoro', multi_engine: sp.multi_engine ?? 'omnivoice', matcha_voice: sp.matcha?.voice ?? 'female_voxcpm_2', speed: sp.speed, languages: chosen, ...patch }) })
      setSpeechPrefs(s.speech); onChange(s)
    } catch (e) { setError(err(e)) }
  }
  const install = async () => {
    setError('')
    try { const s: VoiceStatus = await call('/ai/voice/speech/install', { method: 'POST' }); onChange(s); setTimeout(() => void poll(), 1500) } catch (e) { setError(err(e)) }
  }
  const [accept, setAccept] = useState(false)
  const [sample, setSample] = useState<string | null>(null)       // language whose copied voice is being chosen
  const copies = (label?: string) => !!label && /\((OmniVoice|Higgs)\)/.test(label)
  const VoiceBtn = ({ code }: { code: string }) =>
    <button type="button" title="Choose the voice it copies (a macOS voice or your own)" aria-label="Choose the voice"
      className={`inline-flex shrink-0 items-center gap-1 rounded-md border px-2 py-1 text-[11px] ${sample === code ? 'border-cyan-500 text-cyan-200' : 'border-slate-700 text-slate-200 hover:border-cyan-500'}`}
      onClick={() => setSample(x => x === code ? null : code)}><UserRound size={11}/> Voice</button>
  const installHiggs = async () => {
    setError('')
    try { const s: VoiceStatus = await call('/ai/voice/speech/higgs', { method: 'POST', body: JSON.stringify({ accept_license: accept }) }); onChange(s); setTimeout(() => void poll(), 1500) } catch (e) { setError(err(e)) }
  }
  const installMatcha = async () => {
    setError('')
    try { const s: VoiceStatus = await call('/ai/voice/speech/matcha', { method: 'POST' }); onChange(s); setTimeout(() => void poll(), 1500) } catch (e) { setError(err(e)) }
  }
  const [testErr, setTestErr] = useState<{ key: string, text: string } | null>(null)
  const play = async (key: string, lang: string, opts: { natural?: boolean, voice?: string, system?: string, engine?: string }) => {
    setBusy(key); setError(''); setTestErr(null)
    try { const ms = await previewVoice(lang, opts); if (ms) setTook(t => ({ ...t, [key]: ms })) } catch (e) { setTestErr({ key, text: err(e) }) } finally { setBusy(''); void poll() }
  }
  const PlayBtn = ({ k, lang, opts }: { k: string, lang: string, opts: { natural?: boolean, voice?: string, system?: string, engine?: string } }) =>
    <button type="button" className="inline-flex shrink-0 items-center gap-1 rounded-md border border-slate-700 px-2 py-1 text-[11px] text-slate-200 hover:border-cyan-500"
      title="Listen" disabled={!!busy} onClick={() => void play(k, lang, opts)}>
      {busy === k ? <Loader2 size={11} className="animate-spin"/> : <Play size={11}/>} Test{took[k] ? ` · made in ${(took[k] / 1000).toFixed(1)} s` : ''}
      {testErr?.key === k && <span className="ml-1 max-w-[16rem] truncate text-rose-300" title={testErr.text}>{testErr.text}</span>}
    </button>
  const sel = 'min-w-0 flex-1 rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-100'
  const missing = chosen.filter(c => !sp.languages[c]?.downloaded)
  const sysFor = (code: string) => sys.filter(v => v.lang.replace('_', '-').toLowerCase().startsWith(code))
  const sysPicked = (code: string) => localStorage.getItem(`laios.voice.${code}`) ?? pickVoice(langTag(code) ?? code)?.name ?? ''

  return <div className="space-y-3 text-xs text-slate-300">
    <div className="flex items-center gap-2 font-medium text-slate-100"><Volume2 size={14} className="text-cyan-300"/> Voice of the answers</div>
    <div className="grid grid-cols-2 gap-2">
      {([['natural', 'Natural voices', 'Neural voices made on this Mac'], ['system', 'System voices', 'The macOS voices, instant']] as const).map(([m, label, hint]) =>
        <button key={m} type="button" onClick={() => void save({ mode: m })}
          className={`rounded-lg border p-2 text-left ${sp.mode === m ? 'border-cyan-500 bg-cyan-500/10' : 'border-slate-700 hover:border-slate-500'}`}>
          <div className="font-medium text-slate-100">{label}</div><div className="text-[11px] text-slate-400">{hint}</div>
        </button>)}
    </div>

    {sp.mode === 'natural' && <div className="space-y-2 rounded-lg border border-slate-800 p-2.5">
      {!sp.supported && <p className="text-amber-300">Natural voices need a Mac with Apple Silicon. The system voices are used.</p>}
      {sp.supported && !sp.installed && !running && <>
        <p className="text-slate-400">One-time download: the voice engine (mlx-audio, about 500 MB), Kokoro for English (330 MB) and OmniVoice for Polish and 21 more languages (about 2 GB). It runs on this Mac's GPU, nothing leaves the Mac. Until then the system voices speak.</p>
        <button className="os-action" onClick={() => void install()}><Download size={13}/> Install natural voices</button>
      </>}
      {running && <div className="flex items-center gap-2 text-cyan-200"><Loader2 size={13} className="animate-spin"/> {sp.job.step}… this can take a few minutes.</div>}
      {sp.job.state === 'failed' && <>
        <p className="text-rose-300">{sp.job.error}</p>
        {sp.installed && <button className="os-action" onClick={() => void install()}><Download size={13}/> Repair natural voices</button>}
      </>}
      {sp.job.state === 'done' && !running && sp.job.step && <p className="text-emerald-300">{sp.job.step}</p>}
      {sp.installed && <>
        <div className="flex items-center gap-2">
          <span className="w-16 shrink-0 text-slate-400">English</span>
          <select className={sel} value={sp.en_engine ?? 'kokoro'} onChange={e => void save({ en_engine: e.target.value })}>
            {Object.entries(sp.en_engines ?? { kokoro: 'Kokoro' }).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </select>
          {(sp.en_engine ?? 'kokoro') !== 'kokoro' && <PlayBtn k={'en:' + sp.en_engine} lang="en" opts={{ natural: true, engine: sp.en_engine }}/>}
          {(sp.en_engine === 'omnivoice' || sp.en_engine === 'higgs') && <VoiceBtn code="en"/>}
        </div>
        {sample === 'en' && (sp.en_engine === 'omnivoice' || sp.en_engine === 'higgs') && <VoiceSample lang="en" label="English"/>}
        {(sp.en_engine ?? 'kokoro') === 'kokoro' && <div className="flex items-center gap-2">
          <span className="w-16 shrink-0 text-slate-400">Voice</span>
          <select className={sel} value={sp.en_voice} onChange={e => void save({ en_voice: e.target.value })}>
            {Object.entries(sp.en_voices).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </select>
          <PlayBtn k={'en:' + sp.en_voice} lang="en" opts={{ natural: true, voice: sp.en_voice, engine: 'kokoro' }}/>
        </div>}
        {(sp.en_engine ?? 'kokoro') === 'omnivoice' && !sp.languages.en?.downloaded && <p className="text-amber-300">OmniVoice is not downloaded yet.</p>}
        {(sp.en_engine ?? 'kokoro') === 'omnivoice' && <p className="text-slate-500">The 11 English voices (Heart, Bella, Nova, Michael, George…) come with Kokoro: pick Kokoro above to choose one.</p>}
        {sp.multi_engines && <div className="flex items-center gap-2">
          <span className="w-16 shrink-0 text-slate-400">Others</span>
          <select className={sel} value={sp.multi_engine ?? 'omnivoice'} onChange={e => void save({ multi_engine: e.target.value })}>
            {Object.entries(sp.multi_engines).map(([id, label]) => <option key={id} value={id} disabled={(id === 'higgs' && !(sp.higgs?.downloaded && sp.higgs?.licensed)) || (id === 'matcha' && !sp.matcha?.downloaded)}>{label}</option>)}
          </select>
        </div>}
        {sp.multi_engine === 'matcha' && sp.matcha && <div className="flex items-center gap-2">
          <span className="w-16 shrink-0 text-slate-400">Polish</span>
          <select className={sel} value={sp.matcha.voice} onChange={e => void save({ matcha_voice: e.target.value })}>
            {Object.entries(sp.matcha.voices).map(([id, label]) => <option key={id} value={id}>Matcha: {label}</option>)}
          </select>
          <PlayBtn k={'pl:matcha:' + sp.matcha.voice} lang="pl" opts={{ natural: true, engine: 'matcha' }}/>
        </div>}
        {sp.matcha && !sp.matcha.downloaded && !running && <div className="space-y-2 rounded-md border border-emerald-800/60 bg-emerald-500/5 p-2">
          <div className="font-medium text-slate-100">Optional: Matcha-TTS PL, the fastest Polish voice</div>
          <p className="text-slate-400">Made only for Polish: the first words come in about a tenth of a second. A woman's and a man's voice, about {sp.matcha.size_gb} GB. Other languages keep OmniVoice.</p>
          <p className="text-slate-500">Licence: {sp.matcha.license} (free to use, also commercially). <a className="underline" href={sp.matcha.url} target="_blank" rel="noreferrer">Model page</a></p>
          <button className="os-action" onClick={() => void installMatcha()}><Download size={13}/> Download Matcha-TTS PL ({sp.matcha.size_gb} GB)</button>
        </div>}
        {sp.higgs && !(sp.higgs.downloaded && sp.higgs.licensed) && !running && <div className="space-y-2 rounded-md border border-violet-800/60 bg-violet-500/5 p-2">
          <div className="font-medium text-slate-100">Optional: Higgs TTS 3 by Boson AI</div>
          <p className="text-slate-400">The most natural voice for Polish and 100+ other languages. A {sp.higgs.size_gb} GB download; while it speaks it uses about as much memory, and it frees itself after 10 minutes of silence. OmniVoice stays as the fallback.</p>
          <p className="text-amber-200/90">Licence: {sp.higgs.license}. Personal and research use only; using it in a product or for business needs a commercial licence from Boson AI. <a className="underline" href={sp.higgs.url} target="_blank" rel="noreferrer">Model page</a></p>
          <label className="flex items-start gap-2"><input type="checkbox" className="mt-0.5" checked={accept} onChange={e => setAccept(e.target.checked)}/>
            <span>I accept this licence and use Higgs only non-commercially.</span></label>
          <button className="os-action" disabled={!accept} onClick={() => void installHiggs()}><Download size={13}/> Download Higgs TTS 3 ({sp.higgs.size_gb} GB)</button>
        </div>}
        {chosen.filter(c => c !== 'en').map(c => <div key={c} className="space-y-2"><div className="flex items-center gap-2">
          <span className="w-16 shrink-0 text-slate-400">{sp.languages[c].label.split(' ')[0]}</span>
          <span className="min-w-0 flex-1 truncate text-slate-200">{sp.languages[c].label}{!sp.languages[c].downloaded && <span className="text-amber-300"> · not downloaded</span>}</span>
          {copies(sp.languages[c].label) && <VoiceBtn code={c}/>}
          {sp.languages[c].downloaded && <PlayBtn k={c} lang={c} opts={{ natural: true }}/>}
          <button type="button" className="text-slate-500 hover:text-rose-300" title="Remove this language" onClick={() => void save({ languages: chosen.filter(x => x !== c) })}><X size={12}/></button>
        </div>
        {sp.fallbacks?.[c] && <p className="rounded-md border border-amber-800/60 bg-amber-500/5 p-2 text-amber-200">
          {sp.fallbacks[c].engine} did not speak, so another voice spoke instead. Reason: {sp.fallbacks[c].error}</p>}
        {sample === c && copies(sp.languages[c].label) && <VoiceSample lang={c} label={sp.languages[c].label.split(' ')[0]}/>}
        </div>)}
        <div className="flex items-center gap-2">
          <span className="w-16 shrink-0 text-slate-400">Add</span>
          <select className={sel} value="" onChange={e => e.target.value && void save({ languages: [...chosen, e.target.value] })}>
            <option value="">Another language…</option>
            {Object.entries(sp.languages).filter(([k, v]) => !v.chosen && k !== 'en').map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
          </select>
        </div>
        {missing.length > 0 && !running && <button className="os-action" onClick={() => void install()}><Download size={13}/> Download {missing.map(c => sp.languages[c].label).join(', ')}</button>}
        <label className="flex items-center gap-2">
          <span className="w-16 shrink-0 text-slate-400">Speed</span>
          <input type="range" min={0.8} max={1.3} step={0.05} value={speed} className="flex-1" onChange={e => setSpeed(Number(e.target.value))}
            onPointerUp={() => void save({ speed })} onKeyUp={() => void save({ speed })}/>
          <span className="w-10 text-right tabular-nums">{speed.toFixed(2)}×</span>
        </label>
        <p className="text-[11px] text-slate-500">Speed works for English. OmniVoice copies the voice and accent of the best macOS voice of that language, so a Premium voice makes it better. Languages without a natural voice use the system voice.</p>
      </>}
    </div>}

    <div className="space-y-2 rounded-lg border border-slate-800 p-2.5">
      <div className="text-[11px] font-medium uppercase tracking-wide text-slate-500">System voices{sp.mode === 'natural' && sp.installed ? ' (used for other languages)' : ''}</div>
      {(['en', 'pl'] as const).map(code => <div key={code} className="flex items-center gap-2">
        <span className="w-16 shrink-0 text-slate-400">{code === 'en' ? 'English' : 'Polish'}</span>
        <select className={sel} value={sysPicked(code)} onChange={e => { localStorage.setItem(`laios.voice.${code}`, e.target.value); force(x => x + 1) }}>
          {sysFor(code).map(v => <option key={v.name} value={v.name}>{v.name}{/premium|enhanced/i.test(v.name) ? ' ★' : ''}</option>)}
          {!sysFor(code).length && <option value="">No voice installed</option>}
        </select>
        <PlayBtn k={'sys:' + code} lang={code} opts={{ system: sysPicked(code) }}/>
      </div>)}
      <p className="text-[11px] leading-relaxed text-slate-500">Better system voices are free: System Settings › Accessibility › Spoken Content › System voice › Manage Voices…, download a voice marked Premium or Enhanced (★), then pick it here.</p>
    </div>
    {error && <p className="text-rose-300">{error}</p>}
  </div>
}

// ---- Talk mode -------------------------------------------------------------------

type TalkState = 'starting' | 'setup' | 'listening' | 'hearing' | 'transcribing' | 'reconnecting' | 'paused' | 'thinking' | 'speaking' | 'error'
type Turn = { role: 'user' | 'assistant', text: string }

// An open Talk survives a page reload (the app restarting, a proxy reconnecting): it is
// kept in this tab's sessionStorage and reopens paused, with the same conversation.
const TALK_KEY = 'laios-talk'
type SavedTalk = { conv: string | null, turns: Turn[], engine: string, at: number }
function savedTalk(): SavedTalk | null {
  try {
    const t = JSON.parse(sessionStorage.getItem(TALK_KEY) || 'null') as SavedTalk | null
    return t && Date.now() - t.at < 10 * 60 * 1000 ? t : null
  } catch { return null }
}
/** True when a Talk was open in this tab a moment ago (the page reloaded under it). */
/** Phrases like "scroll down" run on the Mac at once. Returns what was done, or null. */
async function instantCommand(text: string): Promise<string | null> {
  if (text.length > 60) return null
  try {
    const r = await call('/mac-control/command', { method: 'POST', body: JSON.stringify({ text }) })
    return r.matched ? String(r.text) : null
  } catch { return null }        // not an admin, or Mac control is not there
}

export function talkToResume() { return savedTalk() !== null }

// Who it is (the assistant's name from Settings) is added by the gateway.
const VOICE_PROMPT = 'You are in a spoken conversation: your answer will be read aloud. Answer in the language the user speaks, '
  + 'briefly and naturally, usually in one to three sentences. No markdown, lists, tables, emojis or code unless asked. '
  + 'If live web results are given, use them but do not read out links or source numbers.'

const LABEL: Record<TalkState, string> = {
  starting: 'Starting the microphone…', setup: 'Voice input needs a one-time setup', listening: 'Listening… just talk',
  hearing: 'Hearing you…', transcribing: 'Understanding…', reconnecting: 'Reconnecting…', paused: 'Connection lost. Tap to continue', thinking: 'Thinking…', speaking: 'Speaking… talk to interrupt', error: 'Something went wrong',
}

type EngineLite = { id: string, name: string, family: string, available: boolean }
type Timing = { stt: number, llm: number, voice: number, total: number }
const SLOW_START = new Set(['claude_code', 'codex', 'antigravity', 'grok'])
const sec = (ms: number) => `${(ms / 1000).toFixed(1)} s`

export function TalkMode({ provider, engineName, masking, onClose, onOpenConversation }: {
  provider: string, engineName: string, masking?: string, onClose: () => void, onOpenConversation?: (id: string) => void,
}) {
  const [state, setStateRaw] = useState<TalkState>('starting')
  const [turns, setTurns] = useState<Turn[]>([])
  const [partial, setPartial] = useState('')
  const [note, setNote] = useState('')
  const [error, setError] = useState('')
  const [muted, setMuted] = useState(false)
  const [level, setLevel] = useState(0)
  const [st, setSt] = useVoiceStatus(state === 'setup')
  const [vs, setVs] = useState<VoiceStatus | null>(null)
  const [panel, setPanel] = useState(false)
  const [engines, setEngines] = useState<EngineLite[]>([])
  const [engine, setEngine] = useState(provider)
  const [timing, setTiming] = useState<Timing | null>(null)
  const stateRef = useRef<TalkState>('starting')
  const mic = useRef<MicStream | null>(null)
  const speaker = useRef(new Speaker())
  const abort = useRef<AbortController | null>(null)
  const conv = useRef<string | null>(null)
  const mutedRef = useRef(false)
  const engineRef = useRef(provider)
  const clock = useRef({ end: 0, stt: 0, first: 0, audio: 0 })
  const setState = (s: TalkState) => { stateRef.current = s; setStateRaw(s) }

  useEffect(() => { mutedRef.current = muted }, [muted])
  useEffect(() => { engineRef.current = engine }, [engine])
  useEffect(() => {
    call('/router/settings').then(r => setEngines((r.engines ?? []) as EngineLite[])).catch(() => {})
  }, [])

  const interrupt = () => {
    speaker.current.stop()
    abort.current?.abort()
    abort.current = null
  }

  const ask = async (text: string, lang: string | null) => {
    setTurns(t => [...t, { role: 'user', text }])
    setState('thinking'); setNote(''); setPartial('')
    const sp = speaker.current
    sp.reset()
    if (lang) sp.lang = lang
    sp.onStart = () => {
      const c = clock.current
      if (!c.audio && c.end) {
        c.audio = performance.now()
        setTiming({ stt: c.stt - c.end, llm: (c.first || c.audio) - c.stt, voice: c.first ? c.audio - c.first : 0, total: c.audio - c.end })
      }
      if (stateRef.current === 'thinking') setState('speaking')
    }
    sp.onIdle = () => {
      if (sp.problem) setNote(`Natural voice: ${sp.problem}. The system voice spoke instead.`)
      if (stateRef.current === 'speaking' || stateRef.current === 'thinking') { if (!abort.current) setState('listening') }
    }
    const ctrl = new AbortController()
    abort.current = ctrl
    const prov = engineRef.current
    let answer = ''
    try {
      await ensureSession()
      if (!conv.current) {
        const c = await call('/ai/conversations', { method: 'POST', body: JSON.stringify({ model: prov === 'auto' ? 'auto' : prov, title: 'Voice: ' + text.slice(0, 60) }) }).catch(() => null)
        conv.current = c?.id ?? null
      }
      const body = JSON.stringify({
        provider: prov, model: null, conversation_id: conv.current, masking: masking ?? 'default', stream: true,
        messages: [{ role: 'user', content: text }], system_prompt: VOICE_PROMPT, temperature: 0.6, max_tokens: 1024, reasoning: 'off', voice: true,
      })
      // The answer starts streaming within seconds (the engine's words follow); no headers in 30 s = dead connection.
      // The engine (or the last turn) may be busy for a moment: wait and try again, never drop the turn.
      let r: Response | null = null
      for (let attempt = 0; ; attempt++) {
        r = await retryOnce(() => fetchWithin('/api/v1/ai/chat', {
          method: 'POST', signal: ctrl.signal, headers: { 'Content-Type': 'application/json' }, body,
        }, 30000, 'The engine'), () => setState('reconnecting'), ctrl.signal)
        if (r.status !== 409 || attempt >= 15) break
        if (attempt === 1) setNote('The engine is finishing something else. One moment…')
        await new Promise(done => setTimeout(done, 1000))
        if (ctrl.signal.aborted) throw new DOMException('Aborted', 'AbortError')
      }
      if (stateRef.current === 'reconnecting') setState('thinking')
      if (!r.ok || !r.body) {
        const d = await r.json().catch(() => ({}))
        throw new Error(typeof d.detail === 'string' ? d.detail : `Request failed (${r.status})`)
      }
      const reader = r.body.getReader()
      const dec = new TextDecoder()
      let buf = ''
      for (;;) {
        const { done, value } = await readWithin(reader)
        if (done) break
        buf += dec.decode(value, { stream: true }).replace(/\r\n/g, '\n')
        let i: number
        while ((i = buf.indexOf('\n\n')) !== -1) {
          const block = buf.slice(0, i)
          buf = buf.slice(i + 2)
          const lines = block.split('\n')
          const ev = lines.find(l => l.startsWith('event:'))?.slice(6).trim()
          const payload = lines.filter(l => l.startsWith('data:')).map(l => l.slice(5).trimStart()).join('\n')
          if (!payload || payload === '[DONE]') continue
          const obj = JSON.parse(payload)
          if (ev === 'research') { setNote(obj.text); continue }
          if (ev === 'gateway_error') throw new Error(obj.error || 'The engine stopped with an error')
          if (ev) continue
          for (const ch of obj.choices ?? []) {
            const d = ch.delta?.content
            if (d) {
              if (!clock.current.first) clock.current.first = performance.now()
              answer += d; setPartial(answer); setNote(''); sp.feed(d)
            }
          }
        }
      }
      abort.current = null
      sp.flush()
      if (!answer.trim()) { setNote('The engine gave no answer.'); setState('listening') }
    } catch (e) {
      abort.current = null
      if (ctrl.signal.aborted) { /* interrupted by the user */ } else {
        setNote(err(e))
        setState('listening')
      }
    } finally {
      if (answer.trim()) setTurns(t => [...t, { role: 'assistant', text: answer.trim() }])
      setPartial('')
    }
  }

  const heard = async (wav: Blob | null, ms: number) => {
    if (!wav || ms < 300) { setState('listening'); return }
    clock.current = { end: performance.now(), stt: 0, first: 0, audio: 0 }
    setState('transcribing')
    try {
      const h = await transcribeFull(wav, undefined, () => setState('reconnecting'))
      clock.current.stt = performance.now()
      if (!h.text) { setState('listening'); return }
      const cmd = await instantCommand(h.text)
      if (cmd) {                          // "scroll down": done already, no model needed
        setTurns(t => [...t, { role: 'user', text: h.text }, { role: 'assistant', text: cmd }])
        setState('listening')
        return
      }
      void ask(h.text, langTag(h.language))
    } catch (e) { setNote(err(e)); setState('listening') }
  }

  const begin = async () => {
    setError('')
    try {
      const s: VoiceStatus = await call('/ai/voice')
      setVs(s); setSpeechPrefs(s.speech)
      if (!s.ready) { setSt(s); setState('setup'); return }
      warmVoice(Object.entries(s.speech?.languages ?? {}).filter(([, v]) => v.chosen).map(([k]) => k))
      const m = new MicStream()
      await m.start()
      mic.current = m
      const vad = new Vad(
        () => {
          const now = stateRef.current
          if (now === 'speaking' || now === 'thinking') interrupt()     // barge-in
          m.record(true)
          setState('hearing')
        },
        ms => { void heard(m.take(), ms) },
        700)
      m.onChunk = (_c, rms) => {
        setLevel(rms)
        if (mutedRef.current) return
        const now = stateRef.current
        if (now === 'transcribing' || now === 'reconnecting') return
        vad.feed(rms, 2048 / m.rate * 1000, now === 'speaking')
      }
      setState('listening')
    } catch (e) { setError(micError(e)); setState('error') }
  }

  useEffect(() => {
    const saved = savedTalk()
    if (saved) {                         // the page reloaded during a Talk: pick it up again
      conv.current = saved.conv
      setTurns(saved.turns)
      if (saved.engine) setEngine(saved.engine)
      setState('paused')
    } else void begin()
    return () => { interrupt(); mic.current?.stop() }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  useEffect(() => { if (state === 'setup' && st?.ready) void begin() }, [st?.ready, state])  // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    try { sessionStorage.setItem(TALK_KEY, JSON.stringify({ conv: conv.current, turns: turns.slice(-12), engine, at: Date.now() })) } catch { /* private mode */ }
  }, [turns, engine])
  const end = () => { interrupt(); mic.current?.stop(); try { sessionStorage.removeItem(TALK_KEY) } catch { /* ignore */ } onClose() }
  const orb = state === 'speaking' ? 'from-indigo-400 to-fuchsia-500' : state === 'hearing' ? 'from-emerald-300 to-cyan-400'
    : state === 'thinking' || state === 'transcribing' || state === 'reconnecting' ? 'from-amber-300 to-indigo-400' : 'from-cyan-400 to-indigo-500'
  const scale = state === 'hearing' || state === 'listening' ? 1 + Math.min(level * 10, 0.35) : 1
  const last = turns.slice(-4)
  const usable = engines.filter(e => e.available || e.id === engine)
  const current = engines.find(e => e.id === engine)
  const slow = current ? SLOW_START.has(current.family) : false
  const fastest = engines.find(e => e.available && e.family === 'local')
  const voiceLabel = vs?.speech?.active ? 'natural voice' : 'system voice'

  return <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/85 backdrop-blur-sm sm:p-4">
    {/* a phone gets the whole screen, like a call */}
    <div className="relative flex h-[100dvh] w-full max-w-xl flex-col items-center justify-center gap-4 overflow-y-auto border-slate-800 bg-slate-900/95 px-5 pb-[max(1.5rem,env(safe-area-inset-bottom))] pt-[max(3.5rem,env(safe-area-inset-top))] shadow-2xl sm:h-auto sm:max-h-[96dvh] sm:justify-start sm:rounded-3xl sm:border sm:bg-slate-900/90 sm:p-8">
      <button className="absolute right-4 top-4 text-slate-500 hover:text-slate-200" title="Close" onClick={end}><X size={18}/></button>
      <button className={`absolute left-4 top-4 ${panel ? 'text-cyan-300' : 'text-slate-500 hover:text-slate-200'}`} title="Voice settings" onClick={() => setPanel(p => !p)}><Settings2 size={18}/></button>
      <div className="flex max-w-full flex-wrap items-center justify-center gap-2 px-6 text-xs text-slate-400">
        <AudioLines size={14} className="text-cyan-300"/> Talking with
        {usable.length > 1
          ? <select className="max-w-full rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-100" value={engine} onChange={e => setEngine(e.target.value)}>
            {!engines.some(e => e.id === engine) && <option value={engine}>{engineName}</option>}
            {provider === 'auto' && engine !== 'auto' && <option value="auto">Auto (best engine for each question)</option>}
            {usable.map(e => <option key={e.id} value={e.id} disabled={!e.available}>{e.name}{e.family === 'local' ? ' · on this Mac, fastest' : SLOW_START.has(e.family) ? ' · slower start' : ''}</option>)}
          </select>
          : <b className="text-slate-200">{engineName}</b>}
      </div>
      {slow && <div className="max-w-md text-center text-[11px] text-amber-200/90">
        {current?.name} starts a program for every answer, which adds about 3 to 5 seconds before it speaks.
        {fastest && <> For quick back and forth <button className="text-cyan-300 underline-offset-2 hover:underline" onClick={() => setEngine(fastest.id)}>switch to {fastest.name}</button>.</>}
      </div>}
      {panel && vs && <div className="w-full rounded-xl border border-slate-800 bg-slate-950/60 p-4">
        <VoicePanel st={vs} onChange={s => { setVs(s); setSpeechPrefs(s.speech) }}/>
      </div>}
      <div className="relative grid h-36 w-36 place-items-center">
        <div className={`absolute inset-0 rounded-[36px] bg-gradient-to-br ${orb} opacity-30 blur-2xl transition-all duration-300 ${state === 'speaking' || state === 'thinking' ? 'animate-pulse' : ''}`}/>
        {/* DashX mark: the square changes colour with the state, the X turns while it thinks */}
        <div className={`grid h-28 w-28 place-items-center rounded-[28px] bg-gradient-to-br ${orb} shadow-[0_0_60px_rgba(99,102,241,.45)] ring-1 ring-white/15 transition-[transform,background-color] duration-150`}
          style={{ transform: `scale(${scale})` }} role="img" aria-label="DashX">
          <svg viewBox="0 0 64 64" className={`h-20 w-20 ${state === 'thinking' || state === 'transcribing' || state === 'reconnecting' || state === 'starting' ? 'animate-[spin_2.4s_linear_infinite]' : ''}`}
            style={state === 'speaking' ? { transform: `scale(${1 + Math.min(level * 8, 0.18)})` } : undefined}>
            <path d="M21 21 L43 43 M43 21 L21 43" stroke="#fff" strokeWidth="8" strokeLinecap="round"/>
          </svg>
        </div>
      </div>
      <div className="text-sm font-medium text-slate-100">{muted ? 'Microphone muted' : LABEL[state]}</div>
      {note && <div className="flex items-center gap-1.5 text-center text-xs text-cyan-200"><Globe size={12} className="shrink-0"/> {note}</div>}
      {state === 'paused' && <button className="os-primary" onClick={() => { setNote(''); void begin() }}><Mic size={15}/> Continue the conversation</button>}
      {state === 'setup' && st && <div className="w-full rounded-xl border border-slate-800 bg-slate-950/50 p-4"><VoiceSetup st={st} onChange={setSt}/></div>}
      {error && <p className="text-center text-xs text-rose-300">{error}</p>}
      <div className="max-h-56 w-full space-y-2 overflow-y-auto text-sm">
        {last.map((t, i) => <div key={i} className={t.role === 'user' ? 'text-right text-slate-300' : 'text-slate-100'}>
          <span className={`inline-block max-w-[90%] rounded-2xl px-3 py-1.5 ${t.role === 'user' ? 'bg-indigo-500/20' : 'bg-slate-800/80'}`}>{t.text}</span></div>)}
        {partial && <div className="text-slate-100"><span className="inline-block max-w-[90%] rounded-2xl bg-slate-800/80 px-3 py-1.5">{partial}</span></div>}
      </div>
      {timing && <div className="flex flex-wrap items-center justify-center gap-x-3 gap-y-1 text-[11px] text-slate-400" title="From the end of your sentence to the first sound of the answer">
        <Gauge size={12} className="text-slate-500"/>
        <span>Understood <b className="text-slate-200">{sec(timing.stt)}</b></span>
        <span>Engine's first words <b className={timing.llm > 2500 ? 'text-amber-300' : 'text-slate-200'}>{sec(timing.llm)}</b></span>
        {timing.voice > 0 && <span>{voiceLabel} <b className="text-slate-200">{sec(timing.voice)}</b></span>}
        <span>Total <b className={timing.total > 3500 ? 'text-amber-300' : 'text-emerald-300'}>{sec(timing.total)}</b></span>
      </div>}
      <div className="flex items-center gap-3">
        <button className={`grid h-12 w-12 place-items-center rounded-full border ${muted ? 'border-amber-600 bg-amber-500/20 text-amber-200' : 'border-slate-700 text-slate-200 hover:border-slate-500'}`}
          title={muted ? 'Unmute' : 'Mute the microphone'} onClick={() => setMuted(m => !m)}>{muted ? <MicOff size={18}/> : <Mic size={18}/>}</button>
        {(state === 'speaking' || state === 'thinking') && <button className="grid h-12 w-12 place-items-center rounded-full border border-slate-700 text-slate-200 hover:border-slate-500" title="Stop the answer" onClick={() => { interrupt(); setState('listening') }}><Square size={16}/></button>}
        <button className="grid h-12 w-12 place-items-center rounded-full bg-rose-600 text-white hover:bg-rose-500" title="End the conversation" onClick={end}><PhoneOff size={18}/></button>
      </div>
      <p className="text-center text-[11px] leading-relaxed text-slate-500">Speech recognition and the natural voices run on this Mac. With speakers instead of headphones the app needs you to speak a little louder to interrupt it.
        {conv.current && onOpenConversation && <> <button className="text-indigo-300 hover:text-indigo-200" onClick={() => { end(); onOpenConversation(conv.current!) }}>Open this conversation in Ask AI</button></>}</p>
    </div>
  </div>
}
