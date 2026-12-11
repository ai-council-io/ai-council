import { describe, expect, it } from 'vitest'
import { MATRIX_SECTIONS, grantLabel, sectionGrants } from './catalog'

// ADR-120. A screen that explains a missing grant names it in the matrix's own words, so a
// member asks for exactly the cell an administrator will find.
describe('grantLabel', () => {
  it('names a grant the way the matrix draws it', () => {
    expect(grantLabel('project_feature', 'chat', 'edit')).toBe('AI Chat · Edit')
    expect(grantLabel('settings', 'user_management', 'view')).toBe('User Management · View')
    expect(grantLabel('project_feature', 'review', 'edit')).toBe('Code Review · Edit')
  })

  it('names a grant from a section of its own', () => {
    expect(grantLabel('project_feature', 'chat', 'operate')).toBe('Remote writes & downloads · Operator')
  })

  it('has a name for every cell the matrix draws', () => {
    for (const key of sectionGrants(MATRIX_SECTIONS)) {
      const [resourceType, feature, action] = key.split(':')
      expect(grantLabel(resourceType, feature, action)).toMatch(/ · /)
    }
  })

  // A note naming a grant nobody can give is the same dead end as the control it explains.
  it('refuses a grant the matrix does not draw', () => {
    expect(() => grantLabel('settings', 'license', 'edit')).toThrow(/settings:license:edit/)
    expect(() => grantLabel('project_feature', 'nonexistent', 'view')).toThrow()
  })
})
