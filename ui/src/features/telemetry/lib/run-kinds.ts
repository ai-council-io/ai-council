/**
 * Who ran an MCP call, as MCP Live shows it (telemetry migration 024).
 *
 * The kinds are what a launcher declares in `X-AI-Council-Run-Kind`
 * (`ai_council_shared.mcp_config.RUN_KINDS`), plus two the store adds: `unknown` for a declared
 * value outside that set, and `not_recorded` for a row that carries no kind — written before the
 * column existed, or by a client that declared none. `not_recorded` is never folded into a kind:
 * a call nobody labelled is not a person's call.
 *
 * The groups are a view over those kinds, not a second vocabulary: each names the kinds it sends
 * to `/telemetry/tool-usage?run_kinds=…`, and its count is the sum of theirs.
 */

export interface RunKindCount {
  run_kind: string
  calls: number
}

export interface UnattributedCallCount {
  session_source: string
  run_kind: string
  calls: number
}

export interface RunGroup {
  key: string
  label: string
  /** The kinds sent to the server; empty means every call. */
  kinds: readonly string[]
  /** Shown only while the window holds such calls — a declared kind nobody recognises. */
  onlyWhenPresent?: boolean
  title: string
}

export const RUN_GROUPS: readonly RunGroup[] = [
  { key: 'all', label: 'All', kinds: [], title: 'Every call in the window' },
  {
    key: 'people',
    label: 'With people',
    kinds: ['interactive', 'chat', 'task'],
    title: 'Interactive Claude Code sessions, AI Chat dialogs and workspace tasks',
  },
  {
    key: 'jobs',
    label: 'Background jobs',
    kinds: ['job'],
    title: 'Ticket distillation, knowledge review, code review and ingest runs on the host worker',
  },
  { key: 'smoke', label: 'Smoke', kinds: ['smoke'], title: "The release gate's own calls" },
  {
    key: 'not_recorded',
    label: 'Type not recorded',
    kinds: ['not_recorded'],
    title: 'Written before AI Council recorded who ran a call, or by a client that declares nothing',
  },
  {
    key: 'unknown',
    label: 'Unrecognised type',
    kinds: ['unknown'],
    onlyWhenPresent: true,
    title: 'The launcher declared a kind of run this AI Council does not know',
  },
]

export const ALL_RUNS = RUN_GROUPS[0]

export function runGroup(key: string): RunGroup {
  return RUN_GROUPS.find((g) => g.key === key) ?? ALL_RUNS
}

/** Calls of a group, from the per-kind counts — which do not move when a group is selected. */
export function groupCalls(counts: readonly RunKindCount[], group: RunGroup): number {
  const kinds = new Set(group.kinds)
  return counts
    .filter((c) => kinds.size === 0 || kinds.has(c.run_kind))
    .reduce((sum, c) => sum + c.calls, 0)
}

/**
 * The groups to show. The set comes from the BASE — the fixed groups, plus `unknown` while the
 * window holds such calls — never from the current selection, so a chip never disappears under
 * the cursor; the selected group always stays, even at zero.
 */
export function visibleGroups(counts: readonly RunKindCount[], selected: string): RunGroup[] {
  return RUN_GROUPS.filter(
    (g) => !g.onlyWhenPresent || g.key === selected || groupCalls(counts, g) > 0,
  )
}

const KIND_NOUN: Record<string, string> = {
  interactive: 'interactive sessions',
  chat: 'AI Chat dialogs',
  task: 'workspace tasks',
  job: 'background jobs',
  smoke: 'smoke runs',
}

/**
 * Why a group of calls names no session, and what repairs it — in the words the server's own
 * notice uses for the same state (`mcp_server/telemetry/wrap.py`, `_NOTICE_NO_BRIDGE` /
 * `_NOTICE_NO_MARKER`), so a person reading the page and an agent reading its tool answer are
 * told the same thing.
 *
 * The pair decides, not the source alone: `absent` from a person's client is a missing bridge,
 * `absent` from a job is a launcher that did not name its run.
 */
export function unattributedCause(cause: UnattributedCallCount): string {
  const { session_source: source, run_kind: kind } = cause
  if (source === 'not_recorded') {
    return 'were written before AI Council recorded why a call is unnamed. Nothing to repair: they leave the window on their own.'
  }
  if (source === 'none') {
    return 'came through a session bridge that found no SessionStart marker. Re-run install-hooks.sh so the SessionStart hooks are registered; the marker appears at the next SessionStart (a /clear, a resume, or a new session).'
  }
  if (source === 'absent' && kind === 'interactive') {
    return 'came from a client registered over HTTP, which cannot name an interactive session. Re-run install-hooks.sh without AI_COUNCIL_MCP_TRANSPORT=http, then start a new session.'
  }
  if (source === 'absent' && kind === 'smoke') {
    return "are the release gate's smoke calls that name no session — some legs do so on purpose."
  }
  if (source === 'absent' && kind in KIND_NOUN) {
    return `came from ${KIND_NOUN[kind]} whose launcher named no session. That is a defect in what starts them (it passes the session id to render_user_mcp_config); nothing to install.`
  }
  if (source === 'absent') {
    return 'came from a client talking to AI Council directly, with no session bridge. Re-run install-hooks.sh and start a new session: a running client keeps the registration it started with.'
  }
  if (source === 'unknown') {
    return 'declared a session source this AI Council does not know — a bridge newer or older than the server.'
  }
  return `were named by "${source}" and still carry no session. This should not happen; report it with the time window.`
}
