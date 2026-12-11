import { describe, expect, it } from 'vitest'
import { fixCommitsVerdict, type FixCommitsAnswer } from './fix-commits'

/**
 * The page reads the orchestrator's answer to "which commits on this line say they fix these open
 * defects" (DF-7.5) the way `list_defects` prints it: what was searched, what was found, and what could
 * not be searched — never "no commit" where nothing was read.
 */

function answer(over: Partial<FixCommitsAnswer> = {}): FixCommitsAnswer {
  return {
    commits: [],
    repositories: [{ repo_id: 'r1', repo_name: 'ai-council', searched: 'the default branch main', shallow: false, reason: '' }],
    cut: false,
    problem: '',
    unreadable_reason: '',
    ...over,
  }
}

describe('fixCommitsVerdict', () => {
  it('waits while the search is asked, and asks nothing when no defect is open', () => {
    expect(fixCommitsVerdict(undefined, ['aaaaaaaa'])).toEqual({ state: 'reading' })
    expect(fixCommitsVerdict(undefined, [])).toEqual({ state: 'nothing-open' })
  })

  it('names the cause when the search could not be asked or did not run', () => {
    expect(fixCommitsVerdict({ unread: 'the gateway answered 503' }, ['aaaaaaaa'])).toEqual({
      state: 'unread',
      cause: 'the gateway answered 503',
    })
    expect(fixCommitsVerdict(answer({ problem: 'the project does not exist any more' }), ['aaaaaaaa'])).toEqual({
      state: 'unread',
      cause: 'the project does not exist any more',
    })
  })

  it('says no repository was searched rather than that no commit fixes anything', () => {
    const verdict = fixCommitsVerdict(
      answer({ repositories: [{ repo_id: 'r1', repo_name: 'ai-council', searched: '', shallow: false, reason: "Council's clone cannot be read" }] }),
      ['aaaaaaaa'],
    )
    expect(verdict).toMatchObject({ state: 'read', searched: [], commits: [] })
    expect(verdict.state === 'read' && verdict.notSearched).toEqual([
      { repo: 'ai-council', reason: "Council's clone cannot be read" },
    ])
  })

  it('maps each commit to the defects it names, and keeps the repositories it was searched in', () => {
    const verdict = fixCommitsVerdict(
      answer({
        commits: [
          { repo_id: 'r1', sha: '0123456789abcdef', subject: 'Fixes aaaaaaaa, bbbbbbbb: the fix', defect_ids: ['aaaaaaaa', 'bbbbbbbb'] },
          { repo_id: 'r1', sha: 'fedcba9876543210', subject: 'Fixed aaaaaaaa again', defect_ids: ['aaaaaaaa'] },
        ],
        repositories: [{ repo_id: 'r1', repo_name: 'ai-council', searched: 'branch main', shallow: true, reason: '' }],
        cut: true,
      }),
      ['aaaaaaaa', 'bbbbbbbb', 'cccccccc'],
    )
    if (verdict.state !== 'read') throw new Error(verdict.state)
    expect(verdict.searched).toEqual(['ai-council'])
    expect(verdict.shallow).toEqual(['ai-council'])
    expect(verdict.cut).toBe(true)
    expect(verdict.byDefect.get('aaaaaaaa')?.map((c) => c.sha)).toEqual(['0123456789abcdef', 'fedcba9876543210'])
    expect(verdict.byDefect.get('bbbbbbbb')?.map((c) => c.repo)).toEqual(['ai-council'])
    expect(verdict.byDefect.has('cccccccc')).toBe(false)
  })

  it('does not mark a defect the page no longer shows as open', () => {
    const verdict = fixCommitsVerdict(
      answer({ commits: [{ repo_id: 'r1', sha: '01234567', subject: 'Fixes dddddddd', defect_ids: ['dddddddd'] }] }),
      ['aaaaaaaa'],
    )
    expect(verdict.state === 'read' && verdict.byDefect.size).toBe(0)
  })
})
