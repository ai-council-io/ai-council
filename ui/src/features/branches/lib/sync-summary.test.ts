import { AxiosError, AxiosHeaders } from 'axios'
import { describe, expect, it } from 'vitest'
import type { BranchSyncResult } from '../api/use-branches'
import { LostTrackOfPass, PassFailed } from './pass-follow'
import {
  describePassFailure,
  passProblems,
  passProblemsLine,
  rebuiltLine,
  summariseSync,
} from './sync-summary'

/**
 * The one sentence a branch pass is reported in, read by two screens: the
 * Branches page's "Re-read branches" and the Review page's "Analyse and review".
 * Two wordings of one pass would drift, and each would still read as a sentence.
 */

function result(overrides: Partial<BranchSyncResult> = {}): BranchSyncResult {
  return {
    repos_synced: 1,
    branches_upserted: 12,
    edges_written: 0,
    marked_deleted: 0,
    refused: [],
    errors: [],
    still_running: false,
    overlays_ordered: 0,
    overlays_rebuilt: 0,
    overlays_deferred: 0,
    overlays_dormant: 0,
    overlays_inactive: 0,
    nothing_to_sweep: false,
    run_id: 'run-1',
    failed: false,
    failure: '',
    ...overrides,
  }
}

describe('summariseSync', () => {
  it('counts what the pass read and what it rebuilt', () => {
    expect(summariseSync(result({ overlays_ordered: 1, overlays_rebuilt: 1 }))).toBe(
      'Read 1 repository: 12 branches new or changed · 1 branch rebuilt',
    )
  })

  it('a pass that changed nothing does not say it read no branches', () => {
    // `branches_upserted` counts what the pass WROTE — only the difference since ADR-105.
    // Measured live 2026-09-23: a pass that read 20 branches and found them current was
    // reported as "Read 0 branches · 2 repositories".
    const text = summariseSync(result({ branches_upserted: 0, repos_synced: 2 }))
    expect(text).toMatch(/^Read 2 repositories: no branch new or changed/)
    expect(text).not.toMatch(/Read 0/)
  })

  it('says what the pass held back rather than rounding it into the count', () => {
    const text = summariseSync(result({ overlays_ordered: 9, overlays_rebuilt: 3, overlays_deferred: 6 }))
    expect(text).toContain('3 of 9 branches rebuilt')
    expect(text).toContain('6 queued for the next pass')
  })

  it('says a pass nobody could follow to its end is still going, never final counters', () => {
    const text = summariseSync(result({ still_running: true }))
    // Reached only after the press followed the pass for PASS_FOLLOW_MS, and says so.
    expect(text).toMatch(/still running after 20 minutes/i)
    // What pressing again does: it joins the same pass, it does not start a rival one.
    expect(text).toMatch(/follows the same pass/i)
    expect(text).not.toMatch(/Read \d/)
  })

  it('does not report "read 0 repositories" for a project that has none (AF-255)', () => {
    // A pass that had nothing to read and a pass that read an empty repository
    // are different facts. The counters say the second; the flag says the first.
    const text = summariseSync(result({ nothing_to_sweep: true, repos_synced: 0, branches_upserted: 0 }))
    expect(text).toMatch(/nothing to read: this project has no repositories/i)
    expect(text).not.toMatch(/0 repositories/)
  })
})

function httpError(status: number, detail: string): AxiosError {
  const config = { headers: new AxiosHeaders() }
  return new AxiosError('Request failed', 'ERR_BAD_RESPONSE', config, undefined, {
    status,
    statusText: '',
    headers: {},
    config,
    data: { detail },
  })
}

/**
 * A pass that failed to START and a pass the page lost track of are opposite facts: the
 * first changed nothing, the second is still reading the repositories. Pressing again
 * means "try again" for one and "follow it again" for the other.
 */
describe('describePassFailure', () => {
  it('a pass that never started says so, with Council’s reason', () => {
    expect(describePassFailure(httpError(503, 'orchestrator is unavailable'))).toBe(
      'The branch pass did not run: orchestrator is unavailable.',
    )
  })

  it('a pass the page lost track of says it goes on, and what pressing again does', () => {
    const text = describePassFailure(
      new LostTrackOfPass(httpError(503, 'API gateway is starting up, please retry in a few seconds')),
    )
    expect(text).toMatch(/^Lost track of the branch pass: API gateway is starting up/)
    expect(text).toMatch(/goes on in AI Council/)
    expect(text).toMatch(/pressing again follows it/i)
    expect(text).not.toMatch(/did not run/)
  })

  it('a request that never reached Council says that, not a server reason it does not have', () => {
    expect(describePassFailure(new AxiosError('Network Error', 'ERR_NETWORK'))).toBe(
      'The branch pass did not run: the request did not reach AI Council.',
    )
  })

  it('a pass that FAILED says it failed, in the words its journal row carries (ADR-168)', () => {
    const sentence =
      'the branch sweep went silent for 10 minutes while on "content merges: 1 of 239 ' +
      "targets (acme-develop)\" and was stopped, so this pass did not bring the project's " +
      'branches up to date'
    const text = describePassFailure(new PassFailed(sentence))
    expect(text).toBe(`The branch pass failed: ${sentence}.`)
    // Neither of the other two facts: it ran, and there is nothing left to follow.
    expect(text).not.toMatch(/did not run|Lost track/)
  })

  it('a failure that already ends a sentence does not gain a second full stop', () => {
    expect(describePassFailure(new PassFailed('git gave up.'))).toBe(
      'The branch pass failed: git gave up.',
    )
  })
})

describe('rebuiltLine', () => {
  it('is silent when nothing was ordered', () => {
    expect(rebuiltLine(0, 0)).toBeNull()
  })

  it('keeps the gap between ordered and finished visible', () => {
    expect(rebuiltLine(5, 5)).toBe('5 branches rebuilt')
    expect(rebuiltLine(90, 5)).toBe('5 of 90 branches rebuilt')
  })
})

/**
 * What went wrong in a pass, by one rule for every place that shows it. The last-refresh line on
 * the Branches page counted `errors` alone, so a repository the graph REFUSED was counted by
 * nobody there — while the button's toast, reading the same kind of pass, named it.
 */
describe('passProblems', () => {
  it('names refusals and errors together, refusals first', () => {
    expect(
      passProblems(result({ refused: ['repo-a: empty report'], errors: ['overlay feat/x: boom'] })),
    ).toEqual(['repo-a: empty report', 'overlay feat/x: boom'])
  })

  it('reads the last recorded pass, whose lists may be absent', () => {
    expect(passProblems({ errors: ['forge did not answer'] })).toEqual(['forge did not answer'])
    expect(passProblems({ refused: ['repo-a: empty report'] })).toEqual(['repo-a: empty report'])
    expect(passProblems({})).toEqual([])
  })
})

describe('passProblemsLine', () => {
  it('is silent for a pass that had none', () => {
    expect(passProblemsLine(result())).toBeNull()
  })

  it('counts and names them without calling an unbuilt overlay "could not read"', () => {
    // `errors` also carries overlays that were not rebuilt — those repositories WERE read.
    const line = passProblemsLine(
      result({ refused: ['repo-a: empty report'], errors: ['overlay feat/x not rebuilt: gone'] }),
    )
    expect(line).toBe('2 problems: repo-a: empty report; overlay feat/x not rebuilt: gone')
    expect(line).not.toMatch(/could not read/i)
  })
})
