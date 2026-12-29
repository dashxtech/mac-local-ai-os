import ReactECharts from 'echarts-for-react'
import { ink } from './lib/chartTheme'
import type { ReactNode } from 'react'

type Obj = Record<string, unknown>

function obj(v: unknown): Obj {
  return v && typeof v === 'object' && !Array.isArray(v)
    ? v as Obj : {}
}

function arr(v: unknown): Obj[] {
  return Array.isArray(v) ? v.map(obj) : []
}

function num(v: unknown): number | null {
  return typeof v === 'number' && Number.isFinite(v)
    ? v : null
}

function fmt(v: unknown, unit = '', digits = 1) {
  const n = num(v)
  return n === null ? 'N/A' : (Number.isInteger(n) ? n.toLocaleString() : n.toFixed(digits)) + unit
}

function gb(v: unknown) {
  const n = num(v)
  return n === null ? 'N/A' : fmt(n / 2**30, ' GiB', 2)
}

function text(v: unknown) {
  return typeof v === 'string' ? v : 'N/A'
}

function Panel({ title, children }: {
  title: string
  children: ReactNode
}) {
  return (
    <section className="min-w-0 rounded-xl border
      border-slate-800 bg-[#101827] p-5">
      <h2 className="mb-5 font-semibold">{title}</h2>
      {children}
    </section>
  )
}

function Stat({ label, value, detail, color = '#60a5fa' }: {
  label: string
  value: string
  detail?: string
  color?: string
}) {
  return (
    <div className="rounded-xl border border-slate-800
      bg-[#101827] p-5">
      <div className="text-xs text-slate-400">{label}</div>
      <div className="mt-3 text-3xl font-semibold
        tabular-nums" style={{ color }}>{value}</div>
      {detail && <div className="mt-2 text-xs
        text-slate-500">{detail}</div>}
    </div>
  )
}

function Line({ label, value }: {
  label: string
  value: string
}) {
  return (
    <div className="flex justify-between gap-4 border-b
      border-slate-800 py-3 text-sm last:border-0">
      <span className="text-slate-400">{label}</span>
      <span className="text-right tabular-nums">{value}</span>
    </div>
  )
}

function Bars({ items, unit }: {
  items: { name: string; value: number | null; color: string }[]
  unit: string
}) {
  const valid = items.filter(i => i.value !== null)
  if (!valid.length) return <p className="text-slate-500">
    Telemetry unavailable
  </p>
  return <ReactECharts style={{ height: 260 }} option={{
    animation: false,
    tooltip: { trigger: 'axis' },
    grid: { left: 65, right: 55, top: 15, bottom: 35 },
    xAxis: {
      type: 'value',
      axisLabel: { color: ink().label, formatter: '{value}' + unit },
      splitLine: { lineStyle: { color: ink().grid } },
    },
    yAxis: {
      type: 'category',
      data: valid.map(i => i.name),
      axisLabel: { color: ink().text },
    },
    series: [{
      type: 'bar',
      barMaxWidth: 24,
      data: valid.map(i => ({
        value: Number(i.value!.toFixed(unit === '%' ? 1 : 2)),
        itemStyle: { color: i.color, borderRadius: 4 },
      })),
      label: {
        show: true, position: 'right',
        color: ink().soft, formatter: '{c}' + unit,
      },
    }],
  }}/>
}

function Ring({ used, total, label }: {
  used: number | null
  total: number | null
  label: string
}) {
  if (used === null || total === null || total <= 0
      || used < 0 || used > total) {
    return <p className="text-slate-500">Telemetry unavailable</p>
  }
  return <ReactECharts style={{ height: 270 }} option={{
    animation: false,
    tooltip: { trigger: 'item', formatter: '{b}: {d}%' },
    title: {
      text: (used / total * 100).toFixed(1) + '%',
      subtext: label,
      left: 'center', top: '40%',
      textStyle: { color: ink().strong, fontSize: 32 },
      subtextStyle: { color: ink().text },
    },
    series: [{
      type: 'pie',
      radius: ['69%', '86%'],
      label: { show: false },
      data: [
        { name: 'Used', value: used,
          itemStyle: { color: '#2dd4bf' } },
        { name: 'Remaining', value: total - used,
          itemStyle: { color: ink().track } },
      ],
    }],
  }}/>
}

const colors = ['#60a5fa', '#2dd4bf', '#a78bfa', '#fbbf24']

export function HardwareDashboard({ smc, power }: {
  smc: Obj; power: Obj
}) {
  const sensors = obj(smc.metrics)
  const gpu = obj(power.gpu)
  const cpu = obj(power.cpu)
  const watts = obj(power.power)
  const sensor = (key: string) => obj(sensors[key]).value

  return <div className="space-y-5">
    <div className="grid grid-cols-2 gap-4 xl:grid-cols-4">
      <Stat label="CPU Temperature"
        value={fmt(sensor('cpu_temperature'), ' °C')}
        detail="Estimated sensor mapping"/>
      <Stat label="GPU Temperature"
        value={fmt(sensor('gpu_temperature'), ' °C')}
        detail="Estimated sensor mapping" color={colors[1]}/>
      <Stat label="GPU Active Residency"
        value={fmt(gpu.active_percent, '%')}
        color={colors[2]}/>
      <Stat label="Combined Chip Power"
        value={fmt(watts.combined_w, ' W', 2)}
        detail="CPU + GPU + ANE" color={colors[3]}/>
    </div>

    <div className="grid gap-5 xl:grid-cols-2">
      <Panel title="Processor Power">
        <Bars unit=" W" items={[
          { name: 'CPU', value: num(watts.cpu_w), color: colors[0] },
          { name: 'GPU', value: num(watts.gpu_w), color: colors[1] },
          { name: 'ANE', value: num(watts.ane_w), color: colors[2] },
        ]}/>
        <p className="text-xs text-slate-500">
          Chip power only, not total wall consumption.
        </p>
      </Panel>

      <Panel title="CPU Cluster Activity">
        <Bars unit="%" items={arr(cpu.clusters).map((c, i) => ({
          name: text(c.name),
          value: num(c.active_percent),
          color: colors[i % colors.length],
        }))}/>
      </Panel>

      <Panel title="Cooling System">
        <div className="grid grid-cols-2 gap-4">
          {['fan_0', 'fan_1'].map((key, i) =>
            <div key={key} className="rounded-lg bg-[#0b1220] p-5">
              <div className="text-xs text-slate-400">
                FAN {i + 1}
              </div>
              <div className="my-4 text-4xl text-cyan-400">
                {fmt(sensor(key), '', 0)}
              </div>
              <div className="text-xs text-slate-500">RPM</div>
            </div>
          )}
        </div>
        <Line label="Thermal Pressure"
          value={text(power.thermal_pressure)}/>
        <Line label="GPU Frequency"
          value={fmt(gpu.frequency_mhz, ' MHz', 0)}/>
      </Panel>

      <Panel title="Thermal Sensors">
        {Object.entries(sensors).map(([key, value]) => {
          const s = obj(value)
          return <Line key={key}
            label={text(s.label)}
            value={fmt(s.value,
              s.unit === 'rpm' ? ' RPM' : ' °C')}/>
        })}
      </Panel>
    </div>
  </div>
}

export function MemoryDashboard({ memory, ram, splash }: {
  memory: Obj
  ram: { total: number | null; used: number | null;
    percent: number | null }
  splash: Obj
}) {
  const p = obj(memory.physical)
  const compression = obj(memory.compression)
  const swap = obj(memory.swap)
  const pressure = obj(memory.pressure)
  const metrics = obj(splash.metrics)

  const remaining = ram.total !== null && ram.used !== null
    ? ram.total - ram.used : null

  return <div className="space-y-5">
    <div className="grid grid-cols-2 gap-4 xl:grid-cols-4">
      <Stat label="Memory Used (Est.)"
        value={fmt(ram.percent, '%')}
        detail={gb(ram.used) + ' / ' + gb(ram.total)}
        color={colors[1]}/>
      <Stat label="Memory Pressure"
        value={text(pressure.status)} color="#34d399"/>
      <Stat label="File-backed Memory"
        value={gb(p.file_backed_bytes)} color={colors[2]}/>
      <Stat label="Swap Used"
        value={gb(swap.used_bytes)}/>
    </div>

    <div className="grid gap-5 xl:grid-cols-2">
      <Panel title="Unified Memory Allocation">
        <Ring used={ram.used} total={ram.total}
          label="Memory used (est.)"/>
        <Line label="Physical Memory" value={gb(ram.total)}/>
        <Line label="Used (estimated)" value={gb(ram.used)}/>
        <Line label="Remaining incl. cache" value={gb(remaining)}/>
      </Panel>

      <Panel title="Native macOS Memory Counters">
        <Line label="Wired Memory" value={gb(p.wired_bytes)}/>
        <Line label="Anonymous Memory" value={gb(p.anonymous_bytes)}/>
        <Line label="Compressed Memory"
          value={gb(compression.physical_bytes)}/>
        <Line label="File-backed Memory"
          value={gb(p.file_backed_bytes)}/>
        <Line label="Purgeable Memory" value={gb(p.purgeable_bytes)}/>
        <Line label="Free Pages" value={gb(p.free_bytes)}/>
        <p className="mt-4 text-xs text-slate-500">
          Native counters can overlap and are not additive.
        </p>
      </Panel>

      <Panel title="AI Runtime Memory">
        <Line label="Fixed Allocation"
          value={gb(metrics['splash_memory_account_bytes{account="fixed",measure="current"}'])}/>
        <Line label="KV Cache"
          value={gb(metrics['splash_memory_account_bytes{account="kv",measure="current"}'])}/>
        <Line label="Runtime States"
          value={gb(metrics['splash_memory_account_bytes{account="states",measure="current"}'])}/>
      </Panel>

      <Panel title="Compression & Swap">
        <Line label="Compressed Physical Size"
          value={gb(compression.physical_bytes)}/>
        <Line label="Original Uncompressed Size"
          value={gb(compression.uncompressed_bytes)}/>
        <Line label="Swap Capacity" value={gb(swap.total_bytes)}/>
        <Line label="Swap Used" value={gb(swap.used_bytes)}/>
      </Panel>
    </div>
  </div>
}

export function StorageDashboard({ storage, system }: {
  storage: Obj; system: unknown
}) {
  const capacity = obj(system)
  const sections = obj(storage.sections)

  function section(key: string) {
    const s = obj(sections[key])
    return s.stale === false ? obj(s.data) : {}
  }

  const drives = arr(section('io').drivers)
    .filter(d => d.media_present === true)

  const smart = arr(section('smart').devices)
  const topology = section('topology')

  return <div className="space-y-5">
    <div className="grid grid-cols-2 gap-4 xl:grid-cols-4">
      <Stat label="Storage Used"
        value={fmt(capacity.utilization_percent, '%')}
        color={colors[2]}/>
      <Stat label="Used Capacity" value={gb(capacity.used_bytes)}/>
      <Stat label="Total Capacity" value={gb(capacity.total_bytes)}/>
      <Stat label="Physical Disks"
        value={fmt(topology.physical_disk_count, '', 0)}
        color={colors[1]}/>
    </div>

    <div className="grid gap-5 xl:grid-cols-2">
      <Panel title="System Volume Capacity">
        <Ring used={num(capacity.used_bytes)}
          total={num(capacity.total_bytes)} label="Storage used"/>
      </Panel>

      <Panel title="Physical Storage Inventory">
        {arr(topology.physical_disks).map((d, i) =>
          <div key={i} className="rounded-lg bg-[#0b1220] p-4">
            <Line label="Device" value={text(d.device_id)}/>
            <Line label="Capacity" value={gb(d.size_bytes)}/>
          </div>
        )}
        <Line label="APFS Containers"
          value={fmt(topology.apfs_container_count, '', 0)}/>
        <Line label="APFS Volumes"
          value={fmt(topology.apfs_volume_count, '', 0)}/>
      </Panel>
    </div>

    {drives.map((d, i) => {
      const io = obj(d.interval)
      const read = num(io.read_bytes_per_second)
      const write = num(io.write_bytes_per_second)
      return <Panel key={i} title={text(d.product_name)}>
        <div className="grid grid-cols-2 gap-4 xl:grid-cols-4">
          <Stat label="Read Throughput"
            value={fmt(read === null ? null : read / 2**20, ' MiB/s', 3)}/>
          <Stat label="Write Throughput"
            value={fmt(write === null ? null : write / 2**20, ' MiB/s', 3)}
            color={colors[1]}/>
          <Stat label="Read IOPS" value={fmt(io.read_iops)}/>
          <Stat label="Write IOPS" value={fmt(io.write_iops)}/>
        </div>
        <div className="mt-4 grid gap-5 xl:grid-cols-2">
          <Bars unit=" MiB/s" items={[
            { name: 'Read', value: read === null ? null :
              Number((read / 2**20).toFixed(3)), color: colors[0] },
            { name: 'Write', value: write === null ? null :
              Number((write / 2**20).toFixed(3)), color: colors[1] },
          ]}/>
          <div>
            <Line label="Average Read Duration"
              value={fmt(io.average_read_duration_ms, ' ms', 3)}/>
            <Line label="Average Write Duration"
              value={fmt(io.average_write_duration_ms, ' ms', 3)}/>
            <Line label="Interface"
              value={text(d.physical_interconnect)}/>
          </div>
        </div>
      </Panel>
    })}

    <Panel title="SSD SMART Monitoring">
      <Line label="Devices reporting"
        value={fmt(section('smart').smart_available_device_count, '', 0)}/>
      <Line label="Devices detected" value={String(smart.length)}/>
      <p className="mt-3 text-xs text-slate-500">
        Detailed SMART counters remain available in Diagnostics.
      </p>
    </Panel>
  </div>
}

export function EngineDashboard({ splash }: { splash: Obj }) {
  const m = obj(splash.metrics)
  const models = arr(obj(splash.models).data)
  const model = models[0] ?? {}

  return <div className="space-y-5">
    <Panel title="Active Model">
      <div className="break-all text-xl font-semibold">
        {text(model.id)}
      </div>
      <p className="mt-2 text-sm text-slate-400">
        Splash Native Runtime
      </p>
      <div className="mt-5 grid grid-cols-2 gap-4 xl:grid-cols-4">
        <Stat label="Context Window"
          value={num(model.context_length)?.toLocaleString() ?? 'N/A'}/>
        <Stat label="Metal GPU"
          value={m.splash_metal_healthy === 1 ? 'Healthy' :
            m.splash_metal_healthy === 0 ? 'Unhealthy' : 'N/A'}
          color={colors[1]}/>
        <Stat label="Active Requests"
          value={fmt(m.splash_frontend_active, '', 0)}/>
        <Stat label="Waiting Requests"
          value={fmt(m.splash_frontend_waiting, '', 0)}/>
      </div>
    </Panel>

    <div className="grid gap-5 xl:grid-cols-2">
      <Panel title="Request Statistics">
        {['submitted', 'completed', 'failed', 'cancelled', 'timed_out']
          .map(k => <Line key={k}
            label={k.replaceAll('_', ' ').toUpperCase()}
            value={fmt(m['splash_requests_' + k + '_total'], '', 0)}/>)}
      </Panel>

      <Panel title="Runtime Memory Allocation">
        <Bars unit=" GiB" items={['fixed', 'kv', 'states'].map((k, i) => {
          const n = num(m['splash_memory_account_bytes{account="' +
            k + '",measure="current"}'])
          return {
            name: k.toUpperCase(),
            value: n === null ? null : Number((n / 2**30).toFixed(2)),
            color: colors[i],
          }
        })}/>
      </Panel>

      <Panel title="Inference Scheduler">
        {['prefilling', 'decoding', 'queued', 'waiting_resources']
          .map(k => <Line key={k}
            label={k.replaceAll('_', ' ').toUpperCase()}
            value={fmt(m['splash_scheduler_' + k], '', 0)}/>)}
      </Panel>

      <Panel title="Model Capabilities">
        <Line label="Vision"
          value={model.vision === true ? 'Supported' :
            model.vision === false ? 'Not supported' : 'N/A'}/>
        <Line label="Input Modalities"
          value={Array.isArray(model.input_modalities)
            ? model.input_modalities.join(', ') : 'N/A'}/>
        <Line label="Runtime Health"
          value={text(obj(splash.health).status)}/>
      </Panel>
    </div>
  </div>
}
