import { useActiveCompany } from '@/features/companies/api/use-companies'
import { CompanySwitcher } from '@/features/companies/components/CompanySwitcher'

interface CompanyScopeNoteProps {
  /**
   * Plural noun for what the list holds — "VMs", "projects". Used in the
   * sentence, so it must read naturally after "It may be in another company."
   */
  what: string
}

/**
 * The way out of an empty company-scoped list.
 *
 * Everything the app lists — projects, VMs, telemetry — is tenant-bound, so an
 * empty list has two very different causes that look identical: there is
 * nothing, or there is nothing *in this company*. The second one used to be
 * invisible, and it stranded users who were quietly landed in a company that
 * held none of their work.
 *
 * Renders nothing when the user belongs to a single company: the scope is not
 * in question and there is nowhere to switch to, so the note would be a line of
 * text with no action behind it.
 *
 * Deliberately reuses the header's {@link CompanySwitcher} rather than
 * introducing a second way to change company — same control, same behaviour
 * (search once the list grows), nothing new to learn at the moment the user is
 * already confused.
 */
export function CompanyScopeNote({ what }: CompanyScopeNoteProps) {
  const { canSwitch } = useActiveCompany()
  if (!canSwitch) return null
  return (
    <div className="mt-6 flex flex-wrap items-center justify-center gap-x-2 gap-y-1 border-t border-border/60 pt-4 text-sm text-muted-foreground">
      <span>Missing {what}? They may be in another company.</span>
      <CompanySwitcher />
    </div>
  )
}
