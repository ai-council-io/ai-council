import { Link, useLocation } from 'react-router'
import { Flag } from 'lucide-react'
import { cn } from '@/lib/utils'
import { displayTitle, tabOf } from '../lib/board'
import { defectHref } from '../lib/defect-link'
import type { DefectRow } from '../lib/defect-register'
import { statusPhrase } from '../lib/status-word'
import type { FixCommit } from '../lib/fix-commits'
import { FixCommitMark } from './FixCommitsLine'
import { DefectWhen } from './DefectWhen'
import { defectSeverityAccent, severityWord } from '../lib/severity-look'

/**
 * One defect in the list: its title opens the defect's panel beside the list (DF-8.2) — the text, the history
 * of its status, and the form that changes it. The row carries no button of its own: the change is made in the
 * panel, where the defect is read first. The title
 * is shown without the "Defect:" every row would repeat; the whole title is its tooltip. A commit that says it
 * fixes the defect is marked in the meta line (DF-7.5).
 */
interface DefectCardProps {
  projectId: string
  row: DefectRow
  today: Date
  /** The commits that say they fix this defect, when any do. */
  fixes?: readonly FixCommit[]
  /** Open in the panel now. */
  selected: boolean
}

export function DefectCard({ projectId, row, today, fixes, selected }: Readonly<DefectCardProps>) {
  const { search } = useLocation()
  const href = defectHref(projectId, row.id, search)
  return (
    <li
      className={cn('flex min-w-0 items-start gap-3 border-b px-4 py-3 last:border-b-0', selected && 'bg-muted/60')}
      data-testid="defect-card"
    >
      <span
        className={cn('mt-1.5 h-2.5 w-2.5 shrink-0 rounded-full', defectSeverityAccent(row.severity).dot)}
        title={severityWord(row.severity)}
      />
      <div className="min-w-0 flex-1">
        <Link
          to={href}
          data-list-entry={row.id}
          replace
          title={row.title}
          aria-current={selected ? 'true' : undefined}
          className="line-clamp-2 text-sm leading-snug font-medium wrap-anywhere hover:underline"
        >
          {displayTitle(row.title, row.component)}
        </Link>
        <DefectMeta row={row} today={today} fixes={fixes} />
      </div>
    </li>
  )
}

function DefectMeta({ row, today, fixes }: Readonly<{ row: DefectRow; today: Date; fixes?: readonly FixCommit[] }>) {
  return (
    <div className="mt-1 flex min-w-0 flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-muted-foreground">
      <span className="font-mono">{row.id}</span>
      <span className={defectSeverityAccent(row.severity).text}>{severityWord(row.severity)}</span>
      {tabOf(row) === 'closed' && <span className="font-medium text-foreground/80">{statusPhrase(row.status)}</span>}
      <span className="min-w-0 truncate">{row.component}</span>
      <DefectWhen row={row} today={today} />
      {row.triage && (
        <span className="flex items-center gap-1 text-amber-700 dark:text-amber-400">
          <Flag className="h-3 w-3 shrink-0" />
          needs triage
        </span>
      )}
      {fixes && <FixCommitMark commits={fixes} />}
    </div>
  )
}
