import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import type { ContextDeliveryLimits } from '@/types/api'
import { ContextDeliveryForm } from './ContextDeliveryForm'
import { NO_LIMITS, formatChars } from '../lib/context-delivery'

function group(name: string) {
  return screen.getByRole('radiogroup', { name })
}

function choose(name: string, mode: 'No limit' | 'Limit' | 'Off') {
  fireEvent.click(within(group(name)).getByRole('radio', { name: mode }))
}

function renderForm(value: ContextDeliveryLimits = NO_LIMITS, editable = true) {
  const onSave = vi.fn()
  render(
    <ContextDeliveryForm
      value={value}
      editable={editable}
      saving={false}
      onSave={onSave}
      readOnlyNote={<p>Needs the grant</p>}
    />,
  )
  return onSave
}

describe('ContextDeliveryForm (ADR-149)', () => {
  it('shows no limits as the default, and what that means in numbers', () => {
    renderForm()
    for (const name of ['Rules with every prompt', 'Knowledge for a file', 'Whole session']) {
      expect(within(group(name)).getByRole('radio', { name: 'No limit' }))
        .toHaveAttribute('aria-checked', 'true')
    }
    expect(screen.getByTestId('hint-rules_per_prompt')).toHaveTextContent('8 000')
    const worst = screen.getByTestId('context-delivery-worst-case')
    expect(worst).toHaveTextContent('up to 8 000')
    expect(worst).toHaveTextContent('No cap')
    // Nothing changed yet, so there is nothing to save.
    expect(screen.getByRole('button', { name: 'Save limits' })).toBeDisabled()
  })

  it('saves exactly what was chosen: a preset, an off switch, the rest untouched', () => {
    const onSave = renderForm()
    choose('Rules with every prompt', 'Limit')
    // The preset's name comes from the same formatter the page prints counts with.
    fireEvent.click(screen.getByRole('button', { name: formatChars(4000) }))
    choose('Knowledge for a file', 'Off')
    fireEvent.click(screen.getByRole('button', { name: 'Save limits' }))
    expect(onSave).toHaveBeenCalledWith({
      ...NO_LIMITS, rules_per_prompt: 4000, file_knowledge: 0,
    })
  })

  it('refuses a limit no channel can honour before anything is sent', () => {
    const onSave = renderForm()
    choose('Whole session', 'Limit')
    const input = screen.getByLabelText('Whole session, characters')
    fireEvent.change(input, { target: { value: '300' } })
    expect(screen.getByRole('alert')).toHaveTextContent('at least 500')
    expect(screen.getByRole('button', { name: 'Save limits' })).toBeDisabled()
    fireEvent.change(input, { target: { value: '120000' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save limits' }))
    expect(onSave).toHaveBeenCalledWith({ ...NO_LIMITS, session_total: 120000 })
  })

  it('reads a stored limit back as a limit, and discarding restores it', () => {
    renderForm({ ...NO_LIMITS, file_conventions: 3000 })
    expect(screen.getByLabelText('Rules for a file, characters')).toHaveValue('3000')
    choose('Rules for a file', 'Off')
    fireEvent.click(screen.getByRole('button', { name: 'Discard changes' }))
    expect(within(group('Rules for a file')).getByRole('radio', { name: 'Limit' }))
      .toHaveAttribute('aria-checked', 'true')
  })

  it('the session total caps every figure above it', () => {
    renderForm({ ...NO_LIMITS, file_conventions: 3000, session_total: 5000 })
    const worst = screen.getByTestId('context-delivery-worst-case')
    expect(worst).toHaveTextContent('up to 5 000')
    expect(worst).not.toHaveTextContent('No cap')
  })

  it('read-only shows the values, offers no change and says why', () => {
    renderForm({ ...NO_LIMITS, rules_per_prompt: 2000 }, false)
    for (const radio of within(group('Rules with every prompt')).getAllByRole('radio')) {
      expect(radio).toBeDisabled()
    }
    expect(screen.getByLabelText('Rules with every prompt, characters')).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'Save limits' })).toBeNull()
    expect(screen.getByText('Needs the grant')).toBeInTheDocument()
  })
})

describe('ContextDeliveryForm — the redelivery window (ADR-157)', () => {
  const WINDOW = 'Knowledge already sent'

  function chooseWindow(mode: 'Installation' | 'Minutes' | 'Every time') {
    fireEvent.click(within(group(WINDOW)).getByRole('radio', { name: mode }))
  }

  it("defaults to the installation's window and says what that is", () => {
    renderForm()
    expect(within(group(WINDOW)).getByRole('radio', { name: 'Installation' }))
      .toHaveAttribute('aria-checked', 'true')
    expect(screen.getByTestId('hint-knowledge_redelivery_minutes')).toHaveTextContent('20 minutes')
  })

  it('keeps the window when another limit is saved', () => {
    // The whole object is written on save: a window missing from it would be reset to the
    // installation's without the person having touched it.
    const onSave = renderForm({ ...NO_LIMITS, knowledge_redelivery_minutes: 90 })
    choose('Rules with every prompt', 'Limit')
    fireEvent.click(screen.getByRole('button', { name: formatChars(4000) }))
    fireEvent.click(screen.getByRole('button', { name: 'Save limits' }))
    expect(onSave).toHaveBeenCalledWith({
      ...NO_LIMITS, rules_per_prompt: 4000, knowledge_redelivery_minutes: 90,
    })
  })

  it('takes whole minutes up to a day and refuses the rest before anything is sent', () => {
    const onSave = renderForm()
    chooseWindow('Minutes')
    const input = screen.getByLabelText(`${WINDOW}, minutes`)
    fireEvent.change(input, { target: { value: '1441' } })
    expect(screen.getByRole('alert')).toHaveTextContent('at most')
    expect(screen.getByRole('button', { name: 'Save limits' })).toBeDisabled()
    fireEvent.change(input, { target: { value: '0' } })
    expect(screen.getByRole('alert')).toHaveTextContent('Every time')
    fireEvent.click(screen.getByRole('button', { name: '60 min' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save limits' }))
    expect(onSave).toHaveBeenCalledWith({ ...NO_LIMITS, knowledge_redelivery_minutes: 60 })
  })

  it('"Every time" saves 0 and the installation choice saves nothing', () => {
    const onSave = renderForm({ ...NO_LIMITS, knowledge_redelivery_minutes: 90 })
    chooseWindow('Every time')
    fireEvent.click(screen.getByRole('button', { name: 'Save limits' }))
    expect(onSave).toHaveBeenLastCalledWith({ ...NO_LIMITS, knowledge_redelivery_minutes: 0 })
    chooseWindow('Installation')
    fireEvent.click(screen.getByRole('button', { name: 'Save limits' }))
    expect(onSave).toHaveBeenLastCalledWith({ ...NO_LIMITS, knowledge_redelivery_minutes: null })
  })
})
