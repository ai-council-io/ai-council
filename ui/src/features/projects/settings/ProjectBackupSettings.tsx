import { ProjectExportSection } from '../components/ProjectExportSection'
import { ProjectImportSection } from '../components/ProjectImportSection'
import { useCanExportAllDrafts } from '../lib/use-can-manage-project'
import { useProjectSettingsContext } from './use-settings-context'
import { EnterpriseHint } from '@/features/editions/EnterpriseHint'

/**
 * Move this project's knowledge base between Council instances (T12.1).
 * Export writes a bundle; import merges one back idempotently, so the pair
 * belongs on one screen. The owner/admin gate is server-side — a denied
 * request surfaces as a toast.
 */
export default function ProjectBackupSettings() {
  const { project, canManage } = useProjectSettingsContext()
  const canExportAllDrafts = useCanExportAllDrafts(project)
  return (
    <>
      <ProjectExportSection
        projectId={project.id}
        canManage={canManage}
        canExportAllDrafts={canExportAllDrafts}
      />
      <ProjectImportSection projectId={project.id} canManage={canManage} />
      <EnterpriseHint place="project-backup" />
    </>
  )
}
