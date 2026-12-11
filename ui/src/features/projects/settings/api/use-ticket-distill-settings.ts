import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { AgentWorkQueue } from './use-knowledge-review-settings'

/**
 * How the project's tickets are distilled into knowledge (KC-2.18): whether at all, by which model,
 * how many a UTC day, and the queue. Read and written through `GET`/`PUT
 * /projects/{id}/ticket-distill-settings`; the shapes mirror
 * `api_gateway/routes/review.py::TicketDistillSettingsSchema`. review-service owns every value, and
 * the ticket sweep reads it before it hands any ticket to the agent.
 */

export interface TicketDistillModelOption {
  id: string
  label: string
  is_default: boolean
}

export interface TicketDistillSettings {
  model: string
  /** False when the project never chose: `model` is then the installation's first. */
  chosen: boolean
  models: TicketDistillModelOption[]
  enabled: boolean
  /** Tickets handed to the agent per UTC day; null — no limit. */
  daily_budget: number | null
  /** Non-empty when a stored value nobody can use stops the distillation until it is changed. */
  unusable_reason: string
  queue: AgentWorkQueue
}

/** A save names only what changed; `daily_budget: 0` removes the limit. */
export interface TicketDistillChange {
  model?: string
  enabled?: boolean
  daily_budget?: number
}

function ticketDistillSettingsKey(projectId: string) {
  return ['ticket-distill-settings', projectId] as const
}

export function useTicketDistillSettings(projectId: string) {
  return useQuery({
    queryKey: ticketDistillSettingsKey(projectId),
    queryFn: async () => {
      const { data } = await apiClient.get<TicketDistillSettings>(
        `/projects/${projectId}/ticket-distill-settings`,
      )
      return data
    },
  })
}

/** Save what changed. Not retried; the answer IS the stored state and replaces the cached read. */
export function useSaveTicketDistillSettings(projectId: string) {
  const client = useQueryClient()
  return useMutation({
    retry: false,
    mutationFn: async (change: TicketDistillChange) => {
      const { data } = await apiClient.put<TicketDistillSettings>(
        `/projects/${projectId}/ticket-distill-settings`,
        change,
      )
      return data
    },
    onSuccess: (saved) => client.setQueryData(ticketDistillSettingsKey(projectId), saved),
  })
}
