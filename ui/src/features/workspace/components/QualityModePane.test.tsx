import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'

import { QualityModePane } from './QualityModePane'
import type { TaskAnalysisReportResponse, TaskAnalysisSmell } from '@/types/api'

// Mock the data hooks so we drive the pane's branches without a QueryClient
// or network. vi.hoisted so the factories can see the captured fns.
const {
  mockUseTaskAnalysisReport, mockUseRunTaskAnalysis, mockToastError,
} = vi.hoisted(() => ({
  mockUseTaskAnalysisReport: vi.fn(),
  mockUseRunTaskAnalysis: vi.fn(),
  mockToastError: vi.fn(),
}))

vi.mock('@/features/workspace/api/use-task-analysis', () => ({
  useTaskAnalysisReport: (...args: unknown[]) => mockUseTaskAnalysisReport(...args),
  useRunTaskAnalysis: () => mockUseRunTaskAnalysis(),
}))

vi.mock('sonner', () => ({
  toast: { error: mockToastError, success: vi.fn(), info: vi.fn() },
}))


function smell(over: Partial<TaskAnalysisSmell> = {}): TaskAnalysisSmell {
  return {
    smell_type: 'god_class', severity: 'high', category: 'design',
    description: 'x', entity_fqn: 'p::class/Foo', file_path: 'src/foo.py',
    ...over,
  }
}

function makeReport(
  over: Partial<TaskAnalysisReportResponse> = {},
): TaskAnalysisReportResponse {
  return {
    task_id: 't-1', status: 'completed', project_id: 'p-1',
    head_sha: 'abc1234deadbeef',
    base_commit: 'base0', generated_at: '2026-05-29T00:00:00+00:00',
    computed_at: '2026-05-29T00:01:00+00:00',
    report: { summary: { smells: 4, files: 12 } },
    delta: {
      added: [], resolved: [], unchanged_count: 3,
      main_smell_count: 4, task_smell_count: 4, delta_available: true,
    },
    ...over,
  }
}

function setup(
  data: TaskAnalysisReportResponse | null,
  opts: {
    isLoading?: boolean; isError?: boolean; error?: Error
    runMutate?: ReturnType<typeof vi.fn>; runPending?: boolean
  } = {},
) {
  const runMutate = opts.runMutate ?? vi.fn()
  mockUseTaskAnalysisReport.mockReturnValue({
    data, isLoading: opts.isLoading ?? false,
    isError: opts.isError ?? false, error: opts.error,
  })
  mockUseRunTaskAnalysis.mockReturnValue({
    mutate: runMutate, isPending: opts.runPending ?? false,
  })
  return { runMutate }
}

beforeEach(() => {
  vi.clearAllMocks()
})


describe('QualityModePane', () => {
  it('renders the idle empty state when no analysis has run', () => {
    setup(null)
    render(<QualityModePane taskId="t-1" active />)
    expect(screen.getByTestId('quality-idle')).toBeInTheDocument()
    expect(screen.getByTestId('quality-status-pill')).toHaveTextContent(/no analysis/i)
    expect(screen.getByTestId('quality-run-btn')).toHaveTextContent(/run analysis/i)
  })

  it('fires the run mutation with the task id on click', () => {
    const { runMutate } = setup(null)
    render(<QualityModePane taskId="t-1" active />)
    fireEvent.click(screen.getByTestId('quality-run-btn'))
    expect(runMutate).toHaveBeenCalledTimes(1)
    expect(runMutate.mock.calls[0][0]).toEqual({ task_id: 't-1' })
  })

  it('renders the launch round-trip as running', () => {
    setup(null, { runPending: true })
    render(<QualityModePane taskId="t-1" active />)
    expect(screen.getByTestId('quality-running')).toBeInTheDocument()
    expect(screen.getByTestId('quality-status-pill')).toHaveTextContent(/analyzing/i)
  })

  it('shows failure (not a spinner) when the workflow fails after a run', () => {
    // KI-13 regression: a failed workflow must surface as an error and STOP
    // the spinner, even though a run was triggered (baseline set). Before the
    // fix the spinner spun forever (computed_at never changed).
    setup(makeReport({ status: 'failed', computed_at: 'c-fail' }))
    render(<QualityModePane taskId="t-1" active />)
    // Simulate the user having triggered the run (sets the running baseline)…
    fireEvent.click(screen.getByTestId('quality-run-btn'))
    // …but the polled GET reports the workflow failed → failure UI, no spinner.
    expect(screen.getByTestId('quality-failed')).toBeInTheDocument()
    expect(screen.queryByTestId('quality-running')).not.toBeInTheDocument()
    expect(screen.getByTestId('quality-status-pill')).toHaveTextContent(/failed/i)
    // Re-run is offered (button enabled, not stuck in "analyzing…").
    expect(screen.getByTestId('quality-run-btn')).toHaveTextContent(/re-run/i)
  })

  it('renders introduced smells in destructive tone', () => {
    setup(makeReport({
      delta: {
        added: [smell({ smell_type: 'long_method', entity_fqn: 'p::fn/Bar' })],
        resolved: [], unchanged_count: 2,
        main_smell_count: 2, task_smell_count: 3, delta_available: true,
      },
    }))
    render(<QualityModePane taskId="t-1" active />)
    expect(screen.getByTestId('quality-introduced')).toBeInTheDocument()
    expect(screen.getByText('long_method')).toBeInTheDocument()
    expect(screen.getByText('p::fn/Bar')).toBeInTheDocument()
    expect(screen.getByTestId('quality-status-pill')).toHaveTextContent(/1 introduced/i)
    // Re-run label once a report exists.
    expect(screen.getByTestId('quality-run-btn')).toHaveTextContent(/re-run/i)
  })

  it('renders resolved smells and a clean-vs-introduced status', () => {
    setup(makeReport({
      delta: {
        added: [], resolved: [smell({ smell_type: 'dup_code' })],
        unchanged_count: 1, main_smell_count: 2, task_smell_count: 1,
        delta_available: true,
      },
    }))
    render(<QualityModePane taskId="t-1" active />)
    expect(screen.getByTestId('quality-resolved')).toBeInTheDocument()
    expect(screen.getByText('dup_code')).toBeInTheDocument()
    expect(screen.getByTestId('quality-status-pill')).toHaveTextContent(/1 resolved/i)
  })

  it('shows the clean state when delta is available with no changes', () => {
    setup(makeReport()) // added/resolved both empty, available
    render(<QualityModePane taskId="t-1" active />)
    expect(screen.getByTestId('quality-clean')).toBeInTheDocument()
    expect(screen.getByTestId('quality-status-pill')).toHaveTextContent(/clean/i)
  })

  it('flags delta-unavailable distinctly', () => {
    setup(makeReport({
      delta: {
        added: [], resolved: [], unchanged_count: 0,
        main_smell_count: 0, task_smell_count: 2, delta_available: false,
      },
    }))
    render(<QualityModePane taskId="t-1" active />)
    expect(screen.getByTestId('quality-delta-unavailable')).toBeInTheDocument()
    expect(screen.getByTestId('quality-status-pill')).toHaveTextContent(/delta unavailable/i)
  })

  it('renders the report summary counts', () => {
    setup(makeReport())
    render(<QualityModePane taskId="t-1" active />)
    const summary = screen.getByTestId('quality-report-summary')
    expect(summary).toHaveTextContent(/smells/i)
    expect(summary).toHaveTextContent('4')
  })

  it('renders an error state when the report read fails', () => {
    setup(null, { isError: true, error: new Error('boom') })
    render(<QualityModePane taskId="t-1" active />)
    expect(screen.getByTestId('quality-error')).toHaveTextContent(/boom/)
  })

  it('passes runBaseline=null to the query before any run', () => {
    setup(null)
    render(<QualityModePane taskId="t-1" active />)
    // First positional arg is taskId, second is the options object.
    const opts = mockUseTaskAnalysisReport.mock.calls[0][1]
    expect(opts).toMatchObject({ enabled: true, runBaseline: null })
  })

  it('does not leak a running state across task navigation', () => {
    // The route is tasks/:id with no remount key, so the instance (and its
    // run-baseline state) is reused when the task changes. A run started on
    // task A must NOT make task B's pane read "analyzing".
    const { runMutate } = setup(null) // no report → empty baseline on run
    const { rerender } = render(<QualityModePane taskId="t-a" active />)
    fireEvent.click(screen.getByTestId('quality-run-btn'))
    expect(runMutate).toHaveBeenCalledWith({ task_id: 't-a' }, expect.anything())

    // Same instance, different task, still no report (404→null).
    rerender(<QualityModePane taskId="t-b" active />)
    // B must show idle, not the running state leaked from A.
    expect(screen.getByTestId('quality-idle')).toBeInTheDocument()
    expect(screen.getByTestId('quality-status-pill')).toHaveTextContent(/no analysis/i)
    // And the query for B is invoked with a null baseline (A's baseline ignored).
    const lastOpts =
      mockUseTaskAnalysisReport.mock.calls[mockUseTaskAnalysisReport.mock.calls.length - 1][1]
    expect(lastOpts).toMatchObject({ runBaseline: null })
  })
})
