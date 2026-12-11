import { CircleSlash } from 'lucide-react'

import { formatAbsoluteDate, formatRelativeTime } from '@/lib/format-date'
import { cn } from '@/lib/utils'
import { useHostProcesses, type HostProcess } from '../api/use-host-processes'
import { ConnectionCheckPanel } from './ConnectionCheckPanel'
import { verdictOf, type Verdict } from '../lib/section-verdicts'

/**
 * The two processes on the Council host that spawn the claude CLI (RN-1.0): is each alive, and
 * does the model answer through it.
 *
 * They are not in compose, so until RN-1.0 the page saw neither: a worker that took every job and
 * failed it looked alive, and the AI chat's bridge was not on the page at all. Each now counts how
 * its real calls ended, and Prometheus scrapes both. The verdict is the LATEST call's, said with
 * its own words — and a process that made no call since it started is "not measured", never
 * "no failures".
 */

/** What each process serves, in the words of the screens a person uses. */
const SERVES: Record<string, string> = {
  'claude-bridge': 'AI chat',
  'agent-job-worker': 'Host jobs: code and knowledge review, ticket and document ingest, branch names',
}

const OUTCOME_LABEL: Record<string, string> = {
  answered: 'answered',
  error_result: 'error result',
  account_limit: 'account limit',
  cli_failed: 'CLI failed',
}

const LEDGER_ORDER = ['answered', 'error_result', 'account_limit', 'cli_failed'] as const

const RAIL: Record<Verdict, string> = {
  answers: 'border-emerald-500/70',
  fails: 'border-destructive/55',
  down: 'border-destructive/55',
  // Amber, as for the watchdog above: neither a fault of the address nor a sign of health.
  limited: 'border-amber-500/70',
  unknown: 'border-amber-500/70',
}

function When({ iso }: { iso: string }) {
  return (
    <time dateTime={iso} title={formatAbsoluteDate(iso)} className="font-mono text-xs text-muted-foreground tabular-nums">
      {formatRelativeTime(iso)}
    </time>
  )
}

function NotScraped() {
  return (
    <p className="text-sm">
      Does not answer its scrape — what it does now is unknown, and its last counts are not shown.
    </p>
  )
}

function NotMeasured() {
  return (
    <p className="text-sm text-muted-foreground">
      No claude call since it started — whether the model answers through it is not measured.
    </p>
  )
}

function Answered({ row }: { row: HostProcess }) {
  return (
    <p className="text-sm">
      The model answered its latest call <When iso={row.latest_call_at} />.
    </p>
  )
}

function DidNotAnswer({ row, verdict }: { row: HostProcess; verdict: Verdict }) {
  return (
    <div className="space-y-1">
      <p className="text-sm">
        Its latest call ended with{' '}
        <span className={verdict === 'fails' ? 'text-destructive' : 'text-amber-500'}>
          {OUTCOME_LABEL[row.latest_call_outcome] ?? row.latest_call_outcome}
        </span>{' '}
        <When iso={row.latest_call_at} />
        {row.latest_answer_at ? (
          <>; the last answer came <When iso={row.latest_answer_at} />.</>
        ) : (
          <>; no call has been answered since it started.</>
        )}
      </p>
      {row.latest_failure_reason && (
        <p className="font-mono text-xs leading-relaxed break-words text-muted-foreground">
          {row.latest_failure_reason}
        </p>
      )}
    </div>
  )
}

function LatestCall({ row, verdict }: { row: HostProcess; verdict: Verdict }) {
  if (verdict === 'down') return <NotScraped />
  if (verdict === 'unknown') return <NotMeasured />
  if (verdict === 'answers') return <Answered row={row} />
  return <DidNotAnswer row={row} verdict={verdict} />
}

function Ledger({ calls }: { calls: Record<string, number> }) {
  return (
    <dl data-testid="call-ledger" className="flex flex-wrap gap-x-6 gap-y-1 text-xs">
      {LEDGER_ORDER.map((outcome) => (
        <div key={outcome} className="flex items-baseline gap-2">
          <dt className="text-muted-foreground">{OUTCOME_LABEL[outcome]}</dt>
          <dd className="font-mono tabular-nums">{calls[outcome] ?? 0}</dd>
        </div>
      ))}
    </dl>
  )
}

/**
 * Where its latest answered call went and who answered it. Both come from that answer, so before
 * the first answer an empty `base_url` means "nothing answered yet" — never "Anthropic".
 */
function AnswerSource({ row }: { row: HostProcess }) {
  if (!row.latest_answer_at) {
    return <p className="text-xs text-muted-foreground">Address: no answer yet, so not known.</p>
  }
  return (
    <dl className="grid gap-x-6 gap-y-1 text-xs sm:grid-cols-[auto_1fr]">
      <dt className="text-muted-foreground">Address</dt>
      <dd className="font-mono break-all">{row.base_url || 'Anthropic (no ANTHROPIC_BASE_URL)'}</dd>
      <dt className="text-muted-foreground">Answered by</dt>
      <dd className="font-mono break-all">{row.answered_by || 'not reported by this process'}</dd>
    </dl>
  )
}

/** Where its calls went, who said it answered, and how its calls ended since it started. */
function CallDetails({ row }: { row: HostProcess }) {
  return (
    <div className="space-y-2">
      <AnswerSource row={row} />
      <div className="space-y-1">
        <p className="text-xs text-muted-foreground">Calls since the process started</p>
        <Ledger calls={row.calls} />
      </div>
    </div>
  )
}

function ProcessRow({ row }: { row: HostProcess }) {
  const verdict = verdictOf(row)
  return (
    <div
      data-testid={`host-process-${row.process}`}
      data-verdict={verdict}
      className={cn('border-l-2 pl-5 py-4 space-y-3', RAIL[verdict])}
    >
      <div className="flex items-baseline gap-x-3 gap-y-1 flex-wrap">
        <span className="font-semibold tracking-tight">{row.process}</span>
        <span className="text-sm text-muted-foreground">{SERVES[row.process] ?? ''}</span>
      </div>
      <div data-testid="latest-call">
        {verdict === 'unknown' && <span className="sr-only">—</span>}
        <LatestCall row={row} verdict={verdict} />
      </div>
      {row.scrape_up && Object.keys(row.calls).length > 0 && <CallDetails row={row} />}
    </div>
  )
}

function Unreachable({ reason }: { reason: string }) {
  return (
    <div className="border-l-2 border-amber-500/70 pl-5 py-3 space-y-1 text-sm">
      <p>Prometheus did not answer, so this list says nothing about the host processes.</p>
      <p className="font-mono text-xs text-muted-foreground break-words">{reason}</p>
    </div>
  )
}

function NoHostProcess() {
  return (
    <div className="flex items-start gap-2 text-sm text-muted-foreground">
      <CircleSlash className="h-4 w-4 mt-0.5 shrink-0" />
      <p>
        Prometheus scrapes no host process. claude-bridge and agent-job-worker are scraped by the
        jobs with <code className="font-mono text-xs">runs_on: host</code> in prometheus.yml — without
        them nothing here can be measured, which is not the same as nothing being wrong.
      </p>
    </div>
  )
}

/** The check first: it does not read Prometheus, so it stays usable when the rows cannot be drawn. */
export function HostProcessesSection() {
  return (
    <div className="space-y-6">
      <ConnectionCheckPanel />
      <ProcessRows />
    </div>
  )
}

function ProcessRows() {
  const { data, isLoading, isError } = useHostProcesses()
  if (isLoading) return <p className="text-sm text-muted-foreground">Asking Prometheus…</p>
  if (isError || !data) {
    return (
      <p className="text-sm text-muted-foreground">
        The host-process report could not be read; this section says nothing about them.
      </p>
    )
  }
  if (!data.reachable) return <Unreachable reason={data.unreachable_reason} />
  if (data.processes.length === 0) return <NoHostProcess />
  return (
    <div className="space-y-2">
      {data.processes.map((row) => (
        <ProcessRow key={row.process} row={row} />
      ))}
    </div>
  )
}
