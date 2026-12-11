import { Link } from 'react-router'
import { BookOpen, ChevronRight, ScrollText } from 'lucide-react'

import { useKnowledgeSummary } from '@/features/knowledge/api/use-knowledge'
import { useConventions } from '@/features/conventions/api/use-conventions'

// Knowledge entry types, in the order they read as a story: what was decided,
// what changed, what was drawn, what was noted.
const TYPE_ORDER: { key: string; label: string }[] = [
  { key: 'decision', label: 'decisions' },
  { key: 'changelog', label: 'changelogs' },
  { key: 'diagram', label: 'diagrams' },
  { key: 'note', label: 'notes' },
]

/**
 * What the project knows about itself — knowledge entries and conventions.
 *
 * The knowledge half asks for counts, not entries (ADR-203): the server counts the base and its
 * types over the whole listing, so the card no longer downloads the base (3.36 MB on keycloak,
 * 2026-10-12) to print two numbers.
 */
export function ProjectKnowledgeCard({ projectId }: { projectId: string }) {
  const { data: knowledge } = useKnowledgeSummary(projectId)
  const { data: conventions } = useConventions(projectId)

  const total = knowledge?.base_total ?? knowledge?.total ?? 0
  const byType = knowledge?.by_type ?? {}
  const conventionCount = conventions?.total ?? 0

  return (
    <div className="rounded-lg border bg-card p-4" data-testid="knowledge-card">
      <p className="mb-3 flex items-center gap-2 text-xs font-medium uppercase tracking-wider text-muted-foreground">
        <BookOpen className="h-3.5 w-3.5" />
        Knowledge
      </p>

      {total === 0 ? (
        <p className="text-sm text-muted-foreground">
          Nothing recorded yet. Agents write here as they work on the project.
        </p>
      ) : (
        <>
          <Link
            to={`/projects/${projectId}/knowledge`}
            className="group flex items-baseline gap-2"
          >
            <span className="text-3xl font-bold tabular-nums tracking-tight">{total}</span>
            <span className="text-sm text-muted-foreground group-hover:text-foreground">
              entries
            </span>
            <ChevronRight className="ml-auto h-4 w-4 self-center text-muted-foreground/40 transition-colors group-hover:text-foreground/60" />
          </Link>
          <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1">
            {TYPE_ORDER.filter(({ key }) => (byType[key] ?? 0) > 0).map(({ key, label }) => (
              <span key={key} className="text-xs text-muted-foreground">
                <span className="font-medium tabular-nums text-foreground">
                  {byType[key]}
                </span>{' '}
                {label}
              </span>
            ))}
          </div>
        </>
      )}

      <Link
        to={`/projects/${projectId}/conventions`}
        className="mt-3 flex items-center gap-2 border-t pt-2.5 text-sm text-muted-foreground transition-colors hover:text-foreground"
      >
        <ScrollText className="h-3.5 w-3.5" />
        <span className="font-medium tabular-nums text-foreground">{conventionCount}</span>
        conventions
        <ChevronRight className="ml-auto h-3.5 w-3.5 text-muted-foreground/40" />
      </Link>
    </div>
  )
}
