import { describe, expect, it } from 'vitest'
import { inFeedOrder, reviewSeverityRank } from './feed-order'

/**
 * The feed is read top-down and people stop reading. So the order is a claim
 * about what matters most, and two things about it are easy to get wrong.
 *
 *  1. An UNGRADED finding is one the model returned without a grade. That is
 *     not the lowest grade — `info` is — and ranking it last buries a finding
 *     nobody graded under the ones graded trivial.
 *  2. Within one grade the order is the reviewer's own. A sort that shuffles
 *     equals (an unstable one, or one keyed on text) would make two reads of
 *     one run disagree, and a reader comparing them would see a change that
 *     never happened.
 */

describe('reviewSeverityRank', () => {
  it('puts the grades a model assigns in their own order, worst first', () => {
    const ranked = ['info', 'low', 'medium', 'high', 'critical'].sort(
      (a, b) => reviewSeverityRank(a) - reviewSeverityRank(b),
    )
    expect(ranked).toEqual(['critical', 'high', 'medium', 'low', 'info'])
  })

  it('ranks an ungraded finding after the serious grades and before the minor ones', () => {
    // The control: without it a rank that put '' FIRST would satisfy "not
    // last" and claim every ungraded finding outranks a critical one.
    expect(reviewSeverityRank('')).toBeGreaterThan(reviewSeverityRank('high'))
    expect(reviewSeverityRank('')).toBeLessThan(reviewSeverityRank('medium'))
    expect(reviewSeverityRank('')).toBeLessThan(reviewSeverityRank('info'))
  })

  it('treats a grade this build does not know as ungraded, never as the lowest', () => {
    // A newer scale can reach an older page. Its word is unknown here, which is
    // the same fact as "not graded" for ordering — not a claim that it is minor.
    expect(reviewSeverityRank('blocker')).toBe(reviewSeverityRank(''))
  })
})

describe('inFeedOrder', () => {
  const finding = (severity: string, rule: string) => ({ severity, rule })

  it('orders a run the way a triage reads it', () => {
    const feed = inFeedOrder([
      finding('info', 'a'),
      finding('', 'b'),
      finding('critical', 'c'),
      finding('medium', 'd'),
      finding('high', 'e'),
      finding('low', 'f'),
    ])
    expect(feed.map((f) => f.severity)).toEqual(['critical', 'high', '', 'medium', 'low', 'info'])
  })

  it("keeps the reviewer's order within one grade", () => {
    const feed = inFeedOrder([
      finding('high', 'third-by-name'),
      finding('low', 'x'),
      finding('high', 'first-by-name'),
      finding('high', 'second-by-name'),
    ])
    expect(feed.filter((f) => f.severity === 'high').map((f) => f.rule)).toEqual([
      'third-by-name',
      'first-by-name',
      'second-by-name',
    ])
  })

  it('leaves the list it was given untouched', () => {
    // The input is the query's cached answer. Sorting it in place would reorder
    // what every other reader of that cache sees, including a render that has
    // not happened yet.
    const given = [finding('low', 'a'), finding('critical', 'b')]
    const snapshot = given.map((f) => f.rule)
    inFeedOrder(given)
    expect(given.map((f) => f.rule)).toEqual(snapshot)
  })
})
