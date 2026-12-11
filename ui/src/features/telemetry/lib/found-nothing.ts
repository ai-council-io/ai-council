import type { ToolUsageRow } from '../api/use-tool-usage'

/**
 * Share of MEASURABLE answers that found nothing. Zero when nothing was measurable, which the
 * answer-quality table renders as an em dash rather than as a rate.
 */
export function foundNothingRate(row: ToolUsageRow): number {
  return row.results_measurable_count > 0
    ? row.no_results_count / row.results_measurable_count
    : 0
}
