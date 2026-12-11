import { describe, it, expect } from 'vitest'
import { createdMessage, savedMessage } from './created-message'

describe('createdMessage', () => {
  it('says how many analysed files a path rule names today', () => {
    expect(createdMessage('path', 0, { matched: 2, files_known: 40, sample: [] })).toBe(
      'Convention created. Its globs match 2 of 40 analysed files today.',
    )
  })

  it('reads a zero against analysed files as a spelling first, files to come last', () => {
    // Defect f98e1d65: a toast that called the zero normal first let a dead rule pass as live.
    const text = createdMessage('path', 0, { matched: 0, files_known: 40, sample: [] })
    expect(text).toMatch(/None of the 40 analysed files/)
    expect(text.indexOf('spelling')).toBeGreaterThan(-1)
    expect(text.indexOf('spelling')).toBeLessThan(text.indexOf('not created yet'))
  })

  it('names a glob that matches nothing beside globs that do', () => {
    const text = createdMessage('path', 0, {
      matched: 2, files_known: 40, sample: [], unmatched_globs: ['servics/**'],
    })
    expect(text).toMatch(/2 of 40/)
    expect(text).toMatch(/servics\/\*\* matches no analysed file/)
  })

  it('does not call an unanalysed project a miss', () => {
    expect(createdMessage('path', 0, { matched: 0, files_known: 0, sample: [] })).toBe(
      'Convention created. It applies to the paths its globs match.',
    )
    expect(createdMessage('path', 0)).toBe('Convention created. It applies to the paths its globs match.')
  })

  it('keeps the entity and project sentences', () => {
    expect(createdMessage('entity', 5)).toBe('Convention created. Bound to 5 entities.')
    expect(createdMessage('project', 0)).toMatch(/every file/)
  })
})

describe('savedMessage on an update', () => {
  it('reports the preview when the binding was touched', () => {
    expect(savedMessage('updated', 'path', 0, { matched: 3, files_known: 9, sample: [] })).toBe(
      'Convention updated. Its globs match 3 of 9 analysed files today.',
    )
  })

  it('answers a wording fix plainly', () => {
    expect(savedMessage('updated', 'path', 0)).toBe('Convention updated.')
    expect(savedMessage('updated', 'entity', 4)).toBe('Convention updated.')
  })
})
