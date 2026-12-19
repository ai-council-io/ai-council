import { useMemo } from 'react'
import { Link, useLocation, useNavigate } from 'react-router'
import { ArrowLeft, BookOpen, Flag, Loader2, X } from 'lucide-react'
import { Markdown } from '@/components/common/Markdown'
import { Button } from '@/components/ui/button'
import { extractApiError } from '@/lib/api-errors'
import { cn } from '@/lib/utils'
import { useKnowledgeDetail } from '@/features/knowledge/api/use-knowledge'
import { entryHref } from '@/features/knowledge/lib/entry-link'
import { displayTitle, tabOf } from '../lib/board'
import { splitDefectBody } from '../lib/defect-body'
import { defectsHref, findDefect, type FoundDefect } from '../lib/defect-link'
import type { DefectRow } from '../lib/defect-register'
import type { FixCommit } from '../lib/fix-commits'
import { defectSeverityAccent, severityWord } from '../lib/severity-look'
import { statusPhrase } from '../lib/status-word'
import { DefectHistory } from './DefectHistory'
import { DefectStatusForm } from './DefectStatusForm'
import { FixCommitMark } from './FixCommitsLine'
import { DefectWhen } from './DefectWhen'

interface PanelProps {
  projectId: string
  branch: string
  /** Every row of the line — the address is looked up here, not in the filtered list. */
  rows: readonly DefectRow[]
  id: string
  fixes: ReadonlyMap<string, FixCommit[]>
}

/**
 * One defect beside the list (DF-8.2): what it is, how its status went, and the next change, in one place.
 * From `lg` it stands to the right of the list and keeps its place while the list scrolls; below `lg` the page
 * shows it alone, with the named way back to the list. Closing writes the list's own address, the view kept —
 * not a step back in history, so a defect opened from a link returns to the list too.
 */
export function DefectPanel({ projectId, branch, rows, id, fixes }: Readonly<PanelProps>) {
  const location = useLocation()
  const navigate = useNavigate()
  const close = () => navigate(defectsHref(projectId, location.search), { replace: true })
  const found = findDefect(rows, id)
  return (
    <section
      aria-label={`Defect ${id}`}
      data-testid="defect-panel"
      className="h-full min-w-0 overflow-y-auto rounded-lg border bg-card"
    >
      <BackToDefects onBack={close} />
      {found.state === 'found' ? (
        <DefectDetail projectId={projectId} branch={branch} row={found.row} fixes={fixes.get(found.row.id)} onClose={close} />
      ) : (
        <div>
          <Button variant="ghost" size="icon" className="ml-auto hidden lg:flex"
            aria-label="Close the defect" onClick={close}><X className="h-4 w-4" /></Button>
          <NotOnThisLine projectId={projectId} id={id} found={found} />
        </div>
      )}
    </section>
  )
}

/** The phone's way back to the list; from `lg` the list stands beside the panel and this row is not drawn. */
function BackToDefects({ onBack }: Readonly<{ onBack: () => void }>) {
  return (
    <div className="border-b px-3 py-2 lg:hidden">
      <button
        type="button"
        onClick={onBack}
        aria-label="Back to defects"
        data-list-back
        className="-ml-1 flex items-center gap-1 rounded-md px-1.5 py-1 text-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <ArrowLeft aria-hidden="true" className="h-4 w-4" />
        Defects
      </button>
    </div>
  )
}

interface DetailProps {
  projectId: string
  branch: string
  row: DefectRow
  fixes?: readonly FixCommit[]
  onClose: () => void
}

function DefectDetail({ projectId, branch, row, fixes, onClose }: Readonly<DetailProps>) {
  const detail = useKnowledgeDetail(projectId, row.fqn)
  const body = useMemo(() => splitDefectBody(detail.data?.content ?? ''), [detail.data?.content])
  return (
    <>
      <PanelHeader projectId={projectId} row={row} fixes={fixes} onClose={onClose} />
      <div className="space-y-6 px-5 py-4">
        <BodyText query={detail} text={body.text} />
        <DefectHistory
          recorded={row.createdAt ? row.createdAt.slice(0, 10) : null}
          steps={body.history}
          next={<DefectStatusForm key={`${row.fqn}|${row.statusLabel}`} projectId={projectId} branch={branch} row={row} />}
        />
      </div>
    </>
  )
}

function PanelHeader({ projectId, row, fixes, onClose }: Readonly<Omit<DetailProps, 'branch'>>) {
  return (
    <header className="flex items-start gap-3 border-b px-5 py-4">
      <span className={cn('mt-2 h-2.5 w-2.5 shrink-0 rounded-full', defectSeverityAccent(row.severity).dot)} />
      <div className="min-w-0 flex-1">
        <HeaderMeta row={row} />
        <h2 className="mt-1 text-base leading-snug font-semibold wrap-anywhere" title={row.title}>
          {displayTitle(row.title, row.component)}
        </h2>
        <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
          <Link to={entryHref(projectId, row.fqn)} className="inline-flex items-center gap-1 text-muted-foreground hover:text-foreground hover:underline">
            <BookOpen className="h-3.5 w-3.5 shrink-0" aria-hidden />
            Open in Knowledge
          </Link>
          {fixes && <FixCommitMark commits={fixes} />}
        </div>
      </div>
      <Button variant="ghost" size="icon" className="hidden h-8 w-8 shrink-0 lg:inline-flex" aria-label="Close the defect" onClick={onClose}>
        <X className="h-4 w-4" />
      </Button>
    </header>
  )
}

function HeaderMeta({ row }: Readonly<{ row: DefectRow }>) {
  return (
    <p data-testid="defect-panel-meta" className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-muted-foreground">
      <span className="font-mono">{row.id}</span>
      <span className={defectSeverityAccent(row.severity).text}>{severityWord(row.severity)}</span>
      <span className={cn('font-medium', tabOf(row) === 'none' ? 'text-amber-700 dark:text-amber-400' : 'text-foreground/80')}>
        {statusPhrase(row.statusLabel)}
      </span>
      <span className="min-w-0 truncate">{row.component}</span>
      <DefectWhen row={row} today={new Date()} />
      {row.triage && (
        <span className="flex items-center gap-1 text-amber-700 dark:text-amber-400">
          <Flag className="h-3 w-3 shrink-0" />
          needs triage
        </span>
      )}
    </p>
  )
}

function BodyText({ query, text }: Readonly<{ query: ReturnType<typeof useKnowledgeDetail>; text: string }>) {
  if (query.isLoading) {
    return (
      <p className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin motion-reduce:animate-none" /> Reading the defect…
      </p>
    )
  }
  if (query.isError) {
    return (
      <p role="alert" className="text-sm text-destructive wrap-anywhere">
        {extractApiError(query.error, 'The entry could not be read.')} Its text and history are not shown.
      </p>
    )
  }
  if (!text) return <p className="text-sm text-muted-foreground">The entry has no text beyond its title.</p>
  return <Markdown content={text} className={BODY_PROSE} />
}

/** The template's sections (Symptom, Observed, Cause) read as quiet labels under the defect's own title. */
const BODY_PROSE = cn(
  'min-w-0 wrap-anywhere [&_p]:leading-relaxed',
  'prose-headings:mt-5 prose-headings:mb-1.5 prose-headings:text-sm prose-headings:font-semibold [&>:first-child]:mt-0',
  'prose-h2:text-muted-foreground',
)

function NotOnThisLine({ projectId, id, found }: Readonly<{ projectId: string; id: string; found: Exclude<FoundDefect, { state: 'found' }> }>) {
  if (found.state === 'missing') {
    return (
      <p className="px-5 py-8 text-sm text-muted-foreground">
        No defect <span className="font-mono">{id}</span> is recorded on this line. It may live on another branch — pick
        it at the top of the page — or the address may be mistyped.
      </p>
    )
  }
  return (
    <div className="space-y-2 px-5 py-6 text-sm">
      <p className="text-muted-foreground">
        {found.rows.length} defects have ids starting with <span className="font-mono">{id}</span>. Open the one you mean:
      </p>
      <ul className="space-y-1">
        {found.rows.map((r) => (
          <li key={r.fqn}>
            <Link to={entryHref(projectId, r.fqn)} className="wrap-anywhere hover:underline">
              {r.title}
            </Link>
          </li>
        ))}
      </ul>
    </div>
  )
}
