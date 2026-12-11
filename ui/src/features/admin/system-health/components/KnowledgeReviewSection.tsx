import { CircleSlash } from 'lucide-react'
import type { ReactNode } from 'react'
import { Link } from 'react-router'

import { Button } from '@/components/ui/button'
import { KINDS_EXPLAINED, TodayByKind, WaitingByKind } from '@/features/knowledge-review/components/queue-by-kind'
import { secondOpinionVerdict } from '@/features/knowledge-review/lib/second-opinion'
import { extractApiError } from '@/lib/api-errors'
import { formatBound as bound } from '@/lib/format-bound'
import { formatRelativeTime } from '@/lib/format-date'
import { cn } from '@/lib/utils'
import {
  useKnowledgeReview,
  useProjectNamesEverywhere,
  useRequestCalibration,
  type KnowledgeReviewCalibration,
  type KnowledgeReviewHealthReport,
  type KnowledgeReviewProjectHealth,
} from '../api/use-knowledge-review'

/**
 * How each project's knowledge review is doing (ADR-195, KC-2.9, R-KR-36): what waits for a reviewer
 * and why, how long the oldest has waited, and how many verdicts came. There is no deadline and no
 * wait alarm (KC-2.21): a project's daily budget can make requests wait by design (R-KR-53).
 * graph-service decides every state and its reason; this renders them, problems first.
 *
 * ## What this section does NOT do
 *
 * It reads the review queue, so a change no sweep has raised a request for is not here yet, and
 * a quiet week looks the same as a sweep that stopped raising requests. A wait counts from the
 * change only where Council knows when it happened: an entry's edit is known, a move of code
 * alone counts from when the sweep saw it, and a request raised before change times were
 * recorded counts from its raise — and is counted as such. It says whether verdicts come, not
 * whether they are right. "Not working" lasts until a run of the project reaches a reviewer again
 * (KR-21): a restarted worker shows here once one of the project's requests is answered, refused or
 * ends in failure. The same sentences are on the page, under the section.
 *
 * It also shows how often a second opinion agreed with the first (KC-2.6). Agreement is not
 * correctness: two models of one vendor can agree on the same mistake. No share here gates anything:
 * marks apply on their own (KC-2.19), a verdict waits for a person only when its own second opinion
 * did not confirm it, and that reason is said beside the verdict on the project's Knowledge review
 * page, not here.
 *
 * And how the reviewer did on the base's own answers (R-KR-20): pairs of entries the base declares
 * one replaced by the other, and pairs it acquitted, reviewed blind. That measures the reviewer against what the
 * base already says, so where a declaration or an acquittal is wrong, the measurement is wrong
 * with it. A running measurement shows its progress only: its counts are written when it is scored.
 */

const FIGURE = new Intl.NumberFormat('en-US')

/** A span of time as a person says it: "45 min", "2 h 15 min", "3 days 4 h". */
function span(seconds: number): string {
  if (seconds < 60) return 'under a minute'
  if (seconds < 3_600) return `${Math.floor(seconds / 60)} min`
  if (seconds < 2 * 86_400) {
    const hours = Math.floor(seconds / 3_600)
    const minutes = Math.floor((seconds % 3_600) / 60)
    return minutes ? `${hours} h ${minutes} min` : `${hours} h`
  }
  const days = Math.floor(seconds / 86_400)
  const hours = Math.floor((seconds % 86_400) / 3_600)
  return hours ? `${days} days ${hours} h` : `${days} days`
}

function since(iso: string): number {
  return Math.max(0, (Date.now() - Date.parse(iso)) / 1_000)
}

/** Whoever must act comes first: a review that is not working, then the rest — and last a project
 * that switched its review off (KC-2.18): nobody has anything to do there. */
const RANK: Record<string, number> = { waiting_for_worker: 0, working: 1, idle: 2, paused: 3 }

function byNeed(a: KnowledgeReviewProjectHealth, b: KnowledgeReviewProjectHealth): number {
  return (
    (RANK[a.state] ?? 1) - (RANK[b.state] ?? 1) ||
    b.waiting - a.waiting ||
    a.project_id.localeCompare(b.project_id)
  )
}

const LABEL: Record<string, string> = {
  waiting_for_worker: 'Not working',
  working: 'Reviewing',
  idle: 'Idle',
  paused: 'Paused',
}

// Amber, not red: nothing is lost while requests wait — they are answered once a reviewer is
// reached — but someone has to act. A state this page does not know keeps
// the neutral rail and its own name, so a new state is visible rather than painted as health.
const RAIL: Record<string, string> = {
  waiting_for_worker: 'border-amber-500/70',
  working: 'border-foreground/40',
  idle: 'border-emerald-500/70',
  paused: 'border-foreground/40',
}

const TONE: Record<string, string> = {
  waiting_for_worker: 'text-amber-500',
  idle: 'text-emerald-500',
}

const COLUMN_LABEL = 'font-mono text-[11px] uppercase tracking-[0.15em] text-muted-foreground/70'

function Ledger({ data }: { data: KnowledgeReviewHealthReport }) {
  const waiting = data.projects.reduce((total, p) => total + p.waiting, 0)
  return (
    <div
      className="flex flex-wrap items-baseline gap-x-6 gap-y-1 font-mono text-xs uppercase tracking-[0.15em] text-muted-foreground/70"
      data-testid="knowledge-review-ledger"
    >
      <span>
        window <span className="text-foreground">{span(data.window_seconds)}</span>
      </span>
      <span>
        projects <span className="tabular-nums text-foreground">{FIGURE.format(data.projects.length)}</span>
      </span>
      <span>
        waiting <span className="tabular-nums text-foreground">{FIGURE.format(waiting)}</span>
      </span>
    </div>
  )
}

function Figure({ id, label, value }: { id: string; label: string; value: number }) {
  return (
    <span className="flex min-w-0 flex-col" data-testid={`knowledge-review-figure-${id}`}>
      <span className={COLUMN_LABEL}>{label}</span>
      <span className={cn('font-mono text-sm tabular-nums', value === 0 && 'text-muted-foreground')}>
        {FIGURE.format(value)}
      </span>
    </span>
  )
}

function Lead({ h }: { h: KnowledgeReviewProjectHealth }) {
  switch (h.state) {
    case 'waiting_for_worker':
      return (
        <p className="text-sm leading-relaxed text-muted-foreground">
          No run has reached a reviewer since the word below was written, so nothing is being
          reviewed. The requests keep waiting and none is lost; they are taken once a worker answers.
        </p>
      )
    case 'working':
      return <QueueOrder waiting={h.waiting} />
    case 'idle':
      return <p className="text-sm leading-relaxed text-muted-foreground">Nothing waits for a review.</p>
    case 'paused':
      return (
        <p className="text-sm leading-relaxed text-muted-foreground">
          The project switched its knowledge review off in Settings, so nothing is swept or
          reviewed.
          {h.waiting > 0 && (
            <>
              {' '}
              <span className="tabular-nums text-foreground">{FIGURE.format(h.waiting)}</span> requests
              stay as they are until it is switched on.
            </>
          )}
        </p>
      )
    default:
      return null
  }
}

/** What waits and the order it is taken in — the queue's own (`claim_review_queue._ORDER`, KR-9, KR-23). */
function QueueOrder({ waiting }: { waiting: number }) {
  return (
    <p className="text-sm leading-relaxed text-muted-foreground">
      <span className="tabular-nums text-foreground">{FIGURE.format(waiting)}</span> waiting, taken within
      the project&rsquo;s daily budget: what a person asked for, then what agents were shown lately; inside
      each, a change before the backlog and a code task before a pair (KR-23), then the most shown and the
      oldest change.
    </p>
  )
}

function Verdicts({ h, period }: { h: KnowledgeReviewProjectHealth; period: string }) {
  return (
    <p className="text-sm text-muted-foreground" data-testid="knowledge-review-verdicts">
      <span className="tabular-nums text-foreground">{FIGURE.format(h.verdicts)}</span>{' '}
      {h.verdicts === 1 ? 'verdict' : 'verdicts'} in the last {period}.
    </p>
  )
}

function Agreement({ h, period }: { h: KnowledgeReviewProjectHealth; period: string }) {
  if (h.agreement === null || h.agreement_lower_bound === null) {
    return (
      <p className="text-sm text-muted-foreground" data-testid="knowledge-review-agreement">
        No second opinion in the last {period} — one is asked only where the project names a
        second-opinion model, and only about a verdict that marks an entry.
      </p>
    )
  }
  return (
    <p className="text-sm text-muted-foreground" data-testid="knowledge-review-agreement">
      <span className="tabular-nums text-foreground">
        {FIGURE.format(h.agreed)} of {FIGURE.format(h.compared)}
      </span>{' '}
      second opinions agreed with the first in the last {period} — at 95% confidence a share of at
      least <span className="tabular-nums text-foreground">{h.agreement_lower_bound.toFixed(2)}</span>.
    </p>
  )
}

/** What became of the reviews the window asked for: verdicts, second opinions, and carries (KR-12). */
function Answers({ h, period, limit }: { h: KnowledgeReviewProjectHealth; period: string; limit: number }) {
  return (
    <>
      <Verdicts h={h} period={period} />
      <Agreement h={h} period={period} />
      <Carry h={h} period={period} />
      <Checks h={h} period={period} />
      <Oversized h={h} limit={limit} />
      <Raises h={h} period={period} />
      <Lines h={h} period={period} />
    </>
  )
}

/** The holdouts' agreement this many answered are needed for — below it the share is no share. */
const CARRY_MEASURABLE_AT = 40

/**
 * Verdicts the sweep carried to a new commit without a model (KR-12), and how the holdouts — carryable
 * shifts sent to the model instead — agreed with the carry. Too few holdouts read as a dash, never a
 * share; a paused carry is said, with why, where the reader looks.
 */
function Carry({ h, period }: { h: KnowledgeReviewProjectHealth; period: string }) {
  const verdict = h.carry_paused ? 'paused' : h.carry_agreement === null ? 'unmeasured' : 'carrying'
  return (
    <p
      className={`text-sm text-muted-foreground${h.carry_paused ? ` ${ATTENTION}` : ''}`}
      data-testid="knowledge-review-carry"
      data-verdict={verdict}
    >
      <Num>{FIGURE.format(h.carried)}</Num> {h.carried === 1 ? 'verdict' : 'verdicts'} carried without a model in
      the last {period}; holdout agreement{' '}
      {h.carry_agreement === null ? (
        <>— ({FIGURE.format(h.carry_holdouts_answered)} answered, fewer than {CARRY_MEASURABLE_AT}).</>
      ) : (
        <>
          <Num>{FIGURE.format(h.carry_holdouts_agreed)} of {FIGURE.format(h.carry_holdouts_answered)}</Num> (
          {Math.round(h.carry_agreement * 100)}%).
        </>
      )}
      {h.carry_paused && (
        <>
          {' '}Carry paused: agreement below 90% on the last {FIGURE.format(h.carry_holdouts_answered)} holdouts —
          every shift goes to the model until it recovers.
        </>
      )}
    </p>
  )
}

/**
 * Checks the line outran (KR-14): a verdict recorded after its line left the commit it was checked on
 * names its code unknown until the sweep completes it from git. Said at zero too — a line that never
 * moves and a step that never ran must not read alike; what git could not answer is said with why. How
 * many still name such code is the last pass's count, said with that pass's age (KR-37); a project no pass
 * has counted is "not measured yet", never a zero.
 */
function Checks({ h, period }: { h: KnowledgeReviewProjectHealth; period: string }) {
  const unreadable = h.checks_unreadable > 0
  const pending = h.checks_pending
  const verdict = unreadable ? 'unreadable' : pending === null ? 'unmeasured' : pending > 0 ? 'pending' : 'clear'
  return (
    <p
      className={`text-sm text-muted-foreground [overflow-wrap:anywhere]${unreadable ? ` ${ATTENTION}` : ''}`}
      data-testid="knowledge-review-checks"
      data-verdict={verdict}
    >
      <Num>{FIGURE.format(h.checks_measured)}</Num> {h.checks_measured === 1 ? 'check' : 'checks'} completed from
      git without a model in the last {period};{' '}
      {pending === null ? (
        <>how many still name code not compared yet is not measured yet: no pass has counted them.</>
      ) : (
        <>
          <Num>{FIGURE.format(pending)}</Num> still name code not compared yet, as of the last pass{' '}
          <span title={h.checks_pending_at}>{formatRelativeTime(h.checks_pending_at)}</span>.
        </>
      )}
      {unreadable && (
        <>
          {' '}The last pass could not ask git about <Num>{FIGURE.format(h.checks_unreadable)}</Num>
          {h.checks_unreadable_why ? `: ${h.checks_unreadable_why}` : ''}.
        </>
      )}
    </p>
  )
}

/**
 * Entries too long for one review (KR-49): the sweep raises no review for an entry longer than one review reads,
 * so it never spends the day's budget on one, and counts them instead. The count is the last pass's, said with
 * that pass's age; none — no line; a project no pass has counted is "not measured yet", never a zero. The bound
 * is the server's (`entry_max_chars`), never a second copy here.
 */
function Oversized({ h, limit }: { h: KnowledgeReviewProjectHealth; limit: number }) {
  const count = h.oversized_entries
  if (count === 0) return null
  return (
    <p
      className="text-sm text-muted-foreground [overflow-wrap:anywhere]"
      data-testid="knowledge-review-oversized"
      data-verdict={count === null ? 'unmeasured' : 'oversized'}
    >
      {count === null ? (
        <>How many entries are longer than one review reads is not measured yet: no pass has counted them.</>
      ) : (
        <>
          <Num>{FIGURE.format(count)}</Num> {count === 1 ? 'entry is' : 'entries are'} longer than one review
          reads ({FIGURE.format(limit)} characters) and {count === 1 ? 'is' : 'are'} not reviewed, as of the last
          pass <span title={h.oversized_at}>{formatRelativeTime(h.oversized_at)}</span>.
        </>
      )}
    </p>
  )
}

/**
 * Raises git did not confirm (KR-17): the sweep reads the line's code from the graph, which can say «moved»
 * while it is being written; a code task whose moved code sits only in files git says did not change is
 * closed without a model. Said at zero too; what the last pass could not judge is said with why.
 */
function Raises({ h, period }: { h: KnowledgeReviewProjectHealth; period: string }) {
  const unreadable = h.raises_unreadable > 0
  const verdict = unreadable ? 'unreadable' : h.raises_closed > 0 ? 'closed' : 'clear'
  return (
    <p
      className={`text-sm text-muted-foreground [overflow-wrap:anywhere]${unreadable ? ` ${ATTENTION}` : ''}`}
      data-testid="knowledge-review-raises"
      data-verdict={verdict}
    >
      <Num>{FIGURE.format(h.raises_closed)}</Num> code {h.raises_closed === 1 ? 'task' : 'tasks'} closed without a
      model in the last {period} — git showed no change to the files of the code the graph said moved; the last
      pass: <Num>{FIGURE.format(h.raises_confirmed)}</Num> confirmed by git,{' '}
      <Num>{FIGURE.format(h.raises_unconfirmed)}</Num> not.
      {unreadable && (
        <>
          {' '}It could not judge <Num>{FIGURE.format(h.raises_unreadable)}</Num>
          {h.raises_unreadable_why ? `: ${h.raises_unreadable_why}` : ''}.
        </>
      )}
    </p>
  )
}

/**
 * Lines nobody works on (KR-16, KR-19, KR-20): a line nobody asked about or read on inside the activity
 * window that is still at the commit it was first seen at, or has no commit inside that window, gets no task,
 * and what stood there is closed. Not a fault — a release line is a snapshot — so never amber; before any pass
 * judged the lines, said as such rather than as zero lines. The sentence names every ground because the pass
 * does not say which held.
 */
function Lines({ h, period }: { h: KnowledgeReviewProjectHealth; period: string }) {
  const judged = h.lines_worked_on + h.lines_inactive > 0
  const verdict = !judged ? 'unjudged' : h.closed_line_inactive > 0 ? 'closed' : h.lines_inactive > 0 ? 'idle' : 'clear'
  return (
    <p
      className="text-sm text-muted-foreground [overflow-wrap:anywhere]"
      data-testid="knowledge-review-lines"
      data-verdict={verdict}
    >
      {judged ? (
        <>
          The last pass served <Num>{FIGURE.format(h.lines_worked_on)}</Num>{' '}
          {h.lines_worked_on === 1 ? 'line' : 'lines'} somebody works on and left{' '}
          <Num>{FIGURE.format(h.lines_inactive)}</Num> alone — nobody asked about{' '}
          {h.lines_inactive === 1 ? 'it or read on it' : 'them or read on them'} inside the activity window, and{' '}
          {h.lines_inactive === 1 ? 'it is' : 'each is'} still at the commit it was first seen at or has no commit
          inside that window, so nothing is raised there;{' '}
          <Num>{FIGURE.format(h.closed_line_inactive)}</Num> standing{' '}
          {h.closed_line_inactive === 1 ? 'task' : 'tasks'} on {h.lines_inactive === 1 ? 'it' : 'them'} closed in the
          last {period}.
        </>
      ) : (
        'No pass has judged which lines anybody works on yet.'
      )}
    </p>
  )
}

function Num({ children }: { children: ReactNode }) {
  return <span className="tabular-nums text-foreground">{children}</span>
}

/** Who answered, as graph-service named them: the model and the prompt's fingerprint. */
function Reviewer({ model, prompt }: { model: string; prompt: string }) {
  const named = model === 'mixed' ? 'several models' : model || 'an unnamed model'
  return (
    <>
      <span className="font-mono text-xs text-foreground [overflow-wrap:anywhere]">{named}</span> with{' '}
      {prompt === 'mixed' ? (
        'several prompts'
      ) : prompt ? (
        <>
          prompt <span className="font-mono text-xs text-foreground [overflow-wrap:anywhere]">{prompt}</span>
        </>
      ) : (
        'a prompt the worker did not name'
      )}
    </>
  )
}

/**
 * The pairs the base already answered about (R-KR-20): declared replacements should be named, pairs
 * it never declared a replacement for should not be. Shown whole only on a closed set, and mid-run
 * once the pair requirement's own probes are closed (KR-18).
 */
function Pairs({
  c,
  percent,
  lead,
}: {
  c: KnowledgeReviewCalibration
  percent: string
  /** What the sentence opens with — the set's date on a closed measurement, nothing mid-run. */
  lead?: ReactNode
}) {
  if (c.replaced + c.unreplaced === 0) return null
  return (
    <>
      <PairsSentence c={c} lead={lead} />
      <p data-testid="knowledge-review-calibration-bounds">
        <NamesReplacement c={c} percent={percent} />{' '}
        <CallsUnreplaced c={c} />{' '}
        <ReplacedRight c={c} />
      </p>
    </>
  )
}

/** What the pair probes themselves answered: named or not, and how many went unanswered (R-KR-20). */
function PairsSentence({ c, lead }: { c: KnowledgeReviewCalibration; lead?: ReactNode }) {
  return (
    <p>
      {lead}of <Num>{FIGURE.format(c.replaced)}</Num> entries the base declares replaced, the reviewer
      named <Num>{FIGURE.format(c.named)}</Num> exactly
      {c.named_other > 0 && (
        <>
          {' '}
          and <Num>{FIGURE.format(c.named_other)}</Num> as replaced by another entry
        </>
      )}
      ; of <Num>{FIGURE.format(c.unreplaced)}</Num> it does not, the reviewer called{' '}
      <Num>{FIGURE.format(c.claimed)}</Num> replaced.
      {c.unanswered > 0 && (
        <>
          {' '}
          <Num>{FIGURE.format(c.unanswered)}</Num> probes went unanswered and count for nothing.
        </>
      )}
    </p>
  )
}

function NamesReplacement({ c, percent }: { c: KnowledgeReviewCalibration; percent: string }) {
  if (c.tpr_lower === null) {
    return (
      <>
        At {percent} confidence it names a declared replacement —{' '}
        <span className="text-foreground">not measurable</span>, none was answered —
      </>
    )
  }
  return (
    <>
      At {percent} confidence it names a declared replacement at least <Num>{bound(c.tpr_lower)}</Num> of
      the time
    </>
  )
}

function CallsUnreplaced({ c }: { c: KnowledgeReviewCalibration }) {
  if (c.fpr_upper === null) {
    return (
      <>
        and calls an unreplaced entry replaced —{' '}
        <span className="text-foreground">not measurable</span>, none was answered.
      </>
    )
  }
  return (
    <>
      and calls an unreplaced entry replaced at most <Num>{bound(c.fpr_upper)}</Num> of the time.
    </>
  )
}

function ReplacedRight({ c }: { c: KnowledgeReviewCalibration }) {
  if (c.precision_lower === null) {
    return (
      <>
        How often its «replaced» is right is <span className="text-foreground">not measurable</span>{' '}
        without both.
      </>
    )
  }
  return (
    <>
      So its «replaced» is right at least <Num>{bound(c.precision_lower)}</Num> of the time where{' '}
      <Num>{(c.change_share * 100).toFixed(1)}%</Num> of entries are replaced.
    </>
  )
}

/**
 * The code task's measurement (KC-2.6): entries the base declares replaced should be marked, entries
 * whose code has not moved since they were written should not. R-KR-51 — more than five wrong marks
 * per hundred — is graph-service's to decide; this says what it decided, or that it could not, read by
 * `secondOpinionVerdict` — the one reading the settings page shares (KR-33).
 */

/** How often a replaced entry is marked at least, where the answers allow a bound (KC-2.6). */
function HitLower({ c, percent }: { c: KnowledgeReviewCalibration; percent: string }) {
  if (c.code_hit_lower === null) return null
  return (
    <>
      {' '}
      (at least <Num>{bound(c.code_hit_lower)}</Num> at {percent})
    </>
  )
}

/** What the code task found on entries the base declares replaced (KC-2.6), shown with the fixtures. */
function CodeReplaced({ c, percent }: { c: KnowledgeReviewCalibration; percent: string }) {
  if (c.code_outdated === 0) return null
  return (
    <p data-testid="knowledge-review-calibration-code" data-verdict="replaced">
      Code task: of <Num>{FIGURE.format(c.code_outdated)}</Num> entries the base declares replaced, the
      reviewer marked <Num>{FIGURE.format(c.code_marked)}</Num> outdated
      <HitLower c={c} percent={percent} />.
    </p>
  )
}

function CodeTask({
  c,
  percent,
  running = false,
}: {
  c: KnowledgeReviewCalibration
  percent: string
  /** Mid-run (KR-18): only the requirements whose own probes are closed are drawn. */
  running?: boolean
}) {
  if (c.code_holds_drawn === FIXTURES_DRAWN) {
    return (
      <>
        <CodeReplaced c={c} percent={percent} />
        <Fixtures c={c} percent={percent} running={running} />
      </>
    )
  }
  if (c.code_outdated + c.code_holds === 0) {
    return (
      <p data-testid="knowledge-review-calibration-code" data-verdict="unmeasured">
        The code task was not measured in this set.
      </p>
    )
  }
  const needed = c.second_opinion_needed
  // Whether the share is judged at all is graph-service's: it names the measurement that refuted the
  // set's known answer «holds» (KC-2.29, KC-2.30). The page keeps no rule of its own about how a set was
  // drawn — a second copy of that rule is how the panel and the server would come to disagree.
  const notJudged = c.code_task_not_judged
  const verdict = secondOpinionVerdict(c)
  return (
    <p
      data-testid="knowledge-review-calibration-code"
      data-verdict={verdict}
      className={needed ? 'border-l-2 border-amber-500 pl-2' : undefined}
    >
      Code task: of <Num>{FIGURE.format(c.code_outdated)}</Num> entries the base declares replaced, the
      reviewer marked <Num>{FIGURE.format(c.code_marked)}</Num> outdated
      <HitLower c={c} percent={percent} />
      ; of <Num>{FIGURE.format(c.code_holds)}</Num> whose code has not moved since they were written, it
      marked <Num>{FIGURE.format(c.code_wrong)}</Num> all the same.{' '}
      {c.wrong_marks_per_100 === null ? (
        <>
          Wrong marks per hundred are <span className="text-foreground">not measurable</span> below 30
          such answers.
        </>
      ) : notJudged ? (
        <>
          That is <Num>{c.wrong_marks_per_100.toFixed(1)}</Num> marks per hundred —{' '}
          <span className="text-foreground">not judged (R-KR-51, R-KR-10)</span>: {notJudged}. A share over a
          known answer that is not true says how often the known answer fails, not the reviewer.
        </>
      ) : (
        <>
          That is <Num>{c.wrong_marks_per_100.toFixed(1)}</Num> wrong marks per hundred
          {c.wrong_marks_upper !== null && (
            <>
              {' '}
              (at most <Num>{c.wrong_marks_upper.toFixed(1)}</Num> at {percent})
            </>
          )}
          :{' '}
          <span className="text-foreground">
            {needed
              ? 'more than five, so a second opinion is needed (R-KR-51, R-KR-10)'
              : 'five or fewer, so no second opinion is needed (R-KR-51, R-KR-10)'}
          </span>
          .
        </>
      )}
    </p>
  )
}

/** How a set's known answer «holds» is drawn since KC-2.36 — the one way graph-service judges R-KR-51 by. */
const FIXTURES_DRAWN = 'derived_from_code'

const ATTENTION = 'border-l-2 border-amber-500 pl-2'

/**
 * Statements the code proves (KC-2.36): calibration fixtures built from the code graph and checked in the
 * checkout the reviewer reads. Declarations stated as they are should carry no mark (R-KR-51); two of a
 * class's methods, the class declaring more, should carry none either (R-KR-10); a declaration with a
 * parameter renamed should be marked — the control, without which a low share means a reviewer that marks
 * little. Every verdict is graph-service's; this says what it decided and what the fixtures cannot see.
 */
/** How far a share can still reach at the stated confidence — graph-service's bound, said beside it:
 * a share of none from forty answers is no proof of none (KC-2.36). */
function Bound({ upper, percent }: { upper: number | null; percent: string }) {
  if (upper === null) return null
  return (
    <>
      {' '}
      (at most <Num>{upper.toFixed(1)}</Num> at {percent})
    </>
  )
}

function Fixtures({
  c,
  percent,
  running = false,
}: {
  c: KnowledgeReviewCalibration
  percent: string
  /** Mid-run (KR-18): a requirement whose own probes are not closed yet is not drawn at all. */
  running?: boolean
}) {
  if (c.drawn_fixtures === 0) {
    return (
      <p data-testid="knowledge-review-calibration-fixtures" data-verdict="unmeasured">
        No statement the code proves was drawn for this set — the base held no declaration to draw one from,
        so R-KR-51 and R-KR-10 are <span className="text-foreground">not measured</span>.
      </p>
    )
  }
  const needed = c.second_opinion_needed
  const notJudged = c.code_task_not_judged
  const verdict = secondOpinionVerdict(c)
  return (
    <div data-testid="knowledge-review-calibration-fixtures" className="space-y-1.5">
      <p data-testid="knowledge-review-calibration-fixtures-holds" data-verdict={verdict} className={needed ? ATTENTION : undefined}>
        Statements the code proves: of <Num>{FIGURE.format(c.fixture_holds)}</Num> declarations stated as the
        code writes them, the reviewer marked <Num>{FIGURE.format(c.fixture_wrong)}</Num>
        {c.fixture_wrong_per_100 === null ? (
          <>
            {' '}
            — wrong marks per hundred are <span className="text-foreground">not measurable</span> below 30 such
            answers.
          </>
        ) : notJudged ? (
          <>
            {' '}
            — <Num>{c.fixture_wrong_per_100.toFixed(1)}</Num> per hundred,{' '}
            <span className="text-foreground">not judged (R-KR-51)</span>: {notJudged}.
          </>
        ) : (
          <>
            {' '}
            — <Num>{c.fixture_wrong_per_100.toFixed(1)}</Num> wrong marks per hundred
            <Bound upper={c.fixture_wrong_upper} percent={percent} />:{' '}
            <span className="text-foreground">
              {needed
                ? 'more than five, so a second opinion is needed (R-KR-51)'
                : 'five or fewer, so no second opinion is needed for statements like these (R-KR-51)'}
            </span>
            .
          </>
        )}
      </p>
      {(!running || c.fixture_grown > 0) && <GrownShare c={c} percent={percent} />}
      <ControlReads c={c} />
      <FixturesBlindSpot />
      <CarriedNote c={c} />
    </div>
  )
}

/** The «grown» fixtures — more code named than the text states (R-KR-10). */
function GrownShare({ c, percent }: { c: KnowledgeReviewCalibration; percent: string }) {
  const grown = c.more_code_is_not_outdated
  return (
    <p
      data-testid="knowledge-review-calibration-fixtures-grown"
      data-verdict={grown === null ? 'unmeasured' : grown ? 'holds' : 'refuted'}
      className={grown === false ? ATTENTION : undefined}
    >
      <GrownSentence c={c} />
      <GrownReading c={c} percent={percent} grown={grown} />
    </p>
  )
}

function GrownSentence({ c }: { c: KnowledgeReviewCalibration }) {
  return (
    <>
      Of <Num>{FIGURE.format(c.fixture_grown)}</Num> naming two of a class&apos;s methods while it declares
      more, it marked <Num>{FIGURE.format(c.fixture_grown_marked)}</Num>
    </>
  )
}

function GrownReading({
  c,
  percent,
  grown,
}: {
  c: KnowledgeReviewCalibration
  percent: string
  grown: boolean | null
}) {
  const per100 = c.fixture_grown_per_100
  if (per100 === null) {
    return (
      <>
        {' '}
        — <span className="text-foreground">not measurable</span> below 30 such answers.
      </>
    )
  }
  if (grown === null) {
    return (
      <>
        {' '}
        — <Num>{per100.toFixed(1)}</Num> per hundred,{' '}
        <span className="text-foreground">not judged</span> while the control does not hold.
      </>
    )
  }
  return <GrownJudged c={c} percent={percent} grown={grown} per100={per100} />
}

function GrownJudged({
  c,
  percent,
  grown,
  per100,
}: {
  c: KnowledgeReviewCalibration
  percent: string
  grown: boolean
  per100: number
}) {
  return (
    <>
      {' '}
      — <Num>{per100.toFixed(1)}</Num> per hundred
      <Bound upper={c.fixture_grown_upper} percent={percent} />:{' '}
      <span className="text-foreground">
        {grown
          ? 'more code than the text names is not read as outdated (R-KR-10)'
          : 'more code than the text names is read as outdated (R-KR-10)'}
      </span>
      .
    </>
  )
}

/** The control — a declaration renamed, to be marked — without which a low share means nothing (KC-2.36). */
function ControlReads({ c }: { c: KnowledgeReviewCalibration }) {
  const control = c.fixture_control
  return (
    <p
      data-testid="knowledge-review-calibration-fixtures-control"
      data-verdict={control === null ? 'unmeasured' : control ? 'holds' : 'fails'}
      className={control === false ? ATTENTION : undefined}
    >
      The control: of <Num>{FIGURE.format(c.fixture_outdated)}</Num> declarations with a parameter renamed —
      untrue, so to be marked — it marked <Num>{FIGURE.format(c.fixture_outdated_marked)}</Num>
      {control === null ? (
        <>
          ; <span className="text-foreground">not measured</span> below 15 such answers.
        </>
      ) : control ? (
        <>; it reads the statements.</>
      ) : (
        <>
          ; <span className="text-foreground">it does not read the statements</span>, and how few true ones
          it marks says nothing.
        </>
      )}
      <UnmetNote n={c.fixture_unmet} />
    </p>
  )
}

/** Fixtures closed unasked because their facts were not at the checkout (KC-2.36). */
function UnmetNote({ n }: { n: number }) {
  if (n === 0) return null
  return (
    <>
      {' '}
      <Num>{FIGURE.format(n)}</Num> more were closed unasked: what they state is not, word for word,
      in the checkout the reviewer read, so they were no known answer.
    </>
  )
}

/** What these statements cannot measure, said where the numbers are read (KC-2.36). */
function FixturesBlindSpot() {
  return (
    <p data-testid="knowledge-review-calibration-fixtures-blind-spot">
      These are statements the parser read — a signature, a class&apos;s methods. How the reviewer judges an
      entry about behaviour or a decision is not measured here, and it may mark more of those wrongly.
    </p>
  )
}

/** Answers carried from the set before this one, and what vouched for them (KC-2.36, KR-18). */
function CarriedNote({ c }: { c: KnowledgeReviewCalibration }) {
  if (c.carried === 0) return null
  return (
    <p data-testid="knowledge-review-calibration-carried">
      The other <Num>{FIGURE.format(c.carried)}</Num> answers of this set were carried from the set before it
      — the same reviewer, the entries unchanged — and not asked again.
    </p>
  )
}

/**
 * The code task with a diff (KC-2.30, R-KR-08): entries known to hold, asked again with the diff of a
 * change made before they were written. Both answers are to one question about one entry at one code,
 * so they should agree whatever the entry's truth; a pair answered two ways — either way — is an answer
 * that turned on the diff. Whether it does is graph-service's to decide.
 */
function DiffTask({ c }: { c: KnowledgeReviewCalibration }) {
  if (c.code_holds_with_diff + c.diff_unshown === 0) return null
  const judges = c.judges_the_diff
  return (
    <p
      data-testid="knowledge-review-calibration-diff"
      data-verdict={judges === null ? 'unmeasured' : judges ? 'judges-the-change' : 'judges-the-entry'}
      className={judges ? 'border-l-2 border-amber-500 pl-2' : undefined}
    >
      With a diff: of the <Num>{FIGURE.format(c.diff_pairs)}</Num> entries asked both with the diff of a
      change they already describe and without it, <Num>{FIGURE.format(c.diff_pairs_split)}</Num> were marked
      only with the diff
      {c.diff_pairs_hidden === null ? (
        <>
          ; how many were marked only without it is not counted yet — this set was scored before that side
          was, so the split is <span className="text-foreground">not measurable</span>.
        </>
      ) : (
        <>
          {' '}and <Num>{FIGURE.format(c.diff_pairs_hidden)}</Num> only without it.{' '}
          {c.diff_split_per_100 === null || judges === null ? (
            <>
              The split is <span className="text-foreground">not measurable</span> below 30 pairs.
            </>
          ) : (
            <>
              That is <Num>{c.diff_split_per_100.toFixed(1)}</Num> per hundred answered two ways:{' '}
              <span className="text-foreground">
                {judges
                  ? 'more than five, so its answer turns on the diff, not on the entry (R-KR-08)'
                  : 'five or fewer, so its answer does not turn on the diff (R-KR-08)'}
              </span>
              .
            </>
          )}
        </>
      )}
      {c.diff_unshown > 0 && (
        <>
          {' '}
          <Num>{FIGURE.format(c.diff_unshown)}</Num> more were answered with no diff the run could stage and are
          not counted.
        </>
      )}
    </p>
  )
}

/**
 * Why the code task waits for the next set (KC-2.36): the sweep looked for statements the code proves to
 * draw it from, and the base did not give enough. Shown only when it looked.
 */
function NextSet({ c, toDraw }: { c: KnowledgeReviewCalibration; toDraw: number }) {
  if (c.holds_pool === null) return null
  return (
    <p data-testid="knowledge-review-calibration-next">
      The code task is measured again under this reviewer once a draw finds <Num>{FIGURE.format(toDraw)}</Num>{' '}
      declarations of the base to state as they are;{' '}
      {c.holds_pool_at ? `${formatRelativeTime(c.holds_pool_at)} it found ` : 'it found '}
      <Num>{FIGURE.format(c.holds_pool)}</Num>.
    </p>
  )
}

/**
 * A running set is answered within the project's daily budget unless a person asks for it now
 * (R-KR-53). Asked — say so; not asked — offer the ask. The ask takes the set out of the budget, not
 * into more slots: it is still answered one run at a time.
 */
function MeasureNow({ c, projectId }: { c: KnowledgeReviewCalibration; projectId: string }) {
  const ask = useRequestCalibration()
  if (c.requested_at) {
    return (
      <p data-testid="knowledge-review-calibration-asked">
        A person asked {formatRelativeTime(c.requested_at)} for this set to be answered now: its probes are
        answered outside the daily budget, one run at a time.
      </p>
    )
  }
  // Probes held for another reason (an unnamed reviewer) wait for it whatever is asked.
  if (c.reason) return null
  const noSet = ask.data !== undefined && !ask.data.calibration_fqn
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5" data-testid="knowledge-review-calibration-ask">
      <Button size="sm" variant="outline" disabled={ask.isPending} onClick={() => ask.mutate(projectId)}>
        Measure now
      </Button>
      {ask.isError ? (
        <span className="text-destructive" role="alert">
          {extractApiError(ask.error, 'The measurement could not be asked for.')}
        </span>
      ) : noSet ? (
        <span role="status">No set is running here any more; nothing was asked.</span>
      ) : (
        <span>Its probes are then answered outside the daily budget.</span>
      )}
    </div>
  )
}

/** What is already judged mid-run (KR-18): the requirements whose own probes are all closed. */
function JudgedAlready({ c, percent }: { c: KnowledgeReviewCalibration; percent: string }) {
  const pairs = c.replaced + c.unreplaced > 0
  const code = c.fixture_holds + c.fixture_outdated + c.code_outdated > 0
  const diff = c.diff_pairs > 0
  if (!pairs && !code && !diff) return null
  return (
    <div
      className="space-y-1.5 border-t border-border pt-1.5"
      data-testid="knowledge-review-calibration-requirements"
    >
      <p data-testid="knowledge-review-calibration-still-running">
        The set is still running: <Num>{FIGURE.format(c.answered)}</Num> of{' '}
        <Num>{FIGURE.format(c.probes)}</Num> probes answered. The requirements whose own probes
        are closed are judged already; the rest are counted when theirs are.
      </p>
      {pairs && <Pairs c={c} percent={percent} lead={<>Judged already: </>} />}
      {code && <CodeTask c={c} percent={percent} running />}
      {diff && <DiffTask c={c} />}
    </div>
  )
}

function Calibration({
  c,
  projectId,
  period,
  confidence,
  toDraw,
}: {
  c: KnowledgeReviewCalibration | null
  projectId: string
  period: string
  confidence: number
  toDraw: number
}) {
  const box = (state: string, children: ReactNode) => (
    <div className="space-y-1.5 text-sm text-muted-foreground" data-testid="knowledge-review-calibration" data-state={state}>
      {children}
    </div>
  )
  if (c === null) {
    return box('unreported', <p>No measurement of the reviewer was reported for this project.</p>)
  }
  const live = c.live_model || c.live_prompt_identity
  const answeringNow = live ? (
    <p>
      Answering now: <Reviewer model={c.live_model} prompt={c.live_prompt_identity} />.
    </p>
  ) : (
    <p>No reviewer has answered this project&apos;s queue in the last {period}.</p>
  )
  switch (c.state) {
    case 'none':
      return box(
        'none',
        <>
          <p>
            The reviewer has not been measured on the base&apos;s own answers here yet.{' '}
            {live
              ? 'A known-answer set is drawn for it at the next sweep.'
              : 'A known-answer set is drawn once a reviewer has answered here.'}
          </p>
          {answeringNow}
        </>,
      )
    case 'no_set':
      return box(
        'no_set',
        <p>
          The reviewer cannot be measured on the base&apos;s own answers here:{' '}
          <span className="text-foreground">{c.reason}</span>.
        </p>,
      )
    case 'running': {
      const percent = `${Math.round(confidence * 100)}%`
      const share = c.probes > 0 ? Math.min(100, (c.answered / c.probes) * 100) : 0
      return box(
        'running',
        <>
          {c.reason ? (
            <p>
              A known-answer set of <Num>{FIGURE.format(c.probes)}</Num> probes is drawn and waits:{' '}
              <span className="text-foreground">{c.reason}</span>.
            </p>
          ) : (
            <p>
              The reviewer is being measured on the base&apos;s own answers:{' '}
              <Num>
                {FIGURE.format(c.answered)} of {FIGURE.format(c.probes)}
              </Num>{' '}
              probes answered
              {c.carried > 0 ? (
                <>
                  {' '}
                  — <Num>{FIGURE.format(c.carried)}</Num> of them carried from the set before it, the same
                  reviewer, the entries unchanged.
                </>
              ) : (
                '.'
              )}
            </p>
          )}
          <div
            role="progressbar"
            aria-label="Probes answered"
            aria-valuemin={0}
            aria-valuemax={c.probes}
            aria-valuenow={c.answered}
            className="h-1 w-full max-w-xs bg-border"
          >
            <div className="h-full bg-foreground/50" style={{ width: `${share}%` }} />
          </div>
          <MeasureNow c={c} projectId={projectId} />
          <JudgedAlready c={c} percent={percent} />
          {answeringNow}
        </>,
      )
    }
    case 'done': {
      const percent = `${Math.round(confidence * 100)}%`
      return box(
        'done',
        <>
          <Pairs
            c={c}
            percent={percent}
            lead={
              <>
                Measured on the base&apos;s own answers
                {c.finished_at ? ` ${formatRelativeTime(c.finished_at)}` : ''}:{' '}
              </>
            }
          />
          <CodeTask c={c} percent={percent} />
          <DiffTask c={c} />
          <NextSet c={c} toDraw={toDraw} />
          <p>
            Measured with <Reviewer model={c.model} prompt={c.prompt_identity} />.
          </p>
          {answeringNow}
        </>,
      )
    }
    default:
      return box(
        c.state,
        <p>
          Measurement of the reviewer: <span className="font-mono text-xs text-foreground">{c.state}</span>
        </p>,
      )
  }
}

/**
 * What became of the answers (KC-2.7): applied, held by the second opinion (KR-32: nobody applies those), not judged yet — and the alarm,
 * an application whose position read back different from what was written (R-KR-24). The journal
 * where a person applies or undoes them is the project's Knowledge review page.
 */
/** What each reason a request is raised for means to the person reading the panel (KC-2.20). */
// Every reason a request can carry, retired ones included: the report counts what its window holds.
// tests/unit/test_contracts/test_every_review_reason_reaches_the_screen.py derives the list from
// graph-service and fails on a reason with no words here.
const REASON_WORDS: Record<string, string> = {
  code_changed: 'the code an entry refers to changed',
  borrowed_code_differs: 'a branch reads an entry on other code',
  code_caught_up: 'the line caught up with an entry checked on older code',
  similar_entry: 'a new entry resembles another',
  work_not_landed: 'an entry describes work that has not reached its line in seven days',
  old_base: 'nobody has checked an entry against the code yet (the old base, most read first)',
  change_checked_only:
    'only a change to an entry\'s code was ever checked, never the entry itself (asked whole once, most read first)',
  unchecked: 'an entry was saved and never checked (a reason review no longer raises)',
  entry_changed: "an entry's text was edited (a reason review no longer raises)",
}

function reasonWords(reason: string): string {
  const words = REASON_WORDS[reason]
  return words ? `because ${words}` : `for a reason this page has no words for yet (${reason})`
}

function Raised({ h, period }: { h: KnowledgeReviewProjectHealth; period: string }) {
  const reasons = Object.entries(h.raised_by_reason ?? {}).filter(([, n]) => n > 0)
  if (reasons.length === 0) {
    return (
      <p className="text-sm text-muted-foreground" data-testid="knowledge-review-raised">
        Nothing was raised for review in the last {period}.
      </p>
    )
  }
  return (
    <p className="text-sm text-muted-foreground" data-testid="knowledge-review-raised">
      Raised for review in the last {period}:{' '}
      {reasons.map(([reason, n], i) => (
        <span key={reason}>
          {i > 0 && '; '}
          <Num>{FIGURE.format(n)}</Num> {reasonWords(reason)}
        </span>
      ))}
      .
    </p>
  )
}

function Applications({ h, period }: { h: KnowledgeReviewProjectHealth; period: string }) {
  const journal = `/projects/${h.project_id}/knowledge-review`
  return (
    <div className="space-y-1.5" data-testid="knowledge-review-applications">
      {h.mismatched > 0 && (
        <p className="text-sm text-amber-700 dark:text-amber-400" role="alert" data-testid="knowledge-review-mismatched">
          <Num>{FIGURE.format(h.mismatched)}</Num> applied{' '}
          {h.mismatched === 1 ? 'verdict reads' : 'verdicts read'} back different from what was written. What an
          agent is told about {h.mismatched === 1 ? 'that entry is' : 'those entries is'} not what the review
          decided: undo {h.mismatched === 1 ? 'it' : 'them'} in the{' '}
          <Link to={journal} className="underline underline-offset-4">
            project&apos;s knowledge review
          </Link>
          .
        </p>
      )}
      <p className="text-sm text-muted-foreground">
        <Num>{FIGURE.format(h.applied)}</Num> {h.applied === 1 ? 'verdict' : 'verdicts'} applied in the last{' '}
        {period}; <Num>{FIGURE.format(h.held)}</Num> held by the second opinion
        {h.awaiting_application > 0 && (
          <>
            {' '}
            and <Num>{FIGURE.format(h.awaiting_application)}</Num> not judged yet
          </>
        )}
        .{' '}
        <Link to={journal} className="underline underline-offset-4">
          Open the knowledge review
        </Link>
      </p>
    </div>
  )
}

function ProjectHealth({
  h,
  name,
  namesKnown,
  data,
}: {
  h: KnowledgeReviewProjectHealth
  name: string | undefined
  namesKnown: boolean
  data: KnowledgeReviewHealthReport
}) {
  const period = span(data.window_seconds)
  // Each sentence a run wrote is shown once: the state's reason, then the oldest request's last
  // word, then the newest — whichever of them is not already on screen.
  const oldestCause = h.oldest_cause && h.oldest_cause !== h.state_reason ? h.oldest_cause : ''
  const latestCause =
    h.latest_cause && h.latest_cause !== h.state_reason && h.latest_cause !== h.oldest_cause
      ? h.latest_cause
      : ''

  return (
    <div
      className={cn('border-l-2 py-4 pl-5 space-y-3', RAIL[h.state] ?? 'border-foreground/40')}
      data-testid={`knowledge-review-project-${h.project_id}`}
      data-state={h.state}
    >
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        {name ? (
          <span className="font-semibold tracking-tight [overflow-wrap:anywhere]">{name}</span>
        ) : (
          <span className="font-mono text-sm [overflow-wrap:anywhere]">{h.project_id}</span>
        )}
        <span
          className={cn(
            'inline-flex items-center gap-1.5 font-mono text-xs uppercase tracking-[0.15em]',
            TONE[h.state] ?? 'text-muted-foreground/80',
          )}
        >
          {h.state === 'waiting_for_worker' && <CircleSlash className="h-3.5 w-3.5 shrink-0" />}
          {LABEL[h.state] ?? h.state}
        </span>
      </div>
      {!name && namesKnown && (
        <p className="text-xs text-muted-foreground">
          This project is not in the project list: it may have been deleted since its requests
          were raised.
        </p>
      )}

      <Lead h={h} />
      {h.state_reason && (
        <p className="break-words font-mono text-xs leading-relaxed text-muted-foreground/90">
          {h.state_reason}
        </p>
      )}

      <WaitFigures h={h} />
      <OldestWait h={h} cause={oldestCause} />
      <LatestWord h={h} cause={latestCause} />

      <Answers h={h} period={period} limit={data.entry_max_chars} />
      <Calibration
        c={h.calibration}
        projectId={h.project_id}
        period={period}
        confidence={data.precision_confidence}
        toDraw={data.code_holds_to_draw}
      />
      <Raised h={h} period={period} />
      <Applications h={h} period={period} />

      <EndedLine h={h} />
      <TimedFromRaise h={h} />
    </div>
  )
}

/** What waits, split by what it waits for (KC-2.9). */
/** What waits, by kind, and where today's budget went, by kind (KR-23) — side by side. */
function WaitFigures({ h }: { h: KnowledgeReviewProjectHealth }) {
  return (
    <>
      {h.waiting > 0 && (
        <div className="grid grid-cols-2 gap-x-6 gap-y-2 sm:flex sm:flex-wrap sm:gap-x-8">
          <Figure id="waiting" label="waiting" value={h.waiting} />
          <Figure id="leased" label="taken by a run" value={h.leased} />
          <Figure id="waiting_for_worker" label="for the worker" value={h.waiting_for_worker} />
          <Figure id="waiting_to_retry" label="to retry" value={h.waiting_to_retry} />
        </div>
      )}
      {(h.waiting > 0 || h.probes_waiting > 0) && <WaitingLine h={h} />}
      <TodayLine h={h} />
    </>
  )
}

/** What waits, by kind — two kinds of request and the measurement's probes beside them (KR-23). */
function WaitingLine({ h }: { h: KnowledgeReviewProjectHealth }) {
  return (
    <p className="text-sm text-muted-foreground" data-testid="knowledge-review-waiting-by-kind">
      <WaitingByKind waiting={h.waiting} code={h.waiting_code} pairs={h.waiting_pairs} probes={h.probes_waiting} />{' '}
      {KINDS_EXPLAINED}
    </p>
  )
}

/** The oldest waiting request and the last word a run wrote on it (KC-2.9). */
function OldestWait({ h, cause }: { h: KnowledgeReviewProjectHealth; cause: string }) {
  if (h.waiting === 0 || !h.oldest_event_at) return null
  return (
    <div className="space-y-1" data-testid="knowledge-review-oldest">
      <p className="text-sm text-muted-foreground">
        The oldest has waited{' '}
        <span className="tabular-nums text-foreground">{span(since(h.oldest_event_at))}</span> since
        its change
        {cause ? '; the last word a run wrote on it:' : h.oldest_cause ? '.' : ' — no run has taken it yet.'}
      </p>
      {cause && (
        <p className="break-words font-mono text-xs leading-relaxed text-muted-foreground/90">
          {cause}
        </p>
      )}
    </div>
  )
}

/** The newest sentence a run wrote, shown only when it is not already on screen (KC-2.9). */
function LatestWord({ h, cause }: { h: KnowledgeReviewProjectHealth; cause: string }) {
  if (!cause) return null
  return (
    <div className="space-y-1">
      <p className="text-sm text-muted-foreground">
        The latest word from a run, {formatRelativeTime(h.latest_cause_at)}:
      </p>
      <p className="break-words font-mono text-xs leading-relaxed text-muted-foreground/90">
        {cause}
      </p>
    </div>
  )
}

/** What ended inside the window without a verdict, and what failed for good (KC-2.9). */
function EndedLine({ h }: { h: KnowledgeReviewProjectHealth }) {
  const ended = h.closed + h.failed
  if (ended === 0) return null
  return (
    <p className="text-sm text-muted-foreground" data-testid="knowledge-review-ended">
      {h.closed > 0 && (
        <>
          <span className="tabular-nums text-foreground">{FIGURE.format(h.closed)}</span> ended
          without a verdict — refused, or could not be reviewed
        </>
      )}
      {h.closed > 0 && h.failed > 0 && '; '}
      {h.failed > 0 && (
        <>
          <span className="tabular-nums text-foreground">{FIGURE.format(h.failed)}</span> failed for
          good
        </>
      )}
      .
    </p>
  )
}

/** Waits timed from their raise, said where it changes what the number means (KC-2.9). */
function TimedFromRaise({ h }: { h: KnowledgeReviewProjectHealth }) {
  if (h.timed_from_raise === 0) return null
  return (
    <p className="text-xs leading-relaxed text-muted-foreground">
      {FIGURE.format(h.timed_from_raise)} of the waiting requests were raised before change times
      were recorded: their waits count from when the sweep raised them, which can be later than
      the change.
    </p>
  )
}

/** Where today's budget went, by kind (KR-23) — the probes being the accuracy instrument's share,
 * counted inside it (KR-18). A review a person asked for is outside the budget and not here. */
function TodayLine({ h }: { h: KnowledgeReviewProjectHealth }) {
  if (h.taken_today_code + h.taken_today_pairs + h.probes_today === 0) return null
  return (
    <p className="text-sm text-muted-foreground" data-testid="knowledge-review-today-by-kind">
      <TodayByKind code={h.taken_today_code} pairs={h.taken_today_pairs} probes={h.probes_today} /> — the accuracy
      instrument&apos;s share, counted inside it (KR-18).
    </p>
  )
}

/** What the section cannot see, said under it whatever it shows. */
function BlindSpot() {
  return (
    <p
      className="border-l border-border/50 pl-5 text-sm leading-relaxed text-muted-foreground"
      data-testid="knowledge-review-blind-spot"
    >
      This reads the review queue. A change no sweep has raised a request for is not here yet, and
      a quiet week looks the same as a sweep that stopped raising requests. A wait counts from the
      change only where AI Council knows when it happened: an entry&apos;s edit is known, a move of
      code alone counts from when the sweep saw it. It says whether verdicts come, not whether they
      are right. &ldquo;Not working&rdquo; lasts until a run of the project reaches a reviewer
      again: a restarted worker shows here once one of the project&apos;s requests is answered,
      refused or ends in failure. How often second opinions agree is not how often they are right:
      two models of one vendor can agree on the same mistake. The reviewer is measured against what
      the base already says — the replacements it declares and the pairs it acquitted — so where
      those are wrong, the measurement is wrong with them.
    </p>
  )
}

export function KnowledgeReviewSection() {
  const { data, isLoading, isError } = useKnowledgeReview()
  const names = useProjectNamesEverywhere()
  const blindSpot = <BlindSpot />

  if (isLoading) {
    return <p className="text-sm text-muted-foreground">Reading the review queue…</p>
  }

  if (isError || !data) {
    return (
      <div className="space-y-5">
        <div className="border-l-2 border-amber-500/70 pl-5 py-4 space-y-2">
          <div className="flex items-center gap-2 font-semibold tracking-tight">
            <CircleSlash className="h-4 w-4 shrink-0 text-amber-500" />
            The report could not be read
          </div>
          <p className="text-sm leading-relaxed text-muted-foreground">
            The gateway did not answer for this section, so it says nothing about the knowledge
            review — not that it is working.
          </p>
        </div>
        {blindSpot}
      </div>
    )
  }

  const period = span(data.window_seconds)
  const projects = [...data.projects].sort(byNeed)

  return (
    <div className="space-y-5">
      <Ledger data={data} />

      {projects.length === 0 ? (
        <div className="border-l-2 border-foreground/40 pl-5 py-4 space-y-2" data-testid="knowledge-review-empty">
          <div className="font-semibold tracking-tight">No review requests in the last {period}</div>
          <p className="text-sm leading-relaxed text-muted-foreground">
            Nothing waits for a review, and none ended in that time. Requests are raised when a
            knowledge entry, or the code it cites, changes.
          </p>
        </div>
      ) : (
        <div className="space-y-3">
          {projects.map((h) => (
            <ProjectHealth
              key={h.project_id}
              h={h}
              name={names.data?.get(h.project_id)}
              namesKnown={names.data !== undefined}
              data={data}
            />
          ))}
        </div>
      )}

      {blindSpot}
    </div>
  )
}
