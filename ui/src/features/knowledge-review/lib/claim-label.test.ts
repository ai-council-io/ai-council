import { describe, expect, it } from 'vitest'
import type { ClaimState } from '../api/use-knowledge-review-journal'
import * as claimLabel from './claim-label'
import { stateRail, stateWords, verdictWords } from './claim-label'

/**
 * What review did to an entry, in the journal's words (KC-2.19, KR-32). What it must not get wrong: a
 * decision's divergence as its replacement, an unknown order of code and entry as «older», a pair
 * verdict read from the wrong side, a verdict of the withdrawn open review as fine. The words a READER
 * was told about an entry today went with the Marks tab: delivery says them beside the entry.
 */

function state(over: Partial<ClaimState> = {}): ClaimState {
  return {
    kind: 'code_description', verified_commit: 'aaaaaaaabbbb', diverges_since: '', divergence: '',
    measured_at: '', code_committed_at: '', written_at: '', archived_at: '', archive_reason: '', model: '',
    review_run: '', ...over,
  }
}

describe('a journal row\'s marks', () => {
  it('words a decision that diverges as kept, a description as outdated', () => {
    expect(stateWords(state({ kind: 'decision', diverges_since: 'cccccccc1' }))).toBe(
      'Marked: the code diverges from this decision at cccccccc',
    )
    expect(stateWords(state({ diverges_since: 'cccccccc1' }))).toBe('Marked outdated at cccccccc')
    expect(stateWords(state())).toBe('Holds at the code of aaaaaaaa')
    expect(stateWords(state({ kind: '' }))).toBe('Compared with another entry — no code checked')
    expect(
      stateWords(state({
        kind: 'decision', diverges_since: 'cccccccc1',
        code_committed_at: '2026-09-29T17:00:36Z', written_at: '2026-10-01T12:32:25Z',
      })),
    ).toBe('Marked: the code diverges from this decision at cccccccc — code older than the entry, which may describe work not committed then')
    expect(stateWords(state({ diverges_since: 'c', code_committed_at: '', written_at: '2026-10-01T00:00:00Z' }))).toBe(
      'Marked outdated at c',
    )
    expect(stateRail(state({ diverges_since: 'c' }))).toBe('attention')
    expect(stateRail(state())).toBe('fine')
    expect(stateRail(null)).toBe('neutral')
  })
})

describe('a task verdict', () => {
  it('reads a pair verdict from the side of the entry it is shown beside', () => {
    const verdict = { form: 'pair', entry_fqn: 'p::knowledge/note/new', other_entry_fqn: 'p::knowledge/note/old', relation: 'replaces', what: 'old says 5, new says 7' }
    expect(verdictWords(verdict, 'Old note')).toEqual({
      rail: 'attention', headline: 'Supersedes «Old note»', detail: 'old says 5, new says 7',
    })
    expect(verdictWords(verdict, 'New note', true).headline).toBe('Superseded by «New note»')
    expect(verdictWords({ ...verdict, relation: 'disputes' }, 'Old note', true).headline).toBe('Disputes «Old note» — both are marked')
    expect(verdictWords({ ...verdict, relation: 'alongside' }, 'Old note')).toMatchObject({ rail: 'neutral' })
  })

  it('names the other entry by its path when no title is known', () => {
    expect(verdictWords({ form: 'pair', other_entry_fqn: 'p::knowledge/note/abc', relation: 'replaced_by' }).headline).toBe(
      'Superseded by «abc»',
    )
  })

  it('says a verdict on two texts of one entry is about the two texts, naming the other by its title', () => {
    // A revision conflict's pair task: its other side is the rival TEXT's address (BR-4.6b), not another entry.
    const verdict = {
      form: 'pair', entry_fqn: 'p::knowledge/note/k', other_entry_fqn: 'p::knowledge/note/k@2', relation: 'replaced_by',
      what: 'the branch names the retry limit',
    }
    expect(verdictWords(verdict, 'The entry as y names it')).toEqual({
      rail: 'attention',
      headline: "Two branches' texts of this entry: the other text supersedes the one its branch reads (the other: «The entry as y names it»)",
      detail: 'the branch names the retry limit',
    })
    expect(verdictWords({ ...verdict, relation: 'replaces' }, 'T').headline).toContain('the text its branch reads supersedes the other')
    expect(verdictWords({ ...verdict, relation: 'disputes' }, 'T').headline).toContain('the two texts contradict each other')
    expect(verdictWords({ ...verdict, relation: 'alongside' }, 'T')).toMatchObject({ rail: 'neutral', detail: '' })
    expect(verdictWords({ ...verdict, other_entry_fqn: 'p::knowledge/note/k@head' }, '').headline).toBe(
      "Two branches' texts of this entry: the other text supersedes the one its branch reads (the other: the entry's own text)",
    )
    expect(verdictWords(verdict, '').headline).toContain('(the other: revision 2)')
  })

  it('reads a pair of two entries whose addresses share a beginning as two entries', () => {
    const verdict = { form: 'pair', entry_fqn: 'p::knowledge/note/k', other_entry_fqn: 'p::knowledge/note/k2', relation: 'replaces' }
    expect(verdictWords(verdict, 'Other').headline).toBe('Supersedes «Other»')
  })

  it('reads a code verdict by whether the entry still holds', () => {
    expect(verdictWords({ form: 'code', kind: 'code_description', still_holds: 'no', what: 'f keeps blank lines' })).toEqual({
      rail: 'attention', headline: 'Outdated', detail: 'f keeps blank lines',
    })
    expect(verdictWords({ form: 'code', kind: 'decision', still_holds: 'no', divergence: 'promised_not_done' }).headline).toBe(
      'The code diverges from this decision — promised, not done',
    )
    expect(verdictWords({ form: 'code', kind: 'decision', still_holds: 'yes' })).toMatchObject({ rail: 'fine', headline: 'Still holds (decision)' })
    expect(verdictWords({ form: 'code', kind: 'code_description', still_holds: 'not_checkable' }).rail).toBe('neutral')
  })

  it('names a verdict of the withdrawn open review as closed, never as fine', () => {
    const old = verdictWords({})
    expect(old.rail).toBe('neutral')
    expect(old.headline).toContain('withdrawn open review')
  })
})

describe('the Marks catalogue (KR-32)', () => {
  it('left no wording of a reader\'s label and no grouping by part behind', () => {
    for (const gone of ['describeLabel', 'groupByPart', 'partOf']) expect(claimLabel).not.toHaveProperty(gone)
  })
})
