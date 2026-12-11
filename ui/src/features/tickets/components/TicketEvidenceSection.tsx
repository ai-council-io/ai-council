import { AlertTriangle, Code2, GitBranch, Loader2, ScrollText, Ticket } from 'lucide-react'
import { Markdown } from '@/components/common/Markdown'
import { StatusPill } from './ticket-presentation'
import { conventionTone, riskTone } from '../lib/ticket-presentation'
import { ticketRef } from '../lib/ticket-link'
import { useTicketAdvice } from '../api/use-ticket-advice'
import type {
  TicketAdvice,
  TicketCodeArea,
  TicketEmptiness,
} from '../api/use-ticket-advice'

// What a ticket actually touched, and what that implies — the same report the
// `recommend_for_ticket` MCP tool renders (AF-70). One backend, two surfaces, so an
// analyst reading the ticket screen and an agent reading the tool see one answer.
//
// The section that carries the weight here is the EMPTY one. Before this existed, a
// ticket with no code links and a ticket whose distillation had never run looked the
// same: nothing. Four causes, four different fixes, and the panel now names which.

/** Strip the `<project-uuid>::` prefix an FQN carries in storage. */
const PROJECT_PREFIX_RE = /^[0-9a-f-]{36}::/i

function shortFqn(fqn: string): string {
  return fqn.replace(PROJECT_PREFIX_RE, '')
}

function Eyebrow({
  icon: Icon,
  children,
  count,
}: {
  icon: typeof Code2
  children: React.ReactNode
  count?: number
}) {
  return (
    <div className="mb-1.5 flex items-center gap-1.5 text-xs uppercase tracking-wide text-muted-foreground">
      <Icon className="h-3.5 w-3.5" />
      {children}
      {count !== undefined && <span className="tabular-nums">({count})</span>}
    </div>
  )
}

/**
 * Why this ticket links to no code, and what to do about it.
 *
 * Deliberately not hidden and not styled as an error: an absent link is a normal state
 * with a knowable cause, and the cause is the useful part. `no_match` in particular is
 * almost always one thing — the ticket source is bound to a project whose repositories
 * hold different code — and it is invisible everywhere else in the product.
 */
function NoCodeExplanation({ emptiness }: { emptiness: TicketEmptiness }) {
  const patterns = Object.entries(emptiness.pattern_matches ?? {})
  return (
    <div className="rounded-md border border-dashed bg-muted/30 p-3">
      <p className="text-sm text-foreground/90">
        {emptiness.what_to_do || 'No code links resolved for this ticket.'}
      </p>
      {patterns.length > 0 && (
        <ul className="mt-2 space-y-0.5">
          {patterns.map(([pattern, matches]) => (
            <li key={pattern} className="font-mono text-xs text-muted-foreground">
              {pattern}
              <span className="ml-2 not-italic">
                {matches === 0
                  ? '— matched nothing in this project'
                  : `— matched ${matches} entities, too many to be a reference`}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function CodeArea({ area }: { area: TicketCodeArea }) {
  return (
    <li className="flex items-baseline justify-between gap-3 text-sm">
      <span className="min-w-0 flex-1 truncate font-mono text-xs text-foreground/90" title={shortFqn(area.fqn)}>
        {area.name || shortFqn(area.fqn)}
      </span>
      <span className="shrink-0 text-xs text-muted-foreground">{area.kind}</span>
    </li>
  )
}

function RelatedTickets({ related }: { related: TicketAdvice['related_tickets'] }) {
  return (
    <div>
      <Eyebrow icon={Ticket} count={related.length}>
        Earlier tickets on this code
      </Eyebrow>
      <ul className="space-y-1">
        {related.slice(0, 8).map((r) => (
          <li key={r.external_id} className="flex items-baseline gap-2 text-sm">
            <span className="shrink-0 font-mono text-xs text-muted-foreground">
              {ticketRef(r.external_id)}
            </span>
            <span className="min-w-0 flex-1 truncate text-foreground/90">{r.subject}</span>
            <span className="shrink-0 text-xs tabular-nums text-muted-foreground">
              {r.shared} shared
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}

function Sections({ advice }: { advice: TicketAdvice }) {
  const { code, conventions, risks, related_tickets: related, emptiness } = advice
  return (
    <div className="space-y-4">
      {advice.advice.length > 0 && (
        <ol className="space-y-2">
          {advice.advice.map((step, i) => (
            <li key={i} className="flex items-start gap-2">
              <StatusPill tone={conventionTone(step.severity)} />
              <div className="min-w-0 flex-1">
                <p className="text-sm text-foreground">{step.title}</p>
                {step.detail && (
                  <p className="mt-0.5 text-xs break-words text-muted-foreground">
                    {step.detail}
                  </p>
                )}
              </div>
            </li>
          ))}
        </ol>
      )}

      <div>
        <Eyebrow icon={Code2} count={code.length}>
          Code this ticket touched
        </Eyebrow>
        {code.length > 0 ? (
          <>
            <ul className="space-y-1">
              {code.slice(0, 20).map((area) => (
                <CodeArea key={`${area.fqn}-${area.via}`} area={area} />
              ))}
            </ul>
            {code.length > 20 && (
              <p className="mt-1 text-xs text-muted-foreground">
                and {code.length - 20} more
              </p>
            )}
          </>
        ) : (
          <NoCodeExplanation emptiness={emptiness} />
        )}
      </div>

      {conventions.length > 0 && (
        <div>
          <Eyebrow icon={ScrollText} count={conventions.length}>
            Rules that apply here
          </Eyebrow>
          <ul className="space-y-1.5">
            {conventions.map((c) => (
              <li key={c.fqn || c.name} className="flex items-start gap-2">
                <StatusPill tone={conventionTone(c.severity)} />
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-medium text-foreground">{c.name}</p>
                  {/* Conventions are written as markdown — tables, code blocks, lists —
                      and one live rule in this project runs to 4 000 characters. Rendered
                      as plain text it is a wall nobody reads, which is the same as not
                      delivering it. Never truncated: the project's own rule forbids
                      clipping convention text, so the backend sheds whole rules instead. */}
                  {c.description && (
                    <Markdown
                      content={c.description}
                      className="mt-1 text-sm [&_p]:mb-2 [&_p]:leading-relaxed [&_li]:leading-relaxed [&_table]:text-xs"
                    />
                  )}
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}

      {risks.length > 0 && (
        <div>
          <Eyebrow icon={AlertTriangle} count={risks.length}>
            Known problems in this code
          </Eyebrow>
          <ul className="space-y-1.5">
            {risks.slice(0, 10).map((r, i) => (
              <li key={i} className="flex items-start gap-2">
                <StatusPill tone={riskTone(r.severity)} />
                <span className="min-w-0 flex-1 text-sm text-foreground/90">
                  {r.description || r.message || r.type || r.kind}
                  {r.file_path && (
                    <span className="ml-1 font-mono text-xs text-muted-foreground">
                      {r.file_path}
                    </span>
                  )}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {related.length > 0 && <RelatedTickets related={related} />}

      {advice.co_change.length > 0 && (
        <div>
          <Eyebrow icon={GitBranch} count={advice.co_change.length}>
            Usually changes together with
          </Eyebrow>
          <ul className="space-y-0.5">
            {advice.co_change.slice(0, 8).map((c, i) => (
              <li key={i} className="font-mono text-xs break-words text-muted-foreground">
                {c.file_path || shortFqn(c.fqn ?? '')}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}

/**
 * The evidence block on the ticket detail panel.
 *
 * Renders nothing at all only when the ticket has not been selected. A failed read is
 * announced rather than shown as absence: the sentence this panel otherwise produces —
 * "this ticket touches no code" — is one an analyst acts on by not looking.
 */
export function TicketEvidenceSection({
  projectId,
  externalId,
}: {
  projectId: string
  externalId: string
}) {
  const { data, isLoading, isError } = useTicketAdvice(projectId, externalId)

  return (
    <div className="rounded-md border bg-muted/20 p-3">
      <div className="mb-3 flex items-center gap-2 text-sm font-medium">
        <Code2 className="h-4 w-4 text-muted-foreground" />
        What this ticket touched
      </div>

      {isLoading && (
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" /> Reading the graph…
        </div>
      )}

      {isError && (
        <p className="text-sm text-amber-700 dark:text-amber-400">
          Could not read this ticket&apos;s links. That is a failure to read, not a
          finding that the ticket touches nothing.
        </p>
      )}

      {data?.degraded && data.degraded.length > 0 && (
        <div className="mb-3 rounded border border-amber-500/40 bg-amber-500/10 p-2">
          <p className="text-xs text-amber-800 dark:text-amber-300">
            This answer is incomplete — {data.degraded.length} source could not be read.
            An empty section below may be a failure, not a fact.
          </p>
        </div>
      )}

      {data && <Sections advice={data} />}
    </div>
  )
}
