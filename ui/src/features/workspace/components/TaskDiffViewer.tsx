import { useMemo } from 'react'
import type { ReactNode } from 'react'
import { FileDiff } from 'lucide-react'
import { LazyDiffPanel } from './LazyDiffPanel'
import { splitDiffByFile } from '../lib/split-diff-by-file'
import type { DiffData } from '../types/diff-data'
import { cn } from '@/lib/utils'
import { diffHasNoBeforeSide } from '../lib/diff-sides'


// --------------------------------------------------------------------------- #
// TaskDiffViewer — multi-file diff layout used by FilesModePane (T-WD-008).  #
//                                                                             #
// Splits the raw_diff blob into per-file slices, pairs each with the         #
// matching enrichment row from /diff/enrichment, and stacks them as           #
// FileEnrichmentRow + DiffPanel pairs.  Reuses DiffPanel verbatim — does     #
// NOT replace its single-file surface.                                        #
// --------------------------------------------------------------------------- #


export interface TaskDiffViewerFile {
  path: string
  /** ADDED | MODIFIED | DELETED | RENAMED | COPIED. */
  changeType: string
  linesAdded: number
  linesRemoved: number
  isUntracked: boolean
  /** Files inside an untracked directory the agent listed but did not expand.
   *  Absent / 0 for an ordinary file. */
  collapsedFileCount?: number
}


export interface TaskDiffViewerEnrichmentBinding {
  /** Path of the file this binding applies to. */
  path: string
  /** True when MapPathsToFqn returned empty for this path. */
  provisional: boolean
}


export interface TaskDiffViewerProps {
  /** Concatenated unified diff covering every file. */
  rawDiff: string
  files: TaskDiffViewerFile[]
  /** Optional enrichment overlay.  Falsy renders the diff alone. */
  enrichment?: {
    fileBindings: TaskDiffViewerEnrichmentBinding[]
  }
  /** Empty-state slot — rendered when ``files`` is empty. */
  emptyState?: ReactNode
  /** When set, render only the diff for this file path. The selection
   *  lives in the parent (FilesModePane) so the FileTree on the left
   *  and the diff pane stay in lockstep. When omitted, every file is
   *  rendered — preserved for tests and standalone usage. */
  selectedPath?: string
  /** Untracked paths the agent deliberately left out of ``rawDiff`` because a
   *  budget was exhausted. Non-zero renders a notice: a partial diff that looks
   *  whole is how a reviewer approves what they never saw. */
  untrackedOmitted?: number
}



export function TaskDiffViewer({
  rawDiff,
  files,
  enrichment,
  emptyState,
  selectedPath,
  untrackedOmitted = 0,
}: TaskDiffViewerProps) {
  // Index per-file slices once; they are pure functions of rawDiff.
  const slices = useMemo(() => splitDiffByFile(rawDiff), [rawDiff])

  // Pre-build the ``DiffData`` payload per file and cache it in a Map
  // so each ``<LazyDiffPanel>`` receives a stable object identity across
  // unrelated re-renders (enrichment refetch, file-tree selection,
  // window resize). Without this the inline literal would mint a new
  // ``data`` reference every render — the ``@git-diff-view/react``
  // wrapper rebuilds its DiffFile + re-parses the unified diff on
  // every identity change, multiplying parser work and surfacing
  // transient parser errors as render-time throws.
  const diffDataByPath = useMemo(() => {
    const m = new Map<string, DiffData>()
    for (const [path, slice] of slices) {
      m.set(path, {
        oldFile: { fileName: path, fileLang: null, content: null },
        newFile: { fileName: path, fileLang: null, content: null },
        // Full per-file diff (with ``index/--- /+++`` preamble) as a
        // single entry. ``@git-diff-view/core``'s parser scans for
        // the ``+++`` line to recognise a unified-diff block; feeding
        // it bare ``@@`` hunks makes it treat the entry as «no diff»
        // and render an empty TBODY. ``DiffPanel`` re-splits this blob
        // into per-hunk strips for its control rows.
        hunks: slice.fullText ? [slice.fullText] : [],
      })
    }
    return m
  }, [slices])

  // Index enrichment by path for O(1) lookup at render time.
  const fileBindingByPath = useMemo(() => {
    const m = new Map<string, TaskDiffViewerEnrichmentBinding>()
    for (const b of enrichment?.fileBindings ?? []) m.set(b.path, b)
    return m
  }, [enrichment])

  // When a selection is active, render only that file — but keep the
  // file's original position in the changed-set so the "FILE 03 / 05"
  // marker still tells the user where they are in the wider diff.
  // When no selection (legacy/tests), render every file as before.
  // Computed before the early returns below so the hook order stays
  // stable across renders (React's Rules of Hooks).
  const visibleFiles = useMemo(() => {
    if (selectedPath === undefined) {
      return files.map((f, idx) => ({ file: f, originalIndex: idx }))
    }
    const idx = files.findIndex((f) => f.path === selectedPath)
    if (idx === -1) return []
    return [{ file: files[idx]!, originalIndex: idx }]
  }, [files, selectedPath])

  // Two very different reasons a file is missing, and one counter for both.
  // Files inside a collapsed directory ARE listed — the row is right there in
  // the tree, and it stays out of the commit unless the operator ticks it. Files
  // dropped by the budget are not listed anywhere. Telling the reader "not
  // shown" for the first case sends them looking for something they can see;
  // reassuring them about the second would be a lie. So separate the two.
  const collapsedTotal = useMemo(
    () => files.reduce((n, f) => n + (f.collapsedFileCount ?? 0), 0),
    [files],
  )
  const droppedTotal = Math.max(0, untrackedOmitted - collapsedTotal)

  if (files.length === 0) {
    return (
      <div
        data-testid="task-diff-viewer-empty"
        className="h-full flex flex-col overflow-hidden bg-background"
      >
        {emptyState ?? <DefaultEmpty />}
      </div>
    )
  }

  const partialNotice = untrackedOmitted > 0 ? (
    <div
      data-testid="diff-partial-notice"
      className="shrink-0 border-b border-amber-500/40 bg-amber-500/10 px-4 py-2"
    >
      <p className="text-xs text-amber-800 dark:text-amber-300">
        {collapsedTotal > 0 && (
          <>
            {collapsedTotal} {collapsedTotal === 1 ? 'file sits' : 'files sit'} in
            untracked directories listed above but not expanded — nothing in them
            is tracked by git. They stay out of the commit unless you tick them.
          </>
        )}
        {collapsedTotal > 0 && droppedTotal > 0 && ' '}
        {droppedTotal > 0 && (
          <>
            {droppedTotal} more untracked{' '}
            {droppedTotal === 1 ? 'file is' : 'files are'} not listed at all — the
            working tree holds more than this diff can carry. Keep build caches
            out of the worktree to see everything.
          </>
        )}
      </p>
    </div>
  ) : null

  if (selectedPath !== undefined && visibleFiles.length === 0) {
    return (
      <div
        data-testid="task-diff-viewer"
        className="h-full flex flex-col overflow-hidden bg-background"
      >
        <div className="flex-1 flex items-center justify-center p-4">
          <div className="max-w-sm space-y-1 text-center">
            <FileDiff className="mx-auto h-6 w-6 text-muted-foreground/50" />
            <p className="text-sm font-medium">Pick a file</p>
            <p className="text-sm text-muted-foreground">
              Select one from the list to see its diff.
            </p>
          </div>
        </div>
      </div>
    )
  }

  return (
    <div
      data-testid="task-diff-viewer"
      className="h-full flex flex-col overflow-y-auto bg-background"
    >
      {partialNotice}
      {visibleFiles.map(({ file: f, originalIndex }) => {
        const slice = slices.get(f.path)
        const binding = fileBindingByPath.get(f.path)
        const isUnknown = Boolean(binding?.provisional)
        // «New» means there's no «before» side to diff against, so split
        // view is pure horizontal waste — lock the inner DiffPanel to
        // unified.  Decide from the diff BODY that is actually rendered,
        // not the ``change_type`` label: ``git diff --name-status`` reports
        // a file created-from-empty (or committed-on-task-branch against
        // some anchors) as MODIFIED, which diverges from the unified-diff
        // block the user sees. The body is the source of truth — a creation
        // shows ``new file mode`` / ``--- /dev/null`` / a ``@@ -0,0`` hunk
        // (the whole prior side is empty). ADDED / untracked stay as fast
        // paths; RENAMED files are NOT new (both sides exist → split useful).
        const isNewFile =
          f.changeType === 'ADDED' ||
          f.isUntracked ||
          (slice ? diffHasNoBeforeSide(slice.fullText) : false)
        return (
          <article
            key={f.path}
            data-testid={`task-diff-viewer-file-${originalIndex}`}
            className="border-b last:border-b-0"
          >
            <FileEnrichmentRow
              index={originalIndex}
              total={files.length}
              file={f}
              unknownPath={isUnknown}
            />
            {slice && diffDataByPath.has(f.path) ? (
              <LazyDiffPanel
                data={diffDataByPath.get(f.path)}
                forceUnified={isNewFile}
              />
            ) : (
              <div className="px-3 py-2 text-xs text-muted-foreground">
                The diff for this file could not be cut out of the change set.
              </div>
            )}
          </article>
        )
      })}
    </div>
  )
}


// --------------------------------------------------------------------------- #
// FileEnrichmentRow — strip above each file (path · counts · binding state). #
// --------------------------------------------------------------------------- #


function FileEnrichmentRow({
  index,
  total,
  file,
  unknownPath,
}: {
  index: number
  total: number
  file: TaskDiffViewerFile
  unknownPath: boolean
}) {
  return (
    <header
      data-testid={`file-enrichment-row-${index}`}
      className="sticky top-0 z-10 shrink-0 border-b bg-background/95 backdrop-blur-sm"
    >
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 text-xs">
        <span className="shrink-0 text-muted-foreground">
          File {index + 1} of {total}
        </span>
        <FileDiff className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
        <code className="min-w-0 flex-1 truncate font-mono text-foreground/85">
          {file.path}
        </code>
        <ChangeBadge
          changeType={file.changeType}
          isUntracked={file.isUntracked}
        />
        <CountBadge added={file.linesAdded} removed={file.linesRemoved} />
        {unknownPath ? (
          <span
            data-testid={`file-enrichment-row-${index}-unknown-path`}
            className="shrink-0 text-muted-foreground"
            title="The code graph does not know this path yet — it is matched by name only"
          >
            Not in the code graph
          </span>
        ) : null}
      </div>
    </header>
  )
}


function ChangeBadge({
  changeType,
  isUntracked,
}: {
  changeType: string
  isUntracked: boolean
}) {
  // Untracked files get an emerald accent so a brand-new file reads as
  // a positive event rather than an «edit» — matches DiffPanel's
  // emerald=Accept palette.
  const isAdded = changeType === 'ADDED' || isUntracked
  const isDeleted = changeType === 'DELETED'
  return (
    <span
      data-testid="change-badge"
      className={cn(
        'shrink-0 rounded-md border px-1.5 py-0.5 text-[11px] font-medium',
        isAdded
          ? 'border-emerald-500/40 bg-emerald-500/5 text-emerald-700 dark:text-emerald-400'
          : isDeleted
            ? 'border-destructive/40 bg-destructive/5 text-destructive'
            : 'border-border/60 bg-muted/10 text-muted-foreground',
      )}
    >
      {isUntracked ? 'Untracked' : changeTypeLabel(changeType)}
    </span>
  )
}


function changeTypeLabel(changeType: string): string {
  const lower = changeType.toLowerCase()
  return lower ? lower[0]!.toUpperCase() + lower.slice(1) : lower
}


function CountBadge({ added, removed }: { added: number; removed: number }) {
  return (
    <span className="flex shrink-0 items-baseline gap-1.5 font-mono text-xs tabular-nums">
      <span className="text-emerald-700 dark:text-emerald-400">+{added}</span>
      <span className="text-muted-foreground/40">/</span>
      <span className="text-destructive">−{removed}</span>
    </span>
  )
}


function DefaultEmpty() {
  return (
    <div className="flex-1 flex items-center justify-center p-4">
      <div className="max-w-sm space-y-1 text-center">
        <FileDiff className="mx-auto h-6 w-6 text-muted-foreground/50" />
        <p className="text-sm font-medium">Clean working tree</p>
        <p className="text-sm text-muted-foreground">Nothing to diff.</p>
      </div>
    </div>
  )
}


export default TaskDiffViewer
