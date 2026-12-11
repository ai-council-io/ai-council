import { apiClient } from '@/lib/api-client'
import type {
  KnowledgeAccessResponse,
  ActiveSessionSummary,
  McpConfigResponse,
  SessionTimelineResponse,
  SlowestToolsResponse,
  TenantLensResponse,
  WorkflowFunnelResponse,
} from '../types/telemetry'

export async function getActiveSessions(projectId?: string): Promise<{
  sessions: ActiveSessionSummary[]
  pagination: { total: number; page: number; page_size: number }
}> {
  const params: Record<string, string> = {}
  if (projectId) params.project_id = projectId
  const resp = await apiClient.get('/telemetry/sessions', { params })
  return resp.data
}

/**
 * One session's feed: its rows AND the entries their hashed addresses name.
 *
 * One request, because rag-service composes both halves (ADR-205, amendment 2026-10-15).
 * This used to be two — rows here, names from `/telemetry/knowledge-addresses` — and the
 * reader watched the feed redraw itself when the second answer landed.
 */
/**
 * One page of a session's feed.
 *
 * No cursor asks for the END of the trail, which is what a reader opening a session wants
 * first; `before` walks backwards from there and `after` brings only what is new, so polling
 * an open page costs one small answer instead of the whole session. The page SIZE belongs to
 * the server — it has the default and the cap — so nothing here decides one.
 */
export async function getSessionTimeline(
  sessionId: string,
  page?: { limit?: number; before?: string; after?: string },
): Promise<SessionTimelineResponse> {
  const resp = await apiClient.get(`/telemetry/sessions/${sessionId}/timeline`, {
    params: page,
  })
  return resp.data
}

export async function getWorkflowFunnel(params: {
  project_id?: string
  from?: number
  to?: number
  experiment_id?: string
  cohort?: string
}): Promise<WorkflowFunnelResponse> {
  const resp = await apiClient.get('/telemetry/funnel', { params })
  return resp.data
}

export async function getMcpConfig(): Promise<McpConfigResponse> {
  const resp = await apiClient.get('/telemetry/config')
  return resp.data
}

export async function getSlowestTools(params: {
  project_id?: string
  limit?: number
} = {}): Promise<SlowestToolsResponse> {
  const resp = await apiClient.get('/telemetry/slowest-tools', { params })
  return resp.data
}

export async function getKnowledgeAccess(params: {
  project_id: string
  limit?: number
}): Promise<KnowledgeAccessResponse> {
  const resp = await apiClient.get('/telemetry/knowledge-access', { params })
  return resp.data
}

export async function getTelemetryScope(): Promise<TenantLensResponse> {
  const resp = await apiClient.get('/telemetry/scope')
  return resp.data
}
