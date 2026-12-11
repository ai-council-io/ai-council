import type { AgentImpedimentsReport } from '../api/use-agent-impediments'
import type { HostProcess } from '../api/use-host-processes'
import type { ResponseFidelityReport } from '../api/use-response-fidelity'
import type { SystemHealthResponse } from '../api/use-system-health'

/**
 * The verdicts System health's sections render, in one module so that each section and its tab's
 * mark (`components/tab-marks.ts`) read the SAME rule — the tab can never call clean what its
 * section calls dropping.
 */

/** clean · dropping · unmeasured — three states, never two (section «Response fidelity»). */
export type Fidelity = 'clean' | 'dropping' | 'unmeasured' | 'uninstalled'

/**
 * `uninstalled` and `unmeasured` are told apart where the section says why each is not a
 * measurement.
 */
export function fidelityOf(data: ResponseFidelityReport): Fidelity {
  if (data.routes_watched === 0) return 'uninstalled'
  if (data.responses_observed === 0) return 'unmeasured'
  return data.routes_with_drops > 0 ? 'dropping' : 'clean'
}

/** Section «Agent impediments». */
export type Standing = 'unmeasured' | 'clean' | 'impeded'

/**
 * Anything to look at outranks the denominator question. A report carries no `runs_examined` —
 * the write path is an agent's call, not a swept journal — so deciding `unmeasured` first would
 * hide every report on a deployment whose journals happen to be empty, which is the deployment
 * most likely to have them.
 */
export function standingOf(data: AgentImpedimentsReport): Standing {
  if (data.impediments.length > 0) return 'impeded'
  return data.runs_examined === 0 ? 'unmeasured' : 'clean'
}

/** answers · fails · limited · down · unknown — a host process row (section «Host processes»). */
export type Verdict = 'answers' | 'fails' | 'limited' | 'down' | 'unknown'

/** The LATEST call decides; a process with no call since it started is not measured. */
export function verdictOf(row: HostProcess): Verdict {
  if (!row.scrape_up) return 'down'
  if (row.latest_call_outcome === 'answered') return 'answers'
  if (row.latest_call_outcome === 'account_limit') return 'limited'
  if (row.latest_call_outcome) return 'fails'
  return 'unknown'
}

/**
 * quiet · alerting · unknown — the watchdog (the Alerts tab and the ledger above the tabs). Three
 * states, never two: an unreachable watchdog and a quiet stack are the same empty list.
 */
export type WatchdogVerdict = 'quiet' | 'alerting' | 'unknown'

export function watchdogVerdict(data: SystemHealthResponse | undefined): WatchdogVerdict {
  if (!data || !data.reachable) return 'unknown'
  return data.alerts.length > 0 ? 'alerting' : 'quiet'
}
