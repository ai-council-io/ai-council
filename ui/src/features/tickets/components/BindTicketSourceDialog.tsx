import { useState } from 'react'
import { Link as RouterLink } from 'react-router'
import { AlertTriangle, Loader2 } from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog'
import { SectionHeader } from '@/features/projects/components/forge-pickers'
import { extractApiError } from '@/lib/api-errors'
import { cn } from '@/lib/utils'
import {
  useAddTicketSource,
  useResolveTicketSource,
  type ResolvedTicketSource,
} from '../api/use-ticket-sources'
import { useTicketCredentials } from '../api/use-ticket-credentials'
import { useNamedTrackers } from '../api/use-ticket-providers'
import { NamedTrackers } from './NamedTrackers'
import {
  oneIdSpace,
  ticketProvider,
  type TicketProviderKey,
  type TicketProviderSpec,
} from '../api/ticket-providers'
import {
  HORIZONS,
  defaultHorizon,
  describeHorizon,
  formatCount,
  horizonStart,
  type HorizonId,
} from '../lib/import-horizons'
import { exampleProjectLink } from '../lib/ticket-links'

type Step = 'pending' | 'active' | 'done'

/** What a checked link answered: the canonical project, and per horizon its start and count. */
interface Checked {
  link: string
  resolved: ResolvedTicketSource
  starts: Record<HorizonId, number | null>
  counts: Record<HorizonId, number | null>
}

// One tracker the person may bind from. A tracker they hold no key for is shown, not hidden,
// and says where the key goes: the bind would be refused anyway, and a list that silently
// lacks GitHub reads as "Council cannot read GitHub".
function TrackerRow({
  spec,
  selected,
  onSelect,
}: {
  spec: TicketProviderSpec
  selected: boolean
  onSelect: () => void
}) {
  const creds = useTicketCredentials(spec.key)
  const ready = Boolean(creds.data?.configured && creds.data.has_key)
  return (
    <button
      type="button"
      onClick={onSelect}
      disabled={!ready}
      className={cn(
        'flex w-full items-center justify-between gap-3 rounded-sm border-l-2 px-3 py-2 text-left transition-colors',
        selected ? 'border-l-foreground bg-muted/60' : 'border-l-transparent hover:bg-muted/30',
        !ready && 'cursor-not-allowed opacity-70 hover:bg-transparent',
      )}
    >
      <span className="font-mono text-sm text-foreground">{spec.displayName}</span>
      {creds.isLoading ? (
        <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-muted-foreground" />
      ) : ready ? (
        <span className="min-w-0 truncate font-mono text-[11px] text-muted-foreground">
          {creds.data?.base_url}
        </span>
      ) : (
        <span className="shrink-0 text-xs text-muted-foreground">
          no {spec.keyNoun} yet —{' '}
          <RouterLink to="/settings/ticket-sources" className="underline underline-offset-2">
            add one in Settings
          </RouterLink>
        </span>
      )}
    </button>
  )
}

// One import horizon: its label, how many tickets it brings, and a bar showing that share
// of the widest known count — so the cost of "whole history" is visible before it is chosen.
function HorizonRow({
  label,
  count,
  widest,
  selected,
  onSelect,
}: {
  label: string
  count: number | null
  widest: number
  selected: boolean
  onSelect: () => void
}) {
  const share = count !== null && widest > 0 ? Math.max(count / widest, 0.004) : 0
  return (
    <button
      type="button"
      role="radio"
      aria-checked={selected}
      onClick={onSelect}
      className={cn(
        'grid w-full grid-cols-[8.5rem_1fr_6.5rem] items-center gap-3 rounded-sm border-l-2 px-3 py-2 text-left transition-colors',
        selected ? 'border-l-foreground bg-muted/60' : 'border-l-transparent hover:bg-muted/30',
      )}
    >
      <span className="text-sm text-foreground">{label}</span>
      <span className="h-1 min-w-0 rounded-full bg-muted" aria-hidden="true">
        {count !== null && (
          <span
            className={cn(
              'block h-1 rounded-full',
              selected ? 'bg-foreground/70' : 'bg-foreground/25',
            )}
            style={{ width: `${share * 100}%` }}
          />
        )}
      </span>
      <span className="text-right font-mono text-xs tabular-nums text-muted-foreground">
        {count === null ? '—' : `${formatCount(count)} tickets`}
      </span>
    </button>
  )
}

// The link field with its CHECK button and the one line under it: why the link was refused,
// what the tracker calls the project, or how to find the link. Its own component because
// the example link comes from the caller's key for THIS tracker.
function ProjectLinkForm({
  spec,
  link,
  onLinkChange,
  refusal,
  current,
  pending,
  onCheck,
}: {
  spec: TicketProviderSpec
  link: string
  onLinkChange: (value: string) => void
  refusal: string | null
  current: Checked | null
  pending: boolean
  onCheck: () => void
}) {
  const creds = useTicketCredentials(spec.key)
  return (
    <form
      className="mt-3 space-y-1.5"
      onSubmit={(e) => {
        e.preventDefault()
        if (link.trim() && !pending) onCheck()
      }}
    >
      <div className="flex gap-2">
        <Input
          aria-label={`${spec.displayName} ${spec.projectNoun} link`}
          value={link}
          onChange={(e) => onLinkChange(e.target.value)}
          placeholder={exampleProjectLink(spec, creds.data?.base_url)}
          autoComplete="off"
          spellCheck={false}
          autoFocus
          className="min-w-0 font-mono text-sm"
          aria-invalid={refusal ? true : undefined}
          aria-describedby="ticket-source-link-note"
        />
        <Button
          type="submit"
          variant="outline"
          size="sm"
          disabled={!link.trim() || pending}
          className="h-9 shrink-0 font-mono text-[11px] uppercase tracking-[0.18em]"
        >
          {pending && <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />}
          check
        </Button>
      </div>
      {refusal ? (
        <p
          id="ticket-source-link-note"
          role="alert"
          className="break-words text-xs text-red-600 dark:text-red-400"
        >
          {refusal}
        </p>
      ) : current ? (
        <p id="ticket-source-link-note" className="text-xs text-muted-foreground">
          {spec.displayName} knows it as{' '}
          <code className="font-mono text-foreground/90">{current.resolved.project_identifier}</code>{' '}
          on <code className="font-mono">{current.resolved.base_url}</code>.
        </p>
      ) : (
        <p id="ticket-source-link-note" className="text-xs text-muted-foreground">
          {spec.linkHint}
        </p>
      )}
    </form>
  )
}

function stagedPreview(spec: TicketProviderSpec, checked: Checked, horizon: HorizonId): string {
  const start = checked.starts[horizon]
  const since = start === null ? 'whole history' : new Date(start * 1000).toISOString().slice(0, 10)
  const count = checked.counts[horizon]
  return `tickets.${spec.key} "${checked.resolved.project_identifier}" {
  api   = "${checked.resolved.base_url}"
  since = "${since}"${count === null ? '' : `   # ${formatCount(count)} tickets`}
}`
}

/**
 * Bind a tracker project to this Council project, in three steps (ADR-103, ADR-173, ADR-174):
 * the tracker, one pasted link to the project, and how far back to import — chosen from
 * the counts the tracker gives for each horizon. Nothing is stored before "Bind": the link
 * is checked against the tracker under the caller's own key, the way the bind itself will
 * check it, and a refusal is shown next to the link that caused it.
 */
// The trackers this installation reads (ADR-230): a tracker the build has no adapter for is
// neither offered nor named.
function TrackerChoices({
  selected,
  onSelect,
}: {
  selected: TicketProviderKey | null
  onSelect: (key: TicketProviderKey) => void
}) {
  return (
    <div className="mt-3 space-y-1">
      <NamedTrackers>
        {(p) => <TrackerRow spec={p} selected={selected === p.key} onSelect={() => onSelect(p.key)} />}
      </NamedTrackers>
    </div>
  )
}

function OneTrackerNote() {
  const space = oneIdSpace(useNamedTrackers())
  return <>A project reads tickets from one tracker{space && `: ${space}`}.</>
}

export function BindTicketSourceDialog({
  projectId,
  open,
  onOpenChange,
}: {
  projectId: string
  open: boolean
  onOpenChange: (o: boolean) => void
}) {
  const resolve = useResolveTicketSource(projectId)
  const add = useAddTicketSource(projectId)
  const [provider, setProvider] = useState<TicketProviderKey | null>(null)
  const [link, setLink] = useState('')
  const [checked, setChecked] = useState<Checked | null>(null)
  const [horizon, setHorizon] = useState<HorizonId | null>(null)
  const [refusal, setRefusal] = useState<string | null>(null)
  const [bindRefusal, setBindRefusal] = useState<string | null>(null)

  // Reset on each opening — a snapshot compared during render, as the forge dialog does, so
  // a reopened dialog never paints the previous binding for a frame.
  const [openSnapshot, setOpenSnapshot] = useState(open)
  if (openSnapshot !== open) {
    setOpenSnapshot(open)
    if (open) {
      setProvider(null)
      setLink('')
      setChecked(null)
      setHorizon(null)
      setRefusal(null)
      setBindRefusal(null)
    }
  }

  const spec = provider ? ticketProvider(provider) : undefined
  // A checked link is valid only while the field still says what was checked.
  const current = checked && checked.link === link.trim() ? checked : null

  const stepTracker: Step = provider ? 'done' : 'active'
  const stepProject: Step = !provider ? 'pending' : current ? 'done' : 'active'
  const stepHorizon: Step = !current ? 'pending' : 'active'

  const handleCheck = async () => {
    if (!provider || !link.trim()) return
    setRefusal(null)
    const now = new Date()
    const starts = Object.fromEntries(
      HORIZONS.map((h) => [h.id, horizonStart(h.months, now)]),
    ) as Record<HorizonId, number | null>
    try {
      const resolved = await resolve.mutateAsync({
        provider,
        project_url: link.trim(),
        since: HORIZONS.map((h) => starts[h.id]),
      })
      const counts = Object.fromEntries(
        HORIZONS.map((h, i) => [h.id, resolved.counts[i]?.tickets ?? null]),
      ) as Record<HorizonId, number | null>
      setChecked({ link: link.trim(), resolved, starts, counts })
      setHorizon(defaultHorizon(counts))
    } catch (err) {
      const status = (err as { response?: { status?: number } })?.response?.status
      setRefusal(
        status === 403
          ? 'Only people who can edit this project’s tickets can bind ticket sources.'
          : extractApiError(err, 'Could not check that link. Try again.'),
      )
    }
  }

  const handleBind = async () => {
    if (!provider || !current || !horizon || !spec) return
    setBindRefusal(null)
    try {
      const source = await add.mutateAsync({
        provider,
        project_url: current.link,
        import_since: current.starts[horizon],
      })
      toast.success(
        `Bound ${spec.displayName} ${spec.projectNoun} “${source.project_identifier}”, importing ${describeHorizon(source.import_since)}.`,
      )
      onOpenChange(false)
    } catch (err) {
      // 409: this project cannot hold the binding (a second tracker, a second repository,
      // the same one twice) — state-service's sentence says which and what to do instead.
      setBindRefusal(extractApiError(err, 'Could not bind it. Try again.'))
    }
  }

  const widest = current
    ? Math.max(0, ...Object.values(current.counts).map((c) => c ?? 0))
    : 0

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl gap-0 overflow-hidden p-0">
        <div className="h-0.5 w-full bg-gradient-to-r from-foreground/40 via-foreground to-foreground/20" />

        <div className="border-b border-border/60 px-6 pt-5 pb-4">
          <div className="flex items-baseline gap-3 font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/60">
            <span>tickets</span>
            <span className="text-muted-foreground/30">/</span>
            <span>sources</span>
            <span className="text-muted-foreground/30">/</span>
            <span>bind</span>
          </div>
          <DialogTitle className="mt-2 text-xl font-semibold tracking-tight">
            Bind a ticket source
          </DialogTitle>
          <DialogDescription className="mt-1 text-xs text-muted-foreground">
            Its tickets are read under your own credentials, distilled into this project’s
            knowledge and kept in sync. <OneTrackerNote />
          </DialogDescription>
        </div>

        <div className="max-h-[62vh] min-w-0 space-y-5 overflow-y-auto px-6 py-4">
          {/* 01 TRACKER */}
          <section>
            <SectionHeader
              num="01"
              label="tracker"
              state={stepTracker}
              summary={spec?.displayName}
              onChange={
                provider
                  ? () => {
                      setProvider(null)
                      setChecked(null)
                      setHorizon(null)
                      setRefusal(null)
                    }
                  : undefined
              }
            />
            {stepTracker === 'active' && (
              <TrackerChoices selected={provider} onSelect={setProvider} />
            )}
          </section>

          {/* 02 PROJECT */}
          {spec && (
            <section>
              <SectionHeader
                num="02"
                label={spec.projectNoun}
                state={stepProject}
                summary={current?.resolved.project_identifier}
              />
              <ProjectLinkForm
                spec={spec}
                link={link}
                onLinkChange={(value) => {
                  setLink(value)
                  if (refusal) setRefusal(null)
                  if (bindRefusal) setBindRefusal(null)
                }}
                refusal={refusal}
                current={current}
                pending={resolve.isPending}
                onCheck={() => void handleCheck()}
              />
            </section>
          )}

          {/* 03 HORIZON */}
          {spec && current && horizon && (
            <section>
              <SectionHeader
                num="03"
                label="import"
                state={stepHorizon}
                summary={HORIZONS.find((h) => h.id === horizon)?.label.toLowerCase()}
              />
              <div role="radiogroup" aria-label="How far back to import" className="mt-3 space-y-1">
                {HORIZONS.map((h) => (
                  <HorizonRow
                    key={h.id}
                    label={h.label}
                    count={current.counts[h.id]}
                    widest={widest}
                    selected={horizon === h.id}
                    onSelect={() => setHorizon(h.id)}
                  />
                ))}
              </div>
              <p className="mt-2 text-xs text-muted-foreground">
                Counted by {spec.displayName} by last update. Every imported ticket is read and
                distilled by the agent, so a wide horizon on a busy tracker takes days — you can
                move it later from the source’s row.
              </p>
            </section>
          )}

          {spec && current && horizon && (
            <section className="border-t border-border/60 pt-4">
              <div className="mb-2 font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/60">
                · staged
              </div>
              <pre className="overflow-x-auto rounded-sm border border-border/60 bg-muted/20 p-3 font-mono text-xs leading-relaxed">
                {stagedPreview(spec, current, horizon)}
              </pre>
            </section>
          )}

          {bindRefusal && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-sm border border-destructive/40 bg-destructive/5 p-3 text-sm"
            >
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
              <p className="min-w-0 break-words">{bindRefusal}</p>
            </div>
          )}
        </div>

        <div className="flex items-center justify-between gap-2 border-t border-border/60 bg-muted/20 px-6 py-3">
          <span className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/50">
            ai council · tickets · bind
          </span>
          <div className="flex items-center gap-2">
            <Button
              variant="ghost"
              size="sm"
              onClick={() => onOpenChange(false)}
              className="font-mono text-[11px] uppercase tracking-[0.18em]"
            >
              cancel
            </Button>
            <Button
              size="sm"
              disabled={!current || !horizon || add.isPending}
              onClick={() => void handleBind()}
              className="font-mono text-[11px] uppercase tracking-[0.18em]"
            >
              {add.isPending && <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />}
              bind source
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  )
}
