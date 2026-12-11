import { describe, expect, it } from 'vitest'
import type { ReviewFinding } from '../api/use-review-state'
import { findingAsText, findingTitle, humanizeCategory } from './finding-text'

function finding(overrides: Partial<ReviewFinding> = {}): ReviewFinding {
  return {
    rule: 'no-raw-sql',
    judgement: 'Raw SQL bypasses the repository.',
    places: [{ file_path: 'app/db.py', line: 12 }],
    not_on_a_line_because: '',
    severity: 'high',
    category: 'architecture',
    suggestion: 'Go through the repository.',
    reasoning: 'The rule forbids it.',
    fingerprint: 'fp-1',
    second_pass: 'performed',
    title: 'Query bypasses the repository',
    excerpt: null,
    dismissal: null,
    ...overrides,
  }
}

describe('findingTitle', () => {
  it('is the reviewer’s own name for the problem', () => {
    expect(findingTitle(finding())).toBe('Query bypasses the repository')
  })

  it('falls back to the category, opened into words, for a finding stored before titles', () => {
    expect(findingTitle(finding({ title: '', category: 'project-layout' }))).toBe('Project layout')
  })

  it('falls back to the rule when there is no category either', () => {
    expect(findingTitle(finding({ title: '', category: '', rule: 'review/uncategorised' }))).toBe(
      'review/uncategorised',
    )
  })
})

describe('humanizeCategory', () => {
  it('opens a coined token into words', () => {
    expect(humanizeCategory('project-layout')).toBe('Project layout')
    expect(humanizeCategory('code_quality')).toBe('Code quality')
  })

  it('leaves prose alone — the control', () => {
    expect(humanizeCategory('Security / injection')).toBe('Security / injection')
  })

  it('says nothing for an empty category', () => {
    expect(humanizeCategory('')).toBe('')
  })
})

describe('findingAsText', () => {
  it('leads with the grade and the title, then where, what and how to fix', () => {
    const text = findingAsText(finding())
    expect(text.split('\n')[0]).toBe('[high] Query bypasses the repository — app/db.py:12')
    expect(text).toContain('Raw SQL bypasses the repository.')
    expect(text).toContain('How to fix: Go through the repository.')
  })

  it('names an ungraded finding as ungraded, never as info', () => {
    expect(findingAsText(finding({ severity: '' }))).toMatch(/^\[ungraded\]/)
  })

  it('a place with no line is the file alone, never :0', () => {
    const text = findingAsText(finding({ places: [{ file_path: 'app/db.py', line: null }] }))
    expect(text).toContain('app/db.py')
    expect(text).not.toContain('app/db.py:')
  })

  it('omits the fix when the reviewer gave none', () => {
    expect(findingAsText(finding({ suggestion: '' }))).not.toContain('How to fix')
  })
})
