/**
 * ADR-148 in the panel: a stored rule that binds by what its scope ignores says so, and an edit is
 * signed with the body it was composed over.
 *
 * Two things the panel could not do before:
 *
 * - Show `contract_issue`. Six rules on the stand (measured 2026-09-23) carried conditions or globs
 *   their scope never consults; nothing on this page said so, and some of them kept delivering to
 *   the entities their old conditions had bound.
 * - Refuse to erase a change made while the form was open. The form sent no expectation, so the
 *   later save won silently — over an agent's `update_convention` as easily as over a colleague.
 *   The edit now carries `expected_content_hash` from the moment the form opened; a conflict keeps
 *   the person's text, shows the current version, and overwriting it is a deliberate second click.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { TooltipProvider } from '@/components/ui/tooltip'
import { ConventionDetailPanel, type SaveOutcome } from './ConventionDetailPanel'
import type { ConventionItem, ConventionUpdateInput } from '../api/use-conventions'

const ISSUE =
  "binding_conditions apply to scope='entity' only — a project rule already reaches every file " +
  'and a path rule is matched by its path_globs, so the conditions would never be evaluated. ' +
  "Drop them, or set scope='entity'."

const BASE: ConventionItem = {
  fqn: 'p::convention/probe',
  name: 'Probe rule',
  description: 'The body the person opened.',
  severity: 'note',
  category: 'architecture',
  scope: 'project',
  enabled: true,
  authors: [],
  bound_count: 0,
  content_hash: 'h-opened',
}

type OnSave = (fqn: string, data: ConventionUpdateInput) => Promise<SaveOutcome>

function panel(detail: ConventionItem, { editing = false, onSave }: { editing?: boolean; onSave?: OnSave } = {}) {
  return (
    <TooltipProvider>
      <ConventionDetailPanel
        detail={detail}
        isLoading={false}
        editing={editing}
        isSaving={false}
        onClose={vi.fn()}
        onStartEdit={vi.fn()}
        onCancelEdit={vi.fn()}
        onSave={onSave ?? vi.fn(async () => ({ ok: true }) as SaveOutcome)}
        onDelete={vi.fn()}
      />
    </TooltipProvider>
  )
}

describe('a stored rule that binds by what its scope ignores', () => {
  it('says so in the server’s own sentence', () => {
    render(panel({ ...BASE, binding_conditions: { operator: 'AND', conditions: [{ type: 'fqn_match', pattern: 'x' }] }, contract_issue: ISSUE }))

    expect(screen.getByText(/binding does not match its scope/i)).toBeInTheDocument()
    expect(screen.getByText(ISSUE)).toBeInTheDocument()
  })

  it('stays quiet on a coherent rule', () => {
    render(panel({ ...BASE, contract_issue: '' }))

    expect(screen.queryByText(/binding does not match its scope/i)).not.toBeInTheDocument()
  })

  it('describes a path rule that reaches nobody as a path rule, not as an entity rule', () => {
    render(panel({ ...BASE, scope: 'path', path_globs: [], binds_nothing: true, contract_issue: 'scope=path needs globs' }))

    expect(screen.getByText(/delivered to nobody/i)).toBeInTheDocument()
    expect(screen.queryByText(/scoped to entities/i)).not.toBeInTheDocument()
    // One notice for one fact: the reaches-nobody notice already explains it.
    expect(screen.queryByText(/binding does not match its scope/i)).not.toBeInTheDocument()
  })
})

describe('an edit is signed with the body it was composed over', () => {
  it('sends the hash the form was opened with', async () => {
    const onSave = vi.fn<OnSave>(async () => ({ ok: true }))
    render(panel(BASE, { editing: true, onSave }))

    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    const [, data] = onSave.mock.calls[0]
    expect(data.expected_content_hash).toBe('h-opened')
  })

  it('keeps the text, shows the current version and overwrites only on a second, explicit click', async () => {
    const onSave = vi.fn<OnSave>()
      .mockResolvedValueOnce({ ok: false, conflict: true, reason: 'The convention changed since you read it.' })
      .mockResolvedValueOnce({ ok: true })
    const { rerender } = render(panel(BASE, { editing: true, onSave }))

    const description = screen.getByLabelText(/description/i) as HTMLTextAreaElement
    fireEvent.change(description, { target: { value: 'My new wording.' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(await screen.findByText(/changed by someone else/i)).toBeInTheDocument()
    expect((screen.getByLabelText(/description/i) as HTMLTextAreaElement).value).toBe('My new wording.')

    // The page refetched the rule after the conflict: their version arrives underneath the form.
    rerender(panel({ ...BASE, description: 'Their wording.', content_hash: 'h-theirs' }, { editing: true, onSave }))

    expect(screen.getByText('Their wording.')).toBeInTheDocument()
    expect((screen.getByLabelText(/description/i) as HTMLTextAreaElement).value).toBe('My new wording.')

    fireEvent.click(screen.getByRole('button', { name: /save over their change/i }))

    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(2))
    const [, second] = onSave.mock.calls[1]
    expect(second.expected_content_hash).toBe('h-theirs')
    expect(second.description).toBe('My new wording.')
  })

  it('does not offer to overwrite before the current version has arrived', async () => {
    const onSave = vi.fn<OnSave>(async () => ({ ok: false, conflict: true, reason: 'changed' }))
    render(panel(BASE, { editing: true, onSave }))

    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(await screen.findByText(/changed by someone else/i)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /save over their change/i })).not.toBeInTheDocument()
  })
})
