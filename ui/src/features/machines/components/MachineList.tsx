import { Trash2 } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { formatAbsoluteDate } from '@/lib/format-date'
import { cn } from '@/lib/utils'
import { useServedHooksVersion, type HookMachine } from '../api/use-machines'
import {
  machineMark,
  machineVerdict,
  programBuild,
  reportedAgo,
  systemName,
  versionStanding,
  type MachineTone,
} from '../lib/standing'
import { AgentRow } from './AgentRow'

/**
 * Computers with Council's hooks, one row each, for both readers (HK-D11): System health (every
 * person's, `showOwner`) and Profile (one's own, `onRemove`). A row answers first whether there is
 * anything to fix (HK-7.11): its rail and verdict are red when the computer reported a problem — the
 * sentences its own hook says to its person — grey when it stopped reporting, green otherwise; then
 * whether its install is older than what Council hands out; then one line per agent, details on
 * request. Rows that need attention come first, silent ones last. Each row also carries the mark of
 * the computer's random id, because a person's two machines can name the same system (defect
 * 5c012fa1); the full id is in its title.
 */

type RowProps = {
  machine: HookMachine
  showOwner: boolean
  onRemove?: (machine: HookMachine) => void
  removing: boolean
}

function RemoveButton({ label, disabled, onClick }: { label: string; disabled: boolean; onClick: () => void }) {
  return (
    <Button
      variant="ghost"
      size="sm"
      className="ml-auto h-7 shrink-0 text-muted-foreground"
      disabled={disabled}
      onClick={onClick}
      aria-label={label}
    >
      <Trash2 className="mr-1.5 h-3.5 w-3.5" />
      Remove
    </Button>
  )
}

/** Remove sits in the header line, so the sentences below keep the row's whole width on a phone. */
function MachineHeader({ machine, showOwner, onRemove, removing, where }: RowProps & { where: string }) {
  const mark = machineMark(machine)
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5">
      <span className="min-w-0 break-words font-semibold tracking-tight">
        {showOwner ? machine.owner_name || machine.owner_email || machine.owner_id : where || 'This computer'}
      </span>
      {mark && (
        <span
          data-testid="machine-mark"
          className="shrink-0 font-mono text-xs text-muted-foreground/70"
          title={`computer ${machine.machine_id}`}
        >
          {mark}
        </span>
      )}
      {showOwner && machine.owner_email && (
        <span className="font-mono text-xs text-muted-foreground/70">{machine.owner_email}</span>
      )}
      <span className="font-mono text-xs text-muted-foreground/70"
        title={`${formatAbsoluteDate(machine.reported_at)} · computer ${machine.machine_id}`}
      >
        reported {reportedAgo(machine.reported_at)}
      </span>
      {onRemove && (
        <RemoveButton label={`Remove ${where || 'this computer'}`} disabled={removing} onClick={() => onRemove(machine)} />
      )}
    </div>
  )
}

const RAIL: Record<MachineTone, string> = {
  attention: 'border-l-destructive/70',
  silent: 'border-l-muted-foreground/40',
  quiet: 'border-l-emerald-500/70',
}

function MachineVerdict({ machine }: { machine: HookMachine }) {
  const verdict = machineVerdict(machine)
  return (
    <div className="space-y-1">
      <p data-testid="machine-verdict" className={cn('text-sm font-medium', verdict.tone === 'attention' && 'text-destructive')}>
        {verdict.title}
      </p>
      {machine.problems.length > 0 && verdict.stale && (
        <p data-testid="machine-last-report" className="text-sm text-muted-foreground">
          Its last report, {reportedAgo(machine.reported_at)}, said:
        </p>
      )}
      {machine.problems.length > 0 && (
        <ul className={cn('space-y-1 break-words text-sm leading-relaxed', verdict.stale ? 'text-muted-foreground' : 'text-destructive')}>
          {machine.problems.map((problem) => <li key={problem}>{problem}</li>)}
        </ul>
      )}
      {verdict.tone === 'silent' && (
        <p className="text-sm text-muted-foreground">
          A computer reports each time an agent starts a session there; this one has said nothing for more than{' '}
          {machine.silent_after_hours} hours. It may be off, or AI Council may have been removed from it. What follows is
          its last report.
        </p>
      )}
    </div>
  )
}

/**
 * Which build computed the row (HK-7.50), and how its version stands against the one Council hands
 * out now. A build the checkout has moved past is said before anything it judged, because every
 * count below is that program's verdict — the installer run again is the whole of the fix.
 */
function VersionNote({ machine, served }: { machine: HookMachine; served: string | undefined }) {
  const standing = versionStanding(machine, served)
  const build = programBuild(machine)
  const says = standing === 'link'
    ? 'Installed from a working copy of AI Council, so it does not update itself.'
    : 'Runs an older version of AI Council\u2019s hooks than this AI Council hands out. It updates at the next agent session; the list below may then grow shorter.'
  const tone = standing === 'older' ? 'text-amber-700 dark:text-amber-400' : 'text-muted-foreground'
  return (
    <>
      {build.says && (
        <p data-testid="machine-build" className="text-sm text-muted-foreground">
          {build.says}.
        </p>
      )}
      {build.stale && (
        <p data-testid="machine-program-stale" className="text-sm text-amber-700 dark:text-amber-400">
          That build is older than this checkout, so what follows came from the older program. Run the
          installer again to have its numbers up to date.
        </p>
      )}
      {standing !== 'current' && standing !== 'unknown' && (
        <p data-testid="machine-version" className={cn('text-sm', tone)}>{says}</p>
      )}
    </>
  )
}

function MachineRow(props: RowProps & { served: string | undefined }) {
  const { machine, showOwner, served } = props
  const where = systemName(machine)
  const tone = machineVerdict(machine).tone
  return (
    <div
      data-testid="machine-row"
      data-working={String(tone === 'quiet')}
      data-tone={tone}
      className={cn('min-w-0 space-y-2 border-l-2 py-3 pl-4', RAIL[tone])}
    >
      <MachineHeader {...props} where={where} />
      {showOwner && where && <div className="text-sm text-muted-foreground">{where}</div>}
      <MachineVerdict machine={machine} />
      <VersionNote machine={machine} served={served} />
      {machine.agents.length > 0 && (
        <ul className="divide-y divide-border/50">
          {machine.agents.map((agent) => <AgentRow key={agent.id} agent={agent} />)}
        </ul>
      )}
    </div>
  )
}

function NoMachines() {
  return (
    <div data-testid="machines-empty" className="border-l border-border/50 pl-5 text-sm leading-relaxed text-muted-foreground">
      No computer has reported yet. A computer reports when AI Council&apos;s hooks are installed on it
      with an API key, and again each time they check for an update.
    </div>
  )
}

export function MachineList({
  machines,
  showOwner = false,
  onRemove,
  removingId,
}: {
  machines: HookMachine[]
  showOwner?: boolean
  onRemove?: (machine: HookMachine) => void
  removingId?: string
}) {
  const served = useServedHooksVersion().data
  if (machines.length === 0) return <NoMachines />
  const rank: Record<MachineTone, number> = { attention: 0, silent: 2, quiet: 1 }
  const ordered = [...machines].sort((a, b) => rank[machineVerdict(a).tone] - rank[machineVerdict(b).tone])
  return (
    <div className="space-y-2">
      {ordered.map((machine) => (
        <MachineRow
          key={`${machine.owner_id}/${machine.machine_id}`}
          machine={machine}
          showOwner={showOwner}
          onRemove={onRemove}
          removing={removingId === machine.machine_id}
          served={served}
        />
      ))}
    </div>
  )
}
