// Plain-English text for values the backend keeps in machine form
// (cron schedules, numbers that arrive as floats).

const DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']

function at(h: string, m: string) {
  return `${h.padStart(2, '0')}:${m.padStart(2, '0')}`
}

function dayList(field: string) {
  if (field === '1-5') return 'Weekdays'
  if (field === '0,6' || field === '6,0') return 'Weekends'
  const parts = field.split(',').map(d => DAYS[Number(d) % 7]).filter(Boolean)
  if (!parts.length) return null
  return 'Every ' + (parts.length === 1 ? parts[0] : parts.slice(0, -1).join(', ') + ' and ' + parts[parts.length - 1])
}

/** "0 8 * * *" -> "Every day at 08:00". Unusual schedules keep the cron text. */
export function describeCron(expr: string | null | undefined): string {
  const raw = (expr ?? '').trim()
  if (!raw) return 'Manual only'
  const f = raw.split(/\s+/)
  if (f.length !== 5) return `Custom schedule (${raw})`
  const [min, hour, dom, mon, dow] = f
  const num = (s: string) => /^\d+$/.test(s)
  const step = (s: string) => /^\*\/(\d+)$/.exec(s)?.[1]
  if (mon === '*' && dom === '*' && dow === '*') {
    if (min === '*' && hour === '*') return 'Every minute'
    const m = step(min)
    if (m && hour === '*') return `Every ${m} minutes`
    if (num(min) && hour === '*') return min === '0' ? 'Every hour' : `Every hour at :${min.padStart(2, '0')}`
    const h = step(hour)
    if (h && num(min)) return `Every ${h} hours` + (min !== '0' ? ` at :${min.padStart(2, '0')}` : '')
    if (num(min) && num(hour)) return `Every day at ${at(hour, min)}`
    if (num(min) && /^\d+(,\d+)+$/.test(hour)) return 'Every day at ' + hour.split(',').map(h2 => at(h2, min)).join(', ')
  }
  if (mon === '*' && dom === '*' && num(min) && num(hour)) {
    const days = dayList(dow)
    if (days) return `${days} at ${at(hour, min)}`
  }
  if (mon === '*' && dow === '*' && num(dom) && num(min) && num(hour)) {
    return `Monthly on day ${dom} at ${at(hour, min)}`
  }
  return `Custom schedule (${raw})`
}

/** 85.0 -> "85", 3.14159 -> "3.14". */
export function fmtNum(v: unknown, digits = 2): string {
  const n = typeof v === 'number' ? v : Number(v)
  if (!Number.isFinite(n)) return String(v ?? '')
  if (Number.isInteger(n)) return n.toLocaleString()
  return n.toLocaleString(undefined, { maximumFractionDigits: digits })
}

/** snake_case / camelCase key -> "Snake case". */
export function labelOf(key: string): string {
  const s = key.replace(/[_-]+/g, ' ').replace(/([a-z])([A-Z])/g, '$1 $2').trim().toLowerCase()
  return s ? s[0].toUpperCase() + s.slice(1) : key
}

// ---- schedule helper: friendly presets <-> cron ----------------------------
export type Sched = { mode: 'daily' | 'weekdays' | 'minutes' | 'hourly' | 'cron', time: string, minutes: number, cron: string }
export function parseCron(c: string): Sched {
  const base = { time: '08:00', minutes: 30, cron: c }
  let m = c.match(/^(\d{1,2}) (\d{1,2}) \* \* (\*|1-5)$/)
  if (m) return { ...base, mode: m[3] === '*' ? 'daily' : 'weekdays', time: `${m[2].padStart(2, '0')}:${m[1].padStart(2, '0')}` }
  m = c.match(/^\*\/(\d+) \* \* \* \*$/)
  if (m) return { ...base, mode: 'minutes', minutes: +m[1] }
  if (/^\d{1,2} \* \* \* \*$/.test(c)) return { ...base, mode: 'hourly' }
  return { ...base, mode: 'cron' }
}
export function toCron(s: Sched) {
  const [h, mi] = s.time.split(':').map(x => String(+x))
  if (s.mode === 'daily') return `${mi} ${h} * * *`
  if (s.mode === 'weekdays') return `${mi} ${h} * * 1-5`
  if (s.mode === 'minutes') return `*/${Math.max(1, Math.min(59, s.minutes))} * * * *`
  if (s.mode === 'hourly') return '0 * * * *'
  return s.cron
}

