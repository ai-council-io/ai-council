/**
 * The default view answers "what rules are in force here?", so a rule a human
 * deleted does not belong in it. It still has to be reachable, or Restore is
 * theoretical — hence one filter with an explicit `deleted` mode rather than a
 * server-side exclusion.
 *
 * Extracted from the page as a pure function on purpose: this is the logic that
 * decides what an operator sees, and it should be checkable without a DOM, a
 * query client and a router.
 */
import { describe, it, expect } from 'vitest'
import { filterConventions } from './filter-conventions'
import type { ConventionItem } from '../api/use-conventions'

function conv(over: Partial<ConventionItem>): ConventionItem {
  return {
    fqn: `p::convention/${over.name ?? 'x'}`,
    name: 'rule',
    description: 'body',
    severity: 'must',
    category: 'architecture',
    scope: 'project',
    enabled: true,
    bound_count: 0,
    ...over,
  }
}

const ACTIVE = conv({ name: 'active-rule' })
const DELETED = conv({ name: 'deleted-rule', enabled: false, deleted_at: '2026-08-13T09:00:00Z' })
const RETIRED = conv({ name: 'retired-rule', enabled: false, retired_by: 'council-default@v4' })
const DISABLED = conv({ name: 'disabled-rule', enabled: false })
const ALL = [ACTIVE, DELETED, RETIRED, DISABLED]

describe('filterConventions', () => {
  it('leaves a deleted rule out of the default view', () => {
    const out = filterConventions(ALL, { severity: 'all', search: '', view: 'current' })
    expect(out.map((c) => c.name)).not.toContain('deleted-rule')
  })

  it('keeps retired and merely disabled rules visible — they were not removed by anyone', () => {
    const out = filterConventions(ALL, { severity: 'all', search: '', view: 'current' })
    const names = out.map((c) => c.name)
    expect(names).toContain('retired-rule')
    expect(names).toContain('disabled-rule')
    expect(names).toContain('active-rule')
  })

  it('shows exactly the deleted rules in the deleted view', () => {
    const out = filterConventions(ALL, { severity: 'all', search: '', view: 'deleted' })
    expect(out.map((c) => c.name)).toEqual(['deleted-rule'])
  })

  it('does not treat a restored rule as deleted, though the stamp remains', () => {
    // Same trap as the badge and the notice: the stamp outlives the state.
    const restored = conv({ name: 'restored', enabled: true, deleted_at: '2026-08-13T09:00:00Z' })
    const list = [restored]

    expect(filterConventions(list, { severity: 'all', search: '', view: 'current' })).toHaveLength(1)
    expect(filterConventions(list, { severity: 'all', search: '', view: 'deleted' })).toHaveLength(0)
  })

  it('does not call a policy-retired rule deleted even if it carries a stamp', () => {
    const both = conv({
      name: 'retired-and-stamped',
      enabled: false,
      retired_by: 'council-default@v4',
      deleted_at: '2026-08-13T09:00:00Z',
    })

    expect(filterConventions([both], { severity: 'all', search: '', view: 'deleted' })).toHaveLength(0)
    expect(filterConventions([both], { severity: 'all', search: '', view: 'current' })).toHaveLength(1)
  })

  it('applies severity and search within the chosen view, not across it', () => {
    const deletedShould = conv({
      name: 'deleted-should',
      severity: 'should',
      enabled: false,
      deleted_at: '2026-08-13T09:00:00Z',
    })
    const list = [...ALL, deletedShould]

    // A severity filter must not drag a deleted rule back into the current view.
    expect(
      filterConventions(list, { severity: 'should', search: '', view: 'current' }),
    ).toHaveLength(0)
    expect(
      filterConventions(list, { severity: 'should', search: '', view: 'deleted' }).map((c) => c.name),
    ).toEqual(['deleted-should'])
  })

  it('searches name, description and category', () => {
    const list = [
      conv({ name: 'alpha', description: 'nothing' }),
      conv({ name: 'beta', description: 'mentions alpha' }),
      conv({ name: 'gamma', description: 'nothing', category: 'alpha-category' }),
    ]
    const out = filterConventions(list, { severity: 'all', search: 'ALPHA', view: 'current' })
    expect(out.map((c) => c.name)).toEqual(['alpha', 'beta', 'gamma'])
  })

  it('counts the deleted rules so the affordance can carry a number', () => {
    expect(filterConventions(ALL, { severity: 'all', search: '', view: 'deleted' })).toHaveLength(1)
  })
})
