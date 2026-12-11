import { Link } from 'react-router'
import { BookCheck } from 'lucide-react'
import { formatRelativeTime } from '@/lib/format-date'
import { extractApiError } from '@/lib/api-errors'
import { cn } from '@/lib/utils'
import { useClaimJournal, useProposals } from '../api/use-knowledge-review-journal'
import { KIND_WORDS, RAIL_CLASS, stateRail, stateWords, verdictWords } from '../lib/claim-label'

const OP_WORDS: Record<string, string> = {
  add: 'recorded',
  change: 'changed',
  retire: 'archived',
  undo: 'undone',
  // A verdict its second opinion did not confirm (KR-32): a row with no change to the marks.
  held: 'not applied',
}

/**
 * What a verdict not applied is (KR-32). Nobody applies one — not the applier, not a person — so none
 * of them «waits for a person»: it is held, not judged yet, or closed by an undo.
 */
/** How many verdicts are not applied, as a sentence's end: "1 verdict", never "1 verdicts". */
function verdictsNotApplied(total: number): string {
  return `${total} ${total === 1 ? 'verdict' : 'verdicts'} not applied.`
}

function notAppliedWords(application: string): string {
  if (application === 'held' || application === 'proposed') return 'not applied — its second opinion did not confirm it'
  if (application === 'undone') return 'undone by a person — nobody applies it again'
  return 'not judged yet — the next review pass applies it unless it is held'
}

/**
 * The knowledge changes a branch carries, beside its code review (R-KR-44): the marks reviews
 * recorded, changed or archived on THIS line — and the verdicts held there, which the journal lists
 * too (KR-32) — and the verdicts on it not applied: held, not judged yet, or undone. Nothing here
 * applies a verdict.
 *
 * What it does NOT do: show knowledge the branch only reads from its base — those positions belong
 * to the base line and are not this branch's change. It lists at most the first page of each and
 * says when there is more, with the way to the whole journal.
 */
export function BranchKnowledgeDeltas({
  projectId,
  repoId,
  branch,
}: {
  projectId: string
  repoId: string
  branch: string
}) {
  const filter = { repoId, branch }
  const journal = useClaimJournal(projectId, filter)
  const proposals = useProposals(projectId, filter)
  const deltas = journal.data?.pages[0]?.deltas ?? []
  const deltaTotal = journal.data?.pages[0]?.total ?? 0
  const waiting = proposals.data?.pages[0]?.proposals ?? []
  const waitingTotal = proposals.data?.pages[0]?.total ?? 0
  const error = journal.error ?? proposals.error

  return (
    <section className="space-y-3 border-t pt-5" data-testid="branch-knowledge-deltas">
      <h3 className="flex items-center gap-2 text-sm font-semibold tracking-tight">
        <BookCheck className="h-4 w-4 shrink-0 text-muted-foreground" />
        Knowledge changes on this branch
      </h3>
      {error ? (
        <p className="text-sm text-destructive">{extractApiError(error, 'The knowledge changes could not be read.')}</p>
      ) : journal.isLoading || proposals.isLoading ? (
        <p className="text-sm text-muted-foreground">Reading…</p>
      ) : deltas.length === 0 && waiting.length === 0 ? (
        <p className="text-sm text-muted-foreground" data-testid="branch-knowledge-deltas-none">
          No review of knowledge has recorded anything on this branch.
        </p>
      ) : (
        <ul className="space-y-1">
          {deltas.slice(0, 10).map((d) => {
            const state = d.op === 'undo' ? d.before : d.after
            return (
              <li
                key={d.fqn}
                className={cn('border-l-2 py-2 pl-4 space-y-1', RAIL_CLASS[d.undone_at || d.op === 'undo' ? 'neutral' : stateRail(d.after)])}
              >
                <p className="text-sm [overflow-wrap:anywhere]">
                  <span className="font-medium">{d.entry_title || d.entry_fqn}</span>{' '}
                  <span className="text-muted-foreground">
                    {OP_WORDS[d.op] ?? d.op} {formatRelativeTime(d.applied_at)}
                    {d.undone_at ? ', since undone' : ''}
                  </span>
                </p>
                {state && d.op !== 'undo' && (
                  <p className="text-xs text-muted-foreground [overflow-wrap:anywhere]">
                    {KIND_WORDS[state.kind] ?? state.kind}: {stateWords(state)}
                  </p>
                )}
              </li>
            )
          })}
          {waiting.slice(0, 10).map((p) => (
            <li key={p.request_fqn} className={cn('border-l-2 py-2 pl-4', RAIL_CLASS.neutral)}>
              <p className="text-sm [overflow-wrap:anywhere]">
                <span className="font-medium">{p.entry_title || p.entry_fqn}</span>{' '}
                <span className="text-muted-foreground">
                  — {notAppliedWords(p.application)}: {verdictWords(p.verdict, p.other_entry_title).headline}
                </span>
              </p>
            </li>
          ))}
        </ul>
      )}
      {(deltaTotal > Math.min(deltas.length, 10) || waitingTotal > Math.min(waiting.length, 10)) && (
        <p className="text-xs text-muted-foreground tabular-nums" data-testid="branch-knowledge-deltas-more">
          Showing {Math.min(deltas.length, 10)} of {deltaTotal} changes and {Math.min(waiting.length, 10)} of{' '}
          {verdictsNotApplied(waitingTotal)}{' '}
          <Link to={`/projects/${projectId}/knowledge-review`} className="underline underline-offset-4">
            Open the knowledge review
          </Link>
        </p>
      )}
    </section>
  )
}
