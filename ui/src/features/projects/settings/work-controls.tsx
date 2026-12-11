import { Input } from '@/components/ui/input'
import { KINDS_EXPLAINED, TodayByKind, WaitingByKind } from '@/features/knowledge-review/components/queue-by-kind'
import type { AgentWorkQueue } from './api/use-knowledge-review-settings'

/**
 * The pieces every setting of an agent's work on a project shares (KC-2.18): the line that says
 * what waits and how much of today's budget went to the agent, and the field that sets the budget.
 * Knowledge review and ticket distillation draw them the same way, so a person reads both pages
 * with one vocabulary.
 */

const FIGURE = new Intl.NumberFormat('en-US')

import type { WorkUnit } from './work-budget'

/** What the «shown to agents» count cannot see, said where it is read (KR-9, KR-11). */
const READ_BLIND_SPOT =
  'Counted from what the editor hook showed agents. Entries agents read through MCP tools only are not counted, ' +
  'and wait with the rest.'

function count(n: number, unit: WorkUnit): string {
  return `${FIGURE.format(n)} ${n === 1 ? unit.one : unit.many}`
}

/** What a person asked for, which is taken first and outside the daily budget (R-KR-53). */
function AskedClause({ asked, unit }: Readonly<{ asked: number; unit: WorkUnit }>) {
  if (asked === 0) {
    return null
  }
  return (
    <>
      <span className="tabular-nums text-foreground">{FIGURE.format(asked)}</span> of the {unit.many}{' '}
      {asked === 1 ? 'was' : 'were'} asked for — reviewed first, outside the daily budget.{' '}
    </>
  )
}

/**
 * What agents were shown lately, which goes next (KR-9). Said only with the days the weights cover: 0
 * means no sweep has read them since the weights meant something else (a lifetime count of every
 * delivery), and calling those «shown in full» would be a claim nobody measured.
 */
function ReadClause({ queue, afterAsked }: Readonly<{ queue: AgentWorkQueue; afterAsked: boolean }>) {
  const read = queue.read_window_days > 0 ? (queue.read_waiting ?? 0) : 0
  if (read === 0) {
    return null
  }
  return (
    <span title={READ_BLIND_SPOT}>
      <span className="tabular-nums text-foreground">{FIGURE.format(read)}</span> of them{' '}
      {read === 1 ? 'was' : 'were'} shown to agents in full in the last{' '}
      {FIGURE.format(queue.read_window_days)} days — reviewed {afterAsked ? 'next' : 'first'}.{' '}
    </span>
  )
}

/**
 * What waits, by kind where the server said (KR-27). Half an answer, or a server older than the
 * counts, is the one number it has always been: a count it did not give is never drawn as 0.
 */
function WaitingClause({
  queue,
  waiting,
  unit,
  waitsFor,
}: Readonly<{ queue: AgentWorkQueue; waiting: number; unit: WorkUnit; waitsFor: string }>) {
  const probes = queue.probes_waiting ?? 0
  const { waiting_code: code, waiting_pairs: pairs } = queue
  if (code != null && pairs != null && waiting + probes > 0) {
    return (
      <span title={KINDS_EXPLAINED}>
        <WaitingByKind waiting={waiting} code={code} pairs={pairs} probes={probes} />{' '}
      </span>
    )
  }
  return (
    <>
      <span className="tabular-nums text-foreground">{count(waiting, unit)}</span>{' '}
      {waiting === 1 ? 'waits' : 'wait'} for {waitsFor}
      {probes > 0 && (
        <>
          , and <span className="tabular-nums text-foreground">{FIGURE.format(probes)}</span>{' '}
          measurement {probes === 1 ? 'probe' : 'probes'}
        </>
      )}
      .{' '}
    </>
  )
}

/** Today's counts by kind (KR-27), or null where there is nothing to split or the server did not say. */
function todayByKind(queue: AgentWorkQueue): { code: number; pairs: number; probes: number } | null {
  const { taken_today_code: code, taken_today_pairs: pairs } = queue
  const probes = queue.probes_today ?? 0
  if (code == null || pairs == null || code + pairs + probes === 0) {
    return null
  }
  return { code, pairs, probes }
}

/** How much went to the agent today, as one number, with the share the measurement took (KR-18). */
function SpentClause({ spent, probes, handedTo }: Readonly<{ spent: number; probes: number; handedTo: string }>) {
  return (
    <>
      <span className="tabular-nums text-foreground">{FIGURE.format(spent)}</span> went
      to {handedTo} today
      {probes > 0 && (
        <>
          , <span className="tabular-nums text-foreground">{FIGURE.format(probes)}</span> of them
          measurement {probes === 1 ? 'probe' : 'probes'}
        </>
      )}
    </>
  )
}

/**
 * What waits and how much went to the agent today — or why that could not be read. A count the
 * server did not give is never drawn as 0.
 */
export function WorkQueueLine({
  queue,
  enabled,
  dailyBudget,
  unit,
  waitsFor,
  handedTo,
  isDefault = false,
}: Readonly<{
  queue: AgentWorkQueue
  enabled: boolean
  dailyBudget: number | null
  unit: WorkUnit
  /** What the work is: "review", "distillation". */
  waitsFor: string
  /** Who it went to: "the reviewer", "the agent". */
  handedTo: string
  /** True when nobody chose this budget and the installation's own applies (KR-6). The number
   * alone cannot say it, and a reader deciding whether to raise it needs to know which it is. */
  isDefault?: boolean
}>) {
  if (queue.unknown_reason || queue.waiting === null || queue.spent_today === null) {
    return (
      <p className="text-xs text-muted-foreground" data-testid="work-queue">
        How much waits could not be read: {queue.unknown_reason || 'the server sent no counts'}.
      </p>
    )
  }
  const waiting = queue.waiting
  if (!enabled) {
    return (
      <p className="text-xs text-muted-foreground" data-testid="work-queue">
        Switched off. <span className="tabular-nums text-foreground">{count(waiting, unit)}</span>{' '}
        {waiting === 1 ? 'waits' : 'wait'} and stay as they are until it is switched on.
      </p>
    )
  }
  const whose = isDefault ? ' (the default)' : ''
  // null: the queue has no requests a person made, or the server did not say — not drawn.
  const asked = queue.requested ?? 0
  const today = todayByKind(queue)
  return (
    <p className="text-xs leading-relaxed text-muted-foreground" data-testid="work-queue">
      <WaitingClause queue={queue} waiting={waiting} unit={unit} waitsFor={waitsFor} />
      <AskedClause asked={asked} unit={unit} />
      <ReadClause queue={queue} afterAsked={asked > 0} />
      {today ? (
        <TodayByKind code={today.code} pairs={today.pairs} probes={today.probes} />
      ) : (
        <SpentClause spent={queue.spent_today} probes={queue.probes_today ?? 0} handedTo={handedTo} />
      )}
      <BudgetClause queue={queue} dailyBudget={dailyBudget} whose={whose} asked={asked} afterList={today !== null} />.
    </p>
  )
}

/**
 * What is left of today's budget, or that it is spent and when it starts again (KC-2.18). After a list
 * of kinds a comma would read as one more of them, so a semicolon parts them (KR-27).
 */
function BudgetClause({
  queue,
  dailyBudget,
  whose,
  asked,
  afterList,
}: Readonly<{ queue: AgentWorkQueue; dailyBudget: number | null; whose: string; asked: number; afterList: boolean }>) {
  if (dailyBudget === null || queue.budget_left === null) return null
  if (queue.budget_left === 0) {
    return (
      <>
        ; today’s <span className="tabular-nums">{FIGURE.format(dailyBudget)}</span>
        {whose} are spent, and {asked > 0 ? 'the rest' : 'the work'} starts again at{' '}
        {queue.resets_at}
      </>
    )
  }
  return (
    <>
      {afterList ? '; ' : ', '}
      <span className="tabular-nums text-foreground">{FIGURE.format(queue.budget_left)}</span>{' '}
      of <span className="tabular-nums">{FIGURE.format(dailyBudget)}</span>
      {whose} left until {queue.resets_at}
    </>
  )
}

/**
 * The field that sets how many units go to the agent per day.
 *
 * Without `defaultBudget` the field has two states, as it always had: a number, or empty for no
 * limit. With one it has three (KR-6), because an empty field and no limit stopped being the same
 * thing: empty means the installation's own number, which the placeholder names, and no limit is a
 * choice of its own — `noLimit`, a box under the field that empties and disables it. The box sits
 * beside the number rather than in the number, so neither state can be mistaken for the other.
 */
export function DailyBudgetField({
  id,
  label,
  value,
  problem,
  resetsAt,
  unit,
  disabled,
  onChange,
  testId,
  defaultBudget,
  noLimit,
}: Readonly<{
  id: string
  label: string
  value: string
  problem: string
  resetsAt: string
  unit: WorkUnit
  disabled: boolean
  onChange: (value: string) => void
  testId: string
  /** The installation's own number, which an empty field means. Omitted: empty means no limit. */
  defaultBudget?: number
  /** The "no limit" choice, when there is one to make. */
  noLimit?: { checked: boolean; onChange: (checked: boolean) => void }
}>) {
  const off = noLimit?.checked ?? false
  return (
    <div className="min-w-0 space-y-1.5">
      <label htmlFor={id} className="text-sm font-medium">
        {label}
      </label>
      <Input
        id={id}
        data-testid={testId}
        inputMode="numeric"
        // The placeholder says what an EMPTY field means, and that changes with the box: ticked, the
        // field is disabled and there is no limit, so naming the default there would read as the
        // default being in force.
        placeholder={off || defaultBudget === undefined ? 'No limit' : `${FIGURE.format(defaultBudget)} (default)`}
        value={off ? '' : value}
        onChange={(e) => onChange(e.target.value)}
        disabled={disabled || off}
        aria-invalid={problem ? true : undefined}
        className="h-9 tabular-nums"
      />
      {noLimit && (
        <label className="flex cursor-pointer items-center gap-2 text-xs text-muted-foreground has-[:disabled]:cursor-not-allowed">
          <input
            type="checkbox"
            data-testid="budget-no-limit"
            checked={noLimit.checked}
            onChange={(e) => noLimit.onChange(e.target.checked)}
            disabled={disabled}
            className="h-3.5 w-3.5 shrink-0 accent-foreground"
          />
          No daily limit
        </label>
      )}
      {problem ? (
        <p className="text-xs text-destructive">{problem}</p>
      ) : (
        <p className="text-xs leading-relaxed text-muted-foreground">
          How many {unit.many} the agent is given per day; the day starts at {resetsAt}.{' '}
          {defaultBudget === undefined
            ? 'Empty is no limit.'
            : `Empty — the installation’s own ${FIGURE.format(defaultBudget)}.`}
        </p>
      )}
    </div>
  )
}
