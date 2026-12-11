import { describe, expect, it } from 'vitest'
import type { OpenMergeRequest } from '../api/use-publish-review'
import type { ReviewedLine } from '../api/use-review-queue'
import type { CheckStatus, ReviewCheck } from './merge-check'
import {
  cappedListingNote,
  changeKey,
  changeSections,
  lineOf,
  mergeRequestOf,
  openMergeRequestsNote,
  reviewChanges,
  sourceLabel,
  type RepoMergeRequests,
  type ReviewChange,
} from './review-changes'

function line(overrides: Partial<ReviewedLine> = {}): ReviewedLine {
  return {
    repo_id: 'repo-a',
    branch: 'feat/x',
    coverage: {
      selected: 1,
      reused: 0,
      checked: 1,
      failed: 0,
      waived: 0,
      verdict: 'covered',
      reasons: {},
      rate: 1,
      rule_reach: null,
      unmeasurable_reason: '',
      reviewed_sha: '',
      reviewer_model: '',
      answered_by: {},
      rechecked_because: { 'no stored result for this file': 1 },
    },
    finding_count: 0,
    by_severity: {},
    updated_at: '2026-09-23T10:00:00Z',
    dismissed_count: 0,
    ...overrides,
  }
}

/**
 * A merge request as the gateway answers it. From the repository itself unless told
 * otherwise, and then — as forge-service writes it — its line IS its source branch.
 */
function mr(overrides: Partial<OpenMergeRequest> = {}): OpenMergeRequest {
  const source = overrides.source_branch ?? 'feat/x'
  return {
    provider_mr_id: '1',
    number: 1,
    title: 'Add a thing',
    source_branch: source,
    target_branch: 'main',
    web_url: 'https://forge.example/g/r/-/merge_requests/1',
    head_sha: 'abc',
    line: source,
    source_is_fork: false,
    source_repository: '',
    ...overrides,
  }
}

/** A pull request opened from a fork's `main`, as forge-service names it (ADR-181). */
function fork(number: number, overrides: Partial<OpenMergeRequest> = {}): OpenMergeRequest {
  return mr({
    provider_mr_id: String(number),
    number,
    source_branch: 'main',
    source_is_fork: true,
    source_repository: `someone-${number}/keycloak`,
    line: `pull/${number}`,
    ...overrides,
  })
}

function listing(overrides: Partial<RepoMergeRequests> = {}): RepoMergeRequests {
  return { repoId: 'repo-a', askable: true, mergeRequests: [], error: null, ...overrides }
}

describe('a change is a merge request when one is open from its branch', () => {
  it('joins a reviewed branch to the merge request opened from it', () => {
    const { withMergeRequest, withoutMergeRequest } = reviewChanges(
      [line()],
      [listing({ mergeRequests: [mr({ number: 10 })] })],
    )
    expect(withoutMergeRequest).toEqual([])
    expect(withMergeRequest).toHaveLength(1)
    expect(withMergeRequest[0].mergeRequest?.number).toBe(10)
    expect(withMergeRequest[0].line?.branch).toBe('feat/x')
    expect(withMergeRequest[0].key).toBe(changeKey('repo-a', 'feat/x'))
  })

  it('lists an open merge request nobody has reviewed yet', () => {
    const { withMergeRequest } = reviewChanges(
      [],
      [listing({ mergeRequests: [mr({ number: 9, source_branch: 'feat/partial' })] })],
    )
    expect(withMergeRequest).toHaveLength(1)
    expect(withMergeRequest[0].line).toBeNull()
    expect(withMergeRequest[0].branch).toBe('feat/partial')
  })

  it('does not join a merge request of ANOTHER repository with the same branch name', () => {
    const { withMergeRequest, withoutMergeRequest } = reviewChanges(
      [line({ repo_id: 'repo-a' })],
      [
        listing({ repoId: 'repo-a', mergeRequests: [] }),
        listing({ repoId: 'repo-b', mergeRequests: [mr({ number: 3 })] }),
      ],
    )
    expect(withoutMergeRequest.map((c) => c.repoId)).toEqual(['repo-a'])
    expect(withMergeRequest.map((c) => c.repoId)).toEqual(['repo-b'])
    expect(withMergeRequest[0].line).toBeNull()
  })

  it('puts the newest merge request first', () => {
    const { withMergeRequest } = reviewChanges(
      [],
      [
        listing({
          mergeRequests: [
            mr({ number: 9, source_branch: 'a' }),
            mr({ number: 10, source_branch: 'b' }),
          ],
        }),
      ],
    )
    expect(withMergeRequest.map((c) => c.mergeRequest?.number)).toEqual([10, 9])
  })

  it('takes the first merge request the forge lists when two share a branch', () => {
    const open = [mr({ number: 5 }), mr({ number: 7 })]
    const { withMergeRequest } = reviewChanges([], [listing({ mergeRequests: open })])
    expect(withMergeRequest).toHaveLength(1)
    expect(withMergeRequest[0].mergeRequest?.number).toBe(mergeRequestOf(open, 'feat/x')?.number)
  })
})

describe('"no merge request" is said only when it is known', () => {
  it('knows it when the repository was read and listed none for the branch', () => {
    const { withoutMergeRequest } = reviewChanges([line()], [listing({ mergeRequests: [] })])
    expect(withoutMergeRequest[0].mergeRequestsKnown).toBe(true)
  })

  it('knows it for a repository with no forge — it cannot have one', () => {
    const { withoutMergeRequest } = reviewChanges(
      [line()],
      [listing({ askable: false, mergeRequests: undefined })],
    )
    expect(withoutMergeRequest[0].mergeRequestsKnown).toBe(true)
  })

  it('does NOT know it when the forge could not be asked', () => {
    const { withoutMergeRequest } = reviewChanges(
      [line()],
      [listing({ mergeRequests: undefined, error: new Error('412') })],
    )
    expect(withoutMergeRequest[0].mergeRequestsKnown).toBe(false)
  })

  it('does NOT know it while the forge has not answered', () => {
    const { withoutMergeRequest } = reviewChanges([line()], [listing({ mergeRequests: undefined })])
    expect(withoutMergeRequest[0].mergeRequestsKnown).toBe(false)
  })
})

describe('branches without a merge request', () => {
  it('are ordered by when they were reviewed, newest first', () => {
    const { withoutMergeRequest } = reviewChanges(
      [
        line({ branch: 'old', updated_at: '2026-09-01T00:00:00Z' }),
        line({ branch: 'new', updated_at: '2026-09-23T00:00:00Z' }),
        line({ branch: 'unstamped', updated_at: '' }),
      ],
      [listing()],
    )
    expect(withoutMergeRequest.map((c) => c.branch)).toEqual(['new', 'old', 'unstamped'])
  })
})

function checked(status: CheckStatus): ReviewCheck {
  return { status, headline: '', detail: '', conditions: [] }
}

function change(key: string, withMr: boolean, known = true): ReviewChange {
  return {
    key, repoId: 'repo-a', branch: key, line: null,
    mergeRequest: withMr ? mr({ source_branch: key }) : null, mergeRequestsKnown: known,
  }
}

describe('changeSections — what needs a person comes first', () => {
  const entry = (key: string, status: CheckStatus, withMr = true, bySeverity = {}, known = true) => ({
    change: change(key, withMr, known), check: checked(status), bySeverity,
  })

  it('puts every merge request that is not passed under "Needs attention", most urgent first', () => {
    const sections = changeSections(
      [
        entry('a', 'not-reviewed'),
        entry('b', 'passed'),
        entry('c', 'incomplete'),
        entry('d', 'blocked'),
        entry('e', 'out-of-date'),
      ],
      true,
    )
    expect(sections.map((s) => s.title)).toEqual(['Needs attention', 'Passed review'])
    expect(sections[0].items.map((i) => i.change.key)).toEqual(['d', 'e', 'c', 'a'])
    expect(sections[1].items.map((i) => i.change.key)).toEqual(['b'])
  })

  it('orders blocked changes by how much blocks them — critical before high', () => {
    const sections = changeSections(
      [
        entry('few', 'blocked', true, { high: 1 }),
        entry('critical', 'blocked', true, { critical: 1 }),
        entry('many', 'blocked', true, { high: 3 }),
      ],
      true,
    )
    expect(sections[0].items.map((i) => i.change.key)).toEqual(['critical', 'many', 'few'])
  })

  it('keeps branches without a merge request in a section of their own on a forge project', () => {
    const sections = changeSections([entry('mr', 'passed'), entry('branch', 'blocked', false)], true)
    expect(sections.map((s) => s.title)).toEqual(['Passed review', 'Branches without a merge request'])
  })

  it('on a project with no forge, every branch is sorted by attention alone', () => {
    const sections = changeSections(
      [entry('x', 'passed', false), entry('y', 'incomplete', false)],
      false,
    )
    expect(sections.map((s) => s.title)).toEqual(['Needs attention', 'Passed review'])
  })

  it('leaves out a section with nothing in it', () => {
    expect(changeSections([entry('a', 'passed')], true).map((s) => s.title)).toEqual(['Passed review'])
    expect(changeSections([], true)).toEqual([])
  })

  it('does not file a branch as having no merge request while that is not known', () => {
    // Read before the forge answered, or after it refused. Seen live on 2026-09-24:
    // for the seconds the forge took, a branch whose merge request then appeared at
    // the top sat under "Branches without a merge request".
    const sections = changeSections(
      [entry('known', 'passed', false), entry('unknown', 'blocked', false, {}, false)],
      true,
    )
    expect(sections.map((s) => [s.title, s.items.map((i) => i.change.key)])).toEqual([
      ['Branches without a merge request', ['known']],
      ['Merge request not known', ['unknown']],
    ])
  })
})

describe('what the list says about open merge requests as a whole', () => {
  it('says it is reading while a forge has not answered', () => {
    expect(openMergeRequestsNote([listing({ mergeRequests: undefined })], false)).toBe(
      'Reading open merge requests…',
    )
  })

  it('keeps saying so while one forge has answered and another has not', () => {
    // The merge requests already listed are not all of them.
    expect(
      openMergeRequestsNote(
        [listing({ mergeRequests: [mr()] }), listing({ repoId: 'repo-b', mergeRequests: undefined })],
        true,
      ),
    ).toBe('Reading open merge requests…')
  })

  it('says none is open once every forge has answered with none — the control', () => {
    expect(openMergeRequestsNote([listing({ mergeRequests: [] })], false)).toBe(
      'No merge request is open.',
    )
  })

  it('says nothing about a forge that refused — its own notice names it', () => {
    expect(
      openMergeRequestsNote([listing({ mergeRequests: undefined, error: new Error('412') })], false),
    ).toBe('')
  })

  it('says nothing when merge requests are listed and every forge has answered', () => {
    expect(openMergeRequestsNote([listing({ mergeRequests: [mr()] })], true)).toBe('')
  })

  it('says nothing on a project whose repositories have no forge', () => {
    expect(openMergeRequestsNote([listing({ askable: false, mergeRequests: undefined })], false)).toBe('')
    expect(openMergeRequestsNote([], false)).toBe('')
  })
})


describe('a merge request from a fork is a change of its own (ADR-181)', () => {
  it('two forks opened from main are two changes, and neither is the base line', () => {
    // #52892 and #53203 on keycloak: keyed by their source branch they were ONE card, and that
    // card pointed at keycloak's own main.
    const { withMergeRequest } = reviewChanges(
      [],
      [listing({ mergeRequests: [fork(52892), fork(53203)] })],
    )
    expect(withMergeRequest.map((c) => c.key)).toEqual([
      changeKey('repo-a', 'pull/53203'),
      changeKey('repo-a', 'pull/52892'),
    ])
    expect(withMergeRequest.map((c) => c.branch)).not.toContain('main')
  })

  it('a review stored on the line is that merge request\u2019s review', () => {
    const { withMergeRequest, withoutMergeRequest } = reviewChanges(
      [line({ branch: 'pull/7' })],
      [listing({ mergeRequests: [fork(7)] })],
    )
    expect(withoutMergeRequest).toEqual([])
    expect(withMergeRequest[0].line?.branch).toBe('pull/7')
    expect(withMergeRequest[0].mergeRequest?.number).toBe(7)
  })

  it('finds a fork by its line, and never by its branch name', () => {
    const open = [fork(7), mr({ number: 8, source_branch: 'feat/y' })]
    expect(mergeRequestOf(open, 'pull/7')?.number).toBe(7)
    expect(mergeRequestOf(open, 'main')).toBeUndefined()
    expect(mergeRequestOf(open, 'feat/y')?.number).toBe(8)
  })

  it('reads an older forge-service as the source branch, and a fork with no line as none', () => {
    expect(lineOf({ line: '', source_branch: 'feat/x', source_is_fork: false })).toBe('feat/x')
    expect(lineOf({ line: '', source_branch: 'main', source_is_fork: true })).toBe('')
    expect(lineOf({ line: 'pull/9', source_branch: 'main', source_is_fork: true })).toBe('pull/9')
  })

  it('a fork with no line gets no card rather than its branch name', () => {
    const { withMergeRequest } = reviewChanges(
      [],
      [listing({ mergeRequests: [fork(9, { line: '' })] })],
    )
    expect(withMergeRequest).toEqual([])
  })

  it('names the source as the forge writes it', () => {
    expect(sourceLabel(mr({ source_branch: 'feat/x' }))).toBe('feat/x')
    expect(sourceLabel(fork(7, { source_branch: 'issues/53219', source_repository: 'jimmy/keycloak' })))
      .toBe('jimmy:issues/53219')
    expect(sourceLabel(fork(7, { source_repository: '' }))).toBe('main from a fork')
  })
})

describe('a listing that filled its page says so', () => {
  const name = (id: string) => ({ 'repo-a': 'keycloak', 'repo-b': 'big-crm' })[id] ?? id

  it('names the repository and the line any other merge request is reviewed as', () => {
    const note = cappedListingNote(
      [listing({ capped: true, provider: 'github', mergeRequests: [fork(1), fork(2)] })],
      name,
    )
    expect(note).toMatch(/2 most recently updated merge requests of keycloak/)
    expect(note).toMatch(/pull\/<number>/)
    expect(note).toMatch(/Review a branch/)
  })

  it('says nothing when every answer fitted its page', () => {
    expect(cappedListingNote([listing({ capped: false, mergeRequests: [fork(1)] })], name)).toBe('')
  })

  it('says nothing about a forge that has not answered', () => {
    expect(cappedListingNote([listing({ capped: true, mergeRequests: undefined })], name)).toBe('')
  })
})
