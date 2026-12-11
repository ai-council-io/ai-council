import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'

import { CommitTimeline } from './CommitTimeline'
import type { TaskCommit, TaskDiffFile } from '@/types/api'


function file(path: string): TaskDiffFile {
  return {
    path,
    old_path: '',
    change_type: 'MODIFIED',
    lines_added: 3,
    lines_removed: 1,
    is_untracked: false,
  }
}

function commit(over: Partial<TaskCommit> = {}): TaskCommit {
  return {
    sha: 'a3f9c21deadbeefa3f9c21deadbeefa3f9c21dea',
    subject: 'fix: separate the two facts',
    author_name: 'igor',
    committed_at_unix: 1_760_000_000,
    lines_added: 12,
    lines_removed: 4,
    pushed: false,
    repo: '',
    files: [file('a.ts')],
    files_omitted: 0,
    ...over,
  }
}


describe('CommitTimeline', () => {
  it('renders one row per commit, newest first as given', () => {
    render(
      <CommitTimeline
        commits={[
          commit({ sha: '1111111aaaa', subject: 'newer' }),
          commit({ sha: '2222222bbbb', subject: 'older' }),
        ]}
      />,
    )
    expect(screen.getByTestId('commit-row-1111111')).toBeInTheDocument()
    expect(screen.getByTestId('commit-row-2222222')).toBeInTheDocument()
    expect(screen.getByText('newer')).toBeInTheDocument()
  })

  it('the pushed marker distinguishes what Push would send from what it would not', () => {
    // The load-bearing signal of the whole component. Both states rendered in
    // one tree so a version that prints one glyph everywhere fails.
    render(
      <CommitTimeline
        commits={[
          commit({ sha: '1111111aaaa', pushed: false }),
          commit({ sha: '2222222bbbb', pushed: true }),
        ]}
      />,
    )
    const local = screen.getByTestId('commit-pushed-1111111')
    const sent = screen.getByTestId('commit-pushed-2222222')
    expect(local).toHaveAttribute('data-pushed', 'false')
    expect(sent).toHaveAttribute('data-pushed', 'true')
    expect(local.textContent).not.toBe(sent.textContent)
    expect(screen.getByTestId('commit-timeline-unpushed').textContent)
      .toContain('1 unpushed')
  })

  it('the newest commit opens by default and the rest do not', () => {
    render(
      <CommitTimeline
        commits={[
          commit({ sha: '1111111aaaa', files: [file('newest.ts')] }),
          commit({ sha: '2222222bbbb', files: [file('older.ts')] }),
        ]}
      />,
    )
    expect(screen.getByTestId('commit-file-1111111-newest.ts')).toBeInTheDocument()
    expect(screen.queryByTestId('commit-file-2222222-older.ts')).not.toBeInTheDocument()
  })

  it('expanding a commit reveals its files; collapsing hides them again', () => {
    render(
      <CommitTimeline
        commits={[
          commit({ sha: '1111111aaaa', files: [file('a.ts')] }),
          commit({ sha: '2222222bbbb', files: [file('b.ts')] }),
        ]}
      />,
    )
    fireEvent.click(screen.getByTestId('commit-expand-2222222'))
    expect(screen.getByTestId('commit-file-2222222-b.ts')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('commit-expand-2222222'))
    expect(screen.queryByTestId('commit-file-2222222-b.ts')).not.toBeInTheDocument()
  })

  it('clicking a file asks for THAT commit and THAT path; clicking the row asks for the whole commit', () => {
    const onSelect = vi.fn()
    render(
      <CommitTimeline
        commits={[commit({ sha: '1111111aaaa', files: [file('a.ts')] })]}
        onSelectCommitFile={onSelect}
      />,
    )
    fireEvent.click(screen.getByTestId('commit-file-1111111-a.ts'))
    expect(onSelect).toHaveBeenCalledWith('1111111aaaa', 'a.ts')
    fireEvent.click(screen.getByTestId('commit-open-1111111'))
    expect(onSelect).toHaveBeenLastCalledWith('1111111aaaa', '')
  })

  it('a truncated timeline says so instead of looking whole', () => {
    render(<CommitTimeline commits={[commit()]} commitsOmitted={7} />)
    expect(screen.getByTestId('commit-timeline-omitted').textContent)
      .toContain('7 older')
  })

  it('a truncated FILE list inside one commit says so on that commit', () => {
    render(
      <CommitTimeline
        commits={[commit({ sha: '1111111aaaa', files: [file('a.ts')], files_omitted: 4 })]}
      />,
    )
    expect(screen.getByTestId('commit-files-omitted-1111111').textContent)
      .toContain('4 more')
  })

  it('an empty timeline says nothing was committed — and yields to the parent when it knows better', () => {
    const { rerender } = render(<CommitTimeline commits={[]} />)
    expect(screen.getByText(/no local commits/i)).toBeInTheDocument()
    rerender(
      <CommitTimeline commits={[]} emptyState={<div data-testid="why">diff unavailable</div>} />,
    )
    expect(screen.getByTestId('why')).toBeInTheDocument()
    expect(screen.queryByText(/Nothing has been committed/i)).not.toBeInTheDocument()
  })
})
