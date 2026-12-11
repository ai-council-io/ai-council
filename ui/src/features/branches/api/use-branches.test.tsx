import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import { AxiosError, AxiosHeaders } from 'axios'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/lib/api-client'
import { defaultQueryOptions } from '@/lib/query-client'
import { LostTrackOfPass, PASS_FOLLOW_MS, PassFailed } from '../lib/pass-follow'
import { useSyncBranches, type BranchSyncResult } from './use-branches'

/**
 * A branch pass that outlives one request is FOLLOWED to its end (ADR-146).
 *
 * The server waits a minute and then answers `still_running`, and a second request
 * while the pass is in flight joins that same pass (`USE_EXISTING` in the
 * orchestrator) rather than starting a rival one. Both screens that start a pass
 * need its real outcome: measured on git_test 2026-09-23, a pass with one overlay to
 * rebuild took 2 min 40 s, so the Review page's "analyse and review" never asked for
 * the review, and the Branches page promised a list that "fills in as it finishes"
 * which nothing ever re-read.
 */

vi.mock('@/lib/api-client', () => ({ apiClient: { get: vi.fn(), post: vi.fn() } }))
const mockedPost = vi.mocked(apiClient.post)

const PROJECT = 'p-1'
const SYNC = `/projects/${PROJECT}/branches/sync`

function pass(overrides: Partial<BranchSyncResult> = {}): BranchSyncResult {
  return {
    repos_synced: 2,
    branches_upserted: 1,
    edges_written: 8,
    marked_deleted: 0,
    refused: [],
    errors: [],
    still_running: false,
    overlays_ordered: 1,
    overlays_rebuilt: 1,
    overlays_deferred: 0,
    overlays_dormant: 0,
    overlays_inactive: 0,
    nothing_to_sweep: false,
    run_id: 'run-1',
    failed: false,
    failure: '',
    ...overrides,
  }
}

function setup() {
  const client = new QueryClient({
    defaultOptions: { ...defaultQueryOptions, mutations: { retry: false } },
  })
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  return { ...renderHook(() => useSyncBranches(PROJECT), { wrapper }), invalidate }
}

/** An answer Council (or the proxy in front of it) gave with a reason in the body. */
function httpError(status: number, detail: string): AxiosError {
  const config = { headers: new AxiosHeaders() }
  return new AxiosError('Request failed', 'ERR_BAD_RESPONSE', config, undefined, {
    status,
    statusText: '',
    headers: {},
    config,
    data: { detail },
  })
}

/** The config each POST was sent with — where the abort signal rides. */
function signalOf(call: number): AbortSignal | undefined {
  const config = mockedPost.mock.calls[call]?.[2] as { signal?: AbortSignal } | undefined
  return config?.signal
}

let clock: ReturnType<typeof vi.spyOn> | undefined

beforeEach(() => {
  mockedPost.mockReset()
})

afterEach(() => {
  clock?.mockRestore()
  clock = undefined
})

describe('a pass that outlives one request is followed to its end', () => {
  it('asks again while the pass runs, and answers with what the pass finally did', async () => {
    const answers = [pass({ still_running: true, branches_upserted: 0 }), pass()]
    mockedPost.mockImplementation(async () => ({ data: answers.shift() }) as never)
    const { result, invalidate } = setup()

    act(() => result.current.mutate())

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data?.still_running).toBe(false)
    expect(result.current.data?.branches_upserted).toBe(1)
    // The second ask is the SAME request: it joins the pass the first one started.
    expect(mockedPost.mock.calls.map(([url]) => url)).toEqual([SYNC, SYNC])
    // The list is re-read once, when the pass is over — not while it is still writing.
    expect(invalidate).toHaveBeenCalledTimes(1)
  })

  it('a pass that finishes inside one request is asked about once — the control', async () => {
    mockedPost.mockResolvedValue({ data: pass() } as never)
    const { result } = setup()

    act(() => result.current.mutate())

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(mockedPost).toHaveBeenCalledTimes(1)
  })

  it('stops following after PASS_FOLLOW_MS and answers that the pass is still running', async () => {
    let now = 1_000_000
    clock = vi.spyOn(Date, 'now').mockImplementation(() => now)
    mockedPost.mockImplementation(async () => {
      // Each answer is the server's one-minute wait running out.
      now += 61_000
      return { data: pass({ still_running: true }) } as never
    })
    const { result } = setup()

    act(() => result.current.mutate())

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data?.still_running).toBe(true)
    expect(mockedPost).toHaveBeenCalledTimes(Math.ceil(PASS_FOLLOW_MS / 61_000))
  })

  it('leaving the page stops following — nobody is left asking', async () => {
    let release: (value: unknown) => void = () => {}
    mockedPost.mockImplementation((() => {
      if (mockedPost.mock.calls.length === 1) {
        return Promise.resolve({ data: pass({ still_running: true }) })
      }
      return new Promise((resolve) => {
        release = resolve
      })
    }) as never)
    const { result, unmount } = setup()

    act(() => result.current.mutate())
    await waitFor(() => expect(mockedPost).toHaveBeenCalledTimes(2))
    unmount()

    expect(signalOf(1)?.aborted).toBe(true)
    // Even an answer that arrives anyway does not start another ask.
    release({ data: pass({ still_running: true }) })
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(mockedPost).toHaveBeenCalledTimes(2)
  })

  it('a request that fails AFTER the pass was seen running says it lost track, with the cause', async () => {
    // Measured live 2026-09-23: nginx answered one follow with "API gateway is starting
    // up" while the pass went on. "The pass did not run" would have been false.
    const failure = httpError(503, 'API gateway is starting up, please retry in a few seconds')
    mockedPost
      .mockResolvedValueOnce({ data: pass({ still_running: true }) } as never)
      .mockRejectedValueOnce(failure)
    const { result } = setup()

    act(() => result.current.mutate())

    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(result.current.error).toBeInstanceOf(LostTrackOfPass)
    expect((result.current.error as LostTrackOfPass).cause).toBe(failure)
  })

  it('a first request that fails is reported as it is — the control', async () => {
    const failure = httpError(503, 'orchestrator is unavailable')
    mockedPost.mockRejectedValueOnce(failure)
    const { result } = setup()

    act(() => result.current.mutate())

    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(result.current.error).toBe(failure)
  })

  it('a reset stops following too — the next press is about something else', async () => {
    let release: (value: unknown) => void = () => {}
    mockedPost.mockImplementation((() => {
      if (mockedPost.mock.calls.length === 1) {
        return Promise.resolve({ data: pass({ still_running: true }) })
      }
      return new Promise((resolve) => {
        release = resolve
      })
    }) as never)
    const { result } = setup()

    act(() => result.current.mutate())
    await waitFor(() => expect(mockedPost).toHaveBeenCalledTimes(2))
    act(() => result.current.reset())

    expect(signalOf(1)?.aborted).toBe(true)
    // The late answer settles the query client's state, so it lands inside `act`:
    // outside it React warns, and a warning in green output is how real ones hide.
    await act(async () => {
      release({ data: pass({ still_running: true }) })
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    expect(mockedPost).toHaveBeenCalledTimes(2)
  })
})

describe('the pass is followed by the run Council named, and a failed pass is said (ADR-168)', () => {
  it('every ask after the first names the run the first answer was about', async () => {
    // "Start or join" cannot follow a run: a run that died is closed, so asking again the old
    // way started a NEW pass, and the screen followed a run that did not exist when it asked.
    const answers = [
      pass({ still_running: true, run_id: 'run-7' }),
      pass({ still_running: true, run_id: 'run-7' }),
      pass({ run_id: 'run-7' }),
    ]
    mockedPost.mockImplementation(async () => ({ data: answers.shift() }) as never)
    const { result } = setup()

    act(() => result.current.mutate())

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(mockedPost.mock.calls.map(([, body]) => body)).toEqual([
      undefined,
      { follow_run_id: 'run-7' },
      { follow_run_id: 'run-7' },
    ])
  })

  it('a pass Council says FAILED rejects with its sentence, and nothing more is asked', async () => {
    const sentence =
      'the branch sweep went silent for 10 minutes while on "content merges: 1 of 239 ' +
      "targets (acme-develop)\" and was stopped, so this pass did not bring the project's " +
      'branches up to date'
    mockedPost
      .mockResolvedValueOnce({ data: pass({ still_running: true, run_id: 'run-7' }) } as never)
      .mockResolvedValueOnce({ data: pass({ failed: true, failure: sentence, run_id: 'run-7' }) } as never)
    const { result, invalidate } = setup()

    act(() => result.current.mutate())

    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(result.current.error).toBeInstanceOf(PassFailed)
    expect((result.current.error as PassFailed).failure).toBe(sentence)
    expect(mockedPost).toHaveBeenCalledTimes(2)
    // The failed pass left its row in the journal: what the pages show as the last pass is
    // read again, or they would go on showing the pass before it.
    expect(invalidate).toHaveBeenCalledTimes(1)
  })

  it('a failure in the FIRST answer is the pass failing too, not a request that did not run', async () => {
    mockedPost.mockResolvedValueOnce({
      data: pass({ failed: true, failure: 'the branch sweep failed', run_id: 'run-8' }),
    } as never)
    const { result } = setup()

    act(() => result.current.mutate())

    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(result.current.error).toBeInstanceOf(PassFailed)
  })
})
