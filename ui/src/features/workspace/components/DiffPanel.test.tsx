import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import type { DiffData } from '../types/diff-data'


// ---------------------------------------------------------------------------
// Mock @git-diff-view/react — its real implementation pulls in lowlight +
// hast-util-to-html and renders a heavy DOM that's not relevant to T6.5
// scope (we ship our own chrome around the lib). Stub to a tiny div.
// ---------------------------------------------------------------------------

const { mockDiffView } = vi.hoisted(() => ({
  mockDiffView: vi.fn<(props: Record<string, unknown>) => null>(() => null),
}))

vi.mock('@git-diff-view/react', () => ({
  DiffView: (props: Record<string, unknown>) => {
    mockDiffView(props)
    return (
      <div
        data-testid="diff-view-stub"
        data-mode={String(props.diffViewMode)}
      />
    )
  },
  DiffModeEnum: {
    Split: 3,
    Unified: 4,
  },
}))


// Don't actually import the lib's CSS in tests — vitest can't parse CSS.
vi.mock('@git-diff-view/react/styles/diff-view-pure.css', () => ({}))


import { DiffPanel } from './DiffPanel'


function makeDiffData(): DiffData {
  return {
    oldFile: { fileName: 'src/foo.ts', fileLang: 'typescript', content: 'const a = 1' },
    newFile: { fileName: 'src/foo.ts', fileLang: 'typescript', content: 'const a = 2' },
    hunks: [
      '@@ -1,1 +1,1 @@\n-const a = 1\n+const a = 2',
      '@@ -10,3 +10,4 @@\n  context\n-removed\n+added line a\n+added line b',
    ],
  }
}


describe('DiffPanel — empty state', () => {
  it('says there is no diff yet when data is undefined', () => {
    render(<DiffPanel />)
    expect(screen.getByText(/no diff yet/i)).toBeInTheDocument()
    expect(screen.queryByTestId('diff-view-stub')).not.toBeInTheDocument()
  })

  it('says where a diff will come from', () => {
    render(<DiffPanel />)
    expect(screen.getByText(/files the agent edits show up here/i)).toBeInTheDocument()
  })
})


describe('DiffPanel — populated state', () => {
  it('renders the DiffView lib when data provided', () => {
    render(<DiffPanel data={makeDiffData()} />)
    expect(screen.getByTestId('diff-view-stub')).toBeInTheDocument()
    expect(screen.queryByText(/no diff yet/i)).not.toBeInTheDocument()
  })

  it('starts in Split mode by default', () => {
    render(<DiffPanel data={makeDiffData()} />)
    expect(screen.getByTestId('diff-view-stub').getAttribute('data-mode')).toBe('3')
  })

  it('toggle flips between Split (3) and Unified (4)', () => {
    render(<DiffPanel data={makeDiffData()} />)
    fireEvent.click(screen.getByTestId('diff-mode-unified'))
    expect(screen.getByTestId('diff-view-stub').getAttribute('data-mode')).toBe('4')
    fireEvent.click(screen.getByTestId('diff-mode-split'))
    expect(screen.getByTestId('diff-view-stub').getAttribute('data-mode')).toBe('3')
  })

  it('renders one control strip per hunk', () => {
    render(<DiffPanel data={makeDiffData()} />)
    expect(screen.getByTestId('hunk-control-0')).toBeInTheDocument()
    expect(screen.getByTestId('hunk-control-1')).toBeInTheDocument()
  })

  it('numbers each hunk in words, once', () => {
    // Hunks ARE a sequence, so they are numbered — but once, in words, not as a
    // zero-padded marker beside a second copy of the same number.
    render(<DiffPanel data={makeDiffData()} />)
    expect(screen.getByTestId('hunk-control-0')).toHaveTextContent(/^Hunk 1 of 2/)
    expect(screen.getByTestId('hunk-control-1')).toHaveTextContent(/^Hunk 2 of 2/)
    expect(screen.queryByText('01')).toBeNull()
  })

  it('renders summary chip with hunk count', () => {
    render(<DiffPanel data={makeDiffData()} />)
    expect(screen.getByText(/2 hunks/i)).toBeInTheDocument()
  })

  it('renders file name in header', () => {
    render(<DiffPanel data={makeDiffData()} />)
    expect(screen.getByText('src/foo.ts')).toBeInTheDocument()
  })
})


describe('DiffPanel — forceUnified locks the mode for new files', () => {
  // New files (untracked / ADDED) have no «before» side, so split is pure
  // waste of horizontal real-estate. The caller (TaskDiffViewer) flips
  // ``forceUnified`` on for new files; DiffPanel honours that by rendering
  // unified-only and hiding the split toggle entirely — no disabled-state
  // gymnastics, just a single-mode header.
  it('renders the DiffView in unified mode when forceUnified is set', () => {
    render(<DiffPanel data={makeDiffData()} forceUnified />)
    expect(screen.getByTestId('diff-view-stub').getAttribute('data-mode')).toBe('4')
  })

  it('hides the split toggle button when forceUnified is set', () => {
    render(<DiffPanel data={makeDiffData()} forceUnified />)
    expect(screen.queryByTestId('diff-mode-split')).toBeNull()
    // Unified button stays — it's the only valid mode left.
    expect(screen.getByTestId('diff-mode-unified')).toBeInTheDocument()
  })

  it('still renders both toggle buttons by default (forceUnified omitted)', () => {
    render(<DiffPanel data={makeDiffData()} />)
    expect(screen.getByTestId('diff-mode-split')).toBeInTheDocument()
    expect(screen.getByTestId('diff-mode-unified')).toBeInTheDocument()
  })
})


describe('DiffPanel — accept/reject removed in favour of per-file staging', () => {
  // Per-hunk Accept / Reject buttons were removed once per-file commit
  // staging took over the "what lands in the next commit" decision —
  // see CommitBottomBar + FileTree's checkbox column.  These assertions
  // pin the removal so a future drive-by re-introduction trips a test.
  it('does not render an accept button on any hunk', () => {
    render(<DiffPanel data={makeDiffData()} />)
    expect(screen.queryByTestId('hunk-accept-0')).toBeNull()
    expect(screen.queryByTestId('hunk-accept-1')).toBeNull()
  })

  it('does not render a reject button on any hunk', () => {
    render(<DiffPanel data={makeDiffData()} />)
    expect(screen.queryByTestId('hunk-reject-0')).toBeNull()
    expect(screen.queryByTestId('hunk-reject-1')).toBeNull()
  })

  it('does not render a per-hunk status pill', () => {
    render(<DiffPanel data={makeDiffData()} />)
    expect(screen.queryByTestId('hunk-status-0')).toBeNull()
  })
})
