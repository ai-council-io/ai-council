import { describe, expect, it } from 'vitest'
import type { MrSweep, MrSweepMergeRequest } from '../api/use-mr-sweep'
import {
  MR_OUTCOMES_BY_ATTENTION,
  byAttention,
  describeOutcome,
  lookState,
  summariseOutcomes,
} from './mr-sweep'

/**
 * How the MR sweep's last look is said (ADR-147). The outcome list is the page's half of
 * the vocabulary; the gate in `tests/unit/test_contracts/` holds it equal to the proto.
 */

const LOOKED = '2026-09-23T12:00:00+00:00'
const at = (iso: string) => Date.parse(iso)

function sweep(overrides: Partial<MrSweep> = {}): MrSweep {
  return {
    swept: true,
    swept_at: LOOKED,
    interval_seconds: 300,
    failure: '',
    repositories: [],
    merge_requests: [],
    ...overrides,
  }
}

function mr(overrides: Partial<MrSweepMergeRequest> = {}): MrSweepMergeRequest {
  return {
    repo_id: 'r1',
    provider_mr_id: '1',
    number: 1,
    title: 'Change',
    source_branch: 'feat/x',
    head_sha: 'abcdef1234567890',
    web_url: '',
    opened_at: null,
    outcome: 'review_dispatched',
    cause: '',
    observed_at: LOOKED,
    reviewed_head_sha: '',
    review_run_id: '',
    review_dispatched_at: null,
    ...overrides,
  }
}

describe('lookState', () => {
  it('a sweep that never looked is its own state, not a quiet project', () => {
    expect(lookState(sweep({ swept: false, swept_at: null }), null, at(LOOKED))).toEqual({ kind: 'never' })
  })

  it('a look from before watching began is not this watch period’s state', () => {
    const state = lookState(sweep(), '2026-09-23T13:00:00+00:00', at('2026-09-23T13:01:00+00:00'))
    expect(state).toEqual({ kind: 'before-watching' })
  })

  it('says the sweep may have stopped after three of its own intervals, not before', () => {
    const fourteenMinutes = at(LOOKED) + 14 * 60_000
    const sixteenMinutes = at(LOOKED) + 16 * 60_000
    expect(lookState(sweep(), null, fourteenMinutes)).toEqual({ kind: 'current' })
    expect(lookState(sweep(), null, sixteenMinutes)).toEqual({ kind: 'stale', intervalMinutes: 5 })
  })

  it('does not judge staleness when the sweep did not state how often it looks', () => {
    const muchLater = at(LOOKED) + 24 * 3_600_000
    expect(lookState(sweep({ interval_seconds: null }), null, muchLater)).toEqual({ kind: 'unjudged' })
  })
})

describe('describeOutcome', () => {
  it.each(MR_OUTCOMES_BY_ATTENTION)('says %s in words of its own', (outcome) => {
    const { text } = describeOutcome(mr({ outcome, cause: 'a cause' }))
    expect(text).not.toMatch(/Unrecognised/)
    expect(text.length).toBeGreaterThan(10)
  })

  it('names an outcome it does not know instead of dropping it', () => {
    const { text, tone } = describeOutcome(mr({ outcome: 'held_for_approval' }))
    expect(text).toMatch(/Unrecognised outcome "held_for_approval"/)
    expect(tone).toBe('needs-person')
  })

  it('a refusal of a new head still shows the review an earlier head got', () => {
    const refused = mr({ outcome: 'refused', cause: 'review is not wired', head_sha: 'bbbbbbbb00', reviewed_head_sha: 'aaaaaaaa00' })
    expect(describeOutcome(refused).text).toBe(
      'Not reviewed: review is not wired. The review of aaaaaaaa, an earlier head, stands.',
    )
    // The control: with no earlier review there is nothing to say about one.
    expect(describeOutcome(mr({ outcome: 'refused', cause: 'review is not wired' })).text).toBe(
      'Not reviewed: review is not wired.',
    )
  })

  it('a failed call says the next check asks again, with its cause', () => {
    const { text, tone } = describeOutcome(mr({ outcome: 'dispatch_failed', cause: 'review-service is unreachable' }))
    expect(text).toMatch(/could not be asked for: review-service is unreachable\. The next check asks again\./)
    expect(tone).toBe('failed')
  })
})

describe('byAttention and summariseOutcomes', () => {
  const mrs = [
    mr({ provider_mr_id: 'a', number: 1, outcome: 'opened_before_watch' }),
    mr({ provider_mr_id: 'b', number: 2, outcome: 'already_reviewed' }),
    mr({ provider_mr_id: 'c', number: 3, outcome: 'dispatch_failed' }),
    mr({ provider_mr_id: 'd', number: 4, outcome: 'review_dispatched' }),
    mr({ provider_mr_id: 'e', number: 5, outcome: 'awaiting_analysis' }),
  ]

  it('puts what needs a person first and what needs nobody last', () => {
    expect(byAttention(mrs).map((m) => m.outcome)).toEqual([
      'dispatch_failed', 'awaiting_analysis', 'review_dispatched', 'already_reviewed', 'opened_before_watch',
    ])
  })

  it('counts in the same order, with both kinds of review under one word', () => {
    expect(summariseOutcomes(mrs)).toBe(
      '5 open: 1 could not be asked for · 1 waiting for analysis · 2 reviewed · 1 opened before watching',
    )
    expect(summariseOutcomes([])).toBe('no open merge requests')
  })
})
