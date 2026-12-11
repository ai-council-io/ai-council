import { toast } from 'sonner'
import { Lock, Plus, X } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import {
  useAssignUserRole,
  useRemoveUserRole,
  type CompanyMember,
} from '@/features/companies/api/use-company-members'
import type { RoleView } from '@/features/admin/roles/api/use-roles'
import { extractApiError } from '@/lib/api-errors'

/**
 * Inline role editor for a member row: assigned roles as removable chips, plus a
 * `+` menu of the company's remaining roles. Every click assigns/removes on the
 * spot and refreshes the row — no navigation to a per-role page. Without
 * `editable` (a `User Management · View` reader, ADR-120) the chips are just names.
 */
export function UserRoleChips({
  companyId,
  member,
  roles,
  editable,
}: Readonly<{
  companyId: string
  member: CompanyMember
  roles: RoleView[]
  editable: boolean
}>) {
  const assign = useAssignUserRole(companyId)
  const remove = useRemoveUserRole(companyId)

  const assignedIds = new Set(member.roles.map((r) => r.id))
  const available = roles.filter((r) => !assignedIds.has(r.id))
  const busy = assign.isPending || remove.isPending

  const onRemove = (roleId: string) =>
    remove.mutate(
      { userId: member.user_id, roleId },
      { onError: (err) => toast.error(extractApiError(err, 'Failed to remove role')) },
    )

  const onAdd = (roleId: string) =>
    assign.mutate(
      { userId: member.user_id, roleId },
      { onError: (err) => toast.error(extractApiError(err, 'Failed to assign role')) },
    )

  // A Company Manager always has full access to every project in the company —
  // it rides on the Manager flag and can't be unassigned like a role (ADR-041
  // phase 6.2). Surface it as a locked chip so it's clear the access is there.
  if (member.is_company_manager) {
    return (
      <div className="flex flex-wrap items-center gap-1">
        <Badge variant="default" className="gap-1" title="Managers have full access to all projects — remove the Manager flag to change this">
          <Lock className="h-3 w-3" />
          Full access
        </Badge>
      </div>
    )
  }

  return (
    <div className="flex flex-wrap items-center gap-1">
      {member.roles.map((r) => (
        <Badge key={r.id} variant="secondary" className={editable ? 'gap-1 pr-1' : undefined}>
          {r.name}
          {editable && (
            <button
              type="button"
              onClick={() => onRemove(r.id)}
              disabled={busy}
              className="rounded-sm opacity-60 hover:opacity-100"
              title={`Remove ${r.name}`}
            >
              <X className="h-3 w-3" />
            </button>
          )}
        </Badge>
      ))}
      {member.roles.length === 0 && (
        <span className="text-xs text-muted-foreground">No roles</span>
      )}
      {editable && available.length > 0 && (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button
              type="button"
              disabled={busy}
              title="Add role"
              className="inline-flex h-5 w-5 items-center justify-center rounded border border-dashed text-muted-foreground hover:bg-muted"
            >
              <Plus className="h-3 w-3" />
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            {available.map((r) => (
              <DropdownMenuItem key={r.id} onClick={() => onAdd(r.id)}>
                {r.name}
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
      )}
    </div>
  )
}
