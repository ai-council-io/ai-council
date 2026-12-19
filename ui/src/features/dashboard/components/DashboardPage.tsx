import { useState, useMemo } from 'react'
import { useNavigate } from 'react-router'
import { Button } from '@/components/ui/button'
import { SearchInput } from '@/components/common/SearchInput'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { useProjects } from '../api/use-projects'
import { StatsRow } from './StatsRow'
import { ProjectCard } from './ProjectCard'
import { WorkspaceCtaBanner } from './WorkspaceCtaBanner'
import { CreateProjectDialog } from '@/features/projects/components/CreateProjectDialog'
import { NewProjectFromForgeDialog } from '@/features/projects/components/NewProjectFromForgeDialog'
import {
  NewTaskDashboardButton,
  NewTaskDialog,
} from '@/features/workspace/components/NewTaskDialog'
import { useCreateProject } from '@/features/projects/api/use-create-project'
import { usePermissions } from '@/features/auth/hooks/use-permissions'
import { useActiveCompany } from '@/features/companies/api/use-companies'
import { CompanyScopeNote } from '@/features/companies/components/CompanyScopeNote'
import { extractApiError } from '@/lib/api-errors'
import { forgesByName, isForge, LOCAL_PROVIDER, type ForgeProviderKey } from '@/lib/forge-providers'
import { toast } from 'sonner'
import { FolderPlus, FolderKanban, ArrowUpDown, SearchIcon, GitFork } from 'lucide-react'
import type { ForgeProjectSelection, Project, ProjectProvider } from '@/types/api'

// T2.3: project list can be flat-sorted (by name / status) or grouped by
// ``provider``. The grouped view renders section headings for GitHub →
// GitLab → Local so operators can eyeball forge-origin vs. legacy at a
// glance. Order is fixed to match the "forge-first" framing from
// ADR-024/ADR-025 — legacy local rows come last.
// No "By Status": it sorted on a status the gateway invented — the same "active" on every
// project — so it never reordered anything (removed 2026-09-23 with the field).
type SortMode = 'name' | 'provider'

const SORT_MODE_CYCLE: SortMode[] = ['name', 'provider']
const SORT_MODE_LABEL: Record<SortMode, string> = {
  name: 'By Name',
  provider: 'By Provider',
}
// ADR-046 (M6.5): grouping follows the project's repository COMPOSITION —
// one provider → its group, several providers → Mixed, no repos → No code.
type ProviderBucket = ProjectProvider | 'mixed' | 'none'

const PROVIDER_GROUP_LABEL: Record<ProviderBucket, string> = {
  ...(Object.fromEntries(
    forgesByName().map((forge) => [forge.key, forge.displayName]),
  ) as Record<ForgeProviderKey, string>),
  local: 'Local',
  mixed: 'Mixed',
  none: 'No code',
}

// The forges by name, then the buckets that are not a forge.
const PROVIDER_GROUP_ORDER: ProviderBucket[] = [
  ...forgesByName().map((forge) => forge.key), LOCAL_PROVIDER, 'mixed', 'none',
]

export default function DashboardPage() {
  const navigate = useNavigate()
  // The one list that shows a project going away (ADR-180); pickers elsewhere leave it out.
  const { data, isLoading, error } = useProjects({ includeDeleting: true })
  const activeCompany = useActiveCompany()
  const createProject = useCreateProject()
  const { can } = usePermissions()
  // ADR-041 phase 5.3: each create-source button is gated on its own grant.
  const canCreateDisk = can('project_create', 'disk', 'create')
  const canCreateForge = can('project_create', 'forge', 'create')
  const [createOpen, setCreateOpen] = useState(false)
  const [forgeOpen, setForgeOpen] = useState(false)
  const [newTaskOpen, setNewTaskOpen] = useState(false)
  const [searchQuery, setSearchQuery] = useState('')
  const [sortMode, setSortMode] = useState<SortMode>('name')

  // T1.7.c: map the forge selection onto CreateProjectRequest, POST it, and
  // navigate to the project detail page on success. ``repository_url``
  // mirrors ``canonical_url`` so existing cards/readers keep displaying the
  // remote URL without needing to branch on provider.  The selected branch
  // becomes ``default_branch`` — the user may pick a non-default ref, and
  // later analysis polls should honour their choice (T1.8).
  const handleForgeSelect = async (s: ForgeProjectSelection) => {
    try {
      const project = await createProject.mutateAsync({
        name: s.full_name,
        repository_url: s.canonical_url,
        canonical_url: s.canonical_url,
        provider: s.provider,
        provider_project_id: s.provider_repo_id,
        default_branch: s.selected_branch,
      })
      setForgeOpen(false)
      toast.success(`Created ${s.provider} project "${s.full_name}"`)
      navigate(`/projects/${project.id}`)
    } catch (err) {
      // The server's own words: a repository already connected elsewhere
      // comes back as a 409 naming the project that holds it. `err.message`
      // would flatten that into "Request failed with status code 409".
      toast.error('Could not create project', {
        description: extractApiError(err, 'Unknown error'),
      })
    }
  }

  const filteredProjects = useMemo(() => {
    const allProjects = data?.projects ?? []
    let result = allProjects

    // Search filter
    if (searchQuery.trim()) {
      const q = searchQuery.toLowerCase()
      result = result.filter(
        (p) =>
          p.name.toLowerCase().includes(q) ||
          p.languages?.some((l) => l.toLowerCase().includes(q)) ||
          p.description?.toLowerCase().includes(q),
      )
    }

    // Sort. Provider-sort is implemented as a primary bucket order
    // (github → gitlab → local) with name as secondary so each group stays
    // alphabetised; the render layer then slices by bucket to show
    // section headings.
    return [...result].sort((a, b) => {
      if (sortMode === 'provider') {
        const ap = providerBucket(a)
        const bp = providerBucket(b)
        if (ap !== bp) {
          return (
            PROVIDER_GROUP_ORDER.indexOf(ap) - PROVIDER_GROUP_ORDER.indexOf(bp)
          )
        }
      }
      return a.name.localeCompare(b.name)
    })
  }, [data?.projects, searchQuery, sortMode])

  // Re-shape the sorted list into (provider → projects) pairs for the
  // grouped render. Keep empty buckets out so the UI doesn't show headings
  // for providers with zero matching projects after search filtering.
  const projectGroups = useMemo(() => {
    if (sortMode !== 'provider') return null
    const buckets = new Map<ProviderBucket, Project[]>()
    for (const p of filteredProjects) {
      const key = providerBucket(p)
      const existing = buckets.get(key) ?? []
      existing.push(p)
      buckets.set(key, existing)
    }
    return PROVIDER_GROUP_ORDER
      .filter((k) => (buckets.get(k)?.length ?? 0) > 0)
      .map((k) => ({ provider: k, projects: buckets.get(k) ?? [] }))
  }, [filteredProjects, sortMode])

  return (
    <div className="space-y-6 p-6">
      {/* Product-transition CTA → new Workspace (T13.3). Dismissible. */}
      <WorkspaceCtaBanner />

      {/* Header — on a phone the actions wrap under the title instead of running off the screen */}
      <div className="flex flex-wrap items-end justify-between gap-x-4 gap-y-3">
        <div className="min-w-0">
          <h1 className="text-2xl font-bold tracking-tight">Dashboard</h1>
          <p className="text-muted-foreground">Overview of your analyzed projects</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {canCreateForge && (
            <Button variant="outline" onClick={() => setForgeOpen(true)}>
              <GitFork className="mr-2 h-4 w-4" />
              From Forge
            </Button>
          )}
          {canCreateDisk && (
            <Button variant="outline" onClick={() => setCreateOpen(true)}>
              <FolderPlus className="mr-2 h-4 w-4" />
              New Project
            </Button>
          )}
          <NewTaskDashboardButton onClick={() => setNewTaskOpen(true)} />
        </div>
      </div>

      {/* Stats */}
      <StatsRow totalProjects={data?.total ?? 0} />

      {/* Search and filters */}
      {(data?.projects.length ?? 0) > 0 && (
        <div className="flex items-center gap-3">
          <SearchInput
            placeholder="Search projects..."
            value={searchQuery}
            onValueChange={setSearchQuery}
            className="min-w-0 flex-1 max-w-sm"
          />
          <Button
            variant="outline"
            size="sm"
            onClick={() => setSortMode(nextSortMode(sortMode))}
          >
            <ArrowUpDown className="mr-1.5 h-3.5 w-3.5" />
            {SORT_MODE_LABEL[sortMode]}
          </Button>
        </div>
      )}

      {/* Projects grid */}
      {isLoading ? (
        <div className="flex justify-center py-12">
          <LoadingSpinner size={32} />
        </div>
      ) : error ? (
        <div className="rounded-lg border border-destructive/50 bg-destructive/10 p-6 text-center">
          <p className="text-sm text-destructive">
            Failed to load projects: {extractApiError(error, 'Unknown error')}
          </p>
        </div>
      ) : data?.projects.length === 0 ? (
        <div className="flex flex-col items-center justify-center gap-4 rounded-lg border border-dashed px-6 py-16">
          <FolderKanban className="h-12 w-12 text-muted-foreground" />
          <div className="text-center">
            {/* Projects are tenant-bound, so "none" is only true of the company
                you are currently in — say which one when there are others. */}
            <h3 className="text-lg font-semibold">
              {activeCompany.canSwitch
                ? `No projects in ${activeCompany.name}`
                : 'No projects yet'}
            </h3>
            <p className="text-sm text-muted-foreground">Create your first project to get started</p>
          </div>
          <Button onClick={() => setCreateOpen(true)}>
            <FolderPlus className="mr-2 h-4 w-4" />
            Create Project
          </Button>
          <CompanyScopeNote what="projects" />
        </div>
      ) : filteredProjects.length === 0 ? (
        <div className="flex flex-col items-center justify-center gap-2 py-12 text-center">
          <SearchIcon className="h-8 w-8 text-muted-foreground" />
          <p className="text-sm text-muted-foreground">No projects match your search</p>
        </div>
      ) : projectGroups ? (
        <div className="space-y-6">
          {projectGroups.map(({ provider, projects }) => (
            <section key={provider} className="space-y-3">
              <header className="flex items-baseline gap-2">
                <h2 className="text-sm font-semibold uppercase tracking-wide text-muted-foreground">
                  {PROVIDER_GROUP_LABEL[provider]}
                </h2>
                <span className="text-xs text-muted-foreground">
                  {projects.length}
                </span>
              </header>
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {projects.map((project) => (
                  <ProjectCard key={project.id} project={project} />
                ))}
              </div>
            </section>
          ))}
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {filteredProjects.map((project) => (
            <ProjectCard key={project.id} project={project} />
          ))}
        </div>
      )}

      {/* Dialogs */}
      <CreateProjectDialog open={createOpen} onOpenChange={setCreateOpen} />
      <NewProjectFromForgeDialog
        open={forgeOpen}
        onOpenChange={setForgeOpen}
        onSelect={handleForgeSelect}
      />
      <NewTaskDialog open={newTaskOpen} onOpenChange={setNewTaskOpen} />
    </div>
  )
}

function nextSortMode(mode: SortMode): SortMode {
  const idx = SORT_MODE_CYCLE.indexOf(mode)
  return SORT_MODE_CYCLE[(idx + 1) % SORT_MODE_CYCLE.length]
}

// Bucket a project by its repository composition (ADR-046, M6.5): a single
// provider across all repos names the group; several providers → Mixed;
// no repositories → No code. Responses from an older gateway (no
// ``repositories`` field) fall back to the legacy project-level provider,
// defaulting to Local so nothing is dropped silently.
function providerBucket(project: Project): ProviderBucket {
  const repos = project.repositories
  if (repos !== undefined) {
    if (repos.length === 0) return 'none'
    const providers = new Set(repos.map((r) => r.provider || 'local'))
    if (providers.size > 1) return 'mixed'
    const only = [...providers][0]
    return isForge(only) ? only : LOCAL_PROVIDER
  }
  const provider = project.provider
  return isForge(provider) ? provider : LOCAL_PROVIDER
}
