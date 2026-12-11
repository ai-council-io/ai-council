/**
 * Document sources are paid (OC-D8): the open UI has neither the Settings → Document Sources page
 * nor a project's Documents section, and nothing in it reads or binds a Google Drive folder. The
 * paid build adds both through its extension.
 *
 * What this does not cover: the paid UI itself, and the account menu, whose open items are held in
 * `components/layouts/DashboardLayout.test.tsx`.
 */
import { describe, expect, it } from 'vitest'
import type { RouteObject } from 'react-router'
import { openUi } from './extension'
import { appRoutes } from './router'
import { settingsSections } from '@/features/projects/settings/sections'

function paths(routes: RouteObject[]): string[] {
  return routes.flatMap((route) => [...(route.path ? [route.path] : []), ...paths(route.children ?? [])])
}

describe('the open UI', () => {
  it('routes no page of document sources', () => {
    const all = paths(appRoutes(openUi))

    expect(all, 'the walk found no route — the check below would pass on nothing').toContain('/settings/forges')
    expect(all.filter((path) => path.includes('document'))).toEqual([])
  })

  it('has no Documents section in project settings', () => {
    const ids = settingsSections(openUi).map((section) => section.id)

    expect(ids, 'the open sections are there (control)').toContain('repositories')
    expect(ids).not.toContain('documents')
  })
})
