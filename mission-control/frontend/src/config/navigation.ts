import {
  LayoutDashboard, MessageSquare, FolderKanban,
  Bot, Building2, Workflow, CalendarClock,
  ShieldCheck, History, BrainCircuit, Route,
  Database, Wrench, Folder, Plug, Blocks,
  KeyRound, CreditCard, ChartNoAxesCombined,
  Cpu, MemoryStick, HardDrive, Zap, Server,
  Archive, Network, Bell, Shield, Settings,
  Activity, Sparkles, UserRound, WandSparkles, Monitor,
} from 'lucide-react'
import type { LucideIcon } from 'lucide-react'

export type ModuleStatus =
  | 'available'
  | 'partial'
  | 'planned'

export const navigation = [
  {
    title: 'Command Center',
    items: [
      { id: 'hub', name: 'Hub',
        icon: Sparkles, status: 'available' },
      { id: 'overview', name: 'Mission Control',
        icon: LayoutDashboard, status: 'available' },
      { id: 'ask', name: 'Ask AI',
        icon: MessageSquare, status: 'available' },
      { id: 'projects', name: 'Projects & Goals',
        icon: FolderKanban, status: 'available' },
    ],
  },
  {
    title: 'AI Workforce',
    items: [
      { id: 'agents', name: 'Agents',
        icon: Bot, status: 'available' },
      { id: 'bot-city', name: 'Bot City',
        icon: Building2, status: 'available' },
      { id: 'automations', name: 'Automations',
        icon: WandSparkles, status: 'available' },
      { id: 'approvals', name: 'Approvals',
        icon: ShieldCheck, status: 'available' },
      { id: 'runs', name: 'Activity & Runs',
        icon: History, status: 'available' },
    ],
  },
  {
    title: 'Intelligence',
    items: [
      { id: 'models', name: 'My Local Models',
        icon: BrainCircuit, status: 'available' },
      { id: 'router', name: 'Model Router',
        icon: Route, status: 'available' },
      { id: 'knowledge', name: 'Brain / Knowledge',
        icon: Database, status: 'available' },
      { id: 'tools', name: 'Tools',
        icon: Wrench, status: 'available' },
    ],
  },
  {
    title: 'Integrations',
    items: [
      { id: 'connections', name: 'Connections',
        icon: Plug, status: 'available' },
      { id: 'marketplace', name: 'Marketplace',
        icon: Blocks, status: 'available' },
      { id: 'usage', name: 'Usage & Costs',
        icon: ChartNoAxesCombined, status: 'available' },
    ],
  },
  {
    title: 'Infrastructure',
    items: [
      { id: 'mac', name: 'Mac',
        icon: Monitor, status: 'available' },
      { id: 'services', name: 'Services',
        icon: Server, status: 'available' },
      { id: 'backups', name: 'Backups',
        icon: Archive, status: 'available' },
      { id: 'nodes', name: 'Nodes',
        icon: Network, status: 'available' },
    ],
  },
  {
    title: 'System',
    items: [
      { id: 'security', name: 'Security',
        icon: Shield, status: 'available' },
      { id: 'settings', name: 'Settings',
        icon: Settings, status: 'available' },
      { id: 'diagnostics', name: 'Diagnostics',
        icon: Activity, status: 'available' },
    ],
  },
] as const

export const modules = navigation.flatMap(
  group => [...group.items]
)

export type ModuleId = typeof modules[number]['id']

export type PageTab = { page: string, label: string, icon: LucideIcon }

// Menu pages made of tabs. Each tab keeps the page name it had when it was its
// own menu item, so go('Workflows'), old links and saved actions still open it.
export const pageTabs: Partial<Record<string, PageTab[]>> = {
  'Projects & Goals': [
    { page: 'Projects & Goals', label: 'Projects', icon: FolderKanban },
    { page: 'Workspaces', label: 'Workspaces', icon: Folder },
  ],
  'Automations': [
    { page: 'Automations', label: 'Automations', icon: WandSparkles },
    { page: 'Workflows', label: 'Workflows', icon: Workflow },
    { page: 'Scheduler', label: 'Scheduler', icon: CalendarClock },
  ],
  'Approvals': [
    { page: 'Approvals', label: 'Approvals', icon: ShieldCheck },
    { page: 'Notifications', label: 'Notifications', icon: Bell },
  ],
  'My Local Models': [
    { page: 'My Local Models', label: 'Models', icon: BrainCircuit },
    { page: 'AI Engine', label: 'AI Engine', icon: Zap },
  ],
  'Brain / Knowledge': [
    { page: 'Brain / Knowledge', label: 'Knowledge', icon: Database },
    { page: 'Personal Memory', label: 'Personal Memory', icon: UserRound },
  ],
  'Connections': [
    { page: 'Connections', label: 'Connections', icon: Plug },
    { page: 'API Vault', label: 'API Vault', icon: KeyRound },
  ],
  'Usage & Costs': [
    { page: 'Usage & Costs', label: 'Usage & Costs', icon: ChartNoAxesCombined },
    { page: 'Subscriptions', label: 'Subscriptions', icon: CreditCard },
  ],
  'Mac': [
    { page: 'Hardware', label: 'Hardware', icon: Cpu },
    { page: 'Memory', label: 'Memory', icon: MemoryStick },
    { page: 'Storage', label: 'Storage', icon: HardDrive },
  ],
}

/** The menu page that shows this page ("Workflows" -> "Automations"). */
export function menuPageOf(page: string): string {
  if (page === 'Overview') return 'Mission Control'
  return Object.keys(pageTabs).find(
    name => pageTabs[name]!.some(t => t.page === page)) ?? page
}

/** What to open for a page name: a menu page with tabs opens its first tab. */
export function firstTabOf(page: string): string {
  const tabs = pageTabs[page]
  return tabs && !tabs.some(t => t.page === page) ? tabs[0].page : page
}

/** Tabs that are not menu items themselves and match a search. */
export function searchTabs(menuPage: string, search: string): PageTab[] {
  if (!search) return []
  return (pageTabs[menuPage] ?? []).filter(t =>
    t.page !== menuPage && t.page.toLowerCase().includes(search))
}
