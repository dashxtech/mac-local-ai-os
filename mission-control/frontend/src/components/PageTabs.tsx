// The tabs of a menu page that holds several pages (Automations: Automations,
// Workflows, Scheduler). Every tab is still a page of its own for go().
import { menuPageOf, pageTabs } from '../config/navigation'

export function PageTabs({ page, onPage }: { page: string, onPage: (page: string) => void }) {
  const menuPage = menuPageOf(page)
  const tabs = pageTabs[menuPage]
  if (!tabs) return null
  return <nav aria-label={`${menuPage} sections`}
    className="mb-5 flex gap-1 overflow-x-auto border-b border-slate-800">
    {tabs.map(t => {
      const active = t.page === page
      return <button key={t.page} type="button" onClick={() => onPage(t.page)}
        aria-current={active ? 'page' : undefined}
        className={`-mb-px flex shrink-0 items-center gap-2 whitespace-nowrap border-b-2 px-3 py-2.5 text-sm ${active
          ? 'border-indigo-400 font-medium text-white'
          : 'border-transparent text-slate-400 hover:text-slate-200'}`}>
        <t.icon size={15}/>{t.label}
      </button>
    })}
  </nav>
}
