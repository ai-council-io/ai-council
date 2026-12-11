/**
 * Host resources for one developer VM — cpu / mem / disk.
 *
 * These three numbers existed in the protocol for months and reached nobody: the
 * agent sent zeros, agent-gateway dropped them, and this page rendered none of
 * it. On 2026-08-10 council-vm-laptop ran to 95 % of a 39 GB disk, a live task
 * could not build its stack, and there was no surface anywhere that said so.
 *
 * Two rules shape everything here:
 *
 * 1. UNKNOWN IS NOT ZERO. `resources_at === 0` means this VM has never reported
 *    a reading. Rendering that as "0 %" would invent a measurement — and a 0 %
 *    CPU bar is exactly what a healthy idle box looks like, so the two would be
 *    indistinguishable at a glance.
 * 2. COLOUR IS EARNED. The meters stay the same muted grey as the rest of this
 *    table until a number is worth acting on. The page's existing amber "unset"
 *    host badge is the precedent: quiet by default, loud precisely when there is
 *    something to do.
 */
import type { DeveloperVM } from '@/types/api'
import { useVmResourceHistory } from '../api/use-vm-resource-history'
import { VmSparkline } from './VmSparkline'
import {
  type Severity,
  formatBytes,
  pct,
  readingAge,
  severityOf,
} from './vm-resources.lib'

const BAR_TONE: Record<Severity, string> = {
  crit: 'bg-red-600 dark:bg-red-500',
  warn: 'bg-amber-500 dark:bg-amber-400',
  ok: 'bg-muted-foreground/40',
}

const TEXT_TONE: Record<Severity, string> = {
  crit: 'text-red-600 dark:text-red-400',
  warn: 'text-amber-600 dark:text-amber-400',
  ok: 'text-muted-foreground',
}

function Meter({
  label,
  value,
  detail,
  stale,
  testId,
  history,
}: {
  label: string
  value: number | null
  detail: string
  stale: boolean
  testId: string
  /** The last hour, oldest first. Empty until a second sample exists. */
  history?: number[]
}) {
  const severity = severityOf(value)
  // Two points is the minimum that describes a direction.
  const trend = history !== undefined && history.length >= 2
  // A metric that could not be measured on a VM that IS reporting (no
  // /proc/meminfo, say) prints a dash rather than an empty bar — an empty bar
  // reads as 0 %.
  if (value === null) {
    return (
      <div className="flex items-center gap-1.5" data-testid={testId}>
        <span className="w-[1.75rem] shrink-0 font-mono text-[10px] uppercase tracking-[0.1em] text-muted-foreground/60">
          {label}
        </span>
        <span className="font-mono text-[10px] text-muted-foreground/50">—</span>
      </div>
    )
  }
  return (
    <div
      className="flex items-center gap-1.5"
      data-testid={testId}
      title={`${label}: ${detail}`}
    >
      <span className="w-[1.75rem] shrink-0 font-mono text-[10px] uppercase tracking-[0.1em] text-muted-foreground/60">
        {label}
      </span>
      {/* The trace REPLACES the bar rather than joining it. Both encode "now" —
          the sparkline's right edge is the current value on a fixed 0..100
          domain — so showing both was redundant AND overflowed this column onto
          the toolkit cell beside it. One accessory, removed. */}
      {trend ? (
        <span className={`min-w-0 ${stale ? 'opacity-40' : ''}`}>
          <VmSparkline values={history} severity={severity} label={label} />
        </span>
      ) : (
        <span
          className="h-1 min-w-0 flex-1 overflow-hidden rounded-full bg-muted"
          role="presentation"
        >
          <span
            data-testid={`${testId}-bar`}
            className={`block h-full rounded-full ${BAR_TONE[severity]} ${stale ? 'opacity-40' : ''}`}
            style={{ width: `${value}%` }}
          />
        </span>
      )}
      <span
        className={`shrink-0 font-mono text-[10px] tabular-nums ${TEXT_TONE[severity]} ${stale ? 'opacity-50' : ''}`}
      >
        {value}%
      </span>
    </div>
  )
}

interface Series {
  cpu: number[]
  mem: number[]
  disk: number[]
}

/**
 * Fetches the hour and renders the meters.
 *
 * The hook lives HERE rather than inside `VmResources` because that component
 * returns early for a VM that has never reported, and a hook after an early
 * return is a rules-of-hooks violation. Splitting also means a fleet of
 * pre-telemetry agents issues no requests at all.
 */
export function VmResourcesCell({ vm, now }: { vm: DeveloperVM; now?: number }) {
  const reporting = Boolean(vm.resources_at)
  const { data } = useVmResourceHistory(vm.id, reporting)
  const series: Series | undefined = data && {
    cpu: data.map((s) => Math.round(s.cpu_pct)),
    mem: data.map((s) => pct(s.mem_used_bytes, s.mem_total_bytes) ?? 0),
    disk: data.map((s) => pct(s.disk_used_bytes, s.disk_total_bytes) ?? 0),
  }
  return <VmResources vm={vm} now={now} history={series} />
}

export function VmResources({
  vm,
  now,
  history,
}: {
  vm: DeveloperVM
  now?: number
  history?: Series
}) {
  // A VM that has never reported: say so once, plainly, instead of drawing three
  // empty meters that would read as a healthy idle machine.
  if (!vm.resources_at) {
    return (
      <div
        className="py-2 font-mono text-[10px] uppercase tracking-[0.14em] text-muted-foreground/50"
        data-testid={`vm-resources-none-${vm.id}`}
        title="This VM has not reported host resources. Agents before the 2026-08-10 toolkit do not measure them — update the toolkit."
      >
        no data
      </div>
    )
  }

  const { ageS, stale } = readingAge(vm.resources_at, now)

  const cpu = Number.isFinite(vm.cpu_pct) ? Math.round(vm.cpu_pct) : null
  const mem = pct(vm.mem_used_bytes, vm.mem_total_bytes)
  const disk = pct(vm.disk_used_bytes, vm.disk_total_bytes)

  const series = history ?? { cpu: [], mem: [], disk: [] }

  return (
    <div
      className="flex flex-col gap-1 py-2"
      data-testid={`vm-resources-${vm.id}`}
      // Staleness belongs on the container: it qualifies every number at once.
      title={stale ? `Last reported ${Math.round(ageS / 60)}m ago — the VM has gone quiet` : undefined}
    >
      <Meter
        label="cpu"
        value={cpu}
        detail={`${cpu ?? 0}% busy`}
        stale={stale}
        testId={`vm-cpu-${vm.id}`}
        history={series.cpu}
      />
      <Meter
        label="mem"
        value={mem}
        detail={`${formatBytes(vm.mem_used_bytes)} of ${formatBytes(vm.mem_total_bytes)}`}
        stale={stale}
        testId={`vm-mem-${vm.id}`}
        history={series.mem}
      />
      <Meter
        label="dsk"
        value={disk}
        detail={`${formatBytes(vm.disk_used_bytes)} of ${formatBytes(vm.disk_total_bytes)} — ${formatBytes(Math.max(0, vm.disk_total_bytes - vm.disk_used_bytes))} free`}
        stale={stale}
        testId={`vm-disk-${vm.id}`}
        history={series.disk}
      />
    </div>
  )
}
