import { CircleSlash, MessageSquareWarning, Wrench } from 'lucide-react'
import { isAgentReport } from '../api/agent-impediment-kind'
import {
  useAgentImpediments,
  useDismissImpediment,
  type AgentImpediment,
} from '../api/use-agent-impediments'
import { standingOf, type Standing } from '../lib/section-verdicts'

/**
 * What unattended agents could not do (ADR-055) — the one page an operator reads.
 *
 * ## Two producers, one question, and they must not look alike
 *
 * **Observations** are PASSIVE: the runner recorded which tool an agent reached for
 * and did not get. That proves an ATTEMPT and is silent about the two things worth
 * acting on — why the agent wanted it, and what it built instead — because neither is
 * observable from outside a model.
 *
 * **Reports** are ACTIVE: the agent called `report_impediment` and said those two
 * things in its own words. They are the only channel between an unattended agent's
 * reasoning and a human, and they are UNVERIFIED — free text a model typed, including
 * the name it gave itself. The screen labels them as claims for that reason.
 *
 * Rendering the two alike would put a machine's measurement and a model's sentence in
 * one indistinguishable list, which is the collapse this whole feature exists to end,
 * committed at the last hop.
 *
 * ## What this section does NOT do
 *
 * Neither half can say what a workaround COST. An observation cannot (nobody asked
 * the agent); a report can only claim it. And silence is the blind spot of the active
 * half by construction: a model that works around a wall without mentioning it leaves
 * no row, and no denominator exists that would notice — nobody knows how many agents
 * hit a wall and said nothing. So "0 reported" is silence, never health, and the
 * counter row says so where it is read rather than only here.
 *
 * The passive half DOES have a denominator (`runs_examined`), which is why only it
 * can be `unmeasured` at all. The third state is named `impeded` rather than
 * `refused` because either producer can reach it: a run whose tool was denied, or an
 * agent that wrote a sentence. The rule is `standingOf` in `lib/section-verdicts.ts`,
 * which the tab's mark reads too.
 */

/** Said where the number is read, not only in the docstring above it. */
const HORIZON_TITLE =
  'The oldest run in the examined population. Runs older than this predate the ' +
  'measurement and are excluded from the count — the panel is not claiming anything ' +
  'about them.'

const REPORTED_TITLE =
  'Reports agents wrote themselves. This counter has no denominator and cannot be ' +
  'given one: nothing knows how many agents hit a wall and said nothing, so 0 here ' +
  'means silence, not health.'

const REFUSED_TITLE =
  'Runs in which the runner saw a tool asked for and denied, out of the runs ' +
  'examined. Shown as — when nothing was examined, because a rate over an ' +
  'unmeasured population is not a number.'

const RAIL: Record<Standing, string> = {
  unmeasured: 'border-amber-500/70',
  clean: 'border-emerald-500/60',
  impeded: 'border-destructive/70',
}

function RowHeader({
  item,
  showJob = true,
}: {
  item: AgentImpediment
  showJob?: boolean
}) {
  const when =
    item.started_at_seconds > 0
      ? new Date(item.started_at_seconds * 1000).toLocaleString()
      : '—'
  return (
    <div className="flex items-baseline gap-3 flex-wrap">
      {/* On a REPORT the job column carries the reporter's own name, which the
          "said by" line below already prints — measured in the browser, where the
          row read `ticket-distill for AF-345 … SAID BY TICKET-DISTILL FOR AF-345`.
          Two renderings of one fact invite the reader to look for a difference
          between them. */}
      {showJob ? (
        <span className="font-mono text-xs text-muted-foreground">{item.job}</span>
      ) : null}
      {/* min-w-0 so a long ticket subject wraps instead of widening the row —
          the overflow class this project has already paid for once. */}
      <span className="text-sm font-medium min-w-0 break-words">
        {item.subject || '(untitled)'}
      </span>
      <span className="ml-auto font-mono text-xs text-muted-foreground/70 tabular-nums">
        {when}
      </span>
    </div>
  )
}

/** A tool the runner watched an agent reach for and not get. */
function ObservationRow({ item }: { item: AgentImpediment }) {
  return (
    <div className="py-2 space-y-1 border-t border-border/40 first:border-t-0">
      <RowHeader item={item} />
      <div className="flex items-center gap-2 flex-wrap">
        {item.refused_tools.map((tool) => (
          <span
            key={tool}
            className="font-mono text-xs px-1.5 py-0.5 rounded bg-destructive/10 text-destructive"
          >
            {tool}
          </span>
        ))}
      </div>
    </div>
  )
}

/**
 * An agent's own account, quoted rather than summarised.
 *
 * Each sentence gets its own line and its own label. Joining them into one paragraph
 * is how a neighbouring panel on this page made a number read against the wrong
 * denominator — adjacency is read as relation, so what belongs apart stays apart.
 */
function ReportRow({
  item,
  onDismiss,
  dismissing,
}: {
  item: AgentImpediment
  onDismiss: (reportId: string) => void
  dismissing: boolean
}) {
  return (
    <div className="py-3 space-y-2 border-t border-border/40 first:border-t-0">
      <RowHeader item={item} showJob={false} />
      <div className="flex items-baseline gap-3 flex-wrap font-mono text-[11px] uppercase tracking-[0.12em] text-muted-foreground/70">
        <span>
          said by{' '}
          <span className="text-foreground">
            {item.reported_by || '(unnamed agent)'}
          </span>
        </span>
        {/* Only a REPORT can be dismissed, and `report_id` is what says so. An
            observation is recomputed from a journal on every read, so a button on
            one would look like a dismissal that silently did not take. */}
        {item.report_id ? (
          <button
            type="button"
            onClick={() => onDismiss(item.report_id)}
            disabled={dismissing}
            className="ml-auto normal-case tracking-normal text-xs underline underline-offset-2 text-muted-foreground hover:text-foreground disabled:opacity-50"
          >
            {dismissing ? 'dismissing…' : 'dismiss — I have dealt with this'}
          </button>
        ) : null}
      </div>
      <dl className="space-y-1.5 text-sm">
        {item.could_not ? (
          <div>
            <dt className="text-xs uppercase tracking-wide text-muted-foreground">
              could not
            </dt>
            <dd className="leading-relaxed break-words">{item.could_not}</dd>
          </div>
        ) : null}
        {item.worked_around ? (
          <div>
            <dt className="text-xs uppercase tracking-wide text-muted-foreground">
              did instead
            </dt>
            <dd className="leading-relaxed break-words">{item.worked_around}</dd>
          </div>
        ) : null}
        {item.would_unblock ? (
          <div>
            <dt className="text-xs uppercase tracking-wide text-muted-foreground">
              would have unblocked it
            </dt>
            <dd className="leading-relaxed break-words text-foreground">
              {item.would_unblock}
            </dd>
          </div>
        ) : null}
      </dl>
      {item.refused_tools.length > 0 ? (
        <div className="flex items-center gap-2 flex-wrap">
          {item.refused_tools.map((tool) => (
            <span
              key={tool}
              className="font-mono text-xs px-1.5 py-0.5 rounded bg-destructive/10 text-destructive"
            >
              {tool}
            </span>
          ))}
        </div>
      ) : null}
    </div>
  )
}

export function AgentImpedimentsSection() {
  const { data, isError } = useAgentImpediments()
  const dismiss = useDismissImpediment()

  if (isError) {
    return (
      <div className="border-l-2 border-amber-500/70 pl-5 py-4 space-y-2">
        <div className="flex items-center gap-2 font-semibold tracking-tight">
          <CircleSlash className="h-4 w-4 text-amber-500" />
          Impediments could not be read
        </div>
        <p className="text-sm text-muted-foreground leading-relaxed">
          The gateway did not answer for this section, so it reports nothing about
          what the jobs could do — not that they were unhindered.
        </p>
      </div>
    )
  }

  if (!data) return null

  const reports = data.impediments.filter(isAgentReport)
  const observations = data.impediments.filter((item) => !isAgentReport(item))

  const standing = standingOf(data)

  // 0 is ABSENCE, never 1 Jan 1970: an unset proto Timestamp arrives as zero seconds,
  // and a horizon printed as 1970 would date the measurement to a day no run existed.
  const horizon =
    data.examined_since_seconds > 0
      ? new Date(data.examined_since_seconds * 1000).toLocaleDateString()
      : null

  return (
    <div className="space-y-5">
      <div className="flex items-baseline gap-6 font-mono text-xs uppercase tracking-[0.15em] text-muted-foreground/70 flex-wrap">
        <span>
          runs examined{' '}
          <span className="tabular-nums text-foreground">{data.runs_examined}</span>
        </span>
        <span title={HORIZON_TITLE}>
          since{' '}
          <span className="tabular-nums text-foreground">{horizon ?? '—'}</span>
        </span>
        <span title={REFUSED_TITLE}>
          tools refused{' '}
          <span className="tabular-nums text-foreground">
            {data.runs_examined === 0 ? '—' : observations.length}
          </span>
        </span>
        <span title={REPORTED_TITLE}>
          agents said{' '}
          <span className="tabular-nums text-foreground">{reports.length}</span>
          <span className="normal-case tracking-normal"> (no denominator)</span>
        </span>
        <span
          className={
            standing === 'clean'
              ? 'text-emerald-500'
              : standing === 'impeded'
                ? 'text-destructive'
                : 'text-amber-500'
          }
        >
          {standing === 'unmeasured'
            ? '○ unmeasured'
            : standing === 'clean'
              ? '● nothing refused, nothing reported'
              : '● something got in the way'}
        </span>
      </div>

      <div className={`border-l-2 ${RAIL[standing]} pl-5 py-4 space-y-3`}>
        {standing === 'unmeasured' && (
          <>
            <div className="flex items-center gap-2 font-semibold tracking-tight">
              <CircleSlash className="h-4 w-4 text-amber-500" />
              No host-job run to read — this says nothing about the jobs
            </div>
            <p className="text-sm text-muted-foreground leading-relaxed">
              Neither ingest journal holds a run in the window, so there was nothing
              to inspect. That is not the same sentence as “every job got what it
              asked for”, and this section refuses to print the second one.
            </p>
          </>
        )}

        {standing === 'clean' && (
          <>
            <div className="flex items-center gap-2 font-semibold tracking-tight">
              <Wrench className="h-4 w-4 text-emerald-500" />
              Every examined run had the tools it reached for
            </div>
            <p className="text-sm text-muted-foreground leading-relaxed">
              Across{' '}
              <span className="tabular-nums text-foreground">
                {data.runs_examined}
              </span>{' '}
              runs
              {horizon ? (
                <>
                  {' '}
                  since <span className="text-foreground">{horizon}</span>
                </>
              ) : null}
              , no agent asked for a capability its job does not grant. A run older
              than that window carried no measurement and is not part of this claim.
            </p>
            <p className="text-sm text-muted-foreground leading-relaxed">
              No agent has reported an impediment either — and that half is silence,
              not evidence. An agent that worked around something without saying so
              leaves no row here, and nothing counts the ones that stayed quiet.
            </p>
          </>
        )}

        {standing === 'impeded' && (
          <>
            {reports.length > 0 && (
              <>
                <div className="flex items-center gap-2 font-semibold tracking-tight">
                  <MessageSquareWarning className="h-4 w-4 text-destructive" />
                  An agent said it could not do something
                </div>
                <p className="text-sm text-muted-foreground leading-relaxed">
                  These are the agents&apos; OWN words, unverified — including the
                  name each gave itself. They are worth reading anyway: they carry
                  the two things no observation ever can, why the agent needed
                  something and what it built instead. Act on{' '}
                  <em>would have unblocked it</em> — that is the sentence written for
                  you, then dismiss the row so what is left on this page is still
                  outstanding.
                </p>
                <div className="pt-1">
                  {reports.map((item, i) => (
                    <ReportRow
                      key={`report-${item.report_id || item.source_id}-${item.started_at_seconds}-${i}`}
                      item={item}
                      onDismiss={(reportId) => dismiss.mutate(reportId)}
                      dismissing={
                        dismiss.isPending && dismiss.variables === item.report_id
                      }
                    />
                  ))}
                </div>
              </>
            )}

            {observations.length > 0 && (
              <>
                <div
                  className={`flex items-center gap-2 font-semibold tracking-tight ${
                    reports.length > 0 ? 'pt-4' : ''
                  }`}
                >
                  <Wrench className="h-4 w-4 text-destructive" />
                  An unattended job wanted a tool it does not have
                </div>
                <p className="text-sm text-muted-foreground leading-relaxed">
                  Nobody wrote these — the runner watched a tool being asked for and
                  denied. Each row is a REQUEST, not a fault: the agent could not do
                  something and could not work around it, so its answer may be thinner
                  than it looks. Either grant the tool in that job&apos;s{' '}
                  <code>allowed_tools</code> deliberately, or change the prompt that
                  keeps asking for it. Never widen the permission mode — that is what
                  made the allowlist decorative.
                </p>
                <div className="pt-1">
                  {observations.map((item, i) => (
                    <ObservationRow
                      key={`obs-${item.source_id}-${item.started_at_seconds}-${i}`}
                      item={item}
                    />
                  ))}
                </div>
              </>
            )}
          </>
        )}
      </div>
    </div>
  )
}
