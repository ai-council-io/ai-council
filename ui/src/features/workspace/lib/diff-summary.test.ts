import { describe, expect, it } from 'vitest'
import { detectDiffSummary } from './diff-summary'


describe('detectDiffSummary', () => {
  it('returns null for empty input', () => {
    expect(detectDiffSummary('')).toBeNull()
    expect(detectDiffSummary('   ')).toBeNull()
  })

  it('returns null when no diff-summary patterns present', () => {
    expect(detectDiffSummary('completed successfully')).toBeNull()
    expect(detectDiffSummary('hello world')).toBeNull()
  })

  it('parses git-style "N files changed, X insertions(+), Y deletions(-)"', () => {
    const r = detectDiffSummary('3 files changed, 42 insertions(+), 17 deletions(-)')
    expect(r).toEqual({
      filesChanged: 3,
      linesAdded: 42,
      linesRemoved: 17,
    })
  })

  it('parses git-style "X insertions, -Y deletions" with explicit signs', () => {
    const r = detectDiffSummary('1 file changed, +5 insertions, -3 deletions')
    expect(r).toEqual({
      filesChanged: 1,
      linesAdded: 5,
      linesRemoved: 3,
    })
  })

  it('parses files-only line when no insert/delete numbers given', () => {
    const r = detectDiffSummary('2 files changed')
    expect(r?.filesChanged).toBe(2)
    expect(r?.linesAdded).toBe(0)
    expect(r?.linesRemoved).toBe(0)
  })

  it('parses compact "+X/-Y"', () => {
    const r = detectDiffSummary('Edit applied: +12/-4')
    expect(r).toEqual({
      linesAdded: 12,
      linesRemoved: 4,
    })
  })

  it('parses compact "+X -Y" with whitespace', () => {
    const r = detectDiffSummary('summary +7 -2')
    expect(r).toEqual({
      linesAdded: 7,
      linesRemoved: 2,
    })
  })

  it('parses bare "X insertions" without deletions', () => {
    const r = detectDiffSummary('5 insertions')
    expect(r?.linesAdded).toBe(5)
    expect(r?.linesRemoved).toBe(0)
  })

  it('parses bare "Y deletions" without insertions', () => {
    const r = detectDiffSummary('3 deletions')
    expect(r?.linesAdded).toBe(0)
    expect(r?.linesRemoved).toBe(3)
  })
})
