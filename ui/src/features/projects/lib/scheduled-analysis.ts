import type { ProjectSettings } from '@/types/api'

/**
 * Whether the scheduled passes — the nightly full analysis, the hourly branch sweep and the
 * re-analysis on a push to the default branch — may rewrite a project, read the way the
 * orchestrator reads it (`scheduled_analysis_enabled`): absent is on, and
 * only an explicit "off" pauses, in either spelling the generic settings route may have stored.
 */
export function scheduledAnalysisOn(settings: ProjectSettings | undefined): boolean {
  const enabled = settings?.scheduled_analysis?.enabled
  return enabled === undefined || enabled === null || String(enabled).toLowerCase() !== 'false'
}
