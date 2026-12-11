import { Activity, AlertTriangle, Code2, FolderKanban } from 'lucide-react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { useDashboardOverview } from '../api/use-dashboard-overview'


interface StatsRowProps {
  /** Optional eager projects count. The dashboard already has it from
   *  ``useProjects``, so we render that immediately while the overview
   *  query is still in flight. */
  totalProjects?: number
}


// Compact integer formatter. K for thousands, M for millions — the LOC
// tile would otherwise read "1234567" which is unparseable at a glance.
function formatCompact(n: number): string {
  if (n < 1_000) return String(n)
  if (n < 1_000_000) return `${(n / 1_000).toFixed(n < 10_000 ? 1 : 0)}K`
  return `${(n / 1_000_000).toFixed(n < 10_000_000 ? 1 : 0)}M`
}


export function StatsRow({ totalProjects }: StatsRowProps) {
  const { data, isLoading, isError } = useDashboardOverview()

  // While loading or on error, fall back to em-dash so a transient
  // gateway hiccup doesn't make the tile read "0" misleadingly.
  // Total Projects has an eager fallback from the parent's
  // ``useProjects`` so it shows immediately on page load.
  const placeholder = isError ? '—' : isLoading ? '…' : '—'

  const projectsValue =
    data?.total_projects ?? totalProjects ?? (isLoading ? '…' : 0)
  const locValue = data ? formatCompact(data.total_loc) : placeholder
  const analysesValue = data ? data.active_analyses : placeholder
  const smellsValue = data ? data.major_smells : placeholder

  return (
    <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
      <StatCard
        label="Total Projects"
        value={projectsValue}
        icon={FolderKanban}
      />
      <StatCard label="Total LOC" value={locValue} icon={Code2} />
      <StatCard
        label="Active Analyses"
        value={analysesValue}
        icon={Activity}
      />
      <StatCard
        label="Major Smells"
        value={smellsValue}
        icon={AlertTriangle}
        tone={data && data.major_smells > 0 ? 'warn' : 'default'}
      />
    </div>
  )
}


function StatCard({
  label,
  value,
  icon: Icon,
  tone = 'default',
}: {
  label: string
  value: string | number
  icon: typeof FolderKanban
  tone?: 'default' | 'warn'
}) {
  return (
    <Card>
      <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
        <CardTitle className="text-sm font-medium">{label}</CardTitle>
        <Icon
          className={
            tone === 'warn' && value !== 0 && value !== '0'
              ? 'h-4 w-4 text-destructive/70'
              : 'h-4 w-4 text-muted-foreground'
          }
        />
      </CardHeader>
      <CardContent>
        <div
          className={
            tone === 'warn' && value !== 0 && value !== '0'
              ? 'text-2xl font-bold text-destructive'
              : 'text-2xl font-bold'
          }
        >
          {value}
        </div>
      </CardContent>
    </Card>
  )
}
