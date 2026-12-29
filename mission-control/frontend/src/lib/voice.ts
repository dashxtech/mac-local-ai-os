// Voice: microphone -> 16 kHz WAV -> local Whisper on the Mac, and answers
// read aloud with natural neural voices made on this Mac (Kokoro / OmniVoice via
// /ai/voice/speak) or the system voices (speechSynthesis, offline on macOS).
// Also a simple voice activity detector for the hands-free Talk mode.
import { ensureSession } from './session'

export type VoiceStatus = {
  supported: boolean, installed: boolean, ready: boolean, model: string, models: Record<string, string>,
  language: string, model_downloaded: boolean,
  job: { state: 'idle' | 'running' | 'done' | 'failed', step: string, error: string | null }, log: string[],
  speech: SpeechStatus,
}

export type SpeechStatus = {
  mode: 'natural' | 'system', installed: boolean, supported: boolean, active: boolean,
  en_voice: string, en_voices: Record<string, string>, en_engine: 'kokoro' | 'omnivoice' | 'higgs', en_engines: Record<string, string>, speed: number,
  multi_engine?: 'omnivoice' | 'higgs' | 'matcha', multi_engines?: Record<string, string>,
  fallbacks?: Record<string, { engine: string, error: string, at: number }>,
  matcha?: { size_gb: number, license: string, url: string, voice: string, voices: Record<string, string>, downloaded: boolean },
  higgs?: { size_gb: number, license: string, url: string, licensed: boolean, downloaded: boolean },
  languages: Record<string, { label: string, chosen: boolean, downloaded: boolean }>,
  job: { state: 'idle' | 'running' | 'done' | 'failed', step: string, error: string | null }, log: string[],
  worker: { running: boolean, loaded: string[] },
}

/** Which languages get the natural voice right now (set from the voice status). */
const natural = { on: false, langs: new Set<string>(), voice: '' as string }

export function setSpeechPrefs(st: SpeechStatus | null | undefined) {
  natural.on = !!st?.active
  natural.langs = new Set(Object.entries(st?.languages ?? {}).filter(([, v]) => v.downloaded).map(([k]) => k))
}

export function naturalFor(lang: string) {
  return natural.on && natural.langs.has(lang.slice(0, 2).toLowerCase())
}

const RATE = 16000

export function encodeWav(chunks: Float32Array[], inRate: number): Blob {
  let len = 0
  for (const c of chunks) len += c.length
  const all = new Float32Array(len)
  let o = 0
  for (const c of chunks) { all.set(c, o); o += c.length }
  const ratio = inRate / RATE
  const outLen = Math.floor(all.length / ratio)
  const pcm = new Int16Array(outLen)
  for (let i = 0; i < outLen; i++) {
    // average the samples that fall into this output sample (simple low-pass)
    const a = Math.floor(i * ratio), b = Math.min(all.length, Math.floor((i + 1) * ratio))
    let s = 0
    for (let j = a; j < b; j++) s += all[j]
    const v = Math.max(-1, Math.min(1, b > a ? s / (b - a) : all[a] ?? 0))
    pcm[i] = v < 0 ? v * 0x8000 : v * 0x7fff
  }
  const buf = new ArrayBuffer(44 + pcm.length * 2)
  const dv = new DataView(buf)
  const str = (off: number, s: string) => { for (let i = 0; i < s.length; i++) dv.setUint8(off + i, s.charCodeAt(i)) }
  str(0, 'RIFF'); dv.setUint32(4, 36 + pcm.length * 2, true); str(8, 'WAVE'); str(12, 'fmt ')
  dv.setUint32(16, 16, true); dv.setUint16(20, 1, true); dv.setUint16(22, 1, true)
  dv.setUint32(24, RATE, true); dv.setUint32(28, RATE * 2, true); dv.setUint16(32, 2, true); dv.setUint16(34, 16, true)
  str(36, 'data'); dv.setUint32(40, pcm.length * 2, true)
  new Int16Array(buf, 44).set(pcm)
  return new Blob([buf], { type: 'audio/wav' })
}

export type Heard = { text: string, language: string | null, seconds: number, took: number }

/** Raised when a request got no answer in time (a proxy on the way, e.g. DashX,
 * silently dropped the idle connection). The caller retries once on a fresh one. */
export class Timeout extends Error {
  constructor(what: string) { super(`${what} got no answer in time`) }
}

/** fetch with a deadline for the response headers; an outer signal still cancels it. */
export async function fetchWithin(url: string, init: RequestInit, ms: number, what: string): Promise<Response> {
  const ctrl = new AbortController()
  const outer = init.signal
  const stop = () => ctrl.abort()
  if (outer) { if (outer.aborted) ctrl.abort(); else outer.addEventListener('abort', stop, { once: true }) }
  let timedOut = false
  const timer = setTimeout(() => { timedOut = true; ctrl.abort() }, ms)
  try {
    return await fetch(url, { ...init, signal: ctrl.signal, cache: 'no-store' })
  } catch (e) {
    if (timedOut) throw new Timeout(what)
    throw e
  } finally {
    clearTimeout(timer)
    outer?.removeEventListener('abort', stop)
  }
}

/** Try once more on a fresh connection when the first try timed out or the connection broke. */
export async function retryOnce<T>(fn: () => Promise<T>, onRetry?: () => void, signal?: AbortSignal): Promise<T> {
  try {
    return await fn()
  } catch (e) {
    if (signal?.aborted) throw e
    if (!(e instanceof Timeout) && !(e instanceof TypeError)) throw e    // TypeError = network error in fetch
    onRetry?.()
    return await fn()
  }
}

/** reader.read() that gives up when nothing (not even a server keepalive, sent every
 * 15 s) arrived for `ms`: the connection died on the way. */
export async function readWithin<T>(reader: ReadableStreamDefaultReader<T>, ms = 45000): Promise<ReadableStreamReadResult<T>> {
  let stalled = false
  const timer = setTimeout(() => { stalled = true; void reader.cancel().catch(() => {}) }, ms)
  try {
    const r = await reader.read()
    if (stalled) throw new Error('The connection dropped while the engine was answering. Please ask again.')
    return r
  } finally {
    clearTimeout(timer)
  }
}

export async function transcribeFull(wav: Blob, signal?: AbortSignal, onRetry?: () => void): Promise<Heard> {
  await ensureSession()
  // 10 s plus the length of the recording (16 kHz, 16-bit mono WAV).
  const ms = 10000 + Math.round(wav.size / 32)
  const r = await retryOnce(() => fetchWithin('/api/v1/ai/voice/transcribe',
    { method: 'POST', body: wav, signal, headers: { 'Content-Type': 'audio/wav' } }, ms, 'Speech recognition'), onRetry, signal)
  const d = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : `Speech recognition failed (${r.status})`)
  return { text: String(d.text ?? '').trim(), language: d.language ?? null, seconds: d.seconds ?? 0, took: d.took ?? 0 }
}

export async function transcribe(wav: Blob, signal?: AbortSignal): Promise<string> {
  return (await transcribeFull(wav, signal)).text
}

/** One sentence in a natural voice (WAV from this Mac). null = no natural voice. */
export async function fetchSpeech(text: string, lang: string, signal?: AbortSignal, voice?: string, engine?: string): Promise<Blob | null> {
  const r = await retryOnce(() => fetchWithin('/api/v1/ai/voice/speak', {
    method: 'POST', signal, headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, lang, ...(voice ? { voice } : {}), ...(engine ? { engine } : {}) }),
  }, 20000, 'The voice'), undefined, signal)
  if (r.status === 404) return null
  if (!r.ok) {
    const d = await r.json().catch(() => ({}))
    throw new Error(typeof d.detail === 'string' ? d.detail : `The voice failed (${r.status})`)
  }
  return await r.blob()
}

/** Start loading Whisper and the voices before the first question. */
export function warmVoice(languages: string[] = ['en', 'pl']) {
  void ensureSession().then(() => fetch('/api/v1/ai/voice/warm', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ languages }),
  })).catch(() => {})
}

export function micError(e: unknown) {
  const name = e instanceof DOMException ? e.name : ''
  if (name === 'NotAllowedError') return 'The browser blocked the microphone. Allow it in the address bar (or System Settings › Privacy › Microphone) and try again.'
  if (name === 'NotFoundError') return 'No microphone found.'
  if (!window.isSecureContext) return 'The microphone works only over https or on this Mac (127.0.0.1).'
  return e instanceof Error ? e.message : String(e)
}

/** Microphone stream with level metering, recording and voice detection. */
export class Mic {
  private ctx: AudioContext | null = null
  private stream: MediaStream | null = null
  private node: ScriptProcessorNode | null = null
  private recording: Float32Array[] | null = null
  private pre: Float32Array[] = []
  rate = 48000
  onChunk: ((chunk: Float32Array, rms: number) => void) | null = null

  async start() {
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
    })
    this.ctx = new AudioContext()
    this.rate = this.ctx.sampleRate
    const src = this.ctx.createMediaStreamSource(this.stream)
    this.node = this.ctx.createScriptProcessor(2048, 1, 1)
    this.node.onaudioprocess = ev => {
      const data = new Float32Array(ev.inputBuffer.getChannelData(0))
      let sum = 0
      for (let i = 0; i < data.length; i++) sum += data[i] * data[i]
      const rms = Math.sqrt(sum / data.length)
      if (this.recording) this.recording.push(data)
      else { this.pre.push(data); if (this.pre.length > 8) this.pre.shift() }   // ~0.35 s pre-roll
      this.onChunk?.(data, rms)
    }
    src.connect(this.node)
    this.node.connect(this.ctx.destination)
  }

  record(withPreRoll = false) { this.recording = withPreRoll ? [...this.pre] : [] }

  take(): Blob | null {
    const rec = this.recording
    this.recording = null
    this.pre = []
    if (!rec || !rec.length) return null
    return encodeWav(rec, this.rate)
  }

  get isRecording() { return this.recording !== null }

  stop() {
    this.node?.disconnect()
    this.stream?.getTracks().forEach(t => t.stop())
    void this.ctx?.close()
    this.ctx = null; this.stream = null; this.node = null; this.recording = null
  }
}

/** Energy-based voice activity detector with an adaptive noise floor. */
export class Vad {
  floor = 0.004
  private loud = 0
  private quiet = 0
  speaking = false
  speechMs = 0
  private onStart: () => void
  private onEnd: (ms: number) => void
  endSilenceMs: number
  constructor(onStart: () => void, onEnd: (ms: number) => void, endSilenceMs = 900) {
    this.onStart = onStart
    this.onEnd = onEnd
    this.endSilenceMs = endSilenceMs
  }

  feed(rms: number, chunkMs: number, strict = false) {
    if (!this.speaking) this.floor = this.floor * 0.97 + Math.min(rms, 0.05) * 0.03
    const thr = Math.max(this.floor * (strict ? 5 : 3), strict ? 0.03 : 0.012)
    if (rms > thr) {
      this.loud += chunkMs
      this.quiet = 0
      if (!this.speaking && this.loud >= (strict ? 250 : 120)) {
        this.speaking = true
        this.speechMs = this.loud
        this.onStart()
      } else if (this.speaking) this.speechMs += chunkMs
    } else {
      this.loud = Math.max(0, this.loud - chunkMs)
      if (this.speaking) {
        this.quiet += chunkMs
        this.speechMs += chunkMs
        if (this.quiet >= this.endSilenceMs) {
          this.speaking = false
          const ms = this.speechMs - this.quiet
          this.quiet = 0; this.loud = 0
          this.onEnd(ms)
        }
      }
    }
  }

  reset() { this.speaking = false; this.loud = 0; this.quiet = 0; this.speechMs = 0 }
}

// ---- speaking ----------------------------------------------------------------

const PL = /[ąćęłńóśźż]|\b(jest|nie|się|jak|czy|dla|jutro|dzisiaj|pogoda|proszę|dziękuję|cześć|tak)\b/i

export function guessLang(text: string) {
  return PL.test(text) ? 'pl-PL' : 'en-US'
}

/** Whisper's language code -> a speech language tag. */
export function langTag(code: string | null | undefined) {
  const c = (code ?? '').toLowerCase().slice(0, 2)
  const tags: Record<string, string> = { en: 'en-US', pl: 'pl-PL', de: 'de-DE', fr: 'fr-FR', es: 'es-ES', it: 'it-IT', pt: 'pt-PT', nl: 'nl-NL', sv: 'sv-SE', no: 'nb-NO', fi: 'fi-FI' }
  return tags[c] ?? null
}

export function speakable(text: string) {
  return text
    .replace(/```[\s\S]*?```/g, ' (code in the chat) ')
    .replace(/`([^`]+)`/g, '$1')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, '')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/\[(\d+)\]/g, '')
    .replace(/^\s{0,3}#{1,6}\s+/gm, '')
    .replace(/^\s*[-*+]\s+/gm, '')
    .replace(/[*_~>|]/g, '')
    .replace(/https?:\/\/\S+/g, '')
    .replace(/\s+/g, ' ')
    .trim()
}

if (typeof speechSynthesis !== 'undefined') {
  // Chrome loads the voice list later
  speechSynthesis.getVoices()
  speechSynthesis.addEventListener?.('voiceschanged', () => speechSynthesis.getVoices())
}

export function voices(): SpeechSynthesisVoice[] {
  return typeof speechSynthesis === 'undefined' ? [] : speechSynthesis.getVoices()
}

export function pickVoice(lang: string, preferred?: string | null) {
  const all = voices()
  if (preferred) {
    const v = all.find(x => x.name === preferred && x.lang.slice(0, 2) === lang.slice(0, 2))
    if (v) return v
  }
  const same = all.filter(v => v.lang.replace('_', '-').toLowerCase().startsWith(lang.slice(0, 2).toLowerCase()))
  // Premium/Enhanced Siri-like voices sound best; then local voices
  return same.find(v => /premium|enhanced|siri/i.test(v.name)) ?? same.find(v => v.localService) ?? same[0] ?? null
}

export function speechSupported() {
  return typeof window !== 'undefined' && 'speechSynthesis' in window
}

type Item = { text: string, lang: string, audio: Promise<Blob | null> | null }

/** Speaks streamed text sentence by sentence while it is still arriving.
 *  Natural voices: every sentence is made on the Mac as soon as it is
 *  complete (so the next one is ready while the current one plays). */
export class Speaker {
  private buf = ''
  private items: Item[] = []
  private playing = false
  private stopped = false
  private spoke = false
  private abort = new AbortController()
  private audio: HTMLAudioElement | null = null
  private systemQueue = 0
  private gen = 0
  lang: string | null = null
  rate = 1.05
  /** last problem with the natural voice (it then falls back to the system voice) */
  problem = ''
  onIdle: (() => void) | null = null
  onStart: (() => void) | null = null

  get speaking() { return this.playing || this.items.length > 0 || this.systemQueue > 0 }

  feed(delta: string) {
    if (this.stopped) return
    this.buf += delta
    // speak every finished sentence; keep the unfinished rest
    for (;;) {
      let m = this.buf.match(/^([\s\S]*?[.!?…:;](?=\s)|[\s\S]*?\n\n)/)
      // the very first words: don't wait for the end of a long sentence
      if (!m && !this.spoke && this.buf.length > 60) m = this.buf.match(/^([\s\S]{20,}?,)(?=\s)/)
      if (!m || m[0].trim().length < 2) break
      // don't cut inside a code block
      if ((m[0].match(/```/g) ?? []).length % 2 === 1) break
      this.say(m[0])
      this.buf = this.buf.slice(m[0].length)
    }
  }

  flush() {
    if (this.buf.trim()) this.say(this.buf)
    this.buf = ''
    if (!this.speaking) this.onIdle?.()
  }

  say(text: string) {
    const t = speakable(text)
    if (!t || this.stopped) return
    const lang = this.lang ?? guessLang(t)
    this.lang = lang
    this.spoke = true
    const audio = naturalFor(lang)
      ? fetchSpeech(t, lang, this.abort.signal).catch(e => {
        if (!this.stopped) this.problem = e instanceof Error ? e.message : String(e)
        return null
      })
      : null
    this.items.push({ text: t, lang, audio })
    if (!this.playing) void this.pump()
  }

  private async pump() {
    const gen = this.gen
    this.playing = true
    while (this.items.length && gen === this.gen) {
      const it = this.items[0]
      const blob = it.audio ? await it.audio : null
      if (gen !== this.gen) return
      if (blob) await this.playBlob(blob)
      else await this.systemSay(it.text, it.lang)
      if (gen !== this.gen) return
      this.items.shift()
    }
    this.playing = false
    if (!this.buf.trim()) this.onIdle?.()
  }

  private playBlob(blob: Blob) {
    return new Promise<void>(resolve => {
      const url = URL.createObjectURL(blob)
      const a = new Audio(url)
      this.audio = a
      const done = () => { URL.revokeObjectURL(url); if (this.audio === a) this.audio = null; resolve() }
      a.onended = done
      a.onerror = done
      a.onpause = () => { if (this.stopped || this.audio !== a) done() }
      a.play().then(() => this.onStart?.()).catch(done)
    })
  }

  private systemSay(text: string, lang: string) {
    return new Promise<void>(resolve => {
      if (!speechSupported()) { resolve(); return }
      const u = new SpeechSynthesisUtterance(text)
      const v = pickVoice(lang, localStorage.getItem(`laios.voice.${lang.slice(0, 2)}`))
      if (v) u.voice = v
      u.lang = v?.lang ?? lang
      u.rate = this.rate
      this.systemQueue++
      u.onstart = () => this.onStart?.()
      u.onend = u.onerror = () => { this.systemQueue = Math.max(0, this.systemQueue - 1); resolve() }
      speechSynthesis.speak(u)
    })
  }

  stop() {
    this.stopped = true
    this.gen++
    this.playing = false
    this.buf = ''
    this.items = []
    this.abort.abort()
    this.abort = new AbortController()
    if (this.audio) { this.audio.pause(); this.audio = null }
    this.systemQueue = 0
    if (speechSupported()) speechSynthesis.cancel()
  }

  reset() {
    this.stop()
    this.stopped = false
    this.spoke = false
    this.playing = false
    this.lang = null
    this.problem = ''
  }
}

let current: Speaker | null = null

/** Read one finished answer aloud (the speaker buttons). Calling again stops. */
export function readAloud(text: string, onDone?: () => void): boolean {
  if (current?.speaking) { current.stop(); current = null; return false }
  const sp = new Speaker()
  current = sp
  sp.onIdle = () => { if (current === sp) current = null; onDone?.() }
  sp.feed(text + ' ')
  sp.flush()
  return true
}

const SAMPLES: Record<string, string> = {
  en: "Hi! This is how I sound when we talk. Ask me anything.",
  pl: 'Cześć! Tak brzmię, kiedy rozmawiamy. Zapytaj mnie o cokolwiek.',
  de: 'Hallo! So klinge ich, wenn wir uns unterhalten.', fr: 'Bonjour ! Voici ma voix quand nous parlons.',
  es: '¡Hola! Así sueno cuando hablamos.', it: 'Ciao! Ecco come suono quando parliamo.',
  pt: 'Olá! É assim que eu soo quando conversamos.', nl: 'Hoi! Zo klink ik als we praten.',
  sv: 'Hej! Så här låter jag när vi pratar.', no: 'Hei! Slik høres jeg ut når vi snakker.', fi: 'Hei! Tältä kuulostan, kun puhumme.',
}

let preview: { stop: () => void } | null = null
let previewCtx: AudioContext | null = null

/** Safari plays sound only when it starts inside the click. The sample comes seconds
 * later, so an AudioContext is woken up in the click and the sample plays through it. */
function wakeAudio(): AudioContext | null {
  try {
    const AC = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
    if (!AC) return null
    previewCtx ??= new AC()
    if (previewCtx.state === 'suspended') void previewCtx.resume()
    const b = previewCtx.createBuffer(1, 1, 22050), src = previewCtx.createBufferSource()
    src.buffer = b; src.connect(previewCtx.destination); src.start(0)
    return previewCtx
  } catch { return null }
}

async function playSample(blob: Blob, ctx: AudioContext | null) {
  if (ctx) {
    try {
      if (ctx.state === 'suspended') await ctx.resume()
      const buf = await ctx.decodeAudioData(await blob.arrayBuffer())
      const src = ctx.createBufferSource()
      src.buffer = buf; src.connect(ctx.destination); src.start(0)
      preview = { stop: () => { try { src.stop() } catch { /* already ended */ } } }
      return
    } catch { /* fall back to an audio element */ }
  }
  const url = URL.createObjectURL(blob)
  const a = new Audio(url)
  a.onended = () => URL.revokeObjectURL(url)
  preview = { stop: () => a.pause() }
  try { await a.play() } catch (e) {
    throw new Error(e instanceof DOMException && e.name === 'NotAllowedError'
      ? 'The browser blocked the sound. Click Test again.' : (e as Error).message)
  }
}

/** Play a sample sentence: natural voice (optionally a given English voice) or a system voice. */
export async function previewVoice(lang: string, opts: { natural?: boolean, voice?: string, system?: string, engine?: string } = {}) {
  preview?.stop()
  if (speechSupported()) speechSynthesis.cancel()
  const code = lang.slice(0, 2)
  const text = SAMPLES[code] ?? SAMPLES.en
  if (opts.natural) {
    const ctx = wakeAudio()      // still inside the click
    await ensureSession()
    const t0 = performance.now()
    const blob = await fetchSpeech(text, code, undefined, opts.voice, opts.engine)
    if (!blob) throw new Error('No natural voice for this language')
    const ms = Math.round(performance.now() - t0)
    await playSample(blob, ctx)
    return ms
  }
  const u = new SpeechSynthesisUtterance(text)
  const v = voices().find(x => x.name === opts.system) ?? pickVoice(langTag(code) ?? lang)
  if (v) u.voice = v
  u.lang = v?.lang ?? lang
  speechSynthesis.speak(u)
  return 0
}
