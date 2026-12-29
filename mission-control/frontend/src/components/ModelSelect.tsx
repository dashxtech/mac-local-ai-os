// Model picker: the models a provider reports (for the subscription CLIs a list
// the backend refreshes every few hours), plus "Other…" to type any model name.
import { useState } from 'react'

export type ModelItem = { id: string, name?: string }

export function ModelSelect({ models, value, onChange, className }: {
  models: ModelItem[], value: string, onChange: (v: string) => void, className?: string,
}) {
  const list = models.filter(m => m.id !== 'default')
  const known = !value || list.some(m => m.id === value)
  const [typing, setTyping] = useState(!known)
  if (typing || !known) {
    return <div className="flex gap-1">
      <input className={`os-field min-w-0 flex-1 ${className ?? ''}`} value={value} autoFocus={typing && known}
        placeholder="exact model name" onChange={e => onChange(e.target.value)}/>
      <button type="button" className="os-action px-2 text-xs" title="Pick from the list"
        onClick={() => { setTyping(false); if (!list.some(m => m.id === value)) onChange('') }}>List</button>
    </div>
  }
  return <select className={`os-field ${className ?? ''}`} value={value}
    onChange={e => { if (e.target.value === '__other') setTyping(true); else onChange(e.target.value) }}>
    <option value="">Default{models.find(m => m.id === 'default')?.name ? ` (${models.find(m => m.id === 'default')?.name})` : ''}</option>
    {list.map(m => <option key={m.id} value={m.id}>{m.name && m.name !== m.id ? `${m.name} · ${m.id}` : m.id}</option>)}
    <option value="__other">Other…</option>
  </select>
}
