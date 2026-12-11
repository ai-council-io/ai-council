import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'

import { FilesModePane } from './FilesModePane'
import type { TaskCommit, TaskDiffFile, TaskDiffResponse } from '@/types/api'

// --------------------------------------------------------------------------- #
// The scope segments, driven by a real wire-shaped response.                   #
//                                                                             #
// The sibling suite (`FilesModePane.test.tsx`) injects `files` directly and   #
// therefore cannot exercise scoping at all — an injected list has no          #
// `in_working_tree` and no commits. This one feeds `useTaskDiff` instead.     #
// --------------------------------------------------------------------------- #

const diffCalls = vi.fn()
// THREE distinct reads now share one hook, and the mock must tell them apart
// the same way the server does — by the request, not by call order:
//   base            the task-anchored range: counts, timeline, "task total"
//   workingTreeOnly the HEAD-anchored range: the working-tree list AND body
//   commitSha       one past commit
let baseResponse: TaskDiffResponse | undefined
let worktreeResponse: TaskDiffResponse | undefined
let commitResponse: TaskDiffResponse | undefined
// TanStack keeps a retrying query in `pending`, so `isError` stays false while
// `data` is undefined. The pane reads `failureCount` to tell that apart from a
// clean first load; the mock must carry it or the honest-`—` path is untestable.
let baseFailureCount = 0

vi.mock('../api/use-task-diff', () => ({
  useTaskDiff: (
    _taskId: string | undefined,
    opts: { commitSha?: string; workingTreeOnly?: boolean } = {},
  ) => {
    diffCalls(opts)
    const fails = opts.commitSha || opts.workingTreeOnly ? 0 : baseFailureCount
    let data = baseResponse
    if (opts.commitSha) data = commitResponse
    else if (opts.workingTreeOnly) data = worktreeResponse
    return {
      data,
      isError: false,
      // Mirrors TanStack: while a query is still RETRYING, `error` stays null
      // and the cause lives in `failureReason`. A fixture that filled `error`
      // here would let the pane pass by reading a field the real one has not
      // set yet — the fixture vouching for the author's belief about it.
      error: null,
      failureReason: fails > 0
        ? new Error('agent-gateway dispatch failed: no agent connected')
        : null,
      isFetching: false,
      failureCount: fails,
      refetch: vi.fn(),
    }
  },
  useTaskDiffEnrichment: () => ({ data: undefined }),
}))

const commitBarProps = vi.fn()
vi.mock('./CommitBottomBar', () => ({
  CommitBottomBar: (props: unknown) => {
    commitBarProps(props)
    return <div data-testid="commit-bottom-bar" />
  },
}))
const diffViewerProps = vi.fn()
vi.mock('./TaskDiffViewer', () => ({
  TaskDiffViewer: (props: { files: { path: string }[]; selectedPath?: string }) => {
    diffViewerProps(props)
    return (
      <div
        data-testid="task-diff-viewer"
        data-files={props.files.map((f) => f.path).join(',')}
        data-selected={props.selectedPath ?? ''}
      />
    )
  },
}))
vi.mock('./DiffPanel', () => ({
  DiffPanel: () => <div data-testid="diff-panel" />,
}))


function wireFile(path: string, inWorkingTree: boolean): TaskDiffFile {
  return {
    path,
    old_path: '',
    change_type: 'MODIFIED',
    lines_added: 2,
    lines_removed: 1,
    is_untracked: false,
    in_working_tree: inWorkingTree,
  }
}

function wireCommit(over: Partial<TaskCommit> = {}): TaskCommit {
  return {
    sha: 'aaaaaaa1111111aaaaaaa1111111aaaaaaa11111',
    subject: 'feat: land it',
    author_name: 'igor',
    committed_at_unix: 1_760_000_000,
    lines_added: 5,
    lines_removed: 2,
    pushed: false,
    repo: '',
    files: [wireFile('committed.ts', false)],
    files_omitted: 0,
    ...over,
  }
}

function wireDiff(over: Partial<TaskDiffResponse> = {}): TaskDiffResponse {
  return {
    raw_diff: '',
    files: [],
    files_changed: 0,
    lines_added: 0,
    lines_removed: 0,
    head_sha: 'head',
    working_tree_hash: 'wt',
    base_commit: 'base',
    etag: 'e',
    not_modified: false,
    commits_ahead: -1,
    untracked_omitted: 0,
    ...over,
  }
}

function paths() {
  return screen
    .queryAllByTestId(/^file-row-/)
    .map((r) => r.getAttribute('data-testid')!.replace(/^file-row-/, ''))
}

beforeEach(() => {
  diffCalls.mockClear()
  commitBarProps.mockClear()
  diffViewerProps.mockClear()
  commitResponse = undefined
  baseFailureCount = 0
  // One task, two reads of the SAME moment (same head_sha / wt_hash, so no
  // skew): the cumulative range names both files, the HEAD-anchored one names
  // only the dirty one.
  baseResponse = wireDiff({
    files: [wireFile('dirty.ts', true), wireFile('committed.ts', false)],
    commits: [wireCommit()],
    commits_ahead: 1,
    commits_ahead_basis: 'branch_absent',
  })
  worktreeResponse = wireDiff({
    files: [wireFile('dirty.ts', true)],
    commits_ahead: -1,
    commits_ahead_basis: 'unknown',
  })
})


describe('FilesModePane — scope segments', () => {
  it('defaults to the working tree and shows only what is uncommitted', () => {
    render(<FilesModePane taskId="t-1" />)
    expect(screen.getByTestId('diff-scope-segments')).toHaveAttribute(
      'data-scope',
      'worktree',
    )
    expect(paths()).toEqual(['dirty.ts'])
  })

  it('all three segments render with their counts, active one included', () => {
    render(<FilesModePane taskId="t-1" />)
    expect(screen.getByTestId('diff-scope-worktree-count').textContent).toBe('1')
    expect(screen.getByTestId('diff-scope-commits-count').textContent).toBe('1')
    expect(screen.getByTestId('diff-scope-task-count').textContent).toBe('2')
  })

  it('task total keeps the cumulative list', () => {
    render(<FilesModePane taskId="t-1" />)
    fireEvent.click(screen.getByTestId('diff-scope-task'))
    expect(paths()).toEqual(['committed.ts', 'dirty.ts'])
  })

  it('a working tree with nothing dirty renders EMPTY, not the cumulative list', () => {
    // The discriminating input: a pane that ignores `in_working_tree` would
    // show both committed files here and look perfectly reasonable.
    baseResponse = wireDiff({
      files: [wireFile('a.ts', false), wireFile('b.ts', false)],
      commits: [wireCommit()],
    })
    worktreeResponse = wireDiff({ files: [] })
    render(<FilesModePane taskId="t-1" />)
    expect(paths()).toEqual([])
    expect(screen.getByTestId('diff-scope-worktree-count').textContent).toBe('0')
  })

  it('an agent that does not report working-tree state says so and falls back to task total', () => {
    baseResponse = wireDiff({
      files: [
        { path: 'a.ts', old_path: '', change_type: 'MODIFIED', lines_added: 1, lines_removed: 0, is_untracked: false },
      ],
    })
    render(<FilesModePane taskId="t-1" />)
    // An em dash, not a zero — a zero would read as "nothing is uncommitted".
    expect(screen.getByTestId('diff-scope-worktree-count').textContent).toBe('—')
    expect(screen.getByTestId('diff-scope-worktree')).toBeDisabled()
    expect(screen.getByTestId('diff-scope-segments')).toHaveAttribute(
      'data-scope',
      'task',
    )
    expect(paths()).toEqual(['a.ts'])
  })
})


describe('FilesModePane — staging follows the working tree, not the scope', () => {
  it('only uncommitted files are stageable', () => {
    render(<FilesModePane taskId="t-1" />)
    const props = commitBarProps.mock.calls.at(-1)![0] as {
      stageableCount: number
      stagedCount: number
    }
    // `committed.ts` matches HEAD; `git add` cannot stage it.
    expect(props.stageableCount).toBe(1)
    expect(props.stagedCount).toBe(1)
  })

  it('switching scope does not reset what the operator unticked', () => {
    render(<FilesModePane taskId="t-1" />)
    fireEvent.click(screen.getByTestId('file-stage-dirty.ts'))
    const before = commitBarProps.mock.calls.at(-1)![0] as { stagedCount: number }
    expect(before.stagedCount).toBe(0)
    fireEvent.click(screen.getByTestId('diff-scope-task'))
    fireEvent.click(screen.getByTestId('diff-scope-worktree'))
    const after = commitBarProps.mock.calls.at(-1)![0] as { stagedCount: number }
    expect(after.stagedCount).toBe(0)
  })

  it('the cumulative view offers no staging checkboxes at all', () => {
    render(<FilesModePane taskId="t-1" />)
    expect(screen.getByTestId('file-stage-dirty.ts')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('diff-scope-task'))
    expect(screen.queryByTestId('file-stage-committed.ts')).not.toBeInTheDocument()
    expect(screen.queryByTestId('file-stage-dirty.ts')).not.toBeInTheDocument()
  })
})


describe('FilesModePane — the commits scope', () => {
  it('shows the timeline instead of the file tree', () => {
    render(<FilesModePane taskId="t-1" />)
    fireEvent.click(screen.getByTestId('diff-scope-commits'))
    expect(screen.getByTestId('commit-timeline')).toBeInTheDocument()
    expect(screen.queryAllByTestId(/^file-row-/)).toEqual([])
  })

  it('asks for nothing until a commit is picked, then asks for THAT commit', () => {
    render(<FilesModePane taskId="t-1" />)
    fireEvent.click(screen.getByTestId('diff-scope-commits'))
    expect(screen.getByTestId('commit-diff-empty')).toBeInTheDocument()
    expect(
      diffCalls.mock.calls.some(([o]) => o.commitSha && o.enabled),
    ).toBe(false)

    commitResponse = wireDiff({
      files: [wireFile('committed.ts', true)],
      raw_diff: 'diff --git a/committed.ts b/committed.ts\n',
    })
    fireEvent.click(screen.getByTestId('commit-file-aaaaaaa-committed.ts'))

    const asked = diffCalls.mock.calls
      .map(([o]) => o)
      .filter((o) => o.commitSha)
    expect(asked.at(-1)).toMatchObject({
      commitSha: 'aaaaaaa1111111aaaaaaa1111111aaaaaaa11111',
      enabled: true,
    })
    expect(screen.getByTestId('task-diff-viewer')).toHaveAttribute(
      'data-selected',
      'committed.ts',
    )
  })
})


describe('FilesModePane — the unpushed line', () => {
  it('names the basis rather than a bare count', () => {
    render(<FilesModePane taskId="t-1" />)
    expect(screen.getByTestId('unpushed-line').textContent)
      .toContain('branch not on the remote yet')
  })

  it('renders on an UNMEASURABLE count instead of hiding', () => {
    baseResponse = wireDiff({
      files: [wireFile('dirty.ts', true)],
      commits_ahead: -1,
      commits_ahead_basis: 'unknown',
    })
    render(<FilesModePane taskId="t-1" />)
    const line = screen.getByTestId('unpushed-line')
    expect(line).toHaveAttribute('data-unknown', 'true')
    expect(line.textContent).toContain('unavailable')
  })

  it('stays hidden on a CONFIRMED zero', () => {
    baseResponse = wireDiff({
      files: [wireFile('dirty.ts', true)],
      commits_ahead: 0,
      commits_ahead_basis: 'upstream',
    })
    render(<FilesModePane taskId="t-1" />)
    expect(screen.queryByTestId('unpushed-line')).not.toBeInTheDocument()
  })
})


describe('FilesModePane — the working-tree scope reads its OWN range', () => {
  // The FILE LISTS of the two designs agree even on the overlap case, so a
  // test that only checks paths cannot tell them apart — measured: filtering
  // the base list by `in_working_tree` left all 16 earlier tests green. What
  // differs is the BODY and the per-file COUNTS, which is the whole reason the
  // scope has its own request.
  beforeEach(() => {
    // `both.ts` was committed in this task AND is dirty now. The cumulative
    // range therefore carries two rounds of edits; the HEAD-anchored one
    // carries only the second.
    baseResponse = wireDiff({
      files: [
        {
          path: 'both.ts', old_path: '', change_type: 'MODIFIED',
          lines_added: 40, lines_removed: 4, is_untracked: false,
          in_working_tree: true,
        },
      ],
      raw_diff: 'CUMULATIVE BODY — includes the committed hunks\n',
      commits: [wireCommit({ files: [wireFile('both.ts', false)] })],
    })
    worktreeResponse = wireDiff({
      files: [
        {
          path: 'both.ts', old_path: '', change_type: 'MODIFIED',
          lines_added: 2, lines_removed: 1, is_untracked: false,
          in_working_tree: true,
        },
      ],
      raw_diff: 'WORKING-TREE BODY — only the uncommitted edit\n',
    })
  })

  it('the BODY comes from the HEAD-anchored read', () => {
    render(<FilesModePane taskId="t-1" />)
    const props = diffViewerProps.mock.calls.at(-1)![0] as { rawDiff: string }
    expect(props.rawDiff).toContain('WORKING-TREE BODY')
    expect(props.rawDiff).not.toContain('CUMULATIVE BODY')
  })

  it('the per-file COUNTS come from the HEAD-anchored read', () => {
    render(<FilesModePane taskId="t-1" />)
    const props = diffViewerProps.mock.calls.at(-1)![0] as {
      files: { path: string; linesAdded: number; linesRemoved: number }[]
    }
    const both = props.files.find((f) => f.path === 'both.ts')!
    // 2/1 is this round; 40/4 is everything since the task base.
    expect([both.linesAdded, both.linesRemoved]).toEqual([2, 1])
  })

  it('the cumulative scope still shows the cumulative body and counts', () => {
    // The control. Without it, "the working-tree numbers appear" could equally
    // mean the base read was dropped everywhere.
    render(<FilesModePane taskId="t-1" />)
    fireEvent.click(screen.getByTestId('diff-scope-task'))
    const props = diffViewerProps.mock.calls.at(-1)![0] as {
      rawDiff: string
      files: { path: string; linesAdded: number; linesRemoved: number }[]
    }
    expect(props.rawDiff).toContain('CUMULATIVE BODY')
    const both = props.files.find((f) => f.path === 'both.ts')!
    expect([both.linesAdded, both.linesRemoved]).toEqual([40, 4])
  })
})


describe('FilesModePane — two reads have no common snapshot', () => {
  it('says so when the two reads describe DIFFERENT moments', () => {
    // The operator commits from this very panel: the base-anchored read lands
    // before the commit, the HEAD-anchored one after. Both halves are
    // individually correct and the pair is not.
    worktreeResponse = wireDiff({
      files: [wireFile('dirty.ts', true)],
      head_sha: 'head-AFTER-the-commit',
    })
    render(<FilesModePane taskId="t-1" />)
    expect(screen.getByTestId('diff-snapshot-skew')).toBeInTheDocument()
  })

  it('stays quiet when both reads describe the same moment', () => {
    // The control: identical identity on both, which is the ordinary case.
    // Without it, a note that ALWAYS renders would pass the test above.
    render(<FilesModePane taskId="t-1" />)
    expect(screen.queryByTestId('diff-snapshot-skew')).not.toBeInTheDocument()
  })

  it('stays quiet in the cumulative scope, which uses ONE read', () => {
    worktreeResponse = wireDiff({
      files: [wireFile('dirty.ts', true)],
      head_sha: 'head-AFTER-the-commit',
    })
    render(<FilesModePane taskId="t-1" />)
    fireEvent.click(screen.getByTestId('diff-scope-task'))
    expect(screen.queryByTestId('diff-snapshot-skew')).not.toBeInTheDocument()
  })
})

// --------------------------------------------------------------------------- #
// A count is a fact only when a snapshot arrived.                              #
//                                                                             #
// Measured live 2026-08-26: with the agent gone, `/diff` answered 503 on every #
// attempt and the header read `working tree 0 · commits 0 · task total 0`      #
// beside "clean working tree — nothing to diff". Three confident zeros over a  #
// tree nobody could read, and the reassuring direction is the one that does    #
// not get re-checked.                                                          #
// --------------------------------------------------------------------------- #

describe('an unread diff reports "not measured", never zero', () => {
  function counts() {
    return (['worktree', 'commits', 'task'] as const).map(
      (k) => screen.getByTestId(`diff-scope-${k}-count`).textContent,
    )
  }

  it('prints an em dash on every segment while the read keeps failing', () => {
    // The state the live stand was in: no snapshot, attempts already failed,
    // and `isError` still false because the query is between retries.
    baseResponse = undefined
    worktreeResponse = undefined
    baseFailureCount = 2

    render(<FilesModePane taskId="t1" active />)

    expect(counts()).toEqual(['—', '—', '—'])
  })

  it('says the diff is unavailable instead of "clean working tree"', () => {
    baseResponse = undefined
    worktreeResponse = undefined
    baseFailureCount = 2

    render(<FilesModePane taskId="t1" active />)

    // The cause the server gave, not a reassurance.
    expect(screen.getByText(/no agent connected/i)).toBeInTheDocument()
  })

  it('marks the segments as unmeasured for anything reading the DOM', () => {
    baseResponse = undefined
    worktreeResponse = undefined
    baseFailureCount = 2

    render(<FilesModePane taskId="t1" active />)

    for (const k of ['worktree', 'commits', 'task']) {
      expect(screen.getByTestId(`diff-scope-${k}`)).toHaveAttribute(
        'data-measured',
        'false',
      )
    }
  })

  it('CONTROL: a snapshot that arrived still prints real numbers', () => {
    // Without this the suite passes on a pane that prints "—" unconditionally,
    // which would hide the counts the feature exists to show.
    baseFailureCount = 0

    render(<FilesModePane taskId="t1" active />)

    expect(counts()).toEqual(['1', '1', '2'])
    expect(screen.getByTestId('diff-scope-task')).toHaveAttribute(
      'data-measured',
      'true',
    )
  })

  it('CONTROL: a clean first load does not flash the unavailable card', () => {
    // No data yet and nothing has failed — the honest state is "not measured",
    // but NOT "unavailable". Gating the card on `data === undefined` alone
    // would put a red card on every open.
    baseResponse = undefined
    worktreeResponse = undefined
    baseFailureCount = 0

    render(<FilesModePane taskId="t1" active />)

    // Asserts ONLY the card. The counts on this input are the count
    // mechanism's business, and a control that also reacts to the mutation
    // under test is not a control — it just widens the blast radius and makes
    // a red run harder to attribute.
    expect(screen.queryByText(/no agent connected/i)).not.toBeInTheDocument()
  })
})
