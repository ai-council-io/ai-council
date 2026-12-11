import { GrantName, PermissionNote } from '@/components/common/PermissionNote'
import { grantLabel } from '@/features/admin/roles/catalog'
import { useContextDelivery, useSetContextDelivery } from '../api/use-profile'
import { ContextDeliveryCard } from './ContextDeliveryCard'

/** One's own context-delivery limits on the Profile page (ADR-149). Reading is never refused;
 *  changing them is `Profile · Edit`, like the other switches on this page (ADR-120). */
export function ContextDeliverySection({ canChange }: Readonly<{ canChange: boolean }>) {
  const { data, isLoading, error } = useContextDelivery()
  const save = useSetContextDelivery()
  return (
    <ContextDeliveryCard
      description={
        <>
          How much AI Council adds to your agents&apos; context on its own: project rules and
          knowledge about the files they open. Less leaves more room for the work; the agent then
          sees fewer rules and notes unless it asks for them.
        </>
      }
      limits={data}
      isLoading={isLoading}
      loadError={error}
      editable={canChange}
      save={save}
      readOnlyNote={
        <PermissionNote testId="context-delivery-note">
          You can see your limits. Changing them needs{' '}
          <GrantName>{grantLabel('settings', 'profile', 'edit')}</GrantName>.
        </PermissionNote>
      }
    />
  )
}
