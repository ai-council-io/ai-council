import axios from 'axios'
import type { ReactNode } from 'react'
import { Clock, Play, RefreshCw, RotateCcw } from 'lucide-react'
import { Link } from 'react-router'
import { Button } from '@/components/ui/button'
import { GrantName } from '@/components/common/PermissionNote'
import { grantLabel } from '@/features/admin/roles/catalog'
import { usePermissions } from '@/features/auth/hooks/use-permissions'
import { useLastBranchSync } from '@/features/branches/api/use-branches'
import {
  describePassFailure,
  passProblemsLine,
  summariseSync,
} from '@/features/branches/lib/sync-summary'
import { useCanOnProject } from '@/features/projects/lib/use-can-manage-project'
import { serverDetail } from '@/lib/api-errors'
import { formatRelativeTime } from '@/lib/format-date'
import { cn } from '@/lib/utils'
import type { Project } from '@/types/api'
import {
  REFUSAL_REMEDY,
  RUN_COMPLETED,
  RUN_FAILED,
  RUN_RUNNING,
  RUN_UNDETERMINED,
  RUN_UNKNOWN,
  useLineRun,
  type LineAddress,
  type LineRun,
  type PassRemedy,
} from '../api/use-review-run'
import type { ReviewActivity } from '../api/use-review-state'
import { REQUEST_SHOWN, requestWaiting } from '../lib/review-request'

/**
 * The control that starts a review of one line, and says where that run stands.
 *
 * ## Nothing here invents a look
 *
 * This screen was rejected twice for speaking a vocabulary the rest of the app
 * does not — so the control borrows: the app's `Button`, `text-sm` prose,
 * `text-xs` meta, `font-mono text-xs` for the run id. There is no bespoke CSS and
 * no colour of its own.
 *
 * `severityAccent` is deliberately NOT borrowed. That ramp means "how bad is this
 * finding"; a run's state is not a finding, and colouring FAILED with the same red
 * a `critical` finding gets would say, in colour, something the data does not say.
 *
 * ## The five states differ in WORDS, and three differ in what you can do
 *
 *     RUNNING       the run is alive          nothing to do but wait
 *     COMPLETED     the answer is on screen   the panel above has already re-read
 *     FAILED        it stopped, and why       start another — the cause is shown
 *     UNDETERMINED  it stopped waiting, and   start another; the work may still
 *                   nobody proved a failure   be finishing where this cannot see
 *     UNKNOWN       no record of this run     start another, knowing it may be a
 *                                             SECOND run, not a retry
 *
 * `UNKNOWN` and `FAILED` must never read alike. FAILED is a run that ran and
 * stopped; UNKNOWN is the service having no record — which happens when the run
 * fell out of the registry that holds it, and says nothing about whether work is
 * still going on somewhere. Offering "try again" in identical words on both would
 * invite paying for a model pass that may already be in flight, so UNKNOWN says
 * what a second press would actually be.
 *
 * `UNDETERMINED` and `FAILED` must never read alike for the same reason, one
 * layer in: both stop the run and print `failure_reason`, and only FAILED is a
 * claim about the work. Measured 2026-09-09 — a run reported FAILED with the
 * reason "outlived its 1383s ceiling ... may still be working" while the
 * workflow it named went on to complete successfully.
 *
 * ## A state this build has never heard of is NAMED
 *
 * The wire carries the enum's name, so a state added to the service reaches this
 * page whether or not anyone opened this file. The branch list therefore ends in
 * a sentence rather than in `null`: an unrendered state made the status line
 * vanish and the button re-enable itself, saying neither what happened nor what
 * to do. A gate derives these constants from the proto, and the gate cannot help
 * a browser talking to a service newer than itself.
 *
 * ## What this control does NOT do
 *
 * It does not show findings. A finished run changes the stored state the panel
 * around it already renders, and duplicating that here would give the reader two
 * places to look and one of them stale.
 */
export function RunReviewControl({
  projectId,
  project,
  repoId,
  branch,
  again = false,
  lead,
  autoRemedy = false,
  mergeRequest,
  activity,
}: {
  projectId: string
  /** Undefined while the project has not answered: nothing is claimed about grants then. */
  project: Pick<Project, 'id' | 'owner_id'> | undefined
  repoId: string
  branch: string
  /**
   * The branch already has a review. The button then reads "Review again" and steps
   * back to an outline, because the next step is whatever `lead` offers; on a branch
   * nobody reviewed, reviewing IS the next step and the button is the primary one.
   */
  again?: boolean
  /** The action that comes before this one in the row — publishing to the merge request. */
  lead?: ReactNode
  /**
   * A refusal a branch pass repairs is repaired by the press itself (`useLineRun`). For a
   * screen whose line was named by the forge or by Council, never by hand: there the refusal
   * can only mean Council has not caught up. Only for a member who may run the pass.
   */
  autoRemedy?: boolean
  /**
   * The merge request whose own head this line is (`pull/<n>`, `merge-requests/<n>` —
   * ADR-181), so what the pass does is said about it rather than about "branches pushed".
   * Undefined for a branch, including the source branch of a merge request.
   */
  mergeRequest?: number
  /**
   * What the server says is going on with this line (ADR-184): the run going for it, and a
   * person's request waiting for its analysis. `null` or undefined when it does not say.
   */
  activity?: ReviewActivity | null
}) {
  const canOnProject = useCanOnProject()
  const mayRun = project !== undefined && canOnProject(project, 'review', 'run')
  const mayAnalyse = project === undefined ? undefined : canOnProject(project, 'graph', 'edit')
  const run = useLineRun(projectId, {
    autoRemedy: autoRemedy && mayAnalyse === true,
    going: activity?.run_id ?? '',
    // The run a person's request started — read so the panel says how it ended (ADR-184).
    started:
      activity?.request && REQUEST_SHOWN[activity.request.state] === 'started'
        ? activity.request.run_id
        : '',
  })
  // A request waiting for the line's analysis IS the review asked for, whoever asked: the line
  // has one, and the automatic review starts it by itself (ADR-184). A second press would only
  // ask again, so the button names the request instead of offering it; "Analyse now" in the note
  // below stays the way to hurry it. Closed or unreadable requests hold nothing.
  const requested = !run.busy && requestWaiting(activity)

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        {lead}
        <Button
          size="sm"
          variant={again ? 'outline' : 'default'}
          disabled={run.busy || requested || !mayRun}
          onClick={() => run.start({ repoId, branch })}
          // The run's id is for someone reading the service, not for the reader of
          // this page: kept where it can be found, not printed beside the verdict.
          title={run.runId ? `Run ${run.runId}` : undefined}
        >
          {requested ? (
            <Clock className="mr-1.5 h-3.5 w-3.5" />
          ) : again ? (
            <RotateCcw className="mr-1.5 h-3.5 w-3.5" />
          ) : (
            <Play className="mr-1.5 h-3.5 w-3.5" />
          )}
          {run.busy
            ? 'Reviewing…'
            : requested
              ? 'Review requested'
              : again
                ? 'Review again'
                : 'Review'}
        </Button>
      </div>

      {project !== undefined && !mayRun && <MayNotRun />}

      <LineRunStatus run={run} mayAnalyse={mayAnalyse} mergeRequest={mergeRequest} />

      {/* Until this page presses anything, the server's word on the line is the only news:
          a reload or a visit to another change must not lose a review on its way (ADR-184). */}
      {!run.pressed && activity && (
        <RequestNote
          activity={activity}
          line={{ repoId, branch }}
          run={run}
          mayAnalyse={mayAnalyse}
          mergeRequest={mergeRequest}
        />
      )}
    </div>
  )
}

/**
 * A person's request for this line's review, as the server keeps it (ADR-184).
 *
 * The request is a press of Review that could not start a run yet. It no longer depends on the
 * page that pressed: the automatic review asks for it again every few minutes and the review
 * starts by itself once the analysis lands. So the note says exactly that — the reader may
 * leave — and offers the pass for whoever does not want to wait for the schedule. A request
 * that closed without a run says why, in review-service's own words.
 *
 * Who asked is said only when it was the viewer: the request carries a user id, and a name
 * this page would have to look up is not worth a second read.
 */
function RequestNote({
  activity,
  line,
  run,
  mayAnalyse,
  mergeRequest,
}: {
  activity: ReviewActivity
  line: LineAddress
  run: LineRun
  mayAnalyse: boolean | undefined
  mergeRequest?: number
}) {
  const { userId } = usePermissions()
  if (activity.request_unreadable_reason) {
    return (
      <p className="text-xs text-muted-foreground">
        Whether a review was requested here could not be read — {activity.request_unreadable_reason}
      </p>
    )
  }
  const request = activity.request
  if (!request) return null
  // "by you 4 minutes ago" — who only when it was the viewer, when only when it was recorded.
  const byWhomWhen =
    (request.requested_by && request.requested_by === userId ? ' by you' : '') +
    (request.requested_at ? ` ${formatRelativeTime(request.requested_at)}` : '')

  switch (REQUEST_SHOWN[request.state]) {
    case 'waiting':
      return (
        <div className="space-y-2">
          <p className="text-sm text-muted-foreground">
            Review requested{byWhomWhen}. AI Council analyses{' '}
            {mergeRequest ? `!${mergeRequest}` : 'this branch'} first, then the review starts by
            itself — you can leave this page.
          </p>
          {request.last_reason && (
            <p className="text-xs text-muted-foreground">Last answer: {request.last_reason}</p>
          )}
          {mayAnalyse === true && (
            <Button
              size="sm"
              variant="outline"
              disabled={run.busy}
              onClick={() => run.analyseThenReview(line)}
            >
              <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
              Analyse now
            </Button>
          )}
        </div>
      )
    case 'declined':
      return (
        <p className="text-sm text-destructive">
          The review requested{byWhomWhen} did not start:{' '}
          {request.last_reason || 'AI Council recorded no reason.'}
        </p>
      )
    case 'lapsed':
      return (
        <p className="text-sm text-muted-foreground">
          The review requested{byWhomWhen} did not start within a day
          {request.last_reason ? ` — the last answer was: ${request.last_reason}` : '.'}
        </p>
      )
    // `started`: the run it started, or that run's review, already speaks above.
    default:
      return null
  }
}

/**
 * Where a member without the grant would have pressed: which grant starts a
 * review, in the role matrix's own words (ADR-120). Not a button that answers 403.
 */
export function MayNotRun() {
  return (
    <p className="text-xs text-muted-foreground">
      Starting a review needs <GrantName>{grantLabel('project_feature', 'review', 'run')}</GrantName>.
    </p>
  )
}

/**
 * The button a refusal offers, named by what it fixes; both run the branch pass.
 *
 * `underway` is what the pass is doing FOR THIS LINE, and the two differ in one claim:
 * a LINE_NOT_ANALYSED refusal ordered the branch's overlay, so the pass builds it first;
 * a branch the graph has never seen was ordered by nobody — the pass only learns it
 * exists, and a misspelt name it never finds.
 */
const REMEDY_LABEL: Record<
  PassRemedy,
  { idle: string; pending: string; needs: string; underway: string }
> = {
  analyse: {
    idle: 'Analyse and review',
    pending: 'Analysing…',
    needs: 'Analysing this branch from here needs',
    underway:
      "Reading this project's repositories and building the overlay of the branches they " +
      'changed, this one first',
  },
  reread: {
    idle: 'Re-read branches and review',
    pending: 'Reading branches…',
    needs: 'Re-reading the branches from here needs',
    underway:
      "Reading this project's repositories to learn the branches pushed since the last pass, " +
      'and building the overlays of those that changed',
  },
}

/**
 * What the pass does for a merge request's own line (ADR-181), which nobody pushed and whose
 * overlay no pass builds unless it was ordered. Either refusal ordered it — LINE_NOT_ANALYSED
 * on the line, LINE_UNKNOWN before the line exists — so the pass reads it and builds it first.
 * When graph-service could not take the order, the pass still brings the line in and the review
 * asked again orders it, so the sentence holds for the press, if not for its first pass.
 */
function underwayFor(remedy: PassRemedy, mergeRequest: number | undefined): string {
  if (!mergeRequest) return REMEDY_LABEL[remedy].underway
  return remedy === 'reread'
    ? `Reading merge request !${mergeRequest} from the forge and analysing it`
    : `Analysing merge request !${mergeRequest}, which the branch pass builds first`
}

/**
 * Everything a page shows about one line's review after a press: where the run
 * stands, what can be done about a refusal, and what the branch pass did when
 * one was run to make the line reviewable (ADR-146).
 *
 * The refusal is the SERVICE's sentence and stays on screen while its remedy
 * runs: the reader keeps the reason beside the action taken on it. It is red only
 * where it stopped the press — while a pass repairs it, it is a step on the way,
 * and red there would announce a failure nobody has had. The remedy comes from
 * `REFUSAL_REMEDY` and nowhere else — a second decision here about the same value
 * is how the two would drift.
 *
 * While a pass the press started by itself runs (`run.remedying`), no remedy button
 * is drawn: the Review button already says the press is working, and a second
 * button would ask the reader for a press the page is making on their behalf.
 */
export function LineRunStatus({
  run,
  mayAnalyse,
  completed,
  mergeRequest,
}: {
  run: LineRun
  /** `graph · edit`, which the branch pass needs. Undefined while unknown. */
  mayAnalyse: boolean | undefined
  /** Replaces the default "finished" sentence, which points at a panel only the line view has. */
  completed?: ReactNode
  /** The merge request whose own head the line is, when it is one (ADR-181). */
  mergeRequest?: number
}) {
  const remedy = run.refusal ? (REFUSAL_REMEDY[run.notStarted] ?? null) : null
  const passRemedy = remedy && remedy !== 'choose-reviewer' ? remedy : null
  const labels = passRemedy ? REMEDY_LABEL[passRemedy] : null
  return (
    <>
      <RunStatus
        state={run.state}
        refusal={run.refusal}
        refusalInHand={labels !== null && run.pass.pending}
        failureReason={run.failureReason}
        transportError={run.transportError}
        pollFailed={run.pollFailed}
        elapsed={run.elapsed}
        calls={run.calls}
        completed={completed}
      />
      {labels && !run.pass.pending && run.pass.error == null && !run.pass.result && (
        <LastPassProblems projectId={run.projectId} />
      )}
      {remedy === 'choose-reviewer' && (
        <Button asChild size="sm" variant="outline">
          <Link to={`/projects/${run.projectId}/settings/code-review`}>Choose the reviewer</Link>
        </Button>
      )}
      {labels && mayAnalyse === true && !run.remedying && (
        <Button
          size="sm"
          variant="outline"
          disabled={run.busy}
          onClick={() => run.analyseThenReview()}
        >
          <RefreshCw className={cn('mr-1.5 h-3.5 w-3.5', run.pass.pending && 'animate-spin')} />
          {run.pass.pending ? labels.pending : labels.idle}
        </Button>
      )}
      {labels && mayAnalyse === false && (
        <p className="text-xs text-muted-foreground">
          {labels.needs}{' '}
          <GrantName>{grantLabel('project_feature', 'graph', 'edit')}</GrantName>.
        </p>
      )}
      <PassOutcome
        pass={run.pass}
        underway={passRemedy ? underwayFor(passRemedy, mergeRequest) : undefined}
      />
    </>
  )
}

/**
 * What the LAST branch pass of this project reported as wrong, beside a refusal whose remedy
 * is another pass (ADR-168) — before anything is pressed.
 *
 * The refusal says what the line lacks; this says why the passes have not supplied it. On
 * 2026-09-25 a branch pushed two days earlier was refused as unknown while every hourly pass
 * had died before writing a branch, and "Re-read branches and review" read as the cure for a
 * pass that was the cause. Silent when the last pass reported nothing, and once this page runs
 * a pass of its own, whose outcome `PassOutcome` then says.
 */
function LastPassProblems({ projectId }: { projectId: string }) {
  const { data: last } = useLastBranchSync(projectId)
  if (!last?.found) return null
  const problems = passProblemsLine(last)
  if (!problems) return null
  const when = last.finished_at ? ` (${formatRelativeTime(last.finished_at)})` : ''
  return (
    <p className="text-xs text-destructive">
      The last branch pass{when} reported {problems.replace(/\.+$/, '')}.
    </p>
  )
}

/**
 * What the branch pass did, in the sentence the Branches page uses for the same
 * pass — and what it could not do, named rather than folded into its counters.
 */
function PassOutcome({ pass, underway }: { pass: LineRun['pass']; underway?: string }) {
  if (pass.pending) {
    return (
      <p className="text-xs text-muted-foreground">
        {underway ?? "Reading this project's repositories"}
        {pass.elapsed ? ` — ${pass.elapsed} so far` : ''}. The review is asked for again when
        the pass finishes.
      </p>
    )
  }
  if (pass.error != null) {
    return (
      <p className="text-sm text-destructive">
        {describePassFailure(pass.error)} The review was not asked for again.
      </p>
    )
  }
  if (!pass.result) return null
  const problems = passProblemsLine(pass.result)
  return (
    <>
      <p className="text-xs text-muted-foreground">
        Branch pass: {summariseSync(pass.result)}
        {pass.result.still_running &&
          ' The review was not asked for again, because the pass has not finished.'}
      </p>
      {problems && <p className="text-xs text-destructive">{problems}</p>}
    </>
  )
}

/**
 * The press did not produce a run, and the review service never answered.
 *
 * Two different facts, and they must not share a sentence. A request that never
 * reached Council changed nothing and nobody said why. A request Council ANSWERED
 * with an error — a missing grant, a service it could not reach — carries its
 * reason in the body, and "did not reach Council" over that would send the reader
 * to check their network about a permission.
 */
function DispatchFailed({ error }: { error: unknown }) {
  const detail = serverDetail(error)
  if (detail) {
    return (
      <p className="text-sm text-destructive">
        AI Council did not start a review: {detail}
      </p>
    )
  }
  const status = axios.isAxiosError(error) ? error.response?.status : undefined
  if (status !== undefined) {
    return (
      <p className="text-sm text-destructive">
        AI Council answered {status} and did not start a review. It gave no reason.
      </p>
    )
  }
  return (
    <p className="text-sm text-destructive">
      The request to start a review did not reach AI Council, so no run was
      started. Nothing has changed on this line.
    </p>
  )
}

/**
 * One line saying where the run stands, in the voice this screen already uses:
 * every absence names WHICH absence it is.
 */
function RunStatus({
  state,
  refusal,
  refusalInHand = false,
  failureReason,
  transportError,
  pollFailed,
  elapsed,
  calls,
  completed,
}: {
  state: string
  refusal: string
  /** A branch pass is repairing the refusal right now, so it is not where the press stopped. */
  refusalInHand?: boolean
  failureReason: string
  transportError: unknown
  pollFailed: boolean
  elapsed: string
  /** Model calls answered and planned so far (ADR-169); both 0 until anything is planned. */
  calls: { done: number; total: number }
  completed?: ReactNode
}) {
  if (transportError != null) {
    return <DispatchFailed error={transportError} />
  }

  // The service answered and declined. It said why, and its sentence is what
  // the reader needs — a wording of our own here would throw that away.
  if (refusal) {
    return (
      <p className={cn('text-sm', refusalInHand ? 'text-muted-foreground' : 'text-destructive')}>
        {refusal}
      </p>
    )
  }

  // The read stopped answering. A run that WAS going is not thereby finished,
  // stopped, or lost — this page simply cannot tell any more, and saying
  // "Reviewing…" over that would report a fact nobody has.
  if (pollFailed) {
    return (
      <p className="text-sm text-destructive">
        The run could not be read, so this page cannot say where it stands. The
        review may still be going; reload to ask again.
      </p>
    )
  }

  if (state === RUN_RUNNING) {
    // The COUNT of calls answered, beside the time: a run of hours reads the same as a
    // stuck one by its clock alone (ADR-169). Nothing planned yet is "preparing" — never
    // "0 of 0", which would read as a run with nothing to do.
    const progress =
      calls.total > 0 ? `${calls.done} of ${calls.total} model calls answered` : 'preparing'
    return (
      <p className="text-sm text-muted-foreground">
        Reviewing — {progress}
        {elapsed ? `, running for ${elapsed}` : ''}. A run reads the change, groups it, and
        asks the model about each group, so this takes minutes rather than seconds.
      </p>
    )
  }

  if (state === RUN_COMPLETED) {
    return (
      completed ?? (
        <p className="text-sm text-muted-foreground">
          Review finished. What it found is shown here — an empty findings list
          means the rules that applied found nothing, not that nothing was looked
          at.
        </p>
      )
    )
  }

  if (state === RUN_FAILED) {
    return (
      <p className="text-sm text-destructive">
        {failureReason ||
          'The review stopped before it finished, and recorded no cause.'}
      </p>
    )
  }

  if (state === RUN_UNDETERMINED) {
    // TWO paragraphs, never one joined with `{' '}`. The first is the SERVICE's
    // own sentence, the second is this page speaking about it, and a reader who
    // cannot tell them apart cannot tell what was observed from what is being
    // inferred. Measured in the browser 2026-09-10, joined:
    //   "...without a terminal state Nothing proved the review failed — ..."
    // — one <p>, no stop between the two voices. `ReviewRunRead.failure_reason`
    // already says the screen must not wrap the two claims in one sentence;
    // this is that rule at the render.
    //
    // No substring assertion can see the difference. The gate that can asks the
    // element carrying the service's words whether it also carries ours.
    return (
      <>
        <p className="text-sm text-muted-foreground">
          {failureReason ||
            'The review stopped waiting, and recorded nothing about why.'}
        </p>
        <p className="text-sm text-muted-foreground">
          Nothing proved the review failed — it stopped waiting for an answer,
          and the work may still be finishing where this page cannot see it.
          Starting another review reuses this run's id, so work already in
          flight is not paid for twice.
        </p>
      </>
    )
  }

  if (state === RUN_UNKNOWN) {
    return (
      <p className="text-sm text-destructive">
        AI Council has no record of this run. That is not the same as a failure: the
        work may still be going on where this page cannot see it. Starting
        another review would be a second run, not a retry.
      </p>
    )
  }

  // Not `null`. A state this build does not know still has to say so: an empty
  // status line reads as "nothing happened", and the reader has no way to find
  // out otherwise.
  if (state) {
    return (
      <p className="text-sm text-muted-foreground">
        The run answered with a state this page does not know (
        <span className="font-mono text-xs">{state}</span>). That usually means
        the service is newer than this page; reload, and if it persists the run
        can be read through the service itself.
      </p>
    )
  }

  return null
}
