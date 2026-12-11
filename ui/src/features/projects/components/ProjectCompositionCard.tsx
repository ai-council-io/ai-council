import { Link } from 'react-router'
import { Boxes, ChevronRight, GitBranch } from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { describeRepositories } from '@/lib/project-summary'
import type { Project } from '@/types/api'

/**
 * What the project is made of — its repositories, read-only.
 *
 * Data rides along on `GET /projects/{id}`, so this costs no extra request.
 * Managing repositories lives in settings; the overview only answers "what am
 * I looking at".
 */
export function ProjectCompositionCard({ project }: { project: Project }) {
  const repositories = project.repositories ?? []
  const summary = describeRepositories(project.repositories)

  return (
    <div className="rounded-lg border bg-card p-4" data-testid="composition-card">
      <div className="mb-3 flex items-center justify-between gap-2">
        <p className="flex items-center gap-2 text-xs font-medium uppercase tracking-wider text-muted-foreground">
          <Boxes className="h-3.5 w-3.5" />
          Composition
        </p>
        <Link
          to={`/projects/${project.id}/settings/repositories`}
          className="flex items-center gap-0.5 text-xs text-primary hover:underline"
        >
          Manage
          <ChevronRight className="h-3 w-3" />
        </Link>
      </div>

      {repositories.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          {summary ?? 'No repositories connected.'}
        </p>
      ) : (
        <>
          <ul className="space-y-2">
            {repositories.map((repo) => (
              <li key={repo.id} className="flex items-center justify-between gap-2">
                <span className="min-w-0 truncate text-sm font-medium" title={repo.name}>
                  {repo.name}
                </span>
                <span className="flex shrink-0 items-center gap-2">
                  {repo.default_branch && (
                    <span className="flex items-center gap-1 font-mono text-[11px] text-muted-foreground">
                      <GitBranch className="h-3 w-3" />
                      {repo.default_branch}
                    </span>
                  )}
                  <Badge variant="outline" className="text-[10px]">
                    {repo.provider || 'local'}
                  </Badge>
                </span>
              </li>
            ))}
          </ul>
          {summary && (
            <p className="mt-3 border-t pt-2 text-xs text-muted-foreground">{summary}</p>
          )}
        </>
      )}
    </div>
  )
}
