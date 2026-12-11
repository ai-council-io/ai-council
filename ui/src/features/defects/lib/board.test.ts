import { describe, expect, it } from 'vitest'
import { readRegister, type DefectSource } from './defect-register'
import { componentFacets, defaultSort, displayTitle, filterRows, severityFacets, sortRows, tabCounts, tabOf } from './board'

function src(n: number, status: string, severity: string, component: string): DefectSource {
  const tags = ['defect']
  if (status) tags.push(`defect-status-${status}`)
  if (severity) tags.push(`defect-severity-${severity}`)
  tags.push(`defect-component-${component}`)
  return { fqn: `p::knowledge/note/${String(n).padStart(8, '0')}`, title: `d${n}`, tags, created_at: `2026-12-0${n}T00:00:00Z` }
}

const rows = readRegister([
  src(1, 'open', 'blocker', 'ui'),
  src(2, 'open', 'major', 'graph-service'),
  src(3, 'in-progress', 'major', 'ui'),
  src(4, 'fixed', 'minor', 'ui'),
  src(5, 'wontfix', 'major', 'ui'),
  src(6, 'duplicate', 'major', 'scripts'),
  src(7, '', 'major', 'ui'),
]).rows

describe('the list', () => {
  it('puts each row in the tab of its status: closed holds fixed, won\'t fix and duplicates', () => {
    expect(rows.map((r) => [r.title, tabOf(r)])).toEqual([
      ['d7', 'none'], ['d6', 'closed'], ['d5', 'closed'], ['d4', 'closed'], ['d3', 'in-progress'], ['d2', 'open'], ['d1', 'open'],
    ])
    expect(tabCounts(rows)).toEqual({ open: 2, 'in-progress': 1, closed: 3, none: 1 })
  })

  it('sorts by severity first, the oldest first within a severity', () => {
    const open = readRegister([
      src(1, 'open', 'minor', 'ui'), src(2, 'open', 'major', 'ui'), src(3, 'open', 'blocker', 'ui'), src(4, 'open', 'major', 'ui'),
    ]).rows
    expect(sortRows(open, 'severity').map((r) => r.title)).toEqual(['d3', 'd2', 'd4', 'd1'])
    expect(sortRows(open, 'oldest').map((r) => r.title)).toEqual(['d1', 'd2', 'd3', 'd4'])
    expect(sortRows(open, 'newest').map((r) => r.title)).toEqual(['d4', 'd3', 'd2', 'd1'])
  })

  it('orders closed defects by when they were last changed, newest first, and undated last', () => {
    const closed = readRegister([
      { ...src(1, 'fixed', 'major', 'ui'), updated_at: '2026-12-09T00:00:00Z' },
      { ...src(2, 'fixed', 'major', 'ui'), updated_at: null },
      { ...src(3, 'wontfix', 'major', 'ui'), updated_at: '2026-12-08T00:00:00Z' },
    ]).rows
    expect(sortRows(closed, 'closed').map((r) => r.title)).toEqual(['d1', 'd3', 'd2'])
    expect(defaultSort('closed')).toBe('closed')
    expect(defaultSort('open')).toBe('severity')
  })

  it('keeps the rows whose title holds every word of the search, ignoring case', () => {
    const titled = readRegister([
      { ...src(1, 'open', 'major', 'ui'), title: 'Дефект: Список пуст при входе' },
      { ...src(2, 'open', 'major', 'ui'), title: 'Defect: export hangs' },
    ]).rows
    expect(filterRows(titled, { severity: '', component: '', q: 'список ВХОДЕ' }).map((r) => r.fqn.slice(-1))).toEqual(['1'])
    expect(filterRows(titled, { severity: '', component: '', q: '  ' })).toHaveLength(2)
  })

  it('filters by severity, component and the need of triage together', () => {
    expect(filterRows(rows, { severity: 'major', component: 'ui' }).map((r) => r.title)).toEqual(['d7', 'd5', 'd3'])
    expect(filterRows(rows, { severity: '', component: '' })).toHaveLength(rows.length)
    const triaged = readRegister([
      { ...src(1, 'open', 'major', 'ui'), tags: ['defect', 'defect-status-open', 'defect-severity-major', 'defect-component-ui', 'defect-triage-needed'] },
      src(2, 'open', 'major', 'ui'),
    ]).rows
    expect(filterRows(triaged, { severity: '', component: '', triage: true }).map((r) => r.title)).toEqual(['d1'])
  })
})

describe('a title as the list shows it', () => {
  it('drops the leading "Defect:" and a trailing component the row already names', () => {
    expect(displayTitle('Дефект: строка списка пуста — graph-service', 'graph-service')).toBe('строка списка пуста')
    expect(displayTitle('Defect: the list is empty — ui', 'ui')).toBe('the list is empty')
  })

  it('keeps what is not that prefix or that component', () => {
    expect(displayTitle('Дефект (find_path): путь ищется в обе стороны', 'mcp-server')).toBe('Дефект (find_path): путь ищется в обе стороны')
    expect(displayTitle('Defect: parser drops a field — orchestrator', 'orchestrator-service')).toBe('parser drops a field — orchestrator')
    expect(displayTitle('Defect:', 'ui')).toBe('Defect:')
  })
})

describe('facets: the set from the base, the counts from the scope', () => {
  it('counts open defects per severity within the chosen component, a zero kept on screen', () => {
    const scope = filterRows(rows, { severity: '', component: 'graph-service' })
    expect(severityFacets(rows, scope)).toEqual([
      { severity: 'blocker', count: 0 },
      { severity: 'major', count: 1 },
      { severity: 'minor', count: 0 },
    ])
  })

  it('names every component of the base, counted within the chosen severity', () => {
    const scope = filterRows(rows, { severity: 'blocker', component: '' })
    expect(componentFacets(rows, scope)).toEqual([
      { component: 'ui', count: 1 },
      { component: 'graph-service', count: 0 },
      { component: 'scripts', count: 0 },
    ])
  })

  it('keeps the order of the whole register while another filter changes the counts', () => {
    const scope = filterRows(rows, { severity: 'major', component: '' })
    expect(componentFacets(rows, scope).map((f) => [f.component, f.count])).toEqual([
      ['ui', 1], ['graph-service', 1], ['scripts', 0],
    ])
  })

  it('gives a severity outside the vocabulary a facet of its own', () => {
    const odd = readRegister([src(8, 'open', '', 'ui')]).rows
    expect(severityFacets(odd, odd).map((f) => f.severity)).toEqual(['blocker', 'major', 'minor', 'none'])
  })
})
