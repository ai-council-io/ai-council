import { describe, it, expect } from 'vitest'

import {
  describeExclusionPattern,
  parseExclusionPatterns,
} from './parse-exclusion-patterns'

/**
 * These cases mirror tests/unit/test_shared/test_scan_exclusions.py — the two
 * parsers must agree, or the readout in the form promises something the
 * analysis will not do.
 */
describe('parseExclusionPatterns', () => {
  it('returns nothing for blank input', () => {
    expect(parseExclusionPatterns('')).toEqual({ patterns: [], dropped: [] })
    expect(parseExclusionPatterns('  \n ')).toEqual({ patterns: [], dropped: [] })
  })

  it('splits on commas and newlines and trims', () => {
    expect(parseExclusionPatterns('tests/reference\n vendor , docs/generated').patterns)
      .toEqual(['tests/reference', 'vendor', 'docs/generated'])
  })

  it('de-duplicates while preserving the typed order', () => {
    expect(parseExclusionPatterns('vendor,,tests, vendor,').patterns).toEqual([
      'vendor',
      'tests',
    ])
  })

  it('keeps the anchor on a slash-free rooted pattern', () => {
    expect(parseExclusionPatterns('/vendor').patterns).toEqual(['/vendor'])
  })

  it('strips a trailing slash without changing the meaning', () => {
    expect(parseExclusionPatterns('tests/reference/').patterns).toEqual([
      'tests/reference',
    ])
  })

  it('reports negations instead of silently applying them', () => {
    expect(parseExclusionPatterns('vendor, !vendor/keep')).toEqual({
      patterns: ['vendor'],
      dropped: ['!vendor/keep'],
    })
  })
})

describe('describeExclusionPattern', () => {
  it('calls a slash-free pattern depth-independent', () => {
    expect(describeExclusionPattern('vendor')).toBe('at any depth')
  })

  it('calls a pattern with a slash root-anchored', () => {
    expect(describeExclusionPattern('tests/reference')).toBe('from the repository root')
    expect(describeExclusionPattern('/vendor')).toBe('from the repository root')
  })
})
