import { useCallback, useEffect, useMemo, useState } from 'react'
import { Panel, PanelGroup, PanelResizeHandle } from 'react-resizable-panels'
import { AlertTriangle, EyeOff, ShieldCheck, TriangleAlert, Upload } from 'lucide-react'
import { CommitBottomBar } from './CommitBottomBar'
import type { ResolvedPrecommit } from '../lib/precommit-config'
import { CommitTimeline } from './CommitTimeline'
import { LazyDiffPanel } from './LazyDiffPanel'
import { loadDiffPanel } from '../lib/load-diff-panel'
import { FileTree } from './FileTree'
import { TaskDiffViewer } from './TaskDiffViewer'
import type { FileNode, FileStatus } from '../types/file-tree'
import type { DiffData } from '../types/diff-data'
import type { TaskDiffFile, TaskDiffResponse } from '@/types/api'
import { useTaskDiff, useTaskDiffEnrichment } from '../api/use-task-diff'
import type { DiffVerdict } from '../lib/diff-verdict'
import { summariseDiffEnrichment } from '../lib/diff-verdict'
import type { DiffScope } from '../lib/diff-scope'
import { snapshotsAgree, worktreeStateReported } from '../lib/diff-scope'
import type { UnpushedReadout } from '../lib/unpushed'
import { describeUnpushed } from '../lib/unpushed'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'
import { byCodeUnit } from '@/lib/sort-order'
import { useMediaQuery } from '@/lib/use-media-query'


// --------------------------------------------------------------------------- #
// FilesModePane — work-area for the "files & commit" mode.                    #
//                                                                             #
//   ┌──────────────┬─────────────────────────┐                                #
//   │  File Tree   │                         │                                #
//   │              │                         │                                #
//   ├──────────────┤  DiffPanel (full        │                                #
//   │  Commit      │   right-column height)  │                                #
//   │  Composer    │                         │                                #
//   └──────────────┴─────────────────────────┘                                #
//                                                                             #
// LEFT column is a vertical split: FileTree on top, the commit composer     #
// directly under it.  This keeps the «what am I committing» workflow        #
// grouped — the operator scans the changed-file list, then reads/edits the  #
// commit message in the same column without crossing the screen.  RIGHT    #
// column is a single full-height diff viewer for inspecting hunks of the   #
// currently-selected file.  Both the horizontal split (left ↔ diff) and   #
// the vertical split (tree ↔ composer) are resizable hairlines.            #
// --------------------------------------------------------------------------- #


const FILES_PANEL_GROUP_ID = 'workspace-files-mode-pane'


export interface FilesModePaneProps {
  taskId: string
  branch?: string
  defaultTargetBranch?: string
  files?: FileNode[]
  /** Override the live ``useTaskDiff`` fetch with a static payload —
   *  the existing single-file ``DiffPanel`` path used by Storybook /
   *  test fixtures.  When present, the multi-file ``TaskDiffViewer``
   *  branch is bypassed entirely. */
  diff?: DiffData
  /** Whether this pane is the visible mode.  When false, hooks are
   *  disabled so a hidden pane doesn't poll the gateway in the
   *  background.  TaskDetailPage flips this on its mode switch. */
  active?: boolean
  /** Resolved pre-commit check config (ADR-035, T8.2.d.2.e) — forwarded to
   *  the CommitBottomBar's pre-commit station. */
  precommitConfig?: ResolvedPrecommit
  /** Whether the task's project is linked to a forge (Tier 2) — forwarded to
   *  the CommitBottomBar push gate. */
  forgeLinked?: boolean
  /** Owning project id — forwarded so the push gate can open the
   *  connect-to-forge dialog. */
  projectId?: string
}


export function FilesModePane({
  taskId,
  branch,
  defaultTargetBranch,
  files,
  diff,
  active = true,
  precommitConfig,
  forgeLinked,
  projectId,
}: FilesModePaneProps) {
  // Static-diff escape hatch keeps existing tests/Storybook stable —
  // when present, skip the live fetch entirely.
  const useStaticDiff = diff !== undefined

  // Hooks only fire when this pane is the active mode, so the hidden
  // chat-mode pane doesn't keep the gateway warm with diff polls.
  const diffQuery = useTaskDiff(taskId, {
    enabled: active && !useStaticDiff,
  })
  const enrichmentQuery = useTaskDiffEnrichment(taskId, {
    enabled: active && !useStaticDiff,
  })
  // The diff renderer is fetched lazily (LazyDiffPanel); starting it with the pane lets it
  // download alongside the diff request above instead of after the diff has arrived.
  useEffect(() => {
    if (active) void loadDiffPanel()
  }, [active])

  // Which slice of the change set is on screen.  Default `worktree` because
  // that is what git shows and what the operator asked for: after a commit the
  // list must shrink to "what changed since", not keep every file the task has
  // ever touched.  The cumulative view stays one click away — it is what the
  // MR, the push policy gate and the enrichment all reason about.
  const [scope, setScope] = useState<DiffScope>('worktree')
  // Which commit's own diff the operator opened from the timeline.  `path`
  // empty means "the whole commit"; the viewer then opens on its first file.
  const [openCommit, setOpenCommit] =
    useState<{ sha: string; path: string } | null>(null)

  const diffFiles = useMemo(
    () => diffQuery.data?.files ?? [],
    [diffQuery.data?.files],
  )
  const commits = useMemo(
    () => diffQuery.data?.commits ?? [],
    [diffQuery.data?.commits],
  )

  // An injected `files` prop is the Storybook / fixture path: there is no wire
  // response behind it, so every file it names IS the working tree — the
  // semantics this pane had before scopes existed.
  const injectedFiles = files !== undefined
  // `in_working_tree` doubles as the capability probe. It and `working_tree_only`
  // ship in the same agent build, so a response carrying the per-file flag comes
  // from an agent that also honours the request flag — and there is no version on
  // the wire to ask instead. An older agent would silently ignore
  // `working_tree_only` and answer with the cumulative range, which is exactly
  // the quiet over-report this scope exists to end; so when the flag is absent
  // the scope is refused rather than approximated.
  const scopeReported = injectedFiles || worktreeStateReported(diffFiles)
  // Derived, not synchronised: an unreported working tree cannot be the active
  // scope, and an effect that "corrects" state after the fact is the React-19
  // cascade this file already removed once.
  const effectiveScope: DiffScope =
    scope === 'worktree' && !scopeReported ? 'task' : scope

  // The working tree gets its OWN request, anchored on HEAD.
  //
  // Filtering the base-anchored list by `in_working_tree` narrows the LIST
  // correctly and leaves the BODY cumulative — so a file a task commit touched
  // AND that is dirty now would show a diff wider than the scope claims. That is
  // the operator's original complaint ("after a commit I cannot tell what changed
  // THIS time") surviving on a subset of files, which is not a limitation worth
  // declaring: it is the defect, narrowed.
  //
  // Fires alongside the base query rather than after it, so switching scope costs
  // no round-trip and the staging set below is ready in either scope.
  const worktreeQuery = useTaskDiff(taskId, {
    workingTreeOnly: true,
    enabled: active && !useStaticDiff && !injectedFiles && scopeReported,
  })
  const worktreeDiffFiles = useMemo(
    () => worktreeQuery.data?.files ?? [],
    [worktreeQuery.data?.files],
  )
  const scopedDiffFiles = useMemo(
    () => (effectiveScope === 'task' ? diffFiles : worktreeDiffFiles),
    [effectiveScope, diffFiles, worktreeDiffFiles],
  )

  // A COUNT IS A FACT ONLY WHEN A SNAPSHOT ARRIVED.
  //
  // `data` is undefined both before the first success and after a failed read,
  // and `?? []` turns either into a length of zero. Rendering that zero asserts
  // "nothing changed" about a tree nobody could read — the same inversion the
  // `unknown` basis exists to prevent for the count standing beside it.
  //
  // Measured 2026-08-26 on a stand whose agent was gone: `/diff` answered 503 on
  // every attempt and the header read `working tree 0 · commits 0 · task total 0`
  // next to "clean working tree — nothing to diff". The failure pointed the
  // reassuring way, which is the direction nobody re-checks: a red card makes a
  // person look, three zeros do not.
  //
  // `isError` is NOT the condition, and that is the whole repair. Under the
  // shared retry policy a query that keeps failing stays `pending` while it
  // retries, so gating on the error flag leaves exactly the window this defect
  // lived in. The honest question is whether a snapshot is in hand.
  const taskSnapshot = injectedFiles || diffQuery.data !== undefined
  const worktreeSnapshot = injectedFiles || worktreeQuery.data !== undefined

  // Two anchors mean two requests, and two requests have NO common snapshot.
  //
  // PRECAUTIONARY, and the distinction is deliberate: the WINDOW exists by
  // construction (two independent HTTP reads), but nobody has measured whether
  // a commit from this panel ever actually lands inside it. The check is proven
  // able to SEE a skew — a mutation that makes `snapshotsAgree` always agree
  // turns three tests red — so this is not a mechanism that cannot fire; it is
  // one whose live frequency is unknown, which is a different and weaker claim
  // than "the panel draws mixed pairs".
  //
  // Cheap because both responses already carry the identity they were computed
  // at. Worth having anyway: the alternative is a count from one moment beside
  // a body from another, silently. The same SHAPE cost this project a refused
  // but sound database migration — `pg_migrate.py` read digests through one
  // `psql` and ran `pg_dump` as a separate process, and on a live database the
  // two snapshots disagreed. That precedent is about a different pair of
  // processes; it establishes the shape, not the frequency here.
  const snapshotSkew =
    effectiveScope !== 'task'
    && !injectedFiles
    && !snapshotsAgree(diffQuery.data, worktreeQuery.data)

  // The FileTree on the left and the multi-file diff viewer on the
  // right share a single data source — the gateway's per-file change
  // list — so they can never drift. Tests still get to inject `files`
  // directly via the prop.
  const fileTreeFiles: FileNode[] = useMemo(() => {
    if (files !== undefined) return files
    return scopedDiffFiles.map(taskDiffFileToFileNode)
  }, [files, scopedDiffFiles])

  // Staging is a property of the WORKING TREE, not of whichever scope happens
  // to be on screen: `git add` cannot stage a file that already matches HEAD.
  // Deriving it from the scoped list would also blow the operator's unticked
  // boxes away on every scope switch, because the re-seed effect below keys on
  // this set.
  const stageableNodes: FileNode[] = useMemo(() => {
    if (files !== undefined) return files
    return worktreeDiffFiles.map(taskDiffFileToFileNode)
  }, [files, worktreeDiffFiles])

  // One commit's own diff, fetched on demand.  `commitSha` is part of both this
  // query key and the server's cache key: without it the commit view and the
  // working-tree view of the same task would share an entry, because neither
  // `head_sha` nor `working_tree_hash` moves when you merely ask about an
  // older commit.
  const commitDiffQuery = useTaskDiff(taskId, {
    commitSha: openCommit?.sha ?? '',
    enabled:
      active
      && !useStaticDiff
      && effectiveScope === 'commits'
      && openCommit !== null,
  })

  // An empty file list is ambiguous, and the reassuring reading of it is the
  // wrong one often enough to matter: a failed diff fetch leaves `data`
  // undefined, which used to render as "no files in this task / clean working
  // tree" over a stand with real edits in it (2026-07-29 — the RPC had blown
  // its budget expanding an untracked build cache). Say which case it is.
  // `isError` alone is not the failure condition. The shared retry policy keeps
  // a failing query in `pending`, so a read that has failed several times in a
  // row still reports `isError === false` while `data` stays undefined — the
  // exact state in which this pane used to print "clean working tree" over a
  // stand it could not reach (measured 2026-08-26, agent gone, `/diff` 503).
  //
  // `failureCount > 0` is what separates "still failing" from "first load in
  // flight": a clean first fetch has never failed, so the card does not flash
  // on open, and the counts carry the honest `—` until a snapshot lands.
  //
  // `error` is only populated once the query GIVES UP; while it is still
  // retrying the cause lives in `failureReason`. Reading only `error` here
  // showed "The diff could not be loaded." over a server that had said
  // "no agent connected for vm_id=…" three times — the actionable half thrown
  // away in exactly the state the operator is most likely to be looking at.
  const diffCause = diffQuery.error ?? diffQuery.failureReason
  const diffFailure = diffQuery.isError || (!taskSnapshot && diffQuery.failureCount > 0)
    ? (diffCause instanceof Error
        ? diffCause.message
        : 'The diff could not be loaded.')
    : null
  const emptyState = diffFailure !== null
    ? <DiffUnavailable message={diffFailure} onRetry={() => void diffQuery.refetch()} />
    : undefined
  // Non-zero means the agent deliberately left untracked paths out: the diff is
  // real but PARTIAL, and presenting it as the whole change set would be the
  // same lie in a quieter register.
  const untrackedOmitted = diffQuery.data?.untracked_omitted ?? 0

  // Selected file drives which diff slice is rendered on the right.
  // ``pinnedPath`` is the operator's explicit pick (clicking a file in
  // the tree); the *effective* ``selectedPath`` is DERIVED from it +
  // the current file list during render, never synchronised via an
  // effect.  Deriving keeps it a pure function of (pick, files) — which
  // sidesteps React-19's set-state-in-effect cascade and is simpler to
  // reason about than two sync effects:
  //   • no files            → undefined (nothing to show)
  //   • pick still in list  → the pick
  //   • pick absent/empty   → first file (default, and the implicit
  //                           "reset" when the task switches to a tree
  //                           that no longer contains the prior pick,
  //                           or a committed file fell off the set)
  const [pinnedPath, setPinnedPath] = useState<string | undefined>(undefined)

  const selectedPath = useMemo<string | undefined>(() => {
    if (fileTreeFiles.length === 0) return undefined
    if (
      pinnedPath !== undefined
      && fileTreeFiles.some((f) => f.path === pinnedPath)
    ) {
      return pinnedPath
    }
    return fileTreeFiles[0]!.path
  }, [fileTreeFiles, pinnedPath])

  // Commit-staging set — repo-relative paths the operator wants in
  // the next commit.  Default = every changed/untracked/deleted file
  // pre-checked so the workflow defaults to "commit everything"
  // (the legacy ``git add -A`` behaviour).  The operator unchecks
  // items they want to defer; we ship the explicit list when it
  // doesn't equal "all stageable", otherwise we omit ``staged_paths``
  // from the commit body so the agent stays on its add-A code path.
  const [stagedPaths, setStagedPaths] = useState<Set<string>>(new Set())
  const stageableSet = useMemo(() => {
    const out = new Set<string>()
    for (const f of stageableNodes) {
      // A collapsed artifact directory is ONE row standing for thousands of
      // files whose contents nobody has seen. Pre-checking it would put them
      // all in the commit on a default the operator never chose. They can
      // still tick it — it is their repository — but not by accident.
      if (f.status !== 'unchanged' && !f.collapsedFileCount) out.add(f.path)
    }
    return out
  }, [stageableNodes])

  // True while the tree holds a directory we did not expand.
  //
  // Load-bearing for the commit body below: "everything is checked" normally
  // ships no ``staged_paths`` at all and lets the agent run ``git add -A``,
  // which would sweep the artifact straight back in — the exact outcome the
  // unchecked box was there to prevent.
  const hasCollapsedEntry = useMemo(
    () => stageableNodes.some((f) => Boolean(f.collapsedFileCount)),
    [stageableNodes],
  )

  // Reset staging selection when the task changes, OR when the
  // stageable set diverges from what we last seeded — keeps a fresh
  // commit defaulting to "everything checked" without the operator
  // having to bulk-toggle.  We compare by membership so that diffs
  // shrinking after a commit (file dropped off list) still re-seed
  // cleanly without flipping checkboxes mid-flow when only counts
  // changed.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setStagedPaths(new Set(stageableSet))
  }, [taskId, stageableSet])

  const handleToggleStaged = useCallback(
    (paths: readonly string[], nextStaged: boolean) => {
      setStagedPaths((prev) => {
        const next = new Set(prev)
        if (nextStaged) {
          for (const p of paths) next.add(p)
        } else {
          for (const p of paths) next.delete(p)
        }
        return next
      })
    },
    [],
  )

  // Effective ``staged_paths`` to ship in the commit body.  Empty
  // (undefined) = "stage everything"; otherwise an explicit list.
  // Ordered for deterministic wire shape (helps tests + log diffing).
  const stagedPathsForCommit = useMemo(() => {
    if (stageableSet.size === 0) return undefined
    const allChecked =
      stagedPaths.size === stageableSet.size
      && [...stageableSet].every((p) => stagedPaths.has(p))
    if (allChecked && !hasCollapsedEntry) return undefined
    // This list goes on the wire, so its order must not depend on the viewer.
    return [...stagedPaths].sort(byCodeUnit)
  }, [stagedPaths, stageableSet, hasCollapsedEntry])

  const stagedCount = useMemo(() => {
    let n = 0
    for (const p of stagedPaths) if (stageableSet.has(p)) n++
    return n
  }, [stagedPaths, stageableSet])

  const commitsAhead = diffQuery.data?.commits_ahead ?? -1
  const commitsAheadBasis = diffQuery.data?.commits_ahead_basis
  const unpushed = useMemo(
    () => describeUnpushed(commitsAhead, commitsAheadBasis, branch),
    [commitsAhead, commitsAheadBasis, branch],
  )

  // Below md the resizable columns leave a phone's tree ~120px and its diff
  // ~250px, so the pane stacks instead (see the layout in the return).
  const narrow = useMediaQuery('(max-width: 767px)')

  // The three parts of this mode, built once and placed by the layout below:
  // resizable columns on a desktop, one stacked column on a phone.
  const listNode =
    effectiveScope === 'commits' ? (
      <CommitTimeline
        commits={commits}
        commitsOmitted={diffQuery.data?.commits_omitted ?? 0}
        selectedSha={openCommit?.sha}
        selectedPath={openCommit?.path || undefined}
        onSelectCommitFile={(sha, path) => {
          setOpenCommit({ sha, path })
        }}
        emptyState={emptyState}
      />
    ) : (
      <FileTree
        files={fileTreeFiles}
        selectedPath={selectedPath}
        onSelectFile={setPinnedPath}
        /* Staging is offered only where it can act.  In the
           cumulative view most rows are already committed and
           `git add` cannot stage them; a checkbox there would be
           a control that does nothing. */
        stagedPaths={
          effectiveScope === 'task' ? undefined : stagedPaths
        }
        onToggleStaged={handleToggleStaged}
        emptyState={emptyState}
      />
    )

  const composerNode = (
    <CommitBottomBar
      taskId={taskId}
      branch={branch}
      defaultTargetBranch={defaultTargetBranch}
      stagedPaths={stagedPathsForCommit}
      stagedCount={stagedCount}
      stageableCount={stageableSet.size}
      commitsAhead={commitsAhead}
      commitsAheadBasis={commitsAheadBasis}
      precommitConfig={precommitConfig}
      forgeLinked={forgeLinked}
      projectId={projectId}
    />
  )

  const diffNode =
    useStaticDiff ? (
      <LazyDiffPanel data={diff} />
    ) : effectiveScope === 'commits' ? (
      <CommitDiffPane
        query={commitDiffQuery}
        openCommit={openCommit}
      />
    ) : (
      <TaskDiffViewer
        rawDiff={
          effectiveScope === 'task'
            ? diffQuery.data?.raw_diff ?? ''
            : worktreeQuery.data?.raw_diff ?? ''
        }
        files={scopedDiffFiles.map((f) => ({
          path: f.path,
          changeType: f.change_type,
          linesAdded: f.lines_added,
          linesRemoved: f.lines_removed,
          isUntracked: f.is_untracked,
          collapsedFileCount: f.collapsed_file_count,
        }))}
        selectedPath={selectedPath}
        emptyState={emptyState}
        untrackedOmitted={untrackedOmitted}
        enrichment={
          enrichmentQuery.data
            ? {
                fileBindings: enrichmentQuery.data.file_to_fqn.map((b) => ({
                  path: b.path,
                  provisional: b.provisional,
                })),
              }
            : undefined
        }
      />
    )

  return (
    <div
      data-testid="files-mode-pane"
      className="h-full w-full bg-background overflow-hidden flex flex-col"
    >
      {/* What is not on the remote, and what that was measured against.
          Renders on the unknown case too — an em dash where the number would
          be — because hiding it there is what made the push station
          unreachable on every task that cut a new branch.  Stays hidden only
          on a CONFIRMED zero, where silence is unambiguous. */}
      {unpushed.visible ? <UnpushedLine readout={unpushed} /> : null}

      {/* What the enrichment says about the change, in one line (audit AF-151).
          The backend has computed smells and reach since EnrichTaskDiff v2 and
          only the agent ever read them.

          Unlike the badge above, this renders on the QUIET case too. The badge
          hides at zero because "no unpushed commits" is unambiguous; here
          silence would mean either "nothing found" or "nothing was read", which
          is the ambiguity the line exists to end. It renders whenever there is
          enrichment data to speak for — never while it is still loading, since
          that is a third meaning again. */}
      {enrichmentQuery.data ? (
        <DiffVerdictBar verdict={summariseDiffEnrichment(enrichmentQuery.data)} />
      ) : null}

      {/* Three ranges over one path space.  Not tabs and not a numbered
          station: these have no order, so nothing here implies a sequence.
          All three always render, with their counts, so the active one can
          never vanish under the cursor. */}
      {/* `null` is not "zero files" — it is "no snapshot", and the two must not
          share a glyph. Selectability (`worktreeReported`) is a SEPARATE axis:
          a scope whose agent cannot serve it is unusable, whereas a scope whose
          read merely has not landed is still worth switching to. */}
      <ScopeSegments
        scope={effectiveScope}
        onChange={setScope}
        worktreeCount={
          injectedFiles
            ? fileTreeFiles.length
            : worktreeSnapshot ? worktreeDiffFiles.length : null
        }
        commitCount={taskSnapshot ? commits.length : null}
        taskCount={
          injectedFiles
            ? fileTreeFiles.length
            : taskSnapshot ? diffFiles.length : null
        }
        worktreeReported={scopeReported}
      />

      {snapshotSkew ? <SnapshotSkewNote /> : null}

      {narrow ? (
        // A phone: one column in the order a person works — pick a file, read
        // its diff, commit. The list and the diff get fixed heights of their
        // own so each scrolls inside itself; the column scrolls as a whole.
        <div
          data-testid="files-mode-stacked"
          className="min-h-0 flex-1 overflow-y-auto overscroll-contain"
        >
          <section aria-label="Changed files" className="h-[40dvh] overflow-hidden border-b">
            {listNode}
          </section>
          <section aria-label="Diff" className="h-[70dvh] overflow-hidden border-b">
            {diffNode}
          </section>
          <section aria-label="Commit" className="min-h-[24rem]">
            {composerNode}
          </section>
        </div>
      ) : (
      <PanelGroup
        id={FILES_PANEL_GROUP_ID}
        direction="horizontal"
        className="flex-1 min-h-0"
      >
        {/* LEFT column — vertical split: FileTree on top, commit
            composer underneath.  Default size bumped to 32% so the
            narrower textarea still shows ~6 lines of body without
            wrapping mid-word; the operator can drag the horizontal
            handle wider if they want a roomier compose surface. */}
        <Panel defaultSize={32} minSize={22}>
          <div className="h-full overflow-hidden border-r">
            <PanelGroup
              id={`${FILES_PANEL_GROUP_ID}-left`}
              direction="vertical"
              className="h-full"
            >
              <Panel defaultSize={55} minSize={20}>
                <div className="h-full overflow-hidden">{listNode}</div>
              </Panel>

              <VerticalResizeHandle />

              <Panel defaultSize={45} minSize={20}>
                {/* The composer fills its slot; its textarea grows
                    vertically to consume any remaining height so the
                    operator can read/edit a long message without an
                    empty area below it.  No ``overflow-y-auto`` on
                    the wrapper — the textarea has its own internal
                    scrollbar for content overflow. */}
                <div className="h-full overflow-hidden">{composerNode}</div>
              </Panel>
            </PanelGroup>
          </div>
        </Panel>

        <ResizeHandle />

        {/* RIGHT column — full-height diff viewer for the currently
            selected file. */}
        <Panel defaultSize={68} minSize={40}>
          <div className="h-full overflow-hidden">{diffNode}</div>
        </Panel>
      </PanelGroup>
      )}
    </div>
  )
}


function ResizeHandle() {
  return (
    <PanelResizeHandle
      className={cn(
        'group relative w-2 shrink-0',
        'cursor-col-resize outline-none',
      )}
    >
      <div
        aria-hidden="true"
        className={cn(
          'absolute inset-y-0 left-1/2 -translate-x-1/2 w-px',
          'bg-border group-hover:bg-foreground/40 transition-colors',
          'group-data-[resize-handle-active]:bg-foreground/80',
          'group-data-[resize-handle-active]:w-0.5',
        )}
      />
    </PanelResizeHandle>
  )
}


function VerticalResizeHandle() {
  // Mirror of ``ResizeHandle`` but for vertical splits — same hairline
  // language (1 px ``border/60`` line that thickens on hover/drag),
  // rotated 90°.  Used between FileTree (top of left column) and the
  // commit composer (bottom of left column).
  return (
    <PanelResizeHandle
      className={cn(
        'group relative h-2 shrink-0',
        'cursor-row-resize outline-none',
      )}
    >
      <div
        aria-hidden="true"
        className={cn(
          'absolute inset-x-0 top-1/2 -translate-y-1/2 h-px',
          'bg-border group-hover:bg-foreground/40 transition-colors',
          'group-data-[resize-handle-active]:bg-foreground/80',
          'group-data-[resize-handle-active]:h-0.5',
        )}
      />
    </PanelResizeHandle>
  )
}


/** Map the gateway's ``TaskDiffFile`` shape onto the FileTree's
 *  ``FileNode``. The per-file commit-staging checkbox decides what
 *  goes in the next commit; git's view of "who edited this" is the
 *  same regardless of operator vs AI authorship, so status here is a
 *  pure git status (modified / deleted / untracked). */
function taskDiffFileToFileNode(f: TaskDiffFile): FileNode {
  const status = mapChangeTypeToStatus(f)
  return {
    path: f.path,
    status,
    linesAdded: f.lines_added,
    linesRemoved: f.lines_removed,
    collapsedFileCount: f.collapsed_file_count,
  }
}


function mapChangeTypeToStatus(f: TaskDiffFile): FileStatus {
  if (f.change_type === 'DELETED') return 'deleted'
  if (f.is_untracked || f.change_type === 'ADDED') return 'untracked'
  return 'modified'
}


/** The readouts below are written lower-case in `lib/` for composition; a
 *  line that starts one shows it in sentence case. */
function sentence(text: string): string {
  return text ? text[0]!.toUpperCase() + text.slice(1) : text
}


function DiffVerdictBar({ verdict }: { verdict: DiffVerdict }) {
  // Three tones, because there are three states. The `unread` one is the reason
  // this component exists: it must not be able to read as the clean one.
  const tone = {
    clean: {
      border: 'border-b',
      bg: 'bg-muted/30',
      text: 'text-muted-foreground',
      Icon: ShieldCheck,
    },
    alarming: {
      border: 'border-b border-amber-700/40',
      bg: 'bg-amber-500/[0.07]',
      text: 'text-amber-700 dark:text-amber-400',
      Icon: TriangleAlert,
    },
    unread: {
      border: 'border-b border-slate-500/40',
      bg: 'bg-slate-500/[0.08]',
      text: 'text-slate-600 dark:text-slate-300',
      Icon: EyeOff,
    },
  }[verdict.tone]
  const { Icon } = tone

  return (
    <div
      data-testid="diff-verdict-bar"
      data-tone={verdict.tone}
      className={cn(
        'flex min-w-0 shrink-0 items-center gap-2 px-4 py-1.5 text-xs',
        tone.border, tone.bg, tone.text,
      )}
    >
      <Icon className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
      <span className="shrink-0 font-medium">{sentence(verdict.verdict)}</span>
      <span className="min-w-0 truncate opacity-75">{verdict.tail}</span>
    </div>
  )
}


function ScopeSegments({
  scope,
  onChange,
  worktreeCount,
  commitCount,
  taskCount,
  worktreeReported,
}: {
  scope: DiffScope
  onChange: (next: DiffScope) => void
  /** `null` = no snapshot in hand. NOT the same as zero — see the call site. */
  worktreeCount: number | null
  commitCount: number | null
  taskCount: number | null
  worktreeReported: boolean
}) {
  // The caption under each name is the RANGE, not a restatement of the name:
  // "working tree" and "task total" are the same words to anyone who has not
  // met `base_commit`, and the range is what actually separates them.
  const unmeasured = 'not measured — the diff could not be read'
  const segments: {
    key: DiffScope
    label: string
    caption: string
    count: number | null
    available: boolean
    title: string
  }[] = [
    {
      key: 'worktree',
      label: 'Working tree',
      caption: 'not yet committed',
      count: worktreeCount,
      available: worktreeReported,
      title: worktreeReported
        ? 'Files that differ from HEAD right now — what the next commit will contain'
        : 'This agent build does not report per-file working-tree state; '
          + 'update the VM toolkit to separate committed work from uncommitted',
    },
    {
      key: 'commits',
      label: 'Commits',
      caption: 'local, newest first',
      count: commitCount,
      available: true,
      title: 'Commits made on this branch since the task started',
    },
    {
      key: 'task',
      label: 'Task total',
      caption: 'since the task base',
      count: taskCount,
      available: true,
      title:
        'Everything this task changed since it was created — the range a merge '
        + 'request and the push gate reason about',
    },
  ]

  return (
    <div
      data-testid="diff-scope-segments"
      data-scope={scope}
      role="group"
      aria-label="Which changes to show"
      className="flex shrink-0 items-center border-b px-4 py-2"
    >
      <div className="inline-flex max-w-full items-stretch gap-0.5 overflow-x-auto rounded-lg bg-muted p-1 [scrollbar-width:none]">
      {segments.map((seg) => {
        const activeSeg = seg.key === scope
        return (
          <button
            key={seg.key}
            type="button"
            data-testid={`diff-scope-${seg.key}`}
            data-active={activeSeg}
            data-measured={seg.count !== null}
            disabled={!seg.available}
            title={seg.count === null ? unmeasured : seg.title}
            onClick={() => onChange(seg.key)}
            className={cn(
              'shrink-0 rounded-md px-3 py-1 text-left transition-all',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
              activeSeg
                ? 'bg-background text-foreground shadow'
                : 'text-muted-foreground hover:text-foreground',
              !seg.available && 'cursor-not-allowed opacity-50',
            )}
          >
            <span className="flex items-baseline gap-1.5 whitespace-nowrap">
              <span className="text-sm font-medium">{seg.label}</span>
              <span
                data-testid={`diff-scope-${seg.key}-count`}
                className="text-xs tabular-nums opacity-70"
              >
                {/* An em dash, not a zero. A `0` here would read as "nothing is
                    uncommitted", which is the opposite of "nobody could tell".
                    Two independent reasons to print it: the agent cannot serve
                    this scope (`available`), or no snapshot arrived (`count`
                    null). Either way the honest glyph is the same. */}
                {!seg.available || seg.count === null ? '—' : seg.count}
              </span>
            </span>
            <span className="hidden whitespace-nowrap text-[11px] text-muted-foreground sm:block">
              {seg.caption}
            </span>
          </button>
        )
      })}
      </div>
    </div>
  )
}


function UnpushedLine({ readout }: { readout: UnpushedReadout }) {
  return (
    <div
      data-testid="unpushed-line"
      data-unknown={readout.unknown}
      className={cn(
        'flex min-w-0 shrink-0 items-center gap-2 px-4 py-1.5 text-xs',
        readout.unknown
          ? 'border-b border-slate-500/40 bg-slate-500/[0.08] text-slate-600 dark:text-slate-300'
          : 'border-b border-sky-700/40 bg-sky-500/[0.06] text-sky-700 dark:text-sky-400',
      )}
    >
      <Upload className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
      <span className="shrink-0 font-medium">{sentence(readout.label)}</span>
      <span className="min-w-0 truncate opacity-75">{readout.tail}</span>
    </div>
  )
}


function SnapshotSkewNote() {
  // Not an error and not a stall: both halves are individually correct, they
  // were just measured at different moments. Saying so beats drawing a count
  // from one moment beside a body from another, and both queries converge on
  // the next round-trip.
  //
  // How often this renders in real use is UNMEASURED — see the note at the
  // `snapshotSkew` derivation. If it turns out never to fire on live work, the
  // honest follow-up is to record that as a negative result, not to leave the
  // line here implying it does.
  return (
    <div
      data-testid="diff-snapshot-skew"
      className={cn(
        'min-w-0 shrink-0 px-4 py-1.5 text-xs',
        'border-b border-amber-500/40 bg-amber-500/10',
        'text-amber-800 dark:text-amber-300',
      )}
    >
      The files changed between the two reads behind this view. Refreshing —
      the counts and the diff below may disagree for a moment.
    </div>
  )
}


function CommitDiffPane({
  query,
  openCommit,
}: {
  query: {
    data?: TaskDiffResponse
    isError: boolean
    error: unknown
    isFetching: boolean
    refetch: () => unknown
  }
  openCommit: { sha: string; path: string } | null
}) {
  if (openCommit === null) {
    return (
      <div
        data-testid="commit-diff-empty"
        className="h-full flex items-center justify-center p-4"
      >
        <div className="max-w-sm space-y-1 text-center">
          <p className="text-sm font-medium">Pick a commit</p>
          <p className="text-sm text-muted-foreground">
            Choose a commit on the left to see the diff it landed, or a file
            inside it to open that file alone.
          </p>
        </div>
      </div>
    )
  }

  if (query.isError) {
    return (
      <DiffUnavailable
        message={
          query.error instanceof Error
            ? query.error.message
            : `The diff for ${openCommit.sha.slice(0, 7)} could not be loaded.`
        }
        onRetry={() => void query.refetch()}
      />
    )
  }

  const files = query.data?.files ?? []
  // An explicit file pick wins; "the whole commit" opens on its first file so
  // the pane is never blank while the data is right there.
  const selected = openCommit.path || files[0]?.path

  return (
    <TaskDiffViewer
      rawDiff={query.data?.raw_diff ?? ''}
      files={files.map((f) => ({
        path: f.path,
        changeType: f.change_type,
        linesAdded: f.lines_added,
        linesRemoved: f.lines_removed,
        isUntracked: f.is_untracked,
        collapsedFileCount: f.collapsed_file_count,
      }))}
      selectedPath={selected}
      emptyState={
        query.isFetching ? (
          <div className="p-4 text-sm text-muted-foreground">
            Loading <code className="font-mono text-xs">{openCommit.sha.slice(0, 7)}</code>…
          </div>
        ) : undefined
      }
    />
  )
}


export default FilesModePane


// --------------------------------------------------------------------------- #
// Diff unavailable — the honest counterpart to "clean working tree".           #
// --------------------------------------------------------------------------- #

function DiffUnavailable(
  { message, onRetry }: { message: string; onRetry: () => void },
) {
  return (
    <div className="flex-1 flex items-center justify-center p-4">
      <div className="max-w-sm space-y-2 rounded-lg border border-destructive/40 bg-destructive/5 p-6 text-center">
        <AlertTriangle className="mx-auto h-5 w-5 text-destructive" />
        <p className="text-sm font-medium text-destructive">Diff unavailable</p>
        <p className="text-sm text-muted-foreground wrap-anywhere">{message}</p>
        <Button type="button" size="sm" variant="outline" onClick={onRetry}>
          Retry
        </Button>
      </div>
    </div>
  )
}
