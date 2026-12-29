// Agent answers sometimes arrive wrapped in the JSON action format
// ({"thought": ..., "final": "..."}), often with broken escapes. Show the answer.

const ESC: Record<string, string> = { n: '\n', t: '\t', r: '', '"': '"', '\\': '\\', '/': '/' }

function unescape(raw: string) {
  return raw.replace(/\\(u[0-9a-fA-F]{4}|.)/g, (_, e: string) =>
    e.length === 5 ? String.fromCharCode(parseInt(e.slice(1), 16)) : (ESC[e] ?? '\\' + e))
}

export function cleanResult(text: string | null | undefined): string {
  let t = (text ?? '').trim()
  for (let i = 0; i < 3 && t.startsWith('{') && t.slice(0, 4000).includes('"final"'); i++) {
    let next: string | null = null
    try {
      const o = JSON.parse(t)
      if (o && typeof o.final === 'string') next = o.final
    } catch {
      const m = /"final"\s*:\s*"/.exec(t)
      if (m) {
        let body = t.slice(m.index + m[0].length).trimEnd()
        if (body.endsWith('}')) body = body.slice(0, -1).trimEnd()
        if (body.endsWith('"')) body = body.slice(0, -1)
        next = unescape(body)
      }
    }
    if (next == null || next.trim() === t) break
    t = next.trim()
  }
  return t
}

/** One line for feeds: no Markdown symbols. */
export function oneLine(text: string, n = 120) {
  const s = cleanResult(text).replace(/[#*`>|_]+/g, ' ').replace(/\s+/g, ' ').trim()
  return s.length > n ? s.slice(0, n - 1) + '…' : s
}
