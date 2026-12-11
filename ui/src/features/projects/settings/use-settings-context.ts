import { useOutletContext } from 'react-router'
import type { Project } from '@/types/api'

export interface ProjectSettingsContext {
  /** The project the layout already loaded — sections must not re-fetch it. */
  project: Project
  /**
   * May the caller change this project? Mirrors the gateway's owner-or-admin
   * gate; sections use it to decide what to render, never as enforcement.
   */
  canManage: boolean
}

/**
 * The settings context the layout provides. Reading it here instead of
 * calling `useProject` again keeps section switches free of loading flashes
 * and gives every section the same answer about the caller's rights.
 */
export function useProjectSettingsContext(): ProjectSettingsContext {
  return useOutletContext<ProjectSettingsContext>()
}
