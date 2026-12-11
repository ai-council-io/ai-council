import { describe, expect, it, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const answer = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock('@/lib/api-client', () => ({ apiClient: { get: answer.get } }))

import { NamedTrackers } from './NamedTrackers'

// The trackers offered are the ones the server names (ADR-230): an open build reads GitHub
// issues only, and offering Jira or Redmine there would offer a form the server refuses.
function renderNamed() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <NamedTrackers>{(spec) => <span data-testid="tracker">{spec.displayName}</span>}</NamedTrackers>
    </QueryClientProvider>,
  )
}

const offered = () => screen.queryAllByTestId('tracker').map((el) => el.textContent)

describe('NamedTrackers', () => {
  beforeEach(() => answer.get.mockReset())

  it('offers only what the server names', async () => {
    answer.get.mockResolvedValue({ data: { providers: ['github'] } })
    renderNamed()
    await waitFor(() => expect(offered()).toEqual(['GitHub']))
    expect(answer.get).toHaveBeenCalledWith('/auth/ticketing/providers')
  })

  it('offers every tracker a build names, in the server’s order', async () => {
    answer.get.mockResolvedValue({ data: { providers: ['jira', 'github', 'redmine'] } })
    renderNamed()
    await waitFor(() => expect(offered()).toEqual(['Jira', 'GitHub', 'Redmine']))
  })

  it('leaves out a key this UI has no spec for', async () => {
    answer.get.mockResolvedValue({ data: { providers: ['youtrack', 'github'] } })
    renderNamed()
    await waitFor(() => expect(offered()).toEqual(['GitHub']))
  })

  it('offers nothing while the answer is on its way', async () => {
    let arrive: (value: unknown) => void = () => {}
    answer.get.mockReturnValue(new Promise((resolve) => { arrive = resolve }))
    renderNamed()
    expect(offered()).toEqual([])
    expect(screen.getByText(/reading which trackers/i)).toBeInTheDocument()
    arrive({ data: { providers: ['github'] } })
    await waitFor(() => expect(offered()).toEqual(['GitHub']))
  })

  it('says so when the server does not answer, and asks again on retry', async () => {
    answer.get.mockRejectedValueOnce(new Error('503'))
    renderNamed()
    expect(await screen.findByRole('alert')).toHaveTextContent(/could not learn which trackers/i)
    expect(offered()).toEqual([])
    answer.get.mockResolvedValue({ data: { providers: ['github'] } })
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(offered()).toEqual(['GitHub']))
  })
})
