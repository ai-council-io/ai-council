/**
 * The open UI checks no license; what a paid build adds arrives through its extension (ADR-230).
 *
 * `startUi(extension)` is the one entry point, `openUi` is the open UI. These tests drive the real
 * route table, the real app shell and the real entry point with stand-in extensions, so each seam
 * is seen to carry what an extension gives it — and the open UI is seen to have nothing in it.
 *
 * What this does not cover: the paid UI itself, and the account menu, whose extension
 * items are held in `components/layouts/DashboardLayout.test.tsx`.
 */
import { afterEach, describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { createMemoryRouter, type RouteObject } from 'react-router'
import type { ReactNode } from 'react'
import { Puzzle } from 'lucide-react'
import App from './App'
import { openUi, type UiExtension } from './extension'
import { appRoutes } from './router'
import { startUi } from './start'

function paths(routes: RouteObject[]): string[] {
  return routes.flatMap((route) => [...(route.path ? [route.path] : []), ...paths(route.children ?? [])])
}

function Locked(): ReactNode {
  return <p>locked by the extension</p>
}

function PassThrough({ children }: { children: ReactNode }): ReactNode {
  return <>{children}</>
}

function renderApp(extension: UiExtension) {
  render(<App extension={extension} router={createMemoryRouter(appRoutes(extension))} />)
}

describe('the route table', () => {
  it('of the open UI has no license route', () => {
    const all = paths(appRoutes(openUi))

    expect(all, 'the walk found no route — the check below would pass on nothing').toContain('/settings/backends')
    expect(all.filter((path) => path.includes('license'))).toEqual([])
  })

  it('puts the routes an extension adds under the dashboard shell', () => {
    const [shell] = appRoutes({ routes: [{ path: '/settings/extension-probe', element: null }] })

    expect(paths(shell.children ?? [])).toContain('/settings/extension-probe')
  })

  it("puts the project settings sections an extension adds under the project's settings", () => {
    const [shell] = appRoutes({
      projectSettingsSections: [
        {
          id: 'extension-probe',
          label: 'Extension probe',
          description: 'A section an extension adds.',
          icon: Puzzle,
          group: 'sources',
          element: null,
        },
      ],
    })
    const settings = (shell.children ?? []).find((route) => route.path === '/projects/:id/settings')

    expect(settings, 'the route table has no project settings route').toBeDefined()
    expect(paths(settings?.children ?? [])).toContain('extension-probe')
    expect(paths(settings?.children ?? []), 'the open sections stay (control)').toContain('repositories')
  })
})

describe('the app shell', () => {
  it('of the open UI goes straight to sign-in, with nothing before it', async () => {
    renderApp(openUi)

    expect(await screen.findByText('Sign in to continue')).toBeInTheDocument()
  })

  it("renders an extension's gate in place of the app when the gate says so", async () => {
    renderApp({ Gate: Locked })

    expect(await screen.findByText('locked by the extension')).toBeInTheDocument()
    expect(screen.queryByText('Sign in to continue')).toBeNull()
  })

  it('renders the app inside a gate that lets it through (control)', async () => {
    renderApp({ Gate: PassThrough })

    expect(await screen.findByText('Sign in to continue')).toBeInTheDocument()
  })
})

describe('the entry point', () => {
  afterEach(() => {
    document.getElementById('root')?.remove()
  })

  it('starts the app with the extension it is given', async () => {
    const root = document.createElement('div')
    root.id = 'root'
    document.body.appendChild(root)

    startUi({ Gate: Locked })

    expect(await screen.findByText('locked by the extension')).toBeInTheDocument()
  })
})
