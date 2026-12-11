/**
 * The verdict line must never let "not read" look like "clean" (audit AF-151),
 * and must never promise a comparison the backend did not make (2026-10-16).
 *
 * That is the whole reason this logic is a function rather than three ternaries
 * in JSX: an empty problem list carries two opposite meanings depending on
 * whether a `degraded` marker sits beside it, and the difference decides whether
 * the person can trust what they are looking at.
 *
 * The second reason is the wording itself. `smells_delta` is not a delta — it is
 * the problems the graph already holds for the code this diff touches — and
 * `affected_entities_count` counts what the diff TOUCHES, not what depends on it.
 * The old line said "no NEW smells · reaches nothing else in the graph" and was
 * read, on a live task, as a clean bill for a file the panel had simply failed to
 * find in the graph.
 */
import { describe, expect, it } from 'vitest'

import { summariseDiffEnrichment } from './diff-verdict'

const IMPACT = {
  affected_entities_count: 12,
  total_dependent_count: 47,
  max_transitive_dependents: 9,
}

const NOTHING_MATCHED = {
  affected_entities_count: 0,
  total_dependent_count: 0,
  max_transitive_dependents: 0,
}

const PROBLEM = {
  smell_type: 'god_component',
  severity: 'high',
  description: 'God component: serena (Ca=12)',
  file_path: 'src/serena.py',
  entity_fqn: 'proj::serena',
}

describe('an empty problem list says which kind of empty it is', () => {
  it('reads as clean when nothing went unread, and claims only what was read', () => {
    const v = summariseDiffEnrichment({ smells_delta: [], impact_summary: IMPACT, degraded: [] })
    expect(v.tone).toBe('clean')
    expect(v.verdict).toBe('no known problems in the touched code')
  })

  it('never says "new": no analysis of the new version has run', () => {
    // The promise the old wording made. `smells_delta` comes from main's graph;
    // only RUN ANALYSIS looks at the code as the diff leaves it.
    const v = summariseDiffEnrichment({ smells_delta: [], impact_summary: IMPACT, degraded: [] })
    expect(v.verdict).not.toContain('new')
    expect(`${v.verdict} ${v.tail}`).not.toContain('smell')
  })

  it('reads as UNREAD when a degraded marker covers the problem half', () => {
    const v = summariseDiffEnrichment({
      smells_delta: [],
      impact_summary: IMPACT,
      degraded: [{ kind: 'diff_truncated', target: 'diff', detail: 'diff truncated at 500 files' }],
    })
    expect(v.tone).toBe('unread')
    expect(v.verdict).toBe('problems not checked')
    expect(v.tail).toContain('diff truncated at 500 files')
    expect(v.tail).toContain('not a clean bill')
  })

  it('never gives the two states the same tone', () => {
    // The control that makes the pair above mean something. Without it, a change
    // that collapsed both branches to one tone would still pass each test that
    // only asserts its own branch.
    const clean = summariseDiffEnrichment({ smells_delta: [], degraded: [] })
    const unread = summariseDiffEnrichment({
      smells_delta: [],
      degraded: [{ kind: 'smells_delta', target: 'proj', detail: 'graph-service unreachable' }],
    })
    expect(clean.tone).not.toBe(unread.tone)
  })
})

describe('a marker is placed by its kind, not by the words in its prose', () => {
  it('a path that names two files leaves nothing checked about that file', () => {
    // `ambiguous_path` carries neither "smell" nor "impact" in its kind, and the
    // regular expression this replaced would have filed it by whichever word its
    // sentence happened to contain.
    const v = summariseDiffEnrichment({
      smells_delta: [],
      impact_summary: NOTHING_MATCHED,
      degraded: [{
        kind: 'ambiguous_path',
        target: 'services/x/Y.java',
        detail: 'services/x/Y.java names 2 files in this project (a/services/x/Y.java, b/services/x/Y.java)',
      }],
    })
    expect(v.tone).toBe('unread')
    expect(v.tail).toContain('names 2 files')
  })

  it('an unrecognised kind reads as not-checked on both halves', () => {
    // The safe direction: a marker this file has never heard of must not slip
    // past as a clean bill, and must not let a reach number be printed either.
    const v = summariseDiffEnrichment({
      smells_delta: [],
      impact_summary: IMPACT,
      degraded: [{ kind: 'something_added_later', target: 'x', detail: 'unreadable' }],
    })
    expect(v.tone).toBe('unread')

    const withProblems = summariseDiffEnrichment({
      smells_delta: [PROBLEM],
      impact_summary: IMPACT,
      degraded: [{ kind: 'something_added_later', target: 'x', detail: 'unreadable' }],
    })
    expect(withProblems.tail).toContain('reach not computed')
  })

  it('a failure of ONE half leaves the other half readable', () => {
    // The control for the rule above: a known kind must NOT darken both halves,
    // or every marker would collapse into "nothing was read".
    const v = summariseDiffEnrichment({
      smells_delta: [PROBLEM],
      impact_summary: IMPACT,
      degraded: [{ kind: 'impact_summary', target: 'proj', detail: 'graph-service unreachable' }],
    })
    expect(v.tail).toContain('reach not computed')

    const other = summariseDiffEnrichment({
      smells_delta: [],
      impact_summary: IMPACT,
      degraded: [{ kind: 'impact_summary', target: 'proj', detail: 'graph-service unreachable' }],
    })
    expect(other.tone).toBe('clean')
    expect(other.verdict).toBe('no known problems in the touched code')
  })
})

describe('findings name the worst severity, because that decides what to do next', () => {
  it('counts the total and reports the worst rank present', () => {
    const v = summariseDiffEnrichment({
      smells_delta: [PROBLEM, { ...PROBLEM, severity: 'low' }, { ...PROBLEM, severity: 'low' }],
      impact_summary: IMPACT,
      degraded: [],
    })
    expect(v.tone).toBe('alarming')
    expect(v.verdict).toBe('3 known problems in the touched code (1 high)')
  })

  it('speaks singular where the count is one', () => {
    const v = summariseDiffEnrichment({
      smells_delta: [PROBLEM], impact_summary: IMPACT, degraded: [],
    })
    expect(v.verdict).toBe('1 known problem in the touched code (1 high)')
  })

  it('prefers critical over high when both are present', () => {
    const v = summariseDiffEnrichment({
      smells_delta: [PROBLEM, { ...PROBLEM, severity: 'critical' }],
      degraded: [],
    })
    expect(v.verdict).toContain('(1 critical)')
  })

  it('says the list is incomplete when something went unread beside it', () => {
    const v = summariseDiffEnrichment({
      smells_delta: [PROBLEM],
      impact_summary: IMPACT,
      degraded: [{ kind: 'impact_summary', target: 'graph', detail: 'partial' }],
    })
    expect(v.tail).toContain('the list is incomplete')
  })
})

describe('the second line says what it counts', () => {
  it('names the entities touched and their dependents', () => {
    const v = summariseDiffEnrichment({ smells_delta: [], impact_summary: IMPACT, degraded: [] })
    expect(v.tail).toBe('touches 12 entities, 47 dependents')
  })

  it('never calls the entity count a reach', () => {
    // `affected_entities_count` is what the diff touches; `total_dependent_count`
    // is what depends on it. The old line printed the first under the word
    // "reaches", which read as "nothing depends on this".
    const v = summariseDiffEnrichment({ smells_delta: [], impact_summary: IMPACT, degraded: [] })
    expect(v.tail).not.toContain('reaches')
  })

  it('says nothing was matched rather than that nothing is reached', () => {
    const v = summariseDiffEnrichment({
      smells_delta: [], impact_summary: NOTHING_MATCHED, degraded: [],
    })
    expect(v.tail).toBe('touches nothing the graph knows')
  })

  it('refuses to print a confident zero when the impact half was not read', () => {
    const v = summariseDiffEnrichment({
      smells_delta: [],
      impact_summary: NOTHING_MATCHED,
      degraded: [{ kind: 'impact_summary', target: 'graph-service', detail: 'unreachable' }],
    })
    expect(v.tail).toBe('reach not computed')
  })

  it('says nothing about reach when the field never arrived', () => {
    const v = summariseDiffEnrichment({ smells_delta: [] })
    expect(v.tail).toBe('reach not computed')
  })

  it('speaks singular where the number is one', () => {
    const v = summariseDiffEnrichment({
      smells_delta: [],
      impact_summary: { affected_entities_count: 1, total_dependent_count: 1, max_transitive_dependents: 1 },
      degraded: [],
    })
    expect(v.tail).toBe('touches 1 entity, 1 dependent')
  })
})
