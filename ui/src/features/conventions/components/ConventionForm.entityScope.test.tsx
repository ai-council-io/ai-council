/**
 * An entity rule has to be impossible to save with nothing to bind by.
 *
 * `entity` binds a rule only through its conditions. With none it reaches no one,
 * by construction — and until 2026-09-23 it could be saved anyway: the listing
 * reported `binds_nothing` afterwards, to nobody who was looking. The gateway now
 * refuses that pairing (ADR-140), so the editor must not offer it: the author sees
 * why while still looking at the form, instead of a refused request.
 *
 * The conditions field belongs to entity scope only. A project rule reaches every
 * file and a path rule is matched by its globs; conditions on either are refused
 * too, so the field is not shown there.
 *
 * The last test is the control: without it every assertion here would pass on a
 * form that blocks saving always.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { ConventionForm } from './ConventionForm'

function renderForm(onChange = vi.fn()) {
  render(<ConventionForm onChange={onChange} idPrefix="t" />)
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'n' } })
  fireEvent.change(screen.getByLabelText('Description'), { target: { value: 'd' } })
  return onChange
}

function setScope(value: string) {
  fireEvent.change(screen.getByLabelText('Scope'), { target: { value } })
}

function setConditions(value: string) {
  fireEvent.change(screen.getByLabelText(/binding conditions/i), { target: { value } })
}

describe('the conditions editor', () => {
  it('belongs to entity scope only', () => {
    renderForm()
    expect(screen.getByLabelText(/binding conditions/i)).toBeInTheDocument()

    setScope('project')
    expect(screen.queryByLabelText(/binding conditions/i)).toBeNull()

    setScope('path')
    expect(screen.queryByLabelText(/binding conditions/i)).toBeNull()
  })

  it('says out loud that an entity rule without conditions binds nothing', () => {
    renderForm()
    expect(screen.getByText(/no conditions yet/i)).toBeInTheDocument()
  })

  it('blocks saving an entity rule without conditions, and unblocks on the first one', () => {
    const onChange = renderForm()
    expect(onChange.mock.calls.at(-1)?.[1]).toBe(false)

    setConditions('{"operator":"AND","conditions":[{"type":"fqn_match","pattern":"ui/src/"}]}')

    const allowed = onChange.mock.calls.at(-1)
    expect(allowed?.[1]).toBe(true)
  })

  it('names the shape when the JSON parses but is not a list of conditions', () => {
    const onChange = renderForm()
    setConditions('{"fqn_match":"ui/src/"}')

    expect(onChange.mock.calls.at(-1)?.[1]).toBe(false)
    expect(screen.getByText(/not a list of conditions/i)).toBeInTheDocument()
  })

  it('lets a project rule save with no conditions at all', () => {
    const onChange = renderForm()
    setScope('project')

    expect(onChange.mock.calls.at(-1)?.[1]).toBe(true)
  })
})
