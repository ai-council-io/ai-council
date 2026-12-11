import { describe, expect, it } from 'vitest'
import type { ReviewActivity, ReviewRequest } from '../api/use-review-state'
import { activityIsLive, requestWaiting } from './review-request'

function request(state: string): ReviewRequest {
  return {
    state, requested_by: 'u', requested_at: '2026-09-29T06:47:06Z', attempts: 0,
    last_reason: '', closed_at: null, run_id: '',
  }
}

function activity(overrides: Partial<ReviewActivity> = {}): ReviewActivity {
  return {
    run_id: '', calls_done: 0, calls_total: 0, request: null, request_unreadable_reason: '',
    ...overrides,
  }
}

describe('what counts as something going on (ADR-184)', () => {
  it('a run going is live', () => {
    expect(activityIsLive(activity({ run_id: 'run-9' }))).toBe(true)
  })

  it('a request waiting for its analysis is live', () => {
    expect(requestWaiting(activity({ request: request('open') }))).toBe(true)
    expect(activityIsLive(activity({ request: request('open') }))).toBe(true)
  })

  it('a closed request is history: asking again changes nothing', () => {
    for (const state of ['dispatched', 'refused', 'expired']) {
      expect(activityIsLive(activity({ request: request(state) }))).toBe(false)
    }
  })

  it('a state this build does not know is not claimed as waiting', () => {
    expect(requestWaiting(activity({ request: request('something-new') }))).toBe(false)
  })

  it('nothing, and a service that does not say, are not live', () => {
    expect(activityIsLive(activity())).toBe(false)
    expect(activityIsLive(null)).toBe(false)
    expect(activityIsLive(undefined)).toBe(false)
  })
})
