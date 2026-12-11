import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Layers } from 'lucide-react'
import { useAnalysisSources } from '@/features/analysis/api/use-analysis-sources'
import { languageLabel, sourceKindMeta } from '../lib/source-display'
import type { AnalysisSource } from '@/types/api'

function SourceRow({ source }: { source: AnalysisSource }) {
  const covered = source.covered_languages ?? []
  const kind = sourceKindMeta(source.kind)
  const KindIcon = kind.Icon
  return (
    <div className="flex flex-col gap-2 rounded-lg border p-3 sm:flex-row sm:items-center sm:justify-between">
      <div className="flex flex-col gap-1">
        <div className="flex items-center gap-2">
          <KindIcon className="h-4 w-4 text-muted-foreground" />
          <span className="text-sm font-medium">{source.name}</span>
          <Badge variant={kind.badgeVariant} className="text-[10px] uppercase">
            {source.kind}
          </Badge>
          {source.edition && (
            <span className="text-xs text-muted-foreground">{source.edition}</span>
          )}
        </div>
        {source.url && (
          <span className="font-mono text-xs text-muted-foreground">{source.url}</span>
        )}
        {covered.length > 0 && (
          <div className="flex flex-wrap gap-1">
            {covered.map((lang) => (
              <Badge key={lang} variant="outline" className="text-[10px]">
                {languageLabel(lang)}
              </Badge>
            ))}
          </div>
        )}
      </div>
      <div className="flex items-baseline gap-1 sm:flex-col sm:items-end">
        <span className="text-lg font-semibold tabular-nums">{source.finding_count}</span>
        <span className="text-xs text-muted-foreground">findings</span>
      </div>
    </div>
  )
}

/**
 * Analysis sources registered for the project (source-first, ADR-040), listed
 * generically from the `:AnalysisSource` graph nodes — a newly added analyzer
 * appears here on its own, with no UI change. Hidden when only the native engine
 * exists (optionality: the Quality page is then identical to before).
 */
export function SourcesOverview({ projectId }: { projectId: string | undefined }) {
  const { data } = useAnalysisSources(projectId)
  const sources = data?.sources ?? []

  // Optionality: no external source → no overview at all.
  if (!sources.some((s) => s.kind === 'external')) return null

  // Native first, then external — stable, source-driven order.
  const ordered = [...sources].sort((a, b) => {
    if (a.kind !== b.kind) return a.kind === 'native' ? -1 : 1
    return a.source_id.localeCompare(b.source_id)
  })

  return (
    <Card data-testid="sources-overview">
      <CardHeader className="pb-3">
        <CardTitle className="flex items-center gap-2 text-base">
          <Layers className="h-4 w-4 text-muted-foreground" />
          Analysis Sources
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-2">
        {ordered.map((source) => (
          <SourceRow key={source.source_id} source={source} />
        ))}
      </CardContent>
    </Card>
  )
}
