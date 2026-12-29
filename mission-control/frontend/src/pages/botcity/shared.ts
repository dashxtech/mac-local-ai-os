// Shared by the classic (SVG) and the 3D Bot City views.

// ---- types --------------------------------------------------------------------

export type Room = { id: string, name: string, kind: 'office' | 'conference' | 'lounge', x: number, y: number, w: number, h: number, color: string }
export type Look = { color: string, accessory: string }
export type Layout = { rooms: Room[], assignments: Record<string, string>, appearance: Record<string, Look> }
export type Pt = { x: number, y: number }
export type Step = { id: number, task_id: string, agent_id: string, task: string, kind: string, at: string, text: string, tool?: string }
export type CityAgent = {
  id: string, name: string, role: string, kind: string, provider: string, status: string,
  task: { id: string, title: string, status: string, steps: number, max_steps?: number, started_at?: string } | null,
  queued?: { id: string, title: string, status: string }[],
  queue: number, approvals: number, last: Step | null, look: Look, room: string, desk: Pt,
  mac?: { app: string, doing: string } | null,   // controls an app on the Mac right now
}
export type Group = { id: string, kind: string, title: string, agents: string[] }
export type City = {
  grid: { w: number, h: number }, layout: Layout, agents: CityAgent[], collaborations: Group[],
  activity: Step[], counts: Record<string, number>, queue: number, pending_approvals: number,
  accessories: string[], colors: string[], conference_seats: Record<string, Pt[]>,
}
export type Approval = { id: string, task_id: string, agent_id: string, tool: string, args: Record<string, unknown>, reason: string }


export const BRIEFING_MS = 20000

/** Neon accent of a room: same hue, bright and saturated. */
export function accent(hex: string) {
  const n = parseInt(hex.slice(1), 16)
  const [r, g, b] = [(n >> 16) & 255, (n >> 8) & 255, n & 255].map(v => v / 255)
  const mx = Math.max(r, g, b), mn = Math.min(r, g, b)
  let h = 0
  if (mx !== mn) {
    const d = mx - mn
    h = mx === r ? ((g - b) / d + (g < b ? 6 : 0)) : mx === g ? (b - r) / d + 2 : (r - g) / d + 4
    h *= 60
  }
  return `hsl(${Math.round(h)} 90% 64%)`
}
export function hash(s: string) { let h = 7; for (const ch of s) h = (h * 31 + ch.charCodeAt(0)) >>> 0; return h }

export const STATUS: Record<string, { label: string, color: string }> = {
  running: { label: 'Working', color: '#22c55e' },
  waiting_approval: { label: 'Awaiting approval', color: '#f59e0b' },
  waiting: { label: 'Waiting for team', color: '#38bdf8' },
  queued: { label: 'Queued', color: '#a78bfa' },
  idle: { label: 'Idle', color: '#64748b' },
  paused: { label: 'Paused', color: '#94a3b8' },
  disabled: { label: 'Disabled', color: '#475569' },
}

