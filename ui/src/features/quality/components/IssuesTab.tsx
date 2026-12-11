import { useMemo } from 'react'
import { useParams, useSearchParams } from 'react-router'
import { useAnalysisSources } from '@/features/analysis/api/use-analysis-sources'
import { BranchPicker } from '@/features/branches/components/BranchPicker'
import { useSmells } from '../api/use-smells'
import { useFindings } from '../api/use-findings'
import { FilterChip } from './FilterChip'
import { NativeSmells } from './NativeSmells'
import { UnifiedProblemsList } from './UnifiedProblemsList'
import { CoverageNotice } from './CoverageNotice'
import { SEVERITY_PARAM } from '../lib/severity-filter'
import { NATIVE_SOURCE, REVIEW_SOURCE, toUnifiedProblems } from '../lib/unified-problems'

const NATIVE_KEY = NATIVE_SOURCE
/** The line the issues are read on, in the URL so a triage state is shareable. */
const BRANCH_PARAM = 'branch'

/**
 * Quality issues with a source dimension (source-first, ADR-040). When an
 * external source exists — or the branch in view carries review findings — native
 * AI Council smells, external findings and review findings are shown as ONE
 * unified, severity-ranked list with shared category chips; source is a per-row
 * badge, not a divider. A source filter narrows to one source. With neither, the
 * tab is byte-identical to before (optionality).
 *
 * ## Read on a branch (ADR-162)
 *
 * A review's findings live on the branch it judged, never on the base, so a page
 * that reads only the base cannot show one. The branch picker names the line; the
 * list is then the base PLUS that branch, and each branch row says so. What it
 * does NOT do: read smells by branch (the server's smells are the base's), or say
 * that a base row still holds on the branch — a base row means the branch was not
 * asked about it.
 */
export function IssuesTab() {
  const { id: projectId } = useParams<{ id: string }>()
  const [searchParams, setSearchParams] = useSearchParams()
  const sourceFilter = searchParams.get('source') ?? 'all'
  const branch = searchParams.get(BRANCH_PARAM) ?? ''

  const { data: sourcesData } = useAnalysisSources(projectId)
  const { data: smellsData } = useSmells(projectId)
  const { data: findingsData } = useFindings(projectId, branch)

  const externalSources = useMemo(
    () => (sourcesData?.sources ?? []).filter((s) => s.kind === 'external'),
    [sourcesData],
  )

  const sourceNameById = useMemo(() => {
    const map: Record<string, string> = {}
    for (const s of sourcesData?.sources ?? []) map[s.source_id] = s.name
    return map
  }, [sourcesData])

  // All problems unified across sources, severity-ranked (source-first, ADR-040).
  const allProblems = useMemo(
    () =>
      toUnifiedProblems(
        smellsData?.smells ?? [],
        findingsData?.findings ?? [],
        sourceNameById,
      ),
    [smellsData, findingsData, sourceNameById],
  )

  const visibleProblems = useMemo(
    () =>
      sourceFilter === 'all'
        ? allProblems
        : allProblems.filter((p) => p.source === sourceFilter),
    [allProblems, sourceFilter],
  )

  const findingCountBySource = findingsData?.by_source ?? {}
  const reviewCount = findingCountBySource[REVIEW_SOURCE] ?? 0

  const setBranch = (next: string) => {
    const params = new URLSearchParams(searchParams)
    if (next) params.set(BRANCH_PARAM, next)
    else params.delete(BRANCH_PARAM)
    // Another line has other findings: a source, category or severity chosen on
    // this one may not exist there, and an empty list must not look like a clean one.
    params.delete('source')
    params.delete('category')
    params.delete(SEVERITY_PARAM)
    setSearchParams(params)
  }

  const branchBar = (
    <BranchBar projectId={projectId} branch={branch} onChange={setBranch} />
  )

  // Optionality: no external source and no review findings in view → the native
  // view exactly as before. The picker stays: it is the way to a branch's findings.
  if (externalSources.length === 0 && reviewCount === 0) {
    return (
      <div className="space-y-4" data-testid="issues-tab">
        {branchBar}
        <NativeSmells projectId={projectId} />
      </div>
    )
  }

  const smellCount = smellsData?.smells?.length ?? 0

  const setSource = (key: string) => {
    const next = new URLSearchParams(searchParams)
    if (key === 'all') next.delete('source')
    else next.set('source', key)
    // Switching source can invalidate the active category chip and severity
    // selection (only an external source reports criticals); reset both.
    next.delete('category')
    next.delete(SEVERITY_PARAM)
    setSearchParams(next)
  }

  return (
    <div className="space-y-6" data-testid="issues-tab">
      {branchBar}
      {/* Source filter */}
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-xs font-medium text-muted-foreground">Source:</span>
        <FilterChip
          active={sourceFilter === 'all'}
          label="All"
          count={smellCount + (findingsData?.total ?? 0)}
          onClick={() => setSource('all')}
        />
        <FilterChip
          active={sourceFilter === NATIVE_KEY}
          label="AI Council"
          count={smellCount}
          onClick={() => setSource(NATIVE_KEY)}
        />
        {reviewCount > 0 && (
          <FilterChip
            active={sourceFilter === REVIEW_SOURCE}
            label="AI review"
            count={reviewCount}
            onClick={() => setSource(REVIEW_SOURCE)}
          />
        )}
        {externalSources.map((src) => (
          <FilterChip
            key={src.source_id}
            active={sourceFilter === src.source_id}
            label={src.name}
            count={findingCountBySource[src.source_id] ?? src.finding_count}
            onClick={() => setSource(src.source_id)}
          />
        ))}
      </div>

      {/* Honest coverage state for the external source(s) currently in view */}
      {externalSources
        .filter((src) => sourceFilter === 'all' || sourceFilter === src.source_id)
        .map((src) => (
          <CoverageNotice key={src.source_id} source={src} projectId={projectId} />
        ))}

      {/* One unified list across all sources, shared category chips */}
      <UnifiedProblemsList projectId={projectId} problems={visibleProblems} branch={branch} />
    </div>
  )
}

/**
 * The line the issues are read on, and — once a branch is named — what the list
 * then is. One sentence beside the control rather than a notice: it is what the
 * choice means, not a warning.
 */
function BranchBar({
  projectId,
  branch,
  onChange,
}: Readonly<{ projectId: string | undefined; branch: string; onChange: (b: string) => void }>) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
      <p className="min-w-0 text-xs text-muted-foreground">
        {branch ? (
          <>
            The base, and the review findings on{' '}
            <code className="break-all font-mono text-foreground">{branch}</code>. Only rows
            marked with the branch were read on it.
          </>
        ) : (
          'The base. Choose a branch to add the findings of its review.'
        )}
      </p>
      <BranchPicker
        projectId={projectId}
        value={branch}
        onChange={onChange}
        purpose="Show issues as seen from"
      />
    </div>
  )
}
