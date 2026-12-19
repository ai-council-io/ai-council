import { useState, type ReactNode } from 'react'
import {
  kindLabels, observedSum,
  type ReviewQueueControls, type ReviewQueueDiagnostics, type ReviewQueueFlow, type ReviewQueueStock,
} from '../lib/queue-diagnostics'

const figure = new Intl.NumberFormat('en-US')
const signed = new Intl.NumberFormat('en-US', { signDisplay: 'exceptZero' })
const utc = new Intl.DateTimeFormat('en-GB', {
  dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC',
})
const noEvents = 'No dated event was recorded in this window.'

function stamp(value: string) {
  return `${utc.format(new Date(value))} UTC`
}

function duration(seconds: number) {
  const days = Math.floor(seconds / 86400)
  const hours = Math.floor((seconds % 86400) / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  if (days) return `${days} d ${hours} h`
  if (hours) return `${hours} h ${minutes} min`
  return minutes ? `${minutes} min` : 'under a minute'
}

function Unknown({ reason }: Readonly<{ reason: string }>) {
  return <span title={reason} aria-label={reason}>—</span>
}

function number(value: number | null | undefined, reason = noEvents) {
  return value == null ? <Unknown reason={reason} /> : figure.format(value)
}

function date(value: string | undefined) {
  return value ? stamp(value) : <Unknown reason={noEvents} />
}

function Fact({ label, children }: Readonly<{ label: string; children: ReactNode }>) {
  return (
    <div className="min-w-0">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="break-words font-medium tabular-nums text-foreground">{children}</dd>
    </div>
  )
}

function QueueTotal({ report }: Readonly<{ report: ReviewQueueDiagnostics }>) {
  const count = (kind: string) => {
    const stock = report.stock[kind]
    return stock ? stock.pending + stock.leased : 0
  }
  const requests = Object.keys(report.stock).filter((kind) => kind !== 'probe').reduce((n, kind) => n + count(kind), 0)
  return (
    <p>
      <strong className="text-foreground">{figure.format(requests)} requests</strong> in the queue.
      {' '}{figure.format(count('pair') + count('revision_conflict'))} pairs,
      {' '}{figure.format(count('code_change') + count('first_full'))} code requests
      {count('unattributed') > 0 && <>, {figure.format(count('unattributed'))} unattributed</>}.
      {' '}{figure.format(report.unique_entries)} unique knowledge entries across the requests.
      {' '}{figure.format(count('probe'))} calibration probes in addition.
    </p>
  )
}

function Budget({ report, controls }: Readonly<QueueProps>) {
  const today = report.days.at(-1)
  const spend = (kind: string) => today?.by_kind[kind]?.within_budget ?? 0
  const limit = controls?.daily_budget
  const why = controls?.unknown_reason ?? (controls == null ? 'Project settings were unavailable.' : null)
  return (
    <p>
      <strong className="text-foreground">{figure.format(report.today_spent)} used today (UTC)</strong>.
      {' '}Daily limit {why ? <Unknown reason={why} /> : limit == null ? 'unlimited' : figure.format(limit)}.
      {' '}{figure.format(spend('code_change') + spend('first_full'))} code,
      {' '}{figure.format(spend('pair') + spend('revision_conflict'))} pairs,
      {' '}{figure.format(spend('probe'))} probes
      {spend('unattributed') > 0 && <>, {figure.format(spend('unattributed'))} unattributed</>}.
      {why && <> {why}</>}
    </p>
  )
}

function CalibrationWaiting({ report, controls }: Readonly<QueueProps>) {
  const share = report.probe_share
  if (!share?.exhausted_while_competing || controls?.daily_budget !== share.daily_budget ||
    controls?.enabled === false || report.today_spent >= share.daily_budget || report.account_hold_until) {
    return null
  }
  return (
    <p>Automatic calibration is waiting for its next share of the budget while regular reviews are ready.
      {' '}Today's calibration allowance during competition is {figure.format(share.allowance)}.</p>
  )
}

function WaitingReasons({ report, controls }: Readonly<QueueProps>) {
  const quiet = Object.values(report.stock).reduce((total, stock) => total + stock.quiet, 0)
  const atLimit = controls?.daily_budget != null && report.today_spent >= controls.daily_budget
  return (
    <>
      {controls?.enabled === false && <p>Knowledge review is switched off in project settings.</p>}
      {controls?.enabled !== false && atLimit && <p>Daily budget spent. The next budget starts at 00:00 UTC.</p>}
      <CalibrationWaiting report={report} controls={controls} />
      {controls?.enabled !== false && report.account_hold_until && (
        <p>Reviewer account on hold until {stamp(report.account_hold_until)}.</p>
      )}
      {controls?.enabled !== false && !report.account_hold_until && report.worker_unreached_at && (
        <p>A run could not reach a worker at {stamp(report.worker_unreached_at)}. No later reviewer outcome was recorded.</p>
      )}
      {quiet > 0 && <p>{figure.format(quiet)} {quiet === 1 ? 'request is' : 'requests are'} still in the quiet window.</p>}
    </>
  )
}

function PairWait({ report }: Readonly<{ report: ReviewQueueDiagnostics }>) {
  const pairs = report.stock.pair
  if (!pairs?.ready) return null
  const last = report.last_take_in_window.pair
  const from = pairs.earliest_eligible_at
  const firstDay = report.days[0]?.date_utc
  const fromMs = Math.max(Date.parse(from ?? ''), Date.parse(last ?? firstDay ?? ''))
  const elapsed = (Date.parse(report.as_of) - fromMs) / 1000
  return (
    <p>
      {figure.format(pairs.ready)} ordinary pairs ready.{' '}
      {elapsed > 0 ? <>No ordinary pair take recorded for {duration(elapsed)}. </> : null}
      {last ? <>Last taken {stamp(last)}.</> : 'No ordinary pair taken in the recorded window.'}
    </p>
  )
}

function RecordedFlow({ entries }: Readonly<{ entries: ReviewQueueFlow[] }>) {
  return (
    <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
      <Fact label="Arrived">{number(observedSum(entries.map((flow) => flow.created)))}</Fact>
      <Fact label="Reopened">{number(observedSum(entries.map((flow) => flow.reopened)))}</Fact>
      <Fact label="Removed without an answer">{number(observedSum(entries.flatMap((f) => [f.closed_without_model, f.other_exits])))}</Fact>
      <Fact label="Answered">{number(observedSum(entries.map((flow) => flow.answered)))}</Fact>
    </dl>
  )
}

function RecordedSpend({ report }: Readonly<{ report: ReviewQueueDiagnostics }>) {
  return (
    <dl aria-label="Recorded budget use by kind for the period" className="grid grid-cols-2 gap-2 sm:grid-cols-3">
      {Object.keys(report.stock).map((kind) => (
        <Fact label={kindLabels[kind] ?? kind} key={kind}>
          {number(observedSum(report.days.map((day) => day.by_kind[kind]?.within_budget)))}
        </Fact>
      ))}
    </dl>
  )
}

function QueueBalance({ report }: Readonly<{ report: ReviewQueueDiagnostics }>) {
  const balance = report.balance
  if (!balance) return <p>Queue change and balance — no independent opening count was recorded in this window.</p>
  return (
    <p data-testid="review-queue-balance">
      Queue change since {stamp(balance.baseline_at)} <strong>{signed.format(balance.observed_change)}</strong>.
      {' '}Recorded change {signed.format(balance.recorded_change)}.
      {' '}Unexplained difference <strong>{signed.format(balance.residual)}</strong>.
      {' '}Opening count {figure.format(balance.baseline_open)}.
    </p>
  )
}

function StockFacts({ stock }: Readonly<{ stock: ReviewQueueStock }>) {
  return (
    <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
      <Fact label="Open">{number(stock.pending + stock.leased)}</Fact>
      <Fact label="Ready">{number(stock.ready)}</Fact>
      <Fact label="Deferred">{number(stock.deferred)}</Fact>
      <Fact label="Active lease">{number(stock.held)}</Fact>
      <Fact label="Oldest ready age">
        {stock.oldest_ready_age_s != null ? duration(stock.oldest_ready_age_s) :
          <Unknown reason={stock.ready ? 'The ready requests have no recorded start date.' : 'No ready requests.'} />}
      </Fact>
      <Fact label="Shown and waiting over 72 h">{number(stock.shown_waiting_over_72_h)}</Fact>
      <Fact label="Unknown dates">{number(stock.unknown_dates)}</Fact>
      <Fact label="Owner requests">{number(stock.owner_requested)}</Fact>
    </dl>
  )
}

function DayFacts({ flow }: Readonly<{ flow: ReviewQueueFlow }>) {
  return (
    <div className="space-y-2">
      <RecordedFlow entries={[flow]} />
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Fact label="Budget used">{number(flow.within_budget)}</Fact>
        <Fact label="Owner takes outside budget">{number(flow.owner_takes)}</Fact>
        <Fact label="Recorded net change">{number(flow.recorded_net_change)}</Fact>
        <Fact label="Unknown exit dates">{number(flow.unknown_exit_dates)}</Fact>
      </dl>
    </div>
  )
}

function KindDetails({ report, kind, flow }: Readonly<{
  report: ReviewQueueDiagnostics; kind: string; flow?: ReviewQueueFlow
}>) {
  const stock = report.stock[kind]
  return (
    <section className="min-w-0 space-y-2 border-t border-border pt-3">
      <h4 className="font-medium text-foreground">{kindLabels[kind] ?? kind}</h4>
      <StockFacts stock={stock} />
      <p>Due for closure {number(stock.due_to_close)}. Waiting to retry {number(stock.waiting_for_retry)}.
        {' '}Worker-unreached marks {number(stock.waiting_for_worker)}.</p>
      {flow && <DayFacts flow={flow} />}
      <p>Last answer {date(report.last_answer_in_window[kind])}. Last taken {date(report.last_take_in_window[kind])}.</p>
    </section>
  )
}

function UtcDay({ days, value, select }: Readonly<{
  days: ReviewQueueDiagnostics['days']; value: string; select: (date: string) => void
}>) {
  return (
    <label className="flex flex-wrap items-center gap-2">
      UTC day
      <select className="max-w-full rounded border border-border bg-background px-2 py-1 text-foreground"
        value={value} onChange={(event) => select(event.target.value)}>
        {days.map((day) => <option key={day.date_utc} value={day.date_utc}>
          {day.date_utc}{day.partial ? ' (partial)' : ''}
        </option>)}
      </select>
    </label>
  )
}

function QueueDetails({ report }: Readonly<{ report: ReviewQueueDiagnostics }>) {
  const [selected, select] = useState('')
  const day = report.days.find((item) => item.date_utc === selected) ?? report.days.at(-1)
  return (
    <details className="min-w-0 rounded-md border border-border px-3 py-2">
      <summary className="cursor-pointer font-medium text-foreground">Queue details</summary>
      <div className="mt-3 space-y-3">
        <p>Measured {stamp(report.as_of)}. Dated events describe the history still recorded in the queue.
          {' '}A dash means no dated event or measurement was available.</p>
        <UtcDay days={report.days} value={day?.date_utc ?? ''} select={select} />
        <p>Independent count {day?.observed_at ? <>{number(day.observed_open)} at {stamp(day.observed_at)}</> :
          <Unknown reason="No independent count was recorded on this UTC day." />}</p>
        {Object.keys(report.stock).map((kind) => <KindDetails key={kind} report={report} kind={kind} flow={day?.by_kind[kind]} />)}
      </div>
    </details>
  )
}

interface QueueProps {
  report: ReviewQueueDiagnostics
  controls?: ReviewQueueControls | null
}

export function QueueDiagnostics({ report, controls }: Readonly<QueueProps>) {
  const entries = report.days.flatMap((day) => Object.values(day.by_kind))
  const first = report.days[0]?.date_utc
  const last = report.days.at(-1)?.date_utc
  return (
    <div className="min-w-0 space-y-2 text-sm leading-relaxed text-muted-foreground" data-testid="review-queue-diagnostics">
      <QueueTotal report={report} />
      <Budget report={report} controls={controls} />
      <WaitingReasons report={report} controls={controls} />
      <PairWait report={report} />
      <p>Recorded flow {first} to {last} UTC. Today is partial.</p>
      <RecordedFlow entries={entries} />
      <p>Recorded budget use over the same period</p>
      <RecordedSpend report={report} />
      <QueueBalance report={report} />
      <QueueDetails report={report} />
    </div>
  )
}
