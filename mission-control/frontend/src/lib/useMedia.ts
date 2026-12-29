// True while a CSS media query matches (e.g. a wide screen vs a phone).
import { useEffect, useState } from 'react'

export function useMedia(query: string) {
  const [match, setMatch] = useState(() => typeof window !== 'undefined' && window.matchMedia(query).matches)
  useEffect(() => {
    const m = window.matchMedia(query)
    const on = () => setMatch(m.matches)
    on()
    m.addEventListener('change', on)
    return () => m.removeEventListener('change', on)
  }, [query])
  return match
}

/** Phones and narrow windows (below Tailwind's sm breakpoint). */
export const PHONE = '(max-width: 639px)'
