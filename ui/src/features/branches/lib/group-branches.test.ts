import { describe, it, expect } from 'vitest'
import { groupByParent, groupByRepository } from './group-branches'
import type { BranchItem } from '../api/use-branches'

function branch(overrides: Partial<BranchItem> = {}): BranchItem {
  return {
    repo_id: 'repo-a',
    name: 'feat/x',
    tip_sha: 'abc1234def',
    status: 'active',
    parent: 'main',
    parent_inferred: true,
    is_default: false,
    is_base: false,
    tip_committed_at: '',
    overlay: {
      computed_from: '', tip: '', base_computed_from: '', base_tip: '',
      base_branch: '', computed_at: '', is_base: 'false', reason: '', stale: 'false',
    },
    merge_request: 0,
    merge_unproven: false,
    ...overrides,
  }
}

describe('groupByParent', () => {
  it('puts every branch in exactly one group', () => {
    const items = [
      branch({ name: 'main', parent: '' }),
      branch({ name: 'feat/a' }),
      branch({ name: 'feat/b' }),
    ]
    const groups = groupByParent(items)
    const seen = groups.flatMap((g) => g.branches.map((b) => b.name))
    expect(seen.sort()).toEqual(['feat/a', 'feat/b', 'main'])
  })

  it('keeps a root visible as a row rather than only as a heading', () => {
    // A root is a branch too. Rendering it only as the header of its children's
    // group would drop it from a repository where nothing was cut off it.
    const groups = groupByParent([branch({ name: 'main', parent: '' })])
    expect(groups).toHaveLength(1)
    expect(groups[0].parent).toBe('')
    expect(groups[0].branches.map((b) => b.name)).toEqual(['main'])
  })

  it('leads with the roots, then the biggest group', () => {
    const items = [
      branch({ name: 'stable', parent: '' }),
      branch({ name: 'feat/a', parent: 'stable' }),
      branch({ name: 'feat/b', parent: 'stable' }),
      branch({ name: 'feat/a1', parent: 'feat/a' }),
    ]
    expect(groupByParent(items).map((g) => g.parent)).toEqual([
      '',
      'stable',
      'feat/a',
    ])
  })

  it('orders identically for two reads of an unchanged project', () => {
    // Same-size groups are otherwise ordered by whatever the map happened to
    // yield, and a list that reshuffles on refresh cannot be compared by eye.
    const items = [
      branch({ name: 'x', parent: 'aaa' }),
      branch({ name: 'y', parent: 'bbb' }),
    ]
    const first = groupByParent(items).map((g) => g.parent)
    const second = groupByParent([...items].reverse()).map((g) => g.parent)
    expect(first).toEqual(second)
    expect(first).toEqual(['aaa', 'bbb'])
  })
})

describe('groupByRepository', () => {
  it('keeps same-named branches of two repositories apart', () => {
    // Two repositories of one project routinely share a branch name (ADR-046);
    // merged, one would silently stand in for the other.
    const items = [
      branch({ repo_id: 'repo-a', name: 'main', parent: '' }),
      branch({ repo_id: 'repo-b', name: 'main', parent: '' }),
    ]
    const repos = groupByRepository(items, ['repo-a', 'repo-b'])
    expect(repos.map((r) => r.repoId)).toEqual(['repo-a', 'repo-b'])
    expect(repos.every((r) => r.total === 1)).toBe(true)
  })

  it('follows the project ordering and puts unknown repositories last', () => {
    const items = [
      branch({ repo_id: 'ghost' }),
      branch({ repo_id: 'repo-b' }),
      branch({ repo_id: 'repo-a' }),
    ]
    expect(
      groupByRepository(items, ['repo-a', 'repo-b']).map((r) => r.repoId),
    ).toEqual(['repo-a', 'repo-b', 'ghost'])
  })
})
