import { useMemo, useState } from 'react'
import { Link } from 'react-router'
import { toast } from 'sonner'
import { FolderGit2, SlidersHorizontal, UserCog, UserX } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { cn } from '@/lib/utils'
import { useCompanyProjects } from '../api/use-company-projects'
import { useReassignProjectOwner } from '../api/use-reassign-project-owner'
import type { CompanyAdministration } from '../lib/use-company-administration'
import { usePermissions } from '@/features/auth/hooks/use-permissions'
import { MoveProjectDialog } from './MoveProjectDialog'
import { useCompanyMembers, type CompanyMember } from '@/features/companies/api/use-company-members'
import { useRoles, type RoleView } from '@/features/admin/roles/api/use-roles'
import { useRoleEditing } from '@/app/extension'
import { extractApiError } from '@/lib/api-errors'

/** A member's display label — email, falling back to name, then the raw id. */
function memberLabel(m: CompanyMember): string {
  return m.email || m.name || m.user_id
}

/**
 * Reassign a project's owner. Owner-driven background sweeps (analysis +
 * commit-poll under the owner's forge credentials) stall when a project goes
 * ownerless; this hands it to an active member. Only active members are
 * offered — state-service rejects an inactive owner.
 */
function ReassignOwnerDialog({
  companyId,
  projectId,
  projectName,
  currentOwnerId,
  members,
}: {
  companyId: string
  projectId: string
  projectName: string
  currentOwnerId: string
  members: CompanyMember[]
}) {
  const reassign = useReassignProjectOwner(companyId)
  const [open, setOpen] = useState(false)
  const [selected, setSelected] = useState('')

  const candidates = members.filter((m) => m.status === 'active')
  const canSubmit = selected.length > 0 && selected !== currentOwnerId && !reassign.isPending

  const submit = () => {
    reassign.mutate(
      { projectId, newOwnerId: selected },
      {
        onSuccess: () => {
          toast.success(`Owner of "${projectName}" reassigned`)
          setOpen(false)
          setSelected('')
        },
        onError: (err) => toast.error(extractApiError(err, 'Failed to reassign owner')),
      },
    )
  }

  const ownerless = !currentOwnerId
  return (
    <Dialog open={open} onOpenChange={(v) => { setOpen(v); if (!v) setSelected('') }}>
      <Button
        variant={ownerless ? 'default' : 'ghost'}
        size="sm"
        className="h-7 gap-1.5 text-xs"
        onClick={() => setOpen(true)}
        title="Reassign this project's owner"
      >
        <UserCog className="h-3.5 w-3.5" />
        {ownerless ? 'Assign owner' : 'Reassign'}
      </Button>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>Reassign owner of {projectName}</DialogTitle>
          <DialogDescription>
            The owner runs this project's background analysis and commit
            polling under their forge credentials. Pick an active member to
            take it over.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-1.5 py-1">
          <Label htmlFor="new-owner">New owner</Label>
          <select
            id="new-owner"
            value={selected}
            onChange={(e) => setSelected(e.target.value)}
            className="flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
          >
            <option value="" disabled>
              Select a member…
            </option>
            {candidates.map((m) => (
              <option key={m.user_id} value={m.user_id}>
                {memberLabel(m)}
                {m.user_id === currentOwnerId ? ' (current owner)' : ''}
              </option>
            ))}
          </select>
          {candidates.length === 0 && (
            <p className="text-xs text-muted-foreground">
              No active members to assign — add one to this company first.
            </p>
          )}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => setOpen(false)}>Cancel</Button>
          <Button onClick={submit} disabled={!canSubmit}>
            {reassign.isPending ? 'Reassigning…' : 'Reassign owner'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

/** Suffix shown when a project role's name already carries the "Project / " prefix. */
function roleSuffix(roleName: string, projectName: string): string {
  const prefix = `${projectName} / `
  return roleName.startsWith(prefix) ? roleName.slice(prefix.length) : roleName
}

function ProjectsHeading({ offersProjectRoles }: Readonly<{ offersProjectRoles: boolean }>) {
  return (
    <div className="flex items-center gap-2">
      <FolderGit2 className="h-4 w-4 text-muted-foreground" />
      <span className="text-sm font-medium">Projects</span>
      {offersProjectRoles && (
        <span className="text-xs text-muted-foreground">
          — attach members by giving them a project role
        </span>
      )}
    </div>
  )
}

/**
 * The projects of one (expanded) company, sitting under the users table. Each
 * project lists the roles tied to it (ADR-041 phase 6.2): a member sees a project
 * through a role tied to it or a company-wide role (Viewer, Developer, Full
 * Access); clicking a role opens its permission matrix (scoped to the project).
 *
 * Each control exists only for whoever the gateway lets use it (ADR-120): a move
 * needs a manager (of both companies — the dialog offers only those it can
 * target), and reassigning the owner is a platform admin's
 * (`POST /projects/{id}/owner`, `require_admin`). Creating a role for a project
 * is the extension's (`UiExtension.roleEditing`), offered with `canEdit`.
 */
export function CompanyProjectsTable({
  companyId,
  access,
}: Readonly<{ companyId: string; access: CompanyAdministration }>) {
  const { isPlatformAdmin } = usePermissions()
  const editing = useRoleEditing(access.canEdit)
  const { data: projData, isLoading } = useCompanyProjects(companyId)
  const { data: rolesData } = useRoles(companyId)
  const { data: membersData } = useCompanyMembers(companyId)

  const projects = projData?.projects ?? []
  const members = useMemo(() => membersData?.members ?? [], [membersData])
  const memberById = useMemo(() => {
    const map = new Map<string, CompanyMember>()
    for (const m of members) map.set(m.user_id, m)
    return map
  }, [members])
  const rolesByProject = useMemo(() => {
    const map = new Map<string, RoleView[]>()
    for (const r of rolesData?.roles ?? []) {
      if (!r.project_id) continue
      const list = map.get(r.project_id) ?? []
      list.push(r)
      map.set(r.project_id, list)
    }
    return map
  }, [rolesData])

  return (
    <div className="mt-6 space-y-3">
      <ProjectsHeading offersProjectRoles={editing !== undefined} />

      {isLoading ? (
        <div className="flex h-20 items-center justify-center">
          <LoadingSpinner />
        </div>
      ) : projects.length === 0 ? (
        <p className="py-6 text-center text-sm text-muted-foreground">
          No projects in this company yet.
        </p>
      ) : (
        // `relative`: the box must clip its sr-only headers too (see CompanyUsersTable).
        <div className="relative overflow-x-auto rounded-md border">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b bg-muted/40 text-left">
                <th className="px-3 py-2 font-medium text-muted-foreground">Project</th>
                <th className="px-3 py-2 font-medium text-muted-foreground">Owner</th>
                <th className="px-3 py-2 font-medium text-muted-foreground">Roles</th>
                <th className="px-3 py-2 text-right font-medium text-muted-foreground sr-only">
                  Actions
                </th>
              </tr>
            </thead>
            <tbody>
              {projects.map((p) => {
                const roles = rolesByProject.get(p.id) ?? []
                const owner = p.owner_id ? memberById.get(p.owner_id) : undefined
                const ownerless = !p.owner_id
                return (
                  <tr
                    key={p.id}
                    className={cn(
                      'border-b last:border-0 align-top',
                      ownerless && 'bg-amber-500/5',
                    )}
                    data-testid={`project-row-${p.id}`}
                  >
                    <td className="px-3 py-2.5 font-medium">{p.name}</td>
                    <td className="px-3 py-2.5">
                      {ownerless ? (
                        <Badge variant="outline" className="gap-1 border-amber-500/40 text-amber-600">
                          <UserX className="h-3 w-3" />
                          Needs owner
                        </Badge>
                      ) : (
                        <span className="text-muted-foreground">
                          {owner ? memberLabel(owner) : p.owner_id}
                        </span>
                      )}
                    </td>
                    <td className="px-3 py-2.5">
                      <div className="flex flex-wrap items-center gap-1">
                        {roles.length === 0 && (
                          <span className="text-xs text-muted-foreground">
                            No project roles — seen through company-wide roles
                          </span>
                        )}
                        {roles.map((r) => (
                          <Link
                            key={r.id}
                            to={`/admin/roles/${r.id}?company_id=${companyId}`}
                            title="Open this role's permissions"
                          >
                            <Badge
                              variant="secondary"
                              className="gap-1 hover:bg-muted"
                            >
                              <SlidersHorizontal className="h-3 w-3" />
                              {roleSuffix(r.name, p.name)}
                            </Badge>
                          </Link>
                        ))}
                      </div>
                    </td>
                    <td className="px-3 py-2.5">
                      <div className="flex justify-end gap-1">
                        {isPlatformAdmin && (
                          <ReassignOwnerDialog
                            companyId={companyId}
                            projectId={p.id}
                            projectName={p.name}
                            currentOwnerId={p.owner_id}
                            members={members}
                          />
                        )}
                        {access.isManager && (
                          <MoveProjectDialog
                            sourceCompanyId={companyId}
                            projectId={p.id}
                            projectName={p.name}
                            currentOwnerId={p.owner_id}
                            currentOwnerLabel={owner ? memberLabel(owner) : p.owner_id}
                          />
                        )}
                        {editing && (
                          <editing.CreateProjectRole
                            companyId={companyId}
                            projectId={p.id}
                            projectName={p.name}
                            existing={rolesData?.roles ?? []}
                          />
                        )}
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
