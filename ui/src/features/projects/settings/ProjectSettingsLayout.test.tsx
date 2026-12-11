import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { AxiosError, type AxiosResponse } from 'axios'
import { Puzzle } from 'lucide-react'
import { UiExtensionProvider, type UiExtension } from '@/app/extension'
import type { Project } from '@/types/api'

const mockProject: Project = {
  id: 'proj-42',
  name: 'Council Backend',
  repository_url: null,
  languages: ['python'],
  description: null,
}

let mockUseProjectReturn = {
  data: mockProject as Project | undefined,
  isLoading: false,
  error: null as Error | null,
}

let mockPathname = '/projects/proj-42/settings/repositories'

vi.mock('react-router', () => ({
  useParams: () => ({ id: 'proj-42' }),
  useLocation: () => ({ pathname: mockPathname }),
  Link: ({ to, children }: { to: string; children: React.ReactNode }) => <a href={to}>{children}</a>,
  NavLink: ({
    to,
    children,
    className,
    title,
  }: {
    to: string
    children: React.ReactNode
    className?: string
    title?: string
  }) => (
    <a href={to} className={className} title={title}>
      {children}
    </a>
  ),
  Outlet: () => <div data-testid="section-outlet" />,
}))

vi.mock('../api/use-project', () => ({
  useProject: () => mockUseProjectReturn,
}))

let mockCanManage = true

vi.mock('../lib/use-can-manage-project', () => ({
  useCanManageProject: () => mockCanManage,
}))

async function renderLayout(extension?: UiExtension) {
  const mod = await import('./ProjectSettingsLayout')
  if (!extension) return render(<mod.default />)
  return render(
    <UiExtensionProvider value={extension}>
      <mod.default />
    </UiExtensionProvider>,
  )
}

const probe: UiExtension = {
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
}

describe('ProjectSettingsLayout', () => {
  beforeEach(() => {
    mockUseProjectReturn = { data: mockProject, isLoading: false, error: null }
    mockPathname = '/projects/proj-42/settings/repositories'
    mockCanManage = true
  })

  it('renders every section as its own URL under the project', async () => {
    const { container } = await renderLayout()
    const hrefs = [...container.querySelectorAll('nav a')].map((a) => a.getAttribute('href'))
    expect(hrefs).toEqual([
      'general',
      'repositories',
      'friends',
      'smell-exclusions',
      'quality',
      'scheduled-analysis',
      'ai-chat',
      'code-review',
      'knowledge-review',
      'ticket-distill',
      'deployment',
      'backup',
      'danger',
    ])
  })

  it('draws a section an extension adds in its own group, after the open ones there', async () => {
    const { container } = await renderLayout(probe)
    const hrefs = [...container.querySelectorAll('nav a')].map((a) => a.getAttribute('href'))
    expect(hrefs.slice(0, 6)).toEqual([
      'general',
      'repositories',
      'friends',
      'smell-exclusions',
      'extension-probe',
      'quality',
    ])
    expect(screen.getByText('Extension probe').closest('a')).toHaveAttribute(
      'title',
      'A section an extension adds.',
    )
  })

  it('groups the sections so the nav says what each one is', async () => {
    await renderLayout()
    expect(screen.getByText('Project')).toBeInTheDocument()
    expect(screen.getByText('Sources')).toBeInTheDocument()
    expect(screen.getByText('Operations')).toBeInTheDocument()
  })

  it('marks the section named in the URL as current', async () => {
    const { container } = await renderLayout()
    const active = container.querySelector('nav a[href="repositories"]')
    expect(active?.className).toContain('border-primary')
    const inactive = container.querySelector('nav a[href="general"]')
    expect(inactive?.className).not.toContain('border-primary')
  })

  it('offers a way back to the project overview', async () => {
    await renderLayout()
    expect(screen.getByText('Council Backend').closest('a')).toHaveAttribute(
      'href',
      '/projects/proj-42',
    )
  })

  it('renders the active section through the outlet', async () => {
    await renderLayout()
    expect(screen.getByTestId('section-outlet')).toBeInTheDocument()
  })

  it('reports a failed project load instead of an empty shell', async () => {
    mockUseProjectReturn = { data: undefined, isLoading: false, error: new Error('boom') }
    await renderLayout()
    expect(screen.getByText(/Failed to load project/)).toBeInTheDocument()
  })

  // Settings stay open in a tab while an admin deletes the project from another (ADR-180).
  it('says the project was deleted when the deletion it showed finishes', async () => {
    mockUseProjectReturn = {
      data: {
        ...mockProject,
        purge: { kind: 'delete', requested_at: null, requested_by: null, error: null },
      },
      isLoading: false,
      error: new AxiosError('Request failed', 'ERR_BAD_REQUEST', undefined, undefined, {
        status: 404,
        data: { detail: 'Project not found: proj-42' },
      } as AxiosResponse),
    }
    await renderLayout()
    expect(screen.getByTestId('project-unavailable')).toHaveTextContent(
      'Council Backend was deleted',
    )
    expect(screen.queryByText(/failed to load/i)).toBeNull()
  })

  // Without this a viewer reads a settings screen with nothing to click and
  // concludes the page is broken.
  // ADR-120: it names the grant, in the matrix's words. It used to say only the owner or an
  // admin could change the settings — false since `settings:edit` became a grant anyone can hold.
  it('tells a viewer why the controls are missing, naming the grant', async () => {
    mockCanManage = false
    await renderLayout()
    const notice = screen.getByTestId('read-only-notice')
    expect(notice).toHaveTextContent(/Changing them needs Project Settings · Edit/)
    expect(notice).not.toHaveTextContent(/owner or an admin/)
  })

  it('shows no notice to someone who can manage the project', async () => {
    await renderLayout()
    expect(screen.queryByTestId('read-only-notice')).not.toBeInTheDocument()
  })
})
