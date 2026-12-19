import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'

import { apiClient } from '@/lib/api-client'
import { ForgePreflightPanel } from './ForgePreflightPanel'

vi.mock('@/lib/api-client', () => ({ apiClient: { post: vi.fn() } }))

it('runs on demand and replaces an incomplete report on every retry', async () => {
  const post = vi.mocked(apiClient.post)
  const data = { checked_at: '2026-12-16T12:00:00Z', complete: false, issues: ['legacy_gitlab'] }
  const checks = ['api', 'web'].map(role => ({
    role, host: 'git.test', provider: 'gitlab', verdict: 'internal', refused_ip: '10.0.0.1',
  }))
  post.mockResolvedValueOnce({ data: { ...data, checks } })
    .mockResolvedValueOnce({ data: {
      ...data, complete: true, issues: [], checks: checks.map(row => ({ ...row, verdict: 'allowed', refused_ip: '' })),
    } })
    .mockRejectedValueOnce(new Error('offline'))
  render(<QueryClientProvider client={new QueryClient()}><ForgePreflightPanel /></QueryClientProvider>)
  expect(post).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('Check forge hosts'))
  expect(await screen.findByText(/Incomplete check/)).toBeVisible()
  expect(screen.getByText('git.test → 10.0.0.1')).toBeVisible()
  expect(screen.getByText('gitlab · API + WEB')).toBeVisible()
  fireEvent.click(screen.getByText('Check again'))
  expect(await screen.findByText('Allowed by policy')).toBeVisible()
  expect(screen.queryByText(/10\.0\.0\.1/)).toBeNull()
  fireEvent.click(screen.getByText('Check again'))
  expect(await screen.findByRole('alert')).toHaveTextContent('Could not check')
  expect(screen.queryByText('Allowed by policy')).toBeNull()
})
