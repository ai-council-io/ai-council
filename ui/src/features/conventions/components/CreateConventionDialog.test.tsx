/**
 * The create dialog keeps what a person typed until the server has taken it.
 *
 * It used to close and clear the moment Create was clicked, before any answer arrived, and the
 * page gave the mutation no error handler — so a refused create (ADR-141: the name is already a
 * rule in this project) erased the person's text and said nothing at all. The convention "text a
 * person typed is not discarded until the server has taken it" is the rule this pins.
 *
 * The success test is the control: without it every assertion below would pass on a dialog that
 * simply never closes.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { CreateConventionDialog } from './CreateConventionDialog'
import type { SendResult } from '@/lib/send-result'

const NAME = 'Проверка: правило альфа'

function openAndFill() {
  fireEvent.click(screen.getByRole('button', { name: /create/i }))
  const dialog = screen.getByRole('dialog')
  fireEvent.change(within(dialog).getByLabelText('Name'), { target: { value: NAME } })
  fireEvent.change(within(dialog).getByLabelText('Description'), { target: { value: 'Текст правила' } })
  fireEvent.change(within(dialog).getByLabelText('Scope'), { target: { value: 'project' } })
  return dialog
}

function submit(dialog: HTMLElement) {
  fireEvent.click(within(dialog).getByRole('button', { name: 'Create' }))
}

describe('CreateConventionDialog', () => {
  it('keeps the text and shows the reason when the server refuses', async () => {
    const reason = `A convention named '${NAME}' already exists in this project`
    const onSubmit = vi.fn(async (): Promise<SendResult> => ({ ok: false, reason }))
    render(<CreateConventionDialog onSubmit={onSubmit} isPending={false} />)

    const dialog = openAndFill()
    submit(dialog)

    await waitFor(() => expect(within(dialog).getByRole('alert')).toHaveTextContent(reason))
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(within(dialog).getByLabelText('Name')).toHaveValue(NAME)
    expect(within(dialog).getByLabelText('Description')).toHaveValue('Текст правила')
  })

  it('closes and clears once the server has taken it', async () => {
    const onSubmit = vi.fn(async (): Promise<SendResult> => ({ ok: true }))
    render(<CreateConventionDialog onSubmit={onSubmit} isPending={false} />)

    submit(openAndFill())

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({ name: NAME, description: 'Текст правила', scope: 'project' }),
    )
    fireEvent.click(screen.getByRole('button', { name: /create/i }))
    expect(within(screen.getByRole('dialog')).getByLabelText('Name')).toHaveValue('')
  })

  it('forgets a previous refusal when the dialog is reopened', async () => {
    const onSubmit = vi.fn(async (): Promise<SendResult> => ({ ok: false, reason: 'taken' }))
    render(<CreateConventionDialog onSubmit={onSubmit} isPending={false} />)

    const dialog = openAndFill()
    submit(dialog)
    await waitFor(() => expect(within(dialog).getByRole('alert')).toBeInTheDocument())

    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    fireEvent.click(screen.getByRole('button', { name: /create/i }))
    expect(within(screen.getByRole('dialog')).queryByRole('alert')).toBeNull()
  })
})
