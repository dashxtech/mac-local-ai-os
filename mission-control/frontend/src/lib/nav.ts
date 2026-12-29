// Tiny app-wide navigation bus: any page can open another page, and the Hub
// can be opened with a prepared ask (Cmd+K, Tools page ...).
export const NAV_EVENT = 'laios:navigate'

type Pending = { text: string, mode?: 'auto' | 'chat' | 'agent', agent?: string, send?: boolean }
let pendingAsk: Pending | null = null

export function go(page: string) {
  window.dispatchEvent(new CustomEvent(NAV_EVENT, { detail: page }))
}

/** Open the Hub with this ask filled in (and sent when send is true). */
export function askInHub(ask: Pending) {
  pendingAsk = ask
  window.dispatchEvent(new CustomEvent('laios:hub-ask'))
  go('Hub')
}

export function takePendingAsk(): Pending | null {
  const p = pendingAsk
  pendingAsk = null
  return p
}

let pendingConversation: string | null = null

/** Open Ask AI with this saved conversation. */
export function openInAskAI(id: string) {
  pendingConversation = id
  window.dispatchEvent(new CustomEvent('laios:open-conversation'))
  go('Ask AI')
}

export function takePendingConversation(): string | null {
  const id = pendingConversation
  pendingConversation = null
  return id
}

let pendingToolsTab: string | null = null

/** Open Tools on one of its tabs (e.g. "sandbox"). */
export function openToolsTab(tab: string) {
  pendingToolsTab = tab
  window.dispatchEvent(new CustomEvent('laios:tools-tab', { detail: tab }))
  go('Tools')
}

export function takePendingToolsTab(): string | null {
  const t = pendingToolsTab
  pendingToolsTab = null
  return t
}

let pendingSettingsTab: string | null = null

/** Open Settings on one of its tabs (e.g. "channels"). */
export function openSettingsTab(tab: string) {
  pendingSettingsTab = tab
  window.dispatchEvent(new CustomEvent('laios:settings-tab', { detail: tab }))
  go('Settings')
}

export function takePendingSettingsTab(): string | null {
  const t = pendingSettingsTab
  pendingSettingsTab = null
  return t
}

let pendingMarketTab: string | null = null

/** Open the Marketplace on one of its tabs (apps, agent, skill, workflow, bundle, installed). */
export function openMarketplaceTab(tab: string) {
  pendingMarketTab = tab
  window.dispatchEvent(new CustomEvent('laios:market-tab', { detail: tab }))
  go('Marketplace')
}

export function takePendingMarketTab(): string | null {
  const t = pendingMarketTab
  pendingMarketTab = null
  return t
}
