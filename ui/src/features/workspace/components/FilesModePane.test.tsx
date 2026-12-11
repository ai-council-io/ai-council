import { afterEach, describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'

import { FilesModePane } from './FilesModePane'
import type { FileNode } from '../types/file-tree'

// Drive the pane without a QueryClient / network: stub the diff hooks
// (the file list is injected via the ``files`` prop) and the heavy
// sibling panes.  ``FileTree`` stays REAL — it renders the
// ``data-selected`` signal this suite asserts the derived selection on.
vi.mock('../api/use-task-diff', () => ({
  useTaskDiff: () => ({ data: undefined }),
  useTaskDiffEnrichment: () => ({ data: undefined }),
}))
// Capture what the commit bar is actually handed — the staging suite below
// asserts on the payload, not on checkbox pixels.
const commitBarProps = vi.fn()
vi.mock('./CommitBottomBar', () => ({
  CommitBottomBar: (props: { stagedPaths?: string[]; stageableCount: number }) => {
    commitBarProps(props)
    return <div data-testid="commit-bottom-bar" />
  },
}))
vi.mock('./TaskDiffViewer', () => ({
  TaskDiffViewer: () => <div data-testid="task-diff-viewer" />,
}))
vi.mock('./DiffPanel', () => ({
  DiffPanel: () => <div data-testid="diff-panel" />,
}))


function file(path: string): FileNode {
  return { path, status: 'modified' }
}

/** ``data-selected`` flag the FileTree stamps on each file row. */
function selectedPathOf(): string | undefined {
  const rows = screen.queryAllByTestId(/^file-row-/)
  const sel = rows.find((r) => r.getAttribute('data-selected') === 'true')
  return sel?.getAttribute('data-testid')?.replace(/^file-row-/, '')
}


describe('FilesModePane — derived file selection', () => {
  it('defaults the effective selection to the first file', () => {
    render(<FilesModePane taskId="t-1" files={[file('a.ts'), file('b.ts')]} />)
    expect(selectedPathOf()).toBe('a.ts')
  })

  it('honours the operator pick when they click a file', () => {
    render(<FilesModePane taskId="t-1" files={[file('a.ts'), file('b.ts')]} />)
    fireEvent.click(screen.getByTestId('file-row-b.ts'))
    expect(selectedPathOf()).toBe('b.ts')
  })

  it('falls back to the first file when the pick drops off the changed-set', () => {
    const { rerender } = render(
      <FilesModePane taskId="t-1" files={[file('a.ts'), file('b.ts')]} />,
    )
    fireEvent.click(screen.getByTestId('file-row-b.ts'))
    expect(selectedPathOf()).toBe('b.ts')
    // b.ts committed → falls off the list; selection re-derives to first.
    rerender(<FilesModePane taskId="t-1" files={[file('a.ts')]} />)
    expect(selectedPathOf()).toBe('a.ts')
  })

  it('selects nothing when there are no files, then re-defaults when files return', () => {
    const { rerender } = render(
      <FilesModePane taskId="t-1" files={[file('a.ts')]} />,
    )
    rerender(<FilesModePane taskId="t-1" files={[]} />)
    expect(selectedPathOf()).toBeUndefined()
    rerender(<FilesModePane taskId="t-1" files={[file('c.ts')]} />)
    expect(selectedPathOf()).toBe('c.ts')
  })

  it('picks the new first file on task switch when the prior pick is absent', () => {
    const { rerender } = render(
      <FilesModePane taskId="t-1" files={[file('a.ts'), file('b.ts')]} />,
    )
    fireEvent.click(screen.getByTestId('file-row-b.ts'))
    expect(selectedPathOf()).toBe('b.ts')
    // Switch to a different task whose tree has neither a.ts nor b.ts.
    rerender(<FilesModePane taskId="t-2" files={[file('c.ts'), file('d.ts')]} />)
    expect(selectedPathOf()).toBe('c.ts')
  })
})


describe('FilesModePane — a collapsed artifact directory never rides into a commit', () => {
  /**
   * The agent reports an untracked directory it declined to expand as ONE row
   * (a package store, a venv, a build output). Measured 2026-07-29: a worker ran
   * `pnpm install`, `.pnpm-store/` appeared in the tree, and every staging
   * default pointed at committing it — pre-checked like any other row, and with
   * everything checked the pane shipped no `staged_paths` at all, which puts the
   * agent on `git add -A`. One tick of a checkbox nobody read would have put
   * 10 000 files in the user's commit.
   */
  const store = (): FileNode => ({
    path: '.pnpm-store', status: 'untracked', collapsedFileCount: 10000,
  })

  function lastCommitBarProps() {
    return commitBarProps.mock.calls.at(-1)?.[0] as {
      stagedPaths?: string[]
      stagedCount: number
      stageableCount: number
    }
  }

  it('leaves it out of the pre-checked set', () => {
    commitBarProps.mockClear()
    render(<FilesModePane taskId="t-1" files={[file('a.ts'), store()]} />)
    const props = lastCommitBarProps()
    expect(props.stagedPaths).toEqual(['a.ts'])
    expect(props.stagedPaths).not.toContain('.pnpm-store')
    // It is not stageable, so it does not inflate the "N of M" the operator reads.
    expect(props.stageableCount).toBe(1)
    expect(props.stagedCount).toBe(1)
  })

  it('never lets "everything checked" fall back to git add -A', () => {
    // The real trap: an explicit list is the ONLY thing that keeps the artifact
    // out, because an omitted `staged_paths` means "add everything" on the agent.
    commitBarProps.mockClear()
    render(<FilesModePane taskId="t-1" files={[file('a.ts'), store()]} />)
    expect(lastCommitBarProps().stagedPaths).toBeDefined()
  })

  it('still omits staged_paths when the tree holds no artifact', () => {
    // The guard must not cost every ordinary commit its add-A path.
    commitBarProps.mockClear()
    render(<FilesModePane taskId="t-2" files={[file('a.ts'), file('b.ts')]} />)
    expect(lastCommitBarProps().stagedPaths).toBeUndefined()
  })

  it('shows it in the tree — collapsing is not hiding', () => {
    render(<FilesModePane taskId="t-1" files={[file('a.ts'), store()]} />)
    expect(screen.getByTestId('file-row-.pnpm-store')).toBeInTheDocument()
  })
})


describe('FilesModePane — a phone gets one column, not three dragged panes', () => {
  // Resizable panels split the width 32/68: on a 390px phone that left the
  // tree ~120px and the diff ~250px. Below md the pane stacks instead.
  function phone(matches: boolean) {
    vi.stubGlobal('matchMedia', vi.fn((query: string) => ({
      matches: matches && query === '(max-width: 767px)',
      addEventListener: () => {},
      removeEventListener: () => {},
    })))
  }
  afterEach(() => vi.unstubAllGlobals())

  it('stacks files, diff and commit on a phone', () => {
    phone(true)
    const { container } = render(<FilesModePane taskId="t-1" files={[file('a.ts')]} />)
    const stacked = screen.getByTestId('files-mode-stacked')
    expect(container.querySelector('[data-panel-group]')).toBeNull()
    // The order a person works in: pick a file, read its diff, commit.
    const order = ['file-row-a.ts', 'task-diff-viewer', 'commit-bottom-bar'].map((id) =>
      within(stacked).getByTestId(id),
    )
    for (let i = 1; i < order.length; i++) {
      expect(order[i - 1]!.compareDocumentPosition(order[i]!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    }
  })

  it('keeps the resizable panels on a desktop', () => {
    phone(false)
    const { container } = render(<FilesModePane taskId="t-1" files={[file('a.ts')]} />)
    expect(screen.queryByTestId('files-mode-stacked')).toBeNull()
    expect(container.querySelector('[data-panel-group]')).not.toBeNull()
  })
})
