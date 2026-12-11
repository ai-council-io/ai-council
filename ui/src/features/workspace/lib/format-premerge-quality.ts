// Pre-merge quality summary for the Create-MR flow (T11.6.followup-a).
//
// Advisory, non-blocking: condenses the task's cached pre-merge analysis
// (the same `TaskAnalysisReportResponse` the Quality tab consumes) into a
// compact delta and a markdown block. Research consensus (GitHub Code
// Quality, Codacy PR guidance) is that pre-merge quality should FLAG, not
// block, and that the summary belongs IN the PR/MR description so reviewers
// see it without leaving the diff — hence `formatPremergeQualityMarkdown`.
import type { TaskAnalysisReportResponse } from '@/types/api'


export interface PremergeQualitySummary {
  /** Smells this task introduced vs main (the headline risk number). */
  introduced: number
  /** Smells this task resolved vs main. */
  resolved: number
  /** Total smells on the task branch. */
  taskSmells: number
  /** Total smells on main (the comparison baseline). */
  mainSmells: number
  /** False when main wasn't analysed — counts are absolute, not a delta. */
  deltaAvailable: boolean
  /** ISO timestamp the cached report was computed. */
  computedAt: string
}


/** Condense a cached analysis report into the advisory summary, or `null`
 *  when no report exists yet (the GET endpoint 404s → the hook yields null). */
export function summarizePremergeQuality(
  report: TaskAnalysisReportResponse | null | undefined,
): PremergeQualitySummary | null {
  if (!report) return null
  const d = report.delta
  return {
    introduced: d.added.length,
    resolved: d.resolved.length,
    taskSmells: d.task_smell_count,
    mainSmells: d.main_smell_count,
    deltaAvailable: d.delta_available,
    computedAt: report.computed_at,
  }
}


/** Tone for the advisory pill: introduced > 0 is a regression (this task made
 *  main worse), all-resolved-or-neutral is clean, missing-delta is a caveat. */
export function premergeQualityTone(
  s: PremergeQualitySummary,
): 'regressed' | 'clean' | 'caveat' {
  if (!s.deltaAvailable) return 'caveat'
  return s.introduced > 0 ? 'regressed' : 'clean'
}


/** Markdown block to embed in the MR description (best practice: the quality
 *  summary lives in the MR body, not a side panel). Kept terse so it doesn't
 *  bury the human-written description. */
export function formatPremergeQualityMarkdown(s: PremergeQualitySummary): string {
  const lines = [
    '## Pre-merge quality (AI Council)',
    '',
    `- Smells on this branch: **${s.taskSmells}** (main: **${s.mainSmells}**)`,
    `- Introduced: **${s.introduced}** · Resolved: **${s.resolved}**`,
  ]
  if (!s.deltaAvailable) {
    lines.push(
      '- _Delta vs main unavailable — main has not been analysed; counts are absolute._',
    )
  }
  return lines.join('\n')
}
