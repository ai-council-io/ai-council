import { ProjectFriendsSection } from '../components/ProjectFriendsSection'
import { ProjectQualitySettingsSection } from '../components/ProjectQualitySettingsSection'
import { ProjectRepositoriesSection } from '../components/ProjectRepositoriesSection'
import { ProjectSmellExclusionsSection } from '../components/ProjectSmellExclusionsSection'
import { useProjectSettingsContext } from './use-settings-context'
import { EnterpriseHint } from '@/features/editions/EnterpriseHint'

/**
 * Route elements for the sections that moved off the project detail page.
 * Each one only adapts the outlet context to the props the existing section
 * already takes, plus the `canManage` flag that decides whether its mutating
 * controls render.
 */

export function RepositoriesSettingsRoute() {
  const { project, canManage } = useProjectSettingsContext()
  return (
    <>
      <ProjectRepositoriesSection project={project} canManage={canManage} />
      <EnterpriseHint place="project-sources" />
    </>
  )
}

export function FriendsSettingsRoute() {
  const { project, canManage } = useProjectSettingsContext()
  return <ProjectFriendsSection projectId={project.id} canManage={canManage} />
}

export function SmellExclusionsSettingsRoute() {
  const { project, canManage } = useProjectSettingsContext()
  return <ProjectSmellExclusionsSection project={project} canManage={canManage} />
}

export function QualitySettingsRoute() {
  const { project, canManage } = useProjectSettingsContext()
  return <ProjectQualitySettingsSection project={project} canManage={canManage} />
}
