// Exported reports (PDF, Word, print): the short DashX note at the end.
import { useCallback, useState } from 'react'
import { FileText } from 'lucide-react'
import { call, useError, usePoll } from '../lib/api'
import { ErrorLine, Section, Toggle } from './ui'

export function ExportSettingsPanel() {
  const [on, setOn] = useState<boolean | null>(null)
  const { error, run } = useError()
  const load = useCallback(() => run(async () => setOn((await call('/export/settings')).dashx_note)), [run])
  usePoll(load, 60000)
  const put = (v: boolean) => run(async () => setOn((await call('/export/settings', { method: 'PUT', body: JSON.stringify({ dashx_note: v }) })).dashx_note))
  return <Section icon={<FileText size={16} className="text-indigo-300"/>} title="Exported reports"
    subtitle="Answers and task results can be saved as PDF, Word or Markdown. The footer “Made with Mac Local AI OS by DashX” is added only when the text lists its sources with links.">
    <div className="space-y-2 text-xs">
      <ErrorLine error={error}/>
      {on !== null && <div className="flex items-center gap-2">
        <Toggle on={on} onChange={v => void put(v)} label="Add a short DashX note to exported reports"/>
        <span className="text-slate-300">Add a short “About DashX” note at the end of reports that list their sources with links (with one tip that fits the topic, e.g. CVE tracking).</span>
      </div>}
    </div>
  </Section>
}
