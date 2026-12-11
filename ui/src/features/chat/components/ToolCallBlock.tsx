import { createElement, useEffect, useRef, useState } from 'react'
import {
  ChevronRight, Loader2, Check, X, Info, Wrench, Search, GitBranch, BarChart3, Terminal, FileText,
  type LucideIcon,
} from 'lucide-react'
import { cn } from '@/lib/utils'
import type { ToolCallInfo } from '../types'
import { formatElapsed, runningSubAgents, subAgentDescriptions } from '../lib/turn-status'
import { COUNCIL_NOTICE_EXPLAINED, COUNCIL_NOTICE_LABEL } from '@/lib/council-hook-notice'

interface ToolCallsSummaryProps {
  calls: ToolCallInfo[]
}

const TOOL_ICONS: Record<string, typeof Wrench> = {
  explore_entity: Search,
  find_usages: Search,
  search_code: Search,
  grep_code: Search,
  Grep: Search,
  Glob: Search,
  get_dependency_graph: GitBranch,
  get_quality_dashboard: BarChart3,
  get_architecture_overview: BarChart3,
  Bash: Terminal,
  Read: FileText,
}

function getToolIcon(tool: string) {
  const short = tool.replace(/^mcp__ai-council__/, '')
  return TOOL_ICONS[short] ?? Wrench
}

function getToolDisplayName(tool: string) {
  return tool.replace(/^mcp__ai-council__/, '')
}

/**
 * Compact summary of all tool calls in a message.
 * Shows a single collapsible block with tool count and individual details on expand.
 */
export function ToolCallsSummary({ calls }: ToolCallsSummaryProps) {
  const [expanded, setExpanded] = useState(false)

  const running = calls.filter((c) => c.status === 'running').length

  const agents = runningSubAgents(calls)
  const briefs = subAgentDescriptions(calls)
  const elapsed = useElapsedWhile(running > 0)

  return (
    <div className="my-2 rounded-lg border bg-muted/20 text-xs">
      <button
        onClick={() => setExpanded(!expanded)}
        className="flex w-full items-center gap-2 px-3 py-2 text-left hover:bg-muted/40 transition-colors"
      >
        <ChevronRight
          className={cn('h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform', expanded && 'rotate-90')}
        />
        <Wrench className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
        <span className="text-muted-foreground">
          {agents > 0 ? (
            <>{agents} sub-agent{agents > 1 ? 's' : ''} working</>
          ) : running > 0 ? (
            <>{running} tool{running > 1 ? 's' : ''} running</>
          ) : (
            <>{calls.length} tool call{calls.length > 1 ? 's' : ''}</>
          )}
        </span>
        <span className="ml-auto flex items-center gap-1.5">
          {/* The clock IS the progress signal; the spinner only asserts one.
              Tabular figures so the row does not twitch as digits change. */}
          {running > 0 && (
            <span className="font-mono tabular-nums text-muted-foreground">{elapsed}</span>
          )}
          {running > 0 && <Loader2 className="h-3 w-3 animate-spin text-primary" />}
          {/* Counts are a summary of a FINISHED turn. While it runs, a red tally
              of tool calls the model is already retrying is alarm without
              information, and it teaches the reader to ignore red. Both stay
              one click away, on expand. */}
          {running === 0 && <FinishedTally calls={calls} />}
        </span>
      </button>

      {/* What the sub-agents were actually asked, without making anyone expand
          anything. This is the one thing a waiting person wants and the only
          place it has ever been available. */}
      {briefs.length > 0 && !expanded && (
        <ul className="space-y-0.5 px-3 pb-2 pl-9 text-muted-foreground/80">
          {briefs.map((brief, i) => (
            <li key={`${brief}-${i}`} className="truncate">{brief}</li>
          ))}
        </ul>
      )}

      {expanded && (
        <div className="border-t px-1 py-1">
          {calls.map((call) => (
            <ToolCallDetail key={call.id} call={call} />
          ))}
        </div>
      )}
    </div>
  )
}

/** What a finished turn's calls came to. */
function FinishedTally({ calls }: { calls: ToolCallInfo[] }) {
  const count = (status: ToolCallInfo['status']) => calls.filter((c) => c.status === status).length
  const completed = count('completed')
  const errors = count('error')
  const notices = count('council-notice')
  return (
    <>
      {completed > 0 && <Tally n={completed} label="completed" icon={Check} tone="text-green-600" />}
      {errors > 0 && <Tally n={errors} label="failed" icon={X} tone="text-destructive" />}
      {/* Not failures, so never red: counted only so the tally adds up to the calls above. */}
      {notices > 0 && (
        <Tally
          n={notices}
          label={`${COUNCIL_NOTICE_LABEL}${notices > 1 ? 's' : ''}`}
          icon={Info}
          tone="text-muted-foreground/60"
          title={COUNCIL_NOTICE_EXPLAINED}
        />
      )}
    </>
  )
}

function Tally({ n, label, icon: Icon, tone, title }: {
  n: number
  label: string
  icon: LucideIcon
  tone: string
  title?: string
}) {
  return (
    <span aria-label={`${n} ${label}`} title={title} className={cn('flex items-center gap-0.5', tone)}>
      <Icon className="h-3 w-3" />
      {n}
    </span>
  )
}

/** A call's mark on its row: running, done, failed, or held back by Council (grey, not red). */
function CallStatusMark({ status }: { status: ToolCallInfo['status'] }) {
  switch (status) {
    case 'running':
      return <Loader2 className="h-3 w-3 animate-spin text-primary" />
    case 'completed':
      return <Check className="h-3 w-3 text-green-500" />
    case 'error':
      return <X aria-label="failed" className="h-3 w-3 text-destructive" />
    case 'council-notice':
      return (
        <span title={COUNCIL_NOTICE_EXPLAINED}>
          <Info aria-label={COUNCIL_NOTICE_LABEL} className="h-3 w-3 text-muted-foreground/50" />
        </span>
      )
  }
}

const RESULT_TONE: Record<ToolCallInfo['status'], string> = {
  running: 'bg-muted',
  completed: 'bg-muted',
  error: 'bg-destructive/10 text-destructive',
  'council-notice': 'bg-muted/50 text-muted-foreground',
}

function ToolCallDetail({ call }: { call: ToolCallInfo }) {
  const [expanded, setExpanded] = useState(false)
  const displayName = getToolDisplayName(call.tool)

  return (
    <div className="rounded">
      <button
        onClick={() => setExpanded(!expanded)}
        className="flex w-full items-center gap-1.5 px-2 py-1 text-left hover:bg-muted/30 transition-colors rounded"
      >
        <ChevronRight
          className={cn('h-2.5 w-2.5 shrink-0 text-muted-foreground/60 transition-transform', expanded && 'rotate-90')}
        />
        {createElement(getToolIcon(call.tool), {
          className: 'h-3 w-3 shrink-0 text-muted-foreground',
        })}
        <span className="font-mono text-muted-foreground truncate">{displayName}</span>
        <span className="ml-auto shrink-0">
          <CallStatusMark status={call.status} />
        </span>
      </button>

      {expanded && (
        <div className="ml-6 mr-2 mb-1 space-y-1">
          {Object.keys(call.input).length > 0 && (
            <pre className="overflow-x-auto rounded bg-muted p-1.5 font-mono text-[11px] leading-tight">
              {JSON.stringify(call.input, null, 2)}
            </pre>
          )}
          {call.result != null && (
            <pre
              className={cn(
                'overflow-x-auto rounded p-1.5 font-mono text-[11px] leading-tight max-h-32 overflow-y-auto',
                RESULT_TONE[call.status],
              )}
            >
              {call.result.length > 1500 ? call.result.slice(0, 1500) + '\n... (truncated)' : call.result}
            </pre>
          )}
        </div>
      )}
    </div>
  )
}


/**
 * Milliseconds since the current run of work began, ticking once a second.
 *
 * Starts when work starts and is released when it stops, so an idle row costs
 * no timer. It measures from when this client SAW work begin, which is what a
 * person watching the screen is actually asking about.
 */
function useElapsedWhile(active: boolean): string {
  const startedAt = useRef<number | null>(null)
  const [, tick] = useState(0)

  useEffect(() => {
    if (!active) {
      startedAt.current = null
      return
    }
    startedAt.current ??= Date.now()
    const id = setInterval(() => tick((n) => n + 1), 1000)
    return () => clearInterval(id)
  }, [active])

  return formatElapsed(startedAt.current === null ? 0 : Date.now() - startedAt.current)
}
