import { GrantName, PermissionNote } from '@/components/common/PermissionNote'
import { grantLabel } from '@/features/admin/roles/catalog'
import { ContextDeliveryCard } from '@/features/profile/components/ContextDeliveryCard'
import {
  useMemberContextDelivery,
  useSetMemberContextDelivery,
} from '../api/use-member-context-delivery'

/**
 * A member's context-delivery limits in Users & Access (ADR-149).
 *
 * `mayChange` mirrors the server's rule for acting on a member (ADR-120): `User Management ·
 * Edit`, and a manager's limits are a manager's to change. A platform admin's account is changed
 * by a platform admin only; the client cannot always tell, so the server's refusal is shown as it
 * comes. Remount per member (`key`) — an unsaved edit belongs to the person it was made for.
 */
export function MemberContextDeliveryCard({
  companyId,
  userId,
  label,
  canView,
  canEdit,
  targetIsManagerOutOfReach,
}: Readonly<{
  companyId: string
  userId: string
  label: string
  canView: boolean
  canEdit: boolean
  /** The member manages this company and the caller does not. */
  targetIsManagerOutOfReach: boolean
}>) {
  const { data, isLoading, error } = useMemberContextDelivery(companyId, userId, canView)
  const save = useSetMemberContextDelivery(companyId, userId)
  if (!canView) return null

  const mayChange = canEdit && !targetIsManagerOutOfReach
  const readOnlyNote = targetIsManagerOutOfReach ? (
    <PermissionNote testId="member-context-delivery-note">
      {label} manages this company: only a company manager changes their limits.
    </PermissionNote>
  ) : (
    <PermissionNote testId="member-context-delivery-note">
      You can see these limits. Changing them needs{' '}
      <GrantName>{grantLabel('settings', 'user_management', 'edit')}</GrantName>.
    </PermissionNote>
  )

  return (
    <ContextDeliveryCard
      description={
        <>
          How much AI Council adds to {label}&apos;s agents&apos; context on its own. They see
          these limits in their own Profile.
        </>
      }
      limits={data}
      isLoading={isLoading}
      loadError={error}
      editable={mayChange}
      save={save}
      readOnlyNote={readOnlyNote}
    />
  )
}
