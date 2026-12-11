import { AlertTriangle, CheckCircle2, CircleSlash } from 'lucide-react'
import type { ReactNode } from 'react'

import { Button } from '@/components/ui/button'
import { Progress } from '@/components/ui/progress'

import { RenameList, RepositoryList, UnmappedNotice } from './RepositoryNames'

import {
  RUN_COMPLETED,
  RUN_FAILED,
  RUN_RUNNING,
  RUN_UNDETERMINED,
  RUN_UNKNOWN,
  type CopyOutcome,
  type KnowledgeImportResult,
  type KnowledgeImportRun,
} from '../api/use-knowledge-import-run'

interface KnowledgeImportRunPanelProps {
  run: KnowledgeImportRun | undefined
  /** Clears a finished run from the panel; absent where the panel cannot be cleared. */
  onDismiss?: () => void
}

const fmt = (n: number | undefined) => (n ?? 0).toLocaleString()

/**
 * Where a dispatched knowledge import or copy stands, and what it did.
 *
 * One panel for both roads — the project's Import Knowledge card and the Copy to project dialog —
 * because both follow the same run. The count is the thing a person waiting looks at: entries,
 * conventions and knowledge alike, against what the bundle holds.
 */
export function KnowledgeImportRunPanel({ run, onDismiss }: KnowledgeImportRunPanelProps) {
  if (!run) return null
  const finished = run.state !== RUN_RUNNING
  return (
    <div className="space-y-3 rounded-md border p-3 text-sm" data-testid="knowledge-import-run">
      <RunStatus run={run} />
      {finished && onDismiss && (
        <div className="flex justify-end">
          <Button variant="ghost" size="sm" onClick={onDismiss}>
            Clear
          </Button>
        </div>
      )}
    </div>
  )
}

function verb(run: KnowledgeImportRun): string {
  return run.kind === 'copy' ? 'Copy' : 'Import'
}

/** The phases rag-service reports, in the reader's words. An unknown phase is shown as sent. */
const PHASES: Record<string, string> = {
  queued: 'Waiting to start.',
  "reading the target's repositories": "Reading this project's repositories.",
  'resolving authors': 'Matching authors to users here.',
  importing: 'Writing entries and binding them to code.',
  done: 'Finishing.',
}

function RunStatus({ run }: { run: KnowledgeImportRun }) {
  const state = run.state
  if (state === RUN_RUNNING) return <Running run={run} />
  if (state === RUN_COMPLETED) return <Completed run={run} />
  if (state === RUN_FAILED) {
    return <Stopped title={`${verb(run)} stopped at ${progressOf(run)}`} cause={run.failure_reason} />
  }
  if (state === RUN_UNDETERMINED) {
    return (
      <Stopped title={`${verb(run)} ended without a verdict at ${progressOf(run)}`} cause={run.failure_reason} />
    )
  }
  if (state === RUN_UNKNOWN) return <NoRecord />
  if (state) {
    return <UnknownState state={state} />
  }
  return null
}

function progressOf(run: KnowledgeImportRun): string {
  return `${fmt(run.entries_done)} of ${fmt(run.entries_total)} entries`
}

function NoRecord() {
  return (
    <Notice icon={<CircleSlash className="h-4 w-4 shrink-0 text-muted-foreground" />}>
      <p className="font-medium">AI Council has no record of this run any more</p>
      <p className="text-muted-foreground">
        The service restarted, or the run finished more than an hour ago. Start it again with the
        same file or selection: entries already written come back as up to date, the rest are
        written.
      </p>
    </Notice>
  )
}

function UnknownState({ state }: { state: string }) {
  return (
    <Notice icon={<AlertTriangle className="h-4 w-4 shrink-0 text-amber-600 dark:text-amber-400" />}>
      <p>
        The service reports a state this page does not know: <span className="font-medium">{state}</span>.
      </p>
    </Notice>
  )
}

function Running({ run }: { run: KnowledgeImportRun }) {
  const total = run.entries_total
  const percent = total > 0 ? Math.min(100, (run.entries_done / total) * 100) : 0
  return (
    <div className="space-y-2" role="status" aria-live="polite">
      <div className="flex items-baseline justify-between gap-3">
        <span className="font-medium">{run.kind === 'copy' ? 'Copying' : 'Importing'}</span>
        {total > 0 && (
          <span className="tabular-nums text-muted-foreground">
            <span className="text-base font-semibold text-foreground">{fmt(run.entries_done)}</span> of{' '}
            {fmt(total)} entries
          </span>
        )}
      </div>
      <Progress
        value={percent}
        aria-label={`${fmt(run.entries_done)} of ${fmt(total)} entries`}
        className={total > 0 ? 'h-1.5' : 'h-1.5 animate-pulse'}
      />
      <p className="text-xs text-muted-foreground">
        {PHASES[run.phase] ?? run.phase} The {verb(run).toLowerCase()} runs on the server; you can
        leave this page and come back.
      </p>
    </div>
  )
}

function Completed({ run }: { run: KnowledgeImportRun }) {
  const result = run.result
  return (
    <div className="space-y-3">
      <p className="flex items-center gap-2 font-medium">
        <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
        {verb(run)} finished: {fmt(run.entries_total)} entries handled
      </p>
      {run.copy && <CopyLine copy={run.copy} />}
      {result ? (
        <>
          <ResultTable result={result} />
          <Repositories result={result} />
          <Footnotes result={result} />
        </>
      ) : (
        <p className="text-muted-foreground">The service sent no account of what was written.</p>
      )}
    </div>
  )
}

function CopyLine({ copy }: { copy: CopyOutcome }) {
  return (
    <p className="text-muted-foreground">
      Of the selection: {fmt(copy.copied)} copied, {fmt(copy.updated)} updated, {fmt(copy.unchanged)}{' '}
      already up to date, {fmt(copy.adopted)} merged into an identical entry, {fmt(copy.overwritten)}{' '}
      overwritten, {fmt(copy.skipped)} skipped.
    </p>
  )
}

function ResultTable({ result }: { result: KnowledgeImportResult }) {
  return (
    <table className="w-full text-left">
      <thead>
        <tr className="text-xs text-muted-foreground">
          <th className="py-1 pr-2 font-normal" />
          <th className="py-1 pr-2 text-right font-normal">Conventions</th>
          <th className="py-1 text-right font-normal">Knowledge</th>
        </tr>
      </thead>
      <tbody className="tabular-nums">
        {resultRows(result).map(([label, conventions, knowledge]) => (
          <tr key={label} className="border-t">
            <td className="py-1 pr-2 text-muted-foreground">{label}</td>
            <td className="py-1 pr-2 text-right">{conventions}</td>
            <td className="py-1 text-right">{knowledge}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

/** One row per outcome: its label, then the conventions' and the knowledge's count. */
function resultRows(result: KnowledgeImportResult): [string, ReactNode, ReactNode][] {
  const searchable =
    result.index_failures > 0
      ? `${fmt(result.indexed_knowledge)} (${fmt(result.index_failures)} failed)`
      : fmt(result.indexed_knowledge)
  return [
    ['Processed', fmt(result.imported_conventions), fmt(result.imported_knowledge)],
    ['Already up to date', fmt(result.unchanged_conventions), fmt(result.unchanged_knowledge)],
    ['Merged into an identical entry', fmt(result.adopted_conventions), fmt(result.adopted_knowledge)],
    ['Renamed to avoid a clash', fmt(result.renamed_conventions), fmt(result.renamed_knowledge)],
    [
      // `relinked_*` counts the entries whose binding was worked out against this project's code,
      // including those that matched nothing: "bound" would claim links the count does not hold.
      'Checked against code',
      <Links key="c" entries={result.relinked_conventions} links={result.convention_links} />,
      <Links key="k" entries={result.relinked_knowledge} links={result.knowledge_links} />,
    ],
    [
      // Edges to the files the source said an entry rests on; a rule cites no file.
      'Linked to the files they cite',
      '—',
      <span key="t">
        {fmt(result.knowledge_cited_links)} <span className="text-muted-foreground">links</span>
      </span>,
    ],
    ['Searchable', '—', searchable],
  ]
}

function Links({ entries, links }: { entries: number; links: number }) {
  return (
    <span>
      {fmt(entries)} <span className="text-muted-foreground">({fmt(links)} links)</span>
    </span>
  )
}

function Repositories({ result }: { result: KnowledgeImportResult }) {
  const renames = Object.entries(result.repository_renames ?? {})
  const unmapped = result.unmapped_repositories ?? []
  if (!result.repositories_named) return <NoRepositoryNames />
  return (
    <div className="space-y-1">
      {renames.length > 0 ? (
        <p>
          References to code renamed from <RenameList renames={renames} />: {fmt(result.references_rewritten)}{' '}
          rewritten, {fmt(result.references_kept_both)} kept in both spellings because the bundle could not
          tell which one they meant.
        </p>
      ) : (
        unmapped.length === 0 && (
          <p className="text-muted-foreground">Repository names match this project; no reference needed renaming.</p>
        )
      )}
      {unmapped.length > 0 && (
        <UnmappedNotice>
          No repository here matches <RepositoryList names={unmapped} />. Its{' '}
          {fmt(result.references_left_on_unmapped)} references were left as they are and bind to nothing here.
        </UnmappedNotice>
      )}
    </div>
  )
}

function NoRepositoryNames() {
  return (
    <p className="text-muted-foreground">
      The bundle does not name its repositories (it was exported before format 1.3), so references to
      code were imported as written.
    </p>
  )
}

function Footnotes({ result }: { result: KnowledgeImportResult }) {
  return (
    <div className="space-y-1 text-xs text-muted-foreground">
      <p>
        Authors: {fmt(result.placeholder_users_created)} added as placeholder users,{' '}
        {fmt(result.missing_authors)} without an email in the bundle.
      </p>
      <Revisions result={result} />
      {result.link_failures > 0 ? (
        <p className="text-amber-700 dark:text-amber-400">
          {fmt(result.link_failures)} entries were written but could not be bound to code. Import
          the same file again to bind them.
        </p>
      ) : (
        <p>No entry failed to bind to code.</p>
      )}
    </div>
  )
}

/**
 * What became of the branch texts (revisions) the bundle carried — nothing when it carried none, since no count
 * could have moved. Texts left out are lost on this copy, so they read as a warning.
 */
function Revisions({ result }: { result: KnowledgeImportResult }) {
  const written = result.revisions_written ?? 0
  const notReplayed = result.revisions_not_replayed ?? 0
  const unplaced = result.revisions_unplaced ?? 0
  if (written + notReplayed + unplaced === 0) return null
  return (
    <p data-testid="knowledge-import-revisions">
      Branch texts of the entries (revisions): {fmt(written)} written, {fmt(notReplayed)} not replayed because
      their entry was already here and keeps its own texts
      {unplaced > 0 ? (
        <span className="text-amber-700 dark:text-amber-400">
          , {fmt(unplaced)} left out because none of their branches is in this project
        </span>
      ) : (
        ', none left out'
      )}
      .
    </p>
  )
}

function Stopped({ title, cause }: { title: string; cause: string }) {
  return (
    <Notice icon={<AlertTriangle className="h-4 w-4 shrink-0 text-destructive" />}>
      <p className="font-medium">{title}</p>
      <p className="text-destructive">{cause || 'The service gave no cause.'}</p>
      <p className="text-muted-foreground">
        What was written before it stopped stays written and bound to code. Start it again with the
        same file or selection to finish: those entries come back as up to date.
      </p>
    </Notice>
  )
}

function Notice({ icon, children }: { icon: ReactNode; children: ReactNode }) {
  return (
    <div className="flex items-start gap-2">
      <span className="mt-0.5">{icon}</span>
      <div className="min-w-0 space-y-1">{children}</div>
    </div>
  )
}
