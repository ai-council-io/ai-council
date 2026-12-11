import { useState } from 'react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { extractApiError } from '@/lib/api-errors'
import { usePermissions } from '@/features/auth/hooks/use-permissions'
import { useCompanies, type CompanyView } from '@/features/companies/api/use-companies'
import type { DeveloperVM } from '@/types/api'
import { useSetVMCompanies } from '../api/use-vms'

/**
 * The companies a machine is open to (RN-D21): members of a checked company run tasks on it
 * without a per-VM grant. A platform admin chooses among every company; anyone else who manages
 * the machine chooses among the companies they belong to, and the server keeps the machine's other
 * companies as they were — the line under the list counts them, since this person cannot see them.
 *
 * The local agent runs every task as one system user (RN-D15), so opening it to a second company
 * opens each company's task trees and tokens to the other's tasks; the section says so where the
 * choice is made.
 *
 * `stored` is what the server holds — the row the dialog was opened with, then each save's answer.
 */

const NO_COMPANIES: CompanyView[] = []

/** The companies this caller may choose: every one for a platform admin, else their active ones. */
function choosableCompanies(all: CompanyView[], isPlatformAdmin: boolean): CompanyView[] {
  return isPlatformAdmin ? all : all.filter((c) => c.member_status !== 'suspended')
}

/** ``ids`` that are among ``within``, sorted — what the caller's choice says about those companies. */
function among(ids: Iterable<string>, within: ReadonlySet<string>): string[] {
  return [...ids].filter((id) => within.has(id)).sort()
}

function toggled(set: ReadonlySet<string>, id: string): ReadonlySet<string> {
  const next = new Set(set)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  return next
}

/** Saving the set: the server's answer becomes what is stored; a refusal is kept in its words. */
function useSaveCompanies(vmId: string, onSaved: (ids: string[]) => void) {
  const save = useSetVMCompanies()
  const [error, setError] = useState('')
  const submit = async (company_ids: string[]) => {
    setError('')
    try {
      const saved = await save.mutateAsync({ vm_id: vmId, company_ids })
      onSaved(saved.shared_company_ids)
      toast.success('Companies saved')
    } catch (err) {
      setError(extractApiError(err, 'The companies were not saved'))
    }
  }
  return { submit, error, clearError: () => setError(''), pending: save.isPending }
}

export function VmCompaniesSection({ vm }: { readonly vm: DeveloperVM }) {
  const { data } = useCompanies()
  const { isPlatformAdmin } = usePermissions()
  const choosable = choosableCompanies(data?.companies ?? NO_COMPANIES, isPlatformAdmin)
  const [stored, setStored] = useState<readonly string[]>(vm.shared_company_ids)
  const [checked, setChecked] = useState<ReadonlySet<string>>(() => new Set(vm.shared_company_ids))
  const save = useSaveCompanies(vm.id, (ids) => { setStored(ids); setChecked(new Set(ids)) })
  const ids = new Set(choosable.map((c) => c.id))
  const chosen = among(checked, ids)
  return (
    <section aria-labelledby={`vm-companies-${vm.id}`} className="space-y-3">
      <CompaniesHeading vmId={vm.id} />
      <CompanyChecklist
        companies={data === undefined ? null : choosable}
        checked={checked}
        onToggle={(id) => { save.clearError(); setChecked((prev) => toggled(prev, id)) }}
      />
      {!isPlatformAdmin && <ElsewhereNote count={stored.filter((id) => !ids.has(id)).length} />}
      {vm.placement === 'council_host' && <NotIsolatedNote />}
      <SaveRow
        onSave={() => save.submit(chosen)}
        disabled={chosen.join() === among(stored, ids).join() || save.pending}
        pending={save.pending}
        error={save.error}
      />
    </section>
  )
}

function CompaniesHeading({ vmId }: { readonly vmId: string }) {
  return (
    <div className="space-y-1">
      <h3 id={`vm-companies-${vmId}`} className="text-sm font-medium">
        Companies that run tasks here
      </h3>
      <p className="text-xs text-muted-foreground">
        Members of a checked company can start tasks on this machine without a grant. Changing the
        machine itself stays with its owner, company managers and Edit grants.
      </p>
    </div>
  )
}

function CompanyChecklist({ companies, checked, onToggle }: {
  readonly companies: CompanyView[] | null
  readonly checked: ReadonlySet<string>
  readonly onToggle: (id: string) => void
}) {
  if (companies === null) return <p className="text-xs text-muted-foreground">Loading companies…</p>
  if (companies.length === 0) {
    return <p className="text-xs text-muted-foreground">You belong to no company to open it to.</p>
  }
  return (
    <ul className="max-h-48 space-y-0.5 overflow-y-auto rounded-md border border-border/60 p-1">
      {companies.map((c) => (
        <li key={c.id}>
          <label className="flex min-w-0 cursor-pointer items-center gap-3 rounded px-2 py-1.5 hover:bg-muted/60">
            <input
              type="checkbox"
              className="h-4 w-4 shrink-0 accent-emerald-600"
              checked={checked.has(c.id)}
              onChange={() => onToggle(c.id)}
            />
            <span className="min-w-0 truncate text-sm">{c.name}</span>
          </label>
        </li>
      ))}
    </ul>
  )
}

function ElsewhereNote({ count }: { readonly count: number }) {
  if (count === 0) return null
  return (
    <p className="text-xs text-muted-foreground">
      Also open to {count} other {count === 1 ? 'company' : 'companies'} you are not in; a platform
      admin changes those.
    </p>
  )
}

function NotIsolatedNote() {
  return (
    <p className="border-l-2 border-amber-500/70 bg-amber-500/5 py-1.5 pl-3 text-xs leading-relaxed text-foreground/80">
      Tasks on this machine are not isolated from one another. They run as one system user, so a
      task of one company can read the working tree and the AI Council token of another company&rsquo;s
      task.
    </p>
  )
}

function SaveRow({ onSave, disabled, pending, error }: {
  readonly onSave: () => void
  readonly disabled: boolean
  readonly pending: boolean
  readonly error: string
}) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
      <Button size="sm" onClick={onSave} disabled={disabled}>
        {pending ? 'Saving…' : 'Save companies'}
      </Button>
      {error && <p role="alert" className="min-w-0 basis-60 text-xs text-destructive">{error}</p>}
    </div>
  )
}
