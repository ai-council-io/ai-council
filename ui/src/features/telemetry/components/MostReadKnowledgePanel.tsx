import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Card } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { BookOpenCheck, ChevronRight } from 'lucide-react'
import { useReviewClaims } from '@/features/knowledge/api/use-review-claims'
import { ReviewMarkBadges, ReviewMarksUnread } from '@/features/knowledge/components/ReviewMarks'
import type { ReviewClaim } from '@/types/api'
import { getKnowledgeAccess } from '../api/telemetryApi'
import type { KnowledgeAccessItem } from '../types/telemetry'

const EMPTY: KnowledgeAccessItem[] = []

/** Matches the page's other relative-time captions: short, no "ago" noise. */
function formatRelative(seconds: number): string {
  const delta = Date.now() / 1000 - seconds
  if (delta < 3600) return `${Math.max(1, Math.round(delta / 60))}m`
  if (delta < 86_400) return `${Math.round(delta / 3600)}h`
  return `${Math.round(delta / 86_400)}d`
}

const TYPE_TONE: Record<string, string> = {
  decision: 'bg-blue-500/10 text-blue-600 dark:text-blue-400 border-blue-500/30',
  note: 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/30',
  diagram: 'bg-violet-500/10 text-violet-600 dark:text-violet-400 border-violet-500/30',
  changelog: 'bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/30',
}

/**
 * The render tiers, deepest first — the same names and the same order as
 * `RENDER_TIER_COLUMNS` in `ai_council_shared/telemetry/render_report.py`, which
 * declares them once for the whole chain. Nothing here can import that module; what
 * keeps the two in step is `test_the_render_report_reaches_the_panel_at_every_hop.py`,
 * which reads THIS file and fails when a tier the producer emits is never read here.
 *
 * The scale is ordinal — how deeply the entry was read — so the ramp is one ink at
 * falling weights rather than four colours. The single hue change is `not shown`,
 * which is not a shallower read but the opposite outcome.
 */
const TIERS = [
  { key: 'shown_whole', label: 'whole', fill: 'bg-foreground/80' },
  { key: 'shown_quoted', label: 'quoted', fill: 'bg-foreground/50' },
  { key: 'shown_named', label: 'named', fill: 'bg-foreground/25' },
  { key: 'not_shown', label: 'not shown', fill: 'bg-rose-500/50' },
] as const

/** What the client accounted for, out of what the server recorded sending. */
function reportedTiers(item: KnowledgeAccessItem): number[] {
  return TIERS.map((tier) => item[tier.key])
}

/**
 * Segment widths in percent.
 *
 * A tier worth 1 in 200 is a quarter of a pixel and renders as nothing — and nothing
 * is the RESIDUAL's language on this bar, so a real count would read as an absence.
 * Each non-zero tier therefore gets a visible sliver, and the row is scaled back if
 * those floors have pushed it past full width.
 */
function segmentWidths(counts: number[], denominator: number): number[] {
  if (denominator <= 0) return counts.map(() => 0)
  const raw = counts.map((n) => (n <= 0 ? 0 : Math.max(4, (n / denominator) * 100)))
  const total = raw.reduce((sum, width) => sum + width, 0)
  return total > 100 ? raw.map((width) => (width / total) * 100) : raw
}

/**
 * The depth of one entry's pushes: a bar, an em dash, or nothing.
 *
 * FIVE states, and the row's own counts can tell only three of them apart — which is
 * why `unreportable_hook_count` is carried across five hops to get here, and why the
 * envelope's `reports_since` had to follow it:
 *
 * - **no push at all** — the column's question does not apply, so it draws nothing.
 *   The legend says what a blank means; a glyph here would invent another fact.
 * - **no client on this installation has EVER reported** — the em dash, and the title
 *   says the reporter has never spoken. This is NOT the state below it, and the row
 *   cannot tell them apart: both leave every push unreportable and the residual zero,
 *   so an installation whose reporting channel has never once worked would otherwise
 *   render exactly like one whose deliveries are merely older than its first report —
 *   the sickest as the healthiest. Only `reports_since` separates them, and its
 *   `null` is the whole message.
 * - **every push predates the first render report** — the question applies, a client
 *   exists, and none of these could have been answered. Calling them unreported
 *   blames a client that did not yet exist. Measured 2026-09-09 on the live install,
 *   this was 100 % of the residual.
 * - **reportable pushes, and no report came** — the same em dash, and the only one of
 *   the three that CAN be a missing report. It is not only that, and the difference is
 *   this column's blind spot rather than a footnote to it: the bucket also holds every
 *   report still sitting in a client's `render-outbox`, which is a delivery that DID
 *   reach a reader and whose account has simply not been posted yet.
 *
 *   The hold is not brief. A stranded report is adopted by another session only after
 *   `RENDER_STRANDED_STALE_MIN` (60 min, `knowledge-render-report.sh`), and adoption
 *   rides that OTHER session's Stop hook — so the wait has a floor of an hour and no
 *   ceiling in this client's own behaviour. Measured on the live stand 2026-09-09
 *   23:29: 5 reports in flight, the oldest 71 minutes old and still queued. Probe —
 *   the depth and who will drain it, which `ls` alone cannot answer:
 *
 *       ROOT=/tmp/.ai-council-state-$(id -u)
 *       find "$ROOT" -path '*render-outbox*' -name '*.json' -printf '%T@ %p\n'
 *       grep -E '^\[[0-9: .-]+\] \[knowledge-render-report:[0-9]+\] ' ~/.claude/hooks/ai-council-hooks.log \
 *         | grep -E 'adopted [0-9]+ report|sending render reports'
 *
 *   The anchored first grep is load-bearing: that log also records each hook's INPUT,
 *   so an unanchored search returns the searcher's own words as matches.
 *
 *   The inflation is TRANSIENT, and three pieces of the pipeline are what make it so —
 *   the report carries `occurred_at_ms` stamped at the RENDER, the fold buckets by that
 *   (`_utc_day(ClientHookEvent.occurred_at)`), and the day fingerprint counts render
 *   rows alongside delivery rows (`HOOK_DELIVERS_OR_RENDERS`). So a report posted hours
 *   late, midnight crossed or not, lands in ITS OWN day, makes that day's fingerprint
 *   disagree, and the reconcile recomputes it: the residual and the silent count both
 *   correct themselves. What never comes back is a report that reaches the wire never,
 *   or one that arrives after its day passed `RECONCILE_HORIZON_DAYS` (400) or lost its
 *   raw events — and that day already reads as frozen on this panel.
 *
 *   This error points the OPPOSITE way to the one `silent_client_hook_count` names.
 *   Silence over-states the excused bucket and under-states loss; an outbox in flight
 *   over-states loss. Both are read off this one line, so a reader told only one of
 *   them knows the direction of the error and not its sign.
 *
 *   Never an empty track: a 0%-filled bar is the claim "shown zero times", a statement
 *   about the ENTRY made out of a missing client
 *   (`a-metric-that-cannot-be-computed-says-so-and-never-reports-zero`).
 * - **reported** — the tiers over the REPORTABLE pushes, with whatever nobody
 *   reported left as bare track.
 *
 * The denominator is `hook_count - unreportable_hook_count`, never `hook_count`:
 * dividing by the population that could not answer scales every bar by deliveries
 * nobody was ever going to account for, and on this install that is all of them.
 *
 * A client reporting MORE renders than the server recorded pushes is shown as the
 * disagreement it is, not clamped away: the bar widens to the reports and the title
 * names both numbers. The bar is drawn whenever a report arrived AT ALL, including
 * when every push was unreportable — that combination is itself a disagreement, and
 * routing it to the em dash swallowed the one signal saying the two instruments
 * disagree.
 */
function DeliveryDepth({
  item,
  reportsSince,
}: {
  item: KnowledgeAccessItem
  /** Epoch seconds of the first render report anywhere on this installation, or
   *  `null` when there has never been one. Passed down rather than derived: it is a
   *  fact about the tenant's fleet, and no row carries it. */
  reportsSince: number | null
}) {
  const counts = reportedTiers(item)
  const reported = counts.reduce((sum, n) => sum + n, 0)
  const unreportable = item.unreportable_hook_count
  const reportable = item.hook_count - unreportable
  const unreported = reportable - reported
  const denominator = Math.max(reportable, reported)
  const widths = segmentWidths(counts, denominator)

  const channels = `${item.hook_count} pushed to the Read hook, ${item.tool_count} asked for by a tool`
  if (item.hook_count === 0) {
    return <span className="w-14 shrink-0" title={`${channels}.`} />
  }

  const breakdown = TIERS.map((tier, index) => ({ tier, n: counts[index] }))
    .filter((row) => row.n > 0)
    .map((row) => `${row.n} ${row.tier.label}`)
    .join(', ')
  const disagreement =
    reported > reportable
      ? ` Clients reported ${reported} renders against ${reportable} pushes they could report on — the two do not agree.`
      : ''
  // The same count, THREE different reasons it could not be reported — and the
  // sentence has to say which. "Predates the first render report" names a moment;
  // with no watermark there is no such moment, and the reader is told a report
  // exists. And a delivery whose client never spoke all day predates nothing: the
  // tenant-wide watermark cannot tell it apart, which is why the fold counts it
  // separately (measured 2026-09-09: 443 of 921 on one day, 0 of 689 on the next).
  const silent = item.silent_client_hook_count
  const predated = Math.max(0, unreportable - silent)
  const silentPart =
    silent > 0
      ? ` ${silent} went to a session that reported nothing at all that day.`
      : ''
  const predating =
    predated > 0
      ? reportsSince === null
        ? ` The other ${predated} went out before any client here ever reported one.`
        : ` A further ${predated} predate the first render report, so no client could have accounted for ${
            predated === 1 ? 'it' : 'them'
          }.`
      : ''
  let title: string
  if (reported > 0) {
    title = `${channels}. Reported: ${breakdown}.${
      unreported > 0 ? ` ${unreported} unreported.` : ''
    }${predating}${silentPart}${disagreement}`
  } else if (reportsSince === null) {
    title = `${channels}. No client on this installation has ever reported what it did with a delivery, so nothing is known about ${
      item.hook_count === 1 ? 'it' : 'them'
    } — a reporter that has never spoken, not a missing report.`
  } else if (reportable <= 0) {
    title = `${channels}. Every one predates the first render report, so none of them is a missing report.`
  } else {
    title = `${channels}. No client reported what it did with the ${reportable} it could report on, so those are unreported.${predating}${silentPart}`
  }

  if (reported === 0) {
    return (
      <span
        className="w-14 shrink-0 text-center text-[10px] text-muted-foreground"
        title={title}
      >
        —
      </span>
    )
  }

  return (
    <span
      role="img"
      aria-label={title}
      title={title}
      className="flex h-1.5 w-14 shrink-0 overflow-hidden rounded-sm bg-muted"
    >
      {TIERS.map((tier, index) =>
        widths[index] > 0 ? (
          <span
            key={tier.key}
            className={tier.fill}
            style={{ width: `${widths[index]}%` }}
          />
        ) : null,
      )}
    </span>
  )
}

/** One read entry: how often, its title with what review marked on it (KR-47), its type, how deep the
 * pushes went and when it was last read.
 *
 * Below lg the row is two lines: the count and the title across the row, the title up to two lines; under
 * the title, the marks, type, depth and time, wrapping. One line left the title 44–76 px of a phone row
 * (knowledge/note/352afbc0758a4059a738ad7b816f73b1). From lg the second line's box is dissolved
 * (`lg:contents`) and the row is the single line it always was. */
function MostReadRow({
  item,
  claim,
  reportsSince,
}: {
  item: KnowledgeAccessItem
  claim: ReviewClaim | undefined
  reportsSince: number | null
}) {
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-1 py-1.5 first:pt-0 max-lg:items-baseline">
      <span className="w-8 shrink-0 text-right text-sm font-semibold tabular-nums">{item.access_count}</span>
      <span className="min-w-0 flex-1 text-sm max-lg:line-clamp-2 lg:truncate" title={item.title}>
        {item.title}
      </span>
      <span className="flex basis-full flex-wrap items-center gap-x-3 gap-y-1 pl-11 lg:contents">
        <span className="flex min-w-0 max-w-full flex-wrap gap-1 empty:hidden lg:shrink-0">
          <ReviewMarkBadges claim={claim} />
        </span>
        <Badge variant="outline" className={`shrink-0 text-[10px] ${TYPE_TONE[item.type] ?? ''}`}>
          {item.type}
        </Badge>
        <DeliveryDepth item={item} reportsSince={reportsSince} />
        <span className="w-8 shrink-0 text-right text-[10px] text-muted-foreground tabular-nums">
          {formatRelative(item.last_at)}
        </span>
      </span>
    </li>
  )
}

/**
 * Which knowledge entries agents actually read (AM-2.3.b-2).
 *
 * Rows rather than the tile grid its sibling `SlowestToolsPanel` uses, and the
 * reason is the content, not taste: tool names are short and the LATENCY is the
 * subject there, so a tile with a big number reads correctly. Here the TITLE is
 * the subject and the count qualifies it — tiles would truncate every title into
 * uselessness. Everything else (card, header row, muted borders, badge sizing) is
 * deliberately the sibling's idiom, because a second visual language on one page
 * costs more than it buys.
 *
 * Collapsed on every page load, expandable per session. The report is a
 * look-it-up-occasionally view, while the entry list below it is what the page is
 * FOR — so the panel must not spend eight rows of the fold by default. The state is
 * deliberately not persisted: same rule as the workspace task-info row, a panel that
 * yields the fold starts yielded.
 *
 * Telemetry knows nothing of review, so the rows' marks come from one read of their addresses on the
 * page's line (`branch`, KR-47), asked only while the panel is open — collapsed, it shows no row.
 */
export function MostReadKnowledgePanel({ projectId, branch = '' }: { projectId: string; branch?: string }) {
  const [open, setOpen] = useState(false)
  const { data, isLoading } = useQuery({
    queryKey: ['knowledge-access', projectId],
    queryFn: () => getKnowledgeAccess({ project_id: projectId, limit: 8 }),
    refetchInterval: 60_000,
    enabled: Boolean(projectId),
    // No `refetchIntervalInBackground`: this is a panel, and the pause a
    // hidden tab imposes is CORRECT here — nobody is waiting on an outcome.
    // What bounds the staleness on RETURN is this interval, not a focus
    // refetch: nothing here sets `refetchOnWindowFocus`, so it keeps the
    // library default of true — and that only fires on STALE data, which
    // `defaultQueryOptions`' five-minute `staleTime` prevents. Stated rather
    // than left to the default, because the default is also what a site that
    // DOES need the flag looks like.
  })

  const items = data?.items ?? EMPTY
  const marks = useReviewClaims(projectId, items.map((item) => item.fqn), { branch, enabled: open })
  const vanishedReads = data?.vanished_access_count ?? 0
  // Reads of CONVENTIONS, which this panel does not rank and which are not deleted
  // entries. They used to be counted as deleted ones — 7 856 of the 12 136 reads the
  // panel reported as belonging to entries that no longer exist (2026-09-09). Telling
  // them apart in the producer stopped the false sentence and left them off the page
  // entirely, which is the same population going unmentioned instead of misdescribed.
  const conventionReads = data?.not_knowledge_access_count ?? 0
  // Days whose raw events are gone: their counts are correct as of the last
  // reconcile and cannot be repaired afterwards. The sweep has always known this
  // and only ever wrote it to a log line, so a reader comparing two periods had no
  // way to tell that part of the history had stopped being updated (AF-89).
  const frozenDays = data?.frozen_days ?? 0
  // The SECOND coverage figure, and it answers a DIFFERENT loss on the same data
  // (AF-371). Carrying one and not the other is how a marker turns into
  // reassurance: a reader who sees "nothing is frozen" reads it as "these numbers
  // are whole", while a recorded ingest gap may have kept events out of the raw
  // day in the first place. Both render, separately, and each only when non-zero.
  const daysWithLostEvents = data?.days_with_lost_events ?? 0
  // The THIRD coverage fact, and the only one whose ABSENCE is the message: `null`
  // means no client on this INSTALLATION has ever reported what it did with a
  // delivery. It is not derivable from `items` — the state it names and the state
  // "these deliveries predate the first report" produce identical rows, every push
  // unreportable and the residual zero — and it is company-scoped while this panel is
  // per-project, so the day it came from need not be among the rows at all. Without
  // it a tenant whose reports are all being LOST reads exactly like a tenant that has
  // no reporting client yet: the sickest install rendered as the healthiest, which is
  // the defect `unreportable_hook_count` removed one layer down, reappearing here.
  // `undefined` (an older gateway that does not send the key) reads as `null`, the
  // conservative direction: a first report is claimed only when one is named.
  const reportsSince = data?.reports_since ?? null

  // The two channels summed over what is listed. Kept apart because they answer
  // different questions: `pulled` is an agent that went looking, `pushed` is the
  // product deciding the entry was relevant. Only the pushed half can be reported on.
  const pushed = items.reduce((sum, item) => sum + item.hook_count, 0)
  const pulled = items.reduce((sum, item) => sum + item.tool_count, 0)
  const reportedTotal = items.reduce(
    (sum, item) => sum + reportedTiers(item).reduce((tiers, n) => tiers + n, 0),
    0,
  )
  // The pushes that COULD have been reported on. `pushed` is the wrong denominator
  // for the sentence below and for every bar above it: it includes deliveries made
  // before this installation ever saw a render report, which no client could have
  // accounted for. Measured 2026-09-09, that was the entire residual here — the panel
  // called 46 365 deliveries unreported and not one of them was a missing report.
  const unreportableTotal = items.reduce(
    (sum, item) => sum + item.unreportable_hook_count,
    0,
  )
  const reportableTotal = pushed - unreportableTotal
  // Rows whose depth column is BLANK. Counted rather than inferred from `pushed`:
  // one entry carrying every push would leave the rest blank while `pushed` is large.
  const neverPushed = items.filter((item) => item.hook_count === 0).length

  // Same as the sibling: stay out of the way until there is something to say.
  //
  // "Something" is every PROJECT-scoped fact this panel can state — rows, reads whose
  // entry is gone, reads that went to conventions. The guard used to name the first two
  // only, so a project whose whole story was the third rendered nothing and read as a
  // project nobody has touched: the strongest form of the omission this field was
  // carried across five services to end.
  //
  // The two coverage figures are deliberately NOT here. They count the whole
  // installation (`ingest_gap` carries no project id), so admitting them would put an
  // install-wide footnote on every project page with no reads of its own — a true
  // sentence in a place that implies it is about this project.
  const projectHasSomethingToSay =
    items.length > 0 || vanishedReads > 0 || conventionReads > 0
  if (isLoading || !projectHasSomethingToSay) return null

  return (
    <Card className={open ? 'p-4' : 'px-4 py-2'}>
      <div className={`flex items-center justify-between ${open ? 'mb-3' : ''}`}>
        <button
          type="button"
          onClick={() => setOpen((prev) => !prev)}
          aria-expanded={open}
          className="-m-1 flex min-w-0 items-center gap-2 rounded p-1 text-left transition-colors hover:text-foreground/80 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <ChevronRight
            className={`h-4 w-4 shrink-0 text-muted-foreground transition-transform ${
              open ? 'rotate-90' : ''
            }`}
          />
          <BookOpenCheck className="h-4 w-4 shrink-0 text-muted-foreground" />
          <h4 className="text-sm font-medium">Most-read knowledge</h4>
          {/* Collapsed, the header is the whole panel — so it carries how much is
              behind it, or the click buys the reader nothing they could foresee. */}
          {!open && items.length > 0 && (
            <span className="text-xs text-muted-foreground tabular-nums">
              {items.length}
            </span>
          )}
        </button>
        {/* "All time" is the point, not a throwaway: the aggregate is kept
            precisely so retention dropping a partition cannot erase the history. */}
        {open && (
          <Badge variant="outline" className="text-[10px]">
            all time · delivered to agents
          </Badge>
        )}
      </div>

      {open && (
        <>
          <ul className="divide-y">
            {items.map((item) => (
              <MostReadRow key={item.fqn} item={item} claim={marks.claims[item.fqn]} reportsSince={reportsSince} />
            ))}
          </ul>
          <ReviewMarksUnread unread={marks.unread} className="mt-2" />

          {pushed > 0 && (
            /* The push/pull split, which is the whole reason the two channels are
               counted apart -- and the sentence that says what the depth column can
               and cannot tell you. It renders whenever anything was pushed, including
               when nothing has been reported: that state is the finding on an install
               whose hooks predate the render report, not an empty panel. */
            <p
              className="mt-2 text-[10px] text-muted-foreground"
              data-testid="delivery-channels-note"
            >
              Of {pushed + pulled} deliveries here, {pushed} went out through the Read
              hook and {pulled} were asked for by a tool.{' '}
              {/* Five branches, and the ORDER is the argument. Disagreement first: it
                  is true whatever the watermark says, and reached under any later
                  branch it prints a NEGATIVE count of "remaining" pushes. Then the
                  never-reported state, which no arithmetic over the rows can reach —
                  without it this sentence tells an install whose reporting channel has
                  never once worked that its deliveries predate a first report that does
                  not exist. Measured on this very install 2026-09-09: watermark NULL on
                  all three companies, 46 365 deliveries, every row \u2014. */}
              {reportedTotal > reportableTotal
                ? `Clients reported ${reportedTotal} renders against the ${reportableTotal} pushes they could report on — the two do not agree.`
                : reportsSince === null
                  ? `No client on this installation has ever reported what it did with a delivery, so none of the ${pushed} can be called unreported and every pushed entry reads \u2014. That is a reporting channel that has never spoken, not a quiet one.`
                  : reportableTotal <= 0
                    ? `All ${pushed} predate this installation's first render report, so no client could have accounted for any of them and every pushed entry reads \u2014.`
                    : reportedTotal > 0
                      ? `Clients have accounted for ${reportedTotal} of the ${reportableTotal} pushes they could report on; the remaining ${
                          reportableTotal - reportedTotal
                        } are unreported.`
                      : `No client has reported what it did with any of the ${reportableTotal} reportable pushes yet, so every pushed entry reads \u2014.`}
              {/* The watermark check is redundant against a consistent producer —
                  `reportableTotal > 0` cannot happen without one — and is kept for the
                  version skew where it can: an older gateway that does not send the key
                  reads as `null` beside rows computed under a real watermark. It errs
                  toward saying less rather than naming a report that may not exist. */}
              {unreportableTotal > 0 && reportableTotal > 0 && reportsSince !== null
                ? ` A further ${unreportableTotal} predate the first render report and are not counted against any client.`
                : ''}
            </p>
          )}

          {(reportedTotal > 0 || neverPushed > 0) && (
            /* Two legends, gated separately because they explain two different marks.
               The swatches describe a bar, so they wait for one to exist. The blank is
               on screen from the first render on an install whose hooks predate the
               render report -- gating its sentence behind the bar left the mark the
               reader meets FIRST as the only one unexplained. */
            <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-muted-foreground">
              {reportedTotal > 0 && (
                <>
                  {TIERS.map((tier) => (
                    <span key={tier.key} className="flex items-center gap-1">
                      <span className={`h-1.5 w-3 rounded-sm ${tier.fill}`} />
                      {tier.label}
                    </span>
                  ))}
                  <span className="flex items-center gap-1">
                    <span className="h-1.5 w-3 rounded-sm bg-muted" />
                    unreported
                  </span>
                </>
              )}
              {neverPushed > 0 && (
                <span>
                  an empty column means the entry was only ever asked for, never pushed
                </span>
              )}
            </div>
          )}

          {reportedTotal > 0 && (
            /* The blind spot of the darkest swatch, next to the swatch rather than in
               a report (`a-mechanism-declares-its-blind-spot-where-it-is-read`). A low
               `whole` reads as a judgement on these entries and is not one: the tier is
               decided at DELIVERY time by how many other entries matched the same file,
               and the entry's own size only sets a ceiling. Measured 2026-09-09 across
               every anchor in this project — five or fewer competitors reaching the hook
               and the body arrives whole on 100 % of anchors, ten or more and on 0 %,
               at any size under the ceiling. Without this sentence the column answers a
               question about quality that it never asked. */
            <p
              className="mt-1 text-[10px] text-muted-foreground"
              data-testid="whole-tier-caveat"
            >
              Which tier a delivery gets is decided when it goes out, by how many other
              entries matched the same file: five or fewer competitors and the body
              arrives whole, ten or more and it never does, at any size under the
              12 000-character ceiling. Competitors are counted over a sliding
              20-minute window, so a low whole is contention over a file, not a verdict
              on these entries.
            </p>
          )}

          {vanishedReads > 0 && (
            /* Not decoration and not an error: the aggregate outlives its subject by
               design, so reads can outlive the entry that served them. Hiding this
               would quietly under-report how much the knowledge base is used. */
            <p className="mt-2 text-[10px] text-muted-foreground">
              {vanishedReads === 1 ? '1 read belongs' : `${vanishedReads} reads belong`} to{' '}
              {data?.vanished_count === 1
                ? '1 entry that no longer exists'
                : `${data?.vanished_count} entries that no longer exist`}
              .
            </p>
          )}

          {conventionReads > 0 && (
            /* A different fact from the line above, and on this install a bigger one: every
               address of the project that is not a knowledge entry, counted over the whole
               read (KR-50). Telemetry records no address but a knowledge entry's or a rule's
               (KR-53), so these are its conventions — alive, managed on their own page;
               this names the population and stops. */
            <p
              className="mt-1 text-[10px] text-muted-foreground"
              data-testid="convention-reads-note"
            >
              {conventionReads === 1 ? '1 read went' : `${conventionReads} reads went`} to{' '}
              {data?.not_knowledge_count === 1
                ? '1 project convention'
                : `${data?.not_knowledge_count} project conventions`}
              , which this panel does not rank.
            </p>
          )}

          {daysWithLostEvents > 0 && (
            /* "across this installation" is not padding. This panel is per-project and
               BOTH coverage figures are not: `ingest_gap` carries no project id at all,
               and the reconcile ledger is keyed by day alone. Measured 2026-08-26 —
               three different projects, items 17 / 0 / 0, the same figure 3. Without
               the qualifier a reader on a project page reads it as this project's
               loss, which is the default reading and the wrong one. The honest
               denominator is the install, so the sentence says so. */
            <p
              className="mt-1 text-[10px] text-muted-foreground"
              data-testid="days-with-lost-events-note"
            >
              {daysWithLostEvents === 1 ? '1 day is' : `${daysWithLostEvents} days are`}{' '}
              under-counted across this installation: events were lost before they
              reached the aggregate, so
              {daysWithLostEvents === 1 ? ' its' : ' their'} totals are lower than what
              happened. Unlike a frozen day, no reconcile recovers this.
            </p>
          )}

          {frozenDays > 0 && (
            <p className="mt-1 text-[10px] text-muted-foreground" data-testid="frozen-days-note">
              {/* Same qualifier as its sibling above, and for the same reason. Left
                  unqualified it would read as "frozen for THIS project" beside a note
                  that says otherwise — an asymmetry a reader can only interpret as a
                  claim, so the two move together. */}
              {frozenDays === 1 ? '1 day is' : `${frozenDays} days are`} frozen across
              this installation: the raw events behind{' '}
              {frozenDays === 1 ? 'it' : 'them'} are gone, so
              {frozenDays === 1 ? ' its' : ' their'} counts stay as last reconciled.
            </p>
          )}
        </>
      )}
    </Card>
  )
}

export default MostReadKnowledgePanel
