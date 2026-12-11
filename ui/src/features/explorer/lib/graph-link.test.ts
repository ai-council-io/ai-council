import { describe, it, expect } from 'vitest'
import { graphHref, graphLevelFor } from './graph-link'
import { openUi } from '@/app/extension'
import { appRoutes } from '@/app/router'
import { matchableRoutePaths, routeMatchesTarget } from '@/app/route-reachability'

/**
 * Aiming the link at the wrong level does not fail — it produces a truthful
 * answer to a question nobody asked ("this entity has no connections"), which
 * is exactly the shape of silence AF-245 exists to remove.
 */
describe('graphLevelFor', () => {
  it('reads polyglot Neo4j labels through the backend registry', () => {
    expect(graphLevelFor('PythonPackage')).toBe('package')
    expect(graphLevelFor('PHPNamespace')).toBe('package')
    expect(graphLevelFor('TSModule')).toBe('module')
    expect(graphLevelFor('JavaFile')).toBe('module')
    expect(graphLevelFor('Class')).toBe('class')
    expect(graphLevelFor('Interface')).toBe('class')
    expect(graphLevelFor('Function')).toBe('function')
    expect(graphLevelFor('Method')).toBe('function')
  })

  it('falls back to the widest view rather than guessing (control)', () => {
    expect(graphLevelFor('Directory')).toBe('package')
    expect(graphLevelFor('BoundedContext')).toBe('package')
    expect(graphLevelFor('')).toBe('package')
  })
})

describe('graphHref', () => {
  it('escapes the FQN and names the level', () => {
    expect(graphHref('proj-1', 'ts_module/ai-council.ui.src.app.router', 'TSModule')).toBe(
      '/projects/proj-1/graph?start_fqn=ts_module%2Fai-council.ui.src.app.router&level=module',
    )
  })

  it('keeps a query-hostile FQN readable to the router', () => {
    const href = graphHref('proj-1', 'file/repo/a b&c.py', 'File')
    expect(href).toContain('start_fqn=file%2Frepo%2Fa%20b%26c.py')
    expect(href.split('&').filter((p) => p.startsWith('level='))).toHaveLength(1)
  })
})

/**
 * Centralising the URL took it out of sight of `router-reachability.test.ts`,
 * which reads `navigate(…)` / `<Link to=…>` call sites and cannot see an
 * address assembled inside a function. So the tie is made here instead, against
 * the same real route table — one builder, still answerable to the router.
 */
describe('the address it builds is an address the router serves', () => {
  it('resolves to a live route at every level', () => {
    const routes = matchableRoutePaths(appRoutes(openUi))

    for (const level of ['package', 'module', 'class', 'function']) {
      const href = graphHref('proj-1', `x/entity.at.${level}`, level === 'package' ? 'PythonPackage' : 'Class')
      const path = href.split('?')[0]
      expect(
        routes.some((p) => routeMatchesTarget(p, path)),
        `${path} matches no route`,
      ).toBe(true)
    }
  })

  it('would notice an address the router does not serve (control)', () => {
    const routes = matchableRoutePaths(appRoutes(openUi))
    expect(routes.some((p) => routeMatchesTarget(p, '/projects/proj-1/ego-graph'))).toBe(false)
  })
})
