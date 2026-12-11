import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router'

// WorkspaceSidebar + TileBar are exercised by their own suites — here we
// stub them so layout tests don't reach into useTasks / useProjects /
// the workspace-store + dnd-kit.
vi.mock('./WorkspaceSidebar', () => ({
  WorkspaceSidebar: () => (
    <div data-testid="sidebar-stub">[sidebar]</div>
  ),
}))

vi.mock('./TileBar', () => ({
  TileBar: () => <div data-testid="tilebar-stub">[tilebar]</div>,
}))

vi.mock('./CommandPalette', () => ({
  CommandPalette: () => <div data-testid="palette-stub">[palette]</div>,
}))

vi.mock('./QuickOpenPalette', () => ({
  QuickOpenPalette: () => <div data-testid="quickopen-stub">[quickopen]</div>,
}))

// IDB isn't available in jsdom by default. Stub the persistence module so
// layout mount doesn't crash on `indexedDB.open(...)`.
vi.mock('@/stores/workspace-persistence', () => ({
  createIdbStorage: () => ({
    get: async () => null,
    set: async () => {},
  }),
  hydrateWorkspaceStore: async () => {},
  installAutoSave: () => () => {},
}))

// Stub the scroll-restore hook — its own suite exercises it; here we only
// care that layout composition still works.
vi.mock('../lib/use-scroll-restore', () => ({
  useScrollRestore: () => {},
}))


import { WorkspaceLayout } from './WorkspaceLayout'


function withShell(pathname = '/workspace') {
  // A dummy child route so <Outlet/> has something to render.
  return (
    <MemoryRouter initialEntries={[pathname]}>
      <Routes>
        <Route path="/workspace" element={<WorkspaceLayout />}>
          <Route index element={<div data-testid="outlet-content">[hub]</div>} />
          <Route
            path="new-task"
            element={<div data-testid="outlet-content">[new-task]</div>}
          />
        </Route>
      </Routes>
    </MemoryRouter>
  )
}


describe('WorkspaceLayout — shell', () => {
  it('renders the sidebar stub', () => {
    render(withShell('/workspace'))
    expect(screen.getByTestId('sidebar-stub')).toBeInTheDocument()
  })

  it('renders the outlet-provided page inside the main column', () => {
    render(withShell('/workspace'))
    expect(screen.getByTestId('outlet-content')).toHaveTextContent('[hub]')
  })

  it('mounts different pages under the same layout', () => {
    render(withShell('/workspace/new-task'))
    expect(screen.getByTestId('sidebar-stub')).toBeInTheDocument()
    expect(screen.getByTestId('outlet-content')).toHaveTextContent('[new-task]')
  })

  it('has no right-hand panel', () => {
    // The panel was reserved for conventions and knowledge and never got
    // content; on a phone it took width from the task. It is gone.
    render(withShell('/workspace'))
    expect(screen.queryByTestId('workspace-right-panel')).toBeNull()
    expect(screen.queryByText(/reserved/i)).toBeNull()
  })
})


describe('WorkspaceLayout — narrow screens', () => {
  // jsdom applies no CSS, so these pin the classes; the geometry itself is
  // measured in a browser by ui/e2e/mobile.spec.ts.
  it('shows the task list column only from the lg breakpoint', () => {
    render(withShell('/workspace'))
    const column = screen.getByTestId('workspace-sidebar-column')
    expect(column.className).toMatch(/\bhidden\b/)
    expect(column.className).toMatch(/\blg:block\b/)
  })

  it('takes its height from the page it sits in, not from a guessed header height', () => {
    render(withShell('/workspace'))
    const shell = screen.getByTestId('workspace-shell')
    expect(shell.className).toMatch(/\bh-full\b/)
    expect(shell.className).not.toMatch(/100vh/)
  })
})
