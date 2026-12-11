import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { BranchPicker } from './BranchPicker'
import type { BranchItem } from '@/features/branches/api/use-branches'

let branches: BranchItem[] = []
vi.mock('@/features/branches/api/use-branches', () => ({
  useBranches: () => ({ data: { branches } }),
}))

function branch(over: Partial<BranchItem> = {}): BranchItem {
  return {
    repo_id: 'repo-a',
    name: 'feat/x',
    tip_sha: 'abc',
    status: 'active',
    parent: 'stable',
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
    ...over,
  }
}

function renderPicker(items: BranchItem[], value = '') {
  branches = items
  return render(
    <BranchPicker projectId="p-1" value={value} onChange={vi.fn()} purpose="Read as seen from" />,
  )
}

describe('BranchPicker', () => {
  it('calls the empty option what the server actually serves', () => {
    // "All branches" would be a lie the moment branch-scoped reads are on: a
    // reader who names no branch gets the DEFAULT branch view, not everything.
    renderPicker([branch()])
    expect(screen.getByRole('option', { name: 'Default branch' })).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: /all branches/i })).toBeNull()
  })

  it('offers each branch once even when several repositories share the name', () => {
    // A task branch is created with the same name in every repository it
    // touches; listing it twice would suggest two different places to read.
    renderPicker([
      branch({ repo_id: 'repo-a', name: 'feat/x' }),
      branch({ repo_id: 'repo-b', name: 'feat/x' }),
    ])
    expect(screen.getAllByRole('option', { name: 'feat/x' })).toHaveLength(1)
  })

  it('leaves out branches whose knowledge is archived', () => {
    // Unlike the Branches screen, which shows deleted ones so the picture can be
    // checked. This is a picker for READING, and a deleted branch is not
    // somewhere you can read from.
    renderPicker([branch({ name: 'feat/gone', status: 'deleted' })])
    expect(screen.queryByRole('option', { name: 'feat/gone' })).toBeNull()
  })

  it('renders nothing when the project has no branches', () => {
    // A control with one useless option is worse than no control: it implies a
    // choice exists.
    const { container } = renderPicker([])
    expect(container).toBeEmptyDOMElement()
  })
})
