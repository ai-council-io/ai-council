import { Info } from 'lucide-react'
import { useProject } from '@/features/projects/api/use-project'
import { languageLabel } from '../lib/source-display'
import type { AnalysisSource } from '@/types/api'

interface CoverageNoticeProps {
  source: AnalysisSource
  projectId: string | undefined
}

/**
 * Honest language-coverage state (source-first, ADR-040 §6.1). When the project
 * has languages this source does not analyze (e.g. C/C++ on SonarQube Community),
 * say so explicitly instead of letting an empty result read as "clean". Generic:
 * compares `project.languages` against the source's detected `covered_languages`,
 * with no vendor-specific logic. Renders nothing when coverage is unknown
 * (`covered_languages` empty) or the project is fully covered.
 */
export function CoverageNotice({ source, projectId }: CoverageNoticeProps) {
  const { data: project } = useProject(projectId)

  const covered = source.covered_languages ?? []
  if (covered.length === 0) return null // coverage not detected → make no claim

  const uncovered = (project?.languages ?? []).filter((l) => !covered.includes(l))
  if (uncovered.length === 0) return null

  const edition = source.edition ? ` (${source.edition})` : ''
  return (
    <div className="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/5 p-3 text-sm">
      <Info className="mt-0.5 h-4 w-4 shrink-0 text-amber-600 dark:text-amber-400" />
      <span>
        <span className="font-medium">{source.name}</span>
        {edition} does not analyze {uncovered.map(languageLabel).join(', ')}. Those files
        are not covered by this source.
      </span>
    </div>
  )
}
