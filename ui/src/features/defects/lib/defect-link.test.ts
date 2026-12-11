import { describe, expect, it } from 'vitest'
import { defectHref, defectsHref, findDefect } from './defect-link'
import type { DefectRow } from './defect-register'

function row(fqnHash: string): DefectRow {
  return {
    fqn: `p1::knowledge/note/${fqnHash}`,
    id: fqnHash.slice(0, 8),
    title: `Defect ${fqnHash}`,
    status: 'open',
    statusLabel: 'open',
    severity: 'major',
    component: 'ui',
    components: ['ui'],
    triage: false,
    createdAt: null,
    updatedAt: null,
  }
}

describe('the address of one defect', () => {
  it('is a path of its short id under the page, the view parameters kept', () => {
    expect(defectHref('p1', 'aaaaaaaa', '?tab=closed&sort=oldest')).toBe('/projects/p1/defects/aaaaaaaa?tab=closed&sort=oldest')
    expect(defectHref('p1', 'aaaaaaaa', '')).toBe('/projects/p1/defects/aaaaaaaa')
  })

  it('closes back to the list with the same view parameters', () => {
    expect(defectsHref('p1', '?branch=feat-x')).toBe('/projects/p1/defects?branch=feat-x')
    expect(defectsHref('p1', '')).toBe('/projects/p1/defects')
  })
})

describe('finding the defect an address names', () => {
  it('finds it among every row of the line, whatever the filters show', () => {
    const rows = [row('aaaaaaaa11'), row('bbbbbbbb22')]
    expect(findDefect(rows, 'bbbbbbbb')).toEqual({ state: 'found', row: rows[1] })
  })

  it('says the line holds no such defect', () => {
    expect(findDefect([row('aaaaaaaa11')], 'cccccccc')).toEqual({ state: 'missing' })
  })

  it('names every defect a short id could mean rather than choosing one', () => {
    const rows = [row('aaaaaaaa11'), row('aaaaaaaa22')]
    expect(findDefect(rows, 'aaaaaaaa')).toEqual({ state: 'ambiguous', rows })
  })
})
