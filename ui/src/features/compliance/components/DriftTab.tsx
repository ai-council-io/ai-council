import { useState } from 'react'
import { useParams } from 'react-router'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { EmptyState } from '@/components/common/EmptyState'
import { useDrift } from '../api/use-drift'
import type { DriftViolation, AllowedDependency } from '@/types/api'
import { ShieldAlert, ShieldCheck, ChevronDown, ChevronRight, ArrowRight } from 'lucide-react'
import { cn } from '@/lib/utils'

function complianceColor(percent: number): string {
  if (percent >= 90) return 'text-green-600 dark:text-green-400'
  if (percent >= 70) return 'text-yellow-600 dark:text-yellow-400'
  return 'text-red-600 dark:text-red-400'
}

function complianceBg(percent: number): string {
  if (percent >= 90) return 'bg-green-100 dark:bg-green-900/30'
  if (percent >= 70) return 'bg-yellow-100 dark:bg-yellow-900/30'
  return 'bg-red-100 dark:bg-red-900/30'
}

function SummaryBar({ compliance, totalGroups, totalViolations }: {
  compliance: number
  totalGroups: number
  totalViolations: number
}) {
  return (
    <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
      <Card>
        <CardContent className="pt-4 pb-4">
          <div className="flex items-center gap-3">
            <div className={cn('rounded-lg p-2', complianceBg(compliance))}>
              {compliance >= 90
                ? <ShieldCheck className={cn('h-5 w-5', complianceColor(compliance))} />
                : <ShieldAlert className={cn('h-5 w-5', complianceColor(compliance))} />
              }
            </div>
            <div>
              <p className="text-sm text-muted-foreground">Compliance</p>
              <p className={cn('text-2xl font-bold', complianceColor(compliance))}>
                {compliance.toFixed(1)}%
              </p>
            </div>
          </div>
        </CardContent>
      </Card>
      <Card>
        <CardContent className="pt-4 pb-4">
          <div>
            <p className="text-sm text-muted-foreground">Groups</p>
            <p className="text-2xl font-bold">{totalGroups}</p>
          </div>
        </CardContent>
      </Card>
      <Card>
        <CardContent className="pt-4 pb-4">
          <div>
            <p className="text-sm text-muted-foreground">Violations</p>
            <p className={cn(
              'text-2xl font-bold',
              totalViolations > 0 ? 'text-red-600 dark:text-red-400' : 'text-green-600 dark:text-green-400',
            )}>
              {totalViolations}
            </p>
          </div>
        </CardContent>
      </Card>
    </div>
  )
}

function ViolationRow({ violation }: { violation: DriftViolation }) {
  const [expanded, setExpanded] = useState(false)
  const hasEvidence = violation.evidence.length > 0

  return (
    <div className="border-b last:border-b-0">
      <button
        type="button"
        className="flex w-full items-center gap-3 px-4 py-3 text-left hover:bg-muted/50 transition-colors"
        onClick={() => hasEvidence && setExpanded(!expanded)}
      >
        {hasEvidence ? (
          expanded
            ? <ChevronDown className="h-4 w-4 shrink-0 text-muted-foreground" />
            : <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground" />
        ) : (
          <span className="w-4 shrink-0" />
        )}
        <div className="flex flex-1 items-center gap-2 min-w-0">
          <Badge variant="outline" className="shrink-0 text-xs">
            {violation.source_group}
            {violation.source_layer != null && ` (L${violation.source_layer})`}
          </Badge>
        </div>
        <ArrowRight className="h-4 w-4 shrink-0 text-red-500" />
        <div className="flex flex-1 items-center gap-2 min-w-0">
          <Badge variant="outline" className="shrink-0 text-xs">
            {violation.target_group}
            {violation.target_layer != null && ` (L${violation.target_layer})`}
          </Badge>
        </div>
      </button>
      {expanded && hasEvidence && (
        <div className="px-4 pb-3 pl-11 space-y-1">
          <p className="text-xs font-medium text-muted-foreground mb-1">Evidence:</p>
          <ul className="text-xs text-muted-foreground space-y-0.5">
            {violation.evidence.map((e, i) => (
              <li key={i} className="pl-2 border-l-2 border-red-300 dark:border-red-700">
                {e}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}

function AllowedDependencies({ allowed }: { allowed: AllowedDependency[] }) {
  const [expanded, setExpanded] = useState(false)

  if (allowed.length === 0) return null

  return (
    <Card>
      <CardHeader className="pb-3">
        <button
          type="button"
          className="flex items-center gap-2 text-left"
          onClick={() => setExpanded(!expanded)}
        >
          {expanded
            ? <ChevronDown className="h-4 w-4 text-muted-foreground" />
            : <ChevronRight className="h-4 w-4 text-muted-foreground" />
          }
          <CardTitle className="text-base">Allowed Dependencies</CardTitle>
          <Badge variant="secondary" className="ml-auto">{allowed.length}</Badge>
        </button>
      </CardHeader>
      {expanded && (
        <CardContent className="pt-0">
          <div className="space-y-2">
            {allowed.map((dep, i) => (
              <div key={i} className="flex items-center gap-3">
                <Badge variant="outline" className="text-xs">{dep.source_group}</Badge>
                <ArrowRight className="h-4 w-4 shrink-0 text-green-500" />
                <Badge variant="outline" className="text-xs">{dep.target_group}</Badge>
              </div>
            ))}
          </div>
        </CardContent>
      )}
    </Card>
  )
}

export function DriftTab() {
  const { id: projectId } = useParams<{ id: string }>()
  const drift = useDrift(projectId)

  if (drift.isLoading) {
    return (
      <div className="flex items-center justify-center h-48">
        <LoadingSpinner />
      </div>
    )
  }

  if (drift.error) {
    return (
      <div className="rounded-md border border-destructive p-4">
        <p className="text-destructive text-sm">Failed to load drift data</p>
      </div>
    )
  }

  if (!drift.data) {
    return (
      <EmptyState
        icon={<ShieldAlert className="h-8 w-8" />}
        title="No drift data"
        description="Run an analysis to detect architecture drift."
        projectId={projectId}
        compact
      />
    )
  }

  return (
    <div className="space-y-4">
      <SummaryBar
        compliance={drift.data.stats.compliance_percentage}
        totalGroups={drift.data.stats.total_groups}
        totalViolations={drift.data.stats.total_violations}
      />

      <Card>
        <CardHeader className="pb-3">
          <div className="flex items-center justify-between">
            <CardTitle className="text-base">Violations</CardTitle>
            {drift.data.stats.total_violations > 0 && (
              <Badge variant="destructive">
                {drift.data.stats.total_violations} violation{drift.data.stats.total_violations !== 1 ? 's' : ''}
              </Badge>
            )}
          </div>
        </CardHeader>
        <CardContent className="p-0">
          {drift.data.violations.length > 0 ? (
            <div className="divide-y-0">
              {drift.data.violations.map((v, i) => (
                <ViolationRow key={`${v.source_group}-${v.target_group}-${i}`} violation={v} />
              ))}
            </div>
          ) : (
            <div className="flex items-center justify-center gap-2 py-8 text-green-600 dark:text-green-400">
              <ShieldCheck className="h-5 w-5" />
              <span className="text-sm font-medium">No violations detected</span>
            </div>
          )}
        </CardContent>
      </Card>

      <AllowedDependencies allowed={drift.data.allowed} />
    </div>
  )
}
