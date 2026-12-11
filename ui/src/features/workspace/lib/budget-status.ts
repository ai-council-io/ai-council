// --------------------------------------------------------------------------- #
// budget-status — a task's token limits against what its turns spent.          #
//                                                                             #
// The limits are `backend_config.token_caps` (one per kind of token, any left  #
// out); the spend is the gateway's summary of every turn of the task — the     #
// figures its gate refuses a turn by (`use-task-token-summary`). The gate is   #
// the enforcement; this is the readout. No price (owner decision 2026-10-28).  #
// --------------------------------------------------------------------------- #


import type { TaskTokenSummary } from '@/types/api'
import { CAP_KINDS, type CapKind } from './token-format'


/** Share of a limit at which its reading turns amber — a heads-up before the stop. */
export const BUDGET_WARNING_RATIO = 0.8


export type BudgetLevel = 'none' | 'ok' | 'warning' | 'exceeded'


export interface KindBudget {
  kind: CapKind
  cap: number
  spent: number
  /** spent / cap */
  ratio: number
  level: Exclude<BudgetLevel, 'none'>
}


export interface BudgetStatus {
  /**
   * - `none`     — no limit set (no meter).
   * - `ok`       — every limit under the warning share.
   * - `warning`  — some limit at 80% or more, none reached.
   * - `exceeded` — some limit reached: the gate refuses the next turn.
   */
  level: BudgetLevel
  /** One reading per limit set, in `CAP_KINDS` order. */
  kinds: KindBudget[]
  /** Turns whose spend nobody measured — the spent figures are a lower bound while above zero. */
  unmeasuredTurns: number
}


const NONE: BudgetStatus = { level: 'none', kinds: [], unmeasuredTurns: 0 }

const RANK: Record<KindBudget['level'], number> = { ok: 0, warning: 1, exceeded: 2 }


function levelOf(ratio: number): KindBudget['level'] {
  if (ratio >= 1) return 'exceeded'
  if (ratio >= BUDGET_WARNING_RATIO) return 'warning'
  return 'ok'
}


/** The readout for the task's limits, `none` while it has none or its summary has not arrived. */
export function computeBudgetStatus(summary: TaskTokenSummary | undefined): BudgetStatus {
  if (summary === undefined) return NONE
  const kinds: KindBudget[] = []
  for (const kind of CAP_KINDS) {
    const cap = summary.token_caps[kind]
    if (cap === undefined || !(cap > 0)) continue
    const spent = summary[kind]
    const ratio = spent / cap
    kinds.push({ kind, cap, spent, ratio, level: levelOf(ratio) })
  }
  if (kinds.length === 0) return NONE
  const worst = kinds.reduce((a, b) => (RANK[b.level] > RANK[a.level] ? b : a))
  return { level: worst.level, kinds, unmeasuredTurns: summary.turns_without_tokens }
}
