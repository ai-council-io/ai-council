import { memo, useMemo } from 'react'
import { useParams } from 'react-router'
import { toast } from 'sonner'
import { GitBranch, RefreshCw } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { EmptyState } from '@/components/common/EmptyState'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { useProject } from '@/features/projects/api/use-project'
import { useBranches, useLastBranchSync, useSyncBranches } from '../api/use-branches'
import type {
  BranchItem,
  BranchOverlay,
  LastBranchSync,
} from '../api/use-branches'
import { groupByRepository } from '../lib/group-branches'
import {
  describePassFailure,
  passProblems,
  passProblemsLine,
  plural,
  rebuiltLine,
  repairLines,
  summariseSync,
} from '../lib/sync-summary'

const EMPTY: BranchItem[] = []

/** Who asked for a pass, said the way a reader would say it. */
const TRIGGER_LABEL: Record<string, string> = {
  sweep: 'Scheduled refresh',
  analysis: 'Refreshed after an analysis',
  manual: 'Refreshed by hand',
}

function relative(iso: string): string {
  const then = new Date(iso).getTime()
  if (Number.isNaN(then)) return ''
  const minutes = Math.round((Date.now() - then) / 60_000)
  if (minutes < 1) return 'just now'
  if (minutes < 60) return `${plural(minutes, 'minute', 'minutes')} ago`
  const hours = Math.round(minutes / 60)
  if (hours < 24) return `${plural(hours, 'hour', 'hours')} ago`
  return `${plural(Math.round(hours / 24), 'day', 'days')} ago`
}

/**
 * The last pass, in one line, without anybody pressing anything (audit AF-204).
 *
 * Says WHEN and WHO ASKED before it says what was rebuilt: a project refreshed
 * by hand ten minutes ago and one the schedule last touched on Tuesday are the
 * two answers this screen exists to tell apart, and a bare count tells neither.
 * What the pass held back travels with it for the same reason the button's own
 * summary carries it — five rebuilt out of ninety reads as "five branches lag".
 */
function lastSyncLine(last: LastBranchSync): string {
  if (!last.found) return ''
  const when = last.finished_at
    ? relative(last.finished_at)
    : 'still running'
  const parts: string[] = []
  const lastRebuilt = rebuiltLine(last.overlays_ordered ?? 0, last.overlays_rebuilt ?? 0)
  if (lastRebuilt) {
    parts.push(lastRebuilt)
  }
  if ((last.overlays_deferred ?? 0) > 0) {
    parts.push(`${last.overlays_deferred} queued for the next pass`)
  }
  if ((last.overlays_dormant ?? 0) > 0) {
    parts.push(`${last.overlays_dormant} left dormant`)
  }
  if ((last.overlays_inactive ?? 0) > 0) {
    parts.push(`${last.overlays_inactive} not queued: merged or never pushed`)
  }
  const label = TRIGGER_LABEL[last.trigger ?? ''] ?? 'Last refresh'
  // "nothing needed rebuilding" is a claim about a sweep that READ the repositories and
  // found them current. A project with no repositories had nothing read at all, and saying
  // the first about the second is the confusion this row exists to prevent (audit AF-255).
  if (last.nothing_to_sweep) {
    return `${label} ${when} · nothing to sweep: this project has no repositories`
  }
  const overlays = parts.length > 0 ? parts : ['nothing needed rebuilding']
  // What the pass repaired and left for later (ADR-167/168): only what happened. A pass that
  // did not measure them says nothing here; the admin journal is where "not measured" shows.
  const repairs = repairLines(last).map((repair) => repair.text)
  return `${label} ${when} · ${[...overlays, ...repairs].join(' · ')}`
}

/** How the branch's own graph lags, in the reader's terms rather than the model's. */
const OVERLAY_LAG: Record<string, { label: string; detail: (o: BranchOverlay) => string }> = {
  never_computed: {
    label: 'not analysed',
    detail: () =>
      'AI Council has not analysed this branch yet, so questions about it are answered ' +
      'from the base branch. It is refreshed automatically; ask about the branch to ' +
      'move it to the front of the queue.',
  },
  // The THIRD axis, and it outranks both commit axes in the producer: the two below
  // answer where the line stands, this one answers whether today's code would build
  // the same overlay from the same two commits. Wording follows graph-service's own
  // `_OVERLAY_LAG` (edge_versioning.py), which says this to a reader who asks a
  // question about the branch — one fact, one phrasing, two surfaces.
  recipe_changed: {
    label: 'behind analysis',
    detail: () =>
      'Analysed by an earlier version of the analysis itself, so this branch may be ' +
      'described in coordinates the rest of the graph no longer uses. Both commits ' +
      'still stand — it is rebuilt from scratch on the next sweep.',
  },
  branch_moved: {
    label: 'behind branch',
    detail: (o) =>
      `Analysed at ${o.computed_from.slice(0, 7)}, and the branch has moved since. ` +
      'Commits after that one are not reflected yet.',
  },
  base_moved: {
    label: 'behind base',
    detail: (o) =>
      `Measured against ${o.base_branch || 'the base'} at ` +
      `${o.base_computed_from.slice(0, 7) || 'an unrecorded commit'}, and the base has ` +
      'moved since. What this branch changes is stated against a base that no longer exists.',
  },
  both_moved: {
    label: 'behind both',
    detail: (o) =>
      `Analysed at ${o.computed_from.slice(0, 7)} against ` +
      `${o.base_branch || 'the base'} at ${o.base_computed_from.slice(0, 7) || 'an ' +
      'unrecorded commit'}; both have moved since.`,
  },
}

/**
 * For a reason this bundle has never heard of — and saying nothing is not an option.
 *
 * graph-service and ui are separate images, released together and restarted apart, so
 * the server can answer with a reason added after this bundle was built. Falling
 * through to `null` there renders a STALE overlay exactly like a current one, which is
 * how `recipe_changed` stayed invisible on every analysed branch. The raw reason is
 * carried into the text because whoever hits this needs the word to search for.
 */
const UNRECOGNISED_LAG = {
  label: 'stale',
  detail: (o: BranchOverlay) =>
    `This overlay is out of date, and AI Council gave a reason this page does not know ` +
    `how to explain ("${o.reason}") — AI Council is probably newer than this page. ` +
    `What it is NOT is current.`,
}

function OverlayBadge({
  overlay,
  status,
}: {
  // Not optional, and that is the producer's word rather than a preference:
  // `_overlay_view` (graph-service) returns a dict literal unconditionally, so the
  // key is always present and absence is modelled INSIDE it — `computed_from: ''`
  // with `reason: 'never_computed'`. A `| undefined` here was a second answer to the
  // same question, and it said the opposite: no overlay, no badge.
  overlay: BranchOverlay
  status: string
}) {
  // A current branch gets no badge, like an `active` status gets none: this
  // screen marks the surprising state, and marking every ordinary row is how a
  // badge stops being read at all.
  //
  // A branch that has left the repository is the same case in a different guise:
  // its overlay is torn down on purpose (ADR-061 §12) and will never be built
  // again, so "not analysed" there describes the design rather than a lag —
  // seen on the live screen, where every merged and deleted branch wore it.
  if (status !== 'active') return null
  if (overlay.stale !== 'true') return null
  // Stale is decided by the PRODUCER; this lookup only chooses the wording. An
  // unrecognised reason therefore changes what we say, never whether we speak.
  const lag = OVERLAY_LAG[overlay.reason] ?? UNRECOGNISED_LAG
  return (
    <Badge variant="outline" className="text-[10px] font-normal" title={lag.detail(overlay)}>
      {lag.label}
    </Badge>
  )
}

/** "3 mo" — how long ago, short enough to sit in a row without taking it over. */
function sinceLabel(iso: string): string {
  if (!iso) return ''
  const then = Date.parse(iso)
  if (Number.isNaN(then)) return ''
  const days = Math.floor((Date.now() - then) / 86_400_000)
  if (days < 1) return 'today'
  if (days < 31) return `${days}d`
  if (days < 365) return `${Math.floor(days / 30)}mo`
  return `${Math.floor(days / 365)}y`
}

function BaseBadges({ branch }: { branch: BranchItem }) {
  // The default branch is worth naming — it is the line everything is cut from.
  // The BASE of the graph is only worth naming when it is NOT the default:
  // that is the surprising state, and the one an admin cannot discover any
  // other way. Badging it in the ordinary case would train the eye to skip it.
  const baseElsewhere = branch.is_base && !branch.is_default
  return (
    <>
      {branch.is_default && (
        <Badge variant="secondary" className="text-[10px]">
          default
        </Badge>
      )}
      {baseElsewhere && (
        <Badge
          variant="destructive"
          className="text-[10px]"
          title={
            'The analysed graph describes THIS branch, not the default one. ' +
            'Everything measured against "the base" is measured against this.'
          }
        >
          analysed base
        </Badge>
      )}
    </>
  )
}

/**
 * A line that is the head of a merge request opened from a fork (ADR-181) — not a branch
 * anybody pushed here. Council keeps it under the forge's own ref so the merge request can be
 * reviewed, and its name (`pull/53258`) says where it came from only to someone who knows the
 * forge's refs; the badge says it to everyone.
 */
function MergeRequestBadge({ branch }: { branch: BranchItem }) {
  if (!(branch.merge_request > 0)) return null
  return (
    <Badge
      variant="outline"
      className="text-[10px] font-normal"
      title={
        `The head of merge request !${branch.merge_request}, opened from a fork. ` +
        'AI Council keeps it as a line of its own so the merge request can be reviewed; ' +
        'it is not a branch of this repository.'
      }
    >
      !{branch.merge_request} from a fork
    </Badge>
  )
}

function MergeUnprovenBadge({ branch }: { branch: BranchItem }) {
  if (!branch.merge_unproven) return null
  return (
    <Badge
      variant="outline"
      className="text-[10px] font-normal"
      title={
        'Its tip is already in the default branch, but AI Council never saw this branch carry a commit ' +
        'the default lacked, so it cannot tell a fast-forward merge from a branch with no work of ' +
        'its own yet. Its knowledge stays on this branch; if it belongs to the default, move it with ' +
        'update_knowledge(move_to_current_branch=True).'
      }
    >
      merge unproven
    </Badge>
  )
}

function StatusBadge({ status }: { status: string }) {
  // `active` is the normal case and gets no badge — marking every ordinary row
  // trains the eye to skip the badges that matter.
  if (status === 'merged') {
    return <Badge variant="secondary" className="text-[10px]">merged</Badge>
  }
  if (status === 'deleted') {
    return <Badge variant="outline" className="text-[10px]">gone from the repo</Badge>
  }
  return null
}

/**
 * Memoised, and the memo is load-bearing rather than a micro-optimisation.
 *
 * This screen renders EVERY branch — 707 on one project here, 2585 on
 * another — because a filtered list cannot be compared against the
 * repository, which is what the screen is for. Without the memo, opening one
 * row re-renders all of them: measured in Chrome, a single click froze the
 * renderer long enough that the browser's own screenshot API timed out at
 * 30 s. Unit tests never see it — the list in a test is one row.
 */
const BranchRow = memo(function BranchRow({
  branch,
  showOrigin,
}: {
  branch: BranchItem
  showOrigin: boolean
}) {
  const gone = branch.status === 'deleted'
  return (
    <li className="border-border">
    <div
      className={`flex items-center gap-3 py-1.5 pl-3 border-border ${
        // The one visual carrying ADR-061's central honesty: git has no field
        // recording where a branch was cut from, so a solid rule means the
        // parent was RECORDED (a workspace task was told it) and a dashed one
        // means it was guessed from where the histories join. A root has no
        // parent at all, so it gets neither — a solid rule there would assert a
        // recorded origin that does not exist.
        !showOrigin
          ? ''
          : branch.parent_inferred
            ? 'border-l border-dashed'
            : 'border-l-2'
      }`}
    >
      {/* The name and its badges wrap as one group: on a narrow screen the badges go under the
          name. Side by side in the row, the name was the one child allowed to shrink, so at
          390 px a branch with two badges kept its badges and lost its name. */}
      <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1 *:whitespace-nowrap">
        <span
          className={`max-w-full font-mono text-xs truncate ${gone ? 'text-muted-foreground line-through' : ''}`}
          title={branch.name}
        >
          {branch.name}
        </span>
        <StatusBadge status={branch.status} />
        <MergeRequestBadge branch={branch} />
        <MergeUnprovenBadge branch={branch} />
        <BaseBadges branch={branch} />
        <OverlayBadge overlay={branch.overlay} status={branch.status} />
      </span>
      <span className="ml-auto flex items-center gap-3 shrink-0">
        {showOrigin && (
          <span className="text-[10px] text-muted-foreground">
            {branch.parent_inferred ? 'guessed' : 'recorded'}
          </span>
        )}
        {/* Last commit, because it is what decides whether the automatic
            refresh will pick this branch up at all. A branch nobody has
            touched in a year is left alone until somebody asks about it. */}
        <span
          className="text-[10px] text-muted-foreground w-10 text-right"
          title={branch.tip_committed_at ? `Last commit ${branch.tip_committed_at}` : ''}
        >
          {sinceLabel(branch.tip_committed_at)}
        </span>
        <span className="font-mono text-[10px] text-muted-foreground w-16 text-right">
          {branch.tip_sha ? branch.tip_sha.slice(0, 7) : '—'}
        </span>
      </span>
    </div>
    </li>
  )
})

export function BranchesPage() {
  const { id: projectId } = useParams<{ id: string }>()
  const { data, isLoading } = useBranches(projectId)
  const { data: project } = useProject(projectId)
  const syncMutation = useSyncBranches(projectId)
  const lastSync = useLastBranchSync(projectId)

  const branches = data?.branches ?? EMPTY
  const repositories = useMemo(() => project?.repositories ?? [], [project])

  const repoGroups = useMemo(
    () => groupByRepository(branches, repositories.map((r) => r.id)),
    [branches, repositories],
  )

  const repoName = (repoId: string) =>
    repositories.find((r) => r.id === repoId)?.name || repoId

  const lastSyncProblems = passProblems(lastSync.data ?? {})

  const reread = () =>
    syncMutation.mutate(undefined, {
      onSuccess: (result) => {
        toast.success(summariseSync(result))
        // Refusals and failures are named, never rounded into the counters: a
        // refusal means the graph protected itself from an empty report, and a
        // silent one is what makes a wrong picture look right.
        const problems = passProblemsLine(result)
        if (problems) {
          toast.error(problems)
        }
      },
      // The cause, never a bare "could not": a pass that did not start and a pass this
      // page lost track of while it ran are opposite facts (`describePassFailure`).
      onError: (error) => toast.error(describePassFailure(error)),
    })

  const rereadButton = (
    <Button
      variant="outline"
      size="sm"
      onClick={reread}
      disabled={syncMutation.isPending || !projectId}
      className="gap-1"
    >
      <RefreshCw className={`h-3.5 w-3.5 ${syncMutation.isPending ? 'animate-spin' : ''}`} />
      Re-read branches
    </Button>
  )

  if (isLoading) {
    return (
      <div className="flex h-64 items-center justify-center">
        <LoadingSpinner />
      </div>
    )
  }

  return (
    <div className="flex h-full flex-col overflow-hidden">
      <div className="shrink-0 space-y-2 px-6 pt-6 pb-4">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <GitBranch className="h-5 w-5" />
            <h1 className="text-2xl font-bold">Branches</h1>
          </div>
          {rereadButton}
        </div>
        <p className="text-sm text-muted-foreground">
          What AI Council knows about this project&apos;s branches, grouped by the branch
          each was cut from. Branches that have left the repository stay listed, so a
          picture that has drifted is visible rather than merely absent.
        </p>
        {branches.length > 0 && (
          <p className="text-sm text-muted-foreground">
            {plural(branches.length, 'branch', 'branches')} ·{' '}
            {plural(repoGroups.length, 'repository', 'repositories')}
          </p>
        )}
        {/*
          Rendered whether or not a pass has ever run. "Never" is a fact about
          this project, and leaving the line out would let a project that has
          never been swept look exactly like one swept a minute ago.
        */}
        {lastSync.data && (
          <p className="text-sm text-muted-foreground">
            {lastSync.data.found
              ? lastSyncLine(lastSync.data)
              : 'No automatic refresh recorded yet for this project.'}
            {lastSyncProblems.length > 0 && (
              <span className="text-destructive">
                {' '}· {plural(lastSyncProblems.length, 'problem', 'problems')}
              </span>
            )}
          </p>
        )}
        {/*
          The sentences themselves, not only their count: which repository, which forge, and
          git's own words are what a person acts on, and this is the page they are on. Counted
          and listed by the one rule the button's toast uses — refusals and errors together.
        */}
        {lastSyncProblems.length > 0 && (
          <ul
            aria-label="Problems of the last refresh"
            className="list-disc space-y-1 pl-5 text-sm text-destructive"
          >
            {lastSyncProblems.map((problem, i) => (
              <li key={i} className="whitespace-pre-line break-words">
                {problem}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto px-6 pb-6">
        {branches.length === 0 ? (
          <div className="flex flex-col items-center gap-4">
            <EmptyState
              icon={<GitBranch className="h-10 w-10" />}
              title="No branches recorded yet"
              // Says which of the two it might be instead of asserting the one
              // it cannot know. An empty answer is not the same claim as "there
              // is nothing here".
              description="AI Council has not read this project's repositories yet, or the last read found none. Re-read to find out which."
            />
            {rereadButton}
          </div>
        ) : (
          // The page stays full-width like every other screen here, but a row
          // is a name on the left and a short SHA on the right: across a 2200px
          // monitor those two stop reading as one row. The list keeps a measure;
          // the header does not, so it lines up with the rest of the app.
          <div className="max-w-3xl space-y-6">
            {repoGroups.map((repo) => (
              <section key={repo.repoId} className="space-y-3">
                {repoGroups.length > 1 && (
                  <h2 className="text-sm font-semibold">
                    {repoName(repo.repoId)}{' '}
                    <span className="font-normal text-muted-foreground">
                      · {plural(repo.total, 'branch', 'branches')}
                    </span>
                  </h2>
                )}
                {repo.groups.map((group) => (
                  <div key={group.parent || '__roots__'} className="space-y-1">
                    <h3 className="flex items-center gap-2 text-xs text-muted-foreground">
                      {group.parent ? (
                        <>
                          <span>cut from</span>
                          <span className="font-mono text-foreground">{group.parent}</span>
                        </>
                      ) : (
                        // Not "no parent": a root is the trunk, not a branch
                        // missing information.
                        <span>trunk — nothing to descend from</span>
                      )}
                      <span>· {plural(group.branches.length, 'branch', 'branches')}</span>
                    </h3>
                    <ul className="space-y-0.5">
                      {group.branches.map((branch) => (
                        <BranchRow
                          key={`${branch.repo_id}/${branch.name}`}
                          branch={branch}
                          showOrigin={!!group.parent}
                        />
                      ))}
                    </ul>
                  </div>
                ))}
              </section>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
