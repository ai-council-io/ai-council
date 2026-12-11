import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { CreateProjectDialog } from './CreateProjectDialog'

// Code-less create (ADR-046, M6.2): the directory is optional — name alone
// creates a repository-less project; picking a directory keeps the legacy
// "project + first local repo" behaviour.

const mutateAsync = vi.fn().mockResolvedValue({ id: 'p-new' })

vi.mock('../api/use-create-project', () => ({
  useCreateProject: () => ({ mutateAsync, isPending: false }),
}))

vi.mock('../api/use-directories', () => ({
  useDirectories: () => ({
    data: { directories: [{ name: 'shop', path: '/projects/shop' }] },
    isLoading: false,
  }),
}))

vi.mock('react-router', () => ({
  useNavigate: () => vi.fn(),
}))

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}))

function renderDialog() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={client}>
      <CreateProjectDialog open onOpenChange={() => {}} />
    </QueryClientProvider>,
  )
}

describe('CreateProjectDialog', () => {
  it('creates a code-less project from a name alone', async () => {
    renderDialog()
    fireEvent.change(screen.getByLabelText(/project name/i), {
      target: { value: 'kb-only' },
    })
    const submit = screen.getByRole('button', { name: /create without code/i })
    expect(submit).toBeEnabled()
    fireEvent.click(submit)
    await waitFor(() => expect(mutateAsync).toHaveBeenCalled())
    expect(mutateAsync).toHaveBeenCalledWith(
      expect.not.objectContaining({ repository_url: expect.anything() }),
    )
    expect(mutateAsync).toHaveBeenCalledWith(
      expect.objectContaining({ name: 'kb-only' }),
    )
  })

  it('keeps the project+repo flow when a directory is picked', async () => {
    renderDialog()
    fireEvent.click(screen.getByRole('button', { name: 'shop' }))
    // Name auto-fills from the directory; button label flips.
    const submit = screen.getByRole('button', { name: /create project/i })
    fireEvent.click(submit)
    await waitFor(() => expect(mutateAsync).toHaveBeenCalled())
    expect(mutateAsync).toHaveBeenCalledWith(
      expect.objectContaining({
        name: 'shop',
        repository_url: '/projects/shop',
      }),
    )
  })
})
