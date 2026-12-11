import { useState } from 'react'
import { CircleSlash, Trash2 } from 'lucide-react'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { extractApiError } from '@/lib/api-errors'
import { formatRelativeTime } from '@/lib/format-date'
import { cn } from '@/lib/utils'
import {
  useOrphanData,
  usePurgeOrphan,
  type OrphanScope,
  type OrphanVerdict,
} from '../api/use-orphan-data'

/**
 * Graph data whose project is gone (ADR-180) — what a deletion left behind before deletions
 * finished what they started, and anything written under an id that never had a project.
 *
 * ## What this section does NOT do
 *
 * It reads the GRAPH only. Vector points of a deleted project are not listed here: the vector
 * index reconcile (section «Vector index», ADR-191) removes every point whose node is gone, whichever project
 * it belonged to, and reports that in its own section. The same sentence is on the page, under
 * the list, where it is read.
 *
 * And it deletes nothing by itself. The sweep only judges; a purge is an admin's click, and the
 * orchestrator checks every condition again at that moment. Anything authored — knowledge,
 * conventions, review notes — is never purged here at all.
 */

const VERDICT: Record<OrphanVerdict, { label: string; rail: string; tone: string }> = {
  purgeable: {
    label: 'purgeable',
    rail: 'border-foreground/40',
    tone: 'text-foreground',
  },
  too_recent: {
    label: 'written recently',
    rail: 'border-amber-500/70',
    tone: 'text-amber-500',
  },
  has_authored: {
    label: 'holds authored work',
    rail: 'border-sky-500/70',
    tone: 'text-sky-500',
  },
  unconfirmed: {
    label: 'absence unconfirmed',
    rail: 'border-amber-500/70',
    tone: 'text-amber-500',
  },
}

const FIGURE = new Intl.NumberFormat('en-US')
const KINDS_SHOWN = 4

function kindsLine(byKind: Record<string, number>): string {
  const kinds = Object.entries(byKind).sort(([, a], [, b]) => b - a)
  const shown = kinds.slice(0, KINDS_SHOWN).map(([kind, n]) => `${kind} ${FIGURE.format(n)}`)
  const rest = kinds.length - shown.length
  return rest > 0 ? `${shown.join(' · ')} · +${rest} more kinds` : shown.join(' · ')
}

function hours(seconds: number): string {
  return seconds % 3600 === 0 ? `${seconds / 3600} h` : `${Math.round(seconds / 60)} min`
}

function OrphanRow({
  scope,
  asked,
  onPurge,
}: {
  scope: OrphanScope
  asked: boolean
  onPurge: (scope: OrphanScope) => void
}) {
  const verdict = VERDICT[scope.verdict] ?? VERDICT.unconfirmed
  return (
    <div className={cn('border-l-2 py-3 pl-5 space-y-1.5', verdict.rail)} data-testid="orphan-row">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="break-all font-mono text-sm text-foreground">{scope.project_id}</span>
        <span className="font-mono text-sm tabular-nums">
          {FIGURE.format(scope.nodes)}
          <span className="text-muted-foreground"> nodes</span>
        </span>
        <span className={cn('font-mono text-xs uppercase tracking-[0.15em]', verdict.tone)}>
          {verdict.label}
        </span>
        {scope.verdict === 'purgeable' && (
          <Button
            variant="outline"
            size="sm"
            className="ml-auto h-7 border-destructive/40 text-destructive hover:bg-destructive/10"
            disabled={asked}
            onClick={() => onPurge(scope)}
          >
            <Trash2 className="mr-1.5 h-3.5 w-3.5" />
            {asked ? 'Purging…' : 'Purge'}
          </Button>
        )}
      </div>
      <p className="text-sm text-muted-foreground">{scope.reason}</p>
      <div className="flex flex-wrap gap-x-4 gap-y-1 font-mono text-[11px] text-muted-foreground/80">
        <span>{kindsLine(scope.nodes_by_kind)}</span>
        <span>
          {scope.last_write
            ? `last written ${formatRelativeTime(scope.last_write)}`
            : 'no write time on any node — age unknown'}
        </span>
        {scope.authored_nodes > 0 && (
          <span className="text-sky-500">
            {FIGURE.format(scope.authored_nodes)} authored — kept
          </span>
        )}
      </div>
    </div>
  )
}

export function OrphanDataSection() {
  // Ids a purge was asked for in this tab: the row says so, and the report is read faster until
  // the purge's closing look replaces it.
  const [asked, setAsked] = useState<string[]>([])
  const [confirming, setConfirming] = useState<OrphanScope | null>(null)
  const { data, isLoading, isError } = useOrphanData({ fast: asked.length > 0 })
  const purge = usePurgeOrphan()

  const confirmPurge = () => {
    if (!confirming) return
    const target = confirming
    purge.mutate(target.project_id, {
      onSuccess: () => {
        setAsked((ids) => [...ids, target.project_id])
        setConfirming(null)
        toast.success('Purge started', {
          description: 'The row leaves this list when the purge has finished and looked again.',
        })
      },
      onError: (err) => {
        setConfirming(null)
        toast.error(extractApiError(err, 'The purge was not started'))
      },
    })
  }

  const blindSpot = (
    <p
      className="border-l border-border/50 pl-5 text-sm leading-relaxed text-muted-foreground"
      data-testid="orphan-blind-spot"
    >
      This reads the graph only. Vector points of a deleted project are not listed here: the
      Vector index check below removes every point whose node is gone, whichever project
      it belonged to. Nothing here is purged without a click, and nothing authored — knowledge,
      conventions, review results — is purged at all.
    </p>
  )

  if (isLoading) {
    return <p className="text-sm text-muted-foreground">Reading the last look…</p>
  }

  if (isError || !data) {
    return (
      <div className="space-y-5">
        <div className="border-l-2 border-amber-500/70 pl-5 py-4 space-y-2">
          <div className="flex items-center gap-2 font-semibold tracking-tight">
            <CircleSlash className="h-4 w-4 text-amber-500" />
            The report could not be read
          </div>
          <p className="text-sm leading-relaxed text-muted-foreground">
            The gateway did not answer for this section, so it says nothing about data left
            behind — not that there is none.
          </p>
        </div>
        {blindSpot}
      </div>
    )
  }

  const totalNodes = data.orphans.reduce((sum, o) => sum + o.nodes, 0)

  return (
    <div className="space-y-5">
      {data.swept && (
        <div
          className="flex flex-wrap items-baseline gap-x-6 gap-y-1 font-mono text-xs uppercase tracking-[0.15em] text-muted-foreground/70"
          data-testid="orphan-ledger"
        >
          <span>looked {formatRelativeTime(data.swept_at)}</span>
          {data.interval_seconds > 0 && <span>every {hours(data.interval_seconds)}</span>}
          <span>
            scopes <span className="tabular-nums text-foreground">{data.scopes_seen}</span>
          </span>
          <span>
            live projects{' '}
            <span className="tabular-nums text-foreground">{data.live_projects}</span>
          </span>
          <span>
            left behind{' '}
            <span className="tabular-nums text-foreground">{data.orphans.length}</span>
            {data.orphans.length > 0 && (
              <span className="normal-case tracking-normal">
                {' '}
                ({FIGURE.format(totalNodes)} nodes)
              </span>
            )}
          </span>
        </div>
      )}

      {!data.swept && (
        <div className="border-l-2 border-amber-500/70 pl-5 py-4 space-y-2">
          <div className="font-semibold tracking-tight">The sweep has not looked yet</div>
          <p className="text-sm leading-relaxed text-muted-foreground">
            It runs on a schedule once the orchestrator is up. Until it has looked, an empty list
            here would say nothing about the data.
          </p>
        </div>
      )}

      {data.swept && data.failure && (
        <div className="border-l-2 border-amber-500/70 pl-5 py-4 space-y-2">
          <div className="flex items-center gap-2 font-semibold tracking-tight">
            <CircleSlash className="h-4 w-4 text-amber-500" />
            The last look stopped early
          </div>
          <p className="text-sm leading-relaxed text-muted-foreground">
            What it saw before it stopped is below; anything after that point was not looked at.
          </p>
          <p className="break-all font-mono text-xs text-muted-foreground/80">{data.failure}</p>
        </div>
      )}

      {data.swept && !data.failure && data.orphans.length === 0 && (
        <div className="border-l-2 border-emerald-500/70 pl-5 py-4 space-y-2">
          <div className="font-semibold tracking-tight">Nothing is left behind</div>
          <p className="text-sm leading-relaxed text-muted-foreground">
            Every one of the <span className="tabular-nums">{data.scopes_seen}</span> graph scopes
            belongs to a live project.
          </p>
        </div>
      )}

      {data.orphans.length > 0 && (
        <div className="space-y-1">
          {data.orphans.map((scope) => (
            <OrphanRow
              key={scope.project_id}
              scope={scope}
              asked={asked.includes(scope.project_id)}
              onPurge={setConfirming}
            />
          ))}
        </div>
      )}

      {blindSpot}

      <ConfirmDialog
        open={confirming !== null}
        onOpenChange={(open) => {
          if (!open && !purge.isPending) setConfirming(null)
        }}
        title="Purge data left behind"
        description={
          confirming
            ? `Deletes every graph node under this id — ${kindsLine(confirming.nodes_by_kind)}. ` +
              'Nothing authored is among them; the orchestrator checks that again before it ' +
              'starts, and refuses if it no longer holds.'
            : undefined
        }
        itemName={confirming?.project_id}
        confirmLabel={confirming ? `Purge ${FIGURE.format(confirming.nodes)} nodes` : 'Purge'}
        onConfirm={confirmPurge}
        isPending={purge.isPending}
        tone="destructive"
        reversibilityNote="This cannot be undone."
      />
    </div>
  )
}
