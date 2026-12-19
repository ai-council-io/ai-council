import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { ReviewQueueControls, ReviewQueueDiagnostics } from '@/features/knowledge-review/lib/queue-diagnostics'
import { apiClient } from '@/lib/api-client'
import type { ProjectListResponse } from '@/types/api'

/**
 * What graph-service decided about one project's knowledge review (ADR-195, KC-2.9).
 *
 * `waiting_for_worker` means the review is NOT working: the last run that wrote on a waiting
 * request could not reach a reviewer and no run of the project has reached one since (KR-21), and
 * `state_reason` is that run's own sentence. `paused` means
 * the project switched its knowledge review off (KC-2.18): nothing is swept. There is no deadline and
 * no wait alarm (KC-2.21): a daily budget can make requests wait by design.
 */
export type KnowledgeReviewState = 'idle' | 'working' | 'waiting_for_worker' | 'paused'

/**
 * The reviewer measured on the base's own answers (ADR-195, R-KR-20): entries the base declares
 * replaced, and entries it acquitted or found fresh, reviewed blind to what the base says.
 *
 * `none` — not measured yet; `no_set` — nothing can be measured here, `reason` says why; `running`
 * — probes are being answered; `done` — scored. Counts and bounds are written when a measurement
 * is scored, so a running one carries only its progress.
 */
export type KnowledgeReviewCalibrationState = 'none' | 'no_set' | 'running' | 'done'

export interface KnowledgeReviewCalibration {
  /** One of `KnowledgeReviewCalibrationState`; kept as a string so a state added later still renders. */
  state: string
  /**
   * In graph-service's words: why nothing can be measured here (`no_set`), or why a drawn set's
   * probes wait (`running`); empty otherwise.
   */
  reason: string
  probes: number
  answered: number
  /** Probes the reviewer did not answer — they count for nothing. */
  unanswered: number
  /** Answered probes whose entry the base declares replaced, and how the reviewer named them. */
  replaced: number
  named: number
  named_other: number
  /** Answered probes no declaration replaces, and how many the reviewer called replaced anyway. */
  unreplaced: number
  claimed: number
  /** The share of entries the base declares replaced, when the set was drawn. */
  change_share: number
  /** One-sided lower bound of naming a declared replacement; null when none was answered. */
  tpr_lower: number | null
  /** One-sided upper bound of calling an unreplaced entry replaced; null when none was answered. */
  fpr_upper: number | null
  /** Lower bound of a «replaced» being right at the change share; null until both bounds exist. */
  precision_lower: number | null
  /** The prompt and the model the probes were answered with, as the API named it; `mixed` when several. */
  prompt_identity: string
  model: string
  finished_at: string
  /** The reviewer answering the live queue now — the one a finished measurement has to be. */
  live_prompt_identity: string
  live_model: string
  /** The code task (KC-2.6): entries the base declares replaced, answered, and how many were marked. */
  code_outdated: number
  code_marked: number
  /** Entries whose code has not moved since they were written, answered, and how many were marked anyway. */
  code_holds: number
  code_wrong: number
  /** Wrong marks per hundred answers that should carry none; null below 30 answers. */
  wrong_marks_per_100: number | null
  /** One-sided upper bound of the same, per hundred; null when not measured. */
  wrong_marks_upper: number | null
  /** One-sided lower bound of marking a replaced entry; null when none was answered. */
  code_hit_lower: number | null
  /**
   * How the known answer «holds» was drawn: `derived_from_code` — calibration fixtures built from the code
   * graph and checked in the checkout (KC-2.36); `written_with_code` — entries written with their code
   * (KC-2.29); empty — by code position alone. Only the first is judged.
   */
  code_holds_drawn: string
  /**
   * R-KR-51: more than five wrong marks per hundred fixtures that hold — null while not measured, while the
   * control does not hold, or not judged.
   */
  second_opinion_needed: boolean | null
  /**
   * Why graph-service does not judge R-KR-51 on this set — the control that did not hold, or the measurement
   * that refuted how its «holds» was drawn; empty when it judges, or when nothing was measured. The page
   * shows it and decides nothing.
   */
  code_task_not_judged: string
  /**
   * KC-2.36: calibration fixtures answered and marked — declarations as they are (R-KR-51), two of a class's
   * methods while it declares more (R-KR-10), declarations with a parameter renamed (the control) — and
   * those closed because the code had moved at the checkout, no known answer.
   */
  fixture_holds: number
  fixture_wrong: number
  fixture_grown: number
  fixture_grown_marked: number
  fixture_outdated: number
  fixture_outdated_marked: number
  fixture_unmet: number
  /** Marks per hundred; null below 30 answers. */
  fixture_wrong_per_100: number | null
  fixture_grown_per_100: number | null
  /** How many per hundred each share can still hide at 95%; null with no share. */
  fixture_wrong_upper: number | null
  fixture_grown_upper: number | null
  /** The control held — 15 renamed declarations answered at least, four in five marked; null — fewer. */
  fixture_control: boolean | null
  /** R-KR-10: at most five marks per hundred «grown» fixtures; null while not measured or uncontrolled. */
  more_code_is_not_outdated: boolean | null
  drawn_fixtures: number
  /** Answers carried from the set before it (the same reviewer, the entries unchanged), and its address. */
  carried: number
  carried_from: string
  /**
   * R-KR-08 (KC-2.30): entries known to hold asked again with the diff of a change they already describe —
   * answered with the diff shown, and marked; the twins answered both ways, how many were marked only with
   * the diff and how many only without it (null — the set was scored before that side was counted);
   * answers given with no diff the run could stage, not counted.
   */
  code_holds_with_diff: number
  code_wrong_with_diff: number
  diff_pairs: number
  diff_pairs_split: number
  diff_pairs_hidden: number | null
  diff_unshown: number
  /** Pairs answered two ways per hundred; null below 30 pairs or for a set scored one way only. */
  diff_split_per_100: number | null
  /** R-KR-08: more than five — the answer turns on the diff, not on the entry; null while not measured. */
  judges_the_diff: boolean | null
  /** The form of the instrument the set was drawn with; empty — older than forms. */
  shape: string
  /** Entries known to hold the sweep last found for the next set; null — not looked for. */
  holds_pool: number | null
  holds_pool_at: string
  fqn: string
  /** Entries known to hold the set drew. */
  drawn_code_holds: number
  /**
   * Who asked for this set to be answered now, and when (R-KR-53): its probes then run past a
   * spent daily budget. Empty — nobody asked, and it waits for the budget like the live queue.
   */
  requested_by: string
  requested_at: string
}

/** What asking for a project's running measurement reached; an empty fqn — no set runs there. */
export interface RequestedCalibration {
  calibration_fqn: string
  probes: number
  requested_by: string
  requested_at: string
}

export interface KnowledgeReviewProjectHealth {
  diagnostics?: ReviewQueueDiagnostics | null
  queue_controls?: ReviewQueueControls | null
  project_id: string
  /** One of `KnowledgeReviewState`; kept as a string so a state added later still renders. */
  state: string
  /** Why, in the run's own words, when waiting for the worker or paused; empty otherwise. */
  state_reason: string
  waiting: number
  /** Waiting requests a run holds right now. */
  leased: number
  /** Waiting requests whose "could not reach a reviewer" still stands: no run of the project has
   * reached one since (KR-21). An older such mark waits for the budget like the rest. */
  waiting_for_worker: number
  waiting_to_retry: number
  /** The oldest waiting request's change time; empty when nothing waits. */
  oldest_event_at: string
  /** The last word a run wrote on the oldest request; empty when no run has taken it. */
  oldest_cause: string
  latest_cause: string
  latest_cause_at: string
  /** Waiting requests raised before change times were recorded, timed from their raise. */
  timed_from_raise: number
  /** Verdicts given inside the window. */
  verdicts: number
  /** Ended inside the window without a verdict: refused, or could not be reviewed. */
  closed: number
  /** Failed for good inside the window. */
  failed: number
  /** Second opinions set beside the first inside the window, and how many agreed (R-KR-19). */
  compared: number
  agreed: number
  /** Null when nothing was compared: a share of nothing is not a number. */
  agreement: number | null
  /** The share's one-sided 95 % lower bound; null with nothing compared. */
  agreement_lower_bound: number | null
  /** Null only when graph-service sent no measurement at all for this project. */
  calibration: KnowledgeReviewCalibration | null
  /**
   * What became of the answers (KC-2.7): verdicts applied inside the window, held now — their second
   * opinion did not confirm them, and nobody applies them (KR-32; `proposals` until then) — not judged
   * yet, and applications whose position read back different from what was written — the alarm (R-KR-24).
   */
  applied: number
  held: number
  awaiting_application: number
  mismatched: number
  /**
   * Requests raised inside the window, per reason (KC-2.20): code_changed, borrowed_code_differs,
   * code_caught_up, similar_entry, work_not_landed — whatever became of them since.
   */
  raised_by_reason: Record<string, number>
  /**
   * KR-12: verdicts carried to a new commit without a model inside the window; the project's last
   * answered holdouts (at most 100) and how many the model answered as the carry would have; whether
   * that paused carrying; and the share — null while fewer than 40 were answered, never a share of too few.
   */
  carried: number
  carry_holdouts_answered: number
  carry_holdouts_agreed: number
  carry_paused: boolean
  carry_agreement: number | null
  /**
   * KR-14: positions whose check names code never compared — as of the project's last sweep, which counted
   * them at `checks_pending_at` (KR-37); null while no sweep has, never a zero. Checks the sweep completed
   * from git in the window, no model asked; and what the last pass could not ask git, with the first reason.
   */
  checks_pending: number | null
  checks_pending_at: string
  /**
   * KR-49: entries review would cover that are longer than one review reads (`entry_max_chars`), for which the
   * sweep raises no review — the last pass's count at `oversized_at`; null while no pass has counted them.
   */
  oversized_entries: number | null
  oversized_at: string
  checks_measured: number
  checks_unreadable: number
  checks_unreadable_why: string
  /**
   * KR-17: code tasks closed in the window because git showed no change to the files of the code the
   * graph said moved; and what the last pass judged — confirmed, not confirmed, not judged (with the
   * first reason).
   */
  raises_closed: number
  raises_confirmed: number
  raises_unconfirmed: number
  raises_unreadable: number
  raises_unreadable_why: string
  /**
   * Of what the reviewer was handed today, the calibration probes (KR-18) — the measurement's share
   * of the day's budget, counted inside it.
   */
  probes_today: number
  /**
   * KR-16: the lines the project's last pass served (somebody works on them) and those it left alone,
   * and the tasks standing on the latter closed in the window. Both line counts 0: no pass judged yet.
   */
  lines_worked_on: number
  lines_inactive: number
  closed_line_inactive: number
  /**
   * KR-23: what waits, per kind — code tasks and pairs (together `waiting`) and the calibration probes
   * beside them; and the rest of today's budget per kind, beside `probes_today`. A review a person
   * asked for is outside the budget and not counted in the day.
   */
  waiting_code: number
  waiting_pairs: number
  probes_waiting: number
  taken_today_code: number
  taken_today_pairs: number
}

export interface KnowledgeReviewHealthReport {
  projects: KnowledgeReviewProjectHealth[]
  /** How far back what ended is counted. */
  window_seconds: number
  as_of: string
  /** The one-sided confidence every bound above is taken at. */
  precision_confidence: number
  /** Entries known to hold the base must have before a set is drawn again for the code task. */
  code_holds_to_draw: number
  /** The longest entry one review reads whole, in characters (KR-49) — the bound `oversized_entries` counts beyond. */
  entry_max_chars: number
}

/** The queue moves in minutes; the page reads it at its own pace, like the sections beside it. */
export function useKnowledgeReview() {
  return useQuery({
    queryKey: ['knowledge-review-health'],
    queryFn: async () => {
      const { data } = await apiClient.get<KnowledgeReviewHealthReport>('/admin/knowledge-review')
      return data
    },
    refetchInterval: 60_000,
    // No `refetchIntervalInBackground`, for the reason use-vector-index.ts states: a panel nobody
    // is waiting on may pause in a hidden tab, and the interval bounds the staleness on return.
  })
}

/**
 * Ask for a project's running measurement to be answered now, outside its daily budget (R-KR-20,
 * R-KR-53). The panel is read again on settle, success or not: what the server holds is what the
 * next read shows, and the page never marks a set asked for on its own.
 */
export function useRequestCalibration() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (projectId: string): Promise<RequestedCalibration> => {
      const { data } = await apiClient.post<RequestedCalibration>(
        `/projects/${projectId}/knowledge-review/calibration/requests`,
      )
      return data
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ['knowledge-review-health'] })
    },
  })
}

/**
 * Every project's name, across every company: the queue's health spans the install, while the
 * default project list is the active company's. A platform admin is the only reader of this page,
 * and `all_companies` answers them every tenant; projects being deleted keep their name here.
 */
export function useProjectNamesEverywhere() {
  return useQuery({
    // Under 'projects', so the invalidation that refreshes any project list refreshes this one.
    queryKey: ['projects', 'every-company'],
    queryFn: async () => {
      const { data } = await apiClient.get<ProjectListResponse>('/projects', {
        params: { all_companies: true, include_deleting: true },
      })
      return new Map(data.projects.map((p) => [p.id, p.name]))
    },
  })
}
