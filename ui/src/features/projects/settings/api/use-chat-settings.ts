import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/**
 * The model this project's AI chat runs (Settings → AI chat).
 *
 * The READ comes from the claude-bridge, not from api-gateway: the offer is what the
 * HOST's own `claude` configuration names, and the bridge is the only process that can
 * read it. nginx routes `/api/v1/chat/settings/` to that host service.
 *
 * The WRITE is the ordinary project-settings merge (`PATCH /projects/{id}/settings`),
 * because the bridge's HTTP door is GET-only. The bridge still owns what may run: a
 * value the installation does not offer is refused when the chat opens and before every
 * turn, with `unusable_reason` shown here.
 *
 * The page holds no list of models of its own — a second list would drift from the host.
 */

/** A model the chat may run: the id the CLI is given, and its name. */
export interface ChatModelOption {
  id: string
  label: string
  is_default: boolean
}

export interface ChatSettings {
  model: string
  /** False when the project never chose: `model` is then the installation's default. */
  chosen: boolean
  models: ChatModelOption[]
  /**
   * Non-empty when the STORED choice is no longer offered. Chats of this project are
   * refused until another is chosen, so the page must say so rather than draw the
   * stored value as a healthy choice.
   */
  unusable_reason: string
  /** Where the list came from: the host's settings file, or the built-in list and why. */
  source: string
}

function chatSettingsKey(projectId: string) {
  return ['chat-settings', projectId] as const
}

export function useChatSettings(projectId: string) {
  return useQuery({
    queryKey: chatSettingsKey(projectId),
    queryFn: async () => {
      const { data } = await apiClient.get<ChatSettings>(`/chat/settings/${projectId}`)
      return data
    },
  })
}

/**
 * Save the project's chat model. Not retried: a failed save is shown and the person
 * saves again. The bridge's read is re-fetched afterwards, so the page shows what the
 * server actually stored (including a refusal it did not expect).
 */
export function useSaveChatModel(projectId: string) {
  const client = useQueryClient()
  return useMutation({
    retry: false,
    mutationFn: async (model: string) => {
      await apiClient.patch(`/projects/${projectId}/settings`, {
        settings: { chat: { model } },
      })
    },
    onSuccess: () => client.invalidateQueries({ queryKey: chatSettingsKey(projectId) }),
  })
}
