// Every GET to the app's API gets a time limit, so a request stuck on a slow
// remote link (for example through DashX) cannot hold up the next refresh.
// Requests with their own signal, uploads/streams (POST) and downloads are left alone.
const LIMIT_MS = 15000
const SKIP = /\/(export|download|logs\/follow)\b/

export function installFetchTimeout() {
  const w = window as Window & { __laiosFetch?: boolean }
  if (w.__laiosFetch) return
  w.__laiosFetch = true
  const original = window.fetch.bind(window)
  window.fetch = (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
    const method = (init.method ?? (input instanceof Request ? input.method : 'GET')).toUpperCase()
    if (init.signal || method !== 'GET' || !url.includes('/api/') || SKIP.test(url)) return original(input, init)
    return original(input, { ...init, signal: AbortSignal.timeout(LIMIT_MS) }).catch((e: unknown) => {
      if (e instanceof DOMException && e.name === 'TimeoutError') throw new Error('The Mac did not answer within 15 s')
      throw e
    })
  }
}
