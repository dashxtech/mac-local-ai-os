// Colours for ECharts (canvas cannot read CSS variables), picked for the current theme.
export const isLight = () => {
  try { return localStorage.getItem('local-ai-os-theme') === 'light' } catch { return false }
}

export function ink() {
  const l = isLight()
  return {
    label: l ? '#475569' : '#64748b',   // axis labels
    text: l ? '#334155' : '#94a3b8',    // legends, secondary text
    soft: l ? '#1e293b' : '#cbd5e1',    // value labels
    strong: l ? '#0f172a' : '#f1f5f9',  // big numbers
    grid: l ? '#e2e8f0' : '#1e293b',    // split lines
    axis: l ? '#cbd5e1' : '#334155',    // axis lines
    track: l ? '#e2e8f0' : '#263449',   // empty part of gauges
  }
}
