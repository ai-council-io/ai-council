import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { QualityFreshnessBanner } from './QualityFreshnessBanner'

const h = vi.hoisted(() => ({
  projectData: undefined as { last_batch_at?: string | null } | undefined,
  pending: false,
  mutate: vi.fn(),
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
}))

vi.mock('@/features/projects/api/use-project', () => ({
  useProject: () => ({ data: h.projectData }),
}))
vi.mock('@/features/analysis/api/use-start-analysis', () => ({
  useStartAnalysis: () => ({ mutate: h.mutate, isPending: h.pending }),
}))
vi.mock('sonner', () => ({
  toast: {
    success: (...a: unknown[]) => h.toastSuccess(...a),
    error: (...a: unknown[]) => h.toastError(...a),
  },
}))

function renderBanner(projectId: string | undefined = 'p-1') {
  const qc = new QueryClient()
  return render(
    <QueryClientProvider client={qc}>
      <QualityFreshnessBanner projectId={projectId} />
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  h.mutate.mockReset()
  h.toastSuccess.mockReset()
  h.toastError.mockReset()
  h.pending = false
  h.projectData = undefined
})

describe('QualityFreshnessBanner', () => {
  it('renders nothing without a projectId', () => {
    // Render with an explicit undefined projectId (not via renderBanner's
    // default, which would substitute 'p-1').
    const { container } = render(
      <QueryClientProvider client={new QueryClient()}>
        <QualityFreshnessBanner projectId={undefined} />
      </QueryClientProvider>,
    )
    expect(
      container.querySelector('[data-testid="quality-freshness-banner"]'),
    ).toBeNull()
  })

  it('shows "not yet analysed" when last_batch_at is null', () => {
    h.projectData = { last_batch_at: null }
    renderBanner()
    expect(screen.getByTestId('quality-freshness-asof').textContent).toContain(
      'not yet analysed',
    )
  })

  it('shows "Metrics as of" when last_batch_at is set', () => {
    h.projectData = { last_batch_at: '2026-05-28T03:00:00+00:00' }
    renderBanner()
    expect(screen.getByTestId('quality-freshness-asof').textContent).toContain(
      'Metrics as of',
    )
  })

  it('fires startAnalysis with project_id + success toast on Refresh click', () => {
    h.projectData = { last_batch_at: null }
    renderBanner()
    fireEvent.click(screen.getByTestId('quality-refresh-button'))
    expect(h.mutate).toHaveBeenCalledTimes(1)
    expect(h.mutate.mock.calls[0][0]).toEqual({ project_id: 'p-1' })
    // Invoke the onSuccess callback to verify the success toast wiring.
    const opts = h.mutate.mock.calls[0][1] as { onSuccess: () => void }
    opts.onSuccess()
    expect(h.toastSuccess).toHaveBeenCalled()
  })

  it('surfaces an error toast on refresh failure', () => {
    h.projectData = { last_batch_at: null }
    renderBanner()
    fireEvent.click(screen.getByTestId('quality-refresh-button'))
    const opts = h.mutate.mock.calls[0][1] as {
      onError: (e: unknown) => void
    }
    opts.onError(new Error('boom'))
    expect(h.toastError).toHaveBeenCalled()
  })

  it('disables the button and shows "Starting" while pending', () => {
    h.projectData = { last_batch_at: null }
    h.pending = true
    renderBanner()
    const btn = screen.getByTestId('quality-refresh-button') as HTMLButtonElement
    expect(btn.disabled).toBe(true)
    expect(btn.textContent).toContain('Starting')
  })
})
