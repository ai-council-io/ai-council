import { useState, useEffect, useCallback } from 'react'
import { Outlet, NavLink, useLocation, useNavigate, Link } from 'react-router'
import { Button } from '@/components/ui/button'
import { Separator } from '@/components/ui/separator'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Logo } from '@/components/common/Logo'
import { useUiStore, LANGUAGE_LABELS, type Theme, type ResponseLanguage } from '@/stores/ui-store'
import { useAuth } from '@/features/auth/hooks/use-auth'
import { usePermissions } from '@/features/auth/hooks/use-permissions'
import { useProject } from '@/features/projects/api/use-project'
import type { Project } from '@/types/api'
import { useCanOnProject } from '@/features/projects/lib/use-can-manage-project'
import { SearchBar } from '@/features/search/components/SearchBar'
import { CompanySwitcher } from '@/features/companies/components/CompanySwitcher'
import { useProjectCompanyScope } from '@/features/companies/api/use-project-company-scope'
import { settingsSections } from '@/features/projects/settings/sections'
import { cn } from '@/lib/utils'
import { useUiExtension, type ProjectNavItem, type SettingsItem } from '@/app/extension'
import { EditionsMenuItem } from '@/features/editions/EditionsMenuItem'
import { answeredNotFound } from '@/lib/api-errors'
import { logoutAndClearState } from '@/lib/logout'
import {
  LayoutDashboard,
  MessageSquare,
  Code2,
  PanelLeftClose,
  PanelLeftOpen,
  Sun,
  Moon,
  Monitor,
  LogOut,
  GitBranch,
  GitFork,
  AlertTriangle,
  Shield,
  Users,
  ChevronRight,
  FolderOpen,
  Settings,
  Globe,
  Check,
  Menu,
  X,
  BookCheck,
  BookOpen,
  Bug,
  User,
  Activity,
  FolderKanban,
  ScrollText,
  Server,
  Sparkles,
  Hammer,
  Ticket,
  FileSearch,
} from 'lucide-react'

interface NavItem {
  label: string
  path: string
  icon: React.ReactNode
  // ADR-041 phase 5.3: project_feature this item maps to; the sidebar hides it when
  // the caller lacks `project_feature:<feature>:view`. Undefined = always shown.
  feature?: string
}

const workspaceItems: NavItem[] = [
  { label: 'Projects', path: '/', icon: <FolderKanban className="h-4 w-4" /> },
  { label: 'MCP Live', path: '/telemetry', icon: <Activity className="h-4 w-4" /> },
]

const projectItems: NavItem[] = [
  { label: 'Dashboard', path: '', icon: <LayoutDashboard className="h-4 w-4" /> },
  { label: 'Code', path: '/code', icon: <Code2 className="h-4 w-4" />, feature: 'code' },
  // Branches is graph data and shares the graph's grant (`c4` until ADR-114).
  { label: 'Branches', path: '/branches', icon: <GitBranch className="h-4 w-4" />, feature: 'graph' },
  // Beside Branches, because both are about lines of development — but this
  // one asks what a CHANGE contains, which is why it is not a column in the
  // branch list.
  { label: 'Review', path: '/review', icon: <FileSearch className="h-4 w-4" />, feature: 'review' },
  { label: 'Quality', path: '/quality', icon: <AlertTriangle className="h-4 w-4" />, feature: 'quality' },
  { label: 'Compliance', path: '/compliance', icon: <Shield className="h-4 w-4" />, feature: 'compliance' },
  { label: 'Conventions', path: '/conventions', icon: <ScrollText className="h-4 w-4" />, feature: 'conventions' },
  { label: 'Knowledge', path: '/knowledge', icon: <BookOpen className="h-4 w-4" />, feature: 'knowledge' },
  // What reviews of the knowledge decided and what was applied — beside the entries themselves.
  { label: 'Knowledge review', path: '/knowledge-review', icon: <BookCheck className="h-4 w-4" />, feature: 'knowledge' },
  // The defect register is knowledge entries tagged `defect` (ADR-234), so it shares the knowledge grant.
  { label: 'Defects', path: '/defects', icon: <Bug className="h-4 w-4" />, feature: 'knowledge' },
  { label: 'Tickets', path: '/tickets', icon: <Ticket className="h-4 w-4" />, feature: 'tickets' },
  { label: 'AI Chat', path: '/chat', icon: <MessageSquare className="h-4 w-4" />, feature: 'chat' },
  { label: 'Settings', path: '/settings', icon: <Settings className="h-4 w-4" />, feature: 'settings' },
]

/**
 * The project's pages: the open ones, then the ones the extension adds, with Settings closing the
 * list — a page a paid build adds belongs among the working pages, not after the door to the
 * project's configuration.
 */
function projectPages(
  project: Pick<Project, 'id' | 'owner_id'> | undefined,
  projectId: string,
  extension: readonly ProjectNavItem[],
  canOnProject: (
    project: Pick<Project, 'id' | 'owner_id'> | undefined,
    feature: string,
    action: string,
  ) => boolean,
): NavItem[] {
  const ref = project ?? { id: projectId, owner_id: null }
  const open = projectItems.filter(
    (item) =>
      !item.feature ||
      // The owner opens every feature of their project (ADR-120); until the project arrives, the
      // grants alone answer.
      // permission-key: each nav item's own `feature`; DashboardLayout.test.tsx records every one asked
      canOnProject(ref, item.feature, 'view'),
  )
  const added: NavItem[] = extension
    // permission-key: each item names its own grant — the extension that adds it holds the key (ADR-230)
    .filter((item) => canOnProject(ref, ...item.permission))
    .map((item) => ({ label: item.label, path: item.path, icon: <item.icon className="h-4 w-4" /> }))
  return [
    ...open.filter((item) => item.path !== '/settings'),
    ...added,
    ...open.filter((item) => item.path === '/settings'),
  ]
}

// Map URL segments to page labels
const PAGE_LABELS: Record<string, string> = {
  code: 'Code',
  quality: 'Quality',
  compliance: 'Compliance',
  graph: 'Graph',
  branches: 'Branches',
  chat: 'AI Chat',
  analysis: 'Analysis',
  review: 'Review',
  conventions: 'Conventions',
  knowledge: 'Knowledge',
  'knowledge-review': 'Knowledge review',
  defects: 'Defects',
  tickets: 'Tickets',
  settings: 'Settings',
  telemetry: 'MCP Live',
}

const themeOptions: { value: Theme; label: string; icon: React.ReactNode }[] = [
  { value: 'light', label: 'Light', icon: <Sun className="h-4 w-4" /> },
  { value: 'dark', label: 'Dark', icon: <Moon className="h-4 w-4" /> },
  { value: 'system', label: 'System', icon: <Monitor className="h-4 w-4" /> },
]

function ThemeIcon() {
  const theme = useUiStore((s) => s.theme)
  if (theme === 'light') return <Sun className="h-4 w-4" />
  if (theme === 'dark') return <Moon className="h-4 w-4" />
  return <Monitor className="h-4 w-4" />
}

/** The name of a project settings section, open or added by the extension; null for none. */
function useSettingsSectionLabel(id: string | undefined): string | null {
  const extension = useUiExtension()
  return id ? settingsSections(extension).find((s) => s.id === id)?.label ?? null : null
}

/** The name of a project page the extension adds, by its URL segment; null for none. */
function useExtensionPageLabel(segment: string | null): string | null {
  const { projectNavItems = NO_PROJECT_NAV_ITEMS } = useUiExtension()
  return segment ? projectNavItems.find((item) => item.path === `/${segment}`)?.label ?? null : null
}

function Breadcrumbs({ projectId, projectName }: { projectId: string | undefined; projectName: string | undefined }) {
  const location = useLocation()

  // Parse current page from URL
  const segments = location.pathname.split('/').filter(Boolean)
  // URL: /projects/:id/page or /projects/:id
  const pageSegment = segments.length > 2 ? segments[2] : null
  // `/graph` draws the whole project, or the graph around one entity when the
  // parameter names it (AF-245). A trail that reads "Graph" over a
  // neighbourhood is telling the reader they are somewhere they are not.
  const extensionPageLabel = useExtensionPageLabel(pageSegment)
  const pageLabel =
    pageSegment === 'graph' && new URLSearchParams(location.search).get('start_fqn')
      ? 'Entity graph'
      : pageSegment
        ? PAGE_LABELS[pageSegment] ?? extensionPageLabel ?? pageSegment
        : null
  // Settings is the only page whose sections are routes; naming the section
  // keeps the trail honest about where the user is. Other pages put ids in
  // that slot (/analysis/:jobId), which would read as noise.
  const sectionLabel = useSettingsSectionLabel(pageSegment === 'settings' ? segments[3] : undefined)

  if (!projectId) return null

  return (
    // The project name gives way first (it is in the sidebar too); the page name keeps its
    // width; and whatever still does not fit is clipped here, never drawn over the search field.
    // On a phone only the last crumb is shown, on one line: the project is in the menu, and a crumb
    // wrapped to two lines ("Smell / exclusions") pushed the header controls apart.
    <nav aria-label="breadcrumb" className="flex min-w-0 items-center gap-1 overflow-hidden text-sm text-muted-foreground">
      <Link
        to={`/projects/${projectId}`}
        className={cn(
          'min-w-0 items-center gap-1.5 hover:text-foreground transition-colors',
          pageLabel ? 'hidden sm:flex' : 'flex',
        )}
      >
        <FolderOpen className="h-3.5 w-3.5 shrink-0" />
        <span className="font-medium truncate max-w-[200px]">{projectName ?? 'Project'}</span>
      </Link>
      {pageLabel && (
        <>
          <ChevronRight className="hidden h-3 w-3 shrink-0 sm:block" />
          {sectionLabel ? (
            <Link
              to={`/projects/${projectId}/settings`}
              className="hidden whitespace-nowrap hover:text-foreground transition-colors sm:inline"
            >
              {pageLabel}
            </Link>
          ) : (
            <span className="min-w-0 truncate whitespace-nowrap text-foreground font-medium sm:shrink-0">{pageLabel}</span>
          )}
        </>
      )}
      {sectionLabel && (
        <>
          <ChevronRight className="hidden h-3 w-3 shrink-0 sm:block" />
          <span className="min-w-0 truncate whitespace-nowrap text-foreground font-medium">{sectionLabel}</span>
        </>
      )}
    </nav>
  )
}

const languageOptions = Object.entries(LANGUAGE_LABELS) as [ResponseLanguage, string][]

// The settings links an extension adds; the open UI adds none.
const NO_SETTINGS_ITEMS: readonly SettingsItem[] = []
// The project pages an extension adds; the open UI adds none.
const NO_PROJECT_NAV_ITEMS: readonly ProjectNavItem[] = []

/** The account menu's settings links the UI extension adds, each shown to whoever holds its grant. */
function ExtensionSettingsItems() {
  const { settingsItems = NO_SETTINGS_ITEMS } = useUiExtension()
  const { can } = usePermissions()
  const navigate = useNavigate()
  return settingsItems
    // permission-key: each item names its own grant — the extension that adds it holds the key (ADR-230)
    .filter((item) => can(...item.permission))
    .map((item) => (
      <DropdownMenuItem key={item.path} onClick={() => navigate(item.path)}>
        <item.icon className="h-4 w-4" />
        <span className="ml-2">{item.label}</span>
      </DropdownMenuItem>
    ))
}

function SettingsDropdown() {
  const { theme, setTheme, responseLanguage, setResponseLanguage } = useUiStore()

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon" className="size-10 md:size-9" aria-label="Appearance and language settings">
          <Settings className="h-4 w-4" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-48">
        <DropdownMenuLabel className="flex items-center gap-2">
          <ThemeIcon /> Theme
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        {themeOptions.map((opt) => (
          <DropdownMenuItem
            key={opt.value}
            onClick={() => setTheme(opt.value)}
          >
            {opt.icon}
            <span className="ml-2 flex-1">{opt.label}</span>
            {theme === opt.value && <Check className="h-3.5 w-3.5 text-primary" />}
          </DropdownMenuItem>
        ))}

        <DropdownMenuSeparator />
        <DropdownMenuLabel className="flex items-center gap-2">
          <Globe className="h-4 w-4" /> AI Language
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        {languageOptions.map(([code, label]) => (
          <DropdownMenuItem
            key={code}
            onClick={() => setResponseLanguage(code)}
          >
            <span className="flex-1">{label}</span>
            {responseLanguage === code && <Check className="h-3.5 w-3.5 text-primary" />}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

export function DashboardLayout() {
  const sidebarOpen = useUiStore((s) => s.sidebarOpen)
  const toggleSidebar = useUiStore((s) => s.toggleSidebar)
  const lastProjectId = useUiStore((s) => s.lastProjectId)
  const setLastProjectId = useUiStore((s) => s.setLastProjectId)
  const { isAuthenticated, user, isAdmin } = useAuth()
  const { can } = usePermissions()
  const { projectNavItems = NO_PROJECT_NAV_ITEMS } = useUiExtension()
  const canOnProject = useCanOnProject()
  const location = useLocation()
  const navigate = useNavigate()
  // Project context resolution: only trust `/projects/:id` URL matches.
  // ``useParams`` would also expose ``id`` for unrelated routes (e.g.
  // ``/workspace/tasks/:id`` where ``id`` is a TASK uuid), and using
  // that as a project id triggers ``GET /projects/<task-uuid>`` 404s
  // which trip the api-gateway state-service circuit breaker. Stick to
  // the URL prefix as the single source of truth.
  const projectIdMatch = location.pathname.match(/^\/projects\/([^/]+)/)
  const currentProjectId = projectIdMatch?.[1]

  // Keep project section in the sidebar after navigating to workspace tools,
  // so the user can click back into project items.
  useEffect(() => {
    if (currentProjectId && currentProjectId !== lastProjectId) {
      setLastProjectId(currentProjectId)
    }
  }, [currentProjectId, lastProjectId, setLastProjectId])

  const contextProjectId = currentProjectId ?? lastProjectId ?? undefined
  const { data: project, error: projectError } = useProject(contextProjectId)

  // The active company is the lens every screen reads through (ADR-041), and a project belongs to
  // exactly one company. Switching the lens while a project of the previous company is open would
  // leave the reader on a project the new company cannot see: its lists come back empty, and the
  // next action runs under the wrong tenant. The hook leaves the address for the project
  // selection; a REMEMBERED project (the sidebar's) has no address, so its context is dropped here.
  const projectInAnotherCompany = useProjectCompanyScope(currentProjectId, project?.company_id)
  useEffect(() => {
    if (projectInAnotherCompany && !currentProjectId && lastProjectId) {
      setLastProjectId(null)
    }
  }, [projectInAnotherCompany, currentProjectId, lastProjectId, setLastProjectId])

  // A REMEMBERED project that is going away, or gone, is not a context to offer (ADR-180): the
  // sidebar would lead back into a project whose deletion was asked for — or that no longer
  // exists, and every page under it would ask the gateway for a 404. Whoever deleted it, from
  // wherever. The project in the URL is kept: the reader is looking at it, and its notice says why.
  useEffect(() => {
    if (currentProjectId || !lastProjectId) return
    if (project?.purge?.kind === 'delete' || answeredNotFound(projectError)) {
      setLastProjectId(null)
    }
  }, [currentProjectId, lastProjectId, project, projectError, setLastProjectId])

  // Mobile sidebar state (separate from desktop collapse)
  const [mobileOpen, setMobileOpen] = useState(false)
  const [prevPathname, setPrevPathname] = useState(location.pathname)
  if (prevPathname !== location.pathname) {
    setPrevPathname(location.pathname)
    setMobileOpen(false)
  }

  const closeMobile = useCallback(() => setMobileOpen(false), [])

  return (
    // `dvh`, the height a phone actually shows: on iOS the `vh` unit is the height with the
    // toolbar hidden, so a frame that tall let the document scroll and carried the header up under
    // the status bar and the Dynamic Island, where a tap belongs to iOS (src/app/viewport.guard.test.ts).
    <div className="flex h-dvh overflow-hidden bg-background">
      {/* Mobile backdrop */}
      {mobileOpen && (
        <div
          className="fixed inset-0 z-40 bg-black/50 md:hidden"
          onClick={closeMobile}
          aria-hidden="true"
        />
      )}

      {/* Sidebar */}
      <aside
        className={cn(
          'flex h-full flex-col border-r bg-sidebar text-sidebar-foreground transition-all duration-200',
          // Desktop: inline sidebar, collapsible
          'hidden md:flex',
          sidebarOpen ? 'md:w-56' : 'md:w-14',
          // Mobile: fixed overlay, clear of the status bar, the home indicator and a side notch
          mobileOpen &&
            'fixed inset-y-0 left-0 z-50 flex w-64 pt-[env(safe-area-inset-top)] pb-[env(safe-area-inset-bottom)] pl-[env(safe-area-inset-left)]',
        )}
      >
        {/* Logo + close button on mobile */}
        <div className="flex h-14 items-center justify-between px-3">
          <Link to="/" className="flex items-center hover:opacity-80 transition-opacity">
            <Logo collapsed={!sidebarOpen && !mobileOpen} />
          </Link>
          {mobileOpen && (
            <Button
              variant="ghost"
              size="icon"
              className="md:hidden"
              aria-label="Close navigation menu"
              onClick={closeMobile}
            >
              <X className="h-4 w-4" />
            </Button>
          )}
        </div>

        <Separator />

        {/* Navigation */}
        {/* A plain scroller, not the Radix ScrollArea: its viewport's inner box is
            display:table, as wide as the widest row, so every item grew past the
            panel and the right end of the highlight was cut off. */}
        <div className="flex-1 overflow-y-auto overflow-x-hidden px-2 py-2">
          {(() => {
            const showLabel = sidebarOpen || mobileOpen

            const renderNavItem = (item: NavItem, scoped: boolean) => {
              const resolvedPath = scoped && contextProjectId
                ? `/projects/${contextProjectId}${item.path}`
                : item.path

              // The router alone decides which item is current: it compares whole path
              // segments, so `/knowledge-review` does not select `/knowledge`. A project
              // item stays selected on the pages beneath it; the project dashboard and the
              // workspace items match only their own page. The selected look is keyed on
              // the `aria-current` it sets, so the highlight cannot disagree with it, and
              // the class stays a plain string: Radix Slot (`TooltipTrigger asChild`,
              // collapsed sidebar) joins classNames as strings and would print a function.
              const link = (
                <NavLink
                  key={item.label}
                  to={resolvedPath}
                  end={!scoped || item.path === ''}
                  className={cn(
                    'flex items-center gap-3 rounded-md border-l-2 border-transparent px-3 py-2 text-sm font-medium transition-colors [&>svg]:shrink-0',
                    'text-sidebar-foreground/70 hover:bg-sidebar-accent/50 hover:text-sidebar-foreground',
                    'aria-[current=page]:border-primary aria-[current=page]:bg-sidebar-accent aria-[current=page]:text-sidebar-accent-foreground',
                    !showLabel && 'justify-center px-0 border-l-0',
                  )}
                >
                  {item.icon}
                  {showLabel && <span className="truncate">{item.label}</span>}
                </NavLink>
              )

              if (!showLabel) {
                return (
                  <Tooltip key={item.label} delayDuration={0}>
                    <TooltipTrigger asChild>{link}</TooltipTrigger>
                    <TooltipContent side="right">{item.label}</TooltipContent>
                  </Tooltip>
                )
              }
              return link
            }

            return (
              <>
                {/* Primary surface — Workspace (write-mode: task lifecycle,
                    VM agent, Claude Code). Promoted out of the navigation
                    list because it is a different mental dimension than
                    the read/browse surfaces below. */}
                {showLabel ? (
                  <NavLink
                    to="/workspace"
                    end={false}
                    className={cn(
                      'mx-1 mb-2 flex items-center gap-2.5 rounded-md border px-2.5 py-2 text-foreground transition-colors',
                      'border-border/60 bg-muted/30 hover:bg-muted/60',
                      'aria-[current=page]:border-primary/40 aria-[current=page]:bg-primary/10',
                    )}
                  >
                    <Hammer className="h-4 w-4 shrink-0 text-primary" />
                    <div className="min-w-0 flex-1">
                      <div className="text-xs font-semibold tracking-wide">Workspace</div>
                      <div className="text-[10px] text-muted-foreground truncate">
                        tasks · agent · diff
                      </div>
                    </div>
                  </NavLink>
                ) : (
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <NavLink
                        to="/workspace"
                        end={false}
                        className={cn(
                          'mx-auto my-1 flex h-9 w-9 items-center justify-center rounded-md transition-colors',
                          'text-muted-foreground hover:bg-muted hover:text-foreground',
                          'aria-[current=page]:bg-primary/10 aria-[current=page]:text-primary',
                        )}
                      >
                        <Hammer className="h-4 w-4" />
                      </NavLink>
                    </TooltipTrigger>
                    <TooltipContent side="right">Workspace</TooltipContent>
                  </Tooltip>
                )}

                {/* Navigate section — read/browse hubs (catalogs,
                    observability). Formerly labelled "Workspace" but
                    that name now belongs to the primary surface above. */}
                {showLabel && (
                  <div className="px-3 pt-1 pb-1.5 text-[10px] font-semibold uppercase tracking-[0.12em] text-muted-foreground/60">
                    Navigate
                  </div>
                )}
                <nav className="flex flex-col gap-0.5">
                  {workspaceItems.map((item) => renderNavItem(item, false))}
                </nav>

                {/* Project section — visible only when there's a project context */}
                {contextProjectId && (
                  <>
                    {showLabel ? (
                      <div className="mt-4 flex items-center gap-2 px-3 pb-1.5">
                        <span className="text-[10px] font-semibold uppercase tracking-[0.12em] text-muted-foreground/60">
                          Project
                        </span>
                        {!currentProjectId && (
                          <button
                            type="button"
                            onClick={() => setLastProjectId(null)}
                            className="ml-auto rounded p-0.5 text-muted-foreground/50 transition-colors hover:bg-muted/50 hover:text-foreground"
                            aria-label="Clear project context"
                            title="Clear project context"
                          >
                            <X className="h-3 w-3" />
                          </button>
                        )}
                      </div>
                    ) : (
                      <Separator className="my-2" />
                    )}

                    {showLabel && (
                      // A button is as wide as its content unless told otherwise, so the
                      // languages line (nowrap) pushed the card past the panel and never
                      // truncated: the wrapper takes the margin, the button takes the width.
                      <div className="mx-1 mb-1.5">
                        <button
                          type="button"
                          onClick={() => navigate(`/projects/${contextProjectId}`)}
                          className="flex w-full items-center gap-2 rounded-md border border-border/50 bg-muted/30 px-2.5 py-2 text-left transition-colors hover:bg-muted/60"
                        >
                          <FolderOpen className="h-4 w-4 text-muted-foreground shrink-0" />
                          <div className="min-w-0 flex-1">
                            <div className="text-xs font-medium truncate">{project?.name ?? '...'}</div>
                            <div className="text-[10px] text-muted-foreground truncate">
                              {project?.languages?.join(', ')}
                            </div>
                          </div>
                        </button>
                      </div>
                    )}

                    <nav className="flex flex-col gap-0.5">
                      {projectPages(project, contextProjectId ?? '', projectNavItems, canOnProject).map(
                        (item) => renderNavItem(item, true),
                      )}
                    </nav>
                  </>
                )}
              </>
            )
          })()}
        </div>

        {/* Sidebar footer — desktop only */}
        <div className="hidden md:block border-t px-2 py-2">
          <Button
            variant="ghost"
            size={sidebarOpen ? 'sm' : 'icon'}
            className={cn('w-full', sidebarOpen && 'justify-start')}
            aria-label={sidebarOpen ? 'Collapse sidebar' : 'Expand sidebar'}
            onClick={toggleSidebar}
          >
            {sidebarOpen ? (
              <>
                <PanelLeftClose className="h-4 w-4" />
                <span className="ml-2">Collapse</span>
              </>
            ) : (
              <PanelLeftOpen className="h-4 w-4" />
            )}
          </Button>
        </div>
      </aside>

      {/* Main area */}
      <div className="flex flex-1 flex-col overflow-hidden">
        {/* Header. It starts below the phone's status bar: the safe-area inset is the height of
            the status bar and the Dynamic Island when the page is drawn under them, and 0
            otherwise. Its controls are 40 px on a phone — a finger, not a pointer. */}
        <header className="flex h-[calc(3.5rem+env(safe-area-inset-top))] shrink-0 items-center justify-between gap-2 border-b bg-background pt-[env(safe-area-inset-top)] pr-[max(1rem,env(safe-area-inset-right))] pl-[max(1rem,env(safe-area-inset-left))] md:pl-4">
          {/* The left side gives way and the right side does not: on a phone the
              breadcrumb truncates, rather than pushing the account menu off-screen. */}
          <div className="flex min-w-0 flex-1 items-center gap-2 md:gap-3">
            {/* Mobile hamburger */}
            <Button
              variant="ghost"
              size="icon"
              className="size-10 shrink-0 md:hidden"
              aria-label="Open navigation menu"
              onClick={() => setMobileOpen(true)}
            >
              <Menu className="h-5 w-5" />
            </Button>

            {/* Breadcrumbs */}
            <Breadcrumbs projectId={currentProjectId} projectName={project?.name} />

            {/* Inline search bar with dropdown results. It takes what the breadcrumb leaves, up
                to 18rem and never under 10rem: at a fixed 18rem it did not give way, the
                breadcrumb shrank to nothing and its page name was drawn over the search field
                (768 px, 2026-09-30) — sooner in Safari, whose system font runs wider. */}
            <div className="hidden min-w-40 max-w-72 flex-1 sm:block">
              <SearchBar projectId={currentProjectId} />
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-1 md:gap-2">
            {/* Active-company switcher (ADR-041 phase 5.2) */}
            <CompanySwitcher />

            {/* Settings dropdown (theme + language) */}
            <SettingsDropdown />

            {/* User menu */}
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button
                  variant="ghost"
                  size="icon"
                  className="relative size-10 rounded-full md:size-8"
                  aria-label="Account menu"
                  data-testid="user-menu-trigger"
                >
                  <span className={cn(
                    'flex h-8 w-8 items-center justify-center rounded-full text-xs font-medium',
                    isAuthenticated
                      ? 'bg-primary text-primary-foreground'
                      : 'bg-muted text-muted-foreground',
                  )}>
                    {user?.name
                      ? user.name.split(' ').map(w => w[0]).join('').toUpperCase().slice(0, 2)
                      : isAuthenticated ? '?' : ''}
                  </span>
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-56">
                {isAuthenticated && user ? (
                  <DropdownMenuLabel className="font-normal">
                    <div className="flex flex-col gap-1">
                      <p className="text-sm font-medium leading-none">{user.name}</p>
                      <p className="text-xs leading-none text-muted-foreground">{user.email}</p>
                    </div>
                  </DropdownMenuLabel>
                ) : (
                  <DropdownMenuLabel>
                    {isAuthenticated ? 'Authenticated' : 'Not signed in'}
                  </DropdownMenuLabel>
                )}
                {isAuthenticated && (
                  <>
                    <DropdownMenuSeparator />
                    {/* One's own profile and password are never refused; the keys are
                        Profile · View (ADR-120). */}
                    <DropdownMenuItem onClick={() => navigate('/profile')}>
                      <User className="h-4 w-4" />
                      <span className="ml-2">
                        {can('settings', 'profile', 'view') ? 'Profile & API Keys' : 'Profile'}
                      </span>
                    </DropdownMenuItem>
                    {can('settings', 'forges', 'view') && (
                      <DropdownMenuItem onClick={() => navigate('/settings/forges')}>
                        <GitFork className="h-4 w-4" />
                        <span className="ml-2">Git Forges</span>
                      </DropdownMenuItem>
                    )}
                    {can('settings', 'ticket_sources', 'view') && (
                      <DropdownMenuItem
                        onClick={() => navigate('/settings/ticket-sources')}
                      >
                        <Ticket className="h-4 w-4" />
                        <span className="ml-2">Ticket Sources</span>
                      </DropdownMenuItem>
                    )}
                    {/* View reads the company's fleet; Edit alone still enrols and runs
                        one's own VMs, on the same page. */}
                    {(can('settings', 'vms', 'view') || can('settings', 'vms', 'edit')) && (
                      <DropdownMenuItem onClick={() => navigate('/settings/vms')}>
                        <Server className="h-4 w-4" />
                        <span className="ml-2">Developer VMs</span>
                      </DropdownMenuItem>
                    )}
                    {can('settings', 'backends', 'view') && (
                      <DropdownMenuItem onClick={() => navigate('/settings/backends')}>
                        <Sparkles className="h-4 w-4" />
                        <span className="ml-2">AI Backends</span>
                      </DropdownMenuItem>
                    )}
                    <ExtensionSettingsItems />
                    <EditionsMenuItem />
                    {/* A manager passes `can()` by its own bypass; a member needs the grant. */}
                    {can('settings', 'user_management', 'view') && (
                      <DropdownMenuItem onClick={() => navigate('/admin/access')}>
                        <Users className="h-4 w-4" />
                        <span className="ml-2">Users &amp; Access</span>
                      </DropdownMenuItem>
                    )}
                    {isAdmin && (
                      <DropdownMenuItem
                        onClick={() => navigate('/admin/branch-sweeps')}
                      >
                        <GitBranch className="h-4 w-4" />
                        <span className="ml-2">Branch Sweeps</span>
                      </DropdownMenuItem>
                    )}
                    {isAdmin && (
                      <DropdownMenuItem
                        onClick={() => navigate('/admin/system-health')}
                      >
                        <Activity className="h-4 w-4" />
                        <span className="ml-2">System Health</span>
                      </DropdownMenuItem>
                    )}
                    <DropdownMenuSeparator />
                    <DropdownMenuItem onClick={() => void logoutAndClearState()}>
                      <LogOut className="h-4 w-4" />
                      <span className="ml-2">Sign out</span>
                    </DropdownMenuItem>
                  </>
                )}
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </header>

        {/* Content */}
        {/* The end of a page clears the phone's home indicator. */}
        <main className="relative flex-1 overflow-auto pb-[env(safe-area-inset-bottom)]">
          <Outlet />
        </main>
      </div>

    </div>
  )
}
