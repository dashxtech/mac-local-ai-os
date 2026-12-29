// Phase 7 (168): Bot City - an isometric office that mirrors the real Agent Runtime state.
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { MacApproval } from '../components/MacApproval'
import { Readable } from '../components/Readable'
import type { ReactNode } from 'react'
import {
  Box as Cube, Building2, CheckCircle2, LayoutGrid, Eye, EyeOff, Pause, Play, Plus, RefreshCw, RotateCcw,
  Save, Send, Settings, Trash2, X, XCircle,
} from 'lucide-react'
import { authStatus, ensureSession } from '../lib/session'
import { accent, BRIEFING_MS, hash, STATUS } from './botcity/shared'
import type { Approval, City, CityAgent, Layout, Pt, Room } from './botcity/shared'
import { usePoll } from '../lib/api'
import { More } from '../components/More'

const BotCity3D = lazy(() => import('./botcity/BotCity3D'))
const VIEW_KEY = 'laios.botcity.view'

async function call(path: string, init: RequestInit = {}) {
  await ensureSession()
  const r = await fetch('/api/v1' + path, {
    ...init, cache: 'no-store',
    headers: init.body ? { 'Content-Type': 'application/json' } : {},
  })
  if (r.status === 204) return {}
  const data = await r.json().catch(() => ({}))
  if (!r.ok) {
    const d = data.detail
    throw new Error(typeof d === 'string' ? d : Array.isArray(d) ? d.map((x: { msg: string }) => x.msg).join('; ') : `HTTP ${r.status}`)
  }
  return data
}

// ---- 168A: isometric projection -------------------------------------------------

const TW = 40, TH = 20, WALL = 38
const iso = (x: number, y: number, z = 0) => ({ sx: (x - y) * TW / 2, sy: (x + y) * TH / 2 - z })
const pts = (list: [number, number, number?][]) =>
  list.map(([x, y, z]) => { const p = iso(x, y, z ?? 0); return `${p.sx},${p.sy}` }).join(' ')

function shade(hex: string, f: number) {
  const n = parseInt(hex.slice(1), 16)
  const c = [(n >> 16) & 255, (n >> 8) & 255, n & 255].map(v => Math.max(0, Math.min(255, Math.round(v * f))))
  return '#' + c.map(v => v.toString(16).padStart(2, '0')).join('')
}
const HAIR = ['#3b2314', '#0f0f10', '#7c4a1e', '#d6a85c', '#9ca3af', '#6b2f1a']
const SKIN = ['#fcd9b6', '#f1c27d', '#e0ac69', '#c68642', '#8d5524']

/** An isometric box with its back-top corner at (x, y). */
function Box({ x, y, w, d, h, z = 0, color, glow, stroke }: { x: number, y: number, w: number, d: number, h: number, z?: number, color: string, glow?: string, stroke?: string }) {
  const sw = stroke ? 0.6 : 0
  return <g stroke={stroke} strokeWidth={sw} strokeLinejoin="round">
    <polygon points={pts([[x, y + d, z], [x + w, y + d, z], [x + w, y + d, z + h], [x, y + d, z + h]])} fill={shade(color, 0.78)}/>
    <polygon points={pts([[x + w, y, z], [x + w, y + d, z], [x + w, y + d, z + h], [x + w, y, z + h]])} fill={shade(color, 0.6)}/>
    <polygon points={pts([[x, y, z + h], [x + w, y, z + h], [x + w, y + d, z + h], [x, y + d, z + h]])} fill={glow ?? color}/>
  </g>
}

/** Matrix that maps local (u along the x-axis in tiles, v up in px) onto a wall or the +x face of an object. */
const onXWall = (x: number, y: number, z: number) => { const o = iso(x, y, z); return `matrix(${TW / 2} ${TH / 2} 0 -1 ${o.sx} ${o.sy})` }
/** +x face seen from the viewer: u runs left to right (towards smaller y), starting at yEnd. */
const onPlusXFace = (x: number, yEnd: number, z: number) => { const o = iso(x, yEnd, z); return `matrix(${TW / 2} ${-TH / 2} 0 -1 ${o.sx} ${o.sy})` }

// ---- doors and walking paths ---------------------------------------------------

type Door = { side: 'top' | 'bottom' | 'left' | 'right', out: Pt, in: Pt }

function roomAt(rooms: Room[], p: Pt) {
  return rooms.find(r => p.x >= r.x && p.x < r.x + r.w && p.y >= r.y && p.y < r.y + r.h)
}

/** The door is on the first side that opens onto free floor (a corridor). */
function doorOf(r: Room, rooms: Room[], gw: number, gh: number): Door {
  // offices: desks stand in columns x+1, x+4, x+7 with chairs right of them, so x+3 is a free aisle
  const mx = r.kind === 'conference' ? r.x + 1 : r.kind === 'office' ? r.x + 3 : r.x + Math.floor(r.w / 2)
  const my = r.y + Math.floor(r.h / 2)
  const cands: Door[] = [
    { side: 'bottom', out: { x: mx, y: r.y + r.h }, in: { x: mx, y: r.y + r.h - 1 } },
    { side: 'top', out: { x: mx, y: r.y - 1 }, in: { x: mx, y: r.y } },
    { side: 'right', out: { x: r.x + r.w, y: my }, in: { x: r.x + r.w - 1, y: my } },
    { side: 'left', out: { x: r.x - 1, y: my }, in: { x: r.x, y: my } },
  ]
  return cands.find(c => c.out.x >= 0 && c.out.y >= 0 && c.out.x < gw && c.out.y < gh && !roomAt(rooms, c.out)) ?? cands[0]
}

function blockedTiles(city: City) {
  const s = new Set<string>()
  for (const r of city.layout.rooms) {
    if (r.kind === 'office') for (const d of deskTiles(r)) s.add(`${d.x},${d.y}`)
    if (r.kind === 'conference') {
      const cx = r.x + r.w / 2, cy = r.y + r.h / 2
      for (let x = Math.floor(cx - 1.4); x <= Math.floor(cx + 1.4); x++)
        for (let y = Math.floor(cy - 0.8); y <= Math.floor(cy + 0.8); y++) s.add(`${x},${y}`)
    }
    if (r.kind === 'lounge') { s.add(`${r.x},${r.y + 1}`); s.add(`${r.x},${r.y + 2}`) }
  }
  return s
}

/** A* over floor tiles. Walls can only be crossed through doors. */
function route(city: City, from: Pt, to: Pt): Pt[] {
  const rooms = city.layout.rooms, gw = city.grid.w, gh = city.grid.h
  const t0 = { x: Math.round(from.x), y: Math.round(from.y) }, t1 = { x: Math.round(to.x), y: Math.round(to.y) }
  const doors = Object.fromEntries(rooms.map(r => [r.id, doorOf(r, rooms, gw, gh)]))
  const blocked = blockedTiles(city)
  const key = (p: Pt) => `${p.x},${p.y}`
  const ok = (a: Pt, b: Pt) => {
    if (b.x < 0 || b.y < 0 || b.x >= gw || b.y >= gh) return false
    if (blocked.has(key(b)) && key(b) !== key(t1)) return false
    const ra = roomAt(rooms, a), rb = roomAt(rooms, b)
    if (ra?.id === rb?.id) return true
    const pass = (r: Room | undefined, inside: Pt, outside: Pt) => !!r && key(doors[r.id].in) === key(inside) && key(doors[r.id].out) === key(outside)
    if (ra && !rb) return pass(ra, a, b)
    if (!ra && rb) return pass(rb, b, a)
    return false
  }
  const open = new Map<string, { p: Pt, g: number, f: number }>([[key(t0), { p: t0, g: 0, f: 0 }]])
  const came = new Map<string, string>(), done = new Set<string>()
  let found = false, guard = 0
  while (open.size && guard++ < 4000) {
    let best: { p: Pt, g: number, f: number } | null = null
    for (const n of open.values()) if (!best || n.f < best.f) best = n
    const cur = best!
    const ck = key(cur.p)
    open.delete(ck); done.add(ck)
    if (ck === key(t1)) { found = true; break }
    for (const [dx, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
      const np = { x: cur.p.x + dx, y: cur.p.y + dy }, nk = key(np)
      if (done.has(nk) || !ok(cur.p, np)) continue
      const g = cur.g + 1
      const prev = open.get(nk)
      if (!prev || g < prev.g) {
        open.set(nk, { p: np, g, f: g + Math.abs(np.x - t1.x) + Math.abs(np.y - t1.y) })
        came.set(nk, ck)
      }
    }
  }
  if (!found) return [to]
  const tiles: Pt[] = []
  for (let k: string | undefined = key(t1); k && k !== key(t0); k = came.get(k)) {
    const [x, y] = k.split(',').map(Number); tiles.unshift({ x, y })
  }
  // keep only corners so the walk looks natural
  const out: Pt[] = []
  for (let i = 0; i < tiles.length; i++) {
    const a = i ? tiles[i - 1] : t0, b = tiles[i], c = tiles[i + 1]
    if (!c || (b.x - a.x) !== (c.x - b.x) || (b.y - a.y) !== (c.y - b.y)) out.push(b)
  }
  out.push(to)
  return out
}

// ---- 168B: office furniture -----------------------------------------------------

function Plant({ x, y, s = 1 }: { x: number, y: number, s?: number }) {
  const b = iso(x, y, 0)
  return <g transform={`translate(${b.sx} ${b.sy}) scale(${s})`}>
    <ellipse rx="6" ry="3" fill="#000" opacity="0.35"/>
    <path d="M-4.5 0 V-9 A4.5 2 0 0 1 4.5 -9 V0 A4.5 2 0 0 1 -4.5 0 Z" fill="#e2e8f0"/>
    <ellipse cy="-9" rx="4.5" ry="2" fill="#cbd5e1"/>
    <ellipse cy="-9" rx="4.5" ry="2" fill="none" stroke="#5eead4" strokeWidth="0.6" opacity="0.8"/>
    <path d="M0 -9 C-7 -14 -8 -22 -3 -27 C-3 -20 -1 -15 0 -9 Z" fill="#16a34a"/>
    <path d="M0 -9 C6 -13 9 -20 5 -26 C3 -19 1 -14 0 -9 Z" fill="#22c55e"/>
    <path d="M0 -9 C-1 -17 1 -26 0 -31 C3 -24 2 -16 0 -9 Z" fill="#4ade80"/>
  </g>
}

function RoomSign({ room }: { room: Room }) {
  // holographic label floating above the back wall
  const ac = accent(room.color)
  const cx = room.x + room.w / 2
  const p = iso(cx, room.y, WALL + 16)
  const w = room.name.length * 6.6 + 26
  const icon = room.kind === 'conference' ? '◆' : room.kind === 'lounge' ? '☕' : '●'
  return <g pointerEvents="none" transform={`translate(${p.sx} ${p.sy})`}>
    <line x1="0" y1="8" x2="0" y2="16" stroke={ac} strokeWidth="1" opacity="0.6"/>
    <rect x={-w / 2} y="-8" width={w} height="16" rx="8" fill="#020617" fillOpacity="0.82" stroke={ac} strokeWidth="1.2" filter="url(#glow)"/>
    <text textAnchor="middle" y="3.8" fontSize="10.5" fontWeight="700" letterSpacing="0.4" fill="#f8fafc">
      <tspan fill={ac} fontSize="8">{icon} </tspan>{room.name}</text>
  </g>
}

function RoomView({ room, door, busy, selected, editing, onPick }: {
  room: Room, door: Door, busy: boolean, selected: boolean, editing: boolean, onPick: () => void,
}) {
  const { x, y, w, h, color } = room
  const ac = accent(color)
  const floor = shade(color, 0.62)
  const grid = []
  for (let i = 1; i < w; i++) grid.push(<polyline key={'gx' + i} points={pts([[x + i, y], [x + i, y + h]])} stroke={ac} strokeWidth="0.5" opacity="0.07"/>)
  for (let j = 1; j < h; j++) grid.push(<polyline key={'gy' + j} points={pts([[x, y + j], [x + w, y + j]])} stroke={ac} strokeWidth="0.5" opacity="0.07"/>)
  const c = iso(x + w / 2, y + h / 2)
  const glass = (a: [number, number], b: [number, number], k: string) => <polygon key={k}
    points={pts([[a[0], a[1], 0], [b[0], b[1], 0], [b[0], b[1], WALL], [a[0], a[1], WALL]])} fill={`url(#glass-${room.id})`}/>
  const mullX = [], mullY = []
  for (let i = 2; i < w; i += 2) mullX.push(<polyline key={'mx' + i} points={pts([[x + i, y + 0.01, 0], [x + i, y + 0.01, WALL]])} stroke={ac} strokeWidth="0.7" opacity="0.25"/>)
  for (let j = 2; j < h; j += 2) mullY.push(<polyline key={'my' + j} points={pts([[x + 0.01, y + j, 0], [x + 0.01, y + j, WALL]])} stroke={ac} strokeWidth="0.7" opacity="0.25"/>)
  return <g onClick={editing ? onPick : undefined} style={{ cursor: editing ? 'pointer' : 'default' }}>
    <defs>
      <linearGradient id={`glass-${room.id}`} x1="0" y1="0" x2="0" y2="1">
        <stop offset="0" stopColor={ac} stopOpacity="0.22"/><stop offset="0.55" stopColor={shade(color, 0.9)} stopOpacity="0.55"/>
        <stop offset="1" stopColor={shade(color, 0.5)} stopOpacity="0.95"/>
      </linearGradient>
      <radialGradient id={`floor-${room.id}`} cx="0.5" cy="0.5" r="0.6">
        <stop offset="0" stopColor={ac} stopOpacity="0.16"/><stop offset="1" stopColor={ac} stopOpacity="0"/>
      </radialGradient>
    </defs>
    <polygon points={pts([[x, y], [x + w, y], [x + w, y + h], [x, y + h]])} fill={floor}/>
    <ellipse cx={c.sx} cy={c.sy} rx={(w + h) * TW / 4} ry={(w + h) * TH / 4} fill={`url(#floor-${room.id})`}/>
    {grid}
    {room.kind === 'lounge' && <polygon points={pts([[x + 1.4, y + 1.2], [x + w - 0.6, y + 1.2], [x + w - 0.6, y + h - 1.2], [x + 1.4, y + h - 1.2]])} fill={ac} opacity="0.10" stroke={ac} strokeOpacity="0.35"/>}
    {room.kind === 'conference' && <polygon points={pts([[x + 1.2, y + 1.8], [x + w - 1.2, y + 1.8], [x + w - 1.2, y + h - 1.2], [x + 1.2, y + h - 1.2]])} fill={ac} opacity="0.08" stroke={ac} strokeOpacity="0.3"/>}
    {/* floor outline LED */}
    <polygon points={pts([[x, y], [x + w, y], [x + w, y + h], [x, y + h]])} fill="none"
      stroke={selected ? '#facc15' : ac} strokeWidth={selected ? 2.5 : 1.2} opacity={selected ? 1 : 0.55} filter="url(#glow)"/>

    {/* back walls: frosted glass with mullions and an LED strip on top */}
    {glass([x, y], [x + w, y], 'wx')}
    {glass([x, y], [x, y + h], 'wy')}
    {mullX}{mullY}
    <polyline points={pts([[x, y + h, WALL], [x, y, WALL], [x + w, y, WALL]])} fill="none" stroke={ac} strokeWidth="2" filter="url(#glow)"/>
    <polyline points={pts([[x, y + h, 1], [x, y, 1], [x + w, y, 1]])} fill="none" stroke={ac} strokeWidth="1.2" opacity="0.7"/>
    {busy && <polyline points={pts([[x + 0.3, y + 0.02, 6], [x + w - 0.3, y + 0.02, 6]])} stroke="#22c55e" strokeWidth="2.2" filter="url(#glow)"/>}

    {/* wall display with live bars (offices) */}
    {room.kind === 'office' && <g>
      <polygon points={pts([[x + 0.4, y + 0.03, 12], [x + 2.2, y + 0.03, 12], [x + 2.2, y + 0.03, 30], [x + 0.4, y + 0.03, 30]])} fill="#020617" stroke={ac} strokeWidth="0.8" strokeOpacity="0.7"/>
      <g transform={onXWall(x + 0.4, y + 0.04, 12)}>
        {[0.25, 0.55, 0.85, 1.15, 1.45].map((u, i) => { const hh = 3 + ((hash(room.id) >>> (i * 3)) % 10)
          return <rect key={i} x={u} y={2} width="0.18" height={hh} fill={i % 2 ? ac : '#e2e8f0'} opacity="0.85"/> })}
        <polyline points="0.2,15 0.6,13 1,14.5 1.4,11 1.7,12" fill="none" stroke="#f472b6" style={{ strokeWidth: 1 }} vectorEffect="non-scaling-stroke"/>
      </g>
      {/* charging pod / water station */}
      <Box x={x + w - 0.85} y={y + 0.25} w={0.5} d={0.5} h={16} color="#e2e8f0"/>
      <polygon points={pts([[x + w - 0.35, y + 0.35, 8], [x + w - 0.35, y + 0.65, 8], [x + w - 0.35, y + 0.65, 13], [x + w - 0.35, y + 0.35, 13]])} fill={ac} filter="url(#glow)"/>
    </g>}

    {/* doors in the back walls: sliding glass, panels open */}
    {door.side === 'top' && <BackDoor along="x" at={door.in.x} fixed={y} color={color}/>}
    {door.side === 'left' && <BackDoor along="y" at={door.in.y} fixed={x} color={color}/>}
  </g>
}

/** Open sliding glass door in a back wall (along x at y=fixed, or along y at x=fixed). */
function BackDoor({ along, at, fixed, color }: { along: 'x' | 'y', at: number, fixed: number, color: string }) {
  const ac = accent(color)
  const P = (u: number, z: number): [number, number, number] => along === 'x' ? [at + u, fixed + 0.02, z] : [fixed + 0.02, at + u, z]
  return <g>
    <polygon points={pts([P(0.08, 0), P(0.92, 0), P(0.92, DOOR_H), P(0.08, DOOR_H)])} fill="#020617"/>
    <polygon points={pts([P(-0.25, 0), P(0.1, 0), P(0.1, DOOR_H), P(-0.25, DOOR_H)])} fill="#bae6fd" opacity="0.25" stroke={ac} strokeWidth="0.6"/>
    <polygon points={pts([P(0.9, 0), P(1.25, 0), P(1.25, DOOR_H), P(0.9, DOOR_H)])} fill="#bae6fd" opacity="0.25" stroke={ac} strokeWidth="0.6"/>
    <polyline points={pts([P(0.05, DOOR_H + 1), P(0.95, DOOR_H + 1)])} stroke={ac} strokeWidth="2.2" filter="url(#glow)"/>
    <polyline points={pts([P(0.05, 0.5), P(0.95, 0.5)])} stroke={ac} strokeWidth="1.6" opacity="0.9"/>
  </g>
}

const FRONT_LOW = 9, FRONT_GLASS = 27, DOOR_H = 30

function FrontSegment({ a, b, color }: { a: [number, number], b: [number, number], color: string }) {
  const [x0, y0] = a, [x1, y1] = b
  const ac = accent(color)
  return <g>
    <polygon points={pts([[x0, y0, FRONT_LOW], [x1, y1, FRONT_LOW], [x1, y1, FRONT_GLASS], [x0, y0, FRONT_GLASS]])} fill="#e0f2fe" opacity="0.05"/>
    <polyline points={pts([[x0, y0, FRONT_GLASS], [x1, y1, FRONT_GLASS]])} stroke={ac} strokeWidth="1.3" opacity="0.85" filter="url(#glow)"/>
    <polygon points={pts([[x0, y0, 0], [x1, y1, 0], [x1, y1, FRONT_LOW], [x0, y0, FRONT_LOW]])} fill={shade(color, 0.55)} opacity="0.9"/>
    <polyline points={pts([[x0, y0, FRONT_LOW], [x1, y1, FRONT_LOW]])} stroke={ac} strokeWidth="1" opacity="0.6"/>
  </g>
}

function FrontDoor({ room, door }: { room: Room, door: Door }) {
  const ac = accent(room.color)
  // P(u, z): point along the door opening (u 0..1) at height z
  const P = door.side === 'bottom'
    ? (u: number, z: number, dy = 0): [number, number, number] => [door.in.x + u, room.y + room.h + dy, z]
    : (u: number, z: number, dy = 0): [number, number, number] => [room.x + room.w + dy, door.in.y + u, z]
  if (door.side !== 'bottom' && door.side !== 'right') return null
  return <g>
    {/* light strip on the threshold and a soft glow outside */}
    <polygon points={pts([P(0.05, 0, 0.02), P(0.95, 0, 0.02), P(0.95, 0, 0.7), P(0.05, 0, 0.7)])} fill={ac} opacity="0.13"/>
    <polyline points={pts([P(0.05, 0.3), P(0.95, 0.3)])} stroke={ac} strokeWidth="2" filter="url(#glow)"/>
    {/* glass panels slid aside */}
    <polygon points={pts([P(-0.3, FRONT_LOW), P(0.08, FRONT_LOW), P(0.08, DOOR_H), P(-0.3, DOOR_H)])} fill="#bae6fd" opacity="0.2" stroke={ac} strokeWidth="0.6"/>
    <polygon points={pts([P(0.92, FRONT_LOW), P(1.3, FRONT_LOW), P(1.3, DOOR_H), P(0.92, DOOR_H)])} fill="#bae6fd" opacity="0.2" stroke={ac} strokeWidth="0.6"/>
    {/* frame */}
    <polyline points={pts([P(0, 0), P(0, DOOR_H + 2), P(1, DOOR_H + 2), P(1, 0)])} fill="none" stroke={ac} strokeWidth="1.6" filter="url(#glow)"/>
    <circle cx={iso(...P(0.5, DOOR_H + 6)).sx} cy={iso(...P(0.5, DOOR_H + 6)).sy} r="1.8" fill="#4ade80" filter="url(#glow)"/>
  </g>
}

function RoomFront({ room }: { room: Room }) {
  if (room.kind === 'office') return <Plant x={room.x + room.w - 0.45} y={room.y + room.h - 0.45}/>
  if (room.kind === 'conference') return <Plant x={room.x + room.w - 0.5} y={room.y + room.h - 0.5}/>
  return null
}

function Desk({ pt, status, color, t, seed }: { pt: Pt, status: string | null, color: string, t: number, seed: number }) {
  // desk runs along y; the monitor faces +x, so the screen is visible to the viewer
  const on = status === 'running' || status === 'waiting_approval' || status === 'waiting'
  const phase = t / 1000
  const lines = []
  if (status === 'running') {
    for (let i = 0; i < 6; i++) {
      const v = 2 + ((i * 1.7 + phase * 2.2) % 9.5)
      const len = 0.18 + ((seed >>> (i * 3)) % 7) / 14
      const indent = ((seed >>> (i * 2)) % 3) * 0.06
      lines.push(<rect key={i} x={0.08 + indent} y={v} width={Math.min(len, 0.72 - indent)} height="0.9"
        fill={['#67e8f9', '#86efac', '#c4b5fd', '#fde68a'][(i + Math.floor(phase * 2.2 / 1.7)) % 4]} opacity="0.9"/>)
    }
  }
  return <g>
    <Box x={pt.x + 0.02} y={pt.y - 0.15} w={0.08} d={0.08} h={11} color="#334155"/>
    <Box x={pt.x + 0.55} y={pt.y - 0.15} w={0.08} d={0.08} h={11} color="#334155"/>
    <Box x={pt.x + 0.02} y={pt.y + 1.12} w={0.08} d={0.08} h={11} color="#334155"/>
    <Box x={pt.x + 0.55} y={pt.y + 1.12} w={0.08} d={0.08} h={11} color="#334155"/>
    <Box x={pt.x - 0.05} y={pt.y - 0.25} w={0.75} d={1.5} h={1.6} z={10.4} color="#e5e7eb"/>
    <polyline points={pts([[pt.x + 0.7, pt.y - 0.25, 10.4], [pt.x + 0.7, pt.y + 1.25, 10.4]])} stroke={on ? '#22d3ee' : '#64748b'} strokeWidth="1" opacity={on ? 0.9 : 0.5}/>
    {/* monitor */}
    <Box x={pt.x + 0.12} y={pt.y + 0.45} w={0.1} d={0.12} h={3} z={12} color="#334155"/>
    <Box x={pt.x + 0.06} y={pt.y - 0.08} w={0.1} d={1.1} h={13} z={14} color="#1e293b"/>
    <g transform={onPlusXFace(pt.x + 0.16, pt.y + 0.96, 15)}>
      <rect x="0" y="0" width="0.98" height="11" fill={on ? (status === 'waiting_approval' ? '#451a03' : '#082f49') : '#0b1220'}/>
      {status === 'running' && lines}
      {status === 'waiting_approval' && <g fill="#f59e0b" opacity={0.6 + 0.4 * Math.sin(phase * 5)}><rect x="0.45" y="4.5" width="0.09" height="4.5"/><rect x="0.45" y="2" width="0.09" height="1.3"/></g>}
      {status === 'waiting' && [0, 1, 2].map(i => <rect key={i} x={0.3 + i * 0.15} y={5} width="0.08" height="1.4" fill="#38bdf8" opacity={(Math.floor(phase * 3) % 3) === i ? 1 : 0.3}/>)}
    </g>
    {on && <polygon points={pts([[pt.x + 0.17, pt.y - 0.05, 14], [pt.x + 1.3, pt.y - 0.3, 6], [pt.x + 1.3, pt.y + 1.3, 6], [pt.x + 0.17, pt.y + 1.05, 14]])}
      fill={status === 'waiting_approval' ? '#f59e0b' : '#38bdf8'} opacity="0.07"/>}
    {/* keyboard, mouse, mug */}
    <Box x={pt.x + 0.34} y={pt.y + 0.15} w={0.22} d={0.75} h={0.8} z={12} color="#e2e8f0"/>
    {[0, 1, 2].map(r => <polyline key={r} points={pts([[pt.x + 0.38 + r * 0.06, pt.y + 0.2, 12.9], [pt.x + 0.38 + r * 0.06, pt.y + 0.85, 12.9]])} stroke="#94a3b8" strokeWidth="0.6" strokeDasharray="1.2 1"/>)}
    <Box x={pt.x + 0.42} y={pt.y + 1.0} w={0.14} d={0.1} h={0.8} z={12} color="#cbd5e1"/>
    <g transform={(() => { const m = iso(pt.x + 0.25, pt.y - 0.12, 12); return `translate(${m.sx} ${m.sy})` })()}>
      <rect x="-1.8" y="-4.5" width="3.6" height="4.5" rx="1.2" fill="#f8fafc"/><ellipse cy="-4.5" rx="1.8" ry="0.8" fill={color}/>
    </g>
  </g>
}

function ConferenceFurniture({ room, t, presenting }: { room: Room, t: number, presenting: boolean }) {
  const cx = room.x + room.w / 2, cy = room.y + room.h / 2
  const bx0 = cx - 1.7, bx1 = cx + 1.7
  const phase = t / 1000
  // whiteboard drawing that grows while someone presents
  const progress = presenting ? (phase % 14) / 10 : 1
  const strokes: [number, number][][] = [
    [[0.25, 14], [0.9, 14], [0.9, 19], [0.25, 19], [0.25, 14]],
    [[0.9, 16.5], [1.5, 16.5]],
    [[1.5, 13], [2.2, 13], [2.2, 20], [1.5, 20], [1.5, 13]],
    [[2.2, 16.5], [2.6, 16.5]],
    [[2.6, 14.5], [3.2, 18.5]], [[2.6, 18.5], [3.2, 14.5]],
  ]
  const total = strokes.length
  return <g>
    {/* whiteboard on the back wall */}
    <polygon points={pts([[bx0, room.y + 0.03, 5], [bx1, room.y + 0.03, 5], [bx1, room.y + 0.03, 22], [bx0, room.y + 0.03, 22]])} fill="#020617" stroke={accent(room.color)} strokeWidth="1.2" filter="url(#glow)"/>
    <g transform={onXWall(bx0, room.y + 0.04, -4)}>
      {strokes.map((s, i) => {
        const vis = Math.max(0, Math.min(1, progress * total - i))
        if (vis <= 0) return null
        const n = Math.max(2, Math.ceil(s.length * vis))
        return <polyline key={i} points={s.slice(0, n).map(([u, v]) => `${u},${v}`).join(' ')} fill="none"
          stroke={['#22d3ee', '#f472b6', '#a3e635'][i % 3]} strokeWidth="0.06" vectorEffect="non-scaling-stroke" style={{ strokeWidth: 1.4 }}/>
      })}
      {[[0.3, 20.5, '#fde047'], [0.75, 21, '#f9a8d4'], [2.75, 20.5, '#86efac']].map(([u, v, c], i) =>
        <rect key={i} x={u as number} y={v as number} width="0.35" height="3.5" fill={c as string}/>)}
    </g>
    {/* screen on the left wall */}
    <polygon points={pts([[room.x + 0.03, cy - 1, 12], [room.x + 0.03, cy + 1, 12], [room.x + 0.03, cy + 1, 26], [room.x + 0.03, cy - 1, 26]])} fill="#0f172a" stroke="#334155" strokeWidth="1.5"/>
    <polygon points={pts([[room.x + 0.04, cy - 0.85, 13.5], [room.x + 0.04, cy + 0.85, 13.5], [room.x + 0.04, cy + 0.85, 24.5], [room.x + 0.04, cy - 0.85, 24.5]])} fill={presenting ? '#0e7490' : '#0b1220'} opacity={presenting ? 0.85 : 1}/>
  </g>
}

function ConferenceTable({ room }: { room: Room }) {
  const cx = room.x + room.w / 2, cy = room.y + room.h / 2
  return <g>
    {/* table */}
    <Box x={cx - 0.2} y={cy - 0.2} w={0.4} d={0.4} h={10} color="#334155"/>
    <Box x={cx - 1.3} y={cy - 0.65} w={2.6} d={1.3} h={1.4} z={9.6} color="#e2e8f0" stroke="#7dd3fc"/>
    <Box x={cx - 0.35} y={cy - 0.2} w={0.7} d={0.4} h={0.6} z={11} color="#0f172a" glow="#22d3ee"/>
    {[[-0.8, -0.3], [0.6, 0.25], [-0.1, 0.4]].map(([dx, dy], i) =>
      <Box key={i} x={cx + dx} y={cy + dy} w={0.3} d={0.22} h={0.3} z={11} color="#f8fafc"/>)}
  </g>
}

function LoungeFurniture({ room }: { room: Room }) {
  const { x, y, w, h } = room
  return <g>
    {/* sofa along the left wall */}
    <Box x={x + 0.15} y={y + 1.1} w={0.35} d={2.6} h={14} color="#334155"/>
    <Box x={x + 0.5} y={y + 1.1} w={0.75} d={2.6} h={7} color="#475569"/>
    <Box x={x + 0.5} y={y + 0.9} w={0.75} d={0.25} h={10} color="#334155"/>
    <Box x={x + 0.5} y={y + 3.7} w={0.75} d={0.25} h={10} color="#334155"/>
    <Box x={x + 0.6} y={y + 1.4} w={0.25} d={0.5} h={3} z={7} color="#f472b6"/>
    <Box x={x + 0.6} y={y + 2.7} w={0.25} d={0.5} h={3} z={7} color="#22d3ee"/>
    {/* coffee table with cups */}
    <Box x={x + 2.45} y={y + 2.25} w={0.2} d={0.2} h={4} color="#64748b"/>
    <Box x={x + 2} y={y + 1.7} w={1.1} d={1.3} h={1} z={4} color="#f1f5f9" stroke="#7dd3fc"/>
    <Box x={x + 2.3} y={y + 2} w={0.15} d={0.15} h={2} z={5} color="#f8fafc"/>
    <Box x={x + 2.7} y={y + 2.5} w={0.15} d={0.15} h={2} z={5} color="#fca5a5"/>
    {/* coffee counter on the back wall */}
    <Box x={x + w - 2.4} y={y + 0.1} w={2} d={0.6} h={12} color="#e2e8f0"/>
    <Box x={x + w - 2.2} y={y + 0.15} w={0.6} d={0.45} h={9} z={12} color="#111827"/>
    <circle cx={iso(x + w - 1.65, y + 0.6, 17).sx} cy={iso(x + w - 1.65, y + 0.6, 17).sy} r="1.4" fill="#22c55e"/>
    <Box x={x + w - 1.3} y={y + 0.3} w={0.2} d={0.2} h={2} z={12} color="#f8fafc"/>
    <Plant x={x + w - 0.45} y={y + h - 0.5}/>
  </g>
}

// ---- 168C/D: characters and animations -----------------------------------------

function Accessory({ kind, color, back }: { kind: string, color: string, back?: boolean }) {
  switch (kind) {
    case 'headset': return <g><path d="M-7 -31 A7 7 0 0 1 7 -31" stroke="#0f172a" strokeWidth="2" fill="none"/><rect x="-8.5" y="-31" width="3" height="5" rx="1" fill="#0f172a"/><rect x="5.5" y="-31" width="3" height="5" rx="1" fill="#0f172a"/></g>
    case 'cap': return <g><path d="M-7.2 -32 A7.2 6.5 0 0 1 7.2 -32 Z" fill={shade(color, 0.7)}/>{!back && <rect x="0" y="-33" width="10" height="2.5" rx="1" fill={shade(color, 0.6)}/>}</g>
    case 'glasses': return back ? null : <g fill="none" stroke="#0f172a" strokeWidth="1.3"><circle cx="-3" cy="-28.5" r="2.4"/><circle cx="3" cy="-28.5" r="2.4"/><path d="M-0.6 -28.5 H0.6"/></g>
    case 'antenna': return <g><path d="M0 -36 V-43" stroke="#94a3b8" strokeWidth="1.5"/><circle cy="-44" r="2.2" fill="#f43f5e"/></g>
    case 'helmet': return <path d="M-7.5 -29 A7.5 7.5 0 0 1 7.5 -29 Z" fill="#fbbf24" stroke="#b45309" strokeWidth="0.8"/>
    default: return null
  }
}

type Pose = 'stand' | 'walk' | 'sit-desk' | 'sit' | 'present'
type Facing = 'front' | 'back'

function Character({ a, p, pose, facing, flip, t, selected, labels, talking, onClick }: {
  a: CityAgent, p: Pt, pose: Pose, facing: Facing, flip: boolean, t: number, selected: boolean, labels: boolean, talking: boolean, onClick: () => void,
}) {
  const s = iso(p.x + 0.5, p.y + 0.5)
  const st = STATUS[a.status] ?? STATUS.idle
  const phase = t / 1000
  const h = hash(a.id)
  const hair = HAIR[h % HAIR.length], skin = SKIN[(h >>> 3) % SKIN.length]
  const shirt = a.look.color
  const seated = pose === 'sit-desk' || pose === 'sit'
  const typing = pose === 'sit-desk' && a.status === 'running'
  const walking = pose === 'walk'
  const drop = seated ? 6 : 0
  const bob = walking ? -Math.abs(Math.sin(phase * 9)) * 2 : typing ? Math.sin(phase * 14) * 0.4 : Math.sin(phase * 1.6 + h) * 0.5
  const swing = walking ? Math.sin(phase * 9) : 0
  const dim = a.status === 'disabled' || a.status === 'paused' ? 0.6 : 1
  const back = facing === 'back'
  const bubble = talking ? { t: '…', c: '#e2e8f0' }
    : a.mac && a.status === 'running' ? { t: '🖱', c: '#fb7185' }
    : a.status === 'waiting_approval' ? { t: '!', c: '#f59e0b' }
      : a.status === 'waiting' && pose !== 'present' ? { t: '…', c: '#38bdf8' }
        : a.status === 'queued' ? { t: '⏱', c: '#a78bfa' }
          : a.last?.kind === 'error' ? { t: '×', c: '#ef4444' }
            : a.status === 'idle' && !walking ? { t: 'z', c: '#64748b' } : null
  // hands: on the keyboard (up-left), on the whiteboard (raised), or swinging
  const tap = (k: number) => typing ? Math.max(0, Math.sin(phase * 22 + k * Math.PI)) * 1.6 : 0
  const handL = pose === 'sit-desk' ? { x: -16, y: -21 - tap(0) + drop } : pose === 'present' ? { x: -6 + Math.sin(phase * 3) * 3, y: -33 + Math.cos(phase * 4) * 2 } : { x: -8 - swing * 2, y: -10 + drop }
  const handR = pose === 'sit-desk' ? { x: -10, y: -18 - tap(1) + drop } : pose === 'present' ? { x: 8, y: -12 } : { x: 8 + swing * 2, y: -10 + drop }
  const shoulder = -18 + drop
  return <g transform={`translate(${s.sx} ${s.sy})`} onClick={onClick} style={{ cursor: 'pointer' }} opacity={dim}>
    <ellipse rx="9" ry="4" fill="#000" opacity="0.3"/>
    {selected && <ellipse rx="13" ry="6" fill="none" stroke="#facc15" strokeWidth="2"/>}
    <g transform={`translate(0 ${bob}) ${flip ? 'scale(-1 1)' : ''}`}>
      {/* chair */}
      {seated && <g>
        <ellipse cx="0" cy="-1" rx="7" ry="2" fill="#0f172a"/>
        <rect x="-1" y="-6" width="2" height="5" fill="#64748b"/>
        {!back && <rect x="-8" y="-25" width="16" height="17" rx="6" fill="#111827" stroke="#475569" strokeWidth="0.8"/>}
      </g>}
      {/* legs */}
      {!seated && <>
        <rect x={-4.5} y={-9 + swing * 1.5} width="3.5" height={9 - swing * 1.5} rx="1.5" fill="#1e293b"/>
        <rect x={1} y={-9 - swing * 1.5} width="3.5" height={9 + swing * 1.5} rx="1.5" fill="#1e293b"/>
      </>}
      {seated && !back && <rect x="-5" y={-9 + drop - 3} width="10" height="4" rx="2" fill="#1e293b"/>}
      {/* arms behind the body when facing away */}
      {back && <g stroke={shade(shirt, 0.8)} strokeWidth="3.2" strokeLinecap="round" fill="none">
        <path d={`M-5 ${shoulder} L${handL.x} ${handL.y}`}/><path d={`M5 ${shoulder} L${handR.x} ${handR.y}`}/>
      </g>}
      {back && <><circle cx={handL.x} cy={handL.y} r="2" fill={skin}/><circle cx={handR.x} cy={handR.y} r="2" fill={skin}/></>}
      {pose === 'present' && back && <rect x={handL.x - 0.8} y={handL.y - 4} width="1.6" height="4" fill="#2563eb"/>}
      {/* body */}
      <rect x="-7" y={-22 + drop} width="14" height={seated ? 13 : 15} rx="5" fill={shirt}/>
      <rect x="-7" y={-22 + drop} width="14" height="4" rx="2" fill={shade(shirt, 1.25)}/>
      {back && seated && <rect x="-7.5" y={-14 + drop} width="15" height="9" rx="3" fill="#1f2937"/>}
      {!back && <g stroke={shade(shirt, 0.85)} strokeWidth="3.2" strokeLinecap="round" fill="none">
        <path d={`M-6 ${shoulder + 2} L${handL.x} ${handL.y}`}/><path d={`M6 ${shoulder + 2} L${handR.x} ${handR.y}`}/>
      </g>}
      {!back && <><circle cx={handL.x} cy={handL.y} r="2" fill={skin}/><circle cx={handR.x} cy={handR.y} r="2" fill={skin}/></>}
      {/* head */}
      <g transform={`translate(${back && seated ? -1 : 0} ${drop})`}>
        <circle cy="-29" r="7" fill={skin}/>
        {back ? <path d="M-7 -29 A7 7 0 1 1 7 -29 Q7 -24 0 -23.5 Q-7 -24 -7 -29 Z" fill={hair}/>
          : <>
            <path d="M-7 -30 A7 7 0 0 1 7 -30 Q5 -33 0 -33 Q-4 -33 -7 -30 Z" fill={hair}/>
            <circle cx="-2.4" cy="-29" r="0.9" fill="#0f172a"/><circle cx="2.4" cy="-29" r="0.9" fill="#0f172a"/>
            <path d={talking && Math.sin(phase * 12) > 0 ? 'M-1.6 -25.6 Q0 -24 1.6 -25.6 Z' : 'M-1.6 -25.8 Q0 -24.8 1.6 -25.8'} stroke="#7f1d1d" strokeWidth="0.8" fill={talking ? '#7f1d1d' : 'none'}/>
          </>}
        <Accessory kind={a.look.accessory} color={shirt} back={back}/>
      </g>
    </g>
    {/* status dot (not mirrored) */}
    <circle cx="9" cy={-19 + drop} r="3" fill={st.color} stroke="#0f172a" strokeWidth="1"/>
    {bubble && <g transform={`translate(11 ${-47 + drop + Math.sin(phase * 3) * 1.5})`}>
      <path d="M-8 -9 H8 Q11 -9 11 -6 V3 Q11 6 8 6 H-2 L-6 10 L-5 6 H-8 Q-11 6 -11 3 V-6 Q-11 -9 -8 -9 Z" fill="#0f172a" stroke={bubble.c}/>
      <text textAnchor="middle" y="2.5" fontSize="10" fontWeight="700" fill={bubble.c}>{bubble.t}</text>
    </g>}
    <text y="13" textAnchor="middle" fontSize="9" fontWeight="600" fill="#f1f5f9" stroke="#0f172a" strokeWidth="2.5" paintOrder="stroke">{a.name.replace(/ Agent$/, '')}</text>
    {/* 168I: task overlay */}
    {labels && a.task && <g transform={`translate(0 ${-62 + drop})`}>
      <rect x={-Math.min(a.task.title.length, 28) * 2.6 - 6} y="-9" width={Math.min(a.task.title.length, 28) * 5.2 + 12} height="13" rx="4" fill="#020617" opacity="0.88" stroke={st.color}/>
      <text textAnchor="middle" y="0.5" fontSize="8" fill="#e2e8f0">{a.task.title.length > 28 ? a.task.title.slice(0, 27) + '…' : a.task.title}</text>
    </g>}
  </g>
}

// ---- 168F/G: movement targets and paths ---------------------------------------


type Spot = { pos: Pt, pose: Pose, facing: Facing, meeting?: string }

/** Where every agent should be right now. Delegations start with a briefing in the
 *  conference room (the delegating agent presents at the whiteboard), then the team
 *  goes back to their desks to work. Messages between agents are short meetings. */
function targets(city: City, seen: Record<string, number>, now: number) {
  const rooms = city.layout.rooms
  const conf = rooms.find(r => r.kind === 'conference')
  const lounge = rooms.find(r => r.kind === 'lounge')
  const out: Record<string, Spot> = {}
  let presenting = false
  if (conf) {
    const seats = city.conference_seats[conf.id] ?? []
    const cx = conf.x + conf.w / 2, cy = conf.y + conf.h / 2
    let seat = 0
    for (const g of city.collaborations) {
      const meeting = g.kind === 'message' || now - (seen[g.id] ?? now) < BRIEFING_MS
      if (!meeting) continue
      g.agents.forEach((id, i) => {
        if (out[id]) return
        if (i === 0 && !presenting) {
          presenting = true
          out[id] = { pos: { x: conf.x + conf.w / 2 + 0.6, y: conf.y + 0.35 }, pose: 'present', facing: 'back', meeting: g.title }
          return
        }
        if (seat >= seats.length) return
        const st = seats[seat++]
        // face the table: moving towards it goes up the screen = seen from behind
        const toward = (cx - st.x) + (cy - st.y)
        out[id] = { pos: { x: st.x - 0.5, y: st.y - 0.5 }, pose: 'sit', facing: toward < 0 ? 'back' : 'front', meeting: g.title }
      })
    }
  }
  let rest = 0
  for (const a of city.agents) {
    if (out[a.id]) continue
    if ((a.status === 'paused' || a.status === 'disabled') && lounge) {
      const sofa = [{ x: lounge.x + 0.4, y: lounge.y + 1.2 }, { x: lounge.x + 0.4, y: lounge.y + 2.2 }, { x: lounge.x + 0.4, y: lounge.y + 3.1 }]
      const s = sofa[rest++ % sofa.length]
      out[a.id] = { pos: s, pose: 'sit', facing: 'front' }
    } else {
      out[a.id] = { pos: { x: a.desk.x + 0.62, y: a.desk.y }, pose: 'sit-desk', facing: 'back' }
    }
  }
  return { out, presenting }
}

type Mover = { pos: Pt, path: Pt[], goal: Pt, dir: { dx: number, dy: number } }

function useMovement(city: City | null) {
  const movers = useRef<Record<string, Mover>>({})
  const seen = useRef<Record<string, number>>({})
  const [t, setT] = useState(0)
  const sec = Math.floor(t / 1000)

  const goals = useMemo(() => {
    if (!city) return { out: {} as Record<string, Spot>, presenting: false }
    const now = Date.now()
    for (const g of city.collaborations) if (!(g.id in seen.current)) seen.current[g.id] = now
    return targets(city, seen.current, now)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [city, sec])

  useEffect(() => {
    if (!city) return
    const m = movers.current
    for (const [id, spot] of Object.entries(goals.out)) {
      const goal = spot.pos
      const cur = m[id]
      if (!cur) { m[id] = { pos: { ...goal }, path: [], goal, dir: { dx: 0, dy: 1 } }; continue }
      if (cur.goal.x !== goal.x || cur.goal.y !== goal.y) {
        cur.goal = goal
        cur.path = route(city, cur.pos, goal)
      }
    }
    for (const id of Object.keys(m)) if (!goals.out[id]) delete m[id]
  }, [city, goals])

  useEffect(() => {
    let raf = 0, last = performance.now(), lastPaint = 0
    const loop = (now: number) => {
      const dt = Math.min((now - last) / 1000, 0.1)
      last = now
      for (const mv of Object.values(movers.current)) {
        let budget = dt * 2.6  // tiles per second
        while (budget > 0 && mv.path.length) {
          const next = mv.path[0]
          const dx = next.x - mv.pos.x, dy = next.y - mv.pos.y
          const dist = Math.hypot(dx, dy)
          if (dist > 1e-6) mv.dir = { dx: dx / dist, dy: dy / dist }
          if (dist <= budget) { mv.pos = { ...next }; mv.path.shift(); budget -= dist }
          else { mv.pos = { x: mv.pos.x + dx / dist * budget, y: mv.pos.y + dy / dist * budget }; budget = 0 }
        }
      }
      if (now - lastPaint > 33) { lastPaint = now; setT(now) }
      raf = requestAnimationFrame(loop)
    }
    raf = requestAnimationFrame(loop)
    return () => cancelAnimationFrame(raf)
  }, [])

  return { movers: movers.current, t, spots: goals.out, presenting: goals.presenting }
}

// ---- page ------------------------------------------------------------------------

function Stat({ label, value, color }: { label: string, value: ReactNode, color?: string }) {
  return <div className="os-panel p-4">
    <div className="text-xs text-slate-400">{label}</div>
    <div className="mt-1 text-2xl font-semibold" style={color ? { color } : undefined}>{value}</div>
  </div>
}

export function BotCity() {
  const [city, setCity] = useState<City | null>(null)
  const [error, setError] = useState('')
  const [selected, setSelected] = useState<string | null>(null)
  const [labels, setLabels] = useState(true)
  const [editing, setEditing] = useState(false)
  const [editRoom, setEditRoom] = useState('')
  const [draft, setDraft] = useState<Room[] | null>(null)
  const [admin, setAdmin] = useState(false)
  const [view, setView] = useState<'3d' | 'classic'>(() => localStorage.getItem(VIEW_KEY) === 'classic' ? 'classic' : '3d')
  useEffect(() => { localStorage.setItem(VIEW_KEY, view) }, [view])

  const load = useCallback(async () => {
    try { setCity(await call('/city')); setError('') }
    catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }, [])

  useEffect(() => {
    void authStatus().then(s => setAdmin(s.local || s.role === 'admin'))
  }, [])

  // 168E: refresh on runtime events, with a slow poll as a safety net.
  useEffect(() => {
    let timer: number | undefined
    const es = new EventSource('/api/v1/agents/events')
    es.onmessage = () => { window.clearTimeout(timer); timer = window.setTimeout(() => void load(), 250) }
    return () => { es.close(); window.clearTimeout(timer) }
  }, [load])
  usePoll(load, 15000)

  const { movers, t, spots, presenting } = useMovement(city)
  const meeting: Record<string, string | undefined> = Object.fromEntries(Object.entries(spots).map(([id, sp]) => [id, sp.meeting]))

  if (!city) return <div className="space-y-4">
    <h1 className="text-2xl font-semibold">Bot City</h1>
    {error ? <div className="os-panel p-4 text-sm text-red-400">{error}</div> : <div className="text-sm text-slate-400">Loading…</div>}
  </div>

  const g = city.grid
  const corners = [iso(0, 0), iso(g.w, 0), iso(0, g.h), iso(g.w, g.h)]
  const minX = Math.min(...corners.map(c => c.sx)) - 30, maxX = Math.max(...corners.map(c => c.sx)) + 30
  const minY = Math.min(...corners.map(c => c.sy)) - 80, maxY = Math.max(...corners.map(c => c.sy)) + 40
  const rooms = editing && draft ? draft : city.layout.rooms
  const working = new Set(city.agents.filter(a => a.status === 'running').map(a => a.id))
  const byDesk = new Map(city.agents.map(a => [`${a.room}:${a.desk.x},${a.desk.y}`, a]))
  const meetingIds = Object.entries(spots).filter(([, sp]) => sp.meeting).map(([id]) => id)
  const talker = meetingIds.length > 1 ? meetingIds[Math.floor(t / 2600) % meetingIds.length] : null
  // everything that can overlap is drawn back to front
  const sprites: { depth: number, key: string, node: ReactNode }[] = []
  for (const r of rooms) {
    if (r.kind === 'office') deskTiles(r).forEach((pt, i) => {
      const owner = byDesk.get(`${r.id}:${pt.x},${pt.y}`)
      const atDesk = owner && spots[owner.id]?.pose === 'sit-desk' && !movers[owner.id]?.path.length
      sprites.push({ depth: pt.x + pt.y + 0.85, key: `desk-${r.id}-${i}`, node: <Desk pt={pt} t={t} seed={hash(owner?.id ?? r.id + i)}
        status={owner && atDesk ? owner.status : null} color={owner?.look.color ?? '#94a3b8'}/> })
    })
    if (r.kind === 'conference') sprites.push({ depth: r.x + r.w / 2 + r.y + r.h / 2, key: 'table-' + r.id, node: <ConferenceTable room={r}/> })
    if (r.kind !== 'lounge') sprites.push({ depth: r.x + r.w + r.y + r.h - 0.9, key: 'front-' + r.id, node: <RoomFront room={r}/> })
    {
      const door = doorOf(r, rooms, g.w, g.h)
      const Y = r.y + r.h, X = r.x + r.w
      for (let i = r.x; i < X; i++) if (!(door.side === 'bottom' && door.in.x === i) && !roomAt(rooms, { x: i, y: Y }))
        sprites.push({ depth: i + Y + 0.5, key: `fw-${r.id}-b${i}`, node: <FrontSegment a={[i, Y]} b={[i + 1, Y]} color={r.color}/> })
      for (let j = r.y; j < Y; j++) if (!(door.side === 'right' && door.in.y === j) && !roomAt(rooms, { x: X, y: j }))
        sprites.push({ depth: X + j + 0.5, key: `fw-${r.id}-r${j}`, node: <FrontSegment a={[X, j]} b={[X, j + 1]} color={r.color}/> })
      if (door.side === 'bottom' || door.side === 'right')
        sprites.push({ depth: door.out.x + door.out.y + 0.55, key: 'door-' + r.id, node: <FrontDoor room={r} door={door}/> })
    }
  }
  for (const a of city.agents) {
    const mv = movers[a.id]
    const spot = spots[a.id]
    const p = mv?.pos ?? spot?.pos ?? { x: a.desk.x + 0.62, y: a.desk.y }
    const walking = !!mv?.path.length
    const sdx = mv ? (mv.dir.dx - mv.dir.dy) : 0, sdy = mv ? (mv.dir.dx + mv.dir.dy) : 1
    const pose: Pose = walking ? 'walk' : spot?.pose ?? 'stand'
    const facing: Facing = walking ? (sdy < -0.05 ? 'back' : 'front') : spot?.facing ?? 'front'
    sprites.push({ depth: p.x + p.y + 1.0, key: 'a-' + a.id, node: <Character a={a} p={p} pose={pose} facing={facing} flip={walking && sdx < -0.05} t={t}
      talking={talker === a.id} selected={selected === a.id} labels={labels} onClick={() => setSelected(a.id === selected ? null : a.id)}/> })
  }
  sprites.sort((a, b) => a.depth - b.depth)
  const sel = city.agents.find(a => a.id === selected) ?? null
  const collaborating = new Set(city.collaborations.flatMap(c => c.agents))

  return <div className="space-y-5">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-semibold"><Building2 size={22}/> Bot City</h1>
        <p className="text-sm text-slate-400">Live view of the Agent Runtime. Click an agent to see what it is doing.</p>
      </div>
      <div className="flex flex-wrap gap-2">
        <div className="flex overflow-hidden rounded-md border border-slate-700">
          {([['3d', '3D', Cube], ['classic', 'Classic', LayoutGrid]] as const).map(([id, label, Icon]) =>
            <button key={id} onClick={() => setView(id)}
              className={`flex items-center gap-1.5 px-3 py-1.5 text-sm ${view === id ? 'bg-sky-600 text-white' : 'text-slate-300 hover:bg-slate-800'}`}>
              <Icon size={15}/> {label}</button>)}
        </div>
        <button className="os-action" onClick={() => setLabels(v => !v)}>{labels ? <EyeOff size={15}/> : <Eye size={15}/>} Task labels</button>
        <button className="os-action" onClick={() => void load()}><RefreshCw size={15}/> Refresh</button>
        {admin && <button className="os-action" onClick={() => setEditing(v => !v)}><Settings size={15}/> {editing ? 'Close editor' : 'Edit office'}</button>}
      </div>
    </div>

    <div className="grid grid-cols-2 gap-3 xl:grid-cols-5">
      <Stat label="Agents in office" value={city.agents.length}/>
      <Stat label="Working" value={city.counts.running ?? 0} color={STATUS.running.color}/>
      <Stat label="Collaborating" value={collaborating.size} color={STATUS.waiting.color}/>
      <Stat label="Awaiting approval" value={city.pending_approvals} color={city.pending_approvals ? STATUS.waiting_approval.color : undefined}/>
      <Stat label="Task queue" value={city.queue}/>
    </div>
    {error && <div className="text-sm text-red-400">{error}</div>}

    <div className={`grid gap-4 ${sel || editing ? 'xl:grid-cols-[1fr_380px]' : ''}`}>
      {view === '3d' ? <section className="os-panel overflow-hidden p-2">
        <Suspense fallback={<div className="flex h-[460px] items-center justify-center text-sm text-slate-400">Loading 3D view…</div>}>
          <BotCity3D city={city} selected={selected} labels={labels} onSelect={setSelected}/>
        </Suspense>
        <div className="flex flex-wrap gap-3 px-2 pb-1 pt-2 text-xs text-slate-400">
          {Object.entries(STATUS).map(([k, s]) => <span key={k} className="flex items-center gap-1">
            <span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: s.color }}/>{s.label}</span>)}
        </div>
      </section> : <section className="os-panel overflow-hidden p-3">
        <svg viewBox={`${minX} ${minY} ${maxX - minX} ${maxY - minY}`} className="w-full" role="img" aria-label="Bot City office">
          <defs>
            <filter id="glow" x="-50%" y="-50%" width="200%" height="200%">
              <feGaussianBlur stdDeviation="1.6" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>
            </filter>
            <linearGradient id="hall" x1="0" y1="0" x2="1" y2="1">
              <stop offset="0" stopColor="#0f172a"/><stop offset="1" stopColor="#0b1324"/>
            </linearGradient>
          </defs>
          <polygon points={pts([[0, 0], [g.w, 0], [g.w, g.h], [0, g.h]])} fill="url(#hall)" stroke="#1e293b"/>
          {Array.from({ length: g.w - 1 }, (_, i) => <polyline key={'hx' + i} points={pts([[i + 1, 0], [i + 1, g.h]])} stroke="#334155" strokeWidth="0.5" opacity="0.25"/>)}
          {Array.from({ length: g.h - 1 }, (_, j) => <polyline key={'hy' + j} points={pts([[0, j + 1], [g.w, j + 1]])} stroke="#334155" strokeWidth="0.5" opacity="0.25"/>)}
          {/* guide lights from every door to the hall */}
          {rooms.map(r => { const d = doorOf(r, rooms, g.w, g.h); const a = iso(d.in.x + 0.5, d.in.y + 0.5), b = iso(d.out.x + 0.5, d.out.y + 0.5)
            return <line key={'gl' + r.id} x1={a.sx} y1={a.sy} x2={b.sx} y2={b.sy} stroke={accent(r.color)} strokeWidth="2" strokeDasharray="2 5" opacity="0.7"/> })}
          {[...rooms].sort((a, b) => (a.x + a.y) - (b.x + b.y)).map(r => {
            const inRoom = city.agents.filter(a => a.room === r.id)
            return <g key={r.id}>
              <RoomView room={r} door={doorOf(r, rooms, g.w, g.h)} busy={inRoom.some(a => working.has(a.id))}
                selected={editing && editRoom === r.id} editing={editing} onPick={() => setEditRoom(r.id)}/>
              {r.kind === 'conference' && <ConferenceFurniture room={r} t={t} presenting={presenting}/>}
              {r.kind === 'lounge' && <LoungeFurniture room={r}/>}
            </g>
          })}
          {/* 168G: who works for whom after a briefing */}
          {city.collaborations.map(c => {
            if (c.agents.some(id => spots[id]?.meeting)) return null
            const ps = c.agents.map(id => movers[id]?.pos).filter(Boolean) as Pt[]
            if (ps.length < 2) return null
            const [head, ...rest] = ps
            return <g key={c.id}>{rest.map((p, i) => {
              const s0 = iso(head.x + 0.5, head.y + 0.5, 40), s1 = iso(p.x + 0.5, p.y + 0.5, 40)
              return <path key={i} d={`M${s0.sx} ${s0.sy} Q${(s0.sx + s1.sx) / 2} ${Math.min(s0.sy, s1.sy) - 30} ${s1.sx} ${s1.sy}`}
                fill="none" stroke="#38bdf8" strokeDasharray="4 4" strokeWidth="1.2" opacity="0.6"/>
            })}</g>
          })}
          {sprites.map(sp => <g key={sp.key}>{sp.node}</g>)}
          {rooms.map(r => <RoomSign key={'sign-' + r.id} room={r}/>)}
        </svg>
        <div className="flex flex-wrap gap-3 px-2 pb-1 text-xs text-slate-400">
          {Object.entries(STATUS).map(([k, s]) => <span key={k} className="flex items-center gap-1">
            <span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: s.color }}/>{s.label}</span>)}
        </div>
      </section>}

      {editing ? <LayoutEditor city={city} room={editRoom} setRoom={setEditRoom} onSaved={load} onDraft={setDraft} view={view}/>
        : sel && <AgentPanel a={sel} city={city} meeting={meeting[sel.id]} admin={admin}
          onClose={() => setSelected(null)} onChange={load}/>}
    </div>

    <ActivityFeed city={city} onPick={setSelected}/>
  </div>
}

// Mirrors desks() in backend/app/agents/city.py
function deskTiles(r: Room): Pt[] {
  const out: Pt[] = []
  for (let y = r.y + 2; y < r.y + r.h - 1; y += 3)
    for (let x = r.x + 1; x < r.x + r.w - 1; x += 3) out.push({ x, y })
  return out.length ? out : [{ x: r.x + 1, y: r.y + 1 }]
}

// ---- 168H: agent detail panel ------------------------------------------------------

function AgentPanel({ a, city, meeting, admin, onClose, onChange }: {
  a: CityAgent, city: City, meeting?: string, admin: boolean, onClose: () => void, onChange: () => Promise<void>,
}) {
  const [approvals, setApprovals] = useState<Approval[]>([])
  const [text, setText] = useState('')
  const [error, setError] = useState('')
  const st = STATUS[a.status] ?? STATUS.idle

  useEffect(() => {
    let live = true
    void call('/agents/approvals?status=pending').then(d => {
      if (live) setApprovals((d.approvals as Approval[]).filter(x => x.agent_id === a.id))
    }).catch(() => undefined)
    return () => { live = false }
  }, [a.id, a.approvals])

  async function act(fn: () => Promise<unknown>) {
    setError('')
    try { await fn(); await onChange() } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }

  function saveLayout(patch: (l: Layout) => void) {
    const l: Layout = JSON.parse(JSON.stringify(city.layout))
    patch(l)
    void act(() => call('/city/layout', { method: 'PUT', body: JSON.stringify(l) }))
  }

  const mine = city.activity.filter(s => s.agent_id === a.id)
  return <section className="os-panel space-y-4 p-5 text-sm">
    <div className="flex items-start justify-between gap-2">
      <div className="flex items-center gap-3">
        <span className="inline-block h-9 w-9 rounded-full" style={{ background: a.look.color }}/>
        <div>
          <div className="font-semibold">{a.name}</div>
          <div className="text-xs text-slate-400">{a.role || a.kind} · {a.provider}</div>
        </div>
      </div>
      <button className="os-action" onClick={onClose} aria-label="Close"><X size={14}/></button>
    </div>
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <span className="rounded-full px-2 py-0.5" style={{ background: st.color + '33', color: st.color }}>{st.label}</span>
      <span className="text-slate-400">Room: {city.layout.rooms.find(r => r.id === a.room)?.name}</span>
      {a.queue > 0 && <span className="text-slate-400">· {a.queue} queued</span>}
    </div>
    {meeting && <div className="rounded border border-sky-800 bg-sky-950/40 p-2 text-xs text-sky-200">In the conference room: {meeting}</div>}
    {error && <div className="text-xs text-red-400">{error}</div>}

    <div>
      <div className="mb-1 text-xs uppercase text-slate-500">Current task</div>
      {a.task ? <div className="rounded border border-slate-800 p-2">
        <div className="font-medium">{a.task.title}</div>
        <div className="text-xs text-slate-400">{a.task.status} · {a.task.steps} steps
          {a.task.started_at ? ` · since ${new Date(a.task.started_at).toLocaleTimeString()}` : ''}</div>
        {a.task.max_steps ? (() => {
          const pct = Math.min(100, Math.round(a.task.steps / a.task.max_steps * 100))
          return <div className="mt-2">
            <div className="flex justify-between text-[11px] text-slate-400"><span>Progress (steps used)</span><span>{pct}%</span></div>
            <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-slate-800">
              <div className="h-full rounded-full" style={{ width: `${pct}%`, background: `linear-gradient(90deg, ${st.color}, #38bdf8)` }}/>
            </div>
          </div>
        })() : null}
        {a.mac && <div className="mt-2 text-xs text-rose-300">On the Mac now: {a.mac.doing || `uses ${a.mac.app}`}</div>}
        {a.last && <div className="mt-2 text-xs text-slate-300">Last: {a.last.text}</div>}
      </div> : <div className="text-xs text-slate-500">No active task.</div>}
    </div>

    {!!a.queued?.length && <div>
      <div className="mb-1 text-xs uppercase text-slate-500">Task queue</div>
      <ol className="space-y-1">
        <More as="li" items={a.queued}>{(q, i) => <li key={q.id} className="flex items-center gap-2 rounded border border-slate-800 px-2 py-1 text-xs">
          <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-slate-800 text-[10px] text-slate-300">{i + 1}</span>
          <span className="flex-1 truncate text-slate-200">{q.title}</span>
          <span className="text-slate-500">{(STATUS[q.status] ?? { label: q.status }).label}</span>
        </li>}</More>
      </ol>
    </div>}

    {approvals.length > 0 && <div className="space-y-2">
      <div className="text-xs uppercase text-amber-400">Needs your approval</div>
      {approvals.map(p => p.tool === 'mac_control' || p.tool === 'mac_handoff'
        ? <MacApproval key={p.id} a={{ ...p, status: 'pending', created_at: '' }} compact onDone={() => void act(async () => {})}/>
        : <div key={p.id} className="rounded border border-amber-800 p-2 text-xs">
        <div className="font-medium">{p.tool}</div>
        <div className="mt-1 max-h-40 overflow-auto text-slate-300"><Readable value={p.args}/></div>
        <div className="mt-2 flex gap-2">
          <button className="os-action" onClick={() => void act(() => call(`/agents/approvals/${p.id}`, { method: 'POST', body: JSON.stringify({ decision: 'approve' }) }))}><CheckCircle2 size={13}/> Approve</button>
          <button className="os-action" onClick={() => void act(() => call(`/agents/approvals/${p.id}`, { method: 'POST', body: JSON.stringify({ decision: 'reject' }) }))}><XCircle size={13}/> Reject</button>
        </div>
      </div>)}
    </div>}

    <div>
      <div className="mb-1 text-xs uppercase text-slate-500">Give a task</div>
      <div className="flex gap-2">
        <input className="os-field flex-1" placeholder={`What should ${a.name} do?`} value={text} onChange={e => setText(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter' && text.trim()) { const v = text; setText(''); void act(() => call('/agents/tasks', { method: 'POST', body: JSON.stringify({ agent_id: a.id, input: v }) })) } }}/>
        <button className="os-action" disabled={!text.trim()} onClick={() => { const v = text; setText(''); void act(() => call('/agents/tasks', { method: 'POST', body: JSON.stringify({ agent_id: a.id, input: v }) })) }}><Send size={14}/></button>
      </div>
    </div>

    {admin && <div className="flex flex-wrap gap-2">
      {a.status === 'paused'
        ? <button className="os-action" onClick={() => void act(() => call(`/agents/${a.id}/resume`, { method: 'POST' }))}><Play size={14}/> Resume</button>
        : <button className="os-action" disabled={a.status === 'disabled'} onClick={() => void act(() => call(`/agents/${a.id}/pause`, { method: 'POST' }))}><Pause size={14}/> Pause</button>}
    </div>}

    {admin && <div className="space-y-2">
      <div className="text-xs uppercase text-slate-500">Desk and look</div>
      <select className="os-field w-full" value={a.room} aria-label="Room"
        onChange={e => saveLayout(l => { l.assignments[a.id] = e.target.value })}>
        {city.layout.rooms.filter(r => r.kind === 'office').map(r => <option key={r.id} value={r.id}>{r.name}</option>)}
      </select>
      <div className="flex flex-wrap gap-1">
        {city.colors.map(c => <button key={c} aria-label={`Color ${c}`} onClick={() => saveLayout(l => { l.appearance[a.id] = { ...a.look, color: c } })}
          className="h-6 w-6 rounded-full border-2" style={{ background: c, borderColor: c === a.look.color ? '#facc15' : 'transparent' }}/>)}
      </div>
      <select className="os-field w-full" value={a.look.accessory} aria-label="Accessory"
        onChange={e => saveLayout(l => { l.appearance[a.id] = { ...a.look, accessory: e.target.value } })}>
        {city.accessories.map(x => <option key={x} value={x}>{x}</option>)}
      </select>
    </div>}

    <div>
      <div className="mb-1 text-xs uppercase text-slate-500">Recent activity</div>
      {mine.length ? <ul className="space-y-1 text-xs">
        <More key={a.id} as="li" items={mine}>{s => <li key={s.id} className="text-slate-300"><span className="text-slate-500">{new Date(s.at).toLocaleTimeString()}</span> {s.text}</li>}</More>
      </ul> : <div className="text-xs text-slate-500">Nothing yet.</div>}
    </div>
  </section>
}

// ---- 168J: layout editor ------------------------------------------------------------

function LayoutEditor({ city, room, setRoom, onSaved, onDraft, view }: {
  city: City, room: string, setRoom: (id: string) => void, onSaved: () => Promise<void>, onDraft: (r: Room[] | null) => void,
  view: '3d' | 'classic',
}) {
  const [rooms, setRooms] = useState<Room[]>(city.layout.rooms)
  useEffect(() => { onDraft(rooms) }, [rooms, onDraft])
  useEffect(() => () => onDraft(null), [onDraft])
  const [error, setError] = useState('')
  const [msg, setMsg] = useState('')
  const cur = rooms.find(r => r.id === room) ?? null

  function patch(id: string, p: Partial<Room>) { setRooms(rs => rs.map(r => r.id === id ? { ...r, ...p } : r)) }

  async function save(next: Layout | null) {
    setError(''); setMsg('')
    try {
      if (next) await call('/city/layout', { method: 'PUT', body: JSON.stringify(next) })
      else setRooms((await call('/city/layout', { method: 'DELETE' })).rooms)
      setMsg('Saved.'); await onSaved()
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }

  function add() {
    let n = 1
    while (rooms.some(r => r.id === `room-${n}`)) n++
    const r: Room = { id: `room-${n}`, name: `Room ${n}`, kind: 'office', x: 0, y: 0, w: 4, h: 4, color: '#1e293b' }
    setRooms([...rooms, r]); setRoom(r.id)
  }

  const assignments = Object.fromEntries(Object.entries(city.layout.assignments).filter(([, v]) => rooms.some(r => r.id === v)))
  const num = (label: string, key: 'x' | 'y' | 'w' | 'h') => cur && <label className="grid gap-1 text-xs">{label}
    <input className="os-field" type="number" value={cur[key]} onChange={e => patch(cur.id, { [key]: Number(e.target.value) })}/></label>

  const offices = city.layout.rooms.filter(r => r.kind === 'office')
  async function seat(agentId: string, roomId: string) {
    setError(''); setMsg('')
    const l: Layout = JSON.parse(JSON.stringify(city.layout))
    if (roomId) l.assignments[agentId] = roomId
    else delete l.assignments[agentId]
    try { await call('/city/layout', { method: 'PUT', body: JSON.stringify(l) }); await onSaved(); setMsg('Moved.') }
    catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }

  return <section className="os-panel space-y-3 p-5 text-sm">
    <div className="font-semibold">Who sits where</div>
    <p className="text-xs text-slate-400">Pick an office for each agent. It moves right away. "Automatic" picks the office from the agent's role.</p>
    <div className="max-h-80 space-y-1.5 overflow-y-auto pr-1">
      {city.agents.map(a => <label key={a.id} className="flex items-center gap-2 text-xs">
        <span className="h-2.5 w-2.5 shrink-0 rounded-full" style={{ background: a.look.color }}/>
        <span className="min-w-0 flex-1 truncate">{a.name}</span>
        <select className="os-field w-40 py-1 text-xs" aria-label={`Office of ${a.name}`}
          value={city.layout.assignments[a.id] && offices.some(r => r.id === city.layout.assignments[a.id]) ? city.layout.assignments[a.id] : ''}
          onChange={e => void seat(a.id, e.target.value)}>
          <option value="">Automatic ({offices.find(r => r.id === a.room)?.name ?? a.room})</option>
          {offices.map(r => { const n = city.agents.filter(x => x.room === r.id).length
            return <option key={r.id} value={r.id}>{r.name} ({n}/6)</option> })}
        </select>
      </label>)}
    </div>
    <div className="border-t border-slate-800 pt-3 font-semibold">Office layout</div>
    {view === '3d' && <p className="rounded border border-sky-900 bg-sky-950/30 p-2 text-xs text-sky-200">
      In 3D the rooms sit around the conference room in the order of this list; names, types and colours show after Save layout.
      Position and size (X, Y, Width, Depth) shape the Classic view.</p>}
    <p className="text-xs text-slate-400">Floor is {city.grid.w} × {city.grid.h} tiles. Rooms may not overlap. Click a room on the map or pick it below. Desks are placed automatically in offices.</p>
    <div className="flex flex-wrap gap-1">
      {rooms.map(r => <button key={r.id} className="os-action" style={r.id === room ? { borderColor: '#facc15' } : undefined} onClick={() => setRoom(r.id)}>{r.name}</button>)}
      <button className="os-action" onClick={add}><Plus size={13}/> Room</button>
    </div>
    {cur && <div className="space-y-2 rounded border border-slate-800 p-3">
      <label className="grid gap-1 text-xs">Name<input className="os-field" value={cur.name} onChange={e => patch(cur.id, { name: e.target.value })}/></label>
      <label className="grid gap-1 text-xs">Type
        <select className="os-field" value={cur.kind} onChange={e => patch(cur.id, { kind: e.target.value as Room['kind'] })}>
          <option value="office">office (desks)</option><option value="conference">conference room</option><option value="lounge">lounge (paused agents)</option>
        </select></label>
      <div className="grid grid-cols-4 gap-2">{num('X', 'x')}{num('Y', 'y')}{num('Width', 'w')}{num('Depth', 'h')}</div>
      <label className="flex items-center gap-2 text-xs">Floor color <input type="color" value={cur.color} onChange={e => patch(cur.id, { color: e.target.value })}/></label>
      <button className="os-action" onClick={() => { setRooms(rooms.filter(r => r.id !== cur.id)); setRoom('') }}><Trash2 size={13}/> Remove room</button>
    </div>}
    {error && <div className="text-xs text-red-400">{error}</div>}
    {msg && <div className="text-xs text-emerald-400">{msg}</div>}
    <div className="flex flex-wrap gap-2">
      <button className="os-action" onClick={() => void save({ ...city.layout, rooms, assignments })}><Save size={14}/> Save layout</button>
      <button className="os-action" onClick={() => setRooms(city.layout.rooms)}><RotateCcw size={14}/> Undo changes</button>
      <button className="os-action" onClick={() => { if (confirm('Restore the default office?')) void save(null) }}><RefreshCw size={14}/> Default office</button>
    </div>
  </section>
}

// ---- 168I: activity feed ---------------------------------------------------------------

function ActivityFeed({ city, onPick }: { city: City, onPick: (id: string) => void }) {
  const names = Object.fromEntries(city.agents.map(a => [a.id, a]))
  return <section className="os-panel p-5 text-sm">
    <div className="mb-2 font-semibold">Office activity</div>
    {city.activity.length === 0 ? <div className="text-xs text-slate-500">No agent activity yet. Give an agent a task from the Agents page or by clicking it above.</div>
      : <ul className="space-y-1 text-xs">
        <More as="li" items={city.activity}>{s => <li key={s.id} className="flex gap-2">
          <span className="w-20 shrink-0 text-slate-500">{new Date(s.at).toLocaleTimeString()}</span>
          <button className="shrink-0 font-medium hover:underline" style={{ color: names[s.agent_id]?.look.color }} onClick={() => onPick(s.agent_id)}>
            {names[s.agent_id]?.name ?? s.agent_id}</button>
          <span className="truncate text-slate-300">{s.text}</span>
        </li>}</More>
      </ul>}
  </section>
}
