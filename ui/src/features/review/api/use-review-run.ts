import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { apiClient } from '@/lib/api-client'
import { useSyncBranches } from '@/features/branches/api/use-branches'

/**
 * Starting a review of a line, and reading back the run it started.
 *
 * ## Why this is two calls and not one
 *
 * A run may call a model once per group, so a request that waited for the answer
 * would be only as long as the SHORTEST cap on the road — and there were three of
 * that shape, each owned by somebody else. `POST .../review-branch` therefore
 * DISPATCHES: it hands back a run id and returns. The answer is collected from
 * `GET .../review-runs/{run_id}`, which is cheap enough to ask repeatedly.
 *
 * ## Why the browser sends no diff, and no model
 *
 * The neighbouring `review-run` route takes `files` and `hunks` because its
 * callers measured a diff. A browser has neither a clone nor a diff, so this road
 * takes an ADDRESS and the service measures the change where the clone is. A page
 * that guessed at the diff would send PART of a change and have the run stored as
 * a review of the whole line — a clean verdict over code nobody looked at.
 *
 * Who reviews is the project's setting (ADR-165, Settings > Code review), read by
 * review-service at the start of every run; the gateway refuses a body naming a
 * model, so the page cannot believe it chose one.
 *
 * ## The four states are the whole point of polling
 *
 * `RUNNING`, `COMPLETED`, `FAILED`, `UNKNOWN` — transcribed from
 * `api_gateway/routes/review.py::_run_state`, which publishes the enum's NAME
 * rather than an ordinal precisely so this distinction survives the wire. The
 * expensive confusion is UNKNOWN against RUNNING: a reader that takes the first
 * for the second waits forever, and one that takes the second for the first pays
 * for the whole review again.
 */

/** What a dispatch hands back. */
export interface ReviewRunHandle {
  /**
   * EMPTY when no run was started, and that is the field to branch on. A handle
   * carrying both a reason and an id would send the caller to poll a run that
   * does not exist, where it would read UNKNOWN and conclude it had lost one.
   */
  run_id: string
  state: string
  /** Non-empty exactly when the service refused to start. */
  unavailable_reason: string
  /**
   * The same refusal as a VALUE — `ReviewNotStarted`'s name, or empty when a run
   * was started (ADR-146). The sentence above is for the person; this is what
   * the page branches on to decide what it can offer (`REFUSAL_REMEDY`).
   */
  not_started: string
}

/** Where a dispatched run stands right now. */
export interface ReviewRunRead {
  state: string
  run_id: string
  /**
   * What stopped the run, in the service's own words.
   *
   * Non-empty on FAILED and on UNDETERMINED, and the two are NOT the same
   * claim: FAILED means something doing the work said no, UNDETERMINED means
   * this text is a report about giving up and nobody proved a failure. The
   * screen must not wrap them in the same sentence.
   */
  failure_reason: string
  /**
   * How far the run has got, in model calls (ADR-169): answered and planned so far — the
   * reviewer's calls, then the second pass's asks. Both 0 until anything is planned, which
   * is "preparing". Absent from a gateway older than the fields, and read as 0.
   */
  calls_done?: number
  calls_total?: number
}

/**
 * The states the wire can carry, by NAME.
 *
 * The gateway publishes the enum's name rather than its ordinal, so these are
 * the actual strings — and they are a MIRROR of
 * `proto/ai_council/review/v1/review.proto::ReviewRunState`, not a second
 * definition. A hand-kept list is exactly the registry this project forbids, so
 * `tests/unit/test_contracts/test_every_run_state_reaches_the_screen.py` DERIVES
 * this set from the proto and fails when the two disagree — and the renderer
 * still names a state it does not know rather than drawing nothing, because a
 * gate cannot stop a service older or newer than this build from answering.
 */
export const RUN_RUNNING = 'RUNNING'
export const RUN_COMPLETED = 'COMPLETED'
export const RUN_FAILED = 'FAILED'
export const RUN_UNKNOWN = 'UNKNOWN'
export const RUN_UNDETERMINED = 'UNDETERMINED'

/**
 * What the page can do about a refusal, beyond showing the service's sentence.
 *
 * The first two are the same request — the project's branch pass
 * (`POST /branches/sync`), then the same review asked for again — and they are
 * named apart because they fix different things, and a button says what it does.
 * The third is a PLACE, not a request: the project chose a reviewer nobody offers
 * any more, and only a person choosing another repairs it (ADR-165).
 *
 *     analyse   the branch is known and nobody analysed it. The refusal already
 *               ORDERED its analysis for the next scheduled pass; this runs the
 *               pass now, and the order puts this branch first in it.
 *     reread    the graph has never seen the branch. Re-reading the repositories
 *               is how it learns a branch pushed since the last pass. A misspelt
 *               name stays unknown, and the review says so again — honestly.
 *     choose-reviewer  the stored model or language is not offered; the link
 *               opens Settings > Code review.
 */
export type RefusalRemedy = 'analyse' | 'reread' | 'choose-reviewer'

/** The remedies that run the branch pass — every one but the place. */
export type PassRemedy = Exclude<RefusalRemedy, 'choose-reviewer'>

/**
 * One decision per refusal the wire can carry, keyed by `ReviewNotStarted`'s
 * NAME — a mirror of `proto/ai_council/review/v1/review.proto`, not a second
 * definition. `null` means the service's sentence is the whole answer: nothing on
 * this page repairs it.
 *
 * Every member has an entry, including the ones that get nothing, because a
 * missing key is not a broken screen — it is a decision nobody made.
 * `tests/unit/test_contracts/test_every_refusal_value_reaches_the_screen.py`
 * derives the members from the proto and fails until each one is decided.
 *
 * A value this build has never heard of reads `undefined` here and is treated
 * like `null`: the sentence still arrives, and it names who repairs it.
 */
export const REFUSAL_REMEDY: Readonly<Record<string, RefusalRemedy | null>> = {
  // This installation cannot review at all. An administrator's to fix.
  NOT_WIRED: null,
  // Not read from the repository yet — not in the graph, or in it only by name. A branch
  // pass reads it; where the graph held the name, the same pass builds it too.
  LINE_UNKNOWN: 'reread',
  // Ours, and transient: pressing Review again is the whole remedy.
  GRAPH_UNREADABLE: null,
  LINE_NOT_ANALYSED: 'analyse',
  // Nothing to repair: the base is what the other lines are reviewed against.
  LINE_IS_BASE: null,
  // Merged, deleted, or without commits. No pass analyses it, so a button that ran
  // one would only be refused again; the sentence says what, if anything, helps.
  LINE_NOT_LIVE: null,
  // Ours, and transient like the graph: pressing Review again is the remedy.
  SETTINGS_UNREADABLE: null,
  // The project chose a reviewer nobody offers any more (ADR-165).
  SETTINGS_UNUSABLE: 'choose-reviewer',
}

/**
 * How often to ask. Two seconds is short enough that a fast refusal surfaces
 * while the person is still looking, and long enough that a run measured in
 * minutes does not cost hundreds of requests.
 */
const POLL_MS = 2000

/**
 * The cache key of one run's reads, in ONE place.
 *
 * Both hooks name it — the poll reads under it, the dispatch drops it — and two
 * spellings of one key would drift in silence: the dispatch would clear nothing
 * and the poll would keep serving the previous run's verdict, which is exactly
 * the defect measured on 2026-09-09.
 */
function reviewRunKey(projectId: string, runId: string) {
  return ['review-run', projectId, runId] as const
}

/**
 * A branch name, encoded for a path that captures MANY segments.
 *
 * `git check-ref-format --branch` accepts `fix#42`, and in a URL a hash is a
 * FRAGMENT: the unencoded form sends `/branches/fix` and leaves `42` in the
 * browser, so the server answers about a different branch with nothing anywhere
 * saying the address was mangled on the way out. `%` is the same trap read back
 * — `a%20b` arrives as `a b`.
 *
 * Encoding the whole string is the opposite mistake: the route is
 * `{branch:path}` on purpose, so `feat/deep/name` must keep its slashes or it
 * becomes one segment with literal slashes in its name.
 */
function encodeBranch(branch: string): string {
  return branch.split('/').map(encodeURIComponent).join('/')
}

/** A line of development, addressed the way the review route takes it. */
export interface LineAddress {
  repoId: string
  branch: string
}

/**
 * Start a review of one line, and remember the run it returns.
 *
 * The mutation is NOT retried. A repeat read costs a round trip; a repeat
 * dispatch can spend model time on somebody else's behalf, which is the whole
 * reason `review:run` is a grant of its own.
 */
export function useDispatchReview(projectId: string) {
  const client = useQueryClient()
  const [runId, setRunId] = useState('')
  const [refusal, setRefusal] = useState('')
  const [notStarted, setNotStarted] = useState('')
  const [dispatchedState, setDispatchedState] = useState('')
  const [startedAt, setStartedAt] = useState(0)
  const [line, setLine] = useState<LineAddress | null>(null)

  const mutation = useMutation({
    retry: false,
    // Remembered at the PRESS, not on the answer: a refusal is about the line
    // that was asked for, and the page may by then show a different selection.
    onMutate: (address: LineAddress) => setLine(address),
    mutationFn: async (line: LineAddress) => {
      const { data } = await apiClient.post<ReviewRunHandle>(
        `/projects/${projectId}/repos/${line.repoId}/branches/${encodeBranch(line.branch)}/review-branch`,
        {},
      )
      return data
    },
    onSuccess: async (handle) => {
      // The empty id is the discriminator, not the state: a service that refused
      // answers FAILED with a reason and no id, and polling that would report
      // UNKNOWN — "we lost your run" for a run that never began.
      setRunId(handle.run_id)
      setRefusal(handle.run_id ? '' : handle.unavailable_reason)
      setNotStarted(handle.run_id ? '' : handle.not_started)
      // What the SERVICE said, not what this page would assume. Synthesising
      // RUNNING here is true only because the servicer happens to create the
      // record in that state — a property of the servicer, not of this code,
      // and the producer declares the field precisely so nobody has to guess.
      setDispatchedState(handle.state)
      // When the clock starts, so the screen can say how long a run has been
      // going. See `useElapsed` for why an elapsed TIME rather than a ceiling.
      setStartedAt(handle.run_id ? Date.now() : 0)
      // DROP what the last run left under this key, or this one is never read.
      //
      // `run_id` is a digest of the request, so every run of one line reuses it
      // — and a cached TERMINAL answer stops the poll by design (`refetchInterval`
      // returns false on any state that is not RUNNING). Without this the second
      // press renders the FIRST run's verdict, instantly and with no request at
      // all. Measured live 2026-09-09: an interceptor in the page counted zero
      // reads of `review-runs` across a whole dispatch.
      //
      // `resetQueries`, not `removeQueries` or `invalidateQueries`: reset both
      // clears the stale answer AND refetches the observers that are already
      // mounted. Remove leaves a mounted observer with nothing to trigger it;
      // invalidate keeps the old verdict on screen while the new read is in
      // flight, which is the previous run's cause under this run's clock.
      if (handle.run_id) {
        await client.resetQueries({
          queryKey: reviewRunKey(projectId, handle.run_id),
        })
      }
      // The press either started a run or was kept as this person's request (ADR-184): the
      // list's marks say which lines have something going on, and this line now does. Reading
      // the listing again is also what marks this line's cached state stale
      // (`markContradictedLines`) — without it, coming back to the line drew the state read
      // before the press, fresh for five minutes (keycloak !53284, 2026-09-29).
      await client.invalidateQueries({ queryKey: ['review-activity', projectId] })
    },
  })

  return {
    dispatch: mutation.mutate,
    dispatching: mutation.isPending,
    /** Set when the REQUEST failed — a different fact from the service refusing. */
    transportError: mutation.error,
    runId,
    /** The state the dispatch itself reported, before any poll has answered. */
    dispatchedState,
    /** Epoch ms of the dispatch, or 0 when no run was started. */
    startedAt,
    /** Why no run was started. Empty whenever `runId` is set. */
    refusal,
    /** The refusal as `ReviewNotStarted`'s name. Empty whenever `runId` is set. */
    notStarted,
    /** The line the last press asked for, or null before any. */
    line,
    forget: () => {
      setRunId('')
      setRefusal('')
      setNotStarted('')
      setDispatchedState('')
      setStartedAt(0)
      setLine(null)
    },
  }
}

/**
 * How many branch passes one press of Review may run on its own before it stops and offers the
 * remedy's button instead (`useLineRun`'s `autoRemedy`).
 *
 * One pass is the ordinary case: it brings the line in, or builds the overlay the refusal
 * ordered. The second is for a press that JOINED a pass already under way — the orchestrator
 * runs one pass per project, so a press never starts its own while another runs — and that pass
 * had listed the forge before the merge request was opened: measured on keycloak 2026-09-28,
 * #53273 opened at 21:05:02 inside the pass of 21:00:01–21:05:52. A third would repeat the
 * second: what two passes could not do (a merge request the forge no longer lists, a branch
 * that was deleted), a pass is not the remedy for, and the refusal then says what is.
 */
export const AUTO_PASSES_PER_PRESS = 2

/**
 * One line's review from a page: start it, follow it, and — when the service
 * answers that the line was never analysed — analyse it and ask again (ADR-146).
 *
 * Both screens that start a review use this, so "what a press does" has one
 * answer: the line panel's button and the page's "Review a branch" entry.
 *
 * ## What "analyse and review" does, and what it does NOT
 *
 * It runs the project's branch pass (`POST /branches/sync`) — the same request as
 * "Re-read branches" on the Branches page — and, when the pass FINISHED, asks for
 * the same review again. The refusal that offered it had already ordered the
 * branch's analysis, and an ordered branch goes first in the pass. A merge request
 * the graph has not read yet is ordered too (ADR-181): the order waits for the pass
 * that brings its line in, and that pass builds it first.
 *
 * A pass usually outlives one request (2 min 40 s for one rebuild on git_test), so
 * `useSyncBranches` follows it for up to `PASS_FOLLOW_MS` and answers with what it
 * did. A pass still running after that is said so, and the review is NOT asked:
 * it would only be refused again. A pass that failed ends the press the same way.
 *
 * ## `autoRemedy`: the pass without a second press
 *
 * Off, a refusal that a pass repairs waits for its button, and nothing is asked twice
 * behind the reader's back: the "Review a branch" entry takes a name typed by hand, a
 * typo is the likelier story there, and a pass takes minutes on a large project.
 *
 * On, the press runs the pass itself and asks again — at most `AUTO_PASSES_PER_PRESS`
 * passes — and only then shows the refusal with its button. A change's own panel turns it
 * on: the line it reviews was named by the forge or by Council, so the refusal can only
 * mean "Council has not caught up", and a person who pressed Review asked for exactly the
 * work the pass does. The caller decides whether this member may run a pass at all; this
 * hook does not read grants.
 *
 * A re-asked review reuses the run id of the first ask (the id is a digest of the
 * request), so pressing again never pays for the same work twice.
 *
 * ## `going`: a run the server says is going for this line (ADR-184)
 *
 * The run a press started used to live only in this hook's state, so a reload or a visit to
 * another change lost it: the panel offered Review over a run already paying for the same line.
 * The line's state now names the run going for it (`ReviewActivity.run_id`), and a page that
 * pressed nothing follows THAT run — derived from the server's answer on every render, never
 * copied into state, so the page stops following when the server stops naming it. Its elapsed
 * time is not shown: this page did not see it start, and a clock from the reload would be a
 * number nobody measured. Its model calls are, from its own poll.
 *
 * ## `started`: the run a person's request started while nobody was looking (ADR-184)
 *
 * The automatic review serves a request after the page is gone, and the run it starts can end
 * before anyone comes back — measured on keycloak !53281, 2026-09-29: the run failed fetching the
 * repository, and the panel said only "Not reviewed". So a page that pressed nothing reads that
 * run too, and says how it ended. Unlike `going`, nobody claimed it is running: the state comes
 * from its read alone. A run the registry no longer holds (it keeps finished runs for an hour)
 * says nothing — its request is history, and "no record of this run" would read as an alarm.
 */
export function useLineRun(
  projectId: string,
  {
    autoRemedy = false,
    going = '',
    started = '',
  }: { autoRemedy?: boolean; going?: string; started?: string } = {},
) {
  const run = useDispatchReview(projectId)
  // The page's own run first: a press answers for itself. Then the run the server says is going
  // for the line, then the one the line's request started.
  const runId = run.runId || going || started
  const readingStarted = !run.runId && !going && !!started
  const { data: read, error: pollError } = useReviewRun(projectId, runId)
  const pass = useSyncBranches(projectId)

  // Before the first poll answers, show what the DISPATCH said — or, for a run this page did
  // not start, what the SERVER said about the line: a run is going. The fallback is the empty
  // string, never a synthesised RUNNING: a page that assumes a state is asserting something it
  // was not told.
  const polled = readingStarted && read?.state === RUN_UNKNOWN ? '' : read?.state
  const state = polled ?? (run.dispatchedState || (going && !run.runId ? RUN_RUNNING : ''))
  // A poll that cannot answer must not leave the button spinning: "we are
  // waiting" and "we cannot tell" are different facts, and only one of them
  // justifies disabling the control.
  const following = state === RUN_RUNNING && pollError == null
  const elapsed = useElapsed(run.startedAt, following)
  // The pass takes minutes, and a screen that says only "reading" for three of
  // them cannot be told from one that hung.
  const [passStartedAt, setPassStartedAt] = useState(0)
  const passElapsed = useElapsed(passStartedAt, pass.isPending)
  // Whether the pass under way was started by the press itself rather than by the remedy's
  // button: the screen then offers no button that would ask for a second press.
  const [passIsOwn, setPassIsOwn] = useState(false)

  // The passes a press has run so far travel as an argument, not as state: each step is
  // started from the previous step's answer, and a count read from a render could be one
  // step behind the chain it counts.
  // The clock is read where the step begins — in an answer's callback or in a press — and
  // handed down, never read inside `runPass`: the two helpers call each other, and a clock
  // read there cannot be shown to stay out of a render.
  const ask = (line: LineAddress, passesRun: number) => {
    run.dispatch(line, {
      onSuccess: (handle) => {
        if (!autoRemedy || handle.run_id || passesRun >= AUTO_PASSES_PER_PRESS) return
        const remedy = REFUSAL_REMEDY[handle.not_started] ?? null
        if (remedy === 'analyse' || remedy === 'reread') {
          runPass(line, passesRun + 1, true, Date.now())
        }
      },
    })
  }

  const runPass = (line: LineAddress, passesRun: number, own: boolean, startedAt: number) => {
    setPassStartedAt(startedAt)
    setPassIsOwn(own)
    pass.mutate(undefined, {
      onSuccess: (result) => {
        if (result.still_running) return
        run.forget()
        ask(line, passesRun)
      },
    })
  }

  const start = (line: LineAddress) => {
    // Clear what the previous press left on screen before starting: leaving it
    // next to a fresh spinner would attribute an old cause to a new run.
    pass.reset()
    run.forget()
    ask(line, 0)
  }

  // The remedy's own button: one pass, then the review asked once. It is offered where
  // nothing runs on its own, or after the passes that did could not help — and a press
  // that runs further passes by itself from there would be the loop the cap exists to stop.
  // `line` for a request this page did not make (ADR-184): somebody pressed Review here before
  // a reload, or in another tab, and this page has no press of its own to take the line from.
  const analyseThenReview = (line?: LineAddress) => {
    const target = line ?? run.line
    if (!target) return
    runPass(target, AUTO_PASSES_PER_PRESS, false, Date.now())
  }

  return {
    projectId,
    runId,
    line: run.line,
    /**
     * This page pressed Review, or ran a pass, since it opened. Until it has, what the server
     * says about the line — a run going, a request waiting — is the only news there is.
     */
    pressed: run.line !== null || pass.isPending || pass.data !== undefined || pass.error != null,
    state,
    refusal: run.refusal,
    notStarted: run.notStarted,
    failureReason: read?.failure_reason ?? '',
    /** Model calls answered and planned so far (ADR-169); both 0 until anything is planned. */
    calls: { done: read?.calls_done ?? 0, total: read?.calls_total ?? 0 },
    /** Set when the REQUEST to start failed — a different fact from a refusal. */
    transportError: run.transportError,
    pollFailed: pollError != null,
    elapsed,
    busy: run.dispatching || following || pass.isPending,
    /** A pass the press started by itself is under way (`autoRemedy`). */
    remedying: pass.isPending && passIsOwn,
    start,
    analyseThenReview,
    /** The branch pass this line ran to become reviewable, if it ran one. */
    pass: {
      pending: pass.isPending,
      /** `m:ss` since the press while the pass runs; empty otherwise. */
      elapsed: passElapsed,
      error: pass.error,
      result: pass.data,
    },
    reset: () => {
      pass.reset()
      run.forget()
    },
  }
}

export type LineRun = ReturnType<typeof useLineRun>

/**
 * How long a run has been going, as `m:ss`, ticking once a second.
 *
 * ## Why an elapsed time and not a ceiling
 *
 * Measured live 2026-09-09, on the first real run down this road: the
 * orchestrator did not have `ReviewChangeWorkflow` registered, so the workflow
 * TASK failed and Temporal retried it — by default forever. The execution stayed
 * `Running`, the run registry stayed RUNNING, the poll answered correctly every
 * two seconds, and the screen said "Reviewing…" over something that would never
 * move. None of the four states can express that: nothing failed, nothing was
 * lost, and it is genuinely still running.
 *
 * A ceiling ("stuck after N minutes") would need N, and the only honest N is
 * `review_run_budget_seconds(files)` — a formula in a Python package, whose file
 * count this page does not have. Copying it here would put a second answer to
 * "how long is too long" in another language, where nothing compares the two.
 *
 * So the screen prints the QUANTITY and lets the reader judge: four minutes on a
 * one-file line reads as wrong to a person and needs no threshold to say so.
 * This project already writes that down as a rule — publish the quantity, not the
 * verdict, because a verdict cannot be cross-checked.
 *
 * ## What this does NOT do
 *
 * It does not detect a stuck run, and it cannot: from the browser, "retrying the
 * workflow task forever" and "a big diff being reviewed" are the same RUNNING.
 * It makes the difference VISIBLE to a person, which is a weaker thing than
 * detecting it, and the weaker thing is what this surface can honestly offer.
 *
 * **Its own ticking is NOT covered by a test, and that was measured rather than
 * assumed**: emptying the interval body leaves every assertion in
 * `RunReviewControl.test.tsx` green. The format and both guards are pinned; that
 * the number advances on its own is not. Three attempts with vitest's fake
 * timers read `0:00` where `0:03` was expected, so the behaviour under React
 * 19's scheduler here is unestablished — if you touch this hook, check the
 * number moves by looking at it.
 */
export function useElapsed(startedAt: number, running: boolean): string {
  const [now, setNow] = useState(() => Date.now())

  useEffect(() => {
    if (!running || !startedAt) return
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [running, startedAt])

  if (!running || !startedAt) return ''
  const total = Math.max(0, Math.floor((now - startedAt) / 1000))
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`
}

/**
 * Read a dispatched run until it stops running.
 *
 * Polling stops on every state that is not RUNNING — including UNKNOWN, which is
 * deliberate: a run the service has no record of will not acquire one by being
 * asked again, and a poll that never gives up looks exactly like a run that never
 * finishes.
 */
export function useReviewRun(projectId: string, runId: string) {
  const client = useQueryClient()

  return useQuery({
    queryKey: reviewRunKey(projectId, runId),
    enabled: !!projectId && !!runId,
    refetchInterval: (query) => {
      const state = query.state.data?.state
      if (state === undefined || state === RUN_RUNNING) return POLL_MS
      return false
    },
    // A hidden tab keeps reading, and this is not an optimisation to skip.
    //
    // TanStack Query PAUSES `refetchInterval` while the document is hidden
    // unless this is set, and the default is false. A review takes minutes, so
    // switching tabs is the ordinary case — and the screen's elapsed clock is a
    // LOCAL timer that does not care about visibility. Without this the number
    // goes on climbing over a run nobody is reading: "running for 7:14" then
    // means time since the press, not anything about the run.
    //
    // That is worse here than elsewhere, because the elapsed quantity exists
    // INSTEAD of a verdict this surface cannot honestly give (`useElapsed`). A
    // compensating signal that keeps moving while its source sleeps is the
    // loudest possible way to be wrong.
    //
    // Measured on the live stand 2026-09-09 by the peer session `ai-council-f1`,
    // with a positive control on the instrument: one read at dispatch, then
    // 86.6 seconds of nothing while the screen counted to 1:25; forcing
    // `visibilityState = 'visible'` produced the next read 140 ms later.
    // `use-conversation-messages.ts` carries the same flag for the same reason.
    //
    // Re-measured after the fix, by both sessions, same instrument and same
    // hidden tab: two reads, the second 2.8-3.0 s in, and the verdict reached
    // the screen without the tab ever becoming visible.
    //
    // LIMIT OF THAT MEASUREMENT, stated rather than left to be assumed: the run
    // used refused in the workflow prologue after ~3 s, so the interval fired
    // ONCE. What is proven is the PROPERTY — the interval survives a hidden
    // document. Duration is not loaded: a ten-minute review under a hidden tab
    // has not been observed.
    refetchIntervalInBackground: true,
    queryFn: async () => {
      const { data } = await apiClient.get<ReviewRunRead>(
        `/projects/${projectId}/review-runs/${runId}`,
      )
      // A finished run changed the stored state this page reads from, so the
      // queue has to be re-read or the screen keeps showing the previous run's
      // coverage under a fresh "reviewed just now".
      if (data.state === RUN_COMPLETED) {
        await client.invalidateQueries({ queryKey: ['review-queue', projectId] })
        await client.invalidateQueries({ queryKey: ['review-state', projectId] })
        await client.invalidateQueries({ queryKey: ['review-activity', projectId] })
      }
      return data
    },
  })
}
