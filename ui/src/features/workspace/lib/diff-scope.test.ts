import { describe, it, expect } from 'vitest'

import type { TaskDiffFile } from '@/types/api'
import { snapshotsAgree, worktreeStateReported } from './diff-scope'


function f(path: string, inWorkingTree?: boolean): TaskDiffFile {
  return {
    path,
    old_path: '',
    change_type: 'MODIFIED',
    lines_added: 1,
    lines_removed: 0,
    is_untracked: false,
    ...(inWorkingTree === undefined ? {} : { in_working_tree: inWorkingTree }),
  }
}


describe('worktreeStateReported', () => {
  it('an empty list is reported by construction — nothing to disambiguate', () => {
    expect(worktreeStateReported([])).toBe(true)
  })

  it('an agent that omits the field is NOT reporting', () => {
    // Reading the absence as `false` would empty the working-tree scope over a
    // stand with real edits — the "clean working tree over five real edits"
    // failure this pane has already shipped once.
    expect(worktreeStateReported([f('a.ts'), f('b.ts')])).toBe(false)
  })

  it('an all-committed tree IS reported — every file says false', () => {
    // The discriminating input: `false` everywhere looks like `undefined`
    // everywhere to any check that only counts truthy values.
    expect(worktreeStateReported([f('a.ts', false), f('b.ts', false)])).toBe(true)
  })
})


describe('snapshotsAgree — two reads, one moment', () => {
  const at = (head: string, wt: string) => ({
    head_sha: head,
    working_tree_hash: wt,
  })

  it('two reads of the same moment agree', () => {
    expect(snapshotsAgree(at('h1', 'w1'), at('h1', 'w1'))).toBe(true)
  })

  it('a commit between the reads is a SKEW — head moved', () => {
    // The realistic case: the operator commits from this very panel, and the
    // base-anchored read lands before it while the HEAD-anchored one lands
    // after. Counts from the old world beside a body from the new one.
    expect(snapshotsAgree(at('h1', 'w1'), at('h2', 'w1'))).toBe(false)
  })

  it('an edit between the reads is a SKEW — the tree moved', () => {
    expect(snapshotsAgree(at('h1', 'w1'), at('h1', 'w2'))).toBe(false)
  })

  it('a MISSING response is a load, not a skew', () => {
    // Conflating them would paint the "refreshing" note over every first
    // render, which trains the reader to ignore it.
    expect(snapshotsAgree(undefined, at('h1', 'w1'))).toBe(true)
    expect(snapshotsAgree(at('h1', 'w1'), undefined)).toBe(true)
    expect(snapshotsAgree(undefined, undefined)).toBe(true)
  })
})
