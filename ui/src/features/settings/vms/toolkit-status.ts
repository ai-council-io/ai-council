// Toolkit update status vocabulary (T-VMU).  Mirrors the backend's
// `packages/shared/.../toolkit_status.py` so the UI's polling/badge logic and
// the orchestrator agree on the exact string values.  Single source of truth
// for the frontend — imported by both `use-vms` (polling) and the settings
// page (badges).

export const TOOLKIT_UPDATING = 'updating'

/** Terminal statuses that mean the update stopped without reaching the
 *  target bundle — surfaced as an error, and they end client-side polling. */
export const TOOLKIT_TERMINAL_FAIL: ReadonlySet<string> = new Set([
  'failed',
  'rolled_back',
  'timed_out',
  'dispatch_failed',
])

export function isToolkitFailure(status: string): boolean {
  return TOOLKIT_TERMINAL_FAIL.has(status)
}
