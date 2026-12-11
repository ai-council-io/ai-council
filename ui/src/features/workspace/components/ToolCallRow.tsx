import { createElement, useState, type ReactElement } from 'react'
import {
  ArrowUpRight,
  Check,
  ChevronDown,
  ChevronRight,
  FileEdit,
  Info,
  X,
} from 'lucide-react'
import { COUNCIL_NOTICE_EXPLAINED, COUNCIL_NOTICE_LABEL } from '@/lib/council-hook-notice'
import type { ToolResultEvent, ToolStartEvent } from '../types/chat-events'
import {
  getToolActionVerb,
  getToolIcon,
  getToolInputSummary,
  isEditClassTool,
} from '../lib/tool-presentation'
import { detectDiffSummary } from '../lib/diff-summary'
import { cn } from '@/lib/utils'


// --------------------------------------------------------------------------- #
// ToolCallRow — paired tool_start + tool_result block (T6.4, P6, ADR-025).   #
//                                                                             #
// States (`CallState`):                                                       #
//   1. IN-FLIGHT (no result yet) — amber pulse pill.                         #
//   2. COMPLETED non-edit-class    — collapsed-by-default `▸ N lines` slab. #
//   3. COMPLETED edit-class        — diff summary card with `+X/−Y/N files` #
//      chip; click invokes onJumpToDiff(callId) (T6.5 wires real focus).    #
//   4. COUNCIL NOTICE — an AI Council hook held the call back; grey, never  #
//      red, and a slab even for an edit tool, since nothing was edited.     #
// --------------------------------------------------------------------------- #


export interface ToolCallRowProps {
  start: ToolStartEvent
  result?: ToolResultEvent
  /** Optional callback fired when user clicks the diff summary card.
   *  T6.5 will wire this to focus the middle (diff) pane on the affected
   *  files; T6.4 lets callers ignore it (no-op default). */
  onJumpToDiff?: (toolCallId: string) => void
}


type SettledState = 'done' | 'error' | 'council-notice'
type CallState = 'in-flight' | SettledState


function settledState(result: ToolResultEvent): SettledState {
  if (result.councilNotice) return 'council-notice'
  return result.isError ? 'error' : 'done'
}


export function ToolCallRow({ start, result, onJumpToDiff }: ToolCallRowProps) {
  const state: CallState = result ? settledState(result) : 'in-flight'
  const diffCard = isEditClassTool(start.tool) && state !== 'council-notice'

  return (
    <div
      data-event-type="tool-call"
      data-event-id={start.id}
      data-testid={`tool-call-${start.id}`}
      data-state={state}
      className="px-4 py-2 space-y-2"
    >
      <ToolPill start={start} state={state} />

      {result ? (
        diffCard ? (
          <DiffSummaryCard
            start={start}
            result={result}
            isError={state === 'error'}
            onJumpToDiff={onJumpToDiff}
          />
        ) : (
          <ResultSlab result={result} />
        )
      ) : null}
    </div>
  )
}


// --------------------------------------------------------------------------- #
// ToolPill — top row with icon + verb + input summary + status indicator.    #
// --------------------------------------------------------------------------- #


// Tint shifts through the lifecycle: amber while running, muted when done,
// destructive when failed, and quieter than done when Council held the call.
const PILL_TONE: Record<CallState, { tint: string; icon: string; name: string; summary: string }> = {
  'in-flight': {
    tint: 'border-amber-500/40 bg-amber-500/5',
    icon: 'text-amber-600 dark:text-amber-400',
    name: 'font-medium text-foreground/80',
    summary: 'text-muted-foreground',
  },
  done: {
    tint: 'border-border/60 bg-muted/10',
    icon: 'text-muted-foreground/70',
    name: 'font-medium text-foreground/80',
    summary: 'text-muted-foreground',
  },
  error: {
    tint: 'border-destructive/40 bg-destructive/5',
    icon: 'text-destructive',
    name: 'font-medium text-foreground/80',
    summary: 'text-muted-foreground',
  },
  'council-notice': {
    tint: 'border-border/40',
    icon: 'text-muted-foreground/50',
    name: 'text-muted-foreground',
    summary: 'text-muted-foreground/60',
  },
}

const STATUS_MARK: Record<CallState, () => ReactElement> = {
  'in-flight': PulseDot,
  done: DoneIcon,
  error: ErrorIcon,
  'council-notice': NoticeIcon,
}


function ToolPill({ start, state }: { start: ToolStartEvent; state: CallState }) {
  const summary = getToolInputSummary(start.tool, start.input)
  const tone = PILL_TONE[state]
  const StatusMark = STATUS_MARK[state]

  return (
    <div
      className={cn(
        'inline-flex min-w-0 max-w-full items-center gap-2',
        'rounded-md border px-2 py-1 text-xs',
        tone.tint,
      )}
    >
      {createElement(getToolIcon(start.tool), {
        className: cn('h-3 w-3 shrink-0', tone.icon),
      })}
      <span className={cn('shrink-0', tone.name)}>
        {state === 'in-flight' ? getToolActionVerb(start.tool) : start.tool}
      </span>
      {summary ? (
        <span className={cn('min-w-0 truncate font-mono', tone.summary)}>
          {summary}
        </span>
      ) : null}
      <StatusMark />
    </div>
  )
}


function PulseDot() {
  return (
    <span
      data-testid="tool-pill-pulse"
      aria-label="in flight"
      className="relative ml-1 flex h-1.5 w-1.5 shrink-0"
    >
      <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-amber-400 opacity-75" />
      <span className="relative inline-flex h-1.5 w-1.5 rounded-full bg-amber-500" />
    </span>
  )
}


function DoneIcon() {
  return (
    <Check
      aria-label="done"
      className="h-3 w-3 shrink-0 text-emerald-600 dark:text-emerald-400 ml-1"
    />
  )
}


function ErrorIcon() {
  return (
    <X
      aria-label="error"
      className="h-3 w-3 shrink-0 text-destructive ml-1"
    />
  )
}


function NoticeIcon() {
  return (
    <span title={COUNCIL_NOTICE_EXPLAINED} className="ml-1 shrink-0">
      <Info
        aria-label={COUNCIL_NOTICE_LABEL}
        className="h-3 w-3 text-muted-foreground/50"
      />
    </span>
  )
}


// --------------------------------------------------------------------------- #
// ResultSlab — collapsed-by-default output for non-edit-class results        #
// (mirrors T6.2 UX exactly).                                                  #
// --------------------------------------------------------------------------- #


const SLAB_TONE: Record<SettledState, { box: string; caption: string; label: string; text: string }> = {
  done: { box: 'bg-muted/20', caption: 'text-muted-foreground', label: 'Output', text: 'text-foreground/90' },
  error: {
    box: 'border-destructive/40 bg-destructive/5',
    caption: 'text-destructive',
    label: 'Error',
    text: 'text-foreground/90',
  },
  'council-notice': {
    box: 'border-border/40',
    caption: 'text-muted-foreground/70',
    label: COUNCIL_NOTICE_LABEL,
    text: 'text-muted-foreground',
  },
}


function ResultSlab({ result }: { result: ToolResultEvent }) {
  const [expanded, setExpanded] = useState(false)
  const lineCount = result.content.split('\n').length
  const tone = SLAB_TONE[settledState(result)]

  return (
    <div
      data-testid={`tool-result-${result.id}`}
      className={cn('rounded-md border', tone.box)}
    >
      <button
        type="button"
        data-testid={`tool-result-toggle-${result.id}`}
        onClick={() => setExpanded((x) => !x)}
        className={cn(
          'w-full flex items-center gap-2 px-3 py-1.5 text-left text-xs',
          'rounded-md transition-colors hover:bg-muted/40',
        )}
      >
        {expanded ? (
          <ChevronDown className="h-3 w-3 shrink-0 text-muted-foreground/70" />
        ) : (
          <ChevronRight className="h-3 w-3 shrink-0 text-muted-foreground/70" />
        )}
        <span className={tone.caption}>
          {tone.label} · {lineCount} {lineCount === 1 ? 'line' : 'lines'}
        </span>
      </button>
      {expanded ? (
        <pre
          className={cn(
            'max-h-96 overflow-auto border-t px-3 py-2',
            'font-mono text-xs leading-relaxed',
            'whitespace-pre-wrap wrap-anywhere',
            tone.text,
          )}
        >
          {result.content}
        </pre>
      ) : null}
    </div>
  )
}


// --------------------------------------------------------------------------- #
// DiffSummaryCard — compact +X/−Y chip for edit-class tool results.          #
// --------------------------------------------------------------------------- #


function DiffSummaryCard({
  start,
  result,
  isError,
  onJumpToDiff,
}: {
  start: ToolStartEvent
  result: ToolResultEvent
  isError: boolean
  onJumpToDiff?: (toolCallId: string) => void
}) {
  const summary = detectDiffSummary(result.content)
  const handleClick = onJumpToDiff
    ? () => onJumpToDiff(start.id)
    : undefined

  // Visual baseline: emerald when ok + parseable, muted-only when ok but
  // not parseable, destructive when isError.
  const tint = isError
    ? 'border-destructive/40 bg-destructive/5'
    : summary && (summary.linesAdded > 0 || summary.linesRemoved > 0)
      ? 'border-emerald-500/40 bg-emerald-500/5'
      : 'bg-muted/20'

  return (
    <button
      type="button"
      data-testid={`diff-summary-${start.id}`}
      onClick={handleClick}
      disabled={!handleClick}
      className={cn(
        'w-full flex min-w-0 items-center gap-3 px-3 py-2',
        'rounded-md border text-left text-xs',
        tint,
        handleClick
          ? 'hover:bg-muted/40 transition-colors cursor-pointer'
          : 'cursor-default',
      )}
    >
      <FileEdit
        className={cn(
          'h-3.5 w-3.5 shrink-0',
          isError ? 'text-destructive' : 'text-emerald-600 dark:text-emerald-400',
        )}
      />
      <div className="flex min-w-0 flex-1 items-baseline gap-2">
        <span className={cn('shrink-0 font-medium', isError ? 'text-destructive' : 'text-muted-foreground')}>
          {isError ? 'Edit failed' : 'Edited'}
        </span>
        <code className="min-w-0 truncate font-mono text-foreground/85">
          {getToolInputSummary(start.tool, start.input) || start.tool}
        </code>
      </div>

      {summary ? (
        <DiffChip
          added={summary.linesAdded}
          removed={summary.linesRemoved}
          files={summary.filesChanged}
        />
      ) : isError ? null : (
        <span title="Line counts unknown: the tool's reply carries none" className="shrink-0 text-muted-foreground/50">—</span>
      )}

      {handleClick ? (
        <ArrowUpRight aria-hidden="true" className="h-3.5 w-3.5 shrink-0 text-muted-foreground/60" />
      ) : null}
    </button>
  )
}


function DiffChip({
  added,
  removed,
  files,
}: {
  added: number
  removed: number
  files?: number
}) {
  return (
    <div className="flex shrink-0 items-center gap-1.5 font-mono text-xs tabular-nums">
      <span className="text-emerald-700 dark:text-emerald-400">+{added}</span>
      <span className="text-muted-foreground/40">/</span>
      <span className="text-destructive">−{removed}</span>
      {typeof files === 'number' ? (
        <>
          <span className="text-muted-foreground/40">·</span>
          <span className="text-muted-foreground/80">
            {files} {files === 1 ? 'file' : 'files'}
          </span>
        </>
      ) : null}
    </div>
  )
}


export default ToolCallRow
