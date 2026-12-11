import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { CheckpointDeliveryPanel } from './CheckpointDeliveryPanel'
import { apiClient } from '@/lib/api-client'

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: vi.fn() },
}))

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <CheckpointDeliveryPanel />
    </QueryClientProvider>,
  )
}

describe('CheckpointDeliveryPanel', () => {
  beforeEach(() => {
    vi.mocked(apiClient.get).mockReset()
  })

  it('shows both counts and the rate between them', async () => {
    // The shape the hook log measured on 2026-10-15: 3 delivered, 9 missed.
    vi.mocked(apiClient.get).mockResolvedValue({
      data: { delivered: 3, missed: 9, window_days: 30, measured: true },
    })

    renderPanel()

    await waitFor(() => {
      expect(screen.getByTestId('checkpoint-delivered')).toHaveTextContent('3')
    })
    expect(screen.getByTestId('checkpoint-missed')).toHaveTextContent('9')
    // 9 of 12, not 9 of 9: the denominator is the sum.
    expect(screen.getByTestId('checkpoint-miss-rate')).toHaveTextContent('75%')
    expect(screen.getByText(/75% missed \(9\/12\)/)).toBeInTheDocument()
  })

  it('renders an em dash, never 0%, when no checkpoint fired', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({
      data: { delivered: 0, missed: 0, window_days: 7, measured: true },
    })

    renderPanel()

    await waitFor(() => {
      expect(screen.getByTestId('checkpoint-miss-rate')).toHaveTextContent('—')
    })
    // A zero here would read as "checked, all arriving" — the defect the tri-state rule names.
    expect(screen.getByTestId('checkpoint-miss-rate')).not.toHaveTextContent('0%')
    expect(screen.getByTestId('checkpoint-miss-rate')).toHaveAttribute(
      'title',
      expect.stringContaining('no rate to compute'),
    )
  })

  it('says when this view was not asked about any tenant', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({
      data: { delivered: 0, missed: 0, window_days: 30, measured: false },
    })

    renderPanel()

    await waitFor(() => {
      expect(screen.getByText(/Switch to a company/)).toBeInTheDocument()
    })
    // The control: the ordinary sentence must NOT be the one shown here, or "nobody was asked"
    // and "nothing failed" read the same.
    expect(screen.queryByText(/fetched by the Stop hook/)).not.toBeInTheDocument()
  })
})
