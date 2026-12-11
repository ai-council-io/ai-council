/**
 * A path-scoped rule has to be impossible to save with no paths.
 *
 * A path rule with no globs simply never arrives, and nothing downstream says
 * so — so the editor is where it has to be caught, loudly, while the author is
 * still looking at it. (An entity rule with no conditions is the same failure in
 * the other scope; since ADR-140 it is caught the same way — see
 * ConventionForm.entityScope.test.tsx.)
 *
 * The second test is the control. Without it every assertion here would pass on
 * a form that shows the globs field always and blocks saving always, which is a
 * different product.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { ConventionForm } from './ConventionForm'
import { parseGlobs } from '../lib/path-globs'

function renderForm(onChange = vi.fn()) {
  render(<ConventionForm onChange={onChange} idPrefix="t" />)
  return onChange
}

function setScope(value: string) {
  fireEvent.change(screen.getByLabelText('Scope'), { target: { value } })
}

describe('the globs editor', () => {
  it('appears only for path scope', () => {
    renderForm()
    expect(screen.queryByLabelText(/paths this rule governs/i)).toBeNull()

    setScope('path')

    expect(screen.getByLabelText(/paths this rule governs/i)).toBeInTheDocument()
  })

  it('says out loud that an empty list reaches no file', () => {
    renderForm()
    setScope('path')

    expect(screen.getByText(/would reach no file/i)).toBeInTheDocument()
  })

  it('blocks saving a path rule with no paths, and unblocks on the first one', () => {
    const onChange = renderForm()
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'n' } })
    fireEvent.change(screen.getByLabelText('Description'), { target: { value: 'd' } })
    setScope('path')

    const blocked = onChange.mock.calls.at(-1)
    expect(blocked?.[1]).toBe(false)

    fireEvent.change(screen.getByLabelText(/paths this rule governs/i), {
      target: { value: 'scripts/hooks/**' },
    })

    const allowed = onChange.mock.calls.at(-1)
    expect(allowed?.[1]).toBe(true)
    expect(allowed?.[0].pathGlobsText).toBe('scripts/hooks/**')
  })

  it('THE CONTROL: the globs requirement does not leak into another scope', () => {
    // A project rule has no globs and no conditions and is saveable. It used to be an
    // entity rule here — saveable only because an entity rule without conditions was,
    // which is the very silence ADR-140 closed.
    const onChange = renderForm()
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'n' } })
    fireEvent.change(screen.getByLabelText('Description'), { target: { value: 'd' } })
    setScope('project')

    expect(onChange.mock.calls.at(-1)?.[1]).toBe(true)
  })
})

describe('parseGlobs', () => {
  it('reads one glob per line and drops the blanks', () => {
    expect(parseGlobs('a/**\n\n  b/*.md  \n')).toEqual(['a/**', 'b/*.md'])
  })

  it('reads nothing out of nothing', () => {
    expect(parseGlobs('   \n\n')).toEqual([])
  })
})
