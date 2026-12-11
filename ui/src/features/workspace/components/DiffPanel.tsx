import { Component, useEffect, useMemo, useRef, useState } from 'react'
import type { ErrorInfo, ReactNode } from 'react'
import { AlertTriangle, FileDiff } from 'lucide-react'
import { DiffView, DiffModeEnum } from '@git-diff-view/react'
import '@git-diff-view/react/styles/diff-view-pure.css'
import type { DiffPanelProps, HunkStatus } from '../types/diff-data'
import { cn } from '@/lib/utils'


// --------------------------------------------------------------------------- #
// DiffPanel — workspace TaskDetailPage middle pane (T6.5, P6, ADR-025).      #
//                                                                             #
// Wraps `@git-diff-view/react`'s <DiffView> with workspace-grade chrome:     #
//   • header strip — file name + Split/Unified toggle + counts chip         #
//   • per-hunk strip — numbered marker + position info (header `@@ ... @@`) #
//   • auto-scroll to first hunk on mount                                     #
//   • empty state when no data                                               #
//                                                                             #
// Per-hunk Accept / Reject buttons were removed once per-file commit         #
// staging landed — the operator now picks WHICH files commit via the file   #
// tree's checkbox column.  Hunk-level "discard back to base" is a future    #
// enhancement (would need a real `git apply -R <hunk>` wiring on the agent)  #
// and will surface as an explicit Revert action when shipped, not as a      #
// Reject mutation that silently flips local state without persisting.        #
// --------------------------------------------------------------------------- #


export function DiffPanel({
  data,
  hunkStatuses,
  forceUnified = false,
}: DiffPanelProps = {}) {
  const [mode, setMode] = useState<DiffModeEnum>(DiffModeEnum.Split)
  const firstHunkRef = useRef<HTMLDivElement | null>(null)

  // ``effectiveMode`` is what we actually render. The internal ``mode``
  // state preserves the operator's last explicit pick across selections —
  // so switching from a modified file (split) → new file (forced unified)
  // → back to a modified file restores their original split choice.
  const effectiveMode = forceUnified ? DiffModeEnum.Unified : mode

  // Each entry in `data.hunks` may be either a single ``@@``-prefixed
  // hunk (legacy / test shape) or a full per-file unified-diff blob
  // with an ``index/--- /+++`` preamble (TaskDiffViewer shape — see
  // ``splitDiffByFile``). For the per-hunk control strip we always
  // want the ``@@`` slices, so split each entry on its hunk boundaries.
  const hunkStrips = useMemo(
    () => deriveHunkStrips(data?.hunks ?? []),
    [data?.hunks],
  )

  // Auto-scroll to the first hunk on mount AND whenever data changes
  // (new diff arrives) — VS Code Source Control behaviour. instant only,
  // no smooth (T5.7.b precedent on scroll-restore decision).
  useEffect(() => {
    if (hunkStrips.length === 0) return
    const el = firstHunkRef.current
    // jsdom doesn't implement `scrollIntoView` on HTMLElement; guard so
    // unit tests don't crash on the first useEffect tick. Real browsers
    // always have it, so production behaviour is unaffected.
    if (el && typeof el.scrollIntoView === 'function') {
      el.scrollIntoView({ block: 'start' })
    }
  }, [hunkStrips])

  if (!data) {
    return <DiffPanelEmpty />
  }

  const counts = countDiffStats(hunkStrips)
  const fileName = data.newFile?.fileName ?? data.oldFile?.fileName ?? '—'

  return (
    <div className="flex flex-col bg-background">
      <DiffPanelHeader
        fileName={fileName}
        mode={effectiveMode}
        onModeChange={setMode}
        counts={counts}
        hunkCount={hunkStrips.length}
        splitAvailable={!forceUnified}
      />

      <div>
        {hunkStrips.map((hunkText, idx) => (
          <HunkSection
            key={idx}
            ref={idx === 0 ? firstHunkRef : undefined}
            hunkIndex={idx}
            totalHunks={hunkStrips.length}
            hunkText={hunkText}
            status={hunkStatuses?.[idx] ?? 'pending'}
          />
        ))}

        {/* Lib's full diff renderer — keeps split/unified + syntax. The
            lib internally renders the whole file's hunks, so we keep it
            once at the bottom; the per-hunk control strips above act as
            an action header for jumps. The boundary catches any throw
            from ``@git-diff-view/core``'s parser (e.g. malformed hunk
            header from a partial-write race) so one bad slice can't
            unmount sibling panels — the per-hunk strips above remain
            usable via Accept/Reject even when the rendered diff body
            falls back. */}
        <div className="px-1 pb-2">
          <DiffViewBoundary fileName={fileName} hunkStrips={hunkStrips}>
            <DiffView<unknown>
              data={data}
              diffViewMode={effectiveMode}
              diffViewTheme="light"
              diffViewHighlight
            />
          </DiffViewBoundary>
        </div>
      </div>
    </div>
  )
}


// --------------------------------------------------------------------------- #
// DiffViewBoundary — error boundary around the lib's renderer.                #
// --------------------------------------------------------------------------- #


interface DiffViewBoundaryProps {
  fileName: string
  hunkStrips: string[]
  children: ReactNode
}


interface DiffViewBoundaryState {
  err: Error | null
}


class DiffViewBoundary extends Component<DiffViewBoundaryProps, DiffViewBoundaryState> {
  state: DiffViewBoundaryState = { err: null }

  static getDerivedStateFromError(err: Error): DiffViewBoundaryState {
    return { err }
  }

  componentDidCatch(err: Error, info: ErrorInfo): void {
    // Log enough to triage: filename, the `@@` headers we computed, and
    // the stack from the lib. The strips themselves are short — printing
    // them inline beats hunting through React DevTools.
    if (typeof console !== 'undefined') {
      console.warn(
        '[DiffPanel] DiffView render failed for %s: %s\nhunkStrips: %o\ncomponentStack: %s',
        this.props.fileName,
        err.message,
        this.props.hunkStrips,
        info.componentStack,
      )
    }
  }

  componentDidUpdate(prev: DiffViewBoundaryProps): void {
    // When the parent feeds new content, give the lib another chance —
    // workspace edits stream in fast and a transient parse failure
    // shouldn't permanently brick the panel.
    if (this.state.err !== null && prev.hunkStrips !== this.props.hunkStrips) {
      this.setState({ err: null })
    }
  }

  render(): ReactNode {
    if (this.state.err === null) return this.props.children
    return <DiffViewFallback fileName={this.props.fileName} message={this.state.err.message} />
  }
}


function DiffViewFallback({
  fileName,
  message,
}: {
  fileName: string
  message: string
}) {
  return (
    <div
      data-testid="diff-view-fallback"
      className={cn(
        'flex items-start gap-2 rounded-md border border-amber-500/40 px-3 py-2',
        'bg-amber-500/10 text-amber-800 dark:text-amber-300',
      )}
    >
      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
      <div className="flex min-w-0 flex-col gap-0.5 text-xs">
        <span className="font-medium">The diff viewer could not draw this file</span>
        <span className="truncate font-mono text-foreground/80">
          {fileName} — {message}
        </span>
        <span className="text-muted-foreground">
          The hunk headers above still apply. Reload after the next edit to try
          the inline view again.
        </span>
      </div>
    </div>
  )
}


// --------------------------------------------------------------------------- #
// Header — file name + Split/Unified toggle + counts chip.                   #
// --------------------------------------------------------------------------- #


function DiffPanelHeader({
  fileName,
  mode,
  onModeChange,
  counts,
  hunkCount,
  splitAvailable,
}: {
  fileName: string
  mode: DiffModeEnum
  onModeChange: (m: DiffModeEnum) => void
  counts: { added: number; removed: number }
  hunkCount: number
  splitAvailable: boolean
}) {
  return (
    <header className="shrink-0 border-b bg-muted/20">
      <div className="flex items-center justify-between gap-3 px-3 py-2">
        <div className="flex min-w-0 items-center gap-2">
          <FileDiff className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
          <code className="min-w-0 truncate font-mono text-xs text-foreground/85">
            {fileName}
          </code>
          <span className="flex shrink-0 items-baseline gap-1.5 text-xs tabular-nums">
            <span className="text-emerald-700 dark:text-emerald-400">+{counts.added}</span>
            <span className="text-muted-foreground/40">/</span>
            <span className="text-destructive">−{counts.removed}</span>
            <span className="text-muted-foreground/40">·</span>
            <span className="text-muted-foreground/80">
              {hunkCount} {hunkCount === 1 ? 'hunk' : 'hunks'}
            </span>
          </span>
        </div>
        <ModeToggle
          mode={mode}
          onModeChange={onModeChange}
          splitAvailable={splitAvailable}
        />
      </div>
    </header>
  )
}


function ModeToggle({
  mode,
  onModeChange,
  splitAvailable,
}: {
  mode: DiffModeEnum
  onModeChange: (m: DiffModeEnum) => void
  splitAvailable: boolean
}) {
  return (
    <div className="inline-flex shrink-0 items-center rounded-md bg-muted p-0.5 text-xs font-medium">
      {splitAvailable ? (
        <button
          type="button"
          data-testid="diff-mode-split"
          onClick={() => onModeChange(DiffModeEnum.Split)}
          className={cn(
            'rounded px-2 py-0.5 transition-all',
            mode === DiffModeEnum.Split
              ? 'bg-background text-foreground shadow-sm'
              : 'text-muted-foreground hover:text-foreground',
          )}
        >
          Split
        </button>
      ) : null}
      <button
        type="button"
        data-testid="diff-mode-unified"
        onClick={() => onModeChange(DiffModeEnum.Unified)}
        className={cn(
          'rounded px-2 py-0.5 transition-all',
          mode === DiffModeEnum.Unified
            ? 'bg-background text-foreground shadow-sm'
            : 'text-muted-foreground hover:text-foreground',
        )}
      >
        Unified
      </button>
    </div>
  )
}


// --------------------------------------------------------------------------- #
// HunkSection — one numbered control strip per hunk.                          #
// --------------------------------------------------------------------------- #


function HunkSection({
  ref,
  hunkIndex,
  totalHunks,
  hunkText,
  status,
}: {
  ref?: React.Ref<HTMLDivElement>
  hunkIndex: number
  totalHunks: number
  hunkText: string
  status: HunkStatus
}) {
  const headerLine = parseHunkHeader(hunkText)

  return (
    <section
      ref={ref}
      data-testid={`hunk-control-${hunkIndex}`}
      data-status={status}
      className="border-b"
    >
      <div className="flex min-w-0 items-center gap-3 px-3 py-1.5 text-xs">
        <span className="shrink-0 font-medium text-muted-foreground">
          Hunk {hunkIndex + 1} of {totalHunks}
        </span>
        {headerLine ? (
          <code className="min-w-0 truncate font-mono text-muted-foreground/80">
            {headerLine}
          </code>
        ) : null}
      </div>
    </section>
  )
}


// --------------------------------------------------------------------------- #
// Empty state                                                                  #
// --------------------------------------------------------------------------- #


function DiffPanelEmpty() {
  return (
    <div className="h-full flex flex-col overflow-hidden bg-background">
      <div className="flex-1 flex items-center justify-center p-4">
        <div className="max-w-sm space-y-1 text-center">
          <FileDiff className="mx-auto h-6 w-6 text-muted-foreground/50" />
          <p className="text-sm font-medium">No diff yet</p>
          <p className="text-sm text-muted-foreground">
            Files the agent edits show up here.
          </p>
        </div>
      </div>
    </div>
  )
}


// --------------------------------------------------------------------------- #
// Helpers                                                                      #
// --------------------------------------------------------------------------- #


function countDiffStats(hunkStrips: string[]): { added: number; removed: number } {
  let added = 0
  let removed = 0
  for (const hunk of hunkStrips) {
    for (const line of hunk.split('\n')) {
      // Skip the @@ -A,B +C,D @@ header line — additions/deletions
      // outside it have a leading `+` or `-`.
      if (line.startsWith('@@')) continue
      if (line.startsWith('+++')) continue
      if (line.startsWith('---')) continue
      if (line.startsWith('+')) added += 1
      else if (line.startsWith('-')) removed += 1
    }
  }
  return { added, removed }
}


/** Normalise the ``data.hunks`` array into a flat list of ``@@``-prefixed
 *  hunk substrings. Accepts either the legacy shape (one entry == one
 *  hunk) or the multi-hunk shape used by ``TaskDiffViewer`` where a
 *  single entry is the full per-file diff (``index/--- /+++ /@@…``).
 *  Lines outside ``@@`` blocks (preamble, ``\ No newline at end of file``
 *  markers attached to a hunk) ride along with the previous hunk. */
function deriveHunkStrips(rawHunks: string[]): string[] {
  const out: string[] = []
  let buf: string[] = []
  for (const entry of rawHunks) {
    for (const line of entry.split('\n')) {
      if (line.startsWith('@@')) {
        if (buf.length) out.push(buf.join('\n'))
        buf = [line]
      } else if (buf.length) {
        buf.push(line)
      }
    }
  }
  if (buf.length) out.push(buf.join('\n'))
  return out
}


/** Pull the `@@ -A,B +C,D @@ optional-suffix` header out of a hunk text.
 *  Returns the substring after the second `@@`, trimmed; empty when not
 *  found. Used as a single-line label in the hunk control strip. */
function parseHunkHeader(hunkText: string): string {
  const firstLine = hunkText.split('\n', 1)[0] ?? ''
  if (!firstLine.startsWith('@@')) return ''
  return firstLine
}


export default DiffPanel
