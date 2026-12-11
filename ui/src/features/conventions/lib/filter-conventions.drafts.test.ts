/**
 * The Drafts chip on the Conventions page (ADR-167).
 *
 * A draft is a rule its author wrote in Draft Mode: the server lists it to nobody else, so
 * every draft on this page is the viewer's own. Before the chip the only way to find one was
 * to scroll the whole rulebook looking for an amber badge — which is how a client reported
 * "I can't find my drafts" on 2026-09-25.
 *
 * The chip and the severity chips narrow one list, so they follow the facet rule: which
 * chips exist is decided by the rulebook (the BASE), the number on each by what the other
 * chips leave (the SCOPE), and a chip whose scope is empty reads 0 instead of vanishing.
 */
import { describe, it, expect } from 'vitest'
import { countDrafts, filterConventions, severityFacets } from './filter-conventions'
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

const PUBLISHED_MUST = conv({ name: 'published-must' })
const PUBLISHED_NOTE = conv({ name: 'published-note', severity: 'note' })
const DRAFT_SHOULD = conv({ name: 'draft-should', severity: 'should', is_draft: true })
const DRAFT_MUST = conv({ name: 'draft-must', is_draft: true })
const DELETED_DRAFT = conv({
  name: 'deleted-draft', is_draft: true, enabled: false, deleted_at: '2026-09-20T09:00:00Z',
})
const ALL = [PUBLISHED_MUST, PUBLISHED_NOTE, DRAFT_SHOULD, DRAFT_MUST, DELETED_DRAFT]

const names = (list: ConventionItem[]) => list.map((c) => c.name).sort()

describe('the drafts filter', () => {
  it('narrows the rulebook to drafts, and without it lists both', () => {
    const drafts = filterConventions(ALL, {
      severity: 'all', search: '', view: 'current', draftsOnly: true,
    })
    expect(names(drafts)).toEqual(['draft-must', 'draft-should'])

    // Control: the same call without the filter lists published rules too.
    const everything = filterConventions(ALL, { severity: 'all', search: '', view: 'current' })
    expect(names(everything)).toContain('published-must')
    expect(names(everything)).toContain('draft-must')
  })

  it('never pulls a deleted draft back into the rulebook', () => {
    const drafts = filterConventions(ALL, {
      severity: 'all', search: '', view: 'current', draftsOnly: true,
    })
    expect(names(drafts)).not.toContain('deleted-draft')
  })

  it('combines with severity as an intersection', () => {
    const out = filterConventions(ALL, {
      severity: 'must', search: '', view: 'current', draftsOnly: true,
    })
    expect(names(out)).toEqual(['draft-must'])
  })

  it('counts the drafts it would show', () => {
    const rulebook = filterConventions(ALL, { severity: 'all', search: '', view: 'current' })
    expect(countDrafts(rulebook)).toBe(2)
    expect(countDrafts([PUBLISHED_MUST])).toBe(0)
  })
})

describe('severityFacets — the set from the base, the counts from the scope', () => {
  const rulebook = filterConventions(ALL, { severity: 'all', search: '', view: 'current' })

  it('lists the severities the rulebook has, in severity order, counted over it', () => {
    expect(severityFacets(rulebook)).toEqual([
      { severity: 'must', count: 2 },
      { severity: 'should', count: 1 },
      { severity: 'note', count: 1 },
    ])
  })

  it('keeps a severity the drafts leave empty, reading 0', () => {
    // The drafts carry no `note`. Dropping the chip would reflow the row under the cursor,
    // and hide an active `note` filter behind an empty list.
    const drafts = filterConventions(ALL, {
      severity: 'all', search: '', view: 'current', draftsOnly: true,
    })
    expect(severityFacets(rulebook, drafts)).toEqual([
      { severity: 'must', count: 1 },
      { severity: 'should', count: 1 },
      { severity: 'note', count: 0 },
    ])
  })

  it('offers no chip for a severity the rulebook does not have', () => {
    expect(severityFacets([PUBLISHED_MUST]).map((f) => f.severity)).toEqual(['must'])
  })

  it('does not count a deleted rule the caller left in the base', () => {
    // The page passes the rulebook, never the payload; this pins that a deletion
    // does not inflate a chip if it ever does.
    expect(severityFacets([PUBLISHED_MUST, DELETED_DRAFT])).toEqual([
      { severity: 'must', count: 1 },
    ])
  })
})
