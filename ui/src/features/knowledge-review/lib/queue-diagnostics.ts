export interface ReviewQueueStock {
  pending: number
  leased: number
  ready: number
  deferred: number
  due_to_close: number
  held: number
  owner_requested: number
  waiting_for_worker: number
  waiting_for_retry: number
  unknown_dates: number
  shown_waiting_over_72_h: number
  oldest_ready_age_s: number | null
  quiet: number
  earliest_eligible_at: string | null
}

export interface ReviewQueueFlow {
  created: number | null
  reopened: number | null
  closed_without_model: number | null
  answered: number | null
  other_exits: number | null
  recorded_net_change: number | null
  within_budget: number | null
  owner_takes: number | null
  unknown_exit_dates: number
}

interface ReviewQueueDay {
  date_utc: string
  partial: boolean
  by_kind: Record<string, ReviewQueueFlow>
  observed_at: string | null
  observed_open: number | null
}

interface ReviewQueueBalance {
  baseline_at: string
  baseline_open: number
  observed_change: number
  recorded_change: number
  residual: number
}

export interface ReviewQueueDiagnostics {
  as_of: string
  stock: Record<string, ReviewQueueStock>
  days: ReviewQueueDay[]
  last_answer_in_window: Record<string, string>
  last_take_in_window: Record<string, string>
  balance: ReviewQueueBalance | null
  today_spent: number
  unique_entries: number
  account_hold_until: string | null
  worker_unreached_at: string | null
  probe_share?: { daily_budget: number; allowance: number; exhausted_while_competing: boolean } | null
}

export interface ReviewQueueControls {
  enabled: boolean | null
  daily_budget: number | null
  unknown_reason?: string | null
}

export const kindLabels: Record<string, string> = {
  code_change: 'Code changes',
  first_full: 'First full code reviews',
  pair: 'Ordinary pairs',
  revision_conflict: 'Revision conflicts',
  probe: 'Calibration probes',
  unattributed: 'Unattributed',
}

export function observedSum(values: (number | null | undefined)[]): number | null {
  const known = values.filter((value) => value != null)
  return known.length ? known.reduce((sum, value) => sum + value, 0) : null
}

export function reviewQueueState(diagnostics: ReviewQueueDiagnostics, controls?: ReviewQueueControls | null): string {
  if (controls?.enabled === false) return 'paused'
  if (diagnostics.account_hold_until) return 'account_hold'
  if (diagnostics.worker_unreached_at) return 'waiting_for_worker'
  if (controls?.daily_budget != null && diagnostics.today_spent >= controls.daily_budget) return 'budget_spent'
  const stock = Object.values(diagnostics.stock)
  if (stock.some((entry) => entry.held > 0)) return 'leased'
  return stock.some((entry) => entry.pending + entry.leased > 0) ? 'queued' : 'idle'
}
