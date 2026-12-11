import { describe, expect, it } from 'vitest'
import type { BranchItem } from '@/features/branches/api/use-branches'
import type { ReviewCoverage } from '../api/use-review-state'
import {
  ATTENTION_ORDER,
  BLOCKING_SEVERITIES,
  checkForChange,
  fromReviewState,
  judgedNothing,
  reviewCheck,
  sameCommit,
  type ReviewCheckInput,
} from './merge-check'

const HEAD = '675321f0c1d2e3f4a5b6c7d8e9f0a1b2c3d4e5f6'
/** Whoever the project chose — a fixture's input, not a default this screen knows. */
const REVIEWER = 'claude-sonnet-5'

function coverage(over: Partial<ReviewCoverage> = {}): ReviewCoverage {
  return {
    selected: 3,
    reused: 1,
    checked: 2,
    failed: 0,
    waived: 0,
    verdict: 'covered',
    reasons: {},
    rate: 1,
    rule_reach: { with_rules: 3, without_rules: 0, unknown: 0, entity_rules_could_not_bind: 0 },
    unmeasurable_reason: '',
    reviewed_sha: HEAD,
    reviewer_model: REVIEWER,
    answered_by: { [REVIEWER]: 3 },
    rechecked_because: { 'no stored result for this file': 2 },
    ...over,
  }
}

function check(over: Partial<ReviewCheckInput> = {}) {
  return reviewCheck({
    coverage: coverage(),
    unavailable: '',
    bySeverity: {},
    headSha: HEAD,
    base: { kind: 'recorded', name: 'master' },
    mergeTarget: 'master',
    subject: '!10',
    dismissed: 0,
    ...over,
  })
}

const stateOf = (result: ReturnType<typeof check>, key: string) =>
  result.conditions.find((c) => c.key === key)?.state

describe('the owner’s rule', () => {
  it('blocks on critical and high, and on nothing else', () => {
    expect(BLOCKING_SEVERITIES).toEqual(['critical', 'high'])
  })

  it('a critical or a high finding blocks, and says how many of each', () => {
    const result = check({ bySeverity: { critical: 1, high: 2, medium: 4 } })
    expect(result.status).toBe('blocked')
    expect(result.headline).toBe('Blocked by review')
    expect(result.detail).toBe('1 critical and 2 high problems must be fixed before merging.')
    expect(stateOf(result, 'problems')).toBe('failed')
  })

  it('medium, low and info do not block — they are named as fixable later', () => {
    const result = check({ bySeverity: { medium: 2, low: 1, info: 1 } })
    expect(result.status).toBe('passed')
    expect(result.headline).toBe('Review passed')
    expect(result.detail).toBe('No critical or high problems. 4 smaller problems can be fixed later.')
  })

  it('a review with nothing found and every condition met passes', () => {
    const result = check()
    expect(result.status).toBe('passed')
    expect(result.detail).toBe('No critical or high problems.')
    expect(result.conditions.every((c) => c.state === 'met')).toBe(true)
  })

  it('an ungraded finding is not ruled minor — the review is incomplete, not passed', () => {
    const result = check({ bySeverity: { '': 1, low: 1 } })
    expect(result.status).toBe('incomplete')
    expect(stateOf(result, 'problems')).toBe('unknown')
  })
})

describe('which commit was reviewed', () => {
  it('new commits since the review make it out of date', () => {
    const result = check({ headSha: 'aaaaaaaa11111111' })
    expect(result.status).toBe('out-of-date')
    expect(result.detail).toBe('!10 has commits the review has not seen. Review again to check them.')
    const commit = result.conditions.find((c) => c.key === 'commit')!
    expect(commit.state).toBe('failed')
    expect(commit.detail).toBe(`Reviewed at 675321f0 by ${REVIEWER}; the head is now aaaaaaaa.`)
  })

  it('the row names the model that reviewed — the project chooses it, so the page says it', () => {
    const commit = check().conditions.find((c) => c.key === 'commit')!
    expect(commit.state).toBe('met')
    expect(commit.label).toBe(`Reviewed at 675321f0 by ${REVIEWER}`)
  })

  it('a review that recorded no model is not given one — the control', () => {
    const commit = check({ coverage: coverage({ reviewer_model: '' }) })
      .conditions.find((c) => c.key === 'commit')!
    expect(commit.label).toBe('Reviewed at 675321f0')
  })

  it('names the range a branch review judged, from where the branch left its base (ADR-169)', () => {
    const commit = check({ coverage: coverage({ reviewed_from_sha: 'b4d45975aa' }) })
      .conditions.find((c) => c.key === 'commit')!
    expect(commit.label).toBe(`Reviewed b4d45975..675321f0 by ${REVIEWER}`)
  })

  it('says which merge a merged branch was reviewed as', () => {
    const commit = check({
      coverage: coverage({ reviewed_from_sha: 'b4d45975aa', merged_in_sha: '4ef529ea77' }),
    }).conditions.find((c) => c.key === 'commit')!
    expect(commit.label).toBe(`Reviewed b4d45975..675321f0 by ${REVIEWER}, as merged in 4ef529ea`)
  })

  it('a blocking finding still blocks after the head moved — only a new review clears it', () => {
    const result = check({ headSha: 'aaaaaaaa11111111', bySeverity: { high: 1 } })
    expect(result.status).toBe('blocked')
    expect(stateOf(result, 'commit')).toBe('failed')
  })

  it('a review that did not record its commit cannot pass', () => {
    const result = check({ coverage: coverage({ reviewed_sha: '' }) })
    expect(result.status).toBe('incomplete')
    expect(result.detail).toBe('Reviewed commit not recorded.')
  })

  it('an unknown head leaves the commit unproven, not current', () => {
    const result = check({ headSha: '' })
    expect(result.status).toBe('incomplete')
    expect(stateOf(result, 'commit')).toBe('unknown')
  })

  it('an abbreviated id names the same commit; a different one does not', () => {
    expect(sameCommit(HEAD, HEAD.slice(0, 8))).toBe(true)
    expect(sameCommit(HEAD.toUpperCase(), HEAD)).toBe(true)
    expect(sameCommit(HEAD, 'deadbeef')).toBe(false)
    expect(sameCommit(HEAD, HEAD.slice(0, 5)), 'five characters prove nothing').toBe(false)
    expect(sameCommit('', HEAD)).toBe(false)
  })
})

describe('how much was looked at, and for what', () => {
  it('files that could not be reviewed leave it incomplete, with the reasons', () => {
    const result = check({
      coverage: coverage({
        checked: 1, reused: 0, failed: 2, verdict: 'partial',
        reasons: { agent_run_timed_out: 2 },
      }),
    })
    expect(result.status).toBe('incomplete')
    const files = result.conditions.find((c) => c.key === 'files')!
    expect(files.label).toBe('1 of 3 changed files reviewed')
    expect(files.detail).toBe('Not reviewed: 2 — agent run timed out.')
  })

  it('a reason that is a sentence keeps its identifiers — only a bare token is opened', () => {
    const result = check({
      coverage: coverage({
        checked: 2, reused: 0, failed: 1, verdict: 'partial',
        reasons: { 'ReviewGroupError: the reply has no examined_files entry': 1 },
      }),
    })
    expect(result.conditions.find((c) => c.key === 'files')?.detail).toBe(
      'Not reviewed: 1 — ReviewGroupError: the reply has no examined_files entry.',
    )
  })

  it('no rule to check against is a failed condition, never a clean pass', () => {
    const result = check({
      coverage: coverage({
        rule_reach: { with_rules: 0, without_rules: 3, unknown: 0, entity_rules_could_not_bind: 0 },
      }),
    })
    expect(result.status).toBe('incomplete')
    expect(result.detail).toBe('No rules to check against.')
  })

  it('rules that could not be read are unknown, and a review without the record cannot pass', () => {
    expect(
      stateOf(check({
        coverage: coverage({
          rule_reach: { with_rules: 1, without_rules: 0, unknown: 2, entity_rules_could_not_bind: 0 },
        }),
      }), 'rules'),
    ).toBe('unknown')
    expect(check({ coverage: coverage({ rule_reach: null }) }).status).toBe('incomplete')
  })

  it('a change with nothing reviewable passes on its files condition', () => {
    const result = check({ coverage: coverage({ selected: 0, checked: 0, reused: 0, rate: null }) })
    expect(result.conditions.find((c) => c.key === 'files')?.label).toBe(
      'No reviewable files in this change',
    )
    expect(result.status).toBe('passed')
  })
})

describe('what the review compared with', () => {
  it('another base than the merge target leaves it incomplete', () => {
    const result = check({ base: { kind: 'inferred', name: 'develop' } })
    expect(result.status).toBe('incomplete')
    expect(result.detail).toBe('Compared with develop, but !10 merges into master.')
  })

  it('a base nobody knows is left out rather than failed', () => {
    const result = check({ base: { kind: 'unknown', why: 'the branch list has not been read' } })
    expect(result.conditions.map((c) => c.key)).not.toContain('base')
    expect(result.status).toBe('passed')
  })

  it('a branch without a merge request has no target to compare with', () => {
    const result = check({ mergeTarget: '', subject: 'This branch' })
    expect(result.conditions.map((c) => c.key)).not.toContain('base')
  })
})

describe('before there is a review to judge', () => {
  it('names a change nobody reviewed, and never as clean', () => {
    const result = check({ coverage: null })
    expect(result.status).toBe('not-reviewed')
    expect(result.detail).toBe('Nobody has reviewed !10 yet — that is not a clean bill.')
    expect(result.conditions).toEqual([])
  })

  it('an unreadable review is unavailable, whatever the coverage says', () => {
    const result = check({ unavailable: 'neo4j did not answer' })
    expect(result.status).toBe('unavailable')
    expect(result.detail).toBe('neo4j did not answer')
  })

  it('a review still on its way is loading', () => {
    expect(check({ coverage: undefined }).status).toBe('loading')
  })

  it('orders every status by urgency, blocked first and passed last', () => {
    expect(ATTENTION_ORDER[0]).toBe('blocked')
    expect(ATTENTION_ORDER.at(-1)).toBe('passed')
    expect(new Set(ATTENTION_ORDER).size).toBe(7)
  })
})

describe('judgedNothing', () => {
  it('is true when every file answered and none had a rule', () => {
    expect(
      judgedNothing(
        coverage({
          rule_reach: { with_rules: 0, without_rules: 3, unknown: 0, entity_rules_could_not_bind: 0 },
        }),
      ),
    ).toBe(true)
  })

  it('is false when the rules of some files could not be READ', () => {
    // Measured 2026-09-09: 0 with rules, 3 without, 1717 unknown. Three answers do
    // not speak for 1720 files.
    expect(
      judgedNothing(
        coverage({
          rule_reach: { with_rules: 0, without_rules: 3, unknown: 1717, entity_rules_could_not_bind: 0 },
        }),
      ),
    ).toBe(false)
  })

  it('is false when the run did not record its rule reach', () => {
    expect(judgedNothing(coverage({ rule_reach: null }))).toBe(false)
  })
})

function listed(over: Partial<BranchItem> = {}): BranchItem {
  return {
    repo_id: 'r1',
    name: 'feat/x',
    tip_sha: HEAD,
    status: 'active',
    parent: 'master',
    parent_inferred: false,
    is_default: false,
    is_base: false,
    tip_committed_at: '',
    overlay: {
      computed_from: HEAD, tip: HEAD, base_computed_from: '', base_tip: '', base_branch: 'master',
      computed_at: '', is_base: 'false', reason: '', stale: 'false',
    },
    merge_request: 0,
    merge_unproven: false,
    ...over,
  }
}

describe('checkForChange — the one road the list and the panel both take', () => {
  // As the gateway answers it for a merge request from the repository itself: its line is
  // its source branch (ADR-181).
  const mergeRequest = {
    provider_mr_id: '10', number: 10, title: 'Report export', source_branch: 'feat/x',
    target_branch: 'master', web_url: 'https://forge/mr/10', head_sha: 'bbbbbbbb22222222',
    line: 'feat/x', source_is_fork: false, source_repository: '',
  }

  it('measures the head of the merge request, not the branch listing, when there is one', () => {
    const result = checkForChange({
      repoId: 'r1', branch: 'feat/x', mergeRequest, coverage: coverage(), unavailable: '',
      bySeverity: {}, dismissed: 0, branches: [listed()], branchesPending: false,
    })
    expect(result.status).toBe('out-of-date')
    expect(result.detail).toBe('!10 has commits the review has not seen. Review again to check them.')
  })

  it('measures the branch tip when there is no merge request', () => {
    const result = checkForChange({
      repoId: 'r1', branch: 'feat/x', mergeRequest: null, coverage: coverage(), unavailable: '',
      bySeverity: {}, dismissed: 0, branches: [listed()], branchesPending: false,
    })
    expect(result.status).toBe('passed')
  })

  it('answers about the branch of ITS repository, never a namesake in another one', () => {
    const result = checkForChange({
      repoId: 'r1', branch: 'feat/x', mergeRequest: null, coverage: coverage(), unavailable: '',
      bySeverity: {}, dismissed: 0, branches: [listed({ repo_id: 'r2', tip_sha: 'cccccccc33333333' })], branchesPending: false,
    })
    expect(result.status).toBe('incomplete')
    expect(stateOf(result, 'commit')).toBe('unknown')
  })

  it('compares the listing’s base with what the merge request merges into', () => {
    const result = checkForChange({
      repoId: 'r1', branch: 'feat/x', mergeRequest: { ...mergeRequest, head_sha: HEAD },
      coverage: coverage(), unavailable: '', bySeverity: {}, dismissed: 0,
      branches: [listed({ parent: 'develop', parent_inferred: true })], branchesPending: false,
    })
    expect(result.detail).toBe('Compared with develop, but !10 merges into master.')
  })
})

describe('checkForChange — while the branch listing is still on its way', () => {
  // The listing is the second read. Before it answers, a pass would be announced
  // without its base, and a branch's head would be unknown — so a verdict it could
  // still change waits for it, and one it cannot change does not.
  const mergeRequest = {
    provider_mr_id: '10', number: 10, title: 'Report export', source_branch: 'feat/x',
    target_branch: 'master', web_url: 'https://forge/mr/10', head_sha: HEAD,
    line: 'feat/x', source_is_fork: false, source_repository: '',
  }
  const pending = (over: Partial<Parameters<typeof checkForChange>[0]> = {}) =>
    checkForChange({
      repoId: 'r1', branch: 'feat/x', mergeRequest, coverage: coverage(), unavailable: '',
      bySeverity: {}, dismissed: 0, branches: undefined, branchesPending: true, ...over,
    })

  it('does not announce a pass the listing could still take back', () => {
    // Would read "passed" now and "compared with develop" a moment later.
    expect(pending().status).toBe('loading')
  })

  it('does not call a branch incomplete for a head that has not been read yet', () => {
    expect(pending({ mergeRequest: null }).status).toBe('loading')
  })

  it('says blocked at once: a blocking finding does not wait for the base', () => {
    expect(pending({ bySeverity: { high: 1 } }).status).toBe('blocked')
  })

  it('says out of date at once when the merge request has moved on', () => {
    expect(pending({ mergeRequest: { ...mergeRequest, head_sha: 'bbbbbbbb22222222' } }).status)
      .toBe('out-of-date')
  })

  it('gives its verdict without the base once the listing has failed, instead of waiting forever', () => {
    const result = pending({ branchesPending: false })
    expect(result.status).toBe('passed')
    expect(result.conditions.some((c) => c.key === 'base')).toBe(false)
  })
})

describe('fromReviewState — four absences, none of them a result', () => {
  const state = { coverage: coverage(), unavailable_reason: '', findings: [], unmatched_dismissals: [] }

  it('an answer on its way is loading', () => {
    expect(fromReviewState(undefined, true, null)).toEqual({ coverage: undefined, unavailable: '' })
  })

  it('a request that failed is unavailable — not a change nobody reviewed', () => {
    const { unavailable } = fromReviewState(undefined, false, new Error('500'))
    expect(unavailable).toMatch(/could not be read/)
  })

  it('a query that never ran says the state was not read', () => {
    expect(fromReviewState(undefined, false, null).unavailable).toMatch(/has not been read/)
  })

  it('a read the service could not make carries its own reason', () => {
    expect(fromReviewState({ ...state, unavailable_reason: 'neo4j down' }, false, null)).toEqual({
      coverage: undefined,
      unavailable: 'neo4j down',
    })
  })

  it('a stored review hands its coverage over, and a missing one hands over null', () => {
    expect(fromReviewState(state, false, null).coverage).toEqual(coverage())
    expect(fromReviewState({ ...state, coverage: null }, false, null)).toEqual({
      coverage: null,
      unavailable: '',
    })
  })
})


describe('a finding a person marked not an issue (ADR-162)', () => {
  // `bySeverity` carries OPEN findings only — the page and the queue both leave a
  // marked finding out — so a mark lifts a block. What the check must not do is
  // make that silent: a pass reached by setting findings aside says so.
  it('does not block, and the pass says how many were set aside', () => {
    const result = check({ bySeverity: { medium: 1 }, dismissed: 2 })

    expect(result.status).toBe('passed')
    expect(result.detail).toBe(
      'No critical or high problems. 1 smaller problem can be fixed later. '
      + '2 findings were marked not an issue.',
    )
    const problems = result.conditions.find((c) => c.key === 'problems')
    expect(problems?.state).toBe('met')
    expect(problems?.detail).toBe('2 findings were marked not an issue.')
  })

  it('still blocks on the open ones, and names the set-aside beside them', () => {
    const result = check({ bySeverity: { high: 1 }, dismissed: 1 })

    expect(result.status).toBe('blocked')
    const problems = result.conditions.find((c) => c.key === 'problems')
    expect(problems?.detail).toBe(
      'Critical and high problems block merging. 1 finding was marked not an issue.',
    )
  })

  it('says nothing about marks when there are none', () => {
    const result = check({ bySeverity: {}, dismissed: 0 })

    expect(result.detail).toBe('No critical or high problems.')
    expect(result.conditions.find((c) => c.key === 'problems')?.detail).toBe('')
  })

  it('reaches the list and the panel through the one road they share', () => {
    const result = checkForChange({
      repoId: 'r1', branch: 'feat/x', mergeRequest: null, coverage: coverage(), unavailable: '',
      bySeverity: {}, dismissed: 3, branches: [listed()], branchesPending: false,
    })
    expect(result.detail).toContain('3 findings were marked not an issue.')
  })
})

describe('who answered, beside who the review is signed by (ADR-166)', () => {
  // On an installation whose claude CLI talks to its own model gateway, the gateway can
  // answer for another model under the chosen one's id. The review is then not the one
  // the project chose, and the check must not say it passed.
  it('a review another model answered is not a passed review', () => {
    const result = check({
      coverage: coverage({ answered_by: { 'qwen3-coder-plus': 3 } }),
    })

    expect(result.status).toBe('incomplete')
    const reviewer = result.conditions.find((c) => c.key === 'reviewer')
    expect(reviewer?.state).toBe('failed')
    expect(reviewer?.label).toBe(`Answered by qwen3-coder-plus, not ${REVIEWER}`)
    expect(reviewer?.detail).toMatch(/Settings → Code review/)
    expect(result.detail).toBe(`Answered by qwen3-coder-plus, not ${REVIEWER}.`)
  })

  it('names every other model the gateway reported, and only those', () => {
    const result = check({
      coverage: coverage({ answered_by: { [REVIEWER]: 1, 'qwen3-max': 1, 'qwen3-coder-plus': 1 } }),
    })

    expect(result.conditions.find((c) => c.key === 'reviewer')?.label).toBe(
      `Answered by qwen3-coder-plus, qwen3-max, not ${REVIEWER}`,
    )
  })

  it('the chosen model answering adds no row — the control', () => {
    const result = check()

    expect(result.status).toBe('passed')
    expect(stateOf(result, 'reviewer')).toBeUndefined()
  })

  it('nobody naming a model is not a mismatch — the answer is unknown, not wrong', () => {
    const result = check({ coverage: coverage({ answered_by: {} }) })

    expect(result.status).toBe('passed')
    expect(stateOf(result, 'reviewer')).toBeUndefined()
  })

  it('a blocking finding still outranks it', () => {
    const result = check({
      coverage: coverage({ answered_by: { 'qwen3-coder-plus': 3 } }),
      bySeverity: { high: 1 },
    })

    expect(result.status).toBe('blocked')
    expect(stateOf(result, 'reviewer')).toBe('failed')
  })
})
