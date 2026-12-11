import { useState } from 'react'
import { useNavigate } from 'react-router'
import { KeyRound, SlidersHorizontal } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { GrantName, PermissionNote } from '@/components/common/PermissionNote'
import { useUiExtension } from '@/app/extension'
import { EnterpriseHint } from '@/features/editions/EnterpriseHint'
import { grantLabel } from '@/features/admin/roles/catalog'
import { useRoles } from '@/features/admin/roles/api/use-roles'

/**
 * Above the roles: what creates one in this build. An editor of the open build, which has the
 * built-in roles only, hears where custom roles are; a reader of a paid build is told the grant.
 */
function RoleCreation({ companyId, canEdit }: { companyId: string; canEdit: boolean }) {
  const { roleEditing } = useUiExtension()
  if (!canEdit) {
    return roleEditing ? (
      <PermissionNote>
        Creating, deleting or changing a role needs{' '}
        <GrantName>{grantLabel('settings', 'user_management', 'edit')}</GrantName>.
      </PermissionNote>
    ) : null
  }
  return roleEditing ? <roleEditing.CreateRole companyId={companyId} /> : <EnterpriseHint place="roles" />
}

/** The line under the dialog's title: what the person can do with these roles here. */
function rolesHint(mayChange: boolean, canEdit: boolean): string {
  if (mayChange) return 'Define the roles for this company. Assign them to users on their rows.'
  if (canEdit) return 'The roles of this company. Assign them to users on their rows.'
  return 'The roles defined for this company.'
}

/**
 * A company's roles, opened from the "⚙ Roles" affordance on a company header: each opens its
 * permission matrix, and roles are assigned to users inline on their rows, not here.
 *
 * Creating and deleting a role is the extension's (`UiExtension.roleEditing`), offered with
 * `canEdit` (`User Management · Edit`, ADR-120) and never on a system role. Without the
 * extension the dialog only lists the roles.
 */
export function RolesManagerDialog({
  companyId,
  companyName,
  canEdit,
}: Readonly<{
  companyId: string
  companyName: string
  canEdit: boolean
}>) {
  const navigate = useNavigate()
  const { roleEditing } = useUiExtension()
  const { data } = useRoles(companyId)
  const roles = data?.roles ?? []
  const [open, setOpen] = useState(false)
  const editing = canEdit ? roleEditing : undefined

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="ghost" size="sm" className="h-7 gap-1.5 text-xs">
          <KeyRound className="h-3.5 w-3.5" />
          Roles
        </Button>
      </DialogTrigger>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>Roles — {companyName}</DialogTitle>
          <DialogDescription>{rolesHint(editing !== undefined, canEdit)}</DialogDescription>
        </DialogHeader>

        <RoleCreation companyId={companyId} canEdit={canEdit} />

        <div className="max-h-72 divide-y overflow-y-auto rounded-md border">
          {roles.length === 0 ? (
            <p className="px-3 py-4 text-center text-sm text-muted-foreground">
              No roles yet.
            </p>
          ) : (
            roles.map((r) => (
              <div key={r.id} className="flex items-center gap-2 px-3 py-2 text-sm">
                <span className="flex-1 truncate font-medium">{r.name}</span>
                {r.is_system && <Badge variant="outline" className="text-[10px]">System</Badge>}
                <Button
                  variant="ghost" size="icon" className="h-7 w-7"
                  title={editing ? 'Edit permissions' : 'View permissions'}
                  onClick={() =>
                    navigate(`/admin/roles/${r.id}?company_id=${companyId}`)
                  }
                >
                  <SlidersHorizontal className="h-3.5 w-3.5" />
                </Button>
                {editing && !r.is_system && <editing.DeleteRole companyId={companyId} role={r} />}
              </div>
            ))
          )}
        </div>
      </DialogContent>
    </Dialog>
  )
}
