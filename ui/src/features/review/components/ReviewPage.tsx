import type { ReactNode } from 'react'
import { Clock, FileSearch, Loader2 } from 'lucide-react'
import { useParams, useSearchParams } from 'react-router'
import { Card } from '@/components/ui/card'
import { EmptyState } from '@/components/common/EmptyState'
import { NoMatchingFilters } from '@/components/common/NoMatchingFilters'
import { useBranches } from '@/features/branches/api/use-branches'
import { useProject } from '@/features/projects/api/use-project'
import { extractApiError } from '@/lib/api-errors'
import { cn } from '@/lib/utils'
import type { Project } from '@/types/api'
import { useMrSweep, type MrSweepMergeRequest } from '../api/use-mr-sweep'
import { useProjectMergeRequests, type RepoMergeRequests } from '../api/use-publish-review'
import { activityByLine, useReviewActivity } from '../api/use-review-activity'
import { useReviewQueue, type ReviewedLine } from '../api/use-review-queue'
import type { LineAddress } from '../api/use-review-run'
import type { ReviewActivity } from '../api/use-review-state'
import { checkForChange, STATUS_LABEL, type CheckStatus } from '../lib/merge-check'
import { describeOutcome, OUTCOME_TONE_CLASS } from '../lib/mr-sweep'
import {
  cappedListingNote,
  changeKey,
  changeSections,
  openMergeRequestsNote,
  reviewChanges,
  sourceLabel,
  type CheckedChange,
  type ReviewChange,
} from '../lib/review-changes'
import {
  authorFacets,
  authorOf,
  matchesAuthor,
  matchesReviewer,
  noReviewerFacetLabel,
  reviewerFacets,
  reviewersOf,
  unknownPeopleNote,
  type PeopleFilter,
} from '../lib/review-people'
import { requestWaiting } from '../lib/review-request'
import { reviewedAgo } from '../lib/reviewed-ago'
import { ChangePeople } from './ChangePeople'
import { AutoReviewButton } from './MrWatchControl'
import { Notice } from './Notice'
import { PeopleFilters } from './PeopleFilters'
import { ReviewBranchEntry } from './ReviewBranchEntry'
import { ReviewDetailPanel } from './ReviewDetailPanel'
import { SeveritySummary } from './SeveritySummary'

/** Module-level constants: `?? []` in render is a new array on every read, which
 *  trips React 19's "getSnapshot should be cached". */
const EMPTY_LINES: ReviewedLine[] = []
const EMPTY_REPOSITORIES: NonNullable<Project['repositories']> = []
const NO_GRADES: Readonly<Record<string, number>> = {}

/**
 * The review screen: every change a person may want to review, sorted by what
 * needs them — blocked first, passed last — and, once one is opened, whether the
 * review lets it go, what to fix, and what to do next.
 *
 * Each card leads with the same answer its open panel does (`checkForChange`, one
 * function over the same reads), so the list can be triaged without opening
 * anything: a status in a word, the grades found, and — when the review cannot
 * vouch — why, in one line.
 *
 * ## Why it is built around the merge request
 *
 * A branch is a pointer; what a person reviews is a change, and on a forge the
 * change has a title and a number. The list used to be "lines of development that
 * carry review state" — accurate, and it answered nobody's question: an open merge
 * request nobody had reviewed did not appear at all, and a reviewed one appeared
 * as a branch name. Now each card is the change as its author named it, with the
 * one fact that decides what to do next: not reviewed yet, what was found, or that
 * nothing was.
 *
 * ## What this screen refuses to do
 *
 * It never lets a short list read as a clean project. Three absences are kept apart
 * and none of them renders as a zero:
 *
 *     nothing listed       nobody has reviewed anything here
 *     lines_total null     the denominator could not be counted — an em dash
 *     no rules bound       a review can cover every file and still look for nothing
 *
 * ## Every visual decision is the app's, not this page's
 *
 * This page was twice rejected for looking like a different product, and both
 * times it had invented its own vocabulary where the app already had one:
 *
 *     shell            Knowledge / Conventions master-detail: a `shrink-0` header,
 *                      then `min-h-0 flex-1` whose panes each own an overflow-y-auto
 *     no selection     a full-width column of cards; the split appears only after
 *                      a card is opened
 *     header           nav icon + `text-2xl font-bold` + one `text-sm` line; the two
 *                      settings behind buttons that still show their state
 *     status           the tinted pills the app uses for a state (dev-server mode)
 *     notice           `CoverageNotice`'s amber strip
 *     severity         the Quality screens' ramp
 *
 * There is no bespoke CSS here and no coverage meter.
 */
export function ReviewPage() {
  const { id: projectId = '' } = useParams<{ id: string }>()
  // Selection lives in the URL, not in `useState`. This page does not remount
  // when `:id` changes — React Router re-renders it — so component state would
  // leave one project's branch open on another. The URL also makes a triage state
  // shareable and survives a reload.
  const [params, setParams] = useSearchParams()
  const selectedKey = params.get('line') ?? ''
  // The two filters live in the same address, for the same reasons — and every change to one
  // keeps the others: opening a change must not drop the filter it was found under.
  const filter: PeopleFilter = {
    author: params.get('author') ?? '',
    reviewer: params.get('reviewer') ?? '',
  }
  const update = (edit: (next: URLSearchParams) => void) =>
    setParams(
      (current) => {
        const next = new URLSearchParams(current)
        edit(next)
        return next
      },
      { replace: true },
    )

  const { data: queue, isLoading, error } = useReviewQueue(projectId)
  const lines = queue?.lines ?? EMPTY_LINES
  const { data: project } = useProject(projectId)
  const repositories = project?.repositories ?? EMPTY_REPOSITORIES
  const listings = useProjectMergeRequests(repositories)
  const watching = (project?.mr_watch_enabled_at ?? null) !== null
  // The same query the watch block under the switch reads — one cache entry.
  const { data: sweep } = useMrSweep(projectId, watching)
  // The same query the open panel reads: a card and its panel judge one change
  // from one listing (tips, bases), so they cannot disagree.
  const { data: branchList, isLoading: branchesPending } = useBranches(projectId)
  // Which changes have a review going or requested (ADR-184) — one read for every card.
  const { data: activityList } = useReviewActivity(projectId)
  const activities = activityByLine(activityList)

  const { withMergeRequest, withoutMergeRequest } = reviewChanges(lines, listings)
  const changes = [...withMergeRequest, ...withoutMergeRequest]
  const selected = resolveSelection(selectedKey, changes, repositories)
  // A queue that could not be read leaves every card unknown — never "not reviewed",
  // which would report an outage as a fact about each change.
  const queueUnavailable =
    error != null
      ? 'The review list could not be read.'
      : queue?.unavailable_reason ?? ''
  const checked: CheckedChange[] = changes.map((change) => {
    const bySeverity = change.line?.by_severity ?? NO_GRADES
    return {
      change,
      bySeverity,
      check: checkForChange({
        repoId: change.repoId,
        branch: change.branch,
        mergeRequest: change.mergeRequest,
        coverage: isLoading ? undefined : change.line?.coverage ?? null,
        unavailable: queueUnavailable,
        bySeverity,
        // The queue counts marked findings apart, as the open panel does (ADR-162).
        dismissed: change.line?.dismissed_count ?? 0,
        branches: branchList?.branches,
        branchesPending,
      }),
    }
  })

  // Who opened each change and who reviews it (lib/review-people): the filters' entries come
  // from every change listed, their counts from what the OTHER filter leaves, and the list is
  // what both leave.
  const byAuthor = (change: ReviewChange) => matchesAuthor(change, filter.author)
  const byReviewer = (change: ReviewChange) => matchesReviewer(change, filter.reviewer)
  const visible = checked.filter((item) => byAuthor(item.change) && byReviewer(item.change))
  const authors = authorFacets(changes, changes.filter(byReviewer), filter.author)
  const reviewers = reviewerFacets(changes, changes.filter(byAuthor), filter.reviewer)
  const filtering = filter.author !== '' || filter.reviewer !== ''
  // Offered where some change names anybody — decided on the whole list, which the filters do
  // not move — and always while one is set, so a filter can be cleared whatever it left.
  const offersPeople =
    filtering || changes.some((c) => authorOf(c) !== null || reviewersOf(c) !== null)
  const listedProviders = changes.filter((c) => c.mergeRequest).map((c) => c.provider)
  const pickFilter = (which: keyof PeopleFilter, key: string) =>
    update((next) => (key ? next.set(which, key) : next.delete(which)))
  const clearFilters = () =>
    update((next) => {
      next.delete('author')
      next.delete('reviewer')
    })

  const open = (change: ReviewChange) => update((next) => next.set('line', change.key))
  const close = () => update((next) => next.delete('line'))
  // The "Review a branch" entry speaks in addresses, the list in changes; one key
  // joins them, so a finished run opens exactly the change it produced.
  const isListed = (address: LineAddress) =>
    lines.some((line) => changeKey(line.repo_id, line.branch) === addressKey(address))
  const openAddress = (address: LineAddress) =>
    update((next) => next.set('line', addressKey(address)))
  const canStart = repositories.length > 0
  const hasForge = listings.some((l) => l.askable)
  const repoName = (repoId: string) =>
    repositories.length > 1 ? repositories.find((r) => r.id === repoId)?.name : undefined
  const sweepRow = (change: ReviewChange) =>
    watching && change.mergeRequest
      ? sweep?.merge_requests.find(
          (m) =>
            m.repo_id === change.repoId
            && m.provider_mr_id === change.mergeRequest?.provider_mr_id,
        )
      : undefined

  const listNote = openMergeRequestsNote(listings, withMergeRequest.length > 0)
  const cappedNote = cappedListingNote(
    listings,
    (repoId) => repositories.find((r) => r.id === repoId)?.name ?? repoId,
  )
  // The sweep's rows name a merge request by the forge's id; the listing knows the line it
  // is reviewed on (ADR-181) — one cache entry, no second read of the forge.
  const listedMergeRequest = (repoId: string, providerMrId: string) =>
    listings
      .find((l) => l.repoId === repoId)
      ?.mergeRequests?.find((m) => m.provider_mr_id === providerMrId)
  const list = (compact: boolean) => (
    <ChangeList
      checked={visible}
      grouped={hasForge}
      filters={
        offersPeople ? (
          <PeopleFilters
            authors={authors}
            reviewers={reviewers}
            filter={filter}
            onPick={pickFilter}
            onClear={clearFilters}
            shown={visible.length}
            total={checked.length}
            noReviewerLabel={noReviewerFacetLabel(listedProviders)}
            reviewerNote={
              listedProviders.includes('github')
                ? 'GitHub lists a reviewer only while their review is requested — once they have ' +
                  'reviewed, GitHub no longer names them here.'
                : ''
            }
          />
        ) : null
      }
      filterNote={unknownPeopleNote(changes, filter)}
      nothingMatches={filtering && checked.length > 0 && visible.length === 0}
      onClearFilters={clearFilters}
      note={listNote}
      cappedNote={cappedNote}
      listings={listings}
      repoName={repoName}
      repositories={repositories}
      sweepRow={sweepRow}
      activity={(change) => activities.get(changeKey(change.repoId, change.branch))}
      activityNote={
        activityList?.unavailable_reason
          ? 'Review requests could not be read, so a change waiting for its review is not marked.'
          : ''
      }
      selectedKey={selected?.key}
      onOpen={open}
      compact={compact}
      footer={
        lines.length > 0 ? (
          <QueueCount reviewed={lines.length} total={queue?.lines_total ?? null} />
        ) : null
      }
    />
  )

  return (
    <div className="flex h-full flex-col overflow-hidden">
      <div className="shrink-0 space-y-3 px-6 pt-6 pb-4">
        {/* What the page is, then what it offers: on a narrow screen the actions wrap
            below the whole title block, never between the title and its description. */}
        <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
          <div className="min-w-0 space-y-1">
            <div className="flex items-center gap-2">
              <FileSearch className="h-5 w-5" />
              <h1 className="text-2xl font-bold">Review</h1>
            </div>
            <p className="text-sm text-muted-foreground">
              Merge requests and branches, checked against your project's rules.
            </p>
          </div>
          {project && (
            <div className="flex flex-wrap items-center gap-2">
              <AutoReviewButton
                project={project}
                isReviewed={isListed}
                onOpen={openAddress}
                listedMergeRequest={listedMergeRequest}
              />
              {/* The door for a branch that is not on the list yet. */}
              <ReviewBranchEntry
                // Keyed to the project: this page is re-rendered, not remounted, when
                // `:id` changes, and a repository chosen in one project is meaningless
                // in the next — as is a run started there.
                key={projectId}
                projectId={projectId}
                project={project}
                isReviewed={isListed}
                onOpen={openAddress}
              />
            </div>
          )}
        </div>

        {error != null && (
          // A failed REQUEST and an empty list are opposite facts. Rendering the
          // empty state here would report a service that is down as a project with
          // nothing to review.
          <p className="text-sm text-destructive">
            The review list could not be read, so this screen cannot say whether anything
            needs attention. This is not a clean bill — the answer did not arrive.
          </p>
        )}

        {queue?.unavailable_reason ? (
          <p className="text-sm text-destructive">{queue.unavailable_reason}</p>
        ) : null}

        <NoRulesNotice lines={lines} />
      </div>

      <div className="min-h-0 flex-1">
        {isLoading ? (
          <div className="h-full overflow-y-auto px-6 py-6">
            <p className="text-sm text-muted-foreground">Reading what was reviewed…</p>
          </div>
        ) : changes.length === 0 ? (
          <div className="h-full overflow-y-auto px-6 py-6">
            <UnlistedRepositories listings={listings} repositories={repositories} />
            <ListNote note={listNote} />
            {error == null && !queue?.unavailable_reason && (
              <EmptyQueue total={queue?.lines_total ?? null} canStart={canStart} />
            )}
          </div>
        ) : selected ? (
          /* Master-detail: list and detail each own a scroll area, so opening a
             change does not move the page. `p-1` insets the cards so a selected
             card's ring is not clipped by the scroll container. */
          <div className="flex h-full gap-4 overflow-hidden px-6 py-6">
            <div className="hidden min-h-0 shrink-0 overflow-y-auto lg:block lg:w-2/5 xl:w-[34%]">
              <div className="p-1 pr-3">{list(true)}</div>
            </div>
            <div className="min-h-0 flex-1 overflow-hidden p-1">
              <ReviewDetailPanel
                // Keyed to the change: opening another re-renders this panel rather
                // than remounting it, and a run started on one change — its status,
                // its refusal — must not be shown under the next.
                key={selected.key}
                projectId={projectId}
                change={selected}
                onClose={close}
              />
            </div>
          </div>
        ) : (
          /* Full-width list when nothing is open — the Conventions shape. */
          <div className="h-full overflow-y-auto px-6 py-6">{list(false)}</div>
        )}
      </div>
    </div>
  )
}

/** The `?line=` value of an address, in ONE spelling for rows and addresses alike. */
function addressKey(address: LineAddress): string {
  return changeKey(address.repoId, address.branch)
}

/**
 * Which change the URL opens.
 *
 * A listed change opens itself. An address in one of this project's repositories
 * that nobody has reviewed opens as that branch — its panel says "not reviewed yet"
 * and offers to review it, which is the truth about it. Anything else (a link from
 * another project, a malformed key) falls back to the first change: an empty panel
 * there would read as "this change has nothing", a claim about the code rather than
 * about the link.
 */
function resolveSelection(
  key: string,
  changes: ReviewChange[],
  repositories: readonly { id: string }[],
): ReviewChange | undefined {
  if (!key) return undefined
  const listed = changes.find((c) => c.key === key)
  if (listed) return listed
  const slash = key.indexOf('/')
  const repoId = slash > 0 ? key.slice(0, slash) : ''
  const branch = slash > 0 ? key.slice(slash + 1) : ''
  if (branch && repositories.some((r) => r.id === repoId)) {
    return { key, repoId, branch, line: null, mergeRequest: null, mergeRequestsKnown: false }
  }
  return changes[0]
}

/**
 * The list as a person triages it (`changeSections`): what needs them first, most
 * urgent on top, and — on a project with a forge — branches without a merge request
 * in their own section, since they are not up for merging yet.
 */
function ChangeList({
  checked,
  grouped,
  filters,
  filterNote,
  nothingMatches,
  onClearFilters,
  note,
  cappedNote,
  listings,
  repoName,
  repositories,
  sweepRow,
  activity,
  activityNote,
  selectedKey,
  onOpen,
  compact,
  footer,
}: {
  checked: CheckedChange[]
  grouped: boolean
  /** The author and reviewer filters, when any change names anybody. */
  filters: ReactNode
  /** What the filters hide because nobody is known for it (`unknownPeopleNote`), or empty. */
  filterNote: string
  /** The filters left nothing of a list that has changes — said so, with the way back. */
  nothingMatches: boolean
  onClearFilters: () => void
  /** `openMergeRequestsNote`: reading them, none open, or nothing to say. */
  note: string
  /** `cappedListingNote`: a forge's answer filled its page, and how to review the rest. */
  cappedNote: string
  listings: RepoMergeRequests[]
  repoName: (repoId: string) => string | undefined
  repositories: readonly { id: string; name: string }[]
  sweepRow: (change: ReviewChange) => MrSweepMergeRequest | undefined
  /** What is going on with the change's review right now (ADR-184), when anything is. */
  activity: (change: ReviewChange) => ReviewActivity | undefined
  /** Why the marks may be missing some requests; empty when they are whole. */
  activityNote: string
  selectedKey: string | undefined
  onOpen: (change: ReviewChange) => void
  compact: boolean
  footer: ReactNode
}) {
  const sections = changeSections(checked, grouped)
  return (
    <div className="space-y-6">
      {filters}
      <UnlistedRepositories listings={listings} repositories={repositories} />
      <ListNote note={note} />
      <ListNote note={cappedNote} />
      <ListNote note={activityNote} />
      <ListNote note={filterNote} />
      {nothingMatches && <NoMatchingFilters what="changes" onClear={onClearFilters} />}
      {sections.map((section) => (
        <section key={section.key} aria-label={section.title} className="space-y-2">
          <h2 className="flex items-baseline gap-2 text-xs font-medium text-muted-foreground">
            {section.title}
            <span className="tabular-nums">{section.items.length}</span>
          </h2>
          <div className={compact ? 'space-y-2' : 'space-y-3'}>
            {section.items.map((item) => (
              <ChangeCard
                key={item.change.key}
                item={item}
                repoName={repoName(item.change.repoId)}
                sweep={sweepRow(item.change)}
                activity={activity(item.change)}
                selected={item.change.key === selectedKey}
                onOpen={onOpen}
              />
            ))}
          </div>
        </section>
      ))}
      {footer}
    </div>
  )
}

function ListNote({ note }: { note: string }) {
  return note ? <p className="text-xs text-muted-foreground">{note}</p> : null
}

/**
 * Repositories whose merge requests could not be listed, each with the forge's
 * reason. Without this line a forge that refused would read as a repository with
 * nothing open.
 */
function UnlistedRepositories({
  listings,
  repositories,
}: {
  listings: RepoMergeRequests[]
  repositories: readonly { id: string; name: string }[]
}) {
  const failed = listings.filter((l) => l.askable && l.error != null)
  if (failed.length === 0) return null
  return (
    <div className="space-y-1">
      {failed.map((l) => (
        <p key={l.repoId} className="text-xs text-muted-foreground">
          The merge requests of {repositories.find((r) => r.id === l.repoId)?.name ?? 'a repository'}{' '}
          could not be listed — {extractApiError(l.error)}
        </p>
      ))}
    </div>
  )
}

/** The status word, in the tinted pill the app uses for a state. */
const PILL_TONE: Record<CheckStatus, string> = {
  blocked: 'bg-destructive/15 text-destructive',
  'out-of-date': 'bg-amber-500/15 text-amber-700 dark:text-amber-400',
  incomplete: 'bg-amber-500/15 text-amber-700 dark:text-amber-400',
  passed: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-400',
  'not-reviewed': 'bg-muted text-muted-foreground',
  unavailable: 'bg-muted text-muted-foreground',
  loading: 'bg-muted text-muted-foreground',
}

function StatusPill({ status }: { status: CheckStatus }) {
  return (
    <span
      className={cn('rounded-full px-2 py-0.5 text-[11px] font-medium', PILL_TONE[status])}
      data-status={status}
    >
      {STATUS_LABEL[status]}
    </span>
  )
}

/**
 * The tone of a review on its way — a run going or a request waiting — sky, the app's "under
 * way" (the running stage of `AnalysisProgressPage`). Never the verdict's grey: a request drawn
 * like "Not reviewed" beside it made the card read as one state (2026-10-09).
 */
const ON_ITS_WAY = 'bg-sky-500/10 text-sky-700 dark:text-sky-400'

/**
 * Whether a review is on its way for this change (ADR-184) — BESIDE the verdict, never in its
 * place: the verdict is about the review stored, this about the one coming. A run going reads
 * "Reviewing" with a spinner; a person's press waiting for the line's analysis reads "Review
 * requested" with a clock, in the same tone, and the open panel says what it waits for. Nothing
 * going on draws nothing.
 */
function ActivityPill({ activity }: { activity: ReviewActivity | undefined }) {
  if (activity?.run_id) {
    return (
      <span
        className={cn(
          'inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium',
          ON_ITS_WAY,
        )}
        data-activity="reviewing"
      >
        <Loader2 className="h-3 w-3 shrink-0 motion-safe:animate-spin" aria-hidden />
        Reviewing
      </span>
    )
  }
  if (requestWaiting(activity)) {
    return (
      <span
        className={cn(
          'inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium',
          ON_ITS_WAY,
        )}
        data-activity="requested"
      >
        <Clock className="h-3 w-3 shrink-0" aria-hidden />
        Review requested
      </span>
    )
  }
  return null
}

/**
 * One change: whether the review lets it go, its name, the grades found and when —
 * and, when the review cannot vouch, the one line saying why. A blocked change needs
 * no sentence: its grades are the reason, and they are on the card already.
 */
function ChangeCard({
  item,
  repoName,
  sweep,
  activity,
  selected,
  onOpen,
}: {
  item: CheckedChange
  repoName: string | undefined
  sweep: MrSweepMergeRequest | undefined
  activity: ReviewActivity | undefined
  selected: boolean
  onOpen: (change: ReviewChange) => void
}) {
  const { change, check, bySeverity } = item
  const { line, mergeRequest: mr } = change
  const ago = line ? reviewedAgo(line.updated_at) : ''
  const why =
    check.status === 'out-of-date' || check.status === 'incomplete' || check.status === 'unavailable'
      ? check.detail
      : ''
  // What the automatic review is doing about this merge request, when it needs a
  // person or is waiting — "reviewed" is already the card's own state.
  const outcome = sweep ? describeOutcome(sweep) : null
  const showOutcome =
    outcome !== null && (outcome.tone === 'failed' || outcome.tone === 'needs-person' || outcome.tone === 'waiting')
  return (
    // A real button rather than a clickable div: the card is the page's primary
    // control and has to be reachable from the keyboard.
    <button
      type="button"
      onClick={() => onOpen(change)}
      aria-current={selected ? 'true' : undefined}
      className="block w-full rounded-xl text-left focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
    >
      <Card
        className={cn(
          'space-y-1.5 overflow-hidden px-4 py-3 transition-colors hover:bg-accent/50',
          selected && 'ring-2 ring-primary',
        )}
      >
        <div className="flex items-center justify-between gap-3">
          <div className="flex min-w-0 flex-wrap items-center gap-1.5">
            <StatusPill status={check.status} />
            <ActivityPill activity={activity} />
          </div>
          {mr && <span className="shrink-0 font-mono text-xs text-muted-foreground">!{mr.number}</span>}
        </div>
        <p className={cn('line-clamp-2 text-sm font-medium leading-snug', !mr && 'font-mono')}>
          {mr ? mr.title || change.branch : change.branch}
        </p>
        <ChangePeople change={change} />
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
          {Object.keys(bySeverity).length > 0 && <SeveritySummary counts={{ ...bySeverity }} />}
          {line && line.dismissed_count > 0 && <span>{line.dismissed_count} not an issue</span>}
          {/* Where the head comes from, as the forge writes it: `owner:branch` for a fork. */}
          {mr && <span className="min-w-0 truncate font-mono">{sourceLabel(mr)}</span>}
          {repoName && <span>{repoName}</span>}
          {ago && <span>reviewed {ago}</span>}
        </div>
        {why && <p className="line-clamp-2 text-xs text-muted-foreground">{why}</p>}
        {showOutcome && outcome && (
          <p className={cn('text-xs', OUTCOME_TONE_CLASS[outcome.tone])}>{outcome.text}</p>
        )}
      </Card>
    </button>
  )
}

/**
 * How much of the project this listing is, at the foot of the list.
 *
 * `null` renders as an em dash, never as a number. The listing and the count are
 * two reads on the server, so the count can fail beside a good listing, and a zero
 * here would claim the project has no branches while a reviewed one sits below.
 */
function QueueCount({ reviewed, total }: { reviewed: number; total: number | null }) {
  return (
    <p className="text-xs text-muted-foreground">
      <span className="tabular-nums">{reviewed}</span> of{' '}
      {total === null ? (
        <span title="The number of branches in this project could not be counted, so this is not a share. It is not zero — it is unknown.">
          —
        </span>
      ) : (
        <span className="tabular-nums">{total}</span>
      )}{' '}
      branches reviewed
    </p>
  )
}

/**
 * The empty list, which is a FACT and not a verdict: nothing has been looked at,
 * so nothing could have been found.
 */
function EmptyQueue({ total, canStart }: { total: number | null; canStart: boolean }) {
  return (
    <EmptyState
      icon={<FileSearch className="h-12 w-12" />}
      title="Nothing reviewed yet"
      description={
        <>
          <span>
            No branch has been reviewed yet
            {total !== null && total > 0 && (
              <>
                , and this project has <span className="tabular-nums">{total}</span>{' '}
                {total === 1 ? 'branch' : 'branches'}
              </>
            )}
            .
          </span>{' '}
          <span>An empty screen here says nobody has looked — not that the code is clean.</span>
          {canStart && (
            <>
              {' '}
              <span>Start with “Review a branch” above.</span>
            </>
          )}
        </>
      }
    />
  )
}

/**
 * The notice that matters most when it is true: every reviewed branch was reviewed
 * against no rules, so "covered" and "could not have found anything" are both true
 * at once. Said ONCE in the header rather than per card, because repeating a
 * warning is how it stops being read.
 *
 * Silent when even one branch had a rule — it is a statement about the project's
 * configuration, and it stops being true the moment one rule reaches a reviewer.
 */
function NoRulesNotice({ lines }: { lines: ReviewedLine[] }) {
  // A review that did not RECORD its rule reach, or whose rules could not be read
  // for some files, has not answered "did anyone have a rule" — it is left out of
  // the population rather than counted as evidence either way. Measured 2026-09-09
  // on a real run (0 / 3 / 1717): without the unit-level exclusion this notice
  // claimed "not one file on any branch" from three observations.
  const measured = lines.filter(
    (line) => line.coverage.rule_reach !== null && line.coverage.rule_reach.unknown === 0,
  )
  if (measured.length === 0) return null
  if (measured.some((line) => line.coverage.rule_reach!.with_rules > 0)) return null
  return (
    <Notice tone="caution">
      <span className="font-medium">Review has no rules to check against.</span>{' '}
      <span className="text-muted-foreground">
        Not one file on any reviewed branch had a rule that applies to it, so these reviews
        could not have found anything — even where every file reads as covered. Mark a
        convention for review to give the reviewer something to check.
      </span>
    </Notice>
  )
}
