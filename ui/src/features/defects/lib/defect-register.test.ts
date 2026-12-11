import { describe, expect, it } from 'vitest'
import cases from './__fixtures__/defect-register-cases.json'
import {
  NEXT_STATUS,
  ageDays,
  appended,
  changeRefusal,
  changedTags,
  composeStatusWrite,
  DefectChangeRefused,
  defectTags,
  readRegister,
  shortId,
  statusSection,
  type StatusChange,
} from './defect-register'

/**
 * One case file holds the page and `update_defect` to the same rules (DF-6.1):
 * `tests/unit/test_mcp_server/test_the_defect_page_moves_a_status_by_the_tool_s_rules.py`
 * reads it against the Python tool, this file against the page's copy.
 */
describe('the page moves a status by the tool\'s rules', () => {
  it('allows the transitions the tool allows', () => {
    const asSorted = Object.fromEntries(
      Object.entries(NEXT_STATUS).map(([from, to]) => [from, [...to].sort()]),
    )
    expect(asSorted).toEqual(cases.transitions)
  })

  for (const c of cases.changes) {
    it(c.name, () => {
      const change: StatusChange = {
        status: c.change.status as StatusChange['status'],
        note: c.change.note,
        evidence: c.change.evidence,
        severity: c.change.severity,
        component: c.change.component,
      }
      const after = changedTags(c.tags, change)
      const unchanged = new Set(after).size === new Set(c.tags).size && after.every((t) => c.tags.includes(t))
      expect(unchanged).toBe(c.unchanged)
      if (unchanged) return
      const refusal = changeRefusal(defectTags(c.tags), change)
      expect(refusal).toBe(c.refusal)
      if (refusal) return
      expect(after).toEqual(c.tags_after)
      expect(statusSection(defectTags(c.tags).statusLabel, change, cases.today)).toBe(c.section)
    })
  }

  for (const a of cases.appends) {
    it(`joins a section after ${JSON.stringify(a.body)}`, () => {
      expect(appended(a.body, a.section)).toBe(a.joined)
    })
  }
})

describe('the register counts as the tool counts', () => {
  const rows = cases.register.rows.map((r, i) => ({
    fqn: `p::knowledge/note/${i}`, title: `t${i}`, tags: r.tags, created_at: null,
  }))

  it('reads each row\'s groups', () => {
    for (const r of cases.register.rows) {
      const t = defectTags(r.tags)
      expect([t.statusLabel, t.severity, t.component]).toEqual([r.status, r.severity, r.component])
    }
  })

  it('counts by status, and the open ones by severity', () => {
    const reg = readRegister(rows)
    expect(reg.byStatus).toEqual(cases.register.by_status)
    expect(reg.openBySeverity).toEqual(cases.register.open_by_severity)
    expect(reg.total).toBe(rows.length)
  })

  it('names the entries no status count can hold, zero included', () => {
    const clean = readRegister(rows.filter((r) => defectTags(r.tags).status !== ''))
    expect(clean.withoutStatus).toBe(0)
    expect(readRegister(rows).withoutStatus).toBe(2) // one with none, one with several
  })

  it('leaves out an entry the listing returned without the defect tag', () => {
    const reg = readRegister([...rows, { fqn: 'p::knowledge/note/x', title: 'x', tags: ['ui'], created_at: null }])
    expect(reg.total).toBe(rows.length)
  })
})

describe('composing a status write from a read', () => {
  const read = {
    tags: ['defect', 'defect-status-open', 'defect-severity-major', 'defect-component-ui'],
    content: 'body\n',
    content_hash: 'h1',
  }
  const toProgress: StatusChange = { status: 'in-progress', note: '', evidence: '' }

  it('sends the swapped tags and the appended body under the read hash', () => {
    expect(composeStatusWrite(read, toProgress, '2026-12-04')).toEqual({
      tags: ['defect', 'defect-status-in-progress', 'defect-severity-major', 'defect-component-ui'],
      content: 'body\n\n## Status 2026-12-04: open → in-progress\n',
      expected_content_hash: 'h1',
    })
  })

  it('refuses an entry that is not a defect, a change to the same status, and a rule the tool refuses', () => {
    expect(() => composeStatusWrite({ ...read, tags: ['incident'] }, toProgress, 'd')).toThrow(DefectChangeRefused)
    expect(() => composeStatusWrite(read, { ...toProgress, status: 'open' }, 'd')).toThrow(/already open/)
    expect(() => composeStatusWrite(read, { status: 'fixed', note: '', evidence: '' }, 'd')).toThrow(/fixed needs evidence/)
  })
})

describe('ids and age', () => {
  for (const s of cases.short_ids) {
    it(`short id of ${s.fqn}`, () => expect(shortId(s.fqn)).toBe(s.id))
  }

  it('counts whole days, and says it does not know when there is no date', () => {
    const today = new Date('2026-12-04T12:00:00Z')
    expect(ageDays('2026-12-01T13:00:00Z', today)).toBe(2)
    expect(ageDays('2026-12-04T11:00:00Z', today)).toBe(0)
    expect(ageDays(null, today)).toBeNull()
    expect(ageDays('not a date', today)).toBeNull()
  })
})
