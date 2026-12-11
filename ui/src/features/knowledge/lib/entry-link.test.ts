import { describe, expect, it } from 'vitest'
import { entryAddress, entryHref, redirectFor, selectionHref, splitEntryAddress } from './entry-link'

/**
 * The shape of an entry's address (ADR-203).
 *
 * `<project>::knowledge/<type>/<id>` becomes `/projects/<project>/knowledge/<type>/<id>`: the
 * project prefix is already in the route, so it is dropped rather than percent-encoded, and the
 * two remaining parts are URL-safe. Anything that is not an entry address does not enter the path.
 */

const PID = 'p1'
const FQN = `${PID}::knowledge/note/f10cb8d3ca684954b18ffd54fc3ba9f0`

describe('entry-link — an entry address is a path', () => {
  it('splits a full address into the two path parts', () => {
    expect(splitEntryAddress(PID, FQN)).toEqual({
      type: 'note',
      id: 'f10cb8d3ca684954b18ffd54fc3ba9f0',
    })
  })

  it('accepts the same address without its project prefix', () => {
    // The journal prints addresses both ways; the route knows the project either way.
    expect(splitEntryAddress(PID, 'knowledge/decision/abc')).toEqual({ type: 'decision', id: 'abc' })
  })

  it('builds a clean path — nothing percent-encoded', () => {
    const href = entryHref(PID, FQN)
    expect(href).toBe(`/projects/${PID}/knowledge/note/f10cb8d3ca684954b18ffd54fc3ba9f0`)
    expect(href).not.toContain('%')
    expect(href).not.toContain('entry=')
  })

  it('reconstructs the graph address a route names', () => {
    expect(entryAddress(PID, 'note', 'abc')).toBe(`${PID}::knowledge/note/abc`)
    expect(splitEntryAddress(PID, entryAddress(PID, 'note', 'abc'))).toEqual({ type: 'note', id: 'abc' })
  })

  it('refuses another project’s address and a convention address', () => {
    expect(splitEntryAddress(PID, 'p2::knowledge/note/abc')).toBeNull()
    expect(splitEntryAddress(PID, `${PID}::convention/a-rule`)).toBeNull()
  })

  it('refuses a half address', () => {
    expect(splitEntryAddress(PID, `${PID}::knowledge/note`)).toBeNull()
    expect(splitEntryAddress(PID, `${PID}::knowledge/note/`)).toBeNull()
    expect(splitEntryAddress(PID, `${PID}::knowledge//abc`)).toBeNull()
    expect(splitEntryAddress(PID, `${PID}::knowledge/note/a/b`)).toBeNull()
  })

  it('keeps the old query form for an address the path cannot spell', () => {
    // The page still reads it and shows the server's refusal by name; a dead route would be worse.
    expect(entryHref(PID, `${PID}::convention/a-rule`)).toBe(
      `/projects/${PID}/knowledge?entry=${encodeURIComponent(`${PID}::convention/a-rule`)}`,
    )
  })
})


describe('entry-link — where opening, closing and an old link take the page', () => {
  const LIST = `/projects/${PID}/knowledge`
  const params = (q: string) => new URLSearchParams(q)

  it('opening an entry writes its path and keeps the other parameters', () => {
    expect(selectionHref(PID, FQN, params('sort=title&entry=old'))).toBe(
      `${LIST}/note/f10cb8d3ca684954b18ffd54fc3ba9f0?sort=title`,
    )
    expect(selectionHref(PID, FQN, params(''))).toBe(`${LIST}/note/f10cb8d3ca684954b18ffd54fc3ba9f0`)
  })

  it('closing goes to the list, keeping the other parameters', () => {
    expect(selectionHref(PID, null, params('sort=title&entry=old'))).toBe(`${LIST}?sort=title`)
    expect(selectionHref(PID, null, params(''))).toBe(LIST)
  })

  it('an address the path cannot spell keeps the query form', () => {
    expect(selectionHref(PID, `${PID}::convention/a`, params('sort=title'))).toBe(
      `${LIST}?sort=title&entry=${encodeURIComponent(`${PID}::convention/a`)}`,
    )
  })

  it('an old ?entry= link goes to the path; a type without an id goes to the list', () => {
    expect(redirectFor(PID, undefined, undefined, params(`entry=${encodeURIComponent(FQN)}&view=wide`))).toBe(
      `${LIST}/note/f10cb8d3ca684954b18ffd54fc3ba9f0?view=wide`,
    )
    expect(redirectFor(PID, 'note', undefined, params(''))).toBe(LIST)
  })

  it('an address that stands is not redirected (control)', () => {
    expect(redirectFor(PID, 'note', 'abc', params('sort=title'))).toBeNull()
    expect(redirectFor(PID, undefined, undefined, params(`entry=${encodeURIComponent(`${PID}::convention/a`)}`))).toBeNull()
  })
})
