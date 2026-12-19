import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { ConfirmDialog } from './confirm-dialog'

it('leaves Enter to the focused button, including Cancel', () => {
  const confirm = vi.fn()
  const change = vi.fn()
  render(<ConfirmDialog open onOpenChange={change} title="Delete entry?" description="Move the entry to the trash." onConfirm={confirm} />)
  const cancel = screen.getByRole('button', { name: 'Cancel' })
  cancel.focus()
  // jsdom does not synthesize the native button click after an unhandled Enter.
  if (fireEvent.keyDown(cancel, { key: 'Enter' })) cancel.click()
  expect(confirm).not.toHaveBeenCalled()
  expect(change).toHaveBeenCalledWith(false)
  screen.getByRole('button', { name: 'Delete' }).click()
  expect(confirm).toHaveBeenCalledOnce()
})
