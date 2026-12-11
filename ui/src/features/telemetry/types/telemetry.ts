export interface ActiveSessionSummary {
  session_id: string
  project_id: string
  user_id: string
  user_name: string | null
  client_name: string
  started_at: number
  last_activity_at: number
  tool_calls_so_far: number
  edited_files_count: number
  latency_p50_ms: number
  latency_p95_ms: number
  latency_max_ms: number
  /**
   * Events known lost whose recorded interval overlaps THIS session's own span
   * (AF-371). Not the company-wide total: on a busy tenant that would mark every
   * row alike, including sessions that ran nowhere near the loss.
   *
   * It is the coverage for the three numbers above it — `tool_calls_so_far` counts
   * this session's raw rows and the percentiles are computed over them, so a lost
   * event lowers the count and moves the percentiles with nothing else saying so.
   * Normal value is zero, so it renders only when non-zero: a permanent "0 lost"
   * is a line the eye learns to skip, and would be skipped on the day it moved.
   */
  dropped_events: number
}

export interface SlowestToolEntry {
  tool_name: string
  latency_p95_ms: number
  call_count: number
}

export interface SlowestToolsResponse {
  tools: SlowestToolEntry[]
  window_hours: number
  /** Events known lost over the same window (AF-371). Loss here does not shrink a
   *  sample — it can push a tool under the five-call floor and REMOVE it from the
   *  list, so the figure belongs to the panel: a vanished row cannot carry it. */
  dropped_events: number
}

/**
 * What a hashed feed address actually names (ADR-205).
 *
 * Telemetry keeps `<project>::knowledge/<type>/h<digest>` and never a title, because a title
 * is project content that table may not hold. So the feed asks rag-service, which hashes the
 * project's own entries and rules and matches — the same rejoin the most-read panel does.
 */
export interface ResolvedAddress {
  /** The hashed address asked about, so a row can be matched without re-hashing. */
  address: string
  fqn: string
  title: string
  /** `note`, `decision`, … for an entry; empty for a convention, whose address has no type. */
  type: string
  /** `knowledge` or `convention` — what was resolved, said rather than guessed. */
  kind: string
}

export interface TimelineEntry {
  at: number
  kind: string
  label: string
  duration_ms: number
  success: boolean
  attributes: Record<string, string>
  /**
   * Which of those attributes hold hashed entry addresses, said by the row that built them
   * (ADR-205, amendment 2026-10-15). The feed had a list of its own and it had already missed
   * `delivered`, `addressed` and the four render tiers — so those rows kept printing
   * `knowledge/note/h34e5c…`. Optional because a server older than that amendment sends none,
   * and then the feed shows addresses exactly as it did before.
   */
  address_keys?: string[]
  /**
   * Where this row sits in the session's order — `(at, source, id)`, encoded. It is the row's
   * identity (two rows share a microsecond routinely) and what the page before or after it is
   * asked by. Optional because a server older than the paging amendment sends none.
   */
  cursor?: string
}

/**
 * A hole in the feed: events the dispatcher never delivered, positioned where they
 * would have been (AF-371).
 *
 * The INTERVAL, not a count. This is the surface where loss is least visible —
 * the reader is looking AT the events rather than at a number over them, and a
 * sequence with a hole reads exactly like a session that paused. A total in a
 * corner cannot say WHERE it paused; these bounds can.
 */
export interface TimelineGap {
  first_at: number
  last_at: number
  event_count: number
  reason: string
}

export interface SessionTimelineResponse {
  session_id: string
  entries: TimelineEntry[]
  /**
   * Deliberately a sibling of `entries`, never folded into it: everything walking
   * that list counts things that HAPPENED, so a gap among them would be counted as
   * an event — the exact inversion this field exists to prevent.
   */
  gaps: TimelineGap[]
  /**
   * What the rows' hashed addresses name, one per DISTINCT address (ADR-205, amendment
   * 2026-10-15). It arrives WITH the rows because rag-service composes the feed; until then
   * the page asked a second endpoint for it and redrew itself seconds later.
   */
  names: ResolvedAddress[]
  /** Addresses whose entry is gone — a fact about the address, not an error. */
  vanished: string[]
  /** Addresses of a kind the resolver does not read; NOT the same as gone. */
  unresolvable_kind: string[]
  /** Projects whose names were withheld, with the cause in words and who can fix it. */
  withheld: WithheldProject[]
  /**
   * Where this PAGE sits in the session. Empty means there is nothing further that way —
   * never "ask again without a cursor", which answers with the end of the feed.
   */
  older_cursor?: string
  newer_cursor?: string
  /**
   * Every row of the session, not of this page. Without it 200 rows of 8 658 read as a short
   * session, and nothing on screen says the trail continues.
   */
  total_entries?: number
}

export interface WithheldProject {
  project_id: string
  reason: string
}

export interface FunnelStep {
  name: string
  reached_count: number
  conversion_from_previous: number
}

export interface WorkflowFunnelResponse {
  total_sessions: number
  steps: FunnelStep[]
  /**
   * Events known lost whose interval overlaps the range this funnel describes.
   * Every step counts sessions that REACHED it, so a lost event removes a session
   * from a step it did reach and every conversion under-reports (AF-371).
   */
  dropped_events: number
}

/**
 * One open MCP session whose tool set differs from what a new session gets (ADR-192).
 * Modes belong to sessions, so this — not a server-wide mode — is what there is to show.
 * No user or company is named: the config route is not tenant-scoped, and the session
 * label is enough to find the session in MCP Live, which is.
 */
export interface McpSessionToolView {
  /** First characters of the client's session id (the transport's when the client sent none). */
  session: string
  context: string
  profile: string
  modes: string[]
  visible_tool_count: number
  hidden_tools: string[]
  /** When the session last switched, ISO; null when unknown. */
  since: string | null
}

/** What `GET /telemetry/config` answers: the view a NEW session gets, plus the sessions that chose another. */
export interface McpConfigResponse {
  profile: string
  context: string
  modes_scope: 'session'
  active_tools: string[]
  total_registered: number
  active_tool_count: number
  sessions_with_own_view: McpSessionToolView[]
  available_profiles?: string[]
  available_modes?: string[]
  available_contexts?: string[]
}

/** One entry of the knowledge-access report (AM-2.3.b-2). */
export interface KnowledgeAccessItem {
  fqn: string
  title: string
  type: string
  /** Both channels together: `tool_count + hook_count`. */
  access_count: number
  last_at: number
  /** Asked for by an MCP tool call — the agent went looking (the pull channel). */
  tool_count: number
  /**
   * Handed to the Read hook — the push channel, and normally the larger one.
   *
   * This is the SERVER's record of what it SENT, and it never moves when a client
   * reports a render. The four tiers below are the CLIENT's account of these same
   * deliveries, and there are THREE buckets in `hook_count`, not two:
   *
   *     reported      whole + quoted + named + not_shown
   *     unreportable  `unreportable_hook_count` — no client could have answered
   *     unreported    hook_count - unreportable - reported
   *
   * Only the third is evidence that a report went missing, and it must never render
   * as a zero — see `MostReadKnowledgePanel`.
   */
  hook_count: number
  /**
   * Of `hook_count`, how much landed before this tenant's first render report — the
   * population that COULD NOT answer. Divide by `hook_count - unreportable_hook_count`,
   * never by `hook_count`: on an install whose hooks predate the report the second
   * denominator makes every bar read empty and calls every delivery a lost report.
   */
  unreportable_hook_count: number
  /**
   * Of `hook_count`, how much went to a session that reported NOTHING that day.
   *
   * Part of `unreportable_hook_count` above, carried apart so the sentence can name
   * WHICH kind of unreportable it met. The watermark answers "these deliveries
   * predate any report"; it cannot answer "this client never spoke", because one
   * session reporting makes every other session's deliveries look accountable.
   * Measured live 2026-09-09 on days at or after the watermark: 443 of 921
   * deliveries on one day, 0 of 689 on the next.
   */
  silent_client_hook_count: number
  /** Reported rendered in full. */
  shown_whole: number
  /** Reported rendered as a verbatim quote plus a pointer to the rest. */
  shown_quoted: number
  /** Reported rendered as a title only. */
  shown_named: number
  /** Reported delivered and then rendered nowhere — the client dropped it. */
  not_shown: number
}

export interface KnowledgeAccessResponse {
  items: KnowledgeAccessItem[]
  /**
   * Reads whose entry no longer exists. The aggregate outlives its subject on
   * purpose, so this is a fact about reading rather than an error — surfaced
   * because hiding it would under-report activity.
   */
  vanished_count: number
  vanished_access_count: number
  /**
   * Reads that named a CONVENTION rather than a knowledge entry — present, alive,
   * and outside what this panel ranks.
   *
   * A separate fact from `vanished`, and it used to be counted as one: the rejoin
   * resolves knowledge identifiers only, so a convention could not match by
   * construction and every unmatched row read as a deleted entry. Measured live
   * 2026-09-09, project `a1000000`, top 100 — 12 of the 23 unresolved rows were
   * conventions carrying 7 856 of 12 136 reads.
   *
   * Splitting them out fixed the false claim and left them nowhere, which is why
   * they cross this hop at all: an unshown, unmentioned population is the larger
   * half of what the push channel actually delivers.
   */
  not_knowledge_count: number
  not_knowledge_access_count: number
  /** Days the aggregate can no longer recompute — their raw events are gone (AF-89). */
  frozen_days: number
  /**
   * Days whose counts are UNDER-REPORTED because a recorded ingest gap overlaps
   * them (AF-371). A different loss from `frozen_days`, on the same data: a frozen
   * day lost its raw afterwards, this one never received the events at all, so no
   * reconcile will ever recover them.
   *
   * DAYS, not events, and that is the only computable answer — the gap ledger
   * records how many events were lost and never what KIND, so the number of missing
   * knowledge READS cannot be derived from it.
   */
  days_with_lost_events: number
  /**
   * The earliest day (epoch seconds) any client on this installation reported what
   * it did with a delivery — and `null` when none ever has.
   *
   * That null is the whole reason this field crosses the wire. It is NOT derivable
   * from `items`: an installation whose reporting channel has never worked and one
   * whose deliveries all predate its first report produce identical rows — every row
   * fully `unreportable_hook_count`, every residual zero. Without this field the
   * panel has to pick one of the two sentences and will print the wrong one for the
   * tenant whose clients never report, showing the sickest install as the healthiest.
   */
  reports_since: number | null
}

/**
 * Which tenant lens `/telemetry/*` was read through for this caller (AF-383).
 *
 * Three cases, and they are the gateway's own resolution rather than a guess
 * from the caller's role: `installation` (every company — a platform admin),
 * `company` (the active one), `refused` (no active company, so the panels are
 * empty on purpose).
 */
export interface TenantLensResponse {
  lens: 'installation' | 'company' | 'refused'
  company_id: string | null
}
