import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import type { FileNode } from '../types/file-tree'
import { FileTree } from './FileTree'


function f(path: string, status: FileNode['status'] = 'unchanged', linesAdded?: number, linesRemoved?: number): FileNode {
  return { path, status, linesAdded, linesRemoved }
}


describe('FileTree — empty state', () => {
  it('says there are no files yet', () => {
    render(<FileTree files={[]} />)
    expect(screen.getByText(/no files in this task/i)).toBeInTheDocument()
  })

  it('names the list in plain words, without a console breadcrumb', () => {
    render(<FileTree files={[]} />)
    expect(screen.getByText('Changed files')).toBeInTheDocument()
    expect(screen.queryByText(/^workspace$/i)).toBeNull()
  })
})


describe('FileTree — populated rendering', () => {
  it('renders flat files at root', () => {
    render(<FileTree files={[f('a.txt'), f('b.txt')]} />)
    expect(screen.getByTestId('file-row-a.txt')).toBeInTheDocument()
    expect(screen.getByTestId('file-row-b.txt')).toBeInTheDocument()
  })

  it('groups nested paths into folders', () => {
    render(<FileTree files={[f('src/a.ts'), f('src/b.ts')]} />)
    expect(screen.getByTestId('folder-row-src')).toBeInTheDocument()
  })

  it('shows count chip with total file count', () => {
    render(<FileTree files={[f('a.txt'), f('src/b.ts'), f('src/c.ts')]} />)
    expect(screen.getByText(/3 files/i)).toBeInTheDocument()
  })

  it('uses singular "file" for count of 1', () => {
    render(<FileTree files={[f('only.txt')]} />)
    expect(screen.getByText(/1 file\b/i)).toBeInTheDocument()
  })
})


describe('FileTree — status badges', () => {
  it('M badge for modified file', () => {
    render(<FileTree files={[f('a.ts', 'modified')]} />)
    const row = screen.getByTestId('file-row-a.ts')
    expect(row.querySelector('[data-status="modified"]')?.textContent).toBe('M')
  })

  it('D badge for deleted file', () => {
    render(<FileTree files={[f('a.ts', 'deleted')]} />)
    const row = screen.getByTestId('file-row-a.ts')
    expect(row.querySelector('[data-status="deleted"]')?.textContent).toBe('D')
  })

  it('U badge for untracked file', () => {
    render(<FileTree files={[f('a.ts', 'untracked')]} />)
    const row = screen.getByTestId('file-row-a.ts')
    expect(row.querySelector('[data-status="untracked"]')?.textContent).toBe('U')
  })

  it('no badge for unchanged file', () => {
    render(<FileTree files={[f('a.ts', 'unchanged')]} />)
    const row = screen.getByTestId('file-row-a.ts')
    expect(row.querySelector('[data-status]')).toBeNull()
  })

  it('renders +N/-M chip when line counts provided', () => {
    render(<FileTree files={[f('a.ts', 'modified', 12, 4)]} />)
    expect(screen.getByText(/\+12/)).toBeInTheDocument()
    expect(screen.getByText(/−4/)).toBeInTheDocument()
  })
})


describe('FileTree — folder collapse/expand', () => {
  it('auto-expands folders with non-unchanged descendants', () => {
    render(
      <FileTree
        files={[f('src/a.ts', 'modified'), f('src/b.ts', 'unchanged')]}
      />,
    )
    expect(screen.getByTestId('file-row-src/a.ts')).toBeInTheDocument()
  })

  it('starts collapsed when all descendants are unchanged', () => {
    render(
      <FileTree
        files={[f('vendor/lib.js', 'unchanged'), f('vendor/util.js', 'unchanged')]}
      />,
    )
    expect(screen.queryByTestId('file-row-vendor/lib.js')).not.toBeInTheDocument()
  })

  it('toggle folder on click', () => {
    render(<FileTree files={[f('vendor/lib.js', 'unchanged')]} />)
    expect(screen.queryByTestId('file-row-vendor/lib.js')).not.toBeInTheDocument()
    fireEvent.click(screen.getByTestId('folder-row-vendor'))
    expect(screen.getByTestId('file-row-vendor/lib.js')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('folder-row-vendor'))
    expect(screen.queryByTestId('file-row-vendor/lib.js')).not.toBeInTheDocument()
  })

  it('folder badge reflects worst-of-descendants', () => {
    render(
      <FileTree
        files={[
          f('src/a.ts', 'unchanged'),
          f('src/b.ts', 'untracked'),
          f('src/c.ts', 'modified'),
        ]}
      />,
    )
    const folder = screen.getByTestId('folder-row-src')
    expect(folder.querySelector('[data-status="modified"]')).not.toBeNull()
  })
})


describe('FileTree — the filter chips are gone', () => {
  // Removed 2026-08-26. `FilesModePane` feeds this tree from the diff and
  // `mapChangeTypeToStatus` never returns `unchanged`, so `all` and `changed`
  // filtered on a predicate no production file could fail — two chips, one
  // list, always. `all` also PROMISED a whole-repository view the pane does
  // not have, sitting right under the scope segments it was mistaken for.
  function setup() {
    return render(
      <FileTree
        files={[
          f('plain.ts', 'unchanged'),
          f('mod.ts', 'modified'),
          f('done.ts', 'untracked'),
        ]}
      />,
    )
  }

  it('renders no filter chips at all', () => {
    setup()
    expect(screen.queryByTestId('filter-all')).toBeNull()
    expect(screen.queryByTestId('filter-changed')).toBeNull()
    expect(screen.queryByTestId('filter-ai-pending')).toBeNull()
  })

  it('shows every file it was handed, including an unchanged one', () => {
    // The caller decides the scope now; the tree renders what it is given.
    // An injected `unchanged` file is the Storybook/fixture path — production
    // cannot produce one, and it must still render rather than vanish.
    setup()
    expect(screen.getByTestId('file-row-plain.ts')).toBeInTheDocument()
    expect(screen.getByTestId('file-row-mod.ts')).toBeInTheDocument()
    expect(screen.getByTestId('file-row-done.ts')).toBeInTheDocument()
  })

  it('the count chip counts the whole list', () => {
    setup()
    expect(screen.getByText(/3 files/i)).toBeInTheDocument()
  })
})


describe('FileTree — selection + click', () => {
  it('click on file row fires onSelectFile(path)', () => {
    const onSelect = vi.fn()
    render(<FileTree files={[f('a.ts', 'modified')]} onSelectFile={onSelect} />)
    fireEvent.click(screen.getByTestId('file-row-a.ts'))
    expect(onSelect).toHaveBeenCalledWith('a.ts')
  })

  it('selected file row carries data-selected="true"', () => {
    render(
      <FileTree files={[f('a.ts', 'modified')]} selectedPath="a.ts" />,
    )
    expect(
      screen.getByTestId('file-row-a.ts').getAttribute('data-selected'),
    ).toBe('true')
  })

  it('non-selected file rows carry data-selected="false"', () => {
    render(
      <FileTree
        files={[f('a.ts', 'modified'), f('b.ts', 'untracked')]}
        selectedPath="a.ts"
      />,
    )
    expect(
      screen.getByTestId('file-row-b.ts').getAttribute('data-selected'),
    ).toBe('false')
  })

  // `onSelectFile` is optional and the row reaches it through `?.` on BOTH the
  // click and the keyboard path. The test used to fire a click and assert
  // nothing at all; it now watches the window `error` event, because that is
  // the only instrument that sees this failure — React 19 catches a throwing
  // handler and re-raises it through `reportError`, so `expect(...).not
  // .toThrow()` around fireEvent stays green on a row with the `?.` removed
  // (measured 2026-09-08 by deleting both guards).
  it('a row without onSelectFile stays inert instead of throwing', () => {
    const raised: string[] = []
    const onError = (e: ErrorEvent) => raised.push(String(e.error ?? e.message))
    window.addEventListener('error', onError)
    try {
      render(<FileTree files={[f('a.ts')]} />)
      const row = screen.getByTestId('file-row-a.ts')
      fireEvent.click(row)
      fireEvent.keyDown(row, { key: 'Enter' })

      expect(raised).toEqual([])
      // Inert: the row is still mounted and nothing selected it.
      expect(screen.getByTestId('file-row-a.ts').getAttribute('data-selected')).toBe('false')
    } finally {
      window.removeEventListener('error', onError)
    }
  })
})


describe('FileTree — per-file commit staging', () => {
  it('hides the staging column entirely when stagedPaths is undefined', () => {
    render(<FileTree files={[f('a.ts', 'modified')]} />)
    expect(screen.queryByTestId('file-stage-a.ts')).toBeNull()
  })

  it('renders a checked checkbox for each staged file', () => {
    render(
      <FileTree
        files={[f('a.ts', 'modified'), f('b.ts', 'modified')]}
        stagedPaths={new Set(['a.ts'])}
        onToggleStaged={vi.fn()}
      />,
    )
    expect(
      screen.getByTestId('file-stage-a.ts').getAttribute('data-staged'),
    ).toBe('true')
    expect(
      screen.getByTestId('file-stage-b.ts').getAttribute('data-staged'),
    ).toBe('false')
  })

  it('does not render a stage checkbox for unchanged files', () => {
    render(
      <FileTree
        files={[f('a.ts', 'unchanged'), f('b.ts', 'modified')]}
        stagedPaths={new Set()}
        onToggleStaged={vi.fn()}
      />,
    )
    expect(screen.queryByTestId('file-stage-a.ts')).toBeNull()
    expect(screen.getByTestId('file-stage-b.ts')).toBeInTheDocument()
  })

  it('clicking a file checkbox toggles via onToggleStaged([path], next)', () => {
    const onToggle = vi.fn()
    render(
      <FileTree
        files={[f('a.ts', 'modified')]}
        stagedPaths={new Set()}
        onToggleStaged={onToggle}
      />,
    )
    fireEvent.click(screen.getByTestId('file-stage-a.ts'))
    expect(onToggle).toHaveBeenCalledWith(['a.ts'], true)
  })

  it('folder checkbox is "all" when every descendant is staged', () => {
    render(
      <FileTree
        files={[
          f('src/a.ts', 'modified'),
          f('src/b.ts', 'untracked'),
          f('src/skip.ts', 'unchanged'),
        ]}
        stagedPaths={new Set(['src/a.ts', 'src/b.ts'])}
        onToggleStaged={vi.fn()}
      />,
    )
    expect(
      screen.getByTestId('folder-stage-src').getAttribute('data-staging'),
    ).toBe('all')
  })

  it('folder checkbox is "some" when partial selection', () => {
    render(
      <FileTree
        files={[
          f('src/a.ts', 'modified'),
          f('src/b.ts', 'modified'),
        ]}
        stagedPaths={new Set(['src/a.ts'])}
        onToggleStaged={vi.fn()}
      />,
    )
    expect(
      screen.getByTestId('folder-stage-src').getAttribute('data-staging'),
    ).toBe('some')
  })

  it('clicking a partially-staged folder checkbox stages all descendants', () => {
    const onToggle = vi.fn()
    render(
      <FileTree
        files={[f('src/a.ts', 'modified'), f('src/b.ts', 'modified')]}
        stagedPaths={new Set(['src/a.ts'])}
        onToggleStaged={onToggle}
      />,
    )
    fireEvent.click(screen.getByTestId('folder-stage-src'))
    expect(onToggle).toHaveBeenCalledWith(
      expect.arrayContaining(['src/a.ts', 'src/b.ts']),
      true,
    )
  })

  it('clicking a fully-staged folder checkbox unstages all descendants', () => {
    const onToggle = vi.fn()
    render(
      <FileTree
        files={[f('src/a.ts', 'modified'), f('src/b.ts', 'modified')]}
        stagedPaths={new Set(['src/a.ts', 'src/b.ts'])}
        onToggleStaged={onToggle}
      />,
    )
    fireEvent.click(screen.getByTestId('folder-stage-src'))
    expect(onToggle).toHaveBeenCalledWith(
      expect.arrayContaining(['src/a.ts', 'src/b.ts']),
      false,
    )
  })

  it('header counter shows N / M staged when staging context is active', () => {
    render(
      <FileTree
        files={[f('a.ts', 'modified'), f('b.ts', 'modified')]}
        stagedPaths={new Set(['a.ts'])}
        onToggleStaged={vi.fn()}
      />,
    )
    expect(screen.getByTestId('file-tree-staged-counter').textContent).toMatch(
      /1 \/ 2 staged/i,
    )
  })
})

describe('FileTree — empty is ambiguous', () => {
  it('lets the caller say WHY the list is empty', () => {
    // "no files in this task" is only true when the fetch succeeded. On
    // 2026-07-29 it was rendered over five real edits because the diff RPC had
    // failed, and nothing on screen hinted at that.
    render(<FileTree files={[]} emptyState={<p>diff unavailable</p>} />)
    expect(screen.getByText('diff unavailable')).toBeInTheDocument()
    expect(screen.queryByText(/no files in this task/i)).toBeNull()
  })

  it('keeps the default when the caller has nothing to add', () => {
    render(<FileTree files={[]} />)
    expect(screen.getByText(/no files in this task/i)).toBeInTheDocument()
  })
})
