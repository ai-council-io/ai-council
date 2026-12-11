import { useMemo, useState } from 'react'
import { Link } from 'react-router'
import { toast } from 'sonner'
import { Pause, Play, ShieldCheck, UserMinus } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import {
  useCompanyMembers,
  useRemoveMember,
  useUpdateMember,
  type CompanyMember,
} from '@/features/companies/api/use-company-members'
import { useCompanyProjects } from '../api/use-company-projects'
import { useRoles } from '@/features/admin/roles/api/use-roles'
import { extractApiError } from '@/lib/api-errors'
import type { CompanyAdministration } from '../lib/use-company-administration'
import { AddUserDialog } from './AddUserDialog'
import { UserRoleChips } from './UserRoleChips'

/**
 * Warn that deactivating/removing a user orphans the projects they own: an
 * ownerless project stops running background analysis and commit polling until
 * reassigned (M6). Points at the projects table below, where the "Needs owner"
 * rows are — and says who reassigns them, since only a platform admin can
 * (`require_admin` on `POST /projects/{id}/owner`). No-op when they own none.
 */
function warnIfOwnsProjects(ownedCount: number): void {
  if (ownedCount <= 0) return
  const noun = ownedCount === 1 ? 'project' : 'projects'
  toast.warning(
    `${ownedCount} ${noun} still owned by this user need a new owner. ` +
      'A platform admin reassigns them in the projects list below.',
  )
}

function ManagerBadge({ manager, interactive }: Readonly<{ manager: boolean; interactive: boolean }>) {
  return manager ? (
    <Badge variant="default" className="gap-1 text-xs">
      <ShieldCheck className="h-3 w-3" />
      Manager
    </Badge>
  ) : (
    <Badge variant="outline" className={interactive ? 'text-xs hover:bg-muted' : 'text-xs'}>
      Member
    </Badge>
  )
}

function ManagerToggle({
  companyId,
  member,
}: Readonly<{
  companyId: string
  member: CompanyMember
}>) {
  const update = useUpdateMember(companyId)
  const toggle = () =>
    update.mutate(
      { userId: member.user_id, is_company_manager: !member.is_company_manager },
      { onError: (err) => toast.error(extractApiError(err, 'Failed to update')) },
    )
  return (
    <button type="button" onClick={toggle} disabled={update.isPending} title="Toggle Manager">
      <ManagerBadge manager={member.is_company_manager} interactive />
    </button>
  )
}

function SuspendToggle({
  companyId,
  member,
  ownedCount,
}: Readonly<{
  companyId: string
  member: CompanyMember
  ownedCount: number
}>) {
  const update = useUpdateMember(companyId)
  const suspended = member.status === 'suspended'
  const toggle = () =>
    update.mutate(
      { userId: member.user_id, status: suspended ? 'active' : 'suspended' },
      {
        onSuccess: () => {
          toast.success(suspended ? 'User activated' : 'User suspended')
          // Suspending deactivates their forge credentials → their projects
          // go ownerless. Reactivating is harmless, so only warn on suspend.
          if (!suspended) warnIfOwnsProjects(ownedCount)
        },
        onError: (err) => toast.error(extractApiError(err, 'Failed to update status')),
      },
    )
  return (
    <Button
      variant="ghost" size="icon" className="h-7 w-7"
      onClick={toggle} disabled={update.isPending}
      title={suspended ? 'Activate in this company' : 'Suspend in this company'}
    >
      {suspended ? (
        <Play className="h-3.5 w-3.5 text-primary" />
      ) : (
        <Pause className="h-3.5 w-3.5 text-muted-foreground" />
      )}
    </Button>
  )
}

function RemoveButton({
  companyId,
  member,
  ownedCount,
}: Readonly<{
  companyId: string
  member: CompanyMember
  ownedCount: number
}>) {
  const remove = useRemoveMember(companyId)
  const [open, setOpen] = useState(false)
  const confirm = () =>
    remove.mutate(member.user_id, {
      onSuccess: () => {
        toast.success(`Removed ${member.email || member.user_id}`)
        setOpen(false)
        warnIfOwnsProjects(ownedCount)
      },
      onError: (err) => toast.error(extractApiError(err, 'Failed to remove')),
    })
  return (
    <>
      <Button
        variant="ghost" size="icon" className="h-7 w-7"
        onClick={() => setOpen(true)} disabled={remove.isPending}
        title="Remove from company"
      >
        <UserMinus className="h-3.5 w-3.5 text-destructive" />
      </Button>
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        title={`Remove "${member.name || member.email || member.user_id}"?`}
        description="They lose access to this company immediately. Their roles in it are cleared. If it was their last company, the account is deactivated."
        confirmLabel="Remove"
        onConfirm={confirm}
      />
    </>
  )
}

/**
 * The users of one (expanded) company: role chips, Manager flag and removal are
 * all edited inline on the row. "Add user" creates or links an account here.
 *
 * `access` decides which of those controls exist (ADR-120), as the gateway does:
 * `canEdit` administers members — add, roles, suspend, remove — and a member who
 * MANAGES the company is acted on only by a manager, who alone may set the flag.
 */
export function CompanyUsersTable({
  companyId,
  access,
}: Readonly<{ companyId: string; access: CompanyAdministration }>) {
  const { data, isLoading } = useCompanyMembers(companyId)
  const { data: rolesData } = useRoles(companyId)
  const { data: projData } = useCompanyProjects(companyId)
  const members = data?.members ?? []
  const roles = rolesData?.roles ?? []
  // Projects owned per user — so removing/suspending an owner can warn that
  // their projects will go ownerless (M6).
  const ownedByUser = useMemo(() => {
    const map = new Map<string, number>()
    for (const p of projData?.projects ?? []) {
      if (!p.owner_id) continue
      map.set(p.owner_id, (map.get(p.owner_id) ?? 0) + 1)
    }
    return map
  }, [projData])

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <span className="text-xs text-muted-foreground">
          {members.length} {members.length === 1 ? 'user' : 'users'}
        </span>
        {access.canEdit && (
          <AddUserDialog companyId={companyId} canAppointManager={access.isManager} />
        )}
      </div>

      {isLoading ? (
        <div className="flex h-20 items-center justify-center">
          <LoadingSpinner />
        </div>
      ) : members.length === 0 ? (
        <p className="py-6 text-center text-sm text-muted-foreground">
          No users yet. Add one to start onboarding this company.
        </p>
      ) : (
        // `relative` makes the box the containing block of its sr-only headers: absolutely
        // positioned against <main> they escaped the box's clipping and pushed the page sideways
        // on a phone (167 px, 2026-10-21).
        <div className="relative overflow-x-auto rounded-md border">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b bg-muted/40 text-left">
                <th className="px-3 py-2 font-medium text-muted-foreground">User</th>
                <th className="px-3 py-2 font-medium text-muted-foreground">Manager</th>
                <th className="px-3 py-2 font-medium text-muted-foreground">Roles</th>
                <th className="px-3 py-2 font-medium text-muted-foreground">Status</th>
                <th className="px-3 py-2 font-medium text-muted-foreground sr-only">Actions</th>
              </tr>
            </thead>
            <tbody>
              {members.map((m) => (
                <tr key={m.user_id} className="border-b last:border-0">
                  <td className="px-3 py-2.5">
                    <Link
                      to={`/admin/access/users/${m.user_id}?company_id=${companyId}`}
                      className="font-medium text-foreground hover:underline"
                      title="Open profile"
                    >
                      {m.email || '—'}
                    </Link>
                    {m.name && <div className="text-xs text-muted-foreground">{m.name}</div>}
                  </td>
                  <td className="px-3 py-2.5">
                    {access.isManager ? (
                      <ManagerToggle companyId={companyId} member={m} />
                    ) : (
                      <ManagerBadge manager={m.is_company_manager} interactive={false} />
                    )}
                  </td>
                  <td className="px-3 py-2.5">
                    <UserRoleChips
                      companyId={companyId}
                      member={m}
                      roles={roles}
                      editable={access.canEdit}
                    />
                  </td>
                  <td className="px-3 py-2.5">
                    {m.status === 'active' ? (
                      <Badge className="bg-emerald-600 text-xs hover:bg-emerald-600">Active</Badge>
                    ) : (
                      <Badge variant="destructive" className="text-xs">{m.status}</Badge>
                    )}
                  </td>
                  <td className="px-3 py-2.5">
                    {access.canEdit && (access.isManager || !m.is_company_manager) && (
                      <div className="flex justify-end gap-1">
                        <SuspendToggle
                          companyId={companyId}
                          member={m}
                          ownedCount={ownedByUser.get(m.user_id) ?? 0}
                        />
                        <RemoveButton
                          companyId={companyId}
                          member={m}
                          ownedCount={ownedByUser.get(m.user_id) ?? 0}
                        />
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
