import { describe, it, expect } from 'vitest'
import { layoutPresets } from './graph-layouts'

describe('layoutPresets', () => {
  it('has all three layout types', () => {
    expect(layoutPresets.force).toBeDefined()
    expect(layoutPresets.hierarchical).toBeDefined()
    expect(layoutPresets.circle).toBeDefined()
  })

  it('force uses cose algorithm', () => {
    expect(layoutPresets.force.name).toBe('cose')
  })

  it('hierarchical uses breadthfirst algorithm', () => {
    expect(layoutPresets.hierarchical.name).toBe('breadthfirst')
  })

  it('circle uses circle algorithm', () => {
    expect(layoutPresets.circle.name).toBe('circle')
  })

  it('all layouts have animation enabled', () => {
    for (const layout of Object.values(layoutPresets)) {
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      expect((layout as any).animate).toBe(true)
    }
  })
})
