// Bot City in 3D: a round office around a hexagonal glass conference room.
// The scene mirrors the same /city snapshot as the classic view: agents sit at
// their desks while they work, walk to the conference room for briefings and
// messages, and rest in the lounge when paused.
import { createContext, memo, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { Canvas, useFrame, useThree } from '@react-three/fiber'
import { Html, OrbitControls, RoundedBox } from '@react-three/drei'
import { Bloom, EffectComposer, Vignette } from '@react-three/postprocessing'
import * as THREE from 'three'
import { accent, BRIEFING_MS, hash, STATUS } from './shared'
import { World } from './World'
import { dashxLogoTexture } from './logo'
import type { City, CityAgent, Room } from './shared'

/** Labels live in our own overlay, so unmounting the canvas never races React for the DOM. */
const Overlay = createContext<React.RefObject<HTMLDivElement | null> | null>(null)
function useOverlay() { return useContext(Overlay) as React.RefObject<HTMLElement> | undefined ?? undefined }

// ---- geometry ---------------------------------------------------------------------

const CONF_APO = 3.4     // conference room: distance from the centre to a wall
const RING = 4.5         // corridor walking circle
const ROOM_IN = 5.4      // offices start here (inner glass wall)
const ROOM_OUT = 10.6    // outer wall
const WALL_H = 2.3
const CONF_WALK = 2.9    // walking circle inside the conference room
const SEAT_R = 2.05

type V2 = [number, number]
const P = (r: number, a: number): V2 => [r * Math.cos(a), r * Math.sin(a)]
/** rotation.y that turns local +z towards (dx, dz) */
const faceTo = (dx: number, dz: number) => Math.atan2(dx, dz)
const outward = (a: number) => faceTo(Math.cos(a), Math.sin(a))
const inward = (a: number) => faceTo(-Math.cos(a), -Math.sin(a))

type Geo = { n: number, half: number, wedges: { room: Room, angle: number }[], conf: Room | null }

function makeGeo(rooms: Room[]): Geo {
  const conf = rooms.find(r => r.kind === 'conference') ?? null
  const rest = rooms.filter(r => r !== conf)
  const n = Math.max(rest.length, 3)
  const half = Math.PI / n
  // first rooms at the back, so they are seen whole from the default camera
  return { n, half, conf, wedges: rest.map((room, k) => ({ room, angle: -Math.PI / 2 + half * (2 * k - (n % 2 ? 0 : 1)) })) }
}

const vertexR = (apo: number, g: Geo) => apo / Math.cos(g.half)

function neon(hex: string, l = 0.62) {
  const c = new THREE.Color(hex)
  const hsl = { h: 0, s: 0, l: 0 }
  c.getHSL(hsl)
  return new THREE.Color().setHSL(hsl.h, 0.9, l)
}

/** Desk slots inside an office wedge: [radius of the desk, angle offset]. */
const DESK_SLOTS: V2[] = [[6.8, -0.22], [6.8, 0.22], [8.6, -0.2], [8.6, 0.2], [8.6, -0.42], [8.6, 0.42]]
const AGENT_BACK = 0.8   // chair distance behind the desk
const SOFA: V2[] = [[9.75, -0.17], [9.75, 0], [9.75, 0.17], [9.75, -0.34], [9.75, 0.34]]

// ---- where everybody should be --------------------------------------------------

type Pose = 'stand' | 'desk' | 'sit' | 'present'
type Spot = { x: number, z: number, face: number, pose: Pose, zone: number, meeting?: string }

function deskSpot(g: Geo, zone: number, slot: number) {
  const w = g.wedges[zone]
  const [r, off] = DESK_SLOTS[slot % DESK_SLOTS.length]
  const a = w.angle + off
  return { desk: P(r, a), deskRot: outward(a), seat: P(r + AGENT_BACK, a), face: inward(a) }
}

function seatsOf(n: number) {
  return Array.from({ length: n }, (_, i) => -Math.PI / 2 + Math.PI / 8 + i * Math.PI * 2 / n)
}
const CONF_SEATS = seatsOf(8)
const SCREEN_AT = P(3.25, -Math.PI / 2)

function computeSpots(city: City, g: Geo, seen: Record<string, number>, now: number) {
  const out: Record<string, Spot> = {}
  let presenting = false
  if (g.conf) {
    let seat = 0
    for (const grp of city.collaborations) {
      const meeting = grp.kind === 'message' || now - (seen[grp.id] ?? now) < BRIEFING_MS
      if (!meeting) continue
      grp.agents.forEach((id, i) => {
        if (out[id]) return
        if (i === 0 && !presenting) {
          presenting = true
          const [x, z] = P(2.75, -Math.PI / 2)
          out[id] = { x, z, face: inward(-Math.PI / 2), pose: 'present', zone: -1, meeting: grp.title }
          return
        }
        if (seat >= CONF_SEATS.length) return
        const a = CONF_SEATS[seat++]
        const [x, z] = P(SEAT_R, a)
        out[id] = { x, z, face: inward(a), pose: 'sit', zone: -1, meeting: grp.title }
      })
    }
  }
  const zoneOf = new Map(g.wedges.map((w, i) => [w.room.id, i]))
  const lounge = g.wedges.findIndex(w => w.room.kind === 'lounge')
  const perRoom: Record<string, number> = {}
  let resting = 0
  for (const a of [...city.agents].sort((x, y) => x.id.localeCompare(y.id))) {
    const zone = zoneOf.get(a.room) ?? 0
    const slot = perRoom[a.room] = (perRoom[a.room] ?? -1) + 1
    if (out[a.id]) continue
    if ((a.status === 'paused' || a.status === 'disabled') && lounge >= 0) {
      const [r, off] = SOFA[resting++ % SOFA.length]
      const ang = g.wedges[lounge].angle + off
      const [x, z] = P(r, ang)
      out[a.id] = { x, z, face: inward(ang), pose: 'sit', zone: lounge }
      continue
    }
    const d = deskSpot(g, zone, slot)
    out[a.id] = { x: d.seat[0], z: d.seat[1], face: d.face, pose: 'desk', zone }
  }
  return { spots: out, presenting }
}

// ---- walking paths ----------------------------------------------------------------

const polar = (x: number, z: number) => ({ r: Math.hypot(x, z), a: Math.atan2(z, x) })
function arc(r: number, a0: number, a1: number): V2[] {
  let d = a1 - a0
  while (d > Math.PI) d -= 2 * Math.PI
  while (d < -Math.PI) d += 2 * Math.PI
  const n = Math.max(1, Math.ceil(Math.abs(d) / 0.18))
  return Array.from({ length: n }, (_, i) => P(r, a0 + d * (i + 1) / n))
}

/** Points from a spot to the corridor (or back, reversed). */
function toCorridor(g: Geo, zone: number, x: number, z: number, doorAngle: number): V2[] {
  const p = polar(x, z)
  if (zone < 0) return [P(CONF_WALK, p.a), ...arc(CONF_WALK, p.a, doorAngle), P(RING, doorAngle)]
  const a = g.wedges[zone].angle
  return [...arc(p.r, p.a, a), P(ROOM_IN + 0.6, a), P(RING, a)]
}

function route(g: Geo, from: { x: number, z: number, zone: number }, to: Spot): V2[] {
  const end: V2 = [to.x, to.z]
  if (from.zone === to.zone) {
    const p = polar(from.x, from.z), q = polar(to.x, to.z)
    if (to.zone < 0) return [P(CONF_WALK, p.a), ...arc(CONF_WALK, p.a, q.a), end]
    const a = g.wedges[to.zone].angle
    return [...arc(p.r, p.a, a), P(q.r, a), ...arc(q.r, a, q.a), end]
  }
  const aFrom = from.zone >= 0 ? g.wedges[from.zone].angle : to.zone >= 0 ? g.wedges[to.zone].angle : 0
  const aTo = to.zone >= 0 ? g.wedges[to.zone].angle : aFrom
  const out = toCorridor(g, from.zone, from.x, from.z, aFrom)
  const back = toCorridor(g, to.zone, to.x, to.z, aTo).reverse()
  return [...out, ...arc(RING, aFrom, aTo), ...back.slice(1), end]
}

type Mover = { x: number, z: number, face: number, zone: number, path: V2[], key: string }

// ---- textures ----------------------------------------------------------------------

function useCodeTextures() {
  const [items] = useState(() => [0, 1, 2].map(seed => {
    const canvas = document.createElement('canvas')
    canvas.width = 256; canvas.height = 144
    const tex = new THREE.CanvasTexture(canvas)
    tex.colorSpace = THREE.SRGBColorSpace
    const lines = Array.from({ length: 40 }, (_, i) => {
      const h = hash(`${seed}-${i}`)
      return { indent: (h % 4) * 14, parts: [(h >> 3) % 70 + 20, (h >> 9) % 60 + 10, (h >> 15) % 40], color: ['#7dd3fc', '#c4b5fd', '#86efac', '#fda4af', '#fcd34d'][h % 5] }
    })
    return { canvas, tex, lines, offset: seed * 7 }
  }))
  const acc = useRef(0)
  useFrame((_, dt) => {
    acc.current += dt
    if (acc.current < 0.2) return
    acc.current = 0
    for (const it of items) {
      const c = it.canvas.getContext('2d')
      if (!c) continue
      it.offset = (it.offset + 1) % it.lines.length
      c.fillStyle = '#071226'; c.fillRect(0, 0, 256, 144)
      c.fillStyle = '#0f2340'; c.fillRect(0, 0, 256, 12)
      for (let i = 0; i < 13; i++) {
        const ln = it.lines[(it.offset + i) % it.lines.length]
        let x = 8 + ln.indent
        const y = 18 + i * 10
        c.fillStyle = '#334155'; c.fillRect(2, y, 3, 5)
        ln.parts.forEach((w, j) => { c.fillStyle = j === 1 ? '#e2e8f0' : ln.color; c.fillRect(x, y, w, 5); x += w + 6 })
      }
      it.tex.needsUpdate = true
    }
  })
  return items.map(i => i.tex)
}

// ---- furniture -----------------------------------------------------------------------

const WOOD = '#6b4a33', WHITE = '#eef2f6'

function Chair({ x, z, rot, color = '#334155' }: { x: number, z: number, rot: number, color?: string }) {
  return <group position={[x, 0, z]} rotation-y={rot}>
    <mesh position={[0, 0.04, 0]}><cylinderGeometry args={[0.24, 0.24, 0.03, 16]}/><meshStandardMaterial color="#111827" metalness={0.6} roughness={0.4}/></mesh>
    <mesh position={[0, 0.22, 0]}><cylinderGeometry args={[0.03, 0.03, 0.36, 8]}/><meshStandardMaterial color="#9ca3af" metalness={0.8} roughness={0.3}/></mesh>
    <RoundedBox args={[0.46, 0.07, 0.44]} radius={0.03} position={[0, 0.42, 0]} castShadow><meshStandardMaterial color={color} roughness={0.7}/></RoundedBox>
    <RoundedBox args={[0.44, 0.5, 0.06]} radius={0.03} position={[0, 0.72, 0.24]} rotation-x={0.12} castShadow><meshStandardMaterial color={color} roughness={0.7}/></RoundedBox>
  </group>
}

const Desk = memo(function Desk({ x, z, rot, screen, working, glow }: { x: number, z: number, rot: number, screen: THREE.Texture, working: boolean, glow: THREE.Color }) {
  return <group position={[x, 0, z]} rotation-y={rot}>
    <RoundedBox args={[1.4, 0.05, 0.7]} radius={0.02} position={[0, 0.75, 0]} castShadow receiveShadow><meshStandardMaterial color={WHITE} roughness={0.35}/></RoundedBox>
    {[-0.64, 0.64].map(sx => <mesh key={sx} position={[sx, 0.37, 0]} castShadow><boxGeometry args={[0.05, 0.74, 0.64]}/><meshStandardMaterial color="#d1d5db" roughness={0.4}/></mesh>)}
    <mesh position={[0, 0.72, -0.34]}><boxGeometry args={[1.3, 0.015, 0.01]}/><meshStandardMaterial color={glow} emissive={glow} emissiveIntensity={working ? 2.2 : 0.6} toneMapped={false}/></mesh>
    {/* monitor */}
    <mesh position={[0, 0.86, -0.18]}><boxGeometry args={[0.06, 0.2, 0.05]}/><meshStandardMaterial color="#9ca3af" metalness={0.7}/></mesh>
    <RoundedBox args={[0.82, 0.48, 0.035]} radius={0.015} position={[0, 1.1, -0.2]} castShadow><meshStandardMaterial color="#0b1220" metalness={0.4} roughness={0.3}/></RoundedBox>
    <mesh position={[0, 1.1, -0.18]}>
      <planeGeometry args={[0.76, 0.42]}/>
      {working
        ? <meshBasicMaterial map={screen} toneMapped={false}/>
        : <meshStandardMaterial color="#0b1a33" emissive="#16325c" emissiveIntensity={0.5}/>}
    </mesh>
    {/* keyboard and a mug */}
    <RoundedBox args={[0.5, 0.025, 0.16]} radius={0.01} position={[0, 0.785, 0.16]}><meshStandardMaterial color="#cbd5e1" roughness={0.5}/></RoundedBox>
    <mesh position={[0.5, 0.82, 0.08]}><cylinderGeometry args={[0.045, 0.04, 0.1, 12]}/><meshStandardMaterial color={glow}/></mesh>
    <Chair x={0} z={AGENT_BACK} rot={0}/>
  </group>
})

function Plant({ x, z, s = 1 }: { x: number, z: number, s?: number }) {
  const h = hash(`${x.toFixed(1)}${z.toFixed(1)}`)
  return <group position={[x, 0, z]} scale={s}>
    <mesh position={[0, 0.22, 0]} castShadow><cylinderGeometry args={[0.2, 0.15, 0.44, 16]}/><meshStandardMaterial color="#e5e7eb" roughness={0.6}/></mesh>
    {[0, 1, 2, 3, 4].map(i => {
      const a = i * 1.3 + (h % 7)
      return <mesh key={i} position={[Math.cos(a) * 0.13, 0.62 + (i % 3) * 0.16, Math.sin(a) * 0.13]} castShadow>
        <icosahedronGeometry args={[0.2 - i * 0.012, 0]}/><meshStandardMaterial color={i % 2 ? '#15803d' : '#22a35a'} roughness={0.8} flatShading/>
      </mesh>
    })}
  </group>
}

const BOOK = ['#b45309', '#1d4ed8', '#be123c', '#047857', '#7c3aed', '#ca8a04', '#334155', '#e5e7eb']
function Bookshelf({ seed }: { seed: number }) {
  return <group>
    <mesh position={[0, 0.95, 0]} castShadow><boxGeometry args={[1.5, 1.9, 0.34]}/><meshStandardMaterial color={WOOD} roughness={0.8}/></mesh>
    {[0.3, 0.75, 1.2, 1.62].map((y, row) => {
      let x = -0.66
      const books = []
      for (let i = 0; i < 9; i++) {
        const h = hash(`${seed}-${row}-${i}`)
        const w = 0.07 + (h % 5) * 0.015, bh = 0.26 + (h % 4) * 0.03
        if (x + w > 0.66) break
        books.push(<mesh key={i} position={[x + w / 2, y + bh / 2, 0.06]}><boxGeometry args={[w, bh, 0.24]}/><meshStandardMaterial color={BOOK[h % BOOK.length]} roughness={0.7}/></mesh>)
        x += w + 0.012
      }
      return <group key={row}>
        <mesh position={[0, y - 0.02, 0.17]}><boxGeometry args={[1.4, 0.03, 0.02]}/><meshStandardMaterial color="#ffcf8a" emissive="#ffb35c" emissiveIntensity={1.4} toneMapped={false}/></mesh>
        {books}
      </group>
    })}
  </group>
}

// ---- walls ---------------------------------------------------------------------------

function seg(a: V2, b: V2) {
  const dx = b[0] - a[0], dz = b[1] - a[1]
  return { mid: [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2] as V2, len: Math.hypot(dx, dz), rot: -Math.atan2(dz, dx) }
}

function GlassWall({ a, b, glow, h = WALL_H, posts = true }: { a: V2, b: V2, glow: THREE.Color, h?: number, posts?: boolean }) {
  const s = seg(a, b)
  return <group position={[s.mid[0], 0, s.mid[1]]} rotation-y={s.rot}>
    <mesh position={[0, h / 2, 0]}>
      <boxGeometry args={[s.len, h, 0.04]}/>
      <meshPhysicalMaterial color="#bfe6ff" transparent opacity={0.13} roughness={0.08} metalness={0.1} depthWrite={false}/>
    </mesh>
    <mesh position={[0, h, 0]}><boxGeometry args={[s.len, 0.06, 0.08]}/><meshStandardMaterial color="#94a3b8" metalness={0.9} roughness={0.35}/></mesh>
    <mesh position={[0, 0.04, 0]}><boxGeometry args={[s.len, 0.05, 0.09]}/><meshStandardMaterial color={glow} emissive={glow} emissiveIntensity={1.4} toneMapped={false}/></mesh>
    {posts && [-s.len / 2, s.len / 2].map(x => <mesh key={x} position={[x, h / 2, 0]}><boxGeometry args={[0.05, h, 0.06]}/><meshStandardMaterial color="#94a3b8" metalness={0.9} roughness={0.35}/></mesh>)}
  </group>
}

/** A glass wall from a to b with a door opening (and a lit frame) in the middle. */
function DoorWall({ a, b, glow, gap = 1.5 }: { a: V2, b: V2, glow: THREE.Color, gap?: number }) {
  const s = seg(a, b)
  const t = (s.len - gap) / 2 / s.len
  const pa: V2 = [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]
  const pb: V2 = [b[0] + (a[0] - b[0]) * t, b[1] + (a[1] - b[1]) * t]
  return <group>
    <GlassWall a={a} b={pa} glow={glow} posts={false}/>
    <GlassWall a={pb} b={b} glow={glow} posts={false}/>
    <group position={[s.mid[0], 0, s.mid[1]]} rotation-y={s.rot}>
      {[-gap / 2, gap / 2].map(x => <mesh key={x} position={[x, WALL_H / 2, 0]}><boxGeometry args={[0.05, WALL_H, 0.08]}/>
        <meshStandardMaterial color={glow} emissive={glow} emissiveIntensity={1.05} toneMapped={false}/></mesh>)}
      <mesh position={[0, WALL_H - 0.03, 0]}><boxGeometry args={[gap + 0.05, 0.05, 0.08]}/><meshStandardMaterial color={glow} emissive={glow} emissiveIntensity={1.05} toneMapped={false}/></mesh>
      <mesh position={[0, 0.006, 0]} rotation-x={-Math.PI / 2}><planeGeometry args={[gap, 0.4]}/><meshBasicMaterial color={glow} transparent opacity={0.18} toneMapped={false} depthWrite={false}/></mesh>
    </group>
  </group>
}

/** Solid outer wall that drops down when it stands between the camera and the room. */
function OuterWall({ a, b, normal, glow, children }: { a: V2, b: V2, normal: V2, glow: THREE.Color, children?: React.ReactNode }) {
  const s = seg(a, b)
  const ref = useRef<THREE.Group>(null)
  const shelves = useRef<THREE.Group>(null)
  const { camera } = useThree()
  useFrame((_, dt) => {
    if (!ref.current) return
    const c = camera.position, l = Math.hypot(c.x, c.z) || 1
    const toward = (c.x * normal[0] + c.z * normal[1]) / l
    const goal = toward > 0.25 ? 0.12 : 1
    const y = ref.current.scale.y
    ref.current.scale.y = y + (goal - y) * Math.min(1, dt * 6)
    if (shelves.current) shelves.current.visible = ref.current.scale.y > 0.7
  })
  return <group position={[s.mid[0], 0, s.mid[1]]} rotation-y={s.rot}>
    <group ref={ref}>
      <mesh position={[0, WALL_H / 2, 0]} castShadow receiveShadow><boxGeometry args={[s.len + 0.2, WALL_H, 0.2]}/><meshStandardMaterial color="#3a2f28" roughness={0.85}/></mesh>
      <mesh position={[0, WALL_H - 0.12, 0.11]}><boxGeometry args={[s.len, 0.04, 0.02]}/><meshStandardMaterial color={glow} emissive={glow} emissiveIntensity={2} toneMapped={false}/></mesh>
    </group>
    <group ref={shelves}>{children}</group>
  </group>
}

// ---- rooms ---------------------------------------------------------------------------

function floorShape(points: V2[]) {
  const sh = new THREE.Shape()
  points.forEach(([x, z], i) => i ? sh.lineTo(x, -z) : sh.moveTo(x, -z))
  sh.closePath()
  return new THREE.ShapeGeometry(sh)
}

const Wedge = memo(function Wedge({ g, k, busy }: { g: Geo, k: number, busy: boolean }) {
  const w = g.wedges[k]
  const glow = useMemo(() => neon(w.room.color), [w.room.color])
  const a0 = w.angle - g.half, a1 = w.angle + g.half
  const ri = vertexR(ROOM_IN, g), ro = vertexR(ROOM_OUT, g)
  const floor = useMemo(() => floorShape([P(ri, a0), P(ro, a0), P(ro, a1), P(ri, a1)]), [ri, ro, a0, a1])
  const tint = useMemo(() => new THREE.Color('#6a5240').lerp(new THREE.Color(w.room.color), 0.22), [w.room.color])
  const outerLen = 2 * ROOM_OUT * Math.tan(g.half)
  const lounge = w.room.kind === 'lounge'
  const [lx, lz] = P((ROOM_IN + ROOM_OUT) / 2, w.angle)
  return <group>
    <mesh geometry={floor} rotation-x={-Math.PI / 2} receiveShadow><meshStandardMaterial color={tint} roughness={0.55} metalness={0.05}/></mesh>
    {/* warm room light */}
    <pointLight position={[lx, 2.8, lz]} color="#ffbe7a" intensity={busy ? 22 : 15} distance={10} decay={1.6}/>
    <OuterWall a={P(ro, a0)} b={P(ro, a1)} normal={P(1, w.angle)} glow={glow}>
      {[-1, 1].map(side => <group key={side} position={[side * outerLen * 0.3, 0, -0.28]} rotation-y={Math.PI}>
        <Bookshelf seed={hash(w.room.id) + side}/>
      </group>)}
    </OuterWall>
    <GlassWall a={P(ri, a0)} b={P(ro, a0)} glow={glow}/>
    <DoorWall a={P(ri, a0)} b={P(ri, a1)} glow={glow}/>
    {/* plants by the door and in the far corners */}
    {[-1, 1].map(side => {
      const near = P(ROOM_IN + 0.6, w.angle + side * 0.3)
      const far = P(ROOM_OUT - 0.8, w.angle + side * (g.half - 0.09))
      return <group key={side}><Plant x={near[0]} z={near[1]} s={0.8}/><Plant x={far[0]} z={far[1]} s={1.15}/></group>
    })}
    {lounge && <LoungeFurniture g={g} k={k}/>}
  </group>
})

function LoungeFurniture({ g, k }: { g: Geo, k: number }) {
  const a = g.wedges[k].angle
  return <group>
    {SOFA.map(([r, off], i) => {
      const [x, z] = P(r, a + off)
      return <group key={i} position={[x, 0, z]} rotation-y={outward(a + off)}>
        <RoundedBox args={[1.25, 0.4, 0.75]} radius={0.08} position={[0, 0.22, 0]} castShadow><meshStandardMaterial color="#e7dccb" roughness={0.9}/></RoundedBox>
        <RoundedBox args={[1.25, 0.55, 0.2]} radius={0.08} position={[0, 0.55, 0.33]} castShadow><meshStandardMaterial color="#d8c8b0" roughness={0.9}/></RoundedBox>
      </group>
    })}
    {[-0.13, 0.13].map(off => {
      const [x, z] = P(8.35, a + off)
      return <group key={off} position={[x, 0, z]}>
        <mesh position={[0, 0.36, 0]} castShadow><cylinderGeometry args={[0.45, 0.45, 0.05, 24]}/><meshStandardMaterial color={WOOD} roughness={0.5}/></mesh>
        <mesh position={[0, 0.18, 0]}><cylinderGeometry args={[0.05, 0.12, 0.34, 10]}/><meshStandardMaterial color="#9ca3af" metalness={0.7}/></mesh>
        <mesh position={[0.12, 0.43, 0.05]}><cylinderGeometry args={[0.05, 0.045, 0.1, 12]}/><meshStandardMaterial color="#f8fafc"/></mesh>
      </group>
    })}
  </group>
}

function Conference({ g, screen, presenting }: { g: Geo, screen: THREE.Texture, presenting: boolean }) {
  const holo = useRef<THREE.Group>(null)
  const glow = useMemo(() => new THREE.Color('#7cc8ff'), [])
  const rc = vertexR(CONF_APO, g)
  const corners = Array.from({ length: g.n }, (_, i) => P(rc, g.wedges[0]?.angle - g.half + i * 2 * g.half))
  const floor = useMemo(() => floorShape(corners), [rc, g.n]) // eslint-disable-line react-hooks/exhaustive-deps
  useFrame((_, dt) => { if (holo.current) holo.current.rotation.y += dt * (presenting ? 0.5 : 0.15) })
  return <group>
    <mesh geometry={floor} rotation-x={-Math.PI / 2} position-y={0.005} receiveShadow><meshStandardMaterial color="#5b4636" roughness={0.5}/></mesh>
    <mesh rotation-x={-Math.PI / 2} position-y={0.012}><circleGeometry args={[2.55, 48]}/><meshStandardMaterial color="#2a3346" roughness={0.95}/></mesh>
    <pointLight position={[0, 3.2, 1.2]} color="#ffd2a0" intensity={14} distance={9} decay={1.6}/>
    {corners.map((c, i) => <DoorWall key={i} a={c} b={corners[(i + 1) % corners.length]} glow={glow} gap={1.3}/>)}
    {/* round table */}
    <mesh position={[0, 0.74, 0]} castShadow receiveShadow><cylinderGeometry args={[1.35, 1.35, 0.06, 48]}/><meshStandardMaterial color="#9fb6cc" roughness={0.12} metalness={0.5}/></mesh>
    <mesh position={[0, 0.74, 0]} rotation-x={Math.PI / 2}><torusGeometry args={[1.35, 0.025, 8, 64]}/><meshStandardMaterial color={glow} emissive={glow} emissiveIntensity={2.5} toneMapped={false}/></mesh>
    <mesh position={[0, 0.37, 0]}><cylinderGeometry args={[0.25, 0.45, 0.72, 20]}/><meshStandardMaterial color="#cbd5e1" metalness={0.7} roughness={0.3}/></mesh>
    {CONF_SEATS.map((a, i) => { const [x, z] = P(SEAT_R, a); return <Chair key={i} x={x} z={z} rot={outward(a)} color="#e5e7eb"/> })}
    {/* holographic display above the table */}
    <group ref={holo} position={[0, 1.75, 0]}>
      <mesh><cylinderGeometry args={[0.9, 0.9, 0.9, 32, 1, true]}/><meshBasicMaterial color={glow} transparent opacity={0.07} side={THREE.DoubleSide} depthWrite={false} toneMapped={false}/></mesh>
      {[0, 1, 2].map(i => <mesh key={i} rotation-y={i * Math.PI * 2 / 3} position={[Math.sin(i * Math.PI * 2 / 3) * 0.6, 0, Math.cos(i * Math.PI * 2 / 3) * 0.6]}>
        <planeGeometry args={[0.95, 0.55]}/><meshBasicMaterial map={screen} transparent opacity={presenting ? 0.95 : 0.55} side={THREE.DoubleSide} toneMapped={false} depthWrite={false}/>
      </mesh>)}
      <mesh position={[0, -0.5, 0]} rotation-x={Math.PI / 2}><torusGeometry args={[0.9, 0.015, 8, 64]}/><meshBasicMaterial color={glow} toneMapped={false}/></mesh>
    </group>
    {/* screen the presenter stands at */}
    <group position={[SCREEN_AT[0], 0, SCREEN_AT[1]]} rotation-y={inward(-Math.PI / 2)}>
      <RoundedBox args={[1.7, 0.95, 0.06]} radius={0.03} position={[0, 1.45, 0]}><meshStandardMaterial color="#0b1220" metalness={0.5}/></RoundedBox>
      <mesh position={[0, 1.45, 0.035]}><planeGeometry args={[1.6, 0.86]}/>
        {presenting ? <meshBasicMaterial map={screen} toneMapped={false}/> : <meshStandardMaterial color="#0b1a33" emissive="#1e3a8a" emissiveIntensity={0.6}/>}
      </mesh>
      <mesh position={[0, 0.5, 0]}><boxGeometry args={[0.06, 1, 0.06]}/><meshStandardMaterial color="#9ca3af" metalness={0.8}/></mesh>
    </group>
  </group>
}

// ---- robots --------------------------------------------------------------------------

type RobotProps = {
  a: CityAgent, movers: React.RefObject<Record<string, Mover>>, spot: Spot | undefined, selected: boolean,
  talking: boolean, labels: boolean, onSelect: (id: string) => void,
}

const Robot = memo(function Robot({ a, movers, spot, selected, talking, labels, onSelect }: RobotProps) {
  const root = useRef<THREE.Group>(null)
  const body = useRef<THREE.Group>(null)
  const legL = useRef<THREE.Group>(null), legR = useRef<THREE.Group>(null)
  const armL = useRef<THREE.Group>(null), armR = useRef<THREE.Group>(null)
  const eyes = useRef<THREE.Group>(null)
  const ring = useRef<THREE.Mesh>(null)
  const [walking, setWalking] = useState(false)
  const seed = useMemo(() => (hash(a.id) % 1000) / 100, [a.id])
  const color = a.look.color
  const status = STATUS[a.status] ?? STATUS.idle
  const statusColor = useMemo(() => new THREE.Color(status.color), [status.color])
  const badge = useMemo(() => neon(color, 0.6), [color])
  const logo = dashxLogoTexture()
  const portal = useOverlay()

  useFrame(({ clock }, dt) => {
    const mv = movers.current?.[a.id]
    if (!mv || !root.current) return
    const t = clock.elapsedTime + seed
    const moving = mv.path.length > 0
    if (moving !== walking) setWalking(moving)
    root.current.position.set(mv.x, 0, mv.z)
    root.current.rotation.y = mv.face
    const pose: Pose | 'walk' = moving ? 'walk' : spot?.pose ?? 'stand'
    const sitting = pose === 'desk' || pose === 'sit'
    const swing = pose === 'walk' ? Math.sin(t * 9) : 0
    const lerp = (o: THREE.Object3D | null, x: number, z = 0) => {
      if (!o) return
      const k = Math.min(1, dt * 10)
      o.rotation.x += (x - o.rotation.x) * k
      o.rotation.z += (z - o.rotation.z) * k
    }
    if (body.current) body.current.position.y = sitting ? -0.02 : pose === 'walk' ? Math.abs(swing) * 0.035 : Math.sin(t * 2) * 0.008
    lerp(legL.current, sitting ? -1.45 : swing * 0.6)
    lerp(legR.current, sitting ? -1.45 : -swing * 0.6)
    const typing = pose === 'desk' && a.status === 'running'
    if (pose === 'walk') { lerp(armL.current, -swing * 0.55); lerp(armR.current, swing * 0.55) }
    else if (pose === 'desk') {
      lerp(armL.current, -1.2 + (typing ? Math.sin(t * 16) * 0.1 : 0), -0.15)
      lerp(armR.current, -1.2 + (typing ? Math.sin(t * 16 + 1.7) * 0.1 : 0), 0.15)
    } else if (pose === 'present') { lerp(armL.current, 0, -0.1); lerp(armR.current, -2.0 + Math.sin(t * 2.4) * 0.3, 0.35) }
    else if (pose === 'sit') { lerp(armL.current, -0.5 + (talking ? Math.sin(t * 5) * 0.2 : 0), -0.1); lerp(armR.current, -0.5, 0.1) }
    else { lerp(armL.current, 0, -0.08); lerp(armR.current, 0, 0.08) }
    if (eyes.current) eyes.current.scale.y = (t % 4.3) < 0.12 ? 0.15 : 1
    if (ring.current) {
      ring.current.rotation.z += dt * 1.5
      const m = ring.current.material as THREE.MeshStandardMaterial
      m.emissiveIntensity = a.status === 'waiting_approval' ? 1.5 + Math.sin(t * 6) * 1.2 : 2
    }
  })

  const white = <meshStandardMaterial color="#f4f6f9" roughness={0.32} metalness={0.05}/>
  const lit = (c: THREE.Color, i = 3) => <meshStandardMaterial color={c} emissive={c} emissiveIntensity={i} toneMapped={false}/>
  return <group ref={root} scale={1.3}
    onClick={e => { e.stopPropagation(); onSelect(a.id) }}
    onPointerOver={e => { e.stopPropagation(); document.body.style.cursor = 'pointer' }}
    onPointerOut={() => { document.body.style.cursor = '' }}>
    {selected && <mesh rotation-x={-Math.PI / 2} position-y={0.02}><ringGeometry args={[0.38, 0.48, 40]}/><meshBasicMaterial color="#facc15" toneMapped={false}/></mesh>}
    <group ref={body}>
      {/* legs */}
      {[[-0.09, legL], [0.09, legR]].map(([x, ref]) => <group key={x as number} ref={ref as React.RefObject<THREE.Group>} position={[x as number, 0.38, 0]}>
        <mesh position={[0, -0.17, 0]} castShadow><capsuleGeometry args={[0.07, 0.2, 4, 10]}/>{white}</mesh>
      </group>)}
      {/* body */}
      <mesh position={[0, 0.64, 0]} castShadow><capsuleGeometry args={[0.2, 0.2, 6, 16]}/>{white}</mesh>
      {/* DashX logo on the chest and the back, with a thin ring in the agent's colour */}
      <mesh position={[0, 0.68, 0.203]}><planeGeometry args={[0.15, 0.15]}/><meshStandardMaterial map={logo} transparent roughness={0.35} emissive="#ffffff" emissiveMap={logo} emissiveIntensity={0.35}/></mesh>
      <mesh position={[0, 0.68, 0.2]}><ringGeometry args={[0.105, 0.118, 32]}/>{lit(badge, 2.5)}</mesh>
      <mesh position={[0, 0.66, -0.203]} rotation-y={Math.PI}><planeGeometry args={[0.17, 0.17]}/><meshStandardMaterial map={logo} transparent roughness={0.35} emissive="#ffffff" emissiveMap={logo} emissiveIntensity={0.35}/></mesh>
      {/* arms */}
      {[[-0.25, armL], [0.25, armR]].map(([x, ref]) => <group key={x as number} ref={ref as React.RefObject<THREE.Group>} position={[x as number, 0.84, 0]}>
        <mesh position={[0, -0.15, 0]} castShadow><capsuleGeometry args={[0.055, 0.2, 4, 10]}/>{white}</mesh>
      </group>)}
      {/* head */}
      <group position={[0, 1.18, 0]}>
        <mesh scale={[1.12, 0.92, 1]} castShadow><sphereGeometry args={[0.27, 28, 20]}/>{white}</mesh>
        <mesh position={[0, -0.01, 0.1]} scale={[0.86, 0.6, 0.72]}><sphereGeometry args={[0.27, 28, 20]}/><meshStandardMaterial color="#05070c" roughness={0.12} metalness={0.6}/></mesh>
        <group ref={eyes} position={[0, 0.02, 0.29]}>
          {[-0.075, 0.075].map(x => <mesh key={x} position={[x, 0, 0]} scale={[1, 1.35, 0.5]}><sphereGeometry args={[0.034, 12, 10]}/>{lit(new THREE.Color('#5ff3ff'), 4)}</mesh>)}
        </group>
        <mesh position={[0, -0.05, 0.285]} rotation-z={Math.PI}><torusGeometry args={[0.045, 0.009, 6, 16, Math.PI]}/>{lit(new THREE.Color('#5ff3ff'), 3)}</mesh>
        {/* headphones in the agent's colour */}
        <mesh rotation-y={Math.PI / 2}><torusGeometry args={[0.31, 0.022, 8, 28, Math.PI]}/><meshStandardMaterial color={color} roughness={0.4}/></mesh>
        {[-0.31, 0.31].map(x => <mesh key={x} position={[x, 0, 0]} rotation-z={Math.PI / 2}><cylinderGeometry args={[0.075, 0.075, 0.07, 18]}/><meshStandardMaterial color={color} roughness={0.4}/></mesh>)}
      </group>
      {/* status halo */}
      <mesh ref={ring} position={[0, 1.62, 0]} rotation-x={Math.PI / 2}><torusGeometry args={[0.13, 0.018, 8, 32]}/>{lit(statusColor, 2)}</mesh>
    </group>
    <Html portal={portal} position={[0, 1.95, 0]} center zIndexRange={[12, 0]} style={{ pointerEvents: 'none' }}>
      <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 3, whiteSpace: 'nowrap' }}>
        {talking && <div style={{ background: '#f8fafc', color: '#0f172a', borderRadius: 10, padding: '1px 8px', font: '700 12px/1.3 Inter, -apple-system, BlinkMacSystemFont, \'Segoe UI\', sans-serif', letterSpacing: 2 }}>• • •</div>}
        {a.mac && <div style={{ maxWidth: 200, overflow: 'hidden', textOverflow: 'ellipsis', background: '#be123c', color: '#fff', borderRadius: 6, padding: '1px 7px', font: '600 11px/1.4 Inter, -apple-system, BlinkMacSystemFont, \'Segoe UI\', sans-serif' }}>🖱 {a.mac.doing || `uses ${a.mac.app}`}</div>}
        {labels && a.task && !walking && !spot?.meeting && <div style={{ maxWidth: 170, overflow: 'hidden', textOverflow: 'ellipsis', background: 'rgba(2,6,23,.78)', border: `1px solid ${status.color}88`, color: '#e2e8f0', borderRadius: 6, padding: '1px 6px', font: '11px/1.35 Inter, -apple-system, BlinkMacSystemFont, \'Segoe UI\', sans-serif' }}>{a.task.title}</div>}
        <div style={{ background: selected ? '#facc15' : 'rgba(2,6,23,.72)', color: selected ? '#0f172a' : '#f1f5f9', border: `1px solid ${color}`, borderRadius: 999, padding: '0 7px', font: '600 11px/1.5 Inter, -apple-system, BlinkMacSystemFont, \'Segoe UI\', sans-serif' }}>{a.name}</div>
      </div>
    </Html>
  </group>
})

// ---- signs and the base -----------------------------------------------------------

function Sign({ room, at }: { room: Room, at: V2 }) {
  const c = accent(room.color)
  const portal = useOverlay()
  return <Html portal={portal} position={[at[0], WALL_H + 0.45, at[1]]} center zIndexRange={[10, 0]} style={{ pointerEvents: 'none' }}>
    <div style={{
      color: c, border: `1.5px solid ${c}`, borderRadius: 7, padding: '2px 12px', whiteSpace: 'nowrap',
      background: 'rgba(3,7,18,.62)', textShadow: `0 0 6px ${c}, 0 0 16px ${c}`,
      boxShadow: `0 0 12px ${c}, inset 0 0 10px ${c}55`, font: '700 12px/1.45 Inter, -apple-system, BlinkMacSystemFont, \'Segoe UI\', sans-serif', letterSpacing: '0.2em', textTransform: 'uppercase',
    }}>{room.name}</div>
  </Html>
}

function FloorLogos({ outer }: { outer: number }) {
  const logo = dashxLogoTexture()
  // eight DashX marks evenly around the building, between the offices and the
  // windows, each halfway between two planters (which stand at multiples of 45°)
  const e = Math.PI / 8
  const spots = Array.from({ length: 8 }, (_, i) => (2 * i + 1) * e)
  return <group>{spots.map(a => {
    const R = outer + 1.7
    return <mesh key={a} position={[Math.cos(a) * R, 0.006, Math.sin(a) * R]} rotation-x={-Math.PI / 2} rotation-z={Math.PI / 2 - a} receiveShadow>
      <planeGeometry args={[1.5, 1.5]}/>
      <meshStandardMaterial map={logo} transparent opacity={0.9} roughness={0.25} metalness={0.2} emissive="#ffffff" emissiveMap={logo} emissiveIntensity={0.25} polygonOffset polygonOffsetFactor={-2}/>
    </mesh>
  })}</group>
}

function Base({ g }: { g: Geo }) {
  const outer = vertexR(ROOM_OUT, g) + 0.9
  return <group>
    <FloorLogos outer={outer}/>
    <mesh rotation-x={-Math.PI / 2} position-y={-0.005} receiveShadow><circleGeometry args={[outer, 72]}/><meshStandardMaterial color="#111a2b" roughness={0.35} metalness={0.4}/></mesh>
    <mesh rotation-x={-Math.PI / 2} position-y={0.003}><ringGeometry args={[RING - 0.04, RING + 0.04, 96]}/><meshBasicMaterial color="#38bdf8" toneMapped={false} transparent opacity={0.85}/></mesh>
    <mesh rotation-x={-Math.PI / 2} position-y={0.003}><ringGeometry args={[outer - 0.06, outer, 120]}/><meshBasicMaterial color="#6366f1" toneMapped={false}/></mesh>
    {g.wedges.map(w => {
      const c = neon(w.room.color, 0.6)
      const [x, z] = P((CONF_APO + ROOM_IN) / 2, w.angle)
      return <mesh key={w.room.id} position={[x, 0.004, z]} rotation-x={-Math.PI / 2} rotation-z={-w.angle}>
        <planeGeometry args={[ROOM_IN - CONF_APO - 0.3, 0.07]}/><meshBasicMaterial color={c} toneMapped={false}/>
      </mesh>
    })}
  </group>
}

// ---- movement ------------------------------------------------------------------------

function useMovers(city: City, g: Geo) {
  const movers = useRef<Record<string, Mover>>({})
  const seen = useRef<Record<string, number>>({})
  const [sec, setSec] = useState(0)
  useEffect(() => { const t = window.setInterval(() => setSec(s => s + 1), 1000); return () => window.clearInterval(t) }, [])

  const plan = useMemo(() => {
    const now = Date.now()
    for (const grp of city.collaborations) if (!(grp.id in seen.current)) seen.current[grp.id] = now
    return computeSpots(city, g, seen.current, now)
    // sec re-evaluates briefings that just ended
  }, [city, g, sec]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const m = movers.current
    for (const [id, sp] of Object.entries(plan.spots)) {
      const key = `${sp.zone}:${sp.x.toFixed(2)},${sp.z.toFixed(2)}`
      const cur = m[id]
      if (!cur) { m[id] = { x: sp.x, z: sp.z, face: sp.face, zone: sp.zone, path: [], key }; continue }
      if (cur.key !== key) {
        cur.path = route(g, cur, sp)
        cur.key = key
        cur.zone = sp.zone
      }
    }
    for (const id of Object.keys(m)) if (!plan.spots[id]) delete m[id]
  }, [plan, g])

  useFrame((_, dt) => {
    const step = Math.min(dt, 0.1)
    for (const [id, mv] of Object.entries(movers.current)) {
      let budget = step * 1.7
      while (budget > 0 && mv.path.length) {
        const [nx, nz] = mv.path[0]
        const dx = nx - mv.x, dz = nz - mv.z
        const dist = Math.hypot(dx, dz)
        if (dist > 1e-4) mv.face = turn(mv.face, faceTo(dx, dz), step * 10)
        if (dist <= budget) { mv.x = nx; mv.z = nz; mv.path.shift(); budget -= dist }
        else { mv.x += dx / dist * budget; mv.z += dz / dist * budget; budget = 0 }
      }
      const sp = plan.spots[id]
      if (!mv.path.length && sp) mv.face = turn(mv.face, sp.face, step * 6)
    }
  })
  return { movers, spots: plan.spots, presenting: plan.presenting, sec }
}

function turn(from: number, to: number, k: number) {
  let d = to - from
  while (d > Math.PI) d -= 2 * Math.PI
  while (d < -Math.PI) d += 2 * Math.PI
  return from + d * Math.min(1, k)
}

// ---- scene -----------------------------------------------------------------------------

function Scene({ city, selected, labels, onSelect }: { city: City, selected: string | null, labels: boolean, onSelect: (id: string | null) => void }) {
  const roomsKey = JSON.stringify(city.layout.rooms)
  const g = useMemo(() => makeGeo(city.layout.rooms), [roomsKey]) // eslint-disable-line react-hooks/exhaustive-deps
  const screens = useCodeTextures()
  const { movers, spots, presenting, sec } = useMovers(city, g)
  const zoneOf = useMemo(() => new Map(g.wedges.map((w, i) => [w.room.id, i])), [g])
  const meetingIds = Object.entries(spots).filter(([, s]) => s.meeting).map(([id]) => id)
  const talker = meetingIds.length > 1 ? meetingIds[Math.floor(sec / 3) % meetingIds.length] : null

  // desks: one per agent slot in every office (at least two, so empty rooms look furnished)
  const desks = useMemo(() => {
    const per: Record<string, CityAgent[]> = {}
    for (const a of [...city.agents].sort((x, y) => x.id.localeCompare(y.id))) (per[a.room] ??= []).push(a)
    const out: { key: string, x: number, z: number, rot: number, owner?: CityAgent }[] = []
    g.wedges.forEach((w, k) => {
      if (w.room.kind !== 'office') return
      const list = per[w.room.id] ?? []
      const n = Math.min(DESK_SLOTS.length, Math.max(list.length, 4))
      for (let s = 0; s < n; s++) {
        const d = deskSpot(g, k, s)
        out.push({ key: `${w.room.id}-${s}`, x: d.desk[0], z: d.desk[1], rot: d.deskRot, owner: list[s] })
      }
    })
    return out
  }, [city.agents, g])

  return <>
    <color attach="background" args={['#05061a']}/>
    <fog attach="fog" args={['#0d1233', 45, 340]}/>
    <World radius={vertexR(ROOM_OUT, g) + 0.9}/>
    <ambientLight intensity={0.35}/>
    <hemisphereLight args={['#bcd7ff', '#2a1d12', 0.55]}/>
    <directionalLight position={[10, 22, 14]} intensity={1.3} castShadow shadow-mapSize={[2048, 2048]}
      shadow-camera-left={-18} shadow-camera-right={18} shadow-camera-top={18} shadow-camera-bottom={-18} shadow-bias={-0.0005}/>
    <Base g={g}/>
    <group onPointerMissed={() => onSelect(null)}>
      {g.wedges.map((w, k) => <Wedge key={w.room.id} g={g} k={k}
        busy={city.agents.some(a => a.room === w.room.id && a.status === 'running')}/>)}
      {g.conf && <Conference g={g} screen={screens[0]} presenting={presenting}/>}
      {desks.map((d, i) => {
        const sp = d.owner ? spots[d.owner.id] : undefined
        const home = !!d.owner && sp?.pose === 'desk' && !movers.current[d.owner.id]?.path.length && zoneOf.get(d.owner.room) === sp.zone
        return <Desk key={d.key} x={d.x} z={d.z} rot={d.rot} screen={screens[1 + (i % 2)]}
          working={home && d.owner?.status === 'running'} glow={neon(d.owner?.look.color ?? '#64748b', 0.6)}/>
      })}
      {city.agents.map(a => <Robot key={a.id} a={a} movers={movers} spot={spots[a.id]} selected={selected === a.id}
        talking={talker === a.id} labels={labels} onSelect={id => onSelect(id === selected ? null : id)}/>)}
    </group>
    {g.wedges.map(w => <Sign key={w.room.id} room={w.room} at={P(ROOM_OUT - 0.4, w.angle)}/>)}
    {g.conf && <Sign room={g.conf} at={P(CONF_APO, -Math.PI / 2)}/>}
    <OrbitControls makeDefault target={[0, 0.3, 1]} enableDamping dampingFactor={0.08} minDistance={7} maxDistance={36}
      minPolarAngle={0.25} maxPolarAngle={1.32} enablePan screenSpacePanning={false}/>
    <EffectComposer multisampling={4}>
      <Bloom luminanceThreshold={1} luminanceSmoothing={0.15} intensity={1.1} mipmapBlur/>
      <Vignette offset={0.25} darkness={0.55}/>
    </EffectComposer>
  </>
}

export default function BotCity3D({ city, selected, labels, onSelect }: {
  city: City, selected: string | null, labels: boolean, onSelect: (id: string | null) => void,
}) {
  const overlay = useRef<HTMLDivElement>(null)
  return <div className="relative h-[min(72vh,760px)] min-h-[460px] w-full overflow-hidden rounded-lg">
    <Canvas shadows dpr={[1, 2]} camera={{ position: [0, 13, 19], fov: 42, near: 0.3, far: 1000 }}
      gl={{ antialias: true, powerPreference: 'high-performance' }}>
      <Overlay.Provider value={overlay}>
        <Scene city={city} selected={selected} labels={labels} onSelect={onSelect}/>
      </Overlay.Provider>
    </Canvas>
    <div ref={overlay} className="pointer-events-none absolute inset-0 overflow-hidden"/>
    <div className="pointer-events-none absolute bottom-2 left-3 text-[11px] text-[#94a3b8]">
      Drag to rotate · scroll to zoom · right-drag to move
    </div>
  </div>
}
