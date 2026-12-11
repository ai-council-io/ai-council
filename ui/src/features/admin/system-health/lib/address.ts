/**
 * System health's address, built and read in this one module — by the page's tab strip and by
 * every screen that links into it (`ProjectUnavailable` sends a deleted project's reader to the
 * archive on the Data tab). The open tab is view state, so it rides the query string.
 */

export const SYSTEM_HEALTH_PATH = '/admin/system-health'

export const TAB_PARAM = 'tab'

export const TAB_IDS = ['alerts', 'claude-cli', 'jobs', 'knowledge-review', 'data', 'machines'] as const

export type TabId = (typeof TAB_IDS)[number]

export function isTab(value: string | null): value is TabId {
  return (TAB_IDS as readonly string[]).includes(value ?? '')
}

/** The page with `tab` open; without one, the page opens Alerts. */
export function systemHealthHref(tab?: TabId): string {
  return tab ? `${SYSTEM_HEALTH_PATH}?${TAB_PARAM}=${tab}` : SYSTEM_HEALTH_PATH
}
