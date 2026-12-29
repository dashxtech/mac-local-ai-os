// DashX mark (blue rounded square with a white X), drawn inline so it is crisp at any size.
export function BrandLogo({ size = 42 }: { size?: number }) {
  return <svg width={size} height={size} viewBox="0 0 64 64" role="img" aria-label="DashX" className="shrink-0 drop-shadow-[0_4px_14px_rgba(79,110,247,0.45)]">
    <defs>
      <linearGradient id="dashx-g" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0" stopColor="#3b82f6"/>
        <stop offset="1" stopColor="#6d5ef6"/>
      </linearGradient>
    </defs>
    <rect width="64" height="64" rx="15" fill="url(#dashx-g)"/>
    <path d="M21 21 L43 43 M43 21 L21 43" stroke="#fff" strokeWidth="8" strokeLinecap="round"/>
  </svg>
}
