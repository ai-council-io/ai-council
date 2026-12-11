/**
 * The warning that was missing on 2026-08-10.
 *
 * That day a task reported itself blocked: its stand could not build the project
 * because the VM had 2.3 GB left of 39 GB. The disk figure existed nowhere a
 * person could see it — not for the admin, not for the user in this very task —
 * so the agent's own report ("blocked by the stand's docker daemon") was the only
 * signal, and it named a symptom rather than the cause.
 *
 * The VM settings page now shows the numbers. This is the other half: a warning
 * where the work happens, because an operator reading a task should not have to
 * suspect the machine and go look.
 *
 * Deliberately DISK ONLY. A busy CPU or full memory slows a stand down; a full
 * disk stops it from building at all, and that is the failure that costs a task.
 * Warning about the other two here would train people to ignore this strip.
 */
import { AlertTriangle } from 'lucide-react'
import { Link } from 'react-router'
import type { DeveloperVM } from '@/types/api'
import {
  formatBytes,
  pct,
  readingAge,
  severityOf,
} from '@/features/settings/vms/components/vm-resources.lib'

export function VmPressureBanner({
  vm,
  now,
}: {
  vm: DeveloperVM | undefined
  now?: number
}) {
  // Nothing to say about a VM that is not reporting: silence is honest, an
  // "unknown" banner on every task would be noise.
  if (!vm?.resources_at) return null

  const used = pct(vm.disk_used_bytes, vm.disk_total_bytes)
  const severity = severityOf(used)
  if (used === null || severity === 'ok') return null

  // A reading from an hour ago describes a machine that went quiet. Warning on it
  // would be asserting a state nobody has observed since.
  const { stale } = readingAge(vm.resources_at, now)
  if (stale) return null

  const free = formatBytes(Math.max(0, vm.disk_total_bytes - vm.disk_used_bytes))
  const critical = severity === 'crit'

  return (
    <div
      data-testid="vm-pressure-banner"
      role="status"
      className={
        'flex shrink-0 flex-wrap items-center gap-x-2 gap-y-1 border-b px-4 py-1.5 text-xs sm:px-6 '
        + (critical
          ? 'border-red-600/30 bg-red-600/10 text-red-700 dark:text-red-300'
          : 'border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300')
      }
    >
      {/* Icon + text, never colour alone. */}
      <AlertTriangle className="h-3.5 w-3.5 shrink-0" aria-hidden />
      <span className="font-medium">
        {vm.name} disk {used}% full — {free} free.
      </span>
      <span className="text-muted-foreground">
        {critical
          ? 'A stand may fail to build or start its stack here.'
          : 'A stand may run out of room while building.'}
      </span>
      <Link
        to="/settings/vms"
        className="underline underline-offset-2 hover:no-underline"
      >
        View VM
      </Link>
    </div>
  )
}
