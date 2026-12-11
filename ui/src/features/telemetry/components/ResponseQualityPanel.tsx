import { useState } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { ShowMoreRows } from '@/components/common/ShowMoreRows'
import { REVEAL_STEP } from '@/lib/use-incremental-reveal'
import { SearchX } from 'lucide-react'
import { useToolUsage } from '../api/use-tool-usage'
import { ALL_RUNS, type RunGroup } from '../lib/run-kinds'
import { foundNothingRate } from '../lib/found-nothing'
import { AnswerQualityHeader, AnswerQualityRow } from './AnswerQualityRow'

// How many rows each list opens with. The rest are one click away, never only counted: a
// "+27 more" nobody could open hid report_impediment's refusals, counted into the errored
// total with no row an operator could read (2026-09-29).
const FIRST_TOOLS = 15
const FIRST_PAIRS = 5

/** Why the follow-up rate is missing, by the reason the server gave (`followups_withheld_because`). */
const FOLLOWUPS_WITHHELD: Record<string, string> = {
  project:
    'Follow-up rate is not shown for a single project: a follow-up spans two calls in one session, and a session is not owned by a project.',
  run_kind:
    'Follow-up rate is shown under All only: it is kept per company and day, with no record of who ran the searches.',
}

/**
 * What the tools actually ANSWERED — the read side of the result fingerprints (AM-2.1, AM-7.2).
 *
 * Until this panel, the axis was write-only: `mcp_tool_call.result_fingerprint` had been filled
 * since AM-2.1 and never displayed anywhere, which the convention "Admin observability lives in
 * the Council UI" calls not done. Its first read already said something — `brief_me_on` returned
 * zero entries on 4 of its 4 measured calls, and `get_knowledge` on 19% of 2 255.
 *
 * Fed by the same `/telemetry/tool-usage` route the adoption panel uses: one per-tool aggregate
 * over one window, so there is nothing to keep in step. Adoption answers "is it called", this
 * answers "does the call come back with anything".
 */
export function ResponseQualityPanel({ runGroup = ALL_RUNS }: { runGroup?: RunGroup } = {}) {
  const { data, isLoading } = useToolUsage(runGroup.kinds)
  const [toolLimit, setToolLimit] = useState(FIRST_TOOLS)
  const [pairLimit, setPairLimit] = useState(FIRST_PAIRS)

  const tools = data?.tools ?? []
  // Only tools with measured calls. A tool whose rows all predate the extractor has nothing to
  // report, and showing it with zeros would read as "measured, all healthy".
  const measured = tools
    .filter((t) => t.measured_count > 0)
    .sort((a, b) => foundNothingRate(b) - foundNothingRate(a) || b.measured_count - a.measured_count)

  const unmeasured = tools.filter((t) => t.call_count > 0 && t.measured_count === 0)
  const measuredCalls = measured.reduce((sum, t) => sum + t.measured_count, 0)
  const degradedTotal = measured.reduce((sum, t) => sum + t.degraded_count, 0)
  const erroredTotal = measured.reduce((sum, t) => sum + t.error_count, 0)
  const raisedTotal = measured.reduce((sum, t) => sum + (t.raised_count ?? 0), 0)
  const blankTotal = measured.reduce((sum, t) => sum + t.empty_count, 0)
  // Stated rather than left to the em dashes: a reader counting dashes down a column is
  // doing the arithmetic the panel should have done.
  const unmeasurableTools = measured.filter((t) => t.results_measurable_count === 0).length

  const followupsIncluded = data?.followups_included ?? false
  const frozenDays = data?.search_quality_frozen_days ?? 0
  const pairs = data?.followup_pairs ?? []
  const eligible = tools.reduce((sum, t) => sum + t.searches_eligible, 0)
  const followedUp = tools.reduce((sum, t) => sum + t.followed_up, 0)
  const unjudgeable = tools.reduce((sum, t) => sum + t.searches_unmeasurable, 0)
  // Percent of eligible searches the agent chased with a different search. Rendered only
  // against a real denominator — a rate over zero searches is not 0%, it is nothing.
  const followupRate = eligible > 0 ? Math.round((followedUp / eligible) * 100) : null

  return (
    <Card data-testid="response-quality-panel">
      <CardHeader className="pb-2">
        <CardTitle className="flex items-center gap-2 text-sm font-medium">
          <SearchX className="h-4 w-4" />
          Answer quality ({data?.window_days ?? 30}d)
          {/* No "self-corrected" badge: no MCP tool produces that fact. Its only source was
              the stack-guidance model fallback, gone with the API-key substrate (ADR-072).
              Self-correction still runs on the host agent substrate and is shown where it is
              produced — the document-source and ticket-source run rows. A badge reading 0
              forever cannot be told apart from "nothing needed correcting". */}
          {followupsIncluded && followupRate !== null && (
            <Badge variant="secondary">
              {followupRate}% followed up ({followedUp}/{eligible})
            </Badge>
          )}
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {isLoading && <p className="text-xs text-muted-foreground">Loading…</p>}
        {!isLoading && measured.length === 0 && <NoMeasuredAnswers runGroup={runGroup} />}
        {measured.length > 0 && (
          <div className="space-y-1 sm:space-y-0.5">
            <AnswerQualityHeader />
            {measured.slice(0, toolLimit).map((t) => (
              <AnswerQualityRow key={t.tool_name} tool={t} />
            ))}
            <ShowMoreRows
              shown={Math.min(toolLimit, measured.length)}
              total={measured.length}
              hidden={measured.length - toolLimit}
              onShowMore={() => setToolLimit((limit) => limit + REVEAL_STEP)}
            />
            {/* The totals are stated even when they are zero. The inline marks above
                appear only on the rows that have something to report, so without this
                line a healthy window and an axis that never fires look identical —
                and "0 blank" is a measurement, while nothing at all is not. */}
            <p className="pt-1 text-[10px] text-muted-foreground">
              Across {measuredCalls.toLocaleString()} measured answers: {degradedTotal}{' '}
              incomplete, {erroredTotal} errored
              {raisedTotal > 0 && <> ({raisedTotal} of them raised an exception)</>},{' '}
              {blankTotal} blank. Errored means the call failed — refused in text, or raised.
              Blank means the tool returned no text at all — one that searched and found nothing
              still returns an envelope, and that is the Found nothing column.
              {unmeasurableTools > 0 && (
                <>
                  {' '}
                  {unmeasurableTools} of these {measured.length} tools report no entry
                  count, so Found nothing shows an em dash for them rather than a zero.
                </>
              )}
            </p>
          </div>
        )}
        {followupsIncluded && pairs.length > 0 && (
          <div className="space-y-0.5 border-t pt-2">
            <div className="mb-1 flex justify-between text-xs font-medium uppercase text-muted-foreground">
              <span>Searched again ({pairs.length})</span>
              <span>Pairs · went elsewhere</span>
            </div>
            {pairs.slice(0, pairLimit).map((p) => (
              <div
                key={`${p.first_tool}>${p.second_tool}`}
                className="flex justify-between gap-4 text-xs"
              >
                <span className="truncate font-mono">
                  {p.first_tool} → {p.second_tool}
                </span>
                <span className="whitespace-nowrap tabular-nums text-muted-foreground">
                  {p.followups}
                  {/* Disjoint is a tri-state. "82 elsewhere" is a claim; the unknown
                      ones are simply not claimed, rather than counted as overlapping. */}
                  {p.disjoint_true > 0 && (
                    <span className="ml-2 text-amber-600 dark:text-amber-400">
                      {p.disjoint_true} elsewhere
                    </span>
                  )}
                  {p.disjoint_unknown === p.followups && (
                    <span className="ml-2 text-muted-foreground">overlap unknown</span>
                  )}
                </span>
              </div>
            ))}
            <ShowMoreRows
              shown={Math.min(pairLimit, pairs.length)}
              total={pairs.length}
              hidden={pairs.length - pairLimit}
              onShowMore={() => setPairLimit((limit) => limit + REVEAL_STEP)}
            />
          </div>
        )}
        {!isLoading && followupsIncluded && eligible === 0 && (
          <p className="text-xs text-muted-foreground">
            No follow-ups measured yet — a search counts only once its result was
            recorded as non-empty, and none in this window was.
          </p>
        )}
        {!isLoading && followupsIncluded && unjudgeable > 0 && (
          <p className="text-[10px] text-muted-foreground">
            {unjudgeable.toLocaleString()}{' '}
            {unjudgeable === 1 ? 'search' : 'searches'} could not be judged — no result
            fingerprint, so neither empty nor useful. The rate above covers{' '}
            {Math.round((eligible / (eligible + unjudgeable)) * 100)}% of searches made.
          </p>
        )}
        {/* Beside the rate it qualifies, not in a footnote elsewhere: a rate over frozen
            days is correct as of the last reconcile and cannot move again, and a reader
            comparing two windows has no other way to learn that one of them stopped
            being updated (AF-192). Same sentence the most-read panel uses for the
            sibling aggregate — one wording for one fact. */}
        {!isLoading && followupsIncluded && frozenDays > 0 && (
          <p className="text-[10px] text-muted-foreground" data-testid="search-quality-frozen-note">
            {frozenDays === 1 ? '1 day is' : `${frozenDays} days are`} frozen: the raw
            events behind {frozenDays === 1 ? 'it' : 'them'} are gone, so
            {frozenDays === 1 ? ' its' : ' their'} follow-up numbers stay as last
            reconciled.
          </p>
        )}
        {!isLoading && !followupsIncluded && (
          <p className="text-[10px] text-muted-foreground" data-testid="followups-withheld">
            {FOLLOWUPS_WITHHELD[data?.followups_withheld_because || 'project'] ??
              FOLLOWUPS_WITHHELD.project}
          </p>
        )}
        {unmeasured.length > 0 && (
          <p className="text-[10px] text-muted-foreground">
            {unmeasured.length} called {unmeasured.length === 1 ? 'tool has' : 'tools have'} no
            measured answers yet — their calls predate the result extractor.
          </p>
        )}
      </CardContent>
    </Card>
  )
}

/** Why the table is empty: no calls of the selected kind, or no answer measured at all yet. */
function NoMeasuredAnswers({ runGroup }: { runGroup: RunGroup }) {
  return (
    <p className="text-xs text-muted-foreground" data-testid="no-measured-answers">
      {runGroup.kinds.length > 0
        ? `No measured answers from ${runGroup.label.toLowerCase()} in this window.`
        : 'No measured answers yet — result fingerprints are recorded from the day the extractor shipped, so this fills in as tools are called.'}
    </p>
  )
}
