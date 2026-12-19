import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { ReviewQueueDiagnostics } from '@/features/knowledge-review/lib/queue-diagnostics'
import type { SecondOpinionFacts } from '@/features/knowledge-review/lib/second-opinion'
import { apiClient } from '@/lib/api-client'

/**
 * How the project's knowledge entries are reviewed (R-KR-38, KC-2.18): whether at all, by which
 * model, with which second opinion and how many entries a day — with every model the installation
 * offers, how each measured on the project's own known-answer set (R-KR-39), and the queue. Read
 * and written through `GET`/`PUT /projects/{id}/knowledge-review-settings`; the shapes mirror
 * `api_gateway/routes/review.py::KnowledgeReviewSettingsSchema`.
 *
 * The page holds no list and no default of its own: review-service decides what may be chosen,
 * which model a project that chose none is reviewed by, and every knowledge review run and the
 * hourly sweep ask it.
 */

/**
 * A model the project's knowledge may be reviewed by: whether it was measured here, and what that
 * measurement decided about a second opinion (R-KR-51). No precision bound (KR-33): the page has no
 * decision it informs — the system ranks the models itself, and the shares are panel 07's.
 */
export interface KnowledgeReviewModelOption extends SecondOpinionFacts {
  id: string
  label: string
  is_default: boolean
  /** False when no finished measurement of this model counts for the prompt the reviewer uses now. */
  measured: boolean
  probes: number
  measured_at: string
  /** The statements the code proves true answered, and how many the reviewer marked (the wrong marks). */
  fixture_holds: number
  fixture_wrong: number
  /** Those it proves false answered, and how many it marked — the control. */
  fixture_outdated: number
  fixture_outdated_marked: number
  /** The control held; null below the answers it is judged from. */
  fixture_control: boolean | null
}

/** What waits for the reviewer and how much of today's budget it was given. A count that could
 * not be read is null with `unknown_reason` — never a 0, which would read as an empty queue. */
export interface AgentWorkQueue {
  waiting: number | null
  /** A calibration's probes waiting beside the requests (R-KR-20). */
  probes_waiting: number | null
  spent_today: number | null
  /**
   * Of `spent_today`, the calibration probes — what the measurement took of the day's budget
   * (KR-18). Null for a queue that has none or could not be read.
   */
  probes_today: number | null
  /** Null when there is no limit, or the spending could not be read. */
  budget_left: number | null
  /** When the day's budget starts again, in words: "00:00 UTC". */
  resets_at: string
  unknown_reason: string
  /** Of `waiting`, the knowledge reviews a person asked for — taken first and outside the budget
   * (R-KR-53). Null for a queue that has no such requests (ticket distillation) or was not read. */
  requested: number | null
  /** Of `waiting`, the knowledge reviews whose entry the hook showed agents whole or quoted in the
   * last `read_window_days` days — taken next (KR-9). Null for a queue that weighs nothing (ticket
   * distillation) or was not read. */
  read_waiting: number | null
  /** The days `read_waiting` covers; 0 — the server was not told, and the page names none. */
  read_window_days: number
  /**
   * KR-27: of `waiting`, the code tasks and the pairs; of `spent_today`, the code tasks and the pairs
   * beside `probes_today`. Null or absent for a queue with no such kinds (ticket distillation), that
   * could not be read, or whose server is older than the fields: then the line says one number, because
   * a count the server did not give is never drawn as 0.
   */
  waiting_code?: number | null
  waiting_pairs?: number | null
  taken_today_code?: number | null
  taken_today_pairs?: number | null
  diagnostics?: ReviewQueueDiagnostics | null
}

export interface KnowledgeReviewSettings {
  model: string
  /** False when the project never chose: `model` is then the default, not a decision. */
  chosen: boolean
  models: KnowledgeReviewModelOption[]
  /** `measured` — the best measured precision; `offered` — nothing measured, the first offered. */
  default_because: string
  /** How many offered models the default was chosen among (KR-33): 1 — the only one measured. */
  default_among: number
  /** Non-empty when the stored choice is no longer offered: every knowledge review waits. */
  unusable_reason: string
  /** The prompt measurements count for; empty when none counts. */
  current_prompt_identity: string
  /** False when the project switched its knowledge review off: nothing is swept or reviewed. */
  enabled: boolean
  /** The model asked about every verdict that sets a mark; empty — none, and marks apply on their own. */
  second_opinion: string
  /** The budget in force — entries the reviewer is given per UTC day; null only when there is no
   * limit, which somebody chose. */
  daily_budget: number | null
  /** Where `daily_budget` comes from: `default` — the project chose nothing and the installation's
   * number applies; `chosen` — the project's own; `unlimited` — the project chose no limit. */
  budget_source: 'default' | 'chosen' | 'unlimited'
  /** The installation's default, so the page can name it whatever the project chose. */
  budget_default: number
  queue: AgentWorkQueue
}

/** A save names only what changed; anything left out keeps what is stored. `daily_budget: 0` goes
 * back to the installation's default, `no_limit: true` removes the limit — the two are different
 * budgets, and naming both is refused — and `second_opinion: ''` switches the second opinion off. */
export interface KnowledgeReviewChange {
  model?: string
  enabled?: boolean
  second_opinion?: string
  daily_budget?: number
  no_limit?: boolean
}

function knowledgeReviewSettingsKey(projectId: string) {
  return ['knowledge-review-settings', projectId] as const
}

export function useKnowledgeReviewSettings(projectId: string) {
  return useQuery({
    queryKey: knowledgeReviewSettingsKey(projectId),
    queryFn: async () => {
      const { data } = await apiClient.get<KnowledgeReviewSettings>(
        `/projects/${projectId}/knowledge-review-settings`,
      )
      return data
    },
  })
}

/**
 * Save what changed in how the project's knowledge is reviewed. Not retried: a failed save is shown
 * and the person saves again. The answer IS the stored state, so it replaces the cached read.
 */
export function useSaveKnowledgeReviewSettings(projectId: string) {
  const client = useQueryClient()
  return useMutation({
    retry: false,
    mutationFn: async (change: KnowledgeReviewChange) => {
      const { data } = await apiClient.put<KnowledgeReviewSettings>(
        `/projects/${projectId}/knowledge-review-settings`,
        change,
      )
      return data
    },
    onSuccess: (saved) => client.setQueryData(knowledgeReviewSettingsKey(projectId), saved),
  })
}
