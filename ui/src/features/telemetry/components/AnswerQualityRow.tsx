import { cn } from '@/lib/utils'
import type { ToolUsageRow } from '../api/use-tool-usage'
import { foundNothingRate } from '../lib/found-nothing'

/**
 * The answer-quality table, one grid per row.
 *
 * Fixed tracks from `sm` up, not `auto`: every row is its own grid, so `auto` sizes each one to
 * its own content and the columns stop lining up between the header and the rows — caught by a
 * geometry probe, not by reading the class. Below `sm` the name takes a line of its own and the
 * two metrics share the next: the metric tracks and their gaps alone are 20rem, which left the
 * name column 0 px wide on a 390 px phone (geometry probe, 2026-10-21).
 */
const ROW_GRID = 'grid grid-cols-2 gap-x-4 sm:grid-cols-[minmax(0,1fr)_11rem_7rem]'

/** Two metrics per tool is a table, not a sentence — the second one earns a column. */
export function AnswerQualityHeader() {
  return (
    <div className={cn(ROW_GRID, 'mb-1 text-xs font-medium uppercase text-muted-foreground')}>
      <span className="hidden sm:block">Tool</span>
      <span className="text-right">Found nothing</span>
      <span className="text-right">Followed up</span>
    </div>
  )
}

/** One tool: what its answers found, how they failed, and whether its searches were chased. */
export function AnswerQualityRow({ tool }: { tool: ToolUsageRow }) {
  return (
    <div className={cn(ROW_GRID, 'text-xs')} data-testid="answer-quality-row">
      <span className="col-span-2 truncate font-mono sm:col-span-1">{tool.tool_name}</span>
      <span className="text-right tabular-nums text-muted-foreground">
        <FoundNothing tool={tool} />
        <AnswerFailures tool={tool} />
      </span>
      <FollowedUp tool={tool} />
    </div>
  )
}

/**
 * An em dash, not 0/N — the same rule the Followed up column follows. A tool whose answers carry
 * no entry count cannot report "found nothing", and a zero there is indistinguishable from a
 * measured zero, i.e. from a perfect score.
 */
function FoundNothing({ tool }: { tool: ToolUsageRow }) {
  if (tool.results_measurable_count === 0) {
    return (
      <span
        className="text-muted-foreground"
        title="This tool's answers carry no entry count, so whether it found anything is not measured."
      >
        —
      </span>
    )
  }
  return (
    <>
      {tool.no_results_count}/{tool.results_measurable_count}
      {tool.no_results_count > 0 && (
        <span className="ml-1 text-amber-600 dark:text-amber-400">
          {Math.round(foundNothingRate(tool) * 100)}%
        </span>
      )}
    </>
  )
}

/**
 * Three ways an answer can be bad, all failures of the tool rather than of the query, so all in
 * the same destructive register. `degraded` was rendered from the start; `error` and `blank` were
 * counted by the rollup and shown nowhere, which is what the "a computed signal must be rendered
 * where it is read" rule forbids — the operator could not tell a silent axis from a quiet one
 * (AF-10).
 *
 * Plain `text-destructive`, no `dark:` pair. The pair used to be mandatory here because the dark
 * token was a BUTTON background (1.97:1 as text); AF-78 split the roles, so the colour token is
 * now legible as text in both themes and one rule covers the whole app instead of 174 local
 * patches.
 */
function AnswerFailures({ tool }: { tool: ToolUsageRow }) {
  const howErrored =
    tool.raised_count > 0
      ? `${tool.raised_count} raised an exception (the tool could not answer); ` +
        `${tool.error_count - tool.raised_count} refused in text`
      : undefined
  return (
    <>
      {tool.degraded_count > 0 && (
        <span className="ml-2 text-destructive">{tool.degraded_count} incomplete</span>
      )}
      {tool.error_count > 0 && (
        <span className="ml-2 text-destructive" title={howErrored}>
          {tool.error_count} errored
        </span>
      )}
      {tool.empty_count > 0 && <span className="ml-2 text-destructive">{tool.empty_count} blank</span>}
    </>
  )
}

/**
 * An em dash, not 0/0: a tool that asks no questions has no rate to report, and a zero would read
 * as a measured one.
 *
 * The dash is full-strength muted, never faded. `—` IS the tri-state's "not measurable" answer —
 * the signal this whole axis exists to make visible — and at `/50` it measured 1.96:1 in light
 * and 2.69:1 in dark against a 4.5 threshold (2026-08-26, computed styles read off the live
 * panel). Dimming the honest answer below the readable floor is the same defect as printing a
 * zero for it.
 */
function FollowedUp({ tool }: { tool: ToolUsageRow }) {
  if (tool.searches_eligible === 0) {
    return <span className="text-right tabular-nums text-muted-foreground">—</span>
  }
  return (
    <span className="text-right tabular-nums text-muted-foreground">
      {tool.followed_up}/{tool.searches_eligible}
      {tool.followed_up > 0 && (
        <span className="ml-1 text-amber-600 dark:text-amber-400">
          {Math.round((tool.followed_up / tool.searches_eligible) * 100)}%
        </span>
      )}
    </span>
  )
}
