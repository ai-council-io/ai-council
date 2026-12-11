import { describe, expect, it } from 'vitest'
import { openUi } from '@/app/extension'
import { appRoutes } from '@/app/router'
import { matchableRoutePaths } from './route-reachability'
import { NOT_SWEPT, SWEPT } from '../../e2e/lib/phone-pages'

// The phone sweep (e2e/mobile-pages.spec.ts) opens the pages e2e/lib/phone-pages.ts names. A list
// of pages is a registry, and a registry is complete only while somebody remembers it — so the
// route table decides what it must hold: every pattern the router serves is swept, or the list
// says why not.
describe('the phone sweep covers every page the router serves', () => {
  const routes = matchableRoutePaths(appRoutes(openUi))
  const named = new Set([...Object.keys(SWEPT), ...Object.keys(NOT_SWEPT)])

  it('reads the real route table', () => {
    // A gate reading an empty table would pass on everything.
    expect(routes).toContain('/projects/:id/code')
    expect(routes.length).toBeGreaterThan(30)
  })

  it('leaves no page unaccounted for', () => {
    expect(
      routes.filter((r) => !named.has(r)),
      'these routes are neither swept on a phone nor listed in NOT_SWEPT with a reason',
    ).toEqual([])
  })

  it('names no page the router no longer serves', () => {
    expect(
      [...named].filter((r) => !routes.includes(r)),
      'these entries name a route pattern the router does not serve — renamed or removed',
    ).toEqual([])
  })

  it('does not both sweep a page and excuse it', () => {
    expect(Object.keys(SWEPT).filter((r) => r in NOT_SWEPT)).toEqual([])
  })

  it('opens a project page at an address of that project', () => {
    // Control on the address builders: a builder that dropped its subject would sweep "/" forty times.
    const subjects = { project: 'P', job: 'J', role: 'R', user: 'U' }
    for (const [pattern, open] of Object.entries(SWEPT)) {
      const address = open(subjects)
      if (pattern.includes(':id')) expect(address, pattern).toMatch(/^\/projects\/P(\/|$)/)
      if (pattern.includes(':jobId')) expect(address, pattern).toContain('/J')
    }
  })
})
