import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { useRoleEditing } from '@/app/extension'
import type { DeveloperVM } from '@/types/api'
import { VmCompaniesSection } from './VmCompaniesSection'

/**
 * Per-VM access editor: the companies the VM is open to (RN-D21, `VmCompaniesSection`) — every
 * member of one runs tasks on it; whoever manages the VM chooses (`may_manage`). Granting a role of
 * the company access to the VM is the extension's (`UiExtension.roleEditing`), offered to a
 * Company Manager or platform admin. The owner, Company Managers and platform admins always have
 * access (handled server-side).
 */
function NothingToChange() {
  return (
    <p className="text-sm text-muted-foreground">
      Nothing here for you to change: whoever manages this machine chooses the companies it is open
      to.
    </p>
  )
}

export function VmAccessDialog({
  vm,
  canManageRoles,
  open,
  onOpenChange,
}: {
  vm: DeveloperVM
  canManageRoles: boolean
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const roleGrants = useRoleEditing(canManageRoles)
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Access — {vm.name}</DialogTitle>
          <DialogDescription>
            Who may run tasks on this machine. Its owner, Company Managers and platform admins
            always may.
          </DialogDescription>
        </DialogHeader>
        {vm.may_manage && <VmCompaniesSection vm={vm} />}
        {roleGrants && <roleGrants.VmRoleGrants vmId={vm.id} />}
        {!vm.may_manage && !roleGrants && <NothingToChange />}
      </DialogContent>
    </Dialog>
  )
}
