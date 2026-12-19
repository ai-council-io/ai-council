import { useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { useForgeConnections } from '@/features/settings/forges/api/use-forges'
import type { ForgeRepo, Project, ProjectRepository } from '@/types/api'
import {
  Check,
  FolderGit2,
  GitBranch,
  Pencil,
  Plus,
  Trash2,
  X,
} from 'lucide-react'
import {
  useAddRepository,
  useRemoveRepository,
  useUpdateRepository,
} from '../api/use-repositories'
import { DirectoryPicker } from './CreateProjectDialog'
import {
  ProviderPicker,
  RepoPicker,
  type ProviderChoice,
} from './forge-pickers'
import { choicesFromConnections } from '../lib/forge-choices'

// Repositories panel (ADR-046, M6.1): a project is a container of 0..N git
// repositories. List them with provider + branch, add via the forge picker
// or a local directory, edit the description inline, remove with a confirm.

export function ProjectRepositoriesSection({
  project,
  canManage,
}: {
  project: Project
  /** Owner-or-admin (mirrors the gateway gate). False → list stays, controls go. */
  canManage: boolean
}) {
  const repositories = project.repositories ?? []
  const [addOpen, setAddOpen] = useState(false)
  const [removeTarget, setRemoveTarget] = useState<ProjectRepository | null>(
    null,
  )
  const removeRepository = useRemoveRepository()

  return (
    <Card>
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="text-base flex items-center gap-2">
            <FolderGit2 className="h-4 w-4" />
            Repositories
            <span className="text-xs font-normal text-muted-foreground">
              {repositories.length === 0
                ? 'no code yet'
                : `${repositories.length} ${repositories.length === 1 ? 'repository' : 'repositories'}`}
            </span>
          </CardTitle>
          {canManage && (
            <Button size="sm" variant="outline" onClick={() => setAddOpen(true)}>
              <Plus className="mr-1.5 h-3.5 w-3.5" />
              Add repository
            </Button>
          )}
        </div>
      </CardHeader>
      <CardContent>
        {repositories.length === 0 ? (
          <div className="rounded-md border border-dashed px-4 py-6 text-center text-sm text-muted-foreground">
            This project has no repositories — knowledge, conventions and chat
            still work. Add a repository to analyze code.
          </div>
        ) : (
          <div className="space-y-2" data-testid="repository-list">
            {repositories.map((repo) => (
              <RepositoryRow
                key={repo.id}
                projectId={project.id}
                repo={repo}
                canManage={canManage}
                onRemove={() => setRemoveTarget(repo)}
              />
            ))}
          </div>
        )}
      </CardContent>

      <AddRepositoryDialog
        projectId={project.id}
        open={addOpen}
        onOpenChange={setAddOpen}
      />

      <Dialog
        open={removeTarget !== null}
        onOpenChange={(open) => !open && setRemoveTarget(null)}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Remove repository</DialogTitle>
            <DialogDescription>
              <strong>{removeTarget?.name}</strong> will be detached from this
              project and its indexed data removed on the next analysis. The
              git repository itself is not touched.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setRemoveTarget(null)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              disabled={removeRepository.isPending}
              onClick={() => {
                if (!removeTarget) return
                removeRepository.mutate(
                  { projectId: project.id, repositoryId: removeTarget.id },
                  { onSuccess: () => setRemoveTarget(null) },
                )
              }}
            >
              {removeRepository.isPending ? 'Removing…' : 'Remove repository'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Card>
  )
}

function RepositoryRow({
  projectId,
  repo,
  canManage,
  onRemove,
}: {
  projectId: string
  repo: ProjectRepository
  canManage: boolean
  onRemove: () => void
}) {
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(repo.description)
  const updateRepository = useUpdateRepository()

  const save = () => {
    updateRepository.mutate(
      { projectId, repositoryId: repo.id, description: draft.trim() },
      { onSuccess: () => setEditing(false) },
    )
  }

  return (
    <div className="rounded-md border px-3 py-2.5" data-testid="repository-row">
      <div className="flex items-center justify-between gap-3">
        <div className="flex min-w-0 flex-wrap items-center gap-x-2.5 gap-y-1">
          <span className="min-w-0 wrap-anywhere font-mono text-sm font-medium">{repo.name}</span>
          <Badge variant="secondary" className="text-[10px] uppercase">
            {repo.provider}
          </Badge>
          {(repo.current_branch || repo.default_branch) && (
            <span className="flex min-w-0 items-center gap-1 wrap-anywhere text-xs text-muted-foreground">
              <GitBranch className="h-3 w-3 shrink-0" />
              {repo.current_branch || repo.default_branch}
            </span>
          )}
        </div>
        {canManage && (
          <div className="flex shrink-0 items-center gap-1">
            <Button
              variant="ghost"
              size="sm"
              className="h-7 w-7 p-0"
              aria-label={`Edit ${repo.name} description`}
              onClick={() => {
                setDraft(repo.description)
                setEditing(true)
              }}
            >
              <Pencil className="h-3.5 w-3.5" />
            </Button>
            <Button
              variant="ghost"
              size="sm"
              className="h-7 w-7 p-0 text-destructive hover:text-destructive"
              aria-label={`Remove ${repo.name}`}
              onClick={onRemove}
            >
              <Trash2 className="h-3.5 w-3.5" />
            </Button>
          </div>
        )}
      </div>
      <div className="mt-1 pl-0.5">
        {editing ? (
          <div className="flex items-center gap-1.5">
            <Input
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              placeholder="What lives in this repository?"
              className="h-7 text-xs"
              autoFocus
              onKeyDown={(e) => {
                if (e.key === 'Enter') save()
                if (e.key === 'Escape') setEditing(false)
              }}
            />
            <Button
              variant="ghost"
              size="sm"
              className="h-7 w-7 p-0"
              aria-label="Save description"
              disabled={updateRepository.isPending}
              onClick={save}
            >
              <Check className="h-3.5 w-3.5" />
            </Button>
            <Button
              variant="ghost"
              size="sm"
              className="h-7 w-7 p-0"
              aria-label="Cancel edit"
              onClick={() => setEditing(false)}
            >
              <X className="h-3.5 w-3.5" />
            </Button>
          </div>
        ) : (
          <p className="truncate text-xs text-muted-foreground">
            {repo.description ||
              (repo.provider === 'local'
                ? repo.local_path
                : repo.canonical_url)}
          </p>
        )}
      </div>
      <PollBackoffNotice repo={repo} />
    </div>
  )
}

/** Why this repository stopped being polled, where somebody can act on it.
 *
 *  Rendered only when the forge is actually refusing: a healthy repository has
 *  nothing to say here, and a permanent line would train the reader to skip the
 *  place the warning appears. `poll_next_at` is what makes the notice
 *  actionable rather than alarming — "we will try again" is the difference
 *  between a backoff and an outage.
 */
function PollBackoffNotice({ repo }: { repo: ProjectRepository }) {
  const failures = repo.poll_consecutive_failures ?? 0
  if (failures === 0 || !repo.poll_last_error) return null

  const retryAt = repo.poll_next_at ? new Date(repo.poll_next_at) : null
  return (
    <p
      className="mt-2 text-xs leading-relaxed text-amber-600 dark:text-amber-500"
      data-testid="repository-poll-backoff"
    >
      The forge refused the last {failures} commit{' '}
      {failures === 1 ? 'poll' : 'polls'}:{' '}
      <span className="font-mono break-all">{repo.poll_last_error}</span>
      {retryAt && !Number.isNaN(retryAt.getTime()) && (
        <> — next attempt {retryAt.toLocaleString()}.</>
      )}{' '}
      Pushes to this repository are not triggering analysis until it answers
      again.
    </p>
  )
}

function AddRepositoryDialog({
  projectId,
  open,
  onOpenChange,
}: {
  projectId: string
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const [tab, setTab] = useState<'forge' | 'local'>('forge')
  const [providerChoice, setProviderChoice] = useState<ProviderChoice | null>(
    null,
  )
  const [forgeRepo, setForgeRepo] = useState<ForgeRepo | null>(null)
  const [localPath, setLocalPath] = useState('')
  const [localName, setLocalName] = useState('')
  const [description, setDescription] = useState('')
  const addRepository = useAddRepository()
  const { data: connectionsData } = useForgeConnections()

  const choices = choicesFromConnections(connectionsData?.connections ?? [])

  const reset = () => {
    setProviderChoice(null)
    setForgeRepo(null)
    setLocalPath('')
    setLocalName('')
    setDescription('')
  }

  const canSubmit = tab === 'forge' ? forgeRepo !== null : localPath.trim() !== ''

  const submit = () => {
    const base = { projectId, description: description.trim() }
    const input =
      tab === 'forge' && forgeRepo && providerChoice
        ? {
            ...base,
            provider: providerChoice.provider,
            canonical_url: forgeRepo.canonical_url,
            provider_repo_id: forgeRepo.provider_repo_id,
            default_branch: forgeRepo.default_branch,
          }
        : { ...base, provider: 'local' as const, local_path: localPath }
    addRepository.mutate(input, {
      onSuccess: () => {
        reset()
        onOpenChange(false)
      },
    })
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        if (!o) reset()
        onOpenChange(o)
      }}
    >
      <DialogContent className="sm:max-w-lg" restoreOpenerFocus>
        <DialogHeader>
          <DialogTitle>Add repository</DialogTitle>
          <DialogDescription>
            The repository becomes a subdirectory of the project — analysis,
            chat and tasks see all repositories together.
          </DialogDescription>
        </DialogHeader>

        <Tabs
          value={tab}
          onValueChange={(v) => setTab(v as 'forge' | 'local')}
          className="min-w-0"
        >
          <TabsList className="grid w-full grid-cols-2">
            <TabsTrigger value="forge">From forge</TabsTrigger>
            <TabsTrigger value="local">Local directory</TabsTrigger>
          </TabsList>
          <TabsContent value="forge" className="space-y-3">
            {choices.length === 0 ? (
              <p className="py-4 text-center text-sm text-muted-foreground">
                No forge connections yet — add one in Settings → Git Forges.
              </p>
            ) : !providerChoice ? (
              <ProviderPicker
                choices={choices}
                selected={providerChoice}
                onSelect={setProviderChoice}
              />
            ) : (
              <>
                <button
                  type="button"
                  className="text-xs text-muted-foreground underline underline-offset-2"
                  onClick={() => {
                    setProviderChoice(null)
                    setForgeRepo(null)
                  }}
                >
                  ← {providerChoice.label}
                </button>
                <RepoPicker
                  provider={providerChoice.provider}
                  installationId={providerChoice.installation_id}
                  selected={forgeRepo}
                  onSelect={setForgeRepo}
                />
              </>
            )}
          </TabsContent>
          <TabsContent value="local" className="space-y-3">
            <DirectoryPicker
              selected={localPath}
              onSelect={(path, name) => {
                setLocalPath(path)
                setLocalName(name)
              }}
            />
            {localPath && (
              <p className="wrap-anywhere text-xs text-muted-foreground">
                Selected: <span className="font-mono">{localPath}</span>
              </p>
            )}
          </TabsContent>
        </Tabs>

        <Input
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          placeholder="Description (optional) — what lives here"
          className="text-sm"
        />

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            className="h-auto min-h-9 whitespace-normal wrap-anywhere"
            disabled={!canSubmit || addRepository.isPending}
            onClick={submit}
          >
            {addRepository.isPending
              ? 'Adding…'
              : `Add ${tab === 'forge' ? (forgeRepo?.full_name ?? 'repository') : localName || 'repository'}`}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
