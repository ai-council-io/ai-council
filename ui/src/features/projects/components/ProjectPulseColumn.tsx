import type { Project } from '@/types/api'
import { ProjectDefectsCard } from '@/features/defects/components/ProjectDefectsCard'
import { ProjectActivityCard } from './ProjectActivityCard'
import { ProjectCompositionCard } from './ProjectCompositionCard'
import { ProjectKnowledgeCard } from './ProjectKnowledgeCard'

/** The project page's right column: what it is made of, what it knows, its open defects, what moved lately. */
export function ProjectPulseColumn({ project }: Readonly<{ project: Project }>) {
  return (
    <div className="min-w-0 space-y-4">
      <ProjectCompositionCard project={project} />
      <ProjectKnowledgeCard projectId={project.id} />
      <ProjectDefectsCard projectId={project.id} />
      <ProjectActivityCard projectId={project.id} />
    </div>
  )
}
