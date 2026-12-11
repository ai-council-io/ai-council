import { describe, expect, it } from 'vitest'
import { createElement } from 'react'
import { Navigate, type RouteObject } from 'react-router'
import { openUi } from '@/app/extension'
import { appRoutes } from '@/app/router'
import {
  SOURCES,
  NOT_ROUTED_MARKER,
  DYN,
  collectTargets,
  deadTargets,
  importClosure,
  matchableRoutePaths,
  orphanPages,
  redirectTargets,
  resolveSpecifier,
  routeMatchesTarget,
  type TargetSite,
} from './route-reachability'

// The route table's own module, derived from the SAME specifier this file
// imports `appRoutes` by — so there is one string, not a constant that can drift
// away from the import beside it.
const ROUTER_FILE = resolveSpecifier('@/app/router', '/src/app/router-reachability.test.ts', SOURCES)

describe('every navigation target has a route', () => {
  const routePaths = matchableRoutePaths(appRoutes(openUi))
  const { resolvable, unresolvable } = collectTargets(SOURCES)
  const redirects = redirectTargets(appRoutes(openUi), ROUTER_FILE ?? '')

  it('finds the real route table', () => {
    // A gate reading an empty route list would pass on everything.
    expect(routePaths).toContain('/projects/:id/graph')
    expect(routePaths.length).toBeGreaterThan(20)
  })

  it('finds the real navigation targets', () => {
    expect(resolvable.length).toBeGreaterThan(20)
  })

  it('finds the route table itself', () => {
    // Without this the derivation above could silently return null, `redirects`
    // would be empty, and every assertion below would pass by measuring nothing.
    expect(ROUTER_FILE).toBe('/src/app/router.tsx')
    expect(redirects.length).toBeGreaterThan(0)
  })

  it('leads nowhere dead', () => {
    const dead = deadTargets([...resolvable, ...redirects], routePaths)
    expect(
      dead.map((d) => `${d.target}  (${d.file})`),
      'these navigate() / <Link to> / <Navigate to> targets match no route — the user lands on NotFound',
    ).toEqual([])
  })

  it('resolves the relative redirect the route table carries', () => {
    // The settings index. Nothing else in the tree links to it — rename the
    // section and the landing page 404s with every test still green, which is
    // exactly what this line exists to stop.
    const settingsIndex = redirects.find((r) => r.raw === 'general')
    expect(settingsIndex?.target).toBe('/projects/:id/settings/general')
  })

  it('reports what it could not judge instead of passing it', () => {
    // Not an assertion about the number: a relative target in an ordinary
    // component is legitimate and unresolvable from here. The point is that the
    // blind spot is printed rather than counted as clean — minus whatever the
    // route-tree walk has since claimed, so the count stays true.
    const claimed = new Set(redirects.filter((r) => !r.raw.startsWith('/')).map((r) => r.raw))
    const listed = unresolvable
      .filter((u) => !(u.file === ROUTER_FILE && claimed.has(u.target)))
      .map((u) => `${u.target}  (${u.file})`)
    expect(Array.isArray(listed)).toBe(true)
    if (listed.length > 0) {
      console.info(`router-reachability: ${listed.length} relative target(s) not judged:\n  ${listed.join('\n  ')}`)
    }
  })

  it('fails on a target that has no route (control)', () => {
    const fabricated: TargetSite[] = [
      { file: '/src/fake.tsx', target: '/projects/' + DYN + '/definitely-not-a-route' },
    ]
    expect(deadTargets(fabricated, routePaths)).toHaveLength(1)
  })

  it('reads a target held in DATA, not only one written at a call site (control)', () => {
    // The shape that hid a dead tile until ADR-114: the address lives in an array of items and
    // reaches <Link to={item.to}> at run time, so no `to=` / navigate() literal ever carries it.
    const tiles = [
      'const basePath = `/projects/${projectId}`',
      'const items = [',
      '  { label: "Code", to: `${basePath}/code` },',
      "  { label: 'Deps', to: `${basePath}/dependencies` },",
      ']',
    ].join('\n')
    const { resolvable } = collectTargets({ '/src/tiles.tsx': tiles })
    expect(resolvable.map((t) => t.target)).toEqual([
      '/projects/' + DYN + '/code',
      '/projects/' + DYN + '/dependencies',
    ])
    expect(deadTargets(resolvable, routePaths).map((t) => t.target)).toEqual([
      '/projects/' + DYN + '/dependencies',
    ])
  })

  it('does not read a type or a non-address value as a target (control)', () => {
    const noise = [
      'interface Tile { to: string }',
      'const range = { from: 1, to: 2 }',
    ].join('\n')
    const { resolvable, unresolvable } = collectTargets({ '/src/noise.tsx': noise })
    expect(resolvable).toEqual([])
    expect(unresolvable).toEqual([])
  })

  it('passes a target that does have a route (control)', () => {
    const live: TargetSite[] = [
      { file: '/src/fake.tsx', target: '/projects/' + DYN + '/graph' },
    ]
    expect(deadTargets(live, routePaths)).toHaveLength(0)
  })

  it('resolves a relative redirect against its parent, not the root (control)', () => {
    const fabricated: RouteObject[] = [
      {
        path: '/things/:id/panel',
        children: [
          { index: true, element: createElement(Navigate, { to: 'first', replace: true }) },
          { path: 'first' },
        ],
      },
    ]
    expect(redirectTargets(fabricated, '/src/fake.tsx')).toEqual([
      { file: '/src/fake.tsx', raw: 'first', target: '/things/:id/panel/first' },
    ])
  })

  it('fails on a relative redirect whose sibling was renamed (control)', () => {
    // The mutation this whole addition exists for: the section is renamed and
    // the index redirect is not. Before the route-tree walk this was invisible
    // — the target was printed as "not judged" and the gate stayed green.
    const fabricated: RouteObject[] = [
      {
        path: '/things/:id/panel',
        children: [
          { index: true, element: createElement(Navigate, { to: 'first', replace: true }) },
          { path: 'renamed' },
        ],
      },
    ]
    const paths = matchableRoutePaths(fabricated)
    expect(deadTargets(redirectTargets(fabricated, '/src/fake.tsx'), paths)).toHaveLength(1)
  })

  it('does not claim a redirect it cannot resolve (control)', () => {
    // `..` pops ROUTE segments in React Router, not URL segments. Claiming it
    // with path arithmetic would judge it wrongly; leaving it unclaimed keeps it
    // in the printed blind spot, where covering it later stays a deliberate act.
    const fabricated: RouteObject[] = [
      {
        path: '/things/:id/panel',
        children: [{ index: true, element: createElement(Navigate, { to: '../sibling', replace: true }) }],
      },
    ]
    expect(redirectTargets(fabricated, '/src/fake.tsx')).toEqual([])
  })
})

describe('every page is reachable from the router', () => {
  const reachable = importClosure('/src/app/router.tsx', SOURCES)

  it('walks a real import closure', () => {
    // Reached only through an index re-export (`@/features/branches`), so this
    // passes only if the walk follows modules the router never names directly.
    expect(reachable.has('/src/features/branches/components/BranchesPage.tsx')).toBe(true)
    expect(reachable.size).toBeGreaterThan(50)
  })

  it('mounts every page', () => {
    expect(
      orphanPages(SOURCES, reachable),
      `a *Page.tsx the router cannot reach is dead code that reads as a feature; ` +
        `mount it, delete it, or mark it "${NOT_ROUTED_MARKER} <reason>"`,
    ).toEqual([])
  })

  it('fails on a page nobody mounts (control)', () => {
    const fabricated = {
      '/src/features/ghost/components/GhostPage.tsx': 'export default function GhostPage() {}',
    }
    expect(orphanPages(fabricated, new Set())).toEqual([
      '/src/features/ghost/components/GhostPage.tsx',
    ])
  })

  it('honours a page that says out loud it is not routed (control)', () => {
    const fabricated = {
      '/src/features/ghost/components/GhostPage.tsx':
        `// ${NOT_ROUTED_MARKER} rendered inside the workspace shell, not by a route\n` +
        'export default function GhostPage() {}',
    }
    expect(orphanPages(fabricated, new Set())).toEqual([])
  })
})

describe('optional route segments', () => {
  // `/knowledge` and `/knowledge/<type>/<id>` are ONE route (ADR-203): the page must stay
  // mounted when an entry opens. The gate has to read the same pattern the router does.
  const OPTIONAL = '/projects/:id/knowledge/:entryType?/:entryId?'

  it('matches the short form and the full form', () => {
    expect(routeMatchesTarget(OPTIONAL, `/projects/${DYN}/knowledge`)).toBe(true)
    expect(routeMatchesTarget(OPTIONAL, `/projects/${DYN}/knowledge/note/abc`)).toBe(true)
  })

  it('does not stretch to an unrelated address (control)', () => {
    expect(routeMatchesTarget(OPTIONAL, `/projects/${DYN}/knowledgex`)).toBe(false)
    expect(routeMatchesTarget(OPTIONAL, `/projects/${DYN}`)).toBe(false)
    expect(routeMatchesTarget(OPTIONAL, `/projects/${DYN}/knowledge/note/abc/extra`)).toBe(false)
    // A pattern without optionals behaves as before.
    expect(routeMatchesTarget('/projects/:id/graph', `/projects/${DYN}/graph`)).toBe(true)
    expect(routeMatchesTarget('/projects/:id/graph', `/projects/${DYN}`)).toBe(false)
  })
})
