import { useMemo, useState } from 'react'
import { Link as RouterLink } from 'react-router'
import { toast } from 'sonner'
import { AlertTriangle, FolderGit2, Handshake, Loader2, Plus, Trash2 } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { SearchInput } from '@/components/common/SearchInput'
import { useProjects } from '@/features/dashboard/api/use-projects'
import { describeRepositories } from '@/lib/project-summary'
import { cn } from '@/lib/utils'
import type { FriendlyProject, Project } from '@/types/api'

import {
  useAddFriendlyProject,
  useFriendlyProjects,
  useRemoveFriendlyProject,
} from '../api/use-friendly-projects'

// Friendly projects panel: a symmetric link that lets this project's AI Chat
// read another project's code and knowledge base. The backend writes one
// canonical row, so befriending B from A also lists A on B's page.

interface MaybeAxiosError {
  response?: { data?: { detail?: unknown } | string; status?: number }
  message?: string
}

function serverDetail(err: unknown): string | null {
  const data = (err as MaybeAxiosError)?.response?.data
  // Only a string `detail` is showable. FastAPI answers a validation error with a
  // *list* of error objects, and `String(...)` would render it as "[object Object]".
  if (data && typeof data === 'object' && typeof data.detail === 'string' && data.detail) {
    return data.detail
  }
  if (typeof data === 'string' && data) return data
  return null
}

function friendshipError(err: unknown): string {
  const e = err as MaybeAxiosError
  const status = e?.response?.status
  // 403 is the one case the gateway states less precisely than the UI can:
  // its detail names "the project owner" without saying that BOTH projects
  // are gated, which is the part the user needs to act on.
  if (status === 403) {
    return 'You must own both projects (or be an admin) to change this.'
  }
  const detail = serverDetail(err)
  if (detail) return detail
  switch (status) {
    case 400:
      return 'Pick a different project in the same company.'
    case 404:
      return 'That project no longer exists, or you cannot see it.'
    case 409:
      return 'These projects are already friends.'
    case 503:
      return 'Project service unavailable. Retry in a moment.'
    default:
      return e?.message ?? 'Could not update friendly projects.'
  }
}

export function ProjectFriendsSection({
  projectId,
  canManage,
}: {
  projectId: string
  /** Owner-or-admin on BOTH projects is what the server requires to link them;
   *  this is the near side. False → the list stays readable, the controls go. */
  canManage: boolean
}) {
  const { data, isLoading, isError } = useFriendlyProjects(projectId)
  const friends = useMemo(() => data?.friends ?? [], [data])
  const [addOpen, setAddOpen] = useState(false)
  const [removeTarget, setRemoveTarget] = useState<FriendlyProject | null>(null)
  const removeFriend = useRemoveFriendlyProject(projectId)

  // `/projects/{id}/friends` serves a bare {id, name} on purpose (see the
  // FriendlyProject doc comment). The rest of each friend's identity comes from
  // the project list, which the Add dialog already fetches — same query key, so
  // this shares its cache rather than issuing a second request.
  const { data: projectList } = useProjects()
  const projectsById = useMemo(() => {
    const map = new Map<string, Project>()
    for (const p of projectList?.projects ?? []) map.set(p.id, p)
    return map
  }, [projectList])

  const confirmRemove = () => {
    if (!removeTarget) return
    removeFriend.mutate(removeTarget.id, {
      onSuccess: () => {
        toast.success(`${removeTarget.name} is no longer a friendly project`)
        setRemoveTarget(null)
      },
      onError: (err) => toast.error(friendshipError(err)),
    })
  }

  return (
    <Card>
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="text-base flex items-center gap-2">
            <Handshake className="h-4 w-4" />
            Friendly projects
            <span className="text-xs font-normal text-muted-foreground">
              {friends.length === 0
                ? 'none yet'
                : `${friends.length} ${friends.length === 1 ? 'project' : 'projects'}`}
            </span>
          </CardTitle>
          {canManage && (
            <Button size="sm" variant="outline" onClick={() => setAddOpen(true)}>
              <Plus className="mr-1.5 h-3.5 w-3.5" />
              Add friendly project
            </Button>
          )}
        </div>
      </CardHeader>
      <CardContent>
        {isLoading && (
          <div className="flex items-center justify-center gap-2 py-6 text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            <span className="font-mono text-xs uppercase tracking-[0.18em]">
              loading
            </span>
          </div>
        )}

        {isError && (
          <div className="flex items-start gap-2 rounded-md border border-destructive/40 bg-destructive/5 p-3 text-sm">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
            <p>Could not load friendly projects. Reload to try again.</p>
          </div>
        )}

        {!isLoading && !isError && friends.length === 0 && (
          <div className="rounded-md border border-dashed px-4 py-6 text-center text-sm text-muted-foreground">
            Befriend a project and this project&rsquo;s AI Chat can read its code
            and knowledge base — anything the chat learns is still written back
            here, never to the friend.
          </div>
        )}

        {!isLoading && !isError && friends.length > 0 && (
          <div className="space-y-2" data-testid="friend-list">
            {friends.map((friend) => (
              <FriendRow
                key={friend.id}
                friend={friend}
                project={projectsById.get(friend.id)}
                canManage={canManage}
                onRemove={() => setRemoveTarget(friend)}
              />
            ))}
          </div>
        )}
      </CardContent>

      <AddFriendDialog
        projectId={projectId}
        friends={friends}
        open={addOpen}
        onOpenChange={setAddOpen}
      />

      <ConfirmDialog
        open={removeTarget !== null}
        onOpenChange={(open) => !open && setRemoveTarget(null)}
        title="Remove friendly project"
        description="This project's AI Chat will lose access to that project's code and knowledge base. Knowledge already written here stays. The link is symmetric, so it disappears from both projects."
        itemName={removeTarget?.name}
        itemHint="Friendly project"
        confirmLabel="Remove"
        onConfirm={confirmRemove}
        isPending={removeFriend.isPending}
      />
    </Card>
  )
}

/** Mirrors the Repositories row above it: identity on the left, code facts on
 *  the right, destructive action last. `project` is absent while the project
 *  list is still in flight — the row degrades to the name rather than blanking. */
function FriendRow({
  friend,
  project,
  canManage,
  onRemove,
}: {
  friend: FriendlyProject
  project: Project | undefined
  canManage: boolean
  onRemove: () => void
}) {
  const repoSummary = describeRepositories(project?.repositories)
  const languages = project?.languages ?? []

  return (
    <div
      className="flex items-center justify-between gap-3 rounded-md border px-3 py-2.5"
      data-testid="friend-row"
    >
      <div className="min-w-0 flex-1">
        <div className="flex items-baseline gap-2">
          <RouterLink
            to={`/projects/${friend.id}`}
            className="truncate font-mono text-sm font-medium underline-offset-4 hover:underline"
          >
            {friend.name}
          </RouterLink>
          {languages.length > 0 && (
            <span className="truncate font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70">
              {languages.join(' · ')}
            </span>
          )}
        </div>
        {project?.description && (
          <p className="mt-0.5 truncate text-xs text-muted-foreground">
            {project.description}
          </p>
        )}
      </div>

      {repoSummary && (
        <span className="hidden shrink-0 items-center gap-1.5 text-xs text-muted-foreground sm:flex">
          <FolderGit2 className="h-3 w-3 shrink-0" />
          {repoSummary}
        </span>
      )}

      {canManage && (
        <Button
          variant="ghost"
          size="sm"
          className="h-7 w-7 shrink-0 p-0 text-destructive hover:text-destructive"
          aria-label={`Remove ${friend.name}`}
          onClick={onRemove}
        >
          <Trash2 className="h-3.5 w-3.5" />
        </Button>
      )}
    </div>
  )
}

function AddFriendDialog({
  projectId,
  friends,
  open,
  onOpenChange,
}: {
  projectId: string
  friends: FriendlyProject[]
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const { data, isLoading, isError } = useProjects()
  const [selected, setSelected] = useState<FriendlyProject | null>(null)
  const [query, setQuery] = useState('')
  const [error, setError] = useState<string | null>(null)
  const addFriend = useAddFriendlyProject(projectId)

  // Candidates: every project the caller can see except this one and the
  // friends it already has. The gateway rejects a cross-company link with a
  // 400 whose detail we surface verbatim — the project list carries no
  // company_id, so the UI cannot pre-filter on it.
  const candidates = useMemo(() => {
    const taken = new Set([projectId, ...friends.map((f) => f.id)])
    return (data?.projects ?? [])
      .filter((p) => !taken.has(p.id))
      .map((p) => ({ id: p.id, name: p.name }))
  }, [data, friends, projectId])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return candidates
    return candidates.filter((p) => p.name.toLowerCase().includes(q))
  }, [candidates, query])

  const reset = () => {
    setSelected(null)
    setQuery('')
    setError(null)
  }

  const submit = () => {
    if (!selected) return
    setError(null)
    addFriend.mutate(selected.id, {
      onSuccess: () => {
        toast.success(`${selected.name} is now a friendly project`)
        reset()
        onOpenChange(false)
      },
      onError: (err) => setError(friendshipError(err)),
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
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Add friendly project</DialogTitle>
          <DialogDescription>
            This project&rsquo;s AI Chat gains read access to the friend&rsquo;s
            code and knowledge base. The link is symmetric — the friend sees
            this project too. You must own both projects.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3">
          <SearchInput
            value={query}
            onValueChange={setQuery}
            placeholder="Search projects…"
            inputClassName="font-mono text-sm"
            autoFocus
          />

          {isLoading && (
            <div className="flex items-center justify-center gap-2 py-8 text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" />
              <span className="font-mono text-xs uppercase tracking-[0.18em]">
                fetching
              </span>
            </div>
          )}

          {isError && (
            <div className="flex items-start gap-2 rounded-sm border border-destructive/40 bg-destructive/5 p-3 text-sm">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
              <p>Could not load your projects. Reload to try again.</p>
            </div>
          )}

          {!isLoading && !isError && filtered.length === 0 && (
            <p className="py-6 text-center font-mono text-xs uppercase tracking-[0.18em] text-muted-foreground/60">
              {candidates.length === 0
                ? 'every project you can see is already a friend'
                : 'no projects match the filter'}
            </p>
          )}

          {filtered.length > 0 && (
            <div className="max-h-72 overflow-y-auto rounded-sm border border-border/60">
              <ul className="divide-y divide-border/50">
                {filtered.map((project) => (
                  <li key={project.id}>
                    <button
                      type="button"
                      onClick={() => {
                        setSelected(project)
                        setError(null)
                      }}
                      className={cn(
                        'flex w-full items-center px-3 py-2 text-left transition-colors',
                        selected?.id === project.id
                          ? 'bg-muted/60'
                          : 'hover:bg-muted/30',
                      )}
                    >
                      <code className="truncate font-mono text-sm text-foreground">
                        {project.name}
                      </code>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {error && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-sm border border-destructive/40 bg-destructive/5 p-3 text-sm"
            >
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
              <p>{error}</p>
            </div>
          )}
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button disabled={!selected || addFriend.isPending} onClick={submit}>
            {addFriend.isPending
              ? 'Adding…'
              : `Add ${selected?.name ?? 'friendly project'}`}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
