import { useState } from 'react'
import { useParams } from 'react-router'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Badge } from '@/components/ui/badge'
import { AlertTriangle } from 'lucide-react'
import { IssuesTab } from './IssuesTab'
import { MetricsTab } from './MetricsTab'
import { QualityFreshnessBanner } from './QualityFreshnessBanner'
import { SourcesOverview } from './SourcesOverview'
import { useSmells } from '../api/use-smells'
import { useQualityScores } from '../api/use-quality-scores'

export default function QualityPage() {
  const { id: projectId } = useParams<{ id: string }>()
  const [activeTab, setActiveTab] = useState('issues')

  // Fetch counts for tab badges (React Query caches, so tabs reuse same data)
  const { data: smellsData } = useSmells(projectId)
  const { data: metricsData } = useQualityScores(projectId)

  const issueCount = smellsData?.smells?.length ?? 0
  const failCount = metricsData?.fitness_summary?.fail ?? 0

  return (
    <div className="space-y-6 p-6">
      <div className="flex items-center gap-2">
        <AlertTriangle className="h-5 w-5" />
        <h1 className="text-2xl font-bold">Quality</h1>
      </div>

      {/* Two-speed analysis (ADR-027): Quality is fed by the nightly batch
          pipeline, so surface "data as of X" + a manual refresh. */}
      <QualityFreshnessBanner projectId={projectId} />

      {/* Analysis engines registered for this project (source-first, ADR-040) —
          generic from :AnalysisSource nodes; hidden when only native exists. */}
      <SourcesOverview projectId={projectId} />

      <Tabs value={activeTab} onValueChange={setActiveTab}>
        <TabsList>
          <TabsTrigger value="issues" className="gap-1.5" data-testid="tab-issues">
            Issues
            {issueCount > 0 && (
              <Badge variant="destructive" className="h-5 min-w-5 px-1 text-[10px]">
                {issueCount}
              </Badge>
            )}
          </TabsTrigger>
          <TabsTrigger value="metrics" className="gap-1.5" data-testid="tab-metrics">
            Metrics
            {failCount > 0 && (
              <Badge variant="destructive" className="h-5 min-w-5 px-1 text-[10px]">
                {failCount} fail
              </Badge>
            )}
          </TabsTrigger>
        </TabsList>

        <TabsContent value="issues" data-testid="tab-content-issues">
          <IssuesTab />
        </TabsContent>

        <TabsContent value="metrics" data-testid="tab-content-metrics">
          <MetricsTab />
        </TabsContent>
      </Tabs>
    </div>
  )
}
