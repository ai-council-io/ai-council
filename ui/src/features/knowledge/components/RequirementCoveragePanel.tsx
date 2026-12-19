import { useId, useState } from 'react'
import { Link } from 'react-router'
import { ChevronRight, ListChecks } from 'lucide-react'
import { Card } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { ShowMoreRows } from '@/components/common/ShowMoreRows'
import { useIncrementalReveal } from '@/lib/use-incremental-reveal'
import type { ReviewClaim } from '@/types/api'
import {
  useRequirementCoverage,
  type RequirementCoverageReport,
  type RequirementCoverageRow,
  type RequirementEntryRef,
} from '../api/use-requirement-coverage'
import { useReviewClaims } from '../api/use-review-claims'
import { entryHref } from '../lib/entry-link'
import { ReviewMarkBadges, ReviewMarksUnread } from './ReviewMarks'

type Claims = Record<string, ReviewClaim>

/** Every entry the panel names by title — requirement rows, items without a status, the holders of a
 * number held twice — whose review marks it asks in one request (KR-47). The items under a requirement
 * are named only in a count's tooltip and are not asked. */
function namedEntries(report: RequirementCoverageReport | undefined): string[] {
  if (!report) return []
  return [
    ...report.requirements.map((row) => row.fqn),
    ...report.items_without_status.map((item) => item.fqn),
    ...report.duplicates.flatMap((dup) => dup.entries.map((entry) => entry.fqn)),
  ]
}

/**
 * Which requirements no test covers, and where the tracing «test → requirement» breaks
 * (KC-2.13, R-KR-45).
 *
 * What it does not do: decide a break. graph-service sends the five lists and this panel shows
 * them — an empty one says "none", so "nothing broke" and "never computed" do not read alike, and an
 * untested list graph-service could not decide (`untested_unknown`: files a mark can live in that
 * were never read) shows "—" with that cause beside it. It reads the analysed default line only; a
 * test added on a branch shows after that line is analysed.
 *
 * Collapsed by default, like the page's other panels: the entry list is the page's subject, and
 * the header row carries the count and the verdict, so the click buys something the reader can
 * foresee. Silent on a project without a spec — unless tests name numbers nothing holds.
 */

const BREAKS = [
  {
    key: 'duplicates',
    label: 'Numbers held twice',
    means: 'One number, several entries — keep one, renumber or withdraw the others.',
  },
  {
    key: 'unknown_references',
    label: 'Tests naming no requirement',
    means: 'A test names a number no requirement carries — fix the mark or write the requirement.',
  },
  {
    key: 'untested',
    label: 'Requirements without a test',
    means: 'The status asks for a test and none names the number.',
  },
  {
    key: 'unnamed',
    label: 'Requirements no item closes',
    means: 'No tracker item names the number on its «Requirements:» line.',
  },
  {
    key: 'no_open_item',
    label: 'Requirements nobody will close',
    means: 'Not built whole, and only done or withdrawn items name it — open an item or correct the status.',
  },
] as const

type BreakKey = (typeof BREAKS)[number]['key']

const STATUS_LABEL: Record<string, string> = {
  implemented: 'implemented',
  'partially-implemented': 'partial',
  'not-implemented': 'not built',
  withdrawn: 'withdrawn',
  unstated: 'no status',
}

const ATTENTION_RAIL = 'border-amber-500'
const FINE_RAIL = 'border-emerald-500/70'
const NEUTRAL_RAIL = 'border-foreground/40'
const ATTENTION_TEXT = 'text-amber-700 dark:text-amber-400'
const FINE_TEXT = 'text-emerald-700 dark:text-emerald-400'

function breakCount(report: RequirementCoverageReport, key: BreakKey): number {
  return report[key].length
}

function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`
}

function BreakRow({ report, kind, claims }: { report: RequirementCoverageReport; kind: (typeof BREAKS)[number]; claims: Claims }) {
  const count = breakCount(report, kind.key)
  if (kind.key === 'untested' && report.untested_unknown) {
    return (
      <li data-testid={`break-${kind.key}`} className={`border-l-2 py-1 pl-3 ${NEUTRAL_RAIL}`}>
        <div className="flex flex-wrap items-baseline gap-x-2">
          <span className="text-sm font-medium">{kind.label}</span>
          <span className="text-xs text-muted-foreground" title="Not measurable">
            —
          </span>
        </div>
        <p className="text-xs text-muted-foreground">Not measurable: {report.untested_unknown}.</p>
      </li>
    )
  }
  return (
    <li
      data-testid={`break-${kind.key}`}
      className={`border-l-2 py-1 pl-3 ${count > 0 ? ATTENTION_RAIL : FINE_RAIL}`}
    >
      <div className="flex flex-wrap items-baseline gap-x-2">
        <span className="text-sm font-medium">{kind.label}</span>
        <span className={`text-xs tabular-nums ${count > 0 ? ATTENTION_TEXT : 'text-muted-foreground'}`}>
          {count > 0 ? count : 'none'}
        </span>
      </div>
      {count > 0 && (
        <>
          <p className="text-xs text-muted-foreground">{kind.means}</p>
          <BreakDetail report={report} kind={kind.key} claims={claims} />
        </>
      )}
    </li>
  )
}

/** The entries holding one number, each by title with what review marked on it (KR-47). */
function DuplicateHolders({ entries, claims }: { entries: RequirementEntryRef[]; claims: Claims }) {
  return (
    <span className="text-muted-foreground">
      {' — '}
      {entries.map((entry, i) => (
        <span key={entry.fqn}>
          {i > 0 && '; '}
          {entry.title} <ReviewMarkBadges claim={claims[entry.fqn]} />
        </span>
      ))}
    </span>
  )
}

function BreakDetail({ report, kind, claims }: { report: RequirementCoverageReport; kind: BreakKey; claims: Claims }) {
  if (kind === 'unknown_references') {
    return (
      <ul className="mt-1 space-y-0.5 text-xs">
        {report.unknown_references.map((ref) => (
          <li key={`${ref.id}-${ref.path}-${ref.line}`} className="min-w-0 break-words">
            <span className="font-medium tabular-nums">{ref.id}</span>
            <span className="text-muted-foreground">
              {' '}
              in {ref.path} · {ref.test}, line {ref.line}
            </span>
          </li>
        ))}
      </ul>
    )
  }
  if (kind === 'duplicates') {
    return (
      <ul className="mt-1 space-y-0.5 text-xs">
        {report.duplicates.map((dup) => (
          <li key={dup.id} className="min-w-0 break-words">
            <span className="font-medium tabular-nums">{dup.id}</span>
            <DuplicateHolders entries={dup.entries} claims={claims} />
          </li>
        ))}
      </ul>
    )
  }
  return (
    <p className="mt-1 flex flex-wrap gap-x-2 gap-y-0.5 text-xs">
      {report[kind].map((id) => (
        <span key={id} className="font-medium tabular-nums">
          {id}
        </span>
      ))}
    </p>
  )
}

function rowRail(row: RequirementCoverageRow, broken: Set<string>): string {
  if (broken.has(row.id)) return ATTENTION_RAIL
  if (row.status === 'not-implemented' || row.status === 'withdrawn') return NEUTRAL_RAIL
  return FINE_RAIL
}

/** What the tests count says on hover: the first test naming the number, or why none is known. */
function testsTitleOf(row: RequirementCoverageRow, unmeasured: boolean, testsUnknown: string): string {
  const first = row.tests[0]
  if (first) return `${first.path} · ${first.test}, line ${first.line}`
  return unmeasured ? `Not measurable: ${testsUnknown}` : 'No test names this number'
}

function RequirementRow({
  row,
  claim,
  projectId,
  broken,
  untested,
  unnamed,
  noOpenItem,
  testsUnknown,
}: {
  row: RequirementCoverageRow
  claim: ReviewClaim | undefined
  projectId: string
  broken: Set<string>
  /** graph-service's lists: a missing test or item is a break only where it said so. A requirement
   *  not built yet owes no test, and its "0 tests" is a fact rather than an alarm. */
  untested: Set<string>
  unnamed: Set<string>
  noOpenItem: Set<string>
  /** Why "no test found" is not known yet, or "": a test found is a fact either way. */
  testsUnknown: string
}) {
  const testOwed = untested.has(row.id)
  const itemOwed = unnamed.has(row.id) || noOpenItem.has(row.id)
  const openItems = row.items.filter((item) => item.status === 'open').length
  const testsUnmeasured = row.tests.length === 0 && testsUnknown !== ''
  const testsTitle = testsTitleOf(row, testsUnmeasured, testsUnknown)
  return (
    <li
      data-testid={`requirement-${row.id}`}
      className={`flex flex-wrap items-baseline gap-x-3 gap-y-0.5 border-l-2 py-1 pl-3 ${rowRail(row, broken)}`}
    >
      <Link
        to={entryHref(projectId, row.fqn)}
        className="min-w-0 flex-1 basis-56 truncate text-sm hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        title={row.title}
      >
        {row.title}
      </Link>
      <ReviewMarkBadges claim={claim} />
      <span className="text-xs text-muted-foreground">{STATUS_LABEL[row.status] ?? row.status}</span>
      <span
        data-break={testOwed || undefined}
        className={`text-xs tabular-nums ${testOwed ? ATTENTION_TEXT : 'text-muted-foreground'}`}
        title={testsTitle}
      >
        {testsUnmeasured ? '— tests' : plural(row.tests.length, 'test')}
      </span>
      <span
        data-break={itemOwed || undefined}
        className={`text-xs tabular-nums ${itemOwed ? ATTENTION_TEXT : 'text-muted-foreground'}`}
        title={
          row.items.map((item) => `${item.title} — ${item.status || 'no status'}`).join('\n') ||
          'No tracker item closes this number'
        }
      >
        {plural(row.items.length, 'item')}
        {row.items.length > 0 && `, ${openItems} open`}
      </span>
    </li>
  )
}

/** Items naming a requirement that carry no status, each by title with what review marked on it. */
function ItemsWithoutStatus({ items, projectId, claims }: { items: RequirementEntryRef[]; projectId: string; claims: Claims }) {
  return (
    <div data-testid="items-without-status" className={`border-l-2 pl-3 text-xs ${NEUTRAL_RAIL}`}>
      <p className="text-muted-foreground">
        Items without a status — neither open nor closed, so a requirement only they name is not
        judged. Give each a status tag:
      </p>
      <ul className="mt-0.5 space-y-0.5">
        {items.map((item) => (
          <li key={item.fqn} className="min-w-0 break-words">
            <Link
              to={entryHref(projectId, item.fqn)}
              className="hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              {item.title}
            </Link>{' '}
            <ReviewMarkBadges claim={claims[item.fqn]} />
          </li>
        ))}
      </ul>
    </div>
  )
}

function RequirementsSummary({ report, open }: { report: RequirementCoverageReport; open: boolean }) {
  const breaks = BREAKS.reduce((sum, kind) => sum + breakCount(report, kind.key), 0)
  const testsUnknown = report.untested_unknown
  return (
    <>
      <ChevronRight className={`h-4 w-4 shrink-0 text-muted-foreground transition-transform ${open ? 'rotate-90' : ''}`} />
      <ListChecks className="h-4 w-4 shrink-0 text-muted-foreground" />
      <span>Requirements</span>
      <span className="text-xs text-muted-foreground tabular-nums">
        {report.requirements.length}
        <span className="sr-only"> requirements,</span>
      </span>
      {/* "traced" requires a reading of the tests. */}
      {(breaks > 0 || !testsUnknown) && (
        <span className={`text-xs ${breaks > 0 ? ATTENTION_TEXT : FINE_TEXT}`}>
          {breaks > 0 ? plural(breaks, 'break') : 'traced'}
        </span>
      )}
      {testsUnknown && (
        <span className="text-xs text-muted-foreground" title={`Not measurable: ${testsUnknown}`}>
          tests not read
        </span>
      )}
    </>
  )
}

/** The requirements panel. Coverage knows nothing of review, so the marks of the entries it names come
 * from one read of their addresses on the page's line (`branch`, KR-47), only while it is open. */
export function RequirementCoveragePanel({ projectId, branch = '' }: { projectId: string; branch?: string }) {
  const [open, setOpen] = useState(false)
  const reportId = useId()
  const { data, isLoading } = useRequirementCoverage(projectId)
  const marks = useReviewClaims(projectId, namedEntries(data), { branch, enabled: open })
  const total = data?.requirements.length ?? 0
  const reveal = useIncrementalReveal(total, projectId)

  if (isLoading || !data) return null
  // A project without a spec has nothing to trace — unless its tests name numbers nobody holds.
  if (total === 0 && data.unknown_references.length === 0) return null

  const testsUnknown = data.untested_unknown
  const untested = new Set(data.untested)
  const unnamed = new Set(data.unnamed)
  const noOpenItem = new Set(data.no_open_item)
  const broken = new Set<string>([
    ...untested,
    ...unnamed,
    ...noOpenItem,
    ...data.duplicates.map((dup) => dup.id),
  ])

  return (
    <>
      <Button
        data-testid="knowledge-requirements-toggle"
        type="button"
        size="sm"
        variant={open ? 'secondary' : 'outline'}
        aria-expanded={open}
        aria-controls={open ? reportId : undefined}
        onClick={() => setOpen((prev) => !prev)}
        className="h-auto min-h-8 max-w-full flex-wrap gap-1.5 whitespace-normal text-xs"
      >
        <RequirementsSummary report={data} open={open} />
      </Button>

      {open && (
        <Card id={reportId} data-testid="knowledge-requirements-report"
          className="max-h-[clamp(6rem,17dvh,14rem)] min-w-0 basis-full space-y-4 overflow-y-auto overscroll-contain p-3">
          <ReviewMarksUnread unread={marks.unread} />
          <ul className="space-y-1">
            {BREAKS.map((kind) => (
              <BreakRow key={kind.key} report={data} kind={kind} claims={marks.claims} />
            ))}
          </ul>

          {data.tested_but_not_implemented.length > 0 && (
            <p data-testid="status-lags" className={`border-l-2 pl-3 text-xs text-muted-foreground ${NEUTRAL_RAIL}`}>
              Marked not built, yet a test names them — the status probably lags the code:{' '}
              <span className="font-medium text-foreground tabular-nums">
                {data.tested_but_not_implemented.join(', ')}
              </span>
            </p>
          )}

          {data.items_without_status.length > 0 && (
            <ItemsWithoutStatus items={data.items_without_status} projectId={projectId} claims={marks.claims} />
          )}

          {data.unreadable_files.length > 0 && (
            <p data-testid="unreadable-files" className={`border-l-2 pl-3 text-xs ${ATTENTION_RAIL}`}>
              <span className={ATTENTION_TEXT}>Marks that could not be read</span>
              <span className="text-muted-foreground"> — counted as unknown, not as none: </span>
              {data.unreadable_files.join(', ')}
            </p>
          )}

          {total > 0 && (
            <div>
              <p className="mb-1 text-xs text-muted-foreground">
                {plural(total, 'requirement')}, read with {plural(data.items_read, 'tracker item')} and the
                marks of the analysed default line.
              </p>
              <ul className="space-y-0.5">
                {data.requirements.slice(0, reveal.limit).map((row) => (
                  <RequirementRow
                    key={row.fqn}
                    row={row}
                    claim={marks.claims[row.fqn]}
                    projectId={projectId}
                    broken={broken}
                    untested={untested}
                    unnamed={unnamed}
                    noOpenItem={noOpenItem}
                    testsUnknown={testsUnknown}
                  />
                ))}
              </ul>
              <ShowMoreRows
                shown={Math.min(total, reveal.limit)}
                total={total}
                hidden={reveal.hidden}
                onShowMore={reveal.showMore}
              />
            </div>
          )}
        </Card>
      )}
    </>
  )
}
