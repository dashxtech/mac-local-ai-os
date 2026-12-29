import { AskAI } from './AskAI'
import { HubPage } from './Hub'
import { RouterPage } from './Router'
import { ToolsPage } from './Tools'
import { SettingsPage } from './Settings'
import { ModelManager } from './ModelManager'
import { ConnectionsManager, VaultManager, SecurityCenter } from './Security'
import { AgentsManager, ApprovalsPanel, RunsPanel } from './Agents'
import { BotCity } from './BotCity'
import { AlertsPanel, BackupsPage, NodesPage, ServicesPage } from './Infra'
import { SubscriptionsPage, UsagePage } from './Usage'
import { MarketplacePage, MarketplaceRedirect, PageRedirect } from './Marketplace'
import { NotificationsPanel, SchedulerPanel, WorkflowsManager } from './Workflows'
import { KnowledgeManager, WorkspacesManager } from './Knowledge'
import { ProjectsPage } from './Projects'
import { MemoryPage } from './Memory'
import { AutomationsPage } from './Automations'
import { InboxPanel } from '../components/Inbox'

type Obj = Record<string, unknown>

export function WorkspacePage({ page }: {
  page: string
  modelName: string
  metrics: Obj
}) {
  switch (page) {
    case 'Agents': return <AgentsManager/>
    case 'Approvals': return <div className="space-y-5"><InboxPanel/><ApprovalsPanel standalone={false}/></div>
    case 'Brain / Knowledge': return <KnowledgeManager/>
    case 'Automations': return <AutomationsPage/>
    case 'Personal Memory': return <MemoryPage/>
    case 'Projects & Goals': return <ProjectsPage/>
    case 'Workspaces': return <WorkspacesManager/>
    case 'Activity & Runs': return <RunsPanel/>
    case 'My Local Models': return <ModelManager/>
    case 'Ask AI': return <AskAI/>
    case 'Connections': return <ConnectionsManager/>
    case 'API Vault': return <VaultManager/>
    case 'Security': return <SecurityCenter/>
    case 'Workflows': return <WorkflowsManager/>
    case 'Scheduler': return <SchedulerPanel/>
    case 'Notifications': return <div className="space-y-5"><AlertsPanel/><NotificationsPanel/></div>
    case 'Services': return <ServicesPage/>
    case 'Backups': return <BackupsPage/>
    case 'Nodes': return <NodesPage/>
    case 'Bot City': return <BotCity/>
    case 'Usage & Costs': return <UsagePage/>
    case 'Subscriptions': return <SubscriptionsPage/>
    case 'Marketplace': return <MarketplacePage/>
    case 'Settings': return <SettingsPage/>
    case 'Hub': return <HubPage/>
    case 'Model Router': return <RouterPage/>
    case 'Tools': return <ToolsPage/>
    // renamed: skills moved to Marketplace > Skills
    case 'Tools & Skills': return <PageRedirect to="Tools"/>
    // App Integrations and App Catalog are now Marketplace > Apps
    case 'App Integrations':
    case 'App Catalog': return <MarketplaceRedirect tab="apps"/>
    default: return null
  }
}

export const workspacePages = [
  'Agents', 'My Local Models', 'Ask AI',
  'Connections', 'Workflows', 'Automations', 'Bot City',
  'API Vault', 'Security', 'Approvals', 'Activity & Runs',
  'Brain / Knowledge', 'Personal Memory', 'Projects & Goals', 'Workspaces',
  'Scheduler', 'Notifications', 'Services', 'Backups', 'Nodes',
  'Usage & Costs', 'Subscriptions', 'Marketplace', 'Settings',
  'Hub', 'Model Router', 'Tools', 'Tools & Skills', 'App Integrations', 'App Catalog',
]
