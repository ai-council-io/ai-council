import { CorrectedBadge } from '@/components/common/CorrectedBadge'
import { unmeasuredCount } from '@/components/common/corrected-rows'
import { useState } from 'react'
import { toast } from 'sonner'
import { CalendarRange, Clock, Loader2, Plus, TicketPlus, Trash2, Tags } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import {
  useDeleteTicketSource,
  useProjectTicketSources,
  useSetTicketSourceEnabled,
  useSetTicketSourceImportSince,
  useTicketIngestRuns,
  type ProjectTicketSource,
} from '../api/use-ticket-sources'
import { bindableSources, trackerName } from '../api/ticket-providers'
import { useNamedTrackers } from '../api/use-ticket-providers'
import { usePermissions } from '@/features/auth/hooks/use-permissions'
import { useProject } from '@/features/projects/api/use-project'
import { extractApiError } from '@/lib/api-errors'
import { cn } from '@/lib/utils'
import { BindTicketSourceDialog } from './BindTicketSourceDialog'
import { StatusMappingEditor } from './StatusMappingEditor'
import { StatusPill } from './ticket-presentation'
import { formatWhen, ingestTone, pollTone } from '../lib/ticket-presentation'
import {
  HORIZONS,
  describeHorizon,
  formatCount,
  horizonStart,
  type HorizonId,
} from '../lib/import-horizons'

// The per-project ingest journal for one binding: each row is a ticket sync
// outcome (distilled / failed / skipped) with the error surfaced inline —
// admin observability lives here, not in the logs.
function IngestJournal({ projectId, sourceId }: { projectId: string; sourceId: string }) {
  const runs = useTicketIngestRuns(projectId, sourceId, true)
  if (runs.isLoading) {
    return (
      <div className="flex items-center gap-2 px-3 py-2 text-xs text-muted-foreground">
        <Loader2 className="h-3 w-3 animate-spin" /> Loading history…
      </div>
    )
  }
  const list = runs.data?.runs ?? []
  if (list.length === 0) {
    return <div className="px-3 py-2 text-xs text-muted-foreground">No ingest runs yet.</div>
  }
  const unmeasured = unmeasuredCount(list)
  return (
    <>
    <ul className="divide-y bg-muted/30 text-xs">
      {list.map((r) => {
        const tone = ingestTone(r.status)
        return (
          <li key={r.id} className="flex items-center gap-2 px-3 py-1.5">
            <span className="min-w-0 flex-1 truncate" title={r.ticket_subject || r.external_id}>
              {r.external_id ? `#${r.external_id} ` : ''}
              {r.ticket_subject || '(no subject)'}
            </span>
            <span className={tone.cls}>
              {r.status === 'distilled' ? `${r.entries_written} entries` : tone.label}
            </span>
            {r.corrected === true && <CorrectedBadge attempts={r.attempts} />}
            {r.error && (
              <span className="max-w-[40%] truncate text-red-500" title={r.error}>
                {r.error}
              </span>
            )}
            <span className="shrink-0 text-muted-foreground">
              {formatWhen(r.finished_at ?? r.started_at)}
            </span>
          </li>
        )
      })}
    </ul>
    {unmeasured > 0 && (
      <p className="px-3 py-1 text-[10px] text-muted-foreground">
        {unmeasured} of these runs predate answer-quality measurement — their blank
        correction status means "not measured", not "no correction needed".
      </p>
    )}
    </>
  )
}

// last poll status + when + WHY (the error text, verbatim). A binding that has
// never answered is never dressed up as healthy.
function PollStatus({ src }: { src: ProjectTicketSource }) {
  return (
    <div className="mt-1 space-y-1">
      <div className="flex flex-wrap items-center gap-2">
        <StatusPill tone={pollTone(src.last_poll_status, src.provider)} />
        <span className="text-xs text-muted-foreground">
          {src.last_polled_at ? `polled ${formatWhen(src.last_polled_at)}` : 'not polled yet'}
        </span>
        {!src.enabled && <span className="text-xs text-muted-foreground">· paused</span>}
      </div>
      {src.last_poll_error && (
        <p className="text-xs text-red-600 dark:text-red-400 break-words">
          {src.last_poll_error}
        </p>
      )}
    </div>
  )
}

// How far the import has got, and from where. The counts are the server's (null where it
// did not count); the bar is the distilled share of what was synced, so a large import
// that is still being read reads as that rather than as a finished source.
function ImportProgress({ src }: { src: ProjectTicketSource }) {
  const total = src.records_total
  const distilled = src.records_distilled ?? 0
  const share = total ? Math.min(distilled / total, 1) : 0
  return (
    <div className="mt-1 space-y-1">
      <p className="text-xs text-muted-foreground">
        Imports {describeHorizon(src.import_since)}
        {total !== null && (
          <>
            {' · '}
            {formatCount(total)} synced · {formatCount(src.records_distilled)} distilled
            {src.records_pending ? ` · ${formatCount(src.records_pending)} waiting` : ''}
            {src.records_to_reread ? (
              <span title="Synced before AI Council read more of this tracker. Each sweep reads some of them again, so what the newer reading sees — such as what closed an issue — reaches them too.">
                {` · ${formatCount(src.records_to_reread)} to read again`}
              </span>
            ) : null}
          </>
        )}
      </p>
      {total ? (
        <div
          className="h-1 w-full max-w-sm rounded-full bg-muted"
          role="progressbar"
          aria-label="Distilled share of the synced tickets"
          aria-valuemin={0}
          aria-valuemax={total}
          aria-valuenow={distilled}
        >
          <div className="h-1 rounded-full bg-emerald-500/70" style={{ width: `${share * 100}%` }} />
        </div>
      ) : null}
    </div>
  )
}

// The horizon a binding would have after the change — the months are counted from today,
// the same way the bind dialog counts them.
function startOf(id: HorizonId): number | null {
  const horizon = HORIZONS.find((h) => h.id === id)
  return horizonStart(horizon?.months ?? null, new Date())
}

// Move how far back one binding imports. Earlier fetches the history it uncovers on the next
// sweeps; later removes nothing already imported. What happens is said before and after.
function HorizonEditor({
  projectId,
  src,
  onDone,
}: {
  projectId: string
  src: ProjectTicketSource
  onDone: () => void
}) {
  const move = useSetTicketSourceImportSince(projectId)
  const [choice, setChoice] = useState<HorizonId | null>(null)
  const target = choice === null ? undefined : startOf(choice)
  const earlier =
    target !== undefined &&
    src.import_since !== null &&
    (target === null || target < src.import_since)

  const save = async () => {
    if (choice === null) return
    try {
      const moved = await move.mutateAsync({ sourceId: src.id, import_since: startOf(choice) })
      toast.success(
        earlier
          ? `Now importing ${describeHorizon(moved.import_since)} — the earlier tickets arrive over the next sweeps.`
          : `Now importing ${describeHorizon(moved.import_since)} — tickets already imported stay.`,
      )
      onDone()
    } catch (err) {
      toast.error(extractApiError(err, 'Could not change how far back it imports.'))
    }
  }

  return (
    <div className="space-y-3 border-t bg-muted/30 px-3 py-3">
      <p className="text-xs text-muted-foreground">
        Currently imports {describeHorizon(src.import_since)}. Choose how far back it should
        import from now on:
      </p>
      <div role="radiogroup" aria-label="How far back to import" className="flex flex-wrap gap-1.5">
        {HORIZONS.map((h) => (
          <button
            key={h.id}
            type="button"
            role="radio"
            aria-checked={choice === h.id}
            onClick={() => setChoice(h.id)}
            className={cn(
              'rounded-sm border px-2.5 py-1 text-xs transition-colors',
              choice === h.id
                ? 'border-foreground bg-background text-foreground'
                : 'border-border text-muted-foreground hover:text-foreground',
            )}
          >
            {h.label}
          </button>
        ))}
      </div>
      {target !== undefined && (
        <p className="text-xs text-muted-foreground">
          {earlier
            ? 'Earlier than now: the tickets it uncovers are fetched and distilled over the next sweeps.'
            : 'Tickets already imported stay; new sweeps start from the new horizon.'}
        </p>
      )}
      <div className="flex gap-2">
        <Button size="sm" disabled={choice === null || move.isPending} onClick={() => void save()}>
          {move.isPending && <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />}
          Save horizon
        </Button>
        <Button size="sm" variant="ghost" onClick={onDone}>
          Cancel
        </Button>
      </div>
    </div>
  )
}

// The project-page section where users bind tracker projects (a Redmine project, a GitHub
// repository's issues), see each binding's last poll status (and WHY it failed), how far
// back it imports and how far the import has got, toggle, re-horizon or remove them, and
// read the per-binding ingest journal (ADR-056, ADR-173, ADR-174).
//
// Server-side the routes gate on RBAC (ADR-041): listing needs tickets:view
// (the grant that opens the Tickets page), managing needs tickets:edit — with
// the standard project-owner/admin bypass. The UI mirrors that: viewers get a
// read-only list, editors get the management controls.
//
// The user reaches this panel through an explicit "Manage sources" click, so it
// must never vanish under them: a 403 gets an explanatory note, a load failure
// is shown verbatim, and the pending state is a spinner — not a misleading
// "nothing bound yet" flash.
// Names only the trackers this installation reads (ADR-230).
function NothingBoundYet() {
  const sources = bindableSources(useNamedTrackers())
  return <>No ticket source bound yet. Bind {sources} to start syncing tickets.</>
}

export function TicketSourcesSection({ projectId }: { projectId: string }) {
  const sources = useProjectTicketSources(projectId)
  const toggle = useSetTicketSourceEnabled(projectId)
  const remove = useDeleteTicketSource(projectId)
  const { can, data: perms } = usePermissions()
  const project = useProject(projectId)
  const [addOpen, setAddOpen] = useState(false)
  const [toRemove, setToRemove] = useState<ProjectTicketSource | null>(null)
  const [meaningsId, setMeaningsId] = useState<string | null>(null)
  const [expandedId, setExpandedId] = useState<string | null>(null)
  const [horizonId, setHorizonId] = useState<string | null>(null)

  const status = (sources.error as { response?: { status?: number } })?.response?.status
  const forbidden = status === 403
  // Mirrors the server's gate: tickets:edit grant (can() also covers platform
  // admin / company manager) or project ownership. Server enforces regardless.
  const isOwner =
    Boolean(perms?.user_id) && project.data?.owner_id === perms?.user_id
  const canManage =
    sources.isSuccess && (isOwner || can('project_feature', 'tickets', 'edit', projectId))

  const list = sources.data?.sources ?? []

  return (
    <Card>
      <CardHeader className="flex flex-row items-center justify-between">
        <CardTitle>Ticket Sources</CardTitle>
        {canManage && (
          <Button size="sm" onClick={() => setAddOpen(true)}>
            <Plus className="mr-1 h-4 w-4" /> Bind source
          </Button>
        )}
      </CardHeader>
      <CardContent>
        <p className="mb-4 text-sm text-muted-foreground">
          Tracker projects whose tickets are pulled into this project&apos;s knowledge base
          and re-synced on changes.
        </p>

        {sources.isPending ? (
          <div className="flex items-center gap-2 rounded-md border border-dashed p-6 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" /> Loading ticket sources…
          </div>
        ) : forbidden ? (
          <div className="rounded-md border border-dashed p-6 text-center text-sm text-muted-foreground">
            You don&apos;t have permission to view this project&apos;s ticket sources.
            Ask an admin for the Tickets permission.
          </div>
        ) : sources.isError ? (
          <div className="rounded-md border border-dashed p-6 text-center text-sm text-red-600 dark:text-red-400">
            Could not load ticket sources.
            {(() => {
              const detail = (
                sources.error as { response?: { data?: { detail?: string } } }
              )?.response?.data?.detail
              return detail ? ` ${detail}` : ''
            })()}
          </div>
        ) : list.length === 0 ? (
          <div className="flex flex-col items-center gap-2 rounded-md border border-dashed p-6 text-center">
            <TicketPlus className="h-6 w-6 text-muted-foreground" />
            <p className="text-sm text-muted-foreground">
              {canManage ? <NothingBoundYet /> : 'No ticket source bound yet.'}
            </p>
          </div>
        ) : (
          <ul className="divide-y rounded-md border">
            {list.map((src) => (
              <li key={src.id}>
                <div className="flex items-start gap-3 px-3 py-2">
                  <div className="min-w-0 flex-1">
                    <div className="flex min-w-0 items-baseline gap-2">
                      <span className="shrink-0 text-xs text-muted-foreground">
                        {trackerName(src.provider)}
                      </span>
                      <span className="truncate font-medium">{src.project_identifier}</span>
                    </div>
                    <div className="truncate text-xs text-muted-foreground">{src.base_url}</div>
                    <PollStatus src={src} />
                    <ImportProgress src={src} />
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => setExpandedId((id) => (id === src.id ? null : src.id))}
                    >
                      <Clock className="mr-1 h-4 w-4" /> Journal
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => setMeaningsId((id) => (id === src.id ? null : src.id))}
                    >
                      <Tags className="mr-1 h-4 w-4" /> Statuses
                    </Button>
                    {canManage && (
                      <>
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={() => setHorizonId((id) => (id === src.id ? null : src.id))}
                        >
                          <CalendarRange className="mr-1 h-4 w-4" /> Horizon
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={toggle.isPending}
                          onClick={() => toggle.mutate({ sourceId: src.id, enabled: !src.enabled })}
                        >
                          {src.enabled ? 'Pause' : 'Resume'}
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          className="text-red-600"
                          onClick={() => setToRemove(src)}
                        >
                          <Trash2 className="h-4 w-4" />
                        </Button>
                      </>
                    )}
                  </div>
                </div>
                {horizonId === src.id && canManage && (
                  <HorizonEditor
                    projectId={projectId}
                    src={src}
                    onDone={() => setHorizonId(null)}
                  />
                )}
                {meaningsId === src.id && (
                  <StatusMappingEditor
                    projectId={projectId}
                    source={src}
                    canEdit={canManage}
                  />
                )}
                {expandedId === src.id && (
                  <IngestJournal projectId={projectId} sourceId={src.id} />
                )}
              </li>
            ))}
          </ul>
        )}
      </CardContent>

      {canManage && (
        <BindTicketSourceDialog projectId={projectId} open={addOpen} onOpenChange={setAddOpen} />
      )}

      <ConfirmDialog
        open={toRemove !== null}
        onOpenChange={(o) => !o && setToRemove(null)}
        title="Remove this ticket source?"
        description="Tickets already in the knowledge base stay, but this source stops syncing."
        confirmLabel="Remove"
        isPending={remove.isPending}
        onConfirm={async () => {
          if (!toRemove) return
          try {
            await remove.mutateAsync({ sourceId: toRemove.id })
            toast.success('Ticket source removed.')
            setToRemove(null)
          } catch {
            toast.error('Could not remove the ticket source. Try again.')
          }
        }}
      />
    </Card>
  )
}
