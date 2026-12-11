import { useMemo, useState } from 'react'
import { Loader2 } from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { extractApiError } from '@/lib/api-errors'
import {
  TICKET_LIFECYCLES,
  TICKET_LIFECYCLE_LABELS,
  useSetTicketSourceStatusMapping,
  useTicketSourceStatuses,
  type ProjectTicketSource,
  type TicketLifecycle,
} from '../api/use-ticket-sources'

/**
 * What this tracker's statuses MEAN, decided here instead of guessed downstream
 * (ADR-112).
 *
 * A tracker reports one bit about a status — closed or not — and two cases turn that
 * bit into a wrong statement about the work: a REJECTED ticket is closed, and a ticket
 * waiting to be accepted is open. The distilled note then records a feature nobody
 * built, or files shipped work as pending. The names that separate them (for example
 * "Rejected", "Awaiting acceptance") belong to this installation, so the classification
 * does too.
 *
 * The list of statuses comes from the tickets this project already holds, so it needs
 * no Redmine key and cannot disagree with what is synced. An unclassified status is
 * left to the tracker and says so in place, next to the choice — a reader must never
 * have to work out which of the two answered.
 *
 * What it does NOT do: the vocabulary is per PROVIDER, not per binding. The graph
 * stores the provider kind on a ticket and no binding id at all (ADR-056), so two
 * Redmine projects bound to one Council project show one combined list. The
 * classification itself stays per binding, so nothing is mis-applied — the list is
 * merely wider than one source. Said in the panel as well as here, because a reader
 * of the list is the one who needs it.
 */

const UNSET = ''

function trackerAnswer(isClosed: boolean): string {
  return isClosed ? 'done' : 'open'
}

export function StatusMappingEditor({
  projectId,
  source,
  canEdit,
}: {
  projectId: string
  source: ProjectTicketSource
  canEdit: boolean
}) {
  const statuses = useTicketSourceStatuses(projectId, source.id, true)
  const save = useSetTicketSourceStatusMapping(projectId)
  // Memoised so the fallback objects keep their identity between renders: a fresh
  // `{}` / `[]` each time would change `current`'s dependencies on every render.
  const stored = useMemo(() => source.status_mapping ?? {}, [source.status_mapping])
  const [draft, setDraft] = useState<Record<string, TicketLifecycle | ''>>({})

  const rows = useMemo(() => statuses.data?.statuses ?? [], [statuses.data?.statuses])
  const current = useMemo(() => {
    const out: Record<string, TicketLifecycle | ''> = {}
    for (const row of rows) {
      const key = String(row.status_id)
      out[key] = draft[key] ?? stored[key] ?? UNSET
    }
    return out
  }, [rows, draft, stored])

  const dirty = Object.keys(draft).some(
    (key) => (draft[key] ?? UNSET) !== (stored[key] ?? UNSET),
  )

  async function submit() {
    const mapping: Record<string, TicketLifecycle> = {}
    for (const [key, value] of Object.entries(current)) {
      if (value) mapping[key] = value
    }
    try {
      await save.mutateAsync({ sourceId: source.id, mapping })
      setDraft({})
      toast.success('Status meanings saved')
    } catch (err) {
      toast.error(extractApiError(err, 'Could not save the status meanings'))
    }
  }

  if (statuses.isPending) {
    return (
      <div className="flex items-center gap-2 px-3 pb-3 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" /> Reading this source&apos;s statuses…
      </div>
    )
  }

  if (statuses.isError) {
    return (
      <div className="px-3 pb-3 text-sm text-red-600 dark:text-red-400">
        {extractApiError(statuses.error, 'Could not read this source’s statuses.')}
      </div>
    )
  }

  if (rows.length === 0) {
    // Two states produce this, and the operator can act on neither by staring at an
    // empty form: nothing synced yet, and tickets synced before the tracker's own
    // classification was carried. Say so rather than showing a blank panel.
    return (
      <div className="px-3 pb-3 text-sm text-muted-foreground">
        No statuses to classify yet — they appear once this source has synced tickets
        that carry the tracker&apos;s own status id.
      </div>
    )
  }

  return (
    <div className="space-y-3 border-t bg-muted/30 px-3 py-3">
      <p className="text-xs text-muted-foreground">
        Distillation reads these to tell work that HAPPENED from work that was turned
        down. Leave a status unset and the tracker&apos;s own open/closed flag answers
        for it — it cannot tell done from rejected. The list covers every{' '}
        {source.provider} source bound to this project; what you save here applies to
        this one.
      </p>
      <ul className="space-y-1">
        {rows.map((row) => {
          const key = String(row.status_id)
          const value = current[key] ?? UNSET
          return (
            <li key={key} className="flex flex-wrap items-center gap-2 text-sm">
              <span className="min-w-0 flex-1 truncate">
                <span className="font-medium">{row.status}</span>{' '}
                <span className="text-xs text-muted-foreground">
                  #{row.status_id} · {row.tickets} ticket{row.tickets === 1 ? '' : 's'}
                </span>
              </span>
              <select
                aria-label={`Meaning of ${row.status}`}
                className="h-8 rounded-md border bg-background px-2 text-sm"
                disabled={!canEdit || save.isPending}
                value={value}
                onChange={(e) =>
                  setDraft((d) => ({
                    ...d,
                    [key]: e.target.value as TicketLifecycle | '',
                  }))
                }
              >
                <option value={UNSET}>
                  Tracker decides ({trackerAnswer(row.is_closed)})
                </option>
                {TICKET_LIFECYCLES.map((state) => (
                  <option key={state} value={state}>
                    {TICKET_LIFECYCLE_LABELS[state]}
                  </option>
                ))}
              </select>
            </li>
          )
        })}
      </ul>
      {canEdit && (
        <div className="flex items-center gap-2">
          <Button size="sm" disabled={!dirty || save.isPending} onClick={submit}>
            {save.isPending && <Loader2 className="mr-1 h-4 w-4 animate-spin" />}
            Save meanings
          </Button>
          {dirty && (
            <span className="text-xs text-muted-foreground">Not saved yet</span>
          )}
        </div>
      )}
    </div>
  )
}
