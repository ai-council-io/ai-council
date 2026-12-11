import { useMemo, useState } from 'react'
import { toast } from 'sonner'
import { ArrowRightLeft } from 'lucide-react'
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
import { usePermissions } from '@/features/auth/hooks/use-permissions'
import { useCompanies } from '@/features/companies/api/use-companies'
import { useCompanyMembers, type CompanyMember } from '@/features/companies/api/use-company-members'
import { useAdminCompanies } from '@/features/admin/companies/api/use-admin-companies'
import { extractApiError } from '@/lib/api-errors'
import { useMoveProject } from '../api/use-move-project'

/** A member's display label — email, falling back to name, then the raw id. */
function memberLabel(m: CompanyMember): string {
  return m.email || m.name || m.user_id
}

/**
 * Move a project to another company/tenant (ADR-041). Cross-tenant and
 * destructive: after the move the project lists under the target company and
 * leaves the source everywhere, and the source company's project-scoped roles
 * are dropped. Authorized for a platform admin or a Company Manager of both
 * companies (the backend enforces this).
 *
 * The owner must end up an active member of the target company. When the current
 * owner is already a member the move is one click; otherwise the admin must
 * either pick a new owner from the target's members, or add the current owner to
 * the target company.
 */
export function MoveProjectDialog({
  sourceCompanyId,
  projectId,
  projectName,
  currentOwnerId,
  currentOwnerLabel,
}: {
  sourceCompanyId: string
  projectId: string
  projectName: string
  currentOwnerId: string
  currentOwnerLabel: string
}) {
  const { isPlatformAdmin } = usePermissions()
  const move = useMoveProject(sourceCompanyId)
  const [open, setOpen] = useState(false)
  const [targetCompanyId, setTargetCompanyId] = useState('')
  // 'keep' = add the current owner to the target; 'new' = hand to a target member.
  const [mode, setMode] = useState<'keep' | 'new'>('keep')
  const [newOwnerId, setNewOwnerId] = useState('')

  // Target-company candidates. A platform admin may target any live company; a
  // Company Manager may only target companies they manage (mirrors the backend
  // gate). Either way the source company is excluded.
  const adminCompanies = useAdminCompanies(open && isPlatformAdmin)
  const myCompanies = useCompanies()
  const companyOptions = useMemo(() => {
    if (isPlatformAdmin) {
      return (adminCompanies.data?.companies ?? [])
        .filter((c) => c.status !== 'deleted' && c.id !== sourceCompanyId)
        .map((c) => ({ id: c.id, name: c.name }))
    }
    return (myCompanies.data?.companies ?? [])
      .filter((c) => c.is_company_manager && c.id !== sourceCompanyId)
      .map((c) => ({ id: c.id, name: c.name }))
  }, [isPlatformAdmin, adminCompanies.data, myCompanies.data, sourceCompanyId])

  const targetCompanyName =
    companyOptions.find((c) => c.id === targetCompanyId)?.name ?? ''

  const targetMembers = useCompanyMembers(
    targetCompanyId, open && targetCompanyId.length > 0,
  )
  const targetActive = useMemo(
    () => (targetMembers.data?.members ?? []).filter((m) => m.status === 'active'),
    [targetMembers.data],
  )
  const ownerless = !currentOwnerId
  const ownerInTarget = useMemo(
    () => !ownerless && targetActive.some((m) => m.user_id === currentOwnerId),
    [ownerless, targetActive, currentOwnerId],
  )
  // An ownerless project has no owner to keep, so a new owner is mandatory.
  const effectiveMode = ownerless ? 'new' : ownerInTarget ? 'keep' : mode

  const reset = () => {
    setTargetCompanyId('')
    setMode('keep')
    setNewOwnerId('')
  }

  const canSubmit =
    targetCompanyId.length > 0 &&
    !move.isPending &&
    (ownerInTarget || effectiveMode === 'keep' || newOwnerId.length > 0)

  const submit = () => {
    // When the owner already belongs to the target, keep them as-is. Otherwise
    // either hand to a target member ('new') or add the current owner ('keep').
    const pickNew = !ownerInTarget && effectiveMode === 'new'
    move.mutate(
      {
        projectId,
        targetCompanyId,
        newOwnerId: pickNew ? newOwnerId : '',
        addOwnerToTarget: !ownerInTarget && effectiveMode === 'keep',
      },
      {
        onSuccess: () => {
          toast.success(`Moved "${projectName}" to ${targetCompanyName}`)
          setOpen(false)
          reset()
        },
        onError: (err) => toast.error(extractApiError(err, 'Failed to move project')),
      },
    )
  }

  return (
    <Dialog open={open} onOpenChange={(v) => { setOpen(v); if (!v) reset() }}>
      <Button
        variant="ghost"
        size="sm"
        className="h-7 gap-1.5 text-xs"
        onClick={() => setOpen(true)}
        title="Move this project to another company"
      >
        <ArrowRightLeft className="h-3.5 w-3.5" />
        Move
      </Button>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>Move {projectName} to another company</DialogTitle>
          <DialogDescription>
            The project moves to the target company: its members gain access via
            project roles, this company's members lose it, and this company's
            project roles are removed. Choose who owns it in the new company.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3 py-1">
          <div className="space-y-1.5">
            <Label htmlFor="move-target">Target company</Label>
            <select
              id="move-target"
              value={targetCompanyId}
              onChange={(e) => { setTargetCompanyId(e.target.value); setNewOwnerId('') }}
              className="flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
            >
              <option value="" disabled>
                Select a company…
              </option>
              {companyOptions.map((c) => (
                <option key={c.id} value={c.id}>{c.name}</option>
              ))}
            </select>
            {companyOptions.length === 0 && (
              <p className="text-xs text-muted-foreground">
                No other company available to move into.
              </p>
            )}
          </div>

          {targetCompanyId && (
            ownerInTarget ? (
              <p className="rounded-md bg-muted/50 px-3 py-2 text-xs text-muted-foreground">
                <span className="font-medium">{currentOwnerLabel}</span> is
                already a member of {targetCompanyName} and stays the owner.
              </p>
            ) : (
              <div className="space-y-2">
                <Label>Ownership in {targetCompanyName}</Label>
                {!ownerless && (
                  <label className="flex items-start gap-2 text-sm">
                    <input
                      type="radio"
                      name="move-owner-mode"
                      className="mt-1"
                      checked={effectiveMode === 'keep'}
                      onChange={() => setMode('keep')}
                    />
                    <span>
                      Add the current owner{' '}
                      <span className="font-medium">{currentOwnerLabel}</span> to{' '}
                      {targetCompanyName} and keep them as owner
                    </span>
                  </label>
                )}
                <label className="flex items-start gap-2 text-sm">
                  <input
                    type="radio"
                    name="move-owner-mode"
                    className="mt-1"
                    checked={effectiveMode === 'new'}
                    onChange={() => setMode('new')}
                  />
                  <span>Hand ownership to a member of {targetCompanyName}</span>
                </label>
                {effectiveMode === 'new' && (
                  <select
                    aria-label="New owner"
                    value={newOwnerId}
                    onChange={(e) => setNewOwnerId(e.target.value)}
                    className="flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                  >
                    <option value="" disabled>Select a member…</option>
                    {targetActive.map((m) => (
                      <option key={m.user_id} value={m.user_id}>{memberLabel(m)}</option>
                    ))}
                  </select>
                )}
                {effectiveMode === 'new' && targetActive.length === 0 && (
                  <p className="text-xs text-muted-foreground">
                    {targetCompanyName} has no active members — add one there
                    first, or add the current owner instead.
                  </p>
                )}
              </div>
            )
          )}
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={() => setOpen(false)}>Cancel</Button>
          <Button onClick={submit} disabled={!canSubmit}>
            {move.isPending ? 'Moving…' : 'Move project'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
