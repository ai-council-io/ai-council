import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, cleanup } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { TooltipProvider } from '@/components/ui/tooltip'
import { DashboardLayout } from './DashboardLayout'
import type { Project } from '@/types/api'

// Which sidebar item reads as selected, decided by the REAL router: the sibling
// DashboardLayout.test.tsx replaces NavLink with a bare anchor, so nothing there
// can see the highlight. Two defects shaped this file. A route whose path extends
// another's as a string (`/knowledge-review` after `/knowledge`) lit both items,
// because the highlight was decided apart from `aria-current`. And a class given
// as a function reached the DOM as the function's source in the collapsed sidebar,
// where Radix Slot (`TooltipTrigger asChild`) joins classNames as strings.
//
// jsdom applies no CSS, so the highlight is pinned by construction: every item's
// class is a plain string whose selected look sits behind `aria-[current=page]:`,
// and which item is current is the router's `aria-current` alone.

const mockProject: Project = {
  id: 'proj-99',
  name: 'Test Project',
  repository_url: '/projects/test',
  languages: ['python'],
  description: 'A test project',
}

let mockLastProjectId: string | null = null
let mockSidebarOpen = true

vi.mock('@/features/projects/api/use-project', () => ({
  useProject: () => ({ data: mockProject, isLoading: false, error: null }),
}))

vi.mock('@/features/auth/hooks/use-auth', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    isAdmin: false,
    user: { name: 'Test User', email: 'test@example.com' },
  }),
}))

vi.mock('@/features/auth/hooks/use-permissions', () => ({
  usePermissions: () => ({
    can: () => true,
    isPlatformAdmin: false,
    isCompanyManager: false,
    userId: 'user-1',
    accessEnabled: true,
    permissions: [],
  }),
}))

vi.mock('@/features/search/components/SearchBar', () => ({
  SearchBar: () => <div data-testid="search-bar" />,
}))

vi.mock('@/features/companies/components/CompanySwitcher', () => ({
  CompanySwitcher: () => <div data-testid="company-switcher" />,
}))

// The shell compares the open project with the active company (ADR-041). No
// company known here, so the sidebar's highlights are the router's alone.
vi.mock('@/features/companies/api/use-companies', () => ({
  useCompanies: () => ({ data: { companies: [], active_company_id: '' } }),
}))

vi.mock('@/stores/ui-store', () => ({
  useUiStore: Object.assign(
    (selector?: (s: Record<string, unknown>) => unknown) => {
      const state = {
        sidebarOpen: mockSidebarOpen,
        toggleSidebar: vi.fn(),
        theme: 'dark' as const,
        setTheme: vi.fn(),
        responseLanguage: 'en' as const,
        setResponseLanguage: vi.fn(),
        lastProjectId: mockLastProjectId,
        setLastProjectId: vi.fn(),
      }
      return selector ? selector(state) : state
    },
    { getState: () => ({ sidebarOpen: mockSidebarOpen, lastProjectId: mockLastProjectId }) },
  ),
  LANGUAGE_LABELS: { en: 'English', ru: 'Russian' },
}))

function renderAt(pathname: string) {
  return render(
    <MemoryRouter initialEntries={[pathname]}>
      <TooltipProvider>
        <DashboardLayout />
      </TooltipProvider>
    </MemoryRouter>,
  )
}

// The sidebar's item links: the Navigate list and the Project list (the header's
// breadcrumb is a `nav` too, outside the `aside`).
function sidebarLinks(container: HTMLElement): HTMLAnchorElement[] {
  return Array.from(container.querySelectorAll<HTMLAnchorElement>('aside nav a'))
}

// Items whose look is NOT a plain class keyed on `aria-current`: a function's
// source in the attribute, no layout at all, or a selected look applied outside
// the `aria-[current=page]:` variant (so something other than the router decides it).
function styledApartFromTheRouter(container: HTMLElement): string[] {
  return sidebarLinks(container)
    .filter((a) => {
      const cls = a.getAttribute('class') ?? ''
      return (
        cls.includes('=>') ||
        !a.classList.contains('flex') ||
        a.classList.contains('bg-sidebar-accent') ||
        !a.classList.contains('aria-[current=page]:bg-sidebar-accent')
      )
    })
    .map((a) => `${a.getAttribute('href')}: ${(a.getAttribute('class') ?? '').slice(0, 60)}`)
}

// The item the router names as the current page — the one the highlight follows.
function current(container: HTMLElement): string[] {
  return sidebarLinks(container)
    .filter((a) => a.getAttribute('aria-current') === 'page')
    .map((a) => a.getAttribute('href') ?? '')
}

describe('DashboardLayout — the selected sidebar item', () => {
  beforeEach(() => {
    mockLastProjectId = null
    mockSidebarOpen = true
  })

  it('selects exactly the item whose page is open, for every project item', () => {
    const { container } = renderAt('/projects/proj-99')
    const targets = sidebarLinks(container)
      .map((a) => a.getAttribute('href') ?? '')
      .filter((href) => href.startsWith('/projects/proj-99/'))
    cleanup()

    // Derived from what the sidebar renders, so an item added later is covered
    // without this list being touched. The control: the pair that collided.
    expect(targets).toContain('/projects/proj-99/knowledge')
    expect(targets).toContain('/projects/proj-99/knowledge-review')

    const wrong: Record<string, { current: string[]; styledApart: string[] }> = {}
    for (const target of targets) {
      const { container: page } = renderAt(target)
      const seen = { current: current(page), styledApart: styledApartFromTheRouter(page) }
      if (seen.current.join() !== target || seen.styledApart.length > 0) wrong[target] = seen
      cleanup()
    }
    expect(wrong).toEqual({})
  })

  it('keeps the same look, keyed on the router, when the sidebar is collapsed', () => {
    mockSidebarOpen = false
    const { container } = renderAt('/projects/proj-99/knowledge-review')
    expect(sidebarLinks(container).length).toBeGreaterThan(0)
    expect(current(container)).toEqual(['/projects/proj-99/knowledge-review'])
    expect(styledApartFromTheRouter(container)).toEqual([])
  })

  it('selects only the project dashboard on the project root', () => {
    const { container } = renderAt('/projects/proj-99')
    expect(current(container)).toEqual(['/projects/proj-99'])
  })

  it('keeps an item selected on the pages beneath it', () => {
    const { container } = renderAt('/projects/proj-99/settings/forges')
    expect(current(container)).toEqual(['/projects/proj-99/settings'])
  })

  it('selects no project item on a workspace page, though the project section stays', () => {
    mockLastProjectId = 'proj-99'
    const { container } = renderAt('/telemetry')
    expect(sidebarLinks(container).some((a) => a.getAttribute('href') === '/projects/proj-99/code')).toBe(true)
    expect(current(container)).toEqual(['/telemetry'])
  })

  it('selects Projects only on the root, not inside a project', () => {
    expect(current(renderAt('/').container)).toEqual(['/'])
    cleanup()
    expect(current(renderAt('/projects/proj-99/code').container)).not.toContain('/')
  })
})
