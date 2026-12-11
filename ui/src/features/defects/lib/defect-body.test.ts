import { describe, expect, it } from 'vitest'
import { splitDefectBody } from './defect-body'
import { statusSection } from './defect-register'

describe("a defect's body, read as its text and the history of its status", () => {
  it('keeps the text and reads each dated status section as a step', () => {
    const body = [
      '## Symptom',
      '',
      'It breaks.',
      '',
      '## Status 2026-12-04: none → open',
      '',
      'Migrated by DF-5.1.',
      '',
      '## Status 2026-12-06: open → fixed',
      '',
      'Evidence: test_x red then green',
      '',
    ].join('\n')
    const read = splitDefectBody(body)
    expect(read.text).toBe('## Symptom\n\nIt breaks.')
    expect(read.history).toEqual([
      { date: '2026-12-04', from: 'none', to: 'open', text: 'Migrated by DF-5.1.' },
      { date: '2026-12-06', from: 'open', to: 'fixed', text: 'Evidence: test_x red then green' },
    ])
  })

  it('reads the section the page itself appends', () => {
    const section = statusSection('open', { status: 'wontfix', note: 'Out of scope.', evidence: '' }, '2026-12-07')
    expect(splitDefectBody(`## Symptom\n\nX\n\n${section}`).history).toEqual([
      { date: '2026-12-07', from: 'open', to: 'wontfix', text: 'Out of scope.' },
    ])
  })

  it('returns a heading that follows a status section to the text', () => {
    const body = '## Status 2026-12-04: none → open\n\nA note.\n\n## Observed\n\nSeen live.\n'
    const read = splitDefectBody(body)
    expect(read.history).toEqual([{ date: '2026-12-04', from: 'none', to: 'open', text: 'A note.' }])
    expect(read.text).toBe('## Observed\n\nSeen live.')
  })

  it('leaves a heading that only looks like a status in the text', () => {
    const body = '## Status of the parser\n\nUnclear.\n'
    expect(splitDefectBody(body)).toEqual({ text: '## Status of the parser\n\nUnclear.', history: [] })
  })

  it('reads an empty body as nothing at all', () => {
    expect(splitDefectBody('')).toEqual({ text: '', history: [] })
  })
})
