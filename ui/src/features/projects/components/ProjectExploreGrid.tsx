import { Link } from 'react-router'
import { AlertTriangle, ChevronRight, FolderCode, Layers, MessageSquare, Shield } from 'lucide-react'

import { useProjectOverviewMetrics } from '../api/use-overview-metrics'

/**
 * Drill-down from the overview into each analysis surface. The sidebar has
 * the same destinations, but only here do they carry what is actually inside
 * them — how many entities, how many issues — which is what makes the choice
 * for the reader.
 */
export function ProjectExploreGrid({ projectId }: { projectId: string }) {
  const { packageCount, classCount, issuesCount } = useProjectOverviewMetrics(projectId)

  const basePath = `/projects/${projectId}`

  const codeDesc =
    packageCount > 0 || classCount > 0
      ? `${packageCount} packages, ${classCount} classes`
      : 'Browse code structure'

  const navItems = [
    {
      to: `${basePath}/code`,
      icon: <FolderCode className="h-5 w-5" />,
      title: 'Code',
      description: codeDesc,
    },
    {
      to: `${basePath}/quality`,
      icon: <AlertTriangle className="h-5 w-5" />,
      title: 'Quality',
      description: `${issuesCount} issues`,
    },
    {
      to: `${basePath}/compliance`,
      icon: <Shield className="h-5 w-5" />,
      title: 'Compliance',
      description: 'Rules & violations',
    },
    {
      to: `${basePath}/chat`,
      icon: <MessageSquare className="h-5 w-5" />,
      title: 'AI Chat',
      description: 'Ask about the codebase',
    },
  ]

  return (
    <div data-testid="explore-grid">
      <p className="mb-3 flex items-center gap-2 text-xs font-medium uppercase tracking-wider text-muted-foreground">
        <Layers className="h-3.5 w-3.5" />
        Explore
      </p>
      <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">
        {navItems.map((item) => (
          <Link
            key={item.to}
            to={item.to}
            className="group flex items-center gap-3 rounded-lg border bg-card p-4 transition-colors hover:border-primary/40 hover:bg-accent/50"
          >
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-muted text-muted-foreground transition-colors group-hover:text-foreground">
              {item.icon}
            </div>
            <div className="min-w-0 flex-1">
              <p className="text-sm font-medium">{item.title}</p>
              <p className="truncate text-xs text-muted-foreground">{item.description}</p>
            </div>
            <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground/40 transition-colors group-hover:text-foreground/60" />
          </Link>
        ))}
      </div>
    </div>
  )
}
