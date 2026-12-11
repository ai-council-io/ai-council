import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { AxiosError, type AxiosResponse } from 'axios'


const mockNavigate = vi.fn()
const mockMutate = vi.fn()
const mockToastSuccess = vi.fn()
const mockToastError = vi.fn()

let mutationState = {
  isPending: false,
}

vi.mock('react-router', () => ({
  useNavigate: () => mockNavigate,
}))

vi.mock('sonner', () => ({
  toast: {
    success: (...args: unknown[]) => mockToastSuccess(...args),
    error: (...args: unknown[]) => mockToastError(...args),
  },
}))

vi.mock('../api/use-delete-project', () => ({
  useDeleteProject: () => ({
    isPending: mutationState.isPending,
    mutate: mockMutate,
  }),
}))

import { ProjectDangerZone } from './ProjectDangerZone'

const project = { id: 'p-1', name: 'alpha' }

function openDialog() {
  // Two delete-project buttons exist after the dialog opens (zone + footer);
  // before that, only the zone button is rendered.
  const zoneButton = screen.getByRole('button', { name: /^Delete project$/i })
  fireEvent.click(zoneButton)
}

async function findDialogConfirm(): Promise<HTMLElement> {
  // Wait for the dialog input to mount before searching for the second
  // "Delete project" button (the destructive one in the dialog footer).
  await waitFor(() => screen.getByRole('textbox'))
  const buttons = screen.getAllByRole('button', { name: /^Delete project$/i })
  return buttons[buttons.length - 1]
}

function fillName(value: string) {
  const input = screen.getByRole('textbox') as HTMLInputElement
  fireEvent.change(input, { target: { value } })
}

describe('ProjectDangerZone', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mutationState = { isPending: false }
  })

  it('renders the danger zone with project name', () => {
    render(<ProjectDangerZone project={project} />)
    expect(screen.getByText('Danger Zone')).toBeInTheDocument()
    expect(screen.getByText('alpha')).toBeInTheDocument()
  })

  it('opens the dialog when delete is clicked', async () => {
    render(<ProjectDangerZone project={project} />)
    openDialog()
    expect(await waitFor(() => screen.getByRole('textbox'))).toBeInTheDocument()
  })

  it('calls mutate with correct payload when confirmed', async () => {
    render(<ProjectDangerZone project={project} />)
    openDialog()
    await waitFor(() => screen.getByRole('textbox'))
    fillName('alpha')

    const confirmBtn = await findDialogConfirm()
    fireEvent.click(confirmBtn)

    expect(mockMutate).toHaveBeenCalledTimes(1)
    expect(mockMutate).toHaveBeenCalledWith(
      { projectId: 'p-1', confirmName: 'alpha' },
      expect.objectContaining({
        onSuccess: expect.any(Function),
        onError: expect.any(Function),
      }),
    )
  })

  // ADR-180: the answer is 202 — the deletion is under way, not done.
  it('says the deletion started, and leaves the project for the list', async () => {
    mockMutate.mockImplementation((_args, opts) => opts.onSuccess())

    render(<ProjectDangerZone project={project} />)
    openDialog()
    await waitFor(() => screen.getByRole('textbox'))
    fillName('alpha')
    fireEvent.click(await findDialogConfirm())

    const [message, options] = mockToastSuccess.mock.calls[0]
    expect(message).toBe('Deleting alpha')
    expect(String(options?.description)).toMatch(/archived/i)
    expect(mockNavigate).toHaveBeenCalledWith('/')
  })

  it('says so, without a dialog, while the project is already being deleted', () => {
    render(
      <ProjectDangerZone
        project={{
          ...project,
          purge: { kind: 'delete', requested_at: null, requested_by: null, error: null },
        }}
      />,
    )
    expect(screen.getByRole('button', { name: /deleting/i })).toBeDisabled()
  })

  it('shows toast.error with backend detail on failure', async () => {
    const apiError = new AxiosError('Request failed with status code 409', 'ERR_BAD_REQUEST', undefined, undefined, {
      status: 409,
      data: { detail: 'the project is being cleared; wait for the clear to finish or fail' },
    } as AxiosResponse)
    mockMutate.mockImplementation((_args, opts) => opts.onError(apiError))

    render(<ProjectDangerZone project={project} />)
    openDialog()
    await waitFor(() => screen.getByRole('textbox'))
    fillName('alpha')
    fireEvent.click(await findDialogConfirm())

    expect(mockToastError).toHaveBeenCalledWith(
      'the project is being cleared; wait for the clear to finish or fail',
    )
    expect(mockNavigate).not.toHaveBeenCalled()
  })

  it('falls back to error.message when no detail', async () => {
    mockMutate.mockImplementation((_args, opts) => opts.onError(new Error('network down')))

    render(<ProjectDangerZone project={project} />)
    openDialog()
    await waitFor(() => screen.getByRole('textbox'))
    fillName('alpha')
    fireEvent.click(await findDialogConfirm())

    expect(mockToastError).toHaveBeenCalledWith('network down')
  })

  it('disables the zone button while a delete is in-flight', () => {
    mutationState = { isPending: true }
    render(<ProjectDangerZone project={project} />)
    const button = screen.getByRole('button', { name: /deleting/i })
    expect(button).toBeDisabled()
  })
})
