import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import type { ConventionItem } from '../api/use-conventions'
import { isDeleted } from './filter-conventions'

/**
 * `isDeleted` must answer exactly as the server's `is_operator_deleted` does (AF-120).
 *
 * The two are separate implementations on purpose — the count and the list are drawn
 * on the client, so the browser needs its own copy — and each one's comment says the
 * other has to agree. Nothing checked it, and a divergence does not crash: the chip
 * reports one number while the list shows another.
 *
 * The case table is NOT written here. It is generated from the Python predicate by
 * `tests/unit/test_shared/test_operator_deleted_agrees_across_languages.py`, which
 * also fails if the committed file has fallen behind that predicate. So this test
 * cannot silently agree with a stale expectation: the other side keeps the file
 * honest, and this side is executed against it.
 *
 * WHAT IT DOES NOT COVER: the raw Neo4j property shape, where booleans arrive as the
 * strings `"true"` / `"false"`. The two predicates genuinely disagree there —
 * `Boolean("false")` is true in JavaScript — and they are right to, because this code
 * only ever receives the pydantic-validated envelope. The generating test states the
 * exclusion and asserts the table stays a complete truth table over the wire shape.
 */
interface Case {
  entry: { enabled: boolean; deleted_at: string | null; retired_by: string | null }
  operator_deleted: boolean
}

const FIXTURE = resolve(
  process.cwd(),
  '../tests/fixtures/convention_state/operator_deleted_cases.json',
)

function loadCases(): Case[] {
  return (JSON.parse(readFileSync(FIXTURE, 'utf-8')) as { cases: Case[] }).cases
}

/** The wire fields are all `isDeleted` reads; the rest of the item is scenery. */
function asConvention(entry: Case['entry']): ConventionItem {
  return {
    fqn: 'proj::convention/subject',
    name: 'subject',
    description: '',
    severity: 'must',
    category: 'general',
    scope: 'project',
    bound_count: 0,
    enabled: entry.enabled,
    ...(entry.deleted_at !== null ? { deleted_at: entry.deleted_at } : {}),
    ...(entry.retired_by !== null ? { retired_by: entry.retired_by } : {}),
  } as ConventionItem
}

describe('isDeleted agrees with the server predicate', () => {
  const cases = loadCases()

  it('reads a table that exists and discriminates', () => {
    // Without this the loop below would pass over an empty or one-sided file — the
    // shape of a check that agrees with every implementation.
    expect(cases.length).toBe(8)
    expect(new Set(cases.map((c) => c.operator_deleted))).toEqual(new Set([true, false]))
  })

  it.each(loadCases())('matches on %j', (testCase: Case) => {
    expect(isDeleted(asConvention(testCase.entry))).toBe(testCase.operator_deleted)
  })
})
