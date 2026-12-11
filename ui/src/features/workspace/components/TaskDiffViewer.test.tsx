import { describe, expect, it, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'

// Stub the diff panel — its lib is irrelevant to the multi-file viewer behaviour, and
// bringing it in would just slow tests. Stubbed at the viewer's DIRECT child, the lazy
// wrapper: stubbing the module behind it would make every assertion wait on Suspense
// (the wrapper itself is covered by LazyDiffPanel.test.tsx).
vi.mock('./LazyDiffPanel', () => ({
  LazyDiffPanel: (props: {
    data?: { newFile?: { fileName?: string } }
    forceUnified?: boolean
  }) => (
    <div
      data-testid="diff-panel-stub"
      data-filename={props.data?.newFile?.fileName ?? ''}
      data-force-unified={String(Boolean(props.forceUnified))}
    />
  ),
}))

import { TaskDiffViewer } from './TaskDiffViewer'
import { diffHasNoBeforeSide } from '../lib/diff-sides'
import { splitDiffByFile } from '../lib/split-diff-by-file'


// ---------------------------------------------------------------------------
// splitDiffByFile — pure function unit tests
// ---------------------------------------------------------------------------


const TWO_FILE_DIFF = [
  'diff --git a/src/foo.py b/src/foo.py',
  'index 1111..2222 100644',
  '--- a/src/foo.py',
  '+++ b/src/foo.py',
  '@@ -1,2 +1,2 @@',
  '-old',
  '+new',
  'diff --git a/src/bar.py b/src/bar.py',
  'index 3333..4444 100644',
  '--- a/src/bar.py',
  '+++ b/src/bar.py',
  '@@ -10,1 +10,2 @@',
  ' context',
  '+added',
].join('\n')


describe('splitDiffByFile', () => {
  it('returns an empty map for an empty input', () => {
    expect(splitDiffByFile('').size).toBe(0)
  })

  it('splits a multi-file blob by `diff --git` markers', () => {
    const out = splitDiffByFile(TWO_FILE_DIFF)
    expect([...out.keys()]).toEqual(['src/foo.py', 'src/bar.py'])
  })

  it('extracts hunks per file from `@@` lines', () => {
    const out = splitDiffByFile(TWO_FILE_DIFF)
    const foo = out.get('src/foo.py')!
    expect(foo.hunks).toHaveLength(1)
    expect(foo.hunks[0]).toContain('@@ -1,2 +1,2 @@')
    expect(foo.hunks[0]).toContain('+new')
  })

  it('handles files with multiple hunks', () => {
    const blob = [
      'diff --git a/x b/x',
      '--- a/x',
      '+++ b/x',
      '@@ -1,1 +1,1 @@',
      '-a',
      '+b',
      '@@ -10,1 +10,1 @@',
      '-c',
      '+d',
    ].join('\n')
    const out = splitDiffByFile(blob)
    expect(out.get('x')!.hunks).toHaveLength(2)
  })

  it('handles a file with no hunks (e.g. zero-byte untracked) as empty list', () => {
    const blob = [
      'diff --git a/empty.txt b/empty.txt',
      'new file mode 100644',
      '--- /dev/null',
      '+++ b/empty.txt',
    ].join('\n')
    const out = splitDiffByFile(blob)
    expect(out.get('empty.txt')!.hunks).toEqual([])
  })

  it('preserves untracked-file blob path detection', () => {
    // Synthesised untracked block uses the same envelope.
    const blob = [
      'diff --git a/scratch.txt b/scratch.txt',
      'new file mode 100644',
      '--- /dev/null',
      '+++ b/scratch.txt',
      '@@ -0,0 +1,2 @@',
      '+draft',
      '+wip',
    ].join('\n')
    const out = splitDiffByFile(blob)
    expect(out.has('scratch.txt')).toBe(true)
    expect(out.get('scratch.txt')!.hunks[0]).toContain('+draft')
  })
})


// ---------------------------------------------------------------------------
// TaskDiffViewer — multi-file render
// ---------------------------------------------------------------------------


describe('diffHasNoBeforeSide', () => {
  it('is true for an explicit new-file header', () => {
    expect(diffHasNoBeforeSide('diff --git a/x b/x\nnew file mode 100644\n@@ -0,0 +1,1 @@\n+x')).toBe(true)
  })
  it('is true when the old side is /dev/null', () => {
    expect(diffHasNoBeforeSide('--- /dev/null\n+++ b/x\n@@ -0,0 +1,1 @@\n+x')).toBe(true)
  })
  it('is true for an empty-origin hunk (@@ -0,0)', () => {
    expect(diffHasNoBeforeSide('--- a/x\n+++ b/x\n@@ -0,0 +1,3 @@\n+a\n+b\n+c')).toBe(true)
  })
  it('is false for a normal modification with a before side', () => {
    expect(diffHasNoBeforeSide('--- a/x\n+++ b/x\n@@ -1,2 +1,2 @@\n-old\n+new')).toBe(false)
  })
})


describe('TaskDiffViewer — empty state', () => {
  it('renders the default empty slab when no files', () => {
    render(<TaskDiffViewer rawDiff="" files={[]} />)
    expect(screen.getByTestId('task-diff-viewer-empty')).toBeInTheDocument()
    expect(screen.getByText(/clean working tree/i)).toBeInTheDocument()
  })

  it('uses the caller-supplied empty slot if present', () => {
    render(
      <TaskDiffViewer
        rawDiff=""
        files={[]}
        emptyState={<div data-testid="custom-empty">none</div>}
      />,
    )
    expect(screen.getByTestId('custom-empty')).toBeInTheDocument()
  })
})


describe('TaskDiffViewer — file rows', () => {
  it('renders one article per file with the path + counts', () => {
    render(
      <TaskDiffViewer
        rawDiff={TWO_FILE_DIFF}
        files={[
          {
            path: 'src/foo.py',
            changeType: 'MODIFIED',
            linesAdded: 3,
            linesRemoved: 1,
            isUntracked: false,
          },
          {
            path: 'src/bar.py',
            changeType: 'MODIFIED',
            linesAdded: 1,
            linesRemoved: 0,
            isUntracked: false,
          },
        ]}
      />,
    )
    expect(screen.getByTestId('task-diff-viewer-file-0')).toBeInTheDocument()
    expect(screen.getByTestId('task-diff-viewer-file-1')).toBeInTheDocument()
    expect(screen.getByTestId('file-enrichment-row-0').textContent).toContain(
      'src/foo.py',
    )
    expect(screen.getByTestId('file-enrichment-row-0').textContent).toContain(
      '+3',
    )
    expect(screen.getByTestId('file-enrichment-row-0').textContent).toContain(
      '−1',
    )
  })

  it('flags untracked files with the «untracked» badge', () => {
    render(
      <TaskDiffViewer
        rawDiff="diff --git a/new.py b/new.py\n--- /dev/null\n+++ b/new.py\n@@ -0,0 +1,1 @@\n+x"
        files={[
          {
            path: 'new.py',
            changeType: 'ADDED',
            linesAdded: 1,
            linesRemoved: 0,
            isUntracked: true,
          },
        ]}
      />,
    )
    const row = screen.getByTestId('file-enrichment-row-0')
    expect(within(row).getByText('Untracked')).toBeInTheDocument()
  })

  // The split/unified default must follow the rendered diff BODY, not the
  // ``change_type`` label — a file created from nothing surfaces as MODIFIED
  // against some anchors (committed-on-task-branch / empty origin) but its
  // diff has no left side, so split is pure waste (the reported bug).
  it('forces unified for a creation even when change_type is MODIFIED', () => {
    render(
      <TaskDiffViewer
        rawDiff={'diff --git a/new.tsx b/new.tsx\nnew file mode 100644\n--- /dev/null\n+++ b/new.tsx\n@@ -0,0 +1,2 @@\n+a\n+b'}
        files={[
          {
            path: 'new.tsx',
            changeType: 'MODIFIED', // mislabelled by --name-status
            linesAdded: 2,
            linesRemoved: 0,
            isUntracked: false,
          },
        ]}
      />,
    )
    expect(screen.getByTestId('diff-panel-stub')).toHaveAttribute(
      'data-force-unified', 'true',
    )
  })

  it('keeps split for a genuine modification with a before side', () => {
    render(
      <TaskDiffViewer
        rawDiff={TWO_FILE_DIFF}
        files={[
          {
            path: 'src/foo.py',
            changeType: 'MODIFIED',
            linesAdded: 1,
            linesRemoved: 1,
            isUntracked: false,
          },
        ]}
      />,
    )
    expect(screen.getByTestId('diff-panel-stub')).toHaveAttribute(
      'data-force-unified', 'false',
    )
  })

  it('shows the path-heuristic marker for provisional unknown-path files', () => {
    render(
      <TaskDiffViewer
        rawDiff={TWO_FILE_DIFF}
        files={[
          {
            path: 'src/brand_new.py',
            changeType: 'ADDED',
            linesAdded: 5,
            linesRemoved: 0,
            isUntracked: true,
          },
        ]}
        enrichment={{
          fileBindings: [
            { path: 'src/brand_new.py', provisional: true },
          ],
        }}
      />,
    )
    expect(
      screen.getByTestId('file-enrichment-row-0-unknown-path'),
    ).toBeInTheDocument()
  })

  it('passes the per-file diff slice to the inner DiffPanel', () => {
    render(
      <TaskDiffViewer
        rawDiff={TWO_FILE_DIFF}
        files={[
          {
            path: 'src/foo.py',
            changeType: 'MODIFIED',
            linesAdded: 3,
            linesRemoved: 1,
            isUntracked: false,
          },
        ]}
      />,
    )
    const stub = screen.getByTestId('diff-panel-stub')
    expect(stub).toHaveAttribute('data-filename', 'src/foo.py')
  })
})


describe('TaskDiffViewer — selectedPath filter', () => {
  const FILES = [
    {
      path: 'src/foo.py',
      changeType: 'MODIFIED',
      linesAdded: 3,
      linesRemoved: 1,
      isUntracked: false,
    },
    {
      path: 'src/bar.py',
      changeType: 'MODIFIED',
      linesAdded: 1,
      linesRemoved: 0,
      isUntracked: false,
    },
  ]

  it('renders only the selected file when selectedPath is set', () => {
    render(
      <TaskDiffViewer
        rawDiff={TWO_FILE_DIFF}
        files={FILES}
        selectedPath="src/bar.py"
      />,
    )
    // Only one DiffPanel — for bar.
    const stubs = screen.getAllByTestId('diff-panel-stub')
    expect(stubs).toHaveLength(1)
    expect(stubs[0]).toHaveAttribute('data-filename', 'src/bar.py')
    // Foo's article must not be rendered.
    expect(screen.queryByTestId('task-diff-viewer-file-0')).not.toBeInTheDocument()
    expect(screen.getByTestId('task-diff-viewer-file-1')).toBeInTheDocument()
  })

  it('preserves the original file index in the FILE 02 / 02 marker', () => {
    render(
      <TaskDiffViewer
        rawDiff={TWO_FILE_DIFF}
        files={FILES}
        selectedPath="src/bar.py"
      />,
    )
    const row = screen.getByTestId('file-enrichment-row-1')
    expect(row.textContent).toContain('File 2 of 2')
  })

  it('falls back to a pick-a-file slab when selectedPath does not match any file', () => {
    render(
      <TaskDiffViewer
        rawDiff={TWO_FILE_DIFF}
        files={FILES}
        selectedPath="src/missing.py"
      />,
    )
    expect(screen.queryByTestId('diff-panel-stub')).not.toBeInTheDocument()
    expect(screen.getByText(/pick a file/i)).toBeInTheDocument()
  })

  it('renders every file when selectedPath is omitted (legacy / standalone use)', () => {
    render(<TaskDiffViewer rawDiff={TWO_FILE_DIFF} files={FILES} />)
    expect(screen.getAllByTestId('diff-panel-stub')).toHaveLength(2)
  })
})


// ---------------------------------------------------------------------------
// forceUnified — new files (untracked / ADDED) render unified-only.
// Modified / renamed files keep both split + unified available.
// «New» is derived from the diff payload (changeType + isUntracked), the
// same source ChangeBadge uses for the «untracked»/«added» tag — there's no
// second heuristic.
// ---------------------------------------------------------------------------


describe('TaskDiffViewer — forceUnified for new files', () => {
  const ADDED_DIFF =
    'diff --git a/new.py b/new.py\n--- /dev/null\n+++ b/new.py\n@@ -0,0 +1,1 @@\n+x'

  it('forces unified mode when the file is ADDED', () => {
    render(
      <TaskDiffViewer
        rawDiff={ADDED_DIFF}
        files={[
          {
            path: 'new.py',
            changeType: 'ADDED',
            linesAdded: 1,
            linesRemoved: 0,
            isUntracked: false,
          },
        ]}
        selectedPath="new.py"
      />,
    )
    expect(screen.getByTestId('diff-panel-stub')).toHaveAttribute(
      'data-force-unified',
      'true',
    )
  })

  it('forces unified mode when the file is untracked (synthesised diff)', () => {
    render(
      <TaskDiffViewer
        rawDiff={ADDED_DIFF}
        files={[
          {
            path: 'new.py',
            changeType: 'ADDED',
            linesAdded: 1,
            linesRemoved: 0,
            isUntracked: true,
          },
        ]}
        selectedPath="new.py"
      />,
    )
    expect(screen.getByTestId('diff-panel-stub')).toHaveAttribute(
      'data-force-unified',
      'true',
    )
  })

  it('does not force unified for MODIFIED files (both modes stay available)', () => {
    render(
      <TaskDiffViewer
        rawDiff={TWO_FILE_DIFF}
        files={[
          {
            path: 'src/foo.py',
            changeType: 'MODIFIED',
            linesAdded: 3,
            linesRemoved: 1,
            isUntracked: false,
          },
        ]}
        selectedPath="src/foo.py"
      />,
    )
    expect(screen.getByTestId('diff-panel-stub')).toHaveAttribute(
      'data-force-unified',
      'false',
    )
  })

  it('does not force unified for RENAMED files (both sides exist, split useful)', () => {
    render(
      <TaskDiffViewer
        rawDiff={TWO_FILE_DIFF}
        files={[
          {
            path: 'src/foo.py',
            changeType: 'RENAMED',
            linesAdded: 0,
            linesRemoved: 0,
            isUntracked: false,
          },
        ]}
        selectedPath="src/foo.py"
      />,
    )
    expect(screen.getByTestId('diff-panel-stub')).toHaveAttribute(
      'data-force-unified',
      'false',
    )
  })
})


describe('TaskDiffViewer — a partial diff says so', () => {
  it('names how many untracked files were left out', () => {
    render(
      <TaskDiffViewer
        rawDiff={'diff --git a/a.ts b/a.ts\n--- a/a.ts\n+++ b/a.ts\n@@ -1 +1 @@\n-x\n+y\n'}
        files={[{ path: 'a.ts', changeType: 'MODIFIED', linesAdded: 1, linesRemoved: 1, isUntracked: false }]}
        untrackedOmitted={24055}
      />,
    )
    // The count reaches the reviewer: approving a diff you were never shown
    // the whole of is the failure this guards.
    expect(screen.getByTestId('diff-partial-notice')).toHaveTextContent('24055')
  })

  it('stays silent when the diff is whole', () => {
    render(
      <TaskDiffViewer
        rawDiff={'diff --git a/a.ts b/a.ts\n--- a/a.ts\n+++ b/a.ts\n@@ -1 +1 @@\n-x\n+y\n'}
        files={[{ path: 'a.ts', changeType: 'MODIFIED', linesAdded: 1, linesRemoved: 1, isUntracked: false }]}
      />,
    )
    expect(screen.queryByTestId('diff-partial-notice')).toBeNull()
  })

  it('lets the caller replace the empty state', () => {
    // The parent knows whether "no files" means clean or broken; the default
    // card claims the reassuring one.
    render(
      <TaskDiffViewer
        rawDiff=""
        files={[]}
        emptyState={<p>diff unavailable</p>}
      />,
    )
    expect(screen.getByText('diff unavailable')).toBeInTheDocument()
    expect(screen.queryByText(/clean working tree/i)).toBeNull()
  })
})
