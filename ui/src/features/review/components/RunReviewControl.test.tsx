import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { AxiosError, AxiosHeaders } from 'axios'
import { apiClient } from '@/lib/api-client'
import { defaultQueryOptions } from '@/lib/query-client'
import { useElapsed } from '../api/use-review-run'
import { RunReviewControl } from './RunReviewControl'

/**
 * The control's whole job is that four states do not look alike.
 *
 * A run that is going, one that finished, one that stopped, and one the service
 * has no record of send the reader to four different places. The expensive pair
 * is the last two: FAILED means it ran and stopped, so the cause is on screen and
 * pressing again is a retry; UNKNOWN means the registry that holds runs lost this
 * one, so work may still be going on where the page cannot see it and pressing
 * again starts a SECOND run. Rendering those alike invites paying for a model
 * pass twice.
 *
 * The assertions below are therefore about WORDS, not about a class or an icon:
 * words are what the reader acts on, and this screen's whole voice is that every
 * absence says which absence it is.
 */

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: vi.fn(), post: vi.fn() },
}))

// The grants a member holds on this project. `useCanOnProject` is the ONE client
// mirror of the server's order; what is tested here is what the control does with
// its answer, so the answer is the input.
let grants = new Set(['review:run', 'graph:edit'])
vi.mock('@/features/projects/lib/use-can-manage-project', () => ({
  useCanOnProject: () => (_p: unknown, feature: string, action: string) =>
    grants.has(`${feature}:${action}`),
}))

const mockedPost = vi.mocked(apiClient.post)
const mockedGet = vi.mocked(apiClient.get)

const PROJECT = '11111111-1111-1111-1111-111111111111'

function renderControl({
  branch = 'feat/deep/name',
  autoRemedy,
  mergeRequest,
}: { branch?: string; autoRemedy?: boolean; mergeRequest?: number } = {}) {
  // The app's OWN defaults, not a convenient set. `staleTime` is five minutes in
  // production, and under the library default of 0 a remounted query refetches —
  // precisely the difference that hid a live defect: a second dispatch rendered
  // the previous run's verdict with no request at all, and every test here was
  // green because its client was fresher than the real one. Retries are the one
  // override, and only so a deliberate failure fails once.
  const client = new QueryClient({
    defaultOptions: {
      ...defaultQueryOptions,
      queries: { ...defaultQueryOptions.queries, retry: false },
      mutations: { retry: false },
    },
  })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <RunReviewControl
          projectId={PROJECT}
          project={{ id: PROJECT, owner_id: 'someone-else' }}
          repoId="repo-7"
          branch={branch}
          autoRemedy={autoRemedy}
          mergeRequest={mergeRequest}
        />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

/** A dispatch that started a run, and a poll that answers `state`. */
function answering(state: string, extra: Record<string, unknown> = {}) {
  mockedPost.mockResolvedValue({
    data: { run_id: 'run-42', state: 'RUNNING', unavailable_reason: '' },
  } as never)
  mockedGet.mockResolvedValue({
    data: { run_id: 'run-42', state, failure_reason: '', ...extra },
  } as never)
}

beforeEach(() => {
  vi.clearAllMocks()
  grants = new Set(['review:run', 'graph:edit'])
})

describe('the button', () => {
  it('sends the ADDRESS of the line and no diff', async () => {
    answering('RUNNING')
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() => expect(mockedPost).toHaveBeenCalledOnce())
    const [url, body] = mockedPost.mock.calls[0]
    // The branch keeps its slashes: a route that captured one segment would
    // review `feat` and report it under the name of `feat/deep/name`.
    expect(url).toBe(
      `/projects/${PROJECT}/repos/repo-7/branches/feat/deep/name/review-branch`,
    )
    // A browser has no clone and no diff. A body carrying `files` or `hunks`
    // would let this page send PART of a change and have the run stored as a
    // review of the whole line. Nor a model: the reviewer is the project's
    // setting (ADR-165), and the gateway refuses a body that names one.
    expect(body).toEqual({})
  })

  it('refuses a second press while a run is going', async () => {
    answering('RUNNING')
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() =>
      expect(screen.getByRole('button', { name: /reviewing/i })).toBeDisabled(),
    )
    // A second dispatch would spend model time again, which is the whole reason
    // `review:run` is a grant of its own.
    expect(mockedPost).toHaveBeenCalledOnce()
  })
})

describe('the four states do not look alike', () => {
  it('running says what it is waiting for', async () => {
    answering('RUNNING')
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() =>
      expect(screen.getByText(/asks the model about each group/i)).toBeVisible(),
    )
  })

  it('completed says the result is shown and refuses to call empty findings clean', async () => {
    answering('COMPLETED')
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() => expect(screen.getByText(/review finished/i)).toBeVisible())
    // The sentence this screen exists to keep saying.
    expect(
      screen.getByText(/not that nothing was looked at/i),
    ).toBeVisible()
  })

  it('failed carries the cause in the service words', async () => {
    answering('FAILED', {
      failure_reason: 'the host worker refused the contract version',
    })
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() =>
      expect(
        screen.getByText(/the host worker refused the contract version/i),
      ).toBeVisible(),
    )
  })

  it('failed with no recorded cause says THAT, rather than nothing', async () => {
    answering('FAILED')
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    // An empty reason must not render as an empty line: "it stopped and nobody
    // wrote down why" is itself the finding.
    await waitFor(() =>
      expect(screen.getByText(/recorded no cause/i)).toBeVisible(),
    )
  })

  it('unknown is not a failure, and says a second press is a second run', async () => {
    answering('UNKNOWN')
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() =>
      expect(screen.getByText(/no record of this run/i)).toBeVisible(),
    )
    // The two sentences that keep UNKNOWN from being read as FAILED.
    expect(screen.getByText(/not the same as a failure/i)).toBeVisible()
    expect(screen.getByText(/second run, not a retry/i)).toBeVisible()
  })

  it('undetermined says nobody proved the work failed', async () => {
    // The live case this state was added for, 2026-09-09: the service reported
    // FAILED — "outlived its 1383s ceiling ... may still be working" — and the
    // workflow it named finished successfully minutes later. The text was
    // honest and the state contradicted it.
    answering('UNDETERMINED', {
      failure_reason:
        'reading the change outlived its 1383s ceiling; it was not cancelled ' +
        'and may still be working',
    })
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() =>
      expect(screen.getByText(/may still be working/i)).toBeVisible(),
    )
    // The sentence that separates it from FAILED, in the reader's terms rather
    // than the enum's.
    expect(screen.getByText(/nothing proved the review failed/i)).toBeVisible()
  })

  it('the service\'s reason and this page\'s explanation are separate paragraphs', async () => {
    // Found in the browser, 2026-09-10, NOT by a test: the two were joined with
    // `{' '}` inside one <p>, so the pixels read
    //   "...without a terminal state Nothing proved the review failed — ..."
    // — the service's sentence and this page's run together with no stop
    // between them. `ReviewRunRead.failure_reason` says in its own docstring
    // that the screen must not wrap the two claims in one sentence.
    //
    // Every assertion above matches a SUBSTRING, so none of them can see a
    // join: they pass identically whether the two live in one <p> or two. The
    // discriminating question asks the element carrying the FIRST whether it
    // also carries the SECOND.
    answering('UNDETERMINED', {
      failure_reason: 'the poller gave up after 22 minutes',
    })
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() =>
      expect(screen.getByText(/gave up after 22 minutes/i)).toBeVisible(),
    )
    const reason = screen.getByText(/gave up after 22 minutes/i)
    expect(reason.textContent).not.toMatch(/nothing proved the review failed/i)
  })

  it('undetermined does not read like a failure', async () => {
    // The control for the assertion above. Both states stop the run and only
    // one of them is a verdict about the work, so the words a reader ACTS on
    // must not overlap: `failure_reason` is rendered in both, and a shared
    // sentence around it would collapse the distinction the state exists for.
    answering('FAILED', { failure_reason: 'the model refused every group' })
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() =>
      expect(screen.getByText(/the model refused every group/i)).toBeVisible(),
    )
    expect(screen.queryByText(/nothing proved the review failed/i)).toBeNull()
  })

  it('a state this build does not know is named, never rendered as nothing', async () => {
    // Measured hazard, raised by the peer session `ai-council-f1`: the wire
    // publishes the enum's NAME, so a state added to the proto reaches this page
    // whether or not anyone opened this file. The previous shape ended in
    // `return null` — the status line simply vanished, the button re-enabled
    // itself, and the screen said neither what happened nor what to do. Silence
    // is the one answer a person cannot act on.
    answering('SOME_STATE_FROM_A_NEWER_SERVICE')
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() =>
      expect(screen.getByText(/SOME_STATE_FROM_A_NEWER_SERVICE/)).toBeVisible(),
    )
    expect(screen.getByText(/this page does not know/i)).toBeVisible()
  })
})

describe('what the reader is told when the page cannot tell', () => {
  it('a poll that stops answering does not keep saying the run is going', async () => {
    // The expensive shape: `data` stays undefined while the GET 5xxs, a state
    // synthesised as RUNNING keeps the poll alive every two seconds, and the
    // screen says "Reviewing…" over a run nobody knows anything about — forever.
    mockedPost.mockResolvedValue({
      data: { run_id: 'run-42', state: 'RUNNING', unavailable_reason: '' },
    } as never)
    mockedGet.mockRejectedValue(new Error('gateway restarted'))

    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() =>
      expect(screen.getByText(/could not be read/i)).toBeVisible(),
    )
    // And it must not claim the run is going while saying that.
    expect(screen.queryByText(/asks the model about each group/i)).toBeNull()
  })

  it('a branch name carrying a hash reaches the server whole', async () => {
    // `git check-ref-format --branch 'fix#42'` -> legal. In a URL the hash is a
    // FRAGMENT, so an unencoded path sends `/branches/fix` and `42` never
    // leaves the browser: the server answers about a different branch, and
    // nothing anywhere says the address was mangled on the way out.
    answering('RUNNING')
    render(
      <QueryClientProvider
        client={
          new QueryClient({
            defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
          })
        }
      >
        <RunReviewControl
          projectId={PROJECT}
          project={{ id: PROJECT, owner_id: 'someone-else' }}
          repoId="repo-7"
          branch="fix#42"
        />
      </QueryClientProvider>,
    )
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() => expect(mockedPost).toHaveBeenCalledOnce())
    const [url] = mockedPost.mock.calls[0]
    expect(url).toBe(
      `/projects/${PROJECT}/repos/repo-7/branches/fix%2342/review-branch`,
    )
  })

  it('a branch with slashes keeps them: the route captures a path', async () => {
    // The control for the encoding above. `encodeURIComponent` on the whole
    // string would turn `feat/deep/name` into `feat%2Fdeep%2Fname`, which the
    // `{branch:path}` route would read as one segment with literal slashes in
    // its name — a different branch, refused rather than reviewed.
    answering('RUNNING')
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() => expect(mockedPost).toHaveBeenCalledOnce())
    expect(mockedPost.mock.calls[0][0]).toContain('/branches/feat/deep/name/')
  })

  it('the state the dispatch reported is used, not one this page assumed', async () => {
    // Before the first poll answers, the screen shows whatever the DISPATCH
    // said. Synthesising RUNNING would be true today only because the servicer
    // happens to create the record in that state — a property of the servicer,
    // not of this code, and the kind of assumption that goes quietly wrong.
    mockedPost.mockResolvedValue({
      data: { run_id: 'run-42', state: 'COMPLETED', unavailable_reason: '' },
    } as never)
    // The poll has not answered yet.
    mockedGet.mockReturnValue(new Promise(() => {}) as never)

    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() => expect(screen.getByText(/review finished/i)).toBeVisible())
  })
})

describe('a run that is going nowhere', () => {
  it('says HOW LONG it has been running, so a wedged run is visible', async () => {
    // Measured live 2026-09-09: a workflow class the worker does not have makes
    // the workflow TASK fail and retry forever. Temporal keeps the execution
    // `Running`, the registry keeps the run RUNNING, and this control said
    // "Reviewing…" over something that would never move — with none of the four
    // states able to express it.
    //
    // The fix prints the QUANTITY rather than inventing a verdict: no ceiling to
    // keep in step with `review_run_budget_seconds`, no second copy of that
    // formula in TypeScript, and no claim of a failure that did not happen. The
    // reader decides whether four minutes on a one-file line is wrong.
    answering('RUNNING')
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() => expect(screen.getByText(/running for/i)).toBeVisible())
  })

  it('running says how many model calls have come back (ADR-169)', async () => {
    // Hours at ten times the largest review measured: the time alone reads the same for a
    // healthy run and a stuck one, the count of calls answered does not.
    answering('RUNNING', { calls_done: 32, calls_total: 199 })
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() =>
      expect(screen.getByText(/32 of 199 model calls answered/i)).toBeVisible(),
    )
  })

  it('running before any call is planned says it is preparing, never "0 of 0"', async () => {
    answering('RUNNING', { calls_done: 0, calls_total: 0 })
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() => expect(screen.getByText(/reviewing — preparing/i)).toBeVisible())
    expect(screen.queryByText(/0 of 0/i)).toBeNull()
  })

  it('the elapsed line is gone once the run stops running', async () => {
    // The control for the assertion above: a line that is always there says
    // nothing, and "running for 0:04" under a finished run is a lie about the
    // present.
    //
    // MEASURED VACUOUS on its own, 2026-09-09: making `useElapsed` return a time
    // unconditionally left this green, because the elapsed text is rendered only
    // inside the RUNNING branch — two guards protect one property and only the
    // render branch is exercised here. An unexercised guard is indistinguishable
    // from a redundant one, and the next reader deletes it. `useElapsed` is
    // therefore also driven DIRECTLY, below.
    answering('COMPLETED')
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() => expect(screen.getByText(/review finished/i)).toBeVisible())
    expect(screen.queryByText(/running for/i)).toBeNull()
  })

  it('the hook itself refuses to time a run that is not running', () => {
    // The input the test above cannot reach: the hook's own guard, with the
    // render branch out of the way.
    const started = Date.now() - 65_000
    const { result: stopped } = renderHook(() => useElapsed(started, false))
    expect(stopped.current).toBe('')

    // The positive control: with the SAME start it does produce a time, so the
    // empty string above is the guard and not a hook that never works.
    const { result: going } = renderHook(() => useElapsed(started, true))
    expect(going.current).toMatch(/^1:0\d$/)
  })

  // NOT ASSERTED, deliberately and by measurement: that the clock TICKS.
  //
  // Replacing the interval body with a no-op leaves this whole file green — the
  // mutation was run and survived. Three attempts to pin it with fake timers all
  // read `0:00` where `0:03` was expected (plain `act`, `Date` added to
  // `toFake`, `advanceTimersByTimeAsync` inside an async `act`), so what the
  // timer does under React 19's scheduler here is unestablished rather than
  // established-good.
  //
  // What IS covered: the FORMAT and both guards, above — a run that is not
  // running gets no time, a past start formats as `m:ss`. What is not: that the
  // number changes on its own. A reader who opens the panel and sees the number
  // frozen is looking at the untested half.
})

describe('nothing started at all', () => {
  it('a service refusal keeps its own words and starts no poll', async () => {
    mockedPost.mockResolvedValue({
      data: {
        run_id: '',
        state: 'FAILED',
        unavailable_reason:
          'this review-service was started without a change measurer',
      },
    } as never)
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() =>
      expect(screen.getByText(/without a change measurer/i)).toBeVisible(),
    )
    // Polling an id that was never minted would read UNKNOWN — "we lost your
    // run" for a run that never began.
    expect(mockedGet).not.toHaveBeenCalled()
  })

  it('a request that never arrived is not reported as a refusal', async () => {
    mockedPost.mockRejectedValue(new Error('network down'))
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() =>
      expect(screen.getByText(/did not reach AI Council/i)).toBeVisible(),
    )
    // The opposite claim: nothing was started, and the line is unchanged.
    expect(screen.getByText(/nothing has changed on this line/i)).toBeVisible()
  })
})

describe('the poll keeps asking until the run stops', () => {
  // MEASURED LIVE, 2026-09-09, on the rebuilt stack — and NOT caught by any
  // assertion in this file before today.
  //
  // The service recorded the run FAILED at 10:34:03.96 (its own log). The screen
  // went on saying "Reviewing — running for 0:26 … 2:22" for more than two
  // minutes, and an XHR/fetch interceptor installed in the page counted ZERO
  // requests to `review-runs` in that window. Pressing the button again showed
  // the verdict instantly — with zero polls — which is the tell: the text came
  // from the query CACHE, not from a read of the run just dispatched.
  //
  // The cache key is `['review-run', projectId, runId]`, and `run_id` is derived
  // from the request, so every run of one line reuses it. Nothing invalidates it
  // on a new dispatch, so the second run renders the first run's verdict and
  // never asks again.
  //
  // Every test above dispatches ONCE and asserts the FIRST answer, which is
  // exactly the input where the broken version answers correctly.
  it('a second dispatch does not show the previous run’s verdict', async () => {
    mockedPost.mockResolvedValue({
      data: { run_id: 'run-42', state: 'RUNNING', unavailable_reason: '' },
    } as never)
    mockedGet.mockResolvedValue({
      data: { run_id: 'run-42', state: 'FAILED', failure_reason: 'the first run broke' },
    } as never)

    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))
    await waitFor(() => expect(screen.getByText(/the first run broke/i)).toBeVisible())

    // The SAME run id comes back — it is a digest of the request — but this is a
    // new run, and the service now answers RUNNING for it.
    mockedGet.mockResolvedValue({
      data: { run_id: 'run-42', state: 'RUNNING', failure_reason: '' },
    } as never)
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() =>
      expect(screen.getByText(/asks the model about each group/i)).toBeVisible(),
    )
    expect(screen.queryByText(/the first run broke/i)).toBeNull()
  })

  it('keeps polling while the tab is in the background', async () => {
    // MEASURED by the peer session `ai-council-f1`, 2026-09-09, with a positive
    // control on the instrument (a read of an invented run id WAS recorded, so
    // the interceptor was writing):
    //
    //     t=102.7   GET review-runs -> RUNNING      the only read
    //     t=102.7 … 189.3   NOTHING, 86.6 seconds; the screen counted 0:00 -> 1:25
    //     t=189.2   visibilityState forced to 'visible' + visibilitychange
    //     t=189.34  GET review-runs -> FAILED       140 ms later
    //
    // `refetchInterval` is PAUSED on a hidden document unless
    // `refetchIntervalInBackground` is set, and the default is false. A review
    // takes minutes, so a person switching tabs is the normal case rather than
    // an edge one — and `useElapsed` is a local timer that does not care about
    // visibility, so the clock kept climbing over a run nobody was reading. The
    // elapsed number exists INSTEAD of a verdict; a number that keeps rising
    // while the poll sleeps is the loudest possible way to be wrong.
    //
    // The app already knew this: `use-conversation-messages.ts:295` sets the
    // flag with a comment naming the same failure ("a hidden tab freezes on the
    // streaming spinner until reload").
    const original = Object.getOwnPropertyDescriptor(
      Document.prototype, 'visibilityState',
    )
    Object.defineProperty(document, 'visibilityState', {
      value: 'hidden', configurable: true,
    })
    document.dispatchEvent(new Event('visibilitychange'))
    try {
      answering('RUNNING')
      renderControl()
      fireEvent.click(screen.getByRole('button', { name: /^review$/i }))
      await waitFor(() => expect(mockedGet).toHaveBeenCalled())

      const afterFirst = mockedGet.mock.calls.length
      await waitFor(
        () => expect(mockedGet.mock.calls.length).toBeGreaterThan(afterFirst),
        { timeout: 8000 },
      )
    } finally {
      if (original) Object.defineProperty(document, 'visibilityState', original)
      else Reflect.deleteProperty(document, 'visibilityState')
      document.dispatchEvent(new Event('visibilitychange'))
    }
  }, 15000)

  it('the run is read again after a second dispatch, not once', async () => {
    // The control for the assertion above, and the half that fails on its own:
    // a fix that only cleared the LOCAL state would satisfy "the old verdict is
    // gone" while still never asking the service about the new run.
    //
    // The second press has to come after a TERMINAL state, which is both the
    // live case and the only one the button allows — it is disabled while a run
    // is going, so a test that clicks twice under RUNNING dispatches once and
    // proves nothing. Measured while writing this: the first draft did exactly
    // that (`POSTS 1`).
    mockedPost.mockResolvedValue({
      data: { run_id: 'run-42', state: 'RUNNING', unavailable_reason: '' },
    } as never)
    mockedGet.mockResolvedValue({
      data: { run_id: 'run-42', state: 'FAILED', failure_reason: 'the first run broke' },
    } as never)

    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))
    await waitFor(() => expect(screen.getByText(/the first run broke/i)).toBeVisible())

    const afterFirst = mockedGet.mock.calls.length
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() =>
      expect(mockedGet.mock.calls.length).toBeGreaterThan(afterFirst),
    )
  })
})

/**
 * A refusal is a value as well as a sentence (ADR-146), and the value decides
 * what the page can OFFER. The expensive mistake is in both directions: a line
 * nobody analysed that offers nothing sends the reader to another screen to
 * press a button there and come back; a refusal nothing here repairs that offers
 * a button spends a branch pass on a problem it cannot touch.
 */
describe('a refusal offers what repairs it, and nothing else', () => {
  const NOT_ANALYSED =
    'this line has not been analysed yet: it has no overlay base on record. ' +
    'Its analysis has been ordered: the next branch-overlay pass takes it first.'

  function refusal(notStarted: string, reason = NOT_ANALYSED) {
    return { run_id: '', state: 'FAILED', unavailable_reason: reason, not_started: notStarted }
  }

  function passResult(overrides: Record<string, unknown> = {}) {
    return {
      repos_synced: 1, branches_upserted: 12, edges_written: 0, marked_deleted: 0,
      refused: [], errors: [], still_running: false, overlays_ordered: 1,
      overlays_rebuilt: 1, overlays_deferred: 0, overlays_dormant: 0,
      overlays_inactive: 0, nothing_to_sweep: false, run_id: 'run-1', failed: false,
      failure: '', ...overrides,
    }
  }

  /** Answers each POST by its route; the review route answers in sequence. */
  function serve({ reviews, pass }: { reviews: unknown[]; pass: () => unknown }) {
    const queue = [...reviews]
    mockedPost.mockImplementation(async (url: string) => {
      if (url.endsWith('/branches/sync')) return { data: await pass() }
      if (url.endsWith('/review-branch')) return { data: queue.shift() }
      throw new Error(`unexpected POST ${url}`)
    })
    mockedGet.mockResolvedValue({
      data: { run_id: 'run-42', state: 'RUNNING', failure_reason: '' },
    } as never)
  }

  const routesPosted = () =>
    mockedPost.mock.calls.map(([url]) => (String(url).endsWith('/branches/sync') ? 'pass' : 'review'))

  it('a line nobody analysed is analysed, then the same review is asked for again', async () => {
    serve({
      reviews: [refusal('LINE_NOT_ANALYSED'), { run_id: 'run-42', state: 'RUNNING', unavailable_reason: '', not_started: '' }],
      pass: () => passResult(),
    })
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))
    await waitFor(() => expect(screen.getByText(/has not been analysed yet/)).toBeVisible())

    fireEvent.click(screen.getByRole('button', { name: 'Analyse and review' }))

    await waitFor(() => expect(screen.getByText(/asks the model about each group/i)).toBeVisible())
    expect(routesPosted()).toEqual(['review', 'pass', 'review'])
    // The second ask is for the SAME line, not whatever the page shows now.
    expect(mockedPost.mock.calls[2][0]).toBe(mockedPost.mock.calls[0][0])
    // What the pass did stays on screen beside the run it made possible.
    expect(screen.getByText(/Branch pass: Read 1 repository: 12 branches new or changed · 1 branch rebuilt/)).toBeVisible()
    expect(screen.queryByText(/has not been analysed yet/)).toBeNull()
  })

  it('a pass longer than one request is followed, and the review is asked for when it ends', async () => {
    // Measured on git_test: one overlay to rebuild took the pass 2 min 40 s, so the
    // first answer is "still running" and only a later one is the pass's outcome.
    const passes = [passResult({ still_running: true, branches_upserted: 0 }), passResult()]
    serve({
      reviews: [refusal('LINE_NOT_ANALYSED'), { run_id: 'run-42', state: 'RUNNING', unavailable_reason: '', not_started: '' }],
      pass: () => passes.shift(),
    })
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))
    await waitFor(() => expect(screen.getByText(/has not been analysed yet/)).toBeVisible())

    fireEvent.click(screen.getByRole('button', { name: 'Analyse and review' }))

    await waitFor(() => expect(screen.getByText(/asks the model about each group/i)).toBeVisible())
    expect(routesPosted()).toEqual(['review', 'pass', 'pass', 'review'])
    expect(screen.getByText(/Branch pass: Read 1 repository: 12 branches new or changed/)).toBeVisible()
  })

  it('while the pass runs, the page says the review follows it, and for how long it has run', async () => {
    serve({ reviews: [refusal('LINE_NOT_ANALYSED')], pass: () => new Promise(() => {}) })
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))
    await waitFor(() => expect(screen.getByText(/has not been analysed yet/)).toBeVisible())

    fireEvent.click(screen.getByRole('button', { name: 'Analyse and review' }))

    const pending = await screen.findByText(/the review is asked for again when the pass finishes/i)
    expect(pending).toHaveTextContent(/\d+:\d{2}/)
    // The pass has no one-minute limit any more; a sentence promising one would be false.
    expect(pending).not.toHaveTextContent(/a minute/i)
  })

  it('a pass still running when the page stops following does not ask for the review', async () => {
    let now = 1_000_000
    const clock = vi.spyOn(Date, 'now').mockImplementation(() => now)
    try {
      serve({
        reviews: [refusal('LINE_NOT_ANALYSED')],
        pass: () => {
          now += 61_000
          return passResult({ still_running: true })
        },
      })
      renderControl()
      fireEvent.click(screen.getByRole('button', { name: /^review$/i }))
      await waitFor(() => expect(screen.getByText(/has not been analysed yet/)).toBeVisible())

      fireEvent.click(screen.getByRole('button', { name: 'Analyse and review' }))

      await waitFor(() =>
        expect(screen.getByText(/The review was not asked for again/)).toBeVisible(),
      )
      expect(screen.getByText(/still running after 20 minutes/i)).toBeVisible()
      expect(routesPosted().filter((route) => route === 'review')).toEqual(['review'])
      // The reason stays: nothing about the line has changed yet.
      expect(screen.getByText(/has not been analysed yet/)).toBeVisible()
    } finally {
      clock.mockRestore()
    }
  })

  it('a pass Council refused says why, and asks for nothing more', async () => {
    serve({
      reviews: [refusal('LINE_NOT_ANALYSED')],
      pass: () => { throw httpError(503, 'orchestrator is unavailable') },
    })
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))
    await waitFor(() => expect(screen.getByText(/has not been analysed yet/)).toBeVisible())

    fireEvent.click(screen.getByRole('button', { name: 'Analyse and review' }))

    await waitFor(() =>
      expect(screen.getByText(/The branch pass did not run: orchestrator is unavailable/)).toBeVisible(),
    )
    expect(routesPosted()).toEqual(['review', 'pass'])
  })

  it('losing track of a running pass is not reported as a pass that did not run', async () => {
    const passes: (() => unknown)[] = [
      () => passResult({ still_running: true }),
      () => { throw httpError(503, 'API gateway is starting up, please retry in a few seconds') },
    ]
    serve({ reviews: [refusal('LINE_NOT_ANALYSED')], pass: () => passes.shift()?.() })
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))
    await waitFor(() => expect(screen.getByText(/has not been analysed yet/)).toBeVisible())

    fireEvent.click(screen.getByRole('button', { name: 'Analyse and review' }))

    await waitFor(() =>
      expect(screen.getByText(/Lost track of the branch pass: API gateway is starting up/)).toBeVisible(),
    )
    expect(screen.queryByText(/did not run/)).toBeNull()
    expect(routesPosted()).toEqual(['review', 'pass', 'pass'])
  })

  it('re-reading for an unknown branch does not promise it goes first — nothing ordered it', async () => {
    // "This one first" is true of a LINE_NOT_ANALYSED refusal, which ORDERED the branch's
    // overlay. A branch the graph has never seen was ordered by nobody: the pass only learns
    // it exists, and a misspelt name is never found at all.
    serve({
      reviews: [refusal('LINE_UNKNOWN', 'the graph knows no branch feat/deep/name in repository repo-7')],
      pass: () => new Promise(() => {}),
    })
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))
    fireEvent.click(await screen.findByRole('button', { name: 'Re-read branches and review' }))

    const pending = await screen.findByText(/the review is asked for again when the pass finishes/i)
    expect(pending).toHaveTextContent(/pushed since the last pass/)
    expect(pending).not.toHaveTextContent(/this one first/)
  })

  const SILENT =
    'the branch sweep went silent for 10 minutes while on "content merges: 1 of 239 targets ' +
    "(acme-develop)\" and was stopped, so this pass did not bring the project's branches up to date"

  it('a pass Council says FAILED is said in its words, and the review is not asked (ADR-168)', async () => {
    serve({
      reviews: [refusal('LINE_UNKNOWN', 'the graph knows no branch feat/deep/name in repository repo-7')],
      pass: () => passResult({ failed: true, failure: SILENT, run_id: 'run-9' }),
    })
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))
    fireEvent.click(await screen.findByRole('button', { name: 'Re-read branches and review' }))

    const said = await screen.findByText(/The branch pass failed: the branch sweep went silent/)
    expect(said).toHaveTextContent('The review was not asked for again.')
    expect(said).not.toHaveTextContent(/did not run|Lost track/)
    expect(routesPosted()).toEqual(['review', 'pass'])
  })

  /** The review routes answer as before; the recorded last pass answers `last`. */
  function lastPass(last: Record<string, unknown>) {
    mockedGet.mockImplementation(async (url: string) => {
      if (url.endsWith('/branches/last-sync')) return { data: last }
      return { data: { run_id: 'run-42', state: 'RUNNING', failure_reason: '' } }
    })
  }

  it('the last pass\'s problem is named beside the refusal, before anything is pressed', async () => {
    // A branch pushed two days ago, refused as unknown, while every pass since then died: the
    // reader has to see THAT before pressing, or "re-read the branches" reads as the cure.
    serve({
      reviews: [refusal('LINE_UNKNOWN', 'the graph knows no branch feat/deep/name in repository repo-7')],
      pass: () => passResult(),
    })
    lastPass({
      found: true, trigger: 'sweep', finished_at: new Date().toISOString(),
      errors: [SILENT], refused: [],
    })
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    const named = await screen.findByText(/The last branch pass .*reported 1 problem: the branch sweep went silent/)
    expect(named).toBeVisible()
    expect(routesPosted()).toEqual(['review'])
  })

  it('a last pass with no problem adds nothing beside the refusal — the control', async () => {
    serve({
      reviews: [refusal('LINE_UNKNOWN', 'the graph knows no branch feat/deep/name in repository repo-7')],
      pass: () => passResult(),
    })
    lastPass({
      found: true, trigger: 'sweep', finished_at: new Date().toISOString(), errors: [], refused: [],
    })
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await screen.findByRole('button', { name: 'Re-read branches and review' })
    await waitFor(() =>
      expect(mockedGet.mock.calls.some(([url]) => String(url).endsWith('/branches/last-sync'))).toBe(true),
    )
    expect(screen.queryByText(/The last branch pass/)).toBeNull()
  })

  it('a branch the graph has never seen offers to re-read the branches', async () => {
    serve({
      reviews: [refusal('LINE_UNKNOWN', 'the graph knows no branch feat/deep/name in repository repo-7')],
      pass: () => passResult(),
    })
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Re-read branches and review' })).toBeVisible(),
    )
    expect(screen.queryByRole('button', { name: 'Analyse and review' })).toBeNull()
  })

  it.each([
    ['an installation that cannot review', 'NOT_WIRED'],
    ['a graph that could not be asked', 'GRAPH_UNREADABLE'],
    // Ours and transient, like the graph: pressing Review again is the remedy.
    ['project settings that could not be read', 'SETTINGS_UNREADABLE'],
    // A pass would change nothing for these two: no pass builds the base line's
    // overlay, nor a merged, deleted or never-pushed line's (ADR-146).
    ['the base line', 'LINE_IS_BASE'],
    ['a line no pass analyses', 'LINE_NOT_LIVE'],
    ['a gateway older than the value', ''],
  ])('%s offers nothing but the sentence — the control', async (_case, notStarted) => {
    serve({ reviews: [refusal(notStarted, 'nothing here can repair this')], pass: () => passResult() })
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() => expect(screen.getByText('nothing here can repair this')).toBeVisible())
    expect(screen.queryByRole('button', { name: /and review/ })).toBeNull()
  })

  it('a reviewer nobody offers any more sends the reader to the setting, not to a pass', async () => {
    const stale =
      "the review model 'claude-opus-4' is not offered; choose one of ... — choose another " +
      'in Settings > Code review'
    serve({ reviews: [refusal('SETTINGS_UNUSABLE', stale)], pass: () => passResult() })
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() => expect(screen.getByText(stale)).toBeVisible())
    expect(screen.getByRole('link', { name: 'Choose the reviewer' })).toHaveAttribute(
      'href',
      `/projects/${PROJECT}/settings/code-review`,
    )
    // A pass cannot change which reviewer the project chose.
    expect(screen.queryByRole('button', { name: /and review/ })).toBeNull()
    expect(routesPosted()).toEqual(['review'])
  })

  it('a member who may not run the pass is told which grant, not given a button', async () => {
    grants = new Set(['review:run'])
    serve({ reviews: [refusal('LINE_NOT_ANALYSED')], pass: () => passResult() })
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() => expect(screen.getByText(/has not been analysed yet/)).toBeVisible())
    expect(screen.queryByRole('button', { name: 'Analyse and review' })).toBeNull()
    expect(screen.getByText(/Analysing this branch from here needs/)).toHaveTextContent(
      'Graph & Branches · Edit',
    )
  })

  /**
   * Measured on keycloak 2026-09-28: pull request #53273 was opened a minute after the hourly
   * pass had listed the forge. Review answered LINE_UNKNOWN; "Re-read branches and review"
   * brought the line in; the review asked again answered LINE_NOT_ANALYSED, because a merge
   * request's line is built only when ordered (ADR-181); "Analyse and review" built it. Three
   * presses and two passes of minutes each, for the commonest thing a person does with a fresh
   * pull request. On a change's own panel the line's name came from the forge or from Council —
   * it cannot be a typo — so the page does the rest of the road itself.
   */
  describe("on a change's own panel one press does the rest", () => {
    const UNREAD =
      'Council has not read merge request !53273 yet: it was opened after the last branch ' +
      "pass. Its analysis has been ordered — the next branch pass brings it in from the forge's " +
      'own ref and analyses it first, and this same request then reviews it. Nothing was reviewed.'
    const MR = { branch: 'pull/53273', autoRemedy: true, mergeRequest: 53273 }
    const STARTED = { run_id: 'run-42', state: 'RUNNING', unavailable_reason: '', not_started: '' }

    it('a merge request Council has not read is read, analysed and reviewed on one press', async () => {
      serve({ reviews: [refusal('LINE_UNKNOWN', UNREAD), STARTED], pass: () => passResult() })
      renderControl(MR)
      fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

      await waitFor(() => expect(screen.getByText(/asks the model about each group/i)).toBeVisible())
      expect(routesPosted()).toEqual(['review', 'pass', 'review'])
      // The same line asked again, not whatever the page shows now.
      expect(mockedPost.mock.calls[2][0]).toBe(mockedPost.mock.calls[0][0])
      expect(screen.queryByText(UNREAD)).toBeNull()
    })

    it('a line nobody analysed is analysed and reviewed on one press', async () => {
      serve({ reviews: [refusal('LINE_NOT_ANALYSED'), STARTED], pass: () => passResult() })
      renderControl(MR)
      fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

      await waitFor(() => expect(screen.getByText(/asks the model about each group/i)).toBeVisible())
      expect(routesPosted()).toEqual(['review', 'pass', 'review'])
    })

    it('a press that joined a pass which had listed the forge too early runs one more', async () => {
      // 21:00:01–21:05:52 on keycloak: the pass under way read the listing before #53273 was
      // opened at 21:05:02, so joining it could not bring the line in.
      serve({
        reviews: [refusal('LINE_UNKNOWN', UNREAD), refusal('LINE_UNKNOWN', UNREAD), STARTED],
        pass: () => passResult(),
      })
      renderControl(MR)
      fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

      await waitFor(() => expect(screen.getByText(/asks the model about each group/i)).toBeVisible())
      expect(routesPosted()).toEqual(['review', 'pass', 'review', 'pass', 'review'])
    })

    it('stops after two passes, says why in red, and offers the button', async () => {
      // A merge request the forge no longer lists is never brought in: a third pass would
      // repeat the second.
      const closed =
        "Council's graph knows no line 'pull/53273' in this repository: one the forge no " +
        'longer lists as open never will'
      serve({
        reviews: [1, 2, 3].map(() => refusal('LINE_UNKNOWN', closed)),
        pass: () => passResult(),
      })
      renderControl(MR)
      fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

      expect(await screen.findByRole('button', { name: 'Re-read branches and review' })).toBeEnabled()
      expect(routesPosted()).toEqual(['review', 'pass', 'review', 'pass', 'review'])
      expect(screen.getByText(closed)).toHaveClass('text-destructive')
    })

    it('while the page repairs the refusal itself, it is not red and nothing asks for a second press', async () => {
      serve({ reviews: [refusal('LINE_UNKNOWN', UNREAD)], pass: () => new Promise(() => {}) })
      renderControl(MR)
      fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

      const underway = await screen.findByText(
        /Reading merge request !53273 from the forge and analysing it/,
      )
      expect(underway).toHaveTextContent(/\d+:\d{2} so far/)
      expect(screen.getByText(UNREAD)).not.toHaveClass('text-destructive')
      expect(screen.queryByRole('button', { name: /Re-read branches|Reading branches/ })).toBeNull()
      expect(screen.getByRole('button', { name: /reviewing/i })).toBeDisabled()
    })

    it('a pass that failed ends the press: said in red, and no review asked', async () => {
      serve({
        reviews: [refusal('LINE_UNKNOWN', UNREAD)],
        pass: () => { throw httpError(503, 'orchestrator is unavailable') },
      })
      renderControl(MR)
      fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

      await waitFor(() =>
        expect(screen.getByText(/The branch pass did not run: orchestrator is unavailable/)).toBeVisible(),
      )
      expect(routesPosted()).toEqual(['review', 'pass'])
      expect(screen.getByText(UNREAD)).toHaveClass('text-destructive')
    })

    it('a refusal no pass repairs starts no pass', async () => {
      serve({
        reviews: [refusal('SETTINGS_UNUSABLE', 'choose another in Settings > Code review')],
        pass: () => passResult(),
      })
      renderControl(MR)
      fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

      await waitFor(() => expect(screen.getByRole('link', { name: 'Choose the reviewer' })).toBeVisible())
      expect(routesPosted()).toEqual(['review'])
    })

    it('a member who may not run the pass is not given one on their behalf', async () => {
      grants = new Set(['review:run'])
      serve({ reviews: [refusal('LINE_UNKNOWN', UNREAD)], pass: () => passResult() })
      renderControl(MR)
      fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

      await waitFor(() => expect(screen.getByText(/Re-reading the branches from here needs/)).toBeVisible())
      expect(routesPosted()).toEqual(['review'])
    })

    it("without the panel's say-so a refusal waits for its button — the control", async () => {
      serve({ reviews: [refusal('LINE_UNKNOWN', UNREAD)], pass: () => passResult() })
      renderControl({ ...MR, autoRemedy: false })
      fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

      await screen.findByRole('button', { name: 'Re-read branches and review' })
      expect(routesPosted()).toEqual(['review'])
    })
  })
})

describe('who may start a review', () => {
  it('a member without the grant sees which grant starts one, not a button that answers 403', () => {
    grants = new Set(['graph:edit'])
    renderControl()

    expect(screen.getByRole('button', { name: /^review$/i })).toBeDisabled()
    expect(screen.getByText(/Starting a review needs/)).toHaveTextContent(
      'Review a change against the conventions · Start a run',
    )
  })

  it('a member with the grant is not told about it — the control', () => {
    renderControl()

    expect(screen.getByRole('button', { name: /^review$/i })).toBeEnabled()
    expect(screen.queryByText(/Starting a review needs/)).toBeNull()
  })
})

describe('a request Council answered is not a request that never arrived', () => {
  it('carries the reason Council gave for not starting', async () => {
    mockedPost.mockRejectedValue(httpError(403, 'Permission denied: review:run'))
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() =>
      expect(screen.getByText(/Council did not start a review: Permission denied: review:run/)).toBeVisible(),
    )
    expect(screen.queryByText(/did not reach AI Council/)).toBeNull()
  })

  it('says Council answered without a reason when it gave none', async () => {
    mockedPost.mockRejectedValue(httpError(500))
    renderControl()
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() =>
      expect(screen.getByText(/Council answered 500 and did not start a review/)).toBeVisible(),
    )
    expect(screen.queryByText(/did not reach AI Council/)).toBeNull()
  })
})

/** What axios rejects with when the server ANSWERED — the shape `serverDetail` reads. */
function httpError(status: number, detail?: string): AxiosError {
  return new AxiosError(
    `Request failed with status code ${status}`,
    'ERR_BAD_RESPONSE',
    undefined,
    undefined,
    {
      status,
      statusText: '',
      headers: {},
      config: { headers: new AxiosHeaders() },
      data: detail === undefined ? {} : { detail },
    },
  )
}

describe('on a branch that already has a review', () => {
  it('reads "Review again" and keeps the action that comes first before it', () => {
    const client = new QueryClient({
      defaultOptions: {
        ...defaultQueryOptions,
        queries: { ...defaultQueryOptions.queries, retry: false },
        mutations: { retry: false },
      },
    })
    render(
      <QueryClientProvider client={client}>
        <RunReviewControl
          projectId={PROJECT}
          project={{ id: PROJECT, owner_id: 'someone-else' }}
          repoId="repo-7"
          branch="feat/deep/name"
          again
          lead={<button type="button">Publish 3 to !10</button>}
        />
      </QueryClientProvider>,
    )

    const [first, second] = screen.getAllByRole('button')
    expect(first.textContent).toBe('Publish 3 to !10')
    expect(second.textContent).toMatch(/review again/i)
    // The first review of a branch is the one next step; a later one is not.
    expect(screen.queryByRole('button', { name: /^review$/i })).toBeNull()
  })
})
