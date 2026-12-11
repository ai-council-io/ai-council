import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/**
 * The project's reviewer (ADR-165): which model reviews its changes, and the language
 * the findings are written in. Read and written through
 * `GET`/`PUT /projects/{id}/review-settings`; the shapes mirror
 * `api_gateway/routes/review.py::ReviewSettingsSchema`.
 *
 * The page holds no list of models or languages of its own. review-service is the one
 * place that decides what may be chosen, and a second list here would drift from it —
 * offering a model the service refuses, or hiding one it offers.
 */

/** A model the project may be reviewed by: the id the run is signed with, and its name. */
export interface ReviewModelOption {
  id: string
  label: string
  is_default: boolean
}

/** A language the reviewer may write in: the code stored, and its name. */
export interface ReviewLanguageOption {
  code: string
  name: string
  is_default: boolean
}

export interface ReviewSettings {
  model: string
  language: string
  /** False when the project never chose: `model` and `language` are then the defaults. */
  chosen: boolean
  models: ReviewModelOption[]
  languages: ReviewLanguageOption[]
  /**
   * Non-empty when the STORED choice is no longer offered. Every review of the project
   * is refused until another is chosen, so the page must say so rather than draw the
   * stored value as a healthy choice.
   */
  unusable_reason: string
}

/** What a person chooses — both halves, always: half a choice would be completed by a default. */
export interface ReviewChoice {
  model: string
  language: string
}

function reviewSettingsKey(projectId: string) {
  return ['review-settings', projectId] as const
}

export function useReviewSettings(projectId: string) {
  return useQuery({
    queryKey: reviewSettingsKey(projectId),
    queryFn: async () => {
      const { data } = await apiClient.get<ReviewSettings>(`/projects/${projectId}/review-settings`)
      return data
    },
  })
}

/**
 * Save the project's reviewer. Not retried: a failed save is shown and the person
 * saves again. The answer IS the stored state, so it replaces the cached read rather
 * than prompting another one.
 */
export function useSaveReviewSettings(projectId: string) {
  const client = useQueryClient()
  return useMutation({
    retry: false,
    mutationFn: async (choice: ReviewChoice) => {
      const { data } = await apiClient.put<ReviewSettings>(
        `/projects/${projectId}/review-settings`,
        choice,
      )
      return data
    },
    onSuccess: (saved) => client.setQueryData(reviewSettingsKey(projectId), saved),
  })
}
