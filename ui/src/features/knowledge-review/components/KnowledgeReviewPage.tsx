import { useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router'
import { BookCheck, Undo2, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ListPane } from '@/components/common/ListPane'
import { SplitView, WorkPage, WorkPageHeader } from '@/components/common/WorkPage'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { entryHref } from '@/features/knowledge/lib/entry-link'
import { useProject } from '@/features/projects/api/use-project'
import { useCanOnProject } from '@/features/projects/lib/use-can-manage-project'
import { extractApiError } from '@/lib/api-errors'
import { formatRelativeTime } from '@/lib/format-date'
import { cn } from '@/lib/utils'
import { useClaimJournal, useUndoDelta, type ClaimDelta } from '../api/use-knowledge-review-journal'
import { KIND_WORDS, RAIL_CLASS, RAIL_TONE, stateRail, stateWords, verdictWords } from '../lib/claim-label'

/**
 * Knowledge review — what reviews of this project's knowledge marked on each entry, and what the
 * product did with it (ADR-195 §6, KC-2.7, KC-2.19, KR-32, R-KR-27, R-KR-48).
 *
 * ## What this page does NOT do
 *
 * It decides nothing: graph-service applies, holds and journals verdicts. It asks nobody to confirm a
 * verdict (KR-32, the owner's decision of 2026-10-14): one the project's second opinion did not
 * confirm is shown held, with why, and nothing applies it. It does not show entries no review has
 * reached (they wait in the review queue, Settings → Knowledge review), nor a catalogue of every
 * entry's marks — what a reader on a branch is told arrives with the entry, and the Knowledge page
 * filters entries by their state. Review never rewrites or hides an entry, so there is no entry text
 * here: the entry opens on the Knowledge page.
 *
 * ## What it does
 *
 * One journal: every applied and undone mark, and every held verdict, newest first, with Undo for a
 * person allowed to edit knowledge — a person's one handle on knowledge review. The feed says when
 * there is more than it shows. The entry whose history is shown lives in the address, so a link
 * reproduces the view; an address from before KR-32 naming a tab opens the journal.
 */
export function KnowledgeReviewPage() {
  const { id: projectId } = useParams<{ id: string }>()
  const [params, setParams] = useSearchParams()
  const entry = params.get('entry') ?? ''

  const { data: project } = useProject(projectId)
  const canOnProject = useCanOnProject()
  const mayEdit = canOnProject(project, 'knowledge', 'edit')

  const clearEntry = () => {
    const next = new URLSearchParams(params)
    next.delete('entry')
    setParams(next, { replace: true })
  }

  const header = (
    <WorkPageHeader title="Knowledge review" detailOpen={false}
      icon={<BookCheck className="h-5 w-5 shrink-0 text-muted-foreground" />}>
      <p className="max-w-prose text-sm leading-relaxed text-muted-foreground">
        What reviews of this project&apos;s knowledge found, and what was done with it. A review never rewrites
        or hides an entry: it marks it — outdated since a commit, superseded in whole or in part, disputed — and
        readers get the entry with its marks beside it.
      </p>
    </WorkPageHeader>
  )
  const journal = (
    <ListPane label="Knowledge review journal" viewportRef={null}>
      <Journal projectId={projectId} entry={entry} mayEdit={mayEdit} onClearEntry={clearEntry} />
    </ListPane>
  )
  return <WorkPage header={header}><SplitView list={journal} /></WorkPage>
}

const OP_WORDS: Record<string, string> = {
  add: 'Recorded',
  change: 'Changed',
  retire: 'Archived',
  undo: 'Undone',
}

function EntryLink({ projectId, fqn, title }: { projectId: string | undefined; fqn: string; title: string }) {
  return (
    <Link
      to={entryHref(projectId, fqn)}
      className="min-w-0 font-semibold tracking-tight underline-offset-4 [overflow-wrap:anywhere] hover:underline"
    >
      {title || fqn.split('/').at(-1)}
    </Link>
  )
}

function MoreRows({
  shown,
  total,
  hasMore,
  loading,
  onMore,
  noun,
}: {
  shown: number
  total: number
  hasMore: boolean
  loading: boolean
  onMore: () => void
  noun: [string, string]
}) {
  const named = total === 1 ? noun[0] : noun[1]
  if (!hasMore) {
    return shown > 0 ? (
      <p className="text-xs text-muted-foreground tabular-nums" data-testid="knowledge-review-whole">
        {total === 1 ? `The only ${named} is shown.` : `All ${total} ${named} shown.`}
      </p>
    ) : null
  }
  return (
    <div className="flex flex-wrap items-center gap-3" data-testid="knowledge-review-more">
      <p className="text-xs text-muted-foreground tabular-nums">
        Showing {shown} of {total} {named}.
      </p>
      <Button variant="outline" size="sm" onClick={onMore} disabled={loading}>
        {loading ? 'Loading…' : 'Show more'}
      </Button>
    </div>
  )
}

function undoRefusal(err: unknown): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } } | null)?.response?.data?.detail
  if (detail && typeof detail === 'object' && 'reason' in detail) return String((detail as { reason: string }).reason)
  return extractApiError(err, 'The undo did not go through.')
}

function Journal({
  projectId,
  entry,
  mayEdit,
  onClearEntry,
}: {
  projectId: string | undefined
  entry: string
  mayEdit: boolean
  onClearEntry: () => void
}) {
  const journal = useClaimJournal(projectId, entry ? { entryFqn: entry } : {})
  const undo = useUndoDelta(projectId)
  const [asking, setAsking] = useState<ClaimDelta | null>(null)
  const [refusals, setRefusals] = useState<Record<string, string>>({})

  const rows = journal.data?.pages.flatMap((p) => p.deltas) ?? []
  const first = journal.data?.pages[0]
  const last = journal.data?.pages.at(-1)

  if (journal.isLoading) return <LoadingSpinner />
  if (journal.error) {
    return <p className="text-sm text-destructive">{extractApiError(journal.error, 'The journal could not be read.')}</p>
  }

  return (
    <div className="space-y-4">
      {entry && (
        <div className="flex flex-wrap items-center gap-2 text-sm" data-testid="knowledge-review-history-of">
          <span className="text-muted-foreground">History of</span>
          <span className="font-medium [overflow-wrap:anywhere]">{rows[0]?.entry_title || entry}</span>
          <Button variant="ghost" size="sm" className="h-7 px-2" onClick={onClearEntry}>
            <X className="mr-1 h-3.5 w-3.5" />
            Every entry
          </Button>
        </div>
      )}
      {rows.length === 0 ? (
        <p className="max-w-prose text-sm leading-relaxed text-muted-foreground" data-testid="knowledge-review-journal-empty">
          Nothing has been marked yet. Each mark a review sets appears here as it is set; a verdict held by the
          project&apos;s second opinion appears here too, with why.
        </p>
      ) : (
        <ol className="space-y-1">
          {rows.map((row) => (
            <JournalEntry
              key={row.fqn}
              row={row}
              projectId={projectId}
              mayUndo={mayEdit}
              refusal={refusals[row.fqn]}
              onUndo={() => setAsking(row)}
            />
          ))}
        </ol>
      )}
      <MoreRows
        shown={rows.length}
        total={first?.total ?? 0}
        hasMore={!!last?.has_more}
        loading={journal.isFetchingNextPage}
        onMore={() => void journal.fetchNextPage()}
        noun={['change', 'changes']}
      />
      <ConfirmDialog
        open={asking !== null}
        onOpenChange={(open) => !open && setAsking(null)}
        tone="default"
        title="Undo this change?"
        description="The entry's marks go back to what they were before this change."
        itemName={asking?.entry_title}
        itemHint={asking ? `on ${asking.branch}` : undefined}
        confirmLabel="Undo"
        reversibilityNote="The verdict is closed: no review applies it again. A new review of the entry gives a new verdict."
        isPending={undo.isPending}
        onConfirm={() => {
          const row = asking
          if (!row) return
          undo.mutate(row.fqn, {
            onSuccess: () => setRefusals((prev) => ({ ...prev, [row.fqn]: '' })),
            onError: (err) => setRefusals((prev) => ({ ...prev, [row.fqn]: undoRefusal(err) })),
            onSettled: () => setAsking(null),
          })
        }}
      />
    </div>
  )
}

type RowProps = {
  row: ClaimDelta
  projectId: string | undefined
  mayUndo: boolean
  refusal: string | undefined
  onUndo: () => void
}

/** A journal row of either kind: a change to an entry's marks, or a verdict nothing applied. */
function JournalEntry(props: Readonly<RowProps>) {
  return props.row.op === 'held' ? <HeldRow row={props.row} projectId={props.projectId} /> : <JournalRow {...props} />
}

/**
 * A verdict the project's second opinion did not confirm (KR-32): nothing changed in the entry's marks,
 * and nothing applies it — so the row says what the verdict said and why it is held, and offers no action.
 */
function HeldRow({ row, projectId }: Readonly<{ row: ClaimDelta; projectId: string | undefined }>) {
  const said = verdictWords(row.verdict, '', row.verdict.other_entry_fqn === row.entry_fqn)
  return (
    <li className={cn('border-l-2 py-4 pl-5 space-y-2', RAIL_CLASS.neutral)} data-testid="knowledge-review-delta-held">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="text-sm font-medium">Not applied</span>
        <EntryLink projectId={projectId} fqn={row.entry_fqn} title={row.entry_title} />
        <span className="font-mono text-xs text-muted-foreground [overflow-wrap:anywhere]">{row.branch}</span>
        <span className="ml-auto text-xs text-muted-foreground tabular-nums">{formatRelativeTime(row.applied_at)}</span>
      </div>
      {row.verdict.form && <p className="max-w-prose text-sm text-muted-foreground">{said.headline}</p>}
      {said.detail && (
        <p className="max-w-prose text-sm leading-relaxed text-muted-foreground [overflow-wrap:anywhere]">{said.detail}</p>
      )}
      <p className="max-w-prose text-sm leading-relaxed [overflow-wrap:anywhere]">
        The project&apos;s second opinion did not confirm this verdict:{' '}
        {row.held_because.join('; ') || 'no reason was recorded'}.
      </p>
      <p className="text-xs text-muted-foreground">
        Nothing changed in the entry&apos;s marks.
        {row.verdict.form ? <TierNote tier={row.tier} /> : null}
      </p>
    </li>
  )
}

function JournalRow({
  row,
  projectId,
  mayUndo,
  refusal,
  onUndo,
}: Readonly<RowProps>) {
  const undone = Boolean(row.undone_at)
  const isUndo = row.op === 'undo'
  const shown = isUndo ? row.before : row.after
  const said = isUndo ? null : verdictWords(row.verdict, '', row.verdict.other_entry_fqn === row.entry_fqn)
  const rail = undone || isUndo ? 'neutral' : said && row.verdict.form ? said.rail : stateRail(row.after)
  const who = row.applied_by ? row.applied_by.name || row.applied_by.email || row.applied_by.id : null

  return (
    <li
      className={cn('border-l-2 py-4 pl-5 space-y-2', RAIL_CLASS[rail], (undone || isUndo) && 'opacity-80')}
      data-testid={`knowledge-review-delta-${row.op}`}
    >
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="text-sm font-medium">{OP_WORDS[row.op] ?? row.op}</span>
        <EntryLink projectId={projectId} fqn={row.entry_fqn} title={row.entry_title} />
        <span className="font-mono text-xs text-muted-foreground [overflow-wrap:anywhere]">{row.branch}</span>
        <span className="ml-auto text-xs text-muted-foreground tabular-nums">{formatRelativeTime(row.applied_at)}</span>
      </div>
      {said && row.verdict.form && (
        <p className={cn('max-w-prose text-sm', RAIL_TONE[said.rail])}>{said.headline}</p>
      )}
      {shown && (
        <p className={cn('max-w-prose text-sm', isUndo ? 'text-muted-foreground' : RAIL_TONE[stateRail(shown)])}>
          {isUndo ? 'Back to: ' : ''}
          {stateWords(shown)}
          {shown.kind && <span className="ml-2 text-xs text-muted-foreground">{KIND_WORDS[shown.kind] ?? shown.kind}</span>}
        </p>
      )}
      {!isUndo && (shown?.divergence || said?.detail) && (
        <p className="max-w-prose text-sm leading-relaxed text-muted-foreground [overflow-wrap:anywhere]">
          {shown?.divergence || said?.detail}
        </p>
      )}
      <p className="text-xs text-muted-foreground">
        {isUndo ? `Undone by ${who ?? 'a person'}.` : who ? `Applied by ${who}.` : 'Applied on its own by the review.'}
        {!isUndo && shown?.model ? <> Reviewed by {shown.model}<TierNote tier={row.tier} />.</> : ''}
      </p>
      {undone ? (
        <p className="text-xs text-muted-foreground">Undone {formatRelativeTime(row.undone_at)}.</p>
      ) : (
        !isUndo &&
        mayUndo && (
          <Button variant="outline" size="sm" className="h-7" onClick={onUndo} data-testid="knowledge-review-undo">
            <Undo2 className="mr-1.5 h-3.5 w-3.5" />
            Undo
          </Button>
        )
      )}
      {refusal && (
        <p role="alert" className="text-sm text-amber-700 dark:text-amber-400">
          Not undone: {refusal}
        </p>
      )}
    </li>
  )
}

/**
 * Which of a review's two calls answered this verdict (KR-8).
 *
 * A review asks the short call about pairs and the agent about code tasks (KR-65; before it, the agent
 * only got the code tasks the short call could not settle), and the two calls cost differently — so
 * which one answered is worth reading beside the model's name. A verdict from before the field says
 * nothing: absent is unknown, never dressed as either.
 */
const TIER_WORDS: Record<string, string> = {
  short: 'short call', agent: 'agent', carry: 'carried', measured: 'measured',
}
const TIER_MEANS: Record<string, string> = {
  short: 'One model, no tools: it read only what the review handed it.',
  agent: 'A reviewer read the code itself, in a checkout of this line with read-only tools.',
  // KR-12: the sweep's own tier — the model named beside it gave the verdict earlier, on older code.
  carry:
    'No model was asked: nothing the verdict read moved and its quotes are still in the code, so the ' +
    'sweep carried it to this commit.',
  // KR-14: the same verdict, its check completed — the line had moved on before the answer was recorded.
  measured:
    'The answer came back after the branch moved on; the sweep measured the symbols whose files had not ' +
    'changed in between on the new commit — no model was asked.',
}

/** The tier that answered, beside the model's name; nothing for a verdict from before the field. */
function TierNote({ tier }: Readonly<{ tier: string }>) {
  return TIER_WORDS[tier] ? <span title={TIER_MEANS[tier]}> ({TIER_WORDS[tier]})</span> : null
}
