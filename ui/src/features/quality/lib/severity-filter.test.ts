import { describe, it, expect } from 'vitest'
import { parseSeverities, serializeSeverities, severityFacets, toggleSeverity } from './severity-filter'

describe('severityFacets', () => {
  it('derives the tiles from the data, worst first', () => {
    const facets = severityFacets([
      { severity: 'medium' },
      { severity: 'critical' },
      { severity: 'medium' },
      { severity: 'low' },
      { severity: 'high' },
    ])
    expect(facets).toEqual([
      { severity: 'critical', count: 1 },
      { severity: 'high', count: 1 },
      { severity: 'medium', count: 2 },
      { severity: 'low', count: 1 },
    ])
  })

  it('keeps severities outside the fixed scale visible and last', () => {
    // `info` is part of the normalized scale; anything else an engine reports
    // must still get a tile instead of vanishing from the summary.
    const facets = severityFacets([
      { severity: 'blocker' },
      { severity: 'info' },
      { severity: 'critical' },
    ])
    expect(facets.map((f) => f.severity)).toEqual(['critical', 'info', 'blocker'])
  })

  it('returns nothing for an empty set', () => {
    expect(severityFacets([])).toEqual([])
  })

  it('keeps the tile set from `base` and takes counts from `scope`', () => {
    // The row must hold still while the other facet filters: a severity with
    // nothing left in scope stays on screen, reading 0.
    const base = [{ severity: 'critical' }, { severity: 'high' }, { severity: 'high' }]
    expect(severityFacets(base, [base[1]])).toEqual([
      { severity: 'critical', count: 0 },
      { severity: 'high', count: 1 },
    ])
  })
})

describe('parseSeverities', () => {
  it('reads a comma-separated param, trimming and dropping blanks', () => {
    expect(parseSeverities('critical, high')).toEqual(['critical', 'high'])
    expect(parseSeverities('critical,,')).toEqual(['critical'])
  })

  it('treats a missing or empty param as no filter', () => {
    expect(parseSeverities(null)).toEqual([])
    expect(parseSeverities('')).toEqual([])
  })

  it('de-duplicates repeated values', () => {
    expect(parseSeverities('high,high')).toEqual(['high'])
  })
})

describe('toggleSeverity', () => {
  it('adds a severity, keeping the selection worst-first', () => {
    expect(toggleSeverity(['medium'], 'critical')).toEqual(['critical', 'medium'])
  })

  it('removes a severity that is already selected', () => {
    expect(toggleSeverity(['critical', 'high'], 'critical')).toEqual(['high'])
  })

  it('removing the last severity clears the filter', () => {
    expect(toggleSeverity(['high'], 'high')).toEqual([])
  })
})

describe('serializeSeverities', () => {
  it('joins the selection, or returns null when empty', () => {
    expect(serializeSeverities(['critical', 'high'])).toBe('critical,high')
    expect(serializeSeverities([])).toBeNull()
  })
})
