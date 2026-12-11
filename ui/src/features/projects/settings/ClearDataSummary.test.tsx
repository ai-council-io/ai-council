import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'

import { ClearDataSummary } from './ClearDataSummary'
import type { ProjectClearOutcome } from '@/types/api'

/**
 * The receipt of the last finished clear (ADR-180), read from the project.
 *
 * A clear runs in the background now, so this is the only place a person sees what it did —
 * and above all that what people wrote was KEPT, which is what the button promises. Three states
 * per figure must stay apart: a count, a real `0`, and a field the wire did not carry (an older
 * gateway, a schema that dropped it), which renders `—` and never a number. The last one once
 * reached `Intl.NumberFormat` as `undefined` and printed **NaN** labelled "removed"
 * (`knowledge/note/8c14d48b0e2d41e4b7208db2394ab68f`), so the fixtures below can leave a key OUT.
 */

function outcome(over: Partial<ProjectClearOutcome> = {}): ProjectClearOutcome {
  return {
    finished_at: '2026-09-28T14:02:00+00:00',
    requested_by: 'admin-1',
    nodes_deleted: 289_731,
    nodes_kept: 2_917,
    nodes_kept_authored: 2_693,
    points_deleted: 41_022,
    ...over,
  }
}

function without(key: keyof ProjectClearOutcome): ProjectClearOutcome {
  const partial: Partial<ProjectClearOutcome> = outcome()
  delete partial[key]
  return partial as ProjectClearOutcome
}

describe('ClearDataSummary', () => {
  it('reports what was removed and what was kept', () => {
    render(<ClearDataSummary outcome={outcome()} />)
    expect(screen.getByTestId('cleared-nodes-figure')).toHaveTextContent('289,731')
    expect(screen.getByTestId('cleared-points-figure')).toHaveTextContent('41,022')
    expect(screen.getByTestId('kept-nodes-figure')).toHaveTextContent('2,917')
    expect(screen.getByTestId('kept-authored-figure')).toHaveTextContent('2,693')
  })

  it('names what the kept authored nodes are — the reason the button exists', () => {
    render(<ClearDataSummary outcome={outcome()} />)
    expect(screen.getByTestId('kept-authored-note')).toHaveTextContent(/knowledge/i)
    expect(screen.getByTestId('kept-authored-note')).toHaveTextContent(/conventions/i)
  })

  it('says what a real zero means instead of leaving a bare 0', () => {
    render(<ClearDataSummary outcome={outcome({ nodes_deleted: 0, points_deleted: 0 })} />)
    expect(screen.getByTestId('cleared-nodes-figure')).toHaveTextContent('0')
    expect(screen.getByTestId('cleared-nodes-note')).toHaveTextContent(/nothing/i)
  })

  it('renders an em dash, never NaN and never 0, for a field the wire left out', () => {
    render(<ClearDataSummary outcome={without('nodes_kept_authored')} />)
    const figure = screen.getByTestId('kept-authored-figure')
    expect(figure).toHaveTextContent('—')
    expect(figure).not.toHaveTextContent('NaN')
    expect(figure).not.toHaveTextContent('0')
    expect(screen.getByTestId('kept-authored-note')).toHaveTextContent(/not reported/i)
  })

  it('renders "nothing removed" and "not reported" differently', () => {
    const { container: zero } = render(
      <ClearDataSummary outcome={outcome({ points_deleted: 0 })} />,
    )
    const zeroText = zero.querySelector('[data-testid="cleared-points-figure"]')?.textContent
    const { container: absent } = render(<ClearDataSummary outcome={without('points_deleted')} />)
    const absentText = absent.querySelector('[data-testid="cleared-points-figure"]')?.textContent
    expect(zeroText).not.toEqual(absentText)
  })

  it('says when the clear finished', () => {
    render(<ClearDataSummary outcome={outcome()} />)
    expect(screen.getByTestId('cleared-headline')).toHaveTextContent(/last clear/i)
    expect(screen.getByTestId('cleared-headline')).toHaveTextContent(/2026/)
  })
})
