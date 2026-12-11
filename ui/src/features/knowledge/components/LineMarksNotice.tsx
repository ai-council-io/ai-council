import { CirclePause, GitBranch } from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { cn } from '@/lib/utils'
import type { KnowledgeDetail, KnowledgeItem } from '@/types/api'
import { HELD_MEANING, UNMEASURED_PLACEMENT, lineBadge } from '../lib/line-marks'

type Marked = Pick<KnowledgeDetail, 'line_unmeasured' | 'held_reason' | 'held_lines' | 'held_author_lines'>

/**
 * HK-D25 rule 8 above the body: a held entry, or one whose writer's branch was not measured. Read-only —
 * a person is told, never asked to act (HK-D25). A held entry is said as held; its unmeasured mark is
 * then part of why, and is not repeated.
 */
export function LineMarksNotice({ entry }: { entry: Marked }) {
  const held = (entry.held_reason ?? '').trim()
  if (held) {
    return (
      <HeldNotice
        reason={held}
        lines={(entry.held_lines ?? []).filter(Boolean)}
        authorLines={(entry.held_author_lines ?? []).filter(Boolean)}
      />
    )
  }
  const unmeasured = (entry.line_unmeasured ?? '').trim()
  if (unmeasured) return <UnmeasuredNotice reason={unmeasured} />
  return null
}

function HeldNotice({ reason, lines, authorLines }: { reason: string; lines: string[]; authorLines: string[] }) {
  return (
    <div
      data-testid="line-marks-notice"
      className="rounded-md border-l-2 border-l-amber-500 bg-amber-500/5 px-3 py-2 text-sm"
    >
      <p className="flex items-center gap-1.5 font-medium text-amber-700 dark:text-amber-300">
        <CirclePause className="h-4 w-4 shrink-0" />
        Held — not knowledge yet
      </p>
      <p className="mt-1 text-muted-foreground">{HELD_MEANING}</p>
      <p className="mt-1 text-muted-foreground">Why: {reason}</p>
      {lines.length > 0 && (
        <BranchList
          label="Offered branches — the agent that wrote it chooses one; no other branch can be named:"
          branches={lines}
        />
      )}
      {authorLines.length > 0 && (
        <BranchList
          label="Branches its writer's checkouts reported on — if it does not hold on the default branch, the knowledge review checks it on these and places it on the one where it holds:"
          branches={authorLines}
        />
      )}
    </div>
  )
}

function BranchList({ label, branches }: { label: string; branches: string[] }) {
  return (
    <div className="mt-2 text-muted-foreground">
      <p>{label}</p>
      <ul className="mt-1 flex flex-wrap gap-1">
        {branches.map((branch) => (
          <li key={branch} className="max-w-full truncate rounded bg-muted px-1.5 py-0.5 font-mono text-xs text-foreground">
            {branch}
          </li>
        ))}
      </ul>
    </div>
  )
}

function UnmeasuredNotice({ reason }: { reason: string }) {
  return (
    <div data-testid="line-marks-notice" className="rounded-md border-l-2 border-l-foreground/40 bg-muted/40 px-3 py-2 text-sm">
      <p className="flex items-center gap-1.5 font-medium">
        <GitBranch className="h-4 w-4 shrink-0" />
        Its writer&apos;s branch was not measured
      </p>
      <p className="mt-1 text-muted-foreground">
        {UNMEASURED_PLACEMENT} Why: {reason}.
      </p>
    </div>
  )
}

/** The listing's badge for the same two states (HK-D25 rule 8), scanned beside the title; nothing otherwise. */
export function LineMarkBadge({ entry }: { entry: Pick<KnowledgeItem, 'line_unmeasured' | 'held_reason'> }) {
  const line = lineBadge(entry)
  if (!line) return null
  const held = line.kind === 'held'
  return (
    <Badge
      variant="outline"
      className={cn(
        'gap-1',
        held
          ? 'border-amber-500/60 bg-amber-500/10 text-amber-700 dark:text-amber-300'
          : 'border-foreground/40 text-muted-foreground',
      )}
      title={held ? `Held, not knowledge yet: ${line.reason}` : `Its writer's branch was not measured: ${line.reason}`}
    >
      {held ? <CirclePause className="h-3 w-3" /> : <GitBranch className="h-3 w-3" />}
      {line.label}
    </Badge>
  )
}
