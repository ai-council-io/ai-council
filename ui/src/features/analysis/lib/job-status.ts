import type { JobSummary } from '@/types/api'

/**
 * Badge tone per job status. `COMPLETED_WITH_WARNINGS` is a UI-only tone: the
 * backend persists such a run as `COMPLETED` with a non-empty `error_message`
 * (see `hasWarnings`), because the native graph IS built — only an external
 * step (a SonarQube scan, a findings pull) is missing from it.
 */
export const JOB_STATUS_TONES: Record<string, string> = {
  COMPLETED: 'bg-green-500/10 text-green-700 dark:text-green-400',
  COMPLETED_WITH_WARNINGS: 'bg-amber-500/10 text-amber-800 dark:text-amber-300',
  RUNNING: 'bg-blue-500/10 text-blue-700 dark:text-blue-400',
  PENDING: 'bg-yellow-500/10 text-yellow-700 dark:text-yellow-400',
  FAILED: 'bg-red-500/10 text-red-700 dark:text-red-400',
  CANCELLED: 'bg-gray-500/10 text-gray-700 dark:text-gray-400',
}

/**
 * A job that reached COMPLETED while carrying an error message finished with
 * work missing (a scan that never ran, a failed findings pull). Painting it the
 * same green as a clean run is what let a dead SonarQube pass unnoticed, so
 * EVERY surface that shows a job status must ask this question — the compact
 * dashboard list as much as the full history table.
 */
export function hasWarnings(job: JobSummary): boolean {
  return job.status === 'COMPLETED' && Boolean(job.error_message)
}

/** Status tone for a job, accounting for the warnings case. */
export function jobStatusTone(job: JobSummary): string {
  const key = hasWarnings(job) ? 'COMPLETED_WITH_WARNINGS' : job.status
  return JOB_STATUS_TONES[key] ?? 'bg-muted'
}
