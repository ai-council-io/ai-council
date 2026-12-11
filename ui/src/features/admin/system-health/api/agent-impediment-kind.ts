import type { AgentImpediment } from './use-agent-impediments'

/**
 * Which of the two producers wrote this row.
 *
 * Its own module rather than a helper beside the query hook, for a reason a test
 * found: the panel's tests mock the hook module, and a predicate living there would
 * be mocked along with it — the component would then be checked against a stand-in
 * for the very decision under test. A pure function that decides what the screen
 * shows must be reachable without the transport it happens to sit next to.
 *
 * Keyed on `reported_by` because the write path always fills it: the gateway falls
 * back to the authenticated caller when the agent names nobody, so a report cannot
 * reach the screen without one. `could_not` is checked too, so a report whose author
 * could not be resolved at all still reads as a report rather than silently joining
 * the runner's observations — where its sentences would never be rendered.
 */
export function isAgentReport(item: AgentImpediment): boolean {
  // `?? ''` is not defensive noise — it is version skew, which this deployment
  // has by construction: `ui` and `api-gateway` are separate containers and are
  // rebuilt separately, so a new page runs against an old gateway for as long as
  // it takes to redeploy the second one. That gateway sends no `reported_by`, and
  // `undefined.trim()` would take the whole System Health page down rather than
  // showing it without the half that has not shipped yet.
  return (item.reported_by ?? '').trim() !== '' || (item.could_not ?? '').trim() !== ''
}
