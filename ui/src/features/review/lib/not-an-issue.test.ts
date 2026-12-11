import { describe, expect, it } from 'vitest'
import type { FindingDismissal, ReviewFinding } from '../api/use-review-state'
import { markedBy, splitByMark } from './not-an-issue'

function finding(fingerprint: string, dismissal: FindingDismissal | null = null): ReviewFinding {
  return {
    rule: 'correctness', judgement: 'j', places: [],
    not_on_a_line_because: 'the code it quotes is on the removed side, so there is no new line to comment on',
    severity: 'high', category: 'correctness', suggestion: '', reasoning: '',
    fingerprint, second_pass: 'performed', title: '', excerpt: null, dismissal,
  }
}

function mark(overrides: Partial<FindingDismissal> = {}): FindingDismissal {
  return {
    fingerprint: 'fp', dismissed_by: 'u-7', dismissed_by_name: 'dev@example.com',
    dismissed_at: '2026-09-24T10:00:00Z', title: '', category: '', severity: '',
    file_path: '', line: null, ...overrides,
  }
}

describe('splitByMark', () => {
  it('keeps every finding, each on exactly one side, in the order given', () => {
    const findings = [finding('a'), finding('b', mark()), finding('c')]

    const { open, marked } = splitByMark(findings)

    expect(open.map((f) => f.fingerprint)).toEqual(['a', 'c'])
    expect(marked.map((f) => f.fingerprint)).toEqual(['b'])
  })
})

describe('markedBy', () => {
  const now = Date.parse('2026-09-24T12:00:00Z')

  it('says "you" to the person who marked it', () => {
    expect(markedBy(mark(), 'u-7', now)).toBe('Marked not an issue by you, 2 hours ago')
  })

  it('names somebody else by who they signed in as', () => {
    expect(markedBy(mark(), 'u-1', now)).toBe(
      'Marked not an issue by dev@example.com, 2 hours ago',
    )
  })

  it('says nothing about when, rather than "just now", when the time was not recorded', () => {
    expect(markedBy(mark({ dismissed_at: '' }), 'u-1', now)).toBe(
      'Marked not an issue by dev@example.com',
    )
  })

  it('falls back to the id, never to nobody, when no name was recorded', () => {
    expect(markedBy(mark({ dismissed_by_name: '' }), 'u-1', now)).toBe(
      'Marked not an issue by u-7, 2 hours ago',
    )
  })
})
