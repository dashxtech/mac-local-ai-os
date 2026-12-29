// The DashX mark (blue-violet rounded square with a white X) as a texture, drawn
// on a canvas so it needs no image file and stays sharp. One shared texture.
import * as THREE from 'three'

let cached: THREE.CanvasTexture | null = null

export function dashxLogoTexture() {
  if (cached) return cached
  const S = 256, r = 60, c = document.createElement('canvas')
  c.width = c.height = S
  const g = c.getContext('2d')!
  const grad = g.createLinearGradient(0, 0, S, S)
  grad.addColorStop(0, '#3b82f6'); grad.addColorStop(1, '#6d5ef6')
  g.fillStyle = grad
  g.beginPath()
  g.moveTo(r, 0); g.arcTo(S, 0, S, S, r); g.arcTo(S, S, 0, S, r); g.arcTo(0, S, 0, 0, r); g.arcTo(0, 0, S, 0, r)
  g.closePath(); g.fill()
  g.strokeStyle = '#ffffff'; g.lineWidth = 32; g.lineCap = 'round'
  g.beginPath(); g.moveTo(84, 84); g.lineTo(172, 172); g.moveTo(172, 84); g.lineTo(84, 172); g.stroke()
  cached = new THREE.CanvasTexture(c)
  cached.colorSpace = THREE.SRGBColorSpace
  cached.anisotropy = 8
  return cached
}
