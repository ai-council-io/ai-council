/**
 * The create dialog keeps what a person typed until the server has taken it.
 *
 * Same defect as the convention dialog beside it, found while fixing that one (ADR-141): the
 * dialog closed and cleared on click, before any answer, and the page gave the mutation no error
 * handler. For knowledge the loss is larger — a Mermaid body the server refuses (ADR-054: it is
 * validated at write) is exactly the long text a person does not want to type twice.
 *
 * The success test is the control: without it the refusal assertions would pass on a dialog that
 * never closes at all.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { CreateKnowledgeDialog } from './CreateKnowledgeDialog'
import type { SendResult } from '@/lib/send-result'

const TITLE = 'Поток approve для черновика'
const BODY = 'graph TD\n  A[Черновик] --> B[Одобрен]'

function openAndFill() {
  fireEvent.click(screen.getByRole('button', { name: /create/i }))
  const dialog = screen.getByRole('dialog')
  fireEvent.change(within(dialog).getByLabelText('Title'), { target: { value: TITLE } })
  fireEvent.change(within(dialog).getByLabelText('Content'), { target: { value: BODY } })
  return dialog
}

function submit(dialog: HTMLElement) {
  fireEvent.click(within(dialog).getByRole('button', { name: 'Create' }))
}

describe('CreateKnowledgeDialog', () => {
  it('keeps the text and shows the reason when the server refuses', async () => {
    const reason = 'line 2: Parse error on line 2'
    const onSubmit = vi.fn(async (): Promise<SendResult> => ({ ok: false, reason }))
    render(<CreateKnowledgeDialog onSubmit={onSubmit} isPending={false} />)

    const dialog = openAndFill()
    submit(dialog)

    await waitFor(() => expect(within(dialog).getByRole('alert')).toHaveTextContent(reason))
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(within(dialog).getByLabelText('Title')).toHaveValue(TITLE)
    expect(within(dialog).getByLabelText('Content')).toHaveValue(BODY)
  })

  it('closes and clears once the server has taken it', async () => {
    const onSubmit = vi.fn(async (): Promise<SendResult> => ({ ok: true }))
    render(<CreateKnowledgeDialog onSubmit={onSubmit} isPending={false} />)

    submit(openAndFill())

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ title: TITLE, content: BODY }))
    fireEvent.click(screen.getByRole('button', { name: /create/i }))
    expect(within(screen.getByRole('dialog')).getByLabelText('Title')).toHaveValue('')
  })
})
