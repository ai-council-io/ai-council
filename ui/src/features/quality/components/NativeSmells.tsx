import { useMemo } from 'react'
import { useSearchParams } from 'react-router'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { EmptyState } from '@/components/common/EmptyState'
import { useSmells } from '../api/use-smells'
import { FilterChip } from './FilterChip'
import { SmellsList } from './SmellsList'
import { SeveritySummary } from './SeveritySummary'
import { ShowMoreRows } from '@/components/common/ShowMoreRows'
import { SEVERITY_PARAM, severityFacets, useSeverityFilter } from '../lib/severity-filter'
import { useIncrementalReveal } from '@/lib/use-incremental-reveal'
import { severityRank, smellLabel } from '../lib/source-display'
import { AlertTriangle } from 'lucide-react'
import type { ArchSmellItem } from '@/types/api'
import { NoMatchingFilters } from '@/components/common/NoMatchingFilters'

interface NativeSmellsProps {
  projectId: string | undefined
  /** When set, renders a column header (used in side-by-side compare mode). */
  heading?: string
}

interface SmellGroup {
  type: string
  label: string
  /** The rows rendered for this group — sliced by the reveal budget. */
  items: ArchSmellItem[]
  /** Rows the group holds before slicing, so the card badge stays truthful. */
  total: number
  worstSeverity: number
}

/**
 * Smell types worst-first. WHICH groups exist comes from `base`, their CONTENTS
 * from `scope` (what the severity filter leaves) — same base/scope split as the
 * severity tiles, so the chip row holds still while severities are toggled.
 */
function groupByType(base: ArchSmellItem[], scope: ArchSmellItem[] = base): SmellGroup[] {
  const map = new Map<string, ArchSmellItem[]>()
  for (const s of base) map.set(s.type, [])
  for (const s of scope) map.get(s.type)?.push(s)
  return [...map.entries()]
    .map(([type, items]) => ({
      type,
      label: smellLabel(type),
      items,
      total: items.length,
      worstSeverity: Math.min(
        ...base.filter((s) => s.type === type).map((s) => severityRank(s.severity)),
      ),
    }))
    .sort((a, b) => a.worstSeverity - b.worstSeverity)
}

/** Take at most `limit` smells in group order, dropping groups past the budget. */
function takeRows(groups: SmellGroup[], limit: number): SmellGroup[] {
  const taken: SmellGroup[] = []
  let budget = limit
  for (const group of groups) {
    if (budget <= 0) break
    taken.push(budget >= group.items.length ? group : { ...group, items: group.items.slice(0, budget) })
    budget -= group.items.length
  }
  return taken
}

/**
 * The native AI Council issues view: `:ArchSmell` grouped by smell type, with a
 * severity summary and a per-type filter. Extracted from IssuesTab so it can be
 * shown standalone (no external source) or as one side-by-side column.
 *
 * Type and severity cross-filter, exactly as category and severity do in the
 * unified list — same tiles, same URL param, so a project without an external
 * source triages the same way as one with.
 */
export function NativeSmells({ projectId, heading }: Readonly<NativeSmellsProps>) {
  const [searchParams, setSearchParams] = useSearchParams()
  const filterType = searchParams.get('type')
  const severity = useSeverityFilter()

  const { data, isLoading } = useSmells(projectId)
  const smells = useMemo(() => data?.smells ?? [], [data])

  const inType = useMemo(
    () => (filterType ? smells.filter((s) => s.type === filterType) : smells),
    [smells, filterType],
  )
  const inSeverity = useMemo(() => smells.filter(severity.matches), [smells, severity.matches])

  // Severity tiles count within the selected type; type chips count within the
  // selected severities. Both keep the full facet set of `smells`, so neither row
  // rearranges itself while the other is being used.
  const sevFacets = useMemo(() => severityFacets(smells, inType), [smells, inType])
  const typeChips = useMemo(() => groupByType(smells, inSeverity), [smells, inSeverity])

  const visibleGroups = useMemo(
    () => typeChips.filter((g) => g.items.length > 0 && (!filterType || g.type === filterType)),
    [typeChips, filterType],
  )
  const shownCount = useMemo(
    () => visibleGroups.reduce((n, g) => n + g.items.length, 0),
    [visibleGroups],
  )
  const reveal = useIncrementalReveal(
    shownCount,
    `${filterType ?? ''}|${severity.selected.join(',')}|${smells.length}`,
  )
  // Slice ACROSS groups so the cap is a real row budget, not a per-card one.
  const revealedGroups = useMemo(() => takeRows(visibleGroups, reveal.limit), [visibleGroups, reveal.limit])

  const setType = (type: string | null) => {
    const next = new URLSearchParams(searchParams)
    if (type) next.set('type', type)
    else next.delete('type')
    setSearchParams(next)
  }

  const clearFilters = () => {
    const next = new URLSearchParams(searchParams)
    next.delete('type')
    next.delete(SEVERITY_PARAM)
    setSearchParams(next)
  }

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-64">
        <LoadingSpinner />
      </div>
    )
  }

  if (smells.length === 0) {
    return (
      <div className="space-y-4" data-testid="native-smells">
        <EmptyState
          icon={<AlertTriangle className="h-10 w-10" />}
          title="No quality issues"
          description="Run an analysis to detect architectural and code smells."
          projectId={projectId}
          compact
        />
      </div>
    )
  }

  return (
    <div className="space-y-4" data-testid="native-smells">
      {heading && (
        <div className="flex items-center gap-2">
          <h3 className="text-sm font-semibold">{heading}</h3>
          <Badge variant="outline" className="text-xs">
            {smells.length}
          </Badge>
        </div>
      )}

      {/* Severity tiles — the distribution readout doubles as the filter */}
      <SeveritySummary
        total={inType.length}
        facets={sevFacets}
        selected={severity.selected}
        onToggle={severity.toggle}
        onClear={severity.clear}
      />

      {/* Type filter chips */}
      {typeChips.length > 1 && (
        <div className="flex flex-wrap gap-2">
          <FilterChip
            active={!filterType}
            label="All"
            count={inSeverity.length}
            onClick={() => setType(null)}
          />
          {typeChips.map((g) => (
            <FilterChip
              key={g.type}
              active={filterType === g.type}
              label={g.label}
              count={g.items.length}
              onClick={() => setType(g.type)}
            />
          ))}
        </div>
      )}

      {visibleGroups.length === 0 ? (
        <NoMatchingFilters what="issues" onClear={clearFilters} />
      ) : (
        <>
          {revealedGroups.map((group) => (
            <Card key={group.type}>
              <CardHeader className="pb-3">
                <div className="flex items-center justify-between">
                  <CardTitle className="text-base capitalize">{group.label}</CardTitle>
                  <Badge variant="outline" className="text-xs">
                    {group.total}
                  </Badge>
                </div>
              </CardHeader>
              <CardContent>
                <SmellsList smells={group.items} projectId={projectId!} />
              </CardContent>
            </Card>
          ))}
          <ShowMoreRows
            shown={Math.min(reveal.limit, shownCount)}
            total={shownCount}
            hidden={reveal.hidden}
            onShowMore={reveal.showMore}
          />
        </>
      )}
    </div>
  )
}
