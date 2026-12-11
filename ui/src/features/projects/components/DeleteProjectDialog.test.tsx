import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { DeleteProjectDialog } from './DeleteProjectDialog'

function setup(overrides: Partial<React.ComponentProps<typeof DeleteProjectDialog>> = {}) {
  const onConfirm = vi.fn()
  const onOpenChange = vi.fn()
  const props: React.ComponentProps<typeof DeleteProjectDialog> = {
    open: true,
    onOpenChange,
    projectName: 'my-project',
    isPending: false,
    onConfirm,
    ...overrides,
  }
  const utils = render(<DeleteProjectDialog {...props} />)
  return { onConfirm, onOpenChange, ...utils }
}

function typeInto(input: HTMLInputElement, value: string) {
  fireEvent.change(input, { target: { value } })
}

describe('DeleteProjectDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('renders the project name in monospace for copy', () => {
    setup({ projectName: 'acme/foo' })
    expect(screen.getByText('acme/foo')).toBeInTheDocument()
  })

  it('confirm button is disabled until exact name typed', () => {
    const { onConfirm } = setup({ projectName: 'alpha' })
    const button = screen.getByRole('button', { name: /^Delete project$/i })
    expect(button).toBeDisabled()

    const input = screen.getByRole('textbox') as HTMLInputElement

    typeInto(input, 'alph')
    expect(button).toBeDisabled()

    typeInto(input, 'alpha')
    expect(button).not.toBeDisabled()

    fireEvent.click(button)
    expect(onConfirm).toHaveBeenCalledWith('alpha')
    expect(onConfirm).toHaveBeenCalledTimes(1)
  })

  it('match comparison is case-sensitive', () => {
    const { onConfirm } = setup({ projectName: 'MyProject' })
    const input = screen.getByRole('textbox') as HTMLInputElement
    const button = screen.getByRole('button', { name: /^Delete project$/i })

    typeInto(input, 'myproject')
    expect(button).toBeDisabled()
    expect(onConfirm).not.toHaveBeenCalled()
  })

  it('Enter inside the input does NOT submit', () => {
    const { onConfirm } = setup({ projectName: 'alpha' })
    const input = screen.getByRole('textbox') as HTMLInputElement
    typeInto(input, 'alpha')
    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' })
    expect(onConfirm).not.toHaveBeenCalled()
    // Click still fires it.
    fireEvent.click(screen.getByRole('button', { name: /^Delete project$/i }))
    expect(onConfirm).toHaveBeenCalledOnce()
  })

  it('cancel button calls onOpenChange(false)', () => {
    const { onOpenChange } = setup()
    fireEvent.click(screen.getByRole('button', { name: /cancel/i }))
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })

  it('shows pending state and disables confirm + cancel', () => {
    setup({ projectName: 'alpha', isPending: true })
    const button = screen.getByRole('button', { name: /deleting/i })
    expect(button).toBeDisabled()
    expect(screen.getByRole('button', { name: /cancel/i })).toBeDisabled()
  })

  it('input is auto-focused and cleared on each open', async () => {
    const onConfirm = vi.fn()
    const { rerender } = render(
      <DeleteProjectDialog
        open={true}
        onOpenChange={vi.fn()}
        projectName="alpha"
        onConfirm={onConfirm}
      />,
    )
    const input = screen.getByRole('textbox') as HTMLInputElement
    await waitFor(() => expect(input).toHaveFocus(), { timeout: 200 })

    typeInto(input, 'something')
    expect(input.value).toBe('something')

    rerender(
      <DeleteProjectDialog
        open={false}
        onOpenChange={vi.fn()}
        projectName="alpha"
        onConfirm={onConfirm}
      />,
    )
    rerender(
      <DeleteProjectDialog
        open={true}
        onOpenChange={vi.fn()}
        projectName="alpha"
        onConfirm={onConfirm}
      />,
    )
    const reopened = screen.getByRole('textbox') as HTMLInputElement
    await waitFor(() => expect(reopened.value).toBe(''), { timeout: 200 })
  })

  // ADR-180: nothing someone wrote is lost — say so where the decision is made.
  it('tells the admin the knowledge and conventions are archived first', () => {
    render(
      <DeleteProjectDialog open onOpenChange={() => {}} projectName="alpha" onConfirm={() => {}} />,
    )
    expect(screen.getByText(/archived/i)).toBeInTheDocument()
  })
})
