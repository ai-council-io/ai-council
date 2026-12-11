import { describe, expect, it } from 'vitest'
import type { BranchItem } from '@/features/branches/api/use-branches'
import { reviewBase } from './review-base'

function branch(over: Partial<BranchItem> = {}): BranchItem {
  return {
    repo_id: 'r1',
    name: 'feat/x',
    tip_sha: 'abc',
    status: 'active',
    parent: 'stable',
    parent_inferred: true,
    is_default: false,
    is_base: false,
    tip_committed_at: '',
    overlay: { computed_from: '', tip: '' } as BranchItem['overlay'],
    merge_request: 0,
    merge_unproven: false,
    ...over,
  }
}

describe('which base a reviewed line was judged against', () => {
  it('tells a recorded parent from a guessed one', () => {
    // The whole point. Git has no field for where a branch was cut from, so a
    // review signed against a guess is a different claim from one signed
    // against a base somebody declared.
    expect(reviewBase([branch({ parent_inferred: false })], 'r1', 'feat/x'))
      .toEqual({ kind: 'recorded', name: 'stable' })
    expect(reviewBase([branch({ parent_inferred: true })], 'r1', 'feat/x'))
      .toEqual({ kind: 'inferred', name: 'stable' })
  })

  it('says a root has no base rather than inventing one', () => {
    // An empty parent is the default branch or one sharing no history. Naming
    // some base here would assert an origin that does not exist.
    expect(reviewBase([branch({ parent: '' })], 'r1', 'feat/x')).toEqual({ kind: 'root' })
  })

  it('keeps "not read yet" apart from "not in the list"', () => {
    // Two different absences and two different next actions: wait, versus the
    // queue and the listing disagree about what exists.
    expect(reviewBase(undefined, 'r1', 'feat/x')).toEqual({
      kind: 'unknown', why: 'the branch list has not been read',
    })
    expect(reviewBase([], 'r1', 'feat/x')).toEqual({
      kind: 'unknown', why: 'this branch is not in the branch list',
    })
  })

  it('does not answer about another repository branch of the same name', () => {
    // The listing's own docstring: two repositories can carry the same branch
    // name. Matching on the name alone answers confidently about the wrong one.
    const other = branch({ repo_id: 'r2', parent: 'main', parent_inferred: false })
    expect(reviewBase([other], 'r1', 'feat/x')).toEqual({
      kind: 'unknown', why: 'this branch is not in the branch list',
    })
  })
})
