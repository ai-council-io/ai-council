import { useMemo } from 'react'
import { Link, useSearchParams } from 'react-router'
import { AnalysisDatingLine } from '@/components/common/AnalysisDatingLine'
import { Badge } from '@/components/ui/badge'
import { Markdown } from '@/components/common/Markdown'
import { Code2, Cpu, FileQuestion, FileSearch, GitBranch, Plug, type LucideIcon } from 'lucide-react'
import { FilterChip } from './FilterChip'
import { SeveritySummary } from './SeveritySummary'
import { ShowMoreRows } from '@/components/common/ShowMoreRows'
import { severityBadgeClass } from '../lib/source-display'
import { SEVERITY_PARAM, severityFacets, useSeverityFilter } from '../lib/severity-filter'
import { useIncrementalReveal } from '@/lib/use-incremental-reveal'
import { NoMatchingFilters } from '@/components/common/NoMatchingFilters'
import { categoryFacets, type SourceKind, type UnifiedProblem } from '../lib/unified-problems'

/** Who reported a row, drawn the way the rest of the app draws it — the review
 *  icon is the Review page's own. */
const SOURCE_LOOK: Record<SourceKind, { Icon: LucideIcon; title: string }> = {
  native: { Icon: Cpu, title: 'Native (AI Council)' },
  external: { Icon: Plug, title: 'External source' },
  review: { Icon: FileSearch, title: 'A reviewer’s judgement of a change (AI review)' },
}

function ProblemLocation({
  problem,
  projectId,
}: Readonly<{
  problem: UnifiedProblem
  projectId: string | undefined
}>) {
  if (problem.filePath) {
    const params = new URLSearchParams({ file_path: problem.filePath })
    if (problem.line) params.set('line', String(problem.line))
    return (
      <Link
        to={`/projects/${projectId}/code?${params.toString()}`}
        className="inline-flex w-fit max-w-full items-center gap-1.5 break-all rounded font-mono text-xs text-primary transition-colors hover:underline"
        title="Open in Code browser"
      >
        <Code2 className="h-3 w-3 shrink-0" />
        {problem.filePath}
        {problem.line ? `:${problem.line}` : ''}
      </Link>
    )
  }
  if (problem.affected.length > 0) {
    return (
      <div className="flex flex-col gap-0.5">
        {problem.affected.map((e) => (
          <Link
            key={e.fqn}
            to={`/projects/${projectId}/code?fqn=${encodeURIComponent(e.fqn)}`}
            className="inline-flex w-fit max-w-full items-center gap-1.5 break-all rounded font-mono text-xs text-primary transition-colors hover:underline"
            title="Open in Code browser"
          >
            <Code2 className="h-3 w-3 shrink-0" />
            {e.name}
          </Link>
        ))}
      </div>
    )
  }
  // Neither a path nor an entity. Measured through the API the feed actually
  // calls, 2026-09-02 — and the first measurement of this was WRONG in a way
  // worth keeping, because it is the trap this project names most often:
  //
  //   counted Finding/ArchSmell NODES lacking file_path   ->  958 "blank rows"
  //   asked the ENDPOINTS the feed reads                  ->  292, all smells
  //
  // The node count answered "how many rows COULD be blank", not "how many the
  // feed renders blank". The 665 external findings with no file_path never reach
  // this component at all, and every one of ai_council's 80 placeless smells
  // carries an affected entity, so it falls back and renders a link. The real
  // population is 292 native smells on one project (god_component and kin) with
  // neither a path nor an entity.
  //
  // A blank slot does not read as "no location". It reads as "no problem with
  // this row", which is the one thing it does not mean, and it collapses three
  // different situations into identical pixels: a problem legitimately about the
  // whole project, one that HAD a place and lost it, and one whose producer never
  // recorded a location.
  //
  // **The label names the RECORD, not a reason, and that is deliberate.** Today's
  // data cannot separate those three: a smell with no path and no entity looks
  // the same whether it is project-wide or simply unlocated. Writing "Applies to
  // the whole project" would be inventing the half we cannot see — the same
  // manufacture this project forbids for a rate over an empty denominator. When a
  // producer starts carrying that distinction (a review finding knows whether it
  // LOST its places), this is the branch that grows a second case; until then one
  // honest sentence beats two plausible ones.
  //
  // Not a Link, and not the link styling greyed out: there is nothing to open, so
  // a clickable-looking element would be a dead end on a dense list. Sans rather
  // than mono for the same reason the located rows ARE mono — mono says "this is
  // a path", and this is not one.
  return (
    <span
      className="inline-flex w-fit items-center gap-1.5 text-xs text-muted-foreground"
      title="This problem was reported without a file or an affected entity, so there is nowhere to open."
    >
      <FileQuestion className="h-3 w-3 shrink-0" />
      No location recorded
    </span>
  )
}

/**
 * One problem. A review finding is headed by the reviewer's own name for it, with
 * the judgement under it in two lines — the name is what a person scans a list by,
 * and a paragraph as the headline makes every row read alike. Other rows keep
 * their message as the text: their engines give no separate name.
 *
 * A row read on the chosen branch says so; a base row says nothing, and that
 * absence means only that the branch was not asked about it.
 */
function ProblemMessage({ problem }: Readonly<{ problem: UnifiedProblem }>) {
  if (!problem.title) {
    return problem.message ? <p className="text-sm">{problem.message}</p> : null
  }
  return (
    <>
      <p className="text-sm font-medium leading-snug">{problem.title}</p>
      {problem.message && (
        <Markdown
          content={problem.message}
          disableMermaid
          className="line-clamp-2 text-muted-foreground prose-p:my-0"
        />
      )}
    </>
  )
}

function ProblemRow({
  problem,
  projectId,
  branch,
}: Readonly<{
  problem: UnifiedProblem
  projectId: string | undefined
  branch: string
}>) {
  const { Icon: SourceIcon, title: sourceTitle } = SOURCE_LOOK[problem.sourceKind]
  return (
    <div className="rounded-lg border p-3 space-y-1.5">
      <div className="flex flex-wrap items-center gap-2">
        <Badge className={severityBadgeClass(problem.severity)}>{problem.severity}</Badge>
        <span
          className="inline-flex items-center gap-1 text-xs text-muted-foreground"
          title={sourceTitle}
        >
          <SourceIcon className="h-3 w-3 shrink-0" />
          {problem.sourceLabel}
        </span>
        {problem.kind && (
          <span className="font-mono text-xs text-muted-foreground">{problem.kind}</span>
        )}
        {problem.origin === 'branch' && branch && (
          <span
            className="inline-flex min-w-0 max-w-[16rem] items-center gap-1 rounded border px-1.5 font-mono text-[11px] leading-5 text-muted-foreground"
            title={`Read on ${branch}`}
          >
            <GitBranch className="h-3 w-3 shrink-0" />
            <span className="truncate">{branch}</span>
          </span>
        )}
      </div>
      <ProblemMessage problem={problem} />
      {problem.scan?.current === false && (
        <AnalysisDatingLine source={problem.sourceLabel} dating={problem.scan} className="text-xs" />
      )}
      <ProblemLocation problem={problem} projectId={projectId} />
    </div>
  )
}

interface UnifiedProblemsListProps {
  projectId: string | undefined
  /** Problems already narrowed by the source filter (the source toggle). */
  problems: UnifiedProblem[]
  /** The branch the problems were read on; empty for the base (ADR-162). */
  branch?: string
}

/**
 * One unified, severity-ranked list of problems across all sources, with SHARED
 * category chips (source-first, ADR-040). Source is a per-row badge, not a
 * column — native smells and external findings live in the same list.
 *
 * Category and severity cross-filter: each facet counts what the OTHER filter
 * leaves, so the chips answer "how many code smells are critical?" rather than
 * offering counts the current view can't produce.
 */
export function UnifiedProblemsList({
  projectId,
  problems,
  branch = '',
}: Readonly<UnifiedProblemsListProps>) {
  const [searchParams, setSearchParams] = useSearchParams()
  const categoryFilter = searchParams.get('category')
  const severity = useSeverityFilter()

  const inCategory = useMemo(
    () => (categoryFilter ? problems.filter((p) => p.category === categoryFilter) : problems),
    [problems, categoryFilter],
  )
  const inSeverity = useMemo(
    () => problems.filter(severity.matches),
    [problems, severity.matches],
  )

  // Severity tiles count within the selected category; category chips count
  // within the selected severities. Both keep the full facet set of `problems`,
  // so neither row rearranges itself while the other is being used.
  const sevFacets = useMemo(() => severityFacets(problems, inCategory), [problems, inCategory])
  const catFacets = useMemo(() => categoryFacets(problems, inSeverity), [problems, inSeverity])

  const visible = useMemo(() => inCategory.filter(severity.matches), [inCategory, severity.matches])
  const reveal = useIncrementalReveal(
    visible.length,
    `${categoryFilter ?? ''}|${severity.selected.join(',')}|${problems.length}`,
  )

  const setCategory = (category: string | null) => {
    const next = new URLSearchParams(searchParams)
    if (category) next.set('category', category)
    else next.delete('category')
    setSearchParams(next)
  }

  const clearFilters = () => {
    const next = new URLSearchParams(searchParams)
    next.delete('category')
    next.delete(SEVERITY_PARAM)
    setSearchParams(next)
  }

  if (problems.length === 0) {
    return (
      <div className="py-8 text-center text-sm text-muted-foreground" data-testid="unified-problems">
        No issues reported by the selected source.
      </div>
    )
  }

  return (
    <div className="space-y-4" data-testid="unified-problems">
      {/* Severity tiles — the distribution readout doubles as the filter */}
      <SeveritySummary
        total={inCategory.length}
        facets={sevFacets}
        selected={severity.selected}
        onToggle={severity.toggle}
        onClear={severity.clear}
      />

      {/* Shared category chips — filter across all sources */}
      {catFacets.length > 1 && (
        <div className="flex flex-wrap gap-2">
          <FilterChip
            active={!categoryFilter}
            label="All"
            count={inSeverity.length}
            onClick={() => setCategory(null)}
          />
          {catFacets.map((f) => (
            <FilterChip
              key={f.category}
              active={categoryFilter === f.category}
              label={f.label}
              count={f.count}
              onClick={() => setCategory(f.category)}
            />
          ))}
        </div>
      )}

      {visible.length === 0 ? (
        <NoMatchingFilters what="issues" onClear={clearFilters} />
      ) : (
        <div className="space-y-2">
          {visible.slice(0, reveal.limit).map((p, i) => (
            <ProblemRow
              key={`${p.source}-${p.kind}-${p.filePath ?? ''}-${p.line ?? ''}-${i}`}
              problem={p}
              projectId={projectId}
              branch={branch}
            />
          ))}
          <ShowMoreRows
            shown={Math.min(reveal.limit, visible.length)}
            total={visible.length}
            hidden={reveal.hidden}
            onShowMore={reveal.showMore}
          />
        </div>
      )}
    </div>
  )
}
