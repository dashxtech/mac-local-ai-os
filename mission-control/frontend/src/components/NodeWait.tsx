// Ask AI: what is going on while a node has not answered yet.
import { useEffect, useState } from 'react'

export function NodeWait() {
  const [s, setS] = useState(0)
  useEffect(() => {
    const t = setInterval(() => setS(v => v + 1), 1000)
    return () => clearInterval(t)
  }, [])
  return s < 5 ? <>Generating...</> : <>Waiting for the node, {Math.floor(s / 60)}:{String(s % 60).padStart(2, '0')}. If the model is not in its memory yet,
    loading it can take a few minutes. Keep this page open; the next answers from the same model start much faster.</>
}
