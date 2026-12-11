import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import type { ListTasksResponse, Task } from '@/types/api'

// ---------------------------------------------------------------------------
// Hoisted mocks — vi.mock callbacks execute before module init.
// ---------------------------------------------------------------------------

const mockTasksState: {
  data: ListTasksResponse | undefined
  isLoading: boolean
  isError: boolean
} = { data: undefined, isLoading: false, isError: false }

const mockProjectsState: {
  data: { projects: { id: string; name: string }[] } | undefined
  isLoading: boolean
  isError: boolean
} = { data: undefined, isLoading: false, isError: false }

vi.mock('../api/use-tasks', () => ({
  useTasks: () => mockTasksState,
}))

vi.mock('@/features/dashboard/api/use-projects', () => ({
  useProjects: () => mockProjectsState,
}))


import { WorkspaceSidebar } from './WorkspaceSidebar'


function withRouter(
  node: React.ReactNode,
  { pathname = '/workspace' }: { pathname?: string } = {},
) {
  return <MemoryRouter initialEntries={[pathname]}>{node}</MemoryRouter>
}


const now = () => Math.floor(Date.now() / 1000)


function makeTask(overrides: Partial<Task> = {}): Task {
  return {
    id: 'task-1',
    user_id: 'u1',
    project_id: 'p1',
    vm_id: 'vm1',
    branch: 'feat/foo',
    base_commit: '',
    stand_path: '',
    status: 'analyzing',
    backend_config: { provider: 'claude-code' },
    created_at: now() - 60,
    updated_at: now() - 5,
    name: null,
    error_message: null,
    mr_provider_id: '',
    mr_state: '',
    mr_web_url: '',
    mr_target_branch: '',
    mr_last_polled_at: 0,
    ...overrides,
  }
}


beforeEach(() => {
  mockTasksState.data = undefined
  mockTasksState.isLoading = false
  mockTasksState.isError = false
  mockProjectsState.data = undefined
  mockProjectsState.isLoading = false
  mockProjectsState.isError = false
})


describe('WorkspaceSidebar — shell + loading', () => {
  it('heads the list in plain words, not the console vocabulary', () => {
    mockProjectsState.data = { projects: [] }
    mockTasksState.data = { tasks: [] }
    render(withRouter(<WorkspaceSidebar />))
    expect(screen.getByRole('heading', { name: 'Tasks' })).toBeInTheDocument()
    expect(screen.queryByText(/manifest/i)).toBeNull()
    expect(screen.queryByText(/ledger/i)).toBeNull()
  })

  it('shows fetching state while projects or tasks load', () => {
    mockProjectsState.isLoading = true
    mockTasksState.data = { tasks: [] }
    render(withRouter(<WorkspaceSidebar />))
    expect(screen.getByText(/loading/i)).toBeInTheDocument()
  })

  it('shows empty state when no projects are registered', () => {
    mockProjectsState.data = { projects: [] }
    mockTasksState.data = { tasks: [] }
    render(withRouter(<WorkspaceSidebar />))
    expect(screen.getByText(/no projects yet/i)).toBeInTheDocument()
  })

  it('exposes a "new task" CTA at the top', () => {
    mockProjectsState.data = { projects: [{ id: 'p1', name: 'Alpha' }] }
    mockTasksState.data = { tasks: [] }
    render(withRouter(<WorkspaceSidebar />))
    const link = screen.getByRole('link', { name: /new task/i })
    expect(link.getAttribute('href')).toBe('/workspace/new-task')
  })
})


describe('WorkspaceSidebar — project tree rendering', () => {
  it('lists every project group', () => {
    mockProjectsState.data = {
      projects: [
        { id: 'p1', name: 'Alpha Project' },
        { id: 'p2', name: 'Beta Service' },
      ],
    }
    mockTasksState.data = { tasks: [] }
    render(withRouter(<WorkspaceSidebar />))
    expect(screen.getByText('Alpha Project')).toBeInTheDocument()
    expect(screen.getByText('Beta Service')).toBeInTheDocument()
  })

  it('shows "0 active" count for projects without active tasks', () => {
    mockProjectsState.data = {
      projects: [{ id: 'p1', name: 'Alpha' }],
    }
    mockTasksState.data = { tasks: [] }
    render(withRouter(<WorkspaceSidebar />))
    // Each project row renders a mono count badge
    expect(screen.getByTestId('workspace-sidebar-count-p1')).toHaveTextContent('0')
  })

  it('counts active tasks per project (ACTIVE_STATUSES only)', () => {
    mockProjectsState.data = {
      projects: [
        { id: 'p1', name: 'Alpha' },
        { id: 'p2', name: 'Beta' },
      ],
    }
    mockTasksState.data = {
      tasks: [
        makeTask({ id: 't-1', project_id: 'p1', status: 'analyzing' }),
        makeTask({ id: 't-2', project_id: 'p1', status: 'active' }),
        makeTask({ id: 't-3', project_id: 'p1', status: 'completed' }), // NOT counted
        makeTask({ id: 't-4', project_id: 'p2', status: 'submitted' }),
      ],
    }
    render(withRouter(<WorkspaceSidebar />))
    expect(screen.getByTestId('workspace-sidebar-count-p1')).toHaveTextContent('2')
    expect(screen.getByTestId('workspace-sidebar-count-p2')).toHaveTextContent('1')
  })
})


describe('WorkspaceSidebar — expand / collapse per project', () => {
  beforeEach(() => {
    mockProjectsState.data = {
      projects: [{ id: 'p1', name: 'Alpha' }],
    }
    mockTasksState.data = {
      tasks: [
        makeTask({ id: 't-1', project_id: 'p1', branch: 'feat/a', status: 'analyzing' }),
        makeTask({ id: 't-2', project_id: 'p1', branch: 'fix/b', status: 'active' }),
      ],
    }
  })

  it('auto-expands projects that have at least one active task', () => {
    render(withRouter(<WorkspaceSidebar />))
    // Both task rows visible by default when project has active rows.
    expect(screen.getByText('feat/a')).toBeInTheDocument()
    expect(screen.getByText('fix/b')).toBeInTheDocument()
  })

  it('hides tasks on toggle', () => {
    render(withRouter(<WorkspaceSidebar />))
    const toggle = screen.getByTestId('workspace-sidebar-toggle-p1')
    fireEvent.click(toggle)
    expect(screen.queryByText('feat/a')).not.toBeInTheDocument()
    expect(screen.queryByText('fix/b')).not.toBeInTheDocument()
  })

  it('re-shows tasks on second toggle', () => {
    render(withRouter(<WorkspaceSidebar />))
    const toggle = screen.getByTestId('workspace-sidebar-toggle-p1')
    fireEvent.click(toggle) // collapse
    fireEvent.click(toggle) // expand again
    expect(screen.getByText('feat/a')).toBeInTheDocument()
  })

  it('starts projects with zero active tasks collapsed', () => {
    mockTasksState.data = {
      tasks: [
        makeTask({ id: 't-1', project_id: 'p1', branch: 'feat/old', status: 'archived' }),
      ],
    }
    render(withRouter(<WorkspaceSidebar />))
    // archived task hidden because zero active → group collapsed by default
    expect(screen.queryByText('feat/old')).not.toBeInTheDocument()
  })
})


describe('WorkspaceSidebar — task row links', () => {
  it('each task is a link to /workspace/tasks/<id>', () => {
    mockProjectsState.data = { projects: [{ id: 'p1', name: 'Alpha' }] }
    mockTasksState.data = {
      tasks: [makeTask({ id: 'tid-xyz', project_id: 'p1', branch: 'feat/link' })],
    }
    render(withRouter(<WorkspaceSidebar />))
    const link = screen.getByRole('link', { name: /feat\/link/i })
    expect(link.getAttribute('href')).toBe('/workspace/tasks/tid-xyz')
  })

  it('applies active-route indicator when current pathname matches', () => {
    mockProjectsState.data = { projects: [{ id: 'p1', name: 'Alpha' }] }
    mockTasksState.data = {
      tasks: [makeTask({ id: 'tid-active', project_id: 'p1', branch: 'feat/live' })],
    }
    render(
      withRouter(<WorkspaceSidebar />, {
        pathname: '/workspace/tasks/tid-active',
      }),
    )
    const link = screen.getByRole('link', { name: /feat\/live/i })
    // The router marks the open task; the highlight is keyed on that mark,
    // as in the app's main navigation, so the two cannot disagree.
    expect(link.getAttribute('aria-current')).toBe('page')
  })
})


describe('WorkspaceSidebar — tasks ordered by updated_at DESC within a project', () => {
  it('newer tasks appear above older ones', () => {
    mockProjectsState.data = { projects: [{ id: 'p1', name: 'Alpha' }] }
    mockTasksState.data = {
      tasks: [
        makeTask({ id: 't-old', project_id: 'p1', branch: 'feat/old', updated_at: now() - 3600 }),
        makeTask({ id: 't-new', project_id: 'p1', branch: 'feat/new', updated_at: now() - 60 }),
      ],
    }
    const { container } = render(withRouter(<WorkspaceSidebar />))
    const group = within(container).getByTestId('workspace-sidebar-group-p1')
    const branches = Array.from(
      group.querySelectorAll('[data-branch]'),
    ).map((el) => el.getAttribute('data-branch'))
    expect(branches).toEqual(['feat/new', 'feat/old'])
  })
})


describe('WorkspaceSidebar — MR badge (T8.5)', () => {
  it('does not render an MR badge when mr_provider_id is empty', () => {
    mockProjectsState.data = { projects: [{ id: 'p1', name: 'Alpha' }] }
    mockTasksState.data = {
      tasks: [makeTask({ id: 'tid-noimr', project_id: 'p1', branch: 'feat/x' })],
    }
    render(withRouter(<WorkspaceSidebar />))
    expect(screen.queryByTestId('workspace-sidebar-mr-tid-noimr')).toBeNull()
  })

  it('renders an open-MR badge with forge link when mr_state=open', () => {
    mockProjectsState.data = { projects: [{ id: 'p1', name: 'Alpha' }] }
    mockTasksState.data = {
      tasks: [
        makeTask({
          id: 'tid-open',
          project_id: 'p1',
          status: 'submitted',
          mr_provider_id: '42',
          mr_state: 'open',
          mr_web_url: 'https://gitlab.example.com/x/y/-/merge_requests/42',
          mr_target_branch: 'main',
        }),
      ],
    }
    render(withRouter(<WorkspaceSidebar />))
    const badge = screen.getByTestId('workspace-sidebar-mr-tid-open')
    expect(badge).toBeInTheDocument()
    // Badge text carries the forge-side identity.
    expect(badge.textContent).toContain('MR !42')
    expect(badge.getAttribute('data-state')).toBe('open')
    // Links into the forge in a new tab.
    expect(badge.tagName).toBe('A')
    expect(badge.getAttribute('href')).toBe(
      'https://gitlab.example.com/x/y/-/merge_requests/42',
    )
    expect(badge.getAttribute('target')).toBe('_blank')
    expect(badge.getAttribute('rel')).toContain('noopener')
    // Tooltip carries enough context to disambiguate (state + target).
    const tooltip = badge.getAttribute('title') ?? ''
    expect(tooltip).toContain('MR !42')
    expect(tooltip).toContain('open')
    expect(tooltip).toContain('main')
  })

  it('renders a merged-MR badge with done tone', () => {
    mockProjectsState.data = { projects: [{ id: 'p1', name: 'Alpha' }] }
    // Group needs at least one ACTIVE-status task so it auto-expands
    // and the badge is in the DOM.  In production a merged task could
    // sit alongside a fresh in-flight one — that's the realistic case.
    mockTasksState.data = {
      tasks: [
        makeTask({ id: 'tid-keep-open', project_id: 'p1', status: 'active' }),
        makeTask({
          id: 'tid-merged',
          project_id: 'p1',
          status: 'completed',
          mr_provider_id: '7',
          mr_state: 'merged',
          mr_web_url: 'https://github.com/acme/x/pull/7',
          mr_target_branch: 'main',
        }),
      ],
    }
    render(withRouter(<WorkspaceSidebar />))
    const badge = screen.getByTestId('workspace-sidebar-mr-tid-merged')
    // Pin the tone so an accidental tone-table edit breaks loud.
    expect(badge.getAttribute('data-state')).toBe('merged')
    expect(badge.className).toMatch(/emerald/)
  })

  it('renders a closed-MR badge with muted tone', () => {
    mockProjectsState.data = { projects: [{ id: 'p1', name: 'Alpha' }] }
    mockTasksState.data = {
      tasks: [
        makeTask({
          id: 'tid-closed',
          project_id: 'p1',
          mr_provider_id: '99',
          mr_state: 'closed',
          mr_web_url: 'https://gitlab.example.com/x/y/-/merge_requests/99',
        }),
      ],
    }
    render(withRouter(<WorkspaceSidebar />))
    const badge = screen.getByTestId('workspace-sidebar-mr-tid-closed')
    expect(badge.getAttribute('data-state')).toBe('closed')
  })

  it('falls back to a plain span (no anchor) when mr_web_url is empty', () => {
    mockProjectsState.data = { projects: [{ id: 'p1', name: 'Alpha' }] }
    mockTasksState.data = {
      tasks: [
        makeTask({
          id: 'tid-no-url',
          project_id: 'p1',
          mr_provider_id: '5',
          mr_state: 'open',
          mr_web_url: '',
        }),
      ],
    }
    render(withRouter(<WorkspaceSidebar />))
    const badge = screen.getByTestId('workspace-sidebar-mr-tid-no-url')
    // Defensive path — no href, no anchor element, still readable.
    expect(badge.tagName).toBe('SPAN')
    expect(badge.textContent).toContain('MR !5')
  })

  it('badge anchor lives outside the row NavLink (no nested-<a> warning)', () => {
    // T8.5: nested <a> is invalid HTML; React 19 logs a hydration
    // warning. The badge must render as a sibling of the row's
    // NavLink, not a child — pin the layout so a regression breaks
    // the test instead of the console.
    mockProjectsState.data = { projects: [{ id: 'p1', name: 'Alpha' }] }
    mockTasksState.data = {
      tasks: [
        makeTask({
          id: 'tid-outside',
          project_id: 'p1',
          status: 'active',
          mr_provider_id: '12',
          mr_state: 'open',
          mr_web_url: 'https://gitlab.example.com/x/y/-/merge_requests/12',
        }),
      ],
    }
    render(withRouter(<WorkspaceSidebar />))
    const badge = screen.getByTestId('workspace-sidebar-mr-tid-outside')
    // The badge's anchor must NOT be nested inside another anchor.
    let parent: HTMLElement | null = badge.parentElement
    while (parent && parent.tagName !== 'BODY') {
      expect(parent.tagName).not.toBe('A')
      parent = parent.parentElement
    }
    // The badge is still the link target the operator can click.
    expect(badge.tagName).toBe('A')
    expect(badge.getAttribute('href')).toBe(
      'https://gitlab.example.com/x/y/-/merge_requests/12',
    )
    // And the row's primary navigation link still resolves to the
    // workspace route (the badge sits beside it, not inside).
    const rowLink = screen.getByRole('link', { name: /feat\/foo/i })
    expect(rowLink.getAttribute('href')).toBe('/workspace/tasks/tid-outside')
  })

  it('falls back to a neutral glyph when mr_state is unknown', () => {
    // T8.5 robustness: forge could surface a state outside our vocab
    // (`open` / `merged` / `closed` / `locked`). The badge must still
    // render — operator can click the link, the forge UI tells the
    // truth. ``mrVisual()`` fallback returns the dot glyph + pending
    // tone (muted) so the row reads as "indeterminate" rather than
    // crashing the sidebar.
    mockProjectsState.data = { projects: [{ id: 'p1', name: 'Alpha' }] }
    mockTasksState.data = {
      tasks: [
        makeTask({
          id: 'tid-unknown',
          project_id: 'p1',
          status: 'active',
          mr_provider_id: '99',
          mr_state: 'some-forge-specific-state-we-do-not-know',
          mr_web_url: 'https://gitlab.example.com/x/y/-/merge_requests/99',
        }),
      ],
    }
    render(withRouter(<WorkspaceSidebar />))
    const badge = screen.getByTestId('workspace-sidebar-mr-tid-unknown')
    // Neutral, not any of the known states.
    expect(badge.getAttribute('data-state')).toBe('unknown')
    // Tooltip carries the raw state verbatim — operator's source of
    // truth for what the forge actually said.
    const tooltip = badge.getAttribute('title') ?? ''
    expect(tooltip).toContain('some-forge-specific-state-we-do-not-know')
  })

  it('renders the new-tab indicator glyph alongside the badge text', () => {
    // T8.5 a11y: pure ``target="_blank"`` without a visible affordance
    // is a known UX trap — operator does not predict the side effect.
    // The external-link icon (``aria-hidden``) is the visible indicator,
    // paired with the tooltip's "opens in new tab" suffix.
    mockProjectsState.data = { projects: [{ id: 'p1', name: 'Alpha' }] }
    mockTasksState.data = {
      tasks: [
        makeTask({
          id: 'tid-newtab',
          project_id: 'p1',
          status: 'active',
          mr_provider_id: '8',
          mr_state: 'open',
          mr_web_url: 'https://gitlab.example.com/x/y/-/merge_requests/8',
        }),
      ],
    }
    render(withRouter(<WorkspaceSidebar />))
    const badge = screen.getByTestId('workspace-sidebar-mr-tid-newtab')
    expect(badge.querySelector('svg.lucide-external-link')).not.toBeNull()
    expect(badge.getAttribute('target')).toBe('_blank')
    expect(badge.getAttribute('title')).toContain('opens in new tab')
  })
})

describe('multi-repo MR set (ADR-046, M6.4)', () => {
  it('renders one badge per repository MR from repo_state', () => {
    mockProjectsState.data = { projects: [{ id: 'p1', name: 'Alpha' }] }
    mockTasksState.data = {
      tasks: [
        makeTask({
          id: 'tid-multi',
          project_id: 'p1',
          status: 'submitted',
          repo_state: {
            web: {
              base_commit: 'b',
              mr_provider_id: '1',
              mr_state: 'open',
              mr_web_url: 'https://gl.example/in/web/-/merge_requests/1',
            },
            api: {
              base_commit: 'a',
              mr_provider_id: '1',
              mr_state: 'merged',
              mr_web_url: 'https://gl.example/in/api/-/merge_requests/1',
            },
          },
        }),
      ],
    }
    render(withRouter(<WorkspaceSidebar />))
    const api = screen.getByTestId('workspace-sidebar-mr-tid-multi-api')
    const web = screen.getByTestId('workspace-sidebar-mr-tid-multi-web')
    expect(api.textContent).toContain('api !1')
    expect(web.textContent).toContain('web !1')
    // Sorted by repo name: api before web.
    expect(
      api.compareDocumentPosition(web) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
    // Legacy single badge is not rendered alongside the set.
    expect(screen.queryByTestId('workspace-sidebar-mr-tid-multi')).toBeNull()
  })

  it('repo_state without MRs falls back to the legacy badge gate', () => {
    mockProjectsState.data = { projects: [{ id: 'p1', name: 'Alpha' }] }
    mockTasksState.data = {
      tasks: [
        makeTask({
          id: 'tid-nomr',
          project_id: 'p1',
          repo_state: { api: { base_commit: 'a', base_branch: 'main' } },
        }),
      ],
    }
    render(withRouter(<WorkspaceSidebar />))
    expect(screen.queryByTestId('workspace-sidebar-mr-tid-nomr')).toBeNull()
    expect(screen.queryByTestId('workspace-sidebar-mr-tid-nomr-api')).toBeNull()
  })
})


describe('WorkspaceSidebar — a long row stays inside the list', () => {
  // 2026-10-21: the row link was `flex-1` with no `min-w-0`, so `truncate`
  // never applied — a long name made the row 835 px in a 255 px list and the
  // MR badges were drawn past its edge, where nobody could see them. jsdom
  // applies no CSS, so this pins the classes; ui/e2e measures the geometry.
  it('lets the name give way and wraps the MR badges under it', () => {
    mockProjectsState.data = { projects: [{ id: 'p1', name: 'Alpha' }] }
    mockTasksState.data = {
      tasks: [
        makeTask({
          id: 'tid-long',
          project_id: 'p1',
          status: 'active',
          name: 'n'.repeat(120),
          repo_state: {
            web: { base_commit: 'b', mr_provider_id: '1', mr_state: 'open', mr_web_url: 'https://x/1' },
            api: { base_commit: 'a', mr_provider_id: '2', mr_state: 'merged', mr_web_url: 'https://x/2' },
          },
        }),
      ],
    }
    render(withRouter(<WorkspaceSidebar />))
    const link = screen.getByRole('link', { name: /n{120}/ })
    expect(link.className).toMatch(/\bmin-w-0\b/)
    expect(screen.getByText('n'.repeat(120)).className).toMatch(/\btruncate\b/)
    const badges = screen.getByTestId('workspace-sidebar-mrs-tid-long')
    expect(badges.className).toMatch(/\bflex-wrap\b/)
    expect(badges.className).toMatch(/\bmin-w-0\b/)
  })
})
