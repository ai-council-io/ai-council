import { describe, expect, it } from 'vitest'
import { isValidElement, type ReactElement } from 'react'
import type { RouteObject } from 'react-router'
import { openUi } from '@/app/extension'
import { appRoutes } from '@/app/router'
import { RequirePermission, RequireProjectFeature } from '@/app/RequirePermission'

interface Guard {
  guard: 'RequirePermission' | 'RequireProjectFeature'
  props: Record<string, unknown>
}

/** The guard wrapping a route's element in the REAL route table, or null when it has none. */
function guardOf(path: string, routes: RouteObject[] = appRoutes(openUi), prefix = ''): Guard | null | undefined {
  for (const route of routes) {
    const full = route.path === undefined ? prefix : route.path.startsWith('/') ? route.path : `${prefix}/${route.path}`
    if (route.path !== undefined && full === path) {
      const element = route.element as ReactElement<Record<string, unknown>> | undefined
      if (!isValidElement(element)) return null
      if (element.type === RequirePermission) return { guard: 'RequirePermission', props: element.props }
      if (element.type === RequireProjectFeature) return { guard: 'RequireProjectFeature', props: element.props }
      return null
    }
    const found = guardOf(path, route.children ?? [], full)
    if (found !== undefined) return found
  }
  return undefined
}

function asked(path: string): string {
  const g = guardOf(path)
  if (g === undefined) throw new Error(`no route ${path}`)
  if (g === null) return 'unguarded'
  const { resourceType, feature, action, requireAdmin } = g.props as Record<string, string | boolean>
  if (requireAdmin) return 'platform admin'
  if (g.guard === 'RequireProjectFeature') return `project_feature:${feature}:${action ?? 'view'}`
  return `${resourceType}:${feature}:${action}`
}

// ADR-120: each page answers to the grant the server demands for what it shows. Read off the real
// route table, so a guard dropped from a route fails here by the route's name.
describe('route guards', () => {
  it.each([
    ['/projects/:id/chat', 'project_feature:chat:view'],
    ['/projects/:id/chat/:conversationId', 'project_feature:chat:view'],
    ['/projects/:id/settings', 'project_feature:settings:view'],
    // The journal and the positions are knowledge; applying and undoing ask `knowledge:edit` on the server.
    ['/projects/:id/knowledge-review', 'project_feature:knowledge:view'],
    ['/settings/backends', 'settings:backends:view'],
    ['/admin/access', 'settings:user_management:view'],
    ['/admin/access/users/:userId', 'settings:user_management:view'],
    ['/admin/roles/:roleId', 'settings:user_management:view'],
    ['/admin/branch-sweeps', 'platform admin'],
    ['/admin/system-health', 'platform admin'],
  ])('%s answers to %s', (path, grant) => {
    expect(asked(path)).toBe(grant)
  })

  it('reads an unguarded route as unguarded (control)', () => {
    // One's own profile is never refused (ADR-120): the page decides what it shows.
    expect(asked('/profile')).toBe('unguarded')
  })
})
