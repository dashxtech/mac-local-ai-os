// The world around the Bot City office: the office is one floor high up in a glass
// skyscraper. Around it: polished floor, columns, floor-to-ceiling glass with
// mullions, and far below a night city that is only lights and haze.
// Everything is generated in code (no image files), so it works offline.
import { useMemo, useRef } from 'react'
import { useFrame, useThree } from '@react-three/fiber'
import { Stars } from '@react-three/drei'
import * as THREE from 'three'

const SIDES = 8
const CEIL = 4.4          // height of the floor (glass wall)
const DROP = 82           // how far below us the street is (about 20 floors)

function rand(seed: number) {
  let s = seed >>> 0
  return () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296 }
}

/** Night sky: deep blue at the top, warm city glow at the horizon. */
function Sky() {
  const mat = useMemo(() => new THREE.ShaderMaterial({
    side: THREE.BackSide, depthWrite: false, fog: false,
    uniforms: {
      top: { value: new THREE.Color('#03040d') },
      mid: { value: new THREE.Color('#0c1438') },
      horizon: { value: new THREE.Color('#2b2357') },
      glow: { value: new THREE.Color('#ff9a6b') },
    },
    vertexShader: 'varying vec3 vP; void main(){ vP = normalize(position); gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.0); }',
    fragmentShader: `uniform vec3 top; uniform vec3 mid; uniform vec3 horizon; uniform vec3 glow; varying vec3 vP;
      void main(){
        float h = vP.y;
        vec3 c = mix(horizon, mid, smoothstep(-0.05, 0.22, h));
        c = mix(c, top, smoothstep(0.22, 0.8, h));
        c += glow * 0.16 * exp(-abs(h + 0.03) * 14.0);
        if (h < -0.05) c = mix(horizon, vec3(0.02, 0.025, 0.06), smoothstep(-0.05, -0.4, h));
        gl_FragColor = vec4(c, 1.0);
      }`,
  }), [])
  return <mesh material={mat} renderOrder={-10}><sphereGeometry args={[480, 48, 24]}/></mesh>
}

/** The city far below: street grid, car lights and windows painted as glowing points. */
function cityLightsTexture() {
  const S = 2048
  const c = document.createElement('canvas')
  c.width = c.height = S
  const g = c.getContext('2d')!
  g.fillStyle = '#04050b'; g.fillRect(0, 0, S, S)
  const r = rand(11)
  // blocks with lit windows
  for (let i = 0; i < 2600; i++) {
    const x = r() * S, y = r() * S, w = 6 + r() * 26, h = 6 + r() * 26
    g.fillStyle = `rgba(${20 + r() * 20},${24 + r() * 20},${40 + r() * 30},0.9)`
    g.fillRect(x, y, w, h)
    const n = Math.floor(r() * 6)
    for (let k = 0; k < n; k++) {
      g.fillStyle = r() > 0.8 ? 'rgba(160,200,255,0.85)' : 'rgba(255,214,160,0.8)'
      g.fillRect(x + r() * w, y + r() * h, 1.6, 1.6)
    }
  }
  // streets: warm main roads and cooler side streets, with soft glow
  const road = (x0: number, y0: number, x1: number, y1: number, col: string, wd: number) => {
    g.strokeStyle = col; g.lineWidth = wd; g.shadowColor = col; g.shadowBlur = wd * 4
    g.beginPath(); g.moveTo(x0, y0); g.lineTo(x1, y1); g.stroke()
  }
  for (let i = 0; i <= S; i += 64) {
    const main = i % 256 === 0
    const col = main ? 'rgba(255,170,90,0.75)' : 'rgba(120,150,220,0.35)'
    road(i + (r() - 0.5) * 6, 0, i + (r() - 0.5) * 6, S, col, main ? 3 : 1.2)
    road(0, i + (r() - 0.5) * 6, S, i + (r() - 0.5) * 6, col, main ? 3 : 1.2)
  }
  g.shadowBlur = 0
  // car lights along the main roads
  for (let i = 0; i < 1800; i++) {
    const along = r() * S, line = Math.floor(r() * (S / 256 + 1)) * 256
    g.fillStyle = r() > 0.5 ? 'rgba(255,240,220,0.95)' : 'rgba(255,70,60,0.9)'
    if (r() > 0.5) g.fillRect(line - 1.5 + r() * 3, along, 2, 2); else g.fillRect(along, line - 1.5 + r() * 3, 2, 2)
  }
  const t = new THREE.CanvasTexture(c)
  t.colorSpace = THREE.SRGBColorSpace
  t.wrapS = t.wrapT = THREE.RepeatWrapping
  t.repeat.set(3, 3)
  t.anisotropy = 8
  return t
}

function CityBelow() {
  const tex = useMemo(() => cityLightsTexture(), [])
  return <mesh rotation-x={-Math.PI / 2} position-y={-DROP}>
    <circleGeometry args={[900, 64]}/>
    <meshBasicMaterial map={tex} color="#c9d4ff"/>
  </mesh>
}

/** A few other skyscrapers far away: dark glass silhouettes softened by haze. */
function Neighbours() {
  const mesh = useMemo(() => {
    const r = rand(5)
    const items: { x: number, z: number, w: number, h: number, rot: number }[] = []
    for (let i = 0; i < 46; i++) {
      const a = r() * Math.PI * 2, d = 150 + r() * 210
      items.push({ x: Math.cos(a) * d, z: Math.sin(a) * d, w: 10 + r() * 14, h: DROP - 25 + r() * 70, rot: r() * Math.PI })
    }
    const c = document.createElement('canvas')
    c.width = 64; c.height = 256
    const g = c.getContext('2d')!
    g.fillStyle = '#05070f'; g.fillRect(0, 0, 64, 256)
    for (let y = 2; y < 256; y += 4) for (let x = 2; x < 62; x += 4) {
      const v = r()
      if (v > 0.9) { g.fillStyle = v > 0.97 ? '#9cc3ff' : '#ffcf99'; g.fillRect(x, y, 2, 2) }
    }
    const tex = new THREE.CanvasTexture(c)
    tex.colorSpace = THREE.SRGBColorSpace
    const mat = new THREE.MeshStandardMaterial({ color: '#0a0e1c', emissive: '#ffffff', emissiveMap: tex, emissiveIntensity: 0.35, roughness: 0.3, metalness: 0.6 })
    const m = new THREE.InstancedMesh(new THREE.BoxGeometry(1, 1, 1), mat, items.length)
    const mx = new THREE.Matrix4(), up = new THREE.Vector3(0, 1, 0)
    items.forEach((t, i) => m.setMatrixAt(i, mx.compose(new THREE.Vector3(t.x, -DROP + t.h / 2, t.z),
      new THREE.Quaternion().setFromAxisAngle(up, t.rot), new THREE.Vector3(t.w, t.h, t.w))))
    return m
  }, [])
  return <primitive object={mesh}/>
}

/** Polished stone floor plate with a faint tile pattern. */
function floorTexture() {
  const c = document.createElement('canvas')
  c.width = c.height = 512
  const g = c.getContext('2d')!
  g.fillStyle = '#1b2231'; g.fillRect(0, 0, 512, 512)
  const r = rand(3)
  for (let y = 0; y < 512; y += 128) for (let x = 0; x < 512; x += 128) {
    const v = 26 + r() * 8
    g.fillStyle = `rgb(${v},${v + 6},${v + 18})`; g.fillRect(x + 1, y + 1, 126, 126)
  }
  const t = new THREE.CanvasTexture(c)
  t.colorSpace = THREE.SRGBColorSpace
  t.wrapS = t.wrapT = THREE.RepeatWrapping
  t.repeat.set(0.12, 0.12)
  return t
}

type XZ = [number, number]
type Side = { a: XZ, b: XZ, mid: XZ, len: number, rot: number, normal: XZ }

function sides(R: number): Side[] {
  const out: Side[] = []
  for (let i = 0; i < SIDES; i++) {
    const a0 = (i / SIDES) * Math.PI * 2 + Math.PI / SIDES, a1 = ((i + 1) / SIDES) * Math.PI * 2 + Math.PI / SIDES
    const a: XZ = [Math.cos(a0) * R, Math.sin(a0) * R], b: XZ = [Math.cos(a1) * R, Math.sin(a1) * R]
    const mid: XZ = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]
    const l = Math.hypot(mid[0], mid[1])
    out.push({ a, b, mid, len: Math.hypot(b[0] - a[0], b[1] - a[1]), rot: -Math.atan2(b[1] - a[1], b[0] - a[0]), normal: [mid[0] / l, mid[1] / l] })
  }
  return out
}

const glassMat = new THREE.MeshPhysicalMaterial({ color: '#8fb8ff', transparent: true, opacity: 0.13, roughness: 0.05, metalness: 0.2, depthWrite: false, side: THREE.DoubleSide })
const frameMat = new THREE.MeshStandardMaterial({ color: '#2a3142', metalness: 0.8, roughness: 0.3 })

/** One side of the curtain wall. It sinks to a low railing when it is between the camera and the office. */
function GlassSide({ s }: { s: Side }) {
  const ref = useRef<THREE.Group>(null)
  const { camera } = useThree()
  const mullions = Math.max(2, Math.round(s.len / 2.4))
  useFrame((_, dt) => {
    if (!ref.current) return
    const c = camera.position, l = Math.hypot(c.x, c.z) || 1
    const toward = (c.x * s.normal[0] + c.z * s.normal[1]) / l
    const goal = toward > 0.2 ? 0.22 : 1
    const y = ref.current.scale.y
    ref.current.scale.y = y + (goal - y) * Math.min(1, dt * 5)
  })
  return <group position={[s.mid[0], 0, s.mid[1]]} rotation-y={s.rot}>
    <group ref={ref}>
      <mesh position={[0, CEIL / 2, 0]} material={glassMat}><planeGeometry args={[s.len, CEIL]}/></mesh>
      {Array.from({ length: mullions + 1 }, (_, i) => <mesh key={i} material={frameMat}
        position={[-s.len / 2 + (s.len / mullions) * i, CEIL / 2, 0]}><boxGeometry args={[0.07, CEIL, 0.1]}/></mesh>)}
      <mesh material={frameMat} position={[0, CEIL, 0]}><boxGeometry args={[s.len, 0.12, 0.16]}/></mesh>
      {/* warm LED strip under the ceiling edge */}
      <mesh position={[0, CEIL - 0.1, -0.1]}><boxGeometry args={[s.len, 0.03, 0.03]}/><meshBasicMaterial color="#ffd7a3" toneMapped={false}/></mesh>
    </group>
    <mesh material={frameMat} position={[0, 0.06, 0]}><boxGeometry args={[s.len, 0.12, 0.14]}/></mesh>
  </group>
}

function Planter({ x, z }: { x: number, z: number }) {
  return <group position={[x, 0, z]}>
    <mesh position-y={0.3} castShadow><cylinderGeometry args={[0.38, 0.32, 0.6, 20]}/><meshStandardMaterial color="#e5e7eb" roughness={0.5}/></mesh>
    {[0, 1, 2, 3].map(i => <mesh key={i} castShadow position={[Math.cos(i * 1.7) * 0.15, 0.85 + i * 0.16, Math.sin(i * 1.7) * 0.15]}>
      <icosahedronGeometry args={[0.32 - i * 0.04, 0]}/><meshStandardMaterial color={i % 2 ? '#15803d' : '#16a34a'} roughness={0.8} flatShading/></mesh>)}
  </group>
}

export function World({ radius }: { radius: number }) {
  // floor plate: an octagon a few metres bigger than the office
  const R = (radius + 4.6) / Math.cos(Math.PI / SIDES)
  const sideList = useMemo(() => sides(R), [R])
  const floorTex = useMemo(() => floorTexture(), [])
  const plate = useMemo(() => {
    const sh = new THREE.Shape()
    sideList.forEach((s, i) => { if (i) sh.lineTo(s.a[0], -s.a[1]); else sh.moveTo(s.a[0], -s.a[1]) })
    sh.closePath()
    return sh
  }, [sideList])
  return <>
    <Sky/>
    <Stars radius={300} depth={60} count={1200} factor={4} saturation={0.3} fade speed={0.3}/>
    <CityBelow/>
    <Neighbours/>
    {/* floor plate and the slab edge seen from outside */}
    <mesh rotation-x={-Math.PI / 2} position-y={-0.02} receiveShadow>
      <shapeGeometry args={[plate]}/>
      <meshStandardMaterial map={floorTex} color="#c8d0e0" roughness={0.22} metalness={0.35}/>
    </mesh>
    <mesh position-y={-0.45} rotation-y={Math.PI / SIDES}>
      <cylinderGeometry args={[R + 0.05, R + 0.05, 0.86, SIDES, 1, true]}/>
      <meshStandardMaterial color="#1a2030" metalness={0.7} roughness={0.35} side={THREE.DoubleSide}/>
    </mesh>
    {/* the tower facade going down to the street */}
    <mesh position-y={-0.9 - DROP / 2} rotation-y={Math.PI / SIDES}>
      <cylinderGeometry args={[R, R * 1.04, DROP, SIDES, 1, true]}/>
      <meshStandardMaterial color="#0d1424" metalness={0.9} roughness={0.15}/>
    </mesh>
    {sideList.map((s, i) => <GlassSide key={i} s={s}/>)}
    {/* columns at the corners of the floor */}
    {sideList.map((s, i) => <mesh key={i} position={[s.a[0] * 0.93, CEIL / 2, s.a[1] * 0.93]} castShadow receiveShadow>
      <boxGeometry args={[0.55, CEIL, 0.55]}/><meshStandardMaterial color="#cfd5df" roughness={0.6}/>
    </mesh>)}
    {/* planters along the windows */}
    {sideList.map((s, i) => <Planter key={i} x={s.mid[0] * 0.9} z={s.mid[1] * 0.9}/>)}
    {/* soft warm light over the floor */}
    <pointLight position={[0, CEIL - 0.3, 0]} intensity={10} distance={R * 1.6} color="#ffe2c2" decay={1.6}/>
  </>
}
