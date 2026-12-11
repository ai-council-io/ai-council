/**
 * The read side of the result fingerprints (AM-2.1, AM-7.2).
 *
 * The behaviours under test are the ones that decide whether a reader draws a TRUE conclusion:
 * a tool with no measured calls must not appear as "measured, all healthy", and the denominator
 * must be the measured count rather than the call count — on the live table only 2 655 of 29 263
 * calls carry a fingerprint, so dividing by calls would report the other 90% as healthy answers.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { ReactElement } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ResponseQualityPanel } from './ResponseQualityPanel'

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: vi.fn() },
}))

const { apiClient } = await import('@/lib/api-client')

function row(over: Partial<Record<string, unknown>> = {}) {
  return {
    tool_name: 'search_code',
    call_count: 10,
    measured_count: 10,
    empty_count: 0,
    degraded_count: 0,
    error_count: 0,
    raised_count: 0,
    no_results_count: 0,
    // The denominator for "Found nothing". Defaults to the measured count so a case that
    // does not care about this axis keeps meaning what it did before AF-77; the cases
    // that DO care set it, including to 0 for a tool that cannot report the fact.
    results_measurable_count: 10,
    searches_eligible: 0,
    searches_empty: 0,
    searches_unmeasurable: 0,
    followed_up: 0,
    ...over,
  }
}

function pair(over: Partial<Record<string, unknown>> = {}) {
  return {
    first_tool: 'list_knowledge',
    second_tool: 'list_knowledge',
    followups: 0,
    disjoint_true: 0,
    disjoint_false: 0,
    disjoint_unknown: 0,
    ...over,
  }
}

function wrap(node: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>)
}

describe('ResponseQualityPanel', () => {
  beforeEach(() => {
    vi.mocked(apiClient.get).mockReset()
  })

  it('shows the found-nothing share against the MEASURED count', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({
      data: {
        window_days: 30,
        tools: [row({
          tool_name: 'get_knowledge', call_count: 2255, measured_count: 100,
          no_results_count: 19, results_measurable_count: 100,
        })],
      },
    } as never)

    wrap(<ResponseQualityPanel />)

    await waitFor(() => expect(screen.getByText('get_knowledge')).toBeInTheDocument())
    // 19 of 100 measured, not of 2255 called.
    expect(screen.getByText(/19\/100/)).toBeInTheDocument()
    expect(screen.getByText(/19%/)).toBeInTheDocument()
  })

  it('leaves out a tool whose calls all predate the extractor', async () => {
    // The whole point: zeros for an unmeasured tool would read as "measured, all healthy".
    vi.mocked(apiClient.get).mockResolvedValue({
      data: {
        window_days: 30,
        tools: [row({ tool_name: 'old_tool', call_count: 500, measured_count: 0 })],
      },
    } as never)

    wrap(<ResponseQualityPanel />)

    await waitFor(() =>
      expect(screen.getByText(/predate the result extractor/)).toBeInTheDocument(),
    )
    expect(screen.queryByText('old_tool')).not.toBeInTheDocument()
  })

  it('does not offer a self-correction count nobody produces', async () => {
    // The badge had one source: the stack-guidance model fallback, removed with the API-key
    // substrate (ADR-072). Self-correction still happens on the host agent substrate and is
    // shown on the document-source and ticket-source rows, where it HAS a producer. A header
    // badge reading 0 forever would be read as "nothing needed correcting".
    vi.mocked(apiClient.get).mockResolvedValue({
      data: { window_days: 30, tools: [row({ tool_name: 'get_stack_guidance' })] },
    } as never)

    wrap(<ResponseQualityPanel />)
    await waitFor(() => expect(screen.getByText(/Answer quality/)).toBeInTheDocument())
    expect(screen.queryByText(/self-corrected/)).not.toBeInTheDocument()
  })

  it('names a degraded answer separately from one that found nothing', async () => {
    // Different faults with different owners: "incomplete because a dependency was down" is not
    // "your query matched nothing" (AM-1.6.b-1).
    //
    // The word on screen is "incomplete", not the field name `degraded`. It is the same word the
    // agent-facing banner uses ("This answer is INCOMPLETE"), and one name per thing across the
    // whole flow is how a reader learns what it means in one place instead of three.
    vi.mocked(apiClient.get).mockResolvedValue({
      data: {
        window_days: 30,
        tools: [row({
          tool_name: 'brief_me_on', measured_count: 4, no_results_count: 4,
          results_measurable_count: 4, degraded_count: 2,
        })],
      },
    } as never)

    wrap(<ResponseQualityPanel />)
    // Twice on purpose: the inline mark on the row, and again in the totals line below the
    // table. Asserting both is what proves the summary is not a substitute for the mark.
    await waitFor(() => expect(screen.getAllByText(/2 incomplete/)).toHaveLength(2))
    expect(screen.getByText(/4\/4/)).toBeInTheDocument()
  })

  it('shows an em dash, not a zero, for a tool that reports no entry count', async () => {
    // AF-77. `write_task_note` answers every call successfully and has no results to find,
    // so its extractor reports no `entries` — and the column, which counts `entries == 0`,
    // could never move for it. Printing `0/12` there is the healthiest-looking cell on the
    // page for the tool nothing is known about.
    vi.mocked(apiClient.get).mockResolvedValue({
      data: {
        window_days: 30,
        tools: [row({
          tool_name: 'write_task_note', measured_count: 12,
          no_results_count: 0, results_measurable_count: 0,
        })],
      },
    } as never)

    wrap(<ResponseQualityPanel />)

    await waitFor(() => expect(screen.getByText('write_task_note')).toBeInTheDocument())
    expect(screen.queryByText(/0\/12/)).not.toBeInTheDocument()
    expect(screen.getAllByText('—').length).toBeGreaterThanOrEqual(1)
    expect(screen.getByText(/report no entry count/)).toBeInTheDocument()
  })

  it('divides by what could be measured, not by every measured answer', async () => {
    // The control case for the one above: a partial denominator is still a real rate.
    vi.mocked(apiClient.get).mockResolvedValue({
      data: {
        window_days: 30,
        tools: [row({
          tool_name: 'search_code', measured_count: 200,
          no_results_count: 10, results_measurable_count: 40,
        })],
      },
    } as never)

    wrap(<ResponseQualityPanel />)

    await waitFor(() => expect(screen.getByText('search_code')).toBeInTheDocument())
    expect(screen.getByText(/10\/40/)).toBeInTheDocument()
    expect(screen.getByText(/25%/)).toBeInTheDocument()
  })

  it('shows the errored and blank counts, which were computed and rendered nowhere', async () => {
    // AF-10: the rollup has counted these since AM-2.1 and the panel declared them in its
    // interface without ever putting them on screen.
    vi.mocked(apiClient.get).mockResolvedValue({
      data: {
        window_days: 30,
        tools: [row({ tool_name: 'brief_me_on', measured_count: 9, error_count: 3, empty_count: 1 })],
      },
    } as never)

    wrap(<ResponseQualityPanel />)
    await waitFor(() => expect(screen.getAllByText(/3 errored/)).toHaveLength(2))
    expect(screen.getAllByText(/1 blank/)).toHaveLength(2)
  })

  it('says how many of the errored calls raised rather than refused', async () => {
    // 2026-10-21: a raise (`success = false`) was counted nowhere — list_knowledge had 318 in
    // the window and the panel showed it with no error. Now errored counts both, and the raises
    // are named, because "the tool refused" and "the tool could not answer" are fixed differently.
    vi.mocked(apiClient.get).mockResolvedValue({
      data: {
        window_days: 30,
        tools: [
          row({ tool_name: 'list_knowledge', measured_count: 9, error_count: 4, raised_count: 3 }),
          row({ tool_name: 'get_ticket', measured_count: 9, error_count: 2 }),
        ],
      },
    } as never)

    wrap(<ResponseQualityPanel />)
    await waitFor(() => expect(screen.getByText('4 errored')).toBeInTheDocument())
    expect(screen.getByText('4 errored')).toHaveAttribute(
      'title', expect.stringMatching(/^3 raised an exception/),
    )
    expect(screen.getByText('2 errored')).not.toHaveAttribute('title')
    expect(screen.getByText(/6 errored \(3 of them raised an exception\)/)).toBeInTheDocument()
  })

  it('states the totals even when every axis is zero', async () => {
    // An inline mark appears only on a row that has something to report, so without the summary
    // a healthy window and an axis that never fires look identical. "0 blank" is a measurement.
    vi.mocked(apiClient.get).mockResolvedValue({
      data: {
        window_days: 30,
        tools: [row({ tool_name: 'brief_me_on', measured_count: 5 })],
      },
    } as never)

    wrap(<ResponseQualityPanel />)
    await waitFor(() =>
      expect(
        screen.getByText(/Across 5 measured answers: 0 incomplete, 0 errored, 0 blank/),
      ).toBeInTheDocument(),
    )
  })

  it('says so plainly when nothing has been measured at all', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({
      data: { window_days: 30, tools: [] },
    } as never)

    wrap(<ResponseQualityPanel />)
    await waitFor(() =>
      expect(screen.getByText(/No measured answers yet/)).toBeInTheDocument(),
    )
  })
})

describe('ResponseQualityPanel — follow-up rate (AM-4.1)', () => {
  beforeEach(() => {
    vi.mocked(apiClient.get).mockReset()
  })

  it('divides follow-ups by eligible searches, not by calls', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({
      data: {
        window_days: 30,
        followups_included: true,
        followup_pairs: [],
        tools: [
          row({
            tool_name: 'list_knowledge',
            call_count: 2465,
            measured_count: 361,
            searches_eligible: 300,
            searches_unmeasurable: 2100,
            followed_up: 120,
          }),
        ],
      },
    } as never)

    wrap(<ResponseQualityPanel />)
    // 120 of 300 eligible = 40%, never 120 of 2465 called.
    await waitFor(() =>
      expect(screen.getByText('40% followed up (120/300)')).toBeInTheDocument(),
    )
  })

  it('reports the coverage gap instead of implying the rate covers everything', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({
      data: {
        window_days: 30,
        followups_included: true,
        followup_pairs: [],
        tools: [
          row({ searches_eligible: 100, searches_unmeasurable: 900, followed_up: 10 }),
        ],
      },
    } as never)

    wrap(<ResponseQualityPanel />)
    await waitFor(() =>
      expect(screen.getByText(/could not be judged/)).toBeInTheDocument(),
    )
    expect(screen.getByText(/covers 10% of searches made/)).toBeInTheDocument()
  })

  it('shows an em dash, not a zero, for a tool that asks no questions', async () => {
    // A zero here would read as "measured, never followed up" for a tool that cannot
    // produce the metric at all.
    vi.mocked(apiClient.get).mockResolvedValue({
      data: {
        window_days: 30,
        followups_included: true,
        followup_pairs: [],
        tools: [row({ tool_name: 'store_knowledge', searches_eligible: 0 })],
      },
    } as never)

    wrap(<ResponseQualityPanel />)
    await waitFor(() => expect(screen.getByText('store_knowledge')).toBeInTheDocument())
    // Two em dashes on the row now: one per column that cannot be measured for this tool.
    expect(screen.getAllByText('—').length).toBeGreaterThanOrEqual(1)
    expect(screen.queryByText(/followed up \(/)).not.toBeInTheDocument()
  })

  it('claims "went elsewhere" only where overlap was actually knowable', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({
      data: {
        window_days: 30,
        followups_included: true,
        tools: [row({ searches_eligible: 380, followed_up: 128 })],
        followup_pairs: [
          pair({ followups: 116, disjoint_true: 82, disjoint_false: 34 }),
          pair({
            first_tool: 'search_code',
            second_tool: 'search_code',
            followups: 12,
            disjoint_unknown: 12,
          }),
        ],
      },
    } as never)

    wrap(<ResponseQualityPanel />)
    await waitFor(() => expect(screen.getByText(/82 elsewhere/)).toBeInTheDocument())
    // search_code records no identifiers (AM-2.2), so its overlap is unknown, never false.
    expect(screen.getByText(/overlap unknown/)).toBeInTheDocument()
  })

  it('distinguishes "not computed for this scope" from "no follow-ups"', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({
      data: {
        window_days: 30,
        followups_included: false,
        followup_pairs: [],
        tools: [row({ tool_name: 'search_code' })],
      },
    } as never)

    wrap(<ResponseQualityPanel />)
    await waitFor(() =>
      expect(screen.getByText(/not shown for a single project/)).toBeInTheDocument(),
    )
    expect(screen.queryByText(/followed up \(/)).not.toBeInTheDocument()
  })
})

describe('ResponseQualityPanel — how much of the aggregate can no longer move (AF-192)', () => {
  beforeEach(() => {
    vi.mocked(apiClient.get).mockReset()
  })

  const withFrozen = (frozen: number | undefined) => ({
    data: {
      window_days: 30,
      followups_included: true,
      followup_pairs: [],
      ...(frozen === undefined ? {} : { search_quality_frozen_days: frozen }),
      tools: [
        row({
          tool_name: 'list_knowledge',
          call_count: 100,
          measured_count: 100,
          searches_eligible: 50,
          followed_up: 20,
        }),
      ],
    },
  })

  it('says how many days are frozen, beside the rate they qualify', async () => {
    vi.mocked(apiClient.get).mockResolvedValue(withFrozen(4) as never)
    wrap(<ResponseQualityPanel />)
    await waitFor(() =>
      expect(screen.getByTestId('search-quality-frozen-note')).toBeInTheDocument(),
    )
    expect(screen.getByTestId('search-quality-frozen-note').textContent).toContain(
      '4 days are frozen',
    )
  })

  it('speaks singular for one day', async () => {
    vi.mocked(apiClient.get).mockResolvedValue(withFrozen(1) as never)
    wrap(<ResponseQualityPanel />)
    await waitFor(() =>
      expect(screen.getByTestId('search-quality-frozen-note').textContent).toContain(
        '1 day is frozen',
      ),
    )
  })

  it('says NOTHING when no day is frozen', async () => {
    // The control. A note that always shows would satisfy the two tests above and
    // tell every reader their numbers are stale when they are not.
    vi.mocked(apiClient.get).mockResolvedValue(withFrozen(0) as never)
    wrap(<ResponseQualityPanel />)
    await waitFor(() => expect(screen.getByText(/followed up/)).toBeInTheDocument())
    expect(screen.queryByTestId('search-quality-frozen-note')).toBeNull()
  })

  it('says nothing when the field never arrived', async () => {
    // An older server, or the field lost at a hop. Absence is not "zero frozen" —
    // but inventing a note would be worse than staying quiet, and the count is a
    // qualifier rather than the answer.
    vi.mocked(apiClient.get).mockResolvedValue(withFrozen(undefined) as never)
    wrap(<ResponseQualityPanel />)
    await waitFor(() => expect(screen.getByText(/followed up/)).toBeInTheDocument())
    expect(screen.queryByTestId('search-quality-frozen-note')).toBeNull()
  })
})

describe('ResponseQualityPanel — every measured row can be read, not only counted', () => {
  // 2026-09-29: report_impediment's refusals were counted into the "errored" total, and its
  // own row sat behind a "+27 more" that could not be opened — the per-tool number existed
  // and no operator could read it.
  beforeEach(() => {
    vi.mocked(apiClient.get).mockReset()
  })

  it('reveals the tools past the first fifteen', async () => {
    const tools = Array.from({ length: 16 }, (_, i) =>
      row({ tool_name: `tool_${String(i).padStart(2, '0')}`, no_results_count: 1 + (i % 5) }))
    tools.push(row({
      tool_name: 'report_impediment', measured_count: 3, error_count: 1,
      results_measurable_count: 0,
    }))
    vi.mocked(apiClient.get).mockResolvedValue({ data: { window_days: 30, tools } } as never)

    wrap(<ResponseQualityPanel />)
    await waitFor(() => expect(screen.getByText('Showing 15 of 17')).toBeInTheDocument())
    expect(screen.queryByText('report_impediment')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Show 2 more/ }))

    expect(screen.getByText('report_impediment')).toBeInTheDocument()
    expect(screen.getByText('1 errored')).toBeInTheDocument()
    expect(screen.queryByText('Showing 15 of 17')).not.toBeInTheDocument()
  })

  it('reveals the pairs past the first five', async () => {
    const pairs = Array.from({ length: 8 }, (_, i) =>
      pair({ first_tool: `first_${i}`, second_tool: 'grep_code', followups: 20 - i }))
    vi.mocked(apiClient.get).mockResolvedValue({
      data: {
        window_days: 30,
        followups_included: true,
        tools: [row({ searches_eligible: 100, followed_up: 50 })],
        followup_pairs: pairs,
      },
    } as never)

    wrap(<ResponseQualityPanel />)
    await waitFor(() => expect(screen.getByText('Showing 5 of 8')).toBeInTheDocument())
    expect(screen.queryByText(/first_7/)).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Show 3 more/ }))

    expect(screen.getByText(/first_7/)).toBeInTheDocument()
  })
})
