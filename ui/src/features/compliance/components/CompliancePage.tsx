import { useState } from 'react'
import { useParams } from 'react-router'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Badge } from '@/components/ui/badge'
import { Shield } from 'lucide-react'
import { ArchitectureTab } from './ArchitectureTab'
import { DriftTab } from './DriftTab'
import { useArchitecture } from '../api/use-architecture'
import { useDrift } from '../api/use-drift'

export function CompliancePage() {
  const { id: projectId } = useParams<{ id: string }>()
  const [activeTab, setActiveTab] = useState('architecture')

  const { data: archData } = useArchitecture(projectId)
  const { data: driftData } = useDrift(projectId)

  const violationCount = archData?.violations?.length ?? 0
  const compliancePercent = driftData?.stats?.compliance_percentage

  return (
    <div className="space-y-6 p-6">
      <div className="flex items-center gap-2">
        <Shield className="h-5 w-5" />
        <h1 className="text-2xl font-bold">Compliance</h1>
      </div>

      <Tabs value={activeTab} onValueChange={setActiveTab}>
        <TabsList>
          <TabsTrigger value="architecture" className="gap-1.5" data-testid="tab-architecture">
            Architecture
            {violationCount > 0 && (
              <Badge variant="destructive" className="h-5 min-w-5 px-1 text-[10px]">
                {violationCount}
              </Badge>
            )}
          </TabsTrigger>
          <TabsTrigger value="drift" className="gap-1.5" data-testid="tab-drift">
            Drift
            {compliancePercent != null && (
              <Badge variant="outline" className="h-5 px-1 text-[10px]">
                {compliancePercent.toFixed(0)}%
              </Badge>
            )}
          </TabsTrigger>
        </TabsList>

        <TabsContent value="architecture" data-testid="tab-content-architecture">
          <ArchitectureTab />
        </TabsContent>

        <TabsContent value="drift" data-testid="tab-content-drift">
          <DriftTab />
        </TabsContent>
      </Tabs>
    </div>
  )
}
